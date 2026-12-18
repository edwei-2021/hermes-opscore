# hermes-opscore SPEC（v2）

層位：L2 排程（scheduler）＋ L3 投递（delivery）。下承 L1 datacore（不 import L0），
上供 L5/L6 域層與任務 YAML。**本層中性：不出現任何域名∕站名∕真實 chat ID。**

> **v2 由來**：外部覆核第二輪（Hermes-Opscore-SPEC-v1-Core-Review-2026-12-18）。
> Ed 核准的**重啟邊界**取代第一輪覆核較重的 outbox∕slot 恢復要求；R1∕R2 為範圍回收，
> C1–C6 全數採納。**本文件取代 REBUILD-PLAN §3.0「journal 先行∕殭屍防呆」在 L2∕L3
> 範圍的文字**（Ed 12-18 定案）。v1→v2 對照見 §9。

## 0. 鐵律

1. **路由單點**：平台∕chat ID∕格式只存在於 `routing.yaml`（部署檔不入庫；正典範例
   `routing.example.yaml`＋`schemas/routing.schema.json`，CI 驗證）。任務碼∕腳本∕
   預設值禁止出現路由參數或 ID 常數（tgwrap 教訓 12-09∕12-10）。防線分層見 §6。
2. **不靜默改道**：目標解析不到∕白名單外∕平台不可用→拒送＋事件留痕，絕不換目標發。
3. **重啟邊界（取代 v1 鐵律 3）**：重啟＝服務乾淨啟動並接受**新**工作。處理中∕未完成
   工作隨程序終止而遺失，**不**回復舊 run∕舊 slot∕舊訊息。被中斷的投放可能永不送達、
   且系統可能不知其是否被平台接受——這是刻意接受的極限。之後的排程∕使用者觸發都是
   **新 run**，一律過當前的路由∕白名單∕頻控∕冷卻檢查。服務監督器（supervisor）負責
   先停舊程序再起新程序（程序生命週期控制，非 slot 恢復）。
4. **讓路**：新請求＞排程（Ed 規則）。排程任務在 run slot 內跑；讓路點＝任務宣告的
   安全檢查點（checkpoint），非硬砍。讓路成本高的任務，讓路前先發「需等多久」通知
   （通知失敗照鐵律 9）。
5. **外發閘門（C1 強化）**：白名單為**必要件**——每個投放目標必宣稱 `whitelist_env`；
   白名單∕頻控∕cooldown 的「判定＋預扣」共用**一把鎖**（單進程模型；多進程投放需改
   共用原子儲存，不在本期）。缺∕空∕格式錯∕讀不到的政策＝**拒送**，零 transport 呼叫。
6. **附件政策**：TG 支援原生附件；LINE 無附件→檔改投 TG＋LINE 發文字通知（雙投在
   路由層展開）。
7. **不直接碰網路∕資料庫**：投递经可注入 transport（測試用假 transport）；L0 狀態经
   可注入 `L0StateReader` port（C2，不 import L0 套件）。
8. **UNKNOWN 不自動重發**：投放結果不明（呼叫已開始後逾時∕斷線）→ 回 `UNKNOWN`，
   本層∕呼叫端一律**不**自動重發。僅「確定未發生遠端副作用」的失敗（送出台階前拒送∕
   連線前失敗）可安全重試。
9. **通知不阻塞主流程**：讓路通知∕告警本身失敗（拒送∕延遲∕UNKNOWN）→記錄後照常
   繼續原動作；排程不得因自己的通知而死鎖。
10. **審計 fail-closed**：政策拒送與投放決定必留審計（JSONL）；**決定審計寫入失敗→
    不得送出**（先審計、後 transport）。結果審計失敗→回执標 `audit_error`（既成事實
    不回滾）。審計≠可重放：審計只是留痕。

## 1. 錯誤正典（跨層映射，`opscore/error_map.json`——隨套件分發，version 1）

