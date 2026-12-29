from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from django.db import connections
from django.utils import timezone

from accounts.errors import (
    InactiveUserError,
    InvalidTokenError,
    RefreshReplayError,
)
from accounts.identity import FakeIdentityAdapter, LocalIdentityAdapter
from accounts.models import RefreshSession, User
from accounts.normalization import normalize_username
from accounts.tokens import (
    FakeTokenService,
    JwtTokenService,
    TokenServiceConfig,
)
from tests.factories import SYNTHETIC_PASSWORD, make_user


def test_username_normalization_uses_trim_and_lower() -> None:
    assert normalize_username("  Alice  ") == "alice"
    assert normalize_username("  АЛИСА ") == "алиса"


def test_fake_identity_adapter_contract() -> None:
    user = User(username="Alice", is_active=True)
    adapter = FakeIdentityAdapter({" Alice ": ("secret", user)})
    assert adapter.authenticate(username="  ALICE ", password="secret") is user
    assert adapter.authenticate(username="alice", password="wrong") is None
    assert adapter.authenticate(username="unknown", password="secret") is None
    user.is_active = False
    assert adapter.authenticate(username="alice", password="secret") is None


@pytest.mark.integration
@pytest.mark.django_db
def test_local_identity_adapter_case_insensitive_and_unified_failure() -> None:
    user = make_user(username="Alice", password="Correct synthetic 2026")
    inactive = make_user(
        username="InactiveUser",
        password="Correct synthetic 2026",
        is_active=False,
    )
    adapter = LocalIdentityAdapter()

    assert adapter.authenticate(username="  ALICE ", password="Correct synthetic 2026") == user
    assert adapter.authenticate(username="alice", password="Correct synthetic 2026") == user
    assert adapter.authenticate(username="alice", password="wrong") is None
    assert adapter.authenticate(username="missing", password="whatever") is None
    assert adapter.authenticate(username="inactiveuser", password="Correct synthetic 2026") is None
    assert adapter.authenticate(username="alice", password=" Correct synthetic 2026") is None
    assert inactive.is_active is False
    assert user.check_password("Correct synthetic 2026") is True
    assert user.check_password(SYNTHETIC_PASSWORD) is False


def test_fake_token_service_contract() -> None:
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=UTC)]
    user = User(username="fake_user", is_active=True, auth_version=0)
    user.pk = 1
    service = FakeTokenService(clock=lambda: now[0])

    pair = service.issue_session(user)
    assert service.resolve_access(pair.access_token) is user
    rotated = service.rotate_refresh(pair.refresh_token)
    assert rotated.session_id == pair.session_id
    assert service.resolve_access(rotated.access_token) is user

    with pytest.raises(RefreshReplayError):
        service.rotate_refresh(pair.refresh_token)
    with pytest.raises(InvalidTokenError):
        service.resolve_access(rotated.access_token)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(rotated.refresh_token)

    second = service.issue_session(user)
    service.revoke_session(second.refresh_token)
    with pytest.raises(InvalidTokenError):
        service.resolve_access(second.access_token)

    inactive = User(username="inactive", is_active=False)
    with pytest.raises(InactiveUserError):
        service.issue_session(inactive)


