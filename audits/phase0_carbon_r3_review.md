# Phase 0 第三輪獨立唯讀閉環驗證報告（Round-3 Carbon Closure Audit）

- **審計角色**：`review-carbon`（`gemini-4-carbon-high`，獨立唯讀閉環驗證）
- **驗證對象**：針對 `audits/phase0_carbon_review.md` 所列全部缺陷（`R2-B1..B2`、`R2-H1..H6`、`R2-M1..M5`、`R2-L1..L2`）之第二波修補程式碼、7 檔凍結清單 `config/parser_freeze.json`、58 項自動化測試及真實快取樣本 `data/cache/closed_crypto_400.jsonl`。
- **實測驗證指令與退出碼**：
  1. `.venv/bin/pytest -v` → **`58 passed in 12.63s`（Exit Code `0`）**
  2. `.venv/bin/poly-freeze-parser --verify` → **`OK: parser dependency set matches frozen SHA-256 a0238940d3112ef9c956133fbe72b296c0450e51e5e08cb09f7624729af51f42`（Exit Code `0`）**
  3. 獨立記憶體內對抗式 Python PoC 重測：全數通過（Exit Code `0`），全程未修改任何專案程式碼、設定或測試檔。

---

## 第一節：第二輪缺陷閉環驗證矩陣（Round-2 Findings Closure Matrix）

