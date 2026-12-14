from rest_framework import serializers
from reviews.models import StoreReview

def review_display_name(user):
    first = (user.first_name or '').strip().split() if user else []
    if not first:
        return 'Anonymous'
    last = (user.last_name or '').strip()
    return first[0] + (' ' + last[0].upper() + '.' if last else '')


class StoreReviewSerializer(serializers.ModelSerializer):
    customer_name = serializers.SerializerMethodField()
    product_name = serializers.CharField(source='product.name', read_only=True)

    class Meta:
        model = StoreReview
        fields = ('id', 'public_id', 'store', 'customer_name',
                  'order', 'product', 'product_name', 'rating', 'comment', 'created_at')
        extra_kwargs = {'order': {'write_only': True}}

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get('request')
        if request and request.method == 'POST':
            from orders.models import Order
            fields['order'].queryset = Order.objects.filter(customer=request.user, state='COMPLETED')
            fields['order'].validators = []  # Legacy order was one-to-one.
            fields['product'].required = True
            fields['product'].allow_null = False
            fields['order'].required = True
            fields['order'].allow_null = False
        return fields

    def validate(self, attrs):
        if self.instance:
            for key in ('store', 'order', 'product'):
                if key in attrs and attrs[key] != getattr(self.instance, key):
                    raise serializers.ValidationError({key: 'Review links cannot be changed.'})
        order = attrs.get('order')
        if order and not self.instance:
            if order.store_id != attrs['store'].pk:
                raise serializers.ValidationError({'store': 'Choose the store from this order.'})
            product = attrs.get('product')
            if not product or product.store_id != order.store_id or not order.items.filter(product=product).exists():
                raise serializers.ValidationError({'product': 'Choose an item from this order.'})
            if StoreReview.objects.filter(order=order, product=product).exists():
                raise serializers.ValidationError({'product': 'Already reviewed.'})
        return attrs

    def create(self, validated_data):
        order = validated_data.pop('order')
        review, created = StoreReview.objects.get_or_create(
            item_order=order, product=validated_data.pop('product'), defaults=validated_data,
        )
        if not created:
            raise serializers.ValidationError({'product': 'Already reviewed.'})
        return review

    def validate_comment(self, value):
        if not value or not value.strip():
            raise serializers.ValidationError("Comment text is required when leaving a review.")
        return value

    def get_customer_name(self, obj):
        return review_display_name(obj.customer)
