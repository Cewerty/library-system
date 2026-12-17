from __future__ import annotations

from django.urls import path

from accounts import views

app_name = "accounts"

urlpatterns = [
    path("auth/register/", views.register_view, name="register"),
    path("auth/login/", views.login_view, name="login"),
    path("auth/session/refresh/", views.refresh_view, name="refresh"),
    path("auth/session/logout/", views.logout_view, name="logout"),
    path("auth/recovery/", views.recovery_view, name="recovery"),
]
