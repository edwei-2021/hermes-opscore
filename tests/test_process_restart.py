"""程序級重啟證據（覆核 0527262-B1）：舊程序被真殺掉，新程序空槽受理新活。"""
import json
import subprocess
import sys
import time
from pathlib import Path

REPO = str(Path(__file__).resolve().parents[1])
CHILD_HOLD = f"""
import sys, time
sys.path.insert(0, {REPO!r})
from opscore.scheduler import Scheduler
sch = Scheduler()
slot = sch.run_begin("old", priority="scheduled")
open(sys.argv[1], "w").write("holding")
time.sleep(60)
"""
CHILD_NEW = f"""
import json, sys
sys.path.insert(0, {{REPO!r}})
from pathlib import Path
from opscore.scheduler import Scheduler, TaskRegistry, Yielded
# 覆核 R5-B1：走**生產配置**（注册表＋L0 受理閘），非裸 Scheduler。
reg = TaskRegistry(Path(sys.argv[2]) / "tasks.json")
reg.register("fresh")
closed = {{"b": {{"breaker": {{"open": False, "give_up": False, "level": 0}}}}}}
sch = Scheduler(registry=reg, state_reader=lambda: closed,
                required_buckets=("b",))
y = sch.run_begin("fresh", priority="scheduled")   # 未 startup→必須擋
not_started_gate = isinstance(y, Yielded) and y.reason == "not_started"
sch.startup()          # 新程序＝空 runtime（R2）；無 cron 條目可略對帳
slot = sch.run_begin("fresh", priority="scheduled")
ok = hasattr(slot, "checkpoint")
slot.end("done")
json.dump({{"granted": ok, "idle": sch.is_idle(),
            "not_started_gate": not_started_gate,
            "events": [e[0] for e in sch.events]}}, open(sys.argv[1], "w"))
"""


def test_old_process_killed_new_process_accepts_new_work(tmp_path):
    m1, m2 = tmp_path / "child1", tmp_path / "child2"
    child = subprocess.Popen([sys.executable, "-c", CHILD_HOLD, str(m1)])
    try:
        for _ in range(100):
            if m1.exists():
                break
            time.sleep(0.05)
        assert m1.exists(), "舊程序未起槽"
    finally:
        child.kill()   # POSIX＝SIGKILL∕Windows＝TerminateProcess（跨平台殺）
        child.wait(timeout=10)
    r = subprocess.run(
        [sys.executable, "-c", CHILD_NEW.replace("{REPO!r}", repr(REPO)),
         str(m2), str(tmp_path)], timeout=60)
    assert r.returncode == 0
    doc = json.loads(m2.read_text(encoding="utf-8"))
    assert doc["granted"] is True and doc["idle"] is True
    assert doc["not_started_gate"] is True    # 生產配置：startup 前先擋
    assert doc["events"] == ["admission_denied", "slot_begin", "slot_end"]
    # 零舊記憶∕零重發
