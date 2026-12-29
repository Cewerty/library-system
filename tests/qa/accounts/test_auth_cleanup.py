from __future__ import annotations

from datetime import UTC, datetime, timedelta
from io import StringIO
from uuid import uuid4

import pytest
from django.core.management import call_command

from accounts.models import RecoveryCode, RefreshSession, User, UserRole
from audit.models import AuditEvent
from catalog.models import Author, Book, BookCopy, Category
from circulation.models import Loan, ReturnIdempotencyRecord
from tests.qa.fixtures.catalog import QaCatalog
from tests.qa.fixtures.identities import QaIdentities
from tests.qa.fixtures.loans import QaLoans

pytestmark = pytest.mark.integration

FIXED_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
GRACE = timedelta(hours=24)
THRESHOLD = FIXED_NOW - GRACE


def _make_session(user: User, absolute_expires_at: datetime) -> RefreshSession:
    created_at = absolute_expires_at - timedelta(hours=8)
    refresh_expires_at = absolute_expires_at - timedelta(minutes=30)
    return RefreshSession.objects.create(
        user=user,
        generation=1,
        created_at=created_at,
        refresh_expires_at=refresh_expires_at,
        absolute_expires_at=absolute_expires_at,
    )


def _make_recovery_code(
    user: User,
    issued_by: User,
    expires_at: datetime,
) -> RecoveryCode:
    return RecoveryCode.objects.create(
        user=user,
        issued_by=issued_by,
        code_hash=f"qa-hash-{uuid4().hex}",
        created_at=expires_at - timedelta(minutes=15),
        expires_at=expires_at,
        consumed_at=expires_at - timedelta(minutes=10),
    )


@pytest.mark.django_db
def test_cleanup_auth_state_strict_24h_boundaries_and_preserves_domain_records(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
    qa_loans: QaLoans,
) -> None:
    reader = qa_identities.r1
    admin = qa_identities.admin
    librarian = qa_identities.librarian
    assert reader.pk is not None and admin.pk is not None and librarian.pk is not None
    returned_loan = qa_loans.returned
    assert returned_loan.closed_at is not None

    audit_event = AuditEvent.objects.create(
        actor=reader,
        action="user.profile_updated",
        entity_type="user",
        entity_id=int(reader.pk),
        correlation_id=uuid4(),
        payload={"changed_fields": ["first_name"]},
    )
    return_record = ReturnIdempotencyRecord.objects.create(
        actor=librarian,
        key=uuid4(),
        loan=returned_loan,
        copy_status=ReturnIdempotencyRecord.CopyStatus.OK,
        closed_at=returned_loan.closed_at,
    )

    deleted_session = _make_session(reader, THRESHOLD - timedelta(seconds=1))
    boundary_session = _make_session(reader, THRESHOLD)
    kept_session = _make_session(reader, THRESHOLD + timedelta(seconds=1))

    deleted_code = _make_recovery_code(reader, admin, THRESHOLD - timedelta(seconds=1))
    boundary_code = _make_recovery_code(reader, admin, THRESHOLD)
    kept_code = _make_recovery_code(reader, admin, THRESHOLD + timedelta(seconds=1))

    reader_password_before = User.objects.get(pk=reader.pk).password
    model_counts_before = {
        "user": User.objects.count(),
        "role": UserRole.objects.count(),
        "audit": AuditEvent.objects.count(),
        "author": Author.objects.count(),
        "category": Category.objects.count(),
        "book": Book.objects.count(),
        "copy": BookCopy.objects.count(),
        "loan": Loan.objects.count(),
        "return_record": ReturnIdempotencyRecord.objects.count(),
    }

    output = StringIO()
    call_command("cleanup_auth_state", now=FIXED_NOW.isoformat(), stdout=output)
    text = output.getvalue()
    assert "refresh_sessions=1" in text
    assert "recovery_codes=1" in text

    assert not RefreshSession.objects.filter(pk=deleted_session.pk).exists()
    assert RefreshSession.objects.filter(pk=boundary_session.pk).exists()
    assert RefreshSession.objects.filter(pk=kept_session.pk).exists()
    assert not RecoveryCode.objects.filter(pk=deleted_code.pk).exists()
    assert RecoveryCode.objects.filter(pk=boundary_code.pk).exists()
    assert RecoveryCode.objects.filter(pk=kept_code.pk).exists()

    assert User.objects.filter(pk=reader.pk).exists()
    assert UserRole.objects.filter(pk=reader.pk).exists()
    assert AuditEvent.objects.filter(pk=audit_event.pk).exists()
    assert Author.objects.filter(pk=qa_catalog.author.pk).exists()
    assert Category.objects.filter(pk=qa_catalog.category.pk).exists()
    assert Book.objects.filter(pk=qa_catalog.book_with_authors.pk).exists()
    assert BookCopy.objects.filter(pk=qa_loans.active.copy_id).exists()
    assert Loan.objects.filter(pk=qa_loans.active.pk).exists()
    assert ReturnIdempotencyRecord.objects.filter(pk=return_record.pk).exists()

    model_counts_after = {
        "user": User.objects.count(),
        "role": UserRole.objects.count(),
        "audit": AuditEvent.objects.count(),
        "author": Author.objects.count(),
        "category": Category.objects.count(),
        "book": Book.objects.count(),
        "copy": BookCopy.objects.count(),
        "loan": Loan.objects.count(),
        "return_record": ReturnIdempotencyRecord.objects.count(),
    }
    assert model_counts_after == model_counts_before
    assert User.objects.get(pk=reader.pk).password == reader_password_before
