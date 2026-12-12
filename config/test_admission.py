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
