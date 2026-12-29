from __future__ import annotations

import math
import multiprocessing
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, cast
from uuid import uuid4

import pytest
from django.contrib.auth.hashers import Argon2PasswordHasher
from django.test import Client
from django.test.utils import override_settings
from redis import Redis
from redis.exceptions import ResponseError

from accounts.cookies import ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME
from accounts.models import RefreshSession, User, UserRole
from accounts.rate_limit import RateLimitConfig, ValkeyRateLimiter
from audit.models import AuditEvent
from tests.qa.accounts.helpers import (
    QA_STRONG_PASSWORD,
    configure_http_auth,
    fetch_csrf,
    make_qa_user,
    registration_data,
    secure_client,
)
from tests.qa.accounts.rate_worker import multiprocess_rate_worker

pytestmark = pytest.mark.integration


def _unique_ip() -> str:
    value = uuid4().int
    return f"10.{(value >> 16) & 255}.{(value >> 8) & 255}.{value & 255}"


def _unique_username(prefix: str = "qa_rate") -> str:
    return f"{prefix}_{uuid4().hex}"


def _raw_valkey(settings: Any) -> Any:
    return Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        str(settings.VALKEY_URL),
        protocol=2,
        decode_responses=False,
    )


def _cleanup_login_keys(
    client: Any,
    *,
    ip: str,
    usernames: list[str],
    pair_ips: list[str] | None = None,
) -> None:
    keys: list[str] = [f"rate:login:ip:{ip}"]
    for candidate_ip in pair_ips or []:
        keys.append(f"rate:login:ip:{candidate_ip}")
    for username in usernames:
        normalized = username.strip().lower()
        keys.append(f"rate:login:username:{normalized}")
        for candidate_ip in [ip, *(pair_ips or [])]:
            keys.append(f"rate:login:pair:{candidate_ip}:{normalized}")
    client.delete(*keys)


def _cleanup_registration_key(client: Any, *, ip: str) -> None:
    client.delete(f"rate:registration:ip:{ip}")


def _ceil_retry_after_from_pttl(client: Any, key: str) -> int:
    pttl = int(client.pttl(key))
    assert pttl > 0, (key, pttl)
    return math.ceil(pttl / 1000)


def _assert_public_catalog_available() -> None:
    with override_settings(ROOT_URLCONF="tests.feat02.urls"):
        response = secure_client().get("/catalog/", secure=True)
    assert response.status_code == 200


