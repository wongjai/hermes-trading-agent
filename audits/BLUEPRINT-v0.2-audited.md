# Blueprint v0.2 — Polymarket Cross-Market Logical Arbitrage System (Full-Auto)

> **Document Status:** `v0.2 — Dual Audit Completed (claude-fable-5-2 @ xhigh + gpt-6.2-astra @ max)`  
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

#### `[Claude Audit]` (`claude-fable-5-2`, `xhigh`)
- `[BLOCKER]` **Payoff 表將唯一輸錢狀態當「邏輯上不可能」，觸發公式完全冇為佢定價**
  - 根因：未計 Jackpot 時 `EV = (1−C) − p_mismatch`，即 `C=$0.975` 下 mismatch 機率 ≥2.5% 已經係負期望。單配對 12% 上限下，一次 mismatch = −12% 本金，要約 39 次滿倉成功先追得返。
  - 修正：`(A=1,B=0)` 行改為「−100%，機率 `p_m`」。觸發公式加 `p_m × LGD` 項（見 Q6）。`p_m` 用 Phase 0 歷史回放實測，未有數據前 TIER_1 用 0.5%、TIER_2 用 2%（我嘅保守假設，唔係實測值）。Phase 2 單配對上限收到 ≤5% 本金。
- `[HIGH]` **觸發條件本質係「階梯倒掛」，持續存在嘅 edge 有逆向選擇**
  - 根因：`Ask(NO_A) ≈ 1 − Bid(YES_A)`，所以觸發條件等價於 `Ask(YES_B) < Bid(YES_A)`。組合公允值係 `1 + P(B∧¬A) − P(A∧¬B)`；市場長時間以 <$1 賣畀你，要麼係毫秒級錯價（同 co-located bot 鬥快），要麼係市場已經為條款唔一致定價。
  - 修正：edge 持續 >N 秒兼深度充足嘅配對自動降級 `SUSPECT`，觸發重新條款審計，唔准加倉。
- `[HIGH]` **冇列 50-50 結算狀態**
  - 根因：`A=1` 而 B 判 50-50，或者 A 判 50-50 而 `B=0`，派彩都係 `$0.5`（約 −48%）。
  - 修正：payoff 表擴成 `{0, 0.5, 1}²` 九格，`test_payoff_math.py` 逐格 assert。條款審查逐個市場列出 50-50 觸發條件，兩邊唔同步即 `REJECT`。
- `[HIGH]` **Fee 模型未驗證 BUY 手續費係咪以 share 扣**
  - 根因（待核實）：我記憶中收費市場 BUY 扣 share、SELL 扣 USDC，費率隨價格變。若屬實，兩腿買同一 `Q` 會收到唔等量 net shares，保底派彩係 `min(net_1, net_2)`。
  - 修正：對沖單位同 edge 一律用 net shares 計。Phase 2 第一單以最小額實測兩腿 `size_matched` 對鏈上到帳。
- `[HIGH]` **鎖定期用 `endDate` 計係錯**
  - 根因：實際回本時間係 `max(A 結算, B 結算)` 加 UMA liveness、爭議期同 redeem，兩腿結算時間可以相差好遠。
  - 修正：IRR 一律用 `T_eff`（見 Q6），並記錄每個模板「`endDate` → 可 redeem」嘅歷史日數。
- `[HIGH]` **類型 C「必居其一」唔成立，N 腿執行亦未設計**
  - 根因：未列出選項／`Other`／augmented negRisk placeholder 勝出時全籃子歸零；§4 狀態機只處理 2 腿。
  - 修正：v1 砍走類型 C。
- `[MEDIUM]` **類型 B 風險係雙向，但共用同一個 MinEdge**
  - 根因：等價要求 `A⇒B` 兼 `B⇒A`，任何一邊偏差都輸，而且冇 Jackpot。
  - 修正：類型 B 嘅 `p_m` 至少 ×2，v1 一律人工簽核。
- `[MEDIUM]` **藍圖三個例子有兩個係典型陷阱**
  - 根因：「奪冠 ⇒ 四強」係跨 event，賽制、取消資格條款各自寫。「減息 ≥3 ⇒ ≥2」實盤多數係 `exactly N` 互斥桶，仲有緊急減息、50bp 計幾次嘅歧義。
  - 修正：例子改用同模板同數據源階梯，其餘標明屬 TIER_2。

#### `[GPT Audit]` (`gpt-6.2-astra`, `max`)
- [BLOCKER] 藍圖用事件真值證明保底，但錢包收到嘅係各 `conditionId` 嘅實際派彩。設 $a_s,b_s$ 為狀態 $s$ 下每股 YES 嘅派彩，類型 A 每組實收 $1-a_s+b_s$。若 A 派 `$1`、B 按取消條款派 `$0.50`，`NO(A)+YES(B)` 只收 `$0.50`，以 `$0.95` 入場會蝕 `$0.45`，現有反證 Prompt 卻會放行。准入條件應改為逐個允許結算狀態驗證：A 要求 $a_s\le b_s$，雙向等價 B 要求 $a_s=b_s$，C 聲稱恰收 `$1` 就要求 $\sum_i a_{i,s}=1$。取消、延期、平局及分數派彩均須入表。
- [BLOCKER] 即使條款推導完全正確，兩個獨立 UMA request 仍可分別被提議、挑戰及定案。一邊錯誤提議無人及時挑戰，足以令 `$0` 組合派彩成真。每對須記錄實際 oracle、adapter、request 身分，以及邊一層強制執行派彩關係。只有合約可強制嘅下界先可列作「鎖定利潤」。依賴兩次獨立裁決一致嘅配對應留喺 `PAPER_SHADOW`，直至另訂結算分歧損失預算。
- [HIGH] Event 頁面、slug 同市場標題都無法識別一份獨立持倉。兩頁可能指向同一訂單簿，同一標題亦可能指向不同抵押品或 outcome。以 `(chainId, collateral, CTF, conditionId, outcome token_id)` 去重及核實 YES／NO 方向。屬同一 condition 嘅完整 YES＋NO 可按部署測試 `mergePositions` 提早回收抵押品。跨 condition 持倉則須按各自實際可贖回時間計資金佔用。

#### `[Owner Resolution]`
* *(See Section 9.4 Consolidated v0.3 Action Plan)*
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

#### `[Claude Audit]` (`claude-fable-5-2`, `xhigh`)
- `[HIGH]` **Fast Plane 對白名單冇 freshness lease**
  - 根因：`rule_hash_watcher` 或 Slow Plane 死咗、Gamma 被限流時，Fast Plane 照用舊 `trusted_pairs.json` 落單，fail-open。
  - 修正：每個配對帶 `rules_verified_at` 同 `lease_until`（例如 10 分鐘）。Fast Plane 落單前檢查，過期即拒單。watcher 心跳納入 Watchdog。
- `[HIGH]` **架構圖完全冇 User Channel**
  - 根因：訂單同成交狀態只靠 POST response，冇獨立通道確認 fill 或 trade status 轉變。
  - 修正：加 `fast_plane/user_ws.py` 訂閱 user channel，以 REST 查單做 fallback，狀態機轉移以呢兩個來源驅動。
- `[HIGH]` **本地 orderbook 可信度冇定義**
  - 根因：WS 漏包或重連後本地簿有幻影深度，Edge Engine 會對唔存在嘅流動性開火，直接製造 Leg 2 miss。
  - 修正：每本簿記錄 `last_update_ts`，兩腿任何一邊 age 超過閾值即唔觸發。重連後必須用 REST snapshot 重建先恢復。
