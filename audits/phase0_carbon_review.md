# Phase 0 第二輪獨立對抗式程式碼審計報告（Round-2 Carbon Adversarial Audit）

- **審計角色**：`review-carbon`（`gemini-4-carbon-high`，獨立唯讀對抗式審計）
- **審計範圍**：`BLUEPRINT.md`（v0.3.1）、第一輪雙盲審計（`audits/phase0_claude_review.md`、`audits/phase0_codex_review.md`）、`pyproject.toml`、`config/risk_limits.yaml`、`config/parser_freeze.json`、`src/poly_arb/**`（全數 17 個模組）、`tests/**`（全數 5 個測試檔），以及真實快取／煙霧樣本（`data/cache/closed_crypto_400.jsonl`、`data/recordings_smoke/stream_2026-12-06.jsonl.gz`、`data/reports/gate0a_crypto_400_r2.json`）。
- **實測驗證指令與退出碼**：
  1. `.venv/bin/pytest -v` → **`46 passed in 5.29s`（Exit Code `0`）**
  2. `.venv/bin/poly-freeze-parser --verify` → **`OK: parser dependency set matches frozen SHA-256 a8b2f1d4c5f1745e475acb5ead91456caf432e82460d7043b80eb4768fee37a3`（Exit Code `0`）**
  3. 全程嚴格唯讀：未修改任何專案程式碼、設定或測試檔，所有反例皆以記憶體內 Python PoC 實測重現。

---

## 第一節：第一輪缺陷閉環核查矩陣（Round-1 Defect Closure Matrix）

分類標準：
- **`CLOSED`**：根因與邊界條件皆已在程式碼層完整封死，並經對抗測試確認無殘留繞過路徑。
- **`PARTIAL`**：已修復第一輪點名之字面反例，但同機制仍存在可重現之繞過漏洞、嚴重誤殺副作用，或因上下游模組未打通而在真實資料路徑失效。
- **`OPEN`**：尚未處理（或屬規格層未決衝突）。

### 1.1 Claude 第一輪審計追蹤表（`B-1..B-4`, `H-1..H-12` 及關鍵 `M/LOW`）

| 編號 | 原始風險摘要 | 狀態 | 精確程式碼證據（`file:line`）與判定依據 |
| :--- | :--- | :---: | :--- |
| **B-1** | Stage 2 不強制起始窗，可放行異窗 pair | **`PARTIAL`** | 已移除死碼並新增 `_extract_observation_window_utc`（`src/poly_arb/slow/template_verifier.py:355-500`）與預設拒絕 `_MARKET_CREATION_WINDOW_RE`（`:132-141, 581-585`）。**但仍有兩大缺陷**：(1) 未命中黑名單之相對起點（如 `"from the time this market is listed"`）在 `any 1-minute candle` 句型下會誤入 Case 3（`:450-470`），捏造結算前 1 分鐘假窗口 `win_start = win_end - 1m`，繞過 `:783-788` `created_at_iso > win_start` 檢查而放行異步 `$0.00` 配對（見 **R2-B1**）；(2) `:774` 對固定未來窗口強制比較 Gamma 寫庫時間 `start_date_iso` 逐秒相等，於真實 `closed_crypto_400.jsonl` 誤殺 **`48.2%`（3,732 / 7,750）** 合規配對（見 **R2-H1**）。 |
| **B-2** | SHA-256 凍結可輕易繞過且範圍過窄 | **`PARTIAL`** | 已擴展為 6 檔依賴集合雜湊 `FREEZE_DEPENDENCY_FILES`（`template_verifier.py:58-65, 934-950`）、拒絕無 `--refreeze --reason` 覆寫並保留 `freeze_history`（`:981-996`），且 `historical_audit.py:218-229, 330-336` 改為內部強制驗簽（未凍強制標 `DEV_UNFROZEN`）。**殘留缺口**：(1) `get_git_commit()`（`template_verifier.py:952-967`）未檢查 `git status --porcelain`，目前 `src/` 與 `config/` 全數為 untracked（`??`），`config/parser_freeze.json:22` 卻寫入乾淨 commit `1caefdc4...`；(2) `--refreeze` 未強制要求非空 `holdout_cutoff_utc`（`config/parser_freeze.json:23` 現為 `null`）；(3) `config/risk_limits.yaml` 之 `gate0a` 門檻未納入雜湊（見 **R2-H6**）。 |
| **B-3** | REST 校驗用舊快照覆寫較新 WS 簿，凍結空操作且回放忽略 taint | **`PARTIAL`** | 錄製端已用 `delta_seq` 屏障（`src/poly_arb/phase0/book_recorder.py:144, 841-865`）杜絕舊 REST 快照復活已被吃掉之 Ask，並於靜止不一致時發出 `book_taint(from_ts_ms=last_ok_ts_ms)` 與觸發 WS 重訂閱（`:894-923`）。**但有兩處未閉環**：(1) `gate0b_simulator.py:1121-1128` 完全忽略 `book_taint.from_ts_ms`，在 `[last_ok_ts_ms, detect_ts_ms)` 失真窗口內照常成交幽靈單（見 **R2-H4**）；(2) `_rest_checksum_loop` 在單一資產觸發 `_reverify_event` 後執行 `continue`（`book_recorder.py:967`），會重置 60s 計時器並餓死其餘 199 個 token 之例行校驗（見 **R2-H4**）。 |
| **B-4** | 紀錄格式缺單調序號、回填時間戳、缺原文與啟動驗凍 | **`PARTIAL`** | 已實作啟動 `verify_freeze_manifest`（`book_recorder.py:459-469`）、首筆 `session_start`（`:516-529`）、每筆單調 `seq`＋寫入當下 `ts_ms`＋`recv_mono_ns`＋`ws_epoch`（`:350-375`）、完整無截斷 L2 快照（`:233-244, 447`）、`book_delta` 交易所 `exch_ts/book_hash`（`:1054-1075`）及 `meta_snapshot` 完整 `description_a/b` 與原始 UMA 欄位（`:259-322`）。**唯一致命缺口**：市場一旦到期 `closed=True`，即從 `fetch_gamma_events(active=True, closed=False)` 消失，錄製器從不追蹤記錄已關閉配對之最終結算／爭議結果（見 **R2-B2**；另 `session_start` 未含 `ntp_offset`，見 **R2-L2**）。 |
| **H-1** | Gate 0A `k=0, 50<=N_c<119` 誤判 `GO`、缺統一判決與非零退出碼 | **`CLOSED`** | `src/poly_arb/stats.py:126` 對所有 `k` 嚴格執行未捨入 `p_m_exact > max_pm_go -> NO-GO`（`k=0` 須 `N_c >= 119` 方為 `GO`）；`src/poly_arb/phase0/historical_audit.py:244, 330-346, 514` 記錄 `input_dataset_sha256`、支援 `--min-age-days`、輸出單一權威 `final_verdict` 並於非 `GO` 回傳退出碼 `2`。實測 `gate0a_crypto_400_r2.json`（`N_c=50, k=0 -> p_m=0.058156`）已正確判為 **`NO-GO`**。 |
| **H-2** | 空 Bid 簿或零格點底價繞過可賣性檢查 | **`CLOSED`** | `src/poly_arb/pricing.py:380-381` 在 `_is_unwind_sellable` 明確拒絕 `quote.unwind_floor_price <= ZERO`（含空 Bid 簿及 `0.01 * 0.95` 向下取整為 `0`）。註：本輪另發現「`0.01` 股 `0ms` 閃現碎股 Bid 繞過整筆平倉深度與穩定度檢查」之新漏洞，單列於 **R2-H2**。 |
| **H-3** | `apply_snapshot` 之 `first_seen` 比較方向反轉（`>=`） | **`CLOSED`** | `src/poly_arb/phase0/book_recorder.py:164, 174` 已修正為 `lv.size <= prev[0]`，與 `apply_level_delta`（`:207`）一致；數量放大一律重置 `first_seen = now_ts_ms`。 |
| **H-4** | `SUSPECT_HOLD` 在模擬器同一 tick 立即解除並半倉成交 | **`PARTIAL`** | `src/poly_arb/phase0/gate0b_simulator.py:860-871, 1229-1250` 已禁止觸發當 tick 解除，改為停泊於 `pending_verify` 等待後續 `meta_snapshot` 核對 `rules_hash` 與 `oracle_clean`。**但 `:1230` 僅檢查寫入時間 `ts_ms > trig_ms`，未檢查 `data["request_start_ts_ms"] >= trig_ms`**，若觸發前已在途之 Gamma 輪詢於觸發後寫入，會以舊快照提前放行（見 **R2-M1**）。 |
| **H-5** | 共享 token 消耗深度被無關 delta 重置導致重複買入 | **`CLOSED`** | `src/poly_arb/phase0/gate0b_simulator.py:448, 1305-1315, 1341-1352` 改按 `(token_id, price)` 追蹤 `consumed_ask_depth`，Bid 更新完全不觸碰，相同快照亦取 `min(consumed, min(prev_sz, new_sz))` 保守維持扣減。 |
| **H-6** | `MAX_IN_FLIGHT=1` 釋放時點過早（`200ms`） | **`CLOSED`** | `config/risk_limits.yaml:91` 與 `gate0b_simulator.py:547, 730-733, 1035-1037` 已預設鎖定 `confirm_latency_s = 30.0`（`30,000ms`），並排程虛擬解鎖喚醒事件。 |
| **H-7** | 延遲競爭扣減用單筆 WS RTT 且雙腿共用同一窗口 | **`CLOSED`** | `gate0b_simulator.py:207-212, 735-739, 880-949` 改取最近 100 筆 WS RTT 之滾動 `p95` 加上 `rest_order_latency_ms`（`150ms`）＋`300ms` 作為首腿窗口，次腿再疊加一輪 `p95_rtt + rest_order_latency_ms`。 |
| **H-8** | 日均收益按存量應計、`p_m` 可低於地板、缺 Gate 0A 前置硬閘 | **`PARTIAL`** | 已實作 `p_m >= p_m_floor` 夾限（`gate0b_simulator.py:429, 1493, 1656`）、非 `GO` 退出碼 `2`（`:1682`）及 `min(pro_rata_accrued_daily, steady_state_daily)`。**但兩處仍可被穿透**：(1) `--gate0a-report` 仍為選填（`:1544, 1642`），省略時默認 `p_m=0.005` 且不驗 Gate 0A 是否 `GO`（見 **R2-H3**）；(2) 未將 `matured_positions` 或 `post_24h_trades_executed` 納入放行條件，首小時短天期殭屍倉位在 `0` 筆結算、`0` 筆首日後交易下仍可拿 `GO`（見 **R2-B2**）。 |
| **H-9** | 模擬器未實作 §3.2 `90s` 租約與 §4.1 活性，且缺失時 fail-open | **`PARTIAL`** | 初始狀態已改為 fail-closed（`geoblock_ok = ws_alive = meta_fresh = False`，`gate0b_simulator.py:457-468`），並檢查 `90s` metadata 租約、`120s` geoblock、`15s` WS PONG 及斷線事件（`:683-697, 1086-1119, 1153-1156`）。**殘留缺口**：(1) 遇到進程重啟事件 `session_start`（`:1072-1073`）未依 §3.2 清零舊租約與本地簿（見 **R2-H3**）；(2) 未對 §4.1(c) `60s` REST `checksum_result` 設租約且忽略 `checksum_error`（見 **R2-H4**）。 |
| **H-10** | §3.2 預言機層 `PROPOSED` 盲窗與 `ancillaryData` 死碼 | **`PARTIAL`** | `metadata.py:146-178` 雖已支援 `proposed_yes_payout` 與 `ancillary_data_*_missing`，但 `gamma_crawler.py:140-232` 仍只讀 Gamma `/events` 欄位；實測 `closed_crypto_400.jsonl`（900 個市場）中 **`ancillary_data_hash` 非空率為 `0 / 900`**，且無 `proposedPrice` 欄位，`_parse_oracle_state`（`:212`）退回讀取盤口成交價 `outcomePrices`，無法偵測場外惡意提議 `YES`（見 **R2-H5**）。 |
| **H-11** | `resolve_verification` 無狀態守衛，可復活 `QUARANTINED` | **`CLOSED`** | `src/poly_arb/suspect_hold.py:102-116, 237-259` 已新增不可逆 `quarantine()`，並在 `resolve_verification` 入口嚴格阻擋所有非 `SUSPECT_HOLD` 狀態及過期 `trigger_seq / verified_at_s`。 |
| **H-12** | 錄製器訂閱集合每輪因順序抖動觸發全斷線重連 | **`PARTIAL`** | 已改按 `pair_id` 排序截斷（`book_recorder.py:603`）、支援 WS 動態 `subscribe/unsubscribe` 免重連（`:1138-1150`）並於真重連寫入 `ws_gap`（`:1114-1126`）。**殘留問題**：`fetch_gamma_events` 仍按易變 `volume24hr` 取前 200 個事件（`:584`），新配對插入 `pair_id` 字典序前段時會擠掉既有追蹤配對，且 `ws_unsubscribe` 未清理 `_books[tok]` 舊穩定時間（見 **R2-M3**）。 |

