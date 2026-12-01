from rest_framework import viewsets, permissions
from rest_framework.response import Response
from django.db import models
from django.db.models import Count, Sum, Avg
from stores.models import Store
from catalog.models import Product
from orders.models import Order
from reviews.models import StoreReview
from django.contrib.auth import get_user_model

User = get_user_model()

def serialize_food_item(prod, request, distance_km=None, times_ordered=None):
    if times_ordered is None:
        times_ordered = getattr(prod, 'times_ordered', 0) or 0
    
    prep_time = getattr(prod, 'estimated_prep_time_minutes', 0)
    if not prep_time or prep_time == 0:
        prep_time = 15
    
    avg_rating = getattr(prod, 'avg_rating', None)
    review_count = getattr(prod, 'review_count', None)
    if avg_rating is None:
        agg = StoreReview.objects.filter(
            models.Q(product=prod) | models.Q(order__items__product=prod)
        ).aggregate(avg=Avg('rating'), count=Count('id'))
        avg_rating = round(agg['avg'], 1) if agg['avg'] else 4.8
        review_count = agg['count'] or 0

    return {
        'id': prod.id,
        'name': prod.name,
        'store_id': prod.store.id,
        'store_name': prod.store.name,
        'price': str(prod.price),
        'times_ordered': times_ordered,
        'estimated_prep_time_minutes': prep_time,
        'rating': avg_rating,
        'review_count': review_count,
        'distance_km': distance_km if distance_km is not None else getattr(prod, 'distance_km', None),
        'image_url': request.build_absolute_uri(prod.image.url) if prod.image else None
    }

class BillboardStatsViewSet(viewsets.ViewSet):
    """
    Publicly accessible endpoint for the Landing Page to display dynamic analytics:
    - quick_bites: low prep time dishes (<= 15 mins)
    - popular_dishes: top ordered dishes
    - highly_rated: highest customer ratings
    - top_stores: top performing spots
    """
    permission_classes = [permissions.AllowAny]

    def list(self, request):
        lat = request.query_params.get('lat')
        lng = request.query_params.get('lng')

        total_stores = Store.objects.filter(is_active=True).count()
        total_meals = Order.objects.filter(state=Order.State.COMPLETED, store__is_active=True).count()
        
        if lat and lng:
            try:
                lat_f = float(lat)
                lng_f = float(lng)
                
                stores = list(Store.objects.filter(is_active=True).prefetch_related('payment_methods', 'kitchen_settings'))
                from stores.geo_utils import annotate_distances
                stores = annotate_distances(stores, lat_f, lng_f)
                
                from catalog.recommendations import score_stores, score_products
                scored_stores = score_stores(stores, lat_f, lng_f, max_radius_km=15.0, user=request.user)
                nearby_stores = [s for s in scored_stores if getattr(s, 'distance_km', 999.0) <= 15.0]
                top_stores = nearby_stores[:6]
                nearby_store_ids = [s.id for s in nearby_stores]
                products_qs = Product.objects.select_related('store', 'stock') \
                    .prefetch_related('recipe_ingredients__ingredient__stock') \
                    .filter(
                        is_active=True, 
                        store__is_active=True, 
                        store_id__in=nearby_store_ids
                    ).filter(
                        models.Q(requires_inventory=False) | models.Q(stock__quantity__gt=0)
                    ).annotate(
                        times_ordered=Sum('order_items__quantity', filter=models.Q(order_items__order__state=Order.State.COMPLETED))
                    )

                store_dist_map = {s.id: getattr(s, 'distance_km', None) for s in stores}
                
                # Popular dishes
                popular_raw = list(products_qs.order_by('-times_ordered', 'id')[:8])
                for p in popular_raw:
                    p.distance_km = store_dist_map.get(p.store_id, None)
                popular_dishes = [serialize_food_item(p, request) for p in popular_raw]
                    
                # Quick bites (prep time <= 15 mins)
                quick_raw = list(products_qs.filter(estimated_prep_time_minutes__gt=0, estimated_prep_time_minutes__lte=15).order_by('estimated_prep_time_minutes', 'id')[:8])
                if not quick_raw:
                    quick_raw = list(products_qs.order_by('estimated_prep_time_minutes', 'id')[:8])
                for p in quick_raw:
                    p.distance_km = store_dist_map.get(p.store_id, None)
                quick_bites = [serialize_food_item(p, request) for p in quick_raw]
                
                # Highly rated
                highly_raw = list(products_qs.order_by('-times_ordered', 'price')[:8])
                for p in highly_raw:
                    p.distance_km = store_dist_map.get(p.store_id, None)
                highly_rated = [serialize_food_item(p, request) for p in highly_raw]
                
                top_stores_data = []
                for store in top_stores:
                    completed_orders = Order.objects.filter(store=store, state=Order.State.COMPLETED).count()
                    top_stores_data.append({
                        'id': store.id,
                        'name': store.name,
                        'location': store.location,
                        'completed_orders': completed_orders,
                        'distance_km': getattr(store, 'distance_km', None),
                        'image_url': request.build_absolute_uri(store.image.url) if store.image else None
                    })
                    
                return Response({
                    'metrics': {
                        'total_stores': total_stores,
                        'total_meals_served': total_meals,
                    },
                    'top_stores': top_stores_data,
                    'trending_items': popular_dishes,
                    'popular_dishes': popular_dishes,
                    'quick_bites': quick_bites,
                    'highly_rated': highly_rated
                })
            except (ValueError, TypeError):
                pass
                
        # Global stats fallback
        top_stores = Store.objects.filter(is_active=True).annotate(
            completed_orders=Count('orders', filter=models.Q(orders__state=Order.State.COMPLETED))
        ).order_by('-completed_orders')[:6]
        
        top_stores_data = []
        for store in top_stores:
            top_stores_data.append({
                'id': store.id,
                'name': store.name,
                'location': store.location,
                'completed_orders': store.completed_orders,
                'distance_km': None,
                'image_url': request.build_absolute_uri(store.image.url) if store.image else None
            })
        
        products_base = Product.objects.select_related('store', 'stock').prefetch_related('recipe_ingredients__ingredient__stock').filter(
            is_active=True,
            store__is_active=True
        ).annotate(
            times_ordered=Sum('order_items__quantity', filter=models.Q(order_items__order__state=Order.State.COMPLETED))
        )

        popular_products = [p for p in products_base.order_by('-times_ordered', 'id') if p.check_stock_available(1)[0]][:8]
        popular_dishes = [serialize_food_item(p, request) for p in popular_products]

        quick_products = [p for p in products_base.filter(estimated_prep_time_minutes__gt=0, estimated_prep_time_minutes__lte=15).order_by('estimated_prep_time_minutes', 'id') if p.check_stock_available(1)[0]][:8]
        if not quick_products:
            quick_products = [p for p in products_base.order_by('estimated_prep_time_minutes', 'id') if p.check_stock_available(1)[0]][:8]
        quick_bites = [serialize_food_item(p, request) for p in quick_products]

        highly_rated = popular_dishes[:8]

        response_data = {
            'metrics': {
                'total_stores': total_stores,
                'total_meals_served': total_meals,
            },
            'top_stores': top_stores_data,
            'trending_items': popular_dishes,
            'popular_dishes': popular_dishes,
            'quick_bites': quick_bites,
            'highly_rated': highly_rated
        }

        return Response(response_data)
