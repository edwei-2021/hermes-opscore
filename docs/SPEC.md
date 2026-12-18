# hermes-opscore SPEC（草案 v1，待 Ed 准後才實作）

層位：L2 排程（scheduler）＋ L3 投递（delivery）。下承 L1 datacore（不 import
L0），上供 L5/L6 域層與任務 YAML。**本層中性：不出現任何域名∕站名∕真實 chat ID。**

> **v1 由來**：外部覆核（external-20261218）判 v0 `reject`，條件 O1–O4 全數採納：
> O1 介面名稱∕契約對齊上游 REBUILD-PLAN §3.3/§3.4＋跨層錯誤映射；
> O2 自有持久 journal∕outbox＋投放結果（receipt∕UNKNOWN）契約；
> O3 路由檔單一表徵＋CI schema 驗證；O4 負路徑補完（通知不阻塞∕compaction∕型別化主防線）。
> 對照表見 §9。

## 0. 鐵律

1. **路由單點**：平台、chat ID、格式全部只存在于 `routing.yaml`（部署檔，不入庫）。
   任務碼∕腳本∕函式預設值**禁止**出現路由參數或 ID 常數
   ——教訓：tgwrap.sh 預設值繞過 router 造成告警誤投（12-09/12-10 事件）。
   lint 定位見 §6（型別化∕唯一出口為主防線，掃碼為防衛縱深）。
2. **不靜默改道**：目標解析不到∕白名單外∕平台不可用 → 拒送＋事件留痕，
   **絕不**換個目標發了算數。
3. **崩潰收尾**：FSM 每步轉移先寫 journal 再執行；重啟必依 journal 把未完成 run
   收尾（成功∕失敗∕中斷三態之一），不准無聲消失。journal 正典見 §4。
4. **讓路**：新請求＞排程（Ed 規則）。排程任務在 `run_slot` 內跑；讓路請求到達→
   在下一個安全點（檢查點，非硬砍）讓出；讓路成本高的任務，讓路前先發「需等多久」
   通知（通知經 L3；通知自身失敗照鐵律 9）。
5. **外發閘門**：一切對外訊息必過 `compliance_gate`（白名單∕頻控∕cooldown 去重）；
   內容合規判定在域層，本層只保證「閘门外一條都出不去」。
6. **附件政策**（平台能力差異，寫死在一處）：TG 支援原生附件（MEDIA 路徑）；
   LINE 無附件 → 檔改投 TG＋LINE 發文字通知（同一 Message 的雙投在路由層完成）。
7. 本層不直接碰網路∕資料庫：投递 sender 是可注入的 transport（測試用假 transport）；
   狀態持久化經本層 `JournalStore`（§4，可注入），L1 events 僅 best-effort 鏡像稽核。
8. **UNKNOWN 不自動重發**（O2）：平台已接受但收執未落盤的投放，結果一律標
   `UNKNOWN`，進對帳∕人工流程，**絕不**自動轉換成新一次發送。
9. **通知不阻塞主流程**（O4）：讓路通知∕告警本身投放失敗（拒送∕延遲∕UNKNOWN）
   → 記錄事件後照常繼續原動作；排程不得因自己的通知而死鎖。

## 1. 錯誤正典（O1：跨層映射，版本化）

局部碼：`route_unknown`／`target_forbidden`／`transport_down`／`slot_conflict`／
`bad_state`／`bad_args`／`route_env_missing`／`journal_corrupt`。
上層只准依全域四類（REBUILD-PLAN §3.0）決策；映射表＝`schemas/error_map.json`
（`version: 1`），含可重試性∕`retry_after_s`：

