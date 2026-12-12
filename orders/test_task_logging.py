from unittest.mock import patch

from django.test import SimpleTestCase

from .tasks import send_order_push


class TaskLoggingTests(SimpleTestCase):
    @patch("users.models.PushDevice.objects.filter")
    @patch("orders.tasks.Order.objects.select_related")
    def test_push_failure_does_not_log_provider_details(self, orders, devices):
        orders.return_value.filter.return_value.first.return_value.id = 123
        devices.side_effect = RuntimeError("private provider details")
        with self.assertLogs("orders.tasks", level="ERROR") as logs:
            send_order_push.run(123, "READY")
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("private provider details", "".join(logs.output))
