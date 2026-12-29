from __future__ import annotations

import json
from email.message import Message
from typing import cast
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import pybreaker  # pyright: ignore[reportMissingTypeStubs]
import pytest
from django.test import Client
from django.urls import reverse

from accounts.directory import (
    CollegeDirectorySyncService,
    DirectoryCircuitOpenError,
    DirectoryPermanentError,
    DirectoryTemporaryError,
    DivisionDTO,
    GroupDTO,
    TimetableSielomAdapter,
)
from accounts.models import CollegeDivision, CollegeGroup

SAMPLE_DIVISIONS = [
    {
        "_id": "11008e3c-3b6f-461f-9a44-66c253a527cd",
        "id": "11008e3c-3b6f-461f-9a44-66c253a527cd",
        "id_1c": "7b6c3e68-2ccf-11ec-ae94-38d547e01962",
        "name": "№3, Захарова, 12",
        "abb_name": "№3,",
    }
]

SAMPLE_GROUPS = [
    {
        "_id": "2880d4a3-eafa-4f1a-a0d9-2a452edbe62c",
        "id": "2880d4a3-eafa-4f1a-a0d9-2a452edbe62c",
        "id_1c": "11c9937d-52f2-11ef-9fad-c83e5018f936",
        "name": "БД-24/9",
        "course": "3",
        "divisionId": "7b6c3e68-2ccf-11ec-ae94-38d547e01962",
    }
]


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


@pytest.mark.unit
def test_adapter_parses_real_timetable_payloads() -> None:
    adapter = TimetableSielomAdapter(
        base_url="https://timetable.sielom.ru/api", timeout_seconds=5.0
    )
    with patch(
        "accounts.directory.urlopen",
        return_value=_FakeResponse(json.dumps(SAMPLE_DIVISIONS).encode("utf-8")),
    ):
        divisions = adapter.fetch_divisions()
    assert divisions == (
        DivisionDTO(
            external_id="7b6c3e68-2ccf-11ec-ae94-38d547e01962",
            name="№3, Захарова, 12",
            short_name="№3,",
        ),
    )

    with patch(
        "accounts.directory.urlopen",
        return_value=_FakeResponse(json.dumps(SAMPLE_GROUPS).encode("utf-8")),
    ):
        groups = adapter.fetch_groups()
    assert groups == (
        GroupDTO(
            external_id="2880d4a3-eafa-4f1a-a0d9-2a452edbe62c",
            name="БД-24/9",
            course="3",
            division_external_id="7b6c3e68-2ccf-11ec-ae94-38d547e01962",
        ),
    )


@pytest.mark.unit
def test_adapter_maps_http_and_network_errors() -> None:
    adapter = TimetableSielomAdapter()

    headers = Message()
    headers["Retry-After"] = "3.5"
    err_429 = HTTPError("https://example.invalid/groups", 429, "Too Many Requests", headers, None)
    with (
        patch("accounts.directory.urlopen", side_effect=err_429),
        pytest.raises(DirectoryTemporaryError) as exc_429,
    ):
        adapter.fetch_groups()
    assert exc_429.value.retry_after_seconds == 3.5

    err_503 = HTTPError(
        "https://example.invalid/divisions", 503, "Service Unavailable", Message(), None
    )
    with (
        patch("accounts.directory.urlopen", side_effect=err_503),
        pytest.raises(DirectoryTemporaryError),
    ):
        adapter.fetch_divisions()

    with (
        patch("accounts.directory.urlopen", side_effect=URLError("dns failure")),
        pytest.raises(DirectoryTemporaryError),
    ):
        adapter.fetch_divisions()

    err_404 = HTTPError("https://example.invalid/divisions", 404, "Not Found", Message(), None)
    with (
        patch("accounts.directory.urlopen", side_effect=err_404),
        pytest.raises(DirectoryPermanentError),
    ):
        adapter.fetch_divisions()

    with (
        patch("accounts.directory.urlopen", return_value=_FakeResponse(b"{bad")),
        pytest.raises(DirectoryPermanentError),
    ):
        adapter.fetch_divisions()


class _SequencePort:
    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def fetch_divisions(self) -> tuple[DivisionDTO, ...]:
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        assert isinstance(item, tuple)
        return cast(tuple[DivisionDTO, ...], item)

    def fetch_groups(self) -> tuple[GroupDTO, ...]:
        return ()


