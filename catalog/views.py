from django.db import transaction
from rest_framework import viewsets, permissions, status
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from PIL import Image
from catalog.thumbnails import product_thumbnail, thumbnail_version
from rest_framework.decorators import action
from rest_framework.response import Response
from catalog.models import Product, Category, InventoryStock, Ingredient, RecipeIngredient, StockAdjustmentLog
from catalog.serializers import ProductSerializer, CategorySerializer, InventoryStockSerializer, IngredientSerializer, RecipeIngredientSerializer
from decimal import Decimal, InvalidOperation
from config.pagination import LargePagination, StandardPagination


class IsSellerOrAdminForWrite(permissions.BasePermission):
    """Allow anyone to read, but only SELLER/ADMIN to write."""
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return (
            request.user.is_authenticated and
            (request.user.role in ['SELLER', 'ADMIN', 'SUPERUSER'] or request.user.is_superuser)
        )

from django.core.cache import cache

class ProductViewSet(viewsets.ModelViewSet):
    """
    Full CRUD for products.
    - Customers see only active products (read-only via permissions).
    - Sellers see all their own products and can create/update/delete.
    - Admins see everything.
    """
    queryset = Product.objects.filter(is_active=True)
    serializer_class = ProductSerializer
    permission_classes = [IsSellerOrAdminForWrite]
    pagination_class = LargePagination

    @action(detail=True, methods=['get'], authentication_classes=[])
    def thumbnail(self, request, pk=None):
        product = get_object_or_404(
            Product.objects.filter(is_active=True, store__is_active=True, store__billing_paused=False).only('image'), pk=pk
        )
        if not product.image:
            raise Http404
        version = thumbnail_version(product.image)
        if request.query_params.get('v') != version:
            raise Http404

        try:
            content = product_thumbnail(product.image, version)
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            raise Http404 from error
        response = HttpResponse(content, content_type='image/webp')
        response['Cache-Control'] = 'public, max-age=86400'
        return response

    @property
    def paginator(self):
        # Disable pagination if store filter is applied or if requested by seller/staff
        if 'store' in self.request.query_params or (
            self.request.user.is_authenticated and self.request.user.role in ['SELLER', 'CHEF', 'ACCOUNTANT']
        ):
            return None
        return super().paginator

    def list(self, request, *args, **kwargs):
        # Intelligent Surgical Caching for Menus
        store_id = request.query_params.get('store')
        # Only cache public "per-store" menu lists (most frequent query)
        if store_id and not request.user.is_authenticated and len(request.query_params) == 1:
            from stores.models import Store
            if not store_id.isdecimal() or not Store.objects.filter(pk=store_id, is_active=True, billing_paused=False).exists():
                return Response([])
            cache_key = f"store_menu_thumbnails_{store_id}"
            cached_data = cache.get(cache_key)
            if cached_data and all('review_count' in item for item in cached_data):
                return Response(cached_data)

        queryset = self.filter_queryset(self.get_queryset())
        
        # If caching conditions were met, set the cache after query
        serializer = self.get_serializer(queryset, many=True)
        if store_id and not request.user.is_authenticated and len(request.query_params) == 1:
            cache.set(f"store_menu_thumbnails_{store_id}", serializer.data, 60*60*12) # 12h
            
        return Response(serializer.data)

    def get_queryset(self):
        user = self.request.user
        queryset = Product.objects.all()

        # Isolate by Role
        if not user.is_authenticated:
            queryset = Product.objects.filter(is_active=True, store__is_active=True, store__billing_paused=False).exclude(
                Q(requires_inventory=True, requires_kitchen=False) &
                (Q(stock__isnull=True) | Q(stock__quantity__lte=0))
            )
        elif user.role in ['ADMIN', 'SUPERUSER'] or user.is_superuser:
            pass # See all
        elif user.role == 'SELLER':
            queryset = queryset.filter(store__owner=user)
        elif user.role in ['CHEF', 'ACCOUNTANT', 'DELIVERY'] and user.employed_store:
            queryset = queryset.filter(store=user.employed_store)
        else:
            queryset = Product.objects.filter(is_active=True, store__is_active=True, store__billing_paused=False).exclude(
                Q(requires_inventory=True, requires_kitchen=False) &
                (Q(stock__isnull=True) | Q(stock__quantity__lte=0))
            )
            
        store_id = self.request.query_params.get('store', None)
        category_id = self.request.query_params.get('category', None)
        if store_id is not None:
            queryset = queryset.filter(store_id=store_id)
        if category_id is not None:
            queryset = queryset.filter(category_id=category_id)
            
        if self.action in ('list', 'retrieve'):
            from catalog.stats_views import annotate_product_reviews
            return annotate_product_reviews(queryset.select_related('category', 'stock'))
        return queryset

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        if not serializer.is_valid():
            print("PRODUCT CREATION VALIDATION ERROR:", serializer.errors)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        if not serializer.is_valid():
            print("PRODUCT UPDATE VALIDATION ERROR:", serializer.errors)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)

    def perform_create(self, serializer):
        product = serializer.save()
        self._handle_initial_stock(product)

    def perform_update(self, serializer):
        product = serializer.save()
        self._handle_initial_stock(product)

    def _handle_initial_stock(self, product):
        initial_stock = self.request.data.get('initial_stock')
        
        # Check if initial_stock was actually provided in the request
        if initial_stock is not None:
            stripped = str(initial_stock).strip()
            if stripped != '':
                try:
                    stock_qty = Decimal(stripped)
                    # If valid quantity provided (even 0), track inventory
                    product.requires_inventory = True
                    product.save(update_fields=['requires_inventory'])
                    
                    stock, created = InventoryStock.objects.get_or_create(product=product)
                    stock.quantity = stock_qty
                    stock.save()
                except (ValueError, TypeError, InvalidOperation):
                    # Fallback for invalid numeric input
                    pass
            else:
                 # Explicitly sent empty string -> Disable inventory tracking
                 product.requires_inventory = False
                 product.save(update_fields=['requires_inventory'])
                 # Optionally delete the stock record if it exists
                 InventoryStock.objects.filter(product=product).delete()

    def destroy(self, request, *args, **kwargs):
        """Soft-delete: mark product inactive instead of hard-deleting.
        This avoids 500 errors from PROTECT foreign keys on OrderItem."""
        product = self.get_object()
        product.is_active = False
        product.save(update_fields=['is_active'])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def toggle_status(self, request, pk=None):
        """Seller action: Toggle product is_active to manually mark out-of-stock"""
        product = self.get_object()
        is_seller_admin_su = request.user.role in ['SELLER', 'ADMIN', 'SUPERUSER'] or request.user.is_superuser
        if not is_seller_admin_su:
             return Response({"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN)
             
        product.is_active = not product.is_active
        product.save()
        return Response({"status": "toggled", "is_active": product.is_active})

    @action(detail=False, methods=['get'])
    def recommendations(self, request):
        """
        AI-Powered Recommendations Endpoint (Simulated)
        In a real scenario, this would call a recommendation engine.
        For now, it returns 3 random active products biased towards the current store if provided.
        """
        queryset = self.get_queryset()
        
        # Simple randomization for demonstration
        recommendations = queryset.order_by('?')[:3]
        serializer = self.get_serializer(recommendations, many=True)
        return Response(serializer.data)

class CategoryViewSet(viewsets.ModelViewSet):
    """
    CRUD view for sellers and admins to manage categories, read-only for customers.
    """
    queryset = Category.objects.exclude(store__billing_paused=True)
    serializer_class = CategorySerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = None
    
    def list(self, request, *args, **kwargs):
        # Cache global categories (common filter list)
        if not request.query_params:
            cached_data = cache.get("all_categories_with_rail_images_v2")
            if cached_data:
                return Response(cached_data)
        
        response = super().list(request, *args, **kwargs)
        
        if not request.query_params:
            cache.set("all_categories_with_rail_images_v2", response.data, 60*60*24)
        return response

    def get_queryset(self):
        queryset = super().get_queryset()
        store_id = self.request.query_params.get('store', None)
        if store_id is not None:
            queryset = queryset.filter(Q(store__isnull=True) | Q(store_id=store_id))
        return queryset

    def create(self, request, *args, **kwargs):
        name = request.data.get('name', '').strip()
        if not name:
            return Response({"detail": "Name is required."}, status=status.HTTP_400_BAD_REQUEST)
        
        # Lowercase both and compare to prevent duplicates
        existing = Category.objects.filter(name__iexact=name).first()
        if existing:
            serializer = self.get_serializer(existing)
            return Response(serializer.data, status=status.HTTP_200_OK)
            
        data = request.data.copy()
        data['store'] = None
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

class InventoryStockViewSet(viewsets.ModelViewSet):
    """
    CRUD view for sellers to manage inventory levels.
    """
    serializer_class = InventoryStockSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self):
        user = self.request.user
        stocks = InventoryStock.objects.select_related('product', 'ingredient').order_by('pk')
        store_id = self.request.query_params.get('store')
        if store_id:
            stocks = stocks.filter(Q(product__store_id=store_id) | Q(ingredient__store_id=store_id))
        if user.role == 'SELLER':
            return stocks.filter(Q(product__store__owner=user) | Q(ingredient__store__owner=user))
        if user.role in ['ADMIN', 'SUPERUSER'] or user.is_superuser:
            return stocks
        if user.role in ['CHEF', 'ACCOUNTANT', 'DELIVERY'] and user.employed_store:
            return stocks.filter(Q(product__store=user.employed_store) | Q(ingredient__store=user.employed_store))
        return stocks.none()

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def adjust(self, request, pk=None):
        """Manually adjust stock (restock/deduct)"""
        stock = self.get_object()
        if request.user.role not in ['SELLER', 'ADMIN', 'SUPERUSER', 'CHEF'] and not request.user.is_superuser:
             return Response({"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN)
             
        adjustment = request.data.get('adjustment', 0)
        try:
            adjustment = Decimal(str(adjustment))
            stock = InventoryStock.objects.select_for_update().get(pk=stock.pk)
            expected = request.data.get('expected_quantity')
            if expected is not None and Decimal(str(expected)) != stock.quantity:
                return Response({'error': 'Stock changed. Check the latest count and try again.'}, status=409)
            if not adjustment.is_finite() or stock.quantity + adjustment > Decimal('99999999.99'):
                return Response({'error': 'Invalid adjustment amount'}, status=400)
            if stock.quantity + adjustment < Decimal('0'):
                return Response({"error": "Stock cannot be negative"}, status=status.HTTP_400_BAD_REQUEST)
                
            previous_qty = stock.quantity
            stock.quantity += adjustment
            stock.save()
            
            # Log the adjustment
            StockAdjustmentLog.objects.create(
                stock=stock,
                previous_quantity=previous_qty,
                new_quantity=stock.quantity,
                reason=f"Manual adjustment by {request.user.username}"
            )
            
            return Response({"status": "Stock adjusted", "new_quantity": stock.quantity})
        except (ValueError, TypeError, InvalidOperation):
            return Response({"error": "Invalid adjustment amount"}, status=status.HTTP_400_BAD_REQUEST)

class IngredientViewSet(viewsets.ModelViewSet):
    serializer_class = IngredientSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        rows = Ingredient.objects.all()
        store_id = self.request.query_params.get('store')
        if store_id:
            rows = rows.filter(store_id=store_id)
        if user.role == 'SELLER':
            return rows.filter(store__owner=user)
        elif user.role in ['ADMIN', 'SUPERUSER'] or user.is_superuser:
            return rows
        elif user.role in ['CHEF', 'ACCOUNTANT', 'DELIVERY'] and user.employed_store:
            return rows.filter(store=user.employed_store)
        return Ingredient.objects.none()

class RecipeIngredientViewSet(viewsets.ModelViewSet):
    serializer_class = RecipeIngredientSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        rows = RecipeIngredient.objects.all()
        store_id = self.request.query_params.get('store')
        if store_id:
            rows = rows.filter(product__store_id=store_id)
        if user.role == 'SELLER':
            return rows.filter(product__store__owner=user)
        elif user.role in ['ADMIN', 'SUPERUSER'] or user.is_superuser:
            return rows
        elif user.role in ['CHEF', 'ACCOUNTANT', 'DELIVERY'] and user.employed_store:
            return rows.filter(product__store=user.employed_store)
        return RecipeIngredient.objects.none()
