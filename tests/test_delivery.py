"""SPEC v2 §3＋鐵律 8/10＋C1 併發鎖：投递四態、審計 fail-closed、額度恰一。"""
import threading

import pytest
from conftest import FakeTransport, build, msg_dict

from opscore.audit import Audit
from opscore.delivery import Message, deliver, render
from opscore.errors import OpscoreError
from opscore.gate import Gate
from opscore.routing import PlatformTarget
from opscore.transport import TransportDown, TransportRegistry, TransportTimeout


def setup_env(tmp_path, doc=None, env=None, transports=None):
    cfg = build(doc=doc, env=env)
    gate = Gate()
    reg = TransportRegistry()
    fakes = {}
    for platform, tr in (transports or {}).items():
        reg.register(platform, tr)
        fakes[platform] = tr
    audit = Audit(tmp_path / "audit.jsonl")
    return cfg, gate, reg, audit, fakes


def msg(**kw):
    return Message.from_dict(msg_dict(**kw))


def test_deliver_sent_two_platforms(tmp_path):
    tg, ln = FakeTransport(), FakeTransport()
    cfg, gate, reg, audit, fakes = setup_env(
        tmp_path, transports={"telegram": tg, "line": ln})
    r = deliver(msg(text="報告出爐"), cfg, gate, reg, audit)
    assert [i.outcome for i in r.items] == ["SENT", "SENT"]
    assert {i.platform for i in r.items} == {"line", "telegram"}
    assert all(i.item_id and i.target_hash and i.platform_msg_id for i in r.items)
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert "delivery_decision" in lines and "delivery_result" in lines


def test_transport_down_failed_single_attempt(tmp_path):
    tg = FakeTransport(fail=TransportDown())
    cfg, gate, reg, audit, _ = setup_env(tmp_path, transports={"telegram": tg})
    r = deliver(msg(), cfg, gate, reg, audit)
    item = next(i for i in r.items if i.platform == "telegram")
    assert (item.outcome, item.error) == ("FAILED", "transport_down")
    assert len(tg.calls) == 1  # 不改道、不重試


def test_timeout_is_unknown_never_resent(tmp_path):
    tg = FakeTransport(fail=TransportTimeout())
    cfg, gate, reg, audit, _ = setup_env(tmp_path, transports={"telegram": tg})
    r = deliver(msg(), cfg, gate, reg, audit)
    item = next(i for i in r.items if i.platform == "telegram")
    assert (item.outcome, item.error) == ("UNKNOWN", "transport_timeout")
    assert len(tg.calls) == 1  # 鐵律 8：零自動重發


def test_generic_exception_after_call_is_unknown(tmp_path):
    tg = FakeTransport(fail=RuntimeError("socket died mid-call"))
    cfg, gate, reg, audit, _ = setup_env(tmp_path, transports={"telegram": tg})
    r = deliver(msg(channel="home"), cfg, gate, reg, audit)
    item = next(i for i in r.items if i.platform == "telegram")
    assert (item.outcome, item.error) == ("UNKNOWN", "transport_error")
    assert len(tg.calls) == 1


def test_partial_send_each_item_independent(tmp_path):
    tg, ln = FakeTransport(), FakeTransport(fail=TransportDown())
    cfg, gate, reg, audit, _ = setup_env(
        tmp_path, transports={"telegram": tg, "line": ln})
    r = deliver(msg(), cfg, gate, reg, audit)
    got = {i.platform: i.outcome for i in r.items}
    assert got == {"telegram": "SENT", "line": "FAILED"}


def test_policy_denied_never_reaches_transport(tmp_path):
    tg = FakeTransport()
    cfg, gate, reg, audit, _ = setup_env(tmp_path, transports={"telegram": tg})
    r = deliver(msg(task_id="not_listed", text="x"), cfg, gate, reg, audit)
    item = next(i for i in r.items if i.platform == "telegram")
    assert (item.outcome, item.error) == ("FAILED", "target_forbidden")
    assert tg.calls == []  # 政策拒的目標到不了 transport stub（C1 驗收）


def test_cooldown_suppressed(tmp_path):
    tg = FakeTransport()
    cfg, gate, reg, audit, _ = setup_env(tmp_path, transports={"telegram": tg})
    doc_ch = "task_cooldown"
    m = msg(channel=doc_ch)
    r1 = deliver(m, cfg, gate, reg, audit)
    r2 = deliver(m, cfg, gate, reg, audit)
    assert r1.items[0].outcome == "SENT"
    assert (r2.items[0].outcome, r2.items[0].error) == ("SUPPRESSED", "cooldown")
    assert len(tg.calls) == 1


