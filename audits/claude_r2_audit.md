## 1. Defect Closure Status (`F-01`–`F-10`)

- F-01: CLOSED — 九格表、`R(s)=Q(1−a+b)` 同 `MinEdge` 算例（7/30/60 日 = `$0.0200`/`$0.0280`/`$0.0456`）復算全部吻合，`p_m` 已入門檻。`p_m` 校準方法另見 R-6。
- F-02: CLOSED — §1.1 已砍類型 B/C 同 `negRisk`，§3.1 Stage 1 強制 `negRisk=false`。簇 key 未定義見 R-7。
- F-03: OPEN（部分）— AST 硬閘、veto-only、100% `/trust` 已到位。但 §2.1 將 Telegram gateway 放喺 `poly-hermes`，`rules_hash_12` 同 nonce 全部經 Hermes 經手，LLM 進程可自行偽造 `/trust`（R-1）。
- F-04: CLOSED — 雙寫已消除，盲窗由 5 分鐘縮到 60–180s 且敞口受 pair/cluster cap 限制，處置樹已有。修補本身引入 R-2、R-3；處置樹參數缺失見 R-4。
- F-05: CLOSED — `PRE_SEND_LEG1` WAL、確定性 `order_hash`、`SUBMIT_UNKNOWN` 持鎖對帳，重複首腿路徑已消除。
- F-06: CLOSED — Limit+FOK、tick 監聽、`Q_hedged=min`、`C_max`、`$1.05` 均有規範；`$1.05` 同 `$20` cap 自洽（便宜腿下限約 `$0.0525`，同文中 `$0.055` 例子相符）。
- F-07: CLOSED — 無腦 FAK、未 `CONFIRMED` 賣貨、誘餌單三項已消除。新狀態機漏洞見 R-4。
- F-08: OPEN（部分）— 雙落單權已消除，在途 token 已豁免。但 §0 聲稱嘅 `mergePositions` 對帳喺 §5.2 完全冇條文，Tier-3 公式冇扣 Redeem/Merge，而且 watchdog 寫嘅旗標 executor 唔讀（R-5）。
- F-09: OPEN（部分）— §5.1 Phase 2 欄逐格復算正確，數字矛盾已消除。但替代機房未經驗證（R-8），兩條淘汰線不可判定或同 cap 表矛盾（R-6、R-7）。
- F-10: OPEN（部分）— `update_id` 去重、60s 時效、`halt_epoch` 綁定、本地旗標、`READONLY_SCAN` 還原已有。但有兩點未閉環：
  - `/resume` 嘅 `confirm_code` 同樣經 Hermes，可偽造（R-1）。
  - 還原只遞增 `ownership_epoch`，冇作廢 `trust_epoch`，舊檔會令已 `/ban` 或 `QUARANTINED` 嘅配對復活；對帳窗固定 7 日，唔係由備份 checkpoint 起計。

## 2. Regressions or Remaining `[BLOCKER]` / `[HIGH]` Findings

- **R-1 `[BLOCKER]`（阻 LIVE）人工簽核通道終止喺不可信進程**
  - 證據：§2.1 gateway 喺 `poly-hermes` 並「forwards signed operator commands」，但全文冇簽名方案。§6.2 冇講邊個進程驗 `chat.id`／`update_id`，而 `poly-hermes` 零 DB 寫入。nonce 同 `confirm_code` 來源未定義，審批卡又由 Hermes 推送。
  - Fix：指令 bot 搬去獨立非 LLM 進程（`poly-exec` 內或第四用戶，獨立 bot token），Hermes 只留報告 bot。nonce 由 broker 生成；增風險指令加營運者持有嘅 TOTP/HMAC，由 broker 驗證。

- **R-2 `[HIGH]`（Phase 0 + LIVE）`rules_hash` 混入易變欄位**
  - 證據：§3.2 hash 含 `minimum_tick_size`、`minimum_order_size`、`fee_rate_bps`、`uma_dispute_status`，任何變更即 `QUARANTINED` 兼撤銷授權。§4.1 卻視 `tick_size_change` 為常規事件。
  - 後果：階梯尾部價觸發 tick 切換，或者 touch 類市場 B 先行正常結算，都會令健康倉位入處置樹同要重新 `/trust`。
  - 另一漏洞：`lease_until = now_mono + 180s` 持久化後，主機 reboot 令 monotonic 歸零，舊租約會長期顯示有效（fail-open）。
  - Fix：拆三層。`rules_hash` 只含語義不可變欄位；`market_params_epoch` 管 tick／min size／fee，熱更新重算 sizing；`oracle_state` 獨立狀態機，只有 disputed 或異常先 quarantine。lease 綁 `boot_id`，或啟動時一律作廢。

