from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import jwt
import pytest
from django.utils import timezone

from accounts.cookies import (
    ACCESS_COOKIE_NAME,
    ACCESS_COOKIE_PATH,
    REFRESH_COOKIE_NAME,
    REFRESH_COOKIE_PATH,
)
from accounts.errors import InvalidTokenError, RefreshReplayError
from accounts.models import RefreshSession, User, UserRole
from accounts.tokens import JwtTokenService, TokenServiceConfig
from audit.models import AuditEvent
from tests.qa.accounts.helpers import (
    QA_JWT_SECRET,
    QA_STRONG_PASSWORD,
    bearer_refresh_sid,
    configure_http_auth,
    csrf_token_from_html,
    decode_token_claims,
    fetch_csrf,
    make_qa_user,
    recent_expired_access_token,
    registration_data,
    secure_client,
)

pytestmark = pytest.mark.integration

ISSUER = "library-system"
AUDIENCE = "library-api"
T0 = datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC)


def _config() -> TokenServiceConfig:
    return TokenServiceConfig(
        secret_key=QA_JWT_SECRET,
        issuer=ISSUER,
        audience=AUDIENCE,
    )


def _service(clock: list[datetime]) -> JwtTokenService:
    return JwtTokenService(_config(), clock=lambda: clock[0])


def _encode(payload: dict[str, Any], *, secret: str = QA_JWT_SECRET, alg: str = "HS256") -> str:
    encoded = jwt.encode(  # pyright: ignore[reportUnknownMemberType]
        payload, secret, algorithm=alg
    )
    return str(encoded)


@pytest.mark.django_db
def test_issued_jwt_is_hs256_with_required_claims_and_exact_ttl_boundaries() -> None:
    user = make_qa_user(username="qa_jwt_claims_reader")
    other = make_qa_user(username="qa_jwt_other_reader")
    assert user.pk is not None and other.pk is not None
    clock = [T0]
    service = _service(clock)

    pair = service.issue_session(user)
    assert pair.access_expires_at == T0 + timedelta(minutes=5)
    assert pair.refresh_expires_at == T0 + timedelta(minutes=30)
    assert pair.absolute_expires_at == T0 + timedelta(hours=8)

    header = jwt.get_unverified_header(pair.access_token)
    assert header["alg"] == "HS256"
    access_claims = decode_token_claims(pair.access_token, secret=QA_JWT_SECRET)
    assert access_claims["iss"] == ISSUER
    assert access_claims["aud"] == AUDIENCE
    assert access_claims["sub"] == str(user.pk)
    assert access_claims["type"] == "access"
    assert access_claims["sid"] == str(pair.session_id)
    assert access_claims["ver"] == user.auth_version
    assert access_claims["iat"] == int(T0.timestamp())
    assert access_claims["exp"] == int((T0 + timedelta(minutes=5)).timestamp())
    assert "gen" not in access_claims

    refresh_claims = decode_token_claims(pair.refresh_token, secret=QA_JWT_SECRET)
    assert refresh_claims["type"] == "refresh"
    assert refresh_claims["gen"] == 1
    assert refresh_claims["sid"] == str(pair.session_id)
    assert refresh_claims["ver"] == user.auth_version
    assert refresh_claims["exp"] == int((T0 + timedelta(minutes=30)).timestamp())

    # Access token is valid at 4:59 and invalid exactly at 5:00.
    clock[0] = T0 + timedelta(minutes=4, seconds=59)
    assert service.resolve_access(pair.access_token).pk == user.pk
    clock[0] = T0 + timedelta(minutes=5)
    with pytest.raises(InvalidTokenError):
        service.resolve_access(pair.access_token)

    # Refresh token is valid at 29:59 and rejected exactly at 30:00.
    clock_rot = [T0]
    service_rot = _service(clock_rot)
    pair_rot = service_rot.issue_session(user)
    clock_rot[0] = T0 + timedelta(minutes=29, seconds=59)
    rotated = service_rot.rotate_refresh(pair_rot.refresh_token)
    assert rotated.refresh_expires_at == clock_rot[0] + timedelta(minutes=30)
    assert rotated.session_id == pair_rot.session_id

    clock_exp = [T0]
    service_exp = _service(clock_exp)
    pair_exp = service_exp.issue_session(user)
    clock_exp[0] = T0 + timedelta(minutes=30)
    with pytest.raises(InvalidTokenError):
        service_exp.rotate_refresh(pair_exp.refresh_token)
    session_exp = RefreshSession.objects.get(pk=pair_exp.session_id)
    assert session_exp.revoked_at is None
    assert session_exp.generation == 1


