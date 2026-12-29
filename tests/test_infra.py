from __future__ import annotations

from typing import Any

import pytest
from django.db import connection
from redis import Redis

from config.env import get_settings


@pytest.mark.integration
@pytest.mark.serial
@pytest.mark.django_db
def test_real_postgresql_18_connection() -> None:
    assert connection.vendor == "postgresql"
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('server_version_num')::int, current_database()")
        row = cursor.fetchone()

    assert row is not None
    assert row[0] >= 180000
    assert row[1] == get_settings().postgres_test_db


@pytest.mark.integration
def test_real_valkey_92_connection_with_resp2() -> None:
    client: Redis = Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        get_settings().valkey_url,
        protocol=2,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        assert client.ping() is True  # pyright: ignore[reportUnknownMemberType]
        server_info: dict[str, Any] = client.info("server")  # pyright: ignore[reportUnknownMemberType]
    finally:
        client.close()

    version = str(server_info.get("valkey_version") or server_info.get("redis_version") or "")
    assert version.startswith("9.2."), f"Expected Valkey 9.2, got {version!r}"