| 局部碼 | 全域類 | retryable | retry_after_s |
|---|---|---|---|
| `transport_down` | RETRY_AFTER | 是（進重試佇列） | 指數退避，上限 1h |
| `target_forbidden` | DENY_POLICY | 否 | — |
| `route_unknown` | DENY_POLICY | 否 | — |
| `route_env_missing` | DENY_POLICY | 否（fail-closed，§5） | — |
| `slot_conflict` | BLOCKED | 是 | 由持槽者心跳推算 |
| `bad_state` | DATA_MISMATCH | 否 | — |
| `bad_args` | DATA_MISMATCH | 否 | — |
| `journal_corrupt` | DATA_MISMATCH | 否（拒啟動） | — |

## 2. L2 scheduler 介面（O1：名稱對齊上游計畫）

- `task_register(name, cron, priority, bucket_tags[], entrypoint, config,
  cost_class="cheap", notify=None)` → 任務註冊表（L6 YAML 匯入）→產生∕暫停
  Hermes cron（不取代 cron）。`priority`∕`bucket_tags`∕`entrypoint`∕`config`
  為上游正典；`cost_class`∕`notify` 為讓路策略擴充。
- `task_pause(name, restore_note)`／`task_resume(name)`（O1）：暫停必記**原時程**
  ＋備註，可逐支還原；程序重啟依 registry 還原暫停態（不擅自恢復）。
  全停＝registry 全部 `task_pause`，一支不刪。
- **L0 熔斷→冷卻**（O1）：排程器週期讀 L0 `state()`；桶熔斷→`bucket_tags` 相符的
  任務自動轉 `COOLDOWN(until=retry_after)`；`retry_after=null`（protected 桶）→
  冷卻至人工 `breaker_reset`。冷卻不排空轉。
- `run_begin(name, priority, trace_id) -> Slot | Yielded`：佔用中依 `cost_class`
  決定等待∕`slot_conflict`；讓路點＝檢查點。`slot.heartbeat()`／`slot.end(status, detail)`。
- `preempt(name, reason)`：請求讓路；expensive 先發「預計等待」通知；
  通知失敗照鐵律 9（記錄＋繼續讓路，不死鎖）。
- `fsm_step(run_id, from_state, to_state, payload)`：journal 先行（§4
  `append_if_version`），再回准。
- `fsm_recover(run_id) -> recovery_plan`：依 journal 產出收尾動作清單（冪等）。
- `watchdog_register(name, check_cmd, ok_pattern, alert_channel, cooldown_s)`：
  通用看門狗規格（引擎化，不再一任務一 shell）；`watchdog_run(name, now=None)`
  回 `ok|alert|suppressed`（cooldown 內同因重複→suppressed 並計數）。
- `cooldown_state(name)` → 剩餘秒數∕被去重次數（除錯用）。

## 3. L3 delivery 介面（O1：上層只見 `deliver`）

`deliver(msg) -> receipt` ＝唯一對外入口；`route/render/send` 降為內部步驟。

- **Message.v1**（`schemas/message.schema.json`，version=1）：
  `{schema_version, task_id, permanent_ids[], intent: info|alert|report|question,
    channel, text, attachments: [{path, kind}], urgency}`
  ——`channel`＝邏輯名（`home`／`task:<id>`／…），**不是** chat ID；
  v0 的 `media_paths` 併入 `attachments`。舊形 dict 經 `Message.from_v0()` 適配
  （只加欄位不改語意），適配層隨 L6 導入期後移除。
- `route(msg) -> [PlanItem]`：依 routing.yaml（§5）展開 0..2 個投放計畫
  （TG 附件＋LINE 文字＝雙 PlanItem）；`[]` 僅限 `mute: true`，缺定義→`route_unknown`。
- `render(plan_item, msg) -> payload`：平台格式（TG Markdown／LINE 純文字降級）。
- `send(plan_item, payload, transport)`：過 `gate_check`（白名單∕頻控∕cooldown）後
  投放，全程落 `DeliveryAttempt`（§4）。
- **receipt**（O1/O2）：`{attempt_id, plan_items: [{platform, target_hash, outcome,
  platform_msg_id?, error?}], sent_at}`；outcome ∈ `SENT|FAILED|UNKNOWN|SUPPRESSED`
  （SUPPRESSED＝cooldown 去重，計數）。
