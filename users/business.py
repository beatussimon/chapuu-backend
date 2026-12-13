"""Business owners and delegated staff. All authority comes from current membership."""
from collections import Counter
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Trunc
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from billing.live import team_changed
from billing.models import CommissionLedgerEntry
from orders.models import Order
from stores.models import KitchenSettings, Store
from stores.branches import brand_name, location_fields, main_location
from .models import User
from .serializers import StaffSerializer

STAFF_ROLES = ('CHEF', 'DELIVERY', 'ACCOUNTANT')


REPORT_TZ = ZoneInfo('Africa/Dar_es_Salaam')


def report_period(params):
    now = timezone.now().astimezone(REPORT_TZ)
    if 'from' not in params and 'to' not in params:
        # Older clients use a rolling window.
        days = serializers.ChoiceField(choices=[7, 30, 90]).run_validation(params.get('days', 30))
        return now - timedelta(days=days), now, days
    date_field = serializers.DateField()
    start = date_field.run_validation(params.get('from'))
    end = date_field.run_validation(params.get('to'))
    if start.year < 1000 or start > end or end > now.date():
        raise ValidationError({'detail': 'Choose a valid date range ending today or earlier.'})
    return (datetime.combine(start, time.min, REPORT_TZ),
            min(now, datetime.combine(end + timedelta(days=1), time.min, REPORT_TZ)),
            (end - start).days + 1)


def order_report(rows, start, end, days):
    unit = 'hour' if days == 1 else 'day' if days <= 93 else 'month'
    stores = {row['id']: row for row in rows}
    for row in rows:
        row.update(orders=0, completed=0, sales=0)
        if len(stores) > 1:
            row['trend'] = {}

    # Keep zero-order intervals on the time axis, including quiet dates at either end.
    point = start.replace(minute=0, second=0, microsecond=0)
    if unit != 'hour':
        point = point.replace(hour=0)
    if unit == 'month':
        point = point.replace(day=1)
    series = {}
    while point < end:
        series[point] = {'at': point.isoformat(), 'orders': 0, 'sales': 0}
        if unit == 'month':
            point = (point + timedelta(days=32)).replace(day=1)
        else:
            point += timedelta(hours=1) if unit == 'hour' else timedelta(days=1)

    # One scoped query keeps the branch totals, status mix and trend in sync.
    groups = Order.objects.filter(
        store_id__in=stores.keys(), created_at__gte=start, created_at__lt=end,
    ).order_by().values(
        'store_id', 'state', 'fulfillment_mode', bucket=Trunc('created_at', unit, tzinfo=REPORT_TZ),
    ).annotate(count=Count('pk'), amount=Sum('total_amount', filter=Q(state=Order.State.COMPLETED), default=0))
    counts = Counter()
    fulfillment = Counter()
    for group in groups:
        row = stores[group['store_id']]
        bucket = series[group['bucket']]
        counts[group['state']] += group['count']
        # Branch series share the overall time axis. Omit inactive buckets to keep
        # the response proportional to activity, even for many locations.
        targets = [row, bucket]
        if len(stores) > 1:
            targets.append(row['trend'].setdefault(bucket['at'], {'orders': 0, 'sales': 0}))
        for target in targets:
            target['orders'] += group['count']
            target['sales'] += group['amount']  # Filtered to completed orders above.
        if group['state'] == Order.State.COMPLETED:
            row['completed'] += group['count']
            fulfillment[group['fulfillment_mode'] or 'OTHER'] += group['count']
    labels = dict(Order.State.choices)
    return {
        'interval': unit, 'trend': list(series.values()),
        'fulfillment_breakdown': [{'fulfillment_mode': mode, 'count': count}
                                  for mode, count in fulfillment.most_common()],
        'statuses': [{'state': state, 'label': labels.get(state, state), 'count': count}
                     for state, count in counts.most_common()],
    }


def owner_overview(ids, start, end, report, totals):
    # Match seller analytics: fees belong to the posting period, even if the
    # order was placed earlier. Never infer fees from a branch's current rate.
    fees = CommissionLedgerEntry.objects.filter(
        store_id__in=ids, created_at__gte=start, created_at__lt=end,
    ).order_by().values(
        bucket=Trunc('created_at', report['interval'], tzinfo=REPORT_TZ),
    ).annotate(amount=Sum('commission_amount'))
    posted = {item['bucket'].isoformat(): item['amount'] for item in fees}
    commission = sum(posted.values())
    sales, completed, orders = totals['sales'], totals['completed'], totals['orders']
    return {
        'kpi': {
            'total_revenue': sales, 'total_commission': commission, 'net_revenue': sales - commission,
            'total_orders': orders, 'completed_orders': completed,
            'cancelled_orders': next((item['count'] for item in report['statuses']
                                      if item['state'] == Order.State.CANCELLED), 0),
            'avg_order_value': round(sales / completed, 2) if completed else 0,
            'completion_rate': round(100 * completed / orders, 1) if orders else 0,
        },
        'revenue_by_period': [
            {'day': point['at'], 'revenue': point['sales'],
             'net_revenue': point['sales'] - posted.get(point['at'], 0)}
            for point in report['trend']
        ],
    }


def store_id(value):
    return serializers.IntegerField(min_value=1, max_value=2**63 - 1).run_validation(value)


class NewLocation(serializers.ModelSerializer):
    class Meta:
        model = Store
        fields = ('name', 'store_type', 'location', 'contact_phone')