- `[MEDIUM]` **一個 token 可以屬於多個配對，Pair Mutex 唔夠**
  - 根因：階梯相鄰配對共用同一市場，兩個訊號會搶同一深度同同一筆 USDC，第二個嘅 Leg 2 因餘額不足被拒。
  - 修正：加 per-token lock，Leg 1 發出前喺帳本預留兩腿所需 USDC。v1 最簡做法係全局同時只准一個 in-flight 套利。
- `[MEDIUM]` **延遲瓶頸判斷錯位**
  - 根因：「<100ms 本地決策」唔係瓶頸；真正決定 legging 嘅係簽名、HTTP RTT、撮合排隊同限流。
  - 修正：熱路徑預熱 keep-alive 連線。Slow Plane 同執行路徑分開 process，各自 token-bucket 限流，執行路徑保留配額。藍圖寫嘅 `25 markets/conn` 同 `4008` 需對現行 docs 核實。
- `[MEDIUM]` **QUARANTINE 靠 Fast Plane 重讀 JSON 先生效**
  - 根因：跨進程狀態傳遞冇定義延遲上限。
  - 修正：配對狀態只存 SQLite，Fast Plane 每次落單前讀 `status`。

#### `[GPT Audit]` (`gpt-6.2-astra`, `max`)
- [BLOCKER] 原子替換 `trusted_pairs.json` 仍容許 Fast Plane 用記憶體內嘅舊白名單送單。例如巡檢已隔離 A，排隊中嘅 A/B 訊號仍可經舊版簽單。以單一交易帳本發布不可變嘅配對版本，綁定 token、方向、規則 hash、風控版本、到期時間及 `trust_epoch`。唯一送單 broker 須在送出前重驗版本。撤銷一個市場須同步使所有相關配對失效，並追查已越過送單邊界嘅在途訂單。
- [HIGH] 兩條 WS 各自有心跳，仍可能用新聞前嘅 A ask 加新聞後嘅 B ask，製造從未同時存在嘅價差。每個 `asset_id` 應保留連線世代、完整 snapshot、交易所時間及本機 monotonic 接收時間。任一腿過期、雙腿時間差超限、增量失序或重連期間，整對停止開倉。協議無可驗證嘅連續序號時，重新取得完整簿再啟用，勿把舊增量套入新 snapshot。
- [HIGH] `25 markets/conn` 同 `4008` 只覆蓋部分限流情況。重連時補簿、查費率、查成交及撤單會一齊搶配額，排隊後送達嘅訂單亦可能已錯過價差。按實際 `asset_id`、endpoint 及共用出口設速率預算，為撤單同私有成交對帳預留容量。重連加 jitter，過期入場訊號直接丟棄。監控要量度由行情接收到兩腿各自確認嘅 p95／p99，單計本機 `<100ms` 無法設定成交期限。

#### `[Owner Resolution]`
* *(See Section 9.4 Consolidated v0.3 Action Plan)*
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

#### `[Claude Audit]` (`claude-fable-5-2`, `xhigh`)
- `[BLOCKER]` **`TIER_1_STRUCTURED` 由 LLM 分數 ≥0.99 直接寫白名單**
  - 根因：分數冇校準，「0.99」唔代表 1% 錯誤率；而策略嘅 break-even 錯誤率只得約 2.5%，一次幻覺就係 −100% 兼同模板階梯全簇連環中伏。
  - 修正：TIER_1 資格由確定性 parser 證明：同一 event／series、遮走 strike 數字後 `description` 逐字相同、同數據源字串、同 `endDate`、strike 單調。LLM 只有否決權。Phase 2 所有配對一律人工 `/trust`（見 Q5）。
- `[HIGH]` **規則 Hash 覆蓋欄位太少**
  - 根因：冇包 `negRisk`／augmented 旗標、`closed`／`active`／`acceptingOrders`、UMA 狀態、fee 參數、tick 同最小單量。Clarification 亦未必寫入 Gamma `description`。
  - 修正：擴大 hash 欄位並先做空白字符正規化，避免假警報。待核實：搵一個已知有 clarification 嘅歷史市場，對比 Gamma JSON、頁面同鏈上 adapter 事件，確定監控邊個來源。
- `[HIGH]` **「毫秒級 Quarantine」同 5 分鐘輪詢自相矛盾**
  - 根因：條款一改，價格即刻分叉，edge「出現」，Fast Plane 喺最多 5 分鐘盲區內全速加倉，正正係最危險嘅時刻。
  - 修正：以價格做最快訊號。配對 edge 突然擴大或倒掛幅度超過歷史分位，就先自動 `QUARANTINED` 再等 hash 巡檢確認。文件刪走「毫秒級」字眼。
- `[HIGH]` **Quarantine／Dispute 後已有持倉冇處置政策**
  - 根因：只寫「停止加倉」；手上對沖倉可能已變成條款錯配倉，冇決策樹。
  - 修正：定明三條路。雙邊 bid 總和 ≥ 成本減容許損失就自動平倉；否則持有並通知人工；嚴禁自動市價掟貨。
- `[HIGH]` **反證 Prompt 只覆蓋類型 A 單一方向**
  - 根因：類型 B 要雙向反證，類型 C 要證窮盡加互斥；現有 Prompt 亦冇要求列 50-50、觸及對收盤、交易所差異、時區截止。
  - 修正：按 `relation_type` 用唔同反證模板，加一份確定性 checklist 逐項輸出，缺任何一項即 `REJECT`。
- `[MEDIUM]` **`resolutionSource` 欄位唔可靠**
  - 根因：該欄位經常留空，真正數據源寫喺 `description` 自由文字，`identical_oracle_source` 會對住空字串判「一致」。
  - 修正：數據源由 `description` 抽取；抽唔到或者欄位空就永遠唔可以入 TIER_1。
- `[MEDIUM]` **LLM 判決冇版本同審計軌跡**
  - 根因：模型升級後舊判決失效都冇人知。
  - 修正：每次審查將 prompt、原文、回覆、模型版本寫入帳本並綁定 rules hash；模型版本變更時白名單全部重審。
- `[MEDIUM]` **§3.1 嘅 90 日同 §5 嘅 45 日互相矛盾**
  - 修正：兩個數字都刪，統一用 `MinEdge(T)`（Q6）。

#### `[GPT Audit]` (`gpt-6.2-astra`, `max`)
- [BLOCKER] `score >= 0.99` 同兩個模型都搵唔到反例，無法證明包含方向。現有 `relation_type` 甚至只有 `mutually_exclusive`，無欄位證明所有結果必居其一。自動候選須能解析成已審模板，明列報價來源及欄位、比較符、觀察區間開閉、時區、修訂值、取消規則及派彩向量，再由程式驗證指定方向。例如「最高成交價 ≥ 120,000」唔保證曾經**恰以** 110,000 成交，跳價已足以推翻包含關係。缺欄、歧義或未識別模板一律停喺候選狀態。
- [HIGH] `SHA256(question + description + resolutionSource + endDate)` 漏掉官方 clarification、oracle request、outcome 對應、NegRisk 成員及 adapter，無分隔拼接亦可能令不同欄位組合產生相同輸入。保存具欄名嘅 canonical serialization、原始文件、官方補充來源及抓取時間，按實際 adapter 對應 UMA 事件。`endDate`、最後觀察時間、可提出結算時間同可贖回時間要分欄。
- [HIGH] 五分鐘輪詢有至少一個輪詢間隔量級嘅盲窗，再加上游索引延遲或斷線，無法承諾「即時隔離」。為每個規則來源設定最大資料年齡，逾時停止新增敞口。發現變更後，撤銷舊授權、核對在途成交，對已有持倉用新條款重算最差派彩及可成交退出成本。單純將 pair 改成 `QUARANTINED` 會把原有風險留喺帳外。

