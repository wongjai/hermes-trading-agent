# Blueprint v0.2 — Polymarket Cross-Market Logical Arbitrage System (Full-Auto)

> **Document Status:** `v0.2 — Ready for Dual External Audit (Claude + GPT)`  
> **Local Repo:** `~/Documents/LLM/hermes-trading-agent/`  
> **Remote Backup Repo:** `wongjai/hermes-trading-agent` (Private)  
> **Runtime Profile:** `~/.hermes/profiles/trader/`  
> **Core Stack:** Hermes Agent + Hindsight Cloud (Isolated Bank) + `jev` / `gemini-decision-1` + Deterministic Python CLOB Engine + Telegram Control Bot

---

## 🔍 Instructions for Auditors (給 Claude 與 GPT 嘅審計指引)

請以 **資深預測市場量化架構師（Prediction-Market Quant Architect）＋ 分佈式系統與安全審計員** 嘅標準審閱本藍圖：

1. **唔需要客套讚美**：請專注找出會導致**真實虧損、單邊裸奔（Legging Exposure）、結算條款踩雷、競態條件（Race Conditions）、API 限流崩潰、或隱性成本食晒利潤**嘅漏洞。
2. **請直接填寫每個章節底部嘅專屬欄位**：
   * Claude 請只填寫 **`[Claude Audit]`** 及文末 **`9.2 Claude Final Verdict`**；
   * GPT 請只填寫 **`[GPT Audit]`** 及文末 **`9.3 GPT Final Verdict`**；
   * 保留對方欄位原樣，方便雙模型交叉對比。
3. **嚴重度標籤規範**：每條意見請標註 `[BLOCKER]`（必須改否則不可上實盤）、`[HIGH]`、`[MEDIUM]` 或 `[NIT]`，並附帶**具體修改方案**。

---

## 1. 策略核心與數學約束（Strategy Thesis & Payoff Guarantees）

### 1.1 核心理念
放棄同高頻機構硬碰毫秒延遲嘅單盤搶單（如 5m BTC 漲跌、網球實時比分），亦放棄負偏度執散銀（單買 `99¢` 賭唔翻盤）。本系統專注於 **Polymarket 跨市場邏輯約束套利（Cross-Market Logical Constraint Arbitrage）**：利用 **AI 讀懂自然語言結算條款** 找出具備嚴格數學關係嘅市場配對，再由 **純確定性程式（0 LLM 延遲、0 Token）** 毫秒級全自動鎖定無方向風險利潤。

### 1.2 三類嚴格數學關係

#### 類型 A：嚴格邏輯包含（`A ⇒ B`，即若 A 為真，B 必然為真）
* **例子**：
  * `A` =「BTC 12 月內觸及 $120,000」；`B` =「BTC 12 月內觸及 $110,000」
  * `A` =「某球隊奪得總冠軍」；`B` =「該球隊晉級四強」
  * `A` =「聯儲局全年減息 ≥ 3 次」；`B` =「聯儲局全年減息 ≥ 2 次」
* **套利組合**：同時買入等量份數（Shares）嘅 **`NO(A)` + `YES(B)`**，設雙邊含費總成本為 $C < \$1.00$：

| 最終真實世界狀態 | `NO(A)` 結算 | `YES(B)` 結算 | 組合總派彩 | 淨損益（設 $C = \$0.95$） |
| :--- | :---: | :---: | :---: | :--- |
| $A=1, B=1$（兩者皆發生） | `$0` | `$1` | **`$1.00`** | **保底 `+$0.05` (+5.26%)** |
| $A=0, B=0$（兩者皆不發生） | `$1` | `$0` | **`$1.00`** | **保底 `+$0.05` (+5.26%)** |
| $A=0, B=1$（B 發生但 A 未發生） | `$1` | `$1` | **`$2.00`** | **免費 Jackpot `+$1.05` (+110.5%)** |
| $A=1, B=0$（A 發生但 B 不發生） | `$0` | `$0` | `$0.00` | *若條款 100% 同源一致，邏輯上不可能* |

#### 類型 B：跨頁面等價市場（`A ⇔ B`）
* 同一客觀事件喺唔同 Event 頁面下開出獨立訂單簿；當 `Ask(YES_A) + Ask(NO_B) + Fees < $1.00`（或反向）時，雙邊買入鎖定 `$1.00` 結算。

