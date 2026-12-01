import math

def haversine_km(lat1, lon1, lat2, lon2):
    """Distance in km between two coordinates using Haversine formula."""
    try:
        lat1, lon1, lat2, lon2 = map(float, [lat1, lon1, lat2, lon2])
    except (TypeError, ValueError):
        return None
    
    R = 6371.0  # Radius of the earth in km
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    
    a = math.sin(dlat / 2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2)**2
    c = 2 * math.asin(math.sqrt(a))
    return R * c

def annotate_distances(queryset, lat, lng):
    """Add distance_km attribute to each store. Returns list of store objects sorted by distance."""
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError):
        # Fallback if coordinates are invalid or not provided
        for store in queryset:
            store.distance_km = None
        return list(queryset)

    results = []
    others = []
    for store in queryset:
        if store.latitude is not None and store.longitude is not None:
            dist = haversine_km(lat, lng, store.latitude, store.longitude)
            if dist is not None:
                store.distance_km = round(dist, 2)
                results.append(store)
            else:
                store.distance_km = None
                others.append(store)
        else:
            store.distance_km = None
            others.append(store)
    
    results.sort(key=lambda s: s.distance_km)
    # Combine sorted stores with those that don't have location set
    return results + others

def filter_by_radius(stores_with_distance, radius_km):
    """Filter pre-annotated stores by radius."""
    try:
        radius_km = float(radius_km)
    except (TypeError, ValueError):
        return stores_with_distance
    return [s for s in stores_with_distance if s.distance_km is not None and s.distance_km <= radius_km]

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
