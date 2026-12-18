"""SPEC v2 §1 錯誤正典：局部碼→全域四類（opscore/error_map.json 為映射正典）。

映射檔在套件內（importlib.resources 載入）→wheel 安裝後仍可用（覆核 0527262-H2）。
"""
import json
import threading
from importlib import resources

_lock = threading.Lock()
_map = None


def error_map():
    global _map
    if _map is None:
        with _lock:
            if _map is None:
                raw = (resources.files("opscore")
                       .joinpath("error_map.json")
                       .read_text(encoding="utf-8"))
                _map = json.loads(raw)
    return _map


class OpscoreError(Exception):
    def __init__(self, code, detail=""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")

    @property
    def global_class(self):
        return error_map()["map"].get(self.code, {}).get("class", "DATA_MISMATCH")

    @property
    def retryable(self):
        return bool(error_map()["map"].get(self.code, {}).get("retryable", False))