- **重試佇列**（O1）：FAILED（retryable）→`PENDING→RETRYING(退避)→DEAD`；
  DEAD 發告警（alert 類免重試，防環）；佇列與 §4 原子域同檔同交易。

## 4. 持久 journal∕outbox（O2：本層自有，不託 L1 events）

**理由**：L1 events 是池事件流（append-only 稽核），無 compare-and-swap 條件寫∕
待發佇列語意；FSM∕outbox 需要 run 狀態＋冷卻預訂＋外發意圖**同筆原子提交**。
L1 仍作 best-effort 鏡像稽核（失敗不阻塞），本層 journal 為權威。

`JournalStore`（可注入；預設 SQLite 單檔，WAL＋fsync）：
- `append_if_version(run_id, expected_version, transition, idempotency_key) -> new_version`
  ——版本不符→`bad_state`（併發∕幽靈寫入防護）；同 `idempotency_key` 重放→回原結果（冪等）。
- `load(run_id) -> [transition]`
- `pending_outbox() -> [DeliveryAttempt]`
- **原子域**：run 狀態轉移＋冷卻預訂＋DeliveryAttempt 同一交易提交。

`DeliveryAttempt`（每 PlanItem 一條）：
`{attempt_id, run_id?, plan_snapshot{platform, env 名, payload_hash},
  state: INIT→SENT→RECEIPTED | FAILED | UNKNOWN, platform_msg_id?, updated_at}`
- 崩潰在 SENT 後∕RECEIPTED 前＝`UNKNOWN`；啟動掃描 UNKNOWN→對帳：TG 端可查詢比對
  （getUpdates∕message_id），比對不上→保持 UNKNOWN＋告警人工。
  TG∕LINE **皆無平台冪等鍵**→防重複投放靠 gate 的內容雜湊＋收件者＋時間窗 cooldown。
- **崩潰注入測例**（必測）：发送前殺／平台接受後殺／收執落盤後殺；
  TG 成功＋LINE 失敗之部分投放（兩 PlanItem 各自獨立收斂）。

**Compaction∕保留**（O4）：完成 run 留摘要∕末態，未完成 run 全留；
checkpoint＝新檔 fsync→atomic rename；
**不變式：replay(checkpoint∘suffix) == replay(全量)**（測例釘死）；
checkpoint 寫入中途崩潰→舊 checkpoint 仍可用（測崩潰點）。

## 5. 路由檔（O3：單一表徵＋schema 可執行）

`routing.yaml`（部署檔不入庫；repo 內 `routing.example.yaml` 為唯一正典範例）：

```yaml
version: 1
channels:
  home:
    platforms:
      telegram: {to_env: TG_HOME_ID, whitelist_env: TG_HOME_WL}
      line:     {to_env: LINE_HOME_ID}
  task_example:
    platforms:
      telegram: {to_env: TG_TASK_ID, whitelist_env: TG_TASK_WL}
    mute: false
```

- 欄位正典＝`to_env`／`whitelist_env`（**只有環境變數名**；ID 值零入庫，Ed 個資紅線）。
  v0 的 `to` 廢除（O3 之兩套表徵問題就此收斂）。
- `schemas/routing.schema.json` 制式化上形；**CI 以 schema 驗證 `routing.example.yaml`**（O3）。
- 頻道鍵名與訊息邏輯名同格式（`task_example` ↔ `task:<id>` 規範一致）。
- **環境變數解析在投放計畫提交前完成**（O4）：任何 `*_env` 未設定∕空白→
  `route_env_missing` fail-closed，零投遞、無 fallback。
- `route() -> []` **僅**限 `mute: true`（明確靜音＝合法零投放）；
  頻道缺定義∕平台全缺→`route_unknown`（錯誤，不是空清單）。

## 6. lint∕守護分層（O4）