**Claude 第一輪 `MEDIUM` / `LOW` 閉環速覽**：
- **`CLOSED`**：`M-1`（`pricing.py:387-459` 市場純參考價差）、`M-2`（`template_verifier.py:618` 拒絕無週期；`pricing.py:652-665` 雙腿對稱單腿上限與賣出扣費可售校驗）、`M-3`（`models.py:89-92` UTC 正規化＋`historical_audit.py:179-197` 獨立日／系列統計）、`M-6`（`pricing.py:382` 納入 `compute_sell_fee_usdc`）、`M-7`（`pricing.py:178-183, 543` 強制 `now_ts_ms` 與拒絕 `first_seen_ts_ms <= 0`）、`M-8`（`book_recorder.py:620-683` 不可變基線與隔離閂鎖）、`M-13`（擴充至 46 個回歸測試含零私鑰靜態掃描）、`LOW`（`stats.py:112` `ROUND_CEILING`、`polymarket_ro.py:82, 87` `max_retries>=1` 與 `trust_env=False`、`book_recorder.py:119-128` 遮罩 `geoblock` IP）。
- **`PARTIAL`**：`M-4`（費率解析已修，但合約位址於真實 Gamma 仍 `0/900` 退回預設 config）、`M-5`（多檔位掃描已修，但低於 `best_swept_ask` 之價格改善仍會低估扣股費，見 **R2-H2**）、`M-9`（覆蓋率與截斷 gzip 恢復已修，但仍全量載入記憶體，見 **R2-L1**）、`M-10`（PONG 逐圈檢查與 `Semaphore(10)` 已修，但 `_reverify_event` `continue` 可餓死例行校驗，見 **R2-H4**）、`M-12`（`samples<=0`、空 token、超時與時鐘偏差已修，惟 `1<=samples<=4` 未攔截，見 **R2-L2**）。
- **`OPEN`（規格層）**：`M-11`（`BLUEPRINT.md:26` 寫 `>= $1.50/日`、`:279` 基準預期 `$0.99/日`、`:298` 與 `risk_limits.yaml:88` 寫 `$1.00/日`，三處數字仍未統一，見 **R2-M5**）。

---

### 1.2 Codex 第一輪審計追蹤表（`B01..B04`, `H01..H21` 及 `M01..M04, L01`）