@pytest.mark.django_db
def test_jwt_rejects_alg_tampering_wrong_secret_and_claim_mutations() -> None:
    user = make_qa_user(username="qa_jwt_tamper_reader", auth_version=3)
    other = make_qa_user(username="qa_jwt_tamper_other")
    assert user.pk is not None and other.pk is not None
    clock = [T0]
    service = _service(clock)
    pair = service.issue_session(user)
    original = decode_token_claims(pair.access_token, secret=QA_JWT_SECRET)

    # HS256 is fixed; HS512 signed with the same secret is not accepted.
    forged_hs512 = _encode(copy.deepcopy(original), alg="HS512")
    with pytest.raises(InvalidTokenError):
        service.resolve_access(forged_hs512)

    # Different signing secret is rejected.
    wrong_secret = _encode(copy.deepcopy(original), secret="another-secret-key-0123456789abcdef")
    with pytest.raises(InvalidTokenError):
        service.resolve_access(wrong_secret)

    mutations: list[tuple[str, dict[str, Any]]] = []
    for field_name, value in (
        ("iss", "wrong-issuer"),
        ("aud", "wrong-audience"),
        ("sub", str(other.pk)),
        ("sub", "not-an-integer"),
        ("exp", int((T0 - timedelta(seconds=1)).timestamp())),
        ("sid", str(uuid4())),
        ("ver", user.auth_version + 1),
        ("type", "refresh"),
    ):
        mutated = copy.deepcopy(original)
        mutated[field_name] = value
        mutations.append((f"{field_name}={value!r}", mutated))
    for required_claim in ("iss", "aud", "sub", "iat", "exp", "type", "sid", "ver"):
        mutated = copy.deepcopy(original)
        mutated.pop(required_claim)
        mutations.append((f"missing-{required_claim}", mutated))

    for label, payload in mutations:
        token = _encode(payload)
        with pytest.raises(InvalidTokenError) as exc_info:
            service.resolve_access(token)
        assert exc_info.value is not None, label

    # auth_version changes in PostgreSQL invalidate already issued tokens.
    User.objects.filter(pk=user.pk).update(auth_version=user.auth_version + 1)
    with pytest.raises(InvalidTokenError):
        service.resolve_access(pair.access_token)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(pair.refresh_token)


@pytest.mark.django_db
def test_refresh_rotation_never_extends_past_8h_absolute_ceiling() -> None:
    user = make_qa_user(username="qa_jwt_ceiling_reader")
    assert user.pk is not None
    clock = [T0]
    service = _service(clock)
    pair = service.issue_session(user)
    absolute = T0 + timedelta(hours=8)
    assert pair.absolute_expires_at == absolute

    for step in range(1, 17):
        clock[0] = T0 + timedelta(seconds=1700 * step)
        pair = service.rotate_refresh(pair.refresh_token)
        assert pair.absolute_expires_at == absolute
        assert pair.refresh_expires_at <= absolute
        if step == 16:
            assert pair.refresh_expires_at == absolute

    clock[0] = absolute - timedelta(seconds=1)
    final = service.rotate_refresh(pair.refresh_token)
    assert final.absolute_expires_at == absolute
    assert final.access_expires_at == absolute
    assert final.refresh_expires_at == absolute
    assert service.resolve_access(final.access_token).pk == user.pk

    clock[0] = absolute
    with pytest.raises(InvalidTokenError):
        service.resolve_access(final.access_token)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(final.refresh_token)


@pytest.mark.django_db
def test_replay_of_old_refresh_revokes_only_its_session() -> None:
    user = make_qa_user(username="qa_jwt_replay_reader")
    assert user.pk is not None
    clock = [T0]
    service = _service(clock)
    pair_a = service.issue_session(user)
    pair_b = service.issue_session(user)
    assert pair_a.session_id != pair_b.session_id

    clock[0] = T0 + timedelta(minutes=1)
    rotated_a = service.rotate_refresh(pair_a.refresh_token)
    assert rotated_a.session_id == pair_a.session_id
    replay_time = clock[0]

    with pytest.raises(RefreshReplayError):
        service.rotate_refresh(pair_a.refresh_token)

    session_a = RefreshSession.objects.get(pk=pair_a.session_id)
    session_b = RefreshSession.objects.get(pk=pair_b.session_id)
    assert session_a.revoked_at is not None
    assert session_a.revoked_reason == RefreshSession.RevokedReason.REPLAY
    assert session_b.revoked_at is None
    assert rotated_a.session_id == pair_a.session_id
    assert replay_time == clock[0]

    with pytest.raises(InvalidTokenError):
        service.resolve_access(rotated_a.access_token)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(rotated_a.refresh_token)

    # Session B remains fully usable.
    assert service.resolve_access(pair_b.access_token).pk == user.pk
    rotated_b = service.rotate_refresh(pair_b.refresh_token)
    assert rotated_b.session_id == pair_b.session_id
    session_b.refresh_from_db()
    assert session_b.revoked_at is None
    assert session_b.generation == 2


