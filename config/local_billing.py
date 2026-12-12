"""Local worker/Beat pair for seller billing only, independent of order automation."""
from .settings import *  # noqa: F403

if not DEBUG or DATABASES['default']['ENGINE'] != 'django.db.backends.sqlite3':
    raise RuntimeError('This worker is intended only for the local SQLite environment.')

CELERY_TASK_DEFAULT_QUEUE = 'chapuu-local-billing'
CELERY_BROKER_TRANSPORT_OPTIONS = {'global_keyprefix': 'chapuu-local-billing:'}
CELERY_BEAT_SCHEDULE = {
    key: entry for key, entry in CELERY_BEAT_SCHEDULE.items()
    if key in ('sync-seller-billing', 'generate-monthly-invoices')
}
CELERY_TASK_IGNORE_RESULT = True

