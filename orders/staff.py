"""One source of truth for team queues and their notification feeds."""
from django.db.models import Q
from .models import Order

STAFF_STATES = {
    'DELIVERY': ('READY', 'OUT_FOR_DELIVERY'),
    'CHEF': ('PAID', 'QUEUED', 'PREPARING', 'READY'),
    'ACCOUNTANT': ('CREATED', 'AWAITING_PAYMENT'),
}


def staff_queue(user):
    if not user.employed_store_id or user.role not in STAFF_STATES:
        return Order.objects.none()
    orders = Order.objects.filter(
        store_id=user.employed_store_id, store__is_active=True, store__billing_paused=False,
        state__in=STAFF_STATES[user.role],
    )
    if user.role == 'DELIVERY':
        return orders.filter(fulfillment_mode='DELIVERY')
    if user.role == 'CHEF':
        return orders.exclude(Q(state='READY', fulfillment_mode='DELIVERY'))
    return orders

