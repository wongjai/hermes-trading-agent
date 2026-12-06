**總評：不放行進入正式 14 日 Phase 0 錄製及深度歷史回放。** 目前存在可重現的非單調市場誤放行、扣費後不足最小可售股數，以及 Gate 0B 錯誤輸出 `GO` 的路徑。

已完整閱讀指定文件、全部模組及測試。驗證全程唯讀：15 個不需寫檔的原有測試全部通過；凍結 manifest 測試另以記憶體替身執行通過，現有 Parser SHA-256 亦吻合。以下反例均為本地構造，未進行外網或實盤驗證。

**[BLOCKER]**

**B01．Stage 2 並未證明單調蘊含，能放行確定性零派彩配對。**

位置：[src/poly_arb/slow/template_verifier.py:289](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/template_verifier.py:289)、[同檔:411](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/template_verifier.py:411)。

反例：將正常描述的 `is higher than` 改為 `is not higher than`，兩腿仍獲配對。A 門檻 46,000、B 門檻 45,800，價格 45,900 時，實際為 \(a_s=1,b_s=0\)，`NO(A)+YES(B)` 派彩為零。加入 `but no more than 100 USD above it` 的非單調價格桶亦獲放行。現有程式只搜尋比較詞，未解析否定、附加條件或取消分支；`edge_clauses` 甚至可以為空。

最小修復：只接受經完整語法匹配的官方模板；把 YES 條件及取消／無效／替代來源分支解析為明確 AST，逐分支驗證 \(a_s\le b_s\)。任何未消化語句或歧義必須拒絕，不能單憑相同比較詞及門檻排序放行。

**B02．錄製格式不足以完成規範要求的完整歷史重建。**

位置：[src/poly_arb/phase0/book_recorder.py:110](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:110)、[同檔:122](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:122)、[同檔:394](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:394)。

失敗路徑：完整快照預設只保存 Top-20；metadata 沒有保存 `description` 原文、完整市場身份、完整 Gamma／UMA 回應或 Parser 版本證據。WS 訊息亦經選擇性轉換，部分類型、hash 及排序證據遺失。日後即使修好 Parser，也無法重新核對當時條款；快照外既有深度亦無法由後續增量完整還原。

最小修復：保存完整初始／重同步 L2 快照、原始 WS 訊息、完整規則及 oracle 快照，附接收時間、連線世代、事件序號、Parser／配置雜湊。Top-N 只能作衍生資料，不能取代正式錄製來源。

**B03．把整段未到期收益計入入場當期，足以錯誤通過 $1／日淘汰線。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:531](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:531)、[同檔:554](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:554)、[同檔:563](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:563)。

反例：四個月底才到期的持倉，錄製跨度 14 日；全部未結算，`matured_expected_net_profit_usdc=0`，程式卻輸出日均 `$1.2447` 及 `GO`。每筆公式可以代表整段持有期預期現金利潤，但不能全部歸入較短錄製期，再當作可持續日收益。

最小修復：凍結收益確認口徑，分開已實現現金利潤、未到期收益及期末估值。淘汰線使用期內已實現收益，或預先定義且一致的持有期攤計／估值方法；不可直接以入場時的全期預期利潤除錄製日數。

**B04．「首尾相隔 14 日」被當作「連續錄製 14 日」。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:273](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:273)、[同檔:620](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:620)。

反例：上述 `GO` 只需 **16 筆事件**：開始幾秒有交易資料，最後補一筆第 14 日 PONG，中間完全沒有錄製，仍滿足時長要求。原有測試亦用類似方式把單次機會延伸成 15 日樣本。

最小修復：驗證 WS、metadata、geoblock、REST 校驗及連線世代的完整覆蓋區間；存在超規範盲窗時，正式結果必須判定資料不足。收益分母仍保留完整日曆時間，不能刪除停機時間來提高日均收益。

**[HIGH]**

**H01．Stage 1 用配置填寫身份，未驗證實際市場結構。**

位置：[src/poly_arb/slow/gamma_crawler.py:192](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/gamma_crawler.py:192)、[同檔:247](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/gamma_crawler.py:247)。

反例：兩腿填入不同 `collateralAddress`、錯誤 CTF／Exchange、`outcomeSlotCount=3`，並設定市場層 `negRiskAugmented=True`，仍接受兩個市場並產生配對。原因是鏈上身份直接取自配置，slot count 只以 outcomes 長度代替，部分 negRisk 欄位未檢查。

最小修復：取得並驗證實際合約、抵押品、CTF slot count 及 token 對應；逐層檢查所有支援的 negRisk 欄位，布林值嚴格驗型。缺少可核實證據時拒絕，而非填入預設合規值。

