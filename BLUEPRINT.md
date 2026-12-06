# Blueprint v0.3.1 — Polymarket Type-A Logical Ladder Arbitrage System (Three-Architect Consensus Spec)

> **Document Status:** `v0.3.1 — Final Consensus Specification (Round 1 + Round 2 Closed)`  
> **Architecture Council:**
> * **Lead Synthesis & Integration:** Antigravity (Gemini 4 Carbon High)
> * **External Auditor A:** Claude Code CLI (`claude-fable-5-2 @ xhigh` — Round 1 + Round 2 Closed-List Audit)
> * **External Auditor B:** OpenAI Codex CLI (`gpt-6.2-astra @ max` — Round 1 + Round 2 Closed-List Audit)
>
> **Audit Trail Archives:**
> * Round 1 Blueprint + Dual Audits: [`audits/BLUEPRINT-v0.2-audited.md`](./audits/BLUEPRINT-v0.2-audited.md) ([`claude_audit.md`](./audits/claude_audit.md), [`codex_audit.md`](./audits/codex_audit.md))
> * Round 2 Pre-Patch Draft + Dual Verifications: [`audits/BLUEPRINT-v0.3-pre-r2.md`](./audits/BLUEPRINT-v0.3-pre-r2.md) ([`claude_r2_audit.md`](./audits/claude_r2_audit.md), [`codex_r2_audit.md`](./audits/codex_r2_audit.md))

---

## 0. 兩輪雙盲審計閉環追蹤總表（Round 1 `F-01..F-10` ＋ Round 2 `R-01..R-08`）

| 缺陷編號 | 來源輪次 | 核心風險摘要 | v0.3.1 最終定稿閉環位置與機制 | 狀態 |
| :--- | :---: | :--- | :--- | :---: |
| **F-01 / F-02** | R1 | 布林真值表漏計 `50-50`（`$0.50`）與獨立 UMA 裁決分歧；`negRisk`/B/C 多腿風險未定價 | **§1.1–§1.3**：砍除 B/C、`negRisk`、Recycler；採用九格及連續派彩向量證明（$a_s \le b_s$），將經驗錯配上界 $p_m$ 納入全分支 NPV 門檻 | `CLOSED` |
| **F-03 / R-01** | R1 + R2 | AI 自動寫白名單風險過高；且 v0.3 把 Telegram 控制網關放喺 `poly-hermes` 令 LLM 進程可偽造 `/trust` 與 `confirm_code` | **§2.1, §3.1, §6.2**：**雙 Bot 物理分離**——`poly-hermes` 僅持唯讀匯報 Bot Token；獨立非 LLM 控制模組（於 `poly-exec` 內）獨享 `TG_OPERATOR_BOT_TOKEN` + TOTP/HMAC 驗證，LLM 零授權路徑 | `CLOSED` |
| **F-04 / R-02** | R1 + R2 | `rules_hash` 混入易變 `tick/fee/uma_status` 導致常規跳檔誤觸隔離；`now_mono` 租約重啟後 fail-open | **§3.2**：拆分為不可變 `rules_hash`、熱更新 `market_params_epoch` 及獨立 `oracle_state`（僅 `DISPUTED`/異常補丁先隔離）；租約綁定 `boot_id` 且啟動強制清零 | `CLOSED` |
| **R-03** | R2 | `SUSPECT_HOLD` 絕對 `$0.03/$0.04` 門檻與 33–50 日 `MinEdge` 相撞封殺正常單，且缺解除指令 | **§3.3, §6.2**：門檻改為相對 `MinEdge(T_rem)` 偏移量；觸發即自動重拉原文與鏈上狀態（無變動則自動半倉放行，有變動則轉 `QUARANTINED` 並支援 `/unhold`）；Scan/Replay/Live 共用 | `CLOSED` |
| **F-05 / F-10** | R1 + R2 | HTTP 超時重送買雙倍首腿；WAL 未明訂 POST 前 `COMMIT`；災難還原固定 7 日缺口且未作廢舊 `trust_epoch`（令 `/ban` 配對復活） | **§4.3, §6.3**：每次 HTTP POST 前強制完成 SQLite `COMMIT`；冷啟動鎖死全部非終態意圖逐個按 `order_hash` 對帳；備份還原由 `checkpoint_cursor` 補齊並**強制遞增 `trust_epoch` 與 `halt_epoch` 作廢舊授權** | `CLOSED` |
| **F-06 / F-07 / R-04** | R1 + R2 | 扣股費後淨股數不足最小賣出量；單腿硬上限可被撤單 Bid 穿透；`Leg1 FAILED + Leg2 CONFIRMED` 反向交收失敗買錯腿 | **§4.1, §4.3, §5.1**：單腿硬上限直接約束首腿最大無保障本金 $C_{1,\max}$；校驗扣費後淨股數仍滿足最小賣出量與 `$1.05`；以對稱 `(held_leg, missing_leg)` 處理交收不對稱，全部救倉單走 WAL + `SUBMIT_UNKNOWN`，`ABORTED_CLEAN` 強制要求雙腿淨持倉皆為 `0` | `CLOSED` |
| **F-08 / R-05** | R1 + R2 | `HARD_HALT` vs `HARD_KILL` 旗標名斷裂變 no-op；缺 OS `flock` 防雙 signer；Redeem/Merge 銷毀未入 Tier-3 公式且預留金重複扣減 NAV | **§2.2, §5.1, §5.2**：`broker_executor` 啟動即持 `flock(LOCK_EX|LOCK_NB)`；統一停機旗標檢查與單一清除入口；Redeem/Merge 全部納為 Broker 內部 WAL Intent，Tier-3 核對完整帶符號淨帳（買−賣−Merge−Redeem） | `CLOSED` |
| **F-09 / R-06 / R-07** | R1 + R2 | `MinEdge` 漏乘賠率比 $\frac{p_{\text{miss}}}{1-p_{\text{miss}}}$ 可放行負 NPV；`p_m` 缺簇級統計上界；`$8/日` 淘汰線同 `$1,500` 本金上限自相矛盾；`cluster_key` 未定義 | **§4.1, §5.1, §7.2, §7.3**：改用精確全分支折現 NPV 公式；凍結 Parser 並以獨立簇 `cluster_key=(series_slug, end_date_utc)` 計算 Clopper–Pearson `UCB95`；新增 Phase 3（`$2,000` 本金）風控欄並對齊打和日收益門檻（`>= $1.50/日`） | `CLOSED` |
| **R-08** | R2 | 靜態盤口超過 `1500ms` 無變動被誤判過期；寫死未驗證之 `eu-west-4` 地區代碼與同步 `geoblock` 延遲 | **§4.1, §7.1**：改用 WS 連線級活性（`PING/PONG <= 2s` + 無序號缺口 + 60s REST 快照校驗）；刪寫死地區名，改由 Day-0 對照官方受限清單實測候選雲端區域並以 60s 背景快取 `geoblock` | `CLOSED` |

