"""Store-scoped control panel and public signage feeds."""
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.db.models import Q, F
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from catalog.models import Product
from orders.models import Order
from config.references import reference
from .models import Advertisement, Store, TVSettings


def managed(user):
    stores = Store.objects.filter(is_active=True, billing_paused=False)
    if user.is_superuser or user.role in ('ADMIN', 'SUPERUSER'):
        return stores
    return stores.filter(owner=user) if user.role == 'SELLER' else stores.none()


def notify(pk):
    def send():
        layer = get_channel_layer()
        if layer:
            async_to_sync(layer.group_send)(f'tv_{pk}', {'type': 'tv.refresh'})
    transaction.on_commit(send, robust=True)


class Preferences(serializers.ModelSerializer):
    seconds = serializers.IntegerField(min_value=5, max_value=120)
    featured = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=100)

    class Meta:
        model = TVSettings
        fields = ('mode', 'seconds', 'sound', 'show_ads', 'featured')

    def validate_featured(self, ids):
        ids = list(dict.fromkeys(ids))
        if Product.objects.filter(pk__in=ids, store=self.context['store'], is_active=True).count() != len(ids):
            raise serializers.ValidationError('Choose available products from this store.')
        return ids


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def stores(request):
    return Response(list(managed(request.user).order_by('name').values('id','public_id','handle','name','store_type', is_business=F('owner__is_business'))))


@api_view(['GET', 'PUT'])
@permission_classes([AllowAny])
def display(request, pk):
    editing = request.method == 'PUT'
    qs = managed(request.user) if editing and request.user.is_authenticated else Store.objects.filter(is_active=True, billing_paused=False)
    if editing and not request.user.is_authenticated:
        return Response(status=403)
    store = get_object_or_404(qs.annotate(is_business=F('owner__is_business')), **reference(pk))
    if editing:
        form = Preferences(data=request.data, context={'store':store})
        form.is_valid(raise_exception=True)
        config, _ = TVSettings.objects.update_or_create(store=store, defaults=form.validated_data)
        notify(store.pk)
        return Response(Preferences(config).data)
    config = TVSettings.objects.filter(store=store).first() or TVSettings(
        store=store, mode='menu' if store.store_type == 'SHOP' else 'hybrid')
    products = Product.objects.filter(store=store, is_active=True).exclude(
        Q(requires_inventory=True, requires_kitchen=False) & (Q(stock__isnull=True) | Q(stock__quantity__lte=0))
    ).select_related('category').order_by('name','id')
    menu = [{'id':p.pk, 'name':p.name, 'price':str(p.price), 'image':p.image.url if p.image else '',
             'category_name':p.category.name if p.category else ''} for p in products]
    ads = Advertisement.objects.filter(Q(store=store) | Q(store=None), is_active=True).order_by('-pk')
    return Response({'handle':store.handle, 'public_id':str(store.public_id), 'name':store.name, 'is_business':store.is_business, 'image':store.image.url if store.image else '',
                     'settings':Preferences(config).data, 'menu':menu,
                     'ads':[{'id':ad.pk,'title':ad.title,'media':ad.media.url,'global':not ad.store_id}
                            for ad in ads if ad.media]})


@api_view(['GET'])
@permission_classes([AllowAny])
def queue(request):
    rows = Order.objects.filter(store__is_active=True, store__billing_paused=False,
                                state__in=['QUEUED','PREPARING','READY'])
    if 'store' in request.query_params:
        pk = request.query_params['store']
        rows = rows.filter(store__in=Store.objects.filter(**reference(pk)))
    from orders.codes import identify
    return Response([identify(row) for row in rows.order_by('created_at','pk').values(
        'id','public_id','state','created_at','fulfillment_mode', _ordered_at=F('created_at'), table_number=F('table__number'))])

