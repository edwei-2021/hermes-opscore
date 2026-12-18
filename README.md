# hermes-opscore

Hermes 房地產域重建 L2/L3：排程與投递外殼（程序內）。SPEC v2 已實作。

- 契約∕邊界正典：[docs/SPEC.md](docs/SPEC.md)（v2）。重啟語意＝新程序乾淨啟動、
  受理**新**工作；舊 run∕slot∕投递刻意不恢復（不做 outbox 重放∕佔位續用）。
- 持久物只有任務註冊表（期望狀態）：載入全量驗證、原子寫入、寫入失敗不動活權威。
- 受理閘：`Scheduler.startup()`＋接好 registry∕state_reader 的 `run_begin`——
  每次新 run 前查 paused（只擋 scheduled）∕L0 桶（擋所有新 run）；讀不到∕畸形
  一律 fail-closed。
- 投递生命週期：判定∕預扣（單鎖）→逐目標決策審計（失敗→歸還預扣＋零 transport）
  →transport→依結果收尾（SENT/UNKNOWN 保留去重視窗；確定未送歸還、可立即重試）。
- 中性：程式碼∕測試∕fixutures 無平台 ID∕站點字面值；白名單只以環境變數名入庫。
- 測試：`pytest tests -q`＝自有契約測＋外部驗收證物測（`test_contract_gaps.py`，
  外部專家提供，原封不動收錄，SHA-256 `9826061a…`）同跑；CI 另含乾淨 venv 的
  wheel 安裝煙測（error_map 隨套件分發）。