@pytest.mark.integration
@pytest.mark.django_db
def test_jwt_token_service_lifecycle_and_db_state() -> None:
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=UTC)]
    config = TokenServiceConfig(secret_key="s" * 40, issuer="test-issuer", audience="test-aud")
    service = JwtTokenService(config, clock=lambda: now[0])
    user = make_user(username="jwt_user")
    other_login_user = make_user(username="jwt_other_user")

    pair = service.issue_session(user)
    session = RefreshSession.objects.get(pk=pair.session_id)
    assert session.user_id == user.pk
    assert session.generation == 1
    assert session.revoked_at is None
    assert session.absolute_expires_at == now[0] + timedelta(hours=8)

    decode_options: Any = {"verify_exp": False}
    access_claims: dict[str, object] = jwt.decode(  # pyright: ignore[reportUnknownMemberType]
        pair.access_token,
        config.secret_key,
        algorithms=["HS256"],
        audience=config.audience,
        issuer=config.issuer,
        options=decode_options,
    )
    refresh_claims: dict[str, object] = jwt.decode(  # pyright: ignore[reportUnknownMemberType]
        pair.refresh_token,
        config.secret_key,
        algorithms=["HS256"],
        audience=config.audience,
        issuer=config.issuer,
        options=decode_options,
    )
    assert access_claims["type"] == "access"
    assert access_claims["sid"] == str(session.id)
    assert access_claims["ver"] == 0
    assert "gen" not in access_claims
    assert refresh_claims["type"] == "refresh"
    assert refresh_claims["gen"] == 1

    assert service.resolve_access(pair.access_token) == user

    # Tampered token and access/refresh type confusion are rejected.
    with pytest.raises(InvalidTokenError):
        service.resolve_access(pair.access_token + "x")
    with pytest.raises(InvalidTokenError):
        service.resolve_access(pair.refresh_token)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(pair.access_token)

    # Access expires after 5 minutes.
    now[0] += timedelta(minutes=5, seconds=1)
    with pytest.raises(InvalidTokenError):
        service.resolve_access(pair.access_token)

    # Rotation at 4m is allowed; old refresh replay revokes the session.
    now[0] = datetime(2026, 12, 16, 10, 4, 0, tzinfo=UTC)
    first_access = pair.access_token
    rotated = service.rotate_refresh(pair.refresh_token)
    session.refresh_from_db()
    assert session.generation == 2
    assert rotated.refresh_token != pair.refresh_token
    assert service.resolve_access(first_access) == user
    assert service.resolve_access(rotated.access_token) == user

    with pytest.raises(RefreshReplayError):
        service.rotate_refresh(pair.refresh_token)
    session.refresh_from_db()
    assert session.revoked_at == now[0]
    assert session.revoked_reason == RefreshSession.RevokedReason.REPLAY
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(rotated.refresh_token)
    with pytest.raises(InvalidTokenError):
        service.resolve_access(rotated.access_token)

    # Another login of another user is unaffected by that session revocation.
    other_pair = service.issue_session(other_login_user)
    assert service.resolve_access(other_pair.access_token) == other_login_user
    service.revoke_session(other_pair.refresh_token)
    with pytest.raises(InvalidTokenError):
        service.resolve_access(other_pair.access_token)


@pytest.mark.integration
@pytest.mark.django_db
def test_jwt_token_service_absolute_cap_and_auth_version_invalidation() -> None:
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=UTC)]
    config = TokenServiceConfig(secret_key="k" * 40)
    service = JwtTokenService(config, clock=lambda: now[0])
    user = make_user(username="jwt_limits")

    pair = service.issue_session(user)
    absolute_expires_at = pair.absolute_expires_at
    # Rotate repeatedly while the refresh token is valid until the 8h boundary.
    rotated = pair
    for _ in range(19):
        now[0] += timedelta(minutes=25)
        rotated = service.rotate_refresh(rotated.refresh_token)
    # Rotate shortly before the boundary: expiry stays at the absolute boundary.
    now[0] = absolute_expires_at - timedelta(minutes=1)
    rotated = service.rotate_refresh(rotated.refresh_token)
    assert rotated.absolute_expires_at == absolute_expires_at
    assert rotated.refresh_expires_at == absolute_expires_at

    now[0] = absolute_expires_at
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(rotated.refresh_token)
    with pytest.raises(InvalidTokenError):
        service.resolve_access(rotated.access_token)

    # Recovery/deactivation bumps auth_version; old access/refresh invalid.
    now[0] = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    fresh = service.issue_session(user)
    user.auth_version += 1
    user.save(update_fields=["auth_version"])
    with pytest.raises(InvalidTokenError):
        service.resolve_access(fresh.access_token)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(fresh.refresh_token)

    inactive = make_user(username="jwt_inactive")
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    with pytest.raises(InactiveUserError):
        service.issue_session(inactive)


@pytest.mark.integration
@pytest.mark.django_db
def test_token_service_config_validation() -> None:
    with pytest.raises(ValueError):
        TokenServiceConfig(secret_key="short")
    with pytest.raises(ValueError):
        TokenServiceConfig(secret_key="s" * 32, access_ttl=timedelta(hours=9))


@pytest.mark.integration
@pytest.mark.django_db(transaction=True)
def test_concurrent_rotation_only_one_wins_and_replay_revokes() -> None:
    now = [datetime(2026, 12, 16, 10, 0, tzinfo=UTC)]
    config = TokenServiceConfig(secret_key="c" * 32)
    service = JwtTokenService(config, clock=lambda: now[0])
    user = make_user(username="jwt_race")
    pair = service.issue_session(user)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            service.rotate_refresh(pair.refresh_token)
            with lock:
                outcomes.append("success")
        except RefreshReplayError:
            with lock:
                outcomes.append("replay")
        except BaseException:
            with lock:
                outcomes.append("error")
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
        assert not thread.is_alive()

    assert outcomes.count("success") == 1
    assert outcomes.count("replay") == 1
    session = RefreshSession.objects.get(pk=pair.session_id)
    assert session.revoked_at is not None
    assert session.generation == 2


def test_timezone_current_for_fake_clock() -> None:
    assert timezone.now().tzinfo is not None
