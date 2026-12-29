from __future__ import annotations

from config.env import get_settings

from .base import *

_test_env = get_settings()
if _test_env.postgres_test_user is None or _test_env.postgres_test_password is None:
    raise ValueError("POSTGRES_TEST_USER and POSTGRES_TEST_PASSWORD are required for test settings")

DEBUG = False  # pyright: ignore[reportConstantRedefinition]
ALLOWED_HOSTS = [*ALLOWED_HOSTS, "testserver"]  # pyright: ignore[reportConstantRedefinition]
DATABASES = {  # pyright: ignore[reportConstantRedefinition]
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": _test_env.postgres_test_db,
        "USER": _test_env.postgres_test_user,
        "PASSWORD": _test_env.postgres_test_password.get_secret_value(),
        "HOST": _test_env.postgres_host,
        "PORT": str(_test_env.postgres_port),
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"connect_timeout": _test_env.postgres_connect_timeout},
        "TEST": {"NAME": _test_env.postgres_test_db},
    }
}