#### 類型 C：同源互斥完全覆蓋組合（`∑ A_i = 1`）
* 多個互斥且必居其一嘅獨立二元市場（需區分標準二元市場 vs Polymarket `neg_risk` 市場），當全部選項 `Ask(YES_i)` 總和含費 `< $1.00` 時買入一籃子鎖定 `$1.00`。

### 📝 Audit Slot — Section 1
* **[Claude Audit]:** *(Pending review — evaluate mathematical completeness, NegRisk equivalence caveats, fee/capital lockup drag, etc.)*
* **[GPT Audit]:** *(Pending review — evaluate mathematical completeness, NegRisk equivalence caveats, fee/capital lockup drag, etc.)*
* **[Owner Resolution]:** *(Pending)*

---

## 2. 雙平面系統架構（慢路徑預審 ＋ 快路徑全自動執行）

為解決「人工 `/approve` 趕唔切套利窗口」與「AI 直接落單太慢兼怕條款中伏」嘅矛盾，系統採用 **Slow Plane（事前審查白名單）** 與 **Fast Plane（0 延遲全自動執行）** 徹底解耦：

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ SLOW PLANE: OFFLINE DISCOVERY & CONTINUOUS RULE AUDIT (Every 30m–6h)         │
│                                                                              │
│  [Polymarket Gamma API]                                                      │
│         │ (Active markets + descriptions + resolutionSource + endDate)       │
│         ▼                                                                    │
│  [1. Candidate Pair Generator] (Entity/Topic clustering + Date window match) │
│         │                                                                    │
│         ▼                                                                    │
│  [2. System 1 Gate: `jev` / `gemini-decision-1`] ($0 output token rubric)    │
│      Checks: exact oracle match, cutoff match, void/tie rule match           │
│         │ (Pass high-score candidates only)                                  │
│         ▼                                                                    │
│  [3. System 2 Adversarial Audit: Hermes `trader` + Hindsight `recall`]       │
│      Prompt tries to construct ANY valid scenario where A=1 & B=0            │
│         │                                                                    │
│         ├──► TIER_1_STRUCTURED (Same template/oracle, score >= 0.99)         │
│         │        └──► Auto-write to `trusted_pairs.json`                     │
│         └──► TIER_2_CROSS_EVENT (Wording differs)                            │
│                  └──► Push 1-time Whitelist Card to TG (`/trust <pair_id>`)  │
│                                                                              │
│  [4. Rule-Hash & UMA Dispute Watcher (Every 5m)]                             │
│      Hashes market rules/clarifications; ANY change -> Instant Quarantine!   │
└──────────────────────────────────────┬───────────────────────────────────────┘
                                       │ Reads pre-approved `trusted_pairs.json`
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ FAST PLANE: ZERO-LLM FULL-AUTO EXECUTION ENGINE (Continuous CLOB WebSocket)  │
│                                                                              │
│  [Sharded CLOB WS Pool] (<25 markets/conn, auto-unsub, 4008 rate-limit guard)│
│         │ (Real-time orderbook updates)                                      │
│         ▼                                                                    │
│  [Depth-Aware Edge Engine]                                                   │
│   Walks book depth for target shares -> checks:                              │
│   VWAP_Ask(Leg1) + VWAP_Ask(Leg2) + DynamicFees + SlippageBuf <= 1 - MinEdge │
│         │                                                                    │
│         ▼ (Triggered! 0 LLM calls, <100ms local decision)                    │
│  [Hard Risk Guard (`risk_engine.py`)] ──(Reject)──► Audit Log                │
│         │ (Approved)                                                         │
│         ▼                                                                    │
│  [Atomic Two-Leg Executor (`py-clob-client-v2`)]                             │
│   Step 1: Submit FOK on THINNER leg                                          │
│           ├─ Canceled/Unfilled -> Abort cleanly (0 exposure)                 │
│           └─ Filled -> Step 2: Submit FAK/FOK on THICKER leg                 │
│                        ├─ 100% Filled -> HEDGED! Log + TG Report             │
│                        └─ Miss/Partial -> AUTO-UNWIND Leg 1 + Cooldown + TG! │
│                                                                              │
│  [Early-Exit Recycler]                                                       │
│   If Bid(Leg1) + Bid(Leg2) - ExitFees >= Cost + TargetProfit -> Auto-Close   │
└──────────────────────┬───────────────────────────────────────┬───────────────┘
                       │                                       │
                       ▼                                       ▼