---

## 1. v1 MVP 策略邊界與派彩向量數學規範

### 1.1 v1 MVP 嚴格收斂範圍（Scope Lock）
1. **唯一交易結構**：同一官方系列模板、標準 Gnosis CTF 二元條件（`negRisk = false`、`augmentedNegRisk = false`、`outcomeSlotCount = 2`、同一抵押品 `collateralAddress`、無滾球秒級撮合延遲）之 **類型 A 單調包含階梯（`A ⇒ B`，買入 `NO(A)` + `YES(B)`）**。
2. **明確排除項目**：v1 不做類型 B（跨頁雙向等價）、類型 C（N 腿互斥籃子）、任何 `negRisk` 市場、Early-Exit 自動雙腿平倉、Watchdog 自動斬倉、以及隔離倉位自動平倉（v1 隔離退出僅限人工指令）。
3. **唯一市場與簇識別鍵**：
   * `market_uid = (chain_id, collateral_address, ctf_address, exchange_address, condition_id, yes_token_id, no_token_id)`
   * `cluster_key = (normalized_series_slug, resolution_end_utc)`（用於集中度風控與統計獨立簇抽樣，避免按單一 `oracle_address` 將全站誤歸為同一簇）。

### 1.2 九格及連續派彩向量證明
設狀態 $s$ 下二元條件 $M \in \{A, B\}$ 之每股 `YES` 鏈上贖回派彩為 $m_s = w_{\text{YES},M}(s) / (w_{\text{YES},M}(s) + w_{\text{NO},M}(s)) \in [0, 1]$，則每股 `NO` 派彩恆為 $1 - m_s$。持有 $Q_{\text{hedged}}$ 淨股數之 `NO(A)` 與 `YES(B)`，總贖回金額為：
$$R(s) = Q_{\text{hedged}} \cdot (1 - a_s + b_s)$$

| $(a_s, b_s)$ | $b_s = 0$ (`B=NO`) | $b_s = 0.5$ (`B=50-50`) | $b_s = 1$ (`B=YES`) |
| :--- | :---: | :---: | :---: |
| **$a_s = 0$ (`A=NO`)** | `$1.00` (保底) | `$1.50` (超額) | **`$2.00` (Jackpot)** |
| **$a_s = 0.5$ (`A=50-50`)** | **`$0.50` [Mismatch]** | `$1.00` (同步取消保底) | `$1.50` (超額) |
| **$a_s = 1$ (`A=YES`)** | **`$0.00` [Worst Mismatch]** | **`$0.50` [Mismatch]** | `$1.00` (保底) |

* **准入要求**：規則允許狀態集 $\mathcal{S}_{\text{adm}}$（含取消／延期／無效條款）必須逐狀態滿足 $a_s \le b_s$（即 $1 - a_s + b_s \ge \$1.00$）。
* **殘餘錯配尾險 $p_m$**：承認獨立 UMA 裁決或極端規則歧義存在非零機率 $p_m = \mathbb{P}(a_s > b_s) > 0$，保守按最壞格 `$0.00`（損失 100% 投入成本）計入 §4.1 全分支折現公式。

---

## 2. 系統架構、OS 權限邊界與停機鎖協議