| 局部碼 | 全域類 | retryable（呼叫端手動） | 備註 |
|---|---|---|---|
| `transport_down` | RETRY_AFTER | 是（僅確定無遠端副作用者） | 不回佇列，即時回呼 |
| `transport_timeout` | —→`UNKNOWN` | 否（鐵律 8） | 結果不明 |
| `target_forbidden` | DENY_POLICY | 否 | 白名單外∕政策缺∕空∕格式錯 |
| `route_unknown` | DENY_POLICY | 否 | 頻道鍵未定義 |
| `route_env_missing` | DENY_POLICY | 否 | env 未設定∕空白（啟動即拒） |
| `whitelist_unreadable` | DENY_POLICY | 否 | 讀不到政策＝拒 |
| `slot_timeout` | BLOCKED | 是 | 有界等待逾時 |
| `l0_state_unavailable` | BLOCKED | 是（下次新 run 重讀） | 讀不到≠closed（C2） |
| `bad_state` | DATA_MISMATCH | 否 | FSM 非法轉移 |
| `bad_args` ∕ `message_invalid` | DATA_MISMATCH | 否 | 結構不符 message schema |
| `audit_write_failed` | DATA_MISMATCH | 否（fail-closed，鐵律 10） | 決定審計失敗→未送 |

上層只准依全域四類（REBUILD-PLAN §3.0）決策。

## 2. L2 scheduler（程序內狀態；R2 範圍回收）

- `task_register(name, cron, priority, bucket_tags[], entrypoint, config,
  cost_class="cheap", notify=None)`／`task_pause(name, restore_note)`／`task_resume(name)`：
  **註冊表＝期望狀態（desired state），是本層唯一持久物**（原子寫 JSON：tmp∕fsync∕rename）。
  `task_pause` 必記原時程∕備註。重啟後**權威＝註冊表的期望狀態**；外部 cron 面只是投影：
  啟動時冪等重算未來排程（對帳函式可注入），**不承諾 cron 與儲存的原子交易**（C5）。
- **啟動序列（固定）**：載入∕驗證設定→初始化**空** runtime slot∕佇列→對帳未來 cron→
  讀當前 L0 狀態→開始受理新工作。絕不回呼舊任務∕續舊 slot∕重發舊訊息。
- **受理閘（實作正典，覆核 0527262-B1＋R5-B1）**：`Scheduler(registry=…, state_reader=…,
  required_buckets=…)`＋`startup(apply_cron)` 是唯一生產路徑。`run_begin` 對**每次新
  run** 先過受理檢查：paused **只擋 scheduled**（暫停語意＝停自動排程；manual∕
  interactive 明確放行）；L0 桶∕畸形∕讀不到**擋所有新 run**（回 `Yielded`，原因碼
  `paused`／`breaker_open:<b>`／`breaker_give_up:<b>`／`l0_state_unavailable:<b>`…）。
  **交槽前重驗**（R5-B1）：排隊期間 L0 轉開∕任務被 pause 時，於取得空槽的瞬間
  重跑同一受理檢查，仍blocked→`Yielded(當下原因)`，不得發 Slot。
  **佇列清理∕喚醒義務（覆核 R6）**：任何「未獲槽而離開佇列」的路徑（交槽拒批、
  逾時）都在持鎖下完成移除並 `notify_all()`——被拒頭部不得滯留卡死
  後續新工作；`is_idle()` 須如實反映佇列已空。
  **生產配置＝注册表＋L0 受理閘同時存在**：此配置下必須 `startup()` 成功才准受理，
  未啟動一律 `Yielded("not_started")`（R5-B1：對帳先於受理）；desired 面存在 cron
  而 startup 未獲 `apply_cron`→拒絕啟動（`bad_state`，不得靜默跳過對帳）。未注入
  依賴的 `Scheduler` ＝純程序內互斥原語，僅供測試∕內部組件，生產服務不得直接使用。
