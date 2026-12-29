from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import BooleanField, CheckConstraint, F, Q, UniqueConstraint
from django.db.models.expressions import RawSQL
from django.db.models.functions import Lower
from django.utils import timezone

from accounts.normalization import normalize_username


class User(AbstractUser):
    """Internal library user (AbstractUser) with INV-09 profile fields."""

    REQUIRED_TEXT_FIELDS = ("username", "first_name", "last_name", "faculty", "group")

    first_name = models.CharField("имя", max_length=150)
    last_name = models.CharField("фамилия", max_length=150)
    patronymic = models.CharField("отчество", max_length=150, blank=True, default="")
    faculty = models.CharField("факультет", max_length=255)
    group = models.CharField("группа", max_length=64)
    auth_version = models.PositiveIntegerField(default=0)

    class Meta(AbstractUser.Meta):
        constraints = [
            CheckConstraint(
                condition=RawSQL(
                    'btrim("username") <> \'\' AND "username" = btrim("username")',
                    [],
                    output_field=BooleanField(),
                ),
                name="accounts_user_username_trim_chk",
            ),
            CheckConstraint(
                condition=RawSQL(
                    'btrim("first_name") <> \'\' AND "first_name" = btrim("first_name")',
                    [],
                    output_field=BooleanField(),
                ),
                name="accounts_user_first_name_trim_chk",
            ),
            CheckConstraint(
                condition=RawSQL(
                    'btrim("last_name") <> \'\' AND "last_name" = btrim("last_name")',
                    [],
                    output_field=BooleanField(),
                ),
                name="accounts_user_last_name_trim_chk",
            ),
            CheckConstraint(
                condition=RawSQL(
                    'btrim("faculty") <> \'\' AND "faculty" = btrim("faculty")',
                    [],
                    output_field=BooleanField(),
                ),
                name="accounts_user_faculty_trim_chk",
            ),
            CheckConstraint(
                condition=RawSQL(
                    'btrim("group") <> \'\' AND "group" = btrim("group")',
                    [],
                    output_field=BooleanField(),
                ),
                name="accounts_user_group_trim_chk",
            ),
            CheckConstraint(
                condition=Q(auth_version__gte=0),
                name="accounts_user_auth_version_nonnegative",
            ),
            UniqueConstraint(Lower("username"), name="accounts_user_username_ci_uniq"),
        ]

    def _trim_text_fields(self) -> None:
        for field_name in (*self.REQUIRED_TEXT_FIELDS, "patronymic"):
            value = getattr(self, field_name)
            if isinstance(value, str):
                setattr(self, field_name, value.strip())

    def full_clean(
        self,
        exclude: Iterable[str] | None = None,
        validate_unique: bool = True,
        validate_constraints: bool = True,
    ) -> None:
        self._trim_text_fields()
        super().full_clean(
            exclude=exclude,
            validate_unique=validate_unique,
            validate_constraints=validate_constraints,
        )

    def clean(self) -> None:
        super().clean()
        self._trim_text_fields()
        errors: dict[str, list[str]] = {}
        for field_name in self.REQUIRED_TEXT_FIELDS:
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                errors.setdefault(field_name, []).append(
                    "Поле обязательно и не может быть пустым после обрезки пробелов."
                )
        if "username" not in errors:
            normalized = normalize_username(self.username)
            candidates = User.objects.annotate(_ci_username=Lower("username")).filter(
                _ci_username=normalized
            )
            if self.pk is not None:
                candidates = candidates.exclude(pk=self.pk)
            if candidates.exists():
                errors.setdefault("username", []).append(
                    "Пользователь с таким именем уже существует."
                )
        if errors:
            raise ValidationError(errors)

    def save(self, *args: Any, **kwargs: Any) -> None:
        self._trim_text_fields()
        super().save(*args, **kwargs)


class UserRole(models.Model):
    """One-to-one explicit application role for a user (approved RBAC model)."""

    class Role(models.TextChoices):
        READER = "reader", "Читатель"
        LIBRARIAN = "librarian", "Библиотекарь"
        ADMIN = "admin", "Администратор"

    user_id: int
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        primary_key=True,
        related_name="role",
    )
    role = models.CharField(max_length=16, choices=Role.choices)

    class Meta:
        constraints = [
            CheckConstraint(
                condition=Q(role__in=["reader", "librarian", "admin"]),
                name="accounts_userrole_role_valid",
            )
        ]


class RefreshSession(models.Model):
    """PostgreSQL state of one user JWT login (ADR-0011)."""

    class RevokedReason(models.TextChoices):
        LOGOUT = "logout", "Logout"
        REPLAY = "replay", "Refresh replay"
        RECOVERY = "recovery", "Account recovery"
        DEACTIVATION = "deactivation", "Account deactivation"
        PASSWORD_CHANGE = "password_change", "Password change"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user_id: int
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="refresh_sessions",
    )
    generation = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)
    refresh_expires_at = models.DateTimeField()
    absolute_expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(
        max_length=32,
        choices=RevokedReason.choices,
        blank=True,
        default="",
    )

    class Meta:
        indexes = [
            models.Index(
                fields=["absolute_expires_at"],
                name="accounts_refresh_abs_idx",
            )
        ]
        constraints = [
            CheckConstraint(
                condition=Q(generation__gte=1),
                name="accounts_refresh_generation_gte_1",
            ),
            CheckConstraint(
                condition=Q(refresh_expires_at__lte=F("absolute_expires_at")),
                name="accounts_refresh_exp_lte_abs",
            ),
            CheckConstraint(
                condition=Q(absolute_expires_at__gt=F("created_at")),
                name="accounts_refresh_abs_gt_created",
            ),
        ]


class RecoveryCode(models.Model):
    """One-time assisted recovery code; only the hash is stored (ADR-0012)."""

    user_id: int
    issued_by_id: int
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="recovery_codes",
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="issued_recovery_codes",
    )
    code_hash = models.CharField(max_length=255)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    invalidated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["expires_at"], name="accounts_recovery_exp_idx")]
        constraints = [
            CheckConstraint(
                condition=RawSQL(
                    "btrim(\"code_hash\") <> ''",
                    [],
                    output_field=BooleanField(),
                ),
                name="accounts_recovery_hash_nonblank",
            ),
            CheckConstraint(
                condition=Q(expires_at__gt=F("created_at")),
                name="accounts_recovery_expires_gt_created",
            ),
            CheckConstraint(
                condition=Q(consumed_at__isnull=True) | Q(invalidated_at__isnull=True),
                name="accounts_recovery_state_exclusive",
            ),
            UniqueConstraint(
                fields=["user"],
                condition=Q(consumed_at__isnull=True, invalidated_at__isnull=True),
                name="accounts_recovery_one_active_per_user",
            ),
        ]


class CollegeDivision(models.Model):
    """Local projection of college divisions fetched from the timetable API (ADR-0023)."""

    external_id = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=255)
    short_name = models.CharField(max_length=64, blank=True, default="")
    is_active = models.BooleanField(default=True)
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name


class CollegeGroup(models.Model):
    """Local projection of college study groups fetched from the timetable API (ADR-0023)."""

    division_id: int | None
    external_id = models.CharField(max_length=64, unique=True)
    division = models.ForeignKey(
        CollegeDivision,
        on_delete=models.PROTECT,
        related_name="groups",
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=64)
    course = models.CharField(max_length=16, blank=True, default="")
    is_active = models.BooleanField(default=True)
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name