**H02．全域 strike 遮罩會一併刪除非門檻語義。**

位置：[src/poly_arb/slow/template_verifier.py:333](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/template_verifier.py:333)。

反例：A 描述為價格高於 `2000`、觀察最初 `2000` 秒；B 為價格高於 `1000`、觀察最初 `1000` 秒。兩個數字均被遮罩，程式產生配對。若價格只於第 1500 秒升至 2500，便是 A=YES、B=NO。

最小修復：只遮罩 AST 已識別的門檻數值 span；其他相同數字必須保留。任何第二個未能明確分類的數值用途均拒絕。

**H03．時間窗只有字串標籤，沒有強制抽取 UTC 起止時間。**

位置：[src/poly_arb/slow/template_verifier.py:213](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/template_verifier.py:213)、[同檔:315](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/template_verifier.py:315)。

反例：把觀察窗改成 `since this market opened`，兩腿建立時間不同，仍通過；這個相對時間寫法未命中黑名單。即使完全沒有抽出時間窗，只要有 `end_date_iso` 亦接受。

最小修復：AST 必須包含經時區、年份及交易日規則解析的 UTC 起點、終點；不能以結算日期代替觀察窗。相對建立時間僅在已證明兩腿起點一致時允許。

**H04．扣股費下界不保守，會通過實際不足五股的訂單。**

位置：[src/poly_arb/pricing.py:188](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/pricing.py:188)、[同檔:434](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/pricing.py:434)、[src/poly_arb/slow/gamma_crawler.py:123](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/gamma_crawler.py:123)。

反例：費率 `rate=.25, exponent=2`，買入 5.11 股，分別掃過 `.10/.33/.70` 三檔。程式以最高限價計費，聲稱淨收 **5.029517 股**並接受機會；逐檔計費後只有 **4.921134 股**，低於五股最小可售量。另當 `fees_enabled=True` 但費率及 fallback 缺失時，買賣費均默認零。

最小修復：按逐檔成交計費，並對允許成交價格範圍計算真正保守的扣股上界；費用計算使用 Decimal。費率資料未知時停止定價，不能當零費。重新以保證淨股數執行五股及 `$1.05` 檢查。

**H05．要求可賣回時，沒有 Bid 反而繞過名義額檢查。**

位置：[src/poly_arb/pricing.py:464](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/pricing.py:464)。

反例：兩腿 Bid 均為空，`require_unwind_sellable=True` 仍可接受。因 `unwind_floor_price=0`，`> ZERO` 條件令 `$1.05` 校驗直接跳過。

最小修復：要求可賣回時，先強制 `unwind_floor_price>0`，再驗證淨股數乘底價不少於 `$1.05`。如允許 bounded hold，須明確使用另一種風險模式。

**H06．WS／geoblock 活性檢查在未知狀態下放行。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:244](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:244)、[同檔:403](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:403)。

反例：完全沒有 geoblock、PONG 或 checksum 事件，仍可成交；先有正常 PONG，再收到 RTT=3000ms，也仍可在舊 PONG 的 15 秒窗口內成交。斷線事件沒有即時撤銷舊連線活性。

最小修復：初始狀態關閉准入；要求當前連線世代有合格 PONG、當前 RTT 合格，以及明確且未過期的 `blocked=false`。斷線、超時及不合格 RTT 必須立即失效。

**H07．REST 校驗沒有建立可供回放執行的凍結／重同步屏障。**

位置：[src/poly_arb/phase0/book_recorder.py:334](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:334)、[同檔:362](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:362)、[src/poly_arb/phase0/gate0b_simulator.py:400](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:400)。

失敗路徑：REST 請求期間 WS 已撤掉某價位，較舊 REST 回應卻可把它重新放回簿中。`frozen_for_resync` 隨即被 `apply_snapshot()` 清除；回放忽略 checksum／error 狀態，也沒有序號缺口驗證。逐 token 串行請求亦不能保證每個資產每 60 秒完成校驗。

最小修復：建立每資產同步世代及校驗期限；重同步期間緩衝增量，按可驗證排序／hash 屏障合併。校驗失敗、過期或無法證明連續性時持續凍結，並將狀態事件接入回放准入。

**H08．快照的穩定時間判斷方向倒轉。**

位置：[src/poly_arb/phase0/book_recorder.py:61](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:61)、[同檔:67](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:67)。

反例：某價位原有一股，下一快照增至 100 股，全部 100 股沿用舊 `first_seen`，新增加的 99 股立即通過 300ms。相反，size 減少卻重設時間；這與增量處理規則亦不一致。