def scope(user):
    if user.is_active and user.role == 'SELLER' and user.is_business:
        return True, Store.objects.filter(owner=user)
    if (user.is_active and user.role in STAFF_ROLES and user.branch_admin_for_id
            and user.branch_admin_for_id == user.employed_store_id):
        return False, Store.objects.filter(
            pk=user.employed_store_id, is_active=True, billing_paused=False,
            owner__role='SELLER', owner__is_active=True, owner__is_business=True,
        )
    raise PermissionDenied('Business ownership or a location assignment is required.')


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def locations(request):
    owner, stores = scope(request.user)
    if request.method == 'POST':
        if not owner:
            raise PermissionDenied()
        form = NewLocation(data=request.data)
        form.is_valid(raise_exception=True)
        with transaction.atomic():
            seller = get_object_or_404(
                User.objects.select_for_update(), pk=request.user.pk,
                role='SELLER', is_active=True, is_business=True,
            )
            if stores.filter(billing_paused=True).exists():
                raise PermissionDenied('Settle outstanding billing before adding a location.')
            if stores.filter(location__iexact=form.validated_data['location'],
                             name__iexact=form.validated_data['name']).exists():
                raise ValidationError({'name': 'This location already exists.'})
            store = form.save(owner=seller, is_open=False, **location_fields(seller, form.validated_data['name']))
            KitchenSettings.objects.get_or_create(store=store)
        return Response({'id': store.pk}, status=201)

    start, end, days = report_period(request.query_params)
    rows = list(stores.order_by('name', 'pk').values(
        'id', 'public_id', 'handle', 'name', 'location', 'is_open', 'store_type', 'is_active', 'billing_paused',
        is_business=F('owner__is_business'),
    ))
    # Reporting is independent of the workspace used for orders and POS.
    # Build the selector from the same authorized rows, before aggregating.
    choices = None
    if 'location' in request.query_params:
        if not owner:
            raise PermissionDenied('Only business owners can select a location.')
        selected = serializers.UUIDField().run_validation(request.query_params['location'])
        choices = [{key: row[key] for key in ('public_id', 'name', 'location')} for row in rows]
        rows = [row for row in rows if row['public_id'] == selected]
        if not rows:
            raise ValidationError({'detail': 'Location unavailable. Choose another location.'})
    ids = [row['id'] for row in rows]
    report = order_report(rows, start, end, days)
    if choices is not None:
        report['locations'] = choices
    headcounts = dict(User.objects.filter(
        employed_store_id__in=ids, is_active=True, role__in=STAFF_ROLES,
    ).values('employed_store_id').annotate(size=Count('pk')).values_list('employed_store_id', 'size'))
    for row in rows:
        row['staff'] = headcounts.get(row['id'], 0)
    totals = {key: sum(row[key] for row in rows) for key in ('orders', 'completed', 'sales', 'staff')}
    if owner:
        report.update(owner_overview(ids, start, end, report, totals))
    main = main_location(request.user) if owner else None
    return Response({'owner': owner, 'days': days, 'stores': rows, 'totals': totals, **report,
                     'main_id': main.pk if main else None, 'brand': brand_name(main.name) if main else ''})


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
@transaction.atomic
def branch(request, pk):
    # Recheck assignments inside the write transaction, including revocations.
    write = request.method == 'POST'
    actor = User.objects.select_for_update().get(pk=request.user.pk) if write else request.user
    owner, stores = scope(actor)
    from config.references import reference
    store = get_object_or_404(stores.select_for_update() if write else stores, **reference(pk))
    team = User.objects.filter(employed_store=store, role__in=STAFF_ROLES).order_by('username')
    if not write:
        return Response(list(team.values(
            'id', 'public_id', 'username', 'role', 'is_active', 'branch_admin_for',
        )))
    if not store.is_active or store.billing_paused:
        raise PermissionDenied('This location is unavailable.')
    action = request.data.get('action')
    if action in ('open', 'close'):
        store.is_open = action == 'open'
        store.save(update_fields=['is_open'])
        return Response({'is_open': store.is_open})

    if action == 'hire':
        form = StaffSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        if form.validated_data.get('role') not in STAFF_ROLES:
            raise ValidationError({'role': 'Choose a staff role.'})
        form.save(employed_store=store, is_active=True)
    elif action in ('grant', 'revoke', 'suspend', 'reactivate'):
        if not owner and action != 'suspend':
            raise PermissionDenied('Only the owner can grant, revoke or restore access.')
        member = get_object_or_404(
            team.select_for_update(), pk=store_id(request.data.get('member')),
        )
        if not owner and (member.pk == actor.pk or member.branch_admin_for_id):
            raise PermissionDenied('Only the owner can manage other branch admins.')
        if action in ('grant', 'revoke'):
            if action == 'grant' and not member.is_active:
                raise ValidationError({'member': 'Reactivate this person before assigning access.'})
            member.branch_admin_for = store if action == 'grant' else None
            member.save(update_fields=['branch_admin_for'])
        else:
            member.is_active = action == 'reactivate'
            member.save(update_fields=['is_active'])
    else:
        raise ValidationError({'action': 'Choose a team or opening action.'})
    # Existing access signals notify the affected member and owner on changes.
    if action == 'hire':
        team_changed(store.owner_id)
    return Response(status=204)
