"""SPEC v2 鐵律 10：審計 JSONL；決定審計寫入失敗→上層據 OpscoreError 中止投放（fail-closed）。"""
import json
import os
import threading
import time


class Audit:
    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.Lock()

    def emit(self, kind, **fields):
        from .errors import OpscoreError
        rec = {"ts": round(time.time(), 6), "kind": kind}
        rec.update(fields)
        line = json.dumps(rec, ensure_ascii=False, default=str)
        with self._lock:
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                    f.flush()
                    os.fsync(f.fileno())
            except OSError as e:
                raise OpscoreError("audit_write_failed", f"{self.path}: {e}")
