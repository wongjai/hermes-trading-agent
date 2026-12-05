# Hermes Autonomous Crypto Trading Agent — Deployment Blueprint (v0.1 Draft)

> **Purpose:** 呢份文件係專為部署一個基於 **Hermes Agent + Hindsight Cloud + System One (`jev` / `gemini-decision-1`)** 嘅自主 Crypto 交易手而設嘅架構與部署藍圖，同時作為 **Architecture Review（交俾 Claude 審閱挑骨頭）** 嘅基準文件。
>
> **Local Backup Repo:** `~/Documents/LLM/hermes-trading-agent/`  
> **Remote Repo:** `wongjai/hermes-trading-agent` (Private)  
> **Target Runtime Profile:** `~/.hermes/profiles/trader/`

---

## 1. 系統目標與核心設計原則

### 1.1 核心能力目標
1. **自主巡市搵機會**：24/7 自動監控指定幣種行情、衍生品數據（資金費率、OI、波動率）及事件訊號。
2. **紀律執行＋硬風控**：AI 負責分析與提案，所有倉位上限、強制止損、回撤熔斷寫死於確定性程式層。
3. **主動報數與即時反控（Muse-style UX）**：透過專屬 Telegram Bot 主動匯報持倉、開平倉理由、每日復盤；用戶可隨時喺 Telegram 對話改模式、減倉或一鍵平倉。
4. **閉環復盤與記憶進化**：透過 **Hindsight Cloud（獨立 Memory Bank）** 記錄高價值交易事件與 `reflect` 復盤，並以受控方式迭代 `SKILL.md` 交易手冊。

### 1.2 五條不可妥協嘅設計原則
1. **System 1 / System 2 分離**：高頻篩選交俾確定性腳本 + `jev`/`gemini-decision-1`（0 output token、極低成本）；只有通過門檻先喚醒主推理模型（System 2），避免燒 token 同污染記憶。
2. **風控永遠唔交俾 LLM 自律**：LLM 會有幻覺、計錯數或上頭追數；所有資金安全限制必須喺獨立 Execution & Risk Service 用硬代碼強制執行。
3. **嚴格隔離（Profile / Memory / Bot / Sub-account）**：交易手獨立 Hermes Profile、獨立 Hindsight Bank、獨立 Telegram Bot、獨立交易所子帳戶（只開交易權限、禁提幣）。
4. **漸進式授權（Progressive Autonomy）**：`PAPER`（模擬盤）→ `STAGED_APPROVAL`（AI 報數＋人手確認落單）→ `LIVE`（小資金受限全自動）。
5. **冪等性與交易所為唯一真相（Exchange as Source of Truth）**：所有落單帶確定性 `client_order_id` 防重複下單；獨立 Watchdog 持續對帳，確保每個倉位喺交易所端都有真實掛住嘅止損單。

---

## 2. 整體系統架構

