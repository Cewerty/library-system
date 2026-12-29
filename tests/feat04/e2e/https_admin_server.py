"""Isolated HTTPS WSGI harness for FEAT-04 browser admin scenario.

Uses the local dev PostgreSQL database and the existing test-only credentials,
seeds synthetic records via application services, and replaces only the Valkey
rate limiter with the existing FakeRateLimiter (Valkey is unavailable on this
Windows host). Never used in production.
"""

from __future__ import annotations

import json
import os
import ssl
import sys
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any
from uuid import uuid4
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class _ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        del format, args


def _seed() -> dict[str, object]:
    from accounts.models import User, UserRole
    from accounts.services import DjangoUserAccessService
    from catalog.services import LocalCatalogService
    from circulation.queries import default_due_date
    from tests.factories import make_user

    suffix = uuid4().hex[:8]
    password = "synthetic-e2e-password-2026"
    admin_username = f"e2e_admin_{suffix}"
    reader_username = f"e2e_reader_{suffix}"
    admin = make_user(
        username=admin_username,
        password=password,
        role="admin",
        is_staff=True,
        first_name="E2E",
        last_name="Admin",
    )
    service = DjangoUserAccessService()
    service.assign_role(admin, int(admin.pk), "admin", correlation_id=uuid4())
    admin.refresh_from_db()
    reader = make_user(
        username=reader_username,
        password=password,
        role="reader",
        first_name="E2E",
        last_name="Reader",
        faculty="E2E Faculty",
        group="E2E-01",
    )
    catalog = LocalCatalogService()
    author = catalog.create_author(admin, name=f"E2E Author {suffix}", correlation_id=uuid4())
    category = catalog.create_category(admin, name=f"E2E Category {suffix}", correlation_id=uuid4())
    book = catalog.create_book(
        admin,
        title=f"E2E Book {suffix}",
        category_id=int(category.pk),
        author_ids=[int(author.pk)],
        isbn=f"E2E-ISBN-{suffix}",
        correlation_id=uuid4(),
    )
    copy1 = catalog.create_book_copy(
        admin,
        book_id=int(book.pk),
        inventory_number=f"E2E-INV-{suffix}-1",
        correlation_id=uuid4(),
    )
    copy2 = catalog.create_book_copy(
        admin,
        book_id=int(book.pk),
        inventory_number=f"E2E-INV-{suffix}-2",
        correlation_id=uuid4(),
    )
    assert isinstance(admin.pk, int) and isinstance(reader.pk, int)
    assert User.objects.filter(pk=reader.pk).exists()
    assert UserRole.objects.filter(pk=reader.pk, role="reader").exists()
    return {
        "admin_username": admin_username,
        "reader_username": reader_username,
        "password": password,
        "book_id": int(book.pk),
        "book_title": book.title,
        "author_name": author.name,
        "category_name": category.name,
        "copy1_id": int(copy1.pk),
        "copy2_id": int(copy2.pk),
        "inventory1": copy1.inventory_number,
        "due_date": default_due_date().isoformat(),
    }


def main() -> None:
    port = int(os.environ.get("FEAT04_E2E_PORT", "18444"))
    cert = os.environ["FEAT04_E2E_CERT"]
    key = os.environ["FEAT04_E2E_KEY"]
    seed_file = Path(os.environ["FEAT04_E2E_SEED_FILE"])
    origin_http = f"http://127.0.0.1:{port}"
    origin_https = f"https://127.0.0.1:{port}"
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings.dev"
    os.environ["DJANGO_CSRF_TRUSTED_ORIGINS"] = (
        f"{origin_http},{origin_https},https://localhost:{port},http://localhost:{port}"
    )
    os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost")

    import django

    django.setup()
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.wsgi import get_wsgi_application

    import accounts.middleware as auth_middleware
    from accounts.rate_limit import FakeRateLimiter, RateLimitConfig

    fake_config = RateLimitConfig(
        login_pair_limit=1000,
        login_pair_window_seconds=900,
        login_ip_limit=1000,
        login_ip_window_seconds=900,
        login_username_limit=1000,
        login_username_window_seconds=900,
        registration_ip_limit=1000,
        registration_ip_window_seconds=3600,
        recovery_ip_limit=1000,
        recovery_ip_window_seconds=900,
    )
    auth_middleware.get_rate_limiter = lambda: FakeRateLimiter(fake_config)  # type: ignore[assignment]

    seeded = _seed()
    seed_file.write_text(json.dumps(seeded), encoding="utf-8")
    application = StaticFilesHandler(get_wsgi_application())
    server = make_server(
        "127.0.0.1",
        port,
        application,
        server_class=_ThreadingWSGIServer,
        handler_class=_QuietHandler,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile=cert, keyfile=key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    print(f"FEAT04_E2E_READY https://127.0.0.1:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
