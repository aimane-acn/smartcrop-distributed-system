
"""
Django settings for distributed_system project.
"""

import os
import sys
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured


# =========================================================
# BASE DIRECTORY
# =========================================================

BASE_DIR = Path(__file__).resolve().parent.parent

IS_TESTING = 'test' in sys.argv
IS_VERCEL = 'VERCEL' in os.environ


# =========================================================
# ENVIRONMENT VARIABLES
# =========================================================

if not IS_TESTING:
    try:
        from dotenv import load_dotenv

        load_dotenv(BASE_DIR / '.env', override=False)
    except ImportError:
        pass


# =========================================================
# SECURITY CONFIGURATION
# =========================================================

DEBUG = os.environ.get(
    'DEBUG', 'True'
).strip().lower() in ('true', '1', 'yes')

_LOCAL_DEV_FALLBACK_KEY = (
    'django-insecure-local-dev-only-do-not-use-in-production'
)

SECRET_KEY = os.environ.get('SECRET_KEY', '').strip()

if not SECRET_KEY:
    if DEBUG or IS_TESTING:
        SECRET_KEY = _LOCAL_DEV_FALLBACK_KEY
    else:
        raise ImproperlyConfigured(
            "SECRET_KEY environment variable must be set "
            "when DEBUG=False."
        )

elif (
    not DEBUG
    and not IS_TESTING
    and SECRET_KEY.startswith('django-insecure-')
):
    raise ImproperlyConfigured(
        "Production SECRET_KEY must not use "
        "an insecure 'django-insecure-' prefix."
    )


# =========================================================
# ALLOWED HOSTS
# =========================================================

_raw_hosts = os.environ.get('ALLOWED_HOSTS', '').strip()

if _raw_hosts:
    ALLOWED_HOSTS = [
        h.strip()
        for h in _raw_hosts.split(',')
        if h.strip()
    ]

elif DEBUG or IS_TESTING:
    ALLOWED_HOSTS = [
        'localhost',
        '127.0.0.1',
        '[::1]',
        'testserver',
    ]

else:
    ALLOWED_HOSTS = []


_vercel_url = os.environ.get('VERCEL_URL', '').strip()

if _vercel_url and _vercel_url not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(_vercel_url)


# =========================================================
# CSRF TRUSTED ORIGINS
# =========================================================

_raw_csrf = os.environ.get(
    'CSRF_TRUSTED_ORIGINS', ''
).strip()

CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in _raw_csrf.split(',')
    if o.strip()
]

if _vercel_url:
    _vercel_origin = f"https://{_vercel_url}"

    if _vercel_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_vercel_origin)


# =========================================================
# APPLICATION DEFINITION
# =========================================================

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'cloudinary_storage',
    'cloudinary',
    'base',
]


# =========================================================
# MIDDLEWARE
# =========================================================

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]


ROOT_URLCONF = 'distributed_system.urls'


# =========================================================
# TEMPLATES
# =========================================================

TEMPLATES = [
    {
        'BACKEND': (
            'django.template.backends.django.DjangoTemplates'
        ),
        'DIRS': [BASE_DIR / 'templates'],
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


WSGI_APPLICATION = 'distributed_system.wsgi.application'


# =========================================================
# DATABASE CONFIGURATION
# PostgreSQL Neon / Local SQLite fallback
# =========================================================

if IS_VERCEL:
    import shutil

    tmp_db = Path('/tmp/db.sqlite3')

    possible_sources = [
        BASE_DIR / 'db.sqlite3',
        BASE_DIR / 'web_gateway' / 'db.sqlite3',
        Path(__file__).resolve().parent.parent / 'db.sqlite3',
        Path(__file__).resolve().parent.parent.parent / 'db.sqlite3',
    ]

    if not tmp_db.exists():
        for src in possible_sources:
            if src.exists():
                try:
                    shutil.copy2(src, tmp_db)
                    break
                except Exception:
                    pass

    db_name = tmp_db

else:
    db_name = BASE_DIR / 'db.sqlite3'


DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': db_name,
    }
}


# Use PostgreSQL automatically when DATABASE_URL is available.

database_url = os.environ.get('DATABASE_URL')

if database_url:
    DATABASES['default'] = dj_database_url.parse(database_url)


# =========================================================
# PASSWORD VALIDATION
# =========================================================

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'UserAttributeSimilarityValidator'
        ),
    },
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'MinimumLengthValidator'
        ),
    },
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'CommonPasswordValidator'
        ),
    },
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'NumericPasswordValidator'
        ),
    },
]


# =========================================================
# INTERNATIONALIZATION
# =========================================================

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'

