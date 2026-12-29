from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import jwt
from django.db import transaction
from django.utils import timezone
from jwt import PyJWTError

from accounts.contracts import TokenPair
from accounts.errors import (
    InactiveUserError,
    InvalidTokenError,
    RefreshReplayError,
)
from accounts.models import RefreshSession, User

_ALGORITHM = "HS256"


@dataclass(frozen=True, slots=True)
class TokenServiceConfig:
    secret_key: str
    issuer: str = "library-system"
    audience: str = "library-api"
    access_ttl: timedelta = timedelta(minutes=5)
    refresh_ttl: timedelta = timedelta(minutes=30)
    absolute_ttl: timedelta = timedelta(hours=8)

    def __post_init__(self) -> None:
        if len(self.secret_key.encode("utf-8")) < 32:
            raise ValueError("HS256 signing key must be at least 256 bits (32 bytes)")
        if not self.issuer or not self.audience:
            raise ValueError("issuer and audience must be non-empty")
        if self.access_ttl <= timedelta(0) or self.refresh_ttl <= timedelta(0):
            raise ValueError("token TTLs must be positive")
        if self.absolute_ttl <= timedelta(0):
            raise ValueError("absolute session TTL must be positive")
        if self.access_ttl > self.absolute_ttl or self.refresh_ttl > self.absolute_ttl:
            raise ValueError("token TTL cannot exceed absolute session TTL")


@dataclass(frozen=True, slots=True)
class _ParsedClaims:
    sub: int
    sid: UUID
    ver: int
    gen: int | None


def _ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _int_claim(claims: dict[str, object], name: str) -> int:
    value = claims.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidTokenError(f"invalid or missing claim: {name}")
    return value


def _int_or_none(claims: dict[str, object], name: str) -> int | None:
    value = claims.get(name)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidTokenError(f"invalid claim: {name}")
    return value


