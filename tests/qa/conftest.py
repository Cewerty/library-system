from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier, BrokenBarrierError, Event, Lock

import pytest
from django.db import connections

from tests.qa.fixtures.catalog import QaCatalog, create_catalog
from tests.qa.fixtures.clocks import ManagedClock
from tests.qa.fixtures.identities import QaIdentities, create_identities
from tests.qa.fixtures.loans import QaLoans, create_loans


@dataclass(frozen=True, slots=True)
class ConcurrencyWorkerResult:
    name: str
    backend_pid: int | None
    lock_timeout: str | None
    statement_timeout: str | None
    value: object | None = None
    error_type: str | None = None
    error_message: str | None = None


class ConcurrencyHarness:
    """Runs two operations on independent PostgreSQL connections.

    Synchronization uses ``threading.Barrier`` plus an ``Event`` abort signal;
    there is intentionally no ``time.sleep`` anywhere in the harness.
    """

    LOCK_TIMEOUT = "10s"
    STATEMENT_TIMEOUT = "15s"

    def __init__(self, timeout: float = 30.0) -> None:
        self.timeout = timeout

    def run_pair(
        self,
        left: Callable[[], object],
        right: Callable[[], object],
    ) -> tuple[ConcurrencyWorkerResult, ConcurrencyWorkerResult]:
        barrier = Barrier(2, timeout=self.timeout)
        abort = Event()
        pids: dict[str, int] = {}
        pids_lock = Lock()

        def worker(
            name: str,
            operation: Callable[[], object],
        ) -> ConcurrencyWorkerResult:
            backend_pid: int | None = None
            lock_timeout: str | None = None
            statement_timeout: str | None = None
            try:
                # Django connections are thread-local; this thread owns its connection.
                connections.close_all()
                db_connection = connections["default"]
                db_connection.ensure_connection()
                with db_connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT set_config('lock_timeout', %s, false)",
                        [self.LOCK_TIMEOUT],
                    )
                    cursor.execute(
                        "SELECT set_config('statement_timeout', %s, false)",
                        [self.STATEMENT_TIMEOUT],
                    )
                    cursor.execute("SELECT pg_backend_pid()")
                    pid_row = cursor.fetchone()
                    if pid_row is None:
                        raise RuntimeError("PostgreSQL did not return pg_backend_pid().")
                    backend_pid = int(pid_row[0])
                    cursor.execute("SHOW lock_timeout")
                    lock_row = cursor.fetchone()
                    cursor.execute("SHOW statement_timeout")
                    statement_row = cursor.fetchone()
                    if lock_row is None or statement_row is None:
                        raise RuntimeError("PostgreSQL did not return timeout settings.")
                    lock_timeout = str(lock_row[0])
                    statement_timeout = str(statement_row[0])

                if lock_timeout != self.LOCK_TIMEOUT:
                    raise RuntimeError(f"Unexpected lock_timeout: {lock_timeout!r}")
                if statement_timeout != self.STATEMENT_TIMEOUT:
                    raise RuntimeError(f"Unexpected statement_timeout: {statement_timeout!r}")

                with pids_lock:
                    pids[name] = backend_pid

                try:
                    barrier.wait()
                except BrokenBarrierError as exc:
                    abort.set()
                    raise RuntimeError("Sibling worker failed before the barrier.") from exc
                if abort.is_set():
                    raise RuntimeError("Sibling worker aborted before the operation.")
                value = operation()
                return ConcurrencyWorkerResult(
                    name=name,
                    backend_pid=backend_pid,
                    lock_timeout=lock_timeout,
                    statement_timeout=statement_timeout,
                    value=value,
                )
            except Exception as exc:
                abort.set()
                barrier.abort()
                return ConcurrencyWorkerResult(
                    name=name,
                    backend_pid=backend_pid,
                    lock_timeout=lock_timeout,
                    statement_timeout=statement_timeout,
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
            finally:
                connections.close_all()

        operations: tuple[tuple[str, Callable[[], object]], ...] = (
            ("left", left),
            ("right", right),
        )
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="qa-concurrency") as pool:
            futures = [pool.submit(worker, name, operation) for name, operation in operations]
            results = [future.result(timeout=self.timeout + 5.0) for future in futures]

        if len(pids) != 2:
            raise AssertionError(f"Expected two worker backend PIDs, got {pids!r}")
        if len(set(pids.values())) != 2:
            raise AssertionError(f"Concurrency workers shared one PostgreSQL backend: {pids!r}")
        return results[0], results[1]


@pytest.fixture
def managed_clock() -> ManagedClock:
    return ManagedClock()


@pytest.fixture
def qa_identities() -> QaIdentities:
    return create_identities()


@pytest.fixture
def qa_catalog(managed_clock: ManagedClock) -> QaCatalog:
    return create_catalog(now=managed_clock.now())


@pytest.fixture
def qa_loans(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
    managed_clock: ManagedClock,
) -> QaLoans:
    return create_loans(
        reader=qa_identities.r1,
        catalog=qa_catalog,
        now=managed_clock.now(),
    )


@pytest.fixture
def concurrency_harness() -> ConcurrencyHarness:
    return ConcurrencyHarness()
