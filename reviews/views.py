from django.db.models import Count
from rest_framework import viewsets, permissions
from rest_framework.pagination import PageNumberPagination
from reviews.models import StoreReview
from reviews.serializers import StoreReviewSerializer

class StoreReviewPagination(PageNumberPagination):
    page_size = 5
    page_size_query_param = 'page_size'
    max_page_size = 50

    def get_paginated_response(self, data):
        response = super().get_paginated_response(data)
        if self.page.number == 1 and ('product' in self.request.query_params or 'store' in self.request.query_params):
            # Use the same filtered queryset as the list, before pagination.
            # A review can join multiple order lines for the same product.
            reviews = self.page.paginator.object_list
            counts = reviews.order_by().values('rating').annotate(total=Count('pk', distinct=True))
            stars = dict.fromkeys(range(1, 6), 0)
            for row in counts:
                if row['rating'] in stars:
                    stars[row['rating']] = row['total']
            response.data['star_counts'] = stars
        return response


class CustomerReviewAccess(permissions.BasePermission):
    def has_permission(self, request, view):
        return request.method in permissions.SAFE_METHODS or (
            request.user.is_authenticated and request.user.role == 'CUSTOMER'
        )

    def has_object_permission(self, request, view, obj):
        return request.method in permissions.SAFE_METHODS or obj.customer_id == request.user.pk


class StoreReviewViewSet(viewsets.ModelViewSet):
    serializer_class = StoreReviewSerializer
    permission_classes = [CustomerReviewAccess]
    pagination_class = StoreReviewPagination

    def get_queryset(self):
        from django.db.models import Q
        product_id = self.request.query_params.get('product', None)
        store_id = self.request.query_params.get('store', None)
        
        queryset = StoreReview.objects.all()
        if product_id is not None:
            queryset = queryset.filter(
                Q(product_id=product_id) |
                Q(product__isnull=True, order__items__product_id=product_id)
            ).distinct()
        elif store_id is not None:
            queryset = queryset.filter(store__id=store_id)
            
        return queryset.order_by('-created_at', '-pk')

    def perform_create(self, serializer):
        # Auto-assign customer
        serializer.save(customer=self.request.user)
