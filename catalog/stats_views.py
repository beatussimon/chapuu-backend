from math import isfinite

from django.db.models import Avg, Count, Exists, F, FloatField, IntegerField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import ASin, Cast, Coalesce, Cos, Least, Lower, NullIf, Radians, Sin, Sqrt
from rest_framework import permissions, serializers, viewsets
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from catalog.dietary import DietParameters, filter_diet
from catalog.models import Category, Product, RecipeIngredient
from catalog.recommendations import score_stores
from catalog.thumbnails import product_thumbnail_url
from orders.models import Order, OrderItem
from reviews.models import StoreReview
from stores.models import Store


class BillboardParameters(DietParameters):
    choices = serializers.BooleanField(default=False)
    collection = serializers.ChoiceField(choices=['quick', 'popular', 'rated'], required=False)
    lat = serializers.FloatField(min_value=-90, max_value=90, required=False)
    lng = serializers.FloatField(min_value=-180, max_value=180, required=False)
    radius = serializers.FloatField(max_value=20040, default=15)
    is_open = serializers.BooleanField(required=False)
    store_type = serializers.ChoiceField(choices=Store.StoreType.values, required=False)
    max_price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0, required=False)
    max_prep = serializers.IntegerField(min_value=0, max_value=2**31 - 1, required=False)
    min_rating = serializers.FloatField(min_value=0, max_value=5, required=False)
    category_name = serializers.CharField(max_length=100, required=False)
    sort = serializers.ChoiceField(
        choices=['relevance', 'distance', 'rating', 'name', 'popular'], default='relevance',
    )

    def validate(self, data):
        if ('lat' in data) != ('lng' in data):
            raise serializers.ValidationError('Latitude and longitude must be supplied together.')
        for name in ('lat', 'lng', 'radius', 'min_rating'):
            if name in data and not isfinite(data[name]):
                raise serializers.ValidationError({name: 'Enter a finite number.'})
        if data['radius'] <= 0:
            raise serializers.ValidationError({'radius': 'Enter a radius greater than 0 km.'})
        return data


class BillboardPagination(PageNumberPagination):
    page_size = 16
    page_size_query_param = 'page_size'
    max_page_size = 48


def locate_queryset(queryset, filters, prefix=''):
    if 'lat' not in filters:
        return queryset.annotate(distance_km=Value(None, output_field=FloatField()))

    latitude = F(f'{prefix}latitude')
    longitude = F(f'{prefix}longitude')
    lat, lng, radius = filters['lat'], filters['lng'], filters['radius']
    lat_delta = Sin(Radians(Cast(latitude, FloatField()) - lat) / 2.0)
    lng_delta = Sin(Radians(Cast(longitude, FloatField()) - lng) / 2.0)
    haversine = lat_delta * lat_delta + Cos(Radians(Value(lat))) * Cos(Radians(Cast(latitude, FloatField()))) * lng_delta * lng_delta
    latitude_margin = radius / 111.19
    return queryset.filter(**{
        f'{prefix}latitude__gte': lat - latitude_margin,
        f'{prefix}latitude__lte': lat + latitude_margin,
        f'{prefix}longitude__isnull': False,
    }).annotate(
        distance_km=12742.0 * ASin(Sqrt(Least(Value(1.0), haversine))),
    ).filter(distance_km__lte=radius)


def annotate_product_reviews(products):
    reviews = StoreReview.objects.filter(product_id=OuterRef('pk')).order_by().annotate(group=Value(1)).values('group').annotate(
        mean=Avg('rating'), votes=Count('pk'),
    )
    return products.annotate(
        avg_rating=Subquery(reviews.values('mean')),
        review_count=Coalesce(Subquery(reviews.values('votes')), Value(0)),
    )


def billboard_products(filters):
    unavailable_recipe = RecipeIngredient.objects.filter(product_id=OuterRef('pk')).filter(
        Q(ingredient__stock__isnull=True) | Q(ingredient__stock__quantity__lt=F('quantity_required')),
    )
    products = Product.objects.select_related('store', 'category').filter(
        is_active=True, store__is_active=True, store__billing_paused=False,
    ).filter(
        Q(requires_inventory=False) | Q(stock__quantity__gte=1),
        Q(requires_kitchen=False) | ~Exists(unavailable_recipe),
    ).annotate(
        store_is_business=F('store__owner__is_business'),
        prep_minutes=Coalesce(
            NullIf('estimated_prep_time_minutes', Value(0)),
            'store__kitchen_settings__default_prep_time_minutes',
            Value(15),
            output_field=IntegerField(),
        ),
    )
    for parameter, lookup in (
        ('is_open', 'store__is_open'), ('store_type', 'store__store_type'),
        ('max_price', 'price__lte'), ('max_prep', 'prep_minutes__lte'),
    ):
        if parameter in filters:
            products = products.filter(**{lookup: filters[parameter]})
    if 'category_name' in filters:
        categories = Category.objects.filter(Q(store__isnull=True) | Q(store__is_active=True, store__billing_paused=False))
        roots = categories.filter(name__iexact=filters['category_name'])
        matching = categories.filter(Q(pk__in=roots) | Q(parent_id__in=roots))
        products = products.filter(category_id__in=matching)

    return locate_queryset(filter_diet(products, filters), filters, 'store__')


