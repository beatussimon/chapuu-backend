"""Cache only shared menu presentation. The database decides visibility and stock."""
from hashlib import sha256

from django.core.cache import cache
from django.db.models import Q
from django.http import HttpResponseNotModified
from django.utils.http import parse_etags
from django.utils.timezone import get_current_timezone_name
from redis.exceptions import RedisError
from rest_framework.response import Response

from catalog.models import Product

# Never share customer-specific data, order details or payment information here.
FIELDS = tuple(field.attname for field in Product._meta.concrete_fields)


def public_products():
    return Product.objects.filter(
        is_active=True, store__is_active=True, store__billing_paused=False,
    ).exclude(
        Q(requires_inventory=True, requires_kitchen=False) &
        (Q(stock__isnull=True) | Q(stock__quantity__lte=0))
    )


def digest(value):
    return sha256(repr(value).encode()).hexdigest()


def public_menu(view, request, queryset):
    # The same SELECT supplies active items, current prices, categories, ratings
    # and stock. No dependence on save signals (bulk updates bypass those).
    products = list(queryset)
    serializer = view.get_serializer()
    origin = (request.build_absolute_uri('/'), get_current_timezone_name())
    revision = digest((origin, [
        (tuple(getattr(p, name) for name in FIELDS), serializer.get_category_name(p),
         p.avg_rating, p.review_count)
        for p in products
    ]))
    stock = [(serializer.get_stock_quantity(p), serializer.get_computed_is_available(p))
             for p in products]
    etag = '"' + digest((revision, stock)) + '"'
    headers = {'ETag': etag, 'Cache-Control': 'private, no-cache, must-revalidate'}
    if etag in parse_etags(request.headers.get('If-None-Match', '')):
        return HttpResponseNotModified(headers=headers)
    if not products:
        return Response([], headers=headers)

    # One replaceable slot per store and origin. A delayed write of an earlier
    # revision can cost a miss but can never satisfy a newer read.
    key = f'menu:v3:{products[0].store_id}:{digest(origin)}'
    try:
        cached = cache.get(key)
    except RedisError:
        cached = None
    if cached is None or cached[0] != revision:
        rows = [dict(serializer.to_representation(p)) for p in products]
        for row in rows:
            row.pop('stock_quantity')
            row.pop('computed_is_available')
        try:
            cache.set(key, (revision, rows), timeout=3600)
        except RedisError:
            pass
    else:
        rows = cached[1]

    return Response([
        {**row, 'stock_quantity': qty, 'computed_is_available': available}
        for row, (qty, available) in zip(rows, stock)
    ], headers=headers)
