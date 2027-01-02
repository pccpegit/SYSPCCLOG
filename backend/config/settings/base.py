"""
Base settings for SYSPCCLOG project.
All environments inherit from this.
"""

from pathlib import Path
from datetime import timedelta
from decouple import config
from celery.schedules import crontab

from .guards import check_cv_provider_value

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent.parent


# ============================================================
# SECURITY
# ============================================================

# FIX-14: No insecure default — will raise ImproperlyConfigured if SECRET_KEY is missing from .env
SECRET_KEY = config('SECRET_KEY')
DEBUG = config('DEBUG', default=False, cast=bool)
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost,127.0.0.1', cast=lambda v: [s.strip() for s in v.split(',')])


# ============================================================
# APPLICATIONS
# ============================================================

DJANGO_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
]

THIRD_PARTY_APPS = [
    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    'django_filters',
    'drf_spectacular',
    'django_celery_beat',
]

LOCAL_APPS = [
    'apps.core',
    'apps.rq',
    'apps.warehouse',
    'apps.administracion',
    'apps.support',
    'apps.hr',
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS


# ============================================================
# MIDDLEWARE
# ============================================================

MIDDLEWARE = [
    # SYSPCC-024: FIRST on purpose — answers /healthz/ before host validation
    # (ALLOWED_HOSTS) and the HTTPS redirect, which platform health checks
    # would otherwise trip over (400 / 301).
    'apps.core.middleware.HealthCheckMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'apps.hr.middleware.HRNoStoreMiddleware',  # SYSPCC-022: no-store on /api/v1/hr/*
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]


# ============================================================
# URL / WSGI
# ============================================================

ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'


# ============================================================
# TEMPLATES
# ============================================================

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]


# ============================================================
# DATABASE
# ============================================================

DATABASES = {
    'default': {
        'ENGINE': config('DB_ENGINE', default='django.db.backends.sqlite3'),
        'NAME': config('DB_NAME', default=str(BASE_DIR / 'db.sqlite3')),
    }
}


# ============================================================
# REDIS & CACHING
# ============================================================

REDIS_URL = config('REDIS_URL', default='redis://localhost:6379/0')

# Cache alias that holds the DRF throttle counters (apps/core/throttling.py).
# production.py points it at a process-local cache when Redis errors are
# swallowed, so rate limits keep working during a Redis outage.
THROTTLE_CACHE_ALIAS = 'default'

CACHES = {
    'default': {
        'BACKEND': 'django_redis.cache.RedisCache',
        'LOCATION': REDIS_URL,
        'OPTIONS': {
            'CLIENT_CLASS': 'django_redis.client.DefaultClient',
            'SOCKET_CONNECT_TIMEOUT': 5,
            'SOCKET_TIMEOUT': 5,
            'RETRY_ON_TIMEOUT': True,
            'MAX_CONNECTIONS': 50,
            'CONNECTION_POOL_KWARGS': {'max_connections': 50},
        },
        'KEY_PREFIX': 'syspcclog',
        'TIMEOUT': 300,  # 5 minutes default
    }
}


# ============================================================
# SESSION (Redis-backed)
# ============================================================

SESSION_ENGINE = 'django.contrib.sessions.backends.cache'
SESSION_CACHE_ALIAS = 'default'


# ============================================================
# CELERY
# ============================================================

CELERY_BROKER_URL = config('CELERY_BROKER_URL', default='redis://localhost:6379/1')
CELERY_RESULT_BACKEND = config('CELERY_RESULT_BACKEND', default='redis://localhost:6379/2')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'America/Lima'
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 300  # 5 minutes max per task
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True

CELERY_BEAT_SCHEDULE = {
    'check-sla-deadlines': {
        'task': 'rq.check_sla_deadlines',
        'schedule': crontab(hour=8, minute=0),  # Every day at 8 AM Lima time
    },
    'send-pending-approval-reminders': {
        'task': 'rq.send_pending_approval_reminders',
        'schedule': crontab(hour='9,14', minute=0),  # 9 AM and 2 PM
    },
    'invalidate-dashboard-caches': {
        'task': 'rq.invalidate_dashboard_caches',
        'schedule': crontab(minute='*/15'),  # Every 15 minutes
    },
    'warehouse-low-stock-check': {
        'task': 'warehouse.check_low_stock',
        'schedule': crontab(hour=7, minute=30),  # Every day at 7:30 AM Lima time
    },
    # SYSPCC-025: expire inventory-import previews and drop the uploaded workbooks (personal data)
    'warehouse-purge-stale-imports': {
        'task': 'warehouse.purge_stale_imports',
        'schedule': crontab(hour=3, minute=0),  # Every day at 3 AM Lima time
    },
    # SYSPCC-023: re-enqueue CV items stuck in QUEUED/PROCESSING (worker crash, lost broker)
    'hr-cv-requeue-stale': {
        'task': 'hr.cv_requeue_stale',
        'schedule': crontab(minute='*/5'),
    },
}

