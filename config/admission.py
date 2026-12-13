"""Bound active Django requests independently of idle WebSockets."""
import asyncio


class Admission:
    def __init__(self, app, active, waiting=300, timeout=12):
        self.app = app
        # Allow one checkout to wait on I/O while another makes progress.
        # Reserve at least one slot for browsing when multiple slots exist.
        checkouts = min(2, max(0, active - 1))
        self.slots = asyncio.Semaphore(max(1, active - checkouts))
        self.orders = asyncio.Semaphore(checkouts) if checkouts else self.slots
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