### 2.1 三用戶物理隔離與雙 Telegram Bot 分離（徹底封死 `R-01`）

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ OS USER 1: `poly-hermes` (UNTRUSTED ANALYST — ZERO KEYS, ZERO COMMAND AUTH)  │
│  - Hermes `trader` Profile + Hindsight Cloud (`bank_id: poly-logical-arb`)   │
│  - Runs `gamma_crawler.py` -> `template_verifier.py` -> `jev_gate.py`        │
│  - Submits candidate proposals ONLY to `pending_reviews` via narrow IPC      │
│  - Holds ONLY `TG_REPORT_BOT_TOKEN` (one-way informational notifications;    │
│    NEVER receives or routes `/trust`, `/resume`, `/unhold`, or `/kill`)      │
└──────────────────────────────────────┬───────────────────────────────────────┘
                                       │ Proposal IPC (Read/Append Candidate Only)
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ OS USER 2: `poly-exec` (`broker_executor` — SOLE SIGNER, DB OWNER & CTRL)    │
│  - Acquires `flock('/var/lib/poly-arb/signer.lock', LOCK_EX | LOCK_NB)`      │
│    at startup BEFORE loading keys or opening SQLite (fences zombie signers!) │
│  - Holds Polygon Hot Wallet Key, CLOB L2 Creds, `TOTP_SECRET`, and           │
│    dedicated `TG_OPERATOR_BOT_TOKEN` (`chmod 0400`)                          │
│  - Sole Writer to `/var/lib/poly-arb/state.sqlite3` (`WAL`, `FULL` sync)     │
│  - Submodules (`MAX_IN_FLIGHT = 1`):                                         │
│    1. `operator_ctrl_bot`: Authenticates owner `chat_id`/`from_id` + TOTP,   │
│       generates approval cards with raw text diff + broker-minted nonces,    │
│       processes `/kill /pause /resume /trust /unhold /ban /redeem /merge`    │
│    2. `meta_refresher` (Every 60s): Polls Gamma + UMA + `/api/geoblock`,     │
│       updates `rules_hash` / `market_params_epoch` / `oracle_state`, renews  │
│       `(boot_id, lease_until_mono)`                                          │
│    3. `market_ws` & `user_ws`: Live L2 books (PING/PONG + 60s REST checksum) │
│       + Authenticated trade lifecycle (`MATCHED -> MINED -> CONFIRMED`)      │
│    4. `fsm_executor`: Exact Decimal sizing, NPV gate, WAL-first 2-leg FOK,   │
│       symmetric `(held_leg, missing_leg)` rescue, WAL-tracked Merge/Redeem   │
└──────────────────────────────────────┬───────────────────────────────────────┘
                                       │ Read-Only SQLite (`?mode=ro`)
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ OS USER 3: `poly-watch` (`watchdog.py` — KEYLESS HALT-ONLY AUDITOR)          │
│  - Zero private keys, zero CLOB secrets                                      │
│  - Every 30s checks: Executor heartbeat, `user_ws` freshness, NTP skew,      │
│    dual-RPC block height, stuck non-terminal intents, and signed Tier-3      │
│    token balance equation (`buy_net - sell - merge - redeem == chain ± tol`) │
│  - On breach: Creates `/var/lib/poly-arb/flags/HALT_WATCHDOG` + Direct       │
│    out-of-band Alert + Stops External Dead-Man Ping                          │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 2.2 統一停機旗標協議（Unified Halt Flag Contract，封死 `R-05`）
* 目錄 `/var/lib/poly-arb/flags/` 設 sticky 權限 `01770`（群組 `poly-arb`：`poly-watch` 與本機運維 CLI 可建立 `HALT_*` 旗標檔，**僅 `poly-exec` 擁有刪除權**）。
* 定義單一檢查函數 `is_system_halted()`：只要以下任一為真即回傳 `True`：
  1. `/var/lib/poly-arb/flags/` 下存在任何 `HALT_*` 檔案（如 `HALT_WATCHDOG`、`HALT_OPERATOR`、`HALT_CLI`）；
  2. SQLite `system_control.state != 'ACTIVE'`；
  3. 最近一次 `geoblock` 快取狀態 `!= False` 或超過 `120s` 未刷新。
* **停機語義**：`broker_executor` 喺每次事件循環及每次送出新首腿前必驗 `is_system_halted()`。首次偵測外部 `HALT_*` 檔案時，立即原子持久化 `system_control.state = 'HALTED'` 並遞增 `halt_epoch += 1`。停機期間**禁止任何新首腿開倉**，但**保持 `user_ws`、對帳、撤銷掛單及已在途意圖之安全收尾運作**。唯一解除途徑為營運者經 `TG_OPERATOR_BOT_TOKEN` 發送 `/resume <current_halt_epoch> <totp_code>` 且當下三層對帳零異常，由 `broker_executor` 清除旗標並記錄審計日誌。

---

## 3. Slow Plane 規格：確定性模板解析與三層元數據監控

### 3.1 四階段准入流水線
1. **Stage 1（結構硬濾）**：`active=true`、`closed=false`、`acceptingOrders=true`、`negRisk=false`、`augmentedNegRisk=false`、非滾球延遲盤、同 `collateralAddress`。
2. **Stage 2（`template_verifier.py` 確定性語法樹硬閘）**：
   * 由 `description` 原文強制抽取非空數據源、交易對、K 線／價格欄位、比較運算符、UTC 起止時間窗及 `50-50`/取消條款。
   * 遮罩移除 `strike` 數值後，A 與 B 之正規化 `description` 必須**逐字 100% 一致**。
   * 嚴格驗證單調蘊含方向（如同一觀察窗 `High >= K_A` 蘊含 `High >= K_B` 當且僅當 $K_A > K_B$；嚴格拒絕點相等 `== K` 或互斥桶）。
