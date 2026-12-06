## Section 1 — [GPT Audit]

- [BLOCKER] 藍圖用事件真值證明保底，但錢包收到嘅係各 `conditionId` 嘅實際派彩。設 $a_s,b_s$ 為狀態 $s$ 下每股 YES 嘅派彩，類型 A 每組實收 $1-a_s+b_s$。若 A 派 `$1`、B 按取消條款派 `$0.50`，`NO(A)+YES(B)` 只收 `$0.50`，以 `$0.95` 入場會蝕 `$0.45`，現有反證 Prompt 卻會放行。准入條件應改為逐個允許結算狀態驗證：A 要求 $a_s\le b_s$，雙向等價 B 要求 $a_s=b_s$，C 聲稱恰收 `$1` 就要求 $\sum_i a_{i,s}=1$。取消、延期、平局及分數派彩均須入表。
- [BLOCKER] 即使條款推導完全正確，兩個獨立 UMA request 仍可分別被提議、挑戰及定案。一邊錯誤提議無人及時挑戰，足以令 `$0` 組合派彩成真。每對須記錄實際 oracle、adapter、request 身分，以及邊一層強制執行派彩關係。只有合約可強制嘅下界先可列作「鎖定利潤」。依賴兩次獨立裁決一致嘅配對應留喺 `PAPER_SHADOW`，直至另訂結算分歧損失預算。
- [HIGH] Event 頁面、slug 同市場標題都無法識別一份獨立持倉。兩頁可能指向同一訂單簿，同一標題亦可能指向不同抵押品或 outcome。以 `(chainId, collateral, CTF, conditionId, outcome token_id)` 去重及核實 YES／NO 方向。屬同一 condition 嘅完整 YES＋NO 可按部署測試 `mergePositions` 提早回收抵押品。跨 condition 持倉則須按各自實際可贖回時間計資金佔用。

## Section 2 — [GPT Audit]

- [BLOCKER] 原子替換 `trusted_pairs.json` 仍容許 Fast Plane 用記憶體內嘅舊白名單送單。例如巡檢已隔離 A，排隊中嘅 A/B 訊號仍可經舊版簽單。以單一交易帳本發布不可變嘅配對版本，綁定 token、方向、規則 hash、風控版本、到期時間及 `trust_epoch`。唯一送單 broker 須在送出前重驗版本。撤銷一個市場須同步使所有相關配對失效，並追查已越過送單邊界嘅在途訂單。
- [HIGH] 兩條 WS 各自有心跳，仍可能用新聞前嘅 A ask 加新聞後嘅 B ask，製造從未同時存在嘅價差。每個 `asset_id` 應保留連線世代、完整 snapshot、交易所時間及本機 monotonic 接收時間。任一腿過期、雙腿時間差超限、增量失序或重連期間，整對停止開倉。協議無可驗證嘅連續序號時，重新取得完整簿再啟用，勿把舊增量套入新 snapshot。
- [HIGH] `25 markets/conn` 同 `4008` 只覆蓋部分限流情況。重連時補簿、查費率、查成交及撤單會一齊搶配額，排隊後送達嘅訂單亦可能已錯過價差。按實際 `asset_id`、endpoint 及共用出口設速率預算，為撤單同私有成交對帳預留容量。重連加 jitter，過期入場訊號直接丟棄。監控要量度由行情接收到兩腿各自確認嘅 p95／p99，單計本機 `<100ms` 無法設定成交期限。

## Section 3 — [GPT Audit]

- [BLOCKER] `score >= 0.99` 同兩個模型都搵唔到反例，無法證明包含方向。現有 `relation_type` 甚至只有 `mutually_exclusive`，無欄位證明所有結果必居其一。自動候選須能解析成已審模板，明列報價來源及欄位、比較符、觀察區間開閉、時區、修訂值、取消規則及派彩向量，再由程式驗證指定方向。例如「最高成交價 ≥ 120,000」唔保證曾經**恰以** 110,000 成交，跳價已足以推翻包含關係。缺欄、歧義或未識別模板一律停喺候選狀態。
- [HIGH] `SHA256(question + description + resolutionSource + endDate)` 漏掉官方 clarification、oracle request、outcome 對應、NegRisk 成員及 adapter，無分隔拼接亦可能令不同欄位組合產生相同輸入。保存具欄名嘅 canonical serialization、原始文件、官方補充來源及抓取時間，按實際 adapter 對應 UMA 事件。`endDate`、最後觀察時間、可提出結算時間同可贖回時間要分欄。
- [HIGH] 五分鐘輪詢有至少一個輪詢間隔量級嘅盲窗，再加上游索引延遲或斷線，無法承諾「即時隔離」。為每個規則來源設定最大資料年齡，逾時停止新增敞口。發現變更後，撤銷舊授權、核對在途成交，對已有持倉用新條款重算最差派彩及可成交退出成本。單純將 pair 改成 `QUARANTINED` 會把原有風險留喺帳外。