# SYSPCC-023: CV analysis runs in its own queue so it never starves SLA/reminder tasks.
CELERY_TASK_ROUTES = {
    'hr.process_cv_item': {'queue': 'hr_cv'},
    'hr.cv_requeue_stale': {'queue': 'hr_cv'},
}

# ============================================================
# EMAIL
# ============================================================
EMAIL_BACKEND = config('EMAIL_BACKEND', default='django.core.mail.backends.console.EmailBackend')
EMAIL_HOST = config('EMAIL_HOST', default='smtp.office365.com')
EMAIL_PORT = config('EMAIL_PORT', default=587, cast=int)
EMAIL_USE_TLS = config('EMAIL_USE_TLS', default=True, cast=bool)
EMAIL_HOST_USER = config('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
DEFAULT_FROM_EMAIL = config('DEFAULT_FROM_EMAIL', default='sistemas@pcc.com.pe')

# Recipients for warehouse low-stock alerts
WAREHOUSE_ALERT_RECIPIENTS = config(
    'WAREHOUSE_ALERT_RECIPIENTS',
    default='sistemas@pcc.com.pe',
    cast=lambda v: [s.strip() for s in v.split(',') if s.strip()],
)


# ============================================================
# AUTH
# ============================================================

AUTH_USER_MODEL = 'core.User'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    # FIX-22: Raise minimum password length from 8 to 12 characters
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 12},
    },
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]


# ============================================================
# DJANGO REST FRAMEWORK
# ============================================================

REST_FRAMEWORK = {
    # FIX-02: Use cookie-based JWT authentication instead of Authorization header
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'apps.core.authentication.CookieJWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_FILTER_BACKENDS': [
        'django_filters.rest_framework.DjangoFilterBackend',
        'rest_framework.filters.SearchFilter',
        'rest_framework.filters.OrderingFilter',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'EXCEPTION_HANDLER': 'apps.core.exceptions.custom_exception_handler',
    # FIX-09: Rate limiting to protect all endpoints and login specifically
    'DEFAULT_THROTTLE_CLASSES': [
        # SYSPCC-024: same behaviour as DRF's Anon/UserRateThrottle, but the
        # counters live in settings.THROTTLE_CACHE_ALIAS (see apps/core/throttling.py).
        'apps.core.throttling.AnonThrottle',
        'apps.core.throttling.UserThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '30/min',
        'user': '200/min',
        'login': '5/min',
        # SYSPCC-024: per-username login limit (credential guessing from many IPs)
        'login_user': '10/min',
        # SYSPCC-034: token refresh per IP (an office behind one NAT refreshes together)
        'token_refresh': '300/min',
        # SYSPCC-022 (RR. HH.)
        'hr_assistant': '20/min',
        'hr_download': '60/min',
        # SYSPCC-023 (CV analysis)
        'hr_cv_upload': '60/min',
        'hr_cv_progress': '90/min',
        'hr_cv_posting': '20/min',
        # SYSPCC-025 (warehouse)
        'warehouse_lookup': '120/min',
        'warehouse_import': '10/hour',
        # SYSPCC-029 (entregas parciales y reversas de RQ)
        'warehouse_delivery': '60/min',
        # SYSPCC-041 (salidas libres del almacén: batch-exit, exit, epp-delivery)
        'warehouse_exit': '30/min',
        # SYSPCC-046 (ubicación libre en almacenes de obra)
        'warehouse_location': '120/min',
        # SYSPCC-047 (traslados: crear, recibir, anular, conciliar)
        'warehouse_transfer': '30/min',
        # SYSPCC-052 (préstamos: prestar, devolver, anular)
        'warehouse_loan': '60/min',
        # SYSPCC-030 (Master de RQ: descarga en Excel)
        'rq_master_export': '10/min',
    },
}


# ============================================================
# SIMPLE JWT
# ============================================================

SIMPLE_JWT = {
    # FIX-04: Reduced token lifetimes for security
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=15),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=1),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'UPDATE_LAST_LOGIN': True,
    'ALGORITHM': 'HS256',
    'SIGNING_KEY': SECRET_KEY,
    'AUTH_HEADER_TYPES': ('Bearer',),
    'AUTH_HEADER_NAME': 'HTTP_AUTHORIZATION',
    'USER_ID_FIELD': 'id',
    'USER_ID_CLAIM': 'user_id',
    'TOKEN_OBTAIN_SERIALIZER': 'apps.core.serializers.auth.CustomTokenObtainPairSerializer',
}