3. **Stage 3（`jev` + Hermes 反證否決閘）**：僅具 `REJECT` 否決權；通過者寫入 `pending_reviews` 等待人工簽核。
4. **Stage 4（`operator_ctrl_bot` 原文 Diff 人工簽核）**：由 `poly-exec` 直接讀取資料庫原文產生審批卡（含逐字 Diff、雙方連結、九格派彩表、`rules_hash[:12]` 與一次性 `nonce`），營運者回覆 `/trust <pair_id> <rules_hash_12> <nonce> <totp>` 方寫入 `pair_authorizations`（綁定當前 `trust_epoch`）。

### 3.2 三層元數據分離與 `boot_id` 租約（封死 `R-02`）
`meta_refresher` 每 60 秒輪詢 Gamma API 與鏈上 UMA Adapter，將欄位嚴格拆成三層處理：
1. **不可變規則層 `rules_hash`**：正規化鍵排序 JSON SHA-256，僅涵蓋語義不可變欄位：`question`, `description_norm`, `extracted_oracle_source`, `end_date_iso`, `condition_id`, `yes_token_id`, `no_token_id`, `neg_risk`。**任何 1 byte 變更 → 立即將相關配對轉為 `QUARANTINED` 並作廢授權**。
2. **熱更新交易參數層 `market_params_epoch`**：涵蓋 `minimum_tick_size`、`minimum_order_size`、`fee_rate_bps`（同時由 `market_ws` 實時更新）。**變更時熱更新本地定價格點，不觸發隔離**。
3. **預言機狀態層 `oracle_state`**：涵蓋 `UNRESOLVED | PROPOSED | DISPUTED | RESOLVED` 及鏈上 `ancillaryData`。
   * 若觸碰型市場中 `B` 正常無爭議提前結算為 `YES`（`RESOLVED, b=1`）且無 `DISPUTED`：屬預期內健康狀態，停止該配對新開倉，等待贖回 `YES(B)` 並保留 `NO(A)` 至到期。
   * **僅當任一腿進入 `DISPUTED`、出現非預期 `ancillaryData` 補丁、或 `A` 先於 `B` 異常提議 `YES` 時 → 立即轉入 `QUARANTINED` 並發最高優警報**。
4. **防重啟失效租約**：每次 60s 刷新成功後寫入 `(lease_boot_id = current_os_boot_id, lease_until_mono = now_mono + 180s, last_verified_mono = now_mono)`。進程啟動時強制將所有租約清零；送出新首腿前要求 `lease_boot_id == current_os_boot_id` 且 `now_mono - last_verified_mono <= 90s`（若上一次 60s 刷新失敗即停止開新倉，不留 180s 盲衝窗口）。

### 3.3 相對門檻 `SUSPECT_HOLD` 異常價差熔斷（封死 `R-03`）
為避免絕對金額門檻與長天期 `MinEdge(T_rem)` 相撞，異常價差檢測統一錨定於當前配對之動態門檻 $\text{MinEdge}(T_{\text{rem}})$（Scan / Replay / Live 共用）：
* **觸發條件**：
  1. 單位淨毛利 `1.00 - c_max` 在 `< 5 秒` 內由無套利區急跳超過 $\text{MinEdge}(T_{\text{rem}}) + \$0.05$；**或**
  2. 單位淨毛利超過 $\text{MinEdge}(T_{\text{rem}}) + \$0.03$ 且雙邊可成交深度 `>= $200` 持續超過 `30 秒` 未被市場消化。
* **自動處置閉環**：觸發後配對即時進入 `SUSPECT_HOLD` 暫停落單，並立即觸發一次強制 Gamma + 鏈上 UMA 核驗：
  * 若核驗失敗或發現 `rules_hash` / `oracle_state` 異常 → 升級為 `QUARANTINED`；
  * 若確認條款與鏈上狀態 100% 正常 → 自動解除 `SUSPECT_HOLD`，但在接下來 10 分鐘內將該配對單筆上限減半（防範未知場外資訊逆向選擇）；若同一配對 1 小時內重複觸發 3 次則鎖定等待人工 `/unhold <pair_id> <rules_hash_12> <totp>`。
* **v1 隔離倉位退出政策**：已持倉配對若進入 `QUARANTINED`，v1 **一律禁止自動平倉**，僅計算實時雙邊可成交 Bid 淨值推送至 Telegram，由營運者人工評估處置（參數 `max_quarantine_exit_loss_usdc` 列於 §5.1 作告警基準）。

---

## 4. Fast Plane 規格：全分支折現定價、整數配平與對稱恢復狀態機

### 4.1 連線活性、扣費後可售校驗與全分支 NPV 硬閘（封死 `F-06, R-06, R-08`）

1. **事件驅動訂單簿活性檢查（修正靜態盤口誤判）**：
   * 廢除「1500ms 無變動即過期」規則；改為要求：(a) `market_ws` 應用層 `PING/PONG` RTT `<= 2000ms` 且最近 `15s` 內連線存活；(b) 自上次完整 REST `/book` 快照同步後無序號斷層；(c) 每 `60s` 背景拉取 REST `/book` 校驗本地簿 Top-5 檔位一致（不一致即凍結該資產重同步）；(d) 觸發檔位已在本地簿穩定存活 `>= 300ms`（防閃現誘餌單）。
   * 按 `token_id` 實時扣減本機在途預留深度，防止相鄰階梯重複計算共享深度。
