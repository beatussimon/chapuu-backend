import json
from copy import deepcopy
from functools import lru_cache
from collections import Counter
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from django.db import connection, transaction
from django.db.models import F, Q
from rest_framework import serializers

from catalog.models import InventoryStock, Product, RecipeIngredient
from catalog.options import MAX_LINE_PRICE, price_options
from catalog.pricing import active_percent, online_discount, product_discount, volume_price
from orders.models import Order, OrderItem, OrderRescheduleRequest

class OrderItemSerializer(serializers.ModelSerializer):
    # Validate identifiers here. create() resolves every item in the same
    # locked, store-scoped query that checks current availability and prices.
    product = serializers.IntegerField(source='product_id', write_only=True,
                                       min_value=1, max_value=9223372036854775807)
    quantity = serializers.IntegerField(min_value=1, max_value=999999, default=1)
    selected_options = serializers.DictField(required=False)
    # Missing means use the active product rate. Zero deliberately removes it at POS.
    discount_percent = serializers.IntegerField(min_value=0, max_value=99, required=False)
    expected_unit_price = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=0, required=False, write_only=True,
    )

    class Meta:
        model = OrderItem
        fields = [
            'id', 'public_id', 'product', 'quantity', 'unit_price', 'is_ready',
            'selected_options', 'expected_unit_price', 'option_summary', 'volume_saving',
            'discount_percent', 'discount_amount',
        ]
        read_only_fields = ['is_ready', 'unit_price', 'option_summary', 'volume_saving', 'discount_amount']
        extra_kwargs = {'quantity': {'min_value': 1}}

    def get_fields(self):
        # All writable line fields are explicitly declared above. The keyed
        # confirmation returns no item data, so skip constructing output fields.
        if self.context.get('checkout_id_only'):
            return deepcopy(self._declared_fields)
        return super().get_fields()

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        # Expose product details gracefully for rendering without breaking write validation
        representation['product'] = {
            'id': instance.product.id, 'public_id': str(instance.product.public_id), 'slug': instance.product.slug,
            'name': instance.product.name,
        }
        return representation

class OrderRescheduleRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderRescheduleRequest
        fields = ['id', 'requested_time', 'requested_start_time', 'status', 'rejection_reason', 'created_at']

def checkout_stores(pk):
    from stores.models import Store
    if connection.vendor != 'postgresql':
        return list(Store.objects.select_for_update().filter(
            pk=pk, is_active=True, billing_paused=False))
    # Read just the order policy, not artwork, translations or profile data.
    # Keep the shared locks through payment and stock writes.
    return list(Store.objects.raw(
        'SELECT id, owner_id, store_type, requires_table_for_dine_in, discount_percent, '
        'discount_minimum, discount_starts_at, discount_ends_at FROM "stores_store" '
        'WHERE id = %s AND is_active AND NOT billing_paused FOR SHARE', [pk]))


def checkout_products(store, items):
    ids = sorted({item['product_id'] for item in items})
    if not ids:
        return []
    if connection.vendor != 'postgresql':
        return Product.objects.select_for_update().filter(
            pk__in=ids, store=store, is_active=True).order_by('pk')
    return Product.objects.raw(
        'SELECT id, store_id, name, price, volume_prices, options, requires_inventory, '
        'requires_kitchen, estimated_prep_time_minutes, discount_percent, '
        'discount_starts_at, discount_ends_at FROM "catalog_product" '
        'WHERE store_id = %s AND is_active AND id = ANY(%s) ORDER BY id FOR SHARE',
        [store.pk, ids])


class CheckoutStoreField(serializers.Field):
    """One store read inside the same transaction as the keyed checkout."""

    def to_internal_value(self, value):
        pk = serializers.IntegerField(min_value=1, max_value=9223372036854775807).run_validation(value)
        rows = checkout_stores(pk)
        if not rows:
            raise serializers.ValidationError("This store is not accepting orders.")
        return rows[0]


@lru_cache(maxsize=1)
def checkout_field_templates():
    # Only unbound field definitions, built without a user or a request.
    # Clone on each request so validation state and querysets are independent.
    template = OrderSerializer(context={"checkout_id_only": True})
    fields = serializers.ModelSerializer.get_fields(template)
    fields['store'] = CheckoutStoreField()
    return fields