#### `[Owner Resolution]`
* *(See Section 9.4 Consolidated v0.3 Action Plan)*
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

#### `[Claude Audit]` (`claude-fable-5-2`, `xhigh`)
- `[BLOCKER]` **`Timeout → Release Mutex → IDLE（0 持倉）`係錯**
  - 根因：HTTP timeout 係未知狀態，訂單可能已成交。放 mutex 返 `IDLE` 等於帶住一條未知嘅 Leg 1 繼續開新倉。
  - 修正：加 `LEG1_UNKNOWN` 狀態。發單前先將 intent 同本地計出嘅 order hash 落盤，timeout 後以 order hash 查單加 user channel 確認，未有終態唔准放 mutex。重啟時由 intent 記錄恢復。
- `[BLOCKER]` **`MATCHED` 唔係終態，1.5 秒 unwind 可能物理上做唔到**
  - 根因（待核實）：我記憶中 trade 生命週期係 `MATCHED → MINED → CONFIRMED`，另有 `RETRYING`／`FAILED` 分支。Leg 1 鏈上失敗而 Leg 2 成功，就變成反方向裸倉。另外 Leg 1 嘅 share 未上鏈前，SELL 好可能因餘額不足被拒。
  - 修正：`HEDGED_OPEN` 要等兩腿 `CONFIRMED`，中間加 `HEDGED_PENDING_SETTLE`，並定義 `FAILED` 處理路徑。Phase 2 首批微額單實測「BUY `MATCHED` 後幾耐先可以 SELL」，unwind 計時器由 Leg 1 可賣嗰刻起計。
- `[HIGH]` **Thin-Leg-First 令 Leg 1 成為最貴嘅 unwind 腿，$0.005 buffer 唔成比例**
  - 根因：Leg 2 miss 時要喺最薄、點差最闊嘅簿賣出，損失 `L` 約等於點差加滑點加出場費，隨時 4–10¢。Break-even miss 率 `p* = E/(E+L)`；`E=$0.025`、`L=$0.06` 時係 29%，未計 Leg 2 放寬到保本線後 edge 歸零嘅成交。
  - 修正：觸發前穿透 Leg 1 嘅 bid 簿計 `UnwindCost(Q)`，用 `p_miss × UnwindCost` 取代固定 buffer。`p_miss` 由 Phase 1／2 實測。
- `[HIGH]` **`MaxPrice_2` 停喺保本線，之後反而食更大嘅 unwind 損失**
  - 根因：當 unwind 要蝕 6¢，用蝕 1¢ 嘅價補齊 Leg 2 明顯更優，但公式唔容許。
  - 修正：`MaxPrice_2 = 1 − Cost_1 − Fees + min(UnwindCost_est, MaxLockedLoss)`，兩者取損失較細嘅行動；`MaxLockedLoss` 寫入 `risk_limits.yaml`。
- `[HIGH]` **FAK partial 會留低低於最小單量嘅殘股**
  - 根因：`ΔQ` 小於 `min_order_size` 或最低名義金額時，補唔齊亦賣唔出，Watchdog 嘅 `==` 不變量永久破壞。
  - 修正：Leg 2 改用 FOK，miss 就以放寬價再 FOK 一次。帳本加 `DUST_UNHEDGED` 狀態同容差。
- `[HIGH]` **`tick_size` 啟動時緩存，便宜腿最低名義金額冇檢查**
  - 根因（待核實）：tick 會喺價格近兩端時由 `0.01` 轉 `0.001`，正正係 `NO(A)`／`YES(B)` 深度價內外腿嘅區間。另外 `$0.03 × 20 shares = $0.60`，可能低過吃單最低 $1。
  - 修正：訂閱 tick 變更事件即時更新。`Q ≥ max(min_size, ceil($1 / price))` 對兩腿同 unwind 方向都要檢查。
- `[HIGH]` **Early-Exit Recycler 閾值自相矛盾，仲白送 Jackpot**
  - 根因：圖寫 `≥ Cost + TargetProfit`，文字寫 `≥ $0.997`。類型 A 公允值 >$1，喺 0.997 平倉等於將 `P(B∧¬A)` 免費送人；反向雙腿平倉本身又係一次 legging。
  - 修正：統一成「平倉 IRR 高過持有 IRR 加 Jackpot 估值」。B 提早結算為 YES 後即 redeem，剩低嘅 `NO(A)` 當獨立彩票管理。
- `[MEDIUM]` **Leg 2 冇得真正預簽**
  - 根因：Leg 2 嘅價同量取決於 `ActualCost_1`。另外 negRisk 市場用唔同合約，allowance 同簽名域各自獨立，缺一個 Leg 2 就被拒。
  - 修正：Leg 1 發出同時以計劃價預簽 Leg 2，放寬先重簽。啟動時逐個相關合約檢查 allowance，缺就拒絕進入 `LIVE`。
- `[MEDIUM]` **熔斷參數未校準**
  - 根因：若實測 `p_miss` 有 10–30%，「24h miss ≥2 次就 `PAUSED`」令系統大部分時間停機；6 小時 cooldown 亦係拍腦袋。
  - 修正：改用美元損失預算（日／週），次數只做告警。
- `[MEDIUM]` **有撮合延遲嘅市場令 FOK 結果唔即時**
  - 根因（待核實）：部分體育市場對吃單有秒級延遲，1.5 秒計時器失效。
  - 修正：v1 白名單排除呢類市場，並處理 `delayed` 回應狀態。

#### `[GPT Audit]` (`gpt-6.2-astra`, `max`)
- [BLOCKER] `LEG1_FOK_SENDING → Timeout → IDLE` 可以直接造成雙倍首腿。撮合器可能已全數成交，只係回覆遺失，重啟後用新 salt 再送就會再買一次。POST 前先持久化 `intent_id`、已簽 `order_hash`、數量及資金預留。逾時轉 `SUBMIT_UNKNOWN`，按原 hash 用私有 user WS、REST 訂單及 trades 還原累計成交。一次 `404` 或空 `openOrders` 都不足以解鎖。以 `(trade_id, order_hash)` 去重，同一成交由 `MATCHED` 更新到確認時只更新狀態。
- [BLOCKER] 入場用 VWAP，簽單卻容許成交至最差限價。兩腿 VWAP 為 `$0.46 + $0.50` 時會觸發，但若簽入 `$0.49 + $0.54`，原限價可花 `$1.03`。其後收窄 Leg 2 限價又會留下已成交嘅 Leg 1。送首腿前，須用**兩腿完成時嘅最壞簽單成本**驗證 $\min_s\sum_i q_i^{net}r_i(s)-C_{\max}-K\ge Qe_{\min}$。其中 $q_i^{net}$ 係實收 shares，$C_{\max}$ 包含現金費，$K$ 只計尚未扣除嘅成本。Leg 1 成交後，用實付總額及實際淨缺口逐 tick 重算 Leg 2 上限，避免將整單美元 `ActualCost_1` 直接從每股 `$1` 扣除。
- [BLOCKER] `1.5 秒後 FAK 賣出` 無法保證止蝕，固定保本線亦可能選中損失更大嘅動作。假設首腿付 `$0.60`、即時可賣 `$0.30`，第二腿可買 `$0.43`。在 `$1` 派彩下，未計費補腿只鎖定 `$0.03` 損失，斬首腿會蝕 `$0.30`。每次救倉應按**已核實淨缺口**，比較補腿與賣出可成交深度、費用及最壞損失，只容許一張修正單在途。無 bid、份額未可賣或餘額低於最小單量時，持續列作 `UNHEDGED`、停止加倉並告警。首腿規模要容許整筆首腿本金受損。
- [HIGH] 啟動時快取 `tick_size`、費率及 `neg_risk`，無法涵蓋交易中途改 tick、部署遷移或錢包簽名模式不符。`POLY_1271` 係簽名模式，單靠此值無法選定 exchange domain。釘選 SDK 版本、chain、verifying contract、signer、funder 及市場費率規格，用已知訂單向量驗證。收到市場參數變更即廢棄相關預簽單。鏈上交易 nonce 由單一管理器分配，CLOB 訂單另按簽名 hash 對帳。
- [HIGH] Recycler 嘅 `$0.997` 同時忽略實際成本基礎、可賣數量及第二次 legging。第一條腿賣出後，另一腿跌停、停盤或只成交部分，原來嘅派彩下界即時消失。退出應按整個數量嘅可成交 bid、費後到手金額及提早釋放資金嘅價值判斷，沿用持久化雙腿狀態機並加入 `EXIT_PARTIAL`。MVP 先關閉 Recycler。

