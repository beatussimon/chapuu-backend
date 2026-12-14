from collections import Counter
from datetime import timedelta
from math import isfinite
from zlib import crc32

from django.core.cache import cache
from django.db.models import Avg, F, IntegerField, Q, Value
from django.db.models.functions import Coalesce, NullIf
from django.utils import timezone
from rest_framework import permissions, serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.dietary import DietParameters, filter_diet
from catalog.models import Category, Product
from catalog.recommendations import score_products, score_stores
from catalog.serializers import CategorySerializer, ProductSerializer
from stores.geo_utils import annotate_distances, filter_by_radius
from stores.models import Store
from stores.serializers import StoreSerializer


MAX_CATALOG_ID = 2**63 - 1
TRENDING_DAYS = 7
TRENDING_SHARDS = 8
TRENDING_ENTRIES_PER_SHARD = 128
TRENDING_RESULT_LIMIT = 10


def active_catalog(kind):
    if kind == 'store':
        return Store.objects.filter(is_active=True, billing_paused=False)
    if kind == 'category':
        return Category.objects.filter(Q(store__isnull=True) | Q(store__is_active=True, store__billing_paused=False))
    return Product.objects.filter(is_active=True, store__is_active=True, store__billing_paused=False).exclude(
        Q(requires_inventory=True, requires_kitchen=False)
        & (Q(stock__isnull=True) | Q(stock__quantity__lte=0))
    )


class SearchParameters(DietParameters):
    q = serializers.CharField(max_length=255, allow_blank=True, default='')
    type = serializers.ChoiceField(choices=['all', 'products', 'stores', 'categories'], default='all')
    lat = serializers.FloatField(min_value=-90, max_value=90, required=False)
    lng = serializers.FloatField(min_value=-180, max_value=180, required=False)
    radius = serializers.FloatField(min_value=0, max_value=20040, default=2.0)
    category = serializers.IntegerField(min_value=1, max_value=MAX_CATALOG_ID, required=False)
    category_name = serializers.CharField(max_length=100, required=False)
    sort = serializers.ChoiceField(
        choices=['relevance', 'distance', 'name', 'rating', 'popular'], default='relevance',
    )
    store_type = serializers.ChoiceField(choices=Store.StoreType.values, required=False)
    is_open = serializers.BooleanField(required=False)
    max_price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0, required=False)
    max_prep = serializers.IntegerField(min_value=0, max_value=2**31 - 1, required=False)
    min_rating = serializers.FloatField(min_value=0, max_value=5, required=False)
    limit = serializers.IntegerField(min_value=1, max_value=100, default=20)
    offset = serializers.IntegerField(min_value=0, max_value=MAX_CATALOG_ID, default=0)

    def validate(self, data):
        if ('lat' in data) != ('lng' in data):
            raise ValidationError("Latitude and longitude must be supplied together.")
        for name in ('lat', 'lng', 'radius', 'min_rating'):
            if name in data and not isfinite(data[name]):
                raise ValidationError({name: 'Enter a finite number.'})
        return data


def sort_search_results(results, sort):
    if sort == 'distance':
        def distance_key(item):
            distance = getattr(item, 'distance_km_unrounded', None)
            return (distance is None, distance, item.pk)

        results.sort(key=distance_key)
    elif sort == 'name':
        results.sort(key=lambda item: (item.name.casefold(), item.pk))
    elif sort == 'rating':
        results.sort(key=lambda item: (item.review_average is None, -(item.review_average or 0), item.pk))
    elif sort == 'popular':
        results.sort(key=lambda item: (-item.review_total, item.pk))