- `run_begin(name, priority, cost_class) -> Slot | Yielded`（C3）：
  優先級正典 `interactive(0) > manual(1) > scheduled(2)`，**同級 FIFO**；等待有界
  （`max_wait_s`，逾時→`slot_timeout`）；單程序模型下同時只有一個 holder；
  `slot.checkpoint() -> bool`（False＝讓路請求已核准，任務應收尾）、
  `slot.end(status)`（done∕failed∕yielded）。程序換代後 slot 全空，無跨重啟佔位∕世代令牌要求。
- `preempt(name, reason, notify=None)`：對 expensive 任務先發「預計等待」通知；
  通知例外∕被拒→記錄事件後照樣推進讓路（鐵律 9）。
- FSM（程序內）：`IDLE→RUNNING→DONE|FAILED|YIELDED→(COOLDOWN)→IDLE`；
  非法轉移→`bad_state`。**無 `fsm_recover`**（v1 刪除項）。
- **L0 冷卻（C2，欄位正典）**：排程器经注入的 `L0StateReader`（`state_reader() -> dict`）
  讀 L0；每桶 `breaker` 欄位正典＝L0 碼 `egressd/core.py`（`open`、`level`、
  `open_until_in_s`、`protected`、`give_up`）。**任一所需桶 open∕讀取失敗∕桶不明→
  擋新 run**（`l0_state_unavailable`／`breaker_open`）；`open_until_in_s` 視為**duration**，
  到期後**重讀**才准行；`give_up`→等人工 reset；**讀不到∕畸形一律不視為 closed**——
  `breaker` 需為映射且 `open`∕`give_up` 為布爾值，缺欄∕型錯→`l0_state_unavailable:<bucket>`。
- `watchdog_register(name, check, ok_pattern, alert_channel, cooldown_s)`（C5）：
  `check` 只能是**信任註冊表內的 callable** 或 **argv 清單**（`shell=False`、
  必有 timeout∕輸出上限）；`watchdog_run(name, now=None) -> ok|alert|suppressed`
  （同因 cooldown 重複→suppressed 並計數）。告警只走邏輯頻道名→L3。

## 3. L3 delivery（程序內；R1 範圍回收）

`deliver(msg) -> receipt` 於**當次呼叫內**完成：route→authorize→gate→transport→回結果。
**無持久投放佇列、無 `pending_outbox()`、無跨重啟重試佇列、不重組舊訊息內容**（R1）。

- **Message.v1**（`schemas/message.schema.json`，已入庫）：
  `{schema_version, task_id, permanent_ids[], intent: info|alert|report|question,
    channel, text, attachments: [{path, kind}], urgency}`；
  `channel`＝邏輯鍵（見下），**不是** chat ID。
- **頻道鍵正典（C4）**：`^[a-z0-9_]+$`（無大寫∕無冒號）；任務頻道編碼器
  `task_<id>`＝`"task_" + id.lower() 後非 [a-z0-9_] 一律轉 "_"`。YAML 鍵∕範例∕訊息
  同一格式；未定義鍵→`route_unknown` fail-closed。`mute: true` 仍是**唯一**合法空路由
  （muted 頻道准 `platforms: {}`；schema∕runtime 一致，非 mute 頻道需至少一個平台）。
- **白名單語意（C1）**：白名單＝「准哪些 `task_id` 經此頻道∕平台外發」的集合，
  env 值逗號分隔；正規化＝逐條 strip∕lower；`*` ＝全准（仍需顯式宣告）。
  缺 env∕空值∕格式錯∕讀不到→`target_forbidden`∕`whitelist_unreadable`，零 transport。
- **判定∕預扣同鎖**：白名單成員＋頻控（capacity/window_s）＋內容雜湊 cooldown 去重，
  在一次鎖持有內完成判定與額度預扣（並發兩送不得同耗一額度）。
- **預扣生命週期（覆核 0527262-H1）**：allow 回傳 token；`SENT`∕`UNKNOWN` 保留去重視窗
  （保守防重發）；**確定未送達**（transport_down∕無 transport）→`release(token)` 歸還，
  允許立即安全重試；release 只認自己的 token，不誤釋他人佔用。頻控額度由「企圖」
  消耗、失敗不回滾（保守保護遠端端點）。
