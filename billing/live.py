"""Publish invalidations only after billing changes commit. Never send receipt data."""
from asgiref.sync import async_to_sync
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.layers import get_channel_layer
from django.db import transaction


class BillingConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        user = self.scope.get('user')
        self.subscriptions = ['catalog_visibility']
        if user and user.is_authenticated:
            self.subscriptions.append(f'billing_owner_{user.pk}')
            self.subscriptions.append('billing_numbers')
            if user.is_superuser or user.role in ('ADMIN', 'SUPERUSER'):
                self.subscriptions.append('billing_reviewers')
        for group in self.subscriptions:
            await self.channel_layer.group_add(group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        for group in self.subscriptions:
            await self.channel_layer.group_discard(group, self.channel_name)

    async def billing_changed(self, event):
        # A changing reviewer already receives a private workspace refresh.
        # Do not refresh the previous workspace's directory during demotion.
        if event.get('skip_group') in self.subscriptions:
            return
        await self.send_json({'type': event['kind']})


def invalidate(owners=(), *, visibility=False, reviewers=True):
    groups = {f'billing_owner_{pk}': 'billing' for pk in owners}
    if reviewers:
        groups['billing_reviewers'] = 'billing'
    if visibility:
        groups['catalog_visibility'] = 'availability'

    _publish_groups(groups)


def team_changed(owner_id):
    _publish_groups({f"billing_owner_{owner_id}": "team"})


def _publish_groups(groups):
    async def publish():
        layer = get_channel_layer()
        if layer:
            changing = next((group for group, kind in groups.items()
                             if kind in ('access_changed', 'access_revoked')), None)
            for group, kind in groups.items():
                event = {'type': 'billing.changed', 'kind': kind}
                if kind == 'directory_changed' and changing:
                    event['skip_group'] = changing
                await layer.group_send(group, event)

    transaction.on_commit(async_to_sync(publish), robust=True)



def payment_numbers_changed():
    def publish():
        layer = get_channel_layer()
        if layer:
            async_to_sync(layer.group_send)('billing_numbers', {
                'type': 'billing.changed', 'kind': 'payment_numbers',
            })
    transaction.on_commit(publish, robust=True)