| 編號 | 原始嚴重度與摘要 | 驗證狀態 | 精確程式碼證據（`file:line`）與實測核驗結果 |
| :--- | :--- | :---: | :--- |
| **R2-B1** | `[BLOCKER]` Stage 2 三條 `$0.00` 派彩繞過路徑（次段 `void/50-50` 豁免、`wspec` 萬用字元、`any_candle` 誤套 1 分鐘時間窗） | **`CLOSED`** | `src/poly_arb/slow/template_verifier.py:137-147, 198-252, 302-320, 461-527, 620-649`：(1) 移除所有 `(?P<wspec>.+?)`，改用嚴格白名單 `_CANDLE_END_WSPEC_ALT`／`_ANY_CANDLE_WSPEC_ALT`／`_EXPLICIT_PRICE_WSPEC_ALT` 並 100% 消費；(2) 按 `sentence_kind` 分流，僅 `candle_end`／單點 `explicit_price` 可推導 `win_end - delta`，`any_candle` 強制要求雙端點時間窗，並攔截 `"from the time this market is listed"`／`"while this market is open"`；(3) 移除 `Note:` 萬用匹配與 `void/50-50` 豁免，全面封鎖 `resolves?`、`without`、`exceeds?`、`void`、`title`、`$`、`%`。實測 3 組 R2 反例＋3 組新構造 R3 變體全部回傳 `0 pairs`。 |
| **R2-B2** | `[BLOCKER]` 錄製器不查已關閉市場結算狀態；模擬器憑 `0` 結算殭屍短倉誤判 `GO` 或永久鎖死本金 | **`CLOSED`** | `src/poly_arb/phase0/book_recorder.py:440-511, 650-795, 940-946, 1055-1056, 1353-1362` 與 `src/poly_arb/phase0/gate0b_simulator.py:754-758, 1321-1348, 1567-1590, 1779-1785`：錄製器對退出活躍掃描之未終態配對批次輪詢 Gamma `/markets`、CLOB `/markets/{cid}` 及可選 CTF `eth_call`，寫入 `tracked_pair_settlement` 與終態 `settlement_confirmed`（`settled_terminal=True` 不重查），爭議或 `a_s > b_s` 立即隔離，未知 WS 事件寫入 `ws_other_event`。模擬器剔除逾期未結算殭屍倉位之 `u_bar` 與應計收益（計 `$0`），且正式 `GO` 強制要求 `pending_settlement_past_maturity == 0` 及 `post_24h_trades_executed >= 1`。實測 Carbon PoC D 已判 `NO-GO`，端對端 `$0.00` 錯配結算精確入帳一次且無重複結算。 |
| **R2-H1** | `[HIGH]` `verify_monotonic_pair` 誤用每秒 `startDate` 砍掉 `48.2%` 合規配對；月度時間窗誤算為 1 分鐘 | **`CLOSED`** | `src/poly_arb/slow/template_verifier.py:277-280, 462-471, 840-864`：`WindowStartMode.FIXED` 下移除 `start_date_iso` 逐秒相等硬閘，改按 `sentence_kind` 驗證（單 K 線要求 `created_at_iso <= window_end_utc`；區間觸碰要求 `created_at_iso <= window_start_utc`），並優先解析跨月雙端點 `_DUAL_ENDPOINT_RANGE_RE`。實測 `data/cache/closed_crypto_400.jsonl` **900/900 全數解析、恢復 7,750/7,750 總配對與 850/850 相鄰配對（0 誤殺）**。 |
| **R2-H2** | `[HIGH]` `0.01` 股 `0ms` 碎股 Bid 繞過可賣回檢查；市價改善低估買入扣股費跌破 `5` 股 | **`CLOSED`** | `src/poly_arb/pricing.py:14, 201-240, 306-313, 363-413, 445-468, 830-836`：新增 `sweep_bids_for_unwind`，強制僅納入存活 `>= 300ms` 穩定 Bid、累計股數 `>= net_shares`、逐檔扣折價與賣出費後 `>= $1.05` 且預期平倉虧損 `<= max_unwind_realized_loss_usdc`（雙腿對稱）；買入扣股費改於完整合法成交區間 `[minimum_tick_size, p_lim]` 取解析上確界並加 `10 * MICRO` 多筆進位緩衝。實測 `exp=1` 與 `exp=2` 在 `[0.001, p_lim]` 任意成交價下估計淨股數恆保守 `<=` 實收股數。 |
| **R2-H3** | `[HIGH]` 省略 `--gate0a-report`／未凍錄製流仍可拿 `GO`；`session_start` 重啟未清零租約與本地簿 | **`CLOSED`** | `src/poly_arb/phase0/gate0b_simulator.py:1199-1217, 1658-1668, 1747-1808, 1880-1884, 1924`：正式 `GO` 強制要求傳入有效 Gate 0A `GO` 報告、至少一筆 `session_start`、全數 `session_start.freeze_verified == True` 且 `parser_sha256` 完全吻合（`--allow-standalone-dev` 僅輸出 `DEV_STANDALONE` 並回退出碼 `2`）；每次遇到 `session_start` 立即清零 `ws_alive / geoblock_ok / meta_fresh / last_checksum_ok_ms` 並清空 `books`。 |
| **R2-H4** | `[HIGH]` 模擬器忽略 `book_taint.from_ts_ms` 與 `checksum_error`；錄製器 `_reverify_event` 餓死 60s 校驗 | **`CLOSED`** | `src/poly_arb/phase0/gate0b_simulator.py:220-269, 861-888, 1285-1302, 1776-1778` 與 `src/poly_arb/phase0/book_recorder.py:1200-1234`：預掃描 `_build_taint_intervals` 回溯封鎖 `[from_ts_ms, untaint_ts_ms)` 失真窗口、攔截 `checksum_error` 與逾 `120s` 未校驗資產、長流零校驗判 `INSUFFICIENT_COVERAGE`；錄製器改用固定單調期限 `next_full_sweep_mono`，重同步喚醒不再重置 60s 全量掃描計時。 |
| **R2-H5** | `[HIGH]` 真實 Gamma 無合約／提議價欄位；`historical_audit` 線上抓取寫死 `closed=True` | **`CLOSED`** | `src/poly_arb/clients/polymarket_ro.py:20-43, 163-291`、`src/poly_arb/slow/gamma_crawler.py:212-220, 540-685`、`src/poly_arb/metadata.py:179-192`、`src/poly_arb/phase0/historical_audit.py:454-512`：(1) `PROPOSED` 缺明確 `proposedPrice` 時標記 `proposal_unverified=True`（絕不誤信盤口價），A 未核實提議領先 B 立即隔離；(2) 新增唯讀 `get_gamma_markets_by_condition_ids`、`verify_clob_market_structure`、僅限 `eth_call` 之 `get_ctf_onchain_state`（拒絕任何 Polymarket 網域 POST）及 `enrich_markets_with_clob_and_ctf`；(3) `_fetch_historical_events` 同時抓取 `closed=True` 與已過期 `closed=False` 事件。 |
| **R2-H6** | `[HIGH]` 未追蹤工作樹寫入假乾淨 `git_commit`；`--refreeze` 未強制 `holdout_cutoff_utc` 與風控雜湊 | **`CLOSED`** | `src/poly_arb/slow/template_verifier.py:62-70, 999-1145` 與 `config/parser_freeze.json:5, 41-46`：`FREEZE_DEPENDENCY_FILES` 納入第 7 檔 `config/risk_limits.yaml`；`is_git_dirty()` 檢查 `git status --porcelain` 並標註 `-dirty`／`git_dirty: true`，無 `--allow-dirty-dev` 時預設拒絕髒樹凍結（已實測拋 `ParserFreezeError`）；`--refreeze` 與 `verify_freeze_manifest` 強制要求非空且單調不減之 `holdout_cutoff_utc`。 |
| **R2-M1** | `[MEDIUM]` `SUSPECT_HOLD` 解除未驗 `request_start_ts_ms >= trig_ms` | **`CLOSED`** | `src/poly_arb/phase0/gate0b_simulator.py:1406-1440`：強制要求 `request_start_ts_ms >= trig_ms`（無該欄位時要求 `ts_ms >= trig_ms + 60_000`），解除當下立即觸發候選配對重評估。 |
| **R2-M2** | `[MEDIUM]` 隔離倉底價未封頂成本／未扣費；24h 損失池未納入漏腿損耗 | **`CLOSED`** | `src/poly_arb/phase0/gate0b_simulator.py:647-684, 1117-1120`：`_quarantined_pos_floor_value` 改經 `sweep_bids_for_unwind` 扣穩定深度與賣出費後以 `min(pos.cost_usdc, floor_total)` 封頂，並將期望漏腿拖累計入 `realized_loss_events`。 |
| **R2-M3** | `[MEDIUM]` `ws_unsubscribe` 未清 `_books`；`max_tokens` 未優先保留既有訂閱 | **`CLOSED`** | `src/poly_arb/phase0/book_recorder.py:837-850, 1412-1416` 與 `gate0b_simulator.py:1249-1258`：退訂同步清除 `_books`、消耗深度與校驗狀態；刷新時優先釘住已訂閱之活躍配對。 |
| **R2-M4** | `[MEDIUM]` 淺盤含費市場候選股數上限未預扣買入股費 | **`CLOSED`** | `src/poly_arb/pricing.py:688-724, 733-760`：先以 `full_q1/full_q2` 扣除保守買入股費得 `max_net_avail`（並把穩定 Bid 股數上限 `bid_bound` 納入候選網格），實測 `0.15 × 7.10` 淺盤案例已正常成交。 |
| **R2-M5** | `[MEDIUM]` 缺 `series` 退回 `event_slug` 未歸併簇；Blueprint 三處日收益文字差異 | **`CLOSED`（程式）** | `src/poly_arb/phase0/historical_audit.py:140-161, 194-210`：保守模式下對 `series_is_fallback=True` 按 `fallback:<symbol|oracle>|<date_utc>` 歸併，徹底防止無系列事件虛增獨立簇數。（註：`BLUEPRINT.md` §0 `$1.50` vs §7.2 `$0.99` vs §7.3 `$1.00` 屬純文件措辭，程式一致採用 §7.3 `$1.00/日`。） |
| **R2-L1 / L2** | `[LOW]` Wheel 未含 `parser_freeze.json`、`day0_probe` 低樣本數、啟動 `clock_skew_s` | **`CLOSED`** | `pyproject.toml:35`、`config.py:189-198`、`day0_probe.py:80, 157-160`（`samples < 10` 判 `INCONCLUSIVE` 回退出碼 `2`）、`book_recorder.py:615, 1483-1489`（記錄啟動 `clock_skew_s`）。 |