class OrderSerializer(serializers.ModelSerializer):
    expected_discount = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=0, required=False, write_only=True,
    )
    settlement = serializers.JSONField(source='table_settlement.breakdown', read_only=True, default=None)

    items = OrderItemSerializer(many=True)
    table_number = serializers.CharField(source='table.number', read_only=True)
    customer_name = serializers.CharField(source='customer.username', read_only=True)
    customer_display_name = serializers.SerializerMethodField()
    allergy_note = serializers.CharField(max_length=200, required=False, allow_blank=True)
    customer_contact = serializers.SerializerMethodField()
    reservation_time = serializers.SerializerMethodField()
    reservation_status = serializers.SerializerMethodField()
    reservation_guest_count = serializers.SerializerMethodField()
    reviewed_products = serializers.SerializerMethodField()
    has_review = serializers.SerializerMethodField()
    review_details = serializers.SerializerMethodField()
    feedback = serializers.SerializerMethodField()
    store_handle = serializers.CharField(source="store.handle", read_only=True)
    store_name = serializers.CharField(source='store.name', read_only=True)
    store_is_business = serializers.BooleanField(source='store.owner.is_business', read_only=True)
    store_image = serializers.ImageField(source='store.image', read_only=True)
    store_phone = serializers.CharField(source='store.contact_phone', read_only=True)
    store_latitude = serializers.DecimalField(source='store.latitude', read_only=True, max_digits=9, decimal_places=6)
    store_longitude = serializers.DecimalField(source='store.longitude', read_only=True, max_digits=9, decimal_places=6)
    store_location = serializers.CharField(source='store.location', read_only=True)
    store_directions = serializers.CharField(source='store.directions', read_only=True)
    reschedule_requests = OrderRescheduleRequestSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = [
            'id', 'public_id', 'code', 'store_handle', 'settlement', 'store', 'store_name', 'store_is_business', 'store_image', 'store_phone', 'store_latitude', 'store_longitude', 'store_location', 'store_directions', 'customer', 'customer_name', 'customer_display_name', 'customer_contact', 'table', 'table_number', 'reservation', 'reservation_time', 'reservation_status', 'reservation_guest_count', 'state',
            'fulfillment_mode', 'allergy_note', 'customer_phone', 'delivery_location', 'delivery_latitude', 'delivery_longitude', 'delivery_directions', 'total_amount', 'discount_amount', 'discount_percent', 'expected_discount', 'pos_custom_items', 'delivery_fee', 'delivery_fee_status', 'created_at',
            'updated_at', 'scheduled_time', 'is_instant_payment', 'items', 'payment_message', 'payment_receipt', 'has_review', 'review_details', 'reviewed_products', 'feedback',
            'delivery_code', 'delivery_code_attempts', 'is_locked', 'is_suspicious', 'prep_time_option', 'scheduled_start_time',
            'reschedule_requested_time', 'reschedule_requested_start_time', 'reschedule_status', 'reschedule_rejection_reason', 'reschedule_count', 'reschedule_request_count', 'reschedule_requests'
        ]
        read_only_fields = [
            'public_id', 'code', 'store_handle', 'state', 'total_amount', 'discount_percent', 'customer', 'created_at', 'updated_at',
            'delivery_code', 'delivery_code_attempts', 'is_locked', 'is_suspicious', 'reschedule_status', 'reschedule_rejection_reason', 'reschedule_count', 'reschedule_request_count', 'delivery_fee_status'
        ]


    def get_fields(self):
        if type(self) is OrderSerializer and self.context.get("checkout_id_only") and connection.in_atomic_block:
            return deepcopy(checkout_field_templates())
        return super().get_fields()

    def get_field_names(self, declared_fields, info):
        names = super().get_field_names(declared_fields, info)
        # Only the keyed ID-only creation path can skip these output fields.
        if self.context.get("checkout_id_only"):
            readonly = set(self.Meta.read_only_fields)
            readonly.update(name for name, field in declared_fields.items() if field.read_only)
            readonly.add("id")
            return [name for name in names if name not in readonly]
        return names

    def get_customer_display_name(self, obj):
        if obj.is_instant_payment:
            message = obj.payment_message or ''
            if message.startswith('POS Terminal: '):
                return message.partition(': ')[2].strip() or 'Walk-in'
            return 'Walk-in'
        if not obj.customer:
            return None
        return obj.customer.get_full_name() or obj.customer.username

    def get_customer_contact(self, obj):
        if obj.customer_phone or obj.is_instant_payment or not obj.customer:
            return None
        user = getattr(self.context.get('request'), 'user', None)
        if user and user.is_authenticated and (
            user.pk == obj.store.owner_id or
            (user.role == 'ACCOUNTANT' and user.employed_store_id == obj.store_id) or
            user.role in ('ADMIN', 'SUPERUSER') or user.is_superuser
        ):
            return obj.customer.phone_number
        return None

    def get_reviewed_products(self, obj):
        if obj.state != 'COMPLETED':
            return []
        ids = {review.product_id for review in obj.item_reviews.all() if review.product_id}
        if hasattr(obj, 'review') and obj.review.product_id:
            ids.add(obj.review.product_id)
        return sorted(ids)

    def get_has_review(self, obj):
        if obj.state != 'COMPLETED':
            return False
        reviewed = self.get_reviewed_products(obj)
        return all(item.product_id in reviewed for item in obj.items.all())

    def get_reservation_time(self, obj):
        if obj.reservation:
            return obj.reservation.reservation_time
        return None

    def get_reservation_status(self, obj):
        if obj.reservation:
            return obj.reservation.status
        return None

    def get_reservation_guest_count(self, obj):
        if obj.reservation:
            return obj.reservation.guest_count
        return None

    @staticmethod
    def review_data(review):
        return {
            'id': review.pk,
            'product': review.product_id,
            'rating': review.rating,
            'comment': review.comment,
            'created_at': review.created_at,
        }

    def get_feedback(self, obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated or obj.customer_id != request.user.pk:
            return []
        reviews = list(obj.item_reviews.all()) if obj.state == 'COMPLETED' else []
        if hasattr(obj, 'review'):
            reviews.append(obj.review)
        return [self.review_data(review) for review in reviews if review.customer_id == obj.customer_id]

    def get_review_details(self, obj):
        if hasattr(obj, 'review'):
            return self.review_data(obj.review)
        return None

    def validate_payment_receipt(self, value):
        from config.receipts import validate_receipt
        return validate_receipt(value)

    def to_internal_value(self, data):
        # A multipart order carries nested items as JSON alongside its uploaded image.
        if self.instance is None and hasattr(data, 'getlist') and 'order_payload' in data:
            try:
                payload = json.loads(data['order_payload'])
            except (ValueError, TypeError):
                payload = None
            if not isinstance(payload, dict):
                raise serializers.ValidationError({'order_payload': 'Invalid order details.'})
            if not data.get('payment_receipt'):
                raise serializers.ValidationError({'payment_receipt': 'Attach the receipt again.'})
            data = {**payload, 'payment_receipt': data['payment_receipt']}
        return super().to_internal_value(data)

    def validate(self, data):
        is_instant = data.get('is_instant_payment', False)
        if 'allergy_note' in data:
            user = getattr(self.context.get('request'), 'user', None)
            if (self.instance is not None or is_instant or not user or not user.is_authenticated
                    or not user.is_active or user.role != 'CUSTOMER' or user.is_superuser):
                raise serializers.ValidationError({
                    'allergy_note': 'Only customers can share an allergy note at checkout.'
                })
        fulfillment_mode = data.get('fulfillment_mode', '')
        payment_message = data.get('payment_message', '').strip() if data.get('payment_message') else ''

        if self.instance and data.keys() & {
            'items', 'store', 'is_instant_payment', 'discount_amount', 'expected_discount',
            'pos_custom_items', 'delivery_fee',
        }:
            raise serializers.ValidationError('Order pricing cannot be edited after checkout.')
        if any('discount_percent' in item for item in data.get('items', [])):
            if not is_instant:
                raise serializers.ValidationError({'items': 'Only a cashier can override a product discount.'})
            from rest_framework.exceptions import PermissionDenied
            cashier = getattr(self.context.get('request'), 'user', None)
            store = data['store']
            # Both POS endpoints currently allow only the seller of the selected store.
            if not (cashier and cashier.is_authenticated and cashier.is_active
                    and cashier.role == 'SELLER' and store.owner_id == cashier.pk):
                raise PermissionDenied('Product overrides require POS access to this store.')
        if self.instance and ('reservation' in data or self.instance.reservation_id):
            raise serializers.ValidationError('Manage this booking from Reservations.')
        if (fulfillment_mode == Order.FulfillmentMode.RESERVATION) != bool(data.get('reservation')):
            raise serializers.ValidationError('Choose a confirmed reservation first.')

        if self.instance is None and data.get('table'):
            selected = data['table']
            if (fulfillment_mode != Order.FulfillmentMode.DINE_IN or not selected.is_active
                    or selected.store_id != data['store'].pk):
                raise serializers.ValidationError({'table': 'Choose an active table at this store.'})

        # Dine-in Table validation based on store settings
        if fulfillment_mode == Order.FulfillmentMode.DINE_IN:
            store = data.get('store')
            table = data.get('table')
            if store and getattr(store, 'requires_table_for_dine_in', True) and not table:
                raise serializers.ValidationError({
                    "table": "Table selection is required for dine-in at this store."
                })

        if self.instance is None and not is_instant:
            errors = {}
            if not payment_message:
                errors['payment_message'] = 'Enter a transaction ID or payment message.'
            if not data.get('payment_receipt'):
                errors['payment_receipt'] = 'Attach an image of your payment receipt.'
            if errors:
                raise serializers.ValidationError(errors)

        if fulfillment_mode == Order.FulfillmentMode.DELIVERY:
            if not data.get('delivery_latitude') or not data.get('delivery_longitude'):
                raise serializers.ValidationError({
                    "delivery_location": "GPS coordinates are mandatory for delivery orders. Please ensure location access is enabled during checkout."
                })

        if is_instant:
            # Cannot pay on spot for a delivery order
            if fulfillment_mode == Order.FulfillmentMode.DELIVERY:
                raise serializers.ValidationError(
                    "Instant payment is not valid for delivery orders. "
                    "The customer has not received the goods yet."
                )
            # Delivery fee must be zero for instant non-delivery orders
            if data.get('delivery_fee', 0) and float(data.get('delivery_fee', 0)) > 0:
                raise serializers.ValidationError(
                    "Delivery fee must be 0 for instant payment walk-in orders."
                )
        else:
            # Ensure non-POS orders cannot maliciously manipulate prices
            if 'pos_custom_items' in data:
                data['pos_custom_items'] = []
            if data.get('discount_amount'):
                raise serializers.ValidationError({'discount_amount': 'Only the POS can apply a manual discount.'})
            data.pop('delivery_fee', None)

        # Scheduling validations
        from django.utils import timezone
        scheduled_time = data.get('scheduled_time')
        prep_option = data.get('prep_time_option', 'DYNAMIC')
        scheduled_start_time = data.get('scheduled_start_time')

        if scheduled_time:
            if scheduled_time <= timezone.now():
                raise serializers.ValidationError({"scheduled_time": "Scheduled time must be in the future."})

            if prep_option == 'CUSTOM':
                if not scheduled_start_time:
                    raise serializers.ValidationError({"scheduled_start_time": "Scheduled start time is required for Custom prep option."})
                if scheduled_start_time <= timezone.now():
                    raise serializers.ValidationError({"scheduled_start_time": "Scheduled start time must be in the future."})
                if scheduled_start_time >= scheduled_time:
                    raise serializers.ValidationError({"scheduled_start_time": "Scheduled start time must be before the scheduled delivery/pickup time."})
            
        return data

    def create(self, validated_data):
        submitted_items = validated_data.pop('items')
        store = validated_data['store']

        with transaction.atomic(savepoint=False):
            already_locked = isinstance(self.fields.get("store"), CheckoutStoreField)
            if not already_locked:
                stores = checkout_stores(store.pk)
                if not stores:
                    raise serializers.ValidationError({"store": "This store is not accepting orders."})
                store = validated_data['store'] = stores[0]
            if validated_data.get('reservation'):
                from reservations.models import Reservation
                booking = Reservation.objects.select_for_update().filter(
                    pk=validated_data['reservation'].pk, store=store, customer=validated_data.get('customer'),
                    status='CONFIRMED', verified_at__isnull=False, reservation_time__gt=timezone.now()
                ).first()
                if not submitted_items:
                    raise serializers.ValidationError('Choose food for the table first.')
                if not booking or hasattr(booking, 'linked_order') or validated_data.get('is_instant_payment'):
                    raise serializers.ValidationError('Choose an unused confirmed reservation at this restaurant.')
                validated_data.update(table=booking.table, scheduled_time=booking.reservation_time, prep_time_option='DYNAMIC')
            # Re-read and lock catalog prices/options so they cannot change during checkout.
            products = {product.pk: product for product in checkout_products(store, submitted_items)}
            processed_items = []
            # Price every line and the store promotion at one instant, after locks.
            priced_at = timezone.now()
            # Aggregate across different options before pricing any line.
            quantities = Counter()
            for item in submitted_items:
                quantities[item['product_id']] += item['quantity']
            total = Decimal('0')
            for index, item in enumerate(submitted_items):
                product = products.get(item['product_id'])
                if not product:
                    raise serializers.ValidationError({
                        f'items.{index}.product': 'The selected product is unavailable from this store.',
                    })
                base = volume_price(product, quantities[product.pk])
                scheduled = active_percent(product, priced_at)
                percent = item.get('discount_percent', scheduled)
                override = 'discount_percent' in item
                saving = product_discount(base, percent) if percent else Decimal(0)
                try:
                    selected, summary, unit_price = price_options(
                        product, item.get('selected_options', {}), base_price=base - saving
                    )
                except serializers.ValidationError as error:
                    raise serializers.ValidationError({f'items.{index}.selected_options': error.detail}) from error
                expected = item.get('expected_unit_price')
                if (expected is not None or base != product.price or saving or override) and expected != unit_price:
                    raise serializers.ValidationError({
                        f'items.{index}.expected_unit_price':
                            f'The price for {product.name} changed to {unit_price:.2f}. Review checkout. If already paid, contact the store before paying again.',
                    })

                quantity = item.get('quantity', 1)
                total += unit_price * quantity
                processed_items.append({
                    'product': product,
                    'quantity': quantity,
                    'unit_price': unit_price,
                    'volume_saving': product.price - base,
                    'scheduled_discount_percent': scheduled,
                    'discount_percent': percent,
                    'discount_amount': saving,
                    'discount_override_by_id': self.context['request'].user.pk if override else None,
                    'selected_options': selected,
                    'option_summary': summary,
                })

            for custom_item in validated_data.get('pos_custom_items') or []:
                price = Decimal(str(custom_item.get('price', 0)))
                quantity = int(custom_item.get('quantity', 1))
                total += price * quantity
            if total > MAX_LINE_PRICE:
                raise serializers.ValidationError({'items': 'This order exceeds the maximum order amount.'})
            expected_discount = validated_data.pop('expected_discount', Decimal(0))
            if validated_data.get('is_instant_payment'):
                discount = validated_data.get('discount_amount', Decimal(0))
                if discount < 0 or discount > total:
                    raise serializers.ValidationError({'discount_amount': 'Use an amount from zero to the subtotal.'})
            else:
                discount = online_discount(store, total, priced_at)
                if expected_discount != discount:
                    raise serializers.ValidationError({
                        'expected_discount': 'The store offer changed. Refresh checkout and check the total. '
                                             'If already paid, contact the store before paying again.'
                    })
                validated_data['discount_percent'] = store.discount_percent if discount else 0
                validated_data['discount_amount'] = discount
            total -= discount

            if validated_data.get('reservation') and total <= 0:
                raise serializers.ValidationError('The meal total must be positive.')
            scheduled_time = validated_data.get('scheduled_time')
            if scheduled_time and validated_data.get('prep_time_option', 'DYNAMIC') == 'DYNAMIC':
                max_prep = max((product.get_average_prep_time() for product in products.values()), default=0)
                validated_data['scheduled_start_time'] = scheduled_time - timedelta(minutes=max_prep)

            # Finish the receipt flush and line inserts before taking a contested
            # stock lock. The outer checkout transaction still includes all writes.
            upload = validated_data.get("payment_receipt")
            order = Order(total_amount=total, **validated_data)
            try:
                if upload:
                    from config.receipts import ReceiptUnavailable, confirm_receipt
                    size = upload.size
                    try:
                        order.save(force_insert=True)
                        confirm_receipt(order.payment_receipt, size)
                    except OSError:
                        raise ReceiptUnavailable() from None
                else:
                    order.save(force_insert=True)
                OrderItem.objects.bulk_create([OrderItem(order=order, **item) for item in processed_items])
                self.deduct_stock(products, quantities)
            except Exception:
                # A DB rollback cannot undo a file write. Remove only this new
                # upload if it lost the stock race or storage verification failed.
                if upload and order.payment_receipt and order.payment_receipt._committed:
                    try:
                        order.payment_receipt.delete(save=False)
                    except OSError:
                        import logging
                        logging.getLogger(__name__).warning("Could not discard uncommitted receipt")
                raise
            return order

    @staticmethod
    def deduct_stock(products, quantities):
        direct_quantities = {
            pk: quantity for pk, quantity in quantities.items() if products[pk].requires_inventory
        }
        ingredient_quantities = Counter()
        ingredient_names = {}
        kitchen = [pk for pk in quantities if products[pk].requires_kitchen]
        recipes = (RecipeIngredient.objects.filter(product_id__in=kitchen).select_related('ingredient')
                   if kitchen else ())
        for recipe in recipes:
            ingredient_quantities[recipe.ingredient_id] += recipe.quantity_required * quantities[recipe.product_id]
            ingredient_names[recipe.ingredient_id] = recipe.ingredient.name

        if not direct_quantities and not ingredient_quantities:
            return

        # One packaged item needs only one conditional write. PostgreSQL rechecks
        # the predicate after a concurrent update. Keep detailed errors below.
        if len(direct_quantities) == 1 and not ingredient_quantities:
            pk, required = next(iter(direct_quantities.items()))
            if InventoryStock.objects.filter(product_id=pk, quantity__gte=required).update(
                quantity=F("quantity") - required
            ):
                return

        # Lock all stock rows in one consistent order, including shared recipe ingredients.
        stocks = list(InventoryStock.objects.select_for_update().filter(
            Q(product_id__in=direct_quantities) | Q(ingredient_id__in=ingredient_quantities),
        ).order_by('pk'))
        product_stock = {stock.product_id: stock for stock in stocks if stock.product_id is not None}
        ingredient_stock = {stock.ingredient_id: stock for stock in stocks if stock.ingredient_id is not None}

        for pk, required in direct_quantities.items():
            stock = product_stock.get(pk)
            if stock is None:
                raise serializers.ValidationError(f'Product {products[pk].name} is out of stock.')
            if stock.quantity < required:
                raise serializers.ValidationError(f'Only {stock.quantity} available for {products[pk].name}.')
            stock.quantity -= required
        for pk, required in ingredient_quantities.items():
            stock = ingredient_stock.get(pk)
            if stock is None or stock.quantity < required:
                raise serializers.ValidationError(f'Insufficient stock for ingredient {ingredient_names[pk]}.')
            stock.quantity -= required

        InventoryStock.objects.bulk_update(stocks, ['quantity'])

    @staticmethod
    def _may_read_allergy_note(user, order):
        if (not user or not user.is_authenticated or not user.is_active or user.is_superuser
                or order.is_instant_payment or not order.allergy_note):
            return False
        if user.role == 'CUSTOMER':
            return user.pk == order.customer_id
        # This is preparation information, not a permanent part of staff history.
        from orders.staff import STAFF_STATES
        if order.state not in STAFF_STATES['CHEF']:
            return False
        if user.role == 'SELLER':
            return user.pk == order.store.owner_id
        return (user.role == 'CHEF' and user.employed_store_id == order.store_id
                and not (order.state == Order.State.READY
                         and order.fulfillment_mode == Order.FulfillmentMode.DELIVERY))

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        if representation.get('payment_receipt'):
            representation['payment_receipt'] = f'/api/orders/{instance.public_id}/proof/'
        user = getattr(self.context.get('request'), 'user', None)
        if not self._may_read_allergy_note(user, instance):
            representation.pop('allergy_note', None)
        if not (user and user.is_authenticated and user.pk == instance.customer_id
                and not instance.is_instant_payment
                and instance.state in (Order.State.READY, Order.State.OUT_FOR_DELIVERY)):
            representation.pop('delivery_code', None)
        return representation


class PublicOrderItemSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    class Meta:
        model = OrderItem
        fields = ['product_name', 'quantity', 'option_summary']
        read_only_fields = fields

class PublicOrderSerializer(serializers.ModelSerializer):
    items = PublicOrderItemSerializer(many=True, read_only=True)
    customer_initial = serializers.SerializerMethodField()
    table_number = serializers.CharField(source='table.number', read_only=True)

    class Meta:
        model = Order
        fields = ['id', 'public_id', 'code', 'state', 'fulfillment_mode', 'created_at', 'items', 'customer_initial', 'table_number']

    def get_customer_initial(self, obj):
        if obj.customer and obj.customer.username:
            return obj.customer.username[0].upper() + "."
        return "A."


class DeliveryItemSerializer(PublicOrderItemSerializer):
    class Meta(PublicOrderItemSerializer.Meta):
        fields = ['id', 'product_name', 'quantity', 'option_summary']
        read_only_fields = fields


class DeliveryOrderSerializer(serializers.ModelSerializer):
    store_handle = serializers.CharField(source="store.handle", read_only=True)
    store_name = serializers.CharField(source='store.name', read_only=True)
    store_is_business = serializers.BooleanField(source='store.owner.is_business', read_only=True)
    items = DeliveryItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = ['id', 'public_id', 'code', 'store_handle', 'store', 'store_name', 'store_is_business', 'state', 'fulfillment_mode', 'items',
                  'customer_phone', 'delivery_location', 'delivery_latitude',
                  'delivery_longitude', 'delivery_directions']
        read_only_fields = fields


class KitchenOrderSerializer(OrderSerializer):
    allergy_note = serializers.CharField(read_only=True)

    class Meta(OrderSerializer.Meta):
        fields = ['id', 'public_id', 'code', 'store_handle', 'store', 'store_name', 'store_is_business', 'state', 'fulfillment_mode', 'items', 'table_number',
                  'pos_custom_items', 'created_at', 'updated_at', 'scheduled_time', 'scheduled_start_time',
                  'reservation_time', 'reservation_guest_count', 'reservation_status', 'is_locked',
                  'is_instant_payment', 'total_amount', 'customer_display_name', 'allergy_note']
        read_only_fields = fields


class MerchantReceiptSerializer(OrderSerializer):
    """Only the fields used for fulfillment and thermal receipts."""
    class Meta(OrderSerializer.Meta):
        fields = ['id', 'public_id', 'code', 'store_handle', 'store', 'store_name', 'store_is_business', 'store_phone', 'store_location', 'created_at',
                  'table_number', 'customer_display_name', 'customer_phone', 'customer_contact',
                  'state', 'fulfillment_mode', 'items', 'pos_custom_items', 'total_amount',
                  'delivery_fee', 'discount_amount', 'discount_percent', 'settlement', 'delivery_location', 'delivery_directions']
        read_only_fields = fields


class SupportOrderSerializer(serializers.ModelSerializer):
    store_handle = serializers.CharField(source="store.handle", read_only=True)
    store_name = serializers.CharField(source='store.name', read_only=True)
    store_is_business = serializers.BooleanField(source='store.owner.is_business', read_only=True)
    customer_name = serializers.CharField(source='customer.username', read_only=True)

    class Meta:
        model = Order
        fields = ['id', 'public_id', 'code', 'store_handle', 'store', 'store_name', 'store_is_business', 'customer_name', 'fulfillment_mode', 'state',
                  'is_locked', 'delivery_code_attempts']
        read_only_fields = fields