def test_rate_limit_capacity_one(tmp_path):
    tg = FakeTransport()
    cfg, gate, reg, audit, _ = setup_env(tmp_path, transports={"telegram": tg})
    ch = "task_ratelimited"
    r1 = deliver(msg(channel=ch, text="a"), cfg, gate, reg, audit)
    r2 = deliver(msg(channel=ch, text="b"), cfg, gate, reg, audit)
    assert r1.items[0].outcome == "SENT"
    assert (r2.items[0].outcome, r2.items[0].error) == ("SUPPRESSED", "rate_limited")


def test_mute_is_only_legal_empty_route(tmp_path):
    tg = FakeTransport()
    cfg, gate, reg, audit, _ = setup_env(tmp_path, transports={"telegram": tg})
    r = deliver(msg(channel="task_muted"), cfg, gate, reg, audit)
    assert r.items == []
    assert tg.calls == []


def test_decision_audit_failure_blocks_all_sends(tmp_path):
    tg = FakeTransport()
    cfg, gate, reg, audit, _ = setup_env(tmp_path, transports={"telegram": tg})
    bad_audit = Audit(tmp_path)  # 目錄作審計檔→寫入必敗
    with pytest.raises(OpscoreError) as ei:
        deliver(msg(), cfg, gate, reg, bad_audit)
    assert ei.value.code == "audit_write_failed"
    assert tg.calls == []  # 先審計、後 transport（鐵律 10）


def test_result_audit_failure_flags_receipt(tmp_path):
    class HalfAudit:
        def __init__(self):
            self.n = 0

        def emit(self, kind, **f):
            self.n += 1
            if kind == "delivery_result":  # 只讓「結果」審計失敗
                raise OpscoreError("audit_write_failed", "disk gone")

    tg = FakeTransport()
    cfg, gate, reg, _, _ = setup_env(tmp_path, transports={"telegram": tg})
    r = deliver(msg(channel="home"), cfg, gate, reg, HalfAudit())
    assert r.items[0].outcome == "SENT"   # 既成事實不回滾
    assert r.audit_error is True


def test_last_credit_exactly_one_under_concurrency():
    """C1 驗收：併發兩送搶最後 1 額度→恰一（判定∕預扣同鎖）。"""
    tgt = PlatformTarget("telegram", "T", "tgt", frozenset({"t1"}),
                         rate_capacity=1, rate_window_s=60)
    gate = Gate()
    results = []
    barrier = threading.Barrier(2)

    def go():
        barrier.wait()
        results.append(gate.check_and_reserve("t1", "ch", tgt, "hash-x")[0])

    ts = [threading.Thread(target=go) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=5)
    assert sorted(results) == ["allow", "suppressed"]


def test_render_line_attachment_notice():
    m = Message.from_dict(msg_dict(attachments=[{"path": "/tmp/f.pdf"}]))
    assert "Telegram" in render(m, "line")["text"]
    assert render(m, "telegram")["attachments"] == [{"path": "/tmp/f.pdf", "kind": None}]


def test_message_validation():
    for bad in ({"schema_version": 2, "task_id": "t", "intent": "info",
                 "channel": "c", "text": "x"},
                {"task_id": "Bad", "intent": "info", "channel": "c", "text": "x"},
                {"task_id": "t", "intent": "nope", "channel": "c", "text": "x"},
                {"task_id": "t", "intent": "info", "channel": "c"}):
        with pytest.raises(OpscoreError) as ei:
            Message.from_dict(bad)
        assert ei.value.code == "message_invalid"


def test_token_release_only_frees_own_reservation():
    """release 只認自己的 token：舊 token 不得誤釋新佔用（覆核 H1）。"""
    tgt = PlatformTarget("telegram", "T", "tgt", frozenset({"t1"}), cooldown_s=999)
    gate = Gate(now=lambda: 100.0)
    v1, _r1, tok1 = gate.check_and_reserve("t1", "ch", tgt, "h")
    assert v1 == "allow"
    assert gate.release(tok1) is True
    _v2, _r2, tok2 = gate.check_and_reserve("t1", "ch", tgt, "h")
    assert gate.release(tok1) is False          # 舊 token 作廢
    v3, r3, _t3 = gate.check_and_reserve("t1", "ch", tgt, "h")
    assert (v3, r3) == ("suppressed", "cooldown")  # tok2 佔用仍有效
