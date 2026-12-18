"""SPEC v2 §0-5（C1）：白名單＋頻控＋cooldown 去重——判定與額度預扣共用一把鎖。

單進程模型（SPEC §8 明確排除多進程投放）；併發兩送不可能同耗最後一個額度。
"""
import threading
import time


class Gate:
    def __init__(self, now=time.monotonic):
        self._lock = threading.Lock()
        self._now = now
        self._rate = {}    # (channel, platform) -> [ts, ...]
        self._sent_at = {} # (channel, platform, payload_hash) -> ts
        self.denied = 0
        self.suppressed = 0

    def check_and_reserve(self, task_id, channel, target, payload_hash, now=None):
        """回 (verdict, reason)：allow｜forbidden｜suppressed。預扣在鎖內完成。"""
        with self._lock:
            now = self._now() if now is None else now
            if "*" not in target.whitelist and str(task_id).lower() not in target.whitelist:
                self.denied += 1
                return "forbidden", "target_forbidden"
            key = (channel, target.platform, payload_hash)
            if target.cooldown_s:
                last = self._sent_at.get(key)
                if last is not None and now - last < target.cooldown_s:
                    self.suppressed += 1
                    return "suppressed", "cooldown"
            if target.rate_capacity:
                rk = (channel, target.platform)
                win = target.rate_window_s if target.rate_window_s else 60.0
                stamps = [t for t in self._rate.get(rk, []) if now - t < win]
                if len(stamps) >= target.rate_capacity:
                    self.suppressed += 1
                    return "suppressed", "rate_limited"
                stamps.append(now)
                self._rate[rk] = stamps
            self._sent_at[key] = now
            return "allow", ""
