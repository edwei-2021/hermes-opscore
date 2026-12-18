"""CI wheel 煙測：在乾淨 venv 裝 wheel 後驗證映射檔隨套件分發∕錯誤歸類可用。
從非 repo 目錄執行（避免 source tree 陰影）。"""
from importlib import resources

from opscore.errors import OpscoreError

assert resources.files("opscore").joinpath("error_map.json").is_file()
assert OpscoreError("transport_down").global_class == "RETRY_AFTER"
assert OpscoreError("transport_timeout").global_class == "DATA_MISMATCH"
assert OpscoreError("transport_timeout").retryable is False
assert OpscoreError("target_forbidden").global_class == "DENY_POLICY"
print("wheel-smoke ok:", __import__("opscore").__version__)
