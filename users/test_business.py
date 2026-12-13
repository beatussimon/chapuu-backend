from datetime import datetime, timedelta

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from orders.models import Order
from stores.models import Store
from .models import User


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class BusinessTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create(username='owner', role='SELLER', is_business=True)
        self.other = User.objects.create(username='other', role='SELLER')
        self.a = Store.objects.create(owner=self.owner, name='North', location='A')
        self.b = Store.objects.create(owner=self.owner, name='South', location='B')
        self.c = Store.objects.create(owner=self.other, name='West', location='C')
        self.manager = User.objects.create(username='manager', role='CHEF', employed_store=self.a,
                                           branch_admin_for=self.a)
        self.team = User.objects.create(username='team', role='DELIVERY', employed_store=self.a)
        self.remote = User.objects.create(username='remote', role='ACCOUNTANT', employed_store=self.b)
        self.client.force_authenticate(self.owner)

    def change(self, store, action, member=None, **kwargs):
        response = self.client.post(f'/api/business/{store.pk}/', {
            'action': action, 'member': member.pk if member else None, **kwargs,
        }, format='json')
        return response.status_code

    def test_admin_only_upgrade(self):
        url = f'/api/users/{self.other.pk}/upgrade-business/'
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.patch('/api/auth/users/me/', {'is_business': True, 'branch_admin_for': self.c.pk})
        self.other.refresh_from_db()
        self.assertFalse(self.other.is_business)
        self.assertIsNone(self.other.branch_admin_for)
        self.assertEqual(self.client.get('/api/business/').status_code, 403)
        self.client.force_authenticate(User.objects.create(username='admin', role='ADMIN'))
        self.assertEqual(self.client.post(url).status_code, 400)
        self.assertEqual(self.client.post(f'/api/users/{self.team.pk}/upgrade-business/').status_code, 400)
        self.other.refresh_from_db()
        self.assertEqual(self.other.role, 'SELLER')
        self.assertFalse(self.other.is_business)

    def test_new_branch_is_owned_and_closed(self):
        data = {'name': 'East', 'location': 'D', 'owner': self.other.pk, 'is_open': True}
        response = self.client.post('/api/business/', data)
        self.assertEqual(response.status_code, 201)
        new = Store.objects.get(pk=response.data['id'])
        self.assertFalse(new.is_open)
        self.assertEqual(new.kitchen_settings.store_id, new.pk)
        self.assertEqual(new.owner, self.owner)
        self.assertEqual(self.client.post('/api/business/', data).status_code, 400)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post('/api/business/', data).status_code, 403)
        self.assertEqual(self.client.post('/api/stores/', data).status_code, 403)
        self.assertEqual(self.client.patch(f'/api/stores/{new.pk}/', {'owner': self.other.pk}).status_code, 403)
        self.assertEqual(self.client.delete(f'/api/stores/{new.pk}/').status_code, 403)

    def test_totals_by_location_and_period(self):
        for store, total in [(self.a, 150), (self.b, 250), (self.c, 300)]:
            Order.objects.create(store=store, total_amount=total, state='COMPLETED')
        Order.objects.create(store=self.b, total_amount=500, state='CANCELLED')
        old = Order.objects.create(store=self.a, total_amount=750, state='COMPLETED')
        Order.objects.filter(pk=old.pk).update(created_at=timezone.now()-timedelta(days=9))
        scoped = self.client.get('/api/analytics/seller/', {'store': self.b.pk})
        self.assertEqual(scoped.data['kpi']['total_orders'], 2)
        self.assertEqual(self.client.get('/api/analytics/seller/', {'store': self.c.pk}).data['kpi']['total_orders'], 0)
        summary = self.client.get('/api/business/?days=7').data
        self.assertEqual(summary['totals'], {'orders': 3, 'completed': 2, 'sales': 400, 'staff': 3})
        self.assertEqual(summary['stores'][0]['sales'], 150)
        self.assertEqual(self.client.get('/api/business/?days=30').data['totals']['sales'], 1150)
        self.assertEqual(self.client.get('/api/business/?days=1').status_code, 400)
        self.client.force_authenticate(self.manager)
        self.assertEqual(self.client.get('/api/business/?days=7').data['totals']['sales'], 150)

    def test_location_filter_scopes_owner_metrics_and_preserves_choices(self):
        from billing.models import CommissionLedgerEntry

        for store, amount, mode in [(self.a, 500, 'DELIVERY'), (self.b, 300, 'PICKUP'), (self.c, 800, 'PICKUP')]:
            order = Order.objects.create(store=store, total_amount=amount, state='COMPLETED', fulfillment_mode=mode)
            CommissionLedgerEntry.objects.create(store=store, order=order, order_amount=amount, commission_amount=amount // 50)
        Order.objects.create(store=self.b, total_amount=100, state='CANCELLED')
        old = Order.objects.create(store=self.b, total_amount=700, state='COMPLETED', fulfillment_mode='DELIVERY')
        Order.objects.filter(pk=old.pk).update(created_at=timezone.now()-timedelta(days=9))

        def fetch(store, days=7):
            return self.client.get('/api/business/', {'location': str(store.public_id), 'days': days})

        data = fetch(self.b).data
        self.assertEqual([s['id'] for s in data['stores']], [self.b.id])
        self.assertEqual({s['public_id'] for s in data['locations']}, {self.a.public_id, self.b.public_id})
        self.assertEqual(data['totals'], {'sales': 300, 'orders': 2, 'completed': 1, 'staff': 1})
        self.assertEqual(data['kpi']['total_commission'], 6)
        self.assertEqual(data['kpi']['net_revenue'], 294)
        self.assertEqual(data['kpi']['completion_rate'], 50)
        self.assertEqual(data['fulfillment_breakdown'], [{'fulfillment_mode': 'PICKUP', 'count': 1}])
        self.assertEqual(sum(p['orders'] for p in data['trend']), 2)
        self.assertEqual(sum(p['net_revenue'] for p in data['revenue_by_period']), 294)
        self.assertEqual(fetch(self.b, 30).data['totals']['sales'], 1000)
        self.assertEqual(self.client.get('/api/business/?days=7').data['totals']['sales'], 800)
        self.assertEqual(fetch(self.c).status_code, 400)
        self.assertEqual(self.client.get('/api/business/?location=invalid').status_code, 400)
        self.client.force_authenticate(self.manager)
        self.assertEqual(fetch(self.b).status_code, 403)
        self.assertEqual([s['id'] for s in self.client.get('/api/business/').data['stores']], [self.a.id])

    def test_owner_overview_uses_posted_fees_and_completed_fulfillment(self):
        from billing.models import CommissionLedgerEntry

        for store, mode, amount, fee in [
            (self.a, 'DINE_IN', 100, 7), (self.b, 'PICKUP', 300, 6),
            (self.b, 'PICKUP', 200, 0), (self.c, 'DELIVERY', 500, 35),
        ]:
            order = Order.objects.create(store=store, total_amount=amount, state='COMPLETED', fulfillment_mode=mode)
            CommissionLedgerEntry.objects.create(store=store, order=order, order_amount=amount, commission_amount=fee)
        Order.objects.create(store=self.a, total_amount=800, state='CANCELLED', fulfillment_mode='DELIVERY')
        data = self.client.get('/api/business/?days=7').data
        self.assertEqual(data['kpi'], {
            'total_revenue': 600, 'total_commission': 13, 'net_revenue': 587,
            'total_orders': 4, 'completed_orders': 3, 'cancelled_orders': 1,
            'avg_order_value': 200, 'completion_rate': 75,
        })
        self.assertEqual(sum(p['net_revenue'] for p in data['revenue_by_period']), 587)
        self.assertEqual(data['fulfillment_breakdown'], [
            {'fulfillment_mode': 'PICKUP', 'count': 2}, {'fulfillment_mode': 'DINE_IN', 'count': 1}])
        self.client.force_authenticate(self.manager)
        branch = self.client.get('/api/business/?days=7').data
        self.assertNotIn('kpi', branch)
        self.assertNotIn('revenue_by_period', branch)
        self.assertEqual(branch['fulfillment_breakdown'], [{'fulfillment_mode': 'DINE_IN', 'count': 1}])

    def test_owner_overview_handles_fee_only_and_empty_periods(self):
        from billing.models import CommissionLedgerEntry

        order = Order.objects.create(store=self.a, total_amount=100, state='COMPLETED')
        entry = CommissionLedgerEntry.objects.create(store=self.a, order=order, order_amount=100, commission_amount=7)
        CommissionLedgerEntry.objects.filter(pk=entry.pk).update(created_at=datetime.fromisoformat('2024-03-01T21:00:00Z'))
        def day(date):
            return self.client.get('/api/business/', {'from': date, 'to': date}).data
        empty = day('2024-03-01')
        self.assertTrue(all(value == 0 for value in empty['kpi'].values()))
        self.assertEqual(empty['fulfillment_breakdown'], [])
        fees = day('2024-03-02')
        self.assertEqual(fees['kpi']['net_revenue'], -7)
        self.assertEqual(fees['revenue_by_period'][0]['net_revenue'], -7)
        self.assertEqual(fees['revenue_by_period'][1]['net_revenue'], 0)

    def test_location_charts_use_inclusive_tanzania_dates_and_branch_scope(self):
        for store, state, instant in [
            (self.a, 'COMPLETED', '2024-02-28T20:59:59Z'),
            (self.a, 'COMPLETED', '2024-02-28T21:00:00Z'),
            (self.b, 'CANCELLED', '2024-02-29T20:59:59Z'),
            (self.b, 'COMPLETED', '2024-02-29T21:00:00Z'),
            (self.c, 'COMPLETED', '2024-02-29T10:00:00Z'),
        ]:
            order = Order.objects.create(store=store, state=state, total_amount=1200)
            Order.objects.filter(pk=order.pk).update(created_at=datetime.fromisoformat(instant))

        day = {'from': '2024-02-29', 'to': '2024-02-29'}
        report = self.client.get('/api/business/', day).data
        self.assertEqual(report['totals'], {'orders': 2, 'completed': 1, 'sales': 1200, 'staff': 3})
        self.assertEqual(report['interval'], 'hour')
        self.assertEqual(len(report['trend']), 24)
        self.assertEqual(report['trend'][0], {'at': '2024-02-29T00:00:00+03:00', 'orders': 1, 'sales': 1200})
        self.assertEqual(report['trend'][1]['orders'], 0)
        self.assertEqual(report['trend'][-1]['orders'], 1)
        self.assertEqual(report['trend'][-1]['sales'], 0)
        self.assertEqual({s['state']: s['count'] for s in report['statuses']}, {'COMPLETED': 1, 'CANCELLED': 1})
        self.client.force_authenticate(self.manager)
        report = self.client.get('/api/business/', day).data
        self.assertEqual(report['statuses'], [{'state': 'COMPLETED', 'label': 'Completed', 'count': 1}])
        self.assertEqual(sum(p['orders'] for p in report['trend']), 1)
        self.assertNotIn('trend', report['stores'][0])

    def test_branch_curves_reconcile_to_scoped_totals(self):
        for store, state, amount, day in [
            (self.a, 'COMPLETED', 150, 1), (self.a, 'CANCELLED', 500, 1),
            (self.b, 'COMPLETED', 230, 1), (self.b, 'COMPLETED', 120, 3),
            (self.c, 'COMPLETED', 800, 3),
        ]:
            order = Order.objects.create(store=store, state=state, total_amount=amount)
            Order.objects.filter(pk=order.pk).update(created_at=datetime.fromisoformat(f'2024-04-0{day}T07:00:00Z'))

        for end, unit in [('2024-04-01', 'hour'), ('2024-04-03', 'day'), ('2024-12-31', 'month')]:
            report = self.client.get('/api/business/', {'from': '2024-04-01', 'to': end}).json()
            self.assertEqual(report['interval'], unit)
            stores = report['stores']
            self.assertEqual([s['name'] for s in stores], ['North', 'South'])
            self.assertEqual(next(iter(stores[0]['trend'].values())), {'orders': 2, 'sales': 150})
            for key in ('orders', 'sales'):
                for point in report['trend']:
                    combined = sum(s['trend'].get(point['at'], {}).get(key, 0) for s in stores)
                    self.assertEqual(combined, point[key])
                for store in stores:
                    self.assertEqual(sum(p[key] for p in store['trend'].values()), store[key])
            if unit == 'day':
                self.assertTrue(all(report['trend'][1]['at'] not in s['trend'] for s in stores))
                self.assertEqual(report['totals']['sales'], 500)

    def test_empty_periods_and_range_validation(self):
        for end, interval, size in [('2024-01-03', 'day', 3), ('2024-12-31', 'month', 12)]:
            report = self.client.get('/api/business/', {'from': '2024-01-01', 'to': end}).data
            self.assertEqual(report['interval'], interval)
            self.assertEqual(len(report['trend']), size)
            self.assertEqual(report['statuses'], [])
            self.assertTrue(all(p['orders'] == p['sales'] == 0 for p in report['trend']))
        for params in [{'from': '2024-01-01'}, {'to': '2024-02-02'},
                       {'from': '2024-02-02', 'to': '2024-01-01'},
                       {'from': '2024-02-30', 'to': '2024-03-01'}]:
            self.assertEqual(self.client.get('/api/business/', params).status_code, 400)

    def test_switching_store_scopes_tools(self):
        self.assertEqual(self.client.get('/api/stores/my_store/', {'store': self.b.pk}).data['id'], self.b.pk)
        self.assertEqual(self.client.get('/api/stores/my_store/', {'store': self.c.pk}).status_code, 404)
        self.assertEqual(self.client.get('/api/stores/my_store/?store=bogus').status_code, 400)
        staff = self.client.get('/api/staff/', {'store': self.b.pk}).data['results']
        self.assertEqual([person['id'] for person in staff], [self.remote.pk])
        self.assertEqual(self.change(self.c, 'close'), 404)
        self.assertEqual(self.change(self.a, 'grant', self.remote), 404)

    def test_manager_is_scoped_to_one_location(self):
        self.client.force_authenticate(self.manager)
        self.assertEqual(self.change(self.b, 'close'), 404)
        self.assertEqual(self.change(self.a, 'close'), 200)
        self.assertEqual(self.change(self.a, 'grant', self.team), 403)
        self.assertEqual(self.change(self.a, 'suspend', self.remote), 404)
        self.assertEqual(self.change(self.a, 'suspend', self.manager), 403)
        self.assertEqual(self.change(self.a, 'suspend', self.team), 204)
        self.assertEqual(self.change(self.a, 'reactivate', self.team), 403)
        self.assertEqual(self.change(self.a, 'hire', role='ADMIN', username='no', password='dummy-123'), 400)
        self.assertEqual(self.change(self.a, 'hire', role='CHEF', username='yes', password='dummy-123',
                                     employed_store=self.b.pk, branch_admin_for=self.b.pk), 204)
        hire = User.objects.get(username='yes')
        self.assertEqual(hire.employed_store, self.a)
        self.assertIsNone(hire.branch_admin_for)
        self.assertEqual(self.client.get('/api/staff/').status_code, 403)
        self.assertEqual(self.client.patch(f'/api/stores/{self.a.pk}/', {'name': 'X'}).status_code, 403)

    def test_revocation_suspension_and_transfer(self):
        self.assertEqual(self.change(self.a, 'revoke', self.manager), 204)
        self.manager.refresh_from_db()
        self.client.force_authenticate(self.manager)
        self.assertEqual(self.change(self.a, 'open'), 403)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.change(self.a, 'grant', self.team), 204)
        self.assertEqual(self.change(self.a, 'suspend', self.team), 204)
        self.assertEqual(self.change(self.a, 'reactivate', self.team), 204)
        self.team.refresh_from_db()
        self.assertIsNone(self.team.branch_admin_for)
        self.assertEqual(self.change(self.a, 'grant', self.team), 204)
        self.team.refresh_from_db()
        self.team.employed_store = self.b
        self.team.save(update_fields=['employed_store'])
        self.team.refresh_from_db()
        self.assertIsNone(self.team.branch_admin_for)

    def test_mixed_rates_use_actual_gross_in_monthly_preview(self):
        from billing.models import CommissionLedgerEntry
        for store, sales, rate in [(self.a, 100, 7), (self.b, 300, 2), (self.c, 250, 2)]:
            order = Order.objects.create(store=store, total_amount=sales)
            CommissionLedgerEntry.objects.create(
                store=store, order=order, order_amount=sales, commission_rate=rate,
                commission_amount=sales * rate / 100,
            )
        preview = self.client.get('/api/billing/invoices/current_month_preview/').data
        self.assertEqual(preview['order_count'], 2)
        self.assertEqual(preview['total_order_amount'], 400)
        self.assertEqual(preview['accrued_commission'], 13)

    def test_admin_transfer_requires_upgrade_and_clears_grants(self):
        self.client.force_authenticate(User.objects.create(username='platform', role='ADMIN'))
        target = f'/api/stores/{self.a.pk}/'
        self.assertEqual(self.client.patch(target, {'owner': self.other.pk}).status_code, 400)
        self.other.is_business = True
        self.other.save(update_fields=['is_business'])
        self.assertEqual(self.client.patch(target, {'owner': self.other.pk}).status_code, 200)
        self.manager.refresh_from_db()
        self.assertIsNone(self.manager.branch_admin_for)
        self.a.refresh_from_db()
        self.assertEqual(self.a.owner, self.other)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.change(self.a, 'close'), 404)
