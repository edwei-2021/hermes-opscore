"""SPEC v2 §0-7：transport 唯一出口（私有 registry）＋可注入假 transport。

例外分型（C3/鐵律 8 的根據）：
- TransportDown：尚未產生遠端副作用的確定性失敗（連線前）→ FAILED（呼叫端可安全重試）。
- TransportTimeout：呼叫已開始、結果不明 → UNKNOWN（絕不自動重發）。
"""
from .errors import OpscoreError


class TransportDown(Exception):
    """確定未送達（未產生遠端副作用）。"""


class TransportTimeout(Exception):
    """呼叫已開始後逾時∕斷線：結果不明。"""


class TransportRegistry:
    def __init__(self):
        self._t = {}

    def register(self, platform, transport):
        if platform not in ("telegram", "line"):
            raise OpscoreError("bad_args", f"平台不支援 {platform!r}")
        self._t[platform] = transport

    def get(self, platform):
        t = self._t.get(platform)
        if t is None:
            raise OpscoreError("transport_down", f"平台 {platform} 無可用 transport")
        return t

    @property
    def platforms(self):
        return tuple(sorted(self._t))
