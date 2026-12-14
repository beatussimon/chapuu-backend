from config.references import PublicLookupMixin, reference
from django.db import transaction
from rest_framework import viewsets, permissions, status
from django.db.models import Case, F, Q, When
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from PIL import Image
from catalog.thumbnails import product_thumbnail, thumbnail_version
from rest_framework.decorators import action
from rest_framework.response import Response
from catalog.dietary import DietParameters, filter_diet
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

from catalog.menu import public_menu, public_products



class ProductViewSet(PublicLookupMixin, viewsets.ModelViewSet):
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
            Product.objects.filter(is_active=True, store__is_active=True, store__billing_paused=False).only('image'), **reference(pk)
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
        store_id = request.query_params.get('store')
        if store_id is not None and (
            not store_id.isascii() or not store_id.isdecimal() or len(store_id) > 19
            or int(store_id) > 9223372036854775807
        ):
            return Response([])
        queryset = self.filter_queryset(self.get_queryset())
        if 'diet' in request.query_params:
            params = DietParameters(data=request.query_params.dict())
            params.is_valid(raise_exception=True)
            queryset = filter_diet(queryset, params.validated_data)
        if store_id:
            queryset = queryset.order_by('-created_at', '-pk')
        user = request.user
        customer = not user.is_authenticated or (user.role == 'CUSTOMER' and not user.is_superuser)
        if customer and store_id and len(request.query_params) == 1:
            return public_menu(self, request, queryset)
        return Response(self.get_serializer(queryset, many=True).data,
                        headers={'Cache-Control': 'private, no-store'})

    def get_queryset(self):
        user = self.request.user
        queryset = Product.objects.all()

        if self.action == 'list' and 'favorites' in self.request.query_params:
            if not user.is_authenticated:
                return queryset.none()
            queryset = public_products().filter(favorited_by=user).annotate(
                store_name=F('store__name'), store_is_business=F('store__owner__is_business'),
            )
        elif not user.is_authenticated:
            queryset = public_products()
        elif user.role in ['ADMIN', 'SUPERUSER'] or user.is_superuser:
            pass # See all
        elif user.role == 'SELLER':
            queryset = queryset.filter(store__owner=user)
        elif user.role in ['CHEF', 'ACCOUNTANT', 'DELIVERY'] and user.employed_store:
            queryset = queryset.filter(store=user.employed_store)
        else:
            queryset = public_products()
            
        store_id = self.request.query_params.get('store', None)
        category_id = self.request.query_params.get('category', None)
        if store_id is not None:
            queryset = queryset.filter(store_id=store_id)
        if category_id is not None:
            queryset = queryset.filter(category_id=category_id)
            
        if self.action == 'retrieve':
            # The detail view must stand alone when opened by a public link.
            queryset = queryset.annotate(
                store_name=F('store__name'), store_is_open=F('store__is_open'),
                store_is_business=F('store__owner__is_business'),
            )

        if self.action in ('list', 'retrieve'):
            from catalog.stats_views import annotate_product_reviews
            return annotate_product_reviews(queryset.select_related('category', 'stock'))
        return queryset

    @action(detail=True, methods=['get'])
    def related(self, request, pk=None):
        from catalog.stats_views import annotate_product_reviews, billboard_products

        source = get_object_or_404(public_products().only('store_id', 'category_id'), **reference(pk))
        products = billboard_products({}).exclude(pk=source.pk)
        # Use the seller's menu first, then favor matching categories across stores.
        ranking = [Case(When(store_id=source.store_id, then=0), default=1)]
        if source.category_id:
            ranking.append(Case(When(category_id=source.category_id, then=0), default=1))
        products = annotate_product_reviews(products).select_related('category', 'stock').annotate(
            store_name=F('store__name'), store_is_open=F('store__is_open'),
        ).order_by(*ranking, '-created_at', '-pk')
        page = StandardPagination()
        items = page.paginate_queryset(products, request, view=self)
        response = page.get_paginated_response(self.get_serializer(items, many=True).data)
        response['Cache-Control'] = 'private, no-store'
        return response

    @action(detail=True, methods=['put', 'delete'], permission_classes=[permissions.IsAuthenticated])
    def favorite(self, request, pk=None):
        saved = request.user.favorite_products
        lookup = reference(pk)
        if request.method == 'DELETE':
            product_id = saved.filter(**lookup).values_list('pk', flat=True).first()
            if product_id:
                saved.remove(product_id)
        else:
            saved.add(get_object_or_404(public_products(), **lookup))
        return Response(status=status.HTTP_204_NO_CONTENT)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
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

class CategoryViewSet(PublicLookupMixin, viewsets.ModelViewSet):
    """
    CRUD view for sellers and admins to manage categories, read-only for customers.
    """
    queryset = Category.objects.exclude(store__billing_paused=True)
    serializer_class = CategorySerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = None
    
    def get_queryset(self):
        from django.db.models import Count, OuterRef, Prefetch, Subquery

        # Two queries for the rail and its children, including live counts and
        # fallback photos. Bulk inventory and billing updates need no cache purge.
        photos = Product.objects.filter(
            is_active=True, store__is_active=True, store__billing_paused=False,
        ).exclude(image='').exclude(image__isnull=True).order_by('pk')
        categories = super().get_queryset().annotate(
            direct_count=Count('products', filter=Q(
                products__is_active=True, products__store__is_active=True,
                products__store__billing_paused=False)),
            first_image=Subquery(photos.filter(category=OuterRef('pk')).values('image')[:1]),
        )
        queryset = categories.annotate(
            child_image=Subquery(photos.filter(category__parent=OuterRef('pk')).values('image')[:1]),
        ).prefetch_related(Prefetch('subcategories', queryset=categories.order_by('pk'),
                                    to_attr='visible_children'))
        store_id = self.request.query_params.get('store')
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

class InventoryStockViewSet(PublicLookupMixin, viewsets.ModelViewSet):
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

class IngredientViewSet(PublicLookupMixin, viewsets.ModelViewSet):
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

class RecipeIngredientViewSet(PublicLookupMixin, viewsets.ModelViewSet):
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
