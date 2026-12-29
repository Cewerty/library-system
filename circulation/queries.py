from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Count, Exists, OuterRef, QuerySet
from django.db.models.functions import Lower
from django.utils import timezone

from accounts.models import User
from accounts.normalization import normalize_username
from catalog.models import BookCopy
from circulation.constants import CLUB_TZ
from circulation.contracts import CirculationNotFoundError, OwnLoanView
from circulation.models import Loan
from circulation.permissions import require_operator


def available_counts(book_ids: Sequence[int]) -> Mapping[int, int]:
    """Count available copies per non-archived book (INV-04/AC-CAT-01/09).

    Available = non-archived BookCopy with status=OK and no ACTIVE Loan, for a
    non-archived Book. Result contains every requested book_id with 0 default.
    Computed in SQL; no stored counter or ON_LOAN status.
    """

    requested_ids = {int(book_id) for book_id in book_ids}
    result: dict[int, int] = {book_id: 0 for book_id in requested_ids}
    if not requested_ids:
        return result
    active_loan = Loan.objects.filter(copy_id=OuterRef("pk"), status=Loan.Status.ACTIVE)
    rows = (
        BookCopy.objects.filter(
            book_id__in=requested_ids,
            archived_at__isnull=True,
            status=BookCopy.Status.OK,
            book__archived_at__isnull=True,
        )
        .annotate(_has_active_loan=Exists(active_loan))
        .filter(_has_active_loan=False)
        .values("book_id")
        .annotate(_count=Count("pk"))
    )
    for row in rows:
        book_id = int(row["book_id"])  # type: ignore[arg-type]
        count = int(row["_count"])  # type: ignore[arg-type]
        result[book_id] = count
    return result


def available_count(book_id: int) -> int:
    return int(available_counts([book_id]).get(book_id, 0))


def own_loans(reader_id: int) -> Sequence[OwnLoanView]:
    """Return all loans of one reader with computed overdue flag.

    The caller must pass the authenticated reader's server-side ID; it must
    never take reader_id from an untrusted URL/query parameter for a reader.
    Overdue = status ACTIVE and current Asia/Yekaterinburg date > due_date.
    """

    local_today = timezone.now().astimezone(CLUB_TZ).date()
    loans = (
        Loan.objects.filter(reader_id=reader_id)
        .select_related("copy__book")
        .order_by("-issued_at", "-id")
    )
    views: list[OwnLoanView] = []
    for loan in loans:
        book = loan.copy.book
        views.append(
            OwnLoanView(
                loan_id=int(loan.pk),
                book_id=int(book.pk),
                book_title=book.title,
                issued_at=loan.issued_at,
                due_date=loan.due_date,
                status=loan.status,
                closed_at=loan.closed_at,
                is_overdue=(
                    loan.status == Loan.Status.ACTIVE.value and local_today > loan.due_date
                ),
            )
        )
    return views


def default_due_date() -> date:
    return timezone.now().astimezone(CLUB_TZ).date() + timedelta(days=14)


def active_loans(actor: AbstractBaseUser) -> QuerySet[Loan]:
    require_operator(actor)
    return Loan.objects.filter(status=Loan.Status.ACTIVE).order_by("due_date", "id")


def overdue_loans(actor: AbstractBaseUser) -> QuerySet[Loan]:
    return active_loans(actor).filter(due_date__lt=timezone.now().astimezone(CLUB_TZ).date())


@dataclass(frozen=True, slots=True)
class ReaderDetails:
    reader_id: int
    first_name: str
    last_name: str
    patronymic: str
    faculty: str
    group: str


def reader_by_username(actor: AbstractBaseUser, username: str) -> ReaderDetails:
    require_operator(actor)
    user = (
        User.objects.alias(key=Lower("username"))
        .only("first_name", "last_name", "patronymic", "faculty", "group")
        .filter(key=normalize_username(username))
        .first()
    )
    if user is None:
        raise CirculationNotFoundError("unknown reader")
    return ReaderDetails(
        user.pk, user.first_name, user.last_name, user.patronymic, user.faculty, user.group
    )