#### `[Owner Resolution]`
* *(See Section 9.4 Consolidated v0.3 Action Plan)*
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

#### `[Claude Audit]` (`claude-fable-5-2`, `xhigh`)
- `[BLOCKER]` **Executor 同 Watchdog 都可以落單，冇 fencing**
  - 根因：兩個進程各自判斷、各自簽單。Leg 1 已上鏈而 Leg 2 仲喺 `MATCHED`／`RETRYING` 時，Watchdog 30 秒後見到「孤兒」就賣 Leg 1，Leg 2 隨後到帳，變成反向裸倉，仲要鎖死全局。
  - 修正：v1 嘅 Watchdog 只做 halt-only，即設 kill flag、撤單、告警，唔持有私鑰。日後要自動 unwind，必須同時滿足四個條件：executor lease 過期、CLOB 同鏈上連續 K 次一致、該 token 冇非終態 trade、unwind intent 有冪等鍵。
- `[HIGH]` **「市價／FAK 平倉」冇價格下限**
  - 根因：薄簿市價賣可以成交喺 1¢，將 $20 嘅有界風險變成實現虧損。
  - 修正：unwind 一律限價，底線係成本減 `max_unwind_loss`。成交唔到就持有加人工通知。
- `[HIGH]` **`Unhedged == 0` 嚴格相等，而且以配對為單位**
  - 根因：share 扣費、小數捨入、殘股都會令 `==` 永久失敗。token 屬於多個配對時「配對兩邊相等」根本冇定義。
  - 修正：改為 token 級對帳，`chain_balance(token) == Σ ledger_expected(token) ± dust_tol`，偏差分級處理。
- `[HIGH]` **風控表數字互相矛盾**
  - 根因：`$150–300` 本金嘅 12% 係 `$18–36`，同「或 `$50`」同 `$20` 單筆衝突，「或」係取大定取細冇講。淨利門檻有 `0.970`、`0.975` 兩個版本。簇上限 25% 即係一次條款事故最多蝕四分一本金。
  - 修正：全部寫成 `min()`，由 `risk_limits.yaml` 單一來源生成文件。Phase 2 簇上限 ≤10%。
- `[MEDIUM]` **缺全局損失限額同資金保留**
  - 修正：加日虧損上限、由高位回撤上限、最大已部署比例；保留現金畀 Leg 2 放寬價同手續費。
- `[MEDIUM]` **「唯讀」同「獨立」都只係聲稱**
  - 根因：同一 OS user 之下 `risk_limits.yaml` 可以被任何進程改寫。Watchdog 同 executor 同機，主機死就一齊死。
  - 修正：分 OS user 或 container。executor 啟動時核對 risk 檔 SHA256。Watchdog 至少加一個外部 dead-man ping，最好放喺第二部機。
- `[MEDIUM]` **Auto-Redeem 路徑未分類**
  - 根因（待核實）：negRisk 倉位嘅 redeem 路徑同標準 CTF 唔同，proxy／Safe 錢包要經代理執行，EOA 要有 gas。
  - 修正：v1 改為每日人工或批次 redeem，寫清楚每種錢包類型加市場類型嘅路徑。
- `[MEDIUM]` **60 秒 WS 心跳閾值太鬆**
  - 根因：冷門盤 60 秒冇更新好正常，真斷線等 60 秒又太耐。
  - 修正：用應用層 ping/pong 判斷連線，用 per-book age 判斷數據新鮮度。RPC 用兩個供應商對比區塊高度。

#### `[GPT Audit]` (`gpt-6.2-astra`, `max`)
- [BLOCKER] `ERC-1155 balanceOf` 只反映指定區塊下指定 funder 嘅持倉。兩對交易可以共用同一 token，一條腿亦可以早於另一條入鏈或贖回，逐對比較鏈上餘額會誤斬。帳本應分開記錄逐筆成交分配、待交收數量、已確認庫存及已贖回現金。私有成交用於判斷撮合敞口，鏈上 receipt、transfer log 及同一區塊高度嘅餘額用於確認交收。處理 `RETRYING`、`FAILED` 及 reorg 後，按 token 核對全帳戶總量，再按成交分配還原各對剩餘敞口。
- [BLOCKER] Executor、Watchdog、Recycler 同 `/kill` 可以同時處理同一殘倉。即使 SQLite 有 mutex，已失去租約嘅舊進程仍可能送出預簽單。所有改倉動作須經唯一持有送單權嘅 broker，由 broker 驗證遞增嘅 ownership epoch。接管時先封鎖舊世代、追查在途單，再授權一個修正動作。`/kill` 要持久化停止開倉並核實撤單結果，對帳繼續運作。單憑 30 秒差額不得觸發賣出。
- [HIGH] `$20`、`12% 或 $50` 同 24h 已實現虧損熔斷缺乏一致分母。以 `$150` 本金計，12% 只得 `$18`，第一單已可能超限。把 `$20` 定義為兩腿合計承擔，pair 上限取 `min($50, 12% × 壓力估值淨資產)`。送單前以同一 DB transaction 預留兩腿成本、費用及救倉額，連同在途單計入 token、事件簇及共用 oracle 上限。每日熔斷計入未平殘倉嘅可變現損失，rolling 24h 計數跨重啟保留。
- [HIGH] Gamma 顯示已完場，未必已有鏈上 payout。普通 CTF、NegRisk adapter 及不同抵押品部署亦可能用不同贖回路徑。按部署核對 payout denominator／向量、token、實際持倉錢包、adapter ABI 及收款資產地址。贖回交易要處理 gas 或 relayer 配額、交易替換及重組，只有確認收款後先將本金列為可重新部署。

#### `[Owner Resolution]`
* *(See Section 9.4 Consolidated v0.3 Action Plan)*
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

#### `[Claude Audit]` (`claude-fable-5-2`, `xhigh`)
- `[HIGH]` **「寫審核結論」工具係通往白名單嘅寫入口**
  - 根因：LLM 讀嘅市場描述同 Hindsight recall 都係不可信輸入，只要呢個工具可以觸及 `trusted_pairs.json`，注入或幻覺就等於落單授權。
  - 修正：LLM 只可以寫 `pending_reviews` 表。由確定性 promoter 做 schema 校驗加 TIER_1 parser 檢查加人工 `/trust` 先升級。LLM 嘅 approve 永遠唔足夠，reject 永遠足夠。
