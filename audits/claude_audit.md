## Section 1 — [Claude Audit]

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

## Section 2 — [Claude Audit]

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

## Section 3 — [Claude Audit]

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

## Section 4 — [Claude Audit]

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

## Section 5 — [Claude Audit]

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

## Section 6 — [Claude Audit]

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

## Section 7 — [Claude Audit]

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

## Section 8 — [Claude Answers (Q1–Q6)]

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

## Section 9.1 — [Claude Scorecard]

- 1. 數學與條款防雷完整性: FAIL — 唯一輸錢狀態同 50-50 未定價，TIER_1 由未校準 LLM 分數自動入庫。
- 2. 快慢路徑解耦架構: WARN — 解耦方向正確，但白名單冇 lease、quarantine 有 5 分鐘盲區、缺 user channel。
- 3. 雙腿執行與防裸奔狀態機: FAIL — timeout 當零持倉、`MATCHED` 當終態、unwind 可行性同成本未驗證。
- 4. 硬風控與 Watchdog 對帳: FAIL — 雙落單權冇 fencing、只讀鏈上會假警報、市價 unwind 無下限。
- 5. 安全隔離與防注入設計: WARN — 禁用危險工具方向正確，但白名單寫入口、密鑰存放、指令認證未定義。
- 6. 成本與 Phase 0 證偽設計: WARN — 先證偽係啱，但指標分唔到陷阱、冇量化 kill 準則、機房合規未核實。

## Section 9.2 — [Claude Final Verdict]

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
