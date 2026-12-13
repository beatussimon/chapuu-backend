from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async

class OrderConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        
        self.store_id = self.scope['url_route']['kwargs'].get('store_id')
        self.order_id = self.scope['url_route']['kwargs'].get('order_id')
        
        if self.store_id and not self.store_id.isdecimal():
            from stores.models import Store
            from config.references import reference
            from django.http import Http404
            try:
                lookup = reference(self.store_id)
            except Http404:
                await self.close()
                return
            pk = await Store.objects.filter(**lookup).values_list('pk', flat=True).afirst()
            if not pk:
                await self.close()
                return
            self.store_id = str(pk)
        from orders.staff import STAFF_STATES
        self.staff_only = getattr(user, 'role', None) in STAFF_STATES
        if self.staff_only and (self.order_id or not user.employed_store_id or
                                str(user.employed_store_id) != str(self.store_id)):
            await self.close()
            return
        if self.order_id:
            if not user or not user.is_authenticated or user.role != 'CUSTOMER':
                await self.close(code=4001)
                return
            from orders.models import Order
            from django.http import Http404
            from config.references import reference
            try:
                match = reference(self.order_id)
            except Http404:
                await self.close()
                return
            self.order_id = await Order.objects.filter(customer_id=user.pk, **match).values_list('pk', flat=True).afirst()
            if not self.order_id:
                await self.close()
                return
            self.room_group_name = f'order_{self.order_id}'
        elif self.store_id:
            # PUBLIC TV ACCESS: Allow store channels without login
            self.room_group_name = f'store_{self.store_id}_orders'
        else:
            # PUBLIC GLOBAL ACCESS: Allow global updates without login
            self.room_group_name = 'global_orders'

        if self.store_id and self.store_id.isdecimal():
            await self.channel_layer.group_add(f'tv_{self.store_id}', self.channel_name)
        # Join room group
        await self.channel_layer.group_add(
            self.room_group_name,
            self.channel_name
        )
        await self.accept()

    async def disconnect(self, close_code):
        if self.store_id and self.store_id.isdecimal():
            await self.channel_layer.group_discard(f'tv_{self.store_id}', self.channel_name)
        # Leave room group
        if hasattr(self, 'room_group_name'):
            await self.channel_layer.group_discard(
                self.room_group_name,
                self.channel_name
            )

    async def tv_refresh(self, event):
        await self.send(text_data='{"type":"tv_refresh"}')

    # Receive message from room group
    async def order_update(self, event):
        # Shared TV and workspace subscriptions only invalidate the HTTP view.
        await self.send(text_data='{"type":"order_update","message":{}}')


class InboxConsumer(AsyncWebsocketConsumer):
    """Only send refresh signals. The HTTP views determine which records are visible."""
    async def connect(self):
        user = self.scope.get('user')
        if not user or not user.is_authenticated:
            await self.close()
            return
        self.groups_for_user = ['notice_changes', f'inbox_{user.pk}']
        if user.role == 'SELLER':
            ids = user.stores.filter(is_active=True, billing_paused=False).values_list('pk', flat=True)
            self.groups_for_user.extend(f'store_{pk}_orders' for pk in await database_sync_to_async(list)(ids))
        elif user.role in ('CHEF', 'ACCOUNTANT', 'DELIVERY') and user.employed_store_id:
            self.groups_for_user.append(f'store_{user.employed_store_id}_orders')
        for group in self.groups_for_user:
            await self.channel_layer.group_add(group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        for group in getattr(self, 'groups_for_user', []):
            await self.channel_layer.group_discard(group, self.channel_name)

    async def order_update(self, event):
        await self.send(text_data='{"type":"orders"}')

    async def notice_update(self, event):
        await self.send(text_data='{"type":"notices"}')

    async def booking_update(self, event):
        await self.send(text_data='{"type":"reservations"}')
