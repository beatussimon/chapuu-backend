from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils.html import escapejs
from rest_framework.test import APIClient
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
        self.assertContains(response, f'content="https://testserver{self.product.public_path}"')
        self.assertContains(response, 'content="https://testserver/logo.png"')
        self.assertNotContains(response, 'ignored')
        self.assertContains(response, f'location.replace("{escapejs(self.product.public_path)}")')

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

    def test_uuid_survives_rename_and_favorite_changes(self):
        uuid = str(self.product.public_id)
        self.assertEqual(self.product.public_path, f'/products/tea-special-cup-{uuid}')
        url = f'/api/products/{uuid}/'
        data = self.client.get(url).json()
        self.assertEqual(data['public_id'], uuid)
        self.assertEqual(data['slug'], 'tea-special-cup')
        self.assertEqual(self.client.get('/api/products/invalid-key/').status_code, 404)
        Product.objects.filter(pk=self.product.pk).update(name='Green Tea')
        self.assertEqual(self.client.get(url).json()['slug'], 'green-tea')
        page = self.client.get(reverse('product-share', args=[uuid]))
        self.assertContains(page, f'href="/products/green-tea-{uuid}"')
        customer = User.objects.create_user(username='buyer')
        self.client = APIClient()
        self.client.force_authenticate(customer)
        self.assertEqual(self.client.put(url+'favorite/').status_code, 204)
        self.assertTrue(customer.favorite_products.filter(pk=self.product.pk).exists())
        self.assertEqual(self.client.delete(url+'favorite/').status_code, 204)
        self.assertFalse(customer.favorite_products.exists())