- `[HIGH]` **私鑰同 API 憑證嘅存放位置冇定義**
  - 根因：若 `trader` profile 嘅 `.env` 含私鑰或 CLOB 憑證，Hermes 任何工具輸出、日誌、記憶寫入都可能洩漏。
  - 修正：Hermes 進程零密鑰，只經窄介面讀狀態同提交建議。私鑰只存在 executor 進程。`backup_sync.sh` 改為 allowlist 同步並加 secret scan，runtime 目錄同 SQLite 唔入 repo。
- `[HIGH]` **Telegram 指令冇認證同防重放設計**
  - 根因：`/trust`、`/resume` 係增加風險嘅指令，同 `/kill` 用同一信任級別。Bot 離線期間積壓嘅舊 `/resume` 重連後會被執行。
  - 修正：`user_id` allowlist 加過期訊息丟棄。`/trust` 必須帶 rules hash 前綴，令簽核綁定條款版本。`/resume` 要二步確認。
- `[HIGH]` **Kill 路徑依賴 Telegram**
  - 根因：Telegram 或 bot 掛咗就停唔到機。
  - 修正：加本地 kill 檔或 `systemctl stop` 路徑同外部 dead-man。定義 `/kill` 語義：停止新 Leg 1，in-flight 狀態機行到終態，然後撤單。
- `[MEDIUM]` **TIER_2 審批卡係 LLM 摘要**
  - 根因：人簽嘅係摘要，唔係原文，注入同幻覺可以直達人工環節。
  - 修正：卡片附兩邊原文 diff、市場連結同 rules hash，摘要只作輔助。
- `[MEDIUM]` **Hindsight Cloud 係第三方，冇定義失效同污染行為**
  - 根因：recall 內容源自市場文字，可被污染；服務中斷時 System 2 行為未定義；`ARB_FILLED` 會將策略同成交細節送出去。
  - 修正：recall 結果當數據唔當指令。服務中斷時 fail closed（唔批新配對，Fast Plane 唔受影響）。唔好上傳錢包地址同精確倉位。
- `[MEDIUM]` **Router「直接改寫狀態檔」同 Fast Plane 有寫入競態**
  - 修正：控制指令寫入 SQLite 指令表，由 executor 單一寫者消費。

#### `[GPT Audit]` (`gpt-6.2-astra`, `max`)
- [BLOCKER] 關閉 `bash` 後，Hermes 仍可透過「寫審核結論 → 自動信任 → Fast Plane 送單」間接動用資金。市場描述、官方網頁內文及 Hindsight `recall` 都只可作分析資料。以 OS 身分及 broker ACL 限制 Hermes 只可提交有來源、具型別嘅候選紀錄。可交易版本須由獨立准入程序發佈，Hermes 無權寫白名單、切換 `LIVE` 或接觸 signer。
- [HIGH] `/trust <id>` 同 `/resume` 無綁定規則版本或停機世代。一張舊審批卡可以批准已改條款嘅 pair，延遲送達嘅 `/resume` 亦可解除較新嘅 `/kill`。Router 要核實私人 `chat.id` 及 `from.id`，使用 webhook 時驗證 Telegram secret token。審批綁定 action、pair hash、epoch、一次性 nonce 同到期時間，持久化去重 `update_id`。恢復交易須引用當前停機世代並通過對帳。
- [MEDIUM] `bank_id` 同時寫作 `poly-arb` 及 `poly-logical-arb`，而且只保留成交及事故會令 `reflect` 缺少被拒訊號同無成交窗口嘅分母。固定 tenant、bank 及存取權。本機帳本保留候選總數、拒絕原因、成交及更正事件。雲端只經可重試 outbox 接收去敏摘要，排除 API 憑證、簽名 payload 及未執行訂單。Hindsight 或 Telegram 中斷時，送單對帳仍可完成。

#### `[Owner Resolution]`
* *(See Section 9.4 Consolidated v0.3 Action Plan)*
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

#### `[Claude Audit]` (`claude-fable-5-2`, `xhigh`)
- `[BLOCKER]` **`eu-west-2` 倫敦機房同營運者所在地嘅合規未核實**
  - 根因（待核實）：我記憶中 UK 喺 Polymarket 限制落單名單入面，官方文件曾建議用最近嘅非受限區域。喺受限 IP 落單會被拒，亦違反 ToS，資金有被凍結風險；ToS 約束嘅係人，唔止係 IP。
  - 修正：入金前對照現行 ToS 同受限地區名單，確認營運者自己所在司法管轄區獲准。由候選 VPS 實測官方 geoblock 檢查。唔合規就 `LIVE` 直接 NO-GO，唔好搵方法繞過。
- `[HIGH]` **Phase 0 指標將陷阱當機會，亦冇預設證偽門檻**
  - 根因：「`VWAP ≤ $0.975` 出現幾多次」分唔到真錯價定條款錯配；「機會極少」冇數字；5 日太短。
  - 修正：
    - 加歷史回放：用同一管線對過去 6–12 個月已結算市場組配對，統計 `(A=1,B=0)` 同 50-50 嘅實際頻率，得出 `p_m`。
    - 指標改為每日 `Σ(edge × 可成交深度)` 美元值，另加 250ms／500ms／1s／3s 延遲下嘅存活率同獨立配對數。
    - 事前寫死 kill 準則，例如 500ms 延遲下可捕捉毛利低過每日 $X 就停。
    - 觀察期延長到至少 14 日。
- `[HIGH]` **Phase 2 資金規模下策略必然負收益**
  - 根因：`$150–300 × 2.5%` 每轉約 `$4–7.5`，鎖倉 30–45 日，每月毛利低過 `$9–21` 嘅基建成本。按每月 1.25% 淨收益估，打和本金約 `$700–1,700`。
  - 修正：寫明 Phase 2 目標係驗證機制。Phase 3 准入要有容量證據，即 Phase 0 量度到嘅每日美元容量可以支撐打和本金。
- `[HIGH]` **Phase 1 固定 250ms 延遲嘅模擬過分樂觀**
  - 根因：冇模擬競爭者搶走同一深度，亦冇模擬 Leg 1 成交後 Leg 2 盤口反應，模擬 miss 率會系統性偏低。
  - 修正：假設延遲窗內消失嘅深度全部被對手食走；延遲用實測 RTT 分佈抽樣。Phase 1 縮短，改以 $5 級微額實盤量度真實 `p_miss`。
- `[MEDIUM]` **SQLite 加 JSON 雙寫，四個進程並發**
  - 根因：`trusted_pairs.json` 同帳本可以唔一致，crash 喺兩次寫入之間就留低分叉狀態。
  - 修正：只用 SQLite（WAL、`busy_timeout`、`BEGIN IMMEDIATE`），每張表單一寫者。JSON 只做唯讀匯出。
- `[MEDIUM]` **測試清單缺故障注入**
  - 修正：加入每個狀態轉移點 `kill -9`、POST timeout、重複同亂序訊息、鏈上滯後對帳模擬、九格 payoff property test。目錄補 `user_ws.py`、`preflight.py`、`replay/`。
- `[NIT]` **成本表漏項**
  - 修正：補 redeem 同 approve 嘅 gas、第二部監控機、時鐘同步。

