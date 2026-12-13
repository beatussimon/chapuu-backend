"""Settle a seated party once. Only new lines create revenue and consume stock."""
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from orders.models import Order
from orders.serializers import OrderSerializer
from orders.services import OrderStateMachine
from payments.models import Payment
from .lifecycle import notify, require
from .models import Reservation, TableSession, TableSettlement


class Extra(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    quantity = serializers.IntegerField(min_value=1, max_value=999)
    price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('0.01'))


class SettlementRequest(serializers.Serializer):
    store = serializers.IntegerField()
    items = serializers.ListField(child=serializers.DictField(), max_length=500)
    pos_custom_items = Extra(many=True, default=list)
    discount_amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0, default=0)
    expected_balance = serializers.DecimalField(max_digits=11, decimal_places=2)
    expected_prepaid = serializers.DecimalField(max_digits=10, decimal_places=2)
    settled = serializers.BooleanField()


def verified_meal(booking):
    meal = Order.objects.select_for_update().filter(reservation=booking).first()
    if not meal or meal.state in ('CANCELLED','EXPIRED','REFUNDED'):
        return None
    require(meal.store_id == booking.store_id and meal.customer_id == booking.customer_id
            and meal.state in ('READY','COMPLETED'),
            'Verify payment and finish preparing the meal before settling this table.')
    require(meal.payments.filter(status='VERIFIED', amount=meal.total_amount).exists(),
            'Confirm the meal payment before settling this table.')
    return meal


@transaction.atomic
def settle(session, request):
    form = SettlementRequest(data=request.data)
    form.is_valid(raise_exception=True)
    data = form.validated_data
    require(data['settled'] and data['store'] == session.store_id, 'Check the store and confirm settlement.')
    # Conditional first write also serializes double submits on SQLite. All errors roll it back.
    require(TableSession.objects.filter(pk=session.pk,is_active=True).update(
        is_active=False,ended_at=timezone.now()), 'This table has already closed.')
    booking = Reservation.objects.select_for_update().get(pk=session.reservation_id)
    require(booking.status == 'ACTIVE' and booking.verified_at and booking.deposit_amount > 0
            and booking.store_id == session.store_id and booking.table_id == session.table_id
            and not booking.outcome, 'A seated reservation with a verified deposit is required.')
    meal = verified_meal(booking)
    prepaid = meal.total_amount if meal else Decimal('0')
    require(data['expected_prepaid'] == prepaid, 'Meal payment changed. Refresh before settling.')
    extras = [{**item, 'price':str(item['price'])} for item in data['pos_custom_items']]
    sale = OrderSerializer(data={
        'store':booking.store_id, 'table':booking.table_id, 'fulfillment_mode':'DINE_IN',
        'is_instant_payment':True, 'payment_message':'POS Terminal: '+booking.customer.username,
        'items':data['items'], 'pos_custom_items':extras, 'discount_amount':data['discount_amount'],
    }, context={'request':request})
    sale.is_valid(raise_exception=True)
    order = sale.save(customer=booking.customer)
    require(order.total_amount > 0 or not data['discount_amount'], 'Discount must be less than new charges.')
    balance = order.total_amount - booking.deposit_amount
    require(balance == data['expected_balance'], 'The balance changed. Refresh before taking payment.')
    bill = prepaid + order.total_amount
    require(bill < Decimal('100000000'), 'Bill exceeds the supported amount.')
    receipt = {
        'reservation':booking.pk, 'deposit':str(booking.deposit_amount),
        'preorder':meal.pk if meal else None, 'preorder_code':meal.code if meal else None, 'prepaid':str(prepaid),
        'bill':str(bill), 'collected':str(max(balance,0)), 'returned':str(max(-balance,0)),
        'meals':[{'name':line.product.name,'quantity':line.quantity,'options':line.option_summary,
                  'amount':str(line.unit_price*line.quantity)}
                 for line in meal.items.select_related('product')] if meal else [],
    }
    TableSettlement.objects.create(order=order, reservation=booking, breakdown=receipt)
    Payment.objects.create(order=order, reservation=booking, amount=max(balance,0),
                           status=Payment.Status.WAIVED, notes='Table balance after deposit')
    if meal and meal.state == 'READY':
        OrderStateMachine.transition_order(meal, 'COMPLETED', performed_by=request.user, notes='Served at table')
    order = OrderStateMachine.transition_order(order, 'PAID', performed_by=request.user, notes='Table settled')
    if order.state == 'PAID':
        order = OrderStateMachine.transition_order(order, 'READY', performed_by=request.user, notes='Served at table')
    order = OrderStateMachine.transition_order(order, 'COMPLETED', performed_by=request.user, notes='Table closed')
    booking.bill_total, booking.outcome, booking.status = bill, 'CREDITED', 'COMPLETED'
    booking.resolved_by, booking.resolved_at = request.user, timezone.now()
    booking.save(update_fields=['bill_total','outcome','status','resolved_by','resolved_at'])
    notify(booking,'Your deposit was applied. Your final receipt is in Orders.')
    return order
