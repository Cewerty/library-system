# ruff: noqa: RUF001
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.errors import (
    AccessDeniedError,
    InvalidRecoveryCodeError,
    InvalidRoleError,
    PasswordPolicyError,
    RegistrationError,
    UsernameTakenError,
    UserNotFoundError,
)
from accounts.models import RecoveryCode, RefreshSession, User, UserRole
from accounts.passwords import validate_password_policy
from audit.contracts import AuditRecorder
from audit.recorder import DjangoAuditRecorder

RECOVERY_CODE_TTL = timedelta(minutes=15)
_CODE_RE = re.compile(r"^[0-9]{8}$")
_RECOVERY_CODE_ISSUANCE_LOCK_ID = 0x5245434F5601


def _lock_recovery_code_issuance() -> None:
    """Serialize recovery-code generation to prevent cross-user active collisions."""

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_RECOVERY_CODE_ISSUANCE_LOCK_ID])


_READ_WRITE = ("view", "add", "change")
_ROLE_PERMISSION_MAP: dict[str, dict[tuple[str, str], tuple[str, ...]]] = {
    UserRole.Role.READER.value: {},
    UserRole.Role.LIBRARIAN.value: {
        ("catalog", "author"): _READ_WRITE,
        ("catalog", "category"): _READ_WRITE,
        ("catalog", "book"): _READ_WRITE,
        ("catalog", "bookcopy"): _READ_WRITE,
        ("circulation", "loan"): _READ_WRITE,
        ("audit", "auditevent"): ("view",),
    },
    UserRole.Role.ADMIN.value: {
        ("accounts", "user"): ("view", "change"),
        ("accounts", "userrole"): _READ_WRITE,
        ("accounts", "refreshsession"): ("view",),
        ("accounts", "recoverycode"): ("view",),
        ("catalog", "author"): _READ_WRITE,
        ("catalog", "category"): _READ_WRITE,
        ("catalog", "book"): _READ_WRITE,
        ("catalog", "bookcopy"): _READ_WRITE,
        ("circulation", "loan"): _READ_WRITE,
        ("circulation", "returnidempotencyrecord"): ("view",),
        ("audit", "auditevent"): ("view",),
    },
}


@dataclass(frozen=True, slots=True)
class IssuedRecoveryCode:
    recovery_code: RecoveryCode
    code: str = field(repr=False)
    expires_at: datetime
    issued_by_id: int
    user_id: int


def _default_recorder() -> AuditRecorder:
    return DjangoAuditRecorder()


