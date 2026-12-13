from config.references import PublicLookupMixin, reference
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db.models import Avg, Count, F, Q
from stores.models import Store, KitchenSettings, Advertisement, CurrencyConfig, Table, Notice, StorePaymentMethod, SystemSupportConfig, StoreGalleryImage, GlobalPaymentMethod, SellerApplication, ApplicationDocument
from stores.serializers import StoreSerializer, KitchenSettingsSerializer, AdvertisementSerializer, CurrencyConfigSerializer, TableSerializer, NoticeSerializer, StorePaymentMethodSerializer, SystemSupportConfigSerializer, StoreGalleryImageSerializer, GlobalPaymentMethodSerializer, SellerApplicationSerializer, SellerApplicationListSerializer, ApplicantLookupSerializer, CustomerApplicationStatusSerializer, ApplicationDocumentSerializer
from users.permissions import IsChapuuStaffOrAdmin
from django.utils import timezone
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.db import transaction

User = get_user_model()
from stores.services import KitchenEngine
from stores.branches import branch_title, location_fields
from reviews.models import StoreReview
from reviews.serializers import StoreReviewSerializer
from config.pagination import LargePagination, StandardPagination

class IsAdminOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return request.user.is_authenticated and (request.user.role in ['ADMIN', 'SUPERUSER'] or request.user.is_superuser)

class IsSuperUserOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return request.user.is_authenticated and (request.user.role == 'SUPERUSER' or request.user.is_superuser)

class GlobalPaymentMethodViewSet(PublicLookupMixin, viewsets.ModelViewSet):
    queryset = GlobalPaymentMethod.objects.all()
    serializer_class = GlobalPaymentMethodSerializer
    permission_classes = [IsSuperUserOrReadOnly]
    pagination_class = None

    def perform_update(self, serializer):
        from billing.live import payment_numbers_changed
        serializer.save()
        payment_numbers_changed()

    def perform_destroy(self, instance):
        from django.db.models.deletion import ProtectedError
        from rest_framework.exceptions import ValidationError
        try:
            instance.delete()
        except ProtectedError:
            raise ValidationError('This template is in use. Disable it or move its accounts first.')


