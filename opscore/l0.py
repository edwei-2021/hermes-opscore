"""SPEC v2 §2（C2）：L0 冷卻经注入的 state_reader port；本層不 import L0。

欄位正典＝L0 碼 hermes-egressd/egressd/core.py（state() 每桶回
breaker: {open, level, open_until_in_s, protected, give_up}）。
**讀不到∕桶不明∕資料畸形絕不視為 closed**（fail-closed，覆核 0527262-B2）：
open∕give_up 必須是布爾值，缺欄∕型錯→l0_state_unavailable:<bucket>。
這是對**新 run** 的檢查，不涉及任何舊 run 恢復（R2）。
"""


def _breaker_blocked(b, br):
    """回傳原因碼或 None（資料可用且放行）。畸形→l0_state_unavailable:<b>。"""
    unavailable = f"l0_state_unavailable:{b}"
    if not isinstance(br, dict):
        return unavailable
    open_, give_up = br.get("open"), br.get("give_up")
    if not isinstance(open_, bool) or not isinstance(give_up, bool):
        return unavailable  # 缺欄∕型錯＝不明→擋（缺省絕不視為 closed）
    level = br.get("level", 0)
    if level is not None and (isinstance(level, bool) or not isinstance(level, int)):
        return unavailable
    if give_up:
        return f"breaker_give_up:{b}"
    if open_:
        return f"breaker_open:{b}"
    return None


def new_run_block_reason(buckets, state_reader):
    """無障礙→None；否則回穩定原因碼字串。任何不明一律擋新 run。"""
    if not buckets:
        return None
    try:
        st = state_reader()
    except Exception:
        return "l0_state_unavailable"
    if not isinstance(st, dict):
        return "l0_state_unavailable"
    for b in buckets:
        entry = st.get(b)
        if not isinstance(entry, dict) or "breaker" not in entry:
            return f"l0_state_unavailable:{b}"
        reason = _breaker_blocked(b, entry["breaker"])
        if reason:
            return reason
    return None
