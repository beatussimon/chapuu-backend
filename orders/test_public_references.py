from datetime import datetime, timezone
from uuid import UUID

from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from catalog.models import Product
from orders.codes import order_code, code_filter
from orders.models import Order
from orders.tests import submit_with_receipt
from stores.models import Store, Table
from users.models import User


class CodeTests(SimpleTestCase):
    def test_round_trip_at_midnight_and_rollover(self):
        stamp = datetime(2026, 12, 12, 21, tzinfo=timezone.utc)
        for pk in (1, 15, 99999, 100000, 100001, 999999, 1000000, 2**63 - 1):
            code = order_code(pk, stamp)
            self.assertTrue(code.startswith("CHP-13DEC26-"))
            self.assertEqual(len(code.split("-")[-1]), max(5, len(str(pk))))
            self.assertEqual(code_filter("#" + code.lower())["pk"], pk)
        self.assertEqual(len({order_code(n, stamp) for n in range(1, 100002)}), 100001)
        for bad in ["CHP-31FEB24-84920", "CHP-13abc26-12345", "CHP-13DEC26-000000"]:
            self.assertIsNone(code_filter(bad))


class PublicReferenceTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.seller = User.objects.create_user(username="owner", role="SELLER")
        self.store = Store.objects.create(name="Market - Ubungo", owner=self.seller)
        self.item = Product.objects.create(name="Tea", price=100, store=self.store)
        self.buyer = User.objects.create_user(username="buyer")

    def test_store_links_and_aliases_survive_renaming(self):
        other = Store.objects.create(name=self.store.name, owner=self.seller)
        self.assertEqual(self.store.handle, "market-ubungo")
        self.assertNotEqual(self.store.handle, other.handle)
        url = f"/api/stores/{self.store.public_id}/"
        self.api.force_authenticate(self.buyer)
        self.assertEqual(self.api.patch(url, {"handle": "other"}).status_code, 403)
        self.api.force_authenticate(self.seller)
        self.assertEqual(self.api.patch(url, {"handle": "../bad"}).status_code, 400)
        self.assertEqual(self.api.patch(url, {"handle": "@Tea_House"}).status_code, 200)
        self.assertEqual(self.api.patch(f"/api/stores/{other.pk}/", {"handle": self.store.handle}).status_code, 400)
        self.api.force_authenticate(None)
        for key in [str(self.store.pk), str(self.store.public_id), "@market-ubungo", "@TEA_HOUSE"]:
            r = self.api.get(f"/api/stores/{key}/")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.data["handle"], "tea_house")
            self.assertEqual(r.data["id"], self.store.pk)
        table = Table.objects.create(store=self.store, number="A1", capacity=2)
        self.assertEqual(str(self.api.get(url+"tables/").data[0]["public_id"]), str(table.public_id))
        Store.objects.filter(pk=self.store.pk).update(is_active=False)
        self.assertEqual(self.api.get("/api/stores/@market-ubungo/").status_code, 404)

    def test_checkout_uuid_and_replay_and_scope(self):
        self.api.force_authenticate(self.buyer)
        self.api.credentials(HTTP_IDEMPOTENCY_KEY="10dac2f6-8a57-4ac8-9d89-ea0a926da910")
        def submit():
            return submit_with_receipt(self.api, "/api/orders/?confirmation=uuid", {
                "store": self.store.pk, "fulfillment_mode": "TAKEAWAY",
                "payment_message":"TEST-PAYMENT-REFERENCE",
                "items": [{"product": self.item.pk, "quantity": 1}],
            })
        new = submit()
        replay = submit()
        self.assertEqual((new.status_code, replay.status_code), (201, 200))
        self.assertEqual(new.data, replay.data)
        order = Order.objects.get()
        self.assertEqual(UUID(new.data["id"]), order.public_id)
        self.assertEqual(new.data["code"], order.code)
        link = f"/api/orders/{order.public_id}/"
        self.assertEqual(self.api.get(link).data["code"], order.code)
        self.assertEqual(self.api.get(f"/api/orders/{order.pk}/").data["public_id"], str(order.public_id))
        self.assertEqual(self.api.get("/api/orders/", {"search": order.code}).data["count"], 1)
        self.api.force_authenticate(User.objects.create_user(username="someone"))
        self.assertEqual(self.api.get(link).status_code, 404)
        self.assertEqual(self.api.get("/api/orders/", {"search": order.code}).data["count"], 0)