| 編號 | 原始風險摘要 | 狀態 | 精確程式碼證據（`file:line`）與判定依據 |
| :--- | :--- | :---: | :--- |
| **B01** | Stage 2 未證明單調蘊含，能放行確定性零派彩配對 | **`PARTIAL`** | 已攔截 `is not higher than`、`but no more than`、`capped at`、`unless`（`template_verifier.py:111-129, 569-612`）。**但本輪實測以兩條全新路徑直接擊穿並放行 `$0.00` 派彩配對**：(1) 次段 `Note: ... void and resolves to "No"` 因含 `void`/`50-50` 觸發 `:606-610` 整段豁免，且 `"resolves to"` 單數動詞繞過 `:589` 與 `:278`；(2) 首段 `(?P<wspec>.+?)`（`:198, 208, 220`）為無約束萬用字元，塞入 `"without exceeding the price specified in the title by 300 USDT"` 照樣配對成功（見 **R2-B1**）。 |
| **B02** | 錄製格式不足以完成完整歷史重建 | **`PARTIAL`** | 已保存完整 L2 快照、原始 delta `hash/exch_ts`、單調 `seq/recv_mono_ns/ws_epoch`、`session_start` 版本證據與完整 `description_a/b`（`book_recorder.py:233-375, 516-529, 1004-1093`）。**殘留缺口**：未識別之 WS 事件被靜默丟棄（`:1004-1094`），且到期關閉（`closed=True`）市場不再被輪詢記錄最終結算狀態（見 **R2-B2**）。 |
| **B03** | 將整段未到期收益計入入場當期，錯誤通過 `$1/日` 淘汰線 | **`PARTIAL`** | 4 個月未到期長倉反例已由 `pro_rata_accrued_daily_usdc` 與 `steady_state_daily_usdc` 攔截（`gate0b_simulator.py:1377-1409`）。**但對 `<= 14 日` 短倉仍存在致命漏洞**：當真實錄製流無結算事件（`matured_positions == 0`）時，`overlap_ms / pos_span_ms` 仍計滿 `100%` 預期收益，且未釋放之殭屍倉位將 `u_bar` 虛撐滿 14 日，令 `0` 筆已實現結算（甚至鏈上實際錯配歸零）仍能輸出 **`GO`**（見 **R2-B2**）。 |
| **B04** | 首尾相隔 14 日被當作連續錄製 14 日 | **`PARTIAL`** | `gate0b_simulator.py:652-682, 1536-1567` 已強制核驗連續有效覆蓋率 `>= 0.95` 與最大盲窗 `<= 120s`（16 筆稀疏事件判為 `INSUFFICIENT_COVERAGE`）。小缺口：覆蓋區間未納入 REST `checksum_result` 連續性，且 `session_start` 未截斷崩潰前租約（見 **R2-H3, R2-H4**）。 |
| **H01** | Stage 1 用配置填寫身份，未驗證實際市場結構 | **`PARTIAL`** | 已嚴格檢查所有 `negRisk*` 旗標與布林型別（`gamma_crawler.py:93-124, 341-346, 369-374`），並在 payload 帶有合約欄位時比對 `chain_cfg`（`:411-465`）。**但實測真實 Gamma `/events`（`closed_crypto_400.jsonl`）`contracts_verified_on_payload` 為 `0 / 900`**，全數退回 `chain_cfg` 預設值，未呼叫 CLOB `/markets/{condition_id}` 或鏈上 CTF 核實（見 **R2-H5**）。 |
| **H02** | 全域 strike 遮罩一併刪除非門檻數字（如秒數） | **`CLOSED`** | `template_verifier.py:711-722` 已改為僅遮罩 AST 定位之單一 strike span，完整保留 `"2000 seconds"` vs `"1000 seconds"` 等其他數字。 |
| **H03** | 時間窗僅有字串標籤，未強制抽取準確 UTC 起止時間 | **`PARTIAL`** | 雖已抽取 `(window_start_utc, window_end_utc)`，但 `_extract_observation_window_utc` Case 3（`template_verifier.py:450-470`）把多根 K 線區間盤（如月度盤 `"from Dec 1, 12:00 AM ET to Dec 31, 11:59 PM ET"` 及未識別相對起點盤）誤解析為 1 分鐘單根 K 線窗口，且 `:774` 誤用 `startDate` 造成 48.2% 誤殺（見 **R2-B1, R2-H1**）。 |
| **H04** | 扣股費下界不保守（`rate=0.25, exp=2` 多檔掃描跌破 5 股）且缺費率默認零 | **`PARTIAL`** | 已改用純 `Decimal` 精確次方、缺費率拋 `UnknownFeeScheduleError` fail-closed，並取 `max(per_level_fee, worst_range_fee over [best_swept_ask, p_lim])`（`pricing.py:20-84, 200-238`），封死原三檔反例。**但若市價改善低於 `best_swept_ask`（限價買單合法成交區間為 `[tick, p_lim]`），`exp=1` 或 `exp>1` 實際扣股費仍會高於估計值而令實收淨股數 `< 5.00`**（見 **R2-H2**）。 |
| **H05** | `require_unwind_sellable=True` 時空 Bid 繞過 `$1.05` 檢查 | **`CLOSED`** | `pricing.py:380-381` 已封死空 Bid 與零底價；碎股／閃現 Bid 深度不足問題另列於 **R2-H2**。 |
| **H06** | WS／geoblock 活性檢查在未知狀態下放行 | **`PARTIAL`** | WS PONG、RTT `<=2000ms`、斷線失效與 `geoblock` 已改為 fail-closed（`gate0b_simulator.py:457-469, 683-697, 1086-1119`），惟 `checksum_result` 缺失時仍放行且 `session_start` 未重置活性（見 **R2-H3, R2-H4**）。 |
| **H07** | REST 校驗缺凍結／重同步屏障與回放串接 | **`PARTIAL`** | 錄製器已有 `delta_seq` 屏障與 `Semaphore(10)` 併發（`book_recorder.py:829-944`），但模擬器忽略 `book_taint.from_ts_ms` 與 `checksum_error`，且 `_reverify_event` 可餓死 60s 全量校驗（見 **R2-H4**）。 |
| **H08** | 快照穩定時間判斷方向倒轉 | **`PARTIAL`** | `lv.size <= prev[0]` 與重連重置已修（`book_recorder.py:164, 174, 1117`）；惟動態 `ws_unsubscribe` 後再 `ws_subscribe` 未清除 `_books[tok]` 舊穩定時間（`book_recorder.py:1143-1150`，見 **R2-M3**）。 |
| **H09** | 無關 Bid 更新重設共享 Ask 深度扣減 | **`CLOSED`** | `gate0b_simulator.py:448, 1305-1315, 1341-1352` 已按 `(token_id, price)` 獨立追蹤 Ask 消耗深度並通過雙配對共享 80 股回歸測試。 |
| **H10** | 熱更新 `tick`／最小單量未傳入回放定價 | **`CLOSED`** | `gate0b_simulator.py:451-454, 562-580, 1200-1203, 1255-1267, 1284-1289` 已按因果 `order_idx` 即時套用 `tick_size_change`、`book_snapshot` 與 `meta_snapshot` 之最新參數。 |
| **H11** | §3.2 `boot_id` 租約及 90 秒新鮮度未實作 | **`PARTIAL`** | 已實作 `meta_lease_max_age_s = 90s`（`gate0b_simulator.py:692-693`）與 `session_start.boot_id` 記錄（`book_recorder.py:471, 520`），但模擬器遇到新 `session_start` 未清零舊租約（`gate0b_simulator.py:1072-1073`，見 **R2-H3**）。 |
| **H12** | Oracle 層缺鏈上證據，`PROPOSED` YES 偵測在真實路徑失效 | **`PARTIAL`** | 同 Claude **H-10**：真實 Gamma `/events` 無 `proposedPrice`／`ancillaryData`（`0/900`），且無唯讀鏈上 RPC 查詢 UMA／CTF（見 **R2-H5**）。 |
| **H13** | 市場退出 discovery 後不再監控；停止開倉與初始爭議未攔截 | **`PARTIAL`** | 已建立 `_tracked_baseline_meta` 持久基線、Stage-2 退出追蹤及初始 `DISPUTED/PROPOSED/RESOLVED` 硬閘（`book_recorder.py:619-801`, `gate0b_simulator.py:393-415, 747-760`）。**但當事件跌出 `volume24hr` 前 200 名或 `closed=True` 時**，`book_recorder.py:695-702` 不按 `condition_id` 補查，僅發 `quarantine=False` 之 `pair_missing_from_gamma_scan`，漏掉後續爭議隔離與結算（見 **R2-B2, R2-H5**）。 |
| **H14** | `SUSPECT_HOLD` 強制核驗僅讀同一事件快取布林值 | **`PARTIAL`** | 同 Claude **H-4**：已延後至後續 `meta_snapshot` 核對 `rules_hash` 與 `oracle_clean`，但未檢查 `request_start_ts_ms >= trig_ms`（`gate0b_simulator.py:1230`，見 **R2-M1**）。 |
| **H15** | 到名義日期即自動結算回款，NAV 未反映隔離減值 | **`PARTIAL`** | 已刪除 `endDate + 0.5d` 假自動結算並新增 `_quarantined_pos_floor_value`（`gate0b_simulator.py:582-608, 1191-1195`）。**但因錄製器從不產出已關閉市場之 `RESOLVED` 快照，真實流永不觸發結算**；且隔離倉估值未封頂於成本亦未扣賣出費／深度（見 **R2-B2, R2-M2**）。 |
| **H16** | `MAX_IN_FLIGHT` 與 Phase 3 風控僅為近似 | **`PARTIAL`** | `30s` `MAX_IN_FLIGHT=1` 與回撤／24h 停機檢查已加入（`gate0b_simulator.py:610-628, 1035`），但所有模擬成交仍 100% 視為雙腿對沖成功，漏腿損益僅扣期望值純量而從不寫入 `realized_loss_events`，令 `rolling_24h_loss_halt_usdc` 在正常回放中永遠不會觸發（見 **R2-M2**）。 |
| **H17** | 凍結及 Temporal Holdout 未形成強制防過擬合協議 | **`PARTIAL`** | 同 Claude **B-2**：多檔雜湊與 `DEV_UNFROZEN` 已實作，惟 `--refreeze` 未強制要求 `holdout_cutoff_utc` 且 `git_commit` 未驗工作樹乾淨度（見 **R2-H6**）。 |
| **H18** | 保守敏感度漏掉尚未 `closed` 之過期爭議市場 | **`PARTIAL`** | `filter_gamma_events_stage1(..., mode="historical")`（`gamma_crawler.py:404`）已接受 `closed=False` 之過期市場；**但 `historical_audit.py:432-440` 之 `_fetch_historical_events` 向 Gamma API 請求時仍寫死 `closed=True`**，線上抓取時在 HTTP 層即漏掉所有 `closed=False` 過期爭議盤（見 **R2-H5**）。 |
| **H19** | Gate 0B 可忽略樣本外 `NO-GO`，亦可下調 `p_m` | **`PARTIAL`** | `--p-m` 下調已被 `max(p_m_floor, ...)` 封死（`gate0b_simulator.py:1656`），傳入 `--gate0a-report` 時亦強制讀取 OOS 保守 `p_m` 與 `final_verdict == "GO"`；**但 `--gate0a-report` 仍為選填**，不傳即可繞過 Gate 0A `NO-GO`（見 **R2-H3**）。 |
| **H20** | `ClusterKey` 未正規化 UTC，重複市場與缺 `series` 可虛增簇數 | **`PARTIAL`** | UTC 正規化與跨事件 `(condition_id, MarketUID)` 去重已完整閉環（`models.py:29-37, 89-92`、`gamma_crawler.py:491-498`）；**惟缺 `series` 時退回 `event_slug` 僅標記 `series_is_fallback_event_slug=True`（`historical_audit.py:74, 111`），未在 `summarize_clusters` 限制或歸併**（見 **R2-M5**）。 |
| **H21** | metadata 時間戳回填至請求開始時間造成回放前視 | **`CLOSED`** | `book_recorder.py:350-375, 565-577, 807-823` 已改於寫入完成當下打 `ts_ms`，`request_start_ts_ms` 僅存於 `data` 內，回放按 `(session_idx, seq, ts_ms)` 因果排序（`gate0b_simulator.py:122-139`）。 |