# ============================================================
# CORS
# ============================================================

CORS_ALLOWED_ORIGINS = config(
    'CORS_ALLOWED_ORIGINS',
    default='http://localhost:5173,http://localhost:3000',
    cast=lambda v: [s.strip() for s in v.split(',')],
)
CORS_ALLOW_CREDENTIALS = True


# ============================================================
# DRF SPECTACULAR (OpenAPI)
# ============================================================

SPECTACULAR_SETTINGS = {
    'TITLE': 'SYSPCCLOG - Sistema RQ API',
    'DESCRIPTION': 'Supply Request Management System para PCC S.A.C.',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'COMPONENT_SPLIT_REQUEST': True,
    'TAGS': [
        {'name': 'auth', 'description': 'Autenticación y tokens JWT'},
        {'name': 'users', 'description': 'Gestión de usuarios'},
        {'name': 'projects', 'description': 'Proyectos de obra'},
        {'name': 'departments', 'description': 'Departamentos administrativos'},
        {'name': 'requests', 'description': 'Requerimientos (RQ)'},
        {'name': 'approvals', 'description': 'Cadena de aprobaciones'},
        {'name': 'suppliers', 'description': 'Proveedores'},
        {'name': 'quotations', 'description': 'Cotizaciones'},
        {'name': 'purchase-orders', 'description': 'Órdenes de Compra'},
        {'name': 'claims', 'description': 'Reclamos'},
        {'name': 'warehouse', 'description': 'Almacén e inventario'},
        {'name': 'notifications', 'description': 'Notificaciones'},
    ],
}


# ============================================================
# ONEDRIVE INTEGRATION (SYSPCC-016)
# ============================================================
# Implementation: apps/warehouse/services/onedrive.py, apps/warehouse/views.py.

# Azure AD / Microsoft Graph OAuth2 client_id for the OneDrive integration
# (device code flow). No default — the integration is OPTIONAL: when this is
# unset, ONEDRIVE_CLIENT_ID is '' and apps/warehouse/views.py::OneDriveViewSet
# rejects connect/poll with a clear "OneDrive no configurado" error instead
# of crashing. SYSPCC-017: a real GUID must never be a version-controlled
# default — set ONEDRIVE_CLIENT_ID in the environment (see .env.example).
ONEDRIVE_CLIENT_ID = config('ONEDRIVE_CLIENT_ID', default='')

# Selects the Microsoft identity platform authority used for the device-code
# flow (https://login.microsoftonline.com/<ONEDRIVE_TENANT>/...):
#   - 'consumers'     -> personal Microsoft accounts only (current default,
#                        matches the public client ID above).
#   - 'organizations' -> any Azure AD / Microsoft 365 work-or-school account.
#   - '<tenant-guid-or-domain>' -> a specific company tenant, once PCC
#                        registers its own Azure AD app for OneDrive for
#                        Business / SharePoint.
# NOT validated against PCC's real tenant here — no Microsoft 365 admin
# credentials are available in this environment. Left configurable so the
# company can point it at their tenant without a code change.
ONEDRIVE_TENANT = config('ONEDRIVE_TENANT', default='consumers')

# Scope sent to Microsoft Graph's `createLink` when generating a share link
# for an uploaded document (apps/warehouse/services/onedrive.py::_create_share_link):
#   - 'organization' (default): link only opens for someone signed into the
#     same Microsoft tenant. Requires a OneDrive for Business / SharePoint
#     drive, i.e. ONEDRIVE_TENANT pointed at a real org/tenant — it is NOT
#     supported for personal ('consumers') accounts and will fail there
#     (the code degrades to the item's own webUrl in that case, it does not
#     fall back to a public link).
#   - 'anonymous': link is public to anyone with the URL, no auth required.
#     Matches how a personal ('consumers') account is normally used. This
#     must be a deliberate, explicit config choice — never a silent default
#     — because every warehouse document (RQ numbers, suppliers, pricing)
#     becomes link-accessible to anyone who obtains the URL.
#
# Decision matrix: personal account (ONEDRIVE_TENANT='consumers') -> normally
# 'anonymous'. Corporate account (ONEDRIVE_TENANT='organizations' or a real
# tenant id) -> 'organization'.
ONEDRIVE_SHARE_SCOPE = config('ONEDRIVE_SHARE_SCOPE', default='organization')

