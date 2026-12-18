"""Independent acceptance probes for hermes-opscore at 0527262.

These assertions describe SPEC v2 behavior. They are intentionally separate from
the source tree and may fail against the pinned implementation. Run with pytest.
"""

import threading
import time

import pytest

from opscore.delivery import Message, deliver
from opscore.errors import OpscoreError
from opscore.gate import Gate
from opscore.l0 import new_run_block_reason
from opscore.routing import RoutingConfig
from opscore.scheduler import TaskRegistry
from opscore.transport import TransportDown, TransportRegistry
from opscore.watchdog import Watchdog


def _route(**opts):
    target = {"to_env": "DEST", "whitelist_env": "ALLOW", **opts}
    return RoutingConfig.from_dict(
        {"version": 1, "channels": {"work": {"platforms": {"telegram": target}}}},
        {"DEST": "dummy", "ALLOW": "job"},
    )


class _Audit:
    def __init__(self, fail_kind=None):
        self.fail_kind = fail_kind
        self.kinds = []

    def emit(self, kind, **fields):
        if kind == self.fail_kind:
            raise OpscoreError("audit_write_failed", kind)
        self.kinds.append(kind)


class _Transport:
    def __init__(self):
        self.calls = 0
        self.fail = True

    def send(self, target, payload):
        self.calls += 1
        if self.fail:
            raise TransportDown("no remote side effect")
        return {"platform_msg_id": "ok"}


def test_malformed_l0_breaker_fails_closed():
    # An available bucket with malformed breaker data must block a new run.
    for breaker in (None, {}, {"open": "unknown"}):
        assert new_run_block_reason(
            ["b"], lambda breaker=breaker: {"b": {"breaker": breaker}}
        ) == "l0_state_unavailable:b"


def test_definite_transport_down_allows_immediate_safe_retry():
    # A definitely unsent attempt must not poison content cooldown.
    transport = _Transport()
    registry = TransportRegistry()
    registry.register("telegram", transport)
    msg = Message(task_id="job", intent="info", channel="work", text="hello")
    cfg = _route(cooldown_s=300)
    gate = Gate()
    first = deliver(msg, cfg, gate, registry, _Audit(), now=100)
    assert first.items[0].outcome == "FAILED"
    transport.fail = False
    second = deliver(msg, cfg, gate, registry, _Audit(), now=101)
    assert second.items[0].outcome == "SENT"
    assert transport.calls == 2


def test_task_registry_get_cannot_mutate_desired_state(tmp_path):
    # A read-only snapshot cannot change in-memory authority without saving.
    reg = TaskRegistry(tmp_path / "registry.json")
    reg.register("job", config={"label": "original"})
    snapshot = reg.get("job")
    snapshot["config"]["label"] = "changed"
    assert reg.get("job")["config"]["label"] == "original"


def test_failed_registry_write_does_not_change_live_authority(tmp_path, monkeypatch):
    # If the atomic replace fails, live and disk desired state must agree.
    import opscore.scheduler as scheduler_module

    reg = TaskRegistry(tmp_path / "registry.json")
    reg.register("job")

    def fail_replace(source, target):
        raise OSError("disk failed")

    monkeypatch.setattr(scheduler_module.os, "replace", fail_replace)
    with pytest.raises(OSError):
        reg.pause("job")
    assert reg.get("job")["paused"] is False


def test_registry_load_validates_desired_state(tmp_path):
    # A syntactically valid but mistyped persisted value must stop startup.
    path = tmp_path / "registry.json"
    path.write_text('{"tasks":{"job":{"paused":"false","cron":"0 1 * * *"}}}')
    with pytest.raises(OpscoreError, match="bad_args"):
        TaskRegistry(path)


def test_policy_denial_audit_is_required():
    # A generic pre-decision record does not record the denied verdict.
    cfg = RoutingConfig.from_dict(
        {"version": 1, "channels": {"work": {"platforms": {
            "telegram": {"to_env": "DEST", "whitelist_env": "ALLOW"}
        }}}}, {"DEST": "dummy", "ALLOW": "other"}
    )
    registry = TransportRegistry()
    registry.register("telegram", _Transport())
    with pytest.raises(OpscoreError, match="audit_write_failed"):
        deliver(Message("job", "info", "work", "hello"), cfg, Gate(),
                registry, _Audit(fail_kind="policy_denied"))


def test_runtime_routing_rejects_string_mute_and_fractional_capacity():
    # The runtime constructor must enforce the shipped routing schema.
    doc = {"version": 1, "channels": {"work": {
        "platforms": {"telegram": {"to_env": "DEST", "whitelist_env": "ALLOW",
                                    "rate_capacity": 1.9}}, "mute": "false"}}}
    with pytest.raises(OpscoreError):
        RoutingConfig.from_dict(doc, {"DEST": "dummy", "ALLOW": "job"})


def test_message_constructor_and_decoder_enforce_schema():
    # Numeric task IDs fail the Message.v1 JSON schema.
    with pytest.raises(OpscoreError, match="message_invalid"):
        Message.from_dict({"schema_version": 1, "task_id": 123,
                           "intent": "info", "channel": "work", "text": "hi"})


def test_watchdog_callable_has_timeout():
    # A trusted callable can still hang; the run operation must return.
    blocker = threading.Event()
    wd = Watchdog(timeout_s=0.02)
    wd.register("slow", lambda: blocker.wait(5))
    result = []
    t = threading.Thread(target=lambda: result.append(wd.run("slow")), daemon=True)
    t.start()
    t.join(timeout=0.15)
    try:
        assert result == ["alert"]
    finally:
        blocker.set()
        t.join(timeout=1)
