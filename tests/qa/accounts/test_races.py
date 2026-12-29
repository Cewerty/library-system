from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from accounts.contracts import TokenPair
from accounts.errors import InvalidTokenError
from accounts.models import RecoveryCode, RefreshSession, User, UserRole
from accounts.services import (
    DjangoUserAccessService,
    issue_recovery_code,
    redeem_recovery_code,
)
from accounts.tokens import JwtTokenService, TokenServiceConfig
from audit.models import AuditEvent
from tests.qa.accounts.helpers import QA_JWT_SECRET, QA_STRONG_PASSWORD, make_qa_user
from tests.qa.conftest import ConcurrencyHarness

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

T0 = datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC)
RECOVERY_BASE = datetime(2026, 12, 17, 10, 0, 0, tzinfo=UTC)


def _service(clock: list[datetime]) -> JwtTokenService:
    return JwtTokenService(
        TokenServiceConfig(
            secret_key=QA_JWT_SECRET,
            issuer="library-system",
            audience="library-api",
        ),
        clock=lambda: clock[0],
    )


def test_ac_auth_03_concurrent_refresh_rotation_single_winner_and_replay_revokes(
    concurrency_harness: ConcurrencyHarness,
) -> None:
    user = make_qa_user(
        username=f"qa_race_refresh_{uuid4().hex[:10]}",
        role=UserRole.Role.READER,
    )
    clock = [T0]
    service = _service(clock)
    pair = service.issue_session(user)
    other_pair = service.issue_session(user)

    left, right = concurrency_harness.run_pair(
        lambda: service.rotate_refresh(pair.refresh_token),
        lambda: service.rotate_refresh(pair.refresh_token),
    )
    successes = [worker for worker in (left, right) if worker.error_type is None]
    failures = [worker for worker in (left, right) if worker.error_type is not None]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].error_type == "RefreshReplayError"
    winner = successes[0].value
    assert isinstance(winner, TokenPair)
    assert winner.session_id == pair.session_id

    session = RefreshSession.objects.get(pk=pair.session_id)
    assert session.revoked_at is not None
    assert session.revoked_reason == RefreshSession.RevokedReason.REPLAY
    assert session.generation == 2
    with pytest.raises(InvalidTokenError):
        service.resolve_access(winner.access_token)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(winner.refresh_token)

    # The replay revokes only its own session; another session stays usable.
    other_session = RefreshSession.objects.get(pk=other_pair.session_id)
    assert other_session.revoked_at is None
    rotated_other = service.rotate_refresh(other_pair.refresh_token)
    assert rotated_other.session_id == other_pair.session_id
    assert service.resolve_access(rotated_other.access_token).pk == user.pk


def test_ac_auth_06_concurrent_recovery_code_redemption_single_winner(
    concurrency_harness: ConcurrencyHarness,
) -> None:
    reader = make_qa_user(
        username=f"qa_race_recovery_{uuid4().hex[:10]}",
        role=UserRole.Role.READER,
    )
    librarian = make_qa_user(
        username=f"qa_race_librarian_{uuid4().hex[:10]}",
        role=UserRole.Role.LIBRARIAN,
    )
    issued = issue_recovery_code(
        librarian,
        int(reader.pk),
        correlation_id=uuid4(),
        now=RECOVERY_BASE,
    )
    password_a = "qa-race-recovery-password-a-2026"
    password_b = "qa-race-recovery-password-b-2026"
    moment = RECOVERY_BASE + timedelta(minutes=1)

    left, right = concurrency_harness.run_pair(
        lambda: redeem_recovery_code(
            issued.code,
            password_a,
            correlation_id=uuid4(),
            now=moment,
        ),
        lambda: redeem_recovery_code(
            issued.code,
            password_b,
            correlation_id=uuid4(),
            now=moment,
        ),
    )
    successes = [worker for worker in (left, right) if worker.error_type is None]
    failures = [worker for worker in (left, right) if worker.error_type is not None]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].error_type == "InvalidRecoveryCodeError"
    assert isinstance(successes[0].value, User)
    winner_password = password_a if left.error_type is None else password_b

    reader.refresh_from_db()
    assert reader.check_password(winner_password)
    assert not reader.check_password(password_b if winner_password == password_a else password_a)
    assert not reader.check_password(QA_STRONG_PASSWORD)
    assert reader.auth_version == 1
    stored = RecoveryCode.objects.get(pk=issued.recovery_code.pk)
    assert stored.consumed_at == moment
    events = list(AuditEvent.objects.filter(action="user.recovery_completed"))
    assert len(events) == 1
    assert int(events[0].entity_id) == int(reader.pk)
    assert events[0].payload == {}


