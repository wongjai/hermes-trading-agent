我沒有修改任何檔案。這個環境沒有寫檔或退出計畫模式的工具，也沒有 shell，所以報告直接寫在回覆裡。我也沒有執行測試，沒有重算 `parser_freeze.json` 的 SHA-256。

我讀過 BLUEPRINT 全文、`pyproject.toml`、兩份 config、`src/` 全部 17 個 `.py`（含 4 個 `__init__`）和 5 個測試檔。我沒有讀 `audits/phase0_*_review.md`，以免被先前的審計影響。

每條發現附三種標記：
- **來源**：`[偏離]` 是程式碼偏離 blueprint。`[規格]` 是程式碼與 blueprint 字面一致，但 blueprint 本身有問題。`[待驗證]` 是我在唯讀環境無法證實，請當成假設。
- **觸及**：`Phase0` 表示目前 Phase 0 的呼叫路徑會碰到。`API` 表示目前沒有呼叫者碰到，但重用會出事。
- **偏向**：對 Gate 0B 的 $/日，`↑` 是高估，`↓` 是低估。

BLOCKER 的定義是：放過不安全的 pair，或遺失 14 日錄製無法補回的資料。模擬器的錯誤可在回放時修，所以列為 HIGH。

## 一、各軌道放行判定

| 軌道 | 判定 | 原因 |
|---|---|---|
| 歷史回放（Gate 0A） | **不放行** | B-1、B-2、H-1 |
| 14 日錄製器 | **不放行** | B-3、B-4、H-3、H-12 |
| Gate 0B 模擬器 | 不擋錄製，但在 H-4 到 H-9 修好前，GO 結論無效 | 見下 |

模擬器現有缺陷幾乎都往高估偏。所以現在模擬器給出的 **NO-GO 仍可信，GO 不可信**。

## 二、已核對無誤的項目

- **MinEdge 與 NPV 等價**：我手推了 `MinEdge ⇔ NPV>0`，賠率比 `p/(1−p)·ℓ` 方向正確。`pricing.py:94-125` 與 `test_min_edge_and_unit_npv_odds_ratio_equivalence` 一致。
- **§5.1 風控表**：Phase 2 與 Phase 3 兩組數字都對。
- **Clopper–Pearson**：`k=0` 的閉式解和 `k≥1` 的二分法都正確。
- **九格派彩**：與 `is_payout_mismatch` 一致。
- **零私鑰邊界**：`src/` 全文 grep 沒有 `.post(`、`environ`、簽名函式庫或私鑰。依賴只有 httpx、websockets、PyYAML。WS 只送訂閱和 `PING`。這個邊界成立，但只靠慣例，沒有測試守住。

## 三、BLOCKER

**B-1　Stage 2 不強制「起始窗」，可放行異窗 pair** `template_verifier.py:322-324, 60-63, 371-409` ｜ [偏離｜Phase0]
- `missing_time_window` 是死碼。`end_date_iso` 在 Stage 1 已強制非空，所以 `not tw_label and not end_date` 永不成立。
- `created_at_iso` 與 Gamma `startDate` 從未比較。
- 「相對起點」只靠 `_MARKET_CREATION_WINDOW_RE` 辨識 `from/between/since … creation of this market`，換句話說法就漏。
- 反例：同 event、同 `endDate=12-31`。A 是「reach $100k」，11-01 建立。B 是「reach $90k」，12-20 建立。描述寫「…starting when this market opens… through 11:59 PM ET Dec 31」。
- 此例通過所有檢查（遮罩後文字相同、`cluster_key` 相同）。BTC 11-15 觸及 100k 後回落，A=YES，B 窗口從 12-20 起所以 B=NO，派彩 $0.00。
- 修復：
  1. `verify_monotonic_pair` 加 `created_at`（或 `startDate`）相等的硬條件。
  2. 描述中沒有可解析的絕對起訖時間就拒絕。
  3. 刪掉死碼，改成真正的起始窗解析。

