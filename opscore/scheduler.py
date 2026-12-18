"""SPEC v2 §2：程序內排程。持久物只有任務註冊表（期望狀態）；slot∕FSM 不持久（R2）。

- 優先級正典 interactive(0) > manual(1) > scheduled(2)，同級 FIFO；有界等待→Yielded。
- 讓路點＝slot.checkpoint()；expensive 讓路前先發通知，通知失敗照推進（鐵律 9）。
- 無 fsm_recover∕無跨重啟佔位：新程序＝空 slot（啟動受理新工作）。
- 受理閘（覆核 0527262-B1）：接了 registry∕state_reader 的 Scheduler 在每次
  **新 run** 前檢查 paused（只擋 scheduled；manual∕interactive 明確放行——
  暫停語意＝停自動排程，不擋人手）與 L0 桶（擋所有新 run）；未接依賴的
  Scheduler ＝純程序內互斥原語，生產服務必須用接好依賴的實例。
- 註冊表交易性（覆核 0527262-B3）：改的是深拷貝副本，序列化＋原子替換成功後
  才切換權威；載入時全量驗證型別，畸形期望狀態拒絕啟動。
"""
import copy
import heapq
import itertools
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .errors import OpscoreError
from .l0 import new_run_block_reason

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


def _bad(detail):
    raise OpscoreError("bad_args", detail)


def _validate_tasks(raw):
    """載入正字（覆核 0527262-B3）：任何型別不符→bad_args，拒絕啟動。"""
    if not isinstance(raw, dict):
        _bad(f"tasks 需映射，得到 {type(raw).__name__}")
    for name, t in raw.items():
        if not isinstance(name, str) or not name:
            _bad(f"任務名需非空字串：{name!r}")
        if not isinstance(t, dict):
            _bad(f"任務 {name}: entry 需映射")
        if not isinstance(t.get("paused"), bool):
            _bad(f"任務 {name}: paused 需布爾值，得到 {t.get('paused')!r}")
        cron = t.get("cron")
        if cron is not None and not isinstance(cron, str):
            _bad(f"任務 {name}: cron 需字串或 None")
        prio = t.get("priority", "scheduled")
        if prio not in PRIORITY:
            _bad(f"任務 {name}: priority 非法 {prio!r}")
        cost = t.get("cost_class", "cheap")
        if cost not in ("cheap", "expensive"):
            _bad(f"任務 {name}: cost_class 非法 {cost!r}")
        tags = t.get("bucket_tags", [])
        if not isinstance(tags, list) or not all(isinstance(x, str) for x in tags):
            _bad(f"任務 {name}: bucket_tags 需字串清單")
        if not isinstance(t.get("config", {}), dict):
            _bad(f"任務 {name}: config 需映射")
        hist = t.get("paused_history", [])
        if not isinstance(hist, list):
            _bad(f"任務 {name}: paused_history 需清單")
        for h in hist:
            if not isinstance(h, dict) or not isinstance(h.get("ts"), (int, float)) \
                    or isinstance(h.get("ts"), bool):
                _bad(f"任務 {name}: paused_history 條目需含數值 ts")


