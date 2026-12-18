"""New, independent SPEC v2 admission probes for opscore@109e57b.

Run from a checkout of the pinned repository:
    python -m pytest /absolute/path/to/test_opscore_admission_109e57b.py -q

The assertions deliberately fail at 109e57b; they express the contract's
admission-time decision, including a state change while a run waits in queue.
No network or platform transport is involved.
"""

import threading
import time

from opscore.scheduler import Scheduler, TaskRegistry, Yielded


def _wait_until_queued(scheduler, timeout_s=2):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        # Inspect the waiting queue only for a deterministic test barrier.
        with scheduler._cond:
            if scheduler._waiters:
                return
        time.sleep(0.002)
    raise AssertionError("the contender never queued")


def _queued_result(scheduler, change_state, priority="scheduled"):
    holder = scheduler.run_begin("holder", priority="manual")
    assert hasattr(holder, "checkpoint")
    outcome = []
    contender = threading.Thread(
        target=lambda: outcome.append(scheduler.run_begin(
            "job", priority=priority, max_wait_s=2)),
        daemon=True,
    )
    contender.start()
    try:
        _wait_until_queued(scheduler)
        change_state()
    finally:
        holder.end()
        contender.join(timeout=3)
    assert not contender.is_alive() and len(outcome) == 1
    # If the implementation incorrectly granted a slot, release it so this
    # independent probe never leaves the scheduler occupied for later tests.
    if not isinstance(outcome[0], Yielded):
        outcome[0].end()
    return outcome[0]


def test_l0_opened_while_queued_blocks_at_slot_grant():
    state = {"b": {"breaker": {"open": False, "give_up": False, "level": 0}}}
    scheduler = Scheduler(state_reader=lambda: state, required_buckets=("b",))
    result = _queued_result(
        scheduler, lambda: state["b"]["breaker"].update(open=True))
    assert isinstance(result, Yielded) and result.reason == "breaker_open:b"


def test_scheduled_job_paused_while_queued_does_not_start(tmp_path):
    registry = TaskRegistry(tmp_path / "tasks.json")
    registry.register("holder")
    registry.register("job", cron="0 1 * * *")
    scheduler = Scheduler(registry=registry)
    result = _queued_result(scheduler, lambda: registry.pause("job"))
    assert isinstance(result, Yielded) and result.reason == "paused"


def test_configured_scheduler_requires_startup_before_admission(tmp_path):
    registry = TaskRegistry(tmp_path / "tasks.json")
    registry.register("job", cron="0 1 * * *")
    closed = {"b": {"breaker": {"open": False, "give_up": False, "level": 0}}}
    scheduler = Scheduler(registry=registry, state_reader=lambda: closed,
                          required_buckets=("b",))
    try:
        result = scheduler.run_begin("job", priority="scheduled")
    except Exception:
        return  # A documented not-started rejection can use an exception.
    if not isinstance(result, Yielded):
        result.end()
    assert isinstance(result, Yielded), "run admitted before cron reconciliation/startup"


def test_startup_cannot_silently_skip_required_cron_reconciliation(tmp_path):
    registry = TaskRegistry(tmp_path / "tasks.json")
    registry.register("job", cron="0 1 * * *")
    closed = {"b": {"breaker": {"open": False, "give_up": False, "level": 0}}}
    scheduler = Scheduler(registry=registry, state_reader=lambda: closed,
                          required_buckets=("b",))
    try:
        scheduler.startup()  # No apply_cron callback: required stage is absent.
    except Exception:
        return  # Rejecting incomplete startup is acceptable.
    try:
        result = scheduler.run_begin("job", priority="scheduled")
    except Exception:
        return
    if not isinstance(result, Yielded):
        result.end()
    assert isinstance(result, Yielded), "run admitted after skipped reconciliation"