## Section 4 — [GPT Audit]

- [BLOCKER] `LEG1_FOK_SENDING → Timeout → IDLE` 可以直接造成雙倍首腿。撮合器可能已全數成交，只係回覆遺失，重啟後用新 salt 再送就會再買一次。POST 前先持久化 `intent_id`、已簽 `order_hash`、數量及資金預留。逾時轉 `SUBMIT_UNKNOWN`，按原 hash 用私有 user WS、REST 訂單及 trades 還原累計成交。一次 `404` 或空 `openOrders` 都不足以解鎖。以 `(trade_id, order_hash)` 去重，同一成交由 `MATCHED` 更新到確認時只更新狀態。
- [BLOCKER] 入場用 VWAP，簽單卻容許成交至最差限價。兩腿 VWAP 為 `$0.46 + $0.50` 時會觸發，但若簽入 `$0.49 + $0.54`，原限價可花 `$1.03`。其後收窄 Leg 2 限價又會留下已成交嘅 Leg 1。送首腿前，須用**兩腿完成時嘅最壞簽單成本**驗證 $\min_s\sum_i q_i^{net}r_i(s)-C_{\max}-K\ge Qe_{\min}$。其中 $q_i^{net}$ 係實收 shares，$C_{\max}$ 包含現金費，$K$ 只計尚未扣除嘅成本。Leg 1 成交後，用實付總額及實際淨缺口逐 tick 重算 Leg 2 上限，避免將整單美元 `ActualCost_1` 直接從每股 `$1` 扣除。
- [BLOCKER] `1.5 秒後 FAK 賣出` 無法保證止蝕，固定保本線亦可能選中損失更大嘅動作。假設首腿付 `$0.60`、即時可賣 `$0.30`，第二腿可買 `$0.43`。在 `$1` 派彩下，未計費補腿只鎖定 `$0.03` 損失，斬首腿會蝕 `$0.30`。每次救倉應按**已核實淨缺口**，比較補腿與賣出可成交深度、費用及最壞損失，只容許一張修正單在途。無 bid、份額未可賣或餘額低於最小單量時，持續列作 `UNHEDGED`、停止加倉並告警。首腿規模要容許整筆首腿本金受損。
- [HIGH] 啟動時快取 `tick_size`、費率及 `neg_risk`，無法涵蓋交易中途改 tick、部署遷移或錢包簽名模式不符。`POLY_1271` 係簽名模式，單靠此值無法選定 exchange domain。釘選 SDK 版本、chain、verifying contract、signer、funder 及市場費率規格，用已知訂單向量驗證。收到市場參數變更即廢棄相關預簽單。鏈上交易 nonce 由單一管理器分配，CLOB 訂單另按簽名 hash 對帳。
- [HIGH] Recycler 嘅 `$0.997` 同時忽略實際成本基礎、可賣數量及第二次 legging。第一條腿賣出後，另一腿跌停、停盤或只成交部分，原來嘅派彩下界即時消失。退出應按整個數量嘅可成交 bid、費後到手金額及提早釋放資金嘅價值判斷，沿用持久化雙腿狀態機並加入 `EXIT_PARTIAL`。MVP 先關閉 Recycler。

## Section 5 — [GPT Audit]

- [BLOCKER] `ERC-1155 balanceOf` 只反映指定區塊下指定 funder 嘅持倉。兩對交易可以共用同一 token，一條腿亦可以早於另一條入鏈或贖回，逐對比較鏈上餘額會誤斬。帳本應分開記錄逐筆成交分配、待交收數量、已確認庫存及已贖回現金。私有成交用於判斷撮合敞口，鏈上 receipt、transfer log 及同一區塊高度嘅餘額用於確認交收。處理 `RETRYING`、`FAILED` 及 reorg 後，按 token 核對全帳戶總量，再按成交分配還原各對剩餘敞口。
- [BLOCKER] Executor、Watchdog、Recycler 同 `/kill` 可以同時處理同一殘倉。即使 SQLite 有 mutex，已失去租約嘅舊進程仍可能送出預簽單。所有改倉動作須經唯一持有送單權嘅 broker，由 broker 驗證遞增嘅 ownership epoch。接管時先封鎖舊世代、追查在途單，再授權一個修正動作。`/kill` 要持久化停止開倉並核實撤單結果，對帳繼續運作。單憑 30 秒差額不得觸發賣出。
- [HIGH] `$20`、`12% 或 $50` 同 24h 已實現虧損熔斷缺乏一致分母。以 `$150` 本金計，12% 只得 `$18`，第一單已可能超限。把 `$20` 定義為兩腿合計承擔，pair 上限取 `min($50, 12% × 壓力估值淨資產)`。送單前以同一 DB transaction 預留兩腿成本、費用及救倉額，連同在途單計入 token、事件簇及共用 oracle 上限。每日熔斷計入未平殘倉嘅可變現損失，rolling 24h 計數跨重啟保留。
- [HIGH] Gamma 顯示已完場，未必已有鏈上 payout。普通 CTF、NegRisk adapter 及不同抵押品部署亦可能用不同贖回路徑。按部署核對 payout denominator／向量、token、實際持倉錢包、adapter ABI 及收款資產地址。贖回交易要處理 gas 或 relayer 配額、交易替換及重組，只有確認收款後先將本金列為可重新部署。

