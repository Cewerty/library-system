from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader

from accounts.models import RecoveryCode, RefreshSession, User, UserRole
from tests.factories import make_user

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def assert_db_rejects(sql: str, params: tuple[Any, ...]) -> None:
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params)


def test_first_accounts_migration_creates_custom_user_and_depends_on_auth() -> None:
    migration = importlib.import_module("accounts.migrations.0001_initial")
    assert migration.Migration.initial is True
    assert migration.Migration.operations[0].name == "User"
    assert ("auth", "0012_alter_user_first_name_max_length") in migration.Migration.dependencies
    assert settings.AUTH_USER_MODEL == "accounts.User"

    tables = connection.introspection.table_names()
    assert "accounts_user" in tables
    assert "auth_user" not in tables


def test_user_clean_and_save_trim_required_fields_and_allow_empty_patronymic() -> None:
    user = User(
        username="  Alice  ",
        first_name="  Анна ",
        last_name=" Соколова  ",
        patronymic="  Ивановна ",
        faculty="  Прикладная математика ",
        group="  ПМ-24-1 ",
    )
    user.set_password("synthetic-password-2026")

    user.full_clean()
    assert user.username == "Alice"
    assert user.first_name == "Анна"
    assert user.last_name == "Соколова"
    assert user.patronymic == "Ивановна"
    assert user.faculty == "Прикладная математика"
    assert user.group == "ПМ-24-1"
    user.save()

    user_without_patronymic = User(
        username="  bob  ",
        first_name=" Борис ",
        last_name=" Иванов ",
        faculty=" Факультет ",
        group=" Группа ",
    )
    user_without_patronymic.set_password("synthetic-password-2026")
    user_without_patronymic.full_clean()
    assert user_without_patronymic.patronymic == ""
    user_without_patronymic.save()


@pytest.mark.parametrize(
    "field_name",
    ["username", "first_name", "last_name", "faculty", "group"],
)
def test_user_clean_rejects_empty_or_whitespace_required_fields(field_name: str) -> None:
    values: dict[str, str] = {
        "username": "valid_user",
        "first_name": "Имя",
        "last_name": "Фамилия",
        "faculty": "Факультет",
        "group": "Группа",
    }
    values[field_name] = "   "
    user = User(**values)
    user.set_password("synthetic-password-2026")

    with pytest.raises(ValidationError) as exc_info:
        user.full_clean()
    assert field_name in exc_info.value.message_dict


def test_user_duplicate_username_any_case_is_controlled_validation_error() -> None:
    make_user(username="Alice")

    duplicate = User(
        username="  ALICE  ",
        first_name="Анна",
        last_name="Соколова",
        faculty="Факультет",
        group="Группа",
    )
    duplicate.set_password("synthetic-password-2026")

    with pytest.raises(ValidationError) as exc_info:
        duplicate.full_clean()
    assert "username" in exc_info.value.message_dict


def test_postgresql_rejects_invalid_user_direct_writes() -> None:
    user = make_user(username="Alice")
    second = make_user(username="Second")

    for sql in (
        "UPDATE accounts_user SET username = '' WHERE id = %s",
        "UPDATE accounts_user SET username = '   ' WHERE id = %s",
        "UPDATE accounts_user SET username = ' Alice ' WHERE id = %s",
        "UPDATE accounts_user SET first_name = '' WHERE id = %s",
        "UPDATE accounts_user SET first_name = '   ' WHERE id = %s",
        "UPDATE accounts_user SET first_name = ' Анна ' WHERE id = %s",
        "UPDATE accounts_user SET last_name = '   ' WHERE id = %s",
        "UPDATE accounts_user SET faculty = '   ' WHERE id = %s",
        "UPDATE accounts_user SET \"group\" = '   ' WHERE id = %s",
        "UPDATE accounts_user SET first_name = NULL WHERE id = %s",
        "UPDATE accounts_user SET auth_version = -1 WHERE id = %s",
    ):
        assert_db_rejects(sql, (user.pk,))

    assert_db_rejects(
        "UPDATE accounts_user SET username = %s WHERE id = %s",
        ("alice", second.pk),
    )
    assert_db_rejects(
        "UPDATE accounts_user SET username = %s WHERE id = %s",
        ("ALICE", second.pk),
    )

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE accounts_user SET patronymic = '' WHERE id = %s",
            [user.pk],
        )
    user.refresh_from_db()
    assert user.patronymic == ""


