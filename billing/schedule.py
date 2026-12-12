"""Commission periods close at the start of the due day, East Africa time."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.db import transaction
from django.db.models import Q, Sum, Count
from django.utils import timezone

from billing import live
from billing.models import BillingPolicy, CommissionLedgerEntry, MonthlyInvoice
from stores.models import Store
from users.models import User

EAT = ZoneInfo("Africa/Dar_es_Salaam")


def next_day(today, weekday):
    return today + timedelta(days=(weekday - today.weekday()) % 7 or 7)


@transaction.atomic
def schedule(changes=None):
    policy, _ = BillingPolicy.objects.select_for_update().get_or_create(pk=1)
    if not policy.next_due or changes:
        for key, value in (changes or {}).items():
            setattr(policy, key, value)
        if not policy.next_due or policy.next_due.weekday() != policy.due_weekday:
            policy.next_due = next_day(timezone.localdate(timezone=EAT), policy.due_weekday)
        policy.save()
    return policy


def expired(now):
    return Q(suspension_date__lt=now.date()) | Q(
        suspension_date=now.date(), suspend_hour__lte=now.hour)


@transaction.atomic
def reconcile(owner_id, now=None):
    """Keep customer history and manual store closures independent of billing."""
    now = (now or timezone.now()).astimezone(EAT)
    user = User.objects.select_for_update().get(pk=owner_id)
    if user.role not in ('CUSTOMER', 'SELLER') or user.is_superuser:
        return
    stores = Store.objects.select_for_update().filter(owner_id=owner_id)
    ids = list(stores.values_list('pk', flat=True))
    paused = stores.filter(billing_paused=True).exists()
    if user.role == 'CUSTOMER' and not paused:
        return
    statuses = ['UNPAID', 'OVERDUE']
    # Submitting a late receipt cannot reactivate an already suspended account.
    if paused:
        statuses.append('PENDING_REVIEW')
    block = MonthlyInvoice.objects.filter(
        expired(now), store_id__in=ids, status__in=statuses, total_commission__gt=0
    ).exists()
    if paused == block:
        return
    stores.update(billing_paused=block)
    user.role = 'CUSTOMER' if block else 'SELLER'
    # Role changes must not read or recompress the owner's profile image.
    User.objects.filter(pk=user.pk).update(role=user.role)
    from users.access import publish_access
    publish_access(user.pk)
    keys = ['all_categories_with_rail_images_v2', 'all_stores_list_page_1']
    for pk in ids:
        keys.extend([f'store_detail_{pk}', f'store_menu_thumbnails_{pk}'])
    def invalidate():
        from uuid import uuid4
        cache.delete_many(keys)
        cache.set('billing_listing_version', uuid4().hex, None)
    transaction.on_commit(invalidate, robust=True)
    live.invalidate(visibility=True, reviewers=False)
    return True


@transaction.atomic
def issue(now):
    policy = schedule()
    while policy.next_due <= now.date():
        due = policy.next_due
        end = datetime.combine(due, time.min, EAT)
        rows = CommissionLedgerEntry.objects.filter(
            invoice=None, created_at__gte=policy.starts_at, created_at__lt=end,
            commission_amount__gt=0
        )
        groups = rows.order_by().values('store_id').annotate(
            sales=Sum('order_amount'), fees=Sum('commission_amount'),
            orders=Count('pk', filter=Q(entry_type='COMMISSION')))
        groups = list(groups)
        for group in groups:
            invoice = MonthlyInvoice.objects.create(
                store_id=group['store_id'], year=due.year, month=due.month,
                period_start=policy.period_start or policy.starts_at.astimezone(EAT).date(),
                due_date=due,
                suspension_date=due + timedelta(days=1 + policy.grace_days),
                suspend_hour=policy.suspend_hour, total_order_amount=group['sales'],
                total_commission=group['fees'], order_count=group['orders'])
            rows.filter(store_id=group['store_id']).update(invoice=invoice)
        owners = Store.objects.filter(pk__in=[g['store_id'] for g in groups]).values_list('owner_id', flat=True)
        live.invalidate(set(owners))
        policy.period_start = due
        policy.next_due += timedelta(weeks=policy.interval_weeks)
        policy.save(update_fields=['period_start', 'next_due'])


def synchronize(now=None):
    now = (now or timezone.now()).astimezone(EAT)
    issue(now)
    open_items = MonthlyInvoice.objects.filter(period_start__isnull=False, total_commission__gt=0)
    late = open_items.filter(status='UNPAID', due_date__lt=now.date())
    changed = set(late.values_list('store__owner_id', flat=True))
    late.update(status='OVERDUE')
    owners = open_items.filter(expired(now), status__in=['UNPAID', 'OVERDUE'],
                               store__billing_paused=False).order_by().values_list('store__owner_id', flat=True).distinct()
    for owner in list(owners):
        if reconcile(owner, now):
            changed.add(owner)
    if changed:
        live.invalidate(changed)



class LocalBillingCatchup:
    """SQLite development without Beat. Reconcile once per active clock hour."""
    def __init__(self, get_response):
        from threading import Lock
        self.lock = Lock()
        self.last_hour = None
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith('/api/'):
            now = timezone.now()
            hour = now.replace(minute=0, second=0, microsecond=0)
            if self.last_hour != hour:
                with self.lock:
                    if self.last_hour != hour:
                        synchronize(now)
                        self.last_hour = hour
        return self.get_response(request)
