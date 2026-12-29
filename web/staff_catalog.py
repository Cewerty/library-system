"""Composition wrappers for guarded catalog operations used by staff Admin.

`catalog` must not import `circulation`, so catalog ModelAdmin views call
these small functions from the `web` composition layer. The circulation and
catalog imports happen inside the calls to keep the module import graph free
of cycles during Django Admin autodiscovery.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from django.core.exceptions import PermissionDenied

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser


class StaffCatalogError(Exception):
    """Controlled refusal from a guarded staff catalog operation."""


_MESSAGE_MAP: dict[str, str] = {
    "book has active loans": "Нельзя архивировать книгу с активными займами.",
    "copy is on loan": "Экземпляр находится в активном займе: операция недоступна.",
    "book is archived": "Книга в архиве: операция с экземпляром недоступна.",
    "book or copy is archived": "Книга или экземпляр в архиве: смена статуса недоступна.",
    "operation conflicts with current state": "Операция запрещена текущим состоянием записи.",
    "invalid catalog operation": "Недопустимый переход статуса экземпляра.",
    "unknown loan, reader, book or copy": "Запись не найдена.",
    "copy is unavailable": "Экземпляр недоступен для операции.",
}


def _translate(message: str, default: str) -> str:
    cleaned = message.strip()
    if cleaned in _MESSAGE_MAP:
        return _MESSAGE_MAP[cleaned]
    return default


def _handle_guarded_error(exc: Exception, *, default: str) -> StaffCatalogError:
    return StaffCatalogError(_translate(str(exc), default))


def archive_book(actor: AbstractBaseUser, book_id: int, *, correlation_id: UUID) -> None:
    from catalog.contracts import CatalogError
    from catalog.permissions import CatalogPermissionError
    from circulation.contracts import CirculationError
    from circulation.services import CirculationService

    try:
        CirculationService().archive_book(actor, book_id, correlation_id=correlation_id)
    except CatalogPermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    except (CirculationError, CatalogError) as exc:
        raise _handle_guarded_error(
            exc,
            default="Операция с книгой запрещена.",
        ) from exc


def restore_book(actor: AbstractBaseUser, book_id: int, *, correlation_id: UUID) -> None:
    from catalog.contracts import CatalogError
    from catalog.permissions import CatalogPermissionError
    from circulation.contracts import CirculationError
    from circulation.services import CirculationService

    try:
        CirculationService().restore_book(actor, book_id, correlation_id=correlation_id)
    except CatalogPermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    except (CirculationError, CatalogError) as exc:
        raise _handle_guarded_error(
            exc,
            default="Операция с книгой запрещена.",
        ) from exc


def archive_book_copy(actor: AbstractBaseUser, copy_id: int, *, correlation_id: UUID) -> None:
    from catalog.contracts import CatalogError
    from catalog.permissions import CatalogPermissionError
    from circulation.contracts import CirculationError
    from circulation.services import CirculationService

    try:
        CirculationService().archive_book_copy(actor, copy_id, correlation_id=correlation_id)
    except CatalogPermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    except (CirculationError, CatalogError) as exc:
        raise _handle_guarded_error(
            exc,
            default="Операция с экземпляром запрещена.",
        ) from exc


def restore_book_copy(actor: AbstractBaseUser, copy_id: int, *, correlation_id: UUID) -> None:
    from catalog.contracts import CatalogError
    from catalog.permissions import CatalogPermissionError
    from circulation.contracts import CirculationError
    from circulation.services import CirculationService

    try:
        CirculationService().restore_book_copy(actor, copy_id, correlation_id=correlation_id)
    except CatalogPermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    except (CirculationError, CatalogError) as exc:
        raise _handle_guarded_error(
            exc,
            default="Операция с экземпляром запрещена.",
        ) from exc


def transition_book_copy(
    actor: AbstractBaseUser,
    copy_id: int,
    *,
    target_status: str,
    correlation_id: UUID,
) -> None:
    from catalog.contracts import CatalogError
    from catalog.permissions import CatalogPermissionError
    from circulation.contracts import CirculationError
    from circulation.services import CirculationService

    try:
        CirculationService().transition_book_copy(
            actor,
            copy_id,
            target_status=target_status,
            correlation_id=correlation_id,
        )
    except CatalogPermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    except (CirculationError, CatalogError) as exc:
        raw_message = str(exc).strip()
        if raw_message in {"operation conflicts with current state", "invalid catalog operation"}:
            raise StaffCatalogError("Недопустимый переход статуса экземпляра.") from exc
        raise StaffCatalogError(
            _translate(raw_message, "Недопустимый переход статуса экземпляра.")
        ) from exc


__all__ = [
    "StaffCatalogError",
    "archive_book",
    "archive_book_copy",
    "restore_book",
    "restore_book_copy",
    "transition_book_copy",
]