#### `[GPT Audit]` (`gpt-6.2-astra`, `max`)
- [BLOCKER] `eu-west-2` 嘅 RTT 無法證明倫敦出口、帳戶及實際操作人具備交易資格。部署前須核對當期平台條款、地區限制、帳戶權限及實際出口嘅 `polymarket.com/api/geoblock` 回應。未核實、受限或只准平倉時，broker 應鎖住新倉。`/time` RTT 只可用作網絡基線。
- [HIGH] Phase 0 用 `$0.975` 計機會，但 Section 4 加 `$0.005` buffer 後只准 `$0.970`，而 46–90 日候選亦可能被計入只准 45 日嘅實盤樣本。Scan、Paper、Live 應共用同一費率、數量、期限及 edge 函數。按當時已知嘅條款版本回放，將連續多個 tick 合併成一次窗口，記錄可投入本金、持續時間、資料缺口及同時被其他配對佔用嘅資金。
- [HIGH] 固定 `250ms` 回放會漏掉首腿成交後第二腿流動性同步消失嘅情況。按行情狀態分層回放兩段延遲、撤量、部分成交及救倉深度，模擬已消耗嘅流動性。預先訂明通關條件，包括樣本外扣全成本收益嘅單側 95% 下界高於零，以及漏腿率上界低於損失預算容許值。按事件或交易日分組估計，樣本不足就延長。Paper 只可估計真實 FOK 接受率，首輪受限額 Micro-Live 須另行校準。
- [HIGH] 月費足以吞掉整個微型帳戶嘅保底收益。即使 `$300` 全數持續部署、每組成本 `$0.970`、每 45 日收回 `$1`，按 30 日攤分亦只得約 `$6.19`，低於預算 `$9–21`，仲未扣漏腿損失。Phase 0 要用實際可部署本金及持有日至現金回籠日計整戶收益，扣 VPS、模型輸入／請求、RPC、gas 或 relayer 及失敗交易成本。唔應靠 jackpot 或未驗證嘅提早退出令基準情境轉正。

#### `[Owner Resolution]`
* *(See Section 9.4 Consolidated v0.3 Action Plan)*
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

#### `[Claude Answers (Q1–Q6)]` (`claude-fable-5-2`, `xhigh`)
- Q1: `[HIGH]` 兩個都唔應該做固定規則；Leg 1 應該係「錯價來源腿」，即滯後嗰邊。
  - 理由一：Leg 1 miss 係免費，所以最易消失嘅報價應該放 Leg 1。
  - 理由二：新聞行情下買入滯後腿，持倉方向同新聞一致，Leg 2 就算 miss，unwind 多數順風。相反先打已反應嗰邊，滯後報價被人搶走後，你揸住一條逆風腿。
  - 動態決定：每腿計 `dislocation_i = fair_i − ask_i`（`fair` 用近 5–30 秒 mid 嘅 EWMA），Leg 1 取最大者。
  - 硬約束：Leg 1 嘅 `UnwindCost(Q)` 要喺預算內；Leg 2 喺限價內深度 ≥ 2–3×`Q` 而且報價已穩定一段時間。
  - 例外：兩腿同時錯位就放棄；兩邊簿都穩定兼夠深，就兩腿同時發 FOK，縮短暴露時間。
- Q2: `[BLOCKER]` 會誤判；直接讀鏈上餘額一定會喺交收滯後期間見到假孤兒。
  - 對帳層級：第一層係 executor 嘅 write-ahead intent 帳本。第二層係 CLOB trade 狀態，預期倉位等於所有未 `FAILED` 嘅 trade 總和。第三層先係鏈上 ERC-1155，只做滯後確認。
  - 規則：任何相關 trade 未到終態，Watchdog 唔准交易。鏈上同 CLOB 偏差持續超過交收 SLA 先 halt 加告警。
  - 留意：餘額要查實際持倉地址（proxy／Safe），唔係簽名 EOA；讀數帶幾個區塊確認。
- Q3: `[HIGH]` 致命位係 negRisk 只保證「最多一個 YES」，唔保證「你列出嘅選項入面必有一個」。
  - 窮盡性：`Other` 或 placeholder 勝出時，具名選項全部 NO；augmented 市場嘅 `Other` 定義會隨新增選項漂移。
  - 邊緣情況唔同步：事件取消或冇結果時，negRisk 一邊可能全 NO，獨立二元市場可能判 50-50。
  - 執行層：negRisk 用另一套合約，簽名、allowance、redeem 路徑各自唔同，設錯就係 Leg 2 被拒。
  - 定價：`convertPositions` 令 negRisk 嘅 NO 價受其他選項 YES 總和約束，同獨立二元市場嘅 NO 唔可以直接當等價。
  - 結論：v1 禁止混搭配對。
- Q4: `[HIGH]` 以下各項我憑記憶列出，需以現行 docs 加微額實測逐項核實。
  - BUY 嘅 market order 以 USDC 金額落單，收到嘅 share 數唔固定，兩腿會唔等量。應該用限價加 share 數量再指定 FOK。
  - 金額精度有小數位上限（記憶中 USDC 一邊 2 位、share 一邊 4 位）。client 會靜默捨入，令隱含價格離開 tick。應該自己用整數基本單位計好再簽，`Q` 取令兩腿都整除嘅格點。
  - tick 喺價格兩端切換，緩存過期會被拒。
  - 最小 share 數同最低名義金額：便宜腿同殘股最易中。
  - 訂單內嘅 fee 參數同 negRisk 旗標要同市場現況一致。
  - 餘額或 allowance 不足：USDC 被佔用，或者 Leg 1 未交收就 SELL。
  - 對策：兩腿訂單喺 Leg 1 發出前全部構建、簽名、過本地 validator。Leg 2 被拒後刷新參數即時重試一次，再入 unwind 決策。
- Q5: `[BLOCKER]` 應該。Phase 2 所有配對包括 TIER_1 都要人工 `/trust`，AI 冇權寫白名單。
  - 理由：break-even 錯誤率只得約 2.5%，而 LLM 錯誤率未知；TIER_1 配對數量少，人工成本近乎零。
  - 擴展方法：改做模板級簽核，一次 `/trust-family <template_id>`，之後新實例由確定性 parser 驗證同模板逐字一致先自動入庫。
  - 解禁條件：至少 50–100 個配對完成結算、零 mismatch，兼 parser 覆蓋率達標。
- Q6: `[HIGH]` 用下面條式取代固定 2.5%：
  - `MinEdge(T) = max(E_floor, C × r × (T + δ)/365 + p_m × LGD + φ)`
  - 參數：`r` 係年化門檻（建議 30%）；`δ` 係結算加 redeem 緩衝（3 日，爭議另做壓力情境）；`p_m` 係 mismatch 機率（TIER_1 0.5%、TIER_2 2%，待回放校準）；`LGD ≈ 1`；`φ = p_miss × UnwindCost`（初值 $0.005）；`E_floor = $0.015`。
  - TIER_1 算例：

    | 剩餘日數 `T` | 時間成本 | MinEdge |
    | :--- | :---: | :---: |
    | 7 日 | $0.008 | 約 $0.018 |
    | 30 日 | $0.026 | 約 $0.036 |
    | 60 日 | $0.050 | 約 $0.060 |

  - 題目例子（`C=$0.96`、edge $0.04、60 日）：單利年化 25.3%，複利約 28%，但低過 $0.060，應該 REJECT；TIER_2 門檻更高，約 $0.075。
  - 反推：現行固定 2.5% 喺 45 日等於只要求約 12% 年化，太低；喺 7 日又過嚴。
  - Jackpot 同提早平倉喺有實測數據前唔好計入。