- **R-3 `[HIGH]`（Phase 0）`SUSPECT_HOLD` 絕對門檻同 `MinEdge(T_eff)` 相撞**
  - 證據：按文中算例參數，`MinEdge > $0.03` 當 `T_eff` 超過約 33 日，`> $0.04` 當超過約 50 日。
  - Trigger 2（淨 Edge `> $0.03`、深度 `>= $200`、超過 30s）對 33 日以上配對覆蓋全部可交易區間。
  - Trigger 1（5s 內毛利擴 `> $0.04`）對 50 日以上配對，由無套利基線開窗必然觸發，直接否定 §4.2 偏好嘅「短暫滯後錯價」。
  - 解除要人工確認，但 §6.2 冇對應指令。§7.3 Part B gate 清單冇 `SUSPECT_HOLD`，容量會高估，淘汰線 2 偏向 GO。
  - Fix：門檻改為相對 `MinEdge(T_eff)`。觸發後自動強制重拉原文同鏈上狀態，hash 不變就限額放行，有變先要人工。納入 Scan/Replay/Live 共用 gate，Phase 0 記錄觸發頻率嚟定參數，並補解除指令。

- **R-4 `[HIGH]`（阻 LIVE）`LEG2_RESCUE_DECISION` 同退出路徑未閉合**
  - 反向不對稱：「一腿 `CONFIRMED`、另一腿 `FAILED`」入呢個狀態，但佢只以「持有 Leg 1」寫成。若 Leg 1 `FAILED`、Leg 2 `CONFIRMED`，照方案 B 字面會「無損返 `ABORTED_CLEAN`」，即係放鎖兼帶住裸 Leg 2 返 `IDLE`。
  - 方案 A 喺 Leg 1 仍係 `MATCHED` 時加碼，但成交、0 成交、timeout 之後嘅轉移全部冇寫，亦冇 WAL 預寫同 `SUBMIT_UNKNOWN`。
  - 「單次重讀盤口」之後先等 `CONFIRMED`（SLA 600s），到時用舊決定沽貨，冇重評方案 A。
  - 方案 B 賣單類型、時限、`MaxLoss` 所指參數未定義，同 §4.1「僅 Limit+FOK」衝突。§3.2 處置樹「按預設限價執行」冇狀態機，`MAX_QUARANTINE_EXIT_LOSS` 唔喺 §5.1。
  - Fix：以 `held_leg`／`missing_leg` 對稱重寫，`ABORTED_CLEAN` 前置條件改為「兩腿淨持倉皆為 0」。所有救倉同平倉單同樣 WAL-first 加 UNKNOWN 對帳。等 `CONFIRMED` 期間持續重評 A，之後再比較 A/B/C 並設 deadline。v1 隔離退出只准人工，參數入 §5.1。

- **R-5 `[HIGH]`（阻 LIVE）watchdog 同 executor 契約斷裂**
  - 旗標名唔一致：§2.2、§4.3、§6.2 executor 只查 `HARD_KILL`；§2.1、§5.1、§5.2 watchdog 只寫 `HARD_HALT`。照字面 watchdog 停機係 no-op。
  - 生命週期冇規定：`flags/` 目錄權限、邊個清除、watchdog 冇 DB 寫權時 `halt_epoch` 點遞增、broker 掛死時 `/kill` 由邊個落旗。圖中「Halt IPC」冇定義。
  - §1.1 Redeem/Merge 由「受控腳本／人工」執行，即係第二簽名者；帳本只得 broker 可寫，Tier-3 不變量 `Σ CONFIRMED q_net` 冇扣減項，Redeem/Merge 之後必誤觸停機。
  - Fix：統一旗標協議。executor 每輪查全部旗標；其他用戶可建不可刪；清除只經 `/resume`，由 broker 記錄並遞增 `halt_epoch`。Redeem/Merge 做成 broker 內 WAL-first intent，不變量改 token 級淨帳（買 − 賣 − merge − redeem）。

