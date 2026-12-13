from pathlib import Path
import os
from dotenv import load_dotenv
import dj_database_url
from datetime import timedelta
from celery.schedules import crontab

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=BASE_DIR / '.env', override=False)

from django.core.management.utils import get_random_secret_key
from django.core.exceptions import ImproperlyConfigured
SECRET_KEY = os.environ.get('SECRET_KEY')
DEBUG = os.environ.get('DEBUG', 'True').lower() in ('true', '1', 't')
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured('Production requires SECRET_KEY')
    SECRET_KEY = get_random_secret_key()
ALLOWED_HOSTS = os.environ.get('ALLOWED_HOSTS', 'localhost,127.0.0.1,0.0.0.0').split(',')

INSTALLED_APPS = [
    'daphne',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'whitenoise.runserver_nostatic',
    'django.contrib.staticfiles',
    'rest_framework',
    'rest_framework_simplejwt',
    'corsheaders',
    'channels',
    'users',
    'stores',
    'catalog',
    'orders',
    'reservations',
    'payments',
    'reviews',
    'rest_framework_simplejwt.token_blacklist',
    'billing',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    'default': dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=0,
        conn_health_checks=True,
    )
}

# Each ASGI worker owns a bounded pool. Celery and SQLite keep their defaults.
DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "0"))
if DB_POOL_SIZE and DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql":
    DATABASES["default"].setdefault("OPTIONS", {})["pool"] = {
        "min_size": 1, "max_size": DB_POOL_SIZE, "timeout": 6, "max_idle": 60,
    }

import sys
IS_TESTING = 'test' in sys.argv or 'pytest' in sys.modules
if DEBUG and not IS_TESTING and DATABASES['default']['ENGINE'] == 'django.db.backends.sqlite3':
    MIDDLEWARE.append('billing.schedule.LocalBillingCatchup')

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')
MEDIA_URL = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
AUTH_USER_MODEL = 'users.User'
ADMIN_URL = os.environ.get('ADMIN_URL', 'admin/')

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle'
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '2000/day',
        'user': '20000/day',
        'login': '10/minute',
    },
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=30),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
}

from corsheaders.defaults import default_headers
CORS_ALLOW_HEADERS = (*default_headers, 'idempotency-key')
CORS_ALLOW_CREDENTIALS = True
# Only use the larger spool threshold when ASGI admission bounds uploads.
# Waiting requests have not entered Django's body reader yet.
FILE_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024 if int(os.getenv("HTTP_SLOTS", "0")) in (1, 2, 3) else 128 * 1024
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get('CORS_ALLOWED_ORIGINS', 'http://localhost:5173').split(',')
    if origin.strip()
]
if not DEBUG:
    for domain in ['https://chapuu.com', 'https://www.chapuu.com']:
        if domain not in CORS_ALLOWED_ORIGINS:
            CORS_ALLOWED_ORIGINS.append(domain)

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get('CSRF_TRUSTED_ORIGINS', 'http://localhost:5173,http://127.0.0.1:5173,http://localhost:8001').split(',')
    if origin.strip()
]
if not DEBUG:
    for domain in ['https://chapuu.com', 'https://www.chapuu.com']:
        if domain not in CSRF_TRUSTED_ORIGINS:
            CSRF_TRUSTED_ORIGINS.append(domain)

# Security settings for production
USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Cookie safety (Defaults to False for HTTP, enable in prod via env)
SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'False').lower() in ('true', '1', 't')
CSRF_COOKIE_SECURE = os.environ.get('CSRF_COOKIE_SECURE', 'False').lower() in ('true', '1', 't')
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False

