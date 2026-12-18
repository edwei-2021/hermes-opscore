"""SPEC v2 §2（C5）：看門狗——check 只准信任 callable 或 argv 清單（禁 shell 字串）。

邊界（覆核 0527262-H3）：
- callable：於 daemon 執行緒執行並 join(timeout)；逾時回「未活」——協作式超时，
  不強殺信任碼（呼叫端不得註冊會永久阻塞的主資源持有者，文件已註明）。
- argv：Popen＋管線執行緒串流讀取，兩流各上限 max_output bytes（記憶體有界），
  逾時 kill＋wait，程序必收尾。
"""
import re
import subprocess
import threading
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

    # ---- callable：有界等待（daemon 執行緒，不強殺） ---------------------
    def _run_callable(self, check):
        box = []

        def worker():
            try:
                box.append(bool(check()))
            except Exception:
                box.append(False)

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        t.join(self.timeout_s)
        if t.is_alive() or not box:
            return False  # 逾時∕無結果＝未活
        return box[0]

    # ---- argv：串流＋輸出上限＋逾時殺程序 --------------------------------
    def _run_argv(self, argv):
        try:
            proc = subprocess.Popen(list(argv), shell=False,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        except OSError:
            return False
        bufs = (bytearray(), bytearray())

        def pump(pipe, sink):
            while True:
                chunk = pipe.read(65536)
                if not chunk:
                    break
                room = self.max_output - len(sink)
                if room > 0:
                    sink.extend(chunk[:room])  # 超出上限只丟不存（記憶體有界）

        readers = [threading.Thread(target=pump, args=(p, s), daemon=True)
                   for p, s in ((proc.stdout, bufs[0]), (proc.stderr, bufs[1]))]
        for r in readers:
            r.start()
        try:
            rc = proc.wait(timeout=self.timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            for r in readers:
                r.join(1)
            return False  # 逾時＝未活；程序已殺、管線由 OS 收尾
        for r in readers:   # 程序已終→管線必 EOF
            r.join(5)
        out = bytes(bufs[0] + bufs[1]).decode("utf-8", "replace")
        return rc, out

    def _check_ok(self, spec):
        check = spec["check"]
        if callable(check):
            return self._run_callable(check)
        res = self._run_argv(check)
        if res is False:
            return False
        rc, out = res
        if rc != 0:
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
