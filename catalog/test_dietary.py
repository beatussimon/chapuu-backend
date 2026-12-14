from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from catalog.models import Category, Product
from reviews.models import StoreReview
from stores.models import Store
from users.models import User


class DietaryLabelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(username='diet-owner', role='SELLER')
        cls.cafe = Store.objects.create(owner=cls.seller, name='Cafe')
        cls.other = Store.objects.create(owner=cls.seller, name='Shop')
        category = Category.objects.create(name='Meals')
        cls.rice = Product.objects.create(
            store=cls.cafe, name='Rice', price=2000, category=category, is_vegan=True,
            estimated_prep_time_minutes=5,
        )
        cls.eggs = Product.objects.create(
            store=cls.cafe, name='Eggs', price=1000, is_vegetarian=True,
        )
        cls.untagged = Product.objects.create(store=cls.cafe, name='Vegan special', price=1200)
        Product.objects.create(store=cls.other, name='Steak', price=3000)
        Product.objects.create(store=cls.other, name='Beans', price=500, is_active=False, is_vegan=True)
        for product in (cls.rice, cls.untagged):
            StoreReview.objects.create(store=cls.cafe, product=product, rating=5)

    def setUp(self):
        self.client = APIClient()
        self.menu = reverse('product-list')
        self.search = reverse('universal-search')
        self.home = reverse('billboard-list')

    def test_filters_do_not_share_full_menu_cache_and_seller_edit_invalidates_it(self):
        params = {'store': self.cafe.pk}
        full = self.client.get(self.menu, params)
        self.assertEqual(len(full.json()), 3)
        vegan = self.client.get(self.menu, dict(params, diet='vegan'), HTTP_IF_NONE_MATCH=full['ETag'])
        self.assertEqual([p['name'] for p in vegan.json()], ['Rice'])
        self.assertIn('no-store', vegan['Cache-Control'])
        vegetarian = self.client.get(self.menu, dict(params, diet='vegetarian'))
        self.assertCountEqual([p['name'] for p in vegetarian.json()], ['Rice', 'Eggs'])
        self.assertEqual(len(self.client.get(self.menu, params).json()), 3)

        self.client.force_authenticate(self.seller)
        url = reverse('product-detail', args=[self.rice.public_id])
        response = self.client.patch(url, {'is_vegetarian': 'false'}, format='multipart')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['is_vegan'])
        self.client.force_authenticate(None)
        updated = self.client.get(self.menu, params, HTTP_IF_NONE_MATCH=full['ETag'])
        self.assertEqual(updated.status_code, 200)
        self.assertFalse(any(item['is_vegan'] for item in updated.json()))
        self.assertEqual(self.client.get(self.menu, dict(params, diet='vegan')).json(), [])

    def test_seller_can_label_and_downgrade_vegan_item(self):
        url = reverse('product-detail', args=[self.untagged.pk])
        self.assertFalse(self.untagged.is_vegan)
        self.assertFalse(self.untagged.is_vegetarian)
        self.assertIn(self.client.patch(url, {'is_vegan': True}).status_code, (401, 403))
        self.client.force_authenticate(self.seller)
        response = self.client.patch(url, {'is_vegan': 'true'}, format='multipart')
        self.assertTrue(response.data['is_vegan'])
        self.assertTrue(response.data['is_vegetarian'])
        response = self.client.patch(url, {'is_vegan': 'false', 'is_vegetarian': 'true'}, format='multipart')
        self.assertFalse(response.data['is_vegan'])
        self.assertTrue(response.data['is_vegetarian'])

    def test_search_restricts_stores_to_matching_available_products(self):
        for kind in ('stores', 'all'):
            data = self.client.get(self.search, {'type': kind, 'diet': 'vegan'}).data['results']
            self.assertEqual([row['id'] for row in data['stores']], [self.cafe.pk])
        self.assertEqual([row['id'] for row in data['products']], [self.rice.pk])
        self.assertEqual([row['name'] for row in data['categories']], ['Meals'])
        data = self.client.get(self.search, {'diet': 'vegetarian', 'max_price': 1500}).data['results']
        self.assertEqual([row['id'] for row in data['products']], [self.eggs.pk])

    def test_billboard_includes_labels_and_applies_diet_before_pagination(self):
        home = self.client.get(self.home, {'diet': 'vegan'}).data
        self.assertEqual([store['id'] for store in home['top_stores']], [self.cafe.pk])
        for section, collection in [('quick_bites', 'quick'), ('popular_dishes', 'popular'), ('highly_rated', 'rated')]:
            with self.subTest(section=section):
                self.assertEqual([row['id'] for row in home[section]], [self.rice.pk])
                item = home[section][0]
                self.assertTrue(item['is_vegetarian'])
                self.assertTrue(item['is_vegan'])
                self.assertEqual(item['category_name'], 'Meals')
                page = self.client.get(self.home, {'diet': 'vegan', 'collection': collection}).data
                self.assertEqual(page['count'], 1)
                self.assertEqual([row['id'] for row in page['results']], [self.rice.pk])

    def test_unknown_diet_is_rejected(self):
        for url in (self.menu, self.home, self.search):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url, {'diet': 'fish'}).status_code, 400)