**B-2　SHA-256 凍結可輕易繞過，也不可稽核** `template_verifier.py:516-577`、`historical_audit.py:182-183, 369-377` ｜ [偏離｜Phase0]
- 範圍太窄：只 hash 單一檔案。真正決定結果的 `metadata.normalize_rules_text`、`gamma_crawler`（含 `_parse_oracle_state`）、`stats`、`models`、`historical_audit.evaluate_pair_settlement` 都不在內。改 `_parse_oracle_state` 把爭議單變成乾淨單，凍結檢查照過。
- manifest 可隨手重寫：
  - `poly-freeze-parser --freeze` 無條件覆寫，看過結果後可重凍。
  - `--manifest /tmp/x.json` 可指向自己產生的 manifest。
- `run_historical_audit_on_events(freeze_verified=…)` 是呼叫者自報（測試傳 `"deadbeef"` 和 `True`）。
- `config/` 與 `src/` 目前都是 untracked，沒有 commit 可證明凍結早於看資料。
- 修復：
  1. 凍結對象改為「解析關鍵檔案集合」的 hash，或 git tree hash。
  2. 凍結前先 commit 並打 tag，manifest 記錄 `git_commit`、`holdout_cutoff`。
  3. `--freeze` 遇到既有 manifest 時拒絕，除非 `--refreeze --reason`，並寫入 append-only 的 `freeze_history`。
  4. `freeze_verified` 改由 runner 內部算，不接受外部參數。
- [待驗證] 我無法重算 SHA，請審計後執行 `poly-freeze-parser --verify`。

**B-3　REST 校驗的「重同步」會用舊快照覆寫較新的本地簿；「凍結」是空操作** `book_recorder.py:353-371`（`:362` 與 `:78`）｜ [偏離｜Phase0｜偏向 ↑]
- 反例：
  1. t0 送出 REST `/book`，伺服器快照含 ask 0.42×100。
  2. t0+40ms，WS delta 把 0.42 清為 0。
  3. t0+120ms REST 回來，本地簽名與 REST 不同，判定 mismatch，`apply_snapshot(rest_snap)` 覆寫本地簿，把已被吃掉的 0.42×100 復活。
  4. 這個幽靈檔位直到下一個觸及 0.42 的 delta 才消失，並被寫進永久紀錄。
- `frozen_for_resync=True` 在下一行就被 `apply_snapshot` 清掉，沒有任何凍結期。
- 模擬器完全忽略 `checksum_result`，所以回放時不會排除 mismatch 之前的失真窗口。
- 修復：
  1. 每個 asset 加 `delta_seq` 計數。呼叫 REST 前後若 `delta_seq` 變了，這次比較視為無效並重試。
  2. 確認 mismatch 後寫 `book_taint{asset,from=last_ok_ts}`，用 WS 重訂閱取新 `book`，不用 REST 覆寫本地狀態。
  3. 模擬器對 taint 窗口內的 asset 禁止成交。

**B-4　紀錄格式事後無法可靠重放，錄下去就補不回來** ｜ [偏離｜Phase0]
- 沒有單調序號。模擬器 `gate0b_simulator.py:67` 用 `ts_ms` 重排。
- 時間戳是掛鐘，且被回填：
  - `meta_snapshot` 與 `geoblock` 的 `ts_ms` 取自 `_refresh_metadata_once` 開頭（`book_recorder.py:245`），寫入時已晚數秒到數十秒。
  - 回放時產生前視偏差，NTP 跳變也會亂序。
- `book_delta` 沒有保存交易所 `timestamp` 與 `hash`（`:443-447`），§4.1(b)「無序號斷層」事後無法驗證。
- 描述全文、parser SHA、原始 `umaResolutionStatus(es)`、`outcomePrices` 都沒存。parser 一改，事後無法重跑 Stage 2；oracle 邏輯一改，也無法重放。
- 錄製器啟動時沒有呼叫 `verify_freeze_manifest`。
- 修復：
  1. 每筆紀錄加 `seq`（單調遞增）、`recv_mono_ns`、原始 `exch_ts` 與 `hash`。
  2. `meta_snapshot` 以寫入時間為準。
  3. 首筆記錄 `{parser_sha256, git_commit, config_sha256, ntp_offset}`。
  4. `meta_snapshot` 存 pair 的描述全文與原始 UMA 欄位。
  5. 啟動時驗證凍結。