**Codex 第一輪 `MEDIUM` / `LOW` 閉環速覽**：
- **`CLOSED`**：`M01`（`gate0b_simulator.py:558-560, 1039-1063` 虛擬 `+300ms`／`+30s`／`in_flight` 定時評估喚醒）、`M02`（`suspect_hold.py:210` 觸發後清空 `last_no_arb_ts` 防單次急跳重複計三次）、`M03`（`day0_probe.py:90, 144` 拒絕 `samples < 1` 並回退出碼 `2`）、`M04`（`stats.py:112, 126` 與 `gate0b_simulator.py:1527-1568` 全數改用未截斷精確值判閘，UCB95 無條件進位 `ROUND_CEILING`）。
- **`PARTIAL`**：`L01`（`pyproject.toml:33-34` 與 `config.py:189-198` 已將 `risk_limits.yaml` 納入 wheel 並支援 `importlib.resources`；惟 `config/parser_freeze.json` 仍依賴相對工作目錄，見 **R2-L1**）。

---

## 第二節：殘留與新引入缺陷清單（Remaining & Newly Discovered Findings）

### `[BLOCKER]`（共 2 項——直接放行 `$0.00` 派彩配對，或令 14 日回放結算與判決失真）

#### **R2-B1　Stage 2 存在三條確定性繞過路徑（次段 `void/50-50` 整段豁免、`wspec` 惰性萬用字元、多 K 線觸碰盤誤套 1 分鐘單 K 線時間窗），仍會放行 `$0.00`／`$0.50` 派彩配對**
- **位置**：
  - `src/poly_arb/slow/template_verifier.py:132-141`（`_MARKET_CREATION_WINDOW_RE`）
  - `src/poly_arb/slow/template_verifier.py:198, 208, 220`（`(?P<wspec>.+?)`）
  - `src/poly_arb/slow/template_verifier.py:265-282, 589, 603-612`（`_ALLOWED_SECONDARY_PARA_RE` 與次段豁免邏輯）
  - `src/poly_arb/slow/template_verifier.py:450-470, 780-788`（`_extract_observation_window_utc` Case 3 與 `created_at_iso` 守衛）
- **實測可重現反例（均已於本地 Python 執行驗證 `len(s2.pairs) == 1`）**：
  1. **反例 1a（次段敲出條款 → `$0.00` 派彩）**：在標準 BTC 1 小時階梯描述末段加上：
     `Note: If BTC/USDT exceeds the price specified in the title by 300 USDT, this market is void and resolves to "No".`
     - `Note:` 命中 `_ALLOWED_SECONDARY_PARA_RE`（`:271`）；
     - 單數動詞 `resolves to "No"` 繞過 `:589`（`resolve\s+to\s+"?yes"?`）與 `:278`（`resolve\s+to`）；且因段落含 `void`（或 `50-50`／`cancelled`），`:606-610` **直接豁免整段 `_SUSPICIOUS_SECONDARY_MODIFIER_RE` 檢查**；
     - `_DOLLAR_TOKEN_RE`（`:676`）只掃 `q_norm` 不掃 `d_norm`。
     - 當 A=`46,000`、B=`45,800` 且收盤價為 `46,200` 時：A 超出 200（未敲出，`a_s = 1`），B 超出 400（敲出歸零，`b_s = 0`），持有 `NO(A) + YES(B)` **確定性派彩 `$0.00`**！
  2. **反例 1b（首段 `wspec` 萬用字元夾帶非單調條件 → `$0.00` 派彩）**：首段改為：
     `This market will resolve to "Yes" if the "Close" price for the BTC/USDT 1 hour candle that ends on December 6, 3AM ET without exceeding the price specified in the title by 300 USDT is higher than the price specified in the title.`
     - `(?P<wspec>.+?)` 吞入 `"December 6, 3AM ET without exceeding ... by 300 USDT"`，`"without exceeding"` 未命中任何黑名單，而 `_extract_observation_window_utc` 先從標題抽出時間後完全不驗 `wspec` 剩餘字詞，直接放行配對（`46,200` 時派彩 `$0.00`）。
  3. **反例 1c（未列舉之開盤相對起點 ＋ Case 3 捏造未來 1 分鐘窗口 → 異步雙腿 `$0.00` 派彩）**：
     - 標題：`Will Bitcoin reach $100,000 by December 31, 2026, 11:59 PM ET?`（`createdAt = 2026-11-01`）對 `$90,000`（`createdAt = 2026-12-20`）；
     - 描述：`... if any Binance 1-minute candle for BTC/USDT from the time this market is listed through December 31, 2026, 11:59 PM ET has a final "High" price equal to or greater than ...`
     - `"from the time this market is listed"`（或 `"while this market is open"`）未命中 `_MARKET_CREATION_WINDOW_RE`，被歸為 `WindowStartMode.FIXED`；隨後 `_extract_observation_window_utc` 落入 Case 3（`:450-470`），將 `any 1-minute candle` 區間盤誤當單根 1 分鐘 K 線，算出假窗口 `2027-01-01T04:58:00Z .. 2027-01-01T04:59:00Z`。因兩腿 `createdAt`（11 月與 12 月）皆早於這個捏造的 `04:58Z`，`:783-788` 守衛完全失效，異步雙腿成功配對（若 11-15 觸及 `$100k` 後回落至 `$80k`，`a_s=1, b_s=0`，派彩 `$0.00`）。
