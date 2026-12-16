from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from django.db import OperationalError
from django.test import Client

pytestmark = pytest.mark.unit


def test_healthz_does_not_require_database() -> None:
    response = Client().get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_ok_when_database_responds() -> None:
    cursor = MagicMock()
    cursor.fetchone.return_value = (1,)
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor

    with patch("config.views.connections") as connections:
        connections.__getitem__.return_value = connection
        response = Client().get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    cursor.execute.assert_called_once_with("SELECT 1")


def test_readyz_returns_503_when_database_is_unavailable() -> None:
    connection = MagicMock()
    connection.cursor.side_effect = OperationalError("database unavailable")

    with patch("config.views.connections") as connections:
        connections.__getitem__.return_value = connection
        response = Client().get("/readyz")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
