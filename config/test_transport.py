from django.http import HttpResponse
from django.middleware.security import SecurityMiddleware
from django.test import RequestFactory, SimpleTestCase, override_settings


@override_settings(SECURE_SSL_REDIRECT=True)
class TransportTests(SimpleTestCase):
    def test_only_exact_private_health_path_skips_redirect(self):
        request = RequestFactory()
        middleware = SecurityMiddleware(lambda req: HttpResponse("ok"))
        self.assertEqual(middleware(request.get("/api/health/")).status_code, 200)
        for path in ("/api/health/other", "/api/orders/", "/"):
            with self.subTest(path=path):
                reply = middleware(request.get(path))
                self.assertEqual(reply.status_code, 301)
                self.assertEqual(reply["Location"], "https://testserver" + path)

    def test_forwarded_https_reaches_checkout(self):
        middleware = SecurityMiddleware(lambda req: HttpResponse("ok"))
        request = RequestFactory().post("/api/orders/", HTTP_X_FORWARDED_PROTO="https")
        self.assertEqual(middleware(request).status_code, 200)