USE_I18N = True
USE_TZ = True


# =========================================================
# STATIC FILES
# CSS / JavaScript / Design images / Videos
# =========================================================

STATIC_URL = 'static/'

STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')

WHITENOISE_USE_FINDERS = True

HERO_VIDEO_URL = os.environ.get(
    'HERO_VIDEO_URL', ''
).strip()


# =========================================================
# MEDIA FILES
# User avatars / Analysis images
# =========================================================

MEDIA_URL = '/media/'

if IS_VERCEL:
    MEDIA_ROOT = Path('/tmp/media')

    try:
        MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

else:
    MEDIA_ROOT = os.path.join(BASE_DIR, 'media')


# =========================================================
# CLOUDINARY CONFIGURATION
# =========================================================

CLOUDINARY_URL = os.environ.get('CLOUDINARY_URL')

CLOUDINARY_CLOUD_NAME = os.environ.get(
    'CLOUDINARY_CLOUD_NAME'
)

CLOUDINARY_API_KEY = os.environ.get(
    'CLOUDINARY_API_KEY'
)

CLOUDINARY_API_SECRET = os.environ.get(
    'CLOUDINARY_API_SECRET'
)


USE_CLOUDINARY = bool(
    CLOUDINARY_URL
    or (
        CLOUDINARY_CLOUD_NAME
        and CLOUDINARY_API_KEY
        and CLOUDINARY_API_SECRET
    )
)


# =========================================================
# STATIC FILES STORAGE BACKEND
# =========================================================

_STATICFILES_BACKEND = (
    'django.contrib.staticfiles.storage.StaticFilesStorage'
    if IS_TESTING
    else 'whitenoise.storage.CompressedStaticFilesStorage'
)


# IMPORTANT:
# Compatibility with django-cloudinary-storage on Django 5.1+.
#
# Django uses the modern STORAGES configuration, but the
# Cloudinary collectstatic command still reads this legacy
# setting directly.
#
# This prevents the Vercel collectstatic AttributeError.

STATICFILES_STORAGE = _STATICFILES_BACKEND


# =========================================================
# PERSISTENT MEDIA STORAGE
# =========================================================

if USE_CLOUDINARY:

    CLOUDINARY_STORAGE = {
        'CLOUD_NAME': CLOUDINARY_CLOUD_NAME,
        'API_KEY': CLOUDINARY_API_KEY,
        'API_SECRET': CLOUDINARY_API_SECRET,
    }

    DEFAULT_FILE_STORAGE = (
        'cloudinary_storage.storage.MediaCloudinaryStorage'
    )

    STORAGES = {
        'default': {
            'BACKEND': (
                'cloudinary_storage.storage.MediaCloudinaryStorage'
            ),
        },
        'staticfiles': {
            'BACKEND': _STATICFILES_BACKEND,
        },
    }

else:

    DEFAULT_FILE_STORAGE = (
        'django.core.files.storage.FileSystemStorage'
    )

    STORAGES = {
        'default': {
            'BACKEND': (
                'django.core.files.storage.FileSystemStorage'
            ),
        },
        'staticfiles': {
            'BACKEND': _STATICFILES_BACKEND,
        },
    }


# =========================================================
# DEFAULT PRIMARY KEY
# =========================================================

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# =========================================================
# AUTHENTICATION
# =========================================================

LOGIN_URL = 'login'

LOGIN_REDIRECT_URL = 'dashbord'

LOGOUT_REDIRECT_URL = 'home'


# =========================================================
# SERVERLESS SESSION HANDLING
# =========================================================

SESSION_ENGINE = (
    'django.contrib.sessions.backends.signed_cookies'
)

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'

CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = 'Lax'

SESSION_COOKIE_AGE = 1209600  # 2 weeks


# =========================================================
# SECURITY HEADERS
# =========================================================

SECURE_CONTENT_TYPE_NOSNIFF = True

X_FRAME_OPTIONS = 'DENY'

SECURE_REFERRER_POLICY = 'same-origin'


# =========================================================
# PRODUCTION HTTPS SECURITY
# =========================================================

if not DEBUG and not IS_TESTING:

    SECURE_PROXY_SSL_HEADER = (
        'HTTP_X_FORWARDED_PROTO',
        'https',
    )

    SECURE_SSL_REDIRECT = os.environ.get(
        'SECURE_SSL_REDIRECT', 'True'
    ).strip().lower() in ('true', '1', 'yes')

    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True

else:

    SECURE_SSL_REDIRECT = False

    SESSION_COOKIE_SECURE = False
    CSRF_COOKIE_SECURE = False
