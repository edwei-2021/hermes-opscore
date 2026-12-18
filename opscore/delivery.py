"""SPEC v2 §3：L3 delivery——route→authorize→決策審計→transport 於當次呼叫內完成。

無持久投放佇列∕無 pending_outbox∕無跨重啟重發（R1）。逐項結果四態。
生命週期（覆核 0527262-B1/B4/H1）：
1) 先對所有目標完成 gate 判定∕預扣（單鎖原子）；
2) 再逐目標寫**決策審計**（policy_denied 亦為決定性審計）——任何決策審計失敗
   →歸還全部預扣＋raise audit_write_failed＋零 transport（鐵律 10 批次保證）；
3) 才叫 transport：SENT／UNKNOWN 保留去重佔用；確定未送達（transport_down∕
   無 transport）release(token) 歸還，允許立即安全重試；
4) 結果審計 best-effort：失敗只標 receipt.audit_error，不回滾既成事實。
"""
import hashlib
import time
from dataclasses import dataclass, field

from .errors import OpscoreError
from .routing import KEY_RE
from .transport import TransportDown, TransportTimeout

_INTENTS = ("info", "alert", "report", "question")
_URGENCIES = ("low", "normal", "high")
_MESSAGE_KEYS = {"schema_version", "task_id", "intent", "channel", "text",
                 "permanent_ids", "attachments", "urgency"}


def _invalid(detail):
    raise OpscoreError("message_invalid", detail)


@dataclass(frozen=True)
class Message:
    task_id: str
    intent: str
    channel: str
    text: str
    schema_version: int = 1
    permanent_ids: tuple = ()
    attachments: tuple = ()  # ((path, kind|None), ...)
    urgency: str = "normal"

    def __post_init__(self):
        # 正規化 list→tuple（frozen 需繞過）
        if not isinstance(self.attachments, tuple):
            object.__setattr__(self, "attachments", tuple(self.attachments))
        if not isinstance(self.permanent_ids, tuple):
            object.__setattr__(self, "permanent_ids", tuple(self.permanent_ids))
        # 正字（直接構造與 from_dict 同一條驗證路徑，覆核 0527262-H4/H5）
        if self.schema_version != 1 or isinstance(self.schema_version, bool):
            _invalid("schema_version 需為 1")
        if not isinstance(self.task_id, str) or not KEY_RE.match(self.task_id):
            _invalid(f"task_id 需 ^[a-z0-9_]+∕字串（不轉化）：{self.task_id!r}")
        if not isinstance(self.channel, str) or not KEY_RE.match(self.channel):
            _invalid(f"channel 需 ^[a-z0-9_]+∕字串：{self.channel!r}")
        if self.intent not in _INTENTS:
            _invalid(f"intent 非法 {self.intent!r}")
        if not isinstance(self.text, str):
            _invalid("text 需字串")
        if self.urgency not in _URGENCIES:
            _invalid(f"urgency 非法 {self.urgency!r}")
        for pid in self.permanent_ids:
            if not isinstance(pid, str) or not pid:
                _invalid(f"permanent_ids 需非空字串列：{pid!r}")
        for a in self.attachments:
            if not isinstance(a, (tuple, list)) or len(a) != 2 \
                    or not isinstance(a[0], str) or not a[0].strip():
                _invalid(f"attachment 需 (path, kind) 且 path 非空：{a!r}")

    @classmethod
    def from_dict(cls, d):
        if not isinstance(d, dict):
            _invalid("需映射")
        extra = set(d) - _MESSAGE_KEYS
        if extra:
            _invalid(f"未知欄位 {sorted(extra)}")
        for key in ("task_id", "intent", "channel", "text"):
            if key not in d:
                _invalid(f"缺必要欄 {key}")
        atts = []
        for a in d.get("attachments", ()):
            if not isinstance(a, dict) or not isinstance(a.get("path"), str) \
                    or not a["path"].strip():
                _invalid("attachment 需 path")
            atts.append((a["path"], a.get("kind")))
        # 不做 str() 轉化：型別錯誤交由 __post_init__ 正字拒收
        return cls(task_id=d["task_id"], intent=d["intent"],
                   channel=d["channel"], text=d["text"],
                   schema_version=d.get("schema_version", 1),
                   permanent_ids=tuple(d.get("permanent_ids", ())),
                   attachments=tuple(atts),
                   urgency=d.get("urgency", "normal"))


@dataclass
class ReceiptItem:
    item_id: str
    channel: str
    platform: str
    target_hash: str
    outcome: str            # SENT|FAILED|SUPPRESSED|UNKNOWN
    platform_msg_id: str = None
    error: str = None


@dataclass
class Receipt:
    task_id: str
    channel: str
    items: list = field(default_factory=list)
    sent_at: float = 0.0
    audit_error: bool = False


