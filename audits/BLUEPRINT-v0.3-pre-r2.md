# Blueprint v0.3 — Polymarket Type-A Logical Ladder Arbitrage System (Hardened MVP Spec)

> **Document Status:** `v0.3 — Hardened Post-Audit Specification (Pending Round 2 Closure Sign-Off)`  
> **Authors / Council:** Antigravity (Lead Synthesis) + Claude (`claude-fable-5-2 @ xhigh`) + OpenAI Codex (`gpt-6.2-astra @ max`)  
> **Round 1 Archive:** [`audits/BLUEPRINT-v0.2-audited.md`](./audits/BLUEPRINT-v0.2-audited.md)  
> **Local Repo:** `~/Documents/LLM/hermes-trading-agent/` (Private Remote: `wongjai/hermes-trading-agent`)

---

## 0. Round 1 → v0.3 缺陷閉環追蹤表（Defect Closure Matrix `F-01`..`F-10`）

本 `v0.3` 針對 Round 1 雙盲審計中所有 `[BLOCKER]` 與 `[HIGH]` 缺陷進行架構級重構（砍除非必要複雜度、補齊派彩向量證明、單一寫入帳本與狀態機恢復）：

| ID | 嚴重度 | Round 1 核心缺陷摘要 | v0.3 具體閉環設計與對應章節 |
| :--- | :---: | :--- | :--- |
| **F-01** | `BLOCKER` | 布林真值表忽略 `50-50`（`$0.50`）與分數派彩，且將錯配率當作 `0` | **§1.2, §4.1**：改用九格及連續派彩向量證明（要求所有允許狀態 $a_s \le b_s$），並將非零錯配／裁決分歧機率 $p_m$ 納入折現門檻 $\text{MinEdge}(T_{\text{eff}})$ |
| **F-02** | `BLOCKER` | 獨立 UMA 裁決可分歧；`negRisk` `Other` 變動、類型 B/C（N 腿）風險未覆蓋 | **§1.1, §1.3**：v1 MVP **徹底砍走類型 B、類型 C 及所有 `negRisk=true` 市場**；僅做同系列標準二元 CTF（`negRisk=false`）類型 A 階梯，並設共用預言機簇上限 |
| **F-03** | `BLOCKER` | 未校準 LLM `0.99` 分自動寫白名單；跳價字眼（「曾成交於 K」）與空 `resolutionSource` 漏洞 | **§3.2–§3.4, §6.1**：Hermes/LLM 零白名單寫入權（僅有 `pending_reviews` 提案與否決權）；`template_verifier.py` 確定性 AST 解析比較符／區間／非空數據源；**v1 100% 強制人工版本綁定 `/trust`** |
| **F-04** | `BLOCKER` | JSON+SQLite 雙寫競態；5 分鐘輪詢盲窗喺條款修改瞬間全速接飛刀；Quarantine 後無持倉處置規則 | **§2.2, §3.5**：廢除運行時 JSON，統一單一 SQLite WAL + `trust_epoch` + **180s 短租約（`lease_until`，過期 fail-closed）** + **價差突變即時停牌熔斷（`SUSPECT_HOLD`）** + 隔離倉位處置樹 |
| **F-05** | `BLOCKER` | `LEG1_FOK_SENDING → Timeout → IDLE` 丟包時會重複買入雙倍首腿 | **§4.2**：POST 前強制寫入 SQLite WAL `PRE_SEND_LEG1`（含確定性 `order_hash` 與資金預留）；超時轉 `LEG1_SUBMIT_UNKNOWN`，經私有 User WS + REST 對帳至終態前絕不放鎖 |
| **F-06** | `BLOCKER` | 用 VWAP 觸發但簽最差限價可超支 `>$1`；BUY 扣股手續費致雙腿淨股數不等；最小單額與 Tick 精度拒單 | **§4.1**：一律用 `Limit + OrderType.FOK`；訂閱實時 `tick_size_change`；按整數最小單位計算扣費後淨股數 $Q_{\text{hedged}}=\min(q_1^{\text{net}}, q_2^{\text{net}})$、最壞簽單現金總支出 $C_{\max}$ 及兩腿 `$1.05` 最低名義額門檻 |
| **F-07** | `BLOCKER` | 1.5s 無腦 FAK 斬倉損失可大過補腿 10 倍、產生殘股、且未 `CONFIRMED` 前鏈上無貨可賣；漏誘餌單防禦 | **§4.2, §4.3**：完整追蹤 `MATCHED → MINED → CONFIRMED / FAILED`；報價最短存活 `>=300ms` 防誘餌單；動態評分選首腿；Leg 2 失敗時嚴格比較「有上限補齊 Leg 2」vs「等 `CONFIRMED` 後有底線限價平倉」vs「有界持有告警」 |
| **F-08** | `BLOCKER` | Executor/Watchdog 雙落單權無 fencing；30s 讀鏈上 `ERC-1155` 因交收延遲及共用 token 誤斬好倉 | **§5.2, §6.1**：全局唯一簽單進程 `broker_executor`（獨佔 `ownership_epoch` 租約，`MAX_IN_FLIGHT=1`）；**v1 Watchdog 零私鑰（`halt-only`）**，採三層 Token 級容差對帳，並支援同 `conditionId` 相鄰階梯批次 `mergePositions` 對帳 |
| **F-09** | `BLOCKER` | 英國 `eu-west-2` 屬受限地區；風控數字自相矛盾；`$300` 微型帳戶固定月費倒蝕且 Phase 0 缺量化證偽線 | **§5.1, §7.2, §7.3**：Day-0 強制跑 `geoblock` 與營運者合規預檢（改用非受限歐洲節點如阿姆斯特丹 `eu-west-4` / 法蘭克福 `eu-central-1`）；統一 `min()` 風控表與折現公式；Phase 0 設 6–12 個月歷史回放 + 14 日實測美元容量淘汰門檻 |
| **F-10** | `HIGH` | Telegram `/trust` `/resume` 重放與無本地停機鍵；備份還原舊檔會遺失成交與停機標記 | **§6.3, §7.4**：指令綁定 `rules_hash`、`halt_epoch`、`update_id` 去重與 60s 時效；設本地檔案硬停機開關；SQLite 在線一致性備份（唔入 Git），還原強制以 `READONLY_SCAN` 啟動並補齊鏈上／CLOB 差額後先准解鎖 |

