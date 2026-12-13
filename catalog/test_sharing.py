from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from catalog.models import Product
from stores.models import Store
from users.models import User


class ProductShareTests(TestCase):
    def setUp(self):
        owner = User.objects.create_user(username='shop-owner', role='SELLER')
        self.store = Store.objects.create(owner=owner, name='Tea & Co')
        self.product = Product.objects.create(store=self.store, name='Tea "Special" <Cup>', price=500)
        self.link = reverse('product-share', args=[self.product.pk])

    def test_preview_is_public_escaped_and_query_free(self):
        response = self.client.get(self.link, {'ref': 'ignored'}, secure=True)
        self.assertContains(response, 'content="Tea &quot;Special&quot; &lt;Cup&gt;"')
        self.assertContains(response, 'Tea &amp; Co on Chapuu')
        self.assertContains(response, f'content="https://testserver{self.link}"')
        self.assertContains(response, 'content="https://testserver/logo.png"')
        self.assertNotContains(response, 'ignored')
        self.assertContains(response, f'location.replace("/products/{self.product.pk}")')

    def test_only_public_products_are_shared(self):
        self.client.force_login(self.store.owner)
        Product.objects.filter(pk=self.product.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.link).status_code, 404)
        Product.objects.filter(pk=self.product.pk).update(is_active=True, requires_inventory=True, requires_kitchen=False)
        self.assertEqual(self.client.get(self.link).status_code, 404)

    def test_photo_and_cached_preview_respect_visibility(self):
        with TemporaryDirectory() as root, self.settings(MEDIA_ROOT=root):
            data = BytesIO()
            Image.new('RGB', (120, 80), 'red').save(data, 'PNG')
            self.product.image = SimpleUploadedFile('tea.png', data.getvalue(), content_type='image/png')
            self.product.save()
            page = self.client.get(self.link)
            url = page.context['image_url']
            self.assertContains(page, f'property="og:image" content="{url}"')
            response = self.client.get(url)
            self.assertEqual(response['Content-Type'], 'image/jpeg')
            with Image.open(BytesIO(response.content)) as photo:
                self.assertEqual(photo.size, (600, 600))
            Store.objects.filter(pk=self.store.pk).update(billing_paused=True)
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.get(self.link).status_code, 404)
