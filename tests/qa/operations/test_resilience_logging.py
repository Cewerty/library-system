"""Independent QA checks for operations, resilience and structured logging."""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

import pytest
import structlog
from django.contrib.sessions.models import Session
from django.db import OperationalError, connections, transaction
from django.test import Client
from redis import Redis

from accounts.cookies import ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME
from accounts.models import RefreshSession, User, UserRole
from accounts.rate_limit import RateLimitConfig, ValkeyRateLimiter
from accounts.services import DjangoUserAccessService, register_user
from audit.models import AuditEvent
from audit.recorder import DjangoAuditRecorder
from config import logging as config_logging
from tests.qa.accounts.helpers import (
    QA_REGISTRATION_PASSWORD,
    QA_STRONG_PASSWORD,
    configure_http_auth,
    fetch_csrf,
    make_qa_user,
    registration_data,
    secure_client,
)

pytestmark = pytest.mark.integration


@contextlib.contextmanager
def _blackhole_postgres() -> Generator[tuple[int, threading.Event]]:
    """TCP server that accepts connections but never speaks PostgreSQL."""

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    server.settimeout(0.05)
    port = int(server.getsockname()[1])
    stop = threading.Event()
    held: list[socket.socket] = []

    def serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = server.accept()
            except TimeoutError, OSError:
                continue
            held.append(connection)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield port, stop
    finally:
        stop.set()
        server.close()
        for connection in held:
            with contextlib.suppress(OSError):
                connection.close()
        thread.join(timeout=2.0)


_EVENT_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")
_REQUEST_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[47][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_REQUIRED_CONTRACT_FIELDS = (
    "event",
    "component",
    "operation",
    "outcome",
    "timestamp",
    "environment",
    "release",
)


def _json_log_records(output: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parsed: Any = json.loads(stripped)
        assert isinstance(parsed, dict)
        records.append(
            {str(key): value for key, value in cast(dict[object, object], parsed).items()}
        )
    return records


def _assert_log_contract(record: dict[str, Any]) -> None:
    for field in _REQUIRED_CONTRACT_FIELDS:
        value = record.get(field)
        assert isinstance(value, str) and value.strip(), (field, record)
    event = record["event"]
    assert isinstance(event, str) and _EVENT_RE.fullmatch(event), record
    timestamp = record["timestamp"]
    assert (
        isinstance(timestamp, str)
        and datetime.fromisoformat(timestamp.replace("Z", "+00:00")).tzinfo
    ), record
    level = record.get("level")
    assert level in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}, record
    if "elapsed_ms" in record:
        elapsed = record["elapsed_ms"]
        assert isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool), record
        assert elapsed >= 0, record
    if "request_id" in record:
        request_id = record["request_id"]
        assert isinstance(request_id, str) and _REQUEST_ID_RE.fullmatch(request_id), record


