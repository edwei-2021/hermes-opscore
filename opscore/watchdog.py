"""SPEC v2 §2（C5）：通用看門狗——check 只准信任 callable 或 argv 清單（shell=False）。"""
import re
import subprocess
import time

from .errors import OpscoreError


class Watchdog:
    def __init__(self, timeout_s=15, max_output=64_000, now=time.time):
        self.timeout_s = timeout_s
        self.max_output = max_output
        self._now = now
        self.checks = {}       # name -> spec dict
        self.suppressed_count = {}

    def register(self, name, check, ok_pattern=None, alert_channel=None,
                 cooldown_s=300.0):
        if not callable(check) and not (
                isinstance(check, (list, tuple))
                and check and all(isinstance(x, str) for x in check)):
            raise OpscoreError("bad_args",
                               "check 需 callable 或 argv 字串清單（禁 shell 字串）")
        if alert_channel is not None and not re.match(r"^[a-z0-9_]+$", str(alert_channel)):
            raise OpscoreError("bad_args", "alert_channel 需邏輯頻道鍵")
        self.checks[name] = {"check": check, "ok_pattern": ok_pattern,
                             "alert_channel": alert_channel,
                             "cooldown_s": float(cooldown_s), "last_alert": None}

    def _check_ok(self, spec):
        check = spec["check"]
        if callable(check):
            try:
                return bool(check())
            except Exception:
                return False
        try:
            cp = subprocess.run(list(check), shell=False, timeout=self.timeout_s,
                                capture_output=True)
        except (subprocess.TimeoutExpired, OSError):
            return False
        out = (cp.stdout + cp.stderr)[: self.max_output].decode("utf-8", "replace")
        if cp.returncode != 0:
            return False
        if spec["ok_pattern"]:
            return re.search(spec["ok_pattern"], out) is not None
        return True

    def run(self, name, now=None):
        """回 ok｜alert｜suppressed（同因 cooldown 內重複→suppressed 並計數）。"""
        spec = self.checks.get(name)
        if spec is None:
            raise OpscoreError("bad_args", f"未註冊看門狗 {name!r}")
        if self._check_ok(spec):
            return "ok"
        now = self._now() if now is None else now
        last = spec["last_alert"]
        if last is not None and now - last < spec["cooldown_s"]:
            self.suppressed_count[name] = self.suppressed_count.get(name, 0) + 1
            return "suppressed"
        spec["last_alert"] = now
        return "alert"