2. **扣費後淨股數與「可合法賣回」最小股數校驗**：
   * 一律採用 `OrderArgs` 限價單 + `OrderType.FOK`，以微單位整數／`Decimal` 對齊實時 `tick_i`。
   * 設買入毛股數 $(Q_1, Q_2)$ 對應最差限價 $(P_{1,\text{lim}}, P_{2,\text{lim}})$ 下之扣費後保證實收淨股數為 $(q_1^{\text{net}}, q_2^{\text{net}})$，有效配對股數 $Q_{\text{hedged}} = \min(q_1^{\text{net}}, q_2^{\text{net}})$，最壞簽單總現金支出（含現金費與預估 Gas）為 $C_{\max} = C_{1,\max} + C_{2,\max} + G_{\text{est}}$，單位最壞成本 $c_{\max} = C_{\max} / Q_{\text{hedged}}$。
   * **雙向合法單量硬約束**：不僅買入毛股數 $Q_i$ 須滿足最小單量與 `$1.05` 名義額，**扣費後實收淨股數 $q_i^{\text{net}}$ 按保守賣出底價亦必須滿足可售最小股數 `q_i^net >= min_order_size_i`（若擬走賣出救倉則另須 `q_i^net * P_unwind_floor >= $1.05`）**；同時單腿最壞全額無保障成本須受 §5.1 `max_single_leg_cost_usdc` 硬約束（防止等待交收期間 Bid 完全消失造成超額損失！）。
3. **全分支折現正期望淨現值（Full-Branch Discounted NPV Gate）**：
   設決策當下距較晚結算腿之剩餘天數 $T_{\text{rem}} = \max\!\big(0, (T_{\text{end},\max} - t_{\text{now}})/86400\big) + \delta_{\text{settle}}$，折現因子 $D = (1 + h)^{T_{\text{rem}}/365}$（預設年化門檻 $h = 0.25$），簇級錯配率上界 $p_m \ge 0.005$，首腿成交後第二腿漏腿條件機率 $p_{\text{miss}} \in [0, 1)$，漏腿時按實時盤口估算之每股預期救倉淨損 $\ell_{\text{miss}}$，絕對最低價差底線 $e_{\text{abs}} = \$0.020$。
   對選定順序 $(i \to j)$，**硬入場條件**為首腿成交後之全分支折現期望 NPV 嚴格大於零且滿足最低毛利底線：
   $$\text{NPV}_{\text{unit}}(i \to j) = (1 - p_{\text{miss}})\left(\frac{1 - p_m}{D} - c_{\max}\right) - p_{\text{miss}} \cdot \ell_{\text{miss}} > 0$$
   等價於單位最壞成本上限（含賠率比懲罰項 $\frac{p_{\text{miss}}}{1 - p_{\text{miss}}}\ell_{\text{miss}}$）：
   $$1.00 - c_{\max} \ge \text{MinEdge}(T_{\text{rem}}, p_{\text{miss}}, \ell_{\text{miss}}) \equiv \max\!\left(e_{\text{abs}},\; 1 - \frac{1 - p_m}{(1 + h)^{T_{\text{rem}}/365}} + \frac{p_{\text{miss}}}{1 - p_{\text{miss}}} \cdot \ell_{\text{miss}}\right)$$
   若兩個順序 $(1 \to 2)$ 與 $(2 \to 1)$ 皆滿足硬上限與正 NPV，選取 $\mathbb{E}[\text{Total Dollar NPV}] = p_i \cdot Q_{\text{hedged}} \cdot \text{NPV}_{\text{unit}}(i \to j)$ 較高且首腿最壞全額成本 $C_{i,\max} \le \text{max\_single\_leg\_cost\_usdc}$ 之順序作為首腿。

### 4.2 WAL-First 雙腿執行與「對稱缺腿恢復」狀態機（封死 `F-05, F-07, R-04`）

**鐵律**：任何一筆訂單（含 Leg 1、Leg 2、補腿 Rescue FOK、有底線平倉 Unwind FOK/IOC、以及批次 Merge/Redeem）在發送網路請求前，必須先在 SQLite 完成 `BEGIN IMMEDIATE ... COMMIT` 持久化 `order_hash` 與預留額；且進入 `ABORTED_CLEAN` 之唯一合法條件為**兩腿已確認鏈上淨持倉與在途未決單皆嚴格為 `0`**。

