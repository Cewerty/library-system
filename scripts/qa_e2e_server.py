"""Real HTTPS QA E2E server: Django + PostgreSQL + Valkey.

Starts the actual WSGI application over HTTPS with a self-signed test
certificate, applies migrations on a dedicated QA database and seeds synthetic
data for the independent Playwright acceptance suite. Only test-harness
controls (clock, DB/Valkey fault injection, deliberate 500) live under the
``/__qa/`` prefix; business routes and services are not mocked.
"""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.env import Settings, get_settings  # noqa: E402

QA_DB_NAME = os.environ.get("QA_E2E_DB", "library_qa_e2e")
QA_PASSWORD = "qa-e2e-password-2026"
SUFFIX = uuid4().hex[:8]
_RESERVED_DB_NAMES = frozenset(
    {
        "postgres",
        "template0",
        "template1",
        "library",
        "library_dev",
        "library_test",
    }
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _abort_isolation(reason: str) -> None:
    raise SystemExit(f"QA E2E isolation check failed before any mutation: {reason}")


def _validate_isolation(raw: Settings) -> str:
    """Refuse to migrate/flush unless the target DB, host and role are explicitly QA-only.

    Runs before ``_ensure_database`` and before any ``migrate``/``flush`` so a
    misconfigured ``.env`` or environment variable can never reset another
    session's dev/test database.
    """

    qa_db = os.environ.get("QA_E2E_DB", "").strip()
    if not qa_db:
        _abort_isolation("QA_E2E_DB must be set explicitly to a dedicated QA database")
    forbidden = {
        *_RESERVED_DB_NAMES,
        raw.postgres_db.strip().lower(),
        raw.postgres_test_db.strip().lower(),
    }
    if qa_db.lower() in forbidden:
        _abort_isolation(f"QA_E2E_DB={qa_db!r} collides with a dev/test/reserved database name")
    if os.environ.get("QA_E2E_CONFIRM_TEST_DB") != "1":
        _abort_isolation("set QA_E2E_CONFIRM_TEST_DB=1 to confirm the target is an isolated QA DB")

    host = raw.postgres_host.strip().lower()
    allowed_remote = {
        item.strip().lower()
        for item in os.environ.get("QA_E2E_ALLOWED_REMOTE_HOSTS", "").split(",")
        if item.strip()
    }
    if host not in _LOOPBACK_HOSTS and host not in allowed_remote:
        _abort_isolation(
            f"POSTGRES_HOST={raw.postgres_host!r} is not confirmed as a test host "
            "(use loopback or QA_E2E_ALLOWED_REMOTE_HOSTS)"
        )

    test_user = (raw.postgres_test_user or "").strip()
    if not test_user:
        _abort_isolation("POSTGRES_TEST_USER must be set to a dedicated test role")
    lowered_role = test_user.lower()
    if test_user == raw.postgres_user or not any(
        marker in lowered_role for marker in ("test", "qa")
    ):
        _abort_isolation(
            f"POSTGRES_TEST_USER={test_user!r} is not confirmed as a dedicated test role"
        )
    if raw.postgres_test_password is None:
        _abort_isolation("POSTGRES_TEST_PASSWORD is required for the QA harness")
    return qa_db


def _ensure_database(raw: Settings) -> None:
    import psycopg
    from psycopg import sql

    test_user = raw.postgres_test_user or raw.postgres_user
    test_password = (
        raw.postgres_test_password.get_secret_value()
        if raw.postgres_test_password is not None
        else raw.postgres_password.get_secret_value()
    )
    with (
        psycopg.connect(
            host=raw.postgres_host,
            port=raw.postgres_port,
            dbname="postgres",
            user=test_user,
            password=test_password,
            autocommit=True,
            connect_timeout=5,
        ) as connection,
        connection.cursor() as cursor,
    ):
        cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", [QA_DB_NAME])
        if cursor.fetchone() is None:
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(QA_DB_NAME)))
    os.environ["POSTGRES_DB"] = QA_DB_NAME
    os.environ["POSTGRES_USER"] = test_user
    os.environ["POSTGRES_PASSWORD"] = test_password
    get_settings.cache_clear()