---

## 1. v1 MVP 策略邊界與派彩向量數學規範

### 1.1 v1 MVP 嚴格收斂範圍（Anti-Overengineering Scope Lock）
為確保首個上線版本 100% 可驗證及零未定義狀態，**v1 明確砍除以下項目**：
* **砍除** 類型 B（跨頁雙向等價）、類型 C（N 腿互斥籃子，因缺窮盡性保證及需 N 腿狀態機）。
* **砍除** 所有 `negRisk = true` 或 `augmentedNegRisk = true` 市場（避免 `Other` 槽位變動、`convertPositions` 定價耦合及獨立 Adapter 贖回差異）。
* **砍除** Early-Exit Recycler（避免引入第二輪雙腿 Legging 及白送內含 Jackpot 期權價值）。
* **砍除** Watchdog 自動平倉與自動鏈上 Redeem（v1 Watchdog 純 `halt-only`；已結算倉位採每日受控腳本／人工批次 Redeem，相鄰階梯同 `conditionId` 完整 YES+NO 採受控批次 `mergePositions`）。
* **砍除** 有秒級吃單撮合延遲（sports match-delay）之體育滾球盤。

**v1 唯一交易標的**：同一官方系列模板、標準 Gnosis CTF 二元市場（`negRisk = false`、`outcomeSlotCount = 2`、同一抵押品 `collateralAddress`）之 **類型 A 單調階梯配對（`A ⇒ B`）**。

### 1.2 派彩向量證明（State-Indexed Payout Dominance）
對標準二元 CTF 條件 $M \in \{A, B\}$，設狀態 $s$ 下鏈上結算向量為 $(w_{\text{YES},M}(s), w_{\text{NO},M}(s))$，分母 $D_M(s) = w_{\text{YES},M}(s) + w_{\text{NO},M}(s) > 0$，則每股 `YES` 派彩 $m_s = w_{\text{YES},M}(s)/D_M(s) \in [0, 1]$，每股 `NO` 派彩嚴格為 $1 - m_s$。

持有 $Q_{\text{hedged}}$ 淨股數之 **`NO(A)` + `YES(B)`**，在狀態 $s$ 下之總贖回現金為：
$$R(s) = Q_{\text{hedged}} \cdot (1 - a_s + b_s)$$

完整九格結算狀態表（含 `50-50` 無效／取消結算 $0.5$）：

| $(a_s, b_s)$ | $b_s = 0$ (`B=NO`) | $b_s = 0.5$ (`B=50-50`) | $b_s = 1$ (`B=YES`) |
| :--- | :---: | :---: | :---: |
| **$a_s = 0$ (`A=NO`)** | `$1.00` (保底) | `$1.50` (超額) | **`$2.00` (Jackpot)** |
| **$a_s = 0.5$ (`A=50-50`)** | **`$0.50` [Mismatch]** | `$1.00` (同步取消保底) | `$1.50` (超額) |
| **$a_s = 1$ (`A=YES`)** | **`$0.00` [Worst Mismatch]** | **`$0.50` [Mismatch]** | `$1.00` (保底) |

**准入充要條件**：
1. 兩市場之正常結算與 `50-50`／取消／延期觸發條件必須同源同步，使得規則允許狀態集 $\mathcal{S}_{\text{adm}}$ 中恆有 $a_s \le b_s$（即右上對角及主對角 6 格，$1 - a_s + b_s \ge \$1.00$）。
2. **顯式定價殘餘錯配風險 $p_m > 0$**：承認兩個獨立 `conditionId` 仍存在規則漏判或獨立 UMA 提議未獲挑戰之尾部機率 $p_m = \mathbb{P}(a_s > b_s) > 0$，保守設違約損失率 $\text{LGD} = 100\%$ 投入成本（對應左下角 `$0.00` 極端格），直接計入 §4.1 觸發門檻。