class IsSellerOrAdminForWriteStore(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return request.user.is_authenticated and (request.user.role in ['SELLER', 'ADMIN', 'SUPERUSER'] or request.user.is_superuser)

class StorePaymentMethodViewSet(PublicLookupMixin, viewsets.ModelViewSet):
    serializer_class = StorePaymentMethodSerializer
    permission_classes = [IsSellerOrAdminForWriteStore]
    pagination_class = None

    def get_queryset(self):
        # Allow sellers/admins to see all payment methods, public to see only active
        user = self.request.user
        if user.is_authenticated and (user.role in ['SELLER', 'ADMIN', 'SUPERUSER'] or user.is_superuser):
            queryset = StorePaymentMethod.objects.all()
        else:
            queryset = StorePaymentMethod.objects.filter(is_active=True)
            
        store_id = self.request.query_params.get('store', None)
        if store_id:
            queryset = queryset.filter(store_id=store_id)
        return queryset

    def perform_create(self, serializer):
        store = serializer.validated_data.get('store')
        is_admin_or_su = self.request.user.role in ['ADMIN', 'SUPERUSER'] or self.request.user.is_superuser
        if not is_admin_or_su and store.owner != self.request.user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only add payment methods to your own store.")
        serializer.save()

    def perform_update(self, serializer):
        payment_method = self.get_object()
        is_admin_or_su = self.request.user.role in ['ADMIN', 'SUPERUSER'] or self.request.user.is_superuser
        if not is_admin_or_su and payment_method.store.owner != self.request.user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only modify payment methods for your own store.")
        serializer.save(store=payment_method.store)

    def perform_destroy(self, instance):
        is_admin_or_su = self.request.user.role in ['ADMIN', 'SUPERUSER'] or self.request.user.is_superuser
        if not is_admin_or_su and instance.store.owner != self.request.user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only delete payment methods for your own store.")
        instance.delete()

class StoreGalleryImageViewSet(PublicLookupMixin, viewsets.ModelViewSet):
    serializer_class = StoreGalleryImageSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = None

    def get_queryset(self):
        queryset = StoreGalleryImage.objects.all()
        store_id = self.request.query_params.get('store', None)
        if store_id:
            queryset = queryset.filter(store_id=store_id)
        return queryset

    def perform_create(self, serializer):
        store = serializer.validated_data.get('store')
        
        # 1. Authorization check: Only store owner or Admin/Superuser
        is_admin_or_su = self.request.user.role in ['ADMIN', 'SUPERUSER'] or self.request.user.is_superuser
        if not is_admin_or_su and store.owner != self.request.user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only add gallery images to your own store.")
            
        # 2. Strict 10-image limit check
        if store.gallery_images.count() >= 10:
            from rest_framework.exceptions import ValidationError
            raise ValidationError("You have reached the maximum limit of 10 gallery images for this store.")
            
        serializer.save()

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        user = self.request.user
        store = serializer.instance.store
        if store.owner_id != user.pk and user.role not in ('ADMIN', 'SUPERUSER') and not user.is_superuser:
            raise PermissionDenied()
        serializer.save(store=store)

    def perform_destroy(self, instance):
        # Authorization check: Only store owner or Admin/Superuser
        is_admin_or_su = self.request.user.role in ['ADMIN', 'SUPERUSER'] or self.request.user.is_superuser
        if not is_admin_or_su and instance.store.owner != self.request.user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only delete gallery images for your own store.")
        instance.delete()

class NoticeViewSet(PublicLookupMixin, viewsets.ModelViewSet):
    serializer_class = NoticeSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_permissions(self):
        if self.action in ('create', 'update', 'partial_update'):
            from users.permissions import IsPlatformAdmin
            return [IsPlatformAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        user = self.request.user
        # The inbox and read state are personal, including for notice authors.
        if self.action in ('update', 'partial_update') and (
                user.role in ('ADMIN', 'SUPERUSER') or user.is_superuser):
            return Notice.objects.filter(created_by=user)

        audience = Q(store__isnull=True, target_user__isnull=True)
        personal = Q(target_user=user)
        if user.role == 'SELLER':
            branch = Q(store__owner=user, store__is_active=True, store__billing_paused=False)
        elif user.role in ('CHEF', 'ACCOUNTANT', 'DELIVERY') and user.employed_store_id:
            branch = Q(store_id=user.employed_store_id, store__is_active=True, store__billing_paused=False)
        else:
            branch = Q(pk__in=[])
        audience |= branch & Q(target_user__isnull=True)
        # Customers can receive a booking notice from any restaurant.
        if user.role != 'CUSTOMER':
            personal &= Q(store__isnull=True) | branch
        return Notice.objects.filter(audience | personal).exclude(cleared_by=user)

    @staticmethod
    def signal_change(user_id=None):
        from channels.layers import get_channel_layer
        from asgiref.sync import async_to_sync

        def publish():
            layer = get_channel_layer()
            if layer:
                group = f'inbox_{user_id}' if user_id else 'notice_changes'
                async_to_sync(layer.group_send)(group, {'type': 'notice_update'})

        transaction.on_commit(publish, robust=True)

    @action(detail=False, methods=['get'])
    def inbox(self, request):
        from orders.models import Order, OrderEventLog
        from orders.staff import STAFF_STATES, staff_queue
        from django.db.models import F
        user = request.user
        notices = self.get_queryset().exclude(read_by=user)
        if user.role == 'SELLER':
            scope = Q(order__store__owner=user, new_state=F('order__state')) & ~Q(
                order__state__in=['COMPLETED', 'CANCELLED', 'EXPIRED', 'REFUNDED']
            )
        elif user.role in STAFF_STATES:
            scope = Q(order__in=staff_queue(user), new_state=F('order__state'))
        elif user.role == 'CUSTOMER':
            scope = Q(order__customer=user)
        else:
            scope = Q(pk__in=[])
        from django.db.models import BooleanField, Case, Value, When
        events = OrderEventLog.objects.filter(scope).annotate(
            own_action=Case(When(performed_by=user, then=Value(True)), default=Value(False), output_field=BooleanField())
        )
        # Replace the old exists() check with one bounded summary query.
        # A seventh row signals overflow without a count or per-order lookups.
        live = []
        if user.role == 'CUSTOMER':
            live = list(user.orders.exclude(state__in=[
                Order.State.COMPLETED, Order.State.CANCELLED, Order.State.EXPIRED, Order.State.REFUNDED,
            ]).order_by('-id').values(
                'id', 'public_id', 'state', 'fulfillment_mode', 'scheduled_time', _ordered_at=F('created_at'), store_name=F('store__name'),
                store_is_business=F('store__owner__is_business'),
            )[:7])
        from orders.codes import identify
        return Response({
            'has_live_order': bool(live),
            'live_orders': [identify(row) for row in live[:6]],
            'more_live_orders': len(live) > 6,
            'notices': notices.values('id', 'title', 'message', 'created_at')[:50],
            'events': [identify(row, 'order_') for row in events.order_by('-id').values(
                'id', 'order_id', 'new_state', 'created_at', 'order__store__name', 'order__fulfillment_mode', 'own_action',
                store_is_business=F('order__store__owner__is_business'),
                order_public_id=F('order__public_id'), _ordered_at=F('order__created_at'),
            )[:30]],
        })

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)
        self.signal_change()

    def destroy(self, request, *args, **kwargs):
        notice = self.get_object()
        user = request.user
        
        # Only an administrator removing their own publication deletes it for everyone.
        if notice.created_by_id == user.pk and (user.role in ('ADMIN', 'SUPERUSER') or user.is_superuser):
            result = super().destroy(request, *args, **kwargs)
            self.signal_change()
            return result
            
        # For everyone else, "Deleting" simply adds them to `cleared_by`
        notice.cleared_by.add(user)
        self.signal_change()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def mark_as_read(self, request, pk=None):
        notice = self.get_object()
        notice.read_by.add(request.user)
        self.signal_change(request.user.pk)
        return Response({"status": "Notice marked as read"})

class CurrencyConfigViewSet(PublicLookupMixin, viewsets.ReadOnlyModelViewSet):
    """Public read-only endpoint for active currencies and exchange rates."""
    queryset = CurrencyConfig.objects.filter(is_active=True)
    serializer_class = CurrencyConfigSerializer
    permission_classes = [permissions.AllowAny]
    pagination_class = None

    @action(detail=False, methods=['get'])
    def regional(self, request):
        from .regional_rates import regional_rates
        return Response(regional_rates())

class TableViewSet(PublicLookupMixin, viewsets.ModelViewSet):
    """CRUD for tables. Read-only for customers, full CRUD for sellers/admins."""
    serializer_class = TableSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = None

    def get_queryset(self):
        queryset = Table.objects.filter(is_active=True)
        store_id = self.request.query_params.get('store', None)
        if store_id:
            queryset = queryset.filter(store_id=store_id)
        return queryset

    def _manage(self, store):
        from .tv import managed
        from rest_framework.exceptions import PermissionDenied
        if not store or not managed(self.request.user).filter(pk=store.pk).exists():
            raise PermissionDenied()

    def perform_create(self, serializer):
        store = serializer.validated_data.get('store')
        self._manage(store)
        from rest_framework.exceptions import ValidationError
        if store.tables.filter(number__iexact=serializer.validated_data['number'], is_active=True).exists():
            raise ValidationError('Choose a different table number.')
        serializer.save()

    def _editable(self, table):
        from rest_framework.exceptions import ValidationError
        self._manage(table.store)
        if table.reservations.filter(status__in=['PENDING','CONFIRMED','ACTIVE']).exists():
            raise ValidationError('Finish or move existing bookings first.')

    def perform_update(self, serializer):
        self._editable(serializer.instance)
        serializer.save(store=serializer.instance.store)

    def perform_destroy(self, instance):
        self._editable(instance)
        instance.delete()


class AdvertisementViewSet(PublicLookupMixin, viewsets.ModelViewSet):
    queryset = Advertisement.objects.filter(is_active=True)
    serializer_class = AdvertisementSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = None

    def _authorize(self, store):
        from .tv import managed
        from rest_framework.exceptions import PermissionDenied
        user = self.request.user
        if user.is_superuser or user.role in ('ADMIN', 'SUPERUSER'):
            return
        if not store or not managed(user).filter(pk=store.pk).exists():
            raise PermissionDenied('Only managers can change this display.')

    def _save_ad(self, serializer):
        from .tv import notify
        from rest_framework.exceptions import ValidationError
        original = serializer.instance
        if original:
            self._authorize(original.store)
        store = serializer.validated_data.get('store', original.store if original else None)
        self._authorize(store)
        media = serializer.validated_data.get('media')
        if media and (media.size > 50 * 1024 * 1024 or not media.name.lower().endswith(('.jpg','.jpeg','.png','.webp','.mp4','.webm'))):
            raise ValidationError({'media': 'Use a JPG, PNG, WebP, MP4 or WebM up to 50 MB.'})
        ad = serializer.save()
        if ad.store_id:
            notify(ad.store_id)

    perform_create = _save_ad
    perform_update = _save_ad

    def perform_destroy(self, instance):
        from .tv import notify
        self._authorize(instance.store)
        pk = instance.store_id
        instance.delete()
        if pk:
            notify(pk)

    def get_queryset(self):
        queryset = super().get_queryset()
        store_id = self.request.query_params.get('store', None)
        
        if store_id:
            # Return global ads (store=None) OR ads for this specific store
            queryset = queryset.filter(store__isnull=True) | queryset.filter(store_id=store_id)
        else:
            # If no store specified, return global ads
            queryset = queryset.filter(store__isnull=True)
            
        return queryset




class StoreViewSet(PublicLookupMixin, viewsets.ModelViewSet):
    def get_object(self):
        key = self.kwargs.get('pk', '')
        if not key.startswith('@'):
            return super().get_object()
        from django.shortcuts import get_object_or_404
        instance = get_object_or_404(self.filter_queryset(self.get_queryset()), handles__handle=key[1:].lower())
        self.check_object_permissions(self.request, instance)
        return instance

    queryset = Store.objects.select_related('owner').prefetch_related(
        'payment_methods__global_payment_method', 'kitchen_settings', 'gallery_images'
    )
    serializer_class = StoreSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = LargePagination

    def get_queryset(self):
        from django.db.models import Avg, Count, Exists, OuterRef
        from reservations.models import BookingPolicy
        queryset = super().get_queryset().annotate(
            live_review_count=Count('reviews', distinct=True),
            live_avg_rating=Avg('reviews__rating'),
            accepts_reservations=Exists(BookingPolicy.objects.filter(store_id=OuterRef('pk'),enabled=True)) &
                                 Exists(Table.objects.filter(store_id=OuterRef('pk'),is_active=True)) &
                                 Exists(StorePaymentMethod.transfer_methods(OuterRef('pk')))
        )
        user = self.request.user
        if user and user.is_authenticated and (user.role in ['ADMIN', 'SUPERUSER'] or user.is_superuser):
            return queryset
        return queryset.filter(is_active=True, billing_paused=False)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        
        # Apply search filter
        search_terms = (request.query_params.get('search'), request.query_params.get('category'))
        for search in filter(None, search_terms):
            from catalog.models import Category, Product
            
            user = request.user
            is_active_only = not (user and user.is_authenticated and (user.role in ['ADMIN', 'SUPERUSER'] or user.is_superuser))
            
            matched_category_ids = list(Category.objects.filter(name__icontains=search).values_list('id', flat=True))
            # Include child subcategories of matched parents and parent of matched children
            subcat_ids = list(Category.objects.filter(parent_id__in=matched_category_ids).values_list('id', flat=True))
            parent_ids = list(Category.objects.filter(id__in=matched_category_ids, parent__isnull=False).values_list('parent_id', flat=True))
            all_cat_ids = list(set(matched_category_ids + subcat_ids + parent_ids))
            
            # Base Store query for matching IDs
            store_filter_qs = Store.objects.all()
            if is_active_only:
                store_filter_qs = store_filter_qs.filter(is_active=True)
                
            direct_store_ids = list(store_filter_qs.filter(
                Q(name__icontains=search) | Q(location__icontains=search)
            ).values_list('id', flat=True))
            
            category_store_ids = list(Category.objects.filter(
                id__in=all_cat_ids
            ).exclude(store__isnull=True).values_list('store_id', flat=True))
            
            # Base Product query for matching IDs
            product_filter_qs = Product.objects.all()
            if is_active_only:
                product_filter_qs = product_filter_qs.filter(is_active=True)
                
            product_store_ids = list(product_filter_qs.filter(
                Q(name__icontains=search) |
                Q(description__icontains=search) |
                Q(category_id__in=all_cat_ids)
            ).values_list('store_id', flat=True))
            
            matched_store_ids = set(direct_store_ids + category_store_ids + product_store_ids)
            matched_store_ids.discard(None)
            
            queryset = queryset.filter(id__in=matched_store_ids)
            
        # Apply is_open filter
        is_open = request.query_params.get('is_open')
        if is_open in ['true', 'True', '1']:
            queryset = queryset.filter(is_open=True)
        elif is_open in ['false', 'False', '0']:
            queryset = queryset.filter(is_open=False)
            
        # Apply store_type filter
        store_type = request.query_params.get('store_type')
        if store_type:
            queryset = queryset.filter(store_type=store_type)

        ids = request.query_params.get('ids')
        if ids is not None:
            store_ids = [value for value in ids.split(',') if value.isascii() and value.isdigit() and len(value) <= 18]
            queryset = queryset.filter(id__in=store_ids)

        if request.query_params.get('free_delivery') == 'true':
            queryset = queryset.filter(base_delivery_fee=0)

        sort = request.query_params.get('sort')
        top_rated = request.query_params.get('top_rated') == 'true'
        if top_rated or sort == 'rating':
            queryset = queryset.annotate(browse_rating=Avg('reviews__rating'))
        if top_rated:
            queryset = queryset.filter(browse_rating__gte=4.5)
        if sort == 'rating':
            queryset = queryset.order_by(F('browse_rating').desc(nulls_last=True), 'id')
        elif sort == 'popular':
            queryset = queryset.annotate(browse_reviews=Count('reviews')).order_by('-browse_reviews', 'id')
        elif sort == 'name':
            queryset = queryset.order_by('name', 'id')
        else:
            queryset = queryset.order_by('id')

        under_30 = request.query_params.get('under_30') == 'true'
        lat = request.query_params.get('lat')
        lng = request.query_params.get('lng')
        
        if lat and lng:
            from stores.geo_utils import annotate_distances, filter_by_radius
            stores_list = annotate_distances(queryset, lat, lng, sort_by_distance=sort not in ('rating', 'popular', 'name'))
            if under_30:
                # The displayed upper estimate is 25 minutes plus four minutes per kilometer, rounded.
                stores_list = [
                    store for store in stores_list
                    if store.distance_km is not None and store.distance_km * 4 + 25 < 29.5
                ]
            radius = request.query_params.get('radius')
            if radius and str(radius).lower() not in ['any', 'all', 'none', '']:
                stores_list = filter_by_radius(stores_list, radius)
            
            page = self.paginate_queryset(stores_list)
            if page is not None:
                serializer = self.get_serializer(page, many=True)
                return self.get_paginated_response(serializer.data)
            
            serializer = self.get_serializer(stores_list, many=True)
            return Response(serializer.data)
            
        if under_30:
            queryset = queryset.none()

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            response = self.get_paginated_response(serializer.data)
            return response

        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    
    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        data = self.get_serializer(instance).data
        # Refresh only this basket in the existing payment-method request.
        # The order transaction still re-prices and locks products before accepting payment.
        if request.query_params.get('pricing'):
            from catalog.models import Product
            from rest_framework.exceptions import ValidationError

            ids = request.query_params['pricing'].split(',')
            if len(ids) > 200 or any(not (i.isascii() and i.isdecimal() and len(i) <= 18) for i in ids):
                raise ValidationError({'pricing': 'Supply up to 200 product IDs.'})
            rows = Product.objects.filter(store=instance, is_active=True, pk__in=ids).values(
                'id', 'price', 'volume_prices', 'options',
                'discount_percent', 'discount_starts_at', 'discount_ends_at',
            )
            data['checkout_prices'] = [dict(row, price=str(row['price'])) for row in rows]
        return Response(data, headers={'Cache-Control': 'private, no-store'})

    @transaction.atomic
    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied, ValidationError
        user = self.request.user
        if user.role not in ('ADMIN', 'SUPERUSER') and not user.is_superuser:
            raise PermissionDenied('Use the approved seller or Business onboarding flow.')
        owner = User.objects.select_for_update().get(pk=serializer.validated_data['owner'].pk)
        if not owner.is_business and Store.objects.filter(owner=owner).exists():
            raise ValidationError({'owner': 'Upgrade this seller to Business before adding locations.'})
        serializer.validated_data.pop('handle', None)
        store = serializer.save(owner=owner, **location_fields(owner, serializer.validated_data['name']))
        KitchenSettings.objects.get_or_create(store=store)

    @transaction.atomic
    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied, ValidationError
        user = self.request.user
        store = Store.objects.select_for_update().get(pk=serializer.instance.pk)
        serializer.instance = store
        if store.business_paused:
            raise ValidationError({'detail': 'This location is paused until the owner restores Business.'})
        if store.main_store_id and not store.owner.is_business and serializer.validated_data.get('is_active'):
            raise ValidationError({'detail': 'Restore Business before activating this branch.'})
        if user.role not in ('ADMIN', 'SUPERUSER') and not user.is_superuser:
            if user.role != 'SELLER' or store.owner_id != user.pk:
                raise PermissionDenied()
            if serializer.validated_data.get('owner', user) != user or (
                serializer.validated_data.get('is_active', store.is_active) != store.is_active
            ):
                raise PermissionDenied('Only administrators can change ownership or activation.')
        owner = serializer.validated_data.get('owner')
        fields = {}
        if owner and owner.pk != store.owner_id:
            if store.branches.exists():
                raise ValidationError({'owner': 'Transfer branches before moving their main location.'})
            owner = User.objects.select_for_update().get(pk=owner.pk)
            if not owner.is_business and owner.stores.exists():
                raise ValidationError({'owner': 'Upgrade this seller to Business before transferring locations.'})
            User.objects.filter(branch_admin_for=store).update(branch_admin_for=None)
            fields = location_fields(owner, serializer.validated_data.get('name', store.name)) or {'main_store': None}
        elif store.main_store_id and 'name' in serializer.validated_data and serializer.validated_data['name'] != store.name:
            fields['name'] = branch_title(store.main_store, serializer.validated_data['name'])
            if store.owner.stores.exclude(pk=store.pk).filter(name__iexact=fields['name']).exists():
                raise ValidationError({'name': 'A branch with this name already exists.'})
        elif serializer.validated_data.get('name', store.name) != store.name:
            from stores.branches import brand_name
            for child in store.branches.select_for_update():
                old = brand_name(store.name) + ' - '
                if child.name.startswith(old):
                    title = brand_name(serializer.validated_data['name']) + ' - ' + child.name[len(old):]
                    if len(title) > 255:
                        raise ValidationError({'name': 'This name would be too long for a branch.'})
                    child.name = title
                    child.save(update_fields=['name'])
        requested = serializer.validated_data.pop('handle', None)
        if requested and requested != store.handle:
            from stores.handles import claim
            if user.pk != store.owner_id:
                raise PermissionDenied('Only the owner can change a store link.')
            fields['handle'] = claim(store, requested)
        serializer.save(**fields)

    def perform_destroy(self, instance):
        from rest_framework.exceptions import PermissionDenied
        user = self.request.user
        if user.role not in ('ADMIN', 'SUPERUSER') and not user.is_superuser:
            raise PermissionDenied()
        instance.delete()

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=201, headers=headers)
        
    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def toggle_favorite(self, request, pk=None):
        store = self.get_object()
        user = request.user
        
        if user in store.favorited_by.all():
            user.favorite_stores.remove(store)
            status_msg = "removed"
        else:
            user.favorite_stores.add(store)
            status_msg = "added"
            
        return Response({"status": status_msg})
        
    @action(detail=False, methods=['get'], permission_classes=[permissions.IsAuthenticated])
    def my_store(self, request):
        user = request.user
        if user.role not in ['SELLER', 'CHEF', 'ACCOUNTANT', 'DELIVERY']:
            return Response({"error": f"Unauthorized. Your role is {user.role}"}, status=403)
            
        store = None
        
        # 1. Try to find store by ownership (Sellers)
        if user.role == 'SELLER':
            stores = Store.objects.filter(owner=user, is_active=True)
            selected = request.query_params.get('store')
            if selected is not None:
                from users.business import store_id
                stores = stores.filter(pk=store_id(selected))
            store = stores.first()
            
        elif user.role in ('CHEF', 'ACCOUNTANT', 'DELIVERY'):
            store = user.employed_store
            if store and store.business_paused:
                store = None

        # 4. Fallback for staff with no employed_store (Return 404 to avoid data leak)
        if not store and user.role in ['CHEF', 'ACCOUNTANT', 'DELIVERY']:
            return Response({"error": "You are not currently linked to any store. Please contact an administrator."}, status=404)
            
        if store:
            serializer = self.get_serializer(store)
            return Response(serializer.data)
            
        return Response({"error": "No active store found for your account."}, status=404)
    
    @action(detail=True, methods=['get', 'post'])
    def tables(self, request, pk=None):
        store = self.get_object()
        
        if request.method == 'POST':
            from .tv import managed
            if not managed(request.user).filter(pk=store.pk).exists():
                return Response(status=403)
            form = TableSerializer(data={**request.data, 'store':store.pk})
            form.is_valid(raise_exception=True)
            if store.tables.filter(number__iexact=form.validated_data['number'], is_active=True).exists():
                return Response({'error':'Choose a different table number.'}, status=400)
            form.save()
            return Response(form.data, status=201)

        tables = store.tables.all().values('id', 'public_id', 'number', 'capacity', 'is_active')
        return Response(tables)

    @action(detail=True, methods=['get'])
    def kitchen_queue(self, request, pk=None):
        store = self.get_object()
        q_size = KitchenEngine.get_queue_size(store)
        return Response({"queue_size": q_size})
        
    @action(detail=True, methods=['patch'])
    def toggle_status(self, request, pk=None):
        store = self.get_object()
        is_admin_or_su = request.user.role in ['ADMIN', 'SUPERUSER'] or request.user.is_superuser
        if request.user != store.owner and not is_admin_or_su:
            return Response({"error": "unauthorized"}, status=403)
            
        store.is_open = not store.is_open
        store.save(update_fields=['is_open'])
        return Response({"is_open": store.is_open})

    @action(detail=True, methods=['patch'])
    def toggle_kitchen_pause(self, request, pk=None):
        store = self.get_object()
        is_admin_or_su = request.user.role in ['ADMIN', 'SUPERUSER'] or request.user.is_superuser
        if request.user != store.owner and not is_admin_or_su:
            return Response({"error": "unauthorized"}, status=403)
            
        settings = store.kitchen_settings
        settings.is_kitchen_paused = not settings.is_kitchen_paused
        settings.save()
        return Response({"paused": settings.is_kitchen_paused})

    @action(detail=True, methods=['get'])
    def reviews(self, request, pk=None):
        store = self.get_object()
        reviews = StoreReview.objects.filter(store=store).order_by('-created_at')
        
        # Calculate rating stats on database level (highly efficient)
        from django.db.models import Avg, Count
        stats = reviews.aggregate(
            avg_rating=Avg('rating'),
            total=Count('id')
        )
        avg_rating = round(stats['avg_rating'], 1) if stats['avg_rating'] is not None else None
        total_reviews = stats['total']
        
        # Calculate star counts
        star_counts = {5: 0, 4: 0, 3: 0, 2: 0, 1: 0}
        counts_query = reviews.order_by().values('rating').annotate(count=Count('id'))
        for item in counts_query:
            r = item['rating']
            if 1 <= r <= 5:
                star_counts[r] = item['count']

        from rest_framework.pagination import PageNumberPagination
        class StoreReviewPagination(PageNumberPagination):
            page_size = 5
            page_size_query_param = 'page_size'
            max_page_size = 50

        paginator = StoreReviewPagination()
        page = paginator.paginate_queryset(reviews, request)
        if page is not None:
            serializer = StoreReviewSerializer(page, many=True)
            return Response({
                'count': paginator.page.paginator.count,
                'next': paginator.get_next_link(),
                'previous': paginator.get_previous_link(),
                'results': serializer.data,
                'avg_rating': avg_rating,
                'star_counts': star_counts
            })

        serializer = StoreReviewSerializer(reviews, many=True)
        return Response({
            'count': total_reviews,
            'next': None,
            'previous': None,
            'results': serializer.data,
            'avg_rating': avg_rating,
            'star_counts': star_counts
        })

    @action(detail=True, methods=['get'])
    def delivery_rate(self, request, pk=None):
        store = self.get_object()
        lat = request.query_params.get('lat')
        lng = request.query_params.get('lng')
        distance = request.query_params.get('distance')
        
        dist_val = None
        if distance:
            try:
                dist_val = float(distance)
            except (ValueError, TypeError):
                pass
        elif lat and lng and store.latitude and store.longitude:
            try:
                from stores.geo_utils import haversine_km
                dist_val = haversine_km(float(store.latitude), float(store.longitude), float(lat), float(lng))
            except (ValueError, TypeError):
                pass

        if dist_val is None:
            return Response({'has_rate': False, 'delivery_fee': None, 'distance_km': None})

        bracket = round(dist_val * 2) / 2
        from stores.models import StoreDeliveryDistanceRate
        rates = StoreDeliveryDistanceRate.objects.filter(store=store).order_by('distance_km')
        if not rates.exists():
            base_fee = float(store.base_delivery_fee) if store.base_delivery_fee and float(store.base_delivery_fee) > 0 else None
            return Response({
                'has_rate': base_fee is not None,
                'delivery_fee': base_fee,
                'distance_km': round(dist_val, 2),
                'source': 'base' if base_fee is not None else 'none'
            })

        closest_rate = min(rates, key=lambda r: abs(float(r.distance_km) - bracket))
        if abs(float(closest_rate.distance_km) - bracket) <= 2.5:
            return Response({
                'has_rate': True,
                'delivery_fee': float(closest_rate.fee),
                'distance_km': round(dist_val, 2),
                'bracket_km': float(closest_rate.distance_km),
                'sample_orders_count': closest_rate.sample_orders_count,
                'source': 'history'
            })

        return Response({'has_rate': False, 'delivery_fee': None, 'distance_km': round(dist_val, 2)})

