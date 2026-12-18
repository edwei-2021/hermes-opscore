"""SPEC v2 §1 錯誤正典：局部碼→全域四類（schemas/error_map.json 為映射正典）。"""
import json
import threading
from pathlib import Path

_lock = threading.Lock()
_map = None


def error_map():
    global _map
    if _map is None:
        with _lock:
            if _map is None:
                p = (Path(__file__).resolve().parent.parent
                     / "schemas" / "error_map.json")
                with open(p, encoding="utf-8") as f:
                    _map = json.load(f)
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