# ============================================================
# ENCRYPTION AT REST — OneDrive tokens (SYSPCC-016)
# ============================================================
# Fernet key (cryptography.fernet) used by apps.core.fields.EncryptedTextField
# to encrypt OneDriveToken.access_token / refresh_token at rest. Generate a
# dedicated key with:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
#
# If unset, apps.core.fields derives a deterministic key from SECRET_KEY so
# the app works without extra config in dev. PRODUCTION MUST set this
# explicitly to a dedicated key — SECRET_KEY also signs JWTs/sessions, so
# reusing it means rotating SECRET_KEY silently breaks decryption of every
# stored token, and a SECRET_KEY leak would also compromise these tokens.
ONEDRIVE_TOKEN_ENCRYPTION_KEY = config('ONEDRIVE_TOKEN_ENCRYPTION_KEY', default='')


# ============================================================
# SUNAT RUC API (apisperu.com)
# ============================================================

RUC_API_URL = 'https://dniruc.apisperu.com/api/v1/ruc/'
RUC_API_TOKEN = config('RUC_API_TOKEN', default='')


# ============================================================
# INTERNATIONALIZATION
# ============================================================

LANGUAGE_CODE = 'es-pe'
TIME_ZONE = 'America/Lima'
USE_I18N = True
USE_TZ = True


# ============================================================
# STATIC & MEDIA FILES
# ============================================================

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'


# ============================================================
# RR. HH. — contract generator (SYSPCC-022)
# ============================================================

# Private storage OUTSIDE MEDIA_ROOT: templates and generated contracts hold
# PII (DNI, salary, address). Never served by URL — only through permissioned
# views (FileResponse). On ephemeral-disk platforms (App Platform) files are
# lost on each deploy; production should swap HR_FILE_STORAGE for a private
# bucket with short-lived signed URLs.
HR_PRIVATE_ROOT = config('HR_PRIVATE_ROOT', default=str(BASE_DIR / 'private_media'))
HR_FILE_STORAGE = config('HR_FILE_STORAGE', default='apps.hr.storage.PrivateDocumentStorage')
HR_TEMPLATE_MAX_BYTES = config('HR_TEMPLATE_MAX_BYTES', default=5 * 1024 * 1024, cast=int)

# PDF conversion via LibreOffice headless. Default: enabled only if the
# `soffice` binary exists. Cast '' -> auto.
HR_PDF_ENABLED = config(
    'HR_PDF_ENABLED', default='',
    cast=lambda v: None if str(v).strip() == '' else str(v).strip().lower() in ('1', 'true', 'yes'),
)
HR_PDF_TIMEOUT = config('HR_PDF_TIMEOUT', default=60, cast=int)

# Legal entity data printed in contracts. Env-driven (no secrets): empty by
# default; the demo template shows blanks until RR. HH. fills them in.
HR_COMPANY_NAME = config('HR_COMPANY_NAME', default='')
HR_COMPANY_RUC = config('HR_COMPANY_RUC', default='')
HR_COMPANY_ADDRESS = config('HR_COMPANY_ADDRESS', default='')
HR_COMPANY_LEGAL_REP_NAME = config('HR_COMPANY_LEGAL_REP_NAME', default='')
HR_COMPANY_LEGAL_REP_DNI = config('HR_COMPANY_LEGAL_REP_DNI', default='')
HR_COMPANY_LEGAL_REP_TITLE = config('HR_COMPANY_LEGAL_REP_TITLE', default='')
HR_COMPANY_LEGAL_REP_POWERS = config('HR_COMPANY_LEGAL_REP_POWERS', default='')

# Remuneracion minima vital (PEN). Only a warning threshold, never a block;
# RR. HH./legal must confirm the current value.
HR_MIN_WAGE = config('HR_MIN_WAGE', default='1130.00')

