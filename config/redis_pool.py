"""Reuse Redis sockets across Django's request-scoped ASGI cache instances."""
from functools import lru_cache
import os

from redis import ConnectionPool


@lru_cache(maxsize=8)
def _pool(pid, url, options):
    return ConnectionPool.from_url(url, **dict(options))


class WorkerPool:
    @staticmethod
    def from_url(url, **options):
        return _pool(os.getpid(), url, tuple(sorted(options.items())))