- **最小精確修復**：
  1. 將 `wspec` 由 `.+?` 改為嚴格白名單時間片語（如 `the time and date specified in the title`、`the date range specified in the title (from ... to ...)` 或完整匹配的日期時間字串，要求整段 `wspec` 被時間解析器 100% 消費，零殘餘 token）。
  2. 區分句型傳入 `_extract_observation_window_utc`：僅 `_YES_SENTENCE_CANDLE_END_RE` 允許走單根 K 線 `win_start = win_end - delta`（Case 3）；`_YES_SENTENCE_ANY_CANDLE_RE` 必須強制解析出明確的雙端 `(start_dt, end_dt)`（並支援完整跨日／跨月 `from <Month1 Day1, Year1, Time1> to <Month2 Day2, Year2, Time2>`），否則一律拒絕。
  3. 移除次段 `:265-282` 之寬泛 `Note:` 與 `.*?(?:50-50|void|cancelled...)` 萬用匹配及 `:606-610` 豁免：次段僅允許逐字匹配已知官方無條件模板句（資料源說明、精度說明、以及**不含任何價格／門檻／`title` 引用**之標準全市場同步取消條款），並將 `resolves?`、`without`、`exceeds?`、`stays?`、任何額外數字／`$`／`%`／`the price specified in the title` 在次段中全面禁止。

---

#### **R2-B2　`book_recorder.py` 從不追蹤已關閉市場之結算狀態，導致 14 日真實錄製流在 `gate0b_simulator.py` 中「零結算鎖死本金」或「憑殭屍短倉誤判 `GO`」**
- **位置**：
  - `src/poly_arb/phase0/book_recorder.py:580-588, 685-702, 809-821`
  - `src/poly_arb/phase0/gate0b_simulator.py:1158-1168, 1191-1195, 1380-1409, 1568-1576`
- **實測可重現反例**：
  - **斷裂根因**：`book_recorder.py:580` 僅呼叫 `fetch_gamma_events(active=True, closed=False)`，再經 `filter_gamma_events_stage1(..., mode="live")`（`gamma_crawler.py:400` 強制淘汰 `closed=True` 或 `acceptingOrders=False`）。因此任何已開倉配對一旦到期關閉，立刻從 `meta_snapshot["pairs"]` 消失，且 `:695-702` 只每 60 秒重複寫入 `metadata_anomaly(reasons=["pair_missing_from_gamma_scan"])`，全專案亦無任何程式碼產生 `settlement_confirmed` 事件。`gate0b_simulator.py:1192` 等待之 `sa == "RESOLVED" and sb == "RESOLVED"` 在真實錄製流上**永遠不會發生**！
  - **雙向失真後果（均已實測驗證）**：
    1. **假 `GO`（PoC D 實測輸出）**：首小時買入 2 筆 1 小時到期短倉（之後 13 天 23 小時無任何新交易 `post_24h_trades_executed = 0`），1 小時後市場關閉消失（即使鏈上實際發生爭議或 `a_s=1, b_s=0` 歸零虧損，錄製器亦完全不知情）。回放結束時 `matured_positions = 0`、`pending_settlement_past_maturity = 2`，但因 `overlap_ms / pos_span_ms == 1.0` 計滿 100% 預期利潤且殭屍持倉把 `u_bar` 撐滿 14 日，模擬器算出 `pro_rata_daily = $2.7080/d`、`steady_state_daily = $70.5065/d` 並輸出 **`verdict = "GO"`**！
    2. **假 `NO-GO`（本金永久凍結）**：正常每小時薄利階梯在首日部署滿 `$1,400`（`max_deployed_frac = 0.70`）後，因已到期舊倉永不結算釋放現金，第 2 至第 14 日所有新機會全部因 `capital_cap_exhausted` 被拒，14 日累積週轉收益被壓縮為單輪收益除以 14 日而必敗。
- **最小精確修復**：
  1. **`book_recorder.py`**：對 `_tracked_baseline_meta` 中所有尚未進入終態（`RESOLVED`）之已知配對，當其不在 `active=True` 掃描結果中時，定期透過唯讀公開端點（如 `client.get_clob_market(condition_id)` 或 Gamma `/markets?condition_ids=...`）查詢雙腿最新 `closed`、`umaResolutionStatus(es)`、`outcomePrices`（及鏈上 CTF `payoutNumerators`），寫入 `tracked_pair_settlement`／`settlement_confirmed` 事件（若發現 `DISPUTED` 或 `a_s > b_s` 則寫入 `metadata_anomaly(quarantine=True)`），直至雙腿確認 `RESOLVED` 後標記結案不再重查。
  2. **`gate0b_simulator.py`**：
     - 計算 `deployed_time_ms`（`u_bar`）時，對已逾 `maturity_ts_ms` 卻仍無結算證據之懸空倉位不得計入有效生息部署本金（防止殭屍倉位虛增 `steady_state_daily_usdc`），且未結算逾期倉位在 `pro_rata_accrued_daily_usdc` 中不得認列未獲證實之預期正收益（保守按 `0` 收益或減值處理）；
     - 正式 `GO` 判決必須同時要求 `post_24h_trades_executed >= 1`（排除純首日存量假象）且逾期未結算倉位比率受控（或 `matured_realized_daily_usdc` 與已結算證據一致）。

---

### `[HIGH]`（共 6 項——嚴重誤殺真實樣本、可賣性／費用失準、模擬閘門繞過、校驗飢餓與審計鏈缺口）

#### **R2-H1　`verify_monotonic_pair` 誤將 Gamma 寫庫時間 `startDate` 當作觀察窗起點硬閘，於真實 `closed_crypto_400.jsonl` 誤殺 `48.2%` 合規配對；且月度觸碰盤時間窗被誤算為 1 分鐘**
- **位置**：`src/poly_arb/slow/template_verifier.py:450-498, 774-788`
- **實測可重現反例**：
  1. 在 `data/cache/closed_crypto_400.jsonl`（50 個官方 BTC/ETH 1 小時階梯事件、900 個市場）上，`parse_market_template` 100% 解析成功（`900 / 900`），但 `verify_monotonic_pair` 輸出的配對數由第一輪 `7,750` 暴跌至 **`4,018`**（相鄰階梯 `adjacent_only=True` 更由 `850` 跌至 **`545`**，誤殺 `35.9%`）！實測原因 100% 來自 `:774` `if market_1.start_date_iso != market_2.start_date_iso: return None`：Polymarket 後端批次建盤時，`1,470` strike 之 `startDate` 為 `2026-12-06T06:10:20Z`，相鄰 `1,460` strike 為 `2026-12-06T06:10:21Z`（相差 1 秒），但兩者規則皆為固定未來 K 線 `07:00Z..08:00Z`，導致相鄰階梯被隨機腰斬。
  2. 對 `recordings_smoke` 出現之月度觸碰系列（`"from December 1, 2026, 12:00 AM ET to December 31, 2026, 11:59 PM ET"`），`_extract_observation_window_utc` 誤入 Case 3（`:450-470`），抽出 `2026-12-01T04:59:00Z .. 2026-12-01T05:00:00Z`（僅 1 分鐘！）；且若雙腿於 `12-01 06:00:00Z` 與 `06:00:01Z` 建立（晚於 `04:59Z` 1 小時、彼此差 1 秒），`:787` `created_at_iso != created_at_iso` 會再度誤殺整組月度配對！
