"""Regression probe for opscore@1935022 after admission denial at slot hand-off.

Run from a checkout of this exact pin:
    python -m pytest /absolute/path/to/test_opscore_queue_cleanup_1935022.py -q

The test uses a deterministic queue barrier and a local L0 state reader. It
proves that a denied waiter must leave the heap so later new work can start.
"""

import threading
import time

from opscore.scheduler import Scheduler, TaskRegistry, Yielded


def test_denied_waiter_leaves_queue_and_later_new_work_starts(tmp_path):
    reg = TaskRegistry(tmp_path / "registry.json")
    reg.register("holder")
    reg.register("waiter")
    reg.register("later")
    state = {"b": {"breaker": {"open": False, "give_up": False, "level": 0}}}
    sch = Scheduler(registry=reg, state_reader=lambda: state,
                    required_buckets=("b",))
    sch.startup()  # No cron entries; legitimate production configuration.
    holder = sch.run_begin("holder", priority="manual")
    results = []
    worker = threading.Thread(
        target=lambda: results.append(
            sch.run_begin("waiter", priority="scheduled", max_wait_s=1)),
        daemon=True)
    worker.start()
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        with sch._cond:  # Synchronization barrier, not a production API.
            if sch._waiters:
                break
        time.sleep(0.002)
    else:
        holder.end()
        raise AssertionError("waiter did not enter queue")
    state["b"]["breaker"]["open"] = True
    holder.end()
    worker.join(timeout=2)
    assert not worker.is_alive() and len(results) == 1
    assert isinstance(results[0], Yielded)
    assert results[0].reason == "breaker_open:b"

    # Once L0 closes, the rejected waiter must no longer occupy a heap entry.
    state["b"]["breaker"]["open"] = False
    later = sch.run_begin("later", priority="scheduled", max_wait_s=0.05)
    if not isinstance(later, Yielded):
        later.end()
    assert not isinstance(later, Yielded), (
        f"a stale denied waiter blocked new work: {later.reason}")
    assert sch.is_idle()