- **R-6 `[HIGH]`（Phase 0）淘汰線 1 冇統計效力，`MinEdge` 輸入不可觀測**
  - 證據：§7.3 只比較點估計 `p̂_m > 1%`，冇最少樣本、冇信賴上界。同一階梯配對高度相關，獨立樣本係簇數。
  - 量化：零事件下要至少 300 個獨立簇先支持 `p_m <= 1%`（95%）；60 個簇只得出上界約 4.9%。`p_m` 由 0.5% 升到 2% 就加 1.5¢ 門檻，等同成個 edge。
  - 「且無法由規則特徵事前剔除」容許事後加規則消除錯配，即係過擬合。
  - `p_miss`、`p_{j|i}`、`φ_leg` 喺 `READONLY_SCAN` 冇成交可量度，但 Part B 要用「100% 相同」嘅 `MinEdge`。
  - Fix：回放前凍結 `template_verifier` 版本 hash，事後加規則只可用 holdout 驗證。淘汰線改用簇級 Clopper–Pearson 95% 上界，`MinEdge` 用 `p_m = max(0.005, UCB95)`。設最少簇數，唔夠就判「不可判定」。為 `p_miss`／`φ_leg` 定明保守先驗兼出敏感度表。

- **R-7 `[HIGH]`（Phase 0）淘汰線 2 同 §5.1 cap 表、§7.2 經濟模型矛盾**
  - 證據：NAV `$1,500` 時 intent/pair/cluster 係 `$20`/`$40`/`$75`（絕對上限先綁）。70% 部署即 `$1,050`，要至少 14 個簇同時滿倉。
  - 量化：利潤上限約 `1,050 × 3% ÷ 30 日 ≈ $1.05/日`。`$8/日` 等於年化 195%，而 §7.2 假設 18–25%（`$0.74–$1.03/日`）。
  - 兩難：容量按實盤 cap 計，淘汰線 2 必然觸發；唔按 cap 計，量度嘅就唔係系統可捕捉嘅容量，違反三環境共用原則。
  - 「可部署總容量上限」冇計法。cluster key 未定義；Stage 1 要求同一 `oracle` 地址，若以 oracle 分簇則全戶上限 `$75`。
  - Fix：Part B 以模擬 `$1,500` 帳戶跑同一 risk gate（含 cap、資金鎖定至 `T_eff`、`MAX_IN_FLIGHT` 佔鎖時間）。門檻由模型推導（固定成本加 `h ×` 本金，約 `$1.1–$1.8/日`）。cap 表加 Phase 3 欄，cluster key 明文定義。

- **R-8 `[HIGH]`（Phase 0）量度前提未驗證**
  - Book freshness：§4.1 要求每腿 `last_book_update <= 1500ms` 且兩腿相差 `<= 500ms`。若 market WS 只喺變動時推送，靜態錯價會被判 stale，連同 300ms dwell 只剩 300–1500ms 可交易窗，Part B 會假性 NO-GO。
  - Fix：新鮮度改為連線級活性（PING/PONG、冇序號缺口、定期 REST snapshot 核對），取消跨腿 500ms 條件。Day-0 先實測 WS 語義。
  - 機房：`eu-west-4` 唔係 AWS region ID（GCP 先有 `europe-west4`）。德國、荷蘭係咪喺官方受限清單，spec 冇引用來源，我今次亦冇辦法覆核。
  - Fix：刪走寫死嘅地名，改為 Day-0 逐個候選 region 對照官方清單加 `geoblock` 實測，RTT 分佈由最終 region 量度。`geoblock` 檢查放入 60s refresher 快取，唔好每次落單前同步 HTTP。

## 3. Round 2 Sign-Off Verdict

- Phase 0 Implementation Verdict: CONDITIONAL GO
- Overall v0.3 Architecture Verdict: REVISE_SPEC
- Concise Summary Rationale: 數學核心（派彩向量、`MinEdge` 折現、`$1.05` sizing、Phase 2 風控表）復算全部成立，`F-01`/`02`/`04`/`05`/`06`/`07` 原缺陷已閉環。Phase 0 零本金只讀，`gamma_crawler`、`template_verifier`、recorder 可以即刻開工；但 14 日計時前必須修妥 R-3、R-6、R-7、R-8 同 R-2 嘅 hash 分層，否則兩條淘汰線量出嚟嘅數字冇決策價值。R-1、R-4、R-5 唔影響 Phase 0，但未修就唔可以入 Phase 2 實盤。全部屬 v0.3.1 條文級修補，唔使重構架構。