# Claude assistant: extracts structured data from a free-text request. It
# never drafts contract text. Without ANTHROPIC_API_KEY the module works in
# plain form mode.
ANTHROPIC_API_KEY = config('ANTHROPIC_API_KEY', default='')
HR_ASSISTANT_MODEL = config('HR_ASSISTANT_MODEL', default='claude-opus-5-5')
HR_ASSISTANT_EFFORT = config('HR_ASSISTANT_EFFORT', default='low')
HR_ASSISTANT_MAX_TOKENS = config('HR_ASSISTANT_MAX_TOKENS', default=1024, cast=int)
HR_ASSISTANT_TIMEOUT = config('HR_ASSISTANT_TIMEOUT', default=30, cast=int)
HR_ASSISTANT_MAX_INPUT_CHARS = config('HR_ASSISTANT_MAX_INPUT_CHARS', default=2000, cast=int)
HR_ASSISTANT_DAILY_LIMIT_PER_USER = config('HR_ASSISTANT_DAILY_LIMIT_PER_USER', default=100, cast=int)
# OPT-IN (default False) to Anthropic's server-side fallback beta; enable only
# after validating it with the real account (verified present in the SDK: client.beta.messages.parse(betas=[...], fallbacks="default")).
HR_ASSISTANT_SERVER_FALLBACK = config('HR_ASSISTANT_SERVER_FALLBACK', default=False, cast=bool)

# ------------------------------------------------------------
# RR. HH. - bulk CV analysis (SYSPCC-023). No secrets here: the API key is
# ANTHROPIC_API_KEY above. CVs hold PII; see apps/hr/services/cv_*.py.
# ------------------------------------------------------------
HR_CV_MODEL = config('HR_CV_MODEL', default='claude-opus-5-5')
HR_CV_EFFORT = config('HR_CV_EFFORT', default='medium')
HR_CV_MAX_TOKENS = config('HR_CV_MAX_TOKENS', default=6000, cast=int)
HR_CV_TIMEOUT = config('HR_CV_TIMEOUT', default=120, cast=int)
HR_CV_MAX_ATTEMPTS = config('HR_CV_MAX_ATTEMPTS', default=4, cast=int)
HR_CV_SERVER_FALLBACK = config('HR_CV_SERVER_FALLBACK', default=False, cast=bool)
# 'celery' (worker, queue hr_cv) | 'thread' (in-process pool, no worker)
# | 'inline' (synchronous; tests only)
HR_CV_DISPATCH = config('HR_CV_DISPATCH', default='celery')
HR_CV_THREAD_WORKERS = config('HR_CV_THREAD_WORKERS', default=2, cast=int)
# Upload limits
HR_CV_MAX_FILE_BYTES = config('HR_CV_MAX_FILE_BYTES', default=10 * 1024 * 1024, cast=int)
HR_CV_MAX_FILES_PER_REQUEST = config('HR_CV_MAX_FILES_PER_REQUEST', default=25, cast=int)
HR_CV_BATCH_SIZE = config('HR_CV_BATCH_SIZE', default=10, cast=int)  # advice for the client
HR_CV_MAX_ITEMS_PER_ANALYSIS = config('HR_CV_MAX_ITEMS_PER_ANALYSIS', default=500, cast=int)
HR_CV_DAILY_LIMIT_PER_USER = config('HR_CV_DAILY_LIMIT_PER_USER', default=500, cast=int)
HR_CV_MAX_PAGES = config('HR_CV_MAX_PAGES', default=20, cast=int)
HR_CV_MAX_IMAGE_PIXELS = config('HR_CV_MAX_IMAGE_PIXELS', default=40_000_000, cast=int)
HR_CV_MAX_REQUIREMENTS = config('HR_CV_MAX_REQUIREMENTS', default=15, cast=int)
# Recovery of stuck items (seconds) and optional retention (0 = off)
HR_CV_STALE_SECONDS = config('HR_CV_STALE_SECONDS', default=600, cast=int)
HR_CV_RETENTION_DAYS = config('HR_CV_RETENTION_DAYS', default=0, cast=int)
# Score thresholds (suggestion only; a human decides)
HR_CV_SCORE_ADVANCE = config('HR_CV_SCORE_ADVANCE', default=75, cast=int)
HR_CV_SCORE_REVIEW = config('HR_CV_SCORE_REVIEW', default=50, cast=int)
# Indicative price per million tokens (USD) to compute the real cost shown in the UI
HR_CV_PRICE_IN_PER_MTOK = config('HR_CV_PRICE_IN_PER_MTOK', default='4')
HR_CV_PRICE_OUT_PER_MTOK = config('HR_CV_PRICE_OUT_PER_MTOK', default='20')

