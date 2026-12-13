"""Weekly billing API, retaining legacy invoice and ledger history."""
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from users.permissions import IsPlatformAdmin
from . import views, live
from .models import CommissionLedgerEntry, CommissionPayment, MonthlyInvoice, PlatformPaymentMethod
from .schedule import EAT, schedule, reconcile
from .serializers import ScheduleSerializer


class BillingAccess(views.IsSellerOrAdmin):
    def has_permission(self, request, view):
        return super().has_permission(request, view) or (
            request.user.is_authenticated and request.user.role == 'CUSTOMER'
            and request.user.stores.filter(billing_paused=True).exists()
        )


class Statements(views.MonthlyInvoiceViewSet):
    permission_classes = [BillingAccess]

    def get_queryset(self):
        return super().get_queryset().select_related('store__owner').prefetch_related('payments')

    @action(detail=False, methods=['get'])
    def summary(self, request):
        policy = schedule()
        entries = CommissionLedgerEntry.objects.filter(
            store__owner=request.user, invoice=None, created_at__gte=policy.starts_at)
        bills = MonthlyInvoice.objects.filter(store__owner=request.user)
        unpaid = bills.filter(status__in=['UNPAID', 'OVERDUE'])
        cutoff = unpaid.filter(suspension_date__isnull=False).order_by('suspension_date', 'suspend_hour').first()

        def amount(qs):
            return qs.aggregate(value=Sum('total_commission'))['value'] or 0

        return Response({
            'next_due_date': policy.next_due,
            'accrued_commission': entries.aggregate(value=Sum('commission_amount'))['value'] or 0,
            'outstanding': amount(unpaid),
            'pending': amount(bills.filter(status='PENDING_REVIEW')),
            'paid': amount(bills.filter(status='PAID')),
            'suspension_date': cutoff.suspension_date if cutoff else None,
            'suspend_hour': cutoff.suspend_hour if cutoff else None,
            'billing_paused': request.user.stores.filter(billing_paused=True).exists(),
            'earliest_due_date': unpaid.order_by('due_date').values_list('due_date', flat=True).first(),
        })


class Payments(views.CommissionPaymentViewSet):
    @action(detail=True, methods=['get'], permission_classes=[IsPlatformAdmin])
    def proof(self, request, pk=None):
        from config.receipts import receipt_response
        return receipt_response(self.get_object().receipt_screenshot)

    permission_classes = [BillingAccess]
    http_method_names = ['get', 'post', 'head', 'options']

    @transaction.atomic
    def perform_create(self, serializer):
        invoice = MonthlyInvoice.objects.select_for_update().get(pk=serializer.validated_data['invoice'].pk)
        if invoice.store.owner_id != self.request.user.pk and not IsPlatformAdmin().has_permission(self.request, self):
            raise ValidationError({'error': 'This invoice belongs to another seller.'})
        if invoice.status not in ('UNPAID', 'OVERDUE') or invoice.total_commission <= 0:
            raise ValidationError({'error': 'This statement is already paid or under review.'})
        if serializer.validated_data['amount'] != invoice.total_commission:
            raise ValidationError({'error': 'Pay the full statement amount.'})
        if not serializer.validated_data.get('receipt_screenshot'):
            raise ValidationError({'error': 'Attach an image of your payment receipt.'})
        ref = serializer.validated_data['transaction_id'].strip()
        if CommissionPayment.objects.filter(transaction_id__iexact=ref).exclude(status='REJECTED').exists():
            raise ValidationError({'error': 'That payment reference has already been submitted.'})
        method_id = self.request.data.get('payment_method')
        if not str(method_id).isascii() or not str(method_id).isdigit() or len(str(method_id)) > 18:
            raise ValidationError({'error': 'Select the number you paid to.'})
        method = PlatformPaymentMethod.objects.select_for_update().select_related(
            'global_payment_method'
        ).filter(pk=method_id, is_active=True, global_payment_method__is_active=True,
                 global_payment_method__requires_account_details=True).first()
        if not method:
            raise ValidationError({'error': 'This payment number is unavailable. Contact support if you already paid.'})
        details = dict(provider=method.global_payment_method.name, account_name=method.account_name,
                       account_number=method.account_number)
        if any(self.request.data.get(key) != value for key, value in details.items()):
            raise ValidationError({'error': 'Payment details changed. Check the recipient before submitting.'})
        reconcile(invoice.store.owner_id)
        from config.receipts import ReceiptUnavailable, confirm_receipt
        expected = serializer.validated_data['receipt_screenshot'].size
        try:
            serializer.save(invoice=invoice, destination=dict(id=method.pk, **details), submitted_by=self.request.user, status='PENDING', transaction_id=ref)
            confirm_receipt(serializer.instance.receipt_screenshot, expected)
        except OSError:
            raise ReceiptUnavailable() from None
        invoice.status = 'PENDING_REVIEW'
        invoice.save(update_fields=['status'])
        live.invalidate([invoice.store.owner_id])

    @action(detail=True, methods=['post'], permission_classes=[IsPlatformAdmin])
    @transaction.atomic
    def review(self, request, pk=None):
        payment = CommissionPayment.objects.select_for_update().get(pk=self.get_object().pk)
        invoice = MonthlyInvoice.objects.select_for_update().get(pk=payment.invoice_id)
        if payment.status != 'PENDING' or invoice.status == 'PAID':
            raise ValidationError({'error': 'This payment has already been reviewed.'})
        approved = request.data.get('approved')
        reason = str(request.data.get('rejection_reason') or '').strip()
        if not isinstance(approved, bool) or (not approved and not reason):
            raise ValidationError({'error': 'Choose a decision and give a reason when rejecting.'})
        if approved and invoice.total_commission != payment.amount:
            raise ValidationError({'error': 'The amount does not match the invoice.'})
        payment.status = 'APPROVED' if approved else 'REJECTED'
        payment.rejection_reason = '' if approved else reason
        payment.reviewed_by = request.user
        payment.reviewed_at = timezone.now()
        payment.save(update_fields=['status', 'rejection_reason', 'reviewed_by', 'reviewed_at'])
        overdue = invoice.due_date < payment.reviewed_at.astimezone(EAT).date()
        invoice.status = 'PAID' if approved else ('OVERDUE' if overdue else 'UNPAID')
        invoice.save(update_fields=['status'])
        reconcile(invoice.store.owner_id)
        live.invalidate([invoice.store.owner_id])
        return Response({'payment_status': payment.status, 'status': 'Payment ' + payment.status.lower()})


class Overview(views.PlatformBillingOverviewViewSet):
    @action(detail=False, methods=['get', 'put'])
    def policy(self, request):
        changes = None
        if request.method == 'PUT':
            serializer = ScheduleSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            changes = serializer.validated_data
        return Response(ScheduleSerializer(schedule(changes)).data)