```text
[IDLE]
  │ 通過 !is_system_halted()、boot_id 租約、單腿成本上限與全分支正 NPV 硬閘
  │ SQLite COMMIT: intent_id, leg1_order_hash, reserved_usdc -> `PRE_SEND_LEG1`
  ▼
[LEG1_IN_FLIGHT] ──(Timeout / 5xx / 斷線)──► [LEG1_SUBMIT_UNKNOWN]
  │                                            │ (User WS + REST get_order/trades 持續對帳 + 撤單確認)
  ├──(確認 0 成交且訂單已終止)◄─────────────────┤
  │        └──► [ABORTED_CLEAN] (兩腿持倉=0，釋放預留 -> IDLE)
  │
  └──(確認 Leg 1 已 MATCHED)◄──────────────────┘
           ▼
    [LEG2_PRE_SEND] (按 Leg 1 實付金額與淨股數，SQLite COMMIT leg2_order_hash)
           │
           ▼
    [LEG2_IN_FLIGHT] ──(Timeout / 5xx / 斷線)──► [LEG2_SUBMIT_UNKNOWN] (同上對帳至終態)
           │                                       │
           ├──(確認兩腿皆已 MATCHED)◄──────────────┤
           │        ▼                              │
           │ [HEDGED_PENDING_SETTLE]               │ (確認 Leg 2 為 0 成交)
           │   ├─ 兩腿皆鏈上 CONFIRMED ──► [HEDGED_CONFIRMED] (釋放 in_flight 鎖)
           │   ├─ 兩腿皆鏈上 FAILED ─────► [ABORTED_CLEAN] (雙腿淨倉=0)
           │   └─ 一腿 CONFIRMED、另一腿終態 FAILED ──┐
           │                                          ▼
           └──────────────────────────────────► [ASYMMETRIC_RESCUE_LOOP]
                                                  │ 動態識別 `held_leg` (已 MATCHED/CONFIRMED)
                                                  │ 與 `missing_leg` (0 成交或終態 FAILED)：
                                                  │ (每次只准 1 張修正單在途，一律先 WAL COMMIT + UNKNOWN 對帳)
                                                  │
                                                  ├─ 1. 若 `held_leg` 最終鏈上 FAILED (雙腿實倉=0)：
                                                  │      ──► [ABORTED_CLEAN]
                                                  │
                                                  ├─ 2. 優先補齊 `missing_leg` (可在等待 `held_leg` 上鏈期間執行):
                                                  │      若實時 `missing_leg` Ask 可在鎖定損失
                                                  │      `<= max_rescue_locked_loss_usdc` 內 FOK 全成：
                                                  │      ──► WAL COMMIT -> 送出 `missing_leg` Rescue FOK
                                                  │          (成功則轉入 [HEDGED_PENDING_SETTLE])
                                                  │
                                                  ├─ 3. 若無法低損補腿，且 `held_leg` 已鏈上 `CONFIRMED` 可售：
                                                  │      若 `held_leg` 實時可成交 Bid 滿足賣出最小單額且虧損
                                                  │      `<= max_unwind_realized_loss_usdc`：
                                                  │      ──► WAL COMMIT -> 送出有底線 `Limit + FOK` 賣單平倉
                                                  │          (成交且確認後 -> [UNWOUND_CLOSED])
                                                  │
                                                  └─ 4. 若逾時 (120s) 仍無法補腿且 Bid 跌穿底線／不足最小單額：
                                                         嚴禁無底線賤賣！由於首腿投入已受 `max_single_leg_cost_usdc`
                                                         封頂，轉入 [UNHEDGED_BOUNDED_HOLD] -> 寫入 HALT 旗標 + TG 急報
```

---

## 5. 統一硬風控參數表與三層對帳公式

### 5.1 單一來源硬風控表（`config/risk_limits.yaml`，含 Phase 2 校準期與 Phase 3 運營期）
設無重複扣減之保守總淨值：
`NAV_c = free_unreserved_usdc + reserved_unspent_usdc + hedged_confirmed_pv + pending_settle_floor_value + unhedged_conservative_bid`

| 參數鍵名 | 通用計算公式 | Phase 2 校準期 (`NAV=$200`) | Phase 3 打和運營期 (`NAV=$2,000`) |
| :--- | :--- | :---: | :---: |
| `max_in_flight_intents` | `1` | `1` | `1` |
| `max_deployed_frac` | `0.70`（保留 `30%` 現金緩衝） | 最高部署 `$140`（留 `$60`） | 最高部署 `$1,400`（留 `$600`） |
| `max_intent_cost_usdc` | `min(80.0, 0.10 * NAV_c)` | `$20.00` | `$80.00` |
| `max_single_leg_cost_usdc` | `min(45.0, 0.06 * NAV_c)` | **`$12.00`**（首腿無保障全額上限） | **`$45.00`** |
| `max_pair_cost_usdc` | `min(120.0, 0.10 * NAV_c)` | `$20.00` | `$120.00` |
| `max_cluster_cost_usdc` | `min(250.0, 0.15 * NAV_c)` | `$30.00` | `$250.00`（單個 `cluster_key` 上限） |
| `max_rescue_locked_loss_usdc` | `min(4.0, 0.010 * NAV_c)` | `$2.00` | `$4.00` |
| `max_unwind_realized_loss_usdc`| `min(10.0, 0.025 * NAV_c)` | `$5.00` | `$10.00` |
| `max_quarantine_exit_loss_usdc`| `min(12.0, 0.030 * NAV_c)` | `$6.00`（人工處置參考線） | `$12.00` |
| `rolling_24h_loss_halt_usdc` | `min(40.0, 0.050 * NAV_c)` | `$10.00` | `$40.00` |
| `peak_drawdown_halt_frac` | `0.08` | 回撤 `8%`（`$16`）停機 | 回撤 `8%`（`$160`）停機 |

### 5.2 包含 Merge / Redeem 銷毀之三層 Token 淨帳不變量（封死 `R-05`）
所有同 `conditionId` 完整 YES+NO 之批次 `mergePositions` 與到期 `redeemPositions` 必須統一由 `broker_executor` 以 WAL Intent 發起並記錄鏈上確認回執（禁止外部腳本私自簽發鏈上交易）。