# Job posting ("convocatoria", iteration 2). The extraction request is SYNCHRONOUS
# (inside the HTTP request), so its timeout must stay under the server's.
HR_CV_POSTING_MAX_FILE_BYTES = config('HR_CV_POSTING_MAX_FILE_BYTES', default=5 * 1024 * 1024, cast=int)
HR_CV_POSTING_MAX_PAGES = config('HR_CV_POSTING_MAX_PAGES', default=10, cast=int)
HR_CV_POSTING_MAX_TEXT_CHARS = config('HR_CV_POSTING_MAX_TEXT_CHARS', default=12_000, cast=int)
HR_CV_POSTING_MODEL = config('HR_CV_POSTING_MODEL', default='')  # '' = HR_CV_MODEL
HR_CV_POSTING_EFFORT = config('HR_CV_POSTING_EFFORT', default='low')
HR_CV_POSTING_MAX_TOKENS = config('HR_CV_POSTING_MAX_TOKENS', default=2000, cast=int)
HR_CV_POSTING_TIMEOUT = config('HR_CV_POSTING_TIMEOUT', default=40, cast=int)
# The extraction holds a request thread for up to ~2x the timeout: images are decoded in it
# (lower pixel cap than CVs) and cost is bounded per analysis and per user per day.
HR_CV_POSTING_MAX_IMAGE_PIXELS = config('HR_CV_POSTING_MAX_IMAGE_PIXELS', default=12_000_000, cast=int)
HR_CV_POSTING_MAX_COST_USD = config('HR_CV_POSTING_MAX_COST_USD', default='0.50')  # per analysis
HR_CV_POSTING_DAILY_LIMIT_PER_USER = config('HR_CV_POSTING_DAILY_LIMIT_PER_USER', default=40, cast=int)  # AI reads/day

# Provider: 'anthropic' (real) | 'fake' (simulated "modo de prueba gratis"; only with
# DEBUG=True: production.py refuses to boot with it, see guards.py).
HR_CV_PROVIDER = check_cv_provider_value(config('HR_CV_PROVIDER', default='anthropic'))
HR_CV_FAKE_DELAY_SECONDS = config('HR_CV_FAKE_DELAY_SECONDS', default=1.5, cast=float)
# Percentage (0-100) of simulated CVs that fail on purpose, to try the error UI.
HR_CV_FAKE_FAIL_PERCENT = max(0, min(100, config('HR_CV_FAKE_FAIL_PERCENT', default=0, cast=int)))


# ============================================================
# DEFAULT PRIMARY KEY
# ============================================================

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# ============================================================
# SECURITY HARDENING (base defaults, overridden per environment)
# ============================================================

# FIX (hardening): Prevent browsers from MIME-sniffing content type
SECURE_CONTENT_TYPE_NOSNIFF = True

# FIX (hardening): Deny embedding in iframes to prevent clickjacking
X_FRAME_OPTIONS = 'DENY'

# ============================================================
# CSRF (SYSPCC-015)
# ============================================================
# Auth is cookie-based JWT (CookieJWTAuthentication), so Django's CSRF
# protection must stay active for state-changing requests — see
# apps.core.authentication.CookieJWTAuthentication.enforce_csrf().
#
# CSRF_COOKIE_HTTPONLY must be False: the SPA reads `csrftoken` via JS and
# echoes it back as the `X-CSRFToken` header (double-submit pattern). This is
# NOT a secret — pairing it with an httpOnly-protected value would defeat the
# pattern, not strengthen it. Do not set this to True.
CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_NAME = 'csrftoken'  # Django default, pinned explicitly per the frontend contract
CSRF_HEADER_NAME = 'HTTP_X_CSRFTOKEN'  # Django default -> `X-CSRFToken` header, pinned explicitly
# CSRF_COOKIE_SECURE stays at the Django default (False) here; production.py
# turns it on since the site is only ever served over HTTPS there.
#
# When the SPA is served from a different origin than the API (e.g. Vite dev
# server on :5173 vs Django on :8000), Django's origin check rejects every
# state-changing request unless that origin is trusted. Empty by default;
# development.py sets the local dev origins, production sets its own via env.
CSRF_TRUSTED_ORIGINS = config(
    'CSRF_TRUSTED_ORIGINS',
    default='',
    cast=lambda v: [s.strip() for s in v.split(',') if s.strip()],
)


# ============================================================
# LOGGING
# ============================================================

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {asctime} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'simple',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'apps': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'propagate': False,
        },
    },
}
