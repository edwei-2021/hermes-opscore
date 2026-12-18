"""opscore — L2 排程＋L3 投递（SPEC v2 實作契約）。

邊界（docs/SPEC.md v2）：
- 重啟＝乾淨啟動受理**新**工作；無跨重啟重放、無 slot 恢復（R1/R2，Ed 12-18 核准）。
- 路由單點：RoutingConfig 只收環境變數名；ID 值零入庫。
- 外發閘門：白名單必要件；判定＋額度預扣同鎖（C1）。
- 結果四態：SENT／FAILED／SUPPRESSED／UNKNOWN；UNKNOWN 絕不自動重發。
"""
__version__ = "0.2.0"

from .errors import OpscoreError, error_map
from .routing import RoutingConfig, PlatformTarget, Channel, task_channel
from .gate import Gate
from .transport import TransportRegistry, TransportDown, TransportTimeout
from .audit import Audit
from .delivery import Message, deliver, Receipt, ReceiptItem, render, content_hash
from .l0 import new_run_block_reason
from .scheduler import Scheduler, TaskRegistry, FSM, Slot, Yielded, PRIORITY
from .watchdog import Watchdog

__all__ = [
    "OpscoreError", "error_map",
    "RoutingConfig", "PlatformTarget", "Channel", "task_channel",
    "Gate", "TransportRegistry", "TransportDown", "TransportTimeout",
    "Audit", "Message", "deliver", "Receipt", "ReceiptItem", "render",
    "content_hash", "new_run_block_reason",
    "Scheduler", "TaskRegistry", "FSM", "Slot", "Yielded", "PRIORITY",
    "Watchdog", "__version__",
]


def __getattr__(name):  # PEP 562：v2 刪除項明確 fail-closed（R1/R2 範圍回收）
    if name in ("pending_outbox", "fsm_recover"):
        raise AttributeError(
            f"{name} 已隨 SPEC v2 R1/R2 移除（跨重啟投放/slot 恢復不在範圍）")
    raise AttributeError(f"module 'opscore' has no attribute {name!r}")
