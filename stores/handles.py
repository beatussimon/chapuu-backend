import re

from django.utils.text import slugify
from rest_framework.exceptions import ValidationError


def normalize(value):
    handle = value.strip().lower().removeprefix('@')
    if not re.fullmatch('[a-z0-9](?:[a-z0-9_-]{0,46}[a-z0-9])?', handle):
        raise ValidationError('Use 1–48 letters, digits, underscores or hyphens. Start and end with a letter or digit.')
    return handle


def claim(store, requested=None):
    from stores.models import StoreHandle
    base = slugify(store.name)[:48].strip('-_') or 'store'
    # A single unique namespace includes old links and deleted locations.
    for attempt in range(32):
        suffix = '' if not attempt else '-' + store.public_id.hex[:min(32, attempt + 4)]
        handle = requested or base[:48-len(suffix)].rstrip('-_') + suffix
        alias, created = StoreHandle.objects.get_or_create(handle=handle, defaults={'store': store})
        if created or alias.store_id == store.pk:
            return handle
        if requested:
            raise ValidationError({'handle': ['That store link is taken. Try another one.']})
    raise ValidationError({'handle': ['Choose another store link.']})
