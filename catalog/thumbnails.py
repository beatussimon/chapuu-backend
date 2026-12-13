from hashlib import sha256
from io import BytesIO

from django.core.cache import cache
from django.urls import reverse
from PIL import Image, ImageOps


def thumbnail_version(image):
    return sha256(image.name.encode()).hexdigest()[:20]


def product_thumbnail_url(product):
    if not product.image or not product.pk:
        return None
    path = reverse('product-thumbnail', kwargs={'pk': product.public_id})
    return f'{path}?v={thumbnail_version(product.image)}'


def product_thumbnail(image, version):
    cache_key = f'product-thumbnail-384-v1:{version}'
    encoded = cache.get(cache_key)
    if encoded is not None:
        return encoded

    with image.storage.open(image.name, 'rb') as source, Image.open(source) as original:
        photo = ImageOps.exif_transpose(original)
        photo.thumbnail((384, 384), Image.Resampling.LANCZOS)
        with BytesIO() as buffer:
            photo.save(buffer, format='WEBP', quality=68)
            encoded = buffer.getvalue()

    cache.set(cache_key, encoded, timeout=7 * 24 * 60 * 60)
    return encoded