def _clean_required(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise RegistrationError(f"Поле {field_name} обязательно.")
    return cleaned


def register_user(
    *,
    username: str,
    first_name: str,
    last_name: str,
    patronymic: str = "",
    faculty: str,
    group: str,
    password: str,
    correlation_id: UUID | None = None,
    recorder: AuditRecorder | None = None,
) -> User:
    """Atomically create User, reader UserRole and user.registered AuditEvent."""

    cleaned_username = _clean_required(username, "username")
    cleaned_first = _clean_required(first_name, "first_name")
    cleaned_last = _clean_required(last_name, "last_name")
    cleaned_faculty = _clean_required(faculty, "faculty")
    cleaned_group = _clean_required(group, "group")
    cleaned_patronymic = patronymic.strip()

    user = User(
        username=cleaned_username,
        first_name=cleaned_first,
        last_name=cleaned_last,
        patronymic=cleaned_patronymic,
        faculty=cleaned_faculty,
        group=cleaned_group,
        is_active=True,
        is_staff=False,
        is_superuser=False,
    )
    try:
        validate_password_policy(password, user=user)
    except ValidationError as exc:
        raise PasswordPolicyError(list(exc.messages)) from exc

    user.set_password(password)
    # full_clean trims as well; duplicate username is a controlled validation error.
    try:
        user.full_clean(validate_constraints=False)
    except ValidationError as exc:
        if "username" in getattr(exc, "message_dict", {}):
            raise UsernameTakenError("Пользователь с таким именем уже существует.") from exc
        messages = [
            str(message)
            for message_list in getattr(exc, "message_dict", {}).values()
            for message in message_list
        ]
        raise RegistrationError("; ".join(messages) or "Некорректные данные регистрации.") from exc

    audit = recorder or _default_recorder()
    corr = correlation_id or uuid4()
    try:
        with transaction.atomic():
            user.save()
            UserRole.objects.create(user=user, role=UserRole.Role.READER)
            audit.record(
                actor=user,
                action="user.registered",
                entity_type="user",
                entity_id=int(user.pk),
                correlation_id=corr,
                payload={},
            )
    except IntegrityError as exc:
        if _is_username_integrity_error(exc):
            raise UsernameTakenError("Пользователь с таким именем уже существует.") from exc
        raise
    return user


def _is_username_integrity_error(exc: IntegrityError) -> bool:
    text = str(exc).lower()
    return "username" in text or "accounts_user_username" in text


def _require_actor(actor: User, allowed_roles: frozenset[str]) -> User:
    if actor.pk is None:
        raise AccessDeniedError("Actor is not persisted.")
    current = User.objects.filter(pk=actor.pk).first()
    if current is None or not current.is_active:
        raise AccessDeniedError("Actor is inactive or does not exist.")
    role = UserRole.objects.filter(pk=actor.pk).values_list("role", flat=True).first()
    if role is None or str(role) not in allowed_roles:
        raise AccessDeniedError("Actor role is not allowed for this operation.")
    return current


def _lock_target_user(target_user_id: int) -> User:
    target = User.objects.select_for_update().filter(pk=target_user_id).first()
    if target is None:
        raise UserNotFoundError("Target user does not exist.")
    return target


def _revoke_all_sessions(user_id: int, now: datetime, reason: str) -> int:
    return int(
        RefreshSession.objects.filter(user_id=user_id, revoked_at__isnull=True).update(
            revoked_at=now,
            revoked_reason=reason,
        )
    )


def _roles_for_user(user_id: int) -> list[str]:
    row = UserRole.objects.filter(pk=user_id).first()
    if row is None:
        return []
    return [str(row.role)]


def _role_permissions(role: str) -> list[Permission]:
    mapping = _ROLE_PERMISSION_MAP.get(role, {})
    if not mapping:
        return []
    filters = Q(pk__in=[])
    for (app_label, model), actions in mapping.items():
        filters |= Q(
            content_type__app_label=app_label,
            content_type__model=model,
            codename__in=[f"{action}_{model}" for action in actions],
        )
    return list(Permission.objects.filter(filters))


def _sync_role_infrastructure(user: User, role: str) -> None:
    """Synchronize Django staff flags, groups and permissions from UserRole.

    UserRole remains the single application-role source (ADR-0018). These
    Django fields are infrastructure authorization for /admin/ and must never
    drift through manual edits; role changes overwrite them atomically.
    """

    is_staff = role in {UserRole.Role.LIBRARIAN.value, UserRole.Role.ADMIN.value}
    if user.is_staff != is_staff:
        user.is_staff = is_staff
        user.save(update_fields=["is_staff"])
    user.groups.clear()
    user.user_permissions.set(_role_permissions(role))


class DjangoUserAccessService:
    """Application service for roles, deactivation and reactivation (ADR-0013/0018)."""

    def __init__(self, recorder: AuditRecorder | None = None) -> None:
        self._recorder = recorder

    def _recorder_or_default(self) -> AuditRecorder:
        return self._recorder or _default_recorder()

    def assign_role(
        self,
        actor: User,
        target_user_id: int,
        role: str,
        *,
        correlation_id: UUID,
    ) -> UserRole:
        if role not in UserRole.Role.values:
            raise InvalidRoleError("Unknown application role.")
        recorder = self._recorder_or_default()
        with transaction.atomic():
            _require_actor(actor, frozenset({UserRole.Role.ADMIN}))
            target = _lock_target_user(target_user_id)
            before = _roles_for_user(int(target.pk))
            if before == [role]:
                existing = UserRole.objects.filter(pk=target.pk).first()
                if existing is not None:
                    _sync_role_infrastructure(target, role)
                    return existing
            row, _ = UserRole.objects.update_or_create(user=target, defaults={"role": role})
            _sync_role_infrastructure(target, role)
            recorder.record(
                actor=actor,
                action="user.roles_changed",
                entity_type="user",
                entity_id=int(target.pk),
                correlation_id=correlation_id,
                payload={"roles_before": before, "roles_after": [role]},
            )
            return row

    def deactivate_user(
        self,
        actor: User,
        target_user_id: int,
        *,
        correlation_id: UUID,
        now: datetime | None = None,
    ) -> User:
        recorder = self._recorder_or_default()
        moment = now or timezone.now()
        with transaction.atomic():
            _require_actor(actor, frozenset({UserRole.Role.ADMIN}))
            target = _lock_target_user(target_user_id)
            if not target.is_active:
                return target
            target.is_active = False
            target.auth_version += 1
            target.save(update_fields=["is_active", "auth_version"])
            _revoke_all_sessions(
                int(target.pk),
                moment,
                RefreshSession.RevokedReason.DEACTIVATION,
            )
            recorder.record(
                actor=actor,
                action="user.deactivated",
                entity_type="user",
                entity_id=int(target.pk),
                correlation_id=correlation_id,
                payload={"is_active_before": True, "is_active_after": False},
            )
            return target

    def reactivate_user(
        self,
        actor: User,
        target_user_id: int,
        *,
        correlation_id: UUID,
    ) -> User:
        recorder = self._recorder_or_default()
        with transaction.atomic():
            _require_actor(actor, frozenset({UserRole.Role.ADMIN}))
            target = _lock_target_user(target_user_id)
            if target.is_active:
                return target
            target.is_active = True
            target.save(update_fields=["is_active"])
            recorder.record(
                actor=actor,
                action="user.reactivated",
                entity_type="user",
                entity_id=int(target.pk),
                correlation_id=correlation_id,
                payload={"is_active_before": False, "is_active_after": True},
            )
            return target


def _recovery_code_hash(code: str) -> str:
    pepper = str(getattr(settings, "RECOVERY_CODE_PEPPER", settings.SECRET_KEY))
    return hmac.new(
        pepper.encode("utf-8"),
        b"library-recovery-code:" + code.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def issue_recovery_code(
    actor: User,
    target_user_id: int,
    *,
    correlation_id: UUID | None = None,
    now: datetime | None = None,
    recorder: AuditRecorder | None = None,
) -> IssuedRecoveryCode:
    """Issue an in-person 8-digit code; only its hash is stored (ADR-0012/0019)."""

    audit = recorder or _default_recorder()
    corr = correlation_id or uuid4()
    with transaction.atomic():
        current_actor = _require_actor(
            actor,
            frozenset({UserRole.Role.LIBRARIAN, UserRole.Role.ADMIN}),
        )
        actor_role = (
            UserRole.objects.filter(pk=current_actor.pk).values_list("role", flat=True).first()
        )
        target = _lock_target_user(target_user_id)
        target_roles = _roles_for_user(int(target.pk))
        if actor_role == UserRole.Role.LIBRARIAN and target_roles != [UserRole.Role.READER]:
            raise AccessDeniedError("Librarian may issue codes only to readers.")
        _lock_recovery_code_issuance()
        moment = now if now is not None else timezone.now()
        RecoveryCode.objects.filter(
            user=target,
            consumed_at__isnull=True,
            invalidated_at__isnull=True,
        ).update(invalidated_at=moment)

        code = ""
        code_hash = ""
        for _ in range(10):
            candidate = f"{secrets.randbelow(10**8):08d}"
            candidate_hash = _recovery_code_hash(candidate)
            collision = RecoveryCode.objects.filter(
                Q(user=target, code_hash=candidate_hash)
                | Q(
                    code_hash=candidate_hash,
                    consumed_at__isnull=True,
                    invalidated_at__isnull=True,
                    expires_at__gt=moment,
                )
            ).exists()
            if not collision:
                code = candidate
                code_hash = candidate_hash
                break
        if not code:
            raise RegistrationError("Unable to generate unique recovery code.")
        expires_at = moment + RECOVERY_CODE_TTL
        recovery = RecoveryCode.objects.create(
            user=target,
            issued_by=current_actor,
            code_hash=code_hash,
            created_at=moment,
            expires_at=expires_at,
        )
        audit.record(
            actor=current_actor,
            action="user.recovery_code_issued",
            entity_type="user",
            entity_id=int(target.pk),
            correlation_id=corr,
            payload={},
        )
        return IssuedRecoveryCode(
            recovery_code=recovery,
            code=code,
            expires_at=expires_at,
            issued_by_id=int(current_actor.pk),
            user_id=int(target.pk),
        )


def redeem_recovery_code(
    code: str,
    new_password: str,
    *,
    correlation_id: UUID | None = None,
    now: datetime | None = None,
    recorder: AuditRecorder | None = None,
) -> User:
    """Atomically consume an 8-digit code, change password, revoke sessions, audit.

    Lock order: User -> RecoveryCode -> RefreshSession (same as issue/deactivate).
    A concurrent second redemption waits on the code row and finds it consumed.
    """

    if _CODE_RE.fullmatch(code) is None:
        raise InvalidRecoveryCodeError("Malformed recovery code.")
    audit = recorder or _default_recorder()
    initial_moment = now if now is not None else timezone.now()
    corr = correlation_id or uuid4()
    code_hash = _recovery_code_hash(code)

    with transaction.atomic():
        candidates = list(
            RecoveryCode.objects.filter(
                code_hash=code_hash,
                consumed_at__isnull=True,
                invalidated_at__isnull=True,
                expires_at__gt=initial_moment,
            ).values_list("pk", "user_id")[:2]
        )
        if len(candidates) != 1:
            raise InvalidRecoveryCodeError("Recovery code is invalid or expired.")
        candidate_pk, candidate_user_id = candidates[0]
        user = User.objects.select_for_update().filter(pk=candidate_user_id).first()
        if user is None:
            raise InvalidRecoveryCodeError("Recovery code is invalid or expired.")
        recovery = (
            RecoveryCode.objects.select_for_update()
            .filter(
                pk=candidate_pk,
                user_id=candidate_user_id,
                consumed_at__isnull=True,
                invalidated_at__isnull=True,
            )
            .first()
        )
        effective_moment = now if now is not None else timezone.now()
        if recovery is None or recovery.expires_at <= effective_moment:
            raise InvalidRecoveryCodeError("Recovery code is invalid or expired.")

        try:
            validate_password_policy(new_password, user=user)
        except ValidationError as exc:
            raise PasswordPolicyError(list(exc.messages)) from exc

        recovery.consumed_at = effective_moment
        recovery.save(update_fields=["consumed_at"])
        user.set_password(new_password)
        user.auth_version += 1
        user.save(update_fields=["password", "auth_version"])
        _revoke_all_sessions(
            int(user.pk),
            effective_moment,
            RefreshSession.RevokedReason.RECOVERY,
        )
        audit.record(
            actor=recovery.issued_by,
            action="user.recovery_completed",
            entity_type="user",
            entity_id=int(user.pk),
            correlation_id=corr,
            payload={},
        )
    return user


__all__ = [
    "RECOVERY_CODE_TTL",
    "DjangoUserAccessService",
    "IssuedRecoveryCode",
    "issue_recovery_code",
    "redeem_recovery_code",
    "register_user",
]
