from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, cast
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pybreaker  # pyright: ignore[reportMissingTypeStubs]
from django.db import transaction
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
)

from accounts.models import CollegeDivision, CollegeGroup

DEFAULT_API_BASE_URL = "https://timetable.sielom.ru/api"
DEFAULT_TIMEOUT_SECONDS = 10.0
_USER_AGENT = "SredaLibraryDirectorySync/1.0 (+https://library-system.sr3da.ru)"


@dataclass(frozen=True, slots=True)
class DivisionDTO:
    external_id: str
    name: str
    short_name: str = ""


@dataclass(frozen=True, slots=True)
class GroupDTO:
    external_id: str
    name: str
    course: str = ""
    division_external_id: str = ""


@dataclass(frozen=True, slots=True)
class SyncResult:
    divisions_upserted: int
    divisions_deactivated: int
    groups_upserted: int
    groups_deactivated: int


class DirectorySyncError(Exception):
    """Base error for college directory synchronization."""


class DirectoryTemporaryError(DirectorySyncError):
    """Transient upstream/network failure that may succeed on retry."""

    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class DirectoryPermanentError(DirectorySyncError):
    """Non-retryable upstream response or schema error."""


class DirectoryCircuitOpenError(DirectorySyncError):
    """Raised immediately when the circuit breaker is open."""


class CollegeDirectoryPort(Protocol):
    def fetch_divisions(self) -> tuple[DivisionDTO, ...]: ...

    def fetch_groups(self) -> tuple[GroupDTO, ...]: ...


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    raw = header_value.strip()
    try:
        parsed = float(raw)
    except ValueError:
        return None
    return max(0.0, parsed)


def _clean_str(value: object, *, max_len: int) -> str:
    if value is None:
        return ""
    return str(value).strip()[:max_len]


def _parse_divisions(payload: object) -> tuple[DivisionDTO, ...]:
    if not isinstance(payload, list):
        raise DirectoryPermanentError("Divisions payload must be a JSON list.")
    result: list[DivisionDTO] = []
    seen: set[str] = set()
    for raw_item in cast(list[object], payload):
        if not isinstance(raw_item, dict):
            continue
        item = cast(dict[str, Any], raw_item)
        external_id = (
            _clean_str(item.get("id_1c"), max_len=64)
            or _clean_str(item.get("id"), max_len=64)
            or _clean_str(item.get("_id"), max_len=64)
        )
        name = _clean_str(item.get("name"), max_len=255)
        if not external_id or not name or external_id in seen:
            continue
        seen.add(external_id)
        short_name = _clean_str(item.get("abb_name"), max_len=64)
        result.append(DivisionDTO(external_id=external_id, name=name, short_name=short_name))
    return tuple(result)


def _parse_groups(payload: object) -> tuple[GroupDTO, ...]:
    if not isinstance(payload, list):
        raise DirectoryPermanentError("Groups payload must be a JSON list.")
    result: list[GroupDTO] = []
    seen: set[str] = set()
    for raw_item in cast(list[object], payload):
        if not isinstance(raw_item, dict):
            continue
        item = cast(dict[str, Any], raw_item)
        external_id = (
            _clean_str(item.get("id"), max_len=64)
            or _clean_str(item.get("id_1c"), max_len=64)
            or _clean_str(item.get("_id"), max_len=64)
        )
        name = _clean_str(item.get("name"), max_len=64)
        if not external_id or not name or external_id in seen:
            continue
        seen.add(external_id)
        course = _clean_str(item.get("course"), max_len=16)
        division_external_id = _clean_str(item.get("divisionId"), max_len=64)
        result.append(
            GroupDTO(
                external_id=external_id,
                name=name,
                course=course,
                division_external_id=division_external_id,
            )
        )
    return tuple(result)