#### `[GPT Answers (Q1–Q6)]` (`gpt-6.2-astra`, `max`)
- Q1: [HIGH] 新聞後應優先處理**即將消失、而且成交後仍有可承受對沖路徑**嘅錯價腿。對兩種次序各算 $p_1[p_{2|1}G-(1-p_{2|1})L]$，其中 $p_{2|1}$ 係同類行情下首腿成交後補齊第二腿嘅條件機率，$G$ 係完成後費後收益，$L$ 係失敗後按可成交深度處理殘倉嘅損失。揀保守估值較高且通過單腿最大損失限額嘅次序。滯後一側若只係 WS 資料過期，整對跳過。
- Q2: [BLOCKER] 會誤斬。`MATCHED` 後一腿已上鏈、另一腿仍待交收，鏈上差額可以等於整筆交易。即時敞口先查 authenticated user WS，再用 REST orders／trades 補漏。最終持倉用實際 funder 嘅鏈上 receipt、log 及確認區塊餘額核實。`MATCHED` 可建立待交收敞口，但仍要追到確認或失敗。超時只封鎖新增風險，修正交易須有可核實嘅淨缺口。
- Q3: [BLOCKER] `convertPositions` 只按指定 NegRisk adapter、market ID 及 outcome index set 轉換同組持倉，普通 Binary 嘅 NO 無法拿去兌換另一組 YES。例子係普通 A 定義為「原始名單以外人選勝出」，B 係 augmented NegRisk 嘅 `Other`。若原本未列名嘅 X 後來填入具名 slot 並勝出，A 可派 YES，B 可派 NO，`NO(A)+YES(B)` 就收 `$0`。須逐項核對固定名單、`Other`、placeholder 及改名規則。MVP 排除混搭同可變成員籃子。
- Q4: [HIGH] `create_market_order` 嘅 BUY `amount` 以抵押品金額表示，limit order 嘅 `size` 以 shares 表示。FOK 可以跨多個合資格價位完成一張訂單，仍無法保證兩張 BUY 最終收到相同淨 shares。用整數最小單位或 `Decimal` 按釘選 SDK 序列化並反解 `makerAmount/takerAmount`。例如 BUY 上限 `$0.625` 遇 `tick_size=0.01` 只可落到 `$0.62`，遇 `0.001` 才可用 `$0.625`。`12.34 × 0.625 = 7.7125` 仲要符合該訂單類型嘅金額精度。兩腿分別重驗最小量、最小金額、balance、allowance 及淨收數量，捨入後無法配平就跳過。
- Q5: [BLOCKER] 應該。Phase 2 所有 `TIER_1` 都要先由人核對原始條款、派彩表、token 身分及獨立裁決風險，再批准指定版本。`/trust` 綁定 pair、方向、兩方規則 hash、數量上限及有效期，任何實質變更即失效。LLM 只有提案權。一次性簽核可保留自動落單速度，但無法補回欠缺嘅派彩證明。
- Q6: [HIGH] 用固定 `$0.025` 會錯配 3 日同 60 日嘅資金成本。設 $F$ 為每組保守派彩，$C$ 為每組最壞含入場費成本，$h$ 為要求嘅有效年回報，$T$ 為由付款至抵押品**可再用**嘅保守日數，涵蓋爭議、贖回及確認。令 $e_0$ 為絕對最低淨 edge，$b$ 為尚未計入嘅每組成本及風險緩衝，要求 $F-C\ge\mathrm{MinEdge}(T)=b+\max\{e_0,F[1-(1+h)^{-T/365}]\}$。`$0.96 → $1` 持有 60 日嘅簡單年化約 `25.35%`，有效年化約 `28.2%`。若 $h=25\%$、$b=0.005$、$F=1$，所需 edge 約 `$0.041`，實得 `$0.040` 已不足。現行 45 日硬限亦會先行拒絕此單。
---

## 9. 總體審計結論與簽核表（Final Audit Sign-Off）

### 9.1 雙模型審計總覽對照表
| 評估維度 | Claude (`claude-fable-5-2`, `xhigh`) | GPT (`gpt-6.2-astra`, `max`) | 最終採納方案 (Owner v0.3) |
| :--- | :--- | :--- | :--- |
| 1. 數學與條款防雷完整性 | **FAIL** — 唯一輸錢狀態同 50-50 未定價，TIER_1 由未校準 LLM 分數自動入庫。 | **FAIL** — [BLOCKER] 二元真值表漏掉分數派彩及獨立裁決分歧，須按實際結算向量驗證下界。 | 升級為九格／實際派彩向量證明 ($a_s \le b_s$)，計入 $p_m \times LGD$，Phase 2 100% 人工 `/trust` |
| 2. 快慢路徑解耦架構 | **WARN** — 解耦方向正確，但白名單冇 lease、quarantine 有 5 分鐘盲區、缺 user channel。 | **FAIL** — [BLOCKER] 舊白名單可越過隔離繼續送單，須由唯一 broker 在送出前核實版本、有效期及雙簿新鮮度。 | 廢除雙寫 JSON，統一單一 SQLite WAL + `trust_epoch` + `lease_until` + User WS + 雙簿新鮮度檢查 |
| 3. 雙腿執行與防裸奔狀態機 | **FAIL** — timeout 當零持倉、`MATCHED` 當終態、unwind 可行性同成本未驗證。 | **FAIL** — [BLOCKER] Timeout 直接回 `IDLE` 可重複買入，須先持久化 intent，再對原單成交及殘倉作恢復。 | 加入 WAL `SUBMIT_UNKNOWN`、最壞簽單成本檢查、Net Shares 對齊、比較補腿 vs 限價平倉損失 |
| 4. 硬風控與 Watchdog 對帳 | **FAIL** — 雙落單權冇 fencing、只讀鏈上會假警報、市價 unwind 無下限。 | **FAIL** — [BLOCKER] 鏈上延遲及多個送單者可觸發二次平倉，須分開撮合與交收帳並強制單一接管權。 | v1 Watchdog 改 `halt-only`（零私鑰），三層對帳（Intent → User WS/REST → 鏈上 Token 容差） |
| 5. 安全隔離與防注入設計 | **WARN** — 禁用危險工具方向正確，但白名單寫入口、密鑰存放、指令認證未定義。 | **FAIL** — [BLOCKER] 模型審核結果可直接取得交易權，須在 OS、授權發布及 signer 三處切斷寫入路徑。 | Hermes 零私鑰、只寫 `pending_reviews`；`/trust` 綁定 `rules_hash` 與一次性 nonce |
| 6. 成本與 Phase 0 證偽設計 | **WARN** — 先證偽係啱，但指標分唔到陷阱、冇量化 kill 準則、機房合規未核實。 | **WARN** — [HIGH] 掃描門檻同實盤不一致，五日窗口數無法證明整戶可回本，須按實盤限額及完整現金流重算。 | 先過 `geoblock`/ToS 合規檢查；Phase 0 擴至 14 日實測 + 歷史回放 + 動態 `MinEdge(T)` |

---

### 9.2 `[Claude Final Verdict]` (`claude-fable-5-2`, `xhigh`)

- Overall Recommendation: CONDITIONAL GO — Phase 0 只讀掃描加歷史回放可以即刻開始；Phase 2 `LIVE` 以 v0.2 現狀係 NO-GO。
- Top 3 Blockers Must Fix Before Phase 1/2:
  1. Mismatch 尾部風險未定價兼 AI 自動入白名單（§1、§3、Q5）：加 `p_m` 項、九格 payoff、確定性 TIER_1 parser、Phase 2 全人工 `/trust`。
  2. Executor 狀態機嘅未知狀態同終態定義（§4）：`LEG1_UNKNOWN`、write-ahead intent、以 `CONFIRMED` 為準、實測「未交收可否 SELL」。
  3. Watchdog 雙落單權同對帳來源（§5、Q2）：v1 halt-only 兼唔持鑰，三層對帳，token 級容差。
  - 同級前置條件：§7 機房同營運者司法管轄區合規，唔過就唔使睇其他。