最小修復：增加的數量獨立計齡，或保守地重設整個價位時間；快照及增量共用同一規則，跨重連／重同步不得繼承未獲證明的穩定時間。

**H09．無關 Bid 更新會重設共享 Ask 深度扣減。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:383](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:383)、[同檔:398](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:398)。

反例：兩個配對共享只有 80 股的 Ask。首筆買走 80 股後，收到共享 token 的 Bid 更新，扣減歸零；第二配對再買 80 股。已重現兩筆成交、部署 `$153.62`，共享 Ask 從未補貨。

最小修復：按 `(token_id, price)` 記錄預留及已消耗 Ask；只依可證明的新 Ask 流動性調整。Bid 更新或相同內容快照不能補回已用深度。

**H10．熱更新 tick／最小單量沒有傳入實際回放定價。**

位置：[src/poly_arb/phase0/book_recorder.py:449](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:449)、[src/poly_arb/phase0/gate0b_simulator.py:373](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:373)。

反例：錄製器保存 `tick_size_change`，回放卻忽略；讀取快照時亦丟棄 tick/min-size。tick 從 `.001` 變 `.01` 後，仍可能以 `.515` 這種失效格點模擬成交。

最小修復：按 token 即時更新有效參數及 epoch；讀取完整快照參數。每次定價須引用最新有效 epoch，並重新執行合法格點及最小單量檢查。

**H11．§3.2 的租約及 90 秒新鮮度限制未實作。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:328](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:328)、[src/poly_arb/phase0/book_recorder.py:381](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:381)。

反例：metadata 停留在 t=0，95 秒後只更新 geoblock／PONG，仍可成交。程式沒有 `boot_id`、成功核驗時間或 metadata 租約判斷；刷新失敗只記錄錯誤。

最小修復：保存錄製 run／boot 身份及每市場成功核驗時間；啟動清零，失敗停止新准入。回放須同樣強制成功核驗距決策不超過 90 秒。

**H12．Oracle 層缺少鏈上證據，提議 YES 偵測在實際資料路徑失效。**

位置：[src/poly_arb/slow/gamma_crawler.py:103](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/gamma_crawler.py:103)、[src/poly_arb/metadata.py:146](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/metadata.py:146)。

反例：`ancillary_data_hash` 永遠為空；`PROPOSED` 時又清除 payout。輸入 A 已提議 YES、B 未結算，經正常 crawler 產生的 A `yes_payout=None`，因此不隔離。相關測試直接建構帶 payout 的 `PROPOSED`，沒有覆蓋此路徑。歷史最終派彩亦主要取自 `outcomePrices`，未獲 CTF payout vector 證實。

最小修復：以公開唯讀鏈上資料取得 UMA proposal、爭議、ancillaryData 及 CTF payout vector；區分提議值與最終派彩。傳入前次 ancillary digest，已知資料消失或讀取失敗時停止准入。

**H13．市場退出 discovery 後不再被監控；停止開倉狀態亦未完整執行。**

位置：[src/poly_arb/phase0/book_recorder.py:263](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:263)、[src/poly_arb/phase0/gate0b_simulator.py:322](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:322)。

反例：已發現配對的一腿增加條款，令 Stage 2 不再配對，結果是配對數由 1 變 0、`metadata_anomalies=0`，沒有隔離事件。另 `stop_new_entries=True, quarantine=False` 被回放忽略；首次快照已有 `DISPUTED` 的市場，也可在沒有觸發 SUSPECT_HOLD 時成交。

最小修復：對已知及持倉市場維持獨立監控清單，不能先經 discovery 篩走才比較 metadata。把停止開倉、隔離及初始 oracle 狀態統一接入定價前硬閘。

**H14．SUSPECT_HOLD 所謂強制核驗，實際只是讀取舊布林值。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:487](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:487)。

失敗路徑：價差觸發後，同一事件立即用快取 `meta.oracle_clean` 解除；這個值只代表快照中沒有 `DISPUTED`，沒有重拉原文、比較 rules hash 或取得新的 UMA 證據。

最小修復：觸發後等待一筆**晚於觸發時間**、綁定當前 pair/rules 世代的強制核驗結果事件。缺少結果不得解除；核驗失敗或異常則隔離，成功後才開始十分鐘半額期。

**H15．到名義日期即自動「結算」，NAV 亦沒有反映持倉狀態。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:278](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:278)、[同檔:292](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:292)。

反例：市場一直未結算或處於爭議，只要超過 `endDate+0.5日`，程式便退回成本加預期利潤；已重現沒有任何鏈上結算證據，仍產生 `$2.0115`「到期」利潤。持倉 NAV 則固定使用成本；隔離及派彩惡化也不減值。