# Security headers (Defaults to False/0 for HTTP, enable in prod via env)
SECURE_SSL_REDIRECT = os.environ.get('SECURE_SSL_REDIRECT', 'False').lower() in ('true', '1', 't')
# Traefik and Docker probe this endpoint directly on the private network.
SECURE_REDIRECT_EXEMPT = [r'^api/health/$']
SECURE_HSTS_SECONDS = int(os.environ.get('SECURE_HSTS_SECONDS', 0))
SECURE_HSTS_INCLUDE_SUBDOMAINS = os.environ.get('SECURE_HSTS_INCLUDE_SUBDOMAINS', 'False').lower() in ('true', '1', 't')
SECURE_HSTS_PRELOAD = os.environ.get('SECURE_HSTS_PRELOAD', 'False').lower() in ('true', '1', 't')
SECURE_CONTENT_TYPE_NOSNIFF = os.environ.get('SECURE_CONTENT_TYPE_NOSNIFF', 'False').lower() in ('true', '1', 't')
SECURE_BROWSER_XSS_FILTER = os.environ.get('SECURE_BROWSER_XSS_FILTER', 'False').lower() in ('true', '1', 't')
SECURE_REFERRER_POLICY = os.environ.get('SECURE_REFERRER_POLICY', 'same-origin')
SECURE_CROSS_ORIGIN_OPENER_POLICY = 'same-origin' if not DEBUG else None

# Celery & Redis (Environment-Aware Defaults)
REDIS_HOST = "127.0.0.1" if DEBUG else "redis"

# Check if we should use Redis or In-Memory fallbacks for dev/test
if DEBUG and not IS_TESTING:
    # Optional local Redis connectivity for a separate worker and ASGI server.
    from dotenv import dotenv_values
    local_redis = dotenv_values(BASE_DIR / '.env.local')
    for key in ('REDIS_URL', 'REDIS_CACHE_URL', 'CELERY_BROKER_URL'):
        if local_redis.get(key):
            os.environ.setdefault(key, local_redis[key])

USE_REDIS = (os.environ.get("REDIS_URL") or os.environ.get("REDIS_CACHE_URL") or not DEBUG) and not IS_TESTING

if USE_REDIS:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [os.environ.get("REDIS_URL", f"redis://{REDIS_HOST}:6379/1")],
            },
        },
    }
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "OPTIONS": {
                "pool_class": "config.redis_pool.WorkerPool",
                "max_connections": 12,
                "socket_connect_timeout": 2,
                "socket_timeout": 2,
            },
            "LOCATION": os.environ.get("REDIS_CACHE_URL", f"redis://{REDIS_HOST}:6379/2"),
        }
    }
else:
    # Local dev or testing without Redis
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
        },
    }
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        }
    }

if IS_TESTING:
    # Disable throttles in tests
    REST_FRAMEWORK['DEFAULT_THROTTLE_CLASSES'] = []

CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", f"redis://{REDIS_HOST}:6379/0")

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': os.environ.get('DJANGO_LOG_LEVEL', 'INFO'),
            'propagate': False,
        },
        'orders': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'payments': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}

if not DEBUG:
    # Production clients consume JSON. The interactive API is for local development.
    REST_FRAMEWORK['DEFAULT_RENDERER_CLASSES'] = ('rest_framework.renderers.JSONRenderer',)
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_HSTS_SECONDS = max(3600, SECURE_HSTS_SECONDS)
    SECURE_SSL_REDIRECT = True
    SECURE_REDIRECT_EXEMPT = [r'^api/health/$']
    ALLOWED_HOSTS = list(dict.fromkeys([*ALLOWED_HOSTS, 'localhost']))
    CORS_ALLOWED_ORIGINS = [url for url in CORS_ALLOWED_ORIGINS if url.startswith('https://')]
    CSRF_TRUSTED_ORIGINS = [url for url in CSRF_TRUSTED_ORIGINS if url.startswith('https://')]
if DEBUG:
    CORS_ALLOW_ALL_ORIGINS = True
    X_FRAME_OPTIONS = 'SAMEORIGIN'
else:
    X_FRAME_OPTIONS = 'DENY'

CELERY_BEAT_SCHEDULE = {
    'sync-seller-billing': {
        'task': 'billing.tasks.sync_seller_billing',
        'schedule': crontab(minute=0),
    },
    'expire-unpaid-orders': {
        'task': 'orders.tasks.expire_unpaid_orders',
        'schedule': crontab(minute='*/5'),
    },
    'expire-no-show-reservations': {
        'task': 'orders.tasks.expire_no_show_reservations',
        'schedule': crontab(minute='*'),
    },
    'trigger-scheduled-orders': {
        'task': 'billing.tasks.trigger_scheduled_orders',
        'schedule': crontab(minute='*'),
    },
    'generate-monthly-invoices': {
        'task': 'billing.tasks.generate_monthly_invoices',
        'schedule': crontab(minute=0, hour=0, day_of_month=1),
    },
}
