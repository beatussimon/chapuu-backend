from types import SimpleNamespace
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from catalog.models import Product
from orders.models import Order
from orders.serializers import (
    DeliveryOrderSerializer, KitchenOrderSerializer, MerchantReceiptSerializer,
    OrderSerializer, PublicOrderSerializer, SupportOrderSerializer,
)
from orders.tests import submit_with_receipt
from stores.models import Store
from users.models import User


class OrderAllergyTests(TestCase):
    def setUp(self):
        self.customer = User.objects.create_user(username='buyer')
        self.owner = User.objects.create_user(username='owner', role='SELLER')
        self.store = Store.objects.create(owner=self.owner, name='Test Kitchen')
        self.product = Product.objects.create(name='Tea', store=self.store, price=100)
        self.client = APIClient()
        self.client.force_authenticate(self.customer)
        self.client.credentials(HTTP_IDEMPOTENCY_KEY=str(uuid4()))

    def submit(self, **fields):
        return submit_with_receipt(self.client, reverse('order-list') + '?confirmation=uuid', {
            'store': self.store.pk, 'fulfillment_mode': 'TAKEAWAY',
            'payment_message': 'TEST-PAYMENT-REFERENCE',
            'items': [{'product': self.product.pk, 'quantity': 1}],
            **fields,
        })

    def test_consent_is_per_order_and_bound_to_the_checkout_key(self):
        first = self.submit(allergy_note='  Milk  ')
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(set(first.data), {'id', 'code'})
        self.assertEqual(Order.objects.get().allergy_note, 'Milk')
        self.assertEqual(self.submit(allergy_note='  Milk  ').status_code, 200)
        self.assertEqual(self.submit().status_code, 409)
        self.client.credentials(HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        second = self.submit(payment_message='SECOND-REFERENCE')
        self.assertEqual(second.status_code, 201, second.data)
        self.assertEqual(Order.objects.get(public_id=second.data['id']).allergy_note, '')

    def test_customer_checkout_only_and_limited_length(self):
        for fields in [dict(allergy_note='x' * 201), dict(is_instant_payment=True, allergy_note='Milk')]:
            reply = self.submit(**fields)
            self.assertEqual(reply.status_code, 400, reply.data)
            self.assertIn('allergy_note', reply.data)
        self.client.force_authenticate(self.owner)
        reply = self.submit(allergy_note='Milk')
        self.assertEqual(reply.status_code, 400, reply.data)
        self.assertIn('allergy_note', reply.data)
        self.assertFalse(Order.objects.exists())

    def test_scanned_table_must_be_active_and_match_the_store(self):
        from stores.models import Table
        other = Store.objects.create(name='Other', owner=self.owner)
        wrong = Table.objects.create(store=other, number='1')
        inactive = Table.objects.create(store=self.store, number='2', is_active=False)
        right = Table.objects.create(store=self.store, number='3')
        for table in (wrong, inactive):
            response = self.submit(table=table.pk, fulfillment_mode='DINE_IN')
            self.assertEqual(response.status_code, 400)
            self.assertIn('table', response.data)
        self.assertEqual(self.submit(table=right.pk, fulfillment_mode='DINE_IN').status_code, 201)

    def test_order_visibility(self):
        order = Order.objects.create(
            store=self.store, customer=self.customer, state=Order.State.PREPARING,
            total_amount=100, fulfillment_mode='TAKEAWAY', allergy_note='Milk',
        )
        chef = User.objects.create_user(username='cook', role='CHEF', employed_store=self.store)

        def serialize(user, serializer=OrderSerializer):
            return serializer(order, context={'request': SimpleNamespace(user=user)}).data

        self.assertEqual(serialize(self.customer)['allergy_note'], 'Milk')
        self.assertEqual(serialize(self.owner)['allergy_note'], 'Milk')
        self.assertEqual(serialize(chef, KitchenOrderSerializer)['allergy_note'], 'Milk')
        for serializer in (PublicOrderSerializer, DeliveryOrderSerializer,
                           SupportOrderSerializer, MerchantReceiptSerializer):
            self.assertNotIn('allergy_note', serialize(self.owner, serializer))
        for role in ('CUSTOMER', 'SELLER', 'ACCOUNTANT', 'DELIVERY', 'ADMIN', 'CHEF'):
            other = User.objects.create_user(username='other-' + role, role=role)
            if role in ('ACCOUNTANT', 'DELIVERY'):
                other.employed_store_id = self.store.pk
            self.assertNotIn('allergy_note', serialize(other))
        self.assertNotIn('allergy_note', serialize(AnonymousUser()))
        self.assertNotIn('allergy_note', OrderSerializer(order).data)
        update = OrderSerializer(order, data={'allergy_note': 'Eggs'}, partial=True,
                                 context={'request': SimpleNamespace(user=self.customer)})
        self.assertFalse(update.is_valid())
        self.assertIn('allergy_note', update.errors)
        order.state = Order.State.COMPLETED
        self.assertNotIn('allergy_note', serialize(self.owner))
        self.assertNotIn('allergy_note', serialize(chef, KitchenOrderSerializer))
