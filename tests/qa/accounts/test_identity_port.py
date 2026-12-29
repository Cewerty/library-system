"""Independent QA checks for the Identity Port local/fake adapter contract."""

from __future__ import annotations

from uuid import uuid4

import pytest

from accounts.contracts import IdentityPort
from accounts.identity import FakeIdentityAdapter, LocalIdentityAdapter
from accounts.models import UserRole
from accounts.runtime import get_identity_adapter
from tests.qa.accounts.helpers import QA_STRONG_PASSWORD, make_qa_user

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def test_qa_nfr_02_identity_port_local_and_fake_adapters_share_contract() -> None:
    active = make_qa_user(
        username=f"qa_identity_{uuid4().hex[:10]}",
        password=QA_STRONG_PASSWORD,
        role=UserRole.Role.READER.value,
    )
    inactive = make_qa_user(
        username=f"qa_identity_inactive_{uuid4().hex[:10]}",
        password=QA_STRONG_PASSWORD,
        role=UserRole.Role.READER.value,
        is_active=False,
    )
    assert active.pk is not None and inactive.pk is not None

    local: IdentityPort = LocalIdentityAdapter()
    fake: IdentityPort = FakeIdentityAdapter(
        {
            f"  {active.username.upper()}  ": (QA_STRONG_PASSWORD, active),
            inactive.username: (QA_STRONG_PASSWORD, inactive),
        }
    )

    for adapter in (local, fake):
        authenticated = adapter.authenticate(
            username=f"  {active.username.upper()}  ",
            password=QA_STRONG_PASSWORD,
        )
        assert authenticated is not None and authenticated.pk == active.pk
        assert adapter.authenticate(username=active.username, password="wrong") is None
        assert adapter.authenticate(username=inactive.username, password=QA_STRONG_PASSWORD) is None
        assert (
            adapter.authenticate(
                username=f"qa_missing_{uuid4().hex[:10]}",
                password=QA_STRONG_PASSWORD,
            )
            is None
        )
        assert adapter.authenticate(username="", password=QA_STRONG_PASSWORD) is None
        assert adapter.authenticate(username=active.username, password="") is None

    runtime_adapter = get_identity_adapter()
    assert isinstance(runtime_adapter, LocalIdentityAdapter)