```text
┌────────────────────────────────────────────────────────────────────────────┐
│                           EXTERNAL DATA & EXCHANGE                         │
│  Exchange REST/WS (Hyperliquid / CEX)  │  Funding / OI  │  News / Alerts   │
└──────────────────┬─────────────────────┴───────┬────────┴─────────┬────────┘
                   │                             │                  │
                   ▼                             ▼                  ▼
┌────────────────────────────────────────────────────────────────────────────┐
│ LAYER 1: PRE-SCANNER & SYSTEM 1 GATE (Every 5–15m, No-Agent / Zero Noise)  │
│  1. Python Scanner fetches compact market snapshot (JSON)                  │
│  2. Deterministic pre-checks (kill-switch? cooldown? spread? open pos?)    │
│  3. Single-pass `jev` / `gemini-decision-1` call ($0 output tokens):       │
│     - is_actionable_setup (noul)                                           │
│     - market_regime (choice: trend_up | trend_down | range | event_vol)    │
│     - setup_quality (score: 1..5)                                          │
│     - macro_conflict (noul)                                                │
│  --> Below threshold? EXIT SILENTLY (0 System-2 tokens, 0 Hindsight write) │
└──────────────────┬─────────────────────────────────────────────────────────┘
                   │ Triggered (prob >= threshold)
                   ▼
┌────────────────────────────────────────────────────────────────────────────┐
│ LAYER 2: SYSTEM 2 REASONING (Hermes Agent — Profile: `trader`)             │
│  - `SOUL.md` (Trading discipline, reporting schema, strict boundaries)     │
│  - `skills/trading-playbook/SKILL.md` (Versioned strategy SOP)             │
│  - Hindsight Cloud (ISOLATED Bank: `crypto-trader`):                       │
│      * Explicit `recall` before entry (past similar setups & mistakes)     │
│      * Explicit `retain` ONLY on Open / Close / Daily Reflect / Override   │
│  - Restricted Toolset (NO shell exec / NO config edit in live sessions)    │
└──────────┬─────────────────────────────────────────────┬───────────────────┘
           │ Tool calls (MCP / Local HTTP)               │ Proactive Push
           ▼                                             ▼
┌──────────────────────────────────────────┐  ┌──────────────────────────────┐
│ LAYER 3: RISK ENGINE & EXECUTION BROKER  │  │ LAYER 4: TELEGRAM CONTROL    │
│  (Deterministic Python Service + SQLite) │  │ (Hermes `trader` Gateway)    │
│  - Hard Risk Guardrails (non-bypassable) │  │ - Trade Open/Close Alerts    │
│  - Mode Gate: PAPER | STAGED | LIVE      │  │ - 4h Status (if positioned)  │
│  - Idempotency (`client_order_id`)       │  │ - 23:00 Daily Reflect Brief  │
│  - Broker Adapter (Paper / Testnet / CEX)│  │ - Operator Commands:         │
│                                          │  │   /pause /resume /flatten    │
│  [INDEPENDENT WATCHDOG — Every 60s]      │  │   /approve <id> /status      │
│  - Reconciles Exchange vs Local Ledger   │  └──────────────────────────────┘
│  - Verifies Exchange-side SL exists!     │
│  - Triggers Emergency Flatten + TG Alert │
└──────────────────┬───────────────────────┘
                   │ Sanitized Daily Backup (Cron)
                   ▼
┌────────────────────────────────────────────────────────────────────────────┐
│ LAYER 5: AUDIT & BACKUP PLANE                                              │
│  - Local SQLite Trade & Decision Ledger (append-only audit log)            │
│  - GitHub Private Repo (`wongjai/hermes-trading-agent`) via sync script    │
│    (Backs up SOUL.md, skills/, code, sanitized configs, CSV summaries)     │
└────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. 目錄結構與備份隔離設計

將 **Runtime（包含 Secrets 與即時狀態）** 同 **Git Backup Repo（可版本控制嘅代碼與規則）** 嚴格分開：

### 3.1 Runtime Profile（唔直接 `git init`）
```text
~/.hermes/profiles/trader/
├── .env                  # chmod 600: TG Bot Token, Exchange API Key (trade-only), Hindsight Key
├── config.yaml           # Model routing, MCP endpoints, Hindsight bank_id, tool restrictions
├── SOUL.md               # Symlinked or synced from repo
├── skills/               # Symlinked or synced from repo
│   └── trading-playbook/
│       └── SKILL.md
├── cron/                 # Hermes scheduled jobs
├── sessions/             # Runtime only (never backed up to Git)
└── state.db              # Runtime only (never backed up to Git)
```

### 3.2 Git Backup Repo（`~/Documents/LLM/hermes-trading-agent/`）
```text
~/Documents/LLM/hermes-trading-agent/
├── BLUEPRINT.md                  # 本架構藍圖
├── README.md
├── .gitignore                    # 封鎖 .env, keys, *.db, logs, sessions
├── .env.example                  # 變數範本（無真實值）
├── hermes/
│   ├── SOUL.md                   # 交易手人格、紀律與報數格式
│   ├── config.template.yaml      # 去敏化 Hermes profile 配置
│   ├── hindsight.config.toml     # Hindsight 專屬 bank 配置範本
│   └── skills/
│       └── trading-playbook/
│           └── SKILL.md          # 策略手冊（經 Git 版本控制防漂移）
├── scanner/
│   ├── market_scanner.py         # Layer 1 數據抓取＋確定性前置過濾
│   ├── decision_gate.py          # 呼叫 jev / gemini-decision-1 嘅 System 1 閘門
│   └── questions.yaml            # System 1 結構化問題定義
├── broker/
│   ├── server.py                 # Layer 3 MCP / FastAPI 執行與風控服務
│   ├── risk_engine.py            # 硬風控規則（單元測試 100% 覆蓋）
│   ├── risk_limits.yaml          # 風控參數（唯讀，Agent 無權修改）
│   ├── ledger.py                 # SQLite 成交與決策審計日誌
│   ├── watchdog.py               # 獨立 60 秒交易所對帳＋止損存在檢查
│   └── adapters/
│       ├── base.py               # 統一 Broker Interface
│       ├── paper.py              # 模擬撮合（含手續費與滑點模擬）
│       └── exchange_live.py      # 實盤 Adapter（Hyperliquid 或 CCXT）
├── ops/
│   ├── systemd/                  # 24/7 VPS 常駐服務設定
│   ├── backup_sync.sh            # 每日去敏同步＋自動 push 到 private repo
│   └── kill_switch.sh            # 緊急一鍵停機＋全平腳本
└── tests/
    ├── test_risk_engine.py       # 風控邊界測試（強制止損、熔斷、冪等性）
    └── test_watchdog.py          # 斷線／缺失止損模擬測試
