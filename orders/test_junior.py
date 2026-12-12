from django.test import TestCase
from users.models import User
from stores.models import Store
from orders.models import Order
from rest_framework.test import APIClient
from django.urls import reverse

class OrderVisibilityTest(TestCase):
    def test_seller_ownership_and_assigned_accountant_visibility(self):
        # Setup
        seller1 = User.objects.create_user(username='seller1', password='pw', role='SELLER')
        store1 = Store.objects.create(name='Main Store', owner=seller1)
        
        seller2 = User.objects.create_user(username='seller2', password='pw', role='SELLER')
        store2 = Store.objects.create(name='JUICE TAMU', owner=seller2)
        
        junior = User.objects.create_user(username='junior', password='pw', role='CUSTOMER')
        
        order28 = Order.objects.create(
            store=store2, customer=junior, total_amount=100.0, 
            state=Order.State.AWAITING_PAYMENT, fulfillment_mode='TAKEAWAY'
        )
        
        # Test if seller2 sees it
        client = APIClient()
        client.force_authenticate(user=seller2)
        res = client.get(reverse('order-list') + '?no_pagination=true&exclude_inactive=true&store=' + str(store2.id))
        
        self.assertEqual(res.status_code, 200)
        self.assertEqual([row['id'] for row in res.data], [order28.pk])

        # The seller workspace follows ownership. Staff assignments apply only to staff roles.
        seller1.employed_store = store2
        seller1.save()
        client.force_authenticate(user=seller1)
        url = reverse('order-list') + '?no_pagination=true&exclude_inactive=true&store=' + str(store2.id)
        self.assertEqual(client.get(url).data, [])
        seller1.role = 'ACCOUNTANT'
        seller1.save()
        assigned = client.get(url)
        self.assertEqual(assigned.status_code, 200)
        self.assertEqual([row['id'] for row in assigned.data], [order28.pk])