- **runtime 正字＝schema 正字（覆核 0527262-H4/H5）**：直接構造與 `from_dict` 走同一
  驗證路徑；整數欄位拒小數∕bool、`mute` 需布爾值、數字需有限、ID 不經 `str()` 轉化。
- `deliver` 逐項結果：`SENT`（含 `platform_msg_id`）∕`FAILED`（確定無遠端副作用）∕
  `SUPPRESSED`（cooldown 重複）∕`UNKNOWN`（鐵律 8）。**回執含逐項 ID**；程序終止後
  不要求可重組的回執持久化。呼叫端只准對「確定無遠端副作用」的失敗安全重試。
- `render`：TG Markdown／LINE 純文字降級＋鐵律 6 附件政策。
- 審計：投放**逐目標決定**（含 `policy_denied`）先行落 JSONL，任何決定審計失敗→歸還
  預扣＋整批零 transport（`audit_write_failed`）；結果審計失敗僅標 `audit_error`。

## 4. 持久化邊界（R1∕R2 回收後的最小集）

持久物**只有**：任務註冊表∕期望暫停狀態（原子寫 JSON）。
runtime slot∕FSM∕投放意圖∕回執＝程序內，死了就死了（鐵律 3）。
審計 JSONL＝留痕 append-only（決定審計 fail-closed）。
v1 的 WAL journal∕`append_if_version`∕outbox∕checkpoint 重放等價**全部移除**——
若日後要更強的投放保證，另立里程碑重啟儲存契約（覆核同此立場）。

## 5. 路由檔（v2）

`routing.yaml`（部署檔不入庫）；正典範例 `routing.example.yaml`：

```yaml
version: 1
channels:
  home:
    platforms:
      telegram: {to_env: HOMETG_ID, whitelist_env: HOME_WHITELIST}
  task_example:
    platforms:
      telegram: {to_env: TASK_TG_ID, whitelist_env: TASK_WHITELIST,
                 rate_capacity: 20, rate_window_s: 60, cooldown_s: 300}
      line: {to_env: TASK_LINE_ID, whitelist_env: TASK_WHITELIST}
    mute: false
```

- `whitelist_env` 為 schema **必要件**（C1；v1 可選是漏洞）。
- 頻道鍵 pattern 與 §3 編碼器一致（`^[a-z0-9_]+$`，C4）。
- 選配（頻控∕去重）：`rate_capacity`／`rate_window_s`／`cooldown_s`。
- CI：以 schema 驗證正例＋**已知非法反例**（`tests/fixtures/routing_bad.yaml`：
  缺 whitelist_env∕to_env 灌 ID 形態→必須被拒）（C6）。
- CI（發布閘）：自有契約測＋**外部驗收證物測**（`tests/test_contract_gaps.py`，
  原封收錄）同跑；另於乾淨 venv 安裝**建置出的 wheel** 煙測錯誤映射隨套件分發
  （`tools/wheel_smoke.py`）。雙 OS×雙 Python 版本。

## 6. lint∕守護分層（同 v1， unchanged）

主防線＝型別化 `RoutingConfig`（構造拒 ID 形態字面值）＋唯一 transport registry；
防衛縱深＝scoped lint（`-100\d{10}` 等形態，白名單限 `tests/fixtures/`，誠實標明启发式限制）。

## 7. 測試覆蓋矩陣（含覆核「Focused acceptance」全表）

