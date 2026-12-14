from rest_framework.test import APITestCase

from .models import CustomerPreferences, User


class PrivatePreferencesTests(APITestCase):
    url = '/api/auth/users/me/preferences/'
    preferences = {
        'foods': [], 'drinks': [], 'radius_km': 10,
        'diet': 'vegan', 'allergies': ['wheat', 'tree_nuts'], 'other_allergy': 'Kiwi',
    }

    @classmethod
    def setUpTestData(cls):
        cls.customer = User.objects.create_user(username='first')
        cls.other = User.objects.create_user(username='second')

    def setUp(self):
        self.client.force_authenticate(self.customer)

    def put(self, data):
        return self.client.put(self.url, data, format='json')

    def test_private_round_trip_and_removal(self):
        self.assertEqual(self.client.get(self.url).data, {'configured': False})
        expected = dict(self.preferences, configured=True)
        self.assertEqual(self.put(self.preferences).data, expected)
        response = self.client.get(self.url)
        self.assertEqual(response.data, expected)
        for token in ('private', 'no-store'):
            self.assertIn(token, response['Cache-Control'])
        cleared = dict(expected, foods=[], drinks=[], allergies=[], other_allergy='', diet='any')
        self.assertEqual(self.put(cleared).data, cleared)
        self.assertEqual(self.client.get(self.url).data, cleared)
        self.assertEqual(CustomerPreferences.objects.count(), 1)

    def test_nearby_choices_are_real_and_scoped_to_current_availability(self):
        from catalog.models import Category, Product
        from stores.models import Store
        seller = User.objects.create_user(username='merchant', role='SELLER')
        cafe = Store.objects.create(owner=seller, name='Cafe', latitude=-6.79, longitude=39.21)
        food = Category.objects.create(name='Local dishes')
        drinks = Category.objects.create(name='Drinks and beverages')
        tea = Category.objects.create(name='Tea', parent=drinks)
        Product.objects.create(store=cafe, name='Lunch', price=20, category=food)
        Product.objects.create(store=cafe, name='Dinner', price=20, category=food)
        chai = Product.objects.create(store=cafe, name='Chai', price=10, category=tea)
        Product.objects.create(store=cafe, name='Old', price=10, category=tea, is_active=False)
        url = '/api/stats/billboard/'
        query = dict(choices=1, lat=-6.79, lng=39.21, radius=2)
        result = self.client.get(url, query)
        self.assertEqual(result.data, {
            'foods': [{'id': str(food.public_id), 'name': 'Local dishes'}],
            'drinks': [{'id': str(chai.public_id), 'name': 'Chai'}],
        })
        self.assertEqual(self.client.get(url, dict(query, lat=-6.83)).data, {'foods': [], 'drinks': []})
        values = dict(self.preferences, foods=[str(food.public_id)], drinks=[str(chai.public_id)])
        self.assertEqual(self.put(values).data, dict(values, configured=True))
        self.assertEqual(self.put(dict(values, foods=values['foods'] * 2)).status_code, 400)
        self.assertEqual(self.put(dict(values, drinks=values['foods'])).status_code, 400)
        self.assertEqual(self.client.get(self.url).data, dict(values, configured=True))

    def test_independent_of_profile_and_other_accounts(self):
        self.assertEqual(self.put(self.preferences).status_code, 200)
        response = self.client.get('/api/auth/users/me/')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'Kiwi', response.content)
        self.assertNotIn(b'tree_nuts', response.content)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(self.url, {'user': self.customer.pk}).data, {'configured': False})
        self.assertEqual(self.put(dict(self.preferences, user=self.customer.pk)).status_code, 400)
        self.assertEqual(self.put(dict(self.preferences, other_allergy='')).status_code, 200)
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.get(self.url).data['other_allergy'], 'Kiwi')

    def test_only_active_customers(self):
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(self.url).status_code, (401, 403))
        self.assertIn(self.put(self.preferences).status_code, (401, 403))
        for role in User.Role:
            if role != User.Role.CUSTOMER:
                self.client.force_authenticate(User.objects.create_user(username=role, role=role))
                self.assertEqual(self.client.get(self.url).status_code, 403)
                self.assertEqual(self.put(self.preferences).status_code, 403)
        self.customer.is_active = False
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.put(self.preferences).status_code, 403)
        self.assertFalse(CustomerPreferences.objects.exists())

    def test_strict_complete_form(self):
        self.assertEqual(self.put(self.preferences).status_code, 200)
        for field in self.preferences:
            partial = self.preferences.copy()
            del partial[field]
            self.assertEqual(self.put(partial).status_code, 400)
        for field, bad_values in {
            'foods': [['rice', 'rice'], ['tea'], 'pizza', [None]],
            'drinks': [['rice'], ['tea', 'tea'], None],
            'diet': ['keto', 1, []],
            'radius_km': [1, 20, '5', False, 2.0],
            'allergies': [['tree nuts'], ['milk', 'milk'], 'wheat', ['private-input']],
            'other_allergy': [10, False, None, '<b>private-input</b>', 'x' * 61, 'a\nb', 'a\u202eb'],
            'configured': [False], 'share': [True],
        }.items():
            for value in bad_values:
                with self.subTest(field=field, value=value):
                    response = self.put({**self.preferences, field: value})
                    self.assertEqual(response.status_code, 400)
                    self.assertNotIn(b'private-input', response.content)
        self.assertEqual(self.client.get(self.url).data, dict(self.preferences, configured=True))
