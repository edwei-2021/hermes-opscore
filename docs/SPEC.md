# hermes-opscore SPEC（草案 v0，待 Ed 准後才實作）

層位：L2 排程（scheduler）＋ L3 投递（delivery）。下承 L1 datacore（不 import
L0），上供 L5/L6 域層與任務 YAML。**本層中性：不出現任何域名∕站名∕真實 chat ID。**

## 0. 鐵律

1. **路由單點**：平台、chat ID、格式全部只存在于 `routing.yaml`（部署檔，不入庫）。
   任務碼∕腳本∕函式預設值**禁止**出現路由參數或 ID 常數
   ——教訓：tgwrap.sh 預設值繞過 router 造成告警誤投（12-09/12-10 事件）。
   CI lint：本 repo 與任務檔掃 ID 形態（`-100\d{10}`、純長數字 target）即紅。
2. **不靜默改道**：目標解析不到∕白名單外∕平台不可用 → `DatacoreError` 級拒送
   ＋事件留痕，**絕不**換個目標發了算數。
3. **崩潰收尾**：狀態機（FSM）每步轉移先寫 journal 再執行；重啟必依 journal
   把未完成 run 收尾（成功∕失敗∕中斷三態之一），不准無聲消失。
4. **讓路**：新請求＞排程（Ed 規則）。排程任務在 `run_slot` 內跑；讓路請求到達→
   在下一個安全點讓出；讓路成本高的任務，讓路前先發「需等多久」通知（通知經 L3）。
5. **外發閘門**：一切對外訊息必過 `compliance_gate`（白名單∕頻控∕ cooldown 去重）；
   內容合規判定在域層，本層只保證「閘门外一條都出不去」。
6. **附件政策**（平台能力差異，寫死在一處）：TG 支援原生附件（MEDIA 路徑）；
   LINE 無附件 → 檔改投 TG＋LINE 發文字通知（同一 Message 的雙投在路由層完成）。
7. 本層不直接碰網路∕資料庫：投递 sender 是可注入的 transport（測試用假 transport）；
   狀態持久化經 L1 events 或呼叫方傳入的 store。

## 1. 錯誤正典

`route_unknown`（邏輯通道無定義）∕`target_forbidden`（白名單外）∕
`transport_down`（平台不可用；拒送不改道）∕`slot_conflict`（run_slot 被佔且
不願等待）∕`bad_state`（FSM 非法轉移）∕`bad_args`。

## 2. 介面

### L2 scheduler
- `task_register(task_id, cron, entry, notify, cost_class)` → 任務註冊表（L6 YAML 匯入）；
  `cost_class`（cheap∕expensive）決定讓路策略。
- `run_begin(task_id, trace_id) -> slot`：取 run_slot；佔用中依 cost_class 決定
  等待∕`slot_conflict`。`slot.heartbeat()`／`slot.end(status, detail)`。
- `preempt(task_id, reason)`：請求讓路；expensive 任務先發「預計等待」通知。
- `fsm_step(run_id, from_state, to_state, payload)`：journal 先行，再回准。
- `fsm_recover(run_id) -> recovery_plan`：依 journal 產出收尾動作清單（冪等）。
- `watchdog_register(name, check_cmd, ok_pattern, alert_channel, cooldown_s)`：
  通用看門狗規格（引擎化，不再一任務一 shell）；`watchdog_run(name, now=None)`
  回 `ok|alert|suppressed`（cooldown 內同因重複→suppressed 並計數）。
- `cooldown_state(name)` → 剩餘秒數∕被去重次數（除錯用）。

### L3 delivery
- `Message(channel, kind, text, media_paths, urgency)`：`channel`＝邏輯名
  （`home`∕`task:<id>`∕...），**不是** chat ID。
- `route(msg) -> [PlanItem]`：依 routing.yaml 解析成 0..2 個投放計畫
  （TG 附件＋LINE 文字即雙 PlanItem）；解析不到→`route_unknown`。
- `render(plan_item, msg) -> payload`：平台格式（TG Markdown／LINE 純文字降級）。
- `send(plan_item, payload, transport)`：過 compliance_gate 後投放；回執寫事件。
- `gate_check(plan_item, msg) -> allow|deny(reason)`：白名單∕頻控∕cooldown。

### 路由檔（部署層，不入庫；repo 內只放 routing.example.yaml）
`channels.<name>: {platforms: [...], to: "<ID 環境變數名>", whitelist_env: "..."}`
——ID 一律經環境變數名引用，政策檔零密鑰零 ID（沿用 Ed 個資紅線）。

## 3. 測試覆蓋矩陣（實作時逐項對應測例名）

| 面 | 測例 |
|---|---|
| 路由 | route 解析∕雙投展開∕`route_unknown`∕routing 檔含真 ID 時 lint 紅 |
| 閘門 | 白名單外 `target_forbidden` 且**無任何投遞**；cooldown 去重∕到期重放 |
| FSM | 正常鏈∕`bad_state`∕journal 崩潰重放三態收尾（冪等重跑） |
| run_slot | 佔用∕`slot_conflict`∕心跳續租∕死主自動回收 |
| 讓路 | cheap 立即讓∕expensive 先發通知（通知走假 transport 可驗） |
| 投递 | 假 transport 成功∕`transport_down` 不改道∕TG 附件＋LINE 文字雙件序 |
| 中性 | 全 repo 原文掃：無 `-100\d{10}`∕無純數字 target∕無域名詞 |

## 4. 已知未測（誠實清單）
- 真 TG∕LINE API 行為（限流、長文截斷、附件大小上限）——上線後另立觀察期。
- Hermes cron 匯入端整合（task_register→實際 crontab 生成器）於 L6 批次驗。
- journal 檔損毀復原（只測拒絕啟動，不測修復）。

## 5. 版本
v0 草案：待 Ed 逐條准駁→定稿 v1 才開實作刀。