最小修復：到期只觸發重新核驗，資金須等到可證明可贖回的狀態才釋放。按已確認、待交收、未對沖及隔離狀態計算保守價值，保存並輸出期末 NAV；禁止用預期利潤充當結算回款。

**H16．MAX_IN_FLIGHT 與全套 Phase 3 風控只是近似，未形成全狀態模擬。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:528](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:528)、[同檔:560](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:560)。

反例：RTT=100ms 時，200ms 後即可開下一意圖，即使前筆仍未確認，甚至短於 RTT+300ms 的競爭窗口。所有成交均直接成為雙腿持倉，漏腿只扣期望值；沒有救倉／賣出扣費／確認失敗／bounded hold 路徑，24h 損失及回撤停機參數也沒有執行。

最小修復：以唯讀模擬事件狀態機保留在途鎖至確認或安全終態；對漏腿、救倉、交收失敗及延遲採保守分支／敏感度回放，實際套用救倉損失、現金鎖定、24h 損失及回撤限制。

**H17．凍結及 Temporal Holdout 沒有形成強制防過擬合協議。**

位置：[src/poly_arb/slow/template_verifier.py:520](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/template_verifier.py:520)、[src/poly_arb/phase0/historical_audit.py:357](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/historical_audit.py:357)。

失敗路徑：看過錯誤後修改 Parser，再 `--freeze` 覆寫同一 manifest，便可不提供 Holdout 重跑同一批資料。修改外部 `metadata.normalize_rules_text()` 亦可改變 Parser 行為而保持凍結 SHA 不變。開發 bypass 只標記 `freeze_verified=False`，未阻止統計欄位顯示 `GO`。

最小修復：保存不可覆寫的 Parser 版本及解析依賴雜湊，綁定預先承諾的資料集與時間切分。任何解析行為修改須使用新 Holdout；未凍結、無有效 Holdout 或開發 bypass 的結果不得取得正式准入狀態。

**H18．保守敏感度漏掉尚未 closed 的爭議／未結算市場。**

位置：[src/poly_arb/slow/gamma_crawler.py:209](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/slow/gamma_crawler.py:209)、[src/poly_arb/phase0/historical_audit.py:336](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/historical_audit.py:336)。

反例：55 個乾淨簇之外加入一個已過觀察期、但爭議腿 `closed=False` 的簇。該腿在 Stage 1 被刪掉，保守統計仍為 `N=55,k=0,GO`，`non_clean_pairs=0`。

最小修復：按觀察期／研究窗口建立完整市場母體，包含已過期但未 closed 的市場；保留原配對，再把所有未完成／爭議結果納入最壞錯配敏感度。

**H19．Gate 0B 可忽略樣本外 NO-GO，亦可下調統計風險值。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:689](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:689)。

反例：全樣本 `N=1050,k=1` 得到 `p_m=.005,GO`；樣本外 `N=50,k=1` 則為 `p_m=.091398,NO-GO`。程式只讀全樣本 `conservative_with_disputed`，忽略樣本外結論。`--p-m 0` 更可覆蓋報告及 `.005` 下限；不提供 Gate 0A 報告亦默認 `.005`。

最小修復：正式回放必須讀取版本相符、凍結有效的最終樣本外保守結果，執行其 `NO-GO/INCONCLUSIVE`；統一強制 \(p_m\ge\max(.005,UCB95)\)。override 只可增加保守程度。

**H20．cluster key 沒有正規化 UTC，重複市場可膨脹獨立樣本數。**

位置：[src/poly_arb/models.py:124](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/models.py:124)、[src/poly_arb/phase0/historical_audit.py:140](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/historical_audit.py:140)。

反例：同一實際結算時間分別寫成 `.0Z`、`.00Z` 等 50 種形式，重複引用相同 condition/token，放在不同事件，程式會計成 `N_c=50` 並輸出 `GO`。缺 series 時用 event slug 作替代，也不能證明統計獨立性。

最小修復：把日期解析並輸出唯一 UTC 格式；跨事件依完整 market UID 去重。缺少可靠系列身份時不得聲稱獨立簇。

**H21．metadata 被回填至請求開始時間，造成回放前視。**

位置：[src/poly_arb/phase0/book_recorder.py:245](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/book_recorder.py:245)、[src/poly_arb/phase0/gate0b_simulator.py:67](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:67)。

失敗路徑：t=0 開始 geoblock／Gamma 請求，t=8 才取得新規則或費率，但快照仍標 t=0；載入後按時間排序，t=1 的決策便可使用實際 t=8 才知道的資料。

