# backend/settings.py

from pathlib import Path
from decouple import config, Csv

BASE_DIR = Path(__file__).resolve().parent.parent


# ======================================================
# SECURITY
# ======================================================
SECRET_KEY = config('SECRET_KEY')

DEBUG = config('DEBUG', default=False, cast=bool)

# In development: ALLOWED_HOSTS=localhost,127.0.0.1,[::1]
# In production:  ALLOWED_HOSTS=yourdomain.com,api.yourdomain.com
ALLOWED_HOSTS = config(
    'ALLOWED_HOSTS',
    default='localhost,127.0.0.1,[::1]',
    cast=Csv(),
)


# ======================================================
# MULTI-TENANCY — APP SPLIT
# ======================================================

SHARED_APPS = [
    'django_extensions',
    'django_tenants',
    'tenants',
    'django.contrib.contenttypes',
    'django.contrib.staticfiles',
    'corsheaders',
    'strawberry_django',

    'authentication',
]

TENANT_APPS = [
    'django.contrib.contenttypes',
    'django.contrib.auth',
    'django.contrib.admin',
    'django.contrib.sessions',
    'django.contrib.messages',
    'employees',
    'expenses',
    'inventory',
    'POS',
    'hr',
    'reports',
    'sync',
]

INSTALLED_APPS = list(SHARED_APPS) + [
    app for app in TENANT_APPS if app not in SHARED_APPS
]


# ======================================================
# TENANT CONFIG
# ======================================================
TENANT_MODEL        = "tenants.Business"
TENANT_DOMAIN_MODEL = "tenants.Domain"
SHOW_PUBLIC_IF_NO_TENANT_FOUND = True
# X-Tenant header switching is a development convenience only.
# Hard-gated to DEBUG so a stray ENABLE_X_TENANT_HEADER=True in a
# production .env can never expose arbitrary schema switching.
ENABLE_X_TENANT_HEADER = (
    config('ENABLE_X_TENANT_HEADER', default=DEBUG, cast=bool) and DEBUG
)

# CHANGE (#1): suffix used when a new tenant's Domain row is created
# during registration/Google sign-up.
# Dev  (.env): TENANT_DOMAIN_SUFFIX=localhost
# Prod (.env): TENANT_DOMAIN_SUFFIX=api.yourdomain.com
TENANT_DOMAIN_SUFFIX = config('TENANT_DOMAIN_SUFFIX', default='localhost')


# ======================================================
# MIDDLEWARE
# ======================================================
MIDDLEWARE = [
    'django_tenants.middleware.main.TenantMainMiddleware',
    'backend.tenant_middleware.XTenantMiddleware',  
    'backend.logging_context.RequestLoggingMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]


# ======================================================
# URL ROUTING
# ======================================================
ROOT_URLCONF          = 'backend.urls'
PUBLIC_SCHEMA_URLCONF = 'backend.public_urls'


# ======================================================
# TEMPLATES
# ======================================================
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

WSGI_APPLICATION = 'backend.wsgi.application'


# ======================================================
# DATABASE
# ======================================================
DATABASES = {
    'default': {
        'ENGINE': 'django_tenants.postgresql_backend',
        'NAME':     config('DB_NAME'),
        'USER':     config('DB_USER'),
        'PASSWORD': config('DB_PASSWORD'),
        'HOST':     config('DB_HOST', default='localhost'),
        'PORT':     config('DB_PORT', default='5432'),
        'CONN_MAX_AGE': config('DB_CONN_MAX_AGE', default=60, cast=int),
        'CONN_HEALTH_CHECKS': True,
    }
}

DATABASE_ROUTERS = ['django_tenants.routers.TenantSyncRouter']


# ======================================================
# CACHE — shared cache for rate limits, permission codes.
# Redis when REDIS_URL is set (required for correct limits
# across multiple Gunicorn workers); locmem otherwise.
# ======================================================
REDIS_URL = config('REDIS_URL', default='')
if REDIS_URL:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': REDIS_URL,
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        }
    }

# Trust X-Forwarded-For for client-IP detection (rate limiting).
# Only enable when behind a known reverse proxy that sets/overwrites it.
TRUST_X_FORWARDED_FOR = config('TRUST_X_FORWARDED_FOR', default=not DEBUG, cast=bool)

# ======================================================
# CELERY — background task queue (email, etc.)
# Uses Redis as broker and result backend. Falls back to
# eager mode when REDIS_URL is not set so development/tests
# don't need a running Redis.
# ======================================================
CELERY_BROKER_URL = REDIS_URL or 'memory://'
CELERY_RESULT_BACKEND = REDIS_URL or 'cache+memory://'
CELERY_TASK_ALWAYS_EAGER = not bool(REDIS_URL)
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_TASK_TIME_LIMIT = 60
CELERY_TASK_SOFT_TIME_LIMIT = 45
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_ACKS_LATE = True


# ======================================================
# AUTH
# ======================================================
AUTH_USER_MODEL = "employees.Employee"

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]


# ======================================================
# INTERNATIONALISATION
# ======================================================
LANGUAGE_CODE = 'en-us'
TIME_ZONE     = 'UTC'
USE_I18N      = True
USE_TZ        = True


