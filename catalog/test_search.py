from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from catalog.models import Category, Product
from reviews.models import StoreReview
from stores.models import KitchenSettings, Store


@override_settings(CACHES={
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'catalog-search-tests',
    },
})
class SearchEndpointTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        owner = get_user_model().objects.create_user(username='search-test-seller', role='SELLER')
        cls.nearby = Store.objects.create(
            owner=owner, name='Harbor Kitchen', location='Kivukoni', latitude=-6.82, longitude=39.29,
        )
        cls.far = Store.objects.create(
            owner=owner, name='Garden Kitchen', location='Oyster Bay', latitude=-6.77, longitude=39.28,
        )
        cls.closed = Store.objects.create(
            owner=owner, name='Evening Kitchen', location='Kivukoni', latitude=-6.82, longitude=39.29,
            is_open=False,
        )
        cls.shop = Store.objects.create(
            owner=owner, name='Harbor Shop', location='Kivukoni', latitude=-6.82, longitude=39.29,
            store_type=Store.StoreType.SHOP,
        )
        cls.inactive_store = Store.objects.create(owner=owner, name='Hidden Kitchen', is_active=False)
        cls.category = Category.objects.create(name='Rice')
        cls.inactive_category = Category.objects.create(name='Hidden Rice', store=cls.inactive_store)
        cls.affordable = Product.objects.create(
            store=cls.nearby, name='Pilau Bowl', category=cls.category, price=10000,
        )
        cls.premium = Product.objects.create(
            store=cls.nearby, name='Pilau Platter', category=cls.category, price=15000,
            estimated_prep_time_minutes=25,
        )
        cls.inactive_product = Product.objects.create(
            store=cls.nearby, name='Hidden Pilau', price=1000, is_active=False,
        )
        cls.out_of_stock = Product.objects.create(
            store=cls.nearby, name='Unstocked Pilau', price=1000, requires_inventory=True,
        )
        for store in (cls.far, cls.closed, cls.shop, cls.inactive_store):
            Product.objects.create(store=store, name='Pilau Special', category=cls.category, price=9000)
        KitchenSettings.objects.update_or_create(
            store=cls.nearby, defaults={'default_prep_time_minutes': 12},
        )
        StoreReview.objects.create(store=cls.nearby, rating=5)
        StoreReview.objects.create(store=cls.nearby, rating=4)
        StoreReview.objects.create(store=cls.far, rating=3)

    def setUp(self):
        self.client = APIClient()
        self.search = reverse('universal-search')
        self.trending = reverse('trending-search')
        cache.clear()
        self.addCleanup(cache.clear)

    def vote(self, kind, pk):
        return self.client.post(self.trending, {'kind': kind, 'id': pk}, format='json')

    def test_dish_results_exclude_unrelated_products_from_matching_store_names(self):
        dish = Product.objects.create(store=self.nearby, name='Harbor Soup', price=4500)
        matches = self.client.get(self.search, {'q': 'harbor'}).data['results']
        self.assertEqual([item['id'] for item in matches['products']], [dish.id])
        self.assertIn(self.nearby.pk, [place['id'] for place in matches['stores']])
        menu = self.client.get(self.search, {'q': 'harbor kitchen'}).data['results']
        self.assertIn(self.affordable.id, [item['id'] for item in menu['products']])

    def test_search_respects_operational_filters_and_radius(self):
        response = self.client.get(self.search, {
            'q': 'pilau', 'type': 'all', 'store_type': 'RESTAURANT', 'is_open': 'true',
            'lat': -6.82, 'lng': 39.29, 'radius': 1, 'max_price': 12000,
            'max_prep': 15, 'min_rating': 4,
        })
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['location_active'])
        results = response.data['results']
        self.assertEqual([store['id'] for store in results['stores']], [self.nearby.pk])
        self.assertEqual([product['id'] for product in results['products']], [self.affordable.pk])
        self.assertEqual(results['products'][0]['distance_km'], 0)
        self.assertEqual(results['products'][0]['prep_time_minutes'], 12)
        self.assertEqual(results['products'][0]['store_id'], self.nearby.pk)
        self.assertEqual(response.data['total_count'], 2)

    def test_price_prep_and_rating_each_filter_products(self):
        common = {'q': 'pilau', 'type': 'products', 'store_type': 'RESTAURANT', 'is_open': 'true'}
        for filters, expected in (
            ({'max_price': 12000}, 2),
            ({'max_prep': 12}, 1),
            ({'min_rating': 4}, 2),
        ):
            with self.subTest(filters=filters):
                response = self.client.get(self.search, {**common, **filters})
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(response.data['total_count'], expected)

    def test_pagination_counts_only_selected_result_type_and_preserves_filters(self):
        response = self.client.get(self.search, {
            'q': 'pilau', 'type': 'products', 'store_type': 'RESTAURANT', 'is_open': 'true',
            'lat': -6.82, 'lng': 39.29, 'radius': 1, 'max_price': 20000, 'limit': 1,
        })
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['total_count'], 2)
        self.assertEqual(set(response.data['results']), {'products'})
        next_url = urlsplit(response.data['next'])
        self.assertEqual(parse_qs(next_url.query)['max_price'], ['20000'])
        last = self.client.get(f'{next_url.path}?{next_url.query}')
        self.assertEqual(last.data['total_count'], 2)
        self.assertIsNone(last.data['next'])
        self.assertIsNotNone(last.data['previous'])
        self.assertNotEqual(response.data['results']['products'][0]['id'], last.data['results']['products'][0]['id'])

        store_page = self.client.get(self.search, {'q': 'pilau', 'type': 'stores', 'limit': 1, 'min_rating': 4})
        self.assertEqual(store_page.data['total_count'], 1)
        self.assertIsNone(store_page.data['next'])

    def test_invalid_query_parameters_are_reported(self):
        for params in ({'limit': 'no'}, {'offset': -1}, {'radius': 'nan'}, {'lat': 0}, {'category': 'missing'}, {'sort': 'unsupported'}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self.search, params).status_code, 400)

    def test_category_name_combines_with_text_and_includes_child_categories(self):
        child = Category.objects.create(name='Pilau', parent=self.category)
        Product.objects.filter(pk=self.affordable.pk).update(category=child)
        similar_category = Category.objects.create(name='Rice flour')
        Product.objects.create(store=self.nearby, name='Pilau Flour', category=similar_category, price=1000)
        Product.objects.create(store=self.nearby, name='Plain Rice', category=child, price=1000)

        response = self.client.get(self.search, {
            'q': 'bowl', 'category_name': 'rIcE', 'type': 'all', 'sort': 'name',
        })
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([store['id'] for store in response.data['results']['stores']], [self.nearby.pk])
        self.assertEqual([product['id'] for product in response.data['results']['products']], [self.affordable.pk])

        response = self.client.get(self.search, {
            'q': 'flour', 'category_name': 'Rice', 'type': 'all',
        })
        self.assertEqual(response.data['total_count'], 0)

        response = self.client.get(self.search, {'type': 'products', 'category': self.category.pk, 'q': 'bowl'})
        self.assertEqual(response.data['total_count'], 0)
        response = self.client.get(self.search, {'type': 'products', 'category': child.pk, 'q': 'bowl'})
        self.assertEqual(response.data['total_count'], 1)

    def test_each_sort_applies_before_pagination_to_products_and_stores(self):
        StoreReview.objects.create(store=self.far, rating=3)
        StoreReview.objects.create(store=self.far, rating=3)
        far_product = Product.objects.get(store=self.far)
        common = {'type': 'all', 'store_type': 'RESTAURANT', 'is_open': 'true', 'q': 'pilau', 'limit': 1}
        for sort, extra, first, second in (
            ('name', {}, (self.far, self.affordable), (self.nearby, self.premium)),
            ('rating', {}, (self.nearby, self.affordable), (self.far, self.premium)),
            ('popular', {}, (self.far, far_product), (self.nearby, self.affordable)),
            ('distance', {'lat': -6.77, 'lng': 39.28, 'radius': 0},
             (self.far, far_product), (self.nearby, self.affordable)),
        ):
            with self.subTest(sort=sort):
                params = {**common, **extra, 'sort': sort}
                page = self.client.get(self.search, params)
                self.assertEqual(page.status_code, 200, page.data)
                next_url = urlsplit(page.data['next'])
                self.assertEqual(parse_qs(next_url.query)['sort'], [sort])
                next_page = self.client.get(f'{next_url.path}?{next_url.query}')
                for response, expected in ((page, first), (next_page, second)):
                    store, product = expected
                    self.assertEqual(response.data['results']['stores'][0]['id'], store.pk)
                    self.assertEqual(response.data['results']['products'][0]['id'], product.pk)

    def test_distance_sort_puts_missing_coordinates_last_and_radius_uses_full_precision(self):
        unknown = Store.objects.create(owner=self.nearby.owner, name='Unknown Kitchen')
        unknown_product = Product.objects.create(store=unknown, name='Pilau Unknown', price=5000)
        boundary = Store.objects.create(
            owner=self.nearby.owner, name='Boundary Kitchen', latitude=-6.81099, longitude=39.29,
        )
        boundary_product = Product.objects.create(store=boundary, name='Pilau Boundary', price=5000)
        params = {'q': 'pilau', 'lat': -6.82, 'lng': 39.29, 'sort': 'distance'}
        response = self.client.get(self.search, {**params, 'radius': 0})
        self.assertEqual(response.status_code, 200, response.data)
        stores = response.data['results']['stores']
        products = response.data['results']['products']
        self.assertEqual((stores[-1]['id'], stores[-1]['distance_km']), (unknown.pk, None))
        self.assertEqual((products[-1]['id'], products[-1]['distance_km']), (unknown_product.pk, None))
        self.assertEqual(next(store['distance_km'] for store in stores if store['id'] == boundary.pk), 1)

        response = self.client.get(self.search, {**params, 'radius': 1})
        self.assertNotIn(boundary.pk, [store['id'] for store in response.data['results']['stores']])
        self.assertNotIn(boundary_product.pk, [product['id'] for product in response.data['results']['products']])

        browse = self.client.get(reverse('store-list'), {'lat': -6.82, 'lng': 39.29, 'radius': 1})
        self.assertNotIn(boundary.pk, [store['id'] for store in browse.data['results']])

    def test_billboard_ranks_real_product_reviews_and_leaves_unrated_items_unscored(self):
        StoreReview.objects.create(store=self.nearby, product=self.affordable, rating=5)
        StoreReview.objects.create(store=self.nearby, product=self.premium, rating=3)
        for params in ({}, {'lat': -6.82, 'lng': 39.29}):
            data = self.client.get(reverse('billboard-list'), params).data
            rated = data['highly_rated']
            self.assertEqual([item['id'] for item in rated], [self.affordable.pk])
            self.assertEqual(rated[0]['review_count'], 1)
            self.assertEqual(rated[0]['rating'], 5)
            for item in data['popular_dishes']:
                if not item['review_count']:
                    self.assertIsNone(item['rating'])

    def test_billboard_radius_excludes_unlocated_and_outside_stores(self):
        StoreReview.objects.create(store=self.nearby, product=self.affordable, rating=5)
        unknown = Store.objects.create(owner=self.nearby.owner, name='Unknown Kitchen')
        Product.objects.create(store=unknown, name='Pilau Unknown', price=5000)
        url = reverse('billboard-list')
        coords = {'lat': -6.82, 'lng': 39.29}
        default = self.client.get(url, coords)
        self.assertEqual(default.status_code, 200, default.data)
        self.assertIn(self.far.pk, [store['id'] for store in default.data['top_stores']])
        nearby = self.client.get(url, {**coords, 'radius': 1})
        self.assertEqual(nearby.status_code, 200, nearby.data)
        for key in ('top_stores', 'popular_dishes', 'quick_bites', 'highly_rated'):
            self.assertTrue(nearby.data[key])
            self.assertTrue(all(item['distance_km'] == 0 for item in nearby.data[key]))
        empty = self.client.get(url, {'lat': 0, 'lng': 0, 'radius': 1})
        self.assertEqual(empty.status_code, 200, empty.data)
        for key in ('top_stores', 'trending_items', 'popular_dishes', 'quick_bites', 'highly_rated'):
            self.assertEqual(empty.data[key], [])
        self.assertEqual(empty.data['metrics']['total_stores'], 5)
        for radius in (0, -1, 20041, 'nan', 'any'):
            with self.subTest(radius=radius):
                self.assertEqual(self.client.get(url, {**coords, 'radius': radius}).status_code, 400)

    def test_trending_counts_catalog_selections_and_refreshes_names(self):
        self.assertEqual(self.client.get(self.trending).data, {'results': []})
        self.assertEqual(self.vote('store', self.nearby.pk).status_code, 204)
        self.assertEqual(self.vote('category', self.category.pk).status_code, 204)
        for _ in range(3):
            self.assertEqual(self.vote('product', self.affordable.pk).status_code, 204)
        self.affordable.name = 'Pilau Plate'
        self.affordable.save(update_fields=['name'])

        result = self.client.get(self.trending).data['results']
        self.assertEqual(result[0], {'kind': 'product', 'id': self.affordable.pk, 'name': 'Pilau Plate'})
        self.assertEqual({entry['kind'] for entry in result}, {'product', 'store', 'category'})

        self.nearby.is_active = False
        self.nearby.save(update_fields=['is_active'])
        self.assertEqual(self.client.get(self.trending).data['results'], [
            {'kind': 'category', 'id': self.category.pk, 'name': 'Rice'},
        ])

    def test_trending_rejects_text_and_non_searchable_entries(self):
        for payload in (
            {'kind': 'product', 'id': True}, {'kind': 'product', 'id': str(self.affordable.pk)},
            {'q': 'coconut rice'}, {'kind': 'product', 'id': self.affordable.pk, 'q': 'coconut rice'},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post(self.trending, payload, format='json').status_code, 400)

        for kind, pk in (
            ('store', self.inactive_store.pk), ('category', self.inactive_category.pk),
            ('product', self.inactive_product.pk), ('product', self.out_of_stock.pk), ('product', 900000),
        ):
            with self.subTest(kind=kind, pk=pk):
                self.assertEqual(self.vote(kind, pk).status_code, 404)
        self.assertEqual(self.client.get(self.trending).data['results'], [])

    def test_trending_reads_only_the_current_seven_calendar_days(self):
        now = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
        with patch('catalog.search_views.timezone.now', return_value=now - timedelta(days=7)):
            self.assertEqual(self.vote('product', self.premium.pk).status_code, 204)
        with patch('catalog.search_views.timezone.now', return_value=now - timedelta(days=6)):
            self.assertEqual(self.vote('product', self.affordable.pk).status_code, 204)
        with patch('catalog.search_views.timezone.now', return_value=now):
            self.assertEqual(self.client.get(self.trending).data['results'], [
                {'kind': 'product', 'id': self.affordable.pk, 'name': self.affordable.name},
            ])
