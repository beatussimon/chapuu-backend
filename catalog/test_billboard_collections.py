from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from catalog.models import Category, Ingredient, InventoryStock, Product, RecipeIngredient
from orders.models import Order, OrderItem
from reviews.models import StoreReview
from stores.models import KitchenSettings, Store


class BillboardCollectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        owner = get_user_model().objects.create_user(username='billboard-owner', role='SELLER')
        cls.near = Store.objects.create(owner=owner, name='Near', latitude=0, longitude=0)
        cls.far = Store.objects.create(
            owner=owner, name='Far', latitude=0, longitude=0.02, is_open=False, store_type=Store.StoreType.SHOP,
        )
        cls.unknown = Store.objects.create(owner=owner, name='Unlocated')
        KitchenSettings.objects.update_or_create(
            store=cls.near, defaults={'default_prep_time_minutes': 11},
        )
        cls.category = Category.objects.create(name='Rice')
        cls.child = Category.objects.create(name='Pilau', parent=cls.category)
        cls.quick = Product.objects.create(store=cls.near, name='Zanzibar Rice', price=7000, category=cls.child)
        cls.slow = Product.objects.create(
            store=cls.near, name='Aromatic Rice', price=9000, category=cls.category, estimated_prep_time_minutes=20,
        )
        cls.far_product = Product.objects.create(
            store=cls.far, name='Fried Rice', price=5000, category=cls.category, estimated_prep_time_minutes=7,
        )
        cls.unrated = Product.objects.create(store=cls.unknown, name='Miscellaneous', price=4000, estimated_prep_time_minutes=6)
        completed = Order.objects.create(store=cls.near, state=Order.State.COMPLETED)
        for quantity in (1, 3):
            OrderItem.objects.create(order=completed, product=cls.quick, quantity=quantity, unit_price=7000)
        StoreReview.objects.create(store=cls.near, order=completed, product=cls.quick, rating=5)
        StoreReview.objects.create(store=cls.near, product=cls.slow, rating=3)
        StoreReview.objects.create(store=cls.far, product=cls.far_product, rating=5)
        cancelled = Order.objects.create(store=cls.near, state=Order.State.CANCELLED)
        OrderItem.objects.create(order=cancelled, product=cls.slow, quantity=50, unit_price=9000)

    def setUp(self):
        self.client = APIClient()
        self.url = reverse('billboard-list')

    def get(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_store_badges_follow_each_owner_across_product_discovery(self):
        business = get_user_model().objects.create_user(username='brand', role='SELLER', is_business=True)
        Store.objects.filter(pk=self.far.pk).update(owner=business)
        self.client.force_authenticate(business)
        business.favorite_products.add(self.quick, self.far_product)
        preview = self.get()
        stores = {row['id']: row['is_business'] for row in preview['top_stores']}
        self.assertIs(stores[self.near.pk], False)
        self.assertIs(stores[self.far.pk], True)
        for items in (
            preview['quick_bites'], preview['popular_dishes'], preview['highly_rated'],
            self.client.get(reverse('universal-search'), {'q': 'rice'}).data['results']['products'],
            self.client.get(reverse('product-related', args=[self.slow.pk])).data['results'],
            self.client.get(reverse('product-list'), {'favorites': 1}).data,
        ):
            badges = {row['id']: row['store_is_business'] for row in items}
            self.assertIs(badges[self.quick.pk], False)
            self.assertIs(badges[self.far_product.pk], True)

    def test_related_pages_prefer_current_store_and_revalidate_availability(self):
        url = reverse('product-related', args=[self.slow.pk])
        match = Product.objects.create(store=self.near, name='Rice bowl', category=self.category, price=400)
        first = self.client.get(url, {'page_size': 2}).data
        self.assertEqual([p['id'] for p in first['results']], [match.pk, self.quick.pk])
        self.assertTrue(first['next'])
        second = self.client.get(url, {'page_size': 2, 'page': 2}).data
        self.assertEqual([p['id'] for p in second['results']], [self.far_product.pk, self.unrated.pk])
        self.assertFalse(second['next'])
        self.assertEqual(second['results'][0]['store_name'], self.far.name)
        self.assertFalse(second['results'][0]['store_is_open'])
        Product.objects.filter(pk=match.pk).update(is_active=False)
        self.assertEqual(self.client.get(url).data['count'], 3)

    def test_review_data_matches_on_the_menu_in_search_and_on_product_details(self):
        menu_url = reverse('product-list')
        params = {'store': self.near.pk}
        products = self.client.get(menu_url, params).data
        menu_item = next(item for item in products if item['id'] == self.quick.pk)
        detail = self.client.get(reverse('product-detail', args=[self.quick.pk])).data
        results = self.client.get(reverse('universal-search'), {'q': self.quick.name}).data['results']
        match = next(item for item in results['products'] if item['id'] == self.quick.pk)
        for item in (menu_item, detail, match):
            self.assertEqual(item['avg_rating'], 5)
            self.assertEqual(item['review_count'], 1)
        StoreReview.objects.create(store=self.near, product=self.quick, rating=3)
        products = self.client.get(menu_url, params).data
        updated = next(item for item in products if item['id'] == self.quick.pk)
        self.assertEqual(updated['review_count'], 2)
        self.assertEqual(updated['avg_rating'], 4)

    def test_previews_match_collection_order_and_pagination_links_preserve_filters(self):
        filters = {'lat': 0, 'lng': 0, 'radius': 10, 'category_name': 'rIcE'}
        preview = self.get(**filters)
        for collection, key in (
            ('quick', 'quick_bites'), ('popular', 'popular_dishes'), ('rated', 'highly_rated'),
        ):
            with self.subTest(collection=collection):
                page = self.get(collection=collection, page_size=1, **filters)
                self.assertEqual(page['results'], preview[key][:1])
                self.assertEqual(page['count'], len(preview[key]))
                self.assertIsNone(page['previous'])
                link = urlsplit(page['next'])
                self.assertEqual(parse_qs(link.query)['category_name'], ['rIcE'])
                second = self.client.get(f'{link.path}?{link.query}').data
                self.assertEqual(second['results'], preview[key][1:2])
                self.assertIsNotNone(second['previous'])

    def test_operational_filters_and_ratings_are_product_specific(self):
        page = self.get(
            collection='popular', radius=3, lat=0, lng=0, is_open='true',
            store_type=Store.StoreType.RESTAURANT, max_price=8000, max_prep=11, min_rating=4.5,
            category_name='Rice',
        )
        self.assertEqual(page['count'], 1)
        item = page['results'][0]
        self.assertEqual(item['id'], self.quick.pk)
        self.assertEqual(item['estimated_prep_time_minutes'], 11)
        self.assertEqual(item['times_ordered'], 4)
        self.assertEqual(item['rating'], 5)
        self.assertEqual(item['review_count'], 1)
        items = {item['id']: item for item in self.get(collection='popular')['results']}
        self.assertEqual(items[self.slow.pk]['times_ordered'], 0)
        self.assertEqual(items[self.slow.pk]['rating'], 3)
        self.assertEqual(items[self.slow.pk]['review_count'], 1)
        self.assertIsNone(items[self.unrated.pk]['rating'])
        self.assertIsNone(items[self.unrated.pk]['distance_km'])
        self.assertEqual(items[self.unrated.pk]['review_count'], 0)

    def test_stock_checks_apply_before_count_and_page_slice(self):
        packaged = Product.objects.create(store=self.near, name='Packaged', price=10, requires_inventory=True)
        InventoryStock.objects.create(product=packaged, quantity='0.99')
        recipe = Product.objects.create(store=self.near, name='Recipe', price=10, requires_kitchen=True)
        ingredient = Ingredient.objects.create(store=self.near, name='Rice', unit_of_measure='kg')
        RecipeIngredient.objects.create(product=recipe, ingredient=ingredient, quantity_required='0.5')
        stock = InventoryStock.objects.create(ingredient=ingredient, quantity='0.49')
        count = len(self.get(collection='popular')['results'])
        self.assertEqual(count, 4)
        stock.quantity = '0.5'
        stock.save(update_fields=['quantity'])
        self.assertEqual(self.get(collection='popular')['count'], count + 1)

    def test_sorting_matches_database_filtering_with_stable_pages(self):
        params = {'collection': 'popular', 'lat': 0, 'lng': 0.02, 'radius': 3, 'page_size': 1}
        for sort, order in (
            ('distance', [self.far_product.pk, self.quick.pk, self.slow.pk]),
            ('rating', [self.quick.pk, self.far_product.pk, self.slow.pk]),
            ('name', [self.slow.pk, self.far_product.pk, self.quick.pk]),
            ('popular', [self.quick.pk, self.slow.pk, self.far_product.pk]),
        ):
            with self.subTest(sort=sort):
                pages = [self.get(**params, sort=sort, page=page) for page in (1, 2, 3)]
                self.assertEqual([page['results'][0]['id'] for page in pages], order)
                self.assertIsNone(pages[-1]['next'])
        self.assertEqual(self.get(collection='quick', lat=0, lng=0, radius=1)['count'], 1)

    def test_page_size_is_capped_and_collection_queries_do_not_grow_per_item(self):
        Product.objects.bulk_create([
            Product(store=self.near, name=f'Dish {i:02}', price=1000) for i in range(60)
        ])
        with self.assertNumQueries(2):
            page = self.get(collection='popular', page_size=1000, sort='name')
        self.assertEqual(len(self.get()['popular_dishes']), 10)
        self.assertEqual(page['count'], 64)
        self.assertEqual(len(page['results']), 48)
        self.assertIsNotNone(page['next'])

    def test_large_collection_pages_stay_distinct_and_bounded(self):
        Product.objects.bulk_create([
            Product(store=self.near, name=f'Dish {i:04}', price=1000) for i in range(1020)
        ])
        seen = set()
        for number in (1, 2, 32, 63, 64):
            with self.assertNumQueries(2):
                page = self.get(collection='popular', page_size=16, page=number)
            self.assertEqual(page['count'], 1024)
            ids = {item['id'] for item in page['results']}
            self.assertEqual(len(ids), 16)
            self.assertTrue(ids.isdisjoint(seen))
            seen.update(ids)
        self.assertIsNone(page['next'])

    def test_invalid_collection_parameters_are_rejected(self):
        for params in (
            {'collection': 'missing'}, {'collection': 'quick', 'sort': 'missing'},
            {'collection': 'quick', 'lat': 0}, {'collection': 'quick', 'radius': -1},
        ):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self.url, params).status_code, 400)
