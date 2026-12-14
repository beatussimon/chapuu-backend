"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include, re_path
from django.views.static import serve
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
)
from catalog.views import ProductViewSet, CategoryViewSet, InventoryStockViewSet, IngredientViewSet, RecipeIngredientViewSet
from users.views import UserViewSet, CustomerRegistrationView, CurrentUserView, StaffManagementViewSet, PushDeviceRegisterView, UserFavoritesView
from orders.views import OrderViewSet
from stores import tv
from users import business, business_requests
from catalog.stats_views import BillboardStatsViewSet
from catalog.sharing import product_share, product_share_image
from catalog.analytics_seller_views import SellerAnalyticsViewSet
from catalog.analytics_platform_views import PlatformAnalyticsViewSet
from stores.views import StoreViewSet, AdvertisementViewSet, CurrencyConfigViewSet, TableViewSet, NoticeViewSet, StorePaymentMethodViewSet, SystemSupportConfigViewSet, StoreGalleryImageViewSet, GlobalPaymentMethodViewSet, SellerApplicationViewSet
from reservations.views import ReservationViewSet, TableSessionViewSet
from reviews.views import StoreReviewViewSet
from django.conf import settings
from django.conf.urls.static import static
from django.http import JsonResponse
from django.db import connection
from django.shortcuts import redirect
from users.throttles import LoginRateThrottle
from users.preferences import CustomerPreferencesView
from users.appearance import AppearanceView

def root_redirect(request):
    return redirect('/api/')

def favicon_view(request):
    return redirect('/media/chapuu_assets/chapuu_brand.png')

def health_check(request):
    db_ok = True
    redis_ok = True
    try:
        connection.ensure_connection()
    except Exception:
        db_ok = False
    try:
        from django.core.cache import cache
        cache.set('health_ping', 'pong', 10)
        redis_ok = cache.get('health_ping') == 'pong'
    except Exception:
        redis_ok = False
    status_code = 200 if db_ok and redis_ok else 503
    return JsonResponse({'status': 'ok' if status_code == 200 else 'degraded', 'db': db_ok, 'redis': redis_ok}, status=status_code)

router = DefaultRouter()
router.include_root_view = settings.DEBUG
router.register(r'products', ProductViewSet, basename='product')
router.register(r'categories', CategoryViewSet, basename='category')
router.register(r'inventory', InventoryStockViewSet, basename='inventory')
router.register(r'ingredients', IngredientViewSet, basename='ingredient')
router.register(r'recipes', RecipeIngredientViewSet, basename='recipe')
router.register(r'orders', OrderViewSet, basename='order')
router.register(r'stores', StoreViewSet, basename='store')
router.register(r'reservations', ReservationViewSet, basename='reservation')
router.register(r'sessions', TableSessionViewSet, basename='session')
router.register(r'users', UserViewSet, basename='user')
router.register(r'reviews', StoreReviewViewSet, basename='review')
router.register(r'ads', AdvertisementViewSet, basename='ad')
router.register(r'stats/billboard', BillboardStatsViewSet, basename='billboard')
router.register(r'analytics/seller', SellerAnalyticsViewSet, basename='seller-analytics')
router.register(r'analytics/platform', PlatformAnalyticsViewSet, basename='platform-analytics')
router.register(r'currencies', CurrencyConfigViewSet, basename='currency')
router.register(r'tables', TableViewSet, basename='table')
router.register(r'notices', NoticeViewSet, basename='notice')
router.register(r'payment-methods', StorePaymentMethodViewSet, basename='payment-method')
router.register(r'global-payment-methods', GlobalPaymentMethodViewSet, basename='global-payment-method')
router.register(r'store-gallery', StoreGalleryImageViewSet, basename='store-gallery')
router.register(r'staff', StaffManagementViewSet, basename='staff')
router.register(r'system-support', SystemSupportConfigViewSet, basename='system-support')
router.register(r'seller-applications', SellerApplicationViewSet, basename='seller-application')

from catalog.search_views import TrendingSearchView, UniversalSearchView

urlpatterns = [
    path('api/business/', business.locations),
    path('api/business/upgrade/', business_requests.seller_request),
    path('api/business/documents/<uuid:pk>/', business_requests.document),
    path('api/business/<uuid:pk>/', business.branch),
    path('api/business/documents/<int:pk>/', business_requests.document),
    path('api/business/<int:pk>/', business.branch),
    path('api/tv/stores/', tv.stores),
    path('api/tv/orders/', tv.queue),
    path('api/tv/<uuid:pk>/', tv.display),
    path('api/tv/<int:pk>/', tv.display),
    path('', root_redirect),
    path('favicon.ico', favicon_view),
    path(settings.ADMIN_URL, admin.site.urls),
    path('api/appearance/', AppearanceView.as_view(), name='site-appearance'),
    path('api/token/', TokenObtainPairView.as_view(throttle_classes=[LoginRateThrottle]), name='token_obtain_pair'),
    path('api/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('api/register/', CustomerRegistrationView.as_view(), name='api_register'),
    path('api/auth/users/me/', CurrentUserView.as_view(), name='current_user'),
    path('api/auth/users/me/preferences/', CustomerPreferencesView.as_view(), name='customer_preferences'),
    path('api/auth/users/me/favorites/', UserFavoritesView.as_view(), name='user_favorites'),
    path('api/auth/devices/', PushDeviceRegisterView.as_view(), name='auth_devices'),
    path('api/p/<uuid:pk>/', product_share, name='product-share'),
    path('api/p/<uuid:pk>/<slug:version>.jpg', product_share_image, name='product-share-image'),
    path('api/p/<int:pk>/', product_share, name='product-share'),
    path('api/p/<int:pk>/<slug:version>.jpg', product_share_image, name='product-share-image'),
    path('api/search/', UniversalSearchView.as_view(), name='universal-search'),
    path('api/search/trending/', TrendingSearchView.as_view(), name='trending-search'),
    path('api/health/', health_check, name='health'),
    path('api/billing/', include('billing.urls')),
    path('api/', include(router.urls)),
]

# Always serve media files (required for image uploads to work)
# Custom view adds cache headers for faster repeat loads
from config.media_serve import cached_media_serve
urlpatterns += [
    re_path(r'^media/(?P<path>.*)$', cached_media_serve, {'document_root': settings.MEDIA_ROOT}),
]