┌────────────────────────────────────────┐   ┌─────────────────────────────────┐
│ INDEPENDENT WATCHDOG (Every 30s)       │   │ CONTROL, REPORT & MEMORY PLANE  │
│ - Reconciles Polygon ERC-1155 CTF      │   │ - Hermes `trader` Telegram Bot  │
│   balances vs SQLite (`unhedged == 0`) │   │   (/kill /pause /status /trust) │
│ - Unwinds orphan legs if >30s          │   │ - Hindsight Cloud (`poly-arb`)  │
│ - Auto-redeems settled CTF -> USDC     │   │   Logs traps, fills & `reflect` │
└────────────────────────────────────────┘   └─────────────────────────────────┘
```

### 📝 Audit Slot — Section 2
* **[Claude Audit]:** *(Pending review — evaluate Slow/Fast decoupling, state synchronization between planes, latency bottlenecks, etc.)*
* **[GPT Audit]:** *(Pending review — evaluate Slow/Fast decoupling, state synchronization between planes, latency bottlenecks, etc.)*
* **[Owner Resolution]:** *(Pending)*

---

## 3. Slow Plane 規格：配對發現與「零容忍」條款防雷

Polymarket 跨市場套利最大死因唔係程式 bug，而係 **Resolution Mismatch（條款細字唔一致導致 `A=1, B=0` 雙輸）**。Slow Plane 設 4 重防線：

### 3.1 候選配對生成（Candidate Discovery）
* 每 2 小時拉取 Gamma API 活躍市場（過濾掉流動性極死或距離結算 `> 90` 日導致年化資金效率過低嘅長尾盤，除非預期提早平倉）。
* 按實體標籤（Entity / Event Slug / Asset Ticker / 時間窗）聚類，只對同主題簇內嘅市場組合構造候選對 `(A, B)`，避免 $O(N^2)$ 全量爆炸。

### 3.2 第 1 閘：`jev` / `gemini-decision-1` 結構化條款審查
將市場 A 與市場 B 嘅完整 JSON（`question`, `description`, `resolutionSource`, `endDate`, `negRisk`）作為單一 `state` 輸入，一次過評估以下 typed questions（0 output tokens）：
* `relation_type` (`choice`): `A_implies_B` | `B_implies_A` | `equivalent` | `mutually_exclusive` | `none`
* `identical_oracle_source` (`noul`): 兩者指定嘅數據源／裁判機構是否完全一致？
* `compatible_time_window` (`noul`): 若 `A ⇒ B`，A 嘅有效時間窗是否嚴格屬於 B 嘅子集（含時區轉換）？
* `identical_edge_case_rules` (`noul`): 對「取消、延期、平局、插針 vs 收盤、50-50 無效結算」嘅處理是否不會產生 `A=1, B=0`？
* `subjective_wording_risk` (`score` 1–5): 條款是否含主觀詮釋空間？（`>1` 分不得入自動白名單）

### 3.3 第 2 閘：Hermes System 2「魔鬼代言人」反證測試
只對通過第 1 閘嘅候選對喚醒 Hermes `trader`：
1. 先呼叫 Hindsight `recall` 查詢同類市場歷史條款陷阱（例如某交易所數據源命名差異、體育加時賽算唔算在內）。
2. 執行固定反證 Prompt：*「請嘗試構造至少一個現實可行嘅極端情境（包括比賽腰斬、預言機延遲、時區邊界、定義修訂），令 `NO(A)` 與 `YES(B)` 同時結算為 `$0`。若能構造出任何合理反例，必須判為 `REJECT`。」*

### 3.4 分級准入與「動態條款變更熔斷」（極關鍵！）
* **`TIER_1_STRUCTURED`（全自動入庫）**：同系列官方模板市場（例如同源 BTC/ETH 價格階梯、同源宏觀指標階梯）且雙閘無反例 → 直接寫入 `trusted_pairs.json` 立即開始全自動監控落單。
* **`TIER_2_CROSS_EVENT`（一次性事前人工簽核）**：跨頁面文字描述唔同嘅市場 → 推播至 Telegram，人工事前確認一次 `/trust <pair_id>` 後入庫，**落單時依然 100% 全自動零延遲**。
* **5 分鐘規則 Hash 巡檢（防中途補丁陰招）**：
  * Polymarket 官方有時會喺市場運行期間喺 `description` 追加 `Additional context / Clarification`。
  * 獨立巡檢腳本每 5 分鐘計算已入庫市場嘅 `SHA256(question + description + resolutionSource + endDate)` 並檢查 UMA 有無 Dispute；**一旦 Hash 改變，毫秒級將該配對標記為 `QUARANTINED` 停止加倉並彈 Telegram 警報**。

### 📝 Audit Slot — Section 3
* **[Claude Audit]:** *(Pending review — evaluate rule-mismatch failure modes, LLM hallucination risk in TIER_1_STRUCTURED, mid-market clarification edge cases, etc.)*
* **[GPT Audit]:** *(Pending review — evaluate rule-mismatch failure modes, LLM hallucination risk in TIER_1_STRUCTURED, mid-market clarification edge cases, etc.)*
* **[Owner Resolution]:** *(Pending)*

---

## 4. Fast Plane 規格：全自動落單狀態機與防單邊裸奔

### 4.1 盤口深度與真實淨利計算（唔信 Top-of-Book 假價）
每次收到 CLOB WebSocket 訂單簿更新，Fast Plane 對目標股數 $Q$（例如對應 `$20` 預算）穿透計算訂單簿深度：
1. 檢查兩條腿各自滿足市場最小下單量（例如 `min_order_size >= 5 shares` 且金額 `>= $1`）及對應 `tick_size`。
2. 計算穿透深度後嘅最差成交限價 `LimitPrice_1`、`LimitPrice_2` 與平均成本 `VWAP_1`、`VWAP_2`。
3. 讀取兩邊市場實時 `feeRateBps`（兼容免手續費市場與動態收費市場）。
4. **觸發公式**：
   $$\text{VWAP}_1 + \text{VWAP}_2 + \text{Fee}_1 + \text{Fee}_2 + \text{UnwindRiskBuffer} \le \$1.00 - \text{MinNetEdge}$$
   *(預設初期參數：`MinNetEdge = $0.025`，`UnwindRiskBuffer = $0.005`，即雙邊含費總成本必須 `<= $0.970` 先出手。)*

### 4.2 雙腿原子化近似執行（Thin-Leg-First State Machine）
由於 Polymarket 跨市場無原生鏈上雙市場原子跨單撮合，必須用狀態機壓縮 Legging Risk：

```text
[IDLE]
  │ Signal valid & Pair/Global Mutex acquired
  ▼
