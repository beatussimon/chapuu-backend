from datetime import timedelta
from decimal import Decimal
from uuid import uuid4
import json

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from catalog.models import Product
from catalog.pricing import active_percent, online_discount, product_discount, volume_price
from orders.models import CheckoutRequest, Order
from orders.tests import submit_with_receipt
from payments.models import Payment
from stores.models import Store
from users.models import User


TIERS = [{'min_quantity': 50, 'unit_price': '90.00'}, {'min_quantity': 100, 'unit_price': '75.00'}]


class DiscountTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create_user(username='buyer')
        self.seller = User.objects.create_user(username='owner', role='SELLER')
        self.other = User.objects.create_user(username='other', role='SELLER')
        self.store = Store.objects.create(name='Kitchen', owner=self.seller,
                                          discount_percent=10, discount_minimum=1000)
        self.tea = Product.objects.create(store=self.store, name='Tea', price=100, volume_prices=TIERS)
        self.client = APIClient()
        self.client.force_authenticate(self.buyer)
        self.url = reverse('order-list')
        self.line = {'product': self.tea.pk, 'quantity': 50, 'expected_unit_price': 90}

    def submit(self, **changes):
        return submit_with_receipt(self.client, self.url, {
            'store': self.store.pk, 'fulfillment_mode': 'TAKEAWAY',
            'payment_message': 'TEST-REFERENCE', 'items': [self.line],
            'expected_discount': 450, **changes,
        })

    def test_boundaries_and_snapshot(self):
        for qty, price in ((1, 100), (49, 100), (50, 90), (99, 90), (100, 75), (200, 75), (201, 75)):
            with self.subTest(qty=qty):
                self.assertEqual(volume_price(self.tea, qty), price)
                subtotal = price * qty
                discount = subtotal // 10 if subtotal >= 1000 else 0
                reply = self.submit(items=[dict(self.line, quantity=qty, expected_unit_price=price)],
                                    expected_discount=discount)
                self.assertEqual(reply.status_code, 201, reply.data)
                order = Order.objects.get(pk=reply.data['id'])
                self.assertEqual(order.discount_amount, discount)
                self.assertEqual(order.total_amount, subtotal - discount)
                self.assertEqual(order.payments.get().amount, order.total_amount)
                self.assertEqual(order.items.get().volume_saving, 100 - price)

    def test_split_options_and_idempotent_replay_after_edit(self):
        self.tea.options = [{'id': 'extras', 'title': 'Extras', 'required': False, 'type': 'single',
                             'choices': [{'id': 'milk', 'name': 'Milk', 'price_delta': 5}]}]
        self.tea.save()
        self.client.credentials(HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.url += '?confirmation=id'
        items = [dict(self.line, quantity=48), dict(self.line, quantity=2, expected_unit_price=95,
                                                  selected_options={'extras': 'milk'})]
        reply = self.submit(items=items, expected_discount=451)
        self.assertEqual(reply.status_code, 201, reply.data)
        Product.objects.filter(pk=self.tea.pk).update(volume_prices=[])
        Store.objects.filter(pk=self.store.pk).update(discount_percent=0)
        replay = self.submit(items=items, expected_discount=451)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.data, reply.data)
        self.assertEqual(self.submit(items=items, expected_discount=0).status_code, 409)
        order = Order.objects.get()
        self.assertEqual(order.discount_percent, 10)
        self.assertEqual(order.total_amount, 4059)
        self.assertEqual(Payment.objects.get().amount, 4059)
        self.assertEqual(sorted(order.items.values_list('unit_price', flat=True)), [90, 95])

    def test_stale_quotes_and_cross_store_products_write_nothing(self):
        self.client.credentials(HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        other = Store.objects.create(owner=self.other, name='Other')
        for override in (dict(expected_discount=451), dict(discount_amount=70), dict(store=other.pk),
                         dict(items=[dict(self.line, expected_unit_price=100)]),
                         dict(items=[dict(self.line, quantity=0)])):
            self.assertEqual(self.submit(**override).status_code, 400)
        Store.objects.filter(pk=self.store.pk).update(discount_percent=0)
        self.assertEqual(self.submit().status_code, 400)
        self.assertFalse(Order.objects.exists())
        self.assertFalse(CheckoutRequest.objects.exists())
        self.assertFalse(Payment.objects.exists())

    def test_delivery_fee_keeps_the_original_offer(self):
        reply = self.submit(fulfillment_mode='DELIVERY', delivery_latitude='-6.1700',
                            delivery_longitude='35.7400', delivery_location='Sample street')
        self.assertEqual(reply.status_code, 201, reply.data)
        order = Order.objects.get()
        self.client.force_authenticate(self.seller)
        Store.objects.filter(pk=self.store.pk).update(discount_percent=0)
        for endpoint, payload in [('order-advance-state', {'state': 'PAID', 'delivery_fee': 81}),
                                  ('order-update-delivery-fee', {'delivery_fee': 32})]:
            reply = self.client.post(reverse(endpoint, args=[order.pk]), payload, format='json')
            self.assertEqual(reply.status_code, 200, reply.data)
            order.refresh_from_db()
            self.assertEqual(order.total_amount, 4050 + payload['delivery_fee'])

    def test_sales_controls_are_scoped_and_validated(self):
        store_url = reverse('store-detail', args=[self.store.pk])
        product_url = reverse('product-detail', args=[self.tea.pk])
        for user in (self.buyer, self.other):
            self.client.force_authenticate(user)
            self.assertIn(self.client.patch(store_url, {'discount_percent': 60}, format='json').status_code,
                          (400, 403, 404))
            self.assertIn(self.client.patch(product_url, {'volume_prices': []}, format='json').status_code,
                          (400, 403, 404))
        self.client.force_authenticate(self.seller)
        for value in (-1, 100, '1.5'):
            self.assertEqual(self.client.patch(store_url, {'discount_percent': value}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(store_url, {'discount_percent': 5}, format='json').status_code, 200)
        for invalid in [None, {}, [TIERS[1], TIERS[0]], [TIERS[0]] * 2,
                        *[[{'min_quantity': n, 'unit_price': p}] for n, p in
                          [(1, 15), (2.5, 80), (3, 100), (8, -1), (5, '3.001')]]]:
            with self.subTest(data=invalid):
                self.assertEqual(self.client.patch(product_url, {'volume_prices': invalid}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(product_url, {'price': 75}, format='json').status_code, 400)
        reply = self.client.patch(product_url, {'volume_prices': json.dumps(TIERS)}, format='multipart')
        self.assertEqual(reply.status_code, 200, reply.data)
        self.assertEqual(reply.data['volume_prices'], TIERS)

    def test_volume_prices_revalidate_on_menu_read(self):
        url = reverse('product-list') + '?store=' + str(self.store.pk)
        first = self.client.get(url)
        self.assertEqual(first.data[0]['volume_prices'], TIERS)
        Product.objects.filter(pk=self.tea.pk).update(volume_prices=[])
        refreshed = self.client.get(url, HTTP_IF_NONE_MATCH=first['ETag'])
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(refreshed.data[0]['volume_prices'], [])

    def test_pos_uses_volume_price_and_only_manual_discount(self):
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.submit(is_instant_payment=True, discount_amount=4600).status_code, 400)
        reply = self.submit(is_instant_payment=True, discount_amount=150, expected_discount=0)
        self.assertEqual(reply.status_code, 201, reply.data)
        self.assertEqual(Order.objects.get().total_amount, Decimal('4350.00'))

    def test_live_checkout_prices_only_include_this_store_active_products(self):
        url = reverse('store-detail', args=[self.store.pk])
        other = Store.objects.create(owner=self.other, name='Other')
        hidden = Product.objects.create(store=self.store, name='Hidden', price=100, is_active=False)
        foreign = Product.objects.create(store=other, name='Other', price=100)
        ids = f'{hidden.pk},{foreign.pk},{self.tea.pk}'
        self.assertNotIn('checkout_prices', self.client.get(url).data)
        response = self.client.get(url, {'pricing': ids})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(response.data['checkout_prices'], [{
            'id': self.tea.pk, 'price': '100.00', 'volume_prices': TIERS, 'options': [],
            'discount_percent': 0, 'discount_starts_at': None, 'discount_ends_at': None,
        }])
        for invalid in ('not-numeric', '9' * 50, ','.join(['1'] * 201)):
            self.assertEqual(self.client.get(url, {'pricing': invalid}).status_code, 400)

    def test_schedule_boundaries_and_rounding(self):
        start = timezone.now()
        end = start + timedelta(hours=1)
        self.store.discount_starts_at = self.tea.discount_starts_at = start
        self.store.discount_ends_at = self.tea.discount_ends_at = end
        self.tea.discount_percent = 33
        for at, active in ((start - timedelta(microseconds=1), False), (start, True),
                           (end - timedelta(microseconds=1), True), (end, False)):
            self.assertEqual(active_percent(self.tea, at), 33 if active else 0)
            self.assertEqual(online_discount(self.store, Decimal('1019.99'), at), 101 if active else 0)
        self.assertEqual(product_discount(Decimal('99.99'), 33), Decimal('32.99'))
        self.tea.discount_starts_at = None
        self.assertEqual(active_percent(self.tea, start - timedelta(days=1)), 33)
        self.tea.discount_ends_at = None
        self.assertEqual(active_percent(self.tea, end), 33)

    def test_owner_can_schedule_and_clear_both_offers(self):
        first = '2028-01-01T12:00:00+03:00'
        end = '2028-01-01T10:00:00Z'
        for name, pk in (('store', self.store.pk), ('product', self.tea.pk)):
            url = reverse(name + '-detail', args=[pk])
            schedule = dict(discount_percent=23, discount_starts_at=first, discount_ends_at=end)
            for member in (self.buyer, self.other):
                self.client.force_authenticate(member)
                self.assertIn(self.client.patch(url, schedule, format='json').status_code, (400, 403, 404))
            self.client.force_authenticate(self.seller)
            reply = self.client.patch(url, schedule, format='multipart')
            self.assertEqual(reply.status_code, 200, reply.data)
            self.assertEqual(reply.data['discount_percent'], 23)
            self.assertEqual(reply.data['discount_starts_at'], '2028-01-01T09:00:00Z')
            for bad in ({'discount_percent': 100}, {'discount_percent': -1}, {'discount_percent': 5.1},
                        {'discount_ends_at': first}, {'discount_starts_at': end},
                        {'discount_ends_at': 'invalid'}, {'discount_ends_at': '2028-01-01T08:59:59Z'}):
                self.assertEqual(self.client.patch(url, bad, format='json').status_code, 400)
            cleared = self.client.patch(url, {'discount_starts_at': '', 'discount_ends_at': ''}, format='multipart')
            self.assertEqual(cleared.status_code, 200)
            self.assertIsNone(cleared.data['discount_starts_at'])
            self.assertIsNone(cleared.data['discount_ends_at'])

    def test_product_then_extras_then_store_and_expired_offer_replay(self):
        self.tea.discount_percent = 25
        self.tea.options = [{'id': 'extras', 'title': 'Extras', 'required': False, 'type': 'single',
                             'choices': [{'id': 'milk', 'name': 'Milk', 'price_delta': 5}]}]
        self.tea.save()
        self.client.credentials(HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        items = [dict(self.line, expected_unit_price='72.50', selected_options={'extras': 'milk'})]
        reply = self.submit(items=items, expected_discount=362)
        self.assertEqual(reply.status_code, 201, reply.data)
        order = Order.objects.get()
        self.assertEqual(order.total_amount, 3263)
        self.assertEqual(order.payments.get().amount, 3263)
        line = order.items.get()
        self.assertEqual(line.volume_saving, 10)
        self.assertEqual(line.scheduled_discount_percent, 25)
        self.assertEqual(line.discount_percent, 25)
        self.assertEqual(line.discount_amount, Decimal('22.50'))
        self.assertEqual(line.unit_price, Decimal('72.50'))
        self.assertIsNone(line.discount_override_by_id)
        self.assertNotIn('discount_override_by_id', reply.data['items'][0])
        Product.objects.filter(pk=self.tea.pk).update(discount_ends_at=timezone.now())
        self.assertEqual(self.submit(items=items, expected_discount=362).status_code, 200)
        self.client.credentials()
        self.assertEqual(self.submit(items=items, expected_discount=362).status_code, 400)
        Store.objects.filter(pk=self.store.pk).update(discount_starts_at=timezone.now() + timedelta(days=1))
        self.assertEqual(self.submit().status_code, 400)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(self.submit(expected_discount=0).status_code, 201)

    def test_override_requires_scoped_cashier_and_confirmed_price(self):
        Product.objects.filter(pk=self.tea.pk).update(discount_percent=20)
        override = dict(self.line, discount_percent=10, expected_unit_price=81)
        self.assertEqual(self.submit(items=[override], expected_discount=405).status_code, 400)
        self.assertEqual(self.submit(is_instant_payment=True, items=[override]).status_code, 403)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.submit(is_instant_payment=True, items=[override]).status_code, 403)
        cashier = User.objects.create_user(username='cashier', role='ACCOUNTANT', employed_store=self.store)
        self.client.force_authenticate(cashier)
        self.assertEqual(self.submit(is_instant_payment=True, items=[override]).status_code, 403)
        self.client.force_authenticate(self.seller)
        for amount in (-1, 100, 1.1, None):
            bad = dict(override, discount_percent=amount)
            self.assertEqual(self.submit(is_instant_payment=True, items=[bad]).status_code, 400)
        for bad in (dict(override, expected_unit_price=72), {'product': self.tea.pk, 'discount_percent': 0}):
            self.assertEqual(self.submit(is_instant_payment=True, items=[bad]).status_code, 400)
        self.assertFalse(Order.objects.exists())
        for rate, unit in ((None, 72), (0, 90), (10, 81)):
            item = dict(self.line, expected_unit_price=unit)
            if rate is not None:
                item['discount_percent'] = rate
            reply = self.submit(is_instant_payment=True, items=[item], discount_amount=20)
            self.assertEqual(reply.status_code, 201, reply.data)
            order = Order.objects.get(pk=reply.data['id'])
            line = order.items.get()
            self.assertEqual(line.scheduled_discount_percent, 20)
            self.assertEqual(line.discount_percent, 20 if rate is None else rate)
            self.assertEqual(line.discount_override_by_id, None if rate is None else self.seller.pk)
            self.assertEqual(line.discount_amount, 90 - unit)
            self.assertEqual(order.total_amount, unit * 50 - 20)
        self.tea.refresh_from_db()
        self.assertEqual(self.tea.discount_percent, 20)