class TimetableSielomAdapter:
    """HTTP adapter for https://timetable.sielom.ru/api (ADR-0023)."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_API_BASE_URL,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds

    def _get_json(self, path: str) -> object:
        url = f"{self._base_url}/{path.lstrip('/')}"
        request = Request(
            url,
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
            method="GET",
        )
        try:
            with urlopen(request, timeout=self._timeout_seconds) as response:
                body = response.read()
        except HTTPError as exc:
            status = int(exc.code)
            if status == 429 or 500 <= status <= 599:
                retry_after = _parse_retry_after(exc.headers.get("Retry-After"))
                raise DirectoryTemporaryError(
                    f"Upstream HTTP {status} for {path}",
                    retry_after_seconds=retry_after,
                ) from exc
            raise DirectoryPermanentError(f"Upstream HTTP {status} for {path}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise DirectoryTemporaryError(
                f"Network error for {path}: {type(exc).__name__}"
            ) from exc

        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DirectoryPermanentError(f"Invalid JSON payload from {path}") from exc

    def fetch_divisions(self) -> tuple[DivisionDTO, ...]:
        return _parse_divisions(self._get_json("/divisions"))

    def fetch_groups(self) -> tuple[GroupDTO, ...]:
        return _parse_groups(self._get_json("/groups"))


class CollegeDirectorySyncService:
    """Synchronize college divisions/groups with pybreaker + tenacity."""

    def __init__(
        self,
        port: CollegeDirectoryPort,
        *,
        breaker: pybreaker.CircuitBreaker | None = None,
        max_attempts: int = 3,
        max_wait_seconds: float = 8.0,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] | None = None,
    ) -> None:
        self._port = port
        self._breaker = breaker or pybreaker.CircuitBreaker(
            fail_max=3,
            reset_timeout=60,
            exclude=[DirectoryPermanentError],
        )
        self._max_attempts = max(1, max_attempts)
        self._max_wait_seconds = max(0.0, max_wait_seconds)
        self._sleep = sleep
        self._jitter = jitter or (lambda: random.uniform(0.0, 1.0))

    def _wait_for_retry(self, retry_state: RetryCallState) -> float:
        outcome = retry_state.outcome
        if outcome is not None:
            exc = outcome.exception()
            if isinstance(exc, DirectoryTemporaryError) and exc.retry_after_seconds is not None:
                return min(self._max_wait_seconds, max(0.0, exc.retry_after_seconds))
        exponential = min(
            self._max_wait_seconds, float(2 ** max(0, retry_state.attempt_number - 1))
        )
        return min(self._max_wait_seconds, exponential + max(0.0, self._jitter()))

    def _call_with_resilience[T](self, fn: Callable[[], T]) -> T:
        retrying = Retrying(
            stop=stop_after_attempt(self._max_attempts),
            retry=retry_if_exception_type(DirectoryTemporaryError),
            wait=self._wait_for_retry,
            sleep=self._sleep,
            reraise=True,
        )
        for attempt in retrying:
            with attempt:
                try:
                    return self._breaker.call(fn)
                except pybreaker.CircuitBreakerError as exc:
                    raise DirectoryCircuitOpenError(
                        "College directory circuit breaker is open."
                    ) from exc
        raise DirectorySyncError("Retry loop terminated unexpectedly.")  # pragma: no cover

    def sync(self) -> SyncResult:
        divisions = self._call_with_resilience(self._port.fetch_divisions)
        groups = self._call_with_resilience(self._port.fetch_groups)

        if not divisions:
            raise DirectoryPermanentError("Upstream returned empty divisions list; aborting sync.")
        if not groups:
            raise DirectoryPermanentError("Upstream returned empty groups list; aborting sync.")

        with transaction.atomic():
            division_map: dict[str, CollegeDivision] = {}
            fetched_division_ids: set[str] = set()
            for div in divisions:
                obj, _ = CollegeDivision.objects.update_or_create(
                    external_id=div.external_id,
                    defaults={
                        "name": div.name,
                        "short_name": div.short_name,
                        "is_active": True,
                    },
                )
                division_map[div.external_id] = obj
                fetched_division_ids.add(div.external_id)

            divisions_deactivated = (
                CollegeDivision.objects.filter(is_active=True)
                .exclude(external_id__in=fetched_division_ids)
                .update(is_active=False)
            )

            fetched_group_ids: set[str] = set()
            for grp in groups:
                CollegeGroup.objects.update_or_create(
                    external_id=grp.external_id,
                    defaults={
                        "name": grp.name,
                        "course": grp.course,
                        "division": division_map.get(grp.division_external_id),
                        "is_active": True,
                    },
                )
                fetched_group_ids.add(grp.external_id)

            groups_deactivated = (
                CollegeGroup.objects.filter(is_active=True)
                .exclude(external_id__in=fetched_group_ids)
                .update(is_active=False)
            )

        return SyncResult(
            divisions_upserted=len(divisions),
            divisions_deactivated=int(divisions_deactivated),
            groups_upserted=len(groups),
            groups_deactivated=int(groups_deactivated),
        )
