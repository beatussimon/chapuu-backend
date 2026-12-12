from django.test import TestCase
from rest_framework.test import APIClient
from users.models import User
from .models import Store


class ScreenTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.owner = User.objects.create(username='seller', role='SELLER')
        self.store = Store.objects.create(owner=self.owner,name='Cafe')
        self.path = f'/api/tv/{self.store.pk}/'
        self.settings = dict(mode='menu',seconds=12,show_ads=True,sound=False,featured=[])

    def test_modes_and_permissions(self):
        self.assertEqual(self.api.get(self.path).data['settings']['mode'],'hybrid')
        self.assertEqual(self.api.put(self.path,self.settings,format='json').status_code,403)
        self.api.force_authenticate(User.objects.create(username='other',role='SELLER'))
        self.assertEqual(self.api.put(self.path,self.settings,format='json').status_code,404)
        self.api.force_authenticate(self.owner)
        for mode in ('orders','hybrid','menu'):
            self.settings['mode']=mode
            self.assertEqual(self.api.put(self.path,self.settings,format='json').status_code,200)
            self.assertEqual(self.api.get(self.path).data['settings'],self.settings)
        self.assertEqual(self.api.put(self.path,{**self.settings,'seconds':1},format='json').status_code,400)

    def test_paused_store(self):
        Store.objects.filter(pk=self.store.pk).update(billing_paused=True)
        self.assertEqual(self.api.get(self.path).status_code,404)
        self.assertEqual(self.api.get('/api/tv/orders/',{'store':self.store.pk}).data,[])
