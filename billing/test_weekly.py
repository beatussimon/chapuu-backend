import tempfile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from datetime import datetime, timedelta
from unittest.mock import patch

from rest_framework.test import APITestCase
from django.core.cache import cache
from billing.schedule import EAT, schedule, synchronize
from billing.models import CommissionLedgerEntry, MonthlyInvoice
from users.models import User
from stores.models import Store, GlobalPaymentMethod
from billing.models import PlatformPaymentMethod
from orders.models import Order
from catalog.models import Product


class WeeklyBillingTests(APITestCase):
    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        cache.clear()
        self.seller = User.objects.create_user(username='vendor', role='SELLER')
        self.admin = User.objects.create_user(username='reviewer', role='ADMIN')
        self.store = Store.objects.create(owner=self.seller, name='Sample shop')
        self.network = GlobalPaymentMethod.objects.create(name='Money', requires_account_details=True)
        self.method = PlatformPaymentMethod.objects.create(global_payment_method=self.network,
            provider='Money', account_name='Chapuu', account_number='0012')
        self.product = Product.objects.create(store=self.store, name='Apples', price=1000)
        order = Order.objects.create(store=self.store, customer=self.seller, total_amount=1000)
        self.sat = datetime(2026, 12, 12, tzinfo=EAT)
        self.mon = self.sat + timedelta(days=2)
        policy = schedule()
        policy.starts_at = self.sat - timedelta(days=7)
        policy.next_due = self.sat.date()
        policy.save()
        row = CommissionLedgerEntry.objects.create(store=self.store, order=order, order_amount=1000, commission_amount=70)
        CommissionLedgerEntry.objects.filter(pk=row.pk).update(created_at=self.sat-timedelta(seconds=1))
        synchronize(self.sat)
        self.bill = MonthlyInvoice.objects.get()
        self.client.force_authenticate(self.seller)

    def proof(self, now, amount=70, **changes):
        with patch('django.utils.timezone.now', return_value=now):
            from io import BytesIO
            from PIL import Image
            image = BytesIO()
            Image.new('RGB', (10,10)).save(image, 'PNG')
            receipt = SimpleUploadedFile('proof.png', image.getvalue(), content_type='image/png')
            data = dict(invoice=self.bill.pk, amount=amount, transaction_id='TEST123', receipt_screenshot=receipt,
                        payment_method=self.method.pk, provider='Money', account_name='Chapuu', account_number='0012')
            return self.client.post('/api/billing/payments/', {**data, **changes})

    def test_destination_is_checked_and_preserved(self):
        self.assertEqual(self.proof(self.sat, payment_method='').status_code, 400)
        self.assertEqual(self.proof(self.sat, account_number='0022').status_code, 400)
        self.network.is_active = False
        self.network.save()
        self.assertEqual(self.proof(self.sat).status_code, 400)
        self.network.is_active = True
        self.network.save()
        self.method.is_active = False
        self.method.save()
        self.assertEqual(self.proof(self.sat).status_code, 400)
        self.method.is_active = True
        self.method.save()
        self.assertEqual(self.proof(self.sat).status_code, 201)
        self.method.delete()
        self.assertEqual(self.bill.payments.get().destination['account_number'], '0012')

    def review(self, pk, approved):
        self.client.force_authenticate(self.admin)
        with patch('django.utils.timezone.now', return_value=self.mon):
            return self.client.post(f'/api/billing/payments/{pk}/review/', dict(approved=approved, rejection_reason='Wrong receipt'), format='json')

    def check_access(self, paused):
        self.seller.refresh_from_db()
        self.store.refresh_from_db()
        self.assertEqual(self.store.billing_paused, paused)
        self.assertEqual(self.seller.role, 'CUSTOMER' if paused else 'SELLER')
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.get('/api/auth/users/me/').data['billing_paused'], paused)

    def test_deadline_visibility_and_renewal(self):
        synchronize(self.mon-timedelta(seconds=1))
        self.check_access(False)
        synchronize(self.mon)
        self.assertEqual(MonthlyInvoice.objects.count(), 1)
        self.check_access(True)
        self.assertEqual(self.client.get(f'/api/stores/{self.store.pk}/').status_code, 404)
        self.assertEqual(self.client.get(f'/api/products/{self.product.pk}/').status_code, 404)
        self.assertEqual(self.client.get('/api/billing/invoices/summary/').status_code, 200)
        proof = self.proof(self.mon)
        self.assertEqual(proof.status_code, 201, proof.data)
        self.check_access(True)
        self.assertEqual(self.review(proof.data['id'], True).status_code, 200)
        self.assertEqual(self.review(proof.data['id'], True).status_code, 400)
        self.check_access(False)

    def test_pending_protects_until_rejected(self):
        self.assertEqual(self.proof(self.sat, 1).status_code, 400)
        proof = self.proof(self.sat)
        self.assertEqual(proof.status_code, 201)
        self.assertEqual(self.proof(self.sat).status_code, 400)
        synchronize(self.mon)
        self.check_access(False)
        self.assertEqual(self.review(proof.data['id'], False).status_code, 200)
        self.check_access(True)

    def test_admin_schedule(self):
        url = '/api/billing/platform-billing/policy/'
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_authenticate(self.admin)
        body = dict(due_weekday=4, interval_weeks=2, grace_days=3, suspend_hour=9)
        self.assertEqual(self.client.put(url, body).status_code, 200)
        self.assertEqual(self.client.put(url, dict(body, suspend_hour=24)).status_code, 400)
        self.bill.refresh_from_db()
        self.assertEqual(self.bill.suspension_date, self.mon.date())


    def test_legacy_close_and_catchup_do_not_duplicate_commissions(self):
        from billing.tasks import generate_monthly_invoices
        first = CommissionLedgerEntry.objects.get()
        row = CommissionLedgerEntry.objects.create(store=self.store, order=first.order, order_amount=500, commission_amount=35)
        CommissionLedgerEntry.objects.filter(pk=row.pk).update(created_at=self.sat)
        synchronize(self.sat + timedelta(days=14))
        with patch('django.utils.timezone.now', return_value=datetime(2027,1,2,tzinfo=EAT)):
            generate_monthly_invoices()
        self.assertEqual(list(MonthlyInvoice.objects.values_list('total_commission', flat=True)), [35,70])

    def test_manual_closure_is_preserved(self):
        Store.objects.filter(pk=self.store.pk).update(is_active=False)
        synchronize(self.mon)
        self.check_access(True)
        proof = self.proof(self.mon)
        self.assertEqual(self.review(proof.data['id'], True).status_code, 200)
        self.check_access(False)
        self.assertFalse(self.store.is_active)

    def test_new_reservations_and_walk_ins_blocked(self):
        from reservations.services import ReservationEngine
        synchronize(self.mon)
        with self.assertRaisesMessage(ValueError, 'not accepting reservations'):
            ReservationEngine.create_reservation(self.store, self.seller, self.mon, 60, 2)
        with self.assertRaisesMessage(ValueError, 'not accepting reservations'):
            ReservationEngine.create_walk_in(self.store, self.seller, 60, 2)

    def test_saved_cart_cannot_order_from_hidden_store(self):
        from django.urls import reverse
        from orders.tests import submit_with_receipt
        synchronize(self.mon)
        self.check_access(True)
        before = Order.objects.count()
        response = submit_with_receipt(self.client, reverse('order-list'), {
            'store': self.store.pk, 'fulfillment_mode': 'DELIVERY',
            'delivery_latitude': '-6.1731', 'delivery_longitude': '35.7419',
            'payment_message': 'MPESA-SAMPLE', 'items': [
                {'product': self.product.pk, 'quantity': 1, 'unit_price': 1000}
            ]})
        self.assertEqual(response.status_code, 400)
        self.assertIn('store', response.data)
        self.assertEqual(Order.objects.count(), before)

    def test_edits_change_future_cutoff(self):
        from billing.models import BillingPolicy
        policy = BillingPolicy.objects.get()
        policy.suspend_hour = 9
        policy.grace_days = 2
        policy.save()
        self.bill.status = 'PAID'
        self.bill.save()
        row = CommissionLedgerEntry.objects.create(store=self.store, order=self.bill.entries.get().order, order_amount=1000, commission_amount=70)
        CommissionLedgerEntry.objects.filter(pk=row.pk).update(created_at=self.sat)
        next_due = self.sat + timedelta(days=7)
        deadline = next_due + timedelta(days=3, hours=9)
        synchronize(deadline-timedelta(seconds=1))
        self.check_access(False)
        synchronize(deadline)
        self.check_access(True)

    def test_development_catchup_before_browsing(self):
        from billing.schedule import LocalBillingCatchup
        from django.test import RequestFactory
        local = LocalBillingCatchup(lambda request: 'ok')
        request = RequestFactory().get('/api/stores/')
        with patch('django.utils.timezone.now', return_value=self.mon):
            self.assertEqual(local(request), 'ok')
            self.check_access(True)
            with patch('billing.schedule.synchronize') as repeat:
                local(request)
                repeat.assert_not_called()

    def test_suspension_is_account_wide_and_does_not_read_profile_images(self):
        extra = Store.objects.create(owner=self.seller, name='Second location')
        other = User.objects.create_user(username='independent', role='SELLER')
        separate = Store.objects.create(owner=other, name='Independent')
        User.objects.filter(pk=self.seller.pk).update(profile_picture='missing.webp')
        synchronize(self.mon)
        self.assertSetEqual(set(Store.objects.filter(billing_paused=True).values_list('pk', flat=True)),
                            {self.store.pk, extra.pk})
        self.check_access(True)
        proof = self.proof(self.mon)
        self.assertEqual(self.review(proof.data['id'], True).status_code, 200)
        self.check_access(False)
        self.assertFalse(Store.objects.filter(pk__in=[extra.pk, separate.pk], billing_paused=True).exists())

    def test_repeated_scheduler_ticks_do_not_broadcast_duplicate_changes(self):
        with patch('billing.schedule.live.invalidate') as publish:
            synchronize(self.mon)
            self.assertEqual(publish.call_count, 2)
            publish.reset_mock()
            synchronize(self.mon)
            publish.assert_not_called()

    def test_submission_before_cutoff_and_late_rejection_preserve_deadline(self):
        proof = self.proof(self.mon - timedelta(seconds=1))
        self.assertEqual(proof.status_code, 201)
        synchronize(self.mon)
        self.check_access(False)
        self.assertEqual(self.review(proof.data['id'], False).status_code, 200)
        self.bill.refresh_from_db()
        self.assertEqual(self.bill.status, 'OVERDUE')
        self.check_access(True)


