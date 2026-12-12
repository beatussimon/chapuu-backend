import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from catalog.models import Ingredient, InventoryStock, Product, RecipeIngredient
from catalog.serializers import ProductSerializer
from orders.models import Order, OrderItem
from orders.serializers import PublicOrderSerializer
from reservations.serializers import ReservationOrderSerializer
from stores.models import Store


class ProductModifierTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username='modifier-seller', role='SELLER')
        cls.customer = get_user_model().objects.create_user(username='modifier-customer')
        cls.store = Store.objects.create(name='Harbor Kitchen', owner=cls.owner)
        cls.product = Product.objects.create(
            name='Pilau', price=1000, store=cls.store, options=[
                {'id': 'size', 'title': 'Size', 'type': 'single', 'required': True, 'kind': 'variation',
                 'choices': [
                     {'id': 'regular', 'name': 'Regular', 'price_delta': 0, 'is_default': True},
                     {'id': 'large', 'name': 'Large', 'price_delta': 250.70},
                 ]},
                {'id': 'sauce', 'title': 'Sauce', 'type': 'single', 'required': False,
                 'choices': [{'id': 'chilli', 'name': 'Chilli', 'price_delta': 30, 'is_default': True}]},
                {'id': 'extra', 'title': 'Extras', 'type': 'multiple', 'required': False, 'max_selection': 2,
                 'choices': [
                     {'id': 'salad', 'name': 'Salad', 'price_delta': 75.35},
                     {'id': 'beans', 'name': 'Beans', 'price_delta': 50},
                     {'id': 'rice', 'name': 'Rice', 'price_delta': 40},
                 ]},
            ],
        )
        cls.plain = Product.objects.create(name='Tea', price=200, store=cls.store)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.customer)

    def checkout(self, *items):
        from orders.tests import submit_with_receipt
        return submit_with_receipt(self.client, reverse('order-list'), {
            'store': self.store.pk,
            'fulfillment_mode': 'TAKEAWAY',
            'payment_message': 'TEST-PAYMENT-REFERENCE',
            'items': list(items),
        })

    def test_reference_alone_cannot_create_an_order(self):
        before = Order.objects.count()
        response = self.client.post(reverse('order-list'), {
            'store': self.store.pk, 'fulfillment_mode': 'TAKEAWAY',
            'payment_message': 'Reference without receipt',
            'items': [{'product': self.plain.pk, 'quantity': 1}],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('payment_receipt', response.data)
        self.assertEqual(Order.objects.count(), before)

    @override_settings(STORAGES={
        'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    })
    def test_order_receipt_and_selected_options_are_submitted_together(self):
        from base64 import b64decode

        payload = {
            'store': self.store.pk, 'fulfillment_mode': 'TAKEAWAY', 'payment_message': 'Test reference',
            'items': [{'product': self.product.pk, 'quantity': 1,
                       'selected_options': {'size': 'large', 'sauce': '', 'extra': []}}],
        }

        def submit(content):
            return self.client.post(reverse('order-list'), {
                'order_payload': json.dumps(payload),
                'payment_receipt': SimpleUploadedFile('sample.gif', content, content_type='image/gif'),
            }, format='multipart')

        before = Order.objects.count()
        self.assertEqual(submit(b'invalid image').status_code, 400)
        self.assertEqual(Order.objects.count(), before)
        response = submit(b64decode('R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='))
        self.assertEqual(response.status_code, 201, response.data)
        order = Order.objects.get(pk=response.data['id'])
        self.assertTrue(order.payment_receipt)
        self.assertEqual(order.items.get().selected_options['size'], 'large')
        self.assertEqual(order.total_amount, Decimal('1250.70'))

    def test_seller_multipart_menu_edit_and_customer_checkout(self):
        self.client.force_authenticate(self.owner)
        groups = self.product.options + [
            {'id': 'cook', 'kind': 'preparation', 'type': 'single', 'title': 'Preparation',
             'required': True, 'choices': [{'id': 'grill', 'name': 'Grilled', 'price_delta': 50}]},
            {'id': 'spice', 'kind': 'seasoning', 'type': 'single', 'title': 'Seasoning',
             'required': False, 'choices': [{'id': 'hot', 'name': 'Hot', 'price_delta': 0}]},
            {'id': 'side', 'kind': 'side', 'type': 'multiple', 'title': 'Sides',
             'required': False, 'choices': [{'id': 'rice', 'name': 'Rice', 'price_delta': 100}]},
        ]
        url = reverse('product-detail', args=[self.product.pk])
        response = self.client.patch(url, {'options': json.dumps(groups)}, format='multipart')
        self.assertEqual(response.status_code, 200, response.data)
        self.client.force_authenticate(self.customer)
        menu_item = self.client.get(url).data
        self.assertEqual(menu_item['options'][-1]['choices'][0]['name'], 'Rice')
        selections = {'size': 'regular', 'sauce': '', 'extra': [], 'cook': 'grill',
                      'spice': 'hot', 'side': ['rice']}
        result = self.checkout({'product': self.product.pk, 'quantity': 2,
                                'selected_options': selections, 'expected_unit_price': 1150})
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data['total_amount'], '2300.00')
        self.assertEqual(result.data['items'][0]['selected_options'], selections)
        self.assertEqual([g['title'] for g in result.data['items'][0]['option_summary']],
                         ['Size', 'Preparation', 'Seasoning', 'Sides'])

    def test_catalog_configuration_validates_shape_ids_prices_defaults_and_limits(self):
        for changes in (
            {'options': {'id': 'size'}},
            {'options': [self.product.options[0], self.product.options[0]]},
            {'options': [{**self.product.options[0], 'max_selection': 2}]},
            {'options': [{**self.product.options[0], 'choices': [
                self.product.options[0]['choices'][0], self.product.options[0]['choices'][0],
            ]}]},
            {'options': [{**self.product.options[0], 'choices': [
                self.product.options[0]['choices'][0],
                {**self.product.options[0]['choices'][1], 'is_default': True},
            ]}]},
            {'options': [{**self.product.options[0], 'choices': [
                {'id': 'bad', 'name': 'Bad', 'price_delta': -0.01},
            ]}]},
        ):
            with self.subTest(changes=changes):
                serializer = ProductSerializer(self.product, data=changes, partial=True)
                self.assertFalse(serializer.is_valid())
                self.assertIn('options', serializer.errors)

        serializer = ProductSerializer(self.product, data={'options': self.product.options}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.save().options[0]['choices'][1]['price_delta'], 250.70)

    def test_server_prices_order_ignores_submitted_prices_and_persists_summary(self):
        result = self.checkout({
            'product': self.product.pk,
            'quantity': 2,
            'selected_options': {'size': 'large', 'sauce': '', 'extra': ['beans', 'salad']},
            'unit_price': '1.00',
            'option_summary': [{'title': 'Injected', 'choices': []}],
            'expected_unit_price': '1376.05',
        })
        self.assertEqual(result.status_code, 201, result.data)
        order = Order.objects.get(pk=result.data['id'])
        self.assertEqual(order.total_amount, Decimal('2752.10'))
        item = order.items.get()
        self.assertEqual(item.unit_price, Decimal('1376.05'))
        self.assertEqual(item.selected_options, {'size': 'large', 'sauce': '', 'extra': ['salad', 'beans']})
        self.assertEqual(item.option_summary, [
            {'title': 'Size', 'choices': [{'name': 'Large', 'price_delta': 250.70}]},
            {'title': 'Extras', 'choices': [
                {'name': 'Salad', 'price_delta': 75.35}, {'name': 'Beans', 'price_delta': 50},
            ]},
        ])

        repeated = self.checkout({
            'product': self.product.pk, 'quantity': 2, 'selected_options': item.selected_options,
            'expected_unit_price': '1376.05',
        })
        self.assertEqual(repeated.status_code, 201, repeated.data)
        self.assertEqual(repeated.data['total_amount'], '2752.10')

        Product.objects.filter(pk=self.product.pk).update(options=[])
        self.assertEqual(result.data['items'][0]['option_summary'], item.option_summary)
        self.assertEqual(PublicOrderSerializer(order).data['items'][0]['option_summary'], item.option_summary)
        self.assertEqual(ReservationOrderSerializer(order).data['items'][0]['option_summary'], item.option_summary)

    def test_defaults_and_old_products_are_supported(self):
        result = self.checkout({'product': self.product.pk}, {'product': self.plain.pk, 'quantity': 2})
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data['total_amount'], '1430.00')
        self.assertEqual(result.data['items'][0]['selected_options'], {'size': 'regular', 'sauce': 'chilli'})
        self.assertEqual(result.data['items'][1]['selected_options'], {})
        self.assertEqual(result.data['items'][1]['option_summary'], [])

    def test_invalid_selections_and_stale_prices_leave_no_order(self):
        for selections in (
            {'unknown': 'regular'}, {'size': 'sold-out'}, {'size': ''}, {'size': ['regular']},
            {'extra': 'salad'}, {'extra': ['salad', 'salad']}, {'extra': ['salad', 'beans', 'rice']},
        ):
            with self.subTest(selections=selections):
                result = self.checkout({'product': self.product.pk, 'selected_options': selections})
                self.assertEqual(result.status_code, 400, result.data)
                self.assertIn('items.0.selected_options', result.data)

        result = self.checkout({'product': self.product.pk, 'expected_unit_price': '1000.00'})
        self.assertEqual(result.status_code, 400, result.data)
        self.assertIn('changed to 1030.00', str(result.data['items.0.expected_unit_price']))
        self.assertFalse(Order.objects.exists())

    def test_positive_minimum_requires_choices_even_when_required_flag_is_false(self):
        options = [self.product.options[0], {**self.product.options[2], 'min_selection': 1}]
        Product.objects.filter(pk=self.product.pk).update(options=options)
        result = self.checkout({'product': self.product.pk})
        self.assertEqual(result.status_code, 400, result.data)
        self.assertIn('Extras', str(result.data['items.0.selected_options']))
        result = self.checkout({'product': self.product.pk, 'selected_options': {'extra': ['beans']}})
        self.assertEqual(result.status_code, 201, result.data)

    def test_stock_is_aggregated_across_options_and_shared_ingredients(self):
        Product.objects.filter(pk=self.product.pk).update(requires_inventory=True, requires_kitchen=True)
        Product.objects.filter(pk=self.plain.pk).update(requires_kitchen=True)
        direct = InventoryStock.objects.create(product=self.product, quantity=3)
        ingredient = Ingredient.objects.create(store=self.store, name='Rice', unit_of_measure='kg')
        stock = InventoryStock.objects.create(ingredient=ingredient, quantity=8)
        RecipeIngredient.objects.create(product=self.product, ingredient=ingredient, quantity_required=2)
        RecipeIngredient.objects.create(product=self.plain, ingredient=ingredient, quantity_required=3)
        regular = {'product': self.product.pk, 'quantity': 2, 'selected_options': {'size': 'regular'}}
        large = {'product': self.product.pk, 'quantity': 2, 'selected_options': {'size': 'large'}}
        result = self.checkout(regular, large)
        self.assertEqual(result.status_code, 400, result.data)
        self.assertIn('Only 3.00 available', str(result.data))
        large['quantity'] = 1
        result = self.checkout(regular, large, {'product': self.plain.pk})
        self.assertEqual(result.status_code, 400, result.data)
        self.assertIn('Insufficient stock for ingredient Rice', str(result.data))
        self.assertFalse(Order.objects.exists())
        direct.refresh_from_db()
        stock.refresh_from_db()
        self.assertEqual(direct.quantity, 3)
        self.assertEqual(stock.quantity, 8)

        result = self.checkout(regular, large)
        self.assertEqual(result.status_code, 201, result.data)
        direct.refresh_from_db()
        stock.refresh_from_db()
        self.assertEqual(direct.quantity, 0)
        self.assertEqual(stock.quantity, 2)
        self.assertEqual(OrderItem.objects.count(), 2)
