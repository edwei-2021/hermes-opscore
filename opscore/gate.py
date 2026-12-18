"""SPEC v2 §0-5（C1）：白名單＋頻控＋cooldown 去重——判定與額度預扣共用一把鎖。

單進程模型（SPEC §8 明確排除多進程投放）；併發兩送不可能同耗最後一個額度。
預扣生命週期（覆核 0527262-H1）：
- allow 回傳 token；SENT∕UNKNOWN 保留去重視窗（保守防重發）；
- 確定未送達（pre-send 失敗）由呼叫端 release(token) 歸還，且只認自己的 token，
  不會誤釋其他併發佔用；
- 頻控額度由「企圖」消耗（保守保護遠端），失敗不回滾額度——SPEC §3 有記。
"""
import itertools
import threading
import time


class Gate:
    def __init__(self, now=time.monotonic):
        self._lock = threading.Lock()
        self._now = now
        self._rate = {}     # (channel, platform) -> [ts, ...]
        self._sent_at = {}  # (channel, platform, payload_hash) -> (ts, token)
        self._tokens = itertools.count()
        self.denied = 0
        self.suppressed = 0

    def check_and_reserve(self, task_id, channel, target, payload_hash, now=None):
        """回 (verdict, reason, token)：allow｜forbidden｜suppressed。
        預扣在鎖內完成；token 僅 allow 時非 None。"""
        with self._lock:
            now = self._now() if now is None else now
            if "*" not in target.whitelist and str(task_id).lower() not in target.whitelist:
                self.denied += 1
                return "forbidden", "target_forbidden", None
            key = (channel, target.platform, payload_hash)
            if target.cooldown_s:
                last = self._sent_at.get(key)
                if last is not None and now - last[0] < target.cooldown_s:
                    self.suppressed += 1
                    return "suppressed", "cooldown", None
            if target.rate_capacity:
                rk = (channel, target.platform)
                win = target.rate_window_s if target.rate_window_s else 60.0
                stamps = [t for t in self._rate.get(rk, []) if now - t < win]
                if len(stamps) >= target.rate_capacity:
                    self.suppressed += 1
                    return "suppressed", "rate_limited", None
                stamps.append(now)
                self._rate[rk] = stamps
            token = next(self._tokens)
            self._sent_at[key] = (now, token)
            return "allow", "", token

    def release(self, token):
        """確定未送達→歸還自己的去重佔用（token 不符＝已被新佔用取代，不誤釋）。"""
        if token is None:
            return False
        with self._lock:
            for key, (_ts, tok) in list(self._sent_at.items()):
                if tok == token:
                    del self._sent_at[key]
                    return True
            return False