def test_bad_or_missing_required_environment_fails_fast_in_subprocess() -> None:
    script = "from config.env import Settings; Settings(_env_file=None)"
    base_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("DJANGO_", "JWT_", "POSTGRES_", "VALKEY_", "TRUSTED_PROXY"))
    }
    missing = subprocess.run(
        [sys.executable, "-c", script],
        cwd=os.getcwd(),
        env=base_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert missing.returncode != 0
    assert "ValidationError" in (missing.stderr + missing.stdout)

    invalid = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os; os.environ['POSTGRES_PORT']='not-a-port'; "
            "from config.env import Settings; Settings(_env_file=None)",
        ],
        cwd=os.getcwd(),
        env={
            **base_env,
            "DJANGO_SECRET_KEY": "x" * 60,
            "JWT_SECRET_KEY": "y" * 40,
            "DJANGO_ALLOWED_HOSTS": "localhost",
            "POSTGRES_DB": "library_dev",
            "POSTGRES_USER": "library",
            "POSTGRES_PASSWORD": "test-only-password",
            "VALKEY_URL": "redis://127.0.0.1:6379/0",
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert invalid.returncode != 0
    assert "ValidationError" in (invalid.stderr + invalid.stdout)

    bad_import = subprocess.run(
        [sys.executable, "-c", "import config.settings.base"],
        cwd=os.getcwd(),
        env={**base_env, "VALKEY_URL": "http://not-redis"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert bad_import.returncode != 0
    assert "VALKEY_URL must start with redis:// or rediss://" in (
        bad_import.stderr + bad_import.stdout
    )


@pytest.mark.django_db
def test_structlog_json_stdout_has_correlation_id_linked_to_audit_and_no_secrets(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    django_capture_on_commit_callbacks: Any,
) -> None:
    configure_http_auth(settings, monkeypatch)
    config_logging.configure_logging("INFO")
    raw = Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        str(settings.VALKEY_URL),
        protocol=2,
        decode_responses=False,
    )
    ip = f"10.{(uuid4().int >> 16) & 255}.{(uuid4().int >> 8) & 255}.{uuid4().int & 255}"
    username = f"qa_log_{uuid4().hex[:10]}"
    correlation_id = str(uuid4())
    password = "qa-logging-secret-password-2026"
    secret_jwt = ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxIn0", "signature-marker-secret"])
    secret_code = "00123456"
    spoofed_request_id = str(uuid4())
    token: Any = None
    try:
        client = secure_client()
        csrf = fetch_csrf(client, "/auth/register/")
        with django_capture_on_commit_callbacks(execute=True):
            register = client.post(
                "/auth/register/",
                {
                    **registration_data(
                        username=username,
                        password=password,
                        confirm_password=password,
                    ),
                    "csrfmiddlewaretoken": csrf,
                },
                secure=True,
                REMOTE_ADDR=ip,
                HTTP_X_CORRELATION_ID=correlation_id,
                HTTP_X_REQUEST_ID=spoofed_request_id,
                HTTP_AUTHORIZATION=f"Bearer {secret_jwt}",
                HTTP_COOKIE=f"__Host-library_access={secret_jwt}; custom=cookie-marker",
            )
        assert register.status_code == 302
        assert register["X-Correlation-ID"] == correlation_id
        assert register["X-Request-ID"] != spoofed_request_id
        assert _REQUEST_ID_RE.fullmatch(register["X-Request-ID"])
        event = AuditEvent.objects.get(action="user.registered", entity_id__isnull=False)
        assert str(event.correlation_id) == correlation_id

        # Login performs a second mutation-free request that issues JWT cookies.
        login_token = fetch_csrf(client, "/auth/login/")
        with django_capture_on_commit_callbacks(execute=True):
            login = client.post(
                "/auth/login/",
                {
                    "username": username,
                    "password": password,
                    "csrfmiddlewaretoken": login_token,
                },
                secure=True,
                REMOTE_ADDR=ip,
                HTTP_X_CORRELATION_ID=correlation_id,
                HTTP_AUTHORIZATION=f"Bearer {secret_jwt}",
            )
        assert login.status_code == 302
        assert ACCESS_COOKIE_NAME in login.cookies
        assert REFRESH_COOKIE_NAME in login.cookies
        access_token = login.cookies[ACCESS_COOKIE_NAME].value
        refresh_token = login.cookies[REFRESH_COOKIE_NAME].value

        # Also exercise the log sanitizer directly with representative secrets.
        token = config_logging.set_correlation_id(str(uuid4()))
        structlog.get_logger("qa.sensitive").info(
            "sensitive.probe",
            password=password,
            access_token=secret_jwt,
            cookie=f"__Secure-library_refresh={refresh_token}",
            recovery_code=secret_code,
            headers={"Authorization": f"Bearer {secret_jwt}", "Cookie": "session=abc"},
        )

        captured = capsys.readouterr()
        records = _json_log_records(captured.out)
        assert any(record.get("event") == "request_finished" for record in records)
        audit_records = [record for record in records if record.get("event") == "audit.event"]
        assert audit_records
        assert any(
            record.get("correlation_id") == correlation_id
            and record.get("action") == "user.registered"
            and record.get("component") == "audit"
            and record.get("operation") == "record_audit_event"
            and record.get("outcome") == "success"
            for record in audit_records
        )
        register_requests = [
            record
            for record in records
            if record.get("event") == "request_finished"
            and record.get("correlation_id") == correlation_id
            and record.get("path") == "/auth/register/"
        ]
        assert len(register_requests) == 1
        register_log = register_requests[0]
        assert register_log["component"] == "web"
        assert register_log["operation"] == "http_request"
        assert register_log["outcome"] == "success"
        assert register_log["status_code"] == 302
        assert register_log["request_id"] == register["X-Request-ID"]
        assert register_log["level"] == "INFO"
        for record in records:
            _assert_log_contract(record)
            if record.get("event") in {
                "request_finished",
                "audit.event",
                "sensitive.probe",
            }:
                assert record.get("correlation_id"), record
        output = captured.out
        for marker in (
            password,
            secret_jwt,
            access_token,
            refresh_token,
            secret_code,
            "Bearer",
            "Authorization",
            "cookie-marker",
            "__Host-library_access",
            "__Secure-library_refresh",
        ):
            assert marker not in output, marker
        probe_records = [record for record in records if record.get("event") == "sensitive.probe"]
        assert len(probe_records) == 1
        assert "password" not in probe_records[0]
        assert "access_token" not in probe_records[0]
        assert "cookie" not in probe_records[0]
        assert "recovery_code" not in probe_records[0]
    finally:
        if token is not None:
            config_logging.reset_correlation_id(token)
        client_del = Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
            str(settings.VALKEY_URL),
            protocol=2,
            decode_responses=False,
        )
        normalized = username.lower()
        client_del.delete(
            f"rate:registration:ip:{ip}",
            f"rate:login:ip:{ip}",
            f"rate:login:username:{normalized}",
            f"rate:login:pair:{ip}:{normalized}",
        )
        client_del.close()
        raw.close()


@pytest.mark.django_db
def test_audit_operational_log_is_not_emitted_for_rolled_back_transaction(
    settings: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del settings
    config_logging.configure_logging("INFO")
    capsys.readouterr()
    correlation_id = uuid4()
    recorder = DjangoAuditRecorder()
    with pytest.raises(RuntimeError, match="force rollback"), transaction.atomic():
        recorder.record(
            actor=None,
            action="user.registered",
            entity_type="user",
            entity_id=999_999,
            correlation_id=correlation_id,
            payload={},
        )
        raise RuntimeError("force rollback")
    captured = capsys.readouterr()
    records = _json_log_records(captured.out)
    assert not any(record.get("event") == "audit.event" for record in records)
    assert not AuditEvent.objects.filter(correlation_id=correlation_id).exists()


@pytest.mark.django_db
def test_readyz_returns_503_with_short_timeout_when_postgresql_is_unreachable_and_data_survives(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_http_auth(settings, monkeypatch)
    reader = make_qa_user(username=f"qa_ready_{uuid4().hex[:8]}", password=QA_STRONG_PASSWORD)
    user_pk = int(reader.pk)

    client = Client()
    assert client.get("/healthz").status_code == 200
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ok"}

    db_settings = settings.DATABASES["default"]
    original_options = dict(db_settings.get("OPTIONS", {}))
    real_connections = connections
    with _blackhole_postgres() as (blackhole_port, _stop):
        failed_settings = dict(db_settings)
        failed_settings["PORT"] = str(blackhole_port)
        failed_settings["OPTIONS"] = {**original_options, "connect_timeout": 1}
        wrapper_type: Any = type(connections["default"])
        failed_connection: Any = wrapper_type(failed_settings, "qa_blackhole")

        class _FailedConnections:
            def __getitem__(self, alias: str) -> Any:
                assert alias == "default"
                return failed_connection

        try:
            monkeypatch.setattr("config.views.connections", _FailedConnections())
            started = time.monotonic()
            response = client.get("/healthz")
            assert response.status_code == 200
            assert response.json() == {"status": "ok"}
            ready_fail = client.get("/readyz")
            elapsed = time.monotonic() - started
            assert ready_fail.status_code == 503
            assert ready_fail.json() == {"status": "unavailable"}
            assert elapsed < 3.0
            body = ready_fail.content.decode()
            assert "Traceback" not in body
            assert "0000" not in body
        finally:
            with contextlib.suppress(Exception):
                failed_connection.close()
            monkeypatch.setattr("config.views.connections", real_connections)
            db_settings["OPTIONS"] = original_options

    # Existing committed data is intact and normal service resumes after recovery.
    assert User.objects.filter(pk=user_pk).exists()
    assert UserRole.objects.filter(pk=user_pk).exists()
    assert client.get("/readyz").status_code == 200
    login_client = secure_client()
    login_token = fetch_csrf(login_client, "/auth/login/")
    login = login_client.post(
        "/auth/login/",
        {
            "username": reader.username,
            "password": QA_STRONG_PASSWORD,
            "csrfmiddlewaretoken": login_token,
        },
        secure=True,
    )
    assert login.status_code == 302
    assert login_client.get("/account/", secure=True).status_code == 200


@pytest.mark.django_db
def test_valkey_outage_fails_closed_for_auth_while_health_ready_and_catalog_stay_green(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_http_auth(settings, monkeypatch)
    existing = make_qa_user(
        username=f"qa_valkey_existing_{uuid4().hex[:8]}",
        password=QA_STRONG_PASSWORD,
    )
    admin = make_qa_user(
        username=f"qa_valkey_admin_{uuid4().hex[:8]}",
        password=QA_STRONG_PASSWORD,
        role=UserRole.Role.ADMIN.value,
        is_staff=True,
    )
    DjangoUserAccessService().assign_role(
        admin, int(admin.pk), UserRole.Role.ADMIN.value, correlation_id=uuid4()
    )
    # Existing JWT and Admin sessions continue to work during a Valkey outage.
    jwt_client = secure_client(enforce_csrf_checks=True)
    token = fetch_csrf(jwt_client, "/auth/login/")
    assert (
        jwt_client.post(
            "/auth/login/",
            {
                "username": existing.username,
                "password": QA_STRONG_PASSWORD,
                "csrfmiddlewaretoken": token,
            },
            secure=True,
        ).status_code
        == 302
    )
    admin_client = secure_client(enforce_csrf_checks=True)
    admin_token = fetch_csrf(admin_client, "/admin/login/")
    assert (
        admin_client.post(
            "/admin/login/",
            {
                "username": admin.username,
                "password": QA_STRONG_PASSWORD,
                "csrfmiddlewaretoken": admin_token,
            },
            secure=True,
        ).status_code
        == 302
    )

    broken_limiter = ValkeyRateLimiter(
        "redis://127.0.0.1:1/0",
        RateLimitConfig(redis_timeout_seconds=0.2, max_connections=2),
    )
    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: broken_limiter)
    try:
        public = Client()
        assert public.get("/healthz").status_code == 200
        assert public.get("/readyz").status_code == 200
        catalog = public.get("/catalog/")
        assert catalog.status_code == 200
        assert "Каталог книг" in catalog.content.decode()

        users_before = User.objects.count()
        roles_before = UserRole.objects.count()
        sessions_before = RefreshSession.objects.count()
        admin_sessions_before = Session.objects.count()

        login = public.post(
            "/auth/login/",
            {"username": existing.username, "password": QA_STRONG_PASSWORD},
            secure=True,
        )
        assert login.status_code == 503
        assert "Сервис временно недоступен. Попробуйте ещё раз." in login.content.decode()
        assert ACCESS_COOKIE_NAME not in login.cookies
        assert RefreshSession.objects.count() == sessions_before

        htmx_login = public.post(
            "/auth/login/",
            {"username": existing.username, "password": QA_STRONG_PASSWORD},
            secure=True,
            HTTP_HX_REQUEST="true",
        )
        assert htmx_login.status_code == 503
        htmx_html = htmx_login.content.decode()
        assert 'id="login-form-region"' in htmx_html
        assert "Сервис временно недоступен. Попробуйте ещё раз." in htmx_html
        assert "Traceback" not in htmx_html
        assert RefreshSession.objects.count() == sessions_before

        registration = public.post(
            "/auth/register/",
            registration_data(
                username=f"qa_valkey_reg_{uuid4().hex[:8]}",
                password=QA_REGISTRATION_PASSWORD,
                confirm_password=QA_REGISTRATION_PASSWORD,
            ),
            secure=True,
        )
        assert registration.status_code == 503
        assert User.objects.count() == users_before
        assert UserRole.objects.count() == roles_before

        admin_login = public.post(
            "/admin/login/",
            {"username": admin.username, "password": QA_STRONG_PASSWORD},
            secure=True,
        )
        assert admin_login.status_code == 503
        assert "__Secure-library_admin_session" not in admin_login.cookies
        assert Session.objects.count() == admin_sessions_before

        assert jwt_client.get("/account/", secure=True).status_code == 200
        assert admin_client.get("/admin/", secure=True).status_code == 200
    finally:
        broken_limiter.close()


@pytest.mark.serial
@pytest.mark.django_db(transaction=True)
def test_committed_data_survives_new_application_process_and_restart() -> None:
    username = f"qa_restart_{uuid4().hex[:10]}"
    register_user(
        username=username,
        first_name="Restart",
        last_name="Reader",
        faculty="QA",
        group="QA-1",
        password=QA_STRONG_PASSWORD,
        correlation_id=uuid4(),
    )
    connections.close_all()
    check = (
        "import os, django; "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.test'); "
        "django.setup(); "
        "from accounts.models import User; "
        "from audit.models import AuditEvent; "
        f"user = User.objects.get(username={username!r}); "
        "events = AuditEvent.objects.filter(entity_id=user.pk, action='user.registered'); "
        "assert events.count() == 1; "
        "print('RESTART_OK')"
    )
    result = subprocess.run(
        [sys.executable, "-c", check],
        cwd=os.getcwd(),
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "RESTART_OK" in result.stdout
    fresh = Client()
    assert fresh.get("/readyz").status_code == 200
    assert User.objects.filter(username=username).count() == 1


@pytest.mark.django_db(transaction=True)
def test_connection_loss_around_commit_does_not_auto_retry_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = f"qa_commit_retry_{uuid4().hex[:10]}"
    connection = connections["default"]
    original_commit = connection.commit
    commit_calls = 0

    def flaky_commit() -> None:
        nonlocal commit_calls
        commit_calls += 1
        original_commit()
        if commit_calls == 1:
            raise OperationalError("connection lost right after commit")

    monkeypatch.setattr(connection, "commit", flaky_commit)
    with pytest.raises(OperationalError):
        register_user(
            username=username,
            first_name="Commit",
            last_name="Retry",
            faculty="QA",
            group="QA-1",
            password=QA_STRONG_PASSWORD,
            correlation_id=uuid4(),
        )
    assert commit_calls == 1
    # The mutation committed once and was not replayed automatically.
    assert User.objects.filter(username=username).count() == 1
    assert (
        AuditEvent.objects.filter(
            action="user.registered", entity_id=User.objects.get(username=username).pk
        ).count()
        == 1
    )
