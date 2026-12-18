"""SPEC v2 §2：程序內排程。持久物只有任務註冊表（期望狀態）；slot∕FSM 不持久（R2）。

- 優先級正典 interactive(0) > manual(1) > scheduled(2)，同級 FIFO；有界等待→Yielded。
- 讓路點＝slot.checkpoint()；expensive 讓路前先發通知，通知失敗照推進（鐵律 9）。
- 無 fsm_recover∕無跨重啟佔位：新程序＝空 slot（啟動受理新工作）。
"""
import heapq
import itertools
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .errors import OpscoreError

PRIORITY = {"interactive": 0, "manual": 1, "scheduled": 2}
_TRANSITIONS = {
    "IDLE": {"RUNNING"},
    "RUNNING": {"DONE", "FAILED", "YIELDED"},
    "DONE": {"COOLDOWN", "IDLE"},
    "FAILED": {"COOLDOWN", "IDLE"},
    "YIELDED": {"IDLE"},
    "COOLDOWN": {"IDLE"},
}


class FSM:
    """程序內 run 狀態機（SPEC v2 §2）；無 recover API。"""

    def __init__(self):
        self.state = "IDLE"

    def to(self, new):
        if new not in _TRANSITIONS.get(self.state, set()):
            raise OpscoreError("bad_state", f"{self.state}->{new}")
        self.state = new
        return new


class TaskRegistry:
    """期望狀態（desired state）＝本層唯一持久物（原子寫 JSON）。"""

    _PERSIST = ("cron", "priority", "bucket_tags", "paused", "paused_history",
                "config", "cost_class")

    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.tasks = {}
        self._callables = {}  # name -> {"entrypoint":..., "notify":...}（程序內）
        if self.path.exists():
            try:
                with open(self.path, encoding="utf-8") as f:
                    self.tasks = json.load(f)["tasks"]
            except (OSError, ValueError, KeyError) as e:
                raise OpscoreError("bad_args", f"任務註冊表不可讀：{e}")

    def register(self, name, cron=None, priority="scheduled", bucket_tags=(),
                 entrypoint=None, config=None, cost_class="cheap", notify=None):
        if priority not in PRIORITY:
            raise OpscoreError("bad_args", f"priority 非法 {priority!r}")
        with self._lock:
            entry = self.tasks.setdefault(
                name, {"paused": False, "paused_history": []})
            entry.update({"cron": cron, "priority": priority,
                          "bucket_tags": list(bucket_tags),
                          "config": dict(config or {}), "cost_class": cost_class})
            self._callables[name] = {"entrypoint": entrypoint, "notify": notify}
            self._save_locked()

    def pause(self, name, restore_note=""):
        with self._lock:
            t = self._get_locked(name)
            t["paused"] = True
            t["paused_history"].append({"ts": round(time.time(), 3),
                                        "cron": t.get("cron"),
                                        "note": restore_note})
            self._save_locked()

    def resume(self, name):
        with self._lock:
            self._get_locked(name)["paused"] = False
            self._save_locked()

    def get(self, name):
        with self._lock:
            return dict(self._get_locked(name))

    def desired_schedule(self):
        with self._lock:
            return {n: t["cron"] for n, t in self.tasks.items()
                    if not t["paused"] and t.get("cron")}

    def reconcile_cron(self, apply_fn):
        """啟動冪等對帳（C5）：把**未來**排程投影到外部 cron 面；
        paused→apply_fn(name, None)。不承諾跨面原子交易。"""
        with self._lock:
            snapshot = {n: (None if t["paused"] else t.get("cron"))
                        for n, t in self.tasks.items()}
        for name, cron in snapshot.items():
            apply_fn(name, cron)

    def _get_locked(self, name):
        t = self.tasks.get(name)
        if t is None:
            raise OpscoreError("bad_args", f"未註冊任務 {name!r}")
        return t

    def _save_locked(self):
        payload = json.dumps(
            {"tasks": {n: {k: v for k, v in t.items() if k in self._PERSIST}
                       for n, t in self.tasks.items()}},
            ensure_ascii=False)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)


class Slot:
    def __init__(self, scheduler, name, priority, cost_class):
        self._scheduler = scheduler
        self.name = name
        self.priority = priority
        self.cost = cost_class
        self._yield = False
        self.ended = None

    def checkpoint(self):
        """True＝可繼續；False＝讓路已核准，任務應收尾。"""
        return not self._yield

    def end(self, status="done"):
        if status not in ("done", "failed", "yielded"):
            raise OpscoreError("bad_args", f"end status 非法 {status!r}")
        self._scheduler._release(self, status)


@dataclass
class Yielded:
    name: str
    reason: str
    waited_s: float


class Scheduler:
    def __init__(self, max_wait_s=30.0, now=time.monotonic):
        self.max_wait_s = max_wait_s
        self._now = now
        self._cond = threading.Condition()
        self._owner = None
        self._waiters = []  # heap of (prio, seq, waiter dict)
        self._seq = itertools.count()
        self.events = []

    def run_begin(self, name, priority="scheduled", cost_class="cheap",
                  max_wait_s=None):
        if priority not in PRIORITY:
            raise OpscoreError("bad_args", f"priority 非法 {priority!r}")
        if cost_class not in ("cheap", "expensive"):
            raise OpscoreError("bad_args", f"cost_class 非法 {cost_class!r}")
        wait = self.max_wait_s if max_wait_s is None else float(max_wait_s)
        t0 = self._now()
        deadline = t0 + wait
        with self._cond:
            waiter = {"name": name, "priority": priority,
                      "cost_class": cost_class, "tup": None}
            tup = (PRIORITY[priority], next(self._seq), waiter)
            waiter["tup"] = tup
            heapq.heappush(self._waiters, tup)
            while True:
                if self._owner is None and self._waiters[0][2] is waiter:
                    heapq.heappop(self._waiters)
                    self._owner = Slot(self, name, priority, cost_class)
                    self.events.append(("slot_begin", name, priority))
                    return self._owner
                remaining = deadline - self._now()
                if remaining <= 0:
                    self._waiters.remove(tup)
                    heapq.heapify(self._waiters)
                    self.events.append(("slot_timeout", name))
                    return Yielded(name=name, reason="slot_timeout",
                                   waited_s=round(self._now() - t0, 3))
                self._cond.wait(remaining)

    def _release(self, slot, status):
        with self._cond:
            if self._owner is not slot:
                raise OpscoreError("bad_state", "非佔槽者的 end")
            slot.ended = status
            self._owner = None
            self.events.append(("slot_end", slot.name, status))
            self._cond.notify_all()

    def preempt(self, name, reason, notify=None):
        """請求讓路：expensive 先發「預計等待」通知；通知失敗照推進（鐵律 9）。"""
        with self._cond:
            slot = self._owner
            if slot is None or slot.name != name:
                return False
            expensive = slot.cost == "expensive"
        if expensive and notify is not None:
            try:
                notify(reason)
            except Exception as e:  # noqa: BLE001 —— 通知失敗不阻塞讓路
                self.events.append(("preempt_notify_failed", name, repr(e)))
        with self._cond:
            if self._owner is slot:
                slot._yield = True
                self.events.append(("preempt_granted", name, reason))
                return True
            return False

    def is_idle(self):
        with self._cond:
            return self._owner is None and not self._waiters
