from __future__ import annotations

import importlib
import itertools
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.apps import apps
from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader

from accounts.models import User, UserRole
from catalog.models import BookCopy
from tests.qa.conftest import ConcurrencyHarness
from tests.qa.fixtures.catalog import QaCatalog
from tests.qa.fixtures.clocks import (
    CLUB_TZ,
    DAY_END,
    DAY_START,
    LEAP_DAY_BEFORE_LOCAL,
    LEAP_DAY_END_LOCAL,
    LEAP_DAY_START_LOCAL,
    MARCH_START_LOCAL,
    NEW_YEAR_LOCAL,
    ONE_MICROSECOND,
    YEAR_END_LOCAL,
    ManagedClock,
    end_of_local_day,
    start_of_local_day,
)
from tests.qa.fixtures.identities import QaIdentities
from tests.qa.fixtures.loans import QaLoans

_inventory_counter = itertools.count(1)

_LOAN_INSERT_SQL = (
    "INSERT INTO circulation_loan "
    "(copy_id, reader_id, issued_at, due_date, status, closed_at, cancellation_reason) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id"
)
_RETURN_RECORD_INSERT_SQL = (
    "INSERT INTO circulation_returnidempotencyrecord "
    "(actor_id, key, loan_id, copy_status, closed_at, created_at) "
    "VALUES (%s, %s, %s, %s, %s, %s)"
)
_COPY_INSERT_SQL = (
    "INSERT INTO catalog_bookcopy (book_id, inventory_number, status, archived_at) "
    "VALUES (%s, %s, 'OK', NULL) RETURNING id"
)


def _sqlstate(error: IntegrityError) -> str | None:
    cause: BaseException | None = error.__cause__
    while cause is not None:
        sqlstate = getattr(cause, "sqlstate", None)
        if isinstance(sqlstate, str):
            return sqlstate
        pgcode = getattr(cause, "pgcode", None)
        if isinstance(pgcode, str):
            return pgcode
        cause = cause.__cause__
    return None


def assert_sql_rejected(
    sql: str,
    params: tuple[Any, ...],
    *,
    sqlstate: str,
) -> IntegrityError:
    """Run one negative statement in its own savepoint and verify SQLSTATE."""

    with (
        pytest.raises(IntegrityError) as exc_info,
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(sql, params)
    error = exc_info.value
    actual = _sqlstate(error)
    assert actual == sqlstate, f"Expected SQLSTATE {sqlstate}, got {actual}: {error}"
    return error


def _execute(sql: str, params: tuple[Any, ...]) -> None:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params)


def _insert_returning_id(sql: str, params: tuple[Any, ...]) -> int:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
        assert row is not None
        return int(row[0])


def _fresh_copy(catalog: QaCatalog, label: str) -> BookCopy:
    return BookCopy.objects.create(
        book=catalog.book_for_copies,
        inventory_number=f"QA-{label}-{next(_inventory_counter)}",
        status=BookCopy.Status.OK,
    )


def _loan_params(
    *,
    copy_id: int,
    reader_id: int,
    issued_at: datetime,
    due_date: date,
    status: str = "ACTIVE",
    closed_at: datetime | None = None,
    cancellation_reason: str | None = None,
) -> tuple[Any, ...]:
    return (
        copy_id,
        reader_id,
        issued_at,
        due_date,
        status,
        closed_at,
        cancellation_reason,
    )


def _insert_loan(
    *,
    copy_id: int,
    reader_id: int,
    issued_at: datetime,
    due_date: date,
    status: str = "ACTIVE",
    closed_at: datetime | None = None,
    cancellation_reason: str | None = None,
) -> int:
    return _insert_returning_id(
        _LOAN_INSERT_SQL,
        _loan_params(
            copy_id=copy_id,
            reader_id=reader_id,
            issued_at=issued_at,
            due_date=due_date,
            status=status,
            closed_at=closed_at,
            cancellation_reason=cancellation_reason,
        ),
    )


def _assert_loan_insert_rejected(
    *,
    copy_id: int,
    reader_id: int,
    issued_at: datetime,
    due_date: date,
    status: str = "ACTIVE",
    closed_at: datetime | None = None,
    cancellation_reason: str | None = None,
) -> IntegrityError:
    return assert_sql_rejected(
        _LOAN_INSERT_SQL,
        _loan_params(
            copy_id=copy_id,
            reader_id=reader_id,
            issued_at=issued_at,
            due_date=due_date,
            status=status,
            closed_at=closed_at,
            cancellation_reason=cancellation_reason,
        ),
        sqlstate="23514",
    )


