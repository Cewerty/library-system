from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import datetime, timedelta

from accounts.models import User
from catalog.models import BookCopy
from circulation.models import Loan
from tests.qa.fixtures.catalog import QaCatalog
from tests.qa.fixtures.clocks import CLUB_TZ

_counter = itertools.count(1)


@dataclass(frozen=True, slots=True)
class QaLoans:
    active: Loan
    returned: Loan
    lost: Loan
    cancelled: Loan

    @property
    def all(self) -> tuple[Loan, Loan, Loan, Loan]:
        return (self.active, self.returned, self.lost, self.cancelled)


def create_loans(*, reader: User, catalog: QaCatalog, now: datetime) -> QaLoans:
    """Create one loan per domain status with valid INV-11/14/22 fields."""

    number = next(_counter)
    issued_base = now - timedelta(days=6)
    due_base = issued_base.astimezone(CLUB_TZ).date() + timedelta(days=14)

    def copy(label: str, status: str) -> BookCopy:
        return BookCopy.objects.create(
            book=catalog.book_for_copies,
            inventory_number=f"QA-LOAN-{number}-{label}",
            status=status,
        )

    active = Loan.objects.create(
        copy=copy("ACTIVE", BookCopy.Status.OK),
        reader=reader,
        issued_at=issued_base,
        due_date=due_base,
        status=Loan.Status.ACTIVE,
        closed_at=None,
    )
    returned = Loan.objects.create(
        copy=copy("RETURNED", BookCopy.Status.OK),
        reader=reader,
        issued_at=issued_base,
        due_date=due_base,
        status=Loan.Status.RETURNED,
        closed_at=issued_base + timedelta(days=1),
    )
    lost = Loan.objects.create(
        copy=copy("LOST", BookCopy.Status.LOST),
        reader=reader,
        issued_at=issued_base,
        due_date=due_base,
        status=Loan.Status.LOST,
        closed_at=issued_base + timedelta(days=2),
    )
    cancelled = Loan.objects.create(
        copy=copy("CANCELLED", BookCopy.Status.OK),
        reader=reader,
        issued_at=issued_base,
        due_date=due_base,
        status=Loan.Status.CANCELLED,
        closed_at=issued_base + timedelta(hours=1),
        cancellation_reason="QA cancellation reason",
    )
    return QaLoans(
        active=active,
        returned=returned,
        lost=lost,
        cancelled=cancelled,
    )
