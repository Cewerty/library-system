# pyright: reportConstantRedefinition=false
from __future__ import annotations

from config.settings.test import *  # noqa: F403
from config.settings.test import INSTALLED_APPS as _BASE_INSTALLED_APPS

_INSTALLED_APPS: list[str] = []
for _app in _BASE_INSTALLED_APPS:
    if _app == "unfold":
        _INSTALLED_APPS.append("unfold.apps.BasicAppConfig")
    elif _app == "django.contrib.admin":
        _INSTALLED_APPS.append("accounts.admin_config.ProtectedAdminConfig")
    else:
        _INSTALLED_APPS.append(_app)

INSTALLED_APPS = _INSTALLED_APPS

SESSION_COOKIE_NAME = "__Secure-library_admin_session"
SESSION_COOKIE_PATH = "/admin/"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_COOKIE_DOMAIN = None