| 面 | 測例 |
|---|---|
| 重啟邊界 | 殺程序時佔用 slot＋曾嘗試投放→替身程序以**空** slot 受理新任務；不回呼舊 entrypoint∕不重發舊訊息 |
| 期望狀態 | 重啟載入暫停設定→未來 cron 依期望狀態對帳；不恢復任何 active slot |
| 白名單∕env | 缺 whitelist_env env∕target env 空白→零 transport＋穩定政策錯；政策拒的目標到不了 transport stub |
| 額度鎖 | 併發兩送搶最後 1 額度→恰一成功（單進程模型） |
| L0 適配 | 假 state 用**正典欄位**：closed 放行∕open 擋∕讀取失敗擋∕give_up 擋到人工∕多桶∕到期重讀放行 |
| 投递結果 | 呼叫開始後逾時→UNKNOWN 且 transport 只被叫一次（無自動重發）；SENT∕FAILED（連不上，確定無副作用）∕SUPPRESSED 計數；TG＋LINE 部分成功各自獨立成項 |
| 審計 | 決定審計寫入失敗→整批未送＋`audit_write_failed`；結果審計失敗→回执 audit_error |
| slot∕讓路 | 優先級∕同級 FIFO∕有界等待 `slot_timeout`∕checkpoint 讓路；通知被拒→讓路照推進（不死鎖） |
| FSM | 合法鏈；非法轉移 `bad_state`；無 recover API（刪除確認） |
| watchdog | argv `shell=False`∕timeout∕輸出上限；同因重複 suppressed∕計數 |
| schema∕中性 | 正例∕反例（C6）；全 repo 原文掃：無 `-100\d{10}`∕無 ID 形態 target∕無域名詞 |

## 8. 已知未測（誠實清單）

- 真 TG∕LINE API 行為（限流∕截斷∕附件上限）；UNKNOWN 的真實平台含義。
- Hermes cron 匯入端整合（registry→實際 crontab 產生器）於 L6 批次驗。
- 多程序∕多機投放（需共用原子儲存，本期明確排除）。
- 崩潰視窗內「決定審計已寫∕transport 未完成」的留痕解讀依賴人工（刻意極限）。

## 9. 版本∕v1→v2 對照

| 覆核項 | 處置 |
|---|---|
| R1（撤回持久 outbox 要求） | **採納**：刪 `pending_outbox()`∕持久重試佇列∕跨重啟重發；§3 改為呼叫內完成＋UNKNOWN 政策；後果（中斷訊息可能永不送達∕狀態不明）寫入鐵律 3 |
| R2（撤回跨重啟 slot∕FSM 恢復） | **採納**：slot∕FSM 程序內；刪 `fsm_recover`∕世代令牌；暫停∕註冊期望狀態持久化（≠slot 恢復）；supervisor 先停舊再起新入文 |
| C1 白名單必要件 | **採納**：schema 必要件＋缺∕空∕錯＝拒＋判定預扣同鎖＋白名單語意∕正規化成文 |
| C2 L0 欄位錯 | **採納**：`L0StateReader` port＋正典欄位（open∕open_until_in_s∕protected∕give_up）＋讀不到＝擋＋到期重讀；已對 L0 碼 `core.py:1205-1208` 核實 |
| C3 slot∕投放結果定義 | **採納**：優先級正典∕FIFO∕有界等待∕checkpoint；SENT∕FAILED∕SUPPRESSED∕UNKNOWN＋「僅確定無遠端副作用可重試」 |
| C4 route 鍵慣例 | **採納**：`^[a-z0-9_]+$`＋`task_<id>` 編碼器；未定義鍵 fail-closed；mute 唯一空路由 |
| C5 運作邊界 | **採納**：cron＝期望狀態投影、啟動冪等對帳、不承諾原子跨面；watchdog callable∕argv shell=False∕timeout∕輸出上限 |
| C6 CI 可執行化 | **採納**：`error_map.json`∕`message.schema.json` 入庫（v1 只有規範引用沒有檔）；反例 fixture 入 CI；真 runtime 測入 CI |

- v0 `655e901` reject（O1–O4）→ v1 `04740a9`（採 O1–O4，但超範圍）→ **v2（本版）**。
- 狀態：**Ed 已授權「可用部分直接併入、開始實作」**（12-18）。本 SPEC 即實作契約。
