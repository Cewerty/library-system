from __future__ import annotations

import pytest

from catalog.fsm import (
    BookCopyStateMachine,
    InvalidBookCopyTransition,
    apply_copy_status_transition,
    is_transition_allowed,
)
from catalog.models import BookCopy

pytestmark = pytest.mark.unit

STATUSES = ("OK", "DAMAGED", "LOST", "WRITTEN_OFF")
ALLOWED_PAIRS = frozenset(
    {
        ("OK", "DAMAGED"),
        ("OK", "LOST"),
        ("OK", "WRITTEN_OFF"),
        ("DAMAGED", "OK"),
        ("DAMAGED", "LOST"),
        ("DAMAGED", "WRITTEN_OFF"),
        ("LOST", "OK"),
        ("LOST", "DAMAGED"),
        ("LOST", "WRITTEN_OFF"),
    }
)


@pytest.mark.parametrize(
    ("status_before", "status_after"),
    [(status_before, status_after) for status_before in STATUSES for status_after in STATUSES],
)
def test_inv15_transition_matrix_matches_adr_0008(status_before: str, status_after: str) -> None:
    expected = (status_before, status_after) in ALLOWED_PAIRS
    assert is_transition_allowed(status_before, status_after) is expected


def test_fsm_executes_allowed_transitions_and_keeps_written_off_terminal() -> None:
    machine = BookCopyStateMachine(start_value="OK")
    machine.send("mark_damaged")  # pyright: ignore[reportUnknownMemberType]
    assert list(machine.configuration_values) == ["DAMAGED"]
    machine.send("mark_ok")  # pyright: ignore[reportUnknownMemberType]
    assert list(machine.configuration_values) == ["OK"]
    machine.send("write_off")  # pyright: ignore[reportUnknownMemberType]
    assert list(machine.configuration_values) == ["WRITTEN_OFF"]
    assert machine.is_terminated is True
    with pytest.raises(machine.TransitionNotAllowed):
        machine.send("mark_ok")  # pyright: ignore[reportUnknownMemberType]


def test_apply_copy_status_transition_mutates_in_memory_copy_only_when_allowed() -> None:
    copy = BookCopy(book_id=1, inventory_number="SYN-1", status=BookCopy.Status.OK)
    result = apply_copy_status_transition(copy, "DAMAGED")
    assert result is copy
    assert copy.status == "DAMAGED"

    before = copy.status
    with pytest.raises(InvalidBookCopyTransition):
        apply_copy_status_transition(copy, "WRITTEN_OFF_INVALID")
    assert copy.status == before

    copy.status = BookCopy.Status.WRITTEN_OFF
    for target in STATUSES:
        with pytest.raises(InvalidBookCopyTransition):
            apply_copy_status_transition(copy, target)
        assert copy.status == "WRITTEN_OFF"
