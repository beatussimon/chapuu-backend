from datetime import date

from rest_framework.test import APITestCase

from .appearance import calendar_season
from .models import SiteAppearance, User


class AppearanceTests(APITestCase):
    url = '/api/appearance/'

    def test_automatic_dates_and_public_read(self):
        self.assertEqual(self.client.get(self.url).data['season'], 'auto')
        self.assertFalse(SiteAppearance.objects.exists())
        for month, day, expected in [(11, 30, 'none'), (12, 1, 'christmas'), (12, 31, 'christmas'),
                                     (1, 1, 'new_year'), (1, 7, 'new_year'), (1, 8, 'none'), (2, 14, 'valentine')]:
            self.assertEqual(calendar_season(date(2026, month, day)), expected)

    def test_only_platform_admins_can_change_the_global_theme(self):
        self.assertIn(self.client.put(self.url, {'season': 'eid'}).status_code, (401, 403))
        for role in ('CUSTOMER', 'SELLER', 'CHAPUUSTAFF', 'ADMIN', 'SUPERUSER'):
            self.client.force_authenticate(User.objects.create_user(username=role, role=role))
            response = self.client.put(self.url, {'season': 'eid'})
            if role in ('ADMIN', 'SUPERUSER'):
                self.assertEqual(response.status_code, 200)
            else:
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.put(self.url, {'season': 'invalid'}).status_code, 400)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.url).data['active'], 'eid')
        self.assertEqual(SiteAppearance.objects.count(), 1)

    def test_manual_choice_off_and_reset(self):
        self.client.force_authenticate(User.objects.create_user(username='owner', role='ADMIN'))
        for season in SiteAppearance.Season.values:
            result = self.client.put(self.url, {'season': season})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.data['active'], result.data['automatic'] if season == 'auto' else season)