class PlatformNumbersTests(APITestCase):
    path = '/api/billing/payment-methods/'

    def test_admin_manages_numbers_and_sellers_see_only_active(self):
        admin = User.objects.create_user(username='admin',role='ADMIN')
        seller = User.objects.create_user(username='seller',role='SELLER')
        from stores.models import GlobalPaymentMethod
        template = GlobalPaymentMethod.objects.create(name='Mobile')
        payload = dict(global_payment_method=template.pk,account_number='001222',account_name='Chapuu')
        self.assertIn(self.client.get(self.path).status_code, (401,403))
        self.client.force_authenticate(admin)
        unlinked = dict(provider='Mobile',account_name='Chapuu',account_number='001222')
        self.assertEqual(self.client.post(self.path,unlinked).status_code,400)
        cash = GlobalPaymentMethod.objects.create(name='Cash',requires_account_details=False)
        self.assertEqual(self.client.post(self.path,{**payload,'global_payment_method':cash.pk}).status_code,400)
        created = self.client.post(self.path,payload)
        self.assertEqual(created.status_code,201,created.data)
        url = self.path+str(created.data['id'])+'/'
        self.assertEqual(self.client.post(self.path,{**payload,'account_number':'001 222'}).status_code,400)
        self.assertEqual(self.client.patch(url,{'is_active':False},format='json').status_code,200)
        self.assertFalse(self.client.get(self.path).data[0]['is_active'])
        self.client.force_authenticate(seller)
        self.assertEqual(self.client.get(self.path).data,[])
        self.assertEqual(self.client.get(url).status_code,404)
        self.assertEqual(self.client.post(self.path,payload).status_code,403)
        self.assertEqual(self.client.patch(url,payload).status_code,403)
        self.assertEqual(self.client.delete(url).status_code,403)
        self.client.force_authenticate(User.objects.create_user(username='owner',role='SUPERUSER'))
        self.assertEqual(self.client.patch(url,{'is_active':True},format='json').status_code,200)
        self.client.force_authenticate(seller)
        self.assertEqual(self.client.get(self.path).data[0]['account_number'],'001222')
        template.name='Renamed'
        template.logo='global_payment_methods/brand.jpg'
        GlobalPaymentMethod.objects.filter(pk=template.pk).update(name=template.name,logo=template.logo.name)
        item = self.client.get(self.path).data[0]
        self.assertEqual(item['provider'],'Renamed')
        self.assertTrue(item['logo_url'].endswith('brand.jpg'))
        GlobalPaymentMethod.objects.filter(pk=template.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.path).data,[])
        self.client.force_authenticate(admin)
        self.assertEqual(self.client.delete(url).status_code,204)
