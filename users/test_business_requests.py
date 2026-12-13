import base64
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image, ImageDraw
from rest_framework.test import APITestCase

from stores.models import Store
from orders.models import Order
from .models import BusinessRequest, User


def png(blank=False):
    output = BytesIO()
    image = Image.new('RGB', (160, 80), 'white')
    if not blank:
        ImageDraw.Draw(image).line([(5, 10), (12, 61), (120, 10)], fill='black', width=3)
    image.save(output, 'PNG')
    return output.getvalue()


def signature(blank=False):
    return 'data:image/png;base64,' + base64.b64encode(png(blank)).decode()


class BusinessAgreementTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create(username='admin', role='ADMIN')
        self.owner = User.objects.create(username='seller', role='SELLER')
        self.other = User.objects.create(username='other', role='SELLER')
        self.store = Store.objects.create(name='Example', location='Ubungo', owner=self.owner)
        self.url = f'/api/users/{self.owner.pk}/upgrade-business/'
        self.mine = '/api/business/upgrade/'
        self.client.force_authenticate(self.admin)

    def invite(self):
        terms = self.client.get(self.url).data['agreement']
        result = self.client.post(self.url, {
            'action': 'invite', 'agreement': terms.replace('\n', '\r\n'), 'addendum': 'Agreed terms',
            'labels': ['Licence', 'Registration'],
            'documents': [SimpleUploadedFile('one.png', png()), SimpleUploadedFile('two.png', png())],
        }, format='multipart')
        self.assertEqual(result.status_code, 200, result.data)
        return result.data['request']

    def test_no_direct_grant_and_required_inputs(self):
        self.assertEqual(self.client.post(self.url).status_code, 400)
        terms = self.client.get(self.url).data['agreement']
        fields = {'agreement': terms, 'action': 'invite', 'addendum': 'Terms'}
        for extra in ({}, {'labels': ['One']}, {'addendum': ''}, {'agreement': 'different'},
                      {'labels': ['One'], 'documents': [SimpleUploadedFile('bad.png', b'invalid')]}):
            self.assertEqual(self.client.post(self.url, {**fields, **extra}, format='multipart').status_code, 400)
        self.assertFalse(BusinessRequest.objects.exists())
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_business)

    def test_only_owner_can_sign_and_only_admin_can_decide(self):
        req = self.invite()
        doc = '/api/business/documents/%s/' % req['documents'][0]['id']
        self.assertEqual(len(req['documents']), 2)
        decision = {'action': 'approve', 'request_id': req['id'], 'confirmed': True}
        signed = {'agree': True, 'request_id': req['id'], 'signature': signature()}
        self.assertEqual(self.client.post(self.url, decision, format='json').status_code, 400)
        self.assertEqual(self.client.post(self.mine, signed, format='json').status_code, 403)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post(self.mine, signed, format='json').status_code, 400)
        self.assertEqual(self.client.get(doc).status_code, 404)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(doc).content, png())
        self.assertIn('no-store', self.client.get(doc)['Cache-Control'])
        for invalid in ({'agree': False}, {'signature': ''}, {'signature': signature(True)}):
            self.assertEqual(self.client.post(self.mine, {**signed, **invalid}, format='json').status_code, 400)
        result = self.client.post(self.mine, signed, format='json')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['request']['status'], 'REVIEW')
        self.assertFalse(result.data['business'])
        self.assertEqual(self.client.post(self.mine, signed, format='json').status_code, 400)
        self.assertEqual(self.client.post(self.url, decision, format='json').status_code, 403)
        self.client.force_authenticate(self.admin)
        result = self.client.post(self.url, decision, format='json')
        self.assertTrue(result.data['business'])
        self.assertEqual(result.data['request']['signature'], signed['signature'])
        self.assertEqual(self.client.post(self.url, decision, format='json').status_code, 400)
        member = User.objects.create(username='chef', role='CHEF', employed_store=self.store, branch_admin_for=self.store)
        reverse = {**decision, 'action': 'reverse'}
        self.assertEqual(self.client.post(self.url, {**reverse, 'confirmed': False}, format='json').status_code, 400)
        result = self.client.post(self.url, reverse, format='json')
        self.assertFalse(result.data['business'])
        member.refresh_from_db()
        self.assertIsNone(member.branch_admin_for)
        self.assertEqual(member.employed_store, self.store)
        record = BusinessRequest.objects.get()
        self.assertEqual(record.status, 'REVERSED')
        self.assertTrue(record.agreed_at and record.reversed_at)
        self.assertEqual(self.client.post(self.url, decision, format='json').status_code, 400)

    def test_cancellation_invalidates_signature_link(self):
        req = self.invite()
        decision = {'action': 'cancel', 'request_id': req['id'], 'confirmed': True}
        self.assertEqual(self.client.post(self.url, decision, format='json').status_code, 200)
        self.invite()
        self.client.force_authenticate(self.owner)
        result = self.client.post(self.mine, {'agree': True, 'signature': signature(), 'request_id': req['id']}, format='json')
        self.assertEqual(result.status_code, 400)

    def test_multiple_stores_are_preserved(self):
        self.owner.is_business = True
        self.owner.save()
        self.client.force_authenticate(self.owner)
        response = self.client.post('/api/business/', {'name': 'Masaki', 'location': 'Sea Street'}, format='json')
        branch = Store.objects.get(pk=response.data['id'])
        self.assertEqual(branch.name, 'Example - Masaki branch')
        self.assertEqual(branch.main_store, self.store)
        inactive = Store.objects.create(owner=self.owner, name='Closed', location='West', is_active=False)
        self.client.force_authenticate(self.admin)
        reverse = {'action': 'reverse', 'confirmed': True}
        self.assertEqual(self.client.post(self.url, reverse, format='json').status_code, 400)
        reverse.update(main_id=self.store.pk, branch_ids=[branch.pk, inactive.pk])
        order = Order.objects.create(store=branch, state='PREPARING')
        self.assertEqual(self.client.post(self.url, reverse, format='json').status_code, 400)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_business)
        order.state = 'COMPLETED'
        order.save()
        self.assertEqual(self.client.post(self.url, reverse, format='json').status_code, 200)
        branch.refresh_from_db()
        self.assertFalse(branch.is_active)
        self.assertTrue(branch.business_paused)
        self.store.refresh_from_db()
        self.assertTrue(self.store.is_active)
        self.assertEqual(self.client.patch(f'/api/stores/{branch.pk}/', {'is_active': True}).status_code, 400)
        record = self.invite()
        self.client.force_authenticate(self.owner)
        self.client.post(self.mine, {'agree': True, 'request_id': record['id'], 'signature': signature()}, format='json')
        self.client.force_authenticate(self.admin)
        result = self.client.post(self.url, {'action': 'approve', 'confirmed': True, 'request_id': record['id']}, format='json')
        self.assertTrue(result.data['business'])
        branch.refresh_from_db()
        inactive.refresh_from_db()
        self.assertTrue(branch.is_active)
        self.assertFalse(branch.business_paused)
        self.assertFalse(inactive.is_active)
        self.assertTrue(Order.objects.filter(pk=order.pk, store=branch).exists())