- What to Cut / Simplify for v1 MVP:
  - 類型 C、類型 B、negRisk 混搭全部砍走，只做同模板同數據源嘅類型 A 階梯。
  - Early-Exit Recycler、Auto-Redeem、Watchdog 自動 unwind 延後；redeem 人工做。
  - Hermes System 2 加 Hindsight recall 唔入審批關鍵路徑；Hindsight 只記錄，`WEEKLY_REFLECT` 延後。
  - `trusted_pairs.json` 改為 SQLite 單一來源；WS 分片池改為單連線、少量配對。
  - 全局同時只准一個 in-flight 套利；cooldown 同次數熔斷改為美元損失預算。
- Additional Blind Spots Not Covered in Blueprint:
  - 誘餌報價：行為確定嘅 bot 可以被人喺薄腿掛平價 ask 引你成交，再抽走 Leg 2 流動性，等你 unwind 落佢嘅低 bid。對策係報價要有最短存活時間先觸發，同埋 unwind 唔自動掟貨。
  - 兩個獨立 UMA 問題可以被判出邏輯上唔一致嘅結果，就算條款逐字相同；爭議期間資金鎖死、流動性消失。
  - 平台同抵押品風險：交易所合約或抵押代幣遷移、API 破壞性改版、中途改收費制度，都可以令持倉期內假設失效。
  - 持倉獎勵或流動性獎勵（待核實）會改變 IRR 比較，亦可能令被動掛單優於雙邊吃單。
  - 階梯相鄰配對會同時持有同一市場嘅 YES 同 NO，可以 merge 即時釋放 USDC；藍圖冇利用，對帳邏輯亦未預計。
  - 全自動系統喺營運者瞓覺時 `PAUSED` 會冇人處理，需要定義 on-call 同最長無人值守時間。

---

### 9.3 `[GPT Final Verdict]` (`gpt-6.2-astra`, `max`)

- Overall Recommendation: NO-GO — [BLOCKER] v0.2 未能保證所聲稱嘅派彩下界，亦無法在送單結果不明時安全恢復。可開展 `READONLY_SCAN` 蒐證。Phase 1 應以修訂後嘅派彩及執行規格回放，Phase 2 須待故障測試、交易資格及整戶經濟門檻通過。
- Top 3 Blockers Must Fix Before Phase 1/2:

  1. [BLOCKER] **Phase 1 前修正派彩模型。** 以實際 outcome、oracle request 及所有允許派彩建立逐對證明。驗收須能拒絕 `$1/$0.50` 分歧、`Other` 成員變動及只有互斥而無完全覆蓋嘅籃子。
  2. [BLOCKER] **Phase 1 模擬與 Phase 2 實作共用送單規格。** 把最差簽單金額、淨 shares、`SUBMIT_UNKNOWN`、部分成交及救倉損失上限寫成狀態轉移。驗收須涵蓋 POST 成功後斷線、首腿成交後崩潰、重複成交訊息及無 bid，核實每次恢復後嘅總持倉與預留資金。
  3. [BLOCKER] **Phase 2 前封住重複接管。** 所有送單者共用受 ownership epoch 約束嘅 broker。演練第二腿遲到、Watchdog 接管、`/kill` 同時到達及鏈上回滾，驗收條件係同一缺口只產生一次修正，所有未明訂單繼續佔用風險額度。

- What to Cut / Simplify for v1 MVP:

  - [HIGH] 類型 C 有 N 腿，現有狀態機只追蹤兩腿。保留單一已審模板、兩腿、單錢包及每次一個在途 intent。延後 N 腿籃子、NegRisk 混搭及 `TIER_2` 自動交易。若無配對符合所聲稱嘅派彩保證，接受零單。
  - [MEDIUM] Recycler 再引入一輪 legging，Cloud `reflect` 亦無法改善當筆成交。v1 持有至確認贖回，以本機帳本、事前版本簽核、停機及告警完成首個可對帳週期。

- Additional Blind Spots Not Covered in Blueprint:

  - [HIGH] 多個配對共用 token 時，同一檔深度可以被多個訊號同時當成可成交量，Paper P&L 尤其容易重複入帳。以 `asset_id` 預留及消耗共享深度，回放同步扣除已模擬成交嘅數量。
  - [HIGH] 從舊備份復原會遺失備份後嘅 fill、撤銷授權及停機狀態。使用 SQLite 一致性備份，復原預設進入 `READONLY_SCAN`，由 checkpoint 補回私有成交及鏈上事件、重新取得當前授權版本，再開放送單。

---

### 9.4 `[Owner Consensus & v0.3 Action Plan]`

兩位獨立審計員（`claude-fable-5-2 @ xhigh` 與 `gpt-6.2-astra @ max`）高度一致給出 **「Phase 0 只讀掃描可即刻啟動；Phase 2 實盤以 v0.2 現狀屬 NO-GO，必須先完成以下 7 項架構修正」** 嘅結論：

1. **前置合規硬閘門（Day 0 必查）**：先確認營運者司法管轄區合規及候選 VPS（避開受限嘅英國 `eu-west-2`）通過 `polymarket.com/api/geoblock` 實測，否則直接終止實盤計劃。
2. **派彩向量證明取代布林真值表**：准入審查必須逐狀態（含取消、延期、`50-50`、分數派彩）驗證每股派彩 $a_s \le b_s$，將錯配／UMA 獨立裁決分歧風險 $p_m \times LGD$ 納入動態門檻 $\text{MinEdge}(T)$；Phase 2 禁止 AI 直接寫入白名單，一律由確定性模板 Parser + 人工 `/trust`（綁定正規化 `rules_hash` 與 `trust_epoch`）簽核。
3. **重寫雙腿執行狀態機**：送單前先將 `intent_id` 與已簽 `order_hash` 寫入 SQLite WAL；HTTP 超時轉入 `SUBMIT_UNKNOWN` 經私有 User WS + REST 對帳確認終態（`CONFIRMED` vs `FAILED`），嚴禁直接退回 `IDLE`；以**最壞簽單總成本**及**扣費後淨股數（Net Shares）**做觸發檢查；Leg 2 失敗時比較「放寬限價補齊 Leg 2」與「有底線限價賣出 Leg 1」兩者較細損失，嚴禁無底線市價掟貨，且報價須滿足最短存活時間防範誘餌單（Spoofing）。
4. **消除雙腦落單（Single-Broker / Halt-Only Watchdog）**：v1 Watchdog 不持私鑰（`halt-only`：設停機旗標、撤掛單、發警報），並採用三層對帳（WAL Intent → CLOB User WS/REST → 鏈上實際持倉地址 ERC-1155 Token 總量 ± 殘股容差），徹底避免交收延遲引發誤斬。
5. **極簡 v1 MVP 減法**：v1 砍走類型 B、類型 C（N 腿）、`negRisk` 混搭、Early-Exit Recycler、Auto-Redeem 與 JSON 雙寫；只保留**單一 SQLite WAL、同模板同源類型 A 階梯、全局同時最多 1 筆 in-flight 套利**（並支援相鄰階梯同市場 YES+NO `mergePositions` 釋放本金）。
6. **權限與密鑰物理隔離**：私鑰與 CLOB 憑證僅存於獨立 Executor 進程；Hermes `trader` Profile 零密鑰，僅有 `pending_reviews` 提案權與 Telegram 報數權。
7. **升級 Phase 0 證偽標準**：將 Phase 0 設為「過去 6–12 個月已結算市場歷史回放（實測 $p_m$）＋ 至少 14 日實時只讀盤口記錄（扣除共享深度與真實 RTT 分佈）」，確認每日可捕捉美元容量足以覆蓋固定基建成本後，方進入實作。
