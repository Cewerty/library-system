from __future__ import annotations

from config.env import get_settings

from .base import *

env = get_settings()

DEBUG = False  # pyright: ignore[reportConstantRedefinition]

if not env.trusted_proxy_cidrs:
    raise ValueError("TRUSTED_PROXY_CIDRS is required in production")

TRUSTED_PROXY_CIDRS = list(env.trusted_proxy_cidrs)  # pyright: ignore[reportConstantRedefinition]

# HTTPS behind the single trusted Caddy ingress (ADR-0006). Caddy overwrites
# X-Forwarded-Proto from the connection and TrustedProxyMiddleware strips it
# from any non-trusted peer before SecurityMiddleware sees the request.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# Cookie contract (__Host CSRF, __Secure Admin session, host-only) is defined
# once in config/settings/base.py and inherited by production settings.

MIDDLEWARE = [  # pyright: ignore[reportConstantRedefinition]
    "config.middleware.TrustedProxyMiddleware",
    *MIDDLEWARE,
]
