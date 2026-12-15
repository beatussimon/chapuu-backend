from unittest import skipUnless
from django.db import connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient
from catalog.models import Product
from orders.models import CheckoutRequest, Order
from orders.tests import submit_with_receipt
from payments.models import Payment
from stores.models import Store
from users.models import User


class CheckoutReplayTests(TestCase):
    def test_last_units_cannot_be_sold_twice(self):
        from catalog.models import InventoryStock
        self.item.requires_inventory = True
        self.item.requires_kitchen = False
        self.item.save()
        stock, _ = InventoryStock.objects.update_or_create(product=self.item, defaults={"quantity": 2})
        self.assertEqual(self.submit(2).status_code, 201)
        self.assertEqual(self.submit(2).status_code, 200)
        self.client.credentials(HTTP_IDEMPOTENCY_KEY='43d7a440-e595-4cc1-aac6-7878333a921d')
        self.assertEqual(self.submit(1).status_code, 400)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, 0)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(Payment.objects.count(), 1)

    def setUp(self):
        self.customer = User.objects.create_user(username='replay-buyer')
        self.owner = User.objects.create_user(username='replay-seller', role='SELLER')
        self.store = Store.objects.create(owner=self.owner, name='Test Kitchen')
        self.item = Product.objects.create(name='Tea', store=self.store, price=100)
        self.client = APIClient()
        self.client.force_authenticate(self.customer)
        self.client.credentials(HTTP_IDEMPOTENCY_KEY='10dac2f6-8a57-4ac8-9d89-ea0a926da910')

    def submit(self, count):
        return submit_with_receipt(self.client, reverse('order-list'), {
            'store': self.store.pk, 'fulfillment_mode': 'TAKEAWAY',
            'payment_message': 'TEST-PAYMENT-REFERENCE',
            'items': [{'product': self.item.pk, 'quantity': count}],
        })

    def test_minimal_item_validation_matches_writable_fields(self):
        from orders.serializers import OrderItemSerializer
        regular = OrderItemSerializer()
        checkout = OrderItemSerializer(context={'checkout_id_only': True})
        self.assertEqual(set(checkout.fields), {
            name for name, field in regular.fields.items() if not field.read_only
        })
        for quantity in [0, 1, 999999, 1000000]:
            data = {'product': self.item.pk, 'quantity': quantity, 'unit_price': 0}
            full = OrderItemSerializer(data=data)
            short = OrderItemSerializer(data=data, context={'checkout_id_only': True})
            self.assertEqual(full.is_valid(), short.is_valid())
            self.assertEqual(full.validated_data, short.validated_data)
            self.assertEqual(full.errors, short.errors)

    def test_id_only_checkout_resolves_all_products_in_one_locked_query(self):
        from django.test.utils import CaptureQueriesContext
        products = [self.item] + [
            Product.objects.create(name=str(n), store=self.store, price=100)
            for n in range(5)
        ]
        payload = {
            'store': self.store.pk, 'fulfillment_mode': 'TAKEAWAY',
            'payment_message': 'TEST-PAYMENT-REFERENCE',
            'items': [{'product': p.pk, 'quantity': 1} for p in products],
        }
        url = reverse('order-list') + '?confirmation=id'
        with CaptureQueriesContext(connection) as queries:
            reply = submit_with_receipt(self.client, url, payload)
        self.assertEqual(reply.status_code, 201, reply.data)
        self.assertEqual(set(reply.data), {'id'})
        self.assertEqual(sum('FROM "stores_store"' in q['sql'] for q in queries), 1)
        reads = [q for q in queries if 'FROM "catalog_product"' in q['sql']]
        self.assertEqual(len(reads), 1)
        self.assertEqual(Order.objects.get().total_amount, 600)
        self.assertEqual(Order.objects.get().items.count(), 6)
        self.assertEqual(Payment.objects.get().amount, 600)

    def test_id_confirmation_revalidates_store_after_warmup(self):
        url = reverse('order-list') + '?confirmation=id'
        payload = {'store': self.store.pk, 'fulfillment_mode': 'TAKEAWAY',
                   'payment_message': 'TEST-REFERENCE',
                   'items': [{'product': self.item.pk, 'quantity': 1}]}
        self.assertEqual(submit_with_receipt(self.client, url, payload).status_code, 201)
        self.client.credentials(HTTP_IDEMPOTENCY_KEY='bb216743-6031-4ee3-8e14-4ec204debd58')
        Store.objects.filter(pk=self.store.pk).update(billing_paused=True)
        self.assertEqual(submit_with_receipt(self.client, url, payload).status_code, 400)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(Payment.objects.count(), 1)

    def test_id_only_checkout_rejects_unavailable_and_invalid_products(self):
        hidden = Product.objects.create(name='Hidden', store=self.store, price=100, is_active=False)
        for pk in (hidden.pk, 0, -1, 2**63, hidden.pk + 10000, True):
            with self.subTest(pk=pk):
                reply = submit_with_receipt(self.client, reverse('order-list') + '?confirmation=id', {
                    'store': self.store.pk, 'fulfillment_mode': 'TAKEAWAY',
                    'payment_message': 'TEST-PAYMENT-REFERENCE',
                    'items': [{'product': pk, 'quantity': 1}],
                })
                self.assertEqual(reply.status_code, 400)
                self.assertFalse(CheckoutRequest.objects.exists())
                self.assertFalse(Order.objects.exists())
                self.assertFalse(Payment.objects.exists())

    def test_receipt_io_error_rolls_back_stock_and_allows_same_key_retry(self):
        from unittest.mock import patch
        from catalog.models import InventoryStock
        self.item.requires_inventory = True
        self.item.requires_kitchen = False
        self.item.save()
        stock, _ = InventoryStock.objects.update_or_create(product=self.item, defaults={"quantity": 2})
        with patch("config.receipts.confirm_receipt", side_effect=OSError("private-path")):
            reply = self.submit(1)
        self.assertEqual(reply.status_code, 503)
        self.assertNotIn("private-path", str(reply.data))
        self.assertFalse(Order.objects.exists())
        self.assertFalse(Payment.objects.exists())
        self.assertFalse(CheckoutRequest.objects.exists())
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, 2)
        self.assertEqual(self.submit(1).status_code, 201)
        self.assertEqual(self.submit(1).status_code, 200)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, 1)
        self.assertEqual(Payment.objects.count(), 1)

    def test_late_sellout_rolls_back_new_proof_and_order(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from catalog.models import InventoryStock

        self.item.requires_inventory = True
        self.item.requires_kitchen = False
        self.item.save()
        InventoryStock.objects.update_or_create(product=self.item, defaults={"quantity": 1})
        from unittest.mock import patch
        from django.core.files.storage import FileSystemStorage
        field = Order._meta.get_field("payment_receipt")
        with TemporaryDirectory() as root, patch.object(field, "storage", FileSystemStorage(location=root)):
            self.assertEqual(self.submit(2).status_code, 400)
            self.assertFalse(any(f.is_file() for f in Path(root).rglob("*")))
            self.assertFalse(Order.objects.exists())
            self.assertFalse(CheckoutRequest.objects.exists())
            self.assertFalse(Payment.objects.exists())
            self.assertEqual(self.submit(1).status_code, 201)
            self.assertEqual(self.submit(1).status_code, 200)
            self.assertEqual(sum(f.is_file() for f in Path(root).rglob("*")), 1)

    def test_receipt_storage_flush_and_short_write(self):
        import os
        import tempfile
        from unittest.mock import patch
        from django.core.files.base import ContentFile
        from django.core.files.storage import FileSystemStorage
        from config.receipts import confirm_receipt

        with tempfile.TemporaryDirectory() as root:
            file = Order().payment_receipt
            file.storage = FileSystemStorage(location=root)
            file.save("synthetic.jpg", ContentFile(b"synthetic"), save=False)
            with patch("config.receipts.os.fsync", wraps=os.fsync) as flush:
                confirm_receipt(file, 9)
                self.assertEqual(flush.call_count, 2 if hasattr(os, "O_DIRECTORY") else 1)
            with self.assertRaises(OSError):
                confirm_receipt(file, 10)

    def test_repeat_and_changed_cart(self):
        initial = self.submit(1)
        self.assertEqual(initial.status_code, 201, initial.data)
        repeat = self.submit(1)
        self.assertEqual(repeat.status_code, 200, repeat.data)
        self.assertEqual(initial.data['id'], repeat.data['id'])
        self.assertEqual(self.submit(2).status_code, 409)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(initial.data['payment_receipt'], f"/api/orders/{initial.data['public_id']}/proof/")

    def test_failed_validation_does_not_reserve_key(self):
        self.assertEqual(self.submit(0).status_code, 400)
        self.assertFalse(CheckoutRequest.objects.exists())
        self.assertEqual(self.submit(2).status_code, 201)

    def test_key_is_scoped_to_customer(self):
        self.assertEqual(self.submit(1).status_code, 201)
        self.client.force_authenticate(User.objects.create_user(username='replay-second'))
        self.assertEqual(self.submit(1).status_code, 201)
        self.assertEqual(Order.objects.count(), 2)


    def test_private_receipt(self):
        import tempfile
        from django.test import override_settings
        with tempfile.TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            result = self.submit(1)
            order = Order.objects.get(pk=result.data['id'])
            from django.core.files.base import ContentFile
            order.payment_receipt.save('test.gif', ContentFile(b'GIF89a'))
            url = result.data['payment_receipt']
            for user in [self.customer, self.owner]:
                self.client.force_authenticate(user)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Cache-Control'], 'private, no-store')
                # Django's test client closes a streaming response on exhaustion.
                self.assertEqual(b''.join(response.streaming_content), b'GIF89a')
            self.assertEqual(self.client.get(order.payment_receipt.url).status_code, 404)

    def test_minimal_confirmation_records_one_transition(self):
        from orders.models import OrderEventLog
        payload = {
            'store': self.store.pk, 'fulfillment_mode': 'TAKEAWAY',
            'payment_message': 'TEST-PAYMENT-REFERENCE',
            'items': [{'product': self.item.pk, 'quantity': 1}],
        }
        path = reverse('order-list') + '?confirmation=id'
        with self.captureOnCommitCallbacks(execute=True):
            created = submit_with_receipt(self.client, path, payload)
        replay = submit_with_receipt(self.client, path, payload)
        order = Order.objects.get()
        self.assertEqual(created.data, {'id': order.pk})
        self.assertEqual(replay.data, created.data)
        self.assertEqual((created.status_code, replay.status_code), (201, 200))
        self.assertEqual(order.state, Order.State.AWAITING_PAYMENT)
        event = OrderEventLog.objects.get(order=order)
        self.assertEqual((event.previous_state, event.new_state), (Order.State.CREATED, order.state))
        self.assertEqual(Payment.objects.get().order_id, order.pk)

    def test_payment_failure_rolls_back_stock_order_and_claim(self):
        from unittest.mock import patch
        from catalog.models import InventoryStock
        self.item.requires_inventory = True
        self.item.requires_kitchen = False
        self.item.save()
        stock, _ = InventoryStock.objects.update_or_create(product=self.item, defaults={'quantity': 1})
        with patch.object(Payment.objects, 'create', side_effect=RuntimeError('payment failed')):
            with self.assertRaisesRegex(RuntimeError, 'payment failed'):
                self.submit(1)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, 1)
        self.assertFalse(CheckoutRequest.objects.exists())
        self.assertFalse(Order.objects.exists())
        self.assertEqual(self.submit(1).status_code, 201)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, 0)
        self.assertEqual(Payment.objects.count(), 1)


@skipUnless(connection.vendor == 'postgresql', 'PostgreSQL checkout claim')
class ConcurrentClaimTests(TransactionTestCase):
    def test_concurrent_attempts_observe_one_committed_claim(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from uuid import uuid4
        from orders.checkout import _claim_checkout

        customer = User.objects.create_user(username='concurrent-buyer')
        key = uuid4()
        gate = Barrier(2)

        def submit():
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                    gate.wait(timeout=10)
                    record, fresh = _claim_checkout(customer, key, 'a' * 64)
                    return record.pk, fresh
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(submit) for _ in range(2)]
            outcomes = [attempt.result(timeout=20) for attempt in attempts]
        claim = CheckoutRequest.objects.get()
        self.assertCountEqual(outcomes, [(claim.pk, True), (claim.pk, False)])
