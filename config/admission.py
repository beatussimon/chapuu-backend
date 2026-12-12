"""Bound active Django requests independently of idle WebSockets."""
import asyncio


class Admission:
    def __init__(self, app, active, waiting=300, timeout=12):
        self.app = app
        self.slots = asyncio.Semaphore(active)
        self.waiting = 0
        self.limit = waiting
        self.timeout = timeout

    async def __call__(self, scope, receive, send):
        if scope.get("path") == "/api/health/":
            return await self.app(scope, receive, send)
        if self.waiting < self.limit:
            self.waiting += 1
            try:
                acquired = await asyncio.wait_for(self.slots.acquire(), self.timeout)
            except asyncio.TimeoutError:
                acquired = False
            finally:
                self.waiting -= 1
            if acquired:
                try:
                    return await self.app(scope, receive, send)
                finally:
                    self.slots.release()
        await send({"type": "http.response.start", "status": 503,
                    "headers": [(b"retry-after", b"3"), (b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b'{"detail":"Server busy. Retry shortly."}'})