## Section 6 — [GPT Audit]

- [BLOCKER] 關閉 `bash` 後，Hermes 仍可透過「寫審核結論 → 自動信任 → Fast Plane 送單」間接動用資金。市場描述、官方網頁內文及 Hindsight `recall` 都只可作分析資料。以 OS 身分及 broker ACL 限制 Hermes 只可提交有來源、具型別嘅候選紀錄。可交易版本須由獨立准入程序發佈，Hermes 無權寫白名單、切換 `LIVE` 或接觸 signer。
- [HIGH] `/trust <id>` 同 `/resume` 無綁定規則版本或停機世代。一張舊審批卡可以批准已改條款嘅 pair，延遲送達嘅 `/resume` 亦可解除較新嘅 `/kill`。Router 要核實私人 `chat.id` 及 `from.id`，使用 webhook 時驗證 Telegram secret token。審批綁定 action、pair hash、epoch、一次性 nonce 同到期時間，持久化去重 `update_id`。恢復交易須引用當前停機世代並通過對帳。
- [MEDIUM] `bank_id` 同時寫作 `poly-arb` 及 `poly-logical-arb`，而且只保留成交及事故會令 `reflect` 缺少被拒訊號同無成交窗口嘅分母。固定 tenant、bank 及存取權。本機帳本保留候選總數、拒絕原因、成交及更正事件。雲端只經可重試 outbox 接收去敏摘要，排除 API 憑證、簽名 payload 及未執行訂單。Hindsight 或 Telegram 中斷時，送單對帳仍可完成。

## Section 7 — [GPT Audit]

- [BLOCKER] `eu-west-2` 嘅 RTT 無法證明倫敦出口、帳戶及實際操作人具備交易資格。部署前須核對當期平台條款、地區限制、帳戶權限及實際出口嘅 `polymarket.com/api/geoblock` 回應。未核實、受限或只准平倉時，broker 應鎖住新倉。`/time` RTT 只可用作網絡基線。
- [HIGH] Phase 0 用 `$0.975` 計機會，但 Section 4 加 `$0.005` buffer 後只准 `$0.970`，而 46–90 日候選亦可能被計入只准 45 日嘅實盤樣本。Scan、Paper、Live 應共用同一費率、數量、期限及 edge 函數。按當時已知嘅條款版本回放，將連續多個 tick 合併成一次窗口，記錄可投入本金、持續時間、資料缺口及同時被其他配對佔用嘅資金。
- [HIGH] 固定 `250ms` 回放會漏掉首腿成交後第二腿流動性同步消失嘅情況。按行情狀態分層回放兩段延遲、撤量、部分成交及救倉深度，模擬已消耗嘅流動性。預先訂明通關條件，包括樣本外扣全成本收益嘅單側 95% 下界高於零，以及漏腿率上界低於損失預算容許值。按事件或交易日分組估計，樣本不足就延長。Paper 只可估計真實 FOK 接受率，首輪受限額 Micro-Live 須另行校準。
- [HIGH] 月費足以吞掉整個微型帳戶嘅保底收益。即使 `$300` 全數持續部署、每組成本 `$0.970`、每 45 日收回 `$1`，按 30 日攤分亦只得約 `$6.19`，低於預算 `$9–21`，仲未扣漏腿損失。Phase 0 要用實際可部署本金及持有日至現金回籠日計整戶收益，扣 VPS、模型輸入／請求、RPC、gas 或 relayer 及失敗交易成本。唔應靠 jackpot 或未驗證嘅提早退出令基準情境轉正。

## Section 8 — [GPT Answers (Q1–Q6)]

