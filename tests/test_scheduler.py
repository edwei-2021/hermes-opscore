"""SPEC v2 §2 驗收：重啟邊界（R2）、slot 語意（C3）、L0 冷卻（C2）、watchdog（C5）。"""
import threading
import time

import pytest
from conftest import ENV, build  # noqa: F401  (ENV 供 _env 使用)

from opscore.errors import OpscoreError
from opscore.l0 import new_run_block_reason
from opscore.scheduler import FSM, Scheduler, TaskRegistry
from opscore.watchdog import Watchdog


# ---- 重啟邊界（覆核 focused acceptance #1/#2） ---------------------------
def test_replacement_process_starts_with_empty_slots(tmp_path):
    calls = []
    old = Scheduler()
    reg = TaskRegistry(tmp_path / "registry.json")
    reg.register("nightly", cron="0 3 * * *", entrypoint=lambda: calls.append(1))
    slot = old.run_begin("nightly", "scheduled")  # 舊程序佔槽＋已投放（模擬）
    assert not old.is_idle()
    # 程序被殺、替身起跑：全新物件＝空 slot；舊程序物件直接丟棄
    new = Scheduler()
    reg2 = TaskRegistry(tmp_path / "registry.json")
    s2 = new.run_begin("next_run", "interactive")
    assert s2.__class__.__name__ == "Slot"
    assert calls == []          # 絕不回呼舊 entrypoint
    assert not hasattr(new, "fsm_recover")


def test_pause_state_survives_restart_and_reconciles_future_cron(tmp_path):
    p = tmp_path / "registry.json"
    reg = TaskRegistry(p)
    reg.register("a", cron="0 1 * * *")
    reg.register("b", cron="0 2 * * *")
    reg.pause("b", restore_note="等 Ed 通知")
    reg2 = TaskRegistry(p)                    # 重啟＝重載期望狀態
    assert reg2.get("b")["paused"] is True
    assert reg2.get("b")["paused_history"][-1]["note"] == "等 Ed 通知"
    projected = {}
    reg2.reconcile_cron(lambda name, cron: projected.__setitem__(name, cron))
    assert projected == {"a": "0 1 * * *", "b": None}   # 未來排程依期望狀態


# ---- slot 語意（C3） -----------------------------------------------------
def test_bounded_wait_returns_yielded():
    sched = Scheduler()
    sched.run_begin("holder", "manual")
    y = sched.run_begin("queued", "scheduled", max_wait_s=0.05)
    assert y.__class__.__name__ == "Yielded" and y.reason == "slot_timeout"


def test_priority_overrides_fifo_arrival():
    sched = Scheduler()
    holder = sched.run_begin("busy", "scheduled")
    out = {}

    def go(key, prio):
        got = sched.run_begin(key, prio, max_wait_s=5)
        out[key] = got.__class__.__name__
        if got.__class__.__name__ == "Slot":
            got.end("done")

    t1 = threading.Thread(target=go, args=("sched_wait", "scheduled"))
    t1.start()
    time.sleep(0.1)                       # 確保先排隊
    t2 = threading.Thread(target=go, args=("inter_wait", "interactive"))
    t2.start()
    time.sleep(0.1)
    holder.end("done")                    # 讓出後：interactive 應插隊赢過先到的 scheduled
    t2.join(timeout=5)
    assert out.get("inter_wait") == "Slot"
    assert sched._owner is None or sched._owner.name == "sched_wait"
    t1.join(timeout=5)
    assert out.get("sched_wait") == "Slot"


def test_checkpoint_yield_and_notify_failure_does_not_block(tmp_path):
    sched = Scheduler()
    slot = sched.run_begin("bigjob", "scheduled", cost_class="expensive")
    notified = []

    def boom(reason):
        notified.append(reason)
        raise OpscoreError("target_forbidden", "通知被政策拒")

    assert sched.preempt("bigjob", "手動任務插隊", notify=boom) is True
    assert notified == ["手動任務插隊"]
    assert slot.checkpoint() is False      # 讓路點生效
    assert any(e[0] == "preempt_notify_failed" for e in sched.events)  # 記錄但照推進
    assert sched.preempt("nobody", "x") is False


def test_slot_end_twice_is_bad_state():
    sched = Scheduler()
    slot = sched.run_begin("x", "manual")
    slot.end("done")
    with pytest.raises(OpscoreError) as ei:
        slot.end("done")
    assert ei.value.code == "bad_state"


def test_fsm_chain_and_illegal_transition():
    f = FSM()
    for s in ("RUNNING", "FAILED", "COOLDOWN", "IDLE"):
        f.to(s)
    with pytest.raises(OpscoreError) as ei:
        FSM().to("DONE")                   # IDLE→DONE 非法
    assert ei.value.code == "bad_state"


