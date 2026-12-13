from datetime import timedelta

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
