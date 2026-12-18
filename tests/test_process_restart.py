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
sys.path.insert(0, {REPO!r})
from opscore.scheduler import Scheduler
sch = Scheduler()          # 新程序＝空 runtime（R2）
slot = sch.run_begin("fresh", priority="scheduled")
ok = hasattr(slot, "checkpoint")
slot.end("done")
json.dump({{"granted": ok, "idle": sch.is_idle(),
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
    r = subprocess.run([sys.executable, "-c", CHILD_NEW, str(m2)], timeout=60)
    assert r.returncode == 0
    doc = json.loads(m2.read_text(encoding="utf-8"))
    assert doc["granted"] is True and doc["idle"] is True
    assert doc["events"] == ["slot_begin", "slot_end"]   # 零舊記憶∕零重發
