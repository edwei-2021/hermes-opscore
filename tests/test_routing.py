"""SPEC v2 §3/§5：RoutingConfig 構造即閘（C1/C4）；env fail-closed；頻道鍵正典。"""
import pytest
import yaml
from conftest import ENV, ROUTING_DOC, build

import opscore
from opscore.errors import OpscoreError
from opscore.routing import task_channel


def _env(**over):
    e = dict(ENV)
    for k, v in over.items():
        if v is None:
            e.pop(k, None)
        else:
            e[k] = v
    return e


def test_build_ok_and_resolved():
    cfg = build()
    ch = cfg.route("task_demo")
    assert set(ch.platforms) == {"telegram", "line"}
    assert ch.platforms["telegram"].target == "tg-task-fake"
    assert "task_demo" in ch.platforms["telegram"].whitelist


def test_to_env_missing_or_blank_fails_closed():
    for bad in (None, "   "):
        with pytest.raises(OpscoreError) as ei:
            build(env=_env(TASK_TG_ID=bad))
        assert ei.value.code == "route_env_missing"


def test_whitelist_env_missing_denies():
    with pytest.raises(OpscoreError) as ei:
        build(env=_env(TASK_WHITELIST=None))
    assert ei.value.code == "whitelist_unreadable"


def test_whitelist_empty_or_malformed_denies():
    for bad, code in (("  ", "target_forbidden"), ("ok, bad id!", "target_forbidden")):
        with pytest.raises(OpscoreError) as ei:
            build(env=_env(TASK_WHITELIST=bad))
        assert ei.value.code == code


def test_id_shaped_env_name_rejected():
    # 反例 fixture：to_env 灌 ID 形態→構造閘必須拒（真值見 tests/fixtures/）
    import pathlib
    doc = yaml.safe_load((pathlib.Path(__file__).resolve().parent
                          / "fixtures" / "routing_bad.yaml").read_text(encoding="utf-8"))
    with pytest.raises(OpscoreError) as ei:
        build(doc=doc, env={"W": "*"})
    assert ei.value.code == "bad_args"


def test_bad_channel_key_rejected():
    doc = {"version": 1, "channels": {"Task:x": {"platforms": {
        "telegram": {"to_env": "T", "whitelist_env": "W"}}}}}
    with pytest.raises(OpscoreError) as ei:
        build(doc=doc, env={"T": "x", "W": "*"})
    assert ei.value.code == "bad_args"


def test_task_channel_encoder():
    assert task_channel("Task-A b") == "task_task_a_b"
    assert task_channel("mt07.mt10") == "task_mt07_mt10"


def test_route_unknown_fail_closed():
    cfg = build()
    with pytest.raises(OpscoreError) as ei:
        cfg.route("nope")
    assert ei.value.code == "route_unknown"


def test_bad_fixture_also_rejected_by_runtime_gate():
    import pathlib
    doc = yaml.safe_load((pathlib.Path(__file__).resolve().parent
                          / "fixtures" / "routing_bad.yaml").read_text(encoding="utf-8"))
    with pytest.raises(OpscoreError):
        build(doc=doc, env={})


def test_removed_apis_absent():  # R1/R2 範圍回收
    assert not hasattr(opscore, "pending_outbox")
    assert not hasattr(opscore, "fsm_recover")