### 1.3 唯一資產識別鍵
系統禁止以標題或 URL slug 識別市場；所有資料表與風控強制以不可變元組唯一標識：
`market_uid = (chain_id, collateral_address, ctf_address, exchange_address, condition_id, yes_token_id, no_token_id)`。

---

## 2. 系統架構與進程權限邊界

### 2.1 三用戶 OS 權限隔離架構（單機 Linux VPS + SQLite WAL 單一真相源）

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ OS USER 1: `poly-hermes` (ZERO Private Keys, ZERO DB Write to Auth/Orders)   │
│  - Hermes `trader` Profile + Hindsight Cloud (`bank_id: poly-logical-arb`)   │
│  - Slow Plane Discovery (`gamma_crawler.py` -> `template_verifier.py` ->     │
│    `jev_gate.py` -> Adversarial Audit)                                       │
│  - Output ONLY via Broker Local Socket RPC: `submit_candidate_review(...)`   │
│  - Telegram Bot Gateway: Pushes reports/cards; forwards signed operator      │
│    commands (`/kill`, `/pause`, `/resume`, `/trust`, `/ban`, `/status`)      │
└──────────────────────────────────────┬───────────────────────────────────────┘
                                       │ Unix Domain Socket RPC (Strict Schema)
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ OS USER 2: `poly-exec` (`broker_executor` — SOLE SIGNER & SOLE ORDER SENDER) │
│  - Holds Polygon Hot Wallet Key & L2 CLOB API Creds in chmod 0400 `.env`     │
│  - Owns Single SQLite WAL DB (`/var/lib/poly-arb/state.sqlite3`)             │
│  - Acquires monotonic `ownership_epoch` lease on boot (after recovery check) │
│  - Subcomponents (Single Process Asyncio Event Loop, `MAX_IN_FLIGHT = 1`):   │
│    1. `rule_lease_refresher`: Every 60s re-verifies Gamma + UMA state ->     │
│       renews `lease_until = now + 180s` (Fail-Closed on error/change!)       │
│    2. `market_ws`: Single CLOB Market WS (`<=20` markets, REST resync,       │
│       `tick_size_change` listener, per-asset book age & liquidity tracker)   │
│    3. `user_ws`: Authenticated CLOB User WS + REST fallback poller           │
│       (tracks `MATCHED -> MINED -> CONFIRMED / RETRYING / FAILED`)           │
│    4. `edge_and_risk_gate`: Exact integer sizing + `MinEdge(T_eff)` +        │
│       Price-Jump `SUSPECT_HOLD` detector + `300ms` quote dwell filter        │
│    5. `fsm_executor`: WAL-first 2-leg FOK state machine & bounded rescue     │
└──────────────────────────────────────┬───────────────────────────────────────┘
                                       │ Read-Only SQLite (`mode=ro`) + Halt IPC
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ OS USER 3: `poly-watch` (`watchdog.py` — KEYLESS, HALT-ONLY AUDITOR)         │
│  - NO private key, NO CLOB trading creds (physically cannot send orders!)    │
│  - Every 30s performs 3-Tier Reconciliation:                                 │
│    SQLite WAL Intents <-> CLOB REST Trades <-> Dual-RPC Polygon ERC-1155     │
│    (`funder` address at `latest - 3` blocks, token-level sum ± `dust_tol`)   │
│  - On invariant breach / stale lease / missed heartbeat:                     │
│    Creates `/var/lib/poly-arb/flags/HARD_HALT` + Direct TG Alert +           │
│    External Dead-Man Ping (`hc-ping.com` / Uptime Kuma)                      │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 2.2 單一狀態源與併發規範（消除 JSON 雙寫）
* 廢除 `trusted_pairs.json`；所有配對狀態、授權版本、訂單意圖、成交紀錄、控制指令統一存放於 `/var/lib/poly-arb/state.sqlite3`（`PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;`）。
* **`broker_executor` 為唯一資料庫寫入進程**；`poly-hermes` 與 `poly-watch` 僅透過本地受控 RPC 或唯讀連線（`?mode=ro`）讀取，外部緊急停機額外支援原子檔案旗標 `/var/lib/poly-arb/flags/HARD_KILL`（`broker_executor` 每輪循環及每次送單前必查 `os.path.exists`）。

---

## 3. Slow Plane 規格：確定性模板解析與防條款地雷

### 3.1 四階段准入流水線（LLM 只有否決權，無批准權）

1. **Stage 1 — 確定性結構過濾（`gamma_crawler.py`）**：
   * 僅選取：`active=true`、`closed=false`、`acceptingOrders=true`、`negRisk=false`、`enableOrderBook=true`、非體育滾球延遲盤、同一 `collateralAddress` 與同一 `oracle` 地址。