def collection_products(products, collection, filters):
    products = annotate_product_reviews(products)
    if collection == 'rated' or 'min_rating' in filters:
        minimum = max(filters.get('min_rating', 0), 4.5 if collection == 'rated' else 0)
        products = products.filter(avg_rating__gte=minimum)
    if collection == 'quick':
        products = products.filter(prep_minutes__lte=15)

    sales = OrderItem.objects.filter(
        product_id=OuterRef('pk'), order__state=Order.State.COMPLETED,
    ).order_by().values('product_id').annotate(total=Sum('quantity'))
    products = products.annotate(times_ordered=Coalesce(Subquery(sales.values('total')), Value(0)))
    rating_order = (F('avg_rating').desc(nulls_last=True), '-review_count')
    relevance_order = {
        'quick': ('prep_minutes',),
        'popular': ('-times_ordered',),
        'rated': rating_order,
    }[collection]
    order = {
        'relevance': relevance_order,
        'distance': (F('distance_km').asc(nulls_last=True),) if 'lat' in filters else relevance_order,
        'rating': rating_order,
        'name': (Lower('name'),),
        'popular': ('-times_ordered',),
    }[filters['sort']]
    return products.order_by(*order, 'pk')


def serialize_food_item(product, request):
    return {
        'id': product.pk,
        'public_id': str(product.public_id),
        'slug': product.slug,
        'name': product.name,
        'category_public_id': str(product.category.public_id) if product.category_id else None,
        'category_name': product.category.name if product.category_id else 'Uncategorized',
        'is_vegetarian': product.is_vegetarian or product.is_vegan,
        'is_vegan': product.is_vegan,
        'store_id': product.store_id,
        'store_name': product.store.name,
        'store_handle': product.store.handle,
        'store_is_business': product.store_is_business,
        'has_options': bool(product.options),
        'store_is_open': product.store.is_open,
        'price': str(product.price),
        'times_ordered': product.times_ordered,
        'estimated_prep_time_minutes': product.prep_minutes,
        'rating': round(product.avg_rating, 1) if product.avg_rating is not None else None,
        'review_count': product.review_count,
        'distance_km': round(product.distance_km, 2) if product.distance_km is not None else None,
        'thumbnail_url': product_thumbnail_url(product),
        'image_url': request.build_absolute_uri(product.image.url) if product.image else None,
    }


def billboard_top_stores(stores, filters, request):
    stores = locate_queryset(stores, filters).annotate(
        is_business=F('owner__is_business'),
        completed_orders=Count('orders', filter=Q(orders__state=Order.State.COMPLETED)),
    )
    if 'lat' in filters:
        ranked = score_stores(
            list(stores.order_by('pk')), filters['lat'], filters['lng'],
            filters['radius'], request.user,
        )[:6]
    else:
        ranked = stores.order_by('-completed_orders', 'pk')[:6]
    return [
        {
            'id': store.pk,
            'handle': store.handle, 'public_id': str(store.public_id),
            'name': store.name,
            'is_business': store.is_business,
            'location': store.location,
            'completed_orders': store.completed_orders,
            'distance_km': round(store.distance_km, 2) if store.distance_km is not None else None,
            'image_url': request.build_absolute_uri(store.image.url) if store.image else None,
        }
        for store in ranked
    ]


def preference_choices(products):
    # Use the same distance, availability and stock checks as the feed.
    # Return category names for food, specific products within beverage groups.
    from catalog.dietary import beverage_categories
    drinks = beverage_categories()
    food = products.exclude(drinks).exclude(category_id=None).order_by(
        'category__name', 'category__public_id',
    ).values_list('category__public_id', 'category__name').distinct()[:24]
    beverages = products.filter(drinks).order_by(
        'name', 'public_id',
    ).values_list('public_id', 'name')[:24]

    def options(rows):
        return [{'id': str(key), 'name': name} for key, name in rows]

    return Response({'foods': options(food), 'drinks': options(beverages)},
                    headers={'Cache-Control': 'private, no-store'})


class BillboardStatsViewSet(viewsets.ViewSet):
    permission_classes = [permissions.AllowAny]

    def list(self, request):
        parameters = BillboardParameters(data=request.query_params.dict())
        parameters.is_valid(raise_exception=True)
        filters = parameters.validated_data
        products = billboard_products(filters)
        if filters['choices']:
            if 'lat' not in filters:
                raise serializers.ValidationError('Location required.')
            return preference_choices(products)
        if 'collection' in filters:
            paginator = BillboardPagination()
            collection = collection_products(products, filters['collection'], filters)
            page = paginator.paginate_queryset(collection, request, view=self)
            return paginator.get_paginated_response([serialize_food_item(product, request) for product in page])

        preview = {
            key: [
                serialize_food_item(product, request)
                for product in collection_products(products, collection, filters)[:10]
            ]
            for key, collection in (
                ('quick_bites', 'quick'), ('popular_dishes', 'popular'), ('highly_rated', 'rated'),
            )
        }
        active_stores = Store.objects.filter(is_active=True, billing_paused=False)
        if 'diet' in filters:
            active_stores = active_stores.filter(pk__in=products.order_by().values('store_id'))
        return Response({
            'metrics': {
                'total_stores': active_stores.count(),
                'total_meals_served': Order.objects.filter(
                    state=Order.State.COMPLETED, store__is_active=True, store__billing_paused=False,
                ).count(),
            },
            'top_stores': billboard_top_stores(active_stores, filters, request),
            'trending_items': preview['popular_dishes'],
            **preview,
        })