def _login_existing_session(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    username: str,
    password: str = QA_STRONG_PASSWORD,
) -> tuple[Client, ValkeyRateLimiter, str]:
    real_limiter = ValkeyRateLimiter(
        str(settings.VALKEY_URL),
        RateLimitConfig(redis_timeout_seconds=1.0),
    )
    configure_http_auth(settings, monkeypatch, limiter=real_limiter)
    client = secure_client()
    ip = _unique_ip()
    token = fetch_csrf(client)
    response = client.post(
        "/auth/login/",
        {
            "username": username,
            "password": password,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
        REMOTE_ADDR=ip,
    )
    assert response.status_code == 302
    assert ACCESS_COOKIE_NAME in response.cookies
    assert REFRESH_COOKIE_NAME in response.cookies
    return client, real_limiter, ip


def test_adr0010_production_rate_limit_defaults() -> None:
    config = RateLimitConfig()
    assert config.login_pair_limit == 5
    assert config.login_pair_window_seconds == 15 * 60
    assert config.login_ip_limit == 20
    assert config.login_ip_window_seconds == 15 * 60
    assert config.login_username_limit == 15
    assert config.login_username_window_seconds == 15 * 60
    assert config.registration_ip_limit == 3
    assert config.registration_ip_window_seconds == 60 * 60
    assert config.recovery_ip_limit == 5
    assert config.recovery_ip_window_seconds == 15 * 60


@pytest.mark.django_db
def test_real_valkey_limiter_all_scopes_and_retry_after_ceil(settings: Any) -> None:
    raw = _raw_valkey(settings)
    config = RateLimitConfig(
        login_pair_limit=2,
        login_pair_window_seconds=60,
        login_ip_limit=3,
        login_ip_window_seconds=120,
        login_username_limit=4,
        login_username_window_seconds=180,
        registration_ip_limit=2,
        registration_ip_window_seconds=240,
    )
    limiter = ValkeyRateLimiter(str(settings.VALKEY_URL), config)
    ip_one = _unique_ip()
    ip_two = _unique_ip()
    ip_three = _unique_ip()
    reg_ip = _unique_ip()
    user_a = _unique_username("qa_scope_a")
    user_b = _unique_username("qa_scope_b")
    all_ip = _unique_ip()
    all_user = _unique_username("qa_scope_all")
    all_limiter = ValkeyRateLimiter(
        str(settings.VALKEY_URL),
        RateLimitConfig(
            login_pair_limit=1,
            login_pair_window_seconds=61,
            login_ip_limit=1,
            login_ip_window_seconds=122,
            login_username_limit=1,
            login_username_window_seconds=183,
        ),
    )
    try:
        # IP+user pair limit 2/60s.
        assert limiter.hit_login(ip=ip_one, username=user_a).allowed is True
        assert limiter.hit_login(ip=ip_one, username=user_a).allowed is True
        pair_denied = limiter.hit_login(ip=ip_one, username=user_a)
        assert pair_denied.allowed is False
        pair_retry = _ceil_retry_after_from_pttl(
            raw,
            f"rate:login:pair:{ip_one}:{user_a.lower()}",
        )
        assert pair_denied.retry_after_seconds == pair_retry

        # IP limit 3/120s (already 3 attempts on ip_one, next distinct user).
        assert limiter.hit_login(ip=ip_one, username=user_b).allowed is False
        ip_denied = limiter.hit_login(ip=ip_one, username=user_b)
        assert ip_denied.allowed is False
        ip_retry = _ceil_retry_after_from_pttl(raw, f"rate:login:ip:{ip_one}")
        assert ip_denied.retry_after_seconds == ip_retry

        # Username limit 4/180s across distinct IPs (user_a already had 3).
        assert limiter.hit_login(ip=ip_two, username=user_a).allowed is True
        assert limiter.hit_login(ip=ip_three, username=user_a).allowed is False
        username_denied = limiter.hit_login(ip=ip_three, username=user_a)
        assert username_denied.allowed is False
        username_retry = _ceil_retry_after_from_pttl(
            raw,
            f"rate:login:username:{user_a.lower()}",
        )
        assert username_denied.retry_after_seconds == username_retry

        # Registration limit 2/240s per IP.
        assert limiter.hit_registration(ip=reg_ip).allowed is True
        assert limiter.hit_registration(ip=reg_ip).allowed is True
        register_denied = limiter.hit_registration(ip=reg_ip)
        assert register_denied.allowed is False
        register_retry = _ceil_retry_after_from_pttl(raw, f"rate:registration:ip:{reg_ip}")
        assert register_denied.retry_after_seconds == register_retry

        # When several scopes deny at once, Retry-After is ceil(max(remaining_ttl)).
        assert all_limiter.hit_login(ip=all_ip, username=all_user).allowed is True
        multi_denied = all_limiter.hit_login(ip=all_ip, username=all_user)
        assert multi_denied.allowed is False
        pttls = [
            int(raw.pttl(f"rate:login:pair:{all_ip}:{all_user.lower()}")),
            int(raw.pttl(f"rate:login:ip:{all_ip}")),
            int(raw.pttl(f"rate:login:username:{all_user.lower()}")),
        ]
        assert all(pttl > 0 for pttl in pttls)
        assert multi_denied.retry_after_seconds == math.ceil(max(pttls) / 1000)
    finally:
        _cleanup_login_keys(
            raw,
            ip=ip_one,
            usernames=[user_a, user_b],
            pair_ips=[ip_two, ip_three],
        )
        _cleanup_login_keys(
            raw,
            ip=all_ip,
            usernames=[all_user],
        )
        _cleanup_registration_key(raw, ip=reg_ip)
        raw.close()
        limiter.close()
        all_limiter.close()


@pytest.mark.django_db
def test_http_login_pair_limit_counts_before_argon2id_and_sets_retry_after(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = ValkeyRateLimiter(
        str(settings.VALKEY_URL),
        RateLimitConfig(redis_timeout_seconds=1.0),
    )
    configure_http_auth(settings, monkeypatch, limiter=limiter)
    username = _unique_username("qa_pair_limit")
    make_qa_user(username=username, password=QA_STRONG_PASSWORD)
    ip = _unique_ip()
    client = secure_client()
    token = fetch_csrf(client)
    raw = _raw_valkey(settings)

    verify_calls: list[str] = []
    original_verify = Argon2PasswordHasher.verify

    def tracked_verify(
        hasher: Argon2PasswordHasher,
        raw_password: str,
        encoded: str,
    ) -> bool:
        verify_calls.append(raw_password)
        return bool(original_verify(hasher, raw_password, encoded))

    monkeypatch.setattr(Argon2PasswordHasher, "verify", tracked_verify)
    try:
        for attempt in range(1, 6):
            response = client.post(
                "/auth/login/",
                {
                    "username": username,
                    "password": f"wrong-password-{attempt}-synthetic",
                    "csrfmiddlewaretoken": token,
                },
                secure=True,
                REMOTE_ADDR=ip,
            )
            assert response.status_code == 200
            assert len(verify_calls) == attempt
            assert RefreshSession.objects.count() == 0

        denied = client.post(
            "/auth/login/",
            {
                "username": username,
                "password": QA_STRONG_PASSWORD,
                "csrfmiddlewaretoken": token,
            },
            secure=True,
            REMOTE_ADDR=ip,
        )
        assert denied.status_code == 429
        # The 6th POST was rejected before Argon2id ran.
        assert len(verify_calls) == 5
        assert RefreshSession.objects.count() == 0
        assert ACCESS_COOKIE_NAME not in denied.cookies
        expected_retry = _ceil_retry_after_from_pttl(
            raw,
            f"rate:login:pair:{ip}:{username.lower()}",
        )
        assert denied["Retry-After"] == str(expected_retry)
    finally:
        _cleanup_login_keys(raw, ip=ip, usernames=[username])
        raw.close()
        limiter.close()


@pytest.mark.django_db
def test_http_login_ip_and_username_limits_and_retry_after(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = ValkeyRateLimiter(
        str(settings.VALKEY_URL),
        RateLimitConfig(redis_timeout_seconds=1.0),
    )
    configure_http_auth(settings, monkeypatch, limiter=limiter)
    raw = _raw_valkey(settings)
    client = secure_client()

    ip = _unique_ip()
    ip_usernames = [_unique_username(f"qa_ip_limit_{index}") for index in range(21)]
    username = _unique_username("qa_username_limit")
    username_ips = [_unique_ip() for _ in range(16)]
    try:
        for index, candidate_username in enumerate(ip_usernames[:20]):
            response = client.post(
                "/auth/login/",
                {
                    "username": candidate_username,
                    "password": "synthetic-wrong-password-value",
                },
                secure=True,
                REMOTE_ADDR=ip,
            )
            assert response.status_code == 200, index
        ip_denied = client.post(
            "/auth/login/",
            {
                "username": ip_usernames[20],
                "password": "synthetic-wrong-password-value",
            },
            secure=True,
            REMOTE_ADDR=ip,
        )
        assert ip_denied.status_code == 429
        expected_ip_retry = _ceil_retry_after_from_pttl(raw, f"rate:login:ip:{ip}")
        assert ip_denied["Retry-After"] == str(expected_ip_retry)

        for candidate_ip in username_ips[:15]:
            response = client.post(
                "/auth/login/",
                {
                    "username": username,
                    "password": "synthetic-wrong-password-value",
                },
                secure=True,
                REMOTE_ADDR=candidate_ip,
            )
            assert response.status_code == 200
        username_denied = client.post(
            "/auth/login/",
            {
                "username": username,
                "password": "synthetic-wrong-password-value",
            },
            secure=True,
            REMOTE_ADDR=username_ips[15],
        )
        assert username_denied.status_code == 429
        expected_username_retry = _ceil_retry_after_from_pttl(
            raw,
            f"rate:login:username:{username.lower()}",
        )
        assert username_denied["Retry-After"] == str(expected_username_retry)
    finally:
        _cleanup_login_keys(
            raw,
            ip=ip,
            usernames=ip_usernames,
        )
        _cleanup_login_keys(
            raw,
            ip=username_ips[15],
            usernames=[username],
            pair_ips=username_ips[:15],
        )
        raw.close()
        limiter.close()


@pytest.mark.django_db
def test_http_registration_limit_counts_invalid_csrf_and_rolled_back_attempts(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = ValkeyRateLimiter(
        str(settings.VALKEY_URL),
        RateLimitConfig(redis_timeout_seconds=1.0),
    )
    configure_http_auth(settings, monkeypatch, limiter=limiter)
    from audit.recorder import DjangoAuditRecorder

    original_record = DjangoAuditRecorder.record

    def failing_record(
        recorder: DjangoAuditRecorder,
        **kwargs: Any,
    ) -> AuditEvent:
        if kwargs.get("action") == "user.registered":
            raise RuntimeError("qa rollback audit failure")
        return original_record(recorder, **kwargs)

    ip = _unique_ip()
    client = secure_client(enforce_csrf_checks=True, raise_request_exception=False)
    raw = _raw_valkey(settings)
    users_before = User.objects.count()
    roles_before = UserRole.objects.count()
    events_before = AuditEvent.objects.count()
    try:
        # 1) Invalid CSRF POST spends one registration attempt without Argon2id/view.
        fetch_csrf(client, "/auth/register/")
        bad_csrf = client.post(
            "/auth/register/",
            registration_data(username=_unique_username("qa_reg_csrf")),
            secure=True,
            REMOTE_ADDR=ip,
        )
        assert bad_csrf.status_code == 403
        assert int(raw.get(f"rate:registration:ip:{ip}") or 0) == 1
        assert User.objects.count() == users_before

        # 2) Valid CSRF but audit failure rolls back the transaction; attempt still counts.
        rollback_username = _unique_username("qa_reg_rollback")
        token = fetch_csrf(client, "/auth/register/")
        with monkeypatch.context() as patch:
            patch.setattr(DjangoAuditRecorder, "record", failing_record)
            rolled_back = client.post(
                "/auth/register/",
                {
                    **registration_data(username=rollback_username),
                    "csrfmiddlewaretoken": token,
                },
                secure=True,
                REMOTE_ADDR=ip,
            )
        assert rolled_back.status_code == 500
        assert int(raw.get(f"rate:registration:ip:{ip}") or 0) == 2
        assert not User.objects.filter(username=rollback_username).exists()
        assert User.objects.count() == users_before
        assert UserRole.objects.count() == roles_before
        assert AuditEvent.objects.count() == events_before

        # 3) Form validation failure does not refund the consumed attempt.
        invalid_username = _unique_username("qa_reg_invalid")
        token = fetch_csrf(client, "/auth/register/")
        invalid = client.post(
            "/auth/register/",
            {
                **registration_data(
                    username=invalid_username,
                    password=QA_STRONG_PASSWORD,
                    confirm_password=f"{QA_STRONG_PASSWORD}-other",
                ),
                "csrfmiddlewaretoken": token,
            },
            secure=True,
            REMOTE_ADDR=ip,
        )
        assert invalid.status_code == 200
        assert int(raw.get(f"rate:registration:ip:{ip}") or 0) == 3
        assert not User.objects.filter(username=invalid_username).exists()

        # 4) Fourth registration POST is 429 before CSRF/view.
        token = fetch_csrf(client, "/auth/register/")
        denied = client.post(
            "/auth/register/",
            {
                **registration_data(username=_unique_username("qa_reg_denied")),
                "csrfmiddlewaretoken": token,
            },
            secure=True,
            REMOTE_ADDR=ip,
        )
        assert denied.status_code == 429
        assert int(raw.get(f"rate:registration:ip:{ip}") or 0) == 4
        assert User.objects.count() == users_before
        expected_retry = _ceil_retry_after_from_pttl(raw, f"rate:registration:ip:{ip}")
        assert denied["Retry-After"] == str(expected_retry)
    finally:
        _cleanup_registration_key(raw, ip=ip)
        raw.close()
        limiter.close()


def test_two_processes_with_barrier_share_limit_4_without_local_quota_cache(
    settings: Any,
) -> None:
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    results: Any = context.Queue()
    raw = _raw_valkey(settings)
    ip = _unique_ip()
    username = _unique_username("qa_mp")
    processes = [
        context.Process(
            target=multiprocess_rate_worker,
            args=(barrier, results, str(settings.VALKEY_URL), ip, username, 4),
        )
        for _ in range(2)
    ]
    try:
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=30.0)
            assert not process.is_alive(), "multiprocess worker hung"
            assert process.exitcode == 0
        collected: list[list[int]] = []
        for _ in range(2):
            raw_statuses: Any = results.get(timeout=5.0)
            assert isinstance(raw_statuses, list)
            statuses = cast(list[Any], raw_statuses)
            collected.append([int(status) for status in statuses])
        assert all(len(statuses) == 4 for statuses in collected)
        flat = [status for statuses in collected for status in statuses]
        assert flat.count(200) == 4
        assert flat.count(429) == 4
        assert set(flat) == {200, 429}
        assert int(raw.get(f"rate:login:pair:{ip}:{username.lower()}") or 0) == 8
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5.0)
        _cleanup_login_keys(raw, ip=ip, usernames=[username])
        raw.close()
        results.close()


def _pop_resp_command(buffer: bytes) -> tuple[list[bytes] | None, bytes]:
    if not buffer.startswith(b"*"):
        raise ValueError("expected RESP array")
    line_end = buffer.find(b"\r\n")
    if line_end < 0:
        return None, buffer
    count = int(buffer[1:line_end])
    position = line_end + 2
    args: list[bytes] = []
    for _ in range(count):
        if position >= len(buffer):
            return None, buffer
        if buffer[position : position + 1] != b"$":
            raise ValueError("expected RESP bulk string")
        length_end = buffer.find(b"\r\n", position)
        if length_end < 0:
            return None, buffer
        length = int(buffer[position + 1 : length_end])
        data_start = length_end + 2
        data_end = data_start + length
        if len(buffer) < data_end + 2:
            return None, buffer
        args.append(buffer[data_start:data_end])
        position = data_end + 2
    return args, buffer[position:]


@contextmanager
def _blackhole_tcp_server() -> Generator[tuple[int, Any]]:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(32)
    server.settimeout(0.05)
    port = int(server.getsockname()[1])
    stop = threading.Event()
    condition = threading.Condition()
    state = {"eval_count": 0}

    def handle(connection: socket.socket) -> None:
        buffer = b""
        try:
            connection.settimeout(0.05)
            while not stop.is_set():
                try:
                    chunk = connection.recv(4096)
                except TimeoutError:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buffer += chunk
                while buffer:
                    try:
                        command, remainder = _pop_resp_command(buffer)
                    except ValueError:
                        return
                    if command is None:
                        break
                    buffer = remainder
                    name = command[0].upper()
                    if name in {b"CLIENT", b"SELECT"}:
                        connection.sendall(b"+OK\r\n")
                    elif name == b"PING":
                        connection.sendall(b"+PONG\r\n")
                    elif name == b"EVAL":
                        with condition:
                            state["eval_count"] += 1
                            condition.notify_all()
                        # Deliberately do not reply: the client must time out.
        finally:
            connection.close()

    def serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = server.accept()
            except TimeoutError, OSError:
                continue
            threading.Thread(target=handle, args=(connection,), daemon=True).start()

    server_thread = threading.Thread(target=serve, daemon=True)
    server_thread.start()

    def wait_for_eval_count(expected: int, timeout: float = 3.0) -> None:
        with condition:
            condition.wait_for(lambda: state["eval_count"] >= expected, timeout=timeout)

    try:
        yield port, {"state": state, "condition": condition, "wait": wait_for_eval_count}
    finally:
        stop.set()
        server.close()
        server_thread.join(timeout=2.0)


@pytest.mark.django_db
def test_valkey_down_fails_closed_and_keeps_sessions_and_catalog_working(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = _unique_username("qa_down")
    make_qa_user(username=username, password=QA_STRONG_PASSWORD)
    raw = _raw_valkey(settings)
    session_client, real_limiter, login_ip = _login_existing_session(
        settings,
        monkeypatch,
        username=username,
    )
    broken = ValkeyRateLimiter(
        "redis://127.0.0.1:1/0",
        RateLimitConfig(redis_timeout_seconds=0.2, max_connections=2),
    )
    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: broken)
    sessions_before = RefreshSession.objects.count()
    users_before = User.objects.count()
    roles_before = UserRole.objects.count()
    events_before = AuditEvent.objects.count()
    try:
        login_client = secure_client()
        failed_login = login_client.post(
            "/auth/login/",
            {"username": username, "password": QA_STRONG_PASSWORD},
            secure=True,
        )
        assert failed_login.status_code == 503
        assert QA_STRONG_PASSWORD not in failed_login.content.decode()
        assert REFRESH_COOKIE_NAME not in failed_login.cookies
        assert RefreshSession.objects.count() == sessions_before

        failed_registration = login_client.post(
            "/auth/register/",
            registration_data(username=_unique_username("qa_down_reg")),
            secure=True,
        )
        assert failed_registration.status_code == 503
        assert registration_data()["password"] not in failed_registration.content.decode()
        assert User.objects.count() == users_before
        assert UserRole.objects.count() == roles_before
        assert AuditEvent.objects.count() == events_before

        # Existing JWT session and public catalog do not depend on Valkey.
        assert session_client.get("/account/", secure=True).status_code == 200
        _assert_public_catalog_available()
    finally:
        broken.close()
        real_limiter.close()
        _cleanup_login_keys(raw, ip=login_ip, usernames=[username])
        raw.close()


@pytest.mark.django_db
def test_valkey_timeout_fails_closed_without_lua_retry_and_sessions_still_work(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = _unique_username("qa_timeout")
    make_qa_user(username=username, password=QA_STRONG_PASSWORD)
    raw = _raw_valkey(settings)
    session_client, real_limiter, login_ip = _login_existing_session(
        settings,
        monkeypatch,
        username=username,
    )
    sessions_before = RefreshSession.objects.count()
    users_before = User.objects.count()
    events_before = AuditEvent.objects.count()
    with _blackhole_tcp_server() as (port, server_state):
        limiter = ValkeyRateLimiter(
            f"redis://127.0.0.1:{port}/0",
            RateLimitConfig(redis_timeout_seconds=0.2, max_connections=2),
        )
        monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: limiter)
        try:
            start = time.monotonic()
            client = secure_client()
            failed_login = client.post(
                "/auth/login/",
                {"username": username, "password": QA_STRONG_PASSWORD},
                secure=True,
            )
            failed_registration = client.post(
                "/auth/register/",
                registration_data(username=_unique_username("qa_timeout_reg")),
                secure=True,
            )
            elapsed = time.monotonic() - start
            assert failed_login.status_code == 503
            assert failed_registration.status_code == 503
            assert elapsed < 3.0
            assert sessions_before == RefreshSession.objects.count()
            assert User.objects.count() == users_before
            assert AuditEvent.objects.count() == events_before
            server_state["wait"](2)
            with server_state["condition"]:
                eval_count = int(server_state["state"]["eval_count"])
            assert eval_count == 2

            assert session_client.get("/account/", secure=True).status_code == 200
            _assert_public_catalog_available()
        finally:
            limiter.close()
            real_limiter.close()
            _cleanup_login_keys(raw, ip=login_ip, usernames=[username])
            raw.close()


@pytest.mark.serial
@pytest.mark.django_db
def test_valkey_oom_noeviction_fails_closed_without_lua_retry_and_sessions_work(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = _unique_username("qa_oom")
    make_qa_user(username=username, password=QA_STRONG_PASSWORD)
    raw = _raw_valkey(settings)
    session_client, real_limiter, login_ip = _login_existing_session(
        settings,
        monkeypatch,
        username=username,
    )
    original_policy = str(raw.config_get("maxmemory-policy")["maxmemory-policy"])
    original_maxmemory = str(raw.config_get("maxmemory")["maxmemory"])
    sessions_before = RefreshSession.objects.count()
    users_before = User.objects.count()
    events_before = AuditEvent.objects.count()
    limiter = ValkeyRateLimiter(
        str(settings.VALKEY_URL),
        RateLimitConfig(redis_timeout_seconds=0.5, max_connections=2),
    )

    def eval_stats() -> tuple[int, int]:
        info: dict[str, Any] = raw.info("commandstats")
        stats_raw: Any = info.get("cmdstat_eval", {})
        if not isinstance(stats_raw, dict):
            return (0, 0)
        stats = cast(dict[str, Any], stats_raw)
        return int(stats.get("calls", 0)), int(stats.get("failed_calls", 0))

    try:
        raw.config_set("maxmemory-policy", "noeviction")
        raw.config_set("maxmemory", "1")
        with pytest.raises(ResponseError):
            raw.set("qa:oom:probe", "x")

        monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: limiter)
        client = secure_client()
        before_login = eval_stats()
        failed_login = client.post(
            "/auth/login/",
            {"username": username, "password": QA_STRONG_PASSWORD},
            secure=True,
        )
        after_login = eval_stats()
        assert failed_login.status_code == 503
        assert after_login[0] - before_login[0] == 1
        assert after_login[1] - before_login[1] == 1

        before_registration = eval_stats()
        failed_registration = client.post(
            "/auth/register/",
            registration_data(username=_unique_username("qa_oom_reg")),
            secure=True,
        )
        after_registration = eval_stats()
        assert failed_registration.status_code == 503
        assert after_registration[0] - before_registration[0] == 1
        assert after_registration[1] - before_registration[1] == 1

        assert RefreshSession.objects.count() == sessions_before
        assert User.objects.count() == users_before
        assert AuditEvent.objects.count() == events_before
        assert session_client.get("/account/", secure=True).status_code == 200
        _assert_public_catalog_available()
    finally:
        raw.config_set("maxmemory", original_maxmemory)
        raw.config_set("maxmemory-policy", original_policy)
        limiter.close()
        real_limiter.close()
        _cleanup_login_keys(raw, ip=login_ip, usernames=[username])
        raw.close()
