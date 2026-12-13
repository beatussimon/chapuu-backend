import asyncio
from django.test import SimpleTestCase
from config.admission import Admission


class AdmissionTests(SimpleTestCase):
    async def test_saturation_health_and_release(self):
        seen = []

        async def send(message):
            if "status" in message:
                seen.append(message["status"])

        async def app(scope, receive, send):
            await send({"status": 200})

        gate = Admission(app, 1, timeout=0.01)
        await gate.slots.acquire()
        await gate({"path": "/api/orders/"}, None, send)
        await gate({"path": "/api/health/"}, None, send)
        task = asyncio.create_task(gate({}, None, send))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(gate.waiting, 0)
        gate.slots.release()
        await gate({}, None, send)
        self.assertEqual(seen, [503, 200, 200])

    async def test_checkout_backlog_leaves_capacity_for_other_routes(self):
        statuses = []

        async def send(message):
            if 'status' in message:
                statuses.append(message['status'])

        async def app(scope, receive, send):
            await send({'status': 200})

        gate = Admission(app, 2, timeout=0.01)
        checkout = {'path': '/api/orders/', 'method': 'POST'}
        await gate.orders.acquire()
        await gate(checkout, None, send)
        await gate({'path': '/api/orders/', 'method': 'GET'}, None, send)
        await gate({'path': '/api/health/'}, None, send)
        gate.orders.release()
        await gate(checkout, None, send)
        self.assertEqual(statuses, [503, 200, 200, 200])
        self.assertEqual(gate.waiting, 0)

    async def test_two_checkouts_and_one_browsing_slot(self):
        replies = []

        async def send(message):
            if 'status' in message:
                replies.append(message['status'])

        async def app(scope, receive, send):
            await send({'status': 200})

        gate = Admission(app, 3, timeout=0.02)
        order = {'path': '/api/orders/', 'method': 'POST'}
        await gate.orders.acquire()
        await gate(order, None, send)
        await gate.orders.acquire()
        await gate(order, None, send)
        await gate({'path': '/api/products/', 'method': 'GET'}, None, send)
        gate.orders.release()
        gate.orders.release()
        self.assertEqual(replies, [200, 503, 200])
        self.assertEqual(gate.waiting, 0)
