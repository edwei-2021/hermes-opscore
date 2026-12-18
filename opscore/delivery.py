"""SPEC v2 §3：L3 delivery——route→authorize→gate→transport 於當次呼叫內完成。

無持久投放佇列∕無 pending_outbox∕無跨重啟重發（R1）。逐項結果四態；
決定審計先行（失敗→整批未送，鐵律 10）；結果審計失敗→回执 audit_error。
"""
import hashlib
import time
from dataclasses import dataclass, field

from .errors import OpscoreError
from .routing import KEY_RE
from .transport import TransportDown, TransportTimeout

_INTENTS = ("info", "alert", "report", "question")
_URGENCIES = ("low", "normal", "high")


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

    @classmethod
    def from_dict(cls, d):
        if not isinstance(d, dict):
            raise OpscoreError("message_invalid", "需映射")
        if d.get("schema_version", 1) != 1:
            raise OpscoreError("message_invalid", "schema_version 需為 1")
        for key in ("task_id", "intent", "channel", "text"):
            if key not in d:
                raise OpscoreError("message_invalid", f"缺必要欄 {key}")
        if not KEY_RE.match(str(d["task_id"])):
            raise OpscoreError("message_invalid", "task_id 需 ^[a-z0-9_]+$")
        if not KEY_RE.match(str(d["channel"])):
            raise OpscoreError("message_invalid", "channel 需 ^[a-z0-9_]+$")
        if d["intent"] not in _INTENTS:
            raise OpscoreError("message_invalid", f"intent 非法 {d['intent']!r}")
        if not isinstance(d["text"], str):
            raise OpscoreError("message_invalid", "text 需字串")
        if d.get("urgency", "normal") not in _URGENCIES:
            raise OpscoreError("message_invalid", "urgency 非法")
        atts = []
        for a in d.get("attachments", ()):
            if not isinstance(a, dict) or not str(a.get("path", "")).strip():
                raise OpscoreError("message_invalid", "attachment 需 path")
            atts.append((a["path"], a.get("kind")))
        return cls(task_id=str(d["task_id"]), intent=d["intent"],
                   channel=str(d["channel"]), text=d["text"],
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
    （決定審計失敗→零 transport）。"""
    ch = config.route(msg.channel)
    targets = 0 if ch.mute else len(ch.platforms)
    # 決定審計先行（鐵律 10 fail-closed：這行失敗→整批未送）
    audit.emit("delivery_decision", task_id=msg.task_id, channel=msg.channel,
               intent=msg.intent, targets=targets, mute=ch.mute)
    receipt = Receipt(task_id=msg.task_id, channel=msg.channel,
                      sent_at=round(time.time(), 6))

    def audit_best_effort(kind, **f):
        try:
            audit.emit(kind, **f)
        except OpscoreError as e:
            if e.code == "audit_write_failed":
                receipt.audit_error = True

    if ch.mute:
        return receipt
    for i, platform in enumerate(sorted(ch.platforms)):
        t = ch.platforms[platform]
        item_id = f"{msg.channel}-{platform}-{i}"
        th = target_hash(t.target)
        verdict, reason = gate.check_and_reserve(
            msg.task_id, msg.channel, t, content_hash(msg, platform), now=now)
        if verdict == "forbidden":
            audit_best_effort("policy_denied", task_id=msg.task_id,
                              channel=msg.channel, platform=platform,
                              reason=reason)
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
        except Exception:
            outcome, err = "UNKNOWN", "transport_error"     # 呼叫後例外＝不明
        receipt.items.append(ReceiptItem(item_id, msg.channel, platform, th,
                                         outcome, platform_msg_id=mid, error=err))
        audit_best_effort("delivery_result", task_id=msg.task_id,
                          item_id=item_id, platform=platform, outcome=outcome,
                          platform_msg_id=mid, error=err)
    return receipt
