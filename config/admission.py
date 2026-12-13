"""Bound active Django requests independently of idle WebSockets."""
import asyncio


class Admission:
    def __init__(self, app, active, waiting=300, timeout=12):
        self.app = app
        # One checkout per worker keeps receipt parsing and hot stock rows
        # from occupying all capacity. Other routes retain a separate slot.
        self.slots = asyncio.Semaphore(max(1, active - 1))
        self.orders = asyncio.Semaphore(1) if active > 1 else self.slots
        self.waiting = 0
        self.limit = waiting
        self.timeout = timeout

    async def __call__(self, scope, receive, send):
        if scope.get("path") == "/api/health/":
            return await self.app(scope, receive, send)
        is_order = scope.get("method") == "POST" and scope.get("path") == "/api/orders/"
        slots = self.orders if is_order else self.slots
        if self.waiting < self.limit:
            self.waiting += 1
            try:
                acquired = await asyncio.wait_for(slots.acquire(), self.timeout)
            except asyncio.TimeoutError:
                acquired = False
            finally:
                self.waiting -= 1
            if acquired:
                try:
                    return await self.app(scope, receive, send)
                finally:
                    slots.release()
        await send({"type": "http.response.start", "status": 503,
                    "headers": [(b"retry-after", b"3"), (b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b'{"detail":"Server busy. Retry shortly."}'})