def _seed() -> dict[str, Any]:
    from unittest.mock import patch

    from django.utils import timezone as real_timezone

    from accounts.models import RecoveryCode, User, UserRole
    from accounts.services import DjangoUserAccessService, issue_recovery_code
    from audit.recorder import FakeAuditRecorder
    from catalog.models import Author, Book, BookCopy, Category
    from circulation.constants import CLUB_TZ

    RecoveryCode.objects.filter(
        user__username__startswith="qa_e2e_",
        consumed_at__isnull=True,
        invalidated_at__isnull=True,
    ).update(invalidated_at=real_timezone.now())

    admin_actor = User(
        username=f"qa_e2e_admin_{SUFFIX}",
        first_name="QA",
        last_name="Admin",
        patronymic="",
        faculty="QA",
        group="QA-1",
        is_active=True,
        is_staff=True,
        is_superuser=False,
    )
    admin_actor.set_password(QA_PASSWORD)
    admin_actor.save()
    UserRole.objects.create(user=admin_actor, role=UserRole.Role.ADMIN)
    access = DjangoUserAccessService(recorder=FakeAuditRecorder())
    access.assign_role(
        admin_actor, int(admin_actor.pk), UserRole.Role.ADMIN, correlation_id=uuid4()
    )

    librarian = User(
        username=f"qa_e2e_librarian_{SUFFIX}",
        first_name="QA",
        last_name="Librarian",
        patronymic="",
        faculty="QA",
        group="QA-1",
        is_active=True,
        is_staff=False,
        is_superuser=False,
    )
    librarian.set_password(QA_PASSWORD)
    librarian.save()
    UserRole.objects.create(user=librarian, role=UserRole.Role.READER)
    access.assign_role(
        admin_actor,
        int(librarian.pk),
        UserRole.Role.LIBRARIAN,
        correlation_id=uuid4(),
    )

    def create_reader(label: str, *, password: str = QA_PASSWORD) -> User:
        user = User(
            username=f"qa_e2e_{label}_{SUFFIX}",
            first_name="QA",
            last_name=label.title(),
            patronymic="",
            faculty="QA Faculty",
            group="QA-1",
            is_active=True,
            is_staff=False,
            is_superuser=False,
        )
        user.set_password(password)
        user.save()
        UserRole.objects.create(user=user, role=UserRole.Role.READER)
        return user

    r2_reader = create_reader("r2")
    logout_reader = create_reader("logout")
    deactivate_reader = create_reader("deactivate")
    recovery_reader = create_reader("recovery", password="old-recovery-password-2026")
    double_reader = create_reader("double")

    # Real recovery service with a deterministic leading-zero code 00123456.
    with patch("accounts.services.secrets.randbelow", return_value=123456):
        issued = issue_recovery_code(
            admin_actor,
            int(recovery_reader.pk),
            correlation_id=uuid4(),
            recorder=FakeAuditRecorder(),
        )
    assert issued.code == "00123456"

    active_category = Category.objects.create(name=f"QA Категория {SUFFIX}")
    archived_at = datetime(2026, 12, 17, 12, 0, 0, tzinfo=CLUB_TZ)
    archived_category = Category.objects.create(
        name=f"QA Архивная категория {SUFFIX}",
        archived_at=archived_at,
    )
    active_author = Author.objects.create(name=f"QA Автор {SUFFIX}")
    archived_author = Author.objects.create(
        name=f"QA Архивный автор {SUFFIX}",
        archived_at=archived_at,
    )

    old_book = Book.objects.create(
        title=f"QA Старая книга {SUFFIX}",
        category=archived_category,
        isbn=f"QA-OLD-{SUFFIX}",
    )
    old_book.authors.add(archived_author)

    alpha_book = Book.objects.create(
        title=f"QA Поиск Альфа {SUFFIX}",
        category=active_category,
        isbn=f"QA-ALPHA-{SUFFIX}",
    )
    alpha_book.authors.add(active_author)
    BookCopy.objects.create(
        book=alpha_book,
        inventory_number=f"QA-ALPHA-1-{SUFFIX}",
        status=BookCopy.Status.OK,
    )
    BookCopy.objects.create(
        book=alpha_book,
        inventory_number=f"QA-ALPHA-2-{SUFFIX}",
        status=BookCopy.Status.OK,
    )

    beta_book = Book.objects.create(
        title=f"QA Поиск Бета {SUFFIX}",
        category=active_category,
        isbn=f"QA-BETA-{SUFFIX}",
    )
    beta_book.authors.add(active_author)
    BookCopy.objects.create(
        book=beta_book,
        inventory_number=f"QA-BETA-1-{SUFFIX}",
        status=BookCopy.Status.OK,
    )

    double_book = Book.objects.create(
        title=f"QA Двойная книга {SUFFIX}",
        category=active_category,
        isbn=f"QA-DOUBLE-{SUFFIX}",
    )
    double_book.authors.add(active_author)
    double_copies = [
        BookCopy.objects.create(
            book=double_book,
            inventory_number=f"QA-DOUBLE-{index}-{SUFFIX}",
            status=BookCopy.Status.OK,
        )
        for index in (1, 2)
    ]

    return {
        "suffix": SUFFIX,
        "password": QA_PASSWORD,
        "admin": {"username": admin_actor.username},
        "librarian": {"username": librarian.username},
        "r2_reader": {"username": r2_reader.username},
        "logout_reader": {"username": logout_reader.username},
        "deactivate_reader": {"username": deactivate_reader.username},
        "recovery_reader": {
            "username": recovery_reader.username,
            "old_password": "old-recovery-password-2026",
            "code": issued.code,
        },
        "double_reader": {"username": double_reader.username},
        "catalog": {
            "active_category": {
                "id": int(active_category.pk),
                "name": active_category.name,
            },
            "archived_category": {
                "id": int(archived_category.pk),
                "name": archived_category.name,
            },
            "active_author": {"id": int(active_author.pk), "name": active_author.name},
            "archived_author": {
                "id": int(archived_author.pk),
                "name": archived_author.name,
            },
            "old_book": {"id": int(old_book.pk), "title": old_book.title},
            "alpha_book": {"id": int(alpha_book.pk), "title": alpha_book.title},
            "beta_book": {"id": int(beta_book.pk), "title": beta_book.title},
            "double_book": {
                "id": int(double_book.pk),
                "title": double_book.title,
                "copies": [
                    {"id": int(copy.pk), "inventory_number": copy.inventory_number}
                    for copy in double_copies
                ],
            },
        },
    }