# ---- L0 冷卻（C2，正典欄位） ---------------------------------------------
def _st(open_=False, level=0, until=None, protected=False, give_up=False):
    return {"breaker": {"open": open_, "level": level, "open_until_in_s": until,
                        "protected": protected, "give_up": give_up}}


def test_l0_closed_allows_new_run():
    assert new_run_block_reason(["tg"], lambda: {"tg": _st()}) is None


def test_l0_open_blocks():
    r = new_run_block_reason(["tg"], lambda: {"tg": _st(True, 1, 42.5)})
    assert r == "breaker_open:tg"


def test_l0_read_failure_never_means_closed():
    def boom():
        raise ConnectionError("socket")
    assert new_run_block_reason(["tg"], boom) == "l0_state_unavailable"
    assert new_run_block_reason(["tg"], lambda: {}) == "l0_state_unavailable:tg"


def test_l0_give_up_blocks_until_manual():
    assert new_run_block_reason(
        ["tg"], lambda: {"tg": _st(True, 3, None, True, True)}) == "breaker_give_up:tg"


def test_l0_multi_bucket_and_reread_after_expiry():
    reads = [{"tg": _st(True, 1, 5.0), "line": _st()},
             {"tg": _st(), "line": _st()}]
    it = iter(reads)
    assert new_run_block_reason(["tg", "line"], lambda: next(it)) == "breaker_open:tg"
    assert new_run_block_reason(["tg", "line"], lambda: next(it)) is None  # 到期重讀放行


# ---- watchdog（C5） ------------------------------------------------------
def test_watchdog_ok_alert_suppressed_and_argv_only():
    wd = Watchdog(now=lambda: 1000.0)
    with pytest.raises(OpscoreError):
        wd.register("bad", "echo hi")            # shell 字串一律拒
    wd.register("svc", ["true"], alert_channel="home", cooldown_s=300)
    assert wd.run("svc") == "ok"
    wd.register("dead", ["false"], alert_channel="home", cooldown_s=300)
    assert wd.run("dead") == "alert"
    assert wd.run("dead") == "suppressed"
    assert wd.suppressed_count["dead"] == 1
    with pytest.raises(OpscoreError):
        wd.run("nope")


def test_watchdog_pattern_timeout_and_callable():
    wd = Watchdog(timeout_s=0.3, now=lambda: 1.0)
    wd.register("echo", ["echo", "alive"], ok_pattern="alive")
    assert wd.run("echo") == "ok"
    wd.register("slow", ["sleep", "5"])
    assert wd.run("slow") == "alert"             # timeout→視為未活
    wd.register("fn", lambda: False, alert_channel="home", cooldown_s=0)
    assert wd.run("fn") == "alert"


# ---- 受理閘（覆核 0527262-B1） -------------------------------------------
def test_admission_paused_blocks_scheduled_only(tmp_path):
    reg = TaskRegistry(tmp_path / "t.json")
    reg.register("job", cron="0 7 * * *")
    reg.pause("job")
    sch = Scheduler(registry=reg)
    y = sch.run_begin("job", priority="scheduled")
    assert getattr(y, "reason", None) == "paused"
    s = sch.run_begin("job", priority="manual")   # 人手明確放行（SPEC §2）
    assert hasattr(s, "checkpoint")
    s.end("done")


def test_admission_l0_blocks_every_priority():
    st = {"b": {"breaker": {"open": True, "give_up": False, "level": 1}}}
    sch = Scheduler(state_reader=lambda: st, required_buckets=("b",))
    y = sch.run_begin("job", priority="interactive")
    assert getattr(y, "reason", None) == "breaker_open:b"
    st["b"]["breaker"]["open"] = False
    s = sch.run_begin("job", priority="interactive")
    assert hasattr(s, "checkpoint")
    s.end("done")


def test_startup_reconciles_future_cron_then_reads_l0(tmp_path):
    reg = TaskRegistry(tmp_path / "t.json")
    reg.register("job", cron="0 7 * * *")
    reg.register("off", cron="0 8 * * *")
    reg.pause("off")
    applied = {}
    sch = Scheduler(registry=reg, state_reader=lambda: {}, required_buckets=())
    info = sch.startup(apply_cron=lambda n, c: applied.__setitem__(n, c))
    assert applied == {"job": "0 7 * * *", "off": None}
    assert info["cron_reconciled"] is True


def test_watchdog_output_cap_bounds_reads(tmp_path):
    big = tmp_path / "big.py"
    big.write_text("import sys\nsys.stdout.write('x' * 5_000_000)\n",
                   encoding="utf-8")
    wd = Watchdog(timeout_s=15, max_output=1000)
    wd.register("cap", [__import__("sys").executable, str(big)],
                ok_pattern="x{1001}")   # 截到 1000 bytes→樣式必不中
    assert wd.run("cap") == "alert"     # 5MB 輸出只讀進 1000 bytes（記憶體有界）
