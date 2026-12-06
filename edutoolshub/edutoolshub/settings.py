"""Production-oriented Django settings for EduToolsHub."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from csp.constants import NONCE, NONE, SELF
from django.core.management.utils import get_random_secret_key

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.environ.get("DEBUG", "False").strip().lower() == "true"
IS_TESTING = "test" in sys.argv
DATABASE_PATH_VALUE = os.environ.get("DATABASE_PATH", "").strip()
AI_PROVIDER = os.environ.get("AI_PROVIDER", "openai_compatible").strip().lower()
AI_API_BASE_URL = os.environ.get("AI_API_BASE_URL", "").strip()
AI_API_KEY = os.environ.get("AI_API_KEY", "").strip()
AI_MODEL = os.environ.get("AI_MODEL", "").strip()
AI_USER_REQUESTS_PER_MINUTE = int(os.environ.get("AI_USER_REQUESTS_PER_MINUTE", "3"))
AI_USER_REQUESTS_PER_DAY = int(os.environ.get("AI_USER_REQUESTS_PER_DAY", "20"))
AI_IP_REQUESTS_PER_MINUTE = int(os.environ.get("AI_IP_REQUESTS_PER_MINUTE", "10"))
AI_IP_REQUESTS_PER_DAY = int(os.environ.get("AI_IP_REQUESTS_PER_DAY", "100"))
MIN_REQUEST_BODY_BYTES = 101 * 1024 * 1024
MAX_REQUEST_BODY_BYTES = int(os.environ.get("MAX_REQUEST_BODY_BYTES", str(MIN_REQUEST_BODY_BYTES)))
if MAX_REQUEST_BODY_BYTES < MIN_REQUEST_BODY_BYTES:
    raise RuntimeError("MAX_REQUEST_BODY_BYTES must allow 100 MiB archives and multipart overhead")

SECRET_KEY = os.environ.get("SECRET_KEY")
if DEBUG or IS_TESTING:
    SECRET_KEY = SECRET_KEY or get_random_secret_key()
elif not SECRET_KEY or len(SECRET_KEY) < 50:
    raise RuntimeError("Production SECRET_KEY must be explicitly configured with at least 50 characters")

if not DEBUG and not IS_TESTING and (
    not DATABASE_PATH_VALUE or not Path(DATABASE_PATH_VALUE).is_absolute()
):
    raise RuntimeError("Production DATABASE_PATH must be an absolute persistent path outside the application tree")

DATABASE_PATH = Path(DATABASE_PATH_VALUE or "local-development.sqlite3").expanduser()
if not DATABASE_PATH.is_absolute():
    DATABASE_PATH = BASE_DIR / DATABASE_PATH
DATABASE_PATH = DATABASE_PATH.resolve()
if not DEBUG and not IS_TESTING and BASE_DIR in DATABASE_PATH.parents:
    raise RuntimeError("Production DATABASE_PATH must be outside the application tree")

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get(
        "ALLOWED_HOSTS",
        "127.0.0.1,localhost,edutoolshub.onrender.com,edutoolshub.allkvd.dev",
    ).split(",")
    if host.strip()
]

CSRF_TRUSTED_ORIGINS = [
    f"https://{host}" for host in ALLOWED_HOSTS if "." in host
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "dashboard",
    "crispy_forms",
    "crispy_bootstrap5",
    "csp",
]

CRISPY_ALLOWED_TEMPLATE_PACKS = "bootstrap5"
CRISPY_TEMPLATE_PACK = "bootstrap5"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "dashboard.middleware.RequestBodyLimitMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "dashboard.middleware.UserTimezoneMiddleware",
    "dashboard.middleware.PrivateResponseHeadersMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "csp.middleware.CSPMiddleware",
]

CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "default-src": [SELF],
        "base-uri": [SELF],
        "object-src": [NONE],
        "frame-ancestors": [NONE],
        "form-action": [SELF],
        "script-src": [SELF, "https://cdn.jsdelivr.net", NONCE],
        "style-src": [
            SELF, "https://cdn.jsdelivr.net", "https://cdnjs.cloudflare.com",
            "https://fonts.googleapis.com",
        ],
        "font-src": [
            SELF, "https://cdnjs.cloudflare.com", "https://fonts.gstatic.com", "data:",
        ],
        "img-src": [
            SELF, "data:", "https://*.google.com", "https://*.googleusercontent.com",
            "https://*.ytimg.com",
        ],
        "media-src": [SELF, "https://*.dictionaryapi.dev"],
        "connect-src": [SELF],
        "manifest-src": [SELF],
        "worker-src": [SELF],
    },
}

ROOT_URLCONF = "edutoolshub.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "dashboard.context_processors.recent_global_searches",
                "csp.context_processors.nonce",
            ],
        },
    },
]

WSGI_APPLICATION = "edutoolshub.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATABASE_PATH,
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"
STATICFILES_DIRS = [BASE_DIR / "static"]

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
PRIVATE_MEDIA_ROOT = Path(
    os.environ.get("PRIVATE_MEDIA_ROOT", str(BASE_DIR / "private_media"))
).expanduser()
if not PRIVATE_MEDIA_ROOT.is_absolute():
    PRIVATE_MEDIA_ROOT = BASE_DIR / PRIVATE_MEDIA_ROOT
PRIVATE_MEDIA_ROOT = PRIVATE_MEDIA_ROOT.resolve()
_public_media_root = MEDIA_ROOT.resolve()
if (
    PRIVATE_MEDIA_ROOT == _public_media_root
    or _public_media_root in PRIVATE_MEDIA_ROOT.parents
    or PRIVATE_MEDIA_ROOT in _public_media_root.parents
):
    raise RuntimeError("PRIVATE_MEDIA_ROOT must be separate from MEDIA_ROOT")

LOGIN_REDIRECT_URL = "home"
LOGIN_URL = "login"

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {"format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s"}
    },
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "standard"}},
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