2. **Stage 2 — 確定性模板語法解析（`template_verifier.py`，必過硬閘！）**：
   * 將市場 A、B 解析為結構化 AST：`(template_id, asset, metric_source, metric_field, comparator, strike_decimal, window_start_utc, window_end_utc, void_policy_clause)`。
   * **硬校驗規則**：
     * 數據源必須由 `description` 原文明確抽出（禁止依賴經常留空嘅 `resolutionSource` 欄位；抽唔出即 `REJECT`）。
     * 將 `description` 遮罩移除 `strike_decimal` 後，A 與 B 之正規化全文必須**逐字完全一致（Byte-for-Byte Identical Normalized Template）**。
     * 比較符必須具備連續單調蘊含性：例如同區間「最高價 `>=` $K$」要求 $K_A > K_B$；「最低價 `<=` $K$」要求 $K_A < K_B$；**嚴格拒絕點相等（「曾經恰於 $K$ 成交」）或互斥區間桶（「恰減息 2 次」vs「恰減息 3 次」）**。
     * 時間窗必須滿足 $[t_{0,A}, t_{1,A}] \subseteq [t_{0,B}, t_{1,B}]$。
3. **Stage 3 — `jev` + Hermes 雙重反證否決閘（Veto-Only）**：
   * 通過確定性 Parser 後，再由 `jev` 與 Hermes `trader` 審查有否隱藏例外條款或歷史同類爭議（查詢 Hindsight `TRAP_PATTERN`；若 Hindsight 離線則 **fail-closed** 暫停審批新配對，不影響已入庫配對）。所有 Prompt、原文、模型版本號寫入審計表；任一模型判有風險即 `REJECT`，**但通過亦只能進入 `PENDING_HUMAN_TRUST`，絕不自動生效**。
4. **Stage 4 — 100% 人工原文簽核（`/trust`）**：
   * Telegram 審批卡必須附上：**A 與 B 原文逐字 Diff、雙方市場直連 URL、九格派彩核對表、以及 `rules_hash` 前 12 碼**（LLM 摘要僅供參考）。
   * 營運者核實後發送 `/trust <pair_id> <rules_hash_12> <one_time_nonce>`，系統寫入不可變授權記錄（綁定 `trust_epoch`、`rules_hash`、`max_pair_usdc`、`expires_at`）。

### 3.2 Canonical `rules_hash`、180s 短租約與價差突變即時熔斷
* **正規化 Hash 定義**：對完整關鍵元數據做鍵排序 JSON 序列化（空白正規化後）計算 SHA-256：
  `question`, `description`, `extracted_oracle_source`, `end_date_iso`, `condition_id`, `yes_token_id`, `no_token_id`, `neg_risk`, `fee_rate_bps`, `minimum_order_size`, `minimum_tick_size`, `uma_ancillary_data_hex`, `uma_dispute_status`。
* **60s 巡檢 + 180s Fail-Closed 租約**：`rule_lease_refresher` 每 60 秒向 Gamma API 與鏈上 UMA Optimistic Oracle Adapter 核對上述欄位；無變更則續期 `lease_until = now_mono + 180s`。一旦 API 超時、限流或任何欄位變更，租約不續期或立即標記 `QUARANTINED`（連動撤銷所有包含該 `market_uid` 之配對授權！）。
* **零盲窗「價差異常即時停牌」（防範 60 秒內條款突改／逆向選擇）**：
  * 若某配對之可成交毛利在 `5 秒內急擴 > $0.04`；**或**可成交深度 `>= $200` 且扣費淨 Edge `> $0.03` **持續超過 30 秒仍無人搬走**（高度疑似市場已得知條款差異或 UMA 異動），Fast Plane **無需等 60 秒輪詢，當場自動將配對轉為 `SUSPECT_HOLD` 拒絕落單**，直至下一次強制重拉原文與鏈上狀態並經人工確認。
* **已持倉配對進入 `QUARANTINED / DISPUTED` 之處置樹**：
  1. 立即禁止新增敞口，重算新狀態下最差派彩與雙邊實時可成交 Bid 總值 $V_{\text{exit}}$；
  2. 若 $V_{\text{exit}} \ge C_{\text{paid}} - \text{MAX\_QUARANTINE\_EXIT\_LOSS}$，產生受控雙腿限價退出提案通知營運者（或按預設限價執行）；
  3. 若盤口流動性枯竭（$V_{\text{exit}}$ 過低），**嚴禁市價斬倉**，保持持倉並發送最高優 Telegram + Dead-Man 警報由人工決策。

---

## 4. Fast Plane 規格：精確整數定價、全自動狀態機與救倉數學

### 4.1 整數精度配平、最低名義額與統一折現門檻 $\text{MinEdge}(T_{\text{eff}})$

對白名單配對之兩腿 $i \in \{1: \text{NO}(A),\; 2: \text{YES}(B)\}$，僅使用 **`OrderArgs` 限價單 + `OrderType.FOK`**（嚴禁使用以 USDC 計價之 `create_market_order`）：