---

## 第二節：第三輪對抗測試新觀察（僅餘 3 項非阻斷 `[LOW]` 備註）

**本輪未發現任何 `[BLOCKER]`、`[HIGH]` 或 `[MEDIUM]` 級別之程式碼缺陷或回歸漏洞。** 僅記錄 3 項方向皆偏保守（fail-closed）之 `[LOW]` 級後續優化建議：

1. **R3-L1　次段精確白名單中 2 條罕見取消／備援句被 `\bresolves?\b` 遮蔽（偏保守誤拒）**
   - **位置**：`src/poly_arb/slow/template_verifier.py:308-309, 315, 645-648`
   - **說明**：`_ALLOWED_SECONDARY_PARA_RE` 第 308–309 行允許之標準無條件句（`"... this market will resolve based on a consensus ..."` 及 `"... this market will resolve 50-50."`）本身含有單字 `resolve`，在 `:647` 會被 `_SUSPICIOUS_SECONDARY_MODIFIER_RE` 之 `\bresolves?\b` 攔截（實測 `closed_crypto_400.jsonl` 900 個真實市場不含該兩句，故 `0` 影響；日後若需支援，僅對 `:304` 開放式 `resolution source` 分支套用 `_SUSPICIOUS_SECONDARY_MODIFIER_RE` 即可）。