def content_hash(msg, platform):
    h = hashlib.sha256()
    parts = [str(msg.schema_version), msg.task_id, msg.channel, platform, msg.text]
    parts += [f"{p}:{k or ''}" for p, k in msg.attachments]
    h.update("\x1f".join(parts).encode("utf-8"))
    return h.hexdigest()


def target_hash(target):
    return hashlib.sha256(str(target).encode("utf-8")).hexdigest()[:12]


def render(msg, platform):
    """TG Markdown 原樣＋附件；LINE 無附件→純文字＋改投說明（鐵律 6）。"""
    if platform == "telegram":
        return {"kind": "message", "text": msg.text,
                "attachments": [{"path": p, "kind": k} for p, k in msg.attachments]}
    text = msg.text
    if msg.attachments:
        text += "\n（附件已改投 Telegram）"
    return {"kind": "text", "text": text}


def deliver(msg, config, gate, registry, audit, now=None):
    """回 Receipt。可能拋：route_unknown／message_invalid／audit_write_failed
    （決策審計失敗→歸還預扣＋零 transport）。"""
    ch = config.route(msg.channel)

    def audit_best_effort(kind, **f):
        try:
            audit.emit(kind, **f)
        except OpscoreError as e:
            if e.code == "audit_write_failed":
                receipt.audit_error = True

    receipt = Receipt(task_id=msg.task_id, channel=msg.channel,
                      sent_at=round(time.time(), 6))

    # —— 步驟 1：全目標判定∕預扣（鎖內原子） ——
    plans = []  # (platform, target, item_id, th, verdict, reason, token)
    if not ch.mute:
        for i, platform in enumerate(sorted(ch.platforms)):
            t = ch.platforms[platform]
            item_id = f"{msg.channel}-{platform}-{i}"
            verdict, reason, token = gate.check_and_reserve(
                msg.task_id, msg.channel, t, content_hash(msg, platform), now=now)
            plans.append((platform, t, item_id, target_hash(t.target),
                          verdict, reason, token))

    def release_all():
        for _p, _t, _i, _h, _v, _r, token in plans:
            gate.release(token)

    # —— 步驟 2：逐目標決策審計（決定性；失敗→歸還＋整批零 transport） ——
    try:
        audit.emit("delivery_plan", task_id=msg.task_id, channel=msg.channel,
                   intent=msg.intent, mute=ch.mute, targets=len(plans))
        for platform, t, item_id, th, verdict, reason, _tok in plans:
            if verdict == "forbidden":
                audit.emit("policy_denied", task_id=msg.task_id,
                           channel=msg.channel, platform=platform,
                           item_id=item_id, reason=reason)
            elif verdict == "allow":
                audit.emit("delivery_decision", task_id=msg.task_id,
                           channel=msg.channel, platform=platform,
                           item_id=item_id, intent=msg.intent)
            else:  # suppressed
                audit.emit("delivery_suppressed", task_id=msg.task_id,
                           channel=msg.channel, platform=platform,
                           item_id=item_id, reason=reason)
    except OpscoreError as e:
        release_all()
        if e.code == "audit_write_failed":
            raise
        raise

    # —— 步驟 3：transport（只碰 allow）＋ 依結果收尾預扣 ——
    for platform, t, item_id, th, verdict, reason, token in plans:
        if verdict == "forbidden":
            receipt.items.append(ReceiptItem(item_id, msg.channel, platform, th,
                                             "FAILED", error=reason))
            continue
        if verdict == "suppressed":
            receipt.items.append(ReceiptItem(item_id, msg.channel, platform, th,
                                             "SUPPRESSED", error=reason))
            continue
        payload = render(msg, platform)
        try:
            transport = registry.get(platform)
        except OpscoreError as e:
            gate.release(token)  # 確定未送達→歸還（覆核 H1）
            receipt.items.append(ReceiptItem(item_id, msg.channel, platform, th,
                                             "FAILED", error=e.code))
            audit_best_effort("delivery_result", task_id=msg.task_id,
                              item_id=item_id, outcome="FAILED", error=e.code)
            continue
        outcome, mid, err = "SENT", None, None
        try:
            res = transport.send(t.target, payload) or {}
            mid = res.get("platform_msg_id")
        except TransportTimeout:
            outcome, err = "UNKNOWN", "transport_timeout"   # 鐵律 8：不重發
        except TransportDown:
            outcome, err = "FAILED", "transport_down"       # 確定無遠端副作用
            gate.release(token)                             # 允許立即安全重試
        except Exception:
            outcome, err = "UNKNOWN", "transport_error"     # 呼叫後例外＝不明
        receipt.items.append(ReceiptItem(item_id, msg.channel, platform, th,
                                         outcome, platform_msg_id=mid, error=err))
        audit_best_effort("delivery_result", task_id=msg.task_id,
                          item_id=item_id, platform=platform, outcome=outcome,
                          platform_msg_id=mid, error=err)
    return receipt