def test_user_role_one_to_one_and_valid_choices() -> None:
    user = make_user(username="role_user", role="reader")
    assert UserRole.objects.get(pk=user.pk).role == "reader"

    with pytest.raises(IntegrityError), transaction.atomic():
        UserRole.objects.create(user=user, role="librarian")

    assert_db_rejects(
        "UPDATE accounts_userrole SET role = %s WHERE user_id = %s",
        ("owner", user.pk),
    )


def test_migration_graph_dependencies_and_cleanup_indexes() -> None:
    loader = MigrationLoader(connection)
    audit_plan = loader.graph.forwards_plan(("audit", "0001_initial"))
    circulation_plan = loader.graph.forwards_plan(("circulation", "0001_initial"))
    assert audit_plan.index(("accounts", "0001_initial")) < audit_plan.index(
        ("audit", "0001_initial")
    )
    assert circulation_plan.index(("accounts", "0001_initial")) < circulation_plan.index(
        ("circulation", "0001_initial")
    )
    assert circulation_plan.index(("catalog", "0001_initial")) < circulation_plan.index(
        ("circulation", "0001_initial")
    )
    accounts_dependencies = loader.disk_migrations[("accounts", "0001_initial")].dependencies
    assert all(
        not str(app).startswith(("catalog", "circulation")) for app, _ in accounts_dependencies
    )

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT tablename, indexname
            FROM pg_indexes
            WHERE schemaname = current_schema()
              AND tablename IN ('accounts_refreshsession', 'accounts_recoverycode')
            """
        )
        indexes = {(str(row[0]), str(row[1])) for row in cursor.fetchall()}
    assert ("accounts_refreshsession", "accounts_refresh_abs_idx") in indexes
    assert ("accounts_recoverycode", "accounts_recovery_exp_idx") in indexes


def test_refresh_session_and_recovery_code_constraints() -> None:
    user = make_user()
    issuer = make_user(role="librarian")
    now = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)

    session = RefreshSession.objects.create(
        user=user,
        created_at=now,
        refresh_expires_at=now + timedelta(minutes=30),
        absolute_expires_at=now + timedelta(hours=8),
    )
    assert session.generation == 1

    with pytest.raises(IntegrityError), transaction.atomic():
        RefreshSession.objects.create(
            user=user,
            created_at=now,
            refresh_expires_at=now + timedelta(hours=9),
            absolute_expires_at=now + timedelta(hours=8),
        )

    active_code = RecoveryCode.objects.create(
        user=user,
        issued_by=issuer,
        code_hash="synthetic-hash-1",
        created_at=now,
        expires_at=now + timedelta(minutes=15),
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        RecoveryCode.objects.create(
            user=user,
            issued_by=issuer,
            code_hash="synthetic-hash-2",
            created_at=now,
            expires_at=now + timedelta(minutes=15),
        )

    active_code.invalidated_at = now
    active_code.save(update_fields=["invalidated_at"])
    new_code = RecoveryCode.objects.create(
        user=user,
        issued_by=issuer,
        code_hash="synthetic-hash-2",
        created_at=now,
        expires_at=now + timedelta(minutes=15),
    )
    assert new_code.pk != active_code.pk

    with pytest.raises(IntegrityError), transaction.atomic():
        RecoveryCode.objects.create(
            user=make_user(),
            issued_by=issuer,
            code_hash="synthetic-hash-3",
            created_at=now,
            expires_at=now,
        )
