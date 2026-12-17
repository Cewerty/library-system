from __future__ import annotations

from contextlib import nullcontext
from datetime import timedelta
from typing import cast
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.utils import timezone

from accounts.models import User
from audit.recorder import DjangoAuditRecorder
from catalog.contracts import LocalCatalogOperations
from catalog.models import Book, BookCopy
from circulation.models import Loan
from circulation.services import CirculationService


class _FakeCatalog:
    def __init__(self, copy: BookCopy, steps: list[str], loan: Loan) -> None:
        self.copy = copy
        self.steps = steps
        self.loan = loan

    def apply_loan_copy_status_local(
        self,
        actor: object,
        copy_id: int,
        *,
        target_status: str,
        correlation_id: object,
    ) -> BookCopy:
        del actor, correlation_id
        assert copy_id == self.copy.pk
        assert self.loan.status != "ACTIVE" and self.loan.closed_at is not None
        self.steps.append(target_status)
        self.copy.status = target_status
        return self.copy


@pytest.mark.unit
@pytest.mark.parametrize(("target", "event"), [("LOST", "loan.lost"), ("DAMAGED", "loan.returned")])
def test_transition_follows_closure_and_has_one_loan_event(target: str, event: str) -> None:
    actor = User(pk=1)
    copy = BookCopy(pk=2, status="OK")
    loan = Loan(
        pk=3, reader_id=4, copy=copy, status="ACTIVE", issued_at=timezone.now() - timedelta(days=1)
    )
    steps: list[str] = []
    catalog = cast(LocalCatalogOperations, _FakeCatalog(copy, steps, loan))
    service = CirculationService(catalog=catalog)
    correlation = uuid4()
    with (
        patch("circulation.services._operation", return_value=nullcontext()),
        patch("circulation.services.require_operator"),
        patch("circulation.services._lock_parents", return_value=(Book(), copy)),
        patch("circulation.services.Loan.objects") as loans,
        patch("circulation.idempotency.transaction.atomic", return_value=nullcontext()),
        patch("circulation.idempotency.find_replay_result", return_value=None),
        patch("circulation.idempotency.save_return_result"),
        patch.object(loan, "save"),
        patch.object(copy, "refresh_from_db"),
        patch.object(DjangoAuditRecorder, "record") as record,
    ):
        loans.select_for_update.return_value.get.return_value = loan
        loans.select_for_update.return_value.filter.return_value.first.return_value = loan
        loans.get.return_value = loan
        if target == "LOST":
            service.mark_loan_lost(actor, loan_id=loan.pk, correlation_id=correlation)
            assert loan.status == "LOST"
        else:
            service.return_loan(
                actor,
                loan_id=loan.pk,
                copy_status=target,
                idempotency_key=uuid4(),
                correlation_id=correlation,
            )
            assert loan.status == "RETURNED"
        record.assert_called_once()
        assert record.call_args.kwargs["action"] == event
        assert record.call_args.kwargs["correlation_id"] == correlation
        assert record.call_args.kwargs["payload"]["copy_status_before"] == "OK"
        assert record.call_args.kwargs["payload"]["copy_status_after"] == target
        assert steps == [target]
