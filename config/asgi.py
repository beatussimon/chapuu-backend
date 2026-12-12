import os
import django
from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from channels.routing import ProtocolTypeRouter, URLRouter
from channels.auth import AuthMiddlewareStack
from channels.security.websocket import AllowedHostsOriginValidator
import config.routing
from config.middleware import JWTAuthMiddleware

from config.admission import Admission

http = get_asgi_application()
slots = int(os.environ.get("HTTP_SLOTS", "0"))
application = ProtocolTypeRouter({
    "http": Admission(http, slots, timeout=float(os.getenv("HTTP_WAIT_SECONDS", "12"))) if slots > 0 else http,
    "websocket": AllowedHostsOriginValidator(
        AuthMiddlewareStack(
            JWTAuthMiddleware(
                URLRouter(
                    config.routing.websocket_urlpatterns
                )
            )
        )
    ),
})
