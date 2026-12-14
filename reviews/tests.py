from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework import status
from stores.models import Store
from reviews.models import StoreReview
from reviews.serializers import StoreReviewSerializer

User = get_user_model()

class StoreReviewSerializerTestCase(TestCase):
    def setUp(self):
        # Create user and store for testing
        self.owner = User.objects.create_user(username='owner', password='password123')
        self.customer = User.objects.create_user(username='customer', password='password123')
        self.store = Store.objects.create(
            owner=self.owner,
            name="Test Restaurant",
            location="Test Location",
            store_type="RESTAURANT"
        )

    def test_completed_order_review_is_public_without_order_details(self):
        from orders.models import Order
        order = Order.objects.create(store=self.store, customer=self.customer, total_amount=3000,
                                     state='COMPLETED', customer_phone='123', delivery_location='Private')
        client = APIClient()
        client.force_authenticate(self.customer)
        payload = dict(store=self.store.pk, order=order.pk, rating=4, comment='Fresh')
        from catalog.models import Product
        from orders.models import OrderItem
        self.assertEqual(client.post('/api/reviews/', payload).status_code, 400)
        for name in ('Rice', 'Beans'):
            product = Product.objects.create(store=self.store, name=name, price=1500)
            payload['product'] = product.pk
            self.assertEqual(client.post('/api/reviews/', payload).status_code, 400)
            OrderItem.objects.create(order=order, product=product, quantity=1, unit_price=1500)
            created = client.post('/api/reviews/', payload)
            self.assertEqual(created.status_code, 201, created.data)
            self.assertEqual(client.post('/api/reviews/', payload).status_code, 400)
        self.assertEqual(order.item_reviews.count(), 2)
        detail = client.get(reverse('order-detail', args=[order.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(len(detail.data['feedback']), 2)
        self.assertEqual(set(detail.data['reviewed_products']), {r['product'] for r in detail.data['feedback']})
        client.force_authenticate(None)
        review = client.get('/api/reviews/').data['results'][0]
        self.assertEqual(review['comment'], 'Fresh')
        for field in ('order', 'customer', 'customer_phone', 'delivery_location', 'fulfillment_mode', 'items_reviewed'):
            self.assertNotIn(field, review)

    def test_two_purchased_items_have_independent_public_ratings_after_submission(self):
        from catalog.models import Product
        from orders.models import Order, OrderItem

        order = Order.objects.create(store=self.store, customer=self.customer, state='COMPLETED')
        choices = [(Product.objects.create(store=self.store, name=name, price=500), score)
                   for name, score in [('Bread', 5), ('Milk', 2)]]
        for product, _ in choices:
            OrderItem.objects.create(order=order, product=product, quantity=1, unit_price=500)
        StoreReview.objects.create(store=self.store, customer=self.customer, rating=1, comment='Store only')
        buyer, public = APIClient(), APIClient()
        buyer.force_authenticate(self.customer)
        menu = reverse('product-list')
        self.assertTrue(all(p['review_count'] == 0 for p in public.get(menu, {'store': self.store.pk}).data))
        for index, (product, score) in enumerate(choices):
            response = buyer.post(reverse('review-list'), {
                'order': order.pk, 'store': self.store.pk, 'product': product.pk,
                'rating': score, 'comment': product.name,
            })
            self.assertEqual(response.status_code, 201)
            detail = buyer.get(reverse('order-detail', args=[order.pk])).data
            self.assertEqual(detail['has_review'], index == 1)
            self.assertEqual(len(detail['feedback']), index + 1)
            self.assertIn(product.pk, detail['reviewed_products'])

        listing = {p['id']: p for p in public.get(menu, {'store': self.store.pk}).data}
        for product, score in choices:
            reviews = public.get(reverse('review-list'), {'product': product.pk}).data
            self.assertEqual([r['comment'] for r in reviews['results']], [product.name])
            self.assertEqual(reviews['star_counts'][score], 1)
            for row in (listing[product.pk], public.get(reverse('product-detail', args=[product.pk])).data):
                self.assertEqual((row['review_count'], row['avg_rating']), (1, score))

    def test_valid_review_serializer(self):
        # Valid review comment and rating
        data = {
            'store': self.store.id,
            'rating': 5,
            'comment': "Excellent food and service!"
        }
        serializer = StoreReviewSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data['comment'], "Excellent food and service!")

    def test_missing_comment_fails(self):
        # Empty comment should raise ValidationError
        data = {
            'store': self.store.id,
            'rating': 4,
            'comment': ""
        }
        serializer = StoreReviewSerializer(data=data)
        self.assertFalse(serializer.is_valid())
        self.assertIn('comment', serializer.errors)
        self.assertEqual(str(serializer.errors['comment'][0]), "Comment text is required when leaving a review.")

    def test_whitespace_only_comment_fails(self):
        # Whitespace-only comment should raise ValidationError
        data = {
            'store': self.store.id,
            'rating': 3,
            'comment': "    "
        }
        serializer = StoreReviewSerializer(data=data)
        self.assertFalse(serializer.is_valid())
        self.assertIn('comment', serializer.errors)
        self.assertEqual(str(serializer.errors['comment'][0]), "Comment text is required when leaving a review.")

    def test_public_review_name_matches_private_preview(self):
        # Set up customer name
        self.customer.first_name = "John"
        self.customer.last_name = "Doe"
        self.customer.save()
        
        review = StoreReview.objects.create(
            store=self.store,
            customer=self.customer,
            rating=5,
            comment="Awesome service!"
        )
        
        serializer = StoreReviewSerializer(review)
        data = serializer.data
        
        self.assertEqual(data['customer_name'], "John D.")
        self.assertNotIn('customer_profile_picture', data)
        self.assertNotIn('customer_username', data)
        api = APIClient()
        api.force_authenticate(self.customer)
        self.assertEqual(api.get('/api/auth/users/me/').data['review_display_name'], data['customer_name'])
        self.customer.first_name = ''
        self.assertEqual(StoreReviewSerializer(review).data['customer_name'], 'Anonymous')


class StoreReviewAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner = User.objects.create_user(username='owner_api', password='password123', role='SELLER')
        self.customer = User.objects.create_user(username='customer_api', password='password123', role='CUSTOMER')
        self.store = Store.objects.create(
            owner=self.owner,
            name="Pizza Haven",
            location="Dar es Salaam",
            store_type="RESTAURANT"
        )
        # Create reviews with various ratings
        # 5 star: 3 reviews
        # 4 star: 2 reviews
        # 3 star: 1 review
        # 2 star: 0 reviews
        # 1 star: 0 reviews
        StoreReview.objects.create(store=self.store, customer=self.customer, rating=5, comment="Great!")
        StoreReview.objects.create(store=self.store, customer=self.customer, rating=5, comment="Awesome!")
        StoreReview.objects.create(store=self.store, customer=self.customer, rating=5, comment="Delicious!")
        StoreReview.objects.create(store=self.store, customer=self.customer, rating=4, comment="Good.")
        StoreReview.objects.create(store=self.store, customer=self.customer, rating=4, comment="Nice.")
        StoreReview.objects.create(store=self.store, customer=self.customer, rating=3, comment="Average.")

    def test_rating_breakdown_covers_all_pages_of_the_selected_store(self):
        other = Store.objects.create(owner=self.owner, name='Other store')
        StoreReview.objects.create(store=other, customer=self.customer, rating=1)
        url = reverse('review-list')
        first = self.client.get(url, {'store': self.store.pk}).data
        self.assertEqual(len(first['results']), 5)
        self.assertEqual(first['star_counts'], {5: 3, 4: 2, 3: 1, 2: 0, 1: 0})
        second = self.client.get(url, {'store': self.store.pk, 'page': 2}).data
        self.assertEqual(len(second['results']), 1)
        self.assertNotIn('star_counts', second)

    def test_product_reviews_do_not_include_a_sibling_product_rating(self):
        from catalog.models import Product
        from orders.models import Order, OrderItem

        dish = Product.objects.create(store=self.store, name='Pilau', price=1000)
        side = Product.objects.create(store=self.store, name='Salad', price=500)
        feedback = []
        for target in (dish, side, None):
            order = Order.objects.create(store=self.store, customer=self.customer, fulfillment_mode='TAKEAWAY')
            for product in (dish, dish, side):
                OrderItem.objects.create(order=order, product=product, quantity=1, unit_price=product.price)
            feedback.append(StoreReview.objects.create(store=self.store, order=order, customer=self.customer,
                                                       product=target, rating=5 if target else 3, comment='Good'))
        response = self.client.get(reverse('review-list'), {'product': dish.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['star_counts'], {5: 1, 4: 0, 3: 0, 2: 0, 1: 0})
        self.assertEqual({review['id'] for review in response.data['results']}, {feedback[0].pk})

    def test_store_reviews_stats_endpoint(self):
        url = reverse('store-reviews', kwargs={'pk': self.store.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        
        # Total counts should be 6
        self.assertEqual(response.data['count'], 6)
        
        # Average rating: (5*3 + 4*2 + 3*1)/6 = (15 + 8 + 3)/6 = 26/6 = 4.333 -> 4.3
        self.assertEqual(response.data['avg_rating'], 4.3)
        
        # Star counts breakdown should be accurate (and not all 1s due to Django Group By bug)
        expected_star_counts = {
            5: 3,
            4: 2,
            3: 1,
            2: 0,
            1: 0
        }
        self.assertEqual(response.data['star_counts'], expected_star_counts)

