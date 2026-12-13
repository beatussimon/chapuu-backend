from rest_framework.test import APITestCase

from orders.models import Order
from stores.models import Store
from users.models import User


class CustomerTrackerTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='vendor', role='SELLER')
        self.store = Store.objects.create(owner=self.owner, name='Market')
        self.customer = User.objects.create_user(username='buyer', role='CUSTOMER')
        self.client.force_authenticate(self.customer)

    def order(self, state, buyer=None):
        return Order.objects.create(store=self.store, customer=buyer or self.customer,
                                    fulfillment_mode='TAKEAWAY', total_amount=500, state=state)

    def inbox(self):
        response = self.client.get('/api/notices/inbox/')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_only_current_customer_and_active_orders(self):
        other = User.objects.create_user(username='other', role='CUSTOMER')
        self.order('READY', other)
        for state in ['COMPLETED', 'REFUNDED', 'CANCELLED', 'EXPIRED']:
            self.order(state)
        self.assertFalse(self.inbox()['has_live_order'])
        order = self.order('PREPARING')
        data = self.inbox()
        self.assertTrue(data['has_live_order'])
        self.assertEqual(data['live_orders'], [
            dict(id=order.pk, public_id=str(order.public_id), code=order.code, state='PREPARING', fulfillment_mode='TAKEAWAY',
                 scheduled_time=None, store_name='Market', store_is_business=False)
        ])
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.inbox()['live_orders'], [])

    def test_summary_is_bounded_and_query_count_is_constant(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.order('READY')
        self.inbox()
        with CaptureQueriesContext(connection) as queries:
            self.inbox()
        ids = [self.order('QUEUED').pk for _ in range(8)]
        with self.assertNumQueries(len(queries)):
            data = self.inbox()
        self.assertEqual([order['id'] for order in data['live_orders']], ids[::-1][:6])
        self.assertTrue(data['more_live_orders'])