## 四、HIGH

**H-1　Gate 0A 判決口徑有洞** ｜ [規格＋偏離｜Phase0]
- `stats.py:124-143`：NO-GO 只在 `k≥1` 時成立。`k=0` 且 50≤N_c<119 時，UCB95 是 0.058 到 0.0252，卻回傳 GO。`N_c=100,k=0` 得 `p_m=0.0295>0.025`，而測試 `test_stats_and_payout.py:53-56` 把這個結果釘成預期。
- `p_m=0.0295` 時 MinEdge 約 0.036，遠高於 `e_abs=0.02`，大部分薄利差已經死了，卻發出 GO。
- 另外幾個口徑問題：
  - `historical_audit.py:142-143`：resolved_only 把非乾淨簇從分子和分母都剔除，是倖存者偏差。
  - `:192-193`：頭條判決用全樣本，OOS 只有加 `--holdout-cutoff-utc` 才算（`:229`）。
  - `:413`：`return 0` 不論判決。
  - 沒有單一 final verdict，也沒有輸入資料集 hash。
  - 預設抓最新 400 個 crypto 事件，OOS 幾乎湊不到 50 簇。
  - 剛 closed 但尚未結算的簇被當作錯配（右截斷）。
- 修復：
  1. `p_m_eff > max_pm_go` 一律 NO-GO（等價於 `k=0` 時要求 N_c≥119）。
  2. `final = worst(OOS resolved, OOS conservative)`。
  3. cutoff 在凍結時寫進 manifest，審計時不符就拒絕。
  4. 加 `--min-age-days` 排除未達結算窗的簇。
  5. 非 GO 回非零退出碼。
  6. 報告記錄輸入 JSONL 的 hash。

**H-2　空 bid 簿繞過「可賣性」檢查** `pricing.py:193-197, 464-469` ｜ [偏離｜Phase0｜↑]
- `unwind_floor=0`（無 bid，或 `round_down(0.01×0.95, 0.01)=0`）時，`:466` 的 `floor > ZERO and …` 整段跳過。這會放行根本賣不出去的首腿。
- 反例：NO(A) 的 ask 是 0.30，bid 為空，仍然通過。
- 修復：`require_unwind_sellable=True` 時，`floor<=0` 直接視為不可賣。

**H-3　`first_seen` 比較方向反了，閃現誘餌可繞過 300ms 濾網** `book_recorder.py:61, 67`（對照 `:87`）｜ [偏離｜Phase0｜↑（誘餌）＋↓（部分成交後被重置）]
- `apply_snapshot` 用 `lv.size >= prev` 保留舊 `first_seen`；`apply_level_delta` 用 `size <= prev`。快照那條方向相反。
- 反例：ask 0.42×5 已掛 10 秒，`book` 快照變成 ×500，這 495 股立刻被當成穩定。部分成交後的 `book` 則會把已穩定檔位重置。
- 模擬器重用同一個類別，所以同樣受影響。
- 修復：兩處改 `<=`。更嚴謹的做法是記錄 `stable_size`，只讓已存活超過 300ms 的那部分股數算穩定。

**H-4　SUSPECT_HOLD 在模擬器裡同一 tick 解除，觸發當下仍以半倉成交** `gate0b_simulator.py:480-496` ｜ [偏離｜Phase0｜↑，最危險的一條]
- `observe` 觸發後馬上呼叫 `resolve_verification(clean=meta.oracle_clean…)`。它是靜態值，除非已 DISPUTED，否則永遠是 True。結果狀態直接進 `COOLDOWN_HALF_CAP`，`allow_entry=True`，半倉成交（`:498-518`）。
- 這等於把 §3.3 要擋的異常價差尖峰以半倉吃下，也就是最容易產生「利潤」的逆選擇樣本。
- 修復：
  1. 觸發時設 `hold_until=ts+T_verify`（至少一個 `meta_snapshot` 週期）。
  2. 用該時間點之後的第一個 `meta_snapshot` 與 `metadata_anomaly` 決定是否乾淨。
  3. 觸發當 tick 不成交。