class TaskRegistry:
    """期望狀態（desired state）＝本層唯一持久物（驗證＋原子寫 JSON）。"""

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
                    doc = json.load(f)
                raw = doc["tasks"]
            except (OSError, ValueError, KeyError, TypeError) as e:
                _bad(f"任務註冊表不可讀：{e}")
            _validate_tasks(raw)   # 語法合法但型別錯→拒絕啟動（覆核 B3）
            self.tasks = raw

    # ---- 寫路徑：副本→原子持久→成功才切換權威（覆核 B3） ----------------
    def _commit(self, candidate):
        payload = json.dumps(
            {"tasks": {n: {k: v for k, v in t.items() if k in self._PERSIST}
                       for n, t in candidate.items()}},
            ensure_ascii=False)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)   # 失敗→拋 OSError，self.tasks 原封不動
        self.tasks = candidate

    def register(self, name, cron=None, priority="scheduled", bucket_tags=(),
                 entrypoint=None, config=None, cost_class="cheap", notify=None):
        if priority not in PRIORITY:
            _bad(f"priority 非法 {priority!r}")
        if cost_class not in ("cheap", "expensive"):
            _bad(f"cost_class 非法 {cost_class!r}")
        with self._lock:
            candidate = copy.deepcopy(self.tasks)
            entry = candidate.setdefault(name, {"paused": False,
                                                "paused_history": []})
            entry.update({"cron": cron, "priority": priority,
                          "bucket_tags": list(bucket_tags),
                          "config": dict(config or {}), "cost_class": cost_class})
            self._commit(candidate)  # 持久成功後才认領
            self._callables[name] = {"entrypoint": entrypoint, "notify": notify}

    def pause(self, name, restore_note=""):
        with self._lock:
            candidate = copy.deepcopy(self.tasks)
            t = self._get_in(candidate, name)
            t["paused"] = True
            t["paused_history"].append({"ts": round(time.time(), 3),
                                        "cron": t.get("cron"),
                                        "note": restore_note})
            self._commit(candidate)

    def resume(self, name):
        with self._lock:
            candidate = copy.deepcopy(self.tasks)
            self._get_in(candidate, name)["paused"] = False
            self._commit(candidate)

    def get(self, name):
        with self._lock:
            return copy.deepcopy(self._get_in(self.tasks, name))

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

    @staticmethod
    def _get_in(tasks, name):
        t = tasks.get(name)
        if t is None:
            _bad(f"未註冊任務 {name!r}")
        return t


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
    def __init__(self, max_wait_s=30.0, now=time.monotonic,
                 registry=None, state_reader=None, required_buckets=()):
        self.max_wait_s = max_wait_s
        self._now = now
        self._cond = threading.Condition()
        self._owner = None
        self._waiters = []  # heap of (prio, seq, waiter dict)
        self._seq = itertools.count()
        self.events = []
        self._registry = registry
        self._state_reader = state_reader
        self._required_buckets = tuple(required_buckets)
        # 覆核 R5-B1：生產配置＝注册表＋L0 受理閘同時存在；此配置下
        # 必須 startup() 成功（含 cron 對帳）才准受理，否則一律 Yielded。
        self._production = (registry is not None
                            and (state_reader is not None
                                 or self._required_buckets))
        self._started = False

    def startup(self, apply_cron=None):
        """啟動閘（SPEC §2 順序）：註冊表已在构造時驗證；此处對帳未來 cron，
        再讀一次 L0 回報現況。回 {"cron_reconciled", "l0_block"}。
        L0 開∕讀不到不阻擋程序啟動（生命週期控制），但 run_begin 會擋新 run。
        覆核 R5-B1：desired 面存在 cron 卻未給 apply_cron＝對帳階段缺失，
        拒絕啟動（不得靜默跳過）；啟動成功後生產配置才准受理。"""
        if (self._registry is not None and apply_cron is None
                and any(t.get("cron")
                        for t in self._registry.tasks.values())):
            raise OpscoreError(
                "bad_state",
                "desired 面有 cron：startup 必須提供 apply_cron 完成對帳"
                "（覆核 R5-B1：對帳先於受理，不得靜默跳過）")
        reconciled = False
        if self._registry is not None and apply_cron is not None:
            self._registry.reconcile_cron(apply_cron)
            reconciled = True
        l0_block = None
        if self._state_reader is not None:
            l0_block = new_run_block_reason(self._required_buckets,
                                            self._state_reader)
        self._started = True
        return {"cron_reconciled": reconciled, "l0_block": l0_block}

    def _admission_block(self, name, priority):
        """每次新 run 的受理檢查；回原因碼或 None。"""
        if self._registry is not None and priority == "scheduled":
            entry = self._registry.tasks.get(name)
            if entry is not None and entry.get("paused"):
                return "paused"
        if self._state_reader is not None:
            reason = new_run_block_reason(self._required_buckets,
                                          self._state_reader)
            if reason:
                return reason
        return None

    def run_begin(self, name, priority="scheduled", cost_class="cheap",
                  max_wait_s=None):
        if priority not in PRIORITY:
            raise OpscoreError("bad_args", f"priority 非法 {priority!r}")
        if cost_class not in ("cheap", "expensive"):
            raise OpscoreError("bad_args", f"cost_class 非法 {cost_class!r}")
        if self._production and not self._started:
            # 覆核 R5-B1：生產配置未經歷成功 startup（cron 對帳先於受理）。
            self.events.append(("admission_denied", name, "not_started"))
            return Yielded(name=name, reason="not_started", waited_s=0.0)
        blocked = self._admission_block(name, priority)
        if blocked:
            self.events.append(("admission_denied", name, blocked))
            return Yielded(name=name, reason=blocked, waited_s=0.0)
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
                    # 覆核 R5-B1：交槽前重驗受理——排隊期間 L0 轉開∕
                    # 任務被 pause，仍發 Slot 即違反契約。
                    reason = self._admission_block(name, priority)
                    if reason:
                        # 覆核 R6：被拒的頭部等待者必須**出佇列**並喚醒
                        # 下一位，否則殭屍條目永久卡死佇列（slot_timeout）。
                        heapq.heappop(self._waiters)
                        self._cond.notify_all()
                        self.events.append(("admission_denied", name, reason))
                        return Yielded(name=name, reason=reason,
                                       waited_s=round(self._now() - t0, 3))
                    heapq.heappop(self._waiters)
                    self._owner = Slot(self, name, priority, cost_class)
                    self.events.append(("slot_begin", name, priority))
                    return self._owner
                remaining = deadline - self._now()
                if remaining <= 0:
                    self._waiters.remove(tup)
                    heapq.heapify(self._waiters)
                    # 覆核 R6：任何移除等待者的路徑都負有喚醒義務——
                    # 逾時者若正佔頭部，移走後下一位必須立即被評估。
                    self._cond.notify_all()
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
