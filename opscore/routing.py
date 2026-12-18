"""SPEC v2 §3/§5：RoutingConfig（型別化主防線）＋頻道鍵正典＋env 解析 fail-closed。

構造即驗證（鏡像 schemas/routing.schema.json 的必要件）：
- whitelist_env 必要件（C1）：缺 env→whitelist_unreadable；空∕格式錯→target_forbidden。
- to_env∕whitelist_env 只准環境變數名（^[A-Z][A-Z0-9_]*$）→ID 字面值構造不出來。
- 頻道鍵 ^[a-z0-9_]+$（C4）；未定義鍵 route() 回 route_unknown。
"""
import math
import re

import yaml

from .errors import OpscoreError

KEY_RE = re.compile(r"^[a-z0-9_]+$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
WL_ENTRY_RE = re.compile(r"^[a-z0-9_*:.\-]+$")
PLATFORMS = ("telegram", "line")
_TARGET_KEYS = {"to_env", "whitelist_env", "rate_capacity", "rate_window_s",
                "cooldown_s"}


def task_channel(task_id):
    """任務頻道編碼器（SPEC v2 §3 C4）：task_<id 正規化>。"""
    norm = re.sub(r"[^a-z0-9_]", "_", str(task_id).lower())
    return "task_" + norm


class PlatformTarget:
    __slots__ = ("platform", "env_name", "target", "whitelist",
                 "rate_capacity", "rate_window_s", "cooldown_s")

    def __init__(self, platform, env_name, target, whitelist,
                 rate_capacity=None, rate_window_s=None, cooldown_s=None):
        self.platform = platform
        self.env_name = env_name
        self.target = target
        self.whitelist = whitelist
        self.rate_capacity = rate_capacity
        self.rate_window_s = rate_window_s
        self.cooldown_s = cooldown_s


class Channel:
    __slots__ = ("name", "mute", "platforms")

    def __init__(self, name, mute, platforms):
        self.name = name
        self.mute = mute
        self.platforms = platforms  # dict: platform -> PlatformTarget


class RoutingConfig:
    def __init__(self, channels):
        self.channels = channels  # dict: key -> Channel

    # ---- 載入∕構造 -----------------------------------------------------
    @classmethod
    def load(cls, path, environ):
        with open(path, encoding="utf-8") as f:
            doc = yaml.safe_load(f)
        return cls.from_dict(doc, environ)

    @classmethod
    def from_dict(cls, doc, environ):
        if (not isinstance(doc, dict) or doc.get("version") != 1
                or not isinstance(doc.get("channels"), dict)
                or not doc["channels"]):
            raise OpscoreError("bad_args", "routing 需 version:1 與非空 channels")
        channels = {}
        for name, ch in doc["channels"].items():
            if not isinstance(name, str) or not KEY_RE.match(name):
                raise OpscoreError("bad_args", f"頻道鍵不合法 {name!r}（C4: ^[a-z0-9_]+$）")
            if not isinstance(ch, dict):
                raise OpscoreError("bad_args", f"頻道 {name}: 需映射")
            extra_ch = set(ch) - {"platforms", "mute"}
            if extra_ch:
                raise OpscoreError("bad_args", f"頻道 {name}: 未知欄位 {sorted(extra_ch)}")
            mute = ch.get("mute", False)
            if not isinstance(mute, bool):  # 覆核 0527262-H4："false" 字串≠True
                raise OpscoreError("bad_args", f"頻道 {name}: mute 需布爾值 {mute!r}")
            plats_doc = ch.get("platforms")
            if not isinstance(plats_doc, dict):
                raise OpscoreError("bad_args", f"頻道 {name}: 需 platforms 映射")
            if not plats_doc and not mute:  # 空路由只准 mute:true（SPEC §3）
                raise OpscoreError("bad_args", f"頻道 {name}: 非 mute 頻道需至少一個平台")
            plats = {}
            for platform, t in plats_doc.items():
                plats[platform] = cls._target(name, platform, t, environ)
            channels[name] = Channel(name=name, mute=mute, platforms=plats)
        return cls(channels)

    @staticmethod
    def _target(channel, platform, t, environ):
        def bad(detail):
            raise OpscoreError("bad_args", f"{channel}/{platform}: {detail}")
        if platform not in PLATFORMS:
            bad(f"平台不支援 {platform!r}")
        if not isinstance(t, dict):
            bad("target 需為映射")
        extra = set(t) - _TARGET_KEYS
        if extra:
            bad(f"未知欄位 {sorted(extra)}")
        for key in ("to_env", "whitelist_env"):  # C1：兩者皆必要件
            v = t.get(key)
            if not isinstance(v, str) or not ENV_NAME_RE.match(v):
                bad(f"{key} 需為環境變數名（^[A-Z][A-Z0-9_]*$，拒 ID 形態）：{v!r}")
        for key in ("rate_capacity",):  # 整數正字（覆核 0527262-H4：1.9 拒、bool 拒）
            v = t.get(key)
            if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
                bad(f"{key} 需整數 {v!r}")
            if v is not None and v < 1:
                bad("rate_capacity >= 1")
        for key in ("rate_window_s", "cooldown_s"):  # 有限實數
            v = t.get(key)
            if v is not None:
                if isinstance(v, bool) or not isinstance(v, (int, float)) \
                        or not math.isfinite(v):
                    bad(f"{key} 需有限數字 {v!r}")
        if t.get("rate_window_s") is not None and t["rate_window_s"] <= 0:
            bad("rate_window_s > 0")
        if t.get("cooldown_s") is not None and t["cooldown_s"] < 0:
            bad("cooldown_s >= 0")
        raw = environ.get(t["to_env"])
        if raw is None or not str(raw).strip():
            raise OpscoreError("route_env_missing",
                               f"{channel}/{platform}: {t['to_env']} 未設定或空白（fail-closed）")
        wl_raw = environ.get(t["whitelist_env"])
        if wl_raw is None:  # 缺政策＝拒（C1）
            raise OpscoreError("whitelist_unreadable",
                               f"{channel}/{platform}: 白名單 {t['whitelist_env']} 未設定")
        entries = []
        for e in str(wl_raw).split(","):
            e = e.strip().lower()
            if not e:
                continue
            if not WL_ENTRY_RE.match(e):
                raise OpscoreError("target_forbidden",
                                   f"{channel}/{platform}: 白名單條目格式錯 {e!r}")
            entries.append(e)
        if not entries:  # 空政策＝拒（C1）
            raise OpscoreError("target_forbidden",
                               f"{channel}/{platform}: 白名單為空＝拒")
        return PlatformTarget(
            platform=platform, env_name=t["to_env"], target=str(raw).strip(),
            whitelist=frozenset(entries),
            rate_capacity=(int(t["rate_capacity"])
                           if t.get("rate_capacity") is not None else None),
            rate_window_s=(float(t["rate_window_s"])
                           if t.get("rate_window_s") is not None else None),
            cooldown_s=(float(t["cooldown_s"])
                        if t.get("cooldown_s") is not None else None))

    # ---- 路由 ----------------------------------------------------------
    def route(self, channel_name):
        ch = self.channels.get(channel_name)
        if ch is None:
            raise OpscoreError("route_unknown", f"未定義頻道 {channel_name!r}")
        return ch
