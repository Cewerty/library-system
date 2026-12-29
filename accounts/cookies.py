from __future__ import annotations

from datetime import datetime

from django.http import HttpResponse

from accounts.contracts import TokenPair

ACCESS_COOKIE_NAME = "__Host-library_access"
REFRESH_COOKIE_NAME = "__Secure-library_refresh"
ACCESS_COOKIE_PATH = "/"
REFRESH_COOKIE_PATH = "/auth/session/"


def set_auth_cookies(
    response: HttpResponse,
    pair: TokenPair,
    *,
    now: datetime | None = None,
) -> None:
    """Set host-only HttpOnly Secure SameSite=Lax JWT cookies until each token exp."""

    del now  # expiry is derived from the absolute token exp, never from request time
    response.set_cookie(
        ACCESS_COOKIE_NAME,
        pair.access_token,
        expires=pair.access_expires_at,
        path=ACCESS_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="Lax",
    )
    response.set_cookie(
        REFRESH_COOKIE_NAME,
        pair.refresh_token,
        expires=pair.refresh_expires_at,
        path=REFRESH_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="Lax",
    )


def clear_auth_cookies(response: HttpResponse) -> None:
    """Delete both JWT cookies by their original paths (host-only, Secure)."""

    for name, path in (
        (ACCESS_COOKIE_NAME, ACCESS_COOKIE_PATH),
        (REFRESH_COOKIE_NAME, REFRESH_COOKIE_PATH),
    ):
        response.set_cookie(
            name,
            "",
            max_age=0,
            path=path,
            secure=True,
            httponly=True,
            samesite="Lax",
        )