`watchdog.py` 每 30 秒讀取唯讀 SQLite（檢查 `user_ws_heartbeat_ts` 未逾時 `<= 45s`）與雙 RPC 節點同一已確認區塊高度 $B_{\text{conf}} = B_{\text{head}} - 3$：
當某 `token_id` 無未決之 WAL Intent 及無 `MATCHED / MINED / RETRYING` 在途交易時，必須滿足帶符號精確守恆式：
$$\left|\text{ERC1155.balanceOf}_{B_{\text{conf}}}(\text{funder}, t) - \left(Q_{\text{init}}(t) + \sum_{B \le B_{\text{conf}}} q_{\text{buy,net}}^{\text{CONF}}(t) - \sum_{B \le B_{\text{conf}}} q_{\text{sell}}^{\text{CONF}}(t) - \sum_{B \le B_{\text{conf}}} q_{\text{merge}}^{\text{CONF}}(t) - \sum_{B \le B_{\text{conf}}} q_{\text{redeem}}^{\text{CONF}}(t)\right)\right| \le 0.01\text{ shares}$$
違反即刻建立 `/var/lib/poly-arb/flags/HALT_WATCHDOG` 並發送獨立告警。

---

## 6. 控制指令防偽與災難還原協議

### 6.1 營運者專屬控制指令集（由 `poly-exec` 內 `operator_ctrl_bot` 直接處理）
* 驗證 `chat.id == OWNER_CHAT_ID`、`from.id == OWNER_USER_ID`、`update_id > last_update_id`、`now - msg.date <= 60s`。
* **即時安全指令（免 TOTP）**：`/kill`（寫入 `HALT_OPERATOR`）、`/pause`、`/ban <pair_id>`、`/status`。
* **高權限指令（強制驗證 6 位硬件／App TOTP 動態碼）**：
  * `/trust <pair_id> <rules_hash_12> <nonce> <totp>`
  * `/unhold <pair_id> <rules_hash_12> <totp>`
  * `/resume <current_halt_epoch> <totp>`
  * `/redeem-batch <totp>` 與 `/merge-batch <totp>`（由 `broker_executor` 內部安全執行鏈上贖回／合併）。

### 6.2 冷啟動與災難備份還原鐵律（封死 `F-10`）
1. **每次正常或崩潰重啟**：`broker_executor` 取得 `signer.lock` 後，在開放新交易前，必須先鎖定全部非終態 `execution_intents`（`PRE_SEND_*`, `*_IN_FLIGHT`, `*_SUBMIT_UNKNOWN`, `HEDGED_PENDING_SETTLE`），逐筆按持久化 `order_hash` 向 CLOB REST 與鏈上日誌核實最終狀態，確保無懸空訂單後才進入主循環。
2. **從歷史備份檔（`.bak`）災難還原**：
   * 還原啟動時強制寫入 `HALT_RESTORE` 鎖死在只讀對帳模式；
   * 從備份內記錄之精確游標 `(checkpoint_trade_ts, checkpoint_block_number)`（而非固定 7 日！）向後完整回補全部 CLOB 私有成交與鏈上 ERC-1155 / CTF 事件至最新確認區塊；
   * **強制遞增 `trust_epoch += 1` 與 `halt_epoch += 1`，一鍵作廢備份檔內所有舊 `/trust` 配對授權與舊 nonce**（徹底杜絕備份後曾被 `/ban` 或 `QUARANTINED` 之配對借屍還魂），必須由營運者核對 `/status` 後重新簽核方可恢復交易。

---

## 7. Day-0 合規預檢、整戶打和經濟學與 Phase 0 統計證偽閘門

### 7.1 Day-0 合規與雲端區域實測選址（封死 `R-08`）
1. **司法管轄區合規硬閘**：動工前核實營運者居住地與帳戶符合 Polymarket 官方現行 Terms of Service 及地區規定；若屬受限司法管轄區，直接終止實盤計劃。
2. **雲端機房實測選址（不預先寫死未驗證 Region）**：Day-0 對照 Polymarket 官方最新非受限地區清單，在 2–3 個合規候選雲端區域建立測試實例，實測：(a) `GET https://polymarket.com/api/geoblock` 回傳 `{"blocked": false}`；(b) CLOB `/time` 與 WS `PING/PONG` p50/p99 延遲最低者定為最終機房。運行期間由 `meta_refresher` 每 60 秒背景快取 `geoblock` 狀態。

### 7.2 自洽整戶經濟學（對齊總本金 vs 已部署資金分母，封死 `R-07`）
* 固定月度基建總開支 $F_{\text{infra}}$（VPS + 雙 RPC + 少量模型審計 + 鏈上 Gas）約 **`$15 USD / 月`（`$0.50 / 日`）**。
* 設總本金為 $B_{\text{total}}$，最高部署比例上限為 $u_{\max} = 0.70$，平均實際資金利用率為 $\bar{u} \in [0.50, 0.65]$，已部署資金實現年化淨回報率為 $r_{\text{dep}}$：
  * 整戶每日毛收益為 $B_{\text{total}} \cdot \bar{u} \cdot r_{\text{dep}} / 365$。
  * 打和總本金公式為 $B_{\text{breakeven}} = \frac{12 \cdot F_{\text{infra}}}{\bar{u} \cdot r_{\text{dep}}}$：當 $\bar{u}=0.60, r_{\text{dep}}=25\%$ 時，**打和總本金為 `$1,200 USDC`**。
  * 在 **Phase 3 目標總本金 $B_{\text{total}} = \$2,000\text{ USDC}$**（最多部署 `$1,400`，設 $\bar{u}=0.60$ 即平均部署 `$1,200`）且 $r_{\text{dep}} = 30\%$ 時，整戶預期日均套利淨毛利約 **`$0.99 / 日`（約 `$30 / 月`，覆蓋 2 倍基建月費，整戶扣費後淨年化約 `9%`；若命中少量 `$2` Jackpot 則為額外正偏度超額收益）**。