**H-5　自身消耗的共享 token 深度被任何 delta 重置，同一批深度可重複成交** `gate0b_simulator.py:383, 398` ｜ [偏離｜Phase0｜↑]
- 反例：T_SHARED ask 0.48×80，p1 在 1.0s 吃 75 股。1.3s 時一個觸及該 token 其他價位的 delta 讓 `consumed=0`，p2 再吃 75 股。80 股的深度被買了 150 股。
- 修復：改成 `consumed[token][price]`，有效量 `max(0, recorded_size − consumed)`，該價位從簿上消失時才清零。

**H-6　MAX_IN_FLIGHT=1 的釋放時點太早** `gate0b_simulator.py:560` ｜ [偏離｜Phase0｜↑]
- 模擬器用 `ts+max(200ms, 2×RTT)` 釋放。§4.2 要到 `HEDGED_CONFIRMED`（兩腿鏈上確認）才釋放。
- Polygon 確認時間 [待驗證]，可能是數秒到數十秒。
- 反例：模擬器能在 1 秒內連續成交 5 個 pair，真實系統一次只能一個。
- 修復：加 `confirm_latency_s` 參數，基準取保守值（例如 30s），並做敏感度輸出。

**H-7　延遲競爭扣減偏樂觀** `gate0b_simulator.py:317, 424, 446-457` ｜ [偏離｜Phase0｜↑]
- 用「最近一筆 ws_ping RTT」，不是 p95。單筆 25ms 就得到 325ms 窗口。
- 兩腿用同一個窗口，但 leg2 要等 leg1 成交與 WAL commit，實際約 2×RTT+300ms 以上。
- 量的是 WS PING，不是 CLOB REST 下單延遲 [待驗證]。
- 修復：
  1. RTT 取近期 p95。
  2. leg2 窗口等於 leg1 窗口加 leg2 的 RTT 與處理時間。
  3. 另加一個「REST 下單延遲」的參數。

**H-8　日均口徑是「存量部署的應計利潤」，不是穩態流量；`p_m` 可被覆寫；沒有 Gate 0A 前置條件** `gate0b_simulator.py:529-534, 562-565, 690-695, 713` ｜ [偏離＋規格｜Phase0｜↑]
- 反例：t0 時已存在的 20 個錯價 pair，每個 $80、T_rem 30 日、預期淨利 $1.5，首日全部成交（共 $1,600）。現金鎖死後之後都是 `insufficient_free_cash`。利潤合計約 $30，除以 14 日得 $2.1/日，判 GO，但穩態流量可能接近 0。
- 分子在進場時就認列，包含到期日遠超過 14 日的部位（`matured_*` 有算但不用於判決）。
- `--p-m 0.001` 可低於地板 0.005。不傳 `--gate0a-report` 時預設 0.005，且不檢查 Gate 0A 是否 GO。
- `main()` 總是 `return 0`。
- 修復：
  1. 報告 `r_dep = Σexp_net / Σ(cost×T_rem/365)`，再用 §7.2 恆等式 `NAV×ū×r_dep/365` 換算日均。
  2. 另算「t0+24h 之後才首次出現的機會」的流量。
  3. `p_m = max(floor, …)` 對覆寫值同樣適用。
  4. 要求 Gate 0A 的 `final==GO` 且 `parser_sha256` 吻合。
  5. 非 GO 回非零退出碼。

**H-9　模擬器沒有實作 §3.2 租約與 §4.1 活性，且失效時預設放行** `gate0b_simulator.py:322-357, 407-412` ｜ [偏離｜Phase0｜↑]
- `meta_refresh_error` 被忽略，`pairs` 永遠沿用上一份，沒有「距上次成功刷新 ≤90s」的檢查。
- `last_ws_pong_ms is not None and …` 與 `last_geoblock_ms is not None and …`：紀錄缺失時檢查整段跳過（fail-open）。
- `ws_disconnected` 與 `ws_ping_timeout` 紀錄不處理，斷線後 15 秒內仍可在舊簿上成交。
- 修復：
  1. 加 `meta_age ≤ 90s` 閘。
  2. 無 pong 或無 geoblock 紀錄時預設拒絕。
  3. 處理 `ws_disconnected` 與 taint 紀錄。