class UniversalSearchView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        parameters = SearchParameters(data=request.query_params.dict())
        parameters.is_valid(raise_exception=True)
        filters = parameters.validated_data
        q = filters['q']
        search_type, sort = filters['type'], filters['sort']
        limit, offset = filters['limit'], filters['offset']
        lat, lng = filters.get('lat'), filters.get('lng')
        radius = filters['radius']
        location_active = lat is not None and lng is not None

        stores = active_catalog('store').order_by('pk')
        if 'store_type' in filters:
            stores = stores.filter(store_type=filters['store_type'])
        if 'is_open' in filters:
            stores = stores.filter(is_open=filters['is_open'])
        if 'min_rating' in filters:
            stores = stores.annotate(search_avg_rating=Avg('reviews__rating')).filter(
                search_avg_rating__gte=filters['min_rating'],
            )

        # Store filters apply to products through their parent store.
        eligible_store_ids = stores.values('pk')
        if location_active and radius > 0:
            located_stores = annotate_distances(
                stores.only('pk', 'latitude', 'longitude'), lat, lng, sort_by_distance=False,
            )
            eligible_store_ids = [store.pk for store in filter_by_radius(located_stores, radius)]
            stores = stores.filter(pk__in=eligible_store_ids)

        products = active_catalog('product').filter(store_id__in=eligible_store_ids).order_by('pk')
        products = filter_diet(products, filters)
        categories = active_catalog('category').filter(
            Q(store__isnull=True) | Q(store_id__in=eligible_store_ids)
        ).order_by('pk')
        if 'category_name' in filters:
            named_categories = active_catalog('category').filter(name__iexact=filters['category_name'])
            categories = categories.filter(
                Q(pk__in=named_categories.values('pk')) | Q(parent_id__in=named_categories.values('pk'))
            )
            products = products.filter(category_id__in=categories.values('pk'))
            stores = stores.filter(
                Q(pk__in=categories.values('store_id')) | Q(pk__in=products.values('store_id'))
            )

        if q:
            categories = categories.filter(name__icontains=q)
            matched_products = products.filter(
                Q(name__icontains=q) | Q(description__icontains=q)
                | Q(category_id__in=categories.values('pk'))
            )
            stores = stores.filter(
                Q(name__icontains=q) | Q(location__icontains=q)
                | Q(pk__in=categories.values('store_id'))
                | Q(pk__in=matched_products.values('store_id'))
            )
            # A word in a store name should not add its entire menu to dish results.
            # Keep store-name searches useful when there are no matching dishes.
            if search_type in ('all', 'products'):
                products = (matched_products if matched_products.exists()
                            else products.filter(store__name__icontains=q))

        if 'category' in filters:
            products = products.filter(category_id=filters['category'])
        if 'max_price' in filters:
            products = products.filter(price__lte=filters['max_price'])
        products = products.annotate(search_prep_time=Coalesce(
            NullIf('estimated_prep_time_minutes', Value(0)),
            'store__kitchen_settings__default_prep_time_minutes',
            Value(15),
            output_field=IntegerField(),
        ))
        if 'max_prep' in filters:
            products = products.filter(search_prep_time__lte=filters['max_prep'])

        if 'diet' in filters:
            stores = stores.filter(pk__in=products.order_by().values('store_id'))
            categories = categories.filter(pk__in=products.order_by().values('category_id'))

        scoring_radius = radius or 2.0
        end = offset + limit
        context = {'request': request}
        results = {}
        counts = []
        if search_type in ('all', 'stores'):
            ranked = score_stores(
                list(stores.select_related('owner', 'kitchen_settings').prefetch_related('payment_methods', 'gallery_images')),
                lat, lng, scoring_radius, request.user, q,
            )
            sort_search_results(ranked, sort)
            counts.append(len(ranked))
            page = ranked[offset:end]
            results['stores'] = StoreSerializer(page, many=True, context=context).data
            for item, store in zip(results['stores'], page):
                item['relevance_score'] = store.relevance_score

        if search_type in ('all', 'products'):
            ranked = score_products(
                list(products.select_related('store', 'category', 'stock').annotate(
                    store_is_business=F('store__owner__is_business'),
                )),
                lat, lng, scoring_radius, request.user, q,
            )
            sort_search_results(ranked, sort)
            counts.append(len(ranked))
            page = ranked[offset:end]
            # Only compute product ratings for this result page.
            from catalog.stats_views import annotate_product_reviews
            ratings = {
                row.pk: row for row in annotate_product_reviews(
                    Product.objects.filter(pk__in=[item.pk for item in page]).only('pk')
                )
            }
            for product in page:
                rating = ratings.get(product.pk)
                if rating:
                    product.avg_rating = rating.avg_rating
                    product.review_count = rating.review_count
            results['products'] = ProductSerializer(page, many=True, context=context).data
            for item, product in zip(results['products'], page):
                item.update({
                    'distance_km': product.distance_km,
                    'relevance_score': product.relevance_score,
                    'store_name': product.store.name,
                    'store_is_open': product.store.is_open,
                    'prep_time_minutes': product.search_prep_time,
                })

        if search_type in ('all', 'categories'):
            counts.append(categories.count())
            results['categories'] = CategorySerializer(categories[offset:end], many=True, context=context).data

        def page_url(page_offset):
            params = request.query_params.copy()
            params['offset'] = page_offset
            params['limit'] = limit
            return request.build_absolute_uri(f'{request.path}?{params.urlencode()}')

        return Response({
            'query': q,
            'results': results,
            'total_count': sum(counts),
            'location_active': location_active,
            'next': page_url(end) if any(count > end for count in counts) else None,
            'previous': page_url(max(0, offset - limit)) if offset else None,
        })


