from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework import status
from catalog.models import Category, Product
from stores.models import Store

User = get_user_model()

class UniversalCategoryTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='test_seller', password='password', role='SELLER')
        self.client.force_authenticate(user=self.user)
        self.store = Store.objects.create(name='Test Store', owner=self.user)

    def test_create_category_duplicate_prevention(self):
        # Create category 1: 'Beverages'
        res1 = self.client.post('/api/categories/', {'name': 'Beverages'})
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Category.objects.count(), 1)
        self.assertIsNone(Category.objects.first().store)

        # Create category 2: 'beverages' (lowercase duplicate)
        res2 = self.client.post('/api/categories/', {'name': 'beverages'})
        self.assertEqual(res2.status_code, status.HTTP_200_OK) # Returns 200 OK for existing
        self.assertEqual(Category.objects.count(), 1) # Count remains 1!

        # Create category 3: 'BEVERAGES' (uppercase duplicate)
        res3 = self.client.post('/api/categories/', {'name': 'BEVERAGES'})
        self.assertEqual(res3.status_code, status.HTTP_200_OK)
        self.assertEqual(Category.objects.count(), 1) # Count remains 1!

        # Create category 4: 'Pizza' (different category)
        res4 = self.client.post('/api/categories/', {'name': 'Pizza'})
        self.assertEqual(res4.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Category.objects.count(), 2)


class UniversalSearchTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='search_seller', password='password', role='SELLER')
        self.store = Store.objects.create(name='Rose Foods', location='Dar es salaam', owner=self.user, is_active=True)
        self.category = Category.objects.create(name='Rice Dishes')
        self.product = Product.objects.create(
            store=self.store,
            category=self.category,
            name='Wali wa Nazi',
            description='Coconut rice with beans',
            price=2500,
            is_active=True
        )

    def test_universal_search_by_product_name(self):
        # Searching "wali" should return the matching product AND the store selling it
        response = self.client.get('/api/search/', {'q': 'wali', 'type': 'all'})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        
        products = response.data['results']['products']
        stores = response.data['results']['stores']
        
        self.assertTrue(any(p['id'] == self.product.id for p in products))
        self.assertTrue(any(s['id'] == self.store.id for s in stores))

    def test_universal_search_by_category_name(self):
        # Searching "Rice" (matching Category name) should return the product
        response = self.client.get('/api/search/', {'q': 'Rice', 'type': 'products'})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        products = response.data['results']['products']
        self.assertTrue(any(p['id'] == self.product.id for p in products))

    def test_store_search_by_product_keyword(self):
        # Searching "wali" on /api/stores/ should return "Rose Foods"
        response = self.client.get('/api/stores/', {'search': 'wali'})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = response.data.get('results') if 'results' in response.data else response.data
        self.assertTrue(any(s['id'] == self.store.id for s in results))


class ProductThumbnailTests(TestCase):
    @staticmethod
    def photo(color):
        output = BytesIO()
        Image.new('RGB', (900, 600), color).save(output, 'PNG')
        return SimpleUploadedFile('product.png', output.getvalue(), content_type='image/png')

    def test_menu_thumbnail_tracks_each_products_current_photo(self):
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            owner = User.objects.create_user(username='thumbnail-seller', role='SELLER')
            store = Store.objects.create(name='Thumbnail Store', owner=owner)
            product = Product.objects.create(store=store, name='Sample', price=100, image=self.photo('red'))

            def menu_thumbnail():
                response = self.client.get('/api/products/', {'store': store.pk})
                self.assertEqual(response.status_code, 200)
                return response.data[0]['thumbnail_url']

            red_url = menu_thumbnail()
            response = self.client.get(red_url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response['Content-Type'], 'image/webp')
            with Image.open(BytesIO(response.content)) as thumbnail:
                self.assertEqual(thumbnail.size, (384, 256))
                red, _, blue = thumbnail.convert('RGB').getpixel((20, 20))
                self.assertGreater(red, blue)

            product.image = self.photo('blue')
            product.save()
            blue_url = menu_thumbnail()
            self.assertNotEqual(red_url, blue_url)
            self.assertEqual(self.client.get(red_url).status_code, 404)
            response = self.client.get(blue_url)
            self.assertEqual(response.status_code, 200)
            with Image.open(BytesIO(response.content)) as thumbnail:
                red, _, blue = thumbnail.convert('RGB').getpixel((20, 20))
                self.assertGreater(blue, red)

class CategoryRailImageTests(TestCase):
    def test_category_upload_overrides_product_photo_and_refreshes_cached_list(self):
        owner = User.objects.create_user(username='rail-owner', role='SELLER')
        store = Store.objects.create(name='Rail store', owner=owner)
        category = Category.objects.create(name='Dessert')
        child = Category.objects.create(name='Cake', parent=category)
        product = Product.objects.create(name='Chocolate cake', store=store, category=child, price=100)
        Product.objects.filter(pk=product.pk).update(image='products/cake.webp')

        def rail_images():
            response = self.client.get('/api/categories/')
            self.assertEqual(response.status_code, 200)
            parent = next(item for item in response.data if item['id'] == category.pk)
            return parent['image_url'], parent['subcategories'][0]['image_url']

        product_url = 'http://testserver/media/products/cake.webp'
        self.assertEqual(rail_images(), (product_url, product_url))
        category.rail_image = 'categories/dessert.webp'
        category.save(update_fields=['rail_image'])
        child.rail_image = 'categories/cake.webp'
        child.save(update_fields=['rail_image'])
        self.assertEqual(rail_images(), (
            'http://testserver/media/categories/dessert.webp',
            'http://testserver/media/categories/cake.webp',
        ))
        category.rail_image = ''
        category.save(update_fields=['rail_image'])
        self.assertEqual(rail_images()[0], product_url)