- Q1: [HIGH] 新聞後應優先處理**即將消失、而且成交後仍有可承受對沖路徑**嘅錯價腿。對兩種次序各算 $p_1[p_{2|1}G-(1-p_{2|1})L]$，其中 $p_{2|1}$ 係同類行情下首腿成交後補齊第二腿嘅條件機率，$G$ 係完成後費後收益，$L$ 係失敗後按可成交深度處理殘倉嘅損失。揀保守估值較高且通過單腿最大損失限額嘅次序。滯後一側若只係 WS 資料過期，整對跳過。
- Q2: [BLOCKER] 會誤斬。`MATCHED` 後一腿已上鏈、另一腿仍待交收，鏈上差額可以等於整筆交易。即時敞口先查 authenticated user WS，再用 REST orders／trades 補漏。最終持倉用實際 funder 嘅鏈上 receipt、log 及確認區塊餘額核實。`MATCHED` 可建立待交收敞口，但仍要追到確認或失敗。超時只封鎖新增風險，修正交易須有可核實嘅淨缺口。
- Q3: [BLOCKER] `convertPositions` 只按指定 NegRisk adapter、market ID 及 outcome index set 轉換同組持倉，普通 Binary 嘅 NO 無法拿去兌換另一組 YES。例子係普通 A 定義為「原始名單以外人選勝出」，B 係 augmented NegRisk 嘅 `Other`。若原本未列名嘅 X 後來填入具名 slot 並勝出，A 可派 YES，B 可派 NO，`NO(A)+YES(B)` 就收 `$0`。須逐項核對固定名單、`Other`、placeholder 及改名規則。MVP 排除混搭同可變成員籃子。
- Q4: [HIGH] `create_market_order` 嘅 BUY `amount` 以抵押品金額表示，limit order 嘅 `size` 以 shares 表示。FOK 可以跨多個合資格價位完成一張訂單，仍無法保證兩張 BUY 最終收到相同淨 shares。用整數最小單位或 `Decimal` 按釘選 SDK 序列化並反解 `makerAmount/takerAmount`。例如 BUY 上限 `$0.625` 遇 `tick_size=0.01` 只可落到 `$0.62`，遇 `0.001` 才可用 `$0.625`。`12.34 × 0.625 = 7.7125` 仲要符合該訂單類型嘅金額精度。兩腿分別重驗最小量、最小金額、balance、allowance 及淨收數量，捨入後無法配平就跳過。
- Q5: [BLOCKER] 應該。Phase 2 所有 `TIER_1` 都要先由人核對原始條款、派彩表、token 身分及獨立裁決風險，再批准指定版本。`/trust` 綁定 pair、方向、兩方規則 hash、數量上限及有效期，任何實質變更即失效。LLM 只有提案權。一次性簽核可保留自動落單速度，但無法補回欠缺嘅派彩證明。
- Q6: [HIGH] 用固定 `$0.025` 會錯配 3 日同 60 日嘅資金成本。設 $F$ 為每組保守派彩，$C$ 為每組最壞含入場費成本，$h$ 為要求嘅有效年回報，$T$ 為由付款至抵押品**可再用**嘅保守日數，涵蓋爭議、贖回及確認。令 $e_0$ 為絕對最低淨 edge，$b$ 為尚未計入嘅每組成本及風險緩衝，要求 $F-C\ge\mathrm{MinEdge}(T)=b+\max\{e_0,F[1-(1+h)^{-T/365}]\}$。`$0.96 → $1` 持有 60 日嘅簡單年化約 `25.35%`，有效年化約 `28.2%`。若 $h=25\%$、$b=0.005$、$F=1$，所需 edge 約 `$0.041`，實得 `$0.040` 已不足。現行 45 日硬限亦會先行拒絕此單。

## Section 9.1 — [GPT Scorecard]

- 1. 數學與條款防雷完整性: FAIL — [BLOCKER] 二元真值表漏掉分數派彩及獨立裁決分歧，須按實際結算向量驗證下界。
- 2. 快慢路徑解耦架構: FAIL — [BLOCKER] 舊白名單可越過隔離繼續送單，須由唯一 broker 在送出前核實版本、有效期及雙簿新鮮度。
- 3. 雙腿執行與防裸奔狀態機: FAIL — [BLOCKER] Timeout 直接回 `IDLE` 可重複買入，須先持久化 intent，再對原單成交及殘倉作恢復。
- 4. 硬風控與 Watchdog 對帳: FAIL — [BLOCKER] 鏈上延遲及多個送單者可觸發二次平倉，須分開撮合與交收帳並強制單一接管權。
- 5. 安全隔離與防注入設計: FAIL — [BLOCKER] 模型審核結果可直接取得交易權，須在 OS、授權發布及 signer 三處切斷寫入路徑。
- 6. 成本與 Phase 0 證偽設計: WARN — [HIGH] 掃描門檻同實盤不一致，五日窗口數無法證明整戶可回本，須按實盤限額及完整現金流重算。

## Section 9.3 — [GPT Final Verdict]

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