1. **訂單簿新鮮度與共享深度扣除**：
   * 兩腿本地簿必須滿足 `now_mono - last_book_update_mono <= 1500ms`、雙腿最後更新時間差 `<= 500ms`、且無待完成之重連 REST Snapshot 重建。
   * 最優報價檔位必須已穩定存在 `>= 300ms`（過濾毫秒級閃現誘餌單 Spoofing）。
   * 按 `token_id` 扣除任何已預留／模擬消耗深度，避免相鄰階梯重複計算同一檔流動性。
2. **精確整數格點與最低名義額校驗**：
   * 實時監聽 WS `tick_size_change` 更新 `tick_i`（`0.01` 或 `0.001`）。所有價格與數量以 `Decimal` / 微單位整數（`10^-6`）按當前 SDK 簽名規則量化，確保 `makerAmount` 與 `takerAmount` 零靜默浮點捨入。
   * 設單腿最低名義額緩衝 $N_{\min} = \$1.05$（高於 Polymarket `$1.00` 下限），計算最小可行股數：
     $$Q_{\min} = \max_{i \in \{1,2\}} \left( \text{min\_order\_size}_i,\; \left\lceil \frac{\$1.05}{P_{i,\text{lim}}} \right\rceil,\; \left\lceil \frac{\$1.05}{P_{i,\text{bid\_est}}} \right\rceil \right)$$
     若在 $Q_{\min}$ 下總預留成本已超過 `MAX_INTENT_COST_USDC`（例如極便宜腿 `< $0.055` 喺 `$20` 單筆上限下無法同時滿足 `$1.05` 最小單額），**直接跳過該訊號（`SKIP_MIN_NOTIONAL`）**。
3. **扣費後淨股數與最壞簽單現金支出**：
   * 對候選股數格點 $(Q_1, Q_2)$ 及穿透深度最差成交限價 $(P_{1,\text{lim}}, P_{2,\text{lim}})$，按兩市場實時 `fee_rate_bps` 計算**最差情況實收淨股數** $q_i^{\text{net}}$ 與**最差簽單現金總支出** $C_{\max} = C_{1,\max}(Q_1, P_{1,\text{lim}}) + C_{2,\max}(Q_2, P_{2,\text{lim}}) + G_{\text{est}}$。
   * 有效保底對沖單位為 $Q_{\text{hedged}} = \min(q_1^{\text{net}}, q_2^{\text{net}})$，每單位最壞成本 $c_{\max} = C_{\max} / Q_{\text{hedged}}$。
4. **統一折現觸發不等式（Scan / Replay / Live 三環境完全共用同一函數）**：
   設有效鎖定期 $T_{\text{eff}} = \max(T_{\text{end},A}, T_{\text{end},B}) + \delta_{\text{settle}}$（日；預設 $\delta_{\text{settle}} = 3$），要求有效年化門檻 $h = 0.25$（25%），殘餘錯配率 $p_m$（Phase 0 實測，下限 `0.005`），預期單單位漏腿救倉成本 $\phi_{\text{leg}} = p_{\text{miss}} \cdot \frac{\min(L_{\text{rescue}}, L_{\text{unwind}})}{Q_{\text{hedged}}}$，絕對最低毛利底線 $e_{\text{abs}} = \$0.020$：
   $$1.00 - c_{\max} \ge \text{MinEdge}(T_{\text{eff}}) \equiv \max\!\left(e_{\text{abs}},\; 1 - \frac{1 - p_m - \phi_{\text{leg}}}{(1 + h)^{T_{\text{eff}}/365}}\right)$$
   *(算例：$h=25\%, p_m=0.5\%, \phi_{\text{leg}}=\$0.005$ 時：7 日要求 $\ge \$0.0200$；30 日要求 $\ge \$0.0280$；60 日要求 $\ge \$0.0456$，即 60 日鎖倉買 `$0.96` 只賺 `$0.04` 會被自動拒絕。)*

### 4.2 首腿順序動態評分（Dislocated-Leg & Bounded-Loss Selection）
對兩個順序 $(1 \to 2)$ 與 $(2 \to 1)$ 分別計算保守期望淨值：
$$\text{EV}(i \to j) = p_i \Big[ p_{j|i} \cdot (Q_{\text{hedged}} - C_{\max}) - (1 - p_{j|i}) \cdot \min\big(L_{\text{complete}}(j), L_{\text{unwind}}(i)\big) \Big]$$
* **硬約束**：首腿最壞單邊損失 $\min(C_{i,\max}, L_{\text{unwind}}(i)) \le \text{MAX\_SINGLE\_LEG\_LOSS\_USDC}$，且第二腿在限價內可用深度 $\ge 2 \times Q_j$。優先將「短暫滯後錯價、一旦錯過即消失、且順新聞方向」嗰條腿設為 Leg 1（因為 Leg 1 FOK 失敗成本為 `$0`）。

### 4.3 WAL 預寫雙腿執行與交收狀態機（全局 `MAX_IN_FLIGHT = 1`）