class JwtTokenService:
    """PyJWT HS256 + PostgreSQL RefreshSession adapter (ADR-0011)."""

    def __init__(
        self,
        config: TokenServiceConfig,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config
        self._clock = clock or timezone.now

    def _now(self) -> datetime:
        return _ensure_aware(self._clock())

    def _encode(
        self,
        *,
        user: User,
        session: RefreshSession,
        token_type: str,
        expires_at: datetime,
        now: datetime,
        generation: int | None = None,
    ) -> str:
        payload: dict[str, object] = {
            "iss": self._config.issuer,
            "aud": self._config.audience,
            "sub": str(user.pk),
            "iat": int(now.timestamp()),
            "exp": int(expires_at.timestamp()),
            "type": token_type,
            "sid": str(session.id),
            "ver": user.auth_version,
        }
        if generation is not None:
            payload["gen"] = generation
        encoded = jwt.encode(  # pyright: ignore[reportUnknownMemberType]
            payload, self._config.secret_key, algorithm=_ALGORITHM
        )
        return str(encoded)

    def _decode(self, token: str, expected_type: str) -> _ParsedClaims:
        try:
            raw = jwt.decode(  # pyright: ignore[reportUnknownMemberType]
                token,
                self._config.secret_key,
                algorithms=[_ALGORITHM],
                audience=self._config.audience,
                issuer=self._config.issuer,
                options={
                    "require": ["iss", "aud", "sub", "iat", "exp", "type", "sid", "ver"],
                    "verify_signature": True,
                    "verify_exp": False,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except PyJWTError as exc:
            raise InvalidTokenError("invalid or expired token") from exc
        claims = cast(dict[str, object], raw)
        if claims.get("type") != expected_type:
            raise InvalidTokenError("unexpected token type")
        exp_raw = claims.get("exp")
        if not isinstance(exp_raw, int) or isinstance(exp_raw, bool):
            raise InvalidTokenError("invalid expiration")
        if self._now().timestamp() >= float(exp_raw):
            raise InvalidTokenError("expired token")
        sub_raw = claims.get("sub")
        sid_raw = claims.get("sid")
        if not isinstance(sub_raw, str) or not sub_raw.isdigit():
            raise InvalidTokenError("invalid subject")
        sub = int(sub_raw)
        if sub < 1:
            raise InvalidTokenError("invalid subject")
        if not isinstance(sid_raw, str):
            raise InvalidTokenError("invalid session identifier")
        try:
            sid = UUID(sid_raw)
        except ValueError as exc:
            raise InvalidTokenError("invalid session identifier") from exc
        ver = _int_claim(claims, "ver")
        if ver < 0:
            raise InvalidTokenError("invalid auth version")
        gen = _int_or_none(claims, "gen")
        if expected_type == "refresh":
            if gen is None or gen < 1:
                raise InvalidTokenError("invalid refresh generation")
        elif gen is not None:
            raise InvalidTokenError("access token must not contain generation")
        return _ParsedClaims(sub=sub, sid=sid, ver=ver, gen=gen)

    def _issue_pair(self, user: User, session: RefreshSession, now: datetime) -> TokenPair:
        access_expires_at = min(now + self._config.access_ttl, session.absolute_expires_at)
        refresh_expires_at = session.refresh_expires_at
        access_token = self._encode(
            user=user,
            session=session,
            token_type="access",
            expires_at=access_expires_at,
            now=now,
        )
        refresh_token = self._encode(
            user=user,
            session=session,
            token_type="refresh",
            expires_at=refresh_expires_at,
            now=now,
            generation=session.generation,
        )
        return TokenPair(
            access_token=access_token,
            refresh_token=refresh_token,
            access_expires_at=access_expires_at,
            refresh_expires_at=refresh_expires_at,
            absolute_expires_at=session.absolute_expires_at,
            session_id=session.id,
        )

    def issue_session(self, user: User) -> TokenPair:
        now = self._now()
        if user.pk is None:
            raise InactiveUserError("user must be persisted before issuing tokens")
        with transaction.atomic():
            locked = User.objects.select_for_update().filter(pk=user.pk).first()
            if locked is None or not locked.is_active:
                raise InactiveUserError("user is inactive or does not exist")
            if locked.auth_version != user.auth_version:
                raise InactiveUserError("user authentication state changed during login")
            absolute_expires_at = now + self._config.absolute_ttl
            refresh_expires_at = min(now + self._config.refresh_ttl, absolute_expires_at)
            session = RefreshSession.objects.create(
                user=locked,
                generation=1,
                created_at=now,
                refresh_expires_at=refresh_expires_at,
                absolute_expires_at=absolute_expires_at,
            )
            return self._issue_pair(locked, session, now=now)

    def resolve_access(self, access_token: str) -> User:
        claims = self._decode(access_token, "access")
        now = self._now()
        session = RefreshSession.objects.select_related("user").filter(pk=claims.sid).first()
        if session is None:
            raise InvalidTokenError("session does not exist")
        user = session.user
        if user.pk != claims.sub:
            raise InvalidTokenError("session owner mismatch")
        if session.revoked_at is not None:
            raise InvalidTokenError("session is revoked")
        if now >= session.absolute_expires_at or now >= session.refresh_expires_at:
            raise InvalidTokenError("session is expired")
        if not user.is_active:
            raise InvalidTokenError("user is inactive")
        if user.auth_version != claims.ver:
            raise InvalidTokenError("authentication version mismatch")
        return user

    def rotate_refresh(self, refresh_token: str) -> TokenPair:
        claims = self._decode(refresh_token, "refresh")
        now = self._now()
        replayed = False
        pair: TokenPair | None = None
        with transaction.atomic():
            user = User.objects.select_for_update().filter(pk=claims.sub).first()
            if user is None:
                raise InvalidTokenError("user does not exist")
            if not user.is_active or user.auth_version != claims.ver:
                raise InvalidTokenError("user is inactive or authentication version changed")
            session = (
                RefreshSession.objects.select_for_update()
                .filter(pk=claims.sid, user_id=claims.sub)
                .first()
            )
            if session is None:
                raise InvalidTokenError("session does not exist")
            if session.revoked_at is not None:
                raise InvalidTokenError("session is revoked")
            if now >= session.absolute_expires_at or now >= session.refresh_expires_at:
                raise InvalidTokenError("session is expired")
            if claims.gen is None:
                raise InvalidTokenError("refresh generation is missing")
            if claims.gen == session.generation:
                session.generation += 1
                session.refresh_expires_at = min(
                    now + self._config.refresh_ttl,
                    session.absolute_expires_at,
                )
                session.save(update_fields=["generation", "refresh_expires_at"])
                pair = self._issue_pair(user, session, now=now)
            elif claims.gen < session.generation:
                session.revoked_at = now
                session.revoked_reason = RefreshSession.RevokedReason.REPLAY
                session.save(update_fields=["revoked_at", "revoked_reason"])
                replayed = True
            else:
                raise InvalidTokenError("refresh generation is ahead of session")
        if replayed:
            raise RefreshReplayError("refresh token replayed; session revoked")
        if pair is None:
            raise InvalidTokenError("refresh token could not be rotated")
        return pair

    def revoke_session(self, refresh_token: str) -> None:
        claims = self._decode(refresh_token, "refresh")
        now = self._now()
        with transaction.atomic():
            user = User.objects.select_for_update().filter(pk=claims.sub).first()
            if user is None:
                raise InvalidTokenError("user does not exist")
            session = (
                RefreshSession.objects.select_for_update()
                .filter(pk=claims.sid, user_id=claims.sub)
                .first()
            )
            if session is None:
                raise InvalidTokenError("session does not exist")
            if session.revoked_at is None:
                session.revoked_at = now
                session.revoked_reason = RefreshSession.RevokedReason.LOGOUT
                session.save(update_fields=["revoked_at", "revoked_reason"])


@dataclass
class _FakeSession:
    user: User
    generation: int
    created_at: datetime
    refresh_expires_at: datetime
    absolute_expires_at: datetime
    revoked_at: datetime | None = None
    revoked_reason: str = ""


@dataclass(frozen=True, slots=True)
class _FakeTokenRecord:
    kind: str
    session_id: UUID
    generation: int | None
    subject: int
    auth_version: int
    expires_at: datetime


class FakeTokenService:
    """Deterministic in-memory TokenService for unit tests (no DB/JWT)."""

    def __init__(
        self,
        *,
        access_ttl: timedelta = timedelta(minutes=5),
        refresh_ttl: timedelta = timedelta(minutes=30),
        absolute_ttl: timedelta = timedelta(hours=8),
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._access_ttl = access_ttl
        self._refresh_ttl = refresh_ttl
        self._absolute_ttl = absolute_ttl
        self._clock = clock or timezone.now
        self._sessions: dict[UUID, _FakeSession] = {}
        self._tokens: dict[str, _FakeTokenRecord] = {}
        self._user_by_key: dict[int, User] = {}

    def _now(self) -> datetime:
        return _ensure_aware(self._clock())

    def _key(self, user: User) -> int:
        if isinstance(user.pk, int):
            return user.pk
        return id(user)

    def _new_token(
        self,
        *,
        kind: str,
        session_id: UUID,
        generation: int | None,
        user: User,
        expires_at: datetime,
    ) -> str:
        token = f"fake-{kind}-{uuid4()}"
        self._tokens[token] = _FakeTokenRecord(
            kind=kind,
            session_id=session_id,
            generation=generation,
            subject=self._key(user),
            auth_version=user.auth_version,
            expires_at=expires_at,
        )
        return token

    def _issue_pair(
        self,
        user: User,
        session_id: UUID,
        session: _FakeSession,
        now: datetime,
    ) -> TokenPair:
        access_exp = min(now + self._access_ttl, session.absolute_expires_at)
        access = self._new_token(
            kind="access",
            session_id=session_id,
            generation=None,
            user=user,
            expires_at=access_exp,
        )
        refresh = self._new_token(
            kind="refresh",
            session_id=session_id,
            generation=session.generation,
            user=user,
            expires_at=session.refresh_expires_at,
        )
        return TokenPair(
            access_token=access,
            refresh_token=refresh,
            access_expires_at=access_exp,
            refresh_expires_at=session.refresh_expires_at,
            absolute_expires_at=session.absolute_expires_at,
            session_id=session_id,
        )

    def _token_record(self, token: str, kind: str) -> _FakeTokenRecord:
        record = self._tokens.get(token)
        if record is None or record.kind != kind:
            raise InvalidTokenError("invalid token")
        if self._now() >= record.expires_at:
            raise InvalidTokenError("expired token")
        return record

    def issue_session(self, user: User) -> TokenPair:
        now = self._now()
        if not user.is_active:
            raise InactiveUserError("user is inactive")
        session_id = uuid4()
        absolute = now + self._absolute_ttl
        session = _FakeSession(
            user=user,
            generation=1,
            created_at=now,
            refresh_expires_at=min(now + self._refresh_ttl, absolute),
            absolute_expires_at=absolute,
        )
        self._sessions[session_id] = session
        self._user_by_key[self._key(user)] = user
        return self._issue_pair(user, session_id, session, now)

    def resolve_access(self, access_token: str) -> User:
        record = self._token_record(access_token, "access")
        now = self._now()
        session = self._sessions.get(record.session_id)
        if session is None:
            raise InvalidTokenError("session does not exist")
        user = session.user
        if self._key(user) != record.subject:
            raise InvalidTokenError("session owner mismatch")
        if session.revoked_at is not None:
            raise InvalidTokenError("session is revoked")
        if now >= session.absolute_expires_at or now >= session.refresh_expires_at:
            raise InvalidTokenError("session is expired")
        if not user.is_active or user.auth_version != record.auth_version:
            raise InvalidTokenError("user is inactive or authentication version changed")
        return user

    def rotate_refresh(self, refresh_token: str) -> TokenPair:
        record = self._token_record(refresh_token, "refresh")
        now = self._now()
        session = self._sessions.get(record.session_id)
        if session is None:
            raise InvalidTokenError("session does not exist")
        user = session.user
        if self._key(user) != record.subject:
            raise InvalidTokenError("session owner mismatch")
        if not user.is_active or user.auth_version != record.auth_version:
            raise InvalidTokenError("user is inactive or authentication version changed")
        if session.revoked_at is not None:
            raise InvalidTokenError("session is revoked")
        if now >= session.absolute_expires_at or now >= session.refresh_expires_at:
            raise InvalidTokenError("session is expired")
        if record.generation == session.generation:
            session.generation += 1
            session.refresh_expires_at = min(
                now + self._refresh_ttl,
                session.absolute_expires_at,
            )
            return self._issue_pair(user, record.session_id, session, now)
        if record.generation is not None and record.generation < session.generation:
            session.revoked_at = now
            session.revoked_reason = "replay"
            raise RefreshReplayError("refresh token replayed; session revoked")
        raise InvalidTokenError("invalid refresh generation")

    def revoke_session(self, refresh_token: str) -> None:
        record = self._token_record(refresh_token, "refresh")
        session = self._sessions.get(record.session_id)
        if session is None:
            raise InvalidTokenError("session does not exist")
        if self._key(session.user) != record.subject:
            raise InvalidTokenError("session owner mismatch")
        if session.revoked_at is None:
            session.revoked_at = self._now()
            session.revoked_reason = "logout"