2. **R3-L2　`poly-gate0a` CLI 尚未暴露線上 `--verify-clob-ctf` 參數，且正式運營可拒絕 `git_dirty: true`**
   - **位置**：`src/poly_arb/phase0/historical_audit.py:564`、`src/poly_arb/slow/template_verifier.py:1112-1144`
   - **說明**：`enrich_markets_with_clob_and_ctf` 已實作並通過測試，惟 `historical_audit.main()` 目前未提供 CLI 旗標自動拉取 CLOB／CTF 富化資料（報告中 `contracts_verified_pairs` 誠實顯示為 `0`）；另完成首次正式 `git commit` 後，可在非開發模式下校驗 `manifest["git_dirty"] is False`。
3. **R3-L3　高頻極端情況下之保守門檻（`miss_drag` 毛額累積與 `skipped_inflight_delta` 重試次數）**
   - **位置**：`src/poly_arb/phase0/gate0b_simulator.py:1118-1120`、`src/poly_arb/phase0/book_recorder.py:1091`
   - **說明**：模擬器將每筆期望漏腿成本毛額寫入 `realized_loss_events`（未對沖已實現盈利，僅在單日滿額成交逾百筆時偏保守觸發停機）；REST 校驗遇在途 WS 更新時重試 2 次，極端高頻資產若連續 120s 無靜止瞬間會偏保守觸發 `checksum_stale`。

---

## 第三節：最終各軌道放行判定（Final Per-Track Verdict）

### 3.1 程式碼就緒度判定（Code Readiness Verdict）

| 軌道 | 程式碼審計判定 | 依據 |
| :--- | :---: | :--- |
| **1. Gate 0A 歷史簇級回放引擎（`historical_audit.py` + `template_verifier.py`）** | **`GO`（程式碼放行）** | `0` BLOCKER / `0` HIGH / `0` MEDIUM；Stage 2 三條 `$0.00` 繞過路徑已封死，真實快取 `7,750/7,750` 配對 100% 無損恢復，7 檔依賴雜湊與單調 `holdout_cutoff_utc` 驗簽完好。 |
| **2. Gate 0B 14 日實時只讀錄製器（`book_recorder.py`）** | **`GO`（程式碼放行）** | `0` BLOCKER / `0` HIGH / `0` MEDIUM；具備啟動驗凍、`clock_skew_s`、單調 `seq`、全量 L2、`delta_seq` 防幽靈覆寫、固定期限 60s 校驗、訂閱釘選、以及關閉後配對之最終結算／爭議輪詢閉環。 |
| **3. Gate 0B `$2,000` 全狀態模擬器（`gate0b_simulator.py` + `pricing.py`）** | **`GO`（程式碼放行）** | `0` BLOCKER / `0` HIGH / `0` MEDIUM；已強制綁定 Gate 0A `GO` 與凍結簽章、`session_start` 重啟清零、回溯排除 `book_taint.from_ts_ms`、剔除殭屍倉位收益、穩定 Bid 深度可售校驗與 `[tick, p_lim]` 買入費用上界。 |

### 3.2 啟動正式 14 日計時前之運維前置步驟（Pre-Launch Operational Checklist）

程式碼層已達生產級 Phase 0 證偽標準；在目標合規雲端機房正式啟動 14 日計時前，僅須依序完成以下標準運維動作：
1. **Git 提交與乾淨重凍**：獲使用者批准後執行 `git add` 與 `git commit`，再以明確時間切分點執行 `.venv/bin/poly-freeze-parser --refreeze --reason "Clean commit before Phase 0 launch" --holdout-cutoff-utc <ISO_UTC>`（使 `git_dirty` 轉為 `false`）。
2. **Day-0 機房實測**：於候選機房執行 `.venv/bin/poly-day0-probe --samples 20`，確認 `verdict == "PASS"`（`blocked: false`、`p99 <= 2000ms`、`median_abs_clock_skew_s <= 2.0s`）。
3. **擴大歷史樣本跑通 Gate 0A**：現有本地煙霧快取 `closed_crypto_400.jsonl` 僅涵蓋 2 天共 `50` 個獨立簇（低於 `k=0` 所需之 `N_c >= 119`，故現有快取報告正確維持數據層 `NO-GO`）；正式上線時擴大 `--max-events` 抓取跨越多週之歷史樣本，確認樣本外 `final_verdict == "GO"` 後即可無縫銜接 14 日錄製與 Gate 0B 回放。