[LEG1_FOK_SENDING]  --> 選擇「可用深度較薄 / 點差較闊」嗰條腿作為 Leg 1
  │                     以 LimitPrice_1 送出 OrderType.FOK（全成或即撤）
  ├──► (FOK Killed / Rejected / Timeout)
  │        └──► Release Mutex -> [IDLE] (0 持倉、0 損失)
  │
  └──► (Leg 1 100% FILLED at ActualCost_1)
           ▼
      [LEG2_FAK_SENDING] --> 立即（預先構建好簽名結構）對較厚嘅 Leg 2 送出 OrderType.FAK / FOK
           │                 最高可接受限價放寬至保底不虧線：
           │                 MaxPrice_2 = $1.00 - ActualCost_1 - Fees - $0.005
           ├──► (100% FILLED)
           │        └──► [HEDGED_OPEN] -> 寫入 SQLite + 發送 Telegram 成交戰報
           │
           └──► (Unfilled or Partial Fill -> 剩餘 ΔQ 未配對股數)
                    ▼
               [EMERGENCY_UNWIND]
                    ├── 1. 若 ΔQ 在 1.5 秒內仍無法以保本線補齊 Leg 2：
                    │      立即對 Leg 1 未配對之 ΔQ 股數送出 FAK 賣單平倉止血
                    ├── 2. 該配對進入 6 小時 `COOLDOWN`，累加 `daily_legging_misses += 1`
                    └── 3. 即時發送 `[CRITICAL] LEGGING_UNWIND` 到 Telegram
