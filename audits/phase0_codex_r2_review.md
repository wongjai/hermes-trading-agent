# Phase 0 第二輪 Codex（`gpt-6.2-astra @ max`）對抗式 PoC 審計紀錄與閉環摘要

- **審計引擎**：`codex exec -m gpt-6.2-astra -c model_reasoning_effort="max" -s read-only`
- **執行狀態**：累計消耗 `746,650` tokens 並執行 52 組對抗式 Python PoC（完整原始沙盒輸出錄於本機 `/tmp/codex_r2_review.stderr`），於最終彙寫階段觸及官方配額上限（`ERROR: You’ve hit your usage limit`）；本文件忠實記錄由該次實測日誌中抽取之全部 10 組可重現缺陷（`CX-1..CX-10`）與對應 Swarm 修復閉環結果。

## 抽取自 Codex 52 組實測 PoC 之缺陷與閉環清單

| 編號 | Codex PoC 編號 | 實測觸發缺陷摘要 | 修復檔案與閉環驗證 | 狀態 |
| :--- | :---: | :--- | :--- | :---: |
| **CX-1** | `#59, #179` | 次段 `resolution source` 尾句夾帶條件（`Only candles opening at the strike qualify.`、`Odd strikes use Kraken candles.`）繞過段落正則 | `src/poly_arb/slow/template_verifier.py`：改逐句切分（保護 URL）並強制每句命中嚴格錨定白名單（同時閉環 Carbon `R3-L1`） | `CLOSED` |
| **CX-2** | `#59, #74` | (1) 同 token ID (`17, 17`) 配對；(2) URL path 大小寫被摺疊；(3) 描述行內 `$46000` vs `45800%` 單位不一致被遮罩混同；(4) 不存在之紐約夏令時 `Mar 8 2:30AM ET` 未拒；(5) 標題含兩個衝突時間 | `src/poly_arb/slow/template_verifier.py`：強制 4 個 token 互異、`urlsplit` 僅小寫 scheme/host、保留單位遮罩（`$<STRIKE>` / `<STRIKE>%`）、DST 雙向回推驗證、拒絕多時間標題 | `CLOSED` |
| **CX-3** | `#63, #91, #96, #192` | (1) 改 Gamma `endDate` 1 秒將同一 K 線膨脹為 119 簇；(2) 空白 `series: [{"slug": " "}]` 未觸發 fallback；(3) `as_of_utc` 仍放行未來已關閉事件；(4) `closed=False` 過期爭議盤被前 400 個未來市場淹沒 | `models.py`、`gamma_crawler.py`、`template_verifier.py`、`historical_audit.py`：簇鍵錨定 `window_end_utc`、strip 空白 slug、嚴格拒 `end_date_utc > as_of_utc`、`closed=False` 按 `order=endDate&ascending=true` 分頁 | `CLOSED` |
| **CX-4** | `#63, #170, #171` | `enrich_markets_with_clob_and_ctf` 未剔除 `outcome_slot_count=3`、CLOB 錯配仍標 `verified=True`、未以連續 `payout_numerators/denominator` 覆寫派彩且 `denom=0` 未覆寫為 `UNRESOLVED` | `src/poly_arb/slow/gamma_crawler.py`、`historical_audit.py`：嚴格過濾非二元／CLOB 錯配市場，依鏈上 CTF 精確覆寫 `[0, 1]` 連續派彩或 `UNRESOLVED` | `CLOSED` |
| **CX-5** | `#61, #76, #92` | (1) 簽單賣出名義額 `5 * $0.19 = $0.95 < $1.05` 仍通過；(2) 粗粒度股數網格跳過淺盤 `12` 股套利；(3) 83 筆碎單進位誤差超過固定 `10 * MICRO` 緩衝 | `src/poly_arb/pricing.py`：要求 `required_shares * worst_bid_floor >= $1.05`、加入累計 Ask 檔位與最低名義額斷點、動態微單進位緩衝 | `CLOSED` |
| **CX-6** | `#69, #169` | (1) `verify_clob_market_structure` 對字串 `"false"` 用 `bool()` 誤判 `True`；(2) `day0_probe` 對 `blocked: None` 放行且先四捨五入 `2000.004ms -> 2000.0ms` | `polymarket_ro.py`、`day0_probe.py`：嚴格 `_parse_bool`、`blocked is not False` fail-closed、未捨入 `p99` 與 `median_skew` 比較 | `CLOSED` |
| **CX-7** | `#78` | `compute_market_reference_edge` 將 `$0.95 x 300` 非套利高價 Ask 計入深度觸發假 `SUSPECT_HOLD` | `src/poly_arb/pricing.py`：僅累計價位 `<= 1 - other_best_ask - edge_abs_floor` 之有效套利 Ask 深度 | `CLOSED` |
| **CX-8** | `#59, #69, #90` | (1) CTF `denom=0` 仍退回 Gamma `RESOLVED`；(2) REST 校驗期間替換 `_books[tok]` 或 `ws_epoch` 變更仍輸出 `matched=True`；(3) `ancillary` 由 `"" -> "first" -> "second"` 未閂鎖 | `src/poly_arb/phase0/book_recorder.py`：CTF `denom=0` 強制 `UNRESOLVED`、校驗比對物件身份＋`ws_epoch`＋`delta_seq`、首次非空 `ancillary` 即時閂鎖 | `CLOSED` |
| **CX-9** | `#64, #65, #72, #77, #180, #189, #190` | (1) 隔離倉＋`peak_drawdown_halt` 仍拿 `GO`；(2) 單筆無關 token `checksum_result` 繞過 14 日校驗；(3) `gate0a_report` 缺 `freeze_verified` 仍拿 `GO`；(4) `matured_positions == 0` 仍拿 `GO` 且缺明確派彩時默認 `$1.00` | `src/poly_arb/phase0/gate0b_simulator.py`：隔離倉應計 `<= $0`、`risk_halted` 或 `NAV < initial` 一律 `NO-GO`、逐成交資產強制新鮮校驗、嚴格 `is True` 驗凍、禁止無明確 `(a_s, b_s)` 結算並要求 `matured_positions >= 1` | `CLOSED` |
| **CX-10** | `#71, #79, #80..#85, #163` | (1) `ws_ping` 空 `{}` 或 `within_budget=False` 仍判存活；(2) 延遲 `meta_snapshot` 覆寫較新 `tick_size_change` 且接受 200s 舊快照；(3) `PYTHONHASHSEED` 影響成交順序；(4) `p_m=1` 拋 `ValueError`、`ws_unsubscribe` 重訂可重複買 80 股、缺 Bid `+300ms` 喚醒 | `src/poly_arb/phase0/gate0b_simulator.py`：嚴格 `ws_ping` 驗證、單調 `tick_updated_at_ms` 保護與 `min(ts, verified, req_start)` 租約、確定性排序、`p_m >= 1` 乾淨 `NO-GO`、跨退訂保留消耗深度、補齊 Bid `+300ms` 喚醒 | `CLOSED` |

## 閉環驗證結果
- 全套測試 `.venv/bin/pytest -v`：**74 passed, 0 failed（Exit Code `0`）**（含 `PYTHONHASHSEED=1` 與 `PYTHONHASHSEED=999` 確定性驗證）。
- 真實快取 `data/cache/closed_crypto_400.jsonl`：維持 **900/900** 市場解析、**7,750/7,750** 總配對、**850/850** 相鄰配對（`0` 誤殺）。
