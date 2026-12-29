from __future__ import annotations

from statemachine import State, StateMachine
from statemachine.exceptions import TransitionNotAllowed

from catalog.models import BookCopy

BOOK_COPY_STATUSES: frozenset[str] = frozenset(BookCopy.Status.values)
LOAN_CLOSURE_STATUSES: frozenset[str] = frozenset(
    {
        BookCopy.Status.OK.value,
        BookCopy.Status.DAMAGED.value,
        BookCopy.Status.LOST.value,
    }
)


class InvalidBookCopyTransition(ValueError):
    """Requested BookCopy status transition is not allowed by ADR-0008."""

    def __init__(self, status_before: str, status_after: str) -> None:
        self.status_before = status_before
        self.status_after = status_after
        super().__init__(
            f"Недопустимый переход статуса экземпляра: {status_before} -> {status_after}."
        )


class BookCopyStateMachine(StateMachine):
    """BookCopy FSM (ADR-0008, INV-15) built on python-statemachine V3.

    Allowed transitions:
      OK -> DAMAGED | LOST | WRITTEN_OFF
      DAMAGED -> OK | LOST | WRITTEN_OFF
      LOST -> OK | DAMAGED | WRITTEN_OFF
      WRITTEN_OFF -> (terminal, no ordinary transitions)
    """

    ok = State(name="OK", value=BookCopy.Status.OK.value, initial=True)
    damaged = State(name="DAMAGED", value=BookCopy.Status.DAMAGED.value)
    lost = State(name="LOST", value=BookCopy.Status.LOST.value)
    written_off = State(
        name="WRITTEN_OFF",
        value=BookCopy.Status.WRITTEN_OFF.value,
        final=True,
    )

    mark_damaged = ok.to(damaged) | lost.to(damaged)
    mark_ok = damaged.to(ok) | lost.to(ok)
    mark_lost = ok.to(lost) | damaged.to(lost)
    write_off = ok.to(written_off) | damaged.to(written_off) | lost.to(written_off)


_STATUS_EVENTS: dict[str, str] = {
    BookCopy.Status.OK.value: "mark_ok",
    BookCopy.Status.DAMAGED.value: "mark_damaged",
    BookCopy.Status.LOST.value: "mark_lost",
    BookCopy.Status.WRITTEN_OFF.value: "write_off",
}


def is_transition_allowed(status_before: str, status_after: str) -> bool:
    """Return whether the FSM permits the transition without touching a model."""

    event = _STATUS_EVENTS.get(status_after)
    if event is None or status_before not in BOOK_COPY_STATUSES:
        return False
    machine = BookCopyStateMachine(start_value=status_before)
    try:
        machine.send(event)  # pyright: ignore[reportUnknownMemberType]
    except TransitionNotAllowed:
        return False
    return True


def apply_copy_status_transition(copy: BookCopy, target_status: str) -> BookCopy:
    """Apply a validated FSM transition to the in-memory BookCopy instance.

    The caller is responsible for persisting the model inside the surrounding
    atomic block. A rejected transition leaves the copy status unchanged.
    """

    event = _STATUS_EVENTS.get(target_status)
    status_before = copy.status
    if event is None or target_status not in BOOK_COPY_STATUSES:
        raise InvalidBookCopyTransition(status_before, target_status)
    machine = BookCopyStateMachine(model=copy, state_field="status")
    try:
        machine.send(event)  # pyright: ignore[reportUnknownMemberType]
    except TransitionNotAllowed as exc:
        raise InvalidBookCopyTransition(status_before, target_status) from exc
    return copy
