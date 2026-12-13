from datetime import timedelta
from io import BytesIO
from PIL import Image
from django.test import TestCase
from django.utils import timezone
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient
from stores.models import Store, Table, StorePaymentMethod
from users.models import User
from .models import Reservation, BookingPolicy
from .lifecycle import expire


class BookingTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner = User.objects.create(username='owner',role='SELLER')
        self.buyer = User.objects.create(username='guest',role='CUSTOMER')
        self.other = User.objects.create(username='other',role='CUSTOMER')
        self.store = Store.objects.create(name='Test',owner=self.owner,working_hours='24/7')
        self.method = StorePaymentMethod.objects.create(store=self.store, provider='Mobile',account_number='001234')
        self.table = Table.objects.create(store=self.store,number='4',capacity=4)
        BookingPolicy.objects.create(store=self.store,deposit=4000,instructions='Pay here')
        self.data = dict(store=self.store.pk,guest_count=3,deposit_amount='4000',
                         reservation_time=(timezone.now()+timedelta(days=1)).isoformat())
        self.client.force_authenticate(self.buyer)
        self.url = '/api/reservations/'

    def book(self):
        result = self.client.post(self.url,self.data)
        self.assertEqual(result.status_code,201,result.data)
        self.base = self.url+str(result.data['id'])+'/'
        self.booking = Reservation.objects.get(pk=result.data['id'])

    def pay(self):
        buf = BytesIO()
        Image.new('RGB',(8,8)).save(buf,'PNG')
        receipt = SimpleUploadedFile('proof.png',buf.getvalue(),content_type='image/png')
        result = self.client.post(self.base+'pay/',dict(reference='PAY42',receipt=receipt))
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(result.data['status'],'PENDING')

    def test_receipt_bytes_and_limit(self):
        self.book()
        buf = BytesIO()
        Image.new('RGB', (20, 20)).save(buf, 'PNG')
        for size in (300001, 300000):
            raw = buf.getvalue().ljust(size, b' ')
            upload = SimpleUploadedFile('receipt.png', raw, content_type='image/png')
            reply = self.client.post(self.base+'pay/', dict(reference='PAY42', receipt=upload))
            self.booking.refresh_from_db()
            if size > 300000:
                self.assertEqual(reply.status_code, 400)
                self.assertFalse(self.booking.proof)
                self.assertFalse(self.booking.reference)
            else:
                self.assertEqual(reply.status_code, 200, reply.data)
                self.assertEqual(bytes(self.booking.proof), raw)
                proof = self.client.get(self.base+'receipt/')
                self.assertEqual(proof['Content-Type'], 'image/png')
                self.assertEqual(proof.content, raw)

    def verify(self):
        self.book()
        self.pay()
        self.client.force_authenticate(self.owner)
        result = self.client.post(self.base+'confirm/',dict(reference='PAY42'))
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(result.data['status'],'CONFIRMED')

    def test_payment_access_and_overlap(self):
        self.book()
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(self.base+'confirm/').status_code,400)
        self.client.force_authenticate(self.buyer)
        self.pay()
        self.assertEqual(self.client.post(self.base+'confirm/',dict(reference='PAY42')).status_code,403)
        self.assertEqual(self.client.patch(self.base,dict(status='ACTIVE')).status_code,405)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(self.base+'receipt/').status_code,404)
        self.assertEqual(self.client.post(self.url,self.data).status_code,400)

    def test_expired_hold_releases_table(self):
        self.book()
        Reservation.objects.update(created_at=timezone.now()-timedelta(minutes=16))
        expire()
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status,'CANCELLED')
        self.book()

    def test_no_show_and_decision(self):
        self.verify()
        self.assertEqual(self.client.post(self.base+'no_show/').status_code,400)
        Reservation.objects.update(reservation_time=timezone.now()-timedelta(minutes=31))
        expire()
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status,'NO_SHOW')
        for code in (200,400):
            result=self.client.post(self.base+'resolve/',dict(outcome='RETAINED',note='Missed visit'))
            self.assertEqual(result.status_code,code)

    def test_closed_hours_capacity_and_amount(self):
        self.store.working_hours='11:00 AM - 11:30 AM'
        self.store.save()
        for extra in ({'guest_count':5},{'deposit_amount':1},{}):
            self.assertEqual(self.client.post(self.url,{**self.data,**extra}).status_code,400)

    def test_cancel_and_refund(self):
        self.verify()
        self.client.force_authenticate(self.buyer)
        result=self.client.post(self.base+'reschedule/',dict(reservation_time=(timezone.now()+timedelta(days=2)).isoformat()))
        self.assertEqual(result.status_code,200)
        self.assertEqual(self.client.post(self.base+'cancel/').status_code,200)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(self.base+'resolve/',dict(outcome='REFUNDED',note='Transfer 2')).status_code,200)
        self.assertEqual(self.client.post(self.base+'check_in/').status_code,400)

    def test_seating_and_change(self):
        self.verify()
        Reservation.objects.update(reservation_time=timezone.now())
        result=self.client.post(self.base+'check_in/')
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(self.client.post(self.base+'check_in/').status_code,400)
        close='/api/sessions/'+str(result.data['session_id'])+'/close/'
        self.assertEqual(self.client.post(close,{'bill_total':3000},format='json').status_code,400)
        self.assertEqual(self.client.post(close,{'bill_total':3000,'settled':True},format='json').status_code,400)
        url=close.replace('/close/','/settle/')
        payload=dict(store=self.store.pk,items=[],pos_custom_items=[dict(name='Juice',price=3000,quantity=1)],
                     settled=True,expected_prepaid=0,expected_balance=-1000)
        result=self.client.post(url,payload,format='json')
        self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(float(result.data['settlement']['returned']),1000)
        self.assertEqual(result.data['state'],'COMPLETED')
        self.assertEqual(self.client.post(url,payload,format='json').status_code,404)

    def test_verified_meal_is_not_charged_again(self):
        from orders.models import Order
        from payments.models import Payment
        self.verify()
        Reservation.objects.update(reservation_time=timezone.now())
        result=self.client.post(self.base+'check_in/')
        url='/api/sessions/'+str(result.data['session_id'])+'/settle/'
        before_meal = Order.objects.count()
        meal=Order.objects.create(store=self.store,customer=self.buyer,reservation=self.booking,
                                  fulfillment_mode='RESERVATION',state='READY',total_amount=9000)
        payload=dict(store=self.store.pk,items=[],pos_custom_items=[dict(name='Soup',price=5000,quantity=1)],
                     settled=True,expected_prepaid=9000,expected_balance=1000)
        self.assertEqual(self.client.post(url,payload,format='json').status_code,400)
        Payment.objects.create(order=meal,amount=9000,status='VERIFIED')
        self.assertEqual(self.client.post(url,{**payload,'expected_balance':10000},format='json').status_code,400)
        self.assertEqual(Order.objects.count(), before_meal + 1)
        result=self.client.post(url,payload,format='json')
        self.assertEqual(result.status_code,201,result.data)
        receipt=result.data['settlement']
        self.assertEqual(float(receipt['bill']),14000)
        self.assertEqual(float(receipt['collected']),1000)
        self.assertEqual(float(result.data['total_amount']),5000)
        self.assertEqual(Order.objects.get(pk=result.data['id']).payments.get().amount,1000)
        printed = self.client.get(f"/api/orders/{result.data['id']}/merchant_receipt/")
        self.assertEqual(printed.status_code, 200)
        self.assertEqual(printed.data['settlement'], receipt)
        self.client.force_authenticate(self.buyer)
        customer_copy = self.client.get(f"/api/orders/{result.data['id']}/")
        self.assertEqual(customer_copy.status_code, 200)
        self.assertEqual(customer_copy.data['settlement'], receipt)

    def test_store_numbers_only(self):
        StorePaymentMethod.objects.create(store=self.store, provider='Disabled', account_number='wrong', is_active=False)
        StorePaymentMethod.objects.create(store=self.store, provider='Cash', account_number='  ')
        self.client.force_authenticate(self.owner)
        url = self.url+'policy/?store='+str(self.store.pk)
        result = self.client.put(url, dict(deposit='4000',enabled=True),format='json')
        self.assertEqual(result.status_code,200)
        self.assertNotIn('instructions',result.data['policy'])
        self.client.force_authenticate(self.buyer)
        self.book()
        self.assertEqual(self.client.get(self.base).data['payment_numbers'],[
            dict(provider='Mobile',account_number='001234',account_name=None)])
        self.method.is_active=False
        self.method.save()
        self.assertEqual(self.client.get(self.base).data['payment_numbers'],[])
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post(self.url,self.data).status_code,400)

    def test_only_prepaid_food_and_no_extras(self):
        from orders.models import Order
        from payments.models import Payment
        self.verify()
        Reservation.objects.update(reservation_time=timezone.now())
        result=self.client.post(self.base+'check_in/')
        url='/api/sessions/'+str(result.data['session_id'])+'/settle/'
        meal=Order.objects.create(store=self.store,customer=self.buyer,reservation=self.booking,
                                  fulfillment_mode='RESERVATION',state='COMPLETED',total_amount=9000)
        Payment.objects.create(order=meal,amount=9000,status='VERIFIED')
        payload=dict(store=self.store.pk,items=[],settled=True,expected_prepaid=9000,expected_balance=-4000)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post(url,payload,format='json').status_code,404)
        self.client.force_authenticate(self.owner)
        result=self.client.post(url,payload,format='json')
        self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(float(result.data['settlement']['returned']),4000)
        self.assertEqual(float(result.data['settlement']['collected']),0)
        self.assertEqual(float(result.data['total_amount']),0)
        self.assertEqual(float(result.data['settlement']['bill']),9000)

    def test_reservation_workspace_scope(self):
        self.verify()
        for role in ('ADMIN', 'SUPERUSER', 'CHAPUUSTAFF', 'DELIVERY', 'ACCOUNTANT', 'CHEF', 'SELLER'):
            with self.subTest(role=role):
                member = User.objects.create(username='visit-'+role, role=role)
                self.client.force_authenticate(member)
                self.assertEqual(self.client.get(self.url).data['count'], 0)
                self.assertEqual(self.client.get(self.base).status_code, 404)
                self.assertEqual(self.client.get(self.base+'receipt/').status_code, 404)

    def test_settle_with_product_override_and_deposit(self):
        from catalog.models import Product
        from orders.models import Order
        self.verify()
        Reservation.objects.update(reservation_time=timezone.now())
        checkin = self.client.post(self.base + 'check_in/')
        url = '/api/sessions/' + str(checkin.data['session_id']) + '/settle/'
        product = Product.objects.create(store=self.store, name='Meal', price=10000, discount_percent=30)
        line = dict(product=product.pk, quantity=1, discount_percent=20, expected_unit_price=8000)
        payload = dict(store=self.store.pk, items=[line], settled=True,
                       expected_prepaid=0, expected_balance=4000)
        result = self.client.post(url, payload, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        order = Order.objects.get(pk=result.data['id'])
        self.assertEqual(order.total_amount, 8000)
        self.assertEqual(order.payments.get().amount, 4000)
        self.assertEqual(order.items.get().discount_override_by_id, self.owner.pk)
        self.assertEqual(order.items.get().scheduled_discount_percent, 30)