@contextmanager
def _session_timezone(zone_name: str) -> Generator[None]:
    with connection.cursor() as cursor:
        cursor.execute("SHOW TimeZone")
        row = cursor.fetchone()
        assert row is not None
        original = str(row[0])
        cursor.execute("SELECT set_config('TimeZone', %s, false)", [zone_name])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('TimeZone', %s, false)", [original])


@pytest.mark.unit
def test_managed_clock_yekaterinburg_boundaries_and_transitions() -> None:
    expected_zone = "Asia/Yekaterinburg"
    assert CLUB_TZ.key == expected_zone
    day_start = DAY_START
    day_end = DAY_END
    assert day_start == datetime(2026, 12, 17, 0, 0, 0, 0, tzinfo=CLUB_TZ)
    assert day_end == datetime(2026, 12, 17, 23, 59, 59, 999999, tzinfo=CLUB_TZ)
    assert day_start.astimezone(UTC) == datetime(2026, 12, 16, 19, 0, 0, tzinfo=UTC)
    assert day_end.astimezone(UTC) == datetime(2026, 12, 17, 18, 59, 59, 999999, tzinfo=UTC)
    assert (
        end_of_local_day(date(2026, 12, 17)) - start_of_local_day(date(2026, 12, 17))
        == timedelta(days=1) - ONE_MICROSECOND
    )

    clock = ManagedClock(instant=day_start)
    assert clock.local_date() == date(2026, 12, 17)
    clock.set(DAY_END)
    assert clock.local_date() == date(2026, 12, 17)
    clock.advance(ONE_MICROSECOND)
    assert clock.local_date() == date(2026, 12, 18)
    assert clock.now() == datetime(2026, 12, 18, 0, 0, 0, 0, tzinfo=CLUB_TZ)

    clock.set_local(YEAR_END_LOCAL)
    assert clock.local_date() == date(2026, 12, 31)
    clock.advance(ONE_MICROSECOND)
    assert clock.now() == NEW_YEAR_LOCAL
    assert clock.local_date() == date(2027, 1, 1)
    assert clock.now().astimezone(UTC) == datetime(2026, 12, 31, 19, 0, 0, tzinfo=UTC)

    clock.set_local(LEAP_DAY_BEFORE_LOCAL)
    assert clock.local_date() == date(2028, 2, 28)
    clock.advance(ONE_MICROSECOND)
    assert clock.now() == LEAP_DAY_START_LOCAL
    assert clock.local_date() == date(2028, 2, 29)
    clock.set_local(LEAP_DAY_END_LOCAL)
    clock.advance(ONE_MICROSECOND)
    assert clock.now() == MARCH_START_LOCAL
    assert clock.local_date() == date(2028, 3, 1)


