from django.urls import re_path
from orders import consumers
from billing.live import BillingConsumer

websocket_urlpatterns = [
    re_path(r'^/?ws/billing/$', BillingConsumer.as_asgi()),
    re_path(r'^/?ws/inbox/$', consumers.InboxConsumer.as_asgi()),
    re_path(r'^/?ws/order/(?P<order_id>[a-fA-F0-9-]{1,36})/$', consumers.OrderConsumer.as_asgi()),
    re_path(r'^/?ws/orders/(?P<store_id>[^/]+)/$', consumers.OrderConsumer.as_asgi()),
    re_path(r'^/?ws/orders/$', consumers.OrderConsumer.as_asgi()),
]