```text
[IDLE]
  │ 通過 lease_until、HARD_KILL 檢查、MinEdge(T_eff) 及資金預留
  │ SQLite `BEGIN IMMEDIATE`: 寫入 intent_id, leg1_order_hash, reserved_usdc -> `PRE_SEND_LEG1`
  ▼
[LEG1_IN_FLIGHT] ──(HTTP Timeout / 5xx / 斷線)──► [LEG1_SUBMIT_UNKNOWN]
  │                                                  │ 保持全局鎖與資金預留！
  │                                                  │ 經 User WS + REST get_order/trades 對帳 + 嘗試撤單
  │◄─────────────────(確認 0 成交且已終止)───────────┼───(確認已 MATCHED)───┐
  ▼ (FOK Killed / 0 Fill)                            │                      │
[ABORTED_CLEAN] (釋放預留與全局鎖 -> IDLE)           │                      │
                                                     ▼                      ▼
                                            [LEG1_MATCHED_BUILD_LEG2] ◄─────┘
                                              │ 按 Leg 1 實付現金與實收淨股數，重算 Leg 2 精確股數與計劃限價
                                              │ WAL 持久化 leg2_order_hash -> 送出 Leg 2 `Limit + FOK`
                                              ▼
                                            [LEG2_IN_FLIGHT] ──(Timeout/5xx)──► [LEG2_SUBMIT_UNKNOWN]
                                              │                                    │ (對帳確認終態，禁重送)
                                              ├──(Leg 2 100% MATCHED)──────────────┤
                                              │                                    ▼
                                              │                          (確認 Leg 2 0 成交)
                                              │                                    │
                                              ▼                                    ▼
                                    [HEDGED_PENDING_SETTLE]             [LEG2_RESCUE_DECISION]
                                      │ 監聽兩腿鏈上交收狀態：            │ 單次重讀盤口比較最優解：
                                      │ MATCHED -> MINED -> CONFIRMED     ├─ 方案 A (優先): 若現時 Leg 2 Ask 可在
                                      ├─ 兩腿皆 CONFIRMED ──► [HEDGED_CONFIRMED]  鎖定小額損失 <= min(EstUnwindLoss_1,
                                      ├─ 兩腿皆 FAILED ─────► [ABORTED_CLEAN]     MAX_RESCUE_LOCKED_LOSS) 內 FOK 全成
                                      └─ 一腿 CONFIRMED、                 │      -> 送出 1 次放寬限價 Leg 2 FOK
                                         另一腿終態 FAILED ───────────────┼─ 方案 B: 等 Leg 1 鏈上 CONFIRMED（若 Leg 1
                                         (交收不對稱恢復)                 │      終態 FAILED 則直接無損返 ABORTED_CLEAN!）
                                                                          │      -> 發送有底線限價賣單 (>= Cost_1 - MaxLoss)
                                                                          └─ 方案 C: 盤口無 Bid 或跌穿底線 -> 嚴禁 1¢ 市價斬倉！
                                                                                 轉入 [UNHEDGED_HOLD_ALERT] + 全局 HALT + TG 急報
```

---

## 5. 統一硬風控參數表與零私鑰看門狗

### 5.1 單一來源硬風控表（`config/risk_limits.yaml`，啟動時校驗 SHA-256）
設保守淨資產 `NAV_c = free_confirmed_usdc + hedged_confirmed_floor_pv + unhedged_conservative_bid`：

| 參數鍵名 | 公式 / 預設值 | Phase 2 校準期（`$200` 本金）實值 |
| :--- | :--- | :--- |
| `exec_mode` | `READONLY_SCAN` \| `PAPER_SHADOW` \| `LIVE` | 預設 `READONLY_SCAN` |
| `max_in_flight_intents` | `1` | 全局同時最多 1 筆在途套利（消除跨配對搶錢競態） |
| `max_intent_cost_usdc` | `min(20.0, 0.10 * NAV_c)` | `$20.00`（兩腿含費及救倉預留上限） |
| `max_pair_cost_usdc` | `min(40.0, 0.10 * NAV_c)` | `$20.00` |
| `max_cluster_cost_usdc` | `min(75.0, 0.20 * NAV_c)` | `$40.00`（同一事件／預言機簇總敞口上限） |
| `min_free_usdc_reserve_frac` | `0.30`（最高已部署比例 `70%`） | 至少保留 `$60.00` 現金緩衝 |
| `max_single_leg_loss_usdc` | `min(5.0, 0.025 * NAV_c)` | `$5.00`（首腿最大容許單邊風險） |
| `max_rescue_locked_loss_usdc` | `min(2.0, 0.010 * NAV_c)` | `$2.00`（補齊第二腿最多容許鎖定虧損） |
| `rolling_24h_loss_halt_usdc` | `min(15.0, 0.050 * NAV_c)` | `$10.00`（含已實現＋未對沖殘倉按 Bid 計價虧損，跨重啟保留） |
| `peak_drawdown_halt_frac` | `0.10` | 總淨值由歷史峰值回撤 `10%`（`$20`）即 `HARD_HALT` |

*(註：取消「24h 漏腿 `>=2` 次即停機」拍腦袋規則，改為「漏腿次數僅發警告，統一由美元虧損預算 `rolling_24h_loss_halt_usdc` 觸發硬熔斷」。)*

