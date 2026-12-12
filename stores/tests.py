from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APITestCase
from reviews.models import StoreReview
from django.contrib.auth import get_user_model
from stores.models import Store, GlobalPaymentMethod, StorePaymentMethod
from stores.serializers import StorePaymentMethodSerializer

User = get_user_model()

class StorePaymentMethodSerializerTests(TestCase):
    def setUp(self):
        # Create a test owner
        self.owner = User.objects.create_user(
            username='testowner',
            password='testpassword',
            role='SELLER'
        )
        # Create a test store
        self.store = Store.objects.create(
            owner=self.owner,
            name='Test Store',
            location='Test Location'
        )
        # Create a template that requires details (e.g. M-Pesa)
        self.mpesa_template = GlobalPaymentMethod.objects.create(
            name='M-Pesa',
            requires_account_details=True,
            is_active=True
        )
        # Create a template that doesn't require details (e.g. Cash)
        self.cash_template = GlobalPaymentMethod.objects.create(
            name='Cash',
            requires_account_details=False,
            is_active=True
        )

    def test_requires_details_validation_success(self):
        """Should validate successfully when details are provided for M-Pesa"""
        data = {
            'store': self.store.id,
            'global_payment_method': self.mpesa_template.id,
            'account_name': 'Jane Doe',
            'account_number': '0712345678',
            'instructions': 'Send money via Lipa na M-Pesa'
        }
        serializer = StorePaymentMethodSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        validated_data = serializer.validated_data
        self.assertEqual(validated_data['provider'], 'M-Pesa')
        self.assertEqual(validated_data['account_name'], 'Jane Doe')
        self.assertEqual(validated_data['account_number'], '0712345678')

    def test_requires_details_validation_failure_missing_fields(self):
        """Should fail validation when account name or number is missing for M-Pesa"""
        data = {
            'store': self.store.id,
            'global_payment_method': self.mpesa_template.id,
            'account_name': '',
            'account_number': '',
            'instructions': 'Send money'
        }
        serializer = StorePaymentMethodSerializer(data=data)
        self.assertFalse(serializer.is_valid())
        self.assertIn('account_name', serializer.errors)
        self.assertIn('account_number', serializer.errors)

    def test_no_details_required_clears_fields(self):
        """Should validate successfully without details for Cash, and nullify/clear the fields"""
        data = {
            'store': self.store.id,
            'global_payment_method': self.cash_template.id,
            'account_name': 'Should Be Ignored',
            'account_number': '12345',
            'instructions': 'Pay cash at counter'
        }
        serializer = StorePaymentMethodSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        validated_data = serializer.validated_data
        self.assertEqual(validated_data['provider'], 'Cash')
        self.assertEqual(validated_data['account_name'], '')
        self.assertEqual(validated_data['account_number'], '')


class StoreBrowseTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        owner = User.objects.create_user(username='browse-owner', role='SELLER')
        cls.near = Store.objects.create(
            owner=owner, name='Z Cafe', location='Ubungo', latitude=-6.8, longitude=39.2,
            is_active=True, is_open=True, base_delivery_fee=0,
        )
        cls.far = Store.objects.create(
            owner=owner, name='A Shop', location='Sinza', latitude=-6.82, longitude=39.2,
            store_type='SHOP', is_active=True, is_open=False, base_delivery_fee=2000,
        )
        StoreReview.objects.create(store=cls.near, rating=3)
        StoreReview.objects.create(store=cls.far, rating=5)

    def store_ids(self, **params):
        response = self.client.get(reverse('store-list'), params)
        self.assertEqual(response.status_code, 200)
        return [store['id'] for store in response.data['results']]

    def test_store_handle_and_gallery_stay_current_on_list_and_detail(self):
        from stores.models import StoreGalleryImage

        def check_store(username, captions):
            stores = self.client.get(reverse('store-list')).data['results']
            summary = next(store for store in stores if store['id'] == self.near.id)
            detail = self.client.get(reverse('store-detail', args=[self.near.id])).data
            for store in (summary, detail):
                self.assertEqual(store['owner_username'], username)
                self.assertEqual([photo['caption'] for photo in store['gallery_images']], captions)

        check_store('browse-owner', [])
        photo = StoreGalleryImage.objects.create(store=self.near, caption='Dining room')
        check_store('browse-owner', ['Dining room'])
        owner = self.near.owner
        owner.username = 'renamed-owner'
        owner.save(update_fields=['username'])
        check_store('renamed-owner', ['Dining room'])
        photo.delete()
        check_store('renamed-owner', [])

    def test_browse_filters_compose_with_search_and_saved_ids(self):
        ids = f'{self.near.id},{self.far.id}'
        self.assertEqual(self.store_ids(ids=ids, search='Ubungo', free_delivery='true', is_open='true'), [self.near.id])
        self.assertEqual(self.store_ids(ids=ids, store_type='SHOP', top_rated='true'), [self.far.id])
        self.assertEqual(self.store_ids(ids=''), [])

    def test_sort_applies_before_pagination_with_location(self):
        location = {'lat': -6.8, 'lng': 39.2, 'page_size': 1}
        self.assertEqual(self.store_ids(**location, sort='distance'), [self.near.id])
        self.assertEqual(self.store_ids(**location, sort='rating'), [self.far.id])
        self.assertEqual(self.store_ids(**location, sort='name'), [self.far.id])
        self.assertEqual(self.store_ids(**location, sort='name', page=2), [self.near.id])

    def test_under_30_uses_the_upper_delivery_estimate(self):
        self.assertEqual(self.store_ids(lat=-6.8, lng=39.2, under_30='true'), [self.near.id])
        self.assertEqual(self.store_ids(under_30='true'), [])


class RegionalCurrencyTests(APITestCase):
    def test_cached_rates_and_public_response(self):
        from django.core.cache import cache
        from django.utils import timezone
        from unittest.mock import patch

        key = 'chapuu:east-africa:rates:v1'
        cache.delete_many([key, key + ':refresh'])
        self.addCleanup(cache.delete_many, [key, key + ':refresh'])
        rates = {'date': timezone.localdate().isoformat(), 'per_tzs': {'KES': 0.05}}
        with patch('stores.regional_rates.read_rates', return_value=rates) as fetch:
            for _ in range(2):
                self.assertEqual(self.client.get('/api/currencies/regional/').data, rates)
            fetch.assert_called_once()

    def test_bad_rate_is_not_used(self):
        from io import BytesIO
        import json
        from django.utils import timezone
        from unittest.mock import patch
        from stores.regional_rates import CODES, read_rates

        sample = {'date': timezone.localdate().isoformat(),
                  'tzs': {'tzs': 1, **{code.lower(): 1 for code in CODES}, 'ugx': 0}}
        with patch('stores.regional_rates.urlopen',
                   side_effect=[BytesIO(json.dumps(sample).encode()), TimeoutError()]):
            self.assertIsNone(read_rates())
