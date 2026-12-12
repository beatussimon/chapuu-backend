import math

def haversine_km(lat1, lon1, lat2, lon2):
    """Distance in km between two coordinates using Haversine formula."""
    try:
        lat1, lon1, lat2, lon2 = map(float, [lat1, lon1, lat2, lon2])
    except (TypeError, ValueError):
        return None
    
    if not all(math.isfinite(value) for value in (lat1, lon1, lat2, lon2)):
        return None

    if abs(lat1) > 90 or abs(lat2) > 90 or abs(lon1) > 180 or abs(lon2) > 180:
        return None

    R = 6371.0  # Radius of the earth in km
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    
    a = math.sin(dlat / 2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2)**2
    c = 2 * math.asin(math.sqrt(min(1.0, a)))
    return R * c

def annotate_distances(queryset, lat, lng, *, sort_by_distance=True):
    """Add distance_km to each store and optionally order by nearest first."""
    stores = list(queryset)
    for store in stores:
        distance = haversine_km(lat, lng, store.latitude, store.longitude)
        store.distance_km_unrounded = distance
        store.distance_km = round(distance, 2) if distance is not None else None

    if sort_by_distance:
        stores.sort(key=lambda store: (
            store.distance_km_unrounded is None, store.distance_km_unrounded,
        ))
    return stores

def filter_by_radius(stores_with_distance, radius_km):
    """Filter pre-annotated stores by radius."""
    try:
        radius_km = float(radius_km)
    except (TypeError, ValueError):
        return stores_with_distance
    return [
        store for store in stores_with_distance
        if store.distance_km_unrounded is not None and store.distance_km_unrounded <= radius_km
    ]

def record_store_delivery_rate(store, customer_lat, customer_lng, fee):
    """
    Record or update historical delivery fee for a store at a given distance bracket.
    Self-improving: enables automatic accurate delivery rates without guessing.
    """
    if not store or fee is None:
        return
    try:
        if float(fee) <= 0:
            return
    except (TypeError, ValueError):
        return

    if not customer_lat or not customer_lng or not store.latitude or not store.longitude:
        return
    try:
        dist = haversine_km(float(store.latitude), float(store.longitude), float(customer_lat), float(customer_lng))
        if dist is None:
            return
        bracket = round(dist * 2) / 2  # round to nearest 0.5 km
        from stores.models import StoreDeliveryDistanceRate
        rate_obj, created = StoreDeliveryDistanceRate.objects.get_or_create(
            store=store,
            distance_km=bracket,
            defaults={'fee': fee, 'sample_orders_count': 1}
        )
        if not created:
            rate_obj.fee = fee
            rate_obj.sample_orders_count += 1
            rate_obj.save(update_fields=['fee', 'sample_orders_count', 'updated_at'])
    except Exception:
        pass
