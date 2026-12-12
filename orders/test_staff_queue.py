from rest_framework.test import APITestCase
from users.models import User
from stores.models import Store
from orders.models import Order, OrderEventLog


class TeamQueueTests(APITestCase):
    def setUp(self):
        owner = User.objects.create_user(username='merchant', role='SELLER')
        self.store = Store.objects.create(owner=owner, name='Market')
        self.worker = User.objects.create_user(username='staff', role='DELIVERY', employed_store=self.store)
        self.client.force_authenticate(self.worker)
        self.orders = {}
        for state in ('AWAITING_PAYMENT', 'PREPARING', 'READY', 'OUT_FOR_DELIVERY', 'COMPLETED'):
            order = Order.objects.create(store=self.store, state=state, fulfillment_mode='DELIVERY', total_amount=1500)
            self.orders[state] = order.pk
            OrderEventLog.objects.create(order=order, new_state=state)
        pickup = Order.objects.create(store=self.store, state='READY', fulfillment_mode='PICKUP', total_amount=450)
        self.orders['PICKUP'] = pickup.pk
        OrderEventLog.objects.create(order=pickup, new_state='READY')
        Order.objects.create(store=Store.objects.create(owner=owner, name='Other'), state='READY',
                             fulfillment_mode='DELIVERY', total_amount=900)

    def test_driver_queue(self):
        self.check_queue(['READY', 'OUT_FOR_DELIVERY'])
        order = self.client.get('/api/orders/?no_pagination=true').data[0]
        self.assertNotIn('delivery_code', order)
        self.assertNotIn('payment_receipt', order)
        self.assertNotIn('review_details', order)
        self.assertEqual(self.client.get('/api/orders/?history=true').data['count'], 0)

    def check_queue(self, states):
        expected = [self.orders[state] for state in states]
        rows = self.client.get('/api/orders/?no_pagination=true').data
        self.assertCountEqual([row['id'] for row in rows], expected)
        inbox = self.client.get('/api/notices/inbox/').data
        self.assertCountEqual([event['order_id'] for event in inbox['events']], expected)

    def test_accounting(self):
        self.worker.role = 'ACCOUNTANT'
        self.check_queue(['AWAITING_PAYMENT'])

    def test_preparation(self):
        self.worker.role = 'CHEF'
        self.check_queue(['PREPARING', 'PICKUP'])

    def test_unassigned_queue(self):
        self.worker.employed_store = None
        self.check_queue([])


    def test_seller_workspace_and_customer_history_are_separate(self):
        seller = self.store.owner
        customer = User.objects.create_user(username='shopper')
        completed = Order.objects.get(pk=self.orders['COMPLETED'])
        completed.customer = customer
        completed.save()
        self.client.force_authenticate(seller)
        self.assertEqual(self.client.get('/api/orders/?history=true').data['count'], 0)
        self.assertEqual(self.client.get(f'/api/orders/{completed.pk}/').status_code, 403)
        self.assertEqual(self.client.get(f'/api/orders/{completed.pk}/merchant_receipt/').status_code, 403)
        queue = self.client.get('/api/orders/?no_pagination=true').data
        self.assertNotIn(completed.pk, [row['id'] for row in queue])
        events = self.client.get('/api/notices/inbox/').data['events']
        self.assertNotIn(completed.pk, [row['order_id'] for row in events])
        sale = Order.objects.create(store=self.store, state='COMPLETED', is_instant_payment=True,
                                    fulfillment_mode='PICKUP', total_amount=600)
        sales = self.client.get('/api/orders/?pos_sales=true&no_pagination=true').data
        self.assertEqual([row['id'] for row in sales], [sale.pk])
        receipt = self.client.get(f'/api/orders/{sale.pk}/merchant_receipt/')
        self.assertEqual(receipt.status_code, 200)
        self.assertEqual(receipt.data['id'], sale.pk)
        self.assertNotIn('delivery_code', receipt.data)
        self.assertNotIn('payment_receipt', receipt.data)
        self.client.force_authenticate(customer)
        self.assertEqual(self.client.get('/api/orders/?history=true').data['count'], 1)
        self.assertEqual(self.client.get(f'/api/orders/{completed.pk}/').data['id'], completed.pk)

    def test_support_and_onboarding_inboxes(self):
        from stores.models import Notice
        for role in ('ADMIN', 'SUPERUSER', 'CHAPUUSTAFF'):
            user = User.objects.create_user(username=role.lower(), role=role)
            self.client.force_authenticate(user)
            notice = Notice.objects.create(created_by=self.store.owner, target_user=user,
                                           title=role, message='Personal')
            Notice.objects.create(created_by=self.store.owner, target_user=self.worker,
                                  title='Other recipient', message='Private')
            Order.objects.filter(pk=self.orders['READY']).update(customer=user, is_locked=True)
            inbox = self.client.get('/api/notices/inbox/').data
            self.assertEqual([item['id'] for item in inbox['notices']], [notice.pk])
            self.assertEqual(list(inbox['events']), [])
            if role != 'CHAPUUSTAFF':
                self.assertEqual(self.client.get('/api/orders/?history=true').data['count'], 0)
                cases = self.client.get('/api/orders/?is_locked=true').data['results']
                self.assertEqual([case['id'] for case in cases], [self.orders['READY']])
                self.assertNotIn('delivery_code', cases[0])
                self.assertNotIn('payment_receipt', cases[0])

    def test_branch_notifications_follow_current_assignment(self):
        from stores.models import Notice
        self.client.force_authenticate(self.worker)
        notice = Notice.objects.create(store=self.store, created_by=self.store.owner,
                                       target_user=self.worker, title='Assignment', message='Delivery')
        url = f'/api/notices/{notice.pk}/'
        self.assertEqual(self.client.get(url).status_code, 200)
        self.worker.employed_store = None
        self.worker.save(update_fields=['employed_store'])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertFalse(self.client.get('/api/notices/inbox/').data['notices'])

    def test_paused_store_has_no_active_staff_queue(self):
        self.store.billing_paused = True
        self.store.save(update_fields=['billing_paused'])
        self.check_queue([])
