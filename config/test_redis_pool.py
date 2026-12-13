from unittest.mock import patch

from django.test import SimpleTestCase

from config.redis_pool import WorkerPool, _pool


class WorkerPoolTests(SimpleTestCase):
    def test_pools_reused_only_for_same_process_and_settings(self):
        _pool.cache_clear()
        self.addCleanup(_pool.cache_clear)
        url = "redis://cache:6379/0"
        with patch("config.redis_pool.os.getpid", return_value=100):
            first = WorkerPool.from_url(url, max_connections=12)
            self.assertIs(first, WorkerPool.from_url(url, max_connections=12))
            self.assertIsNot(first, WorkerPool.from_url(url, max_connections=3))
        with patch("config.redis_pool.os.getpid", return_value=200):
            self.assertIsNot(first, WorkerPool.from_url(url, max_connections=12))