**H-10　§3.2 第 3 層預言機狀態有盲窗，ancillary 檢查是死碼** `gamma_crawler.py:105-107`、`metadata.py:146-161` ｜ [偏離｜Phase0 路徑可達，結果恆為不觸發]
- `yes_payout` 只有 `status==RESOLVED` 才填，`PROPOSED` 時為 `None`。「A 先於 B 提議 YES」要等到終局 RESOLVED 才偵測得到，提議到結算之間（liveness 窗口 [待驗證]）是盲區，這正是 R-02 要封的情境。
- `ancillary_data_hash` 永遠是 `""`，`metadata.py:146/149` 要求兩邊都非空才比較，所以永不觸發。
- Phase 0 沒有鏈上 UMA 輪詢。
- 測試手填 `OracleState(PROPOSED, yes_payout=1)`，正式路徑根本產不出這種狀態。
- 修復：
  1. 讀 UMA 的 `proposedPrice` 與 `ancillaryData`。
  2. 缺基線或讀取失敗時按「未知，停止新倉」處理，不要放行。
  3. 錄製器先存原始欄位，之後才能重放（見 B-4）。

**H-11　`resolve_verification` 無狀態守衛，可讓 QUARANTINED 復活** `suspect_hold.py:160-200` ｜ [偏離｜API，Phase 0 未觸及]
- 反例：配對已是 `QUARANTINED`，一個遲到的乾淨核驗結果呼叫 `resolve_verification(True)`，狀態被覆寫為 `COOLDOWN_HALF_CAP` 且 `allow_entry=True`。
- `MANUAL_HOLD_LOCKED` 在觸發記錄已超過 1 小時（被修剪）時，也會被同樣方式覆寫。
- 另外，`QUARANTINED` 只能由此函式設定，tracker 沒有對外的 `quarantine()` 入口。
- 修復：函式開頭加 `if st.status is not SUSPECT_HOLD: return 當前決策`，並新增 `quarantine(pair_id)`。

**H-12　錄製器的訂閱集合不穩定，每次變動都斷線重連** `book_recorder.py:272-277, 330-332, 482` ｜ [偏離｜Phase0]
- 以 `volume24hr` 取前 200 個事件，再在 200 個 token 處 `break`，截斷依 `s2.pairs` 的字典順序，每輪可能不同。
- token 集合一變就觸發 WS 全斷線重連，期間本地簿是舊的，也沒有 taint 標記。
- 被截掉的 pair 沒有盤口紀錄，事後補不回來。
- 修復：
  1. 以 `(pair_id)` 排序後固定截斷，或只增不減。
  2. 用 WS 動態訂閱，不要重連。
  3. 每次重連寫 `ws_gap{asset,from,to}`。

## 五、MEDIUM

- **M-1　餵給 SUSPECT_HOLD 的 `unit_edge` 受帳戶狀態影響** `pricing.py:359-360, 319`、`gate0b_simulator.py:480-486`：現金耗盡時 `_reject` 預設 `c_unit=ONE`，`unit_edge=0`，tracker 看到「無套利」，現金釋放後出現假的 Trigger 1，持續異常價差的 30 秒計時也永遠不啟動（偏向不定）。修復：另用固定參考股數、只看市場本身的 edge 餵 tracker。
- **M-2　Stage 2 必要欄位與單腿上限對稱性**
  - 候選 K 線週期可為 `"unspecified"`（`template_verifier.py:263`）。
  - `edge_clauses` 可為空 tuple（`:327`）。真實描述（`_REAL_HOURLY_DESC`）本身沒有 50-50 條款，所以「必須非空」會把真實市場全拒掉，這是 [規格] 與實作的衝突，需要先決定。
  - 單腿上限與 $1.05 可賣性只套在首腿（`pricing.py:461-469`），但 §4.2 的 R-04 路徑會讓 leg2 成為 held leg。反例：leg1 ask 0.30 買 88 股 = $26.4，leg2 ask 0.60 = $52.8，合計 $79.2 通過 $80 上限，首腿 1→2 通過，但 leg2 的 $52.8 超過 $45 單腿上限。
  - 修復：單腿上限與可賣性對兩腿都檢查。
