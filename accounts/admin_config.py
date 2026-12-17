from __future__ import annotations

from django.contrib.admin.apps import AdminConfig


class ProtectedAdminConfig(AdminConfig):
    """Admin AppConfig resolving django.contrib.admin.site to the protected site.

    Required INSTALLED_APPS patch (see FEAT-04 staff-auth handoff):
    - replace "unfold" with "unfold.apps.BasicAppConfig" so Unfold does not
      replace admin.site in its default AppConfig.ready();
    - replace "django.contrib.admin" with
      "accounts.admin_config.ProtectedAdminConfig".
    """

    default_site = "accounts.admin_site.ProtectedAdminSite"


__all__ = ["ProtectedAdminConfig"]
