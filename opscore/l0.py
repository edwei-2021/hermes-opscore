"""SPEC v2 §2（C2）：L0 冷卻经注入的 state_reader port；本層不 import L0。

欄位正典＝L0 碼 hermes-egressd/egressd/core.py（state() 每桶回
breaker: {open, level, open_until_in_s, protected, give_up}）。
**讀不到∕桶不明絕不視為 closed**（fail-closed）；這是對**新 run** 的檢查，
不涉及任何舊 run 恢復（R2）。
"""


def new_run_block_reason(buckets, state_reader):
    """無障礙→None；否則回穩定原因碼字串。"""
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
        br = entry["breaker"]
        if br.get("give_up"):
            return f"breaker_give_up:{b}"
        if br.get("open"):
            return f"breaker_open:{b}"
    return None
