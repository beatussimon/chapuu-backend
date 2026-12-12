from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework import status
from decimal import Decimal
from django.utils import timezone
from datetime import timedelta
from users.models import User
from stores.models import Store, KitchenSettings
from catalog.models import Product
from orders.models import Order, OrderItem
from billing.models import CommissionLedgerEntry, CommissionPayment, MonthlyInvoice
from payments.models import Payment, Refund
from orders.services import OrderStateMachine

class BillingAndVerificationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        # Admin / Seller setup
        self.seller = User.objects.create_user(
            username='seller', password='password123', role='SELLER'
        )
        self.store = Store.objects.create(
            name='Test Rest',
            owner=self.seller,
            store_type='RESTAURANT'
        )
        # Create KitchenSettings
        self.kitchen_settings = KitchenSettings.objects.create(
            store=self.store,
            max_concurrent_prep_slots=5,
            default_prep_time_minutes=20
        )
        # Customer setup
        self.customer = User.objects.create_user(
            username='customer', password='password123', role='CUSTOMER'
        )
        self.client.force_authenticate(user=self.customer)
        
        self.product = Product.objects.create(
            name='Expensive Burger',
            price=Decimal('15.50'),
            store=self.store,
            estimated_prep_time_minutes=15
        )

    def test_price_tampering_prevention(self):
        """
        Verify that OrderSerializer ignores user-submitted item prices and snapshots
        the database catalog price instead.
        """
        url = reverse('order-list')
        payload = {
            'store': self.store.id,
            'fulfillment_mode': 'DELIVERY',
            'delivery_latitude': Decimal('-6.1731'),
            'delivery_longitude': Decimal('35.7419'),
            'payment_message': 'MPESA-TX-999',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': 2,
                    'unit_price': Decimal('5.00')  # Tampered price
                }
            ]
        }
        from orders.tests import submit_with_receipt
        response = submit_with_receipt(self.client, url, payload)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        
        # Verify order total and items are priced at 15.50, not 5.00
        order = Order.objects.get(id=response.data['id'])
        self.assertEqual(order.total_amount, Decimal('31.00')) # 15.50 * 2
        item = order.items.first()
        self.assertEqual(item.unit_price, Decimal('15.50'))

    def test_handoff_verification_flow(self):
        """
        Verify 6-digit confirmation codes for delivery orders:
        - Generated on OUT_FOR_DELIVERY
        - Direct completion blocked without code verification
        - Attempt tracking and lockout
        - Successful completion with correct code
        """
        # Create order
        order = Order.objects.create(
            store=self.store,
            customer=self.customer,
            fulfillment_mode='DELIVERY',
            total_amount=Decimal('100.00'),
            state=Order.State.PAID
        )
        
        # Advance through states: PAID -> QUEUED -> PREPARING -> READY -> OUT_FOR_DELIVERY
        OrderStateMachine.transition_order(order, Order.State.QUEUED)
        OrderStateMachine.transition_order(order, Order.State.PREPARING)
        OrderStateMachine.transition_order(order, Order.State.READY)
        
        # Assert delivery code is not generated yet
        order.refresh_from_db()
        self.assertFalse(order.delivery_code)
        
        # Transition to OUT_FOR_DELIVERY
        OrderStateMachine.transition_order(order, Order.State.OUT_FOR_DELIVERY)
        order.refresh_from_db()
        
        # Assert delivery code is generated
        self.assertTrue(order.delivery_code)
        self.assertEqual(len(order.delivery_code), 6)
        self.assertEqual(order.delivery_code_attempts, 0)
        
        # Try to advance to COMPLETED directly (should fail)
        advance_url = reverse('order-advance-state', kwargs={'pk': order.id})
        self.client.force_authenticate(user=self.seller)
        response = self.client.post(advance_url, {'state': 'COMPLETED'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("verification code required", response.data['error'])
        
        # Try confirm_delivery with invalid code
        confirm_url = reverse('order-confirm-delivery', kwargs={'pk': order.id})
        response = self.client.post(confirm_url, {'code': '000000'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Invalid code", response.data['error'])
        order.refresh_from_db()
        self.assertEqual(order.delivery_code_attempts, 1)
        
        # Verify lockout after 5 attempts
        order.delivery_code_attempts = 4
        order.save()
        response = self.client.post(confirm_url, {'code': '000000'}, format='json')
        order.refresh_from_db()
        self.assertEqual(order.delivery_code_attempts, 5)
        
        response = self.client.post(confirm_url, {'code': order.delivery_code}, format='json')
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        
        # Reset attempts and confirm with correct code
        order.delivery_code_attempts = 0
        order.is_locked = False
        order.save()
        
        response = self.client.post(confirm_url, {'code': order.delivery_code}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        order.refresh_from_db()
        self.assertEqual(order.state, Order.State.COMPLETED)
        
        # Verify 3% platform commission was created
        ledger = CommissionLedgerEntry.objects.filter(order=order).first()
        # Verify 7% platform commission was created
        ledger = CommissionLedgerEntry.objects.filter(order=order).first()
        self.assertIsNotNone(ledger)
        self.assertEqual(ledger.commission_amount, Decimal('7.00')) # 100 * 0.07

    def test_staff_manual_verify_override(self):
        """
        Verify that authorized staff can perform a manual override on locked/suspicious orders:
        - Order state is transitioned to COMPLETED
        - Lock is resolved (is_locked = False, attempts = 0)
        - is_suspicious is kept permanently set to True for audit log
        - 7% platform commission is correctly collected
        """
        order = Order.objects.create(
            store=self.store,
            customer=self.customer,
            fulfillment_mode='DELIVERY',
            total_amount=Decimal('200.00'),
            state=Order.State.OUT_FOR_DELIVERY,
            delivery_code='123456',
            delivery_code_attempts=5,
            is_locked=True,
            is_suspicious=True
        )

        manual_verify_url = reverse('order-staff-manual-verify', kwargs={'pk': order.id})
        
        # Unauthorized customer attempt should be blocked
        self.client.force_authenticate(user=self.customer)
        response = self.client.post(manual_verify_url, format='json')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        # Authorized seller attempt should succeed
        self.client.force_authenticate(user=self.seller)
        response = self.client.post(manual_verify_url, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        
        order.refresh_from_db()
        self.assertEqual(order.state, Order.State.COMPLETED)
        self.assertFalse(order.is_locked)
        self.assertEqual(order.delivery_code_attempts, 0)
        self.assertTrue(order.is_suspicious)  # Remains True for security auditing

        # Verify platform cut of 7% is correctly logged
        ledger = CommissionLedgerEntry.objects.filter(order=order).first()
        self.assertIsNotNone(ledger)
        self.assertEqual(ledger.commission_amount, Decimal('14.00')) # 200 * 0.07


    def test_refund_completed_orders_blocked(self):
        """
        Verify that transitioning a COMPLETED order to REFUNDED is strictly forbidden.
        """
        order = Order.objects.create(
            store=self.store,
            customer=self.customer,
            fulfillment_mode='DINE_IN',
            total_amount=Decimal('50.00'),
            state=Order.State.COMPLETED
        )
        with self.assertRaises(Exception):
            OrderStateMachine.transition_order(order, Order.State.REFUNDED)

    def test_cancellation_fee_scheduled_order(self):
        """
        Verify that a customer cancelling a PAID scheduled order triggers:
        - 10% total cancellation fee applied
        - 7% to platform commission
        - 90% refunded back to the customer
        """
        order = Order.objects.create(
            store=self.store,
            customer=self.customer,
            fulfillment_mode='DELIVERY',
            total_amount=Decimal('200.00'),
            state=Order.State.PAID,
            scheduled_time=timezone.now() + timedelta(hours=5)
        )
        Payment.objects.create(
            order=order,
            amount=Decimal('200.00'),
            status=Payment.Status.VERIFIED
        )
        
        # Cancel order as customer
        cancel_url = reverse('order-cancel', kwargs={'pk': order.id})
        self.client.force_authenticate(user=self.customer)
        response = self.client.post(cancel_url, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        
        order.refresh_from_db()
        self.assertEqual(order.state, Order.State.CANCELLED)
        
        # Verify platform 7% fee recorded
        ledger = CommissionLedgerEntry.objects.filter(order=order, entry_type=CommissionLedgerEntry.EntryType.CANCELLATION_FEE).first()
        self.assertIsNotNone(ledger)
        self.assertEqual(ledger.commission_amount, Decimal('14.00')) # 7% of 200
        
        # Verify 90% refund recorded
        refund = Refund.objects.filter(payment__order=order).first()
        self.assertIsNotNone(refund)
        self.assertEqual(refund.amount, Decimal('180.00')) # 90% of 200


class AdminBillingDashboardTests(TestCase):
    client_class = APIClient

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(username='billing-admin', role=User.Role.ADMIN)
        cls.seller = User.objects.create_user(username='first-seller', role=User.Role.SELLER)
        cls.other_seller = User.objects.create_user(username='second-seller', role=User.Role.SELLER)
        first_store = Store.objects.create(name='First store', owner=cls.seller)
        second_store = Store.objects.create(name='Second store', owner=cls.other_seller)
        cls.first_invoice = MonthlyInvoice.objects.create(
            store=first_store, year=2026, month=1, total_commission=Decimal('4.25'),
            due_date=timezone.now().date(), status=MonthlyInvoice.Status.OVERDUE,
        )
        cls.other_invoice = MonthlyInvoice.objects.create(
            store=second_store, year=2026, month=1, total_commission=Decimal('12.75'),
            due_date=timezone.now().date(), status=MonthlyInvoice.Status.PAID,
        )

    def test_review_queue_filters_status_before_paginating_and_preserves_seller_scope(self):
        for index in range(11):
            CommissionPayment.objects.create(
                invoice=self.first_invoice, amount=1, transaction_id=f'pending-{index}',
            )
        CommissionPayment.objects.create(invoice=self.other_invoice, amount=1, transaction_id='other-pending')
        CommissionPayment.objects.create(
            invoice=self.first_invoice, amount=1, transaction_id='approved',
            status=CommissionPayment.Status.APPROVED,
        )
        url = reverse('commissionpayment-list')
        self.client.force_authenticate(user=self.admin)
        page = self.client.get(url, {'status': CommissionPayment.Status.PENDING, 'page': 2})
        self.assertEqual(page.status_code, status.HTTP_200_OK)
        self.assertEqual(page.data['count'], 12)
        self.assertEqual(len(page.data['results']), 2)
        self.assertTrue(all(row['status'] == CommissionPayment.Status.PENDING for row in page.data['results']))
        self.assertEqual(self.client.get(url).data['count'], 13)

        self.client.force_authenticate(user=self.seller)
        page = self.client.get(url, {'status': CommissionPayment.Status.PENDING})
        self.assertEqual(page.status_code, status.HTTP_200_OK)
        self.assertEqual(page.data['count'], 11)
        self.assertTrue(all(row['invoice'] == self.first_invoice.pk for row in page.data['results']))

    def test_invoice_totals_include_stores_outside_the_current_search(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(reverse('platformbillingoverview-list'), {
            'search': 'First store', 'page_size': 1,
        })
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['totals'], {'amount_owed': 4.25, 'total_paid': 12.75})
