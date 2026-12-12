from datetime import timedelta, datetime
from zoneinfo import ZoneInfo
from django.db import transaction
from django.utils import timezone
from django.db.models import Q
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from rest_framework.exceptions import ValidationError
from .models import Reservation

HOLD = timedelta(minutes=15)
GRACE = timedelta(minutes=30)
EAT = ZoneInfo('Africa/Dar_es_Salaam')


def require(condition, message):
    if not condition:
        raise ValidationError({'error': message})


def notify(booking, message=None, to_seller=False):
    if message:
        from stores.models import Notice
        Notice.objects.create(
            title=f'{booking.store.name} · Reservation #{booking.pk}',
            message=message,
            store_id=booking.store_id,
            target_user_id=booking.store.owner_id if to_seller else booking.customer_id,
            created_by_id=booking.customer_id if to_seller else booking.store.owner_id,
        )

    def send():
        layer = get_channel_layer()
        if layer:
            for pk in {booking.customer_id, booking.store.owner_id}:
                async_to_sync(layer.group_send)(f'inbox_{pk}', {'type': 'booking.update'})
    transaction.on_commit(send, robust=True)


def expire(store=None, scope=None):
    now = timezone.now()
    due = Reservation.objects.filter(
        Q(status='PENDING', reference='', created_at__lte=now-HOLD) |
        Q(status='PENDING', reservation_time__lte=now) |
        Q(status='CONFIRMED', reservation_time__lte=now-GRACE)
    )
    if scope is not None:
        due = due.filter(pk__in=scope.order_by().values('pk'))
    if store:
        due = due.filter(store=store)
    # Claim each still-due booking with a conditional write. Concurrent readers
    # and Beat can observe the same candidates, but only one sends the notice.
    for pk, previous in list(due.values_list('pk', 'status').order_by('pk')):
        with transaction.atomic():
            target = 'NO_SHOW' if previous == 'CONFIRMED' else 'CANCELLED'
            if not due.filter(pk=pk, status=previous).update(status=target):
                continue
            booking = Reservation.objects.select_related('store').defer('proof').get(pk=pk)
            notify(booking, 'Your visit was marked as missed.' if booking.status == 'NO_SHOW'
                   else 'Your table hold expired. Contact the restaurant if you paid.')


def validate_time(store, when, minutes):
    require(when > timezone.now(), 'Choose a future time.')
    local = when.astimezone(EAT)
    hours = store.working_hours.upper().strip()
    if hours in ('24 HOURS', '24/7', 'OPEN 24 HOURS'):
        return
    for fmt in ('%I:%M %p','%H:%M'):
        try:
            start, end = [datetime.strptime(t.strip(), fmt).time() for t in hours.split('-')]
            break
        except ValueError:
            continue
    else:
        raise ValidationError({'error':'Contact the restaurant to check opening hours.'})
    opening = datetime.combine(local.date(), start, EAT)
    closing = datetime.combine(local.date(), end, EAT)
    if end <= start:
        closing += timedelta(days=1)
        if local < opening:
            opening -= timedelta(days=1)
            closing -= timedelta(days=1)
    require(opening <= local and local + timedelta(minutes=minutes) <= closing,
            'Choose a visit within restaurant hours (' + hours + ' EAT).')