@pytest.mark.django_db
def test_auth_user_model_is_created_by_first_accounts_migration() -> None:
    assert settings.AUTH_USER_MODEL == "accounts.User"
    assert apps.get_model(settings.AUTH_USER_MODEL) is User
    assert User._meta.db_table == "accounts_user"

    migration = importlib.import_module("accounts.migrations.0001_initial")
    assert migration.Migration.initial is True
    create_models = [
        operation
        for operation in migration.Migration.operations
        if getattr(operation, "name", None) == "User"
    ]
    assert create_models
    assert create_models[0].name == "User"

    loader = MigrationLoader(connection)
    accounts_migrations = sorted(
        name for app_label, name in loader.disk_migrations if app_label == "accounts"
    )
    assert accounts_migrations[0] == "0001_initial"
    assert ("accounts", "0001_initial") in loader.disk_migrations

    tables = set(connection.introspection.table_names())
    assert "accounts_user" in tables
    assert "auth_user" not in tables

    role_field = UserRole._meta.get_field("user")
    assert role_field.one_to_one is True
    remote_field = role_field.remote_field
    assert remote_field is not None
    assert remote_field.model is User
    pk_field = UserRole._meta.pk
    assert pk_field is not None
    assert pk_field.name == "user"

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT column_name, is_nullable
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'accounts_user'
            """
        )
        columns = {str(row[0]): str(row[1]) for row in cursor.fetchall()}
    for required_column in (
        "username",
        "password",
        "first_name",
        "last_name",
        "faculty",
        "group",
    ):
        assert columns[required_column] == "NO"


@pytest.mark.django_db
def test_qa_identities_cover_roles_and_inconsistent_database_states(
    qa_identities: QaIdentities,
) -> None:
    assert set(qa_identities.by_code) == {
        "AN",
        "R1",
        "R2",
        "L",
        "L2",
        "A",
        "SU",
        "X",
        "NR",
        "M1",
        "M2",
        "M3",
        "M4",
        "M5",
    }
    assert qa_identities.by_code["AN"] is None
    for reader in (qa_identities.r1, qa_identities.r2):
        assert UserRole.objects.get(pk=reader.pk).role == "reader"
        assert reader.is_staff is False
    for librarian in (qa_identities.librarian, qa_identities.librarian2):
        assert UserRole.objects.get(pk=librarian.pk).role == "librarian"
        assert librarian.is_staff is True
    assert UserRole.objects.get(pk=qa_identities.admin.pk).role == "admin"
    assert qa_identities.admin.is_staff is True
    assert qa_identities.superuser.is_superuser is True
    assert UserRole.objects.get(pk=qa_identities.superuser.pk).role == "admin"
    assert qa_identities.inactive.is_active is False
    assert not UserRole.objects.filter(pk=qa_identities.no_role.pk).exists()

    assert UserRole.objects.get(pk=qa_identities.m1.pk).role == "reader"
    assert qa_identities.m1.is_staff is True
    assert qa_identities.m1.groups.count() == 1
    assert qa_identities.m1.user_permissions.filter(codename="delete_auditevent").exists()

    assert UserRole.objects.get(pk=qa_identities.m2.pk).role == "librarian"
    assert qa_identities.m2.is_staff is False
    assert qa_identities.m2.user_permissions.count() == 0

    assert UserRole.objects.get(pk=qa_identities.m3.pk).role == "admin"
    assert qa_identities.m3.is_staff is False
    assert qa_identities.m3.user_permissions.count() == 0

    assert not UserRole.objects.filter(pk=qa_identities.m4.pk).exists()
    assert qa_identities.m4.is_staff is True
    assert qa_identities.m4.groups.count() == 1
    assert qa_identities.m4.user_permissions.count() == 2

    assert not UserRole.objects.filter(pk=qa_identities.m5.pk).exists()
    assert qa_identities.m5.is_staff is True
    assert qa_identities.m5.is_superuser is True


@pytest.mark.django_db
def test_postgresql_user_and_userrole_constraints_by_sql(qa_identities: QaIdentities) -> None:
    user = qa_identities.r1
    other = qa_identities.r2
    required_fields = ("username", "first_name", "last_name", "faculty", "group")

    for field_name in required_fields:
        quoted = f'"{field_name}"'
        assert_sql_rejected(
            f"UPDATE accounts_user SET {quoted} = NULL WHERE id = %s",
            (user.pk,),
            sqlstate="23502",
        )
        assert_sql_rejected(
            f"UPDATE accounts_user SET {quoted} = %s WHERE id = %s",
            ("", user.pk),
            sqlstate="23514",
        )
        assert_sql_rejected(
            f"UPDATE accounts_user SET {quoted} = %s WHERE id = %s",
            ("   ", user.pk),
            sqlstate="23514",
        )
        assert_sql_rejected(
            f"UPDATE accounts_user SET {quoted} = %s WHERE id = %s",
            (f"  {field_name}  ", user.pk),
            sqlstate="23514",
        )

    assert_sql_rejected(
        "UPDATE accounts_user SET password = NULL WHERE id = %s",
        (user.pk,),
        sqlstate="23502",
    )

    # Empty patronymic is explicitly allowed.
    _execute("UPDATE accounts_user SET patronymic = %s WHERE id = %s", ("", user.pk))

    assert_sql_rejected(
        "UPDATE accounts_user SET username = %s WHERE id = %s",
        (user.username.upper(), other.pk),
        sqlstate="23505",
    )
    assert_sql_rejected(
        "UPDATE accounts_user SET username = %s WHERE id = %s",
        (user.username, other.pk),
        sqlstate="23505",
    )

    # UserRole is OneToOne (PK/unique) and only allows reader/librarian/admin.
    assert_sql_rejected(
        "INSERT INTO accounts_userrole (user_id, role) VALUES (%s, %s)",
        (user.pk, "reader"),
        sqlstate="23505",
    )
    assert_sql_rejected(
        "UPDATE accounts_userrole SET role = %s WHERE user_id = %s",
        ("owner", user.pk),
        sqlstate="23514",
    )
    assert_sql_rejected(
        "UPDATE accounts_userrole SET role = NULL WHERE user_id = %s",
        (user.pk,),
        sqlstate="23502",
    )
    assert_sql_rejected(
        "INSERT INTO accounts_userrole (user_id, role) VALUES (NULL, %s)",
        ("reader",),
        sqlstate="23502",
    )
    assert_sql_rejected(
        "INSERT INTO accounts_userrole (user_id, role) VALUES (%s, %s)",
        (qa_identities.no_role.pk, "owner"),
        sqlstate="23514",
    )
    with (
        pytest.raises(IntegrityError) as fk_exc_info,
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(
            "INSERT INTO accounts_userrole (user_id, role) VALUES (%s, %s)",
            (999_999_999, "reader"),
        )
    assert _sqlstate(fk_exc_info.value) == "23503"


@pytest.mark.django_db
def test_inv_11_due_date_local_boundary_insert_and_update_across_timezones(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    reader = qa_identities.r1
    issued_last_microsecond = datetime(2026, 12, 16, 18, 59, 59, 999999, tzinfo=UTC)
    issued_local_midnight = datetime(2026, 12, 16, 19, 0, 0, 0, tzinfo=UTC)
    local_dec16 = date(2026, 12, 16)
    local_dec17 = date(2026, 12, 17)
    assert issued_last_microsecond.astimezone(CLUB_TZ).date() == local_dec16
    assert issued_local_midnight.astimezone(CLUB_TZ).date() == local_dec17

    clock = ManagedClock(instant=issued_last_microsecond)
    assert clock.local_date() == local_dec16
    clock.set(issued_local_midnight)
    assert clock.local_date() == local_dec17

    for zone_name in ("UTC", "Asia/Yekaterinburg", "America/Los_Angeles"):
        with _session_timezone(zone_name):
            before_copy = _fresh_copy(qa_catalog, f"INV11-BEFORE-{zone_name}")
            before_loan_id = _insert_loan(
                copy_id=before_copy.pk,
                reader_id=reader.pk,
                issued_at=issued_last_microsecond,
                due_date=local_dec16,
            )
            assert before_loan_id > 0
            _assert_loan_insert_rejected(
                copy_id=_fresh_copy(qa_catalog, f"INV11-BEFORE-BAD-{zone_name}").pk,
                reader_id=reader.pk,
                issued_at=issued_last_microsecond,
                due_date=local_dec16 - timedelta(days=1),
            )

            midnight_copy = _fresh_copy(qa_catalog, f"INV11-MIDNIGHT-{zone_name}")
            midnight_loan_id = _insert_loan(
                copy_id=midnight_copy.pk,
                reader_id=reader.pk,
                issued_at=issued_local_midnight,
                due_date=local_dec17,
            )
            assert midnight_loan_id > 0
            _assert_loan_insert_rejected(
                copy_id=_fresh_copy(qa_catalog, f"INV11-MIDNIGHT-BAD-{zone_name}").pk,
                reader_id=reader.pk,
                issued_at=issued_local_midnight,
                due_date=local_dec16,
            )

            # UPDATE of due_date is checked.
            assert_sql_rejected(
                "UPDATE circulation_loan SET due_date = %s WHERE id = %s",
                (local_dec16 - timedelta(days=1), before_loan_id),
                sqlstate="23514",
            )

            # UPDATE shifting issued_at itself across local midnight is checked.
            assert_sql_rejected(
                "UPDATE circulation_loan SET issued_at = %s WHERE id = %s",
                (issued_local_midnight, before_loan_id),
                sqlstate="23514",
            )
            _execute(
                "UPDATE circulation_loan SET due_date = %s WHERE id = %s",
                (local_dec17, before_loan_id),
            )
            # Moving the same loan earlier (due_date still >= local date) is allowed.
            _execute(
                "UPDATE circulation_loan SET due_date = %s, issued_at = %s WHERE id = %s",
                (local_dec17, issued_last_microsecond, midnight_loan_id),
            )

            # A later UPDATE of issued_at that crosses the local boundary fails.
            later_loan_id = _insert_loan(
                copy_id=_fresh_copy(qa_catalog, f"INV11-SHIFT-{zone_name}").pk,
                reader_id=reader.pk,
                issued_at=issued_last_microsecond,
                due_date=local_dec16,
            )
            assert_sql_rejected(
                "UPDATE circulation_loan SET issued_at = %s WHERE id = %s",
                (issued_local_midnight, later_loan_id),
                sqlstate="23514",
            )


@pytest.mark.django_db
def test_inv_14_22_loan_status_closed_at_consistency_and_microseconds(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    reader = qa_identities.r1
    issued = datetime(2026, 12, 15, 10, 0, 0, 123456, tzinfo=UTC)
    due = issued.astimezone(CLUB_TZ).date() + timedelta(days=14)
    one_microsecond_before = issued - ONE_MICROSECOND

    active_loan_id = _insert_loan(
        copy_id=_fresh_copy(qa_catalog, "INV14-ACTIVE").pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=due,
        status="ACTIVE",
        closed_at=None,
    )
    assert active_loan_id > 0
    _assert_loan_insert_rejected(
        copy_id=_fresh_copy(qa_catalog, "INV14-ACTIVE-CLOSED-BAD").pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=due,
        status="ACTIVE",
        closed_at=issued,
    )
    assert_sql_rejected(
        "UPDATE circulation_loan SET closed_at = %s WHERE id = %s",
        (issued, active_loan_id),
        sqlstate="23514",
    )

    for status in ("RETURNED", "LOST", "CANCELLED"):
        reason = "QA cancellation reason" if status == "CANCELLED" else None
        assert_sql_rejected(
            "INSERT INTO circulation_loan "
            "(copy_id, reader_id, issued_at, due_date, status, closed_at, cancellation_reason) "
            "VALUES (%s, %s, %s, %s, %s, NULL, %s)",
            (
                _fresh_copy(qa_catalog, f"INV14-{status}-NULL").pk,
                reader.pk,
                issued,
                due,
                status,
                reason,
            ),
            sqlstate="23514",
        )
        _assert_loan_insert_rejected(
            copy_id=_fresh_copy(qa_catalog, f"INV14-{status}-MINUS1").pk,
            reader_id=reader.pk,
            issued_at=issued,
            due_date=due,
            status=status,
            closed_at=one_microsecond_before,
            cancellation_reason=reason,
        )
        allowed_id = _insert_loan(
            copy_id=_fresh_copy(qa_catalog, f"INV14-{status}-EQUAL").pk,
            reader_id=reader.pk,
            issued_at=issued,
            due_date=due,
            status=status,
            closed_at=issued,
            cancellation_reason=reason,
        )
        assert allowed_id > 0

        # UPDATE path: T-1µs fails, T succeeds.
        update_loan_id = _insert_loan(
            copy_id=_fresh_copy(qa_catalog, f"INV14-UPDATE-{status}").pk,
            reader_id=reader.pk,
            issued_at=issued,
            due_date=due,
            status="ACTIVE",
            closed_at=None,
        )
        assert_sql_rejected(
            "UPDATE circulation_loan SET status = %s, closed_at = %s, "
            "cancellation_reason = %s WHERE id = %s",
            (status, one_microsecond_before, reason, update_loan_id),
            sqlstate="23514",
        )
        _execute(
            "UPDATE circulation_loan SET status = %s, closed_at = %s, "
            "cancellation_reason = %s WHERE id = %s",
            (status, issued, reason, update_loan_id),
        )
        assert_sql_rejected(
            "UPDATE circulation_loan SET closed_at = %s WHERE id = %s",
            (one_microsecond_before, update_loan_id),
            sqlstate="23514",
        )
        _execute(
            "UPDATE circulation_loan SET closed_at = %s WHERE id = %s",
            (issued + ONE_MICROSECOND, update_loan_id),
        )


@pytest.mark.django_db
def test_inv_01_12_13_20_database_constraints(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
    qa_loans: QaLoans,
) -> None:
    reader = qa_identities.r1
    other_reader = qa_identities.r2
    issued = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
    due = issued.astimezone(CLUB_TZ).date() + timedelta(days=14)

    # INV-01: at most one ACTIVE loan per copy.
    active_copy = qa_catalog.copies.ok
    active_loan_id = _insert_loan(
        copy_id=active_copy.pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=due,
        status="ACTIVE",
        closed_at=None,
    )
    assert active_loan_id > 0
    error = assert_sql_rejected(
        _LOAN_INSERT_SQL,
        _loan_params(
            copy_id=active_copy.pk,
            reader_id=other_reader.pk,
            issued_at=issued + timedelta(seconds=1),
            due_date=due,
            status="ACTIVE",
            closed_at=None,
        ),
        sqlstate="23505",
    )
    assert (
        "circulation_loan_one_active_per_copy" in str(error)
        or "duplicate key" in str(error).lower()
    )

    # INV-12: mandatory category and non-blank trimmed title.
    book = qa_catalog.book_with_authors
    assert_sql_rejected(
        "UPDATE catalog_book SET category_id = NULL WHERE id = %s",
        (book.pk,),
        sqlstate="23502",
    )
    assert_sql_rejected(
        "INSERT INTO catalog_book (title, category_id, isbn, archived_at) "
        "VALUES (%s, NULL, %s, NULL)",
        ("QA Book Null Category", ""),
        sqlstate="23502",
    )
    for invalid_title in ("", "   ", " QA padded title "):
        assert_sql_rejected(
            "UPDATE catalog_book SET title = %s WHERE id = %s",
            (invalid_title, book.pk),
            sqlstate="23514",
        )
    assert_sql_rejected(
        "UPDATE catalog_book SET title = NULL WHERE id = %s",
        (book.pk,),
        sqlstate="23502",
    )

    # INV-13: BookCopy requires a book and globally unique trimmed inventory_number.
    ok_copy = qa_catalog.copies.ok
    assert_sql_rejected(
        "UPDATE catalog_bookcopy SET book_id = NULL WHERE id = %s",
        (ok_copy.pk,),
        sqlstate="23502",
    )
    assert_sql_rejected(
        _COPY_INSERT_SQL,
        (qa_catalog.duplicate_isbn_first.pk, ok_copy.inventory_number),
        sqlstate="23505",
    )
    assert_sql_rejected(
        _COPY_INSERT_SQL,
        (qa_catalog.duplicate_isbn_first.pk, f" {ok_copy.inventory_number} "),
        sqlstate="23514",
    )
    assert_sql_rejected(
        _COPY_INSERT_SQL,
        (qa_catalog.duplicate_isbn_first.pk, "   "),
        sqlstate="23514",
    )
    damaged_copy = qa_catalog.copies.damaged
    assert_sql_rejected(
        "UPDATE catalog_bookcopy SET inventory_number = %s WHERE id = %s",
        (ok_copy.inventory_number, damaged_copy.pk),
        sqlstate="23505",
    )
    assert_sql_rejected(
        "UPDATE catalog_bookcopy SET inventory_number = %s WHERE id = %s",
        (" QA-UNPADDED ", damaged_copy.pk),
        sqlstate="23514",
    )

    # INV-20: return idempotency unique by (actor_id, key), not globally by key.
    key = uuid4()
    closed_at = qa_loans.returned.closed_at
    assert closed_at is not None
    _execute(
        _RETURN_RECORD_INSERT_SQL,
        (
            qa_identities.librarian.pk,
            key,
            qa_loans.returned.pk,
            "OK",
            closed_at,
            issued,
        ),
    )
    assert_sql_rejected(
        _RETURN_RECORD_INSERT_SQL,
        (
            qa_identities.librarian.pk,
            key,
            qa_loans.lost.pk,
            "OK",
            closed_at,
            issued,
        ),
        sqlstate="23505",
    )
    _execute(
        _RETURN_RECORD_INSERT_SQL,
        (
            qa_identities.librarian2.pk,
            key,
            qa_loans.cancelled.pk,
            "DAMAGED",
            closed_at,
            issued,
        ),
    )


@pytest.mark.django_db(transaction=True)
def test_concurrency_harness_uses_independent_backends_and_timeouts(
    concurrency_harness: ConcurrencyHarness,
) -> None:
    def probe() -> dict[str, object]:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            row = cursor.fetchone()
            assert row is not None
            return {"pid": int(row[0])}

    left, right = concurrency_harness.run_pair(probe, probe)
    assert left.error_type is None, left.error_message
    assert right.error_type is None, right.error_message
    assert left.backend_pid is not None
    assert right.backend_pid is not None
    assert left.backend_pid != right.backend_pid
    assert left.lock_timeout == "10s"
    assert left.statement_timeout == "15s"
    assert right.lock_timeout == "10s"
    assert right.statement_timeout == "15s"
    assert left.value == {"pid": left.backend_pid}
    assert right.value == {"pid": right.backend_pid}