- **M-3　簇獨立性與 `cluster_key` 未正規化**：`models.py:123-126` 與 `gamma_crawler.py:233` 用原始 `endDate` 字串。`…00Z` 與 `…00.000Z` 會被當成兩個簇，N_c 虛增，反保守。另外 24 個每小時簇共用同一條 BTC 價格路徑與同一批 UMA 提議者，視為獨立是 [規格] 問題。修復：`cluster_key` 用 UTC 正規化，報告同時列出「不同日」與「不同 series」的簇數。
- **M-4　Stage 1 的費率與身分欄位**
  - `feesEnabled` 缺失或為 false、但 `takerBaseFee>0` 時，`pricing.py:42` 把費用視為 0（`gamma_crawler.py:135-141`）。這個欄位語意 [待驗證]，修復為 fail-conservative：`fees_enabled = … or taker_bps>0`。
  - `collateral`、`ctf`、`exchange` 位址是從 config 蓋上去的，不是觀測值，所以 §1.1「同 collateral」的檢查（`template_verifier.py:379-385`）恆為真。合約位址本身 [待驗證]。
  - `int(m.get("takerBaseFee") or 0)` 遇到非數字字串會讓整批爬取崩潰。
- **M-5　買入費用不是「保證」下界** `pricing.py:31-54, 186-188`：費用以最差限價 `p_lim` 計算。對 `exponent=1`，`fee_shares=C·r·(1−p)` 隨價格遞減，最差限價給出的反而是最小費用。反例：asks 0.40×50 與 0.44×50，費率 r，`p_lim=0.44`。真實是 `r(50×0.60+50×0.56)=58r`，程式算 `100×r×0.56=56r`；若 FOK 實際只在 0.40 成交，是 `60r`。量級小，但「保證淨股數」被高估。[待驗證]：費率公式與週期以實際文件為準。修復：對區間 `[best_ask, p_lim]` 取費用上界。
- **M-6　賣出費用函式沒被使用** `pricing.py:57-72`：`compute_sell_fee_usdc` 全專案無呼叫者，§4.1「賣出扣費」沒有進入可賣性或 `ℓ_miss` 的任何計算。
- **M-7　API 隱患：`now_ts_ms=None` 時 300ms 濾網整個失效** `pricing.py:148, 164, 295`，加上 `BookLevel.first_seen_ts_ms` 預設為 0（`models.py:181`）｜ [偏離｜API]。模擬器永遠傳 `ts_ms`，目前不會觸發。修復：預設值改為必填。
- **M-8　metadata 轉換用滾動基線，且無閂鎖** `book_recorder.py:308-313`、`metadata.py:101-183`：`_prev_pair_meta` 每次被覆寫，隔一輪後 `quarantine` 就會回到 False。基線應是授權當下的 hash。另外 `normalize_rules_text` 會吃掉空白與智慧引號，與 §3.2「任何 1 byte 變更」略有出入 [規格]。
- **M-9　資料可用性與覆蓋率**
  - `duration_days` 是首尾時間差（`gate0b_simulator.py:273-276`），錄製器停了 7 天也能滿足 ≥14 日。修復：加有效覆蓋率與斷檔報告，要求有效覆蓋率 ≥95%。
  - `load_recorded_events` 讀到被截斷的 gzip 尾巴會丟 `EOFError`，整天資料不可讀（`:62-66`）。應捕捉並保留已讀部分。
  - 全部讀進 RAM，加上每個事件複製一份 ask map（`:112-168`）。200 token 的 14 日量可能到數十 GB，這是我的估算 [待驗證]，應改為串流。
- **M-10　REST 校驗的實際週期與 WS 活性判定**
  - 200 個 token 逐一請求，實際週期約 60+N×(RTT+50ms)，遠超 60 秒（`book_recorder.py:340-379`）。
  - PONG 逾時只在 `recv` 逾時分支檢查（`:489-497`）。流量持續進來時，沒收到 PONG 永遠不被發現，也不會再送 PING。模擬器就會因 `ws_not_alive` 拒單（偏向 ↓）。
