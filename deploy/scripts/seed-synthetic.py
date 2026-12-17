"""Seed synthetic OPS-01 restore-drill data into the local stand DB only.

Run inside the app container (stdin script, not interactive shell):
    docker compose ... exec -T app python - < deploy/scripts/seed-synthetic.py

Refuses to run unless the target database name is exactly ``library_ops01``.
Creates linked user/role, author/category/book/book_author, book_copy, active
loan and two AuditEvent rows (validated payloads). Idempotent.
"""

from __future__ import annotations

import os
from datetime import timedelta
from uuid import UUID

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.production")
django.setup()

from django.db import connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.models import User, UserRole  # noqa: E402
from audit.contracts import format_audit_date, format_audit_datetime  # noqa: E402
from audit.models import AuditEvent  # noqa: E402
from audit.recorder import DjangoAuditRecorder  # noqa: E402
from catalog.models import Author, Book, BookCopy, Category  # noqa: E402
from circulation.models import Loan  # noqa: E402

DB_NAME = str(connection.settings_dict["NAME"])
if DB_NAME != "library_ops01":
    raise SystemExit(f"refusing to seed non-stand database {DB_NAME!r}")

SYNTHETIC_PASSWORD = "synthetic-local-only-password-ops01"
CORRELATION_ID = UUID("11111111-1111-4111-8111-111111111111")

with transaction.atomic():
    user = User.objects.filter(username="ops01_synthetic_reader").first()
    if user is None:
        user = User(
            username="ops01_synthetic_reader",
            first_name="Синтетический",
            last_name="Читатель",
            faculty="Тестовый факультет",
            group="OPS-01",
        )
        user.set_password(SYNTHETIC_PASSWORD)
        user.save()
    UserRole.objects.get_or_create(user=user, defaults={"role": UserRole.Role.READER})

    author, _ = Author.objects.get_or_create(name="OPS-01 Synthetic Author")
    category, _ = Category.objects.get_or_create(name="OPS-01 Synthetic Category")
    book, _ = Book.objects.get_or_create(
        title="OPS-01 synthetic book",
        defaults={"category": category, "isbn": "OPS01-SYN-ISBN"},
    )
    book.authors.add(author)
    copy, _ = BookCopy.objects.get_or_create(
        inventory_number="OPS01-SYN-001",
        defaults={"book": book, "status": BookCopy.Status.OK},
    )

    loan = Loan.objects.filter(copy=copy, status=Loan.Status.ACTIVE).first()
    if loan is None:
        issued_at = timezone.now()
        loan = Loan.objects.create(
            copy=copy,
            reader=user,
            issued_at=issued_at,
            due_date=timezone.localdate() + timedelta(days=14),
            status=Loan.Status.ACTIVE,
            closed_at=None,
            cancellation_reason=None,
        )

    recorder = DjangoAuditRecorder()
    if not AuditEvent.objects.filter(
        correlation_id=CORRELATION_ID, action="user.registered"
    ).exists():
        recorder.record(
            actor=user,
            action="user.registered",
            entity_type="user",
            entity_id=user.pk,
            correlation_id=CORRELATION_ID,
            payload={},
        )
    if not AuditEvent.objects.filter(correlation_id=CORRELATION_ID, action="loan.issued").exists():
        recorder.record(
            actor=user,
            action="loan.issued",
            entity_type="loan",
            entity_id=loan.pk,
            correlation_id=CORRELATION_ID,
            payload={
                "reader_id": user.pk,
                "copy_id": copy.pk,
                "issued_at": format_audit_datetime(loan.issued_at),
                "due_date": format_audit_date(loan.due_date),
            },
        )

print(
    f'{{"event":"synthetic_seed","database":"{DB_NAME}","user_id":{user.pk},'
    f'"role":"reader","book_id":{book.pk},"copy_id":{copy.pk},"loan_id":{loan.pk},'
    f'"audit_events":2,"correlation_id":"{CORRELATION_ID}"}}'
)