```

### 4.3 預簽名與 Polymarket API 工程細節
* 使用 `py-clob-client-v2`，啟動時預先緩存每個白名單 `token_id` 嘅 `tick_size`、`neg_risk` 及市場版本（處理 V3 `POLY_1271` 簽名兼容），避免落單熱路徑上多一次 HTTP `/book` 查詢。
* WebSocket 單連線嚴控 `<= 25` 個市場訂閱；過期／已結算市場自動 `unsubscribe`；遇 `4008 rate_limited` 指數退避重連。
* **資金周轉優化（Early-Exit Recycler）**：當已持倉配對嘅雙邊買一價滿足 `VWAP_Bid(Leg1) + VWAP_Bid(Leg2) - ExitFees >= $0.997`（或已提前反映套利收斂並達到目標年化周轉率），自動執行反向雙腿平倉，提早釋放 USDC 本金唔使乾等月底結算。

### 📝 Audit Slot — Section 4
* **[Claude Audit]:** *(Pending review — critique Thin-Leg-First vs Fast-Moving-Leg-First ordering, FOK/FAK behavior on Polymarket CLOB, nonce/signing concurrency, unwind slippage bounds, etc.)*
* **[GPT Audit]:** *(Pending review — critique Thin-Leg-First vs Fast-Moving-Leg-First ordering, FOK/FAK behavior on Polymarket CLOB, nonce/signing concurrency, unwind slippage bounds, etc.)*
* **[Owner Resolution]:** *(Pending)*

---

## 5. 硬風控與獨立看門狗（Deterministic Risk Engine & Watchdog）

所有風控參數寫死於唯讀 `risk_limits.yaml`，Hermes Agent 絕無修改權限：

| 風控維度 | 初期預設值（Micro-Live） | 實作機制 |
| :--- | :--- | :--- |
| **運行模式 (`EXEC_MODE`)** | `READONLY_SCAN` / `PAPER_SHADOW` / `LIVE` | 由 `.env` 鎖定；無顯式 `LIVE` 絕不簽發真實訂單 |
| **單次套利最大下單額** | `$20 USDC` | 限制單次滑點與 Unwind 最大損失敞口 |
| **單一配對累計持倉上限** | `<= 12%` 總資金（或 `$50`） | 防止單一市場條款黑天鵝重創帳戶 |
| **同一主題／事件簇敞口上限** | `<= 25%` 總資金 | 防止同一數據源（例如某場選舉或某日 BTC 預言機異常）連環中伏 |
| **最低扣費後淨利潤率** | `>= 2.5%`（即雙邊總成本 `<= $0.975`） | 過薄利潤唔夠覆蓋極端 Unwind 摩擦 |
| **最長距離結算天數** | `<= 45 日`（可按年化收益率動態調整） | 防止資金被鎖死半年只賺 3%（隱含年化過低） |
| **24h Legging Miss 熔斷** | `>= 2 次` 或 Unwind 累計淨虧損 `>= $10` | 自動切換全局 `PAUSED`，必須人工查明延遲原因後 `/resume` |
| **錢包隔離** | 獨立 Polygon 交易熱錢包 | 只存放策略運行本金，與個人主錢包物理隔離 |

### 5.1 獨立進程看門狗（`watchdog.py`，每 30 秒輪詢）
完全獨立於 Fast Plane 與 Hermes，直接查 Polygon RPC（ERC-1155 CTF 餘額）＋ CLOB Open Orders：
1. **核心不變量檢查（`Unhedged Inventory == 0`）**：核對每個已開倉配對兩邊持有嘅真實鏈上 Share 數量是否嚴格相等；若發現單邊孤兒倉位持續超過 30 秒（例如主進程當機卡喺 Leg 1 同 Leg 2 中間）→ Watchdog 直接接管執行市價／FAK 平倉並鎖死全局開關！
2. **自動結算贖回（Auto-Redeem）**：檢測已官方結算嘅市場，自動觸發 CTF `redeemPositions` 換回 USDC 並寫入審計帳本。
3. **心跳與網絡監控**：若 Fast Plane WebSocket 超過 60 秒無心跳或 Polygon RPC 延遲飆升 → 自動暫停落單＋發 Telegram 警告。

### 📝 Audit Slot — Section 5
* **[Claude Audit]:** *(Pending review — evaluate ERC-1155 settlement lag on Polygon vs CLOB off-chain match state, watchdog race with active Leg 2 fill, concentration caps, etc.)*
* **[GPT Audit]:** *(Pending review — evaluate ERC-1155 settlement lag on Polygon vs CLOB off-chain match state, watchdog race with active Leg 2 fill, concentration caps, etc.)*
* **[Owner Resolution]:** *(Pending)*

---

## 6. Hermes `trader` Profile、Hindsight Cloud 與 Telegram 控制面

### 6.1 Hermes Profile 權限邊界
* 獨立建立 `~/.hermes/profiles/trader/`（禁止與個人日常 profile 共用 `.env` 或記憶）。
* **生產環境禁用危險工具**：關閉任意 `bash` / 代碼改寫工具，只掛載受控 MCP / CLI 查詢接口（查持倉、查候選對、寫審核結論、發 Telegram 報數），杜絕外部市場描述文字夾帶 Prompt Injection。

### 6.2 Hindsight Cloud 隔離與「零噪音」記憶策略
* 綁定獨立 `bank_id: poly-logical-arb`。
* **關閉每輪自動 `auto_retain`**，只顯式 `retain` 5 類高價值結構化知識：
  1. `TRAP_PATTERN`：被識破嘅「假邏輯配對」及其條款陷阱細節（永久作為日後反證參考）。
  2. `ARB_FILLED`：每次成交嘅雙邊滑點、時間窗持續秒數、當時盤口深度。
  3. `LEGGING_EVENT`：任何單邊漏單嘅時間、市場類別、波動背景。
  4. `SETTLEMENT_OUTCOME`：最終保底 `$1` 定命中 `$2` Jackpot、實際資金佔用天數與實現年化（IRR）。
  5. `WEEKLY_REFLECT`：每週一次由 Hindsight `reflect` 歸納邊類市場錯價最頻密、邊個時段深度最好，輸出參數微調建議（需人工確認先更新 `SKILL.md` / 配置）。

### 6.3 Telegram 主動報數與直通指令（Muse-style UX）
* **主動推播**：
  * 成交通知（雙邊入場價、總成本、鎖定保底利潤、Jackpot 觸發區間、預計結算日）。
  * `TIER_2` 新配對白名單審批卡（附雙方條款摘要＋反證結果，一鍵 `/trust <id>` 或 `/ban <id>`）。
  * 每日 23:00 HKT 埋數簡報（今日掃描次數、捕捉窗口數、鎖定待結算利潤、可用 USDC、已實現 IRR）。
* **零 LLM 直通控制指令**（由輕量 Router 直接改寫狀態檔／調用 Broker，秒級生效唔經 LLM）：
  * `/kill`（停機＋撤單）、`/pause`、`/resume`、`/status`、`/pairs`、`/trust <id>`、`/ban <id>`。

### 📝 Audit Slot — Section 6
* **[Claude Audit]:** *(Pending review — evaluate Hermes Gateway command routing security, prompt injection via Polymarket market descriptions, Hindsight schema design, etc.)*
* **[GPT Audit]:** *(Pending review — evaluate Hermes Gateway command routing security, prompt injection via Polymarket market descriptions, Hindsight schema design, etc.)*
* **[Owner Resolution]:** *(Pending)*

---

## 7. 目錄結構、部署拓撲、成本與上線路線圖

### 7.1 Backup Repo 結構（`~/Documents/LLM/hermes-trading-agent/`）
```text
~/Documents/LLM/hermes-trading-agent/
├── BLUEPRINT.md                  # 本審計藍圖（含 Claude + GPT Audit Slots）
├── README.md
├── .gitignore
├── .env.example
├── config/
│   ├── risk_limits.yaml          # 唯讀硬風控參數
│   └── hermes_trader.template.yaml
├── hermes/
│   ├── SOUL.md                   # 審計官＋報數管家職責定義
│   └── skills/
│       └── rule-auditor/
│           └── SKILL.md          # Polymarket 條款反證與陷阱清單 SOP
├── slow_plane/
│   ├── gamma_crawler.py          # 拉取活躍市場與元數據
│   ├── pair_candidates.py        # 主題聚類與候選配對生成
│   ├── jev_gate.py               # System 1 (`jev` / `gemini-decision-1`) 審查
│   └── rule_hash_watcher.py      # 5 分鐘規則變更與 UMA Dispute 巡檢
├── fast_plane/
│   ├── ws_orderbook.py           # 分片 CLOB WebSocket 實時深度維護
│   ├── edge_calculator.py        # 穿透深度 VWAP + 動態手續費計算
│   ├── executor.py               # Thin-Leg-First FOK/FAK + Auto-Unwind 狀態機
│   ├── recycler.py               # 提早雙邊止盈回收資金
│   └── risk_engine.py            # 硬風控攔截器
├── watchdog/
│   └── watchdog.py               # 30s 鏈上對帳、孤兒單清理、自動 Redeem
├── storage/
│   └── ledger.py                 # SQLite 帳本 + `trusted_pairs.json` 原子讀寫
├── ops/
│   ├── systemd/
│   └── backup_sync.sh            # 去敏同步並備份至 GitHub Private Repo
└── tests/
    ├── test_payoff_math.py
    ├── test_executor_state_machine.py
    └── test_rule_hash_quarantine.py
