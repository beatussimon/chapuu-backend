"""Public product links for messaging apps that read HTML without running JavaScript."""
from io import BytesIO

from django.core.cache import cache
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_safe
from PIL import Image, ImageOps

from config.references import reference
from .menu import public_products
from .thumbnails import thumbnail_version


@require_safe
def product_share(request, pk):
    product = get_object_or_404(public_products().select_related('store'), **reference(pk))
    photo = product.image or product.image2 or product.store.image
    image_path = reverse('product-share-image', args=[product.public_id, thumbnail_version(photo)]) if photo else '/logo.png'
    return render(request, 'catalog/product_share.html', {
        'product': product,
        'share_url': request.build_absolute_uri(product.public_path),
        'image_url': request.build_absolute_uri(image_path),
        'product_path': product.public_path,
    })


@require_safe
def product_share_image(request, pk, version):
    product = get_object_or_404(public_products().select_related('store'), **reference(pk))
    photo = product.image or product.image2 or product.store.image
    if not photo or version != thumbnail_version(photo):
        raise Http404
    key = f'product-share-jpeg-v1:{version}'
    data = cache.get(key)
    if data is None:
        try:
            with photo.open('rb') as source, Image.open(source) as original:
                image = ImageOps.exif_transpose(original).convert('RGB')
                preview = ImageOps.pad(image, (600, 600), color='white')
                output = BytesIO()
                preview.save(output, 'JPEG', quality=82)
                data = output.getvalue()
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            raise Http404 from error
        cache.set(key, data, 86400)
    return HttpResponse(data, content_type='image/jpeg')
