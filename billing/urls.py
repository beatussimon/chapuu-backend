from django.conf import settings
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from billing.views import CommissionLedgerEntryViewSet, PlatformPaymentMethodViewSet
from billing.weekly import (
    Statements as MonthlyInvoiceViewSet, Payments as CommissionPaymentViewSet,
    Overview as PlatformBillingOverviewViewSet,
)

router = DefaultRouter()
router.include_root_view = settings.DEBUG
router.register('ledger', CommissionLedgerEntryViewSet, basename='commissionledgerentry')
router.register('invoices', MonthlyInvoiceViewSet, basename='monthlyinvoice')
router.register('payments', CommissionPaymentViewSet, basename='commissionpayment')
router.register('payment-methods', PlatformPaymentMethodViewSet, basename='platformpaymentmethod')
router.register('platform-billing', PlatformBillingOverviewViewSet, basename='platformbillingoverview')

urlpatterns = [
    path('', include(router.urls)),
]