- **M-11　規格內部不一致**：§0 表格寫 `>= $1.50/日`，§7.3 與 config 寫 `$1.00`，§7.2 預期值是 `$0.99/日`（`2000×0.6×0.30/365=0.986`）。blueprint 自己的基準情境就低於 §7.3 的淘汰線；要過線需要 `r_dep ≥ 30.4%`。程式依 §7.3 實作。請先決定採哪個數字。
- **M-12　Day-0 探針太弱** `day0_probe.py:99-118, 57-73`：預設 10 個樣本，p99 沒有統計意義。`probe_tokens` 為空或 PONG 逾時會直接拋 traceback（回傳碼 1，不是 FAIL）。時鐘偏差用整數秒的 `/time`，精度只有 ±1 秒，也不在 PASS 條件內。
- **M-13　測試命名超出實際覆蓋**：`test_gate0b_simulator_shared_depth_latency_deduction_and_lockup` 只有一個 pair，沒有測共享深度，也沒有測到期鎖定。沒有測試涵蓋 H-2、H-3、H-4、H-5、H-11 與 B-3。

## 六、LOW

- `stats.py:111`：UCB 量化到 6 位小數時是四捨五入，邊界處可能向下取整（0.0250004→0.025000 會過線）。應向上取整。
- `pair_id` 只取 `condition_id[:10]`（約 32 位元，兩半合起來 64 位元），目前碰撞機率可忽略，但它是 tracker 的 key。
- `_get_json` 在 `max_retries=0` 時會 `NameError`（`polymarket_ro.py:112`）。
- `httpx` 預設 `trust_env=True`，環境有代理時 geoblock 測到的是代理 IP，不是機器 IP。
- `book_recorder.py:250` 把整個 geoblock 回應（含 IP）寫進錄製檔；`data/` 已在 `.gitignore`，但分享錄製檔時會洩漏。
- `_parse_oracle_state` 對 `RESOLVED` 不要求 `outcomePrices` 為離散值。`0.9995` 對 `1` 會被判成假錯配（方向保守）。
- `umaResolutionStatuses` 歷史含 `disputed` 時永遠判 DISPUTED，偏保守 [待驗證]。
- 模擬器只在簿有事件時評估，不會在 +300ms 補評估，漏掉穩定後才可成交的機會（偏向 ↓）。
- 模擬器不處理 `tick_size_change` 紀錄。
- `_apply_latency_competition_filter` 把撤單也算成被搶單（偏向 ↓，保守）。

## 七、建議的放行順序

錄製器選 universe 時用的是目前的 parser，而且沒存描述與 parser SHA。錄製開始後再改 parser，等於要重錄。順序應該是：

1. **先修 parser**：B-1、M-2（必要欄位）。
2. **再重凍結**：B-2。先 commit，打 tag，manifest 寫入 `git_commit` 與 `holdout_cutoff`，之後才能跑任何歷史資料。
3. **修錄製器並啟動**：B-3、B-4、H-3、H-12。啟動時驗證凍結，首筆記錄 parser SHA。
4. **同時跑 Gate 0A**：H-1、H-10 的判決口徑要先定好，再看結果。
5. **錄製期間修模擬器**：H-4 到 H-9、M-1、M-9。先用短期錄製的資料驗證，再用 14 日資料出正式判決。
6. **待你決定**：M-11 的淘汰線數字，以及 M-2 的 50-50 條款要求是否照字面執行。

## 八、總評

**不可放行**進入正式 14 日錄製與深度歷史回放。

數學核心（NPV、MinEdge、九格、Clopper–Pearson、風控表、零私鑰邊界）是對的。要先處理的是四個 BLOCKER：

- **B-1**：Stage 2 可放行異窗 pair。
- **B-2**：凍結鎖形同虛設。
- **B-3、B-4**：錄製器會寫入失真的簿，而且格式讓回放無法重現順序與來源。

這四個都集中在 Phase 0 的資料源頭，錄下去就補不回來，所以必須在啟動前修好。模擬器的缺陷大多可在回放階段修，但修好之前，只有它的 NO-GO 結論可信。