# ======================================================
# STATIC FILES
# ======================================================
STATIC_URL  = config('STATIC_URL', default='static/')
STATIC_ROOT = Path(config('STATIC_ROOT', default=str(BASE_DIR / 'staticfiles')))

# ======================================================
# MEDIA FILES (user uploads)
# ======================================================
MEDIA_URL  = config('MEDIA_URL', default='/media/')
MEDIA_ROOT = Path(config('MEDIA_ROOT', default=str(BASE_DIR / 'media')))
MAX_BUSINESS_LOGO_BYTES = config(
    'MAX_BUSINESS_LOGO_BYTES',
    default=2 * 1024 * 1024,
    cast=int,
)


DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# ======================================================
# CORS / API SURFACE
# ======================================================
CORS_ALLOWED_ORIGINS = config('CORS_ALLOWED_ORIGINS', default='', cast=Csv())
CORS_ALLOW_ALL_ORIGINS = DEBUG and not CORS_ALLOWED_ORIGINS
GRAPHQL_IDE_ENABLED = config('GRAPHQL_IDE_ENABLED', default=DEBUG, cast=bool)

# ======================================================
# SECURITY HEADERS / COOKIE FLAGS
# Active automatically when DEBUG=False. If TLS terminates
# at a proxy, ensure it forwards X-Forwarded-Proto and set
# SECURE_PROXY_SSL_HEADER accordingly.
# ======================================================
USE_X_FORWARDED_PROTO = config('USE_X_FORWARDED_PROTO', default=not DEBUG, cast=bool)
if USE_X_FORWARDED_PROTO:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

SECURE_SSL_REDIRECT            = not DEBUG
SECURE_HSTS_SECONDS            = 31536000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD            = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF    = True
SECURE_BROWSER_XSS_FILTER      = True
X_FRAME_OPTIONS                = 'DENY'
SESSION_COOKIE_SECURE          = not DEBUG
CSRF_COOKIE_SECURE             = not DEBUG
SESSION_COOKIE_HTTPONLY        = True
CSRF_COOKIE_SAMESITE           = 'Lax'
SESSION_COOKIE_SAMESITE        = 'Lax'

# Max GraphQL selection depth (see backend/extensions.py)
GRAPHQL_MAX_DEPTH = config('GRAPHQL_MAX_DEPTH', default=12, cast=int)


# ======================================================
# JWT
# ======================================================
JWT_ALGORITHM              = "HS256"
JWT_ACCESS_EXPIRES_SECONDS  = 3600          # 1 hour
JWT_REFRESH_EXPIRES_SECONDS = 30 * 24 * 3600  # 30 days
AUTH_PIN_MAX_ATTEMPTS = config('AUTH_PIN_MAX_ATTEMPTS', default=5, cast=int)


# ======================================================
# GOOGLE OAUTH
# ======================================================
GOOGLE_CLIENT_ID         = config('GOOGLE_CLIENT_ID')
GOOGLE_ANDROID_CLIENT_ID = config('GOOGLE_ANDROID_CLIENT_ID', default='')


# ======================================================
# EMAIL — SMTP
# ======================================================
EMAIL_BACKEND   = config(
    'EMAIL_BACKEND',
    default='django.core.mail.backends.smtp.EmailBackend'
)
EMAIL_HOST          = config('EMAIL_HOST',     default='smtp.gmail.com')
EMAIL_PORT          = config('EMAIL_PORT',     default=587,  cast=int)
EMAIL_USE_TLS       = config('EMAIL_USE_TLS',  default=True, cast=bool)
EMAIL_HOST_USER     = config('EMAIL_HOST_USER',     default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
EMAIL_TIMEOUT       = config('EMAIL_TIMEOUT',       default=10, cast=int)
DEFAULT_FROM_EMAIL  = config('DEFAULT_FROM_EMAIL',  default='BizzMan <noreply@example.com>')


# ======================================================
# LOGGING
# Production: structured JSON to stdout -> journald.
# Development: human-readable console format.
# ======================================================
from backend.logging_context import ContextFilter, JsonFormatter  # noqa: E402

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {
        'request_context': {
            '()': 'backend.logging_context.ContextFilter',
        },
    },
    'formatters': {
        'json': {
            '()': 'backend.logging_context.JsonFormatter',
        },
        'console': {
            'format': '%(asctime)s %(levelname)s %(name)s %(message)s',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'json' if not DEBUG else 'console',
            'filters': ['request_context'],
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
    'loggers': {
        'backend': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.request': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
        'django.security': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.db.backends': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
    },
}


# ======================================================
# SENTRY — error & performance monitoring
# Disabled when SENTRY_DSN is empty/unset.
# ======================================================
SENTRY_DSN = config('SENTRY_DSN', default='')
if SENTRY_DSN:
    import logging

    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=config('SENTRY_ENVIRONMENT', default='production'),
        release=config('SENTRY_RELEASE', default=''),
        integrations=[
            DjangoIntegration(),
            # Forward ERROR+ log records as Sentry events
            LoggingIntegration(level=logging.INFO, event_level=logging.ERROR),
        ],
        traces_sample_rate=config('SENTRY_TRACES_SAMPLE_RATE', default=0.1, cast=float),
        send_default_pii=False,
    )
