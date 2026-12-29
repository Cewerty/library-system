from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from django.contrib.auth.base_user import AbstractBaseUser
from django.utils import timezone

from circulation.constants import CLUB_TZ
from circulation.queries import active_loans


@dataclass(frozen=True, slots=True)
class ActiveLoanWarning:
    loan_id: int
    book_title: str
    due_date: date
    is_overdue: bool


def active_loans_for_user(actor: AbstractBaseUser, user_id: int) -> list[ActiveLoanWarning]:
    """Composition read query for the staff account deactivation warning.

    ``accounts`` must not import catalog/circulation; the staff auth admin
    views obtain this list through this neutral web composition layer, which
    uses the public circulation query (with its operator permission check).
    """

    today = timezone.now().astimezone(CLUB_TZ).date()
    loans = active_loans(actor).filter(reader_id=user_id).select_related("copy__book")
    return [
        ActiveLoanWarning(
            loan_id=int(loan.pk),
            book_title=loan.copy.book.title,
            due_date=loan.due_date,
            is_overdue=today > loan.due_date,
        )
        for loan in loans
    ]


__all__ = ["ActiveLoanWarning", "active_loans_for_user"]