```

---

## 4. 各核心組件規格

### 4.1 Hermes Dedicated Profile (`trader`)
* **建立方式**：`hermes profile create trader`（**唔用 `--clone`**，確保完全乾淨，唔帶入主 profile 嘅設定同雜項工具）。
* **工具權限最小化（Least Privilege）**：
  * Live trading session **停用通用 shell 寫入／修改代碼工具**，防止 Prompt Injection 改寫 `risk_limits.yaml` 或讀取 `.env`。
  * 只開放：`broker` MCP 工具、`hindsight` 工具（受控）、唯讀數據查詢工具。
* **模型分層**：
  * System 1 Gate：`jev` / `gemini-decision-1`（外部輕量呼叫）。
  * System 2 開單決策 / 每日復盤：強推理模型（例如 Claude Sonnet/Opus、Gemini Pro 或 Grok Reasoning）。
  * 4 小時例行持倉報數：輕量快模型（或純腳本格式化輸出，零 LLM 成本）。

### 4.2 Hindsight Cloud 隔離與防噪音策略
* **獨立 Bank 隔離**：喺 `trader` profile 強制綁定專屬 `bank_id`（例如 `crypto-trader-v1`），同日常個人 profile 徹底隔開。
* **停用盲目 `auto_retain`**：
  * 原因：高頻巡市會產生大量「無機會、觀望」廢話，既燒 Hindsight Cloud 額度，又會稀釋 `recall` 檢索精度。
  * 策略：關閉巡市輪次嘅自動寫入，改為**事件驅動顯式 `retain`**，只保存 4 類高訊噪比結構化紀錄：
    1. `TRADE_OPEN`：開倉理由、市況標籤、當時指標快照、R:R、預期失效條件。
    2. `TRADE_CLOSE`：實際盈虧（淨手續費＋資金費率）、滑點、係打 TP / SL 定人手平倉。
    3. `DAILY_REFLECT`：每日 23:00 呼叫 Hindsight `reflect` 產生嘅規律與反例。
    4. `HUMAN_OVERRIDE`：用戶透過 Telegram 干預嘅決定同原因（教識 Agent 用戶嘅風險偏好）。
* **防止 `SKILL.md` 自我修改過度擬合（Overfitting）**：
  * 交易手**唔可以直接覆寫線上 `SKILL.md`**。
  * 每日／每週復盤時，如果 Agent 認為策略規則要改，只可輸出 `SKILL_PROPOSAL`（diff 建議）推播去 Telegram，由人類審核後先合併並 `git commit` 生效。

### 4.3 Layer 1: Scanner + `jev` / `gemini-decision-1` 閘門
* **頻率**：每 5 或 15 分鐘由 OS cron / timer 執行（唔經過 Hermes 對話 session）。
* **單次呼叫設計**：將精簡 JSON（價格結構、多時間框架趨勢、ATR、Funding Rate、OI 變化、距離關鍵支撐阻力位、近期重要宏觀事件）作為 `state`，一次過評估 4–6 條 typed questions：
  * `is_actionable_setup` (`noul`)：目前有冇高勝率明確結構？
  * `market_regime` (`choice`)：`trend_up` / `trend_down` / `choppy_range` / `news_spike`
  * `setup_quality` (`score`: 1–5)：結構清晰度與盈虧比評分
  * `chase_risk` (`noul`)：是否已嚴重偏離均值／有追高殺低風險？
* **放行條件**：只有 `is_actionable_setup` 概率 ≥ 0.70、`setup_quality` ≥ 4、且 `chase_risk` 為否，先透過 webhook / CLI 喚醒 Hermes `trader` profile 進入 System 2 深度評估。

### 4.4 Layer 3: Deterministic Risk Engine & Execution Broker
所有由 Hermes 發出嘅落單請求必須經過 `risk_engine.py`，任何一條唔通過即直接拒絕並回傳具體原因：

| 風控項目 | 預設初期參數（寫死於 `risk_limits.yaml`） | 說明 |
| :--- | :--- | :--- |
| **白名單幣種** | `["BTC", "ETH", "SOL"]` | 禁止高滑點小幣／土狗幣 |
| **執行模式** | `PAPER` / `STAGED_APPROVAL` / `LIVE` | 由運維環境變數鎖定，Agent 不可改 |
| **單筆最大風險** | `<= 0.5% ~ 1.0%` 帳戶淨值 | 按 `|entry - stop_loss| * qty` 強制反推最大下單量 |
| **最大槓桿上限** | `<= 3x`（初期建議 `1x–2x`） | 同時喺交易所帳戶端設定槓桿上限雙重保險 |
| **單筆最大名義倉位** | `<= 25%` 淨值 | 防止極窄止損導致槓桿過大 |
| **同時最大持倉數** | `<= 2` 筆 | 避免高相關性幣種同時爆倉（e.g. BTC + ETH 同方向計風險敞口） |
| **強制止損檢查** | 必須附帶有效 `stop_loss` | 檢查方向正確、距離在 `[0.5*ATR, 4*ATR]` 合理範圍，並原子性掛上交易所端 Trigger SL |
| **最低盈虧比 (R:R)** | `>= 1.5` | 按 `(TP - Entry) / (Entry - SL)` 計算 |
| **日內回撤熔斷** | `-3.0%`（已實現＋未實現） | 觸發即鎖定禁止開新倉＋Telegram 高優警報 |
| **每週回撤熔斷** | `-7.0%` | 觸發即全平／鎖定，須人手解鎖 |
| **連輸冷卻期** | 連續 2 筆止損 → 冷卻 6 小時 | 防止震盪市反覆被掃／報復性開單 |
| **冪等與頻率限制** | Deterministic `client_order_id` + 15m 內同幣種最多 1 單 | 防止重試／Cron 重疊導致重複開倉 |

#### 獨立 Watchdog（`watchdog.py`，每 60 秒）
* **完全獨立於 Hermes 與 LLM**，直接輪詢交易所倉位同掛單：
  1. 檢查每個真實持倉喺交易所端**是否真係掛住對應數量嘅 Reduce-Only Stop Loss**；若缺失超過 60 秒 → 自動補掛保護性止損或市價緊急平倉＋發 Telegram 緊急警報。
  2. 對帳交易所真實餘額／持倉 vs 本地 SQLite Ledger；若出現漂移（例如人手喺交易所 App 操作過）→ 自動同步狀態並通知 Agent。
  3. 檢查日內／每週實時總回撤（包含未實現虧損），跌穿熔斷線即直接觸發保護動作，**唔等 LLM 醒先處理**。

### 4.5 Layer 4: Telegram 主動報數與人機控制
* **獨立 Bot**：經 `@BotFather` 申請專屬 Bot，僅白名單本人 Telegram User ID 可互動。
* **主動推播清單**：
  * **開單／提案報數**：幣種、方向、入場、SL、TP、R:R、風險金額（USD & %）、核心理由、Hindsight 引用嘅歷史經驗。
  * **半自動審批（Phase 2 `STAGED_APPROVAL`）**：Bot 彈出提案卡片（設 5–10 分鐘過期時間），用戶覆 `/approve <id>` 或 `/reject <id>` 先真正送單。
  * **每 4 小時持倉簡報**：**有持倉先發**，空倉保持安靜。
  * **每日 23:00 HKT 收盤日報**：當日成交數、勝率、淨 PnL、最大浮虧、Hindsight `reflect` 3 點總結、策略改進建議（如有）。
  * **緊急警報（即時）**：觸發熔斷、Watchdog 發現缺止損、API 連續失敗、Heartbeat 超時。
* **高優先指令（直接調用 Broker，不經 LLM 思考以免延遲）**：
  * `/pause` — 立即鎖死新開倉
  * `/resume` — 恢復開倉
  * `/flatten` — 立即撤銷全部掛單＋市價全平
  * `/status` — 即時吐出交易所真實倉位、淨值、日內 PnL 與熔斷狀態

---

## 5. 安全威脅模型（Security & Blast Radius）

| 威脅情境 | 防禦措施 |
| :--- | :--- |
| **外部新聞／社交貼文 Prompt Injection** | 外部文本先經 `jev`/結構化清洗；System 2 喺交易 session 禁用 shell/filesystem 寫入；所有落單必須過確定性 `risk_engine.py` |
| **API Key 洩漏／被盜提幣** | 獨立子帳戶、細額資金上限、交易所端嚴格關閉 Withdraw / Internal Transfer、綁定 VPS 固定 IP 白名單 |
| **LLM 幻覺計錯倉位或重複下單** | 倉位由 Risk Engine 按 SL 距離反算（唔信 LLM 傳入嘅大數）；強制 `client_order_id` 冪等鎖 |
| **VPS 斷電／Hermes 當機導致裸奔倉位** | 所有止損單必須掛喺**交易所端（Exchange-side Trigger SL）**，唔靠本地腳本盯盤平倉；加上獨立 Watchdog 監控 |
| **Hindsight 記憶污染／策略漂移** | 專屬 Bank 隔離＋禁止無意義 `auto_retain`＋`SKILL.md` 修改必須人工審批＋Git 版本回滾 |
| **Backup 誤推機密上 GitHub** | `.gitignore` 雙重攔截＋`backup_sync.sh` 只白名單複製指定非敏感檔案＋push 前自動跑 secret regex 掃描 |

---

## 6. 部署拓撲與預估月度成本

### 6.1 部署環境建議
* **主機**：單台輕量 Linux VPS（推薦新加坡／東京機房，延遲低且合規支援主流 Crypto API），規格 `2 vCPU / 4 GB RAM / 40 GB SSD` 已綽綽有餘。
* **安全連線**：關閉 SSH 密碼登入與非必要公網埠，透過 **Tailscale** 內網 SSH 管理。
* **進程守護**：3 個獨立 `systemd` service（`Restart=always`）：
  1. `trading-broker.service`（Execution + Risk Engine）
  2. `exchange-watchdog.service`（60 秒獨立對帳＋止損保護）
  3. `hermes-trader-gateway.service`（Hermes `trader` profile Gateway + Cron）
  * 外加 1 個 `systemd timer`：`market-scanner.timer`（每 15 分鐘跑 Layer 1 掃描與 System 1 Gate）。

### 6.2 預估每月運行成本（15 分鐘掃描頻率）
| 項目 | 預估用量 | 預估月費 (USD) |
| :--- | :--- | :--- |
| **VPS (2C/4G)** | 24/7 常駐 | ~$6 – $12 |
| **Layer 1 (`jev` / `gemini-decision-1`)** | ~2,880 次/月 × ~1.5K input，0 output | **~$0.50** |
| **Layer 2 (System 2 主模型)** | 經 System 1 過濾後預計每日只喚醒 3–8 次（含復盤） | ~$5 – $25（視所選模型） |
| **Hindsight Cloud** | 只寫入高價值交易事件＋每日 1 次 `reflect` | 視現有方案額度（極低消耗） |
| **合計** | — | **~$12 – $40 / 月** |

---

## 7. 分階段上線計劃（Phased Rollout）

### Phase 0：基建與隔離驗證（Day 1–3）
* 建立 `hermes profile create trader`、專屬 Telegram Bot、專屬 Hindsight Bank。
* 實作 `risk_engine.py` + `paper.py` adapter + `watchdog.py`，完成單元測試。
* 驗證 `/pause`、`/flatten`、熔斷鎖死、重複下單攔截全部正常。

### Phase 1：Paper Trading 模擬盤試跑（Week 1–2）
* 鎖定 `MODE=PAPER` 跑足 7–14 日。
* **驗收指標**：
  * 0 次重複下單、0 次漏掛止損、0 次未處理異常崩潰。
  * Layer 1 成功過濾掉 ≥ 80% 垃圾時間（System 2 喚醒次數合理、月費可控）。
  * Hindsight 記憶庫無噪音堆積，每日 `reflect` 內容具實際參考價值。
  * Telegram 報數清晰準時，唔會刷屏煩擾。

### Phase 2：半自動實盤／Testnet（Week 3–4）
* 切換至 `MODE=STAGED_APPROVAL`（先接 Hyperliquid Testnet 或極細額實盤子帳戶）。
* AI 搵到機會主動喺 Telegram 報數提案，由人手 `/approve` 先真正執行。
* 核對模擬盤 vs 實盤嘅滑點、手續費與資金費率差異。

### Phase 3：受限全自動小資金實盤（Month 2+）
* 確認 Phase 2 邏輯與穩定性後，切換至 `MODE=LIVE`（固定細本金上限，例如 $300–$1,000）。
* 維持每週一次人手 Review：`git diff` 審批 `SKILL.md` 改動、檢查 Hindsight Bank 健康度與實盤回撤曲線。

---

## 8. 給 Claude Review 嘅重點審核清單（Review Prompt Checklist）

請審閱者從 **資深量化系統架構師＋安全工程師** 角度，重點挑骨頭並提出具體修改建議：

1. **競態條件與狀態一致性（Race Conditions）**：
   * 當「Layer 1 觸發 System 2 開單」、「Watchdog 60 秒對帳／觸發熔斷」、「用戶喺 Telegram 執行 `/flatten`」同時發生時，Broker 層嘅鎖（locking）同狀態機應該點設計先唔會撞車？
2. **單點故障與異常恢復（Failure Modes & Crash Recovery）**：
   * 如果落主單成功，但掛交易所端 Stop Loss 嘅第二次 API call 失敗／超時點處理？（應優先用交易所原生 bracket/TP-SL 單，定失敗即市價回滾平倉？）
   * 如果 Hindsight Cloud 短暫離線，交易手應該 degrade（繼續按規則運作並 cache retain）定係暫停開新倉？
3. **安全邊界與工具權限**：
   * Hermes `trader` profile 喺實際運行中仲有邊啲容易被忽略嘅攻擊面（例如透過 MCP 錯誤訊息注入、Hindsight 歷史記憶中毒、Telegram `/pause` 指令被繞過）？
4. **System 1 Gate (`jev`/`gemini-decision-1`) 嘅盲區**：
   * 用非生成式決策模型做第一層篩選時，有冇可能出現「高漏報（missed opportunities）」或「分數唔穩定」？點樣做校準（calibration）同記錄假陰性（false negatives）？
5. **策略進化閉環（Hindsight `reflect` → `SKILL.md`）**：
   * 每日復盤會唔會令交易手對短期雜訊過度反應？建議幾耐做一次 `SKILL.md` 迭代（例如按成交筆數 N≥20 而非按天數）？
6. **MVP 精簡建議（Anti-Overengineering）**：
   * 邊啲部分應該喺 v1 直接砍走以加快上線到 Phase 1 Paper Trading，邊啲部分係絕對唔可以慳？
7. **目標交易所選型建議**：
   * 對比 **Hyperliquid Perps（DEX API / Testnet 友好）** vs **CEX（Binance / Bybit / OKX 經 CCXT）**，喺呢套架構下（特別係原子化掛止損、子帳戶隔離、IP 限制、資金費率成本）邊個更適合做 v1 首選？