- **最小精確修復**：
  1. 當 `window_start_mode == WindowStartMode.FIXED`（已從規則原文嚴格抽出固定 `(window_start_utc, window_end_utc)`）時，**移除 `:774` 對 `start_date_iso` 逐秒相等的要求**：若為單根未來 K 線／收盤點（`_YES_SENTENCE_CANDLE_END_RE`），只要雙腿 `created_at_iso <= window_end_utc` 且 `window_start_utc/end_utc` 相等即可；若為區間觸碰盤（`_YES_SENTENCE_ANY_CANDLE_RE`），要求雙腿皆在 `window_start_utc` 之前建立（`c1_dt <= win_start_dt and c2_dt <= win_start_dt`），僅當任一腿晚於 `window_start_utc` 建立時才拒絕（或要求建立時間完全一致）。
  2. 在 `_extract_observation_window_utc` 新增完整雙日期時間區間解析（`from <Month1 Day1[, Year1], Time1 TZ1> to <Month2 Day2[, Year2], Time2 TZ2>`），優先於單時間點規則執行。

---

#### **R2-H2　`pricing.py` 可賣回檢查未驗 Bid 深度與 `300ms` 穩定度（`0.01` 股閃現 Bid 即可放行 `$80` 倉位），且買入市價改善（`< best_swept_ask`）會低估扣股費令實收淨股數跌破 `5` 股**
- **位置**：`src/poly_arb/pricing.py:200-237, 303-308, 373-385`
- **實測可重現反例**：
  1. **碎股／閃現 Bid 繞過平倉保護（Pricing PoC A）**：`pricing.py:303` 僅取 `best_bid = next((b.price for b in bids if b.price > ZERO and b.size > ZERO), None)`。實測在雙腿 Bid 各僅掛 **`0.01` 股且 `first_seen_ts_ms == now_ts_ms`（存活 `0ms`）** 時，`evaluate_ladder_opportunity(..., require_unwind_sellable=True)` 回傳 **`accepted=True, q_hedged=88.87`（動用約 `$80`）**！一旦次腿漏腿，§4.2 第 3 步之 `Limit + FOK` 賣單（`88.87` 股）面對 `0.01` 股 Bid 必 100% 失敗，直接把帳戶推入 `UNHEDGED_BOUNDED_HOLD` 停機。
  2. **市價改善低估買入扣股費（Pricing PoC B）**：`_conservative_buy_fee_upper_bound`（`:223-236`）僅在 `[best_swept_ask, p_lim]` 取最大值。惟 `Limit Buy FOK @ p_lim` 在撮合引擎合法成交區間為 `[minimum_tick_size, p_lim]`！實測 `rate=0.02, exp=1`、買入 `5.07` 股（當前 `best_swept_ask = p_lim = 0.40`），程式估算 `net_shares = 5.009160 >= 5.00` 放行；若送單瞬間賣方讓價於 `0.10` 成交，實際扣股費 `5.07 * 0.02 * 0.90 = 0.091260` 股，**實收淨股數降至 `4.978740 < 5.00` 股（低於最小可售單量，徹底無法賣出平倉）**！此外，單張 FOK 若拆成多筆 maker 成交，鏈上每筆各自無條件進位 `1e-6` 股亦會微幅增加總扣股費。
- **最小精確修復**：
  1. 新增 `sweep_bids_for_unwind(bids, required_shares=net_shares, now_ts_ms=now_ts_ms, min_stability_ms=level_stability_ms)`：僅計入存活 `>= 300ms` 之穩定 Bid 深度，驗證在 `>= unwind_floor_price` 價位帶上之可成交總股數 `>= quote.net_shares`，且扣除賣出費後實收總額 `>= min_notional_usdc`（同時核驗預期平倉虧損 `<= max_unwind_realized_loss_usdc`）。
  2. 在 `_conservative_buy_fee_upper_bound` 中將最壞價格區間下界由 `best_swept_ask` 改為 `params.minimum_tick_size`（即在 `[minimum_tick_size, p_lim]` 上對 `{minimum_tick_size, p_lim, p*}` 取解析上確界，並預留小額多筆撮合進位緩衝如 `+10 * MICRO`）。

---

#### **R2-H3　`gate0b_simulator.py` 仍容許省略 `--gate0a-report`（默認 `p_m=0.005`）及忽略 `session_start.freeze_verified=False` 產出正式 `GO`；且遇到重啟 `session_start` 未清零租約與本地簿**
- **位置**：`src/poly_arb/phase0/gate0b_simulator.py:1072-1073, 1540-1556, 1642-1657`
- **實測可重現反例**：
  1. 執行 `poly-gate0b-sim` 不帶 `--gate0a-report` 時，`gate0a_report` 為 `None`（`:1544` 整段跳過），`p_m` 默認取地板 `0.005`；即便當前專案之 `gate0a_crypto_400_r2.json` 明確認定 `final_verdict = "NO-GO"`（`p_m = 0.058156`），且錄製流首筆 `session_start` 標明 `freeze_verified: False, allow_unfrozen_dev: True`，模擬器仍回傳 **`verdict = "GO"`（退出碼 `0`）**（PoC D 已重現）。
  2. **跨重啟租約殘留（Restart PoC 3 已重現）**：`:1072-1073` 寫 `if rtype == "session_start": continue`。當錄製進程崩潰並於 2 秒後以新 `boot_id` 重啟時，即使新進程尚未完成任何 `geoblock`、`ws_ping` 或 `meta_snapshot`，模擬器仍沿用崩潰前舊進程之 `geoblock_ok=True, ws_alive=True, meta_fresh=True` 及殘留 `books` 直接撮合成交（`trades = 1`），違反 Blueprint §3.2「進程啟動時強制將所有租約清零」。
- **最小精確修復**：
  1. 在 `run_gate0b_simulation` 與 CLI 中：若未提供有效 `gate0a_report`（或 `gate0a_report["final_verdict"] != "GO"`，或 `stream` 缺 `session_start`／任一 `session_start.freeze_verified is not True`／`parser_sha256` 與 Gate 0A 不符），除非顯式傳入 `--allow-standalone-dev`（此時強制 `verdict = "DEV_STANDALONE"`，退出碼 `2`），否則一律不得回傳 `"GO"`！
  2. 在 `gate0b_simulator.py:1072` 處理 `session_start` 時，強制重置 `ws_alive = False; geoblock_ok = False; meta_fresh = False; ws_valid_until_ms = ts_ms; geo_valid_until_ms = ts_ms; meta_valid_until_ms = ts_ms`，並對所有 `books.values()` 呼叫 `reset_stability(ts_ms)` 及標記需重新同步快照。

---

#### **R2-H4　`gate0b_simulator.py` 忽略 `book_taint.from_ts_ms` 事前漂移窗口、忽略 `checksum_error` 與 60s 校驗租約；且 `book_recorder.py` 之 `_reverify_event` 可餓死全量 REST 校驗**
- **位置**：
  - `src/poly_arb/phase0/gate0b_simulator.py:1121-1138, 1356`
  - `src/poly_arb/phase0/book_recorder.py:949-967`
- **實測可重現反例**：
  1. **事前漂移窗口成交（PoC E 已重現）**：`t=100ms` 校驗通過（`last_ok_ts_ms = 100`），`t=300ms` 本地簿因掉包殘留幽靈 Ask 並被模擬器成交（`trades = 1`），`t=10,000ms` REST 校驗抓到不一致並寫入 `book_taint(tainted=True, from_ts_ms=100)`。因模擬器僅在讀到 `t=10,000ms` 該行時才將資產加入 `tainted_assets`，`[100ms, 10,000ms)` 整段高達 60 秒之已知失真窗口完全未被排除！
  2. **校驗缺失與錯誤 fail-open**：若錄製流全程 `0` 筆 `checksum_result` 或連續出現 `checksum_error`（`:1356` `else: continue` 直接丟棄），模擬器照常判 `100%` 覆蓋並成交。
  3. **60s 校驗飢餓**：`book_recorder.py:962-967` 中，只要任一單一資產因重同步觸發 `reverify_task`，執行完該單一資產後 `continue` 會重新開始計算整段 `timeout=60s`；若單一活躍／異常資產每 15 秒觸發一次重同步，其餘 199 個資產將永遠無法獲得 60 秒例行 REST `/book` 校驗。