```

### 7.2 機房選址與月度成本預算
* **VPS 機房**：優先選擇接近 Polymarket CLOB 撮合伺服器嘅合規低延遲機房（例如 **AWS `eu-west-2` 倫敦** 或鄰近歐洲節點；部署前實測 `/time` RTT 延遲），配專用低延遲 Polygon RPC（Alchemy / QuickNode / Dwellir 免費或入門層）。
* **預估月度總成本**：
  * VPS (`2 vCPU / 4 GB RAM`)：`~$6 – $12 / 月`
  * `jev` / `gemini-decision-1`（每日掃描新市場候選對）：`< $0.50 / 月`
  * Hermes System 2（只審核通過第 1 閘嘅少量新配對＋每週復盤）：`~$2 – $8 / 月`
  * Fast Plane 24/7 落單與監控：**`$0 Token`**
  * **總計：`~$9 – $21 USD / 月`**

### 7.3 四階段嚴格驗收路線（先證偽、後落錢！）
* **Phase 0 — 只讀驗貨期（Day 1–5，必做 Gate！）**：
  * **唔寫落單代碼住！** 先跑通 `slow_plane` + 只讀 `ws_orderbook.py`，連續記錄 5 日真實盤口：統計每日實際出現幾多次 `VWAP 總成本 <= $0.975`、每次持續幾多毫秒／秒、可用深度有幾多美金。**如果真實市場機會極少或持續時間 `< 100ms`，即刻調整方向，避免盲目投入工程時間。**
* **Phase 1 — Paper Shadow 模擬撮合（Day 6–12）**：
  * 接入真實實時訂單簿，模擬加上 `250ms` 網絡延遲後嘅真實成交率與模擬 Legging Miss 比例。
* **Phase 2 — Micro-Live 全自動實盤（Week 3–4）**：
  * 注入 `$150 – $300 USDC` 獨立熱錢包，單筆上限 `$15 – $20`，驗證真實 FOK/FAK 成交、Auto-Unwind 與鏈上 Redeem 全流程。
* **Phase 3 — 擴容與周轉優化（Month 2+）**：
  * 開啟 Early-Exit 提早平倉回收本金，逐步擴充跨類別市場覆蓋面。

### 📝 Audit Slot — Section 7
* **[Claude Audit]:** *(Pending review — evaluate VPS region / Polymarket geoblocking compliance, Phase 0 acceptance metrics, SQLite + JSON concurrency, etc.)*
* **[GPT Audit]:** *(Pending review — evaluate VPS region / Polymarket geoblocking compliance, Phase 0 acceptance metrics, SQLite + JSON concurrency, etc.)*
* **[Owner Resolution]:** *(Pending)*

---

## 8. 重點壓力測試問題（請 Claude 與 GPT 逐題作答）

請兩位審計員針對以下 **6 個最關鍵嘅工程與量化陷阱** 給出明確判斷：

1. **Leg Ordering 抉擇（Thin-Leg-First vs Fast-Moving-Leg-First）**：
   * 當突發新聞出現導致一邊盤口劇烈跳動而另一邊滯後時，先打「較薄嗰邊」定先打「未反應過來（滯後錯價）嗰邊」更優？點樣動態決定 Leg 1 vs Leg 2？
2. **Polymarket 鏈下撮合 vs 鏈上結算延遲對 Watchdog 嘅假警報**：
   * Polymarket CLOB API 回傳 `MATCHED` 後，鏈上 Polygon ERC-1155 交收可能有數秒至數十秒延遲（Operator batch settlement）。Watchdog 如果直接讀鏈上 ERC-1155 餘額，會唔會誤判為單邊孤兒倉而錯誤觸發二次 Unwind？應該以邊個數據源對帳？
3. **`NegRisk` 多結果市場與普通 Binary 市場混搭風險**：
   * 當配對其中一邊係 `neg_risk = true`（支援 `convertPositions` 嘅多選市場），另一邊係普通獨立二元市場時，喺結算規則（例如出現「Other / 未列出選項」勝出）上有咩致命暗雷？
4. **FOK 精度與最小訂單額限制**：
   * `py-clob-client` 喺提交 `BUY FOK` 時，金額精度（`price * size` 小數位限制）、部分價格檔位吃單同 `tick_size`（`0.01` vs `0.001`）有咩常見拒單（Order Rejected）坑位會導致 Leg 2 失敗？
5. **`TIER_1_STRUCTURED` 全自動免人工簽核嘅安全性**：
   * 應唔應該喺初期（Phase 2）連 `TIER_1` 都強制要求人工一次性 `/trust <pair_id>`，完全禁止 AI 自行將配對寫入 `trusted_pairs.json`？
6. **資金鎖定期與年化效率（IRR Trap）**：
   * 若買入 `$0.96` 鎖定 `+$0.04`（+4.17%），但距離結算仲有 60 日且中途點差太闊無法提早平倉，年化約 ~25%，但失去其他機會成本。應如何將「最低要求 Edge」寫成「剩餘結算天數 $T$」嘅動態函數 $\text{MinEdge}(T)$？

### 📝 Audit Answers — Section 8
* **[Claude Answers (Q1–Q6)]:**
  * Q1: *(Pending)*
  * Q2: *(Pending)*
  * Q3: *(Pending)*
  * Q4: *(Pending)*
  * Q5: *(Pending)*
  * Q6: *(Pending)*
* **[GPT Answers (Q1–Q6)]:**
  * Q1: *(Pending)*
  * Q2: *(Pending)*
  * Q3: *(Pending)*
  * Q4: *(Pending)*
  * Q5: *(Pending)*
  * Q6: *(Pending)*

---

## 9. 總體審計結論與簽核表（Final Audit Sign-Off）

### 9.1 雙模型審計總覽對照表
| 評估維度 | Claude 評級 (`PASS / WARN / FAIL`) | GPT 評級 (`PASS / WARN / FAIL`) | 最終採納方案 (Owner) |
| :--- | :---: | :---: | :--- |
| 1. 數學與條款防雷完整性 | *(Pending)* | *(Pending)* | |
| 2. 快慢路徑解耦架構 | *(Pending)* | *(Pending)* | |
| 3. 雙腿執行與防裸奔狀態機 | *(Pending)* | *(Pending)* | |
| 4. 硬風控與 Watchdog 對帳 | *(Pending)* | *(Pending)* | |
| 5. 安全隔離與防注入設計 | *(Pending)* | *(Pending)* | |
| 6. 成本與 Phase 0 證偽設計 | *(Pending)* | *(Pending)* | |

---

### 9.2 `[Claude Final Verdict]`
* **Overall Recommendation:** *(GO / CONDITIONAL GO / NO-GO)*
* **Top 3 Blockers Must Fix Before Phase 1/2:**
  1. *(Pending)*
  2. *(Pending)*
  3. *(Pending)*
* **What to Cut / Simplify for v1 MVP:**
  * *(Pending)*
* **Additional Blind Spots Not Covered in Blueprint:**
  * *(Pending)*

---

### 9.3 `[GPT Final Verdict]`
* **Overall Recommendation:** *(GO / CONDITIONAL GO / NO-GO)*
* **Top 3 Blockers Must Fix Before Phase 1/2:**
  1. *(Pending)*
  2. *(Pending)*
  3. *(Pending)*
* **What to Cut / Simplify for v1 MVP:**
  * *(Pending)*
* **Additional Blind Spots Not Covered in Blueprint:**
  * *(Pending)*

---

### 9.4 `[Owner Consensus & v0.3 Action Plan]`
* *(待 Claude 與 GPT 完成審計後，匯總分歧點並定稿 v0.3 進入 Phase 0 實作)*