def trending_key(day, shard):
    return f'catalog:search-trending:v1:{day.isoformat()}:{shard}'


class TrendingSearchView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        today = timezone.now().date()
        keys = [
            trending_key(today - timedelta(days=age), shard)
            for age in range(TRENDING_DAYS)
            for shard in range(TRENDING_SHARDS)
        ]
        counts = Counter()
        for shard_counts in cache.get_many(keys).values():
            counts.update(shard_counts)

        choices = {}
        for kind in ('product', 'store', 'category'):
            ids = [pk for entry_kind, pk in counts if entry_kind == kind]
            if ids:
                extra = {'is_business': F('owner__is_business')} if kind == 'store' else {}
                for row in active_catalog(kind).filter(pk__in=ids).values('id', 'name', **extra):
                    choices[kind, row['id']] = {'kind': kind, **row}

        ranked = sorted(choices, key=lambda entry: (-counts[entry], *entry))
        return Response({'results': [
            choices[kind, pk]
            for kind, pk in ranked[:TRENDING_RESULT_LIMIT]
        ]})

    def post(self, request):
        if not isinstance(request.data, dict) or set(request.data) != {'kind', 'id'}:
            raise ValidationError("Supply only a catalog kind and integer ID.")

        kind, entry_id = request.data['kind'], request.data['id']
        if kind not in ('product', 'store', 'category') or type(entry_id) is not int or not 0 < entry_id <= MAX_CATALOG_ID:
            raise ValidationError("Supply a valid catalog kind and positive integer ID.")
        if not active_catalog(kind).filter(pk=entry_id).exists():
            return Response(status=status.HTTP_404_NOT_FOUND)

        entry = (kind, entry_id)
        shard = crc32(f'{kind}:{entry_id}'.encode()) % TRENDING_SHARDS
        key = trending_key(timezone.now().date(), shard)
        lock_key = f'{key}:lock'
        # Serialize changes within a shard across processes that share the cache.
        if not cache.add(lock_key, True, timeout=5):
            return Response(status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            counts = cache.get(key, {})
            # Keep the strongest counts when a shard reaches capacity.
            if entry not in counts and len(counts) >= TRENDING_ENTRIES_PER_SHARD:
                del counts[min(counts, key=counts.get)]
            counts[entry] = counts.get(entry, 0) + 1
            cache.set(key, counts, timeout=TRENDING_DAYS * 86400)
        finally:
            cache.delete(lock_key)

        return Response(status=status.HTTP_204_NO_CONTENT)
