"""打包煙測：error_map 必須隨套件分發（wheel∕editable 皆同路徑）。"""
import json
from importlib import resources


def test_error_map_shipped_in_package():
    raw = (resources.files("opscore").joinpath("error_map.json")
           .read_text(encoding="utf-8"))
    doc = json.loads(raw)
    assert doc["map"]["transport_down"]["class"] == "RETRY_AFTER"
    assert doc["map"]["transport_timeout"]["class"] == "DATA_MISMATCH"
    assert doc["map"]["transport_timeout"]["retryable"] is False


def test_error_map_is_single_source():
    from opscore.errors import error_map
    assert error_map()["version"] == doc_version()


def doc_version():
    raw = (resources.files("opscore").joinpath("error_map.json")
           .read_text(encoding="utf-8"))
    return json.loads(raw)["version"]