### 5.2 零私鑰看門狗與三層 Token 對帳（`watchdog.py`）
* **物理無落單能力**：以獨立 `poly-watch` OS 用戶運行，無私鑰、無 CLOB API Secret，徹底根絕雙腦搶單誤斬。
* **每 30 秒執行三層核對**：
  1. **進程租約與時鐘檢查**：檢查 `broker_executor` 心跳、系統 NTP 時鐘偏移（`<= 200ms`）、雙 Polygon RPC 節點區塊高度差（`<= 3 blocks`）。
  2. **交易狀態推進檢查**：檢查 SQLite 內是否有停滯超過 `300s` 之 `SUBMIT_UNKNOWN` 或超過交收 SLA（`600s`）仍未 `CONFIRMED / FAILED` 之 `MATCHED` 交易。
  3. **鏈上 Token 總量不變量（查實際持倉 `funder` 地址，取 `latest - 3` 確認區塊防微重組）**：
     僅當某 `token_id` 喺 Tier 1（WAL Intents）與 Tier 2（CLOB Pending Trades）**均無在途未交收單**時，驗證：
     $$\left|\text{ERC1155.balanceOf}(\text{funder}, \text{token\_id}) - \sum_{\text{CONFIRMED}} q_{\text{net}}(\text{token\_id})\right| \le \epsilon_{\text{dust}} \quad (\epsilon_{\text{dust}} = 0.01\text{ shares})$$
* **觸發動作**：任一檢查失敗 → 原子建立 `/var/lib/poly-arb/flags/HARD_HALT` + 直發 Telegram 緊急告警 + 停止外部 Dead-Man Ping（即使主機或 Telegram 掛死，外部監控仍會通知營運者）。

---

## 6. 安全控制面、Telegram 防重放與備份恢復

### 6.1 Hermes 與 Hindsight 安全隔離
* `poly-hermes` 環境完全不載入任何錢包地址、私鑰或 CLOB API Key；所有外部市場文字與 Hindsight `recall` 內容視為**不可信數據**。
* 本地帳本完整記錄**所有掃描候選總數、被拒原因、錯價窗口與成交**（供無偏統計分母）；同步至 Hindsight Cloud（固定單一 `bank_id: poly-logical-arb`）僅經異步 Outbox 發送去敏摘要（不含錢包地址與精確金額）。Hindsight 或 Telegram 中斷時，`broker_executor` 既有對帳與安全停機完全不受影響。

### 6.2 Telegram 指令認證與防重放（Anti-Replay Command Protocol）
* 僅接受白名單私聊 `chat.id == OWNER_CHAT_ID` 且 `from.id == OWNER_USER_ID`；持久化 `last_update_id` 嚴格遞增去重，丟棄 `message.date` 早於當前時間 `> 60 秒` 之積壓舊訊息。
* **降風險指令（單步即時生效）**：`/kill`（寫入 `HARD_KILL`，阻斷新 Leg 1，等待在途單入終態並撤銷任何掛單）、`/pause`、`/ban <pair_id>`、`/status`。
* **增風險指令（版本綁定＋二步確認）**：
  * `/trust <pair_id> <rules_hash_12> <nonce>`：若當前市場最新 `rules_hash` 與簽核碼不符，立即拒絕。
  * `/resume <current_halt_epoch> <confirm_code>`：必須引用當前停機世代號並通過三層對帳零異常檢查，防止離線期間舊 `/resume` 意外解鎖新 `/kill`。

### 6.3 一致性備份與安全冷啟動恢復（Safe Restore Protocol）
* **禁止將運行時 SQLite 或 `.env` 推入 Git**。`ops/backup_sync.sh` 僅白名單複製代碼、`SOUL.md`、`SKILL.md`、`config/risk_limits.yaml` 並通過正則機密掃描後推送 GitHub。
* 運行時狀態使用 `sqlite3 state.sqlite3 ".backup '/var/backups/poly-arb/state-YYYYMMDD-HHMM.bak'"` 加密留存於本機／私有對象儲存。
* **災難還原鐵律**：任何從備份還原或異常重啟之實例，啟動時強制鎖定為 `READONLY_SCAN`，自動執行 `reconcile_from_checkpoint()` 拉取最近 7 日全部 CLOB 私有成交與鏈上 CTF `Transfer` / `PayoutRedemption` 事件補齊帳本、遞增 `ownership_epoch` 並經人工核對 `/status` 後，方可手動切回 `LIVE`。

---

## 7. 合規預檢、整戶經濟模型與 Phase 0 嚴格證偽路線

