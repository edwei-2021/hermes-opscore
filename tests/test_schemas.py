"""C6：schema 正典可執行——正例過、反例拒；error_map 與代碼一致。"""
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent

try:
    import jsonschema as _jsonschema
    _HAVE = True
except ImportError:  # 本地無 jsonschema 時備援；CI 必走真 jsonschema
    _jsonschema = None
    _HAVE = False
    import _subset as _subsetmod


def _validate(instance, schema):
    if _HAVE:
        _jsonschema.validate(instance, schema)
    else:
        _subsetmod.validate(instance, schema)


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def test_routing_example_valid():
    doc = yaml.safe_load((ROOT / "routing.example.yaml").read_text(encoding="utf-8"))
    _validate(doc, _load(ROOT / "schemas" / "routing.schema.json"))


def test_routing_bad_fixture_rejected():
    doc = yaml.safe_load((ROOT / "tests" / "fixtures" / "routing_bad.yaml")
                         .read_text(encoding="utf-8"))
    with pytest.raises(Exception):
        _validate(doc, _load(ROOT / "schemas" / "routing.schema.json"))


def test_whitelist_env_is_required():
    schema = _load(ROOT / "schemas" / "routing.schema.json")
    assert "whitelist_env" in schema["definitions"]["platformTarget"]["required"]


def test_message_schema_roundtrip():
    schema = _load(ROOT / "schemas" / "message.schema.json")
    good = {"schema_version": 1, "task_id": "task_demo", "intent": "alert",
            "channel": "home", "text": "hi", "permanent_ids": ["20993725"],
            "attachments": [{"path": "/tmp/a.png", "kind": "image"}],
            "urgency": "high"}
    _validate(good, schema)
    for bad in ({"schema_version": 1, "task_id": "Task-Bad", "intent": "info",
                 "channel": "home", "text": "x"},          # task_id 大寫
                {"schema_version": 1, "task_id": "t", "intent": "nope",
                 "channel": "home", "text": "x"},          # intent 非法
                {"schema_version": 1, "task_id": "t", "intent": "info",
                 "channel": "home"}):                       # 缺 text
        with pytest.raises(Exception):
            _validate(bad, schema)


def test_error_map_covers_spec_codes():
    m = _load(ROOT / "opscore" / "error_map.json")["map"]
    for code in ("transport_down", "target_forbidden", "route_unknown",
                 "route_env_missing", "whitelist_unreadable", "slot_timeout",
                 "l0_state_unavailable", "bad_state", "bad_args",
                 "message_invalid", "audit_write_failed", "transport_timeout"):
        assert code in m, code
    assert "RETRY_AFTER" in m["transport_down"]["class"]
    assert m["transport_timeout"]["retryable"] is False
    assert m["audit_write_failed"]["retryable"] is False
