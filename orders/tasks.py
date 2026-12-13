from celery import shared_task
from django.utils import timezone
from datetime import timedelta
from orders.models import Order
from orders.services import OrderStateMachine
from reservations.models import Reservation
import logging

logger = logging.getLogger(__name__)

@shared_task
def expire_unpaid_orders():
    """
    Finds orders that have been awaiting payment for more than 15 minutes
    and transitions them to EXPIRED. Also cleans up ghost orders stuck in CREATED.
    """
    expiry_time = timezone.now() - timedelta(minutes=15)
    expired_orders = Order.objects.filter(state__in=[Order.State.AWAITING_PAYMENT, Order.State.CREATED], created_at__lte=expiry_time)

    for order in expired_orders:
        try:
            OrderStateMachine.transition_order(order, Order.State.EXPIRED, notes="Unpaid order timeout.")
            logger.info(f"Order #{order.id} marked as EXPIRED.")
        except Exception as e:
            logger.error(f"Failed to expire order #{order.id}: {type(e).__name__}")

@shared_task
def expire_no_show_reservations():
    from reservations.lifecycle import expire
    expire()


@shared_task(ignore_result=True)
def send_order_push(order_id, expected_state):
    # Do not send stale delivery updates after a later transition.
    order = Order.objects.select_related('store').filter(
        pk=order_id, state=expected_state, customer__isnull=False
    ).first()
    if not order:
        return
    try:
        from users.models import PushDevice
        import requests

        devices = PushDevice.objects.filter(user_id=order.customer_id)
        if devices.exists():
            messages = []

            title = f"Order Update: {order.store.name}"
            body = f"Order {order.code} is now {order.get_state_display()}."

            for device in devices:
                messages.append({
                    'to': device.push_token,
                    'sound': 'default',
                    'title': title,
                    'body': body,
                    'data': {'orderId': str(order.public_id), 'state': order.state},
                })

            response = requests.post(
                'https://exp.host/--/api/v2/push/send',
                headers={
                    'Accept': 'application/json',
                    'Accept-encoding': 'gzip, deflate',
                    'Content-Type': 'application/json',
                },
                json=messages,
                timeout=5
            )
            response.raise_for_status()
    except Exception as e:
        import logging
        logger = logging.getLogger(__name__)
        logger.error(f"Failed to send push notification for Order #{order.id}: {type(e).__name__}")