- **最小精確修復**：
  1. 模擬器預掃描階段（與 `_build_ask_timeline` 同趟）建立每資產失真區間表 `[from_ts_ms, untaint_ts_ms]`，回放時凡 `eval_ts_ms` 落入任一 taint 區間、或該資產距上次 `checksum_result(matched=True)` 超過 `2 * rest_checksum_interval_s`（如 `120s`）、或最後狀態為 `checksum_error`，一律禁止該資產成交。
  2. `book_recorder.py:_rest_checksum_loop` 改用單調時鐘固定排程 `next_full_sweep_mono = time.monotonic() + interval`：`timeout = max(0.0, next_full_sweep_mono - time.monotonic())`，處理完 `reverify_list` 後絕不重置 `next_full_sweep_mono`。

---

#### **R2-H5　鏈上合約身份與 UMA `proposedPrice`／`ancillaryData` 在真實 Gamma `/events` 恆為空（`0 / 900`），且 `historical_audit.py` 線上抓取仍寫死 `closed=True` 漏掉未關閉爭議盤**
- **位置**：
  - `src/poly_arb/slow/gamma_crawler.py:140-232, 448-465`
  - `src/poly_arb/phase0/historical_audit.py:425-440`
- **實測可重現反例**：
  1. 掃描真實 `data/cache/closed_crypto_400.jsonl` 全部 900 個市場：Gamma `/events` 回應根本不含 `collateralAddress`、`ctfAddress`、`exchangeAddress`、`outcomeSlotCount`、`proposedPrice`、`ancillaryData` 等鍵，實測 **`contracts_verified_on_payload == True` 為 `0 / 900`**、**`ancillary_data_hash != ""` 為 `0 / 900`**。而 `PolymarketReadOnlyClient.get_clob_market(condition_id)`（`polymarket_ro.py:136`）雖已實作卻全專案零呼叫！
  2. 當未關閉市場在鏈上被惡意提議 `PROPOSED = YES (1.0)`，但盤口 `outcomePrices` 仍停留在 `["0.05", "0.95"]` 時，`_parse_oracle_state`（`gamma_crawler.py:212`）因無 `proposedPrice` 退回讀取 `yes_p = 0.05 < 0.5`，導致 `metadata.py:164` `oracle_a_yes_ahead_of_b` 漏報。
  3. `historical_audit.py:434` `_fetch_historical_events` 呼叫 `fetch_gamma_events(closed=True, ...)`，線上抓取時在 API 查詢參數層就把 `closed=False` 之已到期爭議事件全部濾除，令 `gamma_crawler.py:404` 對 `closed=False` 的修補在非快取模式下失效。
- **最小精確修復**：
  1. 對通過 Stage 2 之候選配對（數量極少，僅百餘對），呼叫公開唯讀 `client.get_clob_market(condition_id)` 及公開 Polygon RPC `eth_call`（讀取 CTF `getOutcomeSlotCount`、`payoutNumerators` 與 UMA OptimisticOracle／Adapter 之真實提議值與 `ancillaryData` 雜湊）；缺失或無法核實時 fail-closed 停止准入。
  2. `historical_audit.py:_fetch_historical_events` 除 `closed=True` 外，額外抓取 `closed=False` 且 `endDate <= as_of_utc` 之已過期未關閉事件合併審計。

---

#### **R2-H6　`config/parser_freeze.json` 在全數檔案未入版控（untracked）下寫入假乾淨 `git_commit`，且 `--refreeze` 未強制綁定 `holdout_cutoff_utc` 與風控門檻雜湊**
- **位置**：
  - `src/poly_arb/slow/template_verifier.py:952-967, 981-1018`
  - `src/poly_arb/phase0/historical_audit.py:236-243`
  - `config/parser_freeze.json:12-26`
- **實測可重現反例**：
  - 執行 `git status --short` 可見 `src/`、`config/`、`tests/`、`pyproject.toml` 全數為 `??`（未追蹤），HEAD `1caefdc4` 僅含舊文件、完全不含任何程式碼；但 `config/parser_freeze.json:22` 卻記錄 `"git_commit": "1caefdc430b8088f38064efc4c714fae06b4c745"`，無法證明凍結發生在看資料之前。
  - 該 manifest 已執行過一次 `--refreeze`（`freeze_history` 長度為 1），但 `"holdout_cutoff_utc"` 為 `null`，`run_historical_audit_on_events` 仍允許在不切分時間外樣本下直接跑全樣本判決；且修改 `config/risk_limits.yaml` 之 `max_pm_go` 不會觸發凍結失效。
- **最小精確修復**：
  1. `get_git_commit()` 必須檢查 `git status --porcelain -- <FREEZE_DEPENDENCY_FILES + config/risk_limits.yaml>`：若有任何未追蹤或未提交變更，回傳 `"<head>-dirty"`，且正式 `--freeze / --refreeze` 預設拒絕在 dirty/untracked 狀態下簽發（除非 `--allow-dirty-dev`）。
  2. 當 `refreeze=True`（即 `freeze_history` 非空）時，`write_freeze_manifest` 與 `verify_freeze_manifest` 強制要求非空 `holdout_cutoff_utc`（且不得早於上一次 cutoff），並把 `config/risk_limits.yaml`（或 `gate0a` 參數雜湊）納入凍結清單與 Gate 0A 報告。

---

### `[MEDIUM]`（共 5 項）

1. **R2-M1　`gate0b_simulator.py` 解除 `SUSPECT_HOLD` 未驗 `request_start_ts_ms >= trig_ms`**（`src/poly_arb/phase0/gate0b_simulator.py:1229-1231`）
   - **反例**：`t=59.0s` 錄製器發出例行 Gamma 請求（`request_start_ts_ms = 59_000`），`t=60.0s` 突發新聞導致盤口急跳觸發 `SUSPECT_HOLD`（`trig_ms = 60_000`），`t=60.2s` 在途舊請求返回寫入 `meta_snapshot`（`ts_ms = 60_200 > trig_ms`）。因 `:1230` 僅檢查 `ts_ms <= trig_ms`，會用觸發前抓取的舊元數據在 `200ms` 後提前解除熔斷。
   - **修復**：要求 `int(data.get("request_start_ts_ms") or 0) >= trig_ms`（若無該欄位則要求 `ts_ms >= trig_ms + 60_000`），並在解除當刻排程一次候選配對重評估。

2. **R2-M2　模擬器漏腿損失從不進入 `realized_loss_events`（24h 停機線空轉），且隔離倉底價估值未封頂於成本亦未扣賣出費與深度**（`src/poly_arb/phase0/gate0b_simulator.py:582-608, 621-628, 986-990`）
   - **反例**：`realized_loss_events` 僅在 `_settle_pair_positions` 結算虧損時寫入，漏腿預期損失 `p_miss * l_miss` 從不累計至 24h 損失池，故 `rolling_24h_loss_halt_usdc` 實質無法觸發；另 `_quarantined_pos_floor_value` 直接算 `q_hedged * (bid1 + bid2)`，若雙邊碎股 `best_bid` 之和短暫大於入場單價，隔離反而令 `NAV_c` 上升。
   - **修復**：`_quarantined_pos_floor_value` 應取 `min(pos.cost_usdc, net_unwind_proceeds_after_depth_and_sell_fee)`；並在壓力檔模擬將期望漏腿實現損耗計入滾動 24h 風控池。