@pytest.mark.unit
def test_sync_retries_temporary_errors_with_tenacity_and_respects_retry_after() -> None:
    sleeps: list[float] = []
    port = _SequencePort(
        [
            DirectoryTemporaryError("503"),
            DirectoryTemporaryError("429", retry_after_seconds=2.5),
            (DivisionDTO(external_id="d1", name="Отделение 1"),),
        ]
    )
    service = CollegeDirectorySyncService(
        port,
        breaker=pybreaker.CircuitBreaker(fail_max=5, reset_timeout=60),
        max_attempts=3,
        max_wait_seconds=8.0,
        sleep=sleeps.append,
        jitter=lambda: 0.25,
    )

    # Empty groups aborts AFTER divisions succeed with retry, keeping this a pure unit test.
    with pytest.raises(DirectoryPermanentError, match="empty groups"):
        service.sync()
    assert port.calls == 3
    assert sleeps == [1.25, 2.5]


@pytest.mark.unit
def test_sync_does_not_retry_permanent_error() -> None:
    sleeps: list[float] = []
    port = _SequencePort([DirectoryPermanentError("404")])
    service = CollegeDirectorySyncService(
        port,
        max_attempts=3,
        sleep=sleeps.append,
    )

    with pytest.raises(DirectoryPermanentError, match="404"):
        service.sync()
    assert port.calls == 1
    assert sleeps == []


@pytest.mark.unit
def test_circuit_breaker_opens_and_short_circuits() -> None:
    port = _SequencePort(
        [
            DirectoryTemporaryError("down 1"),
            DirectoryTemporaryError("down 2"),
            DirectoryTemporaryError("down 3"),
        ]
    )
    service = CollegeDirectorySyncService(
        port,
        breaker=pybreaker.CircuitBreaker(fail_max=2, reset_timeout=60),
        max_attempts=3,
        sleep=lambda _s: None,
    )

    with pytest.raises(DirectoryCircuitOpenError):
        service.sync()
    assert port.calls == 2

    with pytest.raises(DirectoryCircuitOpenError):
        service.sync()
    assert port.calls == 2


class _StaticPort:
    def __init__(
        self,
        divisions: tuple[DivisionDTO, ...],
        groups: tuple[GroupDTO, ...],
    ) -> None:
        self._divisions = divisions
        self._groups = groups

    def fetch_divisions(self) -> tuple[DivisionDTO, ...]:
        return self._divisions

    def fetch_groups(self) -> tuple[GroupDTO, ...]:
        return self._groups


@pytest.mark.django_db
def test_sync_upserts_links_deactivates_and_renders_datalist() -> None:
    div1 = DivisionDTO(external_id="id1c-3", name="№3, Захарова, 12", short_name="№3,")
    grp1 = GroupDTO(
        external_id="grp-1",
        name="БД-24/9",
        course="3",
        division_external_id="id1c-3",
    )
    grp2 = GroupDTO(
        external_id="grp-2",
        name="БД-25/9",
        course="2",
        division_external_id="id1c-3",
    )

    first = CollegeDirectorySyncService(_StaticPort((div1,), (grp1, grp2))).sync()
    assert first.divisions_upserted == 1
    assert first.groups_upserted == 2
    assert first.groups_deactivated == 0

    stored_group = CollegeGroup.objects.select_related("division").get(external_id="grp-1")
    assert stored_group.division is not None
    assert stored_group.division.external_id == "id1c-3"

    # Second sync drops grp-2 -> soft-deactivated, never deleted.
    second = CollegeDirectorySyncService(_StaticPort((div1,), (grp1,))).sync()
    assert second.groups_deactivated == 1
    assert CollegeGroup.objects.get(external_id="grp-2").is_active is False
    assert CollegeDivision.objects.filter(is_active=True).count() == 1

    # Empty upstream payload must abort without wiping local snapshot.
    with pytest.raises(DirectoryPermanentError):
        CollegeDirectorySyncService(_StaticPort((div1,), ())).sync()
    assert CollegeGroup.objects.filter(is_active=True).count() == 1

    # Registration form renders progressive-enhancement datalists.
    response = Client().get(reverse("web:accounts:register"))
    assert response.status_code == 200
    html = response.content.decode("utf-8")
    assert 'id="college-divisions-list"' in html
    assert "№3, Захарова, 12" in html
    assert "Отделение / корпус" in html
    assert 'id="college-groups-list"' in html
    assert 'id="college-groups-data"' in html
    assert "БД-24/9" in html
    assert "БД-25/9" not in html
