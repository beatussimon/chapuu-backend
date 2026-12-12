from unittest.mock import patch
from django.contrib.auth import authenticate
from rest_framework.test import APITestCase

from stores.models import Store
from users.models import User


class StaffLifecycleTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="seller", role="SELLER")
        self.other = User.objects.create_user(username="second", role="SELLER")
        self.first = Store.objects.create(name="First", owner=self.owner)
        self.branch = Store.objects.create(name="Branch", owner=self.owner)
        self.owner.employed_store = self.first
        self.owner.save()
        self.client.force_authenticate(self.owner)
        self.hire = dict(username="worker", password="test-only-1234",
                         role="CHEF", employed_store=self.branch.pk)

    def test_staff_lifecycle(self):
        created = self.client.post("/api/staff/", self.hire)
        self.assertEqual(created.status_code, 201)
        member = User.objects.get(pk=created.data["id"])
        self.assertEqual(member.employed_store, self.branch)
        self.assertTrue(member.check_password(self.hire["password"]))
        self.assertEqual(self.client.get("/api/staff/").data["count"], 1)
        url = f"/api/staff/{member.pk}/"
        self.assertEqual(self.client.post(url + "reset_password/", {"password": "test-only-5678"}).status_code, 200)
        member.refresh_from_db()
        self.assertTrue(member.check_password("test-only-5678"))
        for action, active in [("deactivate", False), ("reactivate", True)]:
            self.assertEqual(self.client.post(url + action + "/").status_code, 200)
            member.refresh_from_db()
            self.assertEqual(member.is_active, active)
            self.assertEqual(authenticate(username=member.username, password="test-only-5678") is not None, active)
            self.assertEqual(member.employed_store, self.branch)
            self.assertEqual(member.role, "CHEF")

    def test_staff_requires_valid_store_and_password(self):
        self.assertEqual(self.client.post("/api/staff/", {**self.hire, "password": ""}).status_code, 400)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post("/api/staff/", self.hire).status_code, 400)
        self.assertFalse(User.objects.filter(username="worker").exists())

    @patch("billing.live._publish_groups")
    def test_access_events_follow_branch_and_account_status(self, publish):
        admin = User.objects.create_user(username="reviewer", role="ADMIN", is_staff=True)
        member = User.objects.create_user(username="driver", role="DELIVERY", employed_store=self.first)
        next_store = Store.objects.create(name="Second store", owner=self.other)
        self.client.force_authenticate(admin)
        url = f"/api/users/{member.pk}/"
        response = self.client.patch(url, {"employed_store": next_store.pk}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        publish.assert_called_once_with({
            f"billing_owner_{member.pk}": "access_changed",
            f"billing_owner_{self.owner.pk}": "team",
            f"billing_owner_{self.other.pk}": "team",
            "billing_reviewers": "directory_changed",
        })
        for active, event in [(False, "access_revoked"), (True, "access_changed")]:
            publish.reset_mock()
            response = self.client.patch(url, {"is_active": active}, format="json")
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(publish.call_args.args[0][f"billing_owner_{member.pk}"], event)

    def test_platform_role_removal_clears_privileges_and_branch(self):
        reviewer = User.objects.create_superuser(username="reviewer", role="SUPERUSER")
        member = User.objects.create_superuser(username="former", role="SUPERUSER", employed_store=self.first)
        self.client.force_authenticate(reviewer)
        response = self.client.patch(f"/api/users/{member.pk}/", {"role": "CUSTOMER"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        member.refresh_from_db()
        self.assertFalse(member.is_staff)
        self.assertFalse(member.is_superuser)
        self.assertIsNone(member.employed_store)