def test_ac_auth_07_concurrent_refresh_and_deactivation_leave_no_valid_tokens(
    concurrency_harness: ConcurrencyHarness,
) -> None:
    reader = make_qa_user(
        username=f"qa_race_deactivate_{uuid4().hex[:10]}",
        role=UserRole.Role.READER,
    )
    admin = make_qa_user(
        username=f"qa_race_admin_{uuid4().hex[:10]}",
        role=UserRole.Role.ADMIN,
    )
    clock = [T0]
    service = _service(clock)
    pair = service.issue_session(reader)
    admin_pk = int(admin.pk)
    reader_pk = int(reader.pk)

    def refresh() -> TokenPair:
        return service.rotate_refresh(pair.refresh_token)

    def deactivate() -> User:
        actor = User.objects.get(pk=admin_pk)
        return DjangoUserAccessService().deactivate_user(
            actor,
            reader_pk,
            correlation_id=uuid4(),
            now=RECOVERY_BASE,
        )

    refreshed, deactivated = concurrency_harness.run_pair(refresh, deactivate)
    assert deactivated.error_type is None
    assert isinstance(deactivated.value, User)
    reader.refresh_from_db()
    assert reader.is_active is False
    assert reader.auth_version == 1
    events = AuditEvent.objects.filter(action="user.deactivated", entity_id=reader_pk)
    assert events.count() == 1
    for session in RefreshSession.objects.filter(user_id=reader_pk):
        assert session.revoked_at is not None
    if refreshed.error_type is None:
        assert isinstance(refreshed.value, TokenPair)
        with pytest.raises(InvalidTokenError):
            service.resolve_access(refreshed.value.access_token)
        with pytest.raises(InvalidTokenError):
            service.rotate_refresh(refreshed.value.refresh_token)
    else:
        assert refreshed.error_type == "InvalidTokenError"
    with pytest.raises(InvalidTokenError):
        service.resolve_access(pair.access_token)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(pair.refresh_token)


def test_ac_auth_06_concurrent_refresh_and_recovery_completion_leave_no_valid_tokens(
    concurrency_harness: ConcurrencyHarness,
) -> None:
    reader = make_qa_user(
        username=f"qa_race_recovery_refresh_{uuid4().hex[:10]}",
        role=UserRole.Role.READER,
    )
    librarian = make_qa_user(
        username=f"qa_race_recovery_refresh_lib_{uuid4().hex[:10]}",
        role=UserRole.Role.LIBRARIAN,
    )
    issued = issue_recovery_code(
        librarian,
        int(reader.pk),
        correlation_id=uuid4(),
        now=RECOVERY_BASE,
    )
    clock = [T0]
    service = _service(clock)
    pair = service.issue_session(reader)
    new_password = "qa-race-recovery-refresh-password-2026"

    def refresh() -> TokenPair:
        return service.rotate_refresh(pair.refresh_token)

    def recover() -> User:
        return redeem_recovery_code(
            issued.code,
            new_password,
            correlation_id=uuid4(),
            now=RECOVERY_BASE + timedelta(minutes=1),
        )

    refreshed, recovered = concurrency_harness.run_pair(refresh, recover)
    assert recovered.error_type is None
    assert isinstance(recovered.value, User)
    reader.refresh_from_db()
    assert reader.auth_version == 1
    assert reader.check_password(new_password)
    assert AuditEvent.objects.filter(action="user.recovery_completed").count() == 1
    for session in RefreshSession.objects.filter(user_id=reader.pk):
        assert session.revoked_at is not None
    if refreshed.error_type is None:
        assert isinstance(refreshed.value, TokenPair)
        with pytest.raises(InvalidTokenError):
            service.resolve_access(refreshed.value.access_token)
        with pytest.raises(InvalidTokenError):
            service.rotate_refresh(refreshed.value.refresh_token)
    else:
        assert refreshed.error_type == "InvalidTokenError"
    with pytest.raises(InvalidTokenError):
        service.resolve_access(pair.access_token)
    with pytest.raises(InvalidTokenError):
        service.rotate_refresh(pair.refresh_token)