1. **主防線＝型別化**：`RoutingConfig` dataclass 只接受 env 名；構造時拒絕形如 ID 的
   字面值（`-100\d{10}`、純長數字）→ 程式內不可能出現路由常數。
2. **主防線＝唯一出口**：transport 只經私有 registry 取得；CI 掃 L3 以外直接 import
   平台 SDK∕直連 HTTP 端點即紅。
3. **防衛縱深＝scoped lint**：全 repo 原文掃 ID 形態，白名單限 `tests/fixtures/`
   （假 ID）。知限：启发式（計算字串∕其他格式∕環境預設值可漏）——故不列為主保證。

## 7. 測試覆蓋矩陣（v0 ∕ O2 ∕ O3 ∕ O4 全併入）

| 面 | 測例 |
|---|---|
| 路由 | schema 驗證範例檔；`mute` 空清單 vs `route_unknown`；env 缺→fail-closed 零投遞；雙投展開 |
| 閘門 | 白名單外 `target_forbidden` 且**無任何投遞**；cooldown 去重∕到期重放∕SUPPRESSED 計數 |
| FSM∕journal | 正常鏈；`bad_state`；`append_if_version` 併發衝突；崩潰重放三態收尾（冪等重跑）；compaction 重放等價∕checkpoint 崩潰點 |
| run_slot | 佔用∕`slot_conflict`∕心跳續租∕死主自動回收 |
| 讓路 | cheap 立即讓；expensive 先發通知（含「預計等待」文，假 transport 驗）；**通知被拒→照讓不死鎖**（O4） |
| 投递 | 假 transport 成功→receipt；`transport_down` 不改道；TG 附件＋LINE 文字雙件序；TG 成功＋LINE 失敗部分投放；SENT 後崩潰→UNKNOWN 不自動重發（鐵律 8）；三崩潰點注入（O2） |
| L0 冷卻 | 假 `state()` 熔斷→任務自動 COOLDOWN；`retry_after=null`→等人工 reset |
| 錯誤映射 | `error_map.json` 與本∕上層局部碼一致性檢查（CI） |
| 中性 | 全 repo 原文掃：無 `-100\d{10}`∕無純數字 target∕無域名詞 |

## 8. 已知未測（誠實清單，v1）

- 真 TG∕LINE API 行為（限流∕長文截斷∕附件上限）＋**UNKNOWN 對帳在真平台的成功率**
  ——上線後另立觀察期。
- Hermes cron 匯入端整合（task_register→實際 crontab 生成器）於 L6 批次驗。
- journal 檔損毀**修復**（只測拒啟動）。
- 多程序同時跑 opscore（預設單寫者；跨機部署不在本期）。

## 9. 版本∕O1–O4 採納對照

| 覆核項 | 採納位置 | 做法 |
|---|---|---|
| O1 介面∕契約對齊 | §1、§2、§3 | 上游名稱為正典（priority/bucket_tags/entrypoint/config、task_pause/resume、deliver→receipt、Message.v1）＋跨層錯誤映射表（含 retryable∕retry_after_s）＋L0 熔斷→冷卻寫進介面條款 |
| O2 持久 journal∕結果契約 | §0-8、§3、§4 | 自有 JournalStore（append_if_version/load/pending_outbox，三態原子域）＋DeliveryAttempt＋UNKNOWN 政策（絕不自動重發）＋三崩潰點∕部分投放測例 |
| O3 路由 schema 可執行 | §5 | 單一 `to_env` 表徵；CI schema 驗證範例檔；env 未解析 fail-closed；`[]` 僅 mute、其餘為錯誤 |
| O4 負路徑∕lint 定位 | §0-9、§4、§6 | 通知不阻塞主流程；compaction 重放等價＋崩潰點測例；型別化∕唯一出口為主防線，scoped lint 降為防衛縱深（誠實標明启发式限制） |

- v0（`655e901`）：草案，覆核判 reject（O1–O4）。
- **v1（本版）**：待 Ed 逐條准駁 → 准後才開實作刀。
