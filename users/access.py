"""Invalidate cached workspace permissions after a committed account change."""
from django.db.models.signals import pre_save, post_save, post_delete
from django.dispatch import receiver
from .models import User

ACCESS_FIELDS = ('role', 'employed_store_id', 'is_active', 'is_superuser', 'is_business', 'branch_admin_for_id')


def publish_access(user_id, *, revoked=False, stores=()):
    from billing.live import _publish_groups
    from stores.models import Store
    groups = {f'billing_owner_{user_id}': 'access_revoked' if revoked else 'access_changed',
              'billing_reviewers': 'directory_changed'}
    if stores:
        for owner in Store.objects.filter(pk__in=stores).values_list('owner_id', flat=True):
            groups.setdefault(f'billing_owner_{owner}', 'team')
    _publish_groups(groups)


@receiver(pre_save, sender=User)
def remember_access(sender, instance, raw, update_fields, **kwargs):
    instance._previous_access = None
    if raw or instance._state.adding:
        return
    if update_fields and not set(update_fields).intersection((*ACCESS_FIELDS, 'employed_store', 'branch_admin_for')):
        return
    instance._previous_access = sender.objects.filter(pk=instance.pk).values_list(*ACCESS_FIELDS).first()


@receiver(post_save, sender=User)
def notify_access(sender, instance, raw, created, **kwargs):
    old = getattr(instance, '_previous_access', None)
    if raw or created or not old:
        return
    current = tuple(getattr(instance, field) for field in ACCESS_FIELDS)
    if old[2] and not instance.is_active:
        from rest_framework_simplejwt.token_blacklist.models import OutstandingToken, BlacklistedToken
        for token in OutstandingToken.objects.filter(user=instance):
            BlacklistedToken.objects.get_or_create(token=token)
    if old != current:
        publish_access(instance.pk, revoked=not instance.is_active, stores={old[1], current[1]} - {None})


@receiver(post_delete, sender=User)
def revoke_removed(sender, instance, **kwargs):
    publish_access(instance.pk, revoked=True)