class SystemSupportConfigViewSet(viewsets.ViewSet):
    permission_classes = [permissions.AllowAny]

    def list(self, request):
        config = SystemSupportConfig.get_solo()
        serializer = SystemSupportConfigSerializer(config, context={'request': request})
        return Response(serializer.data)

    @action(detail=False, methods=['post', 'put', 'patch'], permission_classes=[permissions.IsAuthenticated])
    def update_config(self, request):
        if request.user.role != 'SUPERUSER' and not request.user.is_superuser:
            return Response({"error": "Permission denied. Only Superusers can update support configuration."}, status=403)
        config = SystemSupportConfig.get_solo()
        serializer = SystemSupportConfigSerializer(config, data=request.data, partial=True, context={'request': request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

class SellerApplicationViewSet(PublicLookupMixin, viewsets.ModelViewSet):
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.role in ['ADMIN', 'SUPERUSER'] or user.is_superuser:
            return SellerApplication.objects.all()
        elif user.role == 'CHAPUUSTAFF':
            return SellerApplication.objects.filter(submitted_by=user)
        return SellerApplication.objects.filter(applicant=user)

    def get_serializer_class(self):
        if self.action == 'list':
            return SellerApplicationListSerializer
        return SellerApplicationSerializer

    def perform_create(self, serializer):
        user = self.request.user
        if user.role not in ['CHAPUUSTAFF', 'ADMIN', 'SUPERUSER'] and not user.is_superuser:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Only Chapuu Staff and Admins can submit applications.")
            
        applicant = serializer.validated_data.get('applicant')
        if applicant.role == 'SELLER':
            from rest_framework.exceptions import ValidationError
            raise ValidationError("This user is already a seller.")
            
        if SellerApplication.objects.filter(applicant=applicant, status__in=['AWAITING_SIGNATURE', 'PENDING_REVIEW', 'UNDER_REVIEW']).exists():
            from rest_framework.exceptions import ValidationError
            raise ValidationError("This user already has an active application.")
            
        serializer.save(submitted_by=user, status='AWAITING_SIGNATURE')

    def perform_update(self, serializer):
        instance = serializer.instance
        user = self.request.user
        if user.role == 'CHAPUUSTAFF':
            if instance.submitted_by != user:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied("You can only edit your own submissions.")
            if instance.status != 'REJECTED':
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied("Only rejected applications can be edited and re-submitted.")
            serializer.save(status='AWAITING_SIGNATURE', rejection_reason='')
        else:
            serializer.save()

    @action(detail=False, methods=['get'], permission_classes=[IsChapuuStaffOrAdmin])
    def lookup_user(self, request):
        username = request.query_params.get('q')
        if not username:
            return Response({"error": "Username is required"}, status=400)
        try:
            user = User.objects.get(username=username)
            serializer = ApplicantLookupSerializer(user)
            return Response(serializer.data)
        except User.DoesNotExist:
            return Response({"error": "User not found"}, status=404)

    @action(detail=False, methods=['get'])
    def my_application(self, request):
        user = request.user
        if user.role == 'SELLER':
            # Optionally show approved application
            app = SellerApplication.objects.filter(applicant=user, status='APPROVED').order_by('-created_at').first()
        else:
            app = SellerApplication.objects.filter(applicant=user).order_by('-created_at').first()
            
        if not app:
            return Response({"error": "No application found"}, status=404)
        serializer = CustomerApplicationStatusSerializer(app)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def sign(self, request, pk=None):
        app = self.get_object()
        if request.user != app.applicant:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only sign your own application.")
            
        if app.status != 'AWAITING_SIGNATURE':
            return Response({"error": "Application is not awaiting signature."}, status=400)
            
        signature = request.data.get('digital_signature')
        if not signature:
            return Response({"error": "Digital signature is required."}, status=400)
            
        app.digital_signature = signature
        app.signed_at = timezone.now()
        app.status = 'PENDING_REVIEW'
        app.save(update_fields=['digital_signature', 'signed_at', 'status'])
        
        return Response({"status": "Signed successfully"})

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAdminUser])
    def mark_reviewing(self, request, pk=None):
        app = self.get_object()
        if app.status != 'PENDING_REVIEW':
            return Response({"error": "Application must be PENDING_REVIEW"}, status=400)
        app.status = 'UNDER_REVIEW'
        app.save(update_fields=['status'])
        Notice.objects.create(
            target_user=app.applicant,
            created_by=request.user,
            title='Your Seller Application is Under Review',
            message=f'Our team is currently reviewing your application for {app.store_name}.'
        )
        return Response({"status": "Marked under review"})

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAdminUser])
    def reject(self, request, pk=None):
        app = self.get_object()
        if app.status in ['APPROVED', 'REJECTED']:
            return Response({"error": "Application is already decided"}, status=400)
            
        reason = request.data.get('rejection_reason', 'No reason provided.')
        app.status = 'REJECTED'
        app.rejection_reason = reason
        app.reviewed_by = request.user
        app.save(update_fields=['status', 'rejection_reason', 'reviewed_by'])
        
        Notice.objects.create(
            target_user=app.applicant,
            created_by=request.user,
            title='Seller Application Action Required',
            message=f'Your application for {app.store_name} needs corrections. Reason: {reason}'
        )
        return Response({"status": "Rejected"})

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAdminUser])
    @transaction.atomic
    def approve(self, request, pk=None):
        app = self.get_object()
        if app.status == 'APPROVED':
            return Response({"error": "Already approved"}, status=400)
        if not app.digital_signature:
            return Response({"error": "Cannot approve without digital signature"}, status=400)
            
        applicant = User.objects.select_for_update().get(pk=app.applicant_id)
        if not applicant.is_business and applicant.stores.exists():
            return Response({'error': 'Upgrade this seller to Business before adding locations.'}, status=400)
        fields = location_fields(applicant, app.store_name) or {'name': app.store_name, 'store_type': app.store_type}
        store = Store.objects.create(
            owner=applicant,
            **fields,
            location=app.location,
            latitude=app.latitude,
            longitude=app.longitude,
            directions=app.directions,
            contact_phone=app.contact_phone,
            contact_email=app.contact_email,
            is_active=True,
            free_trial_start=timezone.now() if app.trial_period_days > 0 else None,
            free_trial_end=timezone.now() + timedelta(days=app.trial_period_days) if app.trial_period_days > 0 else None
        )
        
        first_photo = app.venue_photos.first()
        if first_photo:
            store.image = first_photo.image
            store.save(update_fields=['image'])
            
        if applicant.role == 'CUSTOMER':
            applicant.role = 'SELLER'
            applicant.save(update_fields=['role'])
            
        app.status = 'APPROVED'
        app.reviewed_by = request.user
        app.created_store = store
        app.save(update_fields=['status', 'reviewed_by', 'created_store'])
        
        Notice.objects.create(
            target_user=applicant,
            created_by=request.user,
            store=store,
            title='🎉 Your Seller Application Has Been Approved!',
            message=f'Congratulations! Your store "{store.name}" is now live on Chapuu. Log in to access your Seller Dashboard.'
        )
        
        return Response({"status": "approved", "store_id": store.id})

    @action(detail=True, methods=['post'], permission_classes=[IsChapuuStaffOrAdmin])
    def upload_photos(self, request, pk=None):
        app = self.get_object()
        user = request.user
        if user.role == 'CHAPUUSTAFF' and app.submitted_by != user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only upload photos for your own submissions.")
            
        if app.venue_photos.count() >= 5:
            return Response({"error": "Maximum 5 venue photos allowed"}, status=400)
            
        image = request.FILES.get('image')
        caption = request.data.get('caption', '')
        if not image:
            return Response({"error": "Image file is required"}, status=400)
            
        doc = ApplicationDocument.objects.create(application=app, image=image, caption=caption)
        serializer = ApplicationDocumentSerializer(doc, context={'request': request})
        return Response(serializer.data, status=201)

    @action(detail=True, methods=['delete'], url_path='delete-photo/(?P<photo_id>[^/.]+)', permission_classes=[IsChapuuStaffOrAdmin])
    def delete_photo(self, request, photo_id, pk=None):
        app = self.get_object()
        user = request.user
        if user.role == 'CHAPUUSTAFF' and app.submitted_by != user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only delete photos for your own submissions.")
            
        try:
            doc = ApplicationDocument.objects.get(**reference(photo_id), application=app)
            doc.delete()
            return Response({"status": "deleted"}, status=204)
        except ApplicationDocument.DoesNotExist:
            return Response({"error": "Photo not found"}, status=404)