### 7.3 Phase 0 嚴格統計證偽規範（凍結規則 ＋ 簇級信賴上界 ＋ 模擬帳戶回放，封死 `R-06, R-07`）

開寫任何落單代碼前，必須通過以下兩項零本金實測：

#### Gate 0A — 凍結 Parser 之歷史已結算市場簇級回放
1. **防過擬合凍結**：在跑歷史數據前先計算並鎖定 `template_verifier.py` 之 SHA-256；若根據回放錯誤修改解析規則，必須在**時間切分之樣本外測試集（Temporal Holdout Split）**重新驗證，禁止於同一批數據事後打補丁自欺欺人。
2. **獨立簇統計（Clopper–Pearson 單側 95% 上界）**：以 `cluster_key = (normalized_series_slug, resolution_end_utc)` 為獨立樣本單位（將未結算爭議單保守視作最壞錯配做敏感度測試），設獨立簇數為 $N_c$、發生 $a_s > b_s$ 之錯配簇數為 $k$：
   * 若 $N_c < 50$：判定為 **`INCONCLUSIVE`（歷史樣本不足）**，擴大歷史回溯窗口或維持最高保守先驗；
   * 計算單側 95% Clopper–Pearson 信賴上界 $\text{UCB}_{95}(k, N_c)$，並將實盤公式中之錯配率定為 $p_m = \max(0.005,\; \text{UCB}_{95})$；
   * **淘汰線 1**：若樣本外 $k \ge 1$ 導致 $p_m > 0.025$（即單靠錯配尾險已吞噬常規套利空間）→ **NO-GO**。

#### Gate 0B — 連續 14 日全狀態模擬 `$2,000` 帳戶實時只讀回放
1. 在目標合規機房連續 14 日錄製完整 L2 訂單簿流與規則快照，直接以 **Phase 3（`$2,000` 總本金、§5.1 全套 `pair/cluster` 上限、`MAX_IN_FLIGHT=1`、`SUSPECT_HOLD` 閘門、共享 `token_id` 深度扣減、資金鎖定至真實 `T_rem` 結算日）** 進行逐時資金佔用模擬。
2. 由於只讀期無真實落單，對漏腿參數採用三檔保守先驗網格進行敏感度輸出：
   * 基準檔：$(p_{\text{miss}} = 0.15,\; \ell_{\text{miss}} = \$0.03)$
   * 壓力檔：$(p_{\text{miss}} = 0.30,\; \ell_{\text{miss}} = \$0.05)$
   * 延遲扣減：假設本機實測 RTT + `300ms` 內盤口已消失之深度全部由競爭對手優先成交。
3. **淘汰線 2（與 §5.1 及 §7.2 數學完全自洽）**：若 `$2,000` 模擬帳戶在「基準檔先驗 + 實測延遲扣減」下，折算日均扣交易費淨套利收益 **`< $1.00 USD / 日`**（即年化不足以產生扣除 `$0.50/日` 基建費後之合理淨回報）→ **直接終止項目或轉戰其他策略，絕不盲目開發實盤執行器**。

---

## 8. 三位架構師最終簽核紀錄（Round 2 Closure Summary）

1. **Claude (`claude-fable-5-2 @ xhigh`) Round 2 結論**：確認核心九格派彩數學、`MinEdge` 折現算例、`$1.05` 最小名義額配平及風控表數字全部復算吻合（原 `F-01, F-02, F-04, F-05, F-06, F-07` 主體閉環）；所提出之 8 項條文級修補（`R-01` 雙 Bot 隔離、`R-02` 三層 Hash 與 `boot_id`、`R-03` 相對 `SUSPECT_HOLD`、`R-04` 對稱缺腿恢復、`R-05` 統一停機旗標與 Merge/Redeem 淨帳、`R-06/07` 簇級 `UCB95` 與 `$2,000` 模擬容量門檻、`R-08` WS 連線活性與合規機房實測）已全數納入本 `v0.3.1` 正文。
2. **OpenAI Codex (`gpt-6.2-astra @ max`) Round 2 結論**：確認 `F-01..F-03` 閉環，並貢獻關鍵之全分支賠率比折現修正 $\frac{p_{\text{miss}}}{1-p_{\text{miss}}}\ell_{\text{miss}}$、扣買入股費後最小可售股數檢查、單腿全額無保障成本硬上限 `max_single_leg_cost_usdc`、OS `flock` 簽名進程鎖、以及災難還原強制遞增 `trust_epoch` 作廢舊授權；以上全數已寫入本 `v0.3.1` 規範。
3. **最終共識行動（Next Immediate Step）**：架構規格已達生產級自洽標準，**獲准正式進入 Day-0 合規檢查與 Phase 0（歷史簇級回放 `historical_audit.py` ＋ 14 日只讀盤口記錄器）實作**。