def _generate_certificate() -> tuple[Path, Path]:
    directory = Path(tempfile.mkdtemp(prefix="library-qa-e2e-"))
    cert = directory / "cert.pem"
    key = directory / "key.pem"
    node = os.environ.get("NODE_EXECUTABLE", "node")
    generator = PROJECT_ROOT / "tests" / "feat04" / "e2e" / "gen_cert.cjs"
    subprocess.run(
        [node, str(generator), str(cert), str(key)],
        check=True,
        capture_output=True,
        text=True,
    )
    return cert, key


def main() -> None:
    global QA_DB_NAME

    port = int(os.environ.get("QA_E2E_PORT", "18443"))
    port_text = str(port)
    raw = Settings()
    QA_DB_NAME = _validate_isolation(raw)
    _ensure_database(raw)

    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings.dev"
    os.environ["DJANGO_DEBUG"] = "false"
    os.environ["DJANGO_ALLOWED_HOSTS"] = "127.0.0.1,localhost"
    os.environ["DJANGO_CSRF_TRUSTED_ORIGINS"] = (
        f"https://127.0.0.1:{port_text},https://localhost:{port_text}"
    )
    os.environ["TRUSTED_PROXY_IPS"] = ""

    import django

    django.setup()

    import django.utils.timezone as django_timezone
    from django.conf import settings
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application
    from django.db import connections
    from django.http import HttpRequest, HttpResponse
    from django.urls import path as url_path

    import accounts.middleware as auth_middleware
    import circulation.admin as circulation_admin
    import circulation.queries as circulation_queries
    import circulation.services as circulation_services
    import config.urls as app_urls
    import web.staff_accounts as staff_accounts
    from accounts.rate_limit import RateLimitConfig, ValkeyRateLimiter
    from config import logging as config_logging

    config_logging.configure_logging(str(settings.LOG_LEVEL))

    for setting_name, value in (
        ("ACCOUNTS_LOGIN_PAIR_LIMIT", 1000),
        ("ACCOUNTS_LOGIN_IP_LIMIT", 1000),
        ("ACCOUNTS_LOGIN_USERNAME_LIMIT", 1000),
        ("ACCOUNTS_REGISTRATION_IP_LIMIT", 1000),
        ("ACCOUNTS_RECOVERY_IP_LIMIT", 1000),
        ("ACCOUNTS_REDIS_TIMEOUT_SECONDS", 1.0),
    ):
        setattr(settings, setting_name, value)

    call_command("migrate", interactive=False, verbosity=0)
    # Dedicated QA database: reset it for deterministic pagination/audit counts.
    call_command("flush", interactive=False, verbosity=0)

    seed_file = Path(
        os.environ.get(
            "QA_E2E_SEED_FILE",
            str(PROJECT_ROOT / "test-results" / f"qa-e2e-seed-{port_text}.json"),
        )
    )
    seed_file.parent.mkdir(parents=True, exist_ok=True)
    seed_file.write_text(json.dumps(_seed(), ensure_ascii=False), encoding="utf-8")

    # Business-only clock (domain issue/overdue calculations) so auth sessions
    # stay on real time when the scenario moves to New Year's Eve.
    clock_state: dict[str, datetime] = {"now": datetime.fromisoformat("2026-12-17T12:00:00+05:00")}

    class _BusinessTimezone:
        def now(self) -> datetime:
            return clock_state["now"]

        def __getattr__(self, name: str) -> Any:
            return getattr(django_timezone, name)

    business_tz = _BusinessTimezone()
    circulation_services.timezone = business_tz
    circulation_queries.timezone = business_tz
    circulation_admin.timezone = business_tz
    staff_accounts.timezone = business_tz

    def _qa_boom(request: HttpRequest) -> HttpResponse:
        del request
        raise RuntimeError("qa harness deliberate 500")

    # Keep /__qa/ routes in a loopback-only harness URLConf; config/urls.py stays untouched.
    from types import ModuleType

    qa_urls = ModuleType("qa_e2e_harness_urls")
    qa_urls.urlpatterns = [  # type: ignore[attr-defined]
        url_path("__qa/boom/", _qa_boom),
        *app_urls.urlpatterns,
    ]
    for handler_name in ("handler400", "handler403", "handler404", "handler500"):
        handler = getattr(app_urls, handler_name, None)
        if handler is not None:
            setattr(qa_urls, handler_name, handler)
    sys.modules[qa_urls.__name__] = qa_urls
    settings.ROOT_URLCONF = qa_urls.__name__

    original_db_port = str(settings.DATABASES["default"]["PORT"])
    original_rate_limiter_getter = auth_middleware.get_rate_limiter
    broken_limiter = ValkeyRateLimiter(
        "redis://127.0.0.1:1/0",
        RateLimitConfig(redis_timeout_seconds=0.2, max_connections=2),
    )
    state = {"db_fault": False, "valkey_fault": False}

    def set_db_fault(enabled: bool) -> None:
        state["db_fault"] = enabled
        settings.DATABASES["default"]["PORT"] = "1" if enabled else original_db_port
        connections.close_all()

    def set_valkey_fault(enabled: bool) -> None:
        state["valkey_fault"] = enabled
        if enabled:
            auth_middleware.get_rate_limiter = lambda: broken_limiter  # type: ignore[assignment]
        else:
            auth_middleware.get_rate_limiter = original_rate_limiter_getter

    def _json_response(start_response: Any, status: str, payload: Any) -> list[bytes]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        start_response(
            status,
            [
                ("Content-Type", "application/json; charset=utf-8"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
            ],
        )
        return [body]

    django_app = StaticFilesHandler(get_wsgi_application())

    def qa_app(environ: Any, start_response: Any) -> Any:
        path = str(environ.get("PATH_INFO", ""))
        if path not in {"/__qa/clock", "/__qa/faults/db", "/__qa/faults/valkey"}:
            return django_app(environ, start_response)
        query = parse_qs(str(environ.get("QUERY_STRING", "")))

        def flag(name: str = "enabled") -> bool:
            return str(query.get(name, ["0"])[0]).lower() in {"1", "true", "on", "yes"}

        if path == "/__qa/clock":
            raw_iso = query.get("iso", [None])[0]
            if raw_iso is not None:
                try:
                    parsed = datetime.fromisoformat(raw_iso)
                except ValueError:
                    return _json_response(
                        start_response, "400 Bad Request", {"detail": "invalid iso"}
                    )
                if parsed.tzinfo is None or parsed.utcoffset() is None:
                    return _json_response(
                        start_response, "400 Bad Request", {"detail": "timezone required"}
                    )
                clock_state["now"] = parsed
            return _json_response(
                start_response,
                "200 OK",
                {"now": clock_state["now"].isoformat()},
            )
        if path == "/__qa/faults/db":
            set_db_fault(flag())
            return _json_response(start_response, "200 OK", {"db_fault": state["db_fault"]})
        if path == "/__qa/faults/valkey":
            set_valkey_fault(flag())
            return _json_response(
                start_response,
                "200 OK",
                {"valkey_fault": state["valkey_fault"]},
            )
        return _json_response(start_response, "404 Not Found", {"detail": "unknown"})

    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

    class _ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True

    class _QuietHandler(WSGIRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    cert, key = _generate_certificate()
    server = make_server(
        "127.0.0.1",
        port,
        qa_app,
        server_class=_ThreadingWSGIServer,
        handler_class=_QuietHandler,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile=str(cert), keyfile=str(key))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    print(f"QA E2E server listening on https://127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever()
    finally:
        broken_limiter.close()


if __name__ == "__main__":
    main()