@pytest.mark.django_db
def test_forged_or_expired_refresh_does_not_revoke_active_session() -> None:
    user = make_qa_user(username="qa_jwt_forged_reader")
    assert user.pk is not None
    clock = [T0]
    service = _service(clock)

    pair = service.issue_session(user)
    forged = pair.refresh_token[:-4] + "AAAA"
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(forged)
    pair_session = RefreshSession.objects.get(pk=pair.session_id)
    assert pair_session.revoked_at is None
    assert pair_session.generation == 1
    assert service.resolve_access(pair.access_token).pk == user.pk

    # Rotate near refresh expiry so the old refresh JWT expires while the
    # session itself is still active (new expiry 30m after rotation).
    clock[0] = T0 + timedelta(minutes=25)
    rotated = service.rotate_refresh(pair.refresh_token)
    clock[0] = T0 + timedelta(minutes=30, seconds=1)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(pair.refresh_token)
    pair_session.refresh_from_db()
    assert pair_session.revoked_at is None
    assert pair_session.generation == 2
    next_pair = service.rotate_refresh(rotated.refresh_token)
    assert next_pair.session_id == pair.session_id
    pair_session.refresh_from_db()
    assert pair_session.generation == 3
    assert pair_session.revoked_at is None


@pytest.mark.django_db
def test_login_cookie_attributes_paths_and_host_csrf_cookie(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_http_auth(settings, monkeypatch)
    make_qa_user(username="qa_cookie_reader", password=QA_STRONG_PASSWORD)
    client = secure_client()
    initial = client.get("/auth/login/", secure=True)
    assert initial.status_code == 200

    csrf = initial.cookies["__Host-library_csrf"]
    assert csrf["path"] == "/"
    assert csrf["secure"] is True
    assert csrf["samesite"] == "Lax"
    assert not csrf["domain"]
    initial_csrf_value = csrf.value
    token = csrf_token_from_html(initial.content.decode())

    login = client.post(
        "/auth/login/",
        {
            "username": "qa_cookie_reader",
            "password": QA_STRONG_PASSWORD,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert login.status_code == 302
    access = login.cookies[ACCESS_COOKIE_NAME]
    refresh = login.cookies[REFRESH_COOKIE_NAME]
    assert access["path"] == "/" == ACCESS_COOKIE_PATH
    assert refresh["path"] == "/auth/session/" == REFRESH_COOKIE_PATH
    for morsel in (access, refresh):
        assert morsel["httponly"] is True
        assert morsel["secure"] is True
        assert morsel["samesite"] == "Lax"
        assert not morsel["domain"]
        assert morsel["expires"]
    assert 0 < int(access["max-age"]) <= 300
    assert 0 < int(refresh["max-age"]) <= 1800
    rotated_csrf = login.cookies["__Host-library_csrf"]
    assert rotated_csrf.value != initial_csrf_value
    assert rotated_csrf["path"] == "/"
    assert rotated_csrf["secure"] is True
    assert rotated_csrf["samesite"] == "Lax"
    assert not rotated_csrf["domain"]
    body = login.content.decode()
    assert access.value not in body
    assert refresh.value not in body


@pytest.mark.django_db
def test_logout_with_expired_access_revokes_only_current_session_and_clears_cookies(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_http_auth(settings, monkeypatch)
    user = make_qa_user(username="qa_logout_reader", password=QA_STRONG_PASSWORD)
    assert user.pk is not None
    first = secure_client(enforce_csrf_checks=True)
    second = secure_client(enforce_csrf_checks=True)

    for client in (first, second):
        token = fetch_csrf(client)
        login = client.post(
            "/auth/login/",
            {
                "username": "qa_logout_reader",
                "password": QA_STRONG_PASSWORD,
                "csrfmiddlewaretoken": token,
            },
            secure=True,
        )
        assert login.status_code == 302

    first_sid = bearer_refresh_sid(first.cookies[REFRESH_COOKIE_NAME].value)
    second_sid = bearer_refresh_sid(second.cookies[REFRESH_COOKIE_NAME].value)
    assert first_sid != second_sid
    expired_access = recent_expired_access_token(
        secret=QA_JWT_SECRET,
        user=user,
        sid=first_sid,
        now=timezone.now(),
    )
    first.cookies[ACCESS_COOKIE_NAME] = expired_access

    logout_token = fetch_csrf(first)
    logout = first.post(
        "/auth/session/logout/",
        {"csrfmiddlewaretoken": logout_token},
        secure=True,
    )
    assert logout.status_code == 302
    assert logout["Location"] == "/auth/login/"
    access = logout.cookies[ACCESS_COOKIE_NAME]
    refresh = logout.cookies[REFRESH_COOKIE_NAME]
    assert access["max-age"] == 0
    assert access["path"] == "/"
    assert refresh["max-age"] == 0
    assert refresh["path"] == "/auth/session/"
    for morsel in (access, refresh):
        assert morsel["secure"] is True
        assert morsel["httponly"] is True
        assert morsel["samesite"] == "Lax"
        assert not morsel["domain"]

    first_session = RefreshSession.objects.get(pk=first_sid)
    second_session = RefreshSession.objects.get(pk=second_sid)
    assert first_session.revoked_at is not None
    assert first_session.revoked_reason == RefreshSession.RevokedReason.LOGOUT
    assert second_session.revoked_at is None
    assert second.get("/account/", secure=True).status_code == 200
    assert AuditEvent.objects.count() == 0


@pytest.mark.django_db
def test_csrf_rejection_precedes_all_auth_mutations(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_http_auth(settings, monkeypatch)
    make_qa_user(username="qa_csrf_reader", password=QA_STRONG_PASSWORD)

    # Registration without CSRF token: 403 and no user/role/audit mutation.
    registration_client = secure_client(enforce_csrf_checks=True)
    fetch_csrf(registration_client, "/auth/register/")
    users_before = User.objects.count()
    roles_before = UserRole.objects.count()
    events_before = AuditEvent.objects.count()
    registration = registration_client.post(
        "/auth/register/",
        registration_data(username="qa_csrf_new_reader"),
        secure=True,
    )
    assert registration.status_code == 403
    assert User.objects.count() == users_before
    assert UserRole.objects.count() == roles_before
    assert AuditEvent.objects.count() == events_before

    # Login without CSRF token: 403 and no session/cookies.
    login_client = secure_client(enforce_csrf_checks=True)
    fetch_csrf(login_client)
    sessions_before = RefreshSession.objects.count()
    login = login_client.post(
        "/auth/login/",
        {"username": "qa_csrf_reader", "password": QA_STRONG_PASSWORD},
        secure=True,
    )
    assert login.status_code == 403
    assert RefreshSession.objects.count() == sessions_before
    assert ACCESS_COOKIE_NAME not in login.cookies
    assert REFRESH_COOKIE_NAME not in login.cookies

    # Refresh without CSRF token: 403 and generation/session unchanged.
    refresh_client = secure_client(enforce_csrf_checks=True)
    token = fetch_csrf(refresh_client)
    login_ok = refresh_client.post(
        "/auth/login/",
        {
            "username": "qa_csrf_reader",
            "password": QA_STRONG_PASSWORD,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert login_ok.status_code == 302
    original_refresh = refresh_client.cookies[REFRESH_COOKIE_NAME].value
    session_sid = bearer_refresh_sid(original_refresh)
    session = RefreshSession.objects.get(pk=session_sid)
    no_csrf_refresh = refresh_client.post("/auth/session/refresh/", {}, secure=True)
    assert no_csrf_refresh.status_code == 403
    session.refresh_from_db()
    assert session.generation == 1
    assert session.revoked_at is None
    assert refresh_client.cookies[REFRESH_COOKIE_NAME].value == original_refresh

    # Logout without CSRF token: 403 and session not revoked.
    logout_client = secure_client(enforce_csrf_checks=True)
    token = fetch_csrf(logout_client)
    login_ok = logout_client.post(
        "/auth/login/",
        {
            "username": "qa_csrf_reader",
            "password": QA_STRONG_PASSWORD,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert login_ok.status_code == 302
    logout_sid = bearer_refresh_sid(logout_client.cookies[REFRESH_COOKIE_NAME].value)
    logout_session = RefreshSession.objects.get(pk=logout_sid)
    no_csrf_logout = logout_client.post("/auth/session/logout/", {}, secure=True)
    assert no_csrf_logout.status_code == 403
    logout_session.refresh_from_db()
    assert logout_session.revoked_at is None
    assert ACCESS_COOKIE_NAME not in no_csrf_logout.cookies
    assert REFRESH_COOKIE_NAME not in no_csrf_logout.cookies
