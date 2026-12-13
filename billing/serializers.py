from rest_framework import serializers
from billing.models import CommissionLedgerEntry, MonthlyInvoice, CommissionPayment, PlatformPaymentMethod

class CommissionLedgerEntrySerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True)
    store_is_business = serializers.BooleanField(source='store.owner.is_business', read_only=True)
    order_code = serializers.CharField(source='order.code', read_only=True)
    order_id = serializers.IntegerField(source='order.id', read_only=True)

    class Meta:
        model = CommissionLedgerEntry
        fields = ['id', 'public_id', 'order', 'order_id', 'order_code', 'store', 'store_name', 'store_is_business', 'order_amount', 'commission_rate', 'commission_amount', 'entry_type', 'created_at']
        read_only_fields = ['id', 'order', 'store', 'order_amount', 'commission_rate', 'commission_amount', 'entry_type', 'created_at']

class MonthlyInvoiceSerializer(serializers.ModelSerializer):
    rejection_reason = serializers.SerializerMethodField()

    destination = serializers.SerializerMethodField()

    def get_destination(self, obj):
        latest = next(iter(obj.payments.all()), None)
        return latest.destination if latest else None

    def get_rejection_reason(self, obj):
        latest = next(iter(obj.payments.all()), None)
        return latest.rejection_reason if latest and latest.status == 'REJECTED' else ''

    store_name = serializers.CharField(source='store.name', read_only=True)
    store_is_business = serializers.BooleanField(source='store.owner.is_business', read_only=True)
    
    class Meta:
        model = MonthlyInvoice
        fields = ['id', 'public_id', 'store', 'store_name', 'store_is_business', 'year', 'month', 'period_start', 'suspension_date', 'suspend_hour', 'destination', 'rejection_reason', 'total_order_amount', 'total_commission', 'order_count', 'status', 'due_date', 'created_at']
        read_only_fields = ['id', 'store', 'year', 'month', 'total_order_amount', 'total_commission', 'order_count', 'due_date', 'created_at']

class CommissionPaymentSerializer(serializers.ModelSerializer):
    def validate_receipt_screenshot(self, value):
        from config.receipts import validate_receipt
        return validate_receipt(value)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data.get('receipt_screenshot'):
            data['receipt_screenshot'] = f'/api/billing/payments/{instance.public_id}/proof/'
        return data

    submitted_by_username = serializers.CharField(source='submitted_by.username', read_only=True)
    reviewed_by_username = serializers.CharField(source='reviewed_by.username', read_only=True)
    store_name = serializers.CharField(source='invoice.store.name', read_only=True)
    store_is_business = serializers.BooleanField(source='invoice.store.owner.is_business', read_only=True)
    invoice_amount = serializers.DecimalField(source='invoice.total_commission', max_digits=12, decimal_places=2, read_only=True)
    due_date = serializers.DateField(source='invoice.due_date', read_only=True)
    period_start = serializers.DateField(source='invoice.period_start', read_only=True)
    suspension_date = serializers.DateField(source='invoice.suspension_date', read_only=True)
    billing_paused = serializers.BooleanField(source='invoice.store.billing_paused', read_only=True)
    invoice_year = serializers.IntegerField(source='invoice.year', read_only=True)
    invoice_month = serializers.IntegerField(source='invoice.month', read_only=True)

    class Meta:
        model = CommissionPayment
        fields = [
            'id', 'public_id', 'invoice', 'store_name', 'store_is_business', 'invoice_year', 'invoice_month', 'amount', 'invoice_amount', 'due_date', 'period_start', 'suspension_date', 'billing_paused',
            'transaction_id', 'destination', 'receipt_screenshot', 'status', 'rejection_reason', 
            'submitted_by', 'submitted_by_username', 'submitted_at', 
            'reviewed_by', 'reviewed_by_username', 'reviewed_at'
        ]
        read_only_fields = ['id', 'status', 'rejection_reason', 'submitted_by', 'submitted_at', 'reviewed_by', 'reviewed_at']


class PlatformPaymentMethodSerializer(serializers.ModelSerializer):
    provider = serializers.SerializerMethodField()
    logo_url = serializers.SerializerMethodField()
    template_available = serializers.SerializerMethodField()

    def get_provider(self, obj):
        return obj.global_payment_method.name if obj.global_payment_method_id else obj.provider

    def get_logo_url(self, obj):
        template = obj.global_payment_method
        if template and template.logo:
            return template.logo.url
        return None

    def get_template_available(self, obj):
        template = obj.global_payment_method
        return bool(template and template.is_active and template.requires_account_details)

    def validate(self, attrs):
        template = attrs.get('global_payment_method', getattr(self.instance, 'global_payment_method', None))
        if self.instance and attrs == {'is_active': False}:
            return attrs
        if not template or not template.is_active or not template.requires_account_details:
            raise serializers.ValidationError({'global_payment_method':'Choose an active provider that accepts payment numbers.'})
        attrs['provider'] = template.name
        number = attrs.get('account_number', getattr(self.instance, 'account_number', ''))
        existing = PlatformPaymentMethod.objects.filter(global_payment_method=template)
        if self.instance:
            existing = existing.exclude(pk=self.instance.pk)

        def normalized(value):
            return ''.join(value.split()).casefold()

        if any(normalized(value) == normalized(number) for value in existing.values_list('account_number', flat=True)):
            raise serializers.ValidationError({'account_number':'This number is already listed for this provider.'})
        return attrs

    class Meta:
        model = PlatformPaymentMethod
        fields = ['id', 'public_id', 'global_payment_method', 'provider', 'logo_url', 'template_available',
                  'account_name', 'account_number', 'instructions', 'is_active']


class ScheduleSerializer(serializers.Serializer):
    due_weekday = serializers.IntegerField(min_value=0, max_value=6)
    interval_weeks = serializers.IntegerField(min_value=1, max_value=4)
    grace_days = serializers.IntegerField(min_value=0, max_value=30)
    suspend_hour = serializers.IntegerField(min_value=0, max_value=23)
    next_due = serializers.DateField(read_only=True)
