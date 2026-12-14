from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.db.models import F
from django.test import TestCase
from django.urls import reverse
from redis.exceptions import ConnectionError as RedisConnectionError
from rest_framework.test import APIClient

from catalog.models import Category, InventoryStock, Product
from catalog.serializers import ProductSerializer
from reviews.models import StoreReview
from stores.models import CurrencyConfig, Store, StorePaymentMethod
from users.models import User


class LiveMenuTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client = APIClient()
        self.seller = User.objects.create_user(username='menu-seller', role='SELLER')
        self.buyer = User.objects.create_user(username='menu-buyer')
        self.store = Store.objects.create(owner=self.seller, name='Cafe')
        self.category = Category.objects.create(name='Food')
        self.item = Product.objects.create(
            store=self.store, name='Fish', category=self.category, price=120,
            requires_inventory=True, requires_kitchen=False)
        self.stock, _ = InventoryStock.objects.update_or_create(
            product=self.item, defaults={'quantity': 3})

    def test_public_product_detail_includes_current_branch_without_prior_search(self):
        url = reverse('product-detail', args=[self.item.public_id])
        data = self.client.get(url).json()
        self.assertEqual(data['store_id'], self.store.pk)
        self.assertEqual(data['store_name'], self.store.name)
        self.assertEqual(data['store_is_open'], self.store.is_open)
        Store.objects.filter(pk=self.store.pk).update(name='New branch', is_open=False)
        data = self.client.get(url).json()
        self.assertEqual(data['store_name'], 'New branch')
        self.assertIs(data['store_is_open'], False)

    def test_product_favorites_are_private_and_follow_stock(self):
        url = reverse('product-favorite', args=[self.item.pk])
        listing = reverse('product-list')
        self.assertIn(self.client.put(url).status_code, (401, 403))
        self.client.force_authenticate(self.buyer)
        for _ in range(2):
            self.assertEqual(self.client.put(url).status_code, 204)
        saved = self.client.get(listing, {'favorites': 1}).data
        self.assertEqual([item['store_name'] for item in saved], ['Cafe'])
        self.assertFalse(self.buyer.favorite_stores.exists())
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.get(listing, {'favorites': 1}).data, [])
        self.client.force_authenticate(self.buyer)
        InventoryStock.objects.filter(pk=self.stock.pk).update(quantity=0)
        self.assertEqual(self.client.get(listing, {'favorites': 1}).data, [])
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertFalse(self.buyer.favorite_products.exists())

    def menu(self, **headers):
        return self.client.get(reverse('product-list'), {'store': self.store.pk}, **headers)

    def test_new_products_lead_the_warm_store_menu_and_seller_list(self):
        previous = self.menu()
        second = Product.objects.create(store=self.store, name='Soup', price=90)
        newest = Product.objects.create(store=self.store, name='Salad', price=100)
        # Equal timestamps must still give a stable newest-first ordering.
        Product.objects.filter(pk=second.pk).update(created_at=newest.created_at)
        Product.objects.filter(pk=self.item.pk).update(name='Updated fish')
        expected = [newest.pk, second.pk, self.item.pk]
        changed = self.menu(HTTP_IF_NONE_MATCH=previous['ETag'])
        self.assertEqual([item['id'] for item in changed.data], expected)
        self.assertEqual([item['id'] for item in self.menu().data], expected)
        self.client.force_authenticate(self.seller)
        seller = self.client.get(reverse('product-list'), {'store': self.store.pk, 'page': 1})
        self.assertEqual([item['id'] for item in seller.data], expected)

    def test_stock_refresh_reuses_static_menu_and_handles_sellout(self):
        first = self.menu()
        self.assertEqual(first.data[0]['stock_quantity'], 3)
        self.assertEqual(self.menu(HTTP_IF_NONE_MATCH=first['ETag']).status_code, 304)
        InventoryStock.objects.filter(pk=self.stock.pk).update(quantity=F('quantity') - 1)
        with patch.object(ProductSerializer, 'to_representation', side_effect=AssertionError):
            changed = self.menu(HTTP_IF_NONE_MATCH=first['ETag'])
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.data[0]['stock_quantity'], 2)
        self.assertNotEqual(first['ETag'], changed['ETag'])
        InventoryStock.objects.filter(pk=self.stock.pk).update(quantity=0)
        self.assertEqual(self.menu().data, [])
        InventoryStock.objects.filter(pk=self.stock.pk).update(quantity=9)
        self.assertEqual(self.menu().data[0]['stock_quantity'], 9)

    def test_bulk_updates_cannot_reuse_a_stale_revision(self):
        first = self.menu()
        Product.objects.filter(pk=self.item.pk).update(price=140, name='New')
        Category.objects.filter(pk=self.category.pk).update(name='Lunch')
        current = self.menu(HTTP_IF_NONE_MATCH=first['ETag'])
        self.assertEqual(Decimal(current.data[0]['price']), 140)
        self.assertEqual(current.data[0]['category_name'], 'Lunch')
        self.assertEqual(current.data[0]['name'], 'New')
        review = StoreReview.objects.create(store=self.store, product=self.item, rating=3)
        self.assertEqual(self.menu().data[0]['avg_rating'], 3)
        StoreReview.objects.filter(pk=review.pk).update(rating=5)
        self.assertEqual(self.menu().data[0]['avg_rating'], 5)
        Store.objects.filter(pk=self.store.pk).update(billing_paused=True)
        self.assertEqual(self.menu().data, [])

    def test_customer_menu_does_not_leak_seller_items(self):
        Product.objects.create(store=self.store, name='Draft', price=1, is_active=False)
        self.client.force_authenticate(self.seller)
        self.assertEqual(len(self.menu().data), 2)
        self.client.force_authenticate(self.buyer)
        self.assertEqual([row['name'] for row in self.menu().data], ['Fish'])
        self.client.force_authenticate(None)
        self.assertEqual([row['name'] for row in self.menu().data], ['Fish'])

    def test_cache_unavailable_and_host_changes(self):
        Product.objects.filter(pk=self.item.pk).update(image='products/a.jpg')
        self.assertTrue(self.menu().data[0]['image_url'].startswith('http://testserver/'))
        with self.settings(ALLOWED_HOSTS=['localhost','testserver']):
            self.assertTrue(self.menu(HTTP_HOST='localhost').data[0]['image_url'].startswith('http://localhost/'))
        with patch('catalog.menu.cache.get', side_effect=RedisConnectionError), \
             patch('catalog.menu.cache.set', side_effect=RedisConnectionError):
            self.assertEqual(self.menu().data[0]['stock_quantity'], 3)

    def test_store_payment_details_and_rates_are_current(self):
        path = reverse('store-detail', args=[self.store.pk])
        self.assertEqual(self.client.get(path).data['payment_methods'], [])
        method = StorePaymentMethod.objects.create(store=self.store, provider='Test', account_number='1')
        self.assertEqual(self.client.get(path).data['payment_methods'][0]['account_number'], '1')
        StorePaymentMethod.objects.filter(pk=method.pk).update(account_number='2')
        self.assertEqual(self.client.get(path).data['payment_methods'][0]['account_number'], '2')
        for code, rate in [('T1', 1), ('T2', 2)]:
            CurrencyConfig.objects.create(code=code, name=code, symbol=code, rate_to_base=rate)
        self.assertEqual(CurrencyConfig.convert(100, 'T1', 'T2'), 50)
        CurrencyConfig.objects.filter(code='T2').update(rate_to_base=4)
        self.assertEqual(CurrencyConfig.convert(100, 'T1', 'T2'), 25)

    def test_browse_query_count_is_bounded(self):
        for i in range(12):
            category = Category.objects.create(name=str(i), parent=self.category)
            Product.objects.create(store=self.store, name=str(i), category=category, price=100)
        with self.assertNumQueries(2):
            response = self.client.get(reverse('category-list'))
            self.assertEqual(response.status_code, 200)
        with self.assertNumQueries(1):
            self.assertEqual(len(self.menu().data), 13)
        with self.assertNumQueries(1):
            self.assertEqual(len(self.menu().data), 13)