最小修復：分開記錄 request-start、receive、available 時間；准入只按資料實際可用時間推進，並保留單調事件序號，禁止回填舊時間改寫因果順序。

**[MEDIUM]**

**M01．靜態盤口沒有 300ms／30s 定時評估，造成漏單及熔斷盲窗。**

位置：[src/poly_arb/phase0/gate0b_simulator.py:359](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:359)、[同檔:400](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:400)。

反例：初始快照尚未穩定，之後價格不變，只持續正常 PONG；盤口即使存活數分鐘，也永不重新評估。持續超過 30 秒的異常價差同樣沒有定時觸發，直至另一個簿事件才開始或繼續觀察。

最小修復：加入回放時鐘／排程事件，在價位滿 300ms、異常持續滿 30 秒及狀態到期時評估；活性仍依連線證據判斷。

**M02．同一次價差急跳會被重複算成三次觸發。**

位置：[src/poly_arb/suspect_hold.py:109](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/suspect_hold.py:109)、[同檔:144](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/suspect_hold.py:144)。

反例：t=0 無套利，t=1 急跳並核驗解除；價格一直不變，t=2、t=3 再觀察，仍引用 t=0 的 `last_no_arb_ts`，第三次即進入人工鎖定。已重現整條路徑。

最小修復：急跳觸發後清除／消耗舊基準，只有重新進入無套利區才重新武裝；核驗完成亦須檢查當前狀態及觸發世代。

**M03．Day-0 零延遲樣本仍可 PASS。**

位置：[src/poly_arb/phase0/day0_probe.py:36](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/day0_probe.py:36)、[同檔:118](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/day0_probe.py:118)。

反例：`samples=0` 時 REST／WS count 均為零，空樣本被轉為 p99=0；只要 geoblock 為 false，便得到 `PASS`。

最小修復：CLI 及函數均拒絕非正樣本數；PASS 須具備足量有效 REST／WS 樣本。空樣本應為 `INCONCLUSIVE/FAIL`，不能作零延遲。

**M04．先四捨五入再判閘，會改寫嚴格邊界。**

位置：[src/poly_arb/stats.py:111](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/stats.py:111)、[src/poly_arb/phase0/gate0b_simulator.py:574](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:574)、[同檔:620](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/phase0/gate0b_simulator.py:620)。

反例：日均 `$0.99996` 先變成 `$1.0000`，不足 14 日亦可能先 round 成 `14.0000`，再被判通過。UCB95 四捨五入亦可能低於真正保守上界。

最小修復：所有比較使用未截斷值及整數毫秒；僅顯示時 round。需要固定精度的風險上界必須向上取整。

**[LOW]**

**L01．wheel 安裝不包含預設配置，已宣告 CLI 可能無法直接運行。**

位置：[pyproject.toml:30](/Users/ksl/Documents/vibe_code/hermes-trading-agent/pyproject.toml:30)、[src/poly_arb/config.py:162](/Users/ksl/Documents/vibe_code/hermes-trading-agent/src/poly_arb/config.py:162)。

失敗路徑：wheel 只包含 `src/poly_arb`，配置留在 repo 外層；安裝後 `default_config_path()` 仍按來源目錄佈局找 YAML，乾淨環境執行預設 CLI 會缺檔。

最小修復：把預設配置作 package data，透過 `importlib.resources` 載入；凍結 manifest 路徑亦須有明確的部署約定。

**已核實正確的部分**

- `NPV_unit`、MinEdge 的賠率比項及嚴格正 NPV 檢查，公式與 §4.1 相符。
- 九格及連續派彩函數正確；Clopper–Pearson 求解主體及 `k≥1` 淘汰條件符合規範。
- Phase 2／3 動態風控上限、NAV 加總輔助公式及打和本金公式核算正確；主要問題出在回放如何使用它們。
- 已知完整費率時，買入扣股、賣出扣 USDC 的單價公式形式正確；保守界、缺失資料及執行串接存在上述缺陷。
- `$1／日` 門檻採交易成本後、基建費前口徑，方向正確；問題是收益確認及樣本有效性。
- HTTP client 只使用公開 GET，WS 只訂閱市場資料；未發現私鑰載入、簽名或落單路徑，零本金唯讀邊界成立。

**最終判定：NO-GO。** 現有測試通過不足以支持正式放行。須先修復市場准入、完整錄製、資料連續性、收益／結算會計及統計串接，重新凍結 Parser，再使用預先保留的時間外樣本驗證；目前錄製格式不宜開始計算正式 14 日期間。