3. **R2-M3　`book_recorder.py` 動態 `ws_unsubscribe` 未清理 `_books[tok]` 殘留穩定時間，且訂閱截斷未釘住既有配對**（`src/poly_arb/phase0/book_recorder.py:580-587, 603-615, 1143-1150`）
   - **反例**：某資產被 `unsubscribe` 60 秒後重新 `subscribe`，期間 `_books[tok]` 未重置；若重訂快照之數量 `<=` 60 秒前舊數量，`apply_snapshot` 會繼承斷檔前之 `first_seen_ts_ms`。此外新建立但 `pair_id` 字典序較小之配對會在 `max_tokens=200` 滿載時把既有配對擠出訂閱。
   - **修復**：執行 `ws_unsubscribe` 時同步呼叫 `self._books.pop(tok, None)`，模擬器亦處理 `ws_unsubscribe` 清空該資產簿；截斷時優先保留仍在 Stage 2 有效之已訂閱配對，剩餘額度才按 `pair_id` 分配予新配對。

4. **R2-M4　`pricing.py` 候選股數搜尋上限未預扣買入股費，誤拒淺盤含費合規單**（`src/poly_arb/pricing.py:587-616`）
   - **實測反例（Pricing Grid PoC 2）**：`rate=0.02, exp=1`，Leg 1 Ask 為 `0.15 × 7.10` 股（毛額 `$1.065 >= $1.05`，扣費後淨股數 `6.979 >= 5.00`，完全合法且正 NPV）。但程式設 `q_hi = 7.10` 後反推 `g1 = 7.23 > 7.10` 失敗，下一檔 `0.75 * 7.10 = 5.32` 毛額僅 `$0.81 < $1.05`，最終整筆誤判 `below_min_buy_notional` 拒單（深度受限時亦常無故損失高達 25% 可成交容量）。
   - **修復**：先計算可用深度對應之最大淨股數 `max_net_avail = min(avail1_sh - fee1(avail1_sh), avail2_sh - fee2(avail2_sh))`，再以其作為 `q_hi` 上界。

5. **R2-M5　`series_is_fallback_event_slug` 未接入簇獨立性判定，且 Blueprint 三處日均收益數字仍不一致**（`src/poly_arb/phase0/historical_audit.py:74, 141-176`、`BLUEPRINT.md:26, 279, 298`）
   - **反例**：若 120 個同日結算事件皆缺 `series` 欄位，退回各自 `event_slug` 後仍會被算成 `N_c = 120` 個獨立簇而通過 `GO`；另 `BLUEPRINT.md` §0 表寫 `>= $1.50/日`、§7.2 寫預期 `$0.99/日`、§7.3 寫淘汰線 `$1.00/日`。
   - **修復**：缺官方 `series`（`series_is_fallback == True`）之市場在 Gate 0A 保守模式下按 `(symbol_or_oracle, resolution_date_utc)` 歸併簇或排除於獨立簇計數外；並統一 `BLUEPRINT.md` §0／§7.2／§7.3 之打和與淘汰門檻文字。

---

### `[LOW]`（共 2 項）

1. **R2-L1　模擬器全量記憶體載入與 `parser_freeze.json` 打包路徑**：`gate0b_simulator.py:65-145, 215-274` 將 14 日全量事件與預計算 Ask 時間軸一次載入 RAM，建議支援兩階段磁碟索引或串流回放；`pyproject.toml:33-34` 僅打包 `risk_limits.yaml`，wheel 環境執行預設 CLI 時若不在 repo 根目錄會找不到 `config/parser_freeze.json`。
2. **R2-L2　`day0_probe.py` 低樣本數與錄製器啟動時鐘偏差記錄**：`day0_probe.py:144` 允許 `--samples 1..4` 通過 `PASS`（建議要求 `samples >= 10` 方可宣稱 `p99` 合格）；`book_recorder.py:516-529` 啟動時可順帶呼叫一次 `/time` 將實測 `clock_skew_s` 寫入 `session_start` 以完善審計證據鏈。

---

## 第三節：各軌道放行判定（Per-Track Verdict）與總結

| 軌道 | 第二輪審計判定 | 核心阻斷／限制原因 |
| :--- | :---: | :--- |
| **1. Gate 0A 歷史簇級回放（`historical_audit.py` + `template_verifier.py`）** | **`NO-GO`（不放行）** | **R2-B1**（Stage 2 三條繞過路徑仍可放行 `$0.00` 配對）、**R2-H1**（誤用 `startDate` 砍掉真實快取中 `48.2%` 合規配對且月度窗誤算為 1 分鐘）、**R2-H5**（線上抓取寫死 `closed=True` 漏掉未關閉爭議盤，且無鏈上 CTF／UMA 核實）、**R2-H6**（未追蹤工作樹假 `git_commit` 與重凍缺 `holdout_cutoff_utc`）。（註：以現有 `closed_crypto_400.jsonl` 實跑結果亦因 `N_c=50 < 119` 處於 `NO-GO`。） |
| **2. Gate 0B 14 日實時只讀錄製器（`book_recorder.py`）** | **`NO-GO`（不放行正式計時）** | **R2-B1 / R2-H1**（錄製宇宙直接依賴 Stage 2，現狀會漏訂約四成相鄰階梯並錯算月度窗）、**R2-B2**（市場到期 `closed=True` 後完全不記錄結算與爭議結果，錄滿 14 日亦無結算數據可用）、**R2-H4**（單一異常資產重同步可餓死其餘資產之 60s REST 校驗）。 |
| **3. Gate 0B `$2,000` 全狀態模擬器（`gate0b_simulator.py` + `pricing.py`）** | **`NO-GO`（GO 結論仍不可信）** | **R2-B2**（`0` 筆已結算之短天期殭屍倉位仍可拿 `GO`，或正常週轉盤因永不結算鎖死本金）、**R2-H2**（`0.01` 股 `0ms` 碎股 Bid 繞過可賣回檢查、價格改善低估買入扣股費）、**R2-H3**（省略 `--gate0a-report`、未凍錄製流與跨重啟舊租約仍可放行 `GO`）、**R2-H4**（忽略 `book_taint.from_ts_ms` 事前漂移窗口）。 |

### 總體結論與最短閉環順序

第一輪雙審計指出之大量基礎工程缺陷（NPV 賠率比公式、Clopper–Pearson `k=0` `N_c >= 119` 門檻與無條件進位、單調 `seq` 與防前視時間戳、全量 L2 快照、`delta_seq` 防舊 REST 復活幽靈單、`first_seen <= prev` 方向、按 `(token_id, price)` 扣減共享 Ask、`30s` `MAX_IN_FLIGHT=1`、滾動 `p95` 雙腿延遲競爭、以及 `SUSPECT_HOLD` 狀態機防復活鎖）**均已高品質修妥並有測試覆蓋**，零私鑰唯讀安全邊界亦核實無誤。

惟經第二輪對抗式實測與真實 Polymarket 資料（`closed_crypto_400.jsonl`、`recordings_smoke`）交叉驗證，**目前仍不可啟動正式 14 日 Gate 0B 計時或宣稱 Gate 0A 完成**。建議按以下最短路徑一次收口：
1. **修 Stage 2 與鏈上核實（R2-B1, R2-H1, R2-H5）**：收緊 `wspec` 與次段白名單、拆分單 K 線 vs 區間觸碰時間窗解析、移除固定窗口對 `startDate` 逐秒相等之誤殺、補齊 CLOB／唯讀 RPC 合約與預言機核實及歷史未關閉爭議盤抓取。
2. **提交 Git 並正式重凍（R2-H6）**：將全部程式碼與設定 `git add && git commit` 後，帶明確 `--holdout-cutoff-utc` 執行重凍並擴大歷史事件抓取量（使樣本外獨立簇 `N_c >= 119`）。
3. **打通錄製器與模擬器之結算閉環及防呆硬閘（R2-B2, R2-H2, R2-H3, R2-H4, R2-M1..M4）**：補齊已關閉追蹤配對之結算輪詢記錄、強制模擬器綁定已驗簽 Gate 0A `GO` 報告與 `session_start` 租約清零、回溯排除 `book_taint.from_ts_ms` 漂移區間，並校驗穩定 Bid 平倉深度與 `[tick, p_lim]` 買入費用上界。
