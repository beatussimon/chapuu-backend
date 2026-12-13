from io import BytesIO
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from PIL import Image
from rest_framework.exceptions import ValidationError

from billing.serializers import CommissionPaymentSerializer
from orders.checkout import fingerprint
from orders.serializers import OrderSerializer


def receipt(size):
    buf = BytesIO()
    Image.new("RGB", (80, 80)).save(buf, "PNG")
    return SimpleUploadedFile("proof.png", buf.getvalue().ljust(size, b" "), "image/png")


class ReceiptLimitTests(SimpleTestCase):
    def test_order_and_commission_boundaries(self):
        for validate in (OrderSerializer().validate_payment_receipt,
                         CommissionPaymentSerializer().validate_receipt_screenshot):
            with self.subTest(validate=validate.__name__):
                for size in (99999, 200000, 300000):
                    self.assertEqual(validate(receipt(size)).size, size)
                with self.assertRaisesMessage(ValidationError, "300 KB"):
                    validate(receipt(300001))

    def test_oversize_fails_before_claiming_checkout(self):
        request = SimpleNamespace(data={"order_payload": "{}"},
                                  FILES={"payment_receipt": receipt(300001)})
        with self.assertRaises(ValidationError) as exc:
            fingerprint(request)
        self.assertIn("300 KB", str(exc.exception.detail["payment_receipt"][0]))
        request.FILES["payment_receipt"] = receipt(300000)
        self.assertEqual(fingerprint(request), fingerprint(request))