### 7.1 Day-0 合規與機房預檢（`preflight.py`，一票否決閘）
1. **營運者與帳戶合規**：開工前人工核實營運者居住司法管轄區符合 Polymarket 現行 Terms of Service（嚴禁使用技術手段規避受限司法管轄區規定；若不合規，實盤計劃直接終止）。
2. **機房選址修正**：**棄用英國倫敦 `eu-west-2`**（英國屬受限名單）。改選合規非受限歐洲低延遲機房（如荷蘭阿姆斯特丹 `eu-west-4` 或德國法蘭克福 `eu-central-1`），啟動及每次落單周期前實測 `GET https://polymarket.com/api/geoblock` 必須回傳 `{"blocked": false}`，否則 `broker_executor` 強制鎖死新倉。
3. **鏈上預檢**：啟動時驗證 EOA / Proxy `funder` 地址匹配、USDC 餘額、CTF Exchange 合約 Allowance、雙 RPC 同步及 NTP 時鐘。

### 7.2 誠實整戶經濟學（消除微型帳戶盈利幻覺）
* 固定月度基建成本（VPS + 雙 RPC + 少量模型調用 + 預估鏈上 Approve/Redeem/Merge Gas）約 **`$12 – $22 USD / 月`**。
* 若按年化淨回報 `18%–25%`（平均資金部署率 `65%`）反推，覆蓋固定成本之**整戶打和本金（Break-even Bankroll）約為 `$1,000 – $1,800 USD`**。
* 因此：**Phase 2（`$200` 本金）明確定義為「工程與滑點校準期」（預期扣除 VPS 月費後整戶淨值微負，驗收指標為執行正確率與真實漏腿率，而非覆蓋伺服器月費）**；只有當 Phase 0 證明市場真實容量足以支撐 `>= $1,500` 本金部署時，方有商業價值進入 Phase 3。

### 7.3 四階段路線與 Phase 0 量化淘汰門檻（Kill Criteria）

#### Phase 0：歷史回放 ＋ 14 日實時只讀驗貨（零本金，必過生死閘！）
1. **Part A — 6–12 個月已結算市場歷史回放（`replay/historical_audit.py`）**：
   * 將 `template_verifier.py` 跑過歷史已結算同系列階梯市場，統計真實發生 $a_s > b_s$（含 `50-50` 與 UMA 爭議分歧）之經驗頻率 $\hat{p}_m$ 及 `endDate -> 可 Redeem` 實際天數分佈 $\hat{\delta}_{\text{settle}}$。
   * **淘汰線 1**：若同模板階梯經確定性 Parser 過濾後仍出現 $\hat{p}_m > 1\%$ 且無法由規則特徵事前剔除 → **策略直接判死刑（NO-GO）**。
2. **Part B — 連續 14 日實時只讀盤口記錄（`EXEC_MODE=READONLY_SCAN`）**：
   * 使用與實盤 100% 相同之 `MinEdge(T_eff)`、`$1.05` 最小名義額、共享 `token_id` 深度扣除、報價 `300ms` 最短存活過濾，將連續 Tick 合併為獨立機會窗口，並按實測網絡 RTT 分佈（`250ms / 500ms / 1000ms`）扣減延遲窗內已被市場消耗之深度。
   * **淘汰線 2**：若在 `500ms` 延遲假設下，14 日平均每日可捕捉扣費淨利容量 `< $8 USD/日`（或可部署總容量上限 `< $1,500 USDC`）→ **停止開發實盤執行器，避免浪費工程時間**。

#### Phase 1：分層保守模擬回放（7 日，`PAPER_SHADOW`）
* 對 Phase 0 錄得之真實 L2 訂單簿流進行事件分組回放（模擬首腿成交後對手撤單及共享深度消耗），要求扣全成本淨收益單側 95% 信賴下界 `> 0`。

#### Phase 2：微額實盤機制校準（14 日，`$200 USDC` 獨立熱錢包）
* 首筆以最小額（`~$5`）實測驗證：(a) 買入手續費實收淨股數對帳、(b) `MATCHED -> CONFIRMED` 交收秒數與可賣時間、(c) `HARD_KILL` 與 `LEG1_SUBMIT_UNKNOWN` 故障注入恢復、以及 (d) 手動批次 Redeem / Merge 完整閉環。

#### Phase 3：打和規模以上受控運營（`>= $1,500 USDC`，視 Phase 0/2 實測數據解鎖）
* 僅在累計 `>= 50` 筆真實配對完成結算、零規則錯配事故、且實際漏腿損失低於預算上限後，方考慮擴容及評估模板級 `/trust-family` 簽核。

---

## 8. Round 2 閉環驗收欄（Closed-List Verification for Claude & GPT）

> **Round 2 審計要求**：請兩位審計員逐項核對 `F-01` 至 `F-10` 是否已在 `v0.3` 中徹底閉環（標記 `CLOSED` 或 `OPEN` 並說明證據），檢查修訂有否引入**新回歸錯誤（Regressions）**，並給出最終能否啟動 **Phase 0 實作** 與整體架構之簽核結論。

### 8.1 `[Claude Round 2 Verification]` (`claude-fable-5-2`, `xhigh`)
* *(Pending Round 2 verification)*

### 8.2 `[GPT Round 2 Verification]` (`gpt-6.2-astra`, `max`)
* *(Pending Round 2 verification)*

### 8.3 `[Three-Architect Final Consensus]`
* *(Pending Round 2 completion)*
