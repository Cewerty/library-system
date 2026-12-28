from pathlib import Path

from config.env import get_settings
from config.logging import build_logging_config, configure_logging

env = get_settings()
configure_logging(
    env.log_level,
    environment=env.app_environment,
    release=env.app_release_sha,
)

BASE_DIR = Path(__file__).resolve().parents[2]

SECRET_KEY = env.django_secret_key.get_secret_value()
DEBUG = env.django_debug
ALLOWED_HOSTS = list(env.django_allowed_hosts)
CSRF_TRUSTED_ORIGINS = list(env.django_csrf_trusted_origins)

INSTALLED_APPS = [
    "unfold.apps.BasicAppConfig",
    "accounts.admin_config.ProtectedAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "crispy_forms",
    "crispy_tailwind",
    "django_htmx",
    "accounts",
    "catalog",
    "circulation",
    "audit",
    "web",
]

AUTH_USER_MODEL = "accounts.User"

MIDDLEWARE = [
    "config.middleware.RequestCorrelationMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "accounts.middleware.AuthAttemptRateLimitMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
]

JWT_SECRET_KEY = env.jwt_secret_key.get_secret_value()
JWT_ISSUER = "library-system"
JWT_AUDIENCE = "library-api"
ACCOUNTS_TRUSTED_PROXY_IPS = list(env.trusted_proxy_ips)
TRUSTED_PROXY_CIDRS = list(env.trusted_proxy_cidrs)
APP_ENVIRONMENT = env.app_environment
APP_RELEASE_SHA = env.app_release_sha

CSRF_COOKIE_NAME = "__Host-library_csrf"
CSRF_COOKIE_PATH = "/"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_SAMESITE = "Lax"

# Admin-only database-backed staff session (ADR-0002/0013/0019).
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_NAME = "__Secure-library_admin_session"
SESSION_COOKIE_PATH = "/admin/"
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True

# Admin account menu: keep it to valid links; direct password change is disabled.
UNFOLD = {
    "ACCOUNT": {
        "navigation": [
            {"title": "Каталог", "link": "/catalog/"},
        ]
    },
}

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "web.context_processors.jwt_navigation",
            ],
        },
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env.postgres_db,
        "USER": env.postgres_user,
        "PASSWORD": env.postgres_password.get_secret_value(),
        "HOST": env.postgres_host,
        "PORT": str(env.postgres_port),
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"connect_timeout": env.postgres_connect_timeout},
    }
}

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "accounts.passwords.PasswordLengthValidator"},
    {"NAME": "accounts.passwords.LocalCommonPasswordValidator"},
]

LANGUAGE_CODE = "ru-ru"
TIME_ZONE = env.django_time_zone
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

CRISPY_ALLOWED_TEMPLATE_PACKS = "tailwind"
CRISPY_TEMPLATE_PACK = "tailwind"

LOG_LEVEL = env.log_level
VALKEY_URL = env.valkey_url
LOGGING = build_logging_config(env.log_level)

# SQL-first CHECK constraints are deliberate (ADR-0007): PostgreSQL remains
# the source of truth, services/tests validate inputs, and full_clean() cannot
# introspect RawSQL conditions. Security deploy checks stay mandatory.
SILENCED_SYSTEM_CHECKS = ["models.W045"]
