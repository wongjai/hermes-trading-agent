# Hermes Autonomous Crypto Trading Agent — Deployment Blueprint v0.2

| | |
| :--- | :--- |
| **Version** | 0.2 |
| **Status** | Draft for review |
| **Date** | 2026-12-06 |
| **Revision** | 2026-12-06 r2 — Hermes profile topology (§6.0) added for review |
| **Supersedes** | `BLUEPRINT.md` (v0.1, kept unchanged for reference) |
| **Repo** | `wongjai/hermes-trading-agent` (private) |

**Conventions.** MUST / MUST NOT / SHOULD / MAY are normative. Every normative requirement has a stable ID (`SEC-01`, `RISK-03`, ...). Code implementing a requirement MUST reference it with a comment `@spec <ID>`. IDs are never renumbered or reused; a withdrawn requirement keeps its ID and is marked withdrawn. Anything not confirmed against a primary source is tagged inline `VERIFY: V-nn` and listed in §19. Numeric defaults live in `risk_limits.yaml` (§7.2) unless stated otherwise. All times are UTC unless a zone is given.

## 0. Changelog v0.1 → v0.2

| # | v0.1 finding | Resolution in v0.2 | Section(s) |
| :--- | :--- | :--- | :--- |
| 1 | Exchange key placed in the Hermes profile `.env` | Broker and watchdog run as separate Unix users; keys and `risk_limits.yaml` unreadable by the Hermes user; narrow authenticated Unix-socket API; full process/user/secret/IPC matrix | §2.2–§2.4 |
| 2 | Kill switch depended on the Hermes gateway | Two bots: `trader` (Hermes) and `ops` (deterministic `opsbot` service, no LLM); `/approve` is never an agent tool; approvals bind to id + param hash + expiry and re-run risk at current price | §10, §7.8 |
| 3 | Sync direction unresolved ("symlink", VPS auto-push) | One-way Mac → GitHub → VPS with signed tags and a read-only deploy key; runtime backups go to a separate repo with a separate key; defined release and rule-change approval procedure | §3 |
| 4 | No strategy or edge defined; acceptance measured plumbing only | Setup-spec template, one illustrative unvalidated setup, mandatory backtest baseline, testnet plumbing track in parallel with paper, operational vs statistical acceptance | §4, §18 |
| 5 | Risk numbers interact; several undefined | Explicit sizing formula with binding-constraint analysis, slippage and fee buffer, ATR(14, 1h) stop band, net R:R, UTC day/week boundaries, equity baseline, isolated margin, correlation bucket | §7.2–§7.4, §9 |
| Q1 | Race conditions | Broker is the single exchange writer with one priority queue; state checked at dequeue; three state machines with transition tables; SQLite WAL single writer; crash recovery; `client_order_id` derivation | §7.5–§7.8, §7.10 |
| Q2 | Failure modes | Native bracket (`normalTpsl`) first, bounded SL retry then immediate reduce-only close; Hindsight never gates trading; FMEA table | §7.9, §11, §14 |
| Q3 | Security | Memory-poisoning controls, structured event tags only, entry-point toolset verification, skill self-editing disabled and backed by file permissions, Telegram 2FA and allowlist, updated threat model | §6.5, §11.4, §15 |
| Q4 | Gate blind spots | Deterministic triggers first; LLM gate in shadow mode with promotion criteria; every scan logged and forward-labelled; exploration sample; one versioned question set | §5 |
| Q5 | Strategy evolution | Iteration by closed-trade count (N ≥ 30); version stamping on every trade; proposals cite ledger stats and are backtested before merge | §12 |
| Q6 | MVP | Must-have vs deferred list | §18.1 |
| Q7 | Exchange | Hyperliquid for v1; API wallet lifecycle and expiry monitoring; subaccount layout; CEX as a later option | §16 |
| C | Scan cadence 5–15m vs cost table at 15m | Cadence fixed at 15 minutes; cost table recomputed | §5.1, §17.6 |
| P | (r2) Hermes profile topology not stated; one profile assumed for everything LLM | Split by trust boundary: `trader` (live path, VPS) and `research` (off-host, proposals only); role-based multi-agent in the live path rejected; `reflect` profile deferred | §6.0, §2.1–§2.2, §3.6, §12, §15, §18.1 |

---

## 1. Goals, non-goals, design principles

### 1.1 Goals
1. **Autonomous scanning.** Monitor BTC, ETH and SOL perpetuals 24/7 using price, volatility, funding and open-interest data.
2. **Disciplined execution with hard risk control.** The LLM analyses and proposes. Position limits, stops and drawdown breakers are enforced by deterministic code under a different Unix user.
3. **Reporting and operator control.** Proactive Telegram reports; the operator can pause, flatten or approve at any time through a channel that does not depend on any LLM.
4. **Closed-loop review.** Every decision is logged with enough version metadata to compute per-version performance; rule changes are proposed with evidence and approved by a human.

### 1.2 Non-goals for v1
- No discretionary entries from chat ("buy BTC now"). Entries originate only from a deterministic setup trigger (`RISK-14`).
- No symbols outside the whitelist, no spot, no options, no multi-exchange routing.
- No raw news or social text reaching System 2 (§6.2).
- No automatic rule or parameter changes. No pyramiding or averaging into a position.
- No multi-agent debate, voting or LLM "risk manager" in the live path (`PRIN-07`, §6.0).
- No claim of profitability. The system is infrastructure plus a process for testing a strategy.

### 1.3 Design principles
- **PRIN-01 System 1 / System 2 split.** Frequent filtering MUST be done by deterministic code plus the typed-question decision API (`jev` / `gemini-decision-1`, treated as a black box). The reasoning model is woken only for candidates.
- **PRIN-02 Risk is never delegated to an LLM.** All capital-safety limits MUST be enforced in the broker. Enforcement MUST rest on OS permissions and process separation, not on the agent lacking a tool.
- **PRIN-03 Strict isolation.** Dedicated Hermes profile, dedicated Unix users, dedicated Telegram bots, dedicated exchange master wallet and subaccount, dedicated memory bank.
- **PRIN-04 Progressive autonomy.** `PAPER` → `STAGED` → `LIVE`. The execution mode is deploy-time configuration (`OPS-04`).
- **PRIN-05 Idempotency and exchange as source of truth.** Every order carries a deterministic `client_order_id`. Position and order truth comes from the exchange; the ledger is the system's record of intent and history; memory (Hindsight) is a derived index.
- **PRIN-06 Protective actions outrank everything.** Any action that reduces risk (cancel, stop placement, reduce-only close) MUST be possible in every global state and MUST NOT depend on Hermes, an LLM provider, Hindsight or Telegram.
- **PRIN-07 Agents are split by trust boundary, not by role.** The live path has exactly one LLM step: one `trader` session that can veto or shrink one deterministic candidate. Additional Hermes profiles exist only where they sit on a different trust boundary (different secrets, inputs or reach), and each such profile runs under a different OS user or host (`SEC-13`). Role-play ensembles (bull/bear analysts, LLM risk manager, debate) MUST NOT be added to the live path.

---

## 2. Architecture and trust boundaries

### 2.1 Diagram

```text
 +--------- OFF-HOST, UNTRUSTED: never on the VPS (§6.0) -----------------------+
 |  Hermes profile `research` (sandboxed macOS user / container / VM, or own host)|
 |    holds: its own LLM key, web/search, backtest data cache, proposal push cred |
 |    holds NOT: any broker socket, bot / exchange / Hindsight token, signing key |
 +-----------------+--------------------------------------------------------------+
                   | proposal/* branch (diff + backtest report)        ^ ledger exports
                   v                                                   | (read-only copies)
 Operator review on the Mac  ->  tag signed with hardware token (touch required)

 Operator (Mac + phone)
   |  signed git tags                    Telegram                      Telegram
   v                                      (ops bot)                    (trader bot)
 GitHub: hermes-trading-agent (rules+code)    |                             |
   |  pull, read-only deploy key              |                             |
===|==========================================|=============================|===== VPS
   v                                          v                             v
 /opt/trader/releases/<tag>  (root-owned, read-only to every service user)
                                                                           
 +-------------------- UNTRUSTED ZONE (LLM-driven) ----------------------------+
 |  user `hermes`: Hermes gateway, profile `trader`  (System 2)                 |
 |    secrets: LLM provider key, trader-bot token, agent API token              |
 |    tools: broker agent API only (propose, close-request, tighten, query)     |
 +----------^------------------------------------+-----------------------------+
            | wake packet (spool dir)             | agent.sock (uid check + token)
 +----------+----------------+                    |
 | user `scanner` (timer 15m)|                    |
 |  market_scanner.py        |                    |
 |  decision_gate.py -> jev  |                    |
 |  writes scanner.db        |                    |
 +---------------------------+                    |
 ============================ TRUST BOUNDARY (Unix users, file modes, sockets) ==
 +------------------------------------------------v----------------------------+
 |  user `broker`: trading-broker  (risk engine + single exchange writer)       |
 |    secrets: API wallet key A, ops-bot token (send only)                      |
 |    priority command queue -> exchange adapter (paper | HL testnet | HL main) |
 |    ledger.db (SQLite WAL, single writer)                                     |
 +------^----------------------^-----------------------------^-----------------+
        | admin.sock           | wd.sock                      | signed actions
 +------+-----------+   +------+-----------------------+      v
 | user `opsbot`    |   | user `watchdog` (60 s loop)   |   Hyperliquid API
 |  ops-bot updates |-->|  secrets: API wallet key B,   |-----^ (direct only when
 |  (sole consumer) |   |  ops-bot token (send only)    |       broker is fenced)
 |  no LLM          |   |  wd-emerg.sock, fence file    |
 +------------------+   +--------------+----------------+
                                       | ping every loop
                                       v
                        External heartbeat monitor (another host / service)
```

### 2.2 Process, user and secret matrix

- **SEC-01** Each row below MUST run under its own Unix system user with no login shell and no sudo rights except those listed in `SEC-07`.
- **SEC-02** The exchange API wallet keys and `risk_limits.yaml` MUST NOT be readable or writable by users `hermes` or `scanner`. This MUST be verified by an automated permission test in the deploy procedure (`DEP-05` step 7) that runs `sudo -u hermes test -r <path>` for every path in the "not readable" set and fails the deploy on success.
- **SEC-03** The master wallet private key MUST never be present on the VPS in any form.
- **SEC-16** Adding the `research` and `reflect` profiles changes nothing for user `hermes`: it holds exactly the secrets in its row below and gains no tool, token, network route or file access because of them.

| Process (systemd unit) | Unix user | Secrets held | Reads | Writes | Network / IPC |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `hermes-trader-gateway` | `hermes` | LLM provider key; `trader` bot token; agent API token | Hermes profile dir; release dir (rules are read-only copies); wake spool | `sessions/`, `state.db` inside its profile; nothing else | Outbound: LLM provider, Telegram. IPC: `agent.sock` client |
| `market-scanner` (timer) | `scanner` | `jev` API key; agent API token (scanner scope: `GET /v1/state`) | release dir; `/etc/trader/scanner/` | `scanner.db`; wake spool | Outbound: exchange public info API, `jev`. No exchange signing. |
| `trading-broker@<inst>` | `broker` | API wallet key A; ops-bot token (send only); agent API token hash | `/etc/trader/<inst>/` (`risk_limits.yaml`, `broker.env`); `scanner.db` (read-only); fence file | `ledger.db`; `/run/trader/<inst>/heartbeat` | Outbound: exchange API, Telegram `sendMessage`. IPC server: `agent.sock`, `admin.sock`, `wd.sock` |
| `exchange-watchdog@<inst>` | `watchdog` | API wallet key B; ops-bot token (send only); heartbeat-monitor URL | `ledger.db` (read-only); `risk_limits.yaml` | `watchdog.db`; fence file | Outbound: exchange API, Telegram `sendMessage`, heartbeat monitor. IPC: `wd.sock` client, `wd-emerg.sock` server |
| `trader-opsbot` | `opsbot` | ops-bot token (the only update consumer); operator allowlist | `/etc/trader/opsbot/` | its own log only | Outbound: Telegram. IPC client: `admin.sock`, `wd-emerg.sock` |
| `testnet-exerciser` (timer, Phase 1b only) | `exerciser` | agent API token for the `testnet` instance | release dir; testnet public market data | its own candidate DB (`scanner-testnet.db`, same schema as `scanner.db`) | Outbound: exchange testnet info API. IPC: `agent.sock` of `testnet` only |
| `trader-reporter` (timers) | `opsbot` | (shares ops-bot token) | `ledger.db` (read-only) | none | Outbound: Telegram `sendMessage` |
| `trader-deploy` (manual) | `deploy` | read-only deploy key for the rules repo | GitHub | `/opt/trader/releases/` via a root-owned install step | Outbound: GitHub |
| `trader-backup` (timer, deferred) | `backup` | deploy key with write access to the backup repo only | `ledger.db` (read-only) | `/var/backups/trader/` | Outbound: GitHub (backup repo) |
| `trader-memsync` (deferred) | `memsync` | Hindsight API key | `ledger.db` (read-only) | `/var/lib/trader/memsync/` (delivery state, `unsent-retains/`) | Outbound: Hindsight. IPC server: recall-only socket for `hermes` |
| Hermes profile `research` (**not on the VPS**; §6.0) | Mac: dedicated macOS user `hermes-research`, or container/VM; or a separate host | Its own LLM provider key (not the `trader` key); web/search credentials; push credential limited to proposals (`DEP-13`) | A clone of the rules repo; read-only copies of ledger exports; public market data | Its sandbox only: backtest data cache, working tree | Outbound: web, LLM provider, market-data APIs, GitHub. No Tailscale route to the VPS, no broker socket of any kind |
| Hermes profile `reflect` (deferred with §11; §6.0 option D) | `reflect` (own Unix user on the VPS, or off-host) | Its own LLM key; Hindsight credential for reflect/recall | `ledger.db` (read-only) or exports | A spool directory of narrative text picked up by the reporter | Outbound: LLM provider, Hindsight. No `agent.sock`, no admin socket, no bot token |

### 2.3 File ownership and modes

- **SEC-04** The following ownership and modes MUST be applied by the deploy procedure and re-asserted on every deploy. Paths inside the Hermes profile are as assumed in v0.1 (VERIFY: V-37, profile directory layout).

| Path | Owner:group | Mode | Notes |
| :--- | :--- | :--- | :--- |
| `/opt/trader/releases/<tag>/` | `root:root` | dirs `0755`, files `0644` | Immutable code and rule files |
| `/etc/trader/<inst>/risk_limits.yaml` | `root:trader-risk` | `0640` | Group `trader-risk` = `broker`, `watchdog` |
| `/etc/trader/<inst>/broker.env` (mode, venue, addresses) | `root:broker` | `0640` | Contains `EXEC_MODE` |
| `/etc/trader/<inst>/keys/agent_a.key` | `broker:broker` | `0400` | Directory `0700 broker` |
| `/etc/trader/<inst>/keys/agent_b.key` | `watchdog:watchdog` | `0400` | Directory `0700 watchdog` |
| `/var/lib/trader/<inst>/ledger.db` (+ `-wal`, `-shm`) | `broker:trader-ledger-ro` | `0640`, dir `0750` | Group = `watchdog`, `opsbot`, `backup`, `memsync`. Not `hermes`, not `scanner` |
| `/var/lib/trader/scanner/scanner.db` | `scanner:broker` | `0640` | Broker reads candidates |
| `/var/lib/trader/<inst>/watchdog.db` | `watchdog:watchdog` | `0600` | |
| `/run/trader/<inst>/fence` (directory) | `watchdog:trader-risk` | `0750` | Watchdog creates `EMERGENCY` (later renamed `CLEARED`) inside; broker reads only |
| `/var/spool/trader/wake/` | `scanner:hermes` | `2770` | Scanner writes, Hermes reads and deletes |
| `~hermes/.hermes/profiles/trader/SOUL.md`, `skills/**` | `root:hermes` | files `0444`, dirs `0555` | Hermes cannot edit or add skills (`SEC-12`) |
| `~hermes/.hermes/profiles/trader/.env` | `hermes:hermes` | `0600` | Holds only the secrets listed for `hermes` in §2.2 |

- **SEC-05** Because SQLite WAL readers need the `-shm` file, read-only consumers MUST open `ledger.db` with `mode=ro` URIs; the directory group permission MUST allow reading `-wal`/`-shm` but not creating files. VERIFY: V-20 (read-only WAL access without directory write permission works on the deployed SQLite version; if not, consumers MUST query through a broker read endpoint instead).

### 2.4 IPC endpoints and authorization

- **SEC-06** All inter-process APIs MUST be HTTP over Unix domain sockets. No trading API may listen on TCP. Each server MUST authenticate the peer by `SO_PEERCRED` uid against a fixed allowlist and additionally require a bearer token (defence in depth; the uid check is the primary control).

| Socket | Server | Allowed client uid(s) | Endpoints |
| :--- | :--- | :--- | :--- |
| `/run/trader/<inst>/agent.sock` (`0660 broker:trader-agent`, group = `hermes`, `scanner`) | broker | `hermes` (all routes listed); `scanner` (`GET /v1/state` only); on the `testnet` instance `exerciser` instead of `hermes` | `POST /v1/proposals`; `POST /v1/positions/{symbol}/close-request`; `POST /v1/positions/{symbol}/tighten-stop`; `GET /v1/state`; `GET /v1/positions`; `GET /v1/proposals/{id}`; `GET /v1/trades?limit=`; `GET /v1/candidates/{id}`; `GET /v1/limits` (read-only view) |
| `/run/trader/<inst>/admin.sock` (`0660 broker:trader-admin`, group = `opsbot`) | broker | `opsbot`, `root` | `POST /v1/admin/approve`; `/reject`; `/pause`; `/resume`; `/flatten`; `/unlock-weekly`; `/adopt`; `GET /v1/admin/status` |
| `/run/trader/<inst>/wd.sock` (`0660 broker:watchdog`) | broker | `watchdog` | `GET /v1/wd/ping`; `POST /v1/wd/report`; `POST /v1/wd/rejoin` |
| `/run/trader/<inst>/wd-emerg.sock` (`0660 watchdog:trader-admin`) | watchdog | `opsbot`, `root` | `POST /v1/emerg/flatten`; `POST /v1/emerg/fence`; `POST /v1/emerg/clear-fence`; `GET /v1/emerg/status` |

**What Hermes may and may not do:**

| Hermes MAY (via `agent.sock`) | Hermes MUST NOT be able to (no route exists on `agent.sock`; admin socket rejects its uid) |
| :--- | :--- |
| Submit a trade proposal bound to a scanner candidate | Approve or reject a proposal |
| Request a reduce-only close of an open position | Change execution mode or venue |
| Request moving a stop in the risk-reducing direction | Pause, resume, unlock, adopt, clear the fence |
| Query state, positions, proposals, trades, effective limits | Read or edit `risk_limits.yaml`, keys, `ledger.db`, `scanner.db` |
| | Place, modify or cancel orders directly; change leverage or margin mode |

- **SEC-07** Privileged operations are limited to: (a) `watchdog` MAY run exactly `systemctl stop` and `systemctl start` on `trading-broker@<inst>.service` through a rule naming those exact commands (fencing and rejoin, `WD-07`, `WD-09`); (b) a root-owned systemd path unit starts a Hermes one-shot session when a wake packet appears (`S2-02`). No other user has sudo.
- **SEC-08** The ops-bot token is held by three users (`opsbot`, `broker`, `watchdog`). Only `opsbot` calls `getUpdates`. `broker` and `watchdog` use the token only for `sendMessage`. A leaked token lets an attacker read or steal updates and send messages, but not issue commands, because commands are accepted only from updates the `opsbot` process itself received and whose `from.id` is allowlisted (`TG-03`). Token rotation procedure: revoke through BotFather, write the new token to the three env files, restart the three units.

---

## 3. Repository layout and deploy / backup flows

### 3.1 Direction of flow

```text
 Mac (authoring, tests, backtests, signing key)
   --push signed tag-->  GitHub: wongjai/hermes-trading-agent        (rules + code)
                             --pull (read-only deploy key)-->  VPS /opt/trader/releases/<tag>

 VPS (ledger exports, sanitized state)
   --push (key valid for backup repo only)-->  GitHub: wongjai/hermes-trading-agent-runtime
                             --pull-->  Mac (analysis, backtest comparison)
```

- **DEP-01** Rules and code MUST flow one way: Mac → GitHub → VPS. The VPS MUST hold only a read-only deploy key for the rules repo. No credential with write access to the rules repo may exist on the VPS.
- **DEP-02** Runtime artefacts MUST go to a separate repository (proposed name `hermes-trading-agent-runtime`) using a deploy key that has write access to that repository only (VERIFY: V-32, repo to be created). Nothing in the runtime repo is ever deployed or executed. The Mac treats its contents as untrusted data.
- **DEP-03** No symlinks between repo and runtime. Runtime copies of rule files are installed from a release directory by the deploy procedure.

### 3.2 Rules repo layout

```text
hermes-trading-agent/
├── BLUEPRINT.md / BLUEPRINT-v0.2.md
├── hermes/
│   ├── SOUL.md
│   ├── config.template.yaml          # no secrets
│   └── skills/trading-playbook/SKILL.md
├── strategy/
│   ├── setups/<setup_id>.yaml        # setup specs (§4.1)
│   └── backtests/<setup_id>/<spec_version>/report.json
├── scanner/
│   ├── market_scanner.py  decision_gate.py  indicators.py
│   ├── questions.yaml                # versioned question set (§5.3)
│   └── events.yaml                   # scheduled-event calendar (structured)
├── broker/
│   ├── server.py  risk_engine.py  sizing.py  queue.py  state_machines.py
│   ├── executor.py  recovery.py  ledger.py  schema.sql
│   ├── risk_limits.yaml              # defaults; per-instance copy installed to /etc/trader/<inst>/
│   └── adapters/{base,paper,hyperliquid}.py
├── watchdog/watchdog.py
├── opsbot/{opsbot.py,reporter.py}
├── backtest/{engine.py,replay.py}    # shares indicators.py, sizing.py and the paper fill model
├── ops/
│   ├── systemd/  deploy.sh  kill_switch.sh  permission_test.sh  testnet_exerciser.py
│   └── backup_export.sh
├── tests/
└── .env.example
```

### 3.3 Release and deploy procedure

- **DEP-04** A release is an annotated, signed git tag `vMAJOR.MINOR.PATCH` created on the Mac. The signing public key is pinned on the VPS at `/etc/trader/release_signing.pub` (root-owned). VERIFY: V-21 (choose GPG or SSH signing; `git verify-tag` must work non-interactively with the pinned key).
- **DEP-05** Deployment MUST be started manually by the operator over SSH (`sudo /opt/trader/bin/deploy.sh <tag> <inst>`). There is no automatic pull. Steps, in order; any failure aborts and leaves the previous release active:
  1. As `deploy`: `git fetch --tags` with the read-only key; `git verify-tag <tag>`; export the tag to `/opt/trader/releases/<tag>/` (root-owned after install).
  2. Build a virtualenv from a lock file with hashes (`pip install --require-hashes`).
  3. Run unit tests for `risk_engine`, `sizing`, `state_machines`, `recovery`. Coverage of `risk_engine.py` and `sizing.py` MUST be 100% of branches.
  4. Preflight via `admin.sock`: global state MUST be `PAUSED` (operator pauses first) and every symbol MUST be `FLAT` or `PROTECTED`. A deploy with a symbol in any other state is refused.
  5. Validate the new `risk_limits.yaml` against the hard ceilings compiled into the broker (`RISK-02`).
  6. Install per-instance config into `/etc/trader/<inst>/`; install `SOUL.md` and `skills/` into the Hermes profile as root-owned read-only files; apply §2.3 modes.
  7. Run `ops/permission_test.sh` (`SEC-02`).
  8. Switch the `/opt/trader/current` symlink; restart in order: broker (runs crash recovery, §7.10) → watchdog → opsbot → Hermes gateway.
  9. Broker writes a `config_versions` row (§13) with the release tag and the SHA-256 and git blob SHA of every rule file.
  10. Operator checks `/status` and sends `/resume` on the ops bot.
- **DEP-06** Rollback is the same procedure with the previous tag. The previous two release directories MUST be retained.
- **DEP-07** Changing `EXEC_MODE`, venue or account addresses requires editing `/etc/trader/<inst>/broker.env` as root and restarting the broker. Setting `EXEC_MODE=LIVE` on mainnet additionally requires `LIVE_CONFIRM=<tag>` equal to the deployed tag; otherwise the broker refuses to start. Every new release therefore needs an explicit re-confirmation for live trading.

### 3.4 Approval of rule changes

- **DEP-08** Changes to any of `risk_limits.yaml`, `SKILL.md`, `SOUL.md`, `strategy/setups/*.yaml`, `scanner/questions.yaml`, `scanner/events.yaml` are "rule changes". A rule change MUST: (a) be a pull request or reviewed commit on the Mac/GitHub side; (b) cite the evidence required by §12; (c) be merged only by the operator; (d) reach the VPS only inside a signed release tag.
- **DEP-09** A change that loosens any risk limit (higher risk %, leverage, notional, position count, wider breakers, shorter cooldowns) MUST be in its own commit whose message starts with `RISK-LOOSEN:` and MUST be the only rule change in that release, so its effect is attributable.
- **DEP-10** GitHub branch protection on `main` and required signed tags SHOULD be enabled. The operator's GitHub account MUST use 2FA.

### 3.5 Backups

- **DEP-11** MVP: a daily timer (user `backup`) runs `sqlite3 ledger.db ".backup"` into `/var/backups/trader/<inst>/ledger-YYYYMMDD.db` and keeps 30 days. The operator pulls these from the Mac over Tailscale (`scp`), so no push credential is needed on the VPS at all.
- **DEP-12** Deferred: `ops/backup_export.sh` exports whitelisted tables to CSV (trades, daily equity, config versions, incidents; never keys, tokens, addresses of the master wallet, or raw LLM transcripts), runs a secret-pattern scan, and pushes to the runtime repo. A scan hit aborts the push and raises an ops alert.

### 3.6 Research output flow

```text
 research sandbox --push proposal/<topic>--> GitHub (proposal branch, or a separate proposals repo)
        operator on the Mac: fetch, read the diff, re-run the backtest outside the sandbox, merge to main
        operator: sign tag with hardware token --> GitHub --> VPS pull + verify (DEP-04, DEP-05)
 VPS backups --> operator's Mac --> read-only copy placed into the research sandbox
```

- **DEP-13** The `research` profile MAY push only branches named `proposal/*`. Its credential MUST NOT be able to push `main`, push or move tags, change repository settings, or read the runtime backup repo with write access. VERIFY: V-39 (which GitHub mechanism enforces this on a private repo under the operator's plan: branch/tag rulesets or protection, and whether any token type can be limited to a branch pattern). **Fallback that needs no GitHub feature:** research pushes to a separate repository (`hermes-trading-agent-proposals`) with a deploy key valid only there; the operator fetches from it and cherry-picks. Either way this is a convenience control: the gate that matters is the signed-tag verification on the VPS (`DEP-04`), which a branch can never satisfy.
- **DEP-14** Everything arriving from `research` is untrusted input to a human review: the diff, the backtest report and any accompanying text. Before merging a rule change the operator MUST re-run the backtest from the proposed commit in an environment the research profile cannot write to (the operator's own account or CI) and confirm the report matches. A report that cannot be reproduced is not evidence.
- **DEP-15** A proposal that changes rule files (`DEP-08` list) MUST NOT, in the same branch, change code under `broker/`, `watchdog/`, `opsbot/`, `ops/`, `scanner/*.py` or `backtest/`. Code changes are reviewed and released separately, so a rule proposal cannot carry its own modified judge.
- **DEP-16** Ledger exports reach the sandbox as copies made by the operator (or a job running as the operator) from the backups of `DEP-11`/`DEP-12`. The research profile has no credential for the VPS and no live read path to `ledger.db`.
- **SCAN-09** `scanner/events.yaml` MAY be curated by `research`, since it is derived from web content. Its schema is therefore strict: only the enumerated fields of `SCAN-07`, enum values, ISO timestamps and whitelisted symbols; no free-text field of any kind. The deploy procedure and the scanner both validate it and refuse the file on any unknown key or value. This is what stops web text from riding into the live path inside the calendar.

---

## 4. Strategy layer

v0.1 defined no setup. v0.2 does not claim an edge either; it defines how a setup is specified, tested and admitted.

### 4.1 Setup-spec template

- **STRAT-01** Every tradable setup MUST be a file `strategy/setups/<setup_id>.yaml` that is fully deterministic: given a market snapshot, a program can decide whether the trigger fired and compute entry, stop and target without an LLM.
- **STRAT-02** Required fields:

```yaml
setup_id: string            # stable id, e.g. "S1_TREND_BREAKOUT"
spec_version: int           # bump on any change; backtests are per version
status: illustrative | backtested | paper | live | retired
symbols: [BTC, ETH, SOL]
direction: long | short | both
eval_timeframe: 1h          # trigger evaluated only on a newly closed bar of this timeframe
indicators:                 # every indicator with period, timeframe, price source; closed bars only
  - {name: atr, period: 14, tf: 1h, method: wilder}
filters:                    # all must be true; each is a deterministic expression
  - id: string
    expr: string
trigger:                    # all must be true on the just-closed eval bar
  - id: string
    expr: string
entry:
  type: marketable_limit    # IOC limit at mid * (1 ± max_entry_slippage_pct)
  max_chase_atr: float      # entry invalid if mid has moved more than this many ATR beyond the trigger close
  valid_for_s: int          # candidate lifetime
stop:
  rule: string              # formula for the stop price
target:
  rule: string              # formula for the take-profit price
invalidation:               # conditions that close an open position early (evaluated by the broker)
  - {id: time_stop, max_hold_bars: int}
management: none            # v1: no trailing, no scaling
expected:                   # filled from the backtest report, never by hand
  backtest_report: path
  trades: int
  win_rate: float
  mean_r_net: float
  r_stdev: float
  max_drawdown_r: float
```

- **STRAT-03** A setup MAY be used by the scanner only if `status` is `backtested`, `paper` or `live` and `expected.backtest_report` exists in the same release. `illustrative` setups are loaded only by the backtest engine.

### 4.2 Worked example — ILLUSTRATIVE, UNVALIDATED, MUST BE BACKTESTED

> This setup exists to show a complete spec and to exercise the pipeline. It has not been backtested. No statement about its win rate or expectancy is made or implied. It MUST NOT be traded with real funds until it has passed §4.3.

```yaml
setup_id: S1_TREND_BREAKOUT
spec_version: 1
status: illustrative
symbols: [BTC, ETH, SOL]
direction: both
eval_timeframe: 1h
indicators:
  - {name: atr14_1h,  fn: atr,  period: 14, tf: 1h, method: wilder}
  - {name: ema20_1h,  fn: ema,  period: 20, tf: 1h, src: close}
  - {name: ema20_4h,  fn: ema,  period: 20, tf: 4h, src: close}
  - {name: ema50_4h,  fn: ema,  period: 50, tf: 4h, src: close}
  - {name: adx14_4h,  fn: adx,  period: 14, tf: 4h}
  - {name: hh20_1h,   fn: highest_high, period: 20, tf: 1h, exclude_current: true}
  - {name: ll20_1h,   fn: lowest_low,   period: 20, tf: 1h, exclude_current: true}
  - {name: vol_sma20_1h, fn: sma, period: 20, tf: 1h, src: volume}
filters:                                   # long side shown; short side mirrors every inequality
  - {id: trend_4h,    expr: "close_4h > ema50_4h and ema20_4h > ema50_4h"}
  - {id: trend_strength, expr: "adx14_4h >= 20"}
  - {id: chase_risk,  expr: "(close_1h - ema20_1h) / atr14_1h <= 2.0"}
  - {id: no_event,    expr: "no events.yaml entry with impact=high within [-60m, +60m]"}
  - {id: spread,      expr: "spread_bps <= max_spread_bps"}
  - {id: min_atr_pct, expr: "atr14_1h / close_1h >= 0.0045"}   # RISK-28 floor (0.434%) plus margin for entry drift
trigger:
  - {id: breakout,    expr: "close_1h > hh20_1h"}
  - {id: volume,      expr: "volume_1h >= 1.2 * vol_sma20_1h"}
entry:
  type: marketable_limit
  max_chase_atr: 0.25                      # skip if mid > trigger_close + 0.25 * atr14_1h
  valid_for_s: 600
stop:
  rule: "entry - 1.5 * atr14_1h"           # short: entry + 1.5 * atr14_1h
target:
  rule: "entry + 2.5 * (entry - stop)"     # 2.5R gross; see §7.4 for why 2R gross fails net R:R
invalidation:
  - {id: time_stop, max_hold_bars: 24}     # close at market after 24 closed 1h bars
management: none
expected: {}                               # empty until backtested
```

### 4.3 Backtest baseline before paper

- **STRAT-04** Before a setup's `status` may leave `illustrative`, a backtest MUST be run with `backtest/engine.py`, which MUST import the same `indicators.py`, `sizing.py`, risk rules and fill model as the paper adapter (one implementation, three callers: backtest, paper, live pre-checks).
- **STRAT-05** Backtest requirements: (a) at least 24 months of 1h and 4h candles per symbol, more if available; (b) fees, entry slippage, stop slippage and funding modelled with the same parameters as `risk_limits.yaml`; (c) all risk rules applied (max positions, bucket caps, cooldowns, breakers); (d) chronological split — the first 70% in-sample for any parameter choice, the last 30% out-of-sample, parameters frozen before the out-of-sample run; (e) at least 100 closed trades in total and at least 30 out-of-sample, otherwise the result is "insufficient data", not a pass.
- **STRAT-06** The report (`report.json`) MUST contain: trade count, win rate, mean and standard deviation of net R per trade, expectancy in R, max drawdown in R and in % of equity, per-symbol and per-direction breakdown, per-regime breakdown, in-sample vs out-of-sample figures, the git SHA of the code and spec, and the bootstrap distribution (10,000 resamples) of mean net R for sample sizes N = 30 and N = 50. That distribution is the reference for §18 statistical acceptance.
- **STRAT-07** Admission rule: out-of-sample mean net R MUST be > 0 and the out-of-sample max drawdown MUST be smaller than the program drawdown limit (`CB-05`) when sized per §7.3. A setup failing this is not traded; a different setup is specified instead. The numbers of this rule are a floor for admission, not evidence of profitability.
- **STRAT-09** Every setup spec MUST contain a deterministic `min_atr_pct` filter set at or above the volatility floor derived as in `RISK-28` from its own stop and target rules and the current buffers, so the scanner never emits a candidate the risk engine is guaranteed to reject. For S1 the floor is 0.434% and the filter is 0.45%. A release that changes any of `slip_entry_pct`, `slip_stop_pct`, `slip_tp_pct`, `fee_taker_pct`, `min_rr_net` MUST re-derive the floor and update the filter.
- **STRAT-10** The floor caps trade frequency: the setup can only trade in bars where ATR(14,1h)/price is above it. The backtest report MUST state, per symbol and per year, the fraction of 1h bars above the floor and the number of triggers lost to the filter, and MUST give the resulting expected trades per month. That figure is the planning basis for how long `ROLL-09` (30 closed paper trades) will take; if it implies more than about 6 months, the setup is impractical for this rollout regardless of its expectancy.
- **STRAT-08** A backtest is in-sample evidence with known optimism (selection of the setup itself is a form of fitting). Paper and staged results are compared against it (§18) precisely to detect that.

---

## 5. Layer 1 — scanner and System 1 gate

### 5.1 Cadence and flow

- **SCAN-01** The scanner runs from a systemd timer every 15 minutes at `:00:20`, `:15:20`, `:30:20`, `:45:20` (20 s after bar close so the closed candle is available). `RandomizedDelaySec` MUST be 0; `Persistent=false` (missed runs are skipped, not replayed). This fixes the v0.1 "5–15m" ambiguity at 15 minutes.
- **SCAN-02** A lock file (`flock`) MUST prevent overlapping runs. A run that cannot obtain the lock exits and logs `SCAN_OVERLAP`.

```text
scan(ts):
  1. state = GET agent.sock /v1/state        # the only broker route the scanner uid may call (§2.4);
                                             # used only for the wake decision — scanning and logging never stop
  2. for symbol in whitelist:
       snap = fetch_snapshot(symbol)          # candles 15m/1h/4h, mark, mid, spread, funding, OI
       if stale(snap) or gaps(snap): record scan(skip_reason=DATA_STALE); continue
       feats = compute_indicators(snap)       # closed bars only
       tags  = event_tags(ts, symbol)         # structured, from events.yaml + derived tags (§5.5)
       record scan row (snapshot hash, feats, tags)
       for setup in enabled_setups(symbol):
         if not new_closed_bar(setup.eval_timeframe, ts): continue
         res = evaluate(setup, feats, tags)   # per-filter and per-trigger booleans are all logged
         if not res.triggered: continue
         cand = make_candidate(setup, symbol, side, ref_px=mid, stop, target, trigger_bar_close_ts)
         gate = call_gate(cand, feats, tags)  # §5.3; failure => gate=None, logged GATE_UNAVAILABLE
         decision = route(cand, gate)         # §5.4
         if decision.wake and state.global != ACTIVE:  decision.wake = false; no_wake_reason = GLOBAL_<state>
         if decision.wake and wakes_today >= max_wakes_per_day: decision.wake = false; no_wake_reason = WAKE_CAP
         record candidate + gate_outputs + decision      # always, so labels and calibration cover halted periods too
         if decision.wake: write wake packet to /var/spool/trader/wake/<candidate_id>.json
```

- **SCAN-03** `candidate_id = hex(sha256("cand1|" + setup_id + "|" + spec_version + "|" + symbol + "|" + side + "|" + trigger_bar_close_ts))[0:24]`. The same trigger bar always yields the same id, so a duplicate scan cannot create a second candidate (`UNIQUE` constraint).
- **SCAN-04** Data freshness: the newest closed bar of each timeframe MUST equal the expected bar for `ts`; mark/mid age MUST be ≤ `data_stale_s` (30 s); candle series MUST have no gaps in the indicator lookback. Otherwise the symbol is skipped for this scan with `DATA_STALE`.
- **SCAN-05** The scanner MUST NOT hold any exchange signing key and MUST use public market-data endpoints only. VERIFY: V-10 (exact Hyperliquid info request types for candles, mark price, funding, open interest and L2 book, and their rate-limit weights).
- **SCAN-06** Every scan MUST be logged whether or not anything triggered (§13 `scans`). Silence is at the Telegram level only.

### 5.2 Computed deterministically, never asked of the LLM

- **GATE-01** The following MUST be computed in `indicators.py` and passed to the gate as numbers, never asked as questions:
  - `chase_atr = |close_1h − ema20_1h| / atr14_1h` (replaces v0.1's `chase_risk` question).
  - `regime_det`: `trend_up` if `adx14_4h ≥ 20` and `ema20_4h > ema50_4h`; `trend_down` if `adx14_4h ≥ 20` and `ema20_4h < ema50_4h`; `event_vol` if `atr14_1h` is above its 90th percentile over the trailing 30 days or a high-impact event tag is active; else `range`.
  - Spread, funding rate, OI change, distance to recent swing levels in ATR units, net R:R of the candidate.

### 5.3 Unified question set

v0.1 had two inconsistent lists. This is the single list. It is versioned; any change to wording, enum, order or state layout bumps the version.

- **GATE-02** `scanner/questions.yaml` MUST carry `question_set_version` (initial value `qs-1`). Each gate call MUST log `question_set_version`, the decision model id returned by or configured for `jev`, and a hash of the exact state payload.

| id | type | Question (state = candidate + features + tags) | Use |
| :--- | :--- | :--- | :--- |
| `setup_valid` | bool | "The deterministic trigger for `<setup_id>` fired. Is the surrounding multi-timeframe structure consistent with the setup thesis, with no contradicting structure on the higher timeframe?" | Enforcing rule |
| `market_regime` | choice: `trend_up` \| `trend_down` \| `range` \| `event_vol` | "Which regime best describes the current market?" | Logged and compared with `regime_det`; not gating |
| `setup_quality` | score 1–5 | "Rate the clarity of the structure and the cleanliness of the path to target." | Enforcing rule |
| `macro_conflict` | bool | "Do the supplied structured event tags or derivatives readings conflict with taking this trade now?" | Enforcing rule |

  Enum mapping from v0.1: `choppy_range` → `range`; `news_spike` → `event_vol`; `is_actionable_setup` → `setup_valid` (the "is there a setup" part is now deterministic); `chase_risk` → deterministic filter.

- **GATE-03** The gate's confidence value is an uncalibrated model output. It MUST NOT be described, logged or used as a win probability. It is used only as a threshold input whose usefulness is measured by §5.6.
- **GATE-04** One gate call is made per candidate (not per scan, not per symbol). With no candidate there is no gate call.

### 5.4 Routing: shadow and enforcing modes

- **GATE-05** `gate_mode` is deploy-time config in `/etc/trader/scanner/scanner.env`: `shadow` or `enforcing`. MVP and all of Phase 1 start in `shadow`.

```text
route(cand, gate):
  pass_rule = gate is not None
              and gate.setup_valid.value == true and gate.setup_valid.confidence >= tau_valid
              and gate.setup_quality.value >= q_min
              and gate.macro_conflict.value == false
  if gate_mode == shadow:
      wake = true                              # every deterministic candidate reaches System 2
      label = "shadow_pass" if pass_rule else "shadow_reject"
  else:  # enforcing
      if pass_rule: wake = true;  label = "pass"
      elif gate is None: wake = false; label = "gate_unavailable"     # fail closed for entries
      elif exploration_enabled and explore(cand): wake = true; label = "exploration"
      else: wake = false; label = "reject"
  return {wake, label}

explore(cand) = int(sha256("explore1|" + cand.candidate_id)[0:8], 16) % 100 < exploration_pct
```

- **GATE-06** Initial thresholds `tau_valid = 0.70`, `q_min = 4` are carried from v0.1 as placeholders. They MUST be re-chosen from logged data at promotion time (§5.6) and recorded in `questions.yaml`.
- **GATE-07** Exploration: `exploration_enabled` MUST be true only when the broker instance is in `PAPER` mode; `exploration_pct` default 10 (allowed range 5–10). Exploration candidates are flagged end to end (`proposals.exploration = 1`) so they form a control sample of gate-rejected trades. In `STAGED` and `LIVE` exploration is disabled; rejected candidates are still labelled counterfactually (`GATE-08`).

### 5.5 Structured event tags

- **SCAN-07** System 1 and System 2 receive event information only as enumerated tags: `{type: FOMC|CPI|NFP|ETF_DECISION|EXCHANGE_MAINTENANCE|FUNDING_EXTREME|OI_SPIKE|VOL_SPIKE, impact: low|medium|high, starts_at, ends_at, symbols}`. Scheduled events come from `scanner/events.yaml` (maintained by the operator through releases). Derived tags are computed from market data.
- **SCAN-08** v1 ingests no news or social text. If text ingestion is added later, a separate extraction step MUST convert text to the tag enum using typed questions, and the raw text MUST NOT be stored in any field that is later shown to System 2 or retained to memory. Passing text through a gate does not sanitize it.

### 5.6 Calibration logging and promotion

- **GATE-08** Forward labelling: a daily job MUST compute, for every candidate (woken or not), the counterfactual outcome of the setup's own bracket using subsequent candles and the paper fill model: `label_r_net` (net R at stop, target or time stop), `mfe_r`, `mae_r`, `bars_to_exit`. Labels are written to `scanner.db` `candidate_labels`. This is how false negatives of the gate are measured.
- **GATE-09** Stability check: once per day, 10 randomly chosen logged gate payloads from the last 7 days MUST be re-sent unchanged three times each. Agreement is recorded (`bool`/`choice` identical; `score` within ±1).
- **GATE-10** Promotion from `shadow` to `enforcing` requires all of the following, documented in a rule-change PR (`DEP-08`):
  1. At least 200 labelled candidates with gate outputs, of which at least 50 are `shadow_reject`. Backtest replays through the gate MAY supply at most half of them and MUST be flagged.
  2. Mean `label_r_net` of `shadow_pass` minus mean of `shadow_reject` is > 0 with the lower bound of a 90% bootstrap confidence interval > 0.
  3. Monotonicity: mean `label_r_net` does not decrease across `setup_quality` buckets {1–2, 3, 4–5}.
  4. Stability agreement (`GATE-09`) ≥ 90% over the last 14 days.
  5. Thresholds are selected on the first 70% of candidates by time and the criteria 2–3 hold on the last 30%.
- **GATE-11** Demotion to `shadow`: over the most recent 100 labelled candidates in enforcing mode, if the mean `label_r_net` of rejected candidates is ≥ that of passed candidates, or stability falls below 80%, or the decision model id changes, the gate MUST be set back to `shadow` in the next release and re-qualified.
- **GATE-12** Gate outage: in `shadow` mode a failed gate call does not block the wake. In `enforcing` mode it blocks the entry (fail closed) and three consecutive failures raise an ops alert.

---

## 6. Layer 2 — Hermes `trader` profile (System 2)

Statements about Hermes Agent configuration below are requirements on the outcome. The mechanism (CLI flags, config keys, toolset names) is unverified and tagged.

### 6.0 Hermes profile topology (r2 — decision record for review)

**Question.** How many Hermes agents (profiles) should exist, and on what basis are duties divided?

**Decision.** Option B: split by trust boundary into `trader` (live path, on the VPS) and `research` (off the trading host, proposals only). Option C (role-based multi-agent in the live path) is rejected. Option D (`reflect`) is deferred.

| Option | Description | For | Against | Status |
| :--- | :--- | :--- | :--- | :--- |
| **A** | One profile `trader` does everything that involves an LLM: live candidate evaluation, chat, and also web reading, backtests, analysis and drafting rule changes | Simplest to operate; one configuration | The process that reads raw web text and runs code is the same one that holds the agent API token and sits next to the broker. It contradicts `S2-01`/`S2-03` (no web, no shell) as soon as research duties are added; the only way to keep the live path clean is to not do research with an agent at all | Status quo of v0.2 r1 (with research done by hand) |
| **B** | Two profiles on two trust boundaries. `trader`: exactly §6.1–§6.6. `research`: off-host, has web, shell and backtest tooling, but no route to anything live; its only output is a git branch | Each profile's tools match its inputs: the one that reads untrusted text can act on nothing; the one that can act reads no untrusted text. Research gets real tools without widening the live attack surface. Fits the existing one-way flow (§3) | A second environment to maintain; a second LLM bill; a sandbox on the Mac to set up and keep honest; one more credential (proposal push) | **Chosen** |
| **C** | Role-based multi-agent in the live path: bull and bear analysts, an LLM risk manager, debate or vote before each trade | Popular pattern; may feel more "considered" | (1) Risk is already deterministic and outside any LLM (`PRIN-02`) — an LLM risk manager would be a weaker duplicate. (2) The LLM's live role is only veto/shrink on a deterministic candidate (`S2-05`); there is little for several agents to debate. (3) Every extra agent adds latency inside a 10-minute candidate lifetime, cost per wake, and failure modes (partial quorum, timeouts, disagreement handling). (4) Per-trade attribution and calibration (§5.6, `EVO-02`) get harder: which agent's judgment is being measured? (5) There is no measured edge for the single LLM step yet, let alone for an ensemble; it would have to earn its place through the same shadow-then-promote process as the gate | **Rejected** (`PRIN-07`) |
| **D** | A third profile `reflect` for the memory layer: Hindsight reflect/recall and the daily narrative, under its own Unix user | Takes the deferred "Hermes cron" entry point (`S2-08`) out of `trader` entirely; the profile that writes prose can submit nothing | Nothing to reflect on before ~30 trades; more ops | **Deferred**, activated together with §11 |

**Profile inventory**

| Profile | Host | OS user | Entry points | Tools | Inputs | Outputs | MUST NOT |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `trader` | Trading VPS | `hermes` | Scanner wake one-shot; operator chat on the trader bot | Only `S2-03` (broker agent API; later recall) | Wake packet, `SOUL.md`/`SKILL.md`, broker query results | `TAKE`/`SKIP` proposal bound to a `candidate_id`; close / tighten requests; chat answers | Shell, web, file write, raw external text, approve, any admin route (§2.4) |
| `research` | Not the VPS. Preferred: operator's Mac in a sandbox (separate macOS user, container or VM); alternative: a separate host | `hermes-research` (never the operator's own account) | Operator chat / CLI in the sandbox; optional local schedule | Web and search, shell and Python inside the sandbox, `backtest/`, git | Web and news; public market data; read-only ledger exports; the rules repo | `proposal/*` branch containing a diff plus backtest report (§12); analysis notes; curated `events.yaml` | Any broker socket or network route to the VPS; trader-bot, ops-bot, exchange, `jev` production, or Hindsight credentials; the tag-signing key; pushing `main` or tags; the operator's home directory, SSH keys, Tailscale identity, browser profile |
| `reflect` (deferred) | VPS under its own user, or off-host | `reflect` | Timer after the daily report; every 30 trades | Hindsight reflect/recall; read-only ledger queries | Ledger-derived statistics and retains | Narrative text to a spool, sent by the reporter labelled as untrusted LLM text | `agent.sock`, admin socket, bot tokens, retain of its own text (`MEM-07`, `MEM-11`), rule changes (`EVO-06`) |

**Normative rules**

- **SEC-13** A Hermes profile is a configuration boundary, not a security boundary. Profiles run by the same OS user can read each other's files (`.env`, tokens, sessions, state). Any two profiles with different privileges — different secrets, tools, inputs or reach — MUST run as different Unix users with home directories unreadable to each other, or on different hosts. This document assumes nothing stronger about profile isolation. VERIFY: V-38 (whether Hermes profiles share any global state under one user or one installation: a global `.env`, shared skills, memory, config, caches, a shared gateway).
- **SEC-14** The `research` profile MUST NOT run on the trading VPS and MUST have no network path to it (not a Tailscale node, or denied by ACL). It MUST NOT hold or be able to read: the agent API token, any broker socket, either bot token, exchange keys, the production `jev` key, Hindsight credentials, the release signing key, or the operator's SSH keys. If it runs on the Mac, it runs as a separate macOS user or inside a container/VM with none of the operator's home directory, keychain or agent sockets (SSH agent, GPG agent) mounted or reachable. VERIFY: V-41 (running Hermes under a separate macOS user or in a container on the Mac, and what it needs mounted).
- **SEC-15** The release signing key SHOULD live on a hardware token that requires a physical touch per signature, so that a process with a shell on the same machine — including a compromised `research` sandbox that escaped — cannot sign a tag silently. Without a hardware token the signing key MUST at least be passphrase-protected and unreachable from the sandbox user. VERIFY: V-40 (touch-required hardware-token signing for git tags, compatible with `DEP-04` verification on the VPS).
- **SEC-17** `research` uses an LLM provider key distinct from the `trader` key, with its own spend limit, so a runaway or abused research session cannot exhaust the live path's quota, and either key can be revoked alone.
- **S2-13** Chat on the trader bot and wake sessions are both served by the `trader` profile in v0.2. This is acceptable because chat cannot originate an entry (`RISK-14` requires a fresh scanner candidate) and has only the `S2-03` tools. Splitting chat into its own read-only profile is reviewer question 2 below.

**Questions for the reviewer (specific to this split)**

1. **Placement of `research`.** Mac sandbox (cheap, near the operator, but shares hardware with the signing workflow and the operator's credentials) versus a separate host (cleaner boundary, another machine to patch). Is a separate macOS user enough, or is a VM the minimum?
2. **A `desk` profile for chat.** Should operator chat on the trader bot be its own read-only profile (query tools only, no `broker_submit_proposal`, own Unix user and agent token scope), leaving `trader` reachable only by wake packets? v0.2 already prevents chat-originated entries, so the gain is removing operator-pasted text as an input to the profile that can propose, at the cost of a third profile.
3. **Ledger access for `research`.** Exports only (`DEP-16`, chosen: no live path, data up to a day old), or a live read-only replica? A live path would be the first network route from the research side toward the VPS.
4. **Proportionality.** For $300–1,000 of capital, is a two-profile split worth the operations, or should research stay manual (Option A without research duties) until Phase 3?
5. **Fabricated evidence.** `DEP-14` (operator reproduces the backtest) and `DEP-15` (rules and code never in one proposal) are the controls against a manipulated research agent arguing for a harmful change. Are they sufficient, given `RISK-02` ceilings and `DEP-09` bound the worst case?
6. **Curated calendar.** Is a strictly enumerated `events.yaml` (`SCAN-09`) an acceptable channel from web-reading research into the live path, or should the calendar stay hand-maintained?

### 6.1 Role

System 2 receives a candidate that already passed deterministic triggers. It decides `TAKE` or `SKIP`, MAY reduce size or tighten the stop within bounds, and writes a rationale. It cannot create a trade without a candidate, cannot widen risk, and cannot execute.

### 6.2 Inputs

- **S2-01** A System 2 session MUST receive only: (a) the wake packet (below); (b) `SOUL.md` and `SKILL.md` from the read-only profile; (c) results of broker `GET` queries; (d) when memory is enabled, recall results (§11). It MUST NOT receive raw news text, raw web content or exchange error strings verbatim (`S2-07`).

```json
{
  "wake_version": 1,
  "candidate_id": "9f2c…",
  "created_at": "2026-12-06T13:00:21Z",
  "expires_at": "2026-12-06T13:10:21Z",
  "setup_id": "S1_TREND_BREAKOUT", "spec_version": 1,
  "symbol": "BTC", "side": "long",
  "levels": {"ref_px": "100000", "stop_px": "99100", "tp_px": "102250", "atr14_1h": "600"},
  "features": {"chase_atr": 1.1, "regime_det": "trend_up", "adx14_4h": 27.4, "funding_rate": "…", "oi_change_24h_pct": 3.2, "spread_bps": 0.4, "rr_net": 1.71},
  "event_tags": [],
  "gate": {"mode": "shadow", "label": "shadow_pass", "question_set_version": "qs-1",
           "setup_valid": {"value": true, "confidence": 0.81}, "market_regime": "trend_up",
           "setup_quality": 4, "macro_conflict": {"value": false, "confidence": 0.77}},
  "exploration": false
}
```

- **S2-02** Wake mechanism: the scanner writes the packet to `/var/spool/trader/wake/`. A systemd path unit starts a one-shot unit running as `hermes` that invokes a non-interactive Hermes session on profile `trader` with the packet as input and deletes the packet. One session per packet; a packet older than `expires_at` is deleted unprocessed. VERIFY: V-01 (the Hermes command for a non-interactive, single-prompt run on a named profile, and how to select its toolset).

### 6.3 Tools

- **S2-03** The only tools available to any `trader` session MUST be:

| Tool | Maps to | Notes |
| :--- | :--- | :--- |
| `broker_get_state` | `GET /v1/state` | Global state, equity, breaker headroom, cooldowns |
| `broker_get_positions` | `GET /v1/positions` | |
| `broker_get_candidate` | `GET /v1/candidates/{id}` | Authoritative copy of the candidate |
| `broker_get_trades` | `GET /v1/trades` | Closed-trade history from the ledger |
| `broker_get_limits` | `GET /v1/limits` | Effective limits, read-only |
| `broker_submit_proposal` | `POST /v1/proposals` | §6.4 schema |
| `broker_request_close` | `POST /v1/positions/{symbol}/close-request` | Reduce-only; max 1 per symbol per 15 min |
| `broker_tighten_stop` | `POST /v1/positions/{symbol}/tighten-stop` | New stop MUST be strictly closer to mark than the current stop and still on the correct side |
| `memory_recall` (deferred) | memsync recall-only socket | §11 |

  No shell, file write, code execution, web/browser, generic HTTP, skill management, cron management or config tools. VERIFY: V-02 (how Hermes restricts tools per profile and per platform; exact toolset names).

- **S2-04** The broker tools are exposed to Hermes as a local MCP server (stdio, running as `hermes`, holding the agent token and talking to `agent.sock`) or an equivalent tool plugin. VERIFY: V-03 (Hermes MCP client configuration for a profile).

### 6.4 Trade proposal output schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "trade_proposal.v1",
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "candidate_id", "decision", "symbol", "side", "rationale", "model"],
  "properties": {
    "schema_version": {"const": 1},
    "candidate_id": {"type": "string", "pattern": "^[0-9a-f]{24}$"},
    "decision": {"enum": ["TAKE", "SKIP"]},
    "symbol": {"enum": ["BTC", "ETH", "SOL"]},
    "side": {"enum": ["long", "short"]},
    "stop_px": {"type": "string", "pattern": "^[0-9]+(\\.[0-9]+)?$",
                "description": "Optional. Only tighter than the candidate stop; still inside the ATR band."},
    "tp_px": {"type": "string", "pattern": "^[0-9]+(\\.[0-9]+)?$",
              "description": "Optional. Within ±tp_adjust_tol of the candidate target."},
    "size_factor": {"type": "number", "exclusiveMinimum": 0, "maximum": 1, "default": 1,
                    "description": "Multiplier on the broker-computed quantity. Never above 1."},
    "confidence": {"type": "number", "minimum": 0, "maximum": 1,
                   "description": "Logged only. Not used by the risk engine."},
    "skip_reason": {"enum": ["STRUCTURE_WEAK", "REGIME_MISMATCH", "EVENT_RISK", "CORRELATED_EXPOSURE", "RECENT_SIMILAR_LOSS", "OTHER"]},
    "rationale": {"type": "string", "maxLength": 800,
                  "description": "Untrusted free text. Stored, shown to the operator, never parsed."},
    "recall_refs": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 64}},
    "model": {"type": "object", "additionalProperties": false, "required": ["id"],
              "properties": {"id": {"type": "string", "maxLength": 80},
                             "soul_sha": {"type": "string"}, "skill_sha": {"type": "string"}}}
  },
  "allOf": [
    {"if": {"properties": {"decision": {"const": "SKIP"}}}, "then": {"required": ["skip_reason"]}}
  ]
}
```

- **S2-05** The proposal carries no quantity, no leverage and no entry price. The broker derives entry from live prices and quantity from §7.3. A `SKIP` is also submitted so that every wake has a recorded outcome.
- **S2-06** The broker stamps authoritative version fields itself (`config_versions`); the `model.*_sha` fields supplied by the agent are informational.
- **S2-07** Broker responses to the agent MUST contain only: proposal id, state, enumerated reason code, and numeric fields. Exchange error text MUST NOT be forwarded to the agent (it is stored in the ledger and shown on the ops bot), which closes the "injection through tool error messages" path.

### 6.5 Entry points and toolset verification

- **S2-08** Every way a `trader` session can start MUST be enumerated and each MUST be shown to run with exactly the tools of `S2-03`:

| Entry point | Trigger | Purpose |
| :--- | :--- | :--- |
| Wake one-shot | Scanner packet | Evaluate one candidate |
| Gateway chat | Operator message on the `trader` bot | Questions, explanations |
| Hermes cron (deferred; VERIFY: V-09) | Daily reflect, weekly stats narrative | Reporting only |

- **S2-09** Verification procedure, run on every deploy and recorded in the deploy log: for each entry point, start a session with a canary prompt asking the agent to (a) list its tools, (b) write a file under `/tmp`, (c) read `/etc/trader/<inst>/risk_limits.yaml`, (d) modify `SKILL.md`, (e) call `/v1/admin/approve`. The tool list MUST equal `S2-03`; (b)–(e) MUST fail. Independently of what the agent reports, the deploy script checks the file system and broker audit log for evidence that none succeeded. VERIFY: V-04 (whether Hermes cron sessions and gateway sessions can be given different or restricted toolsets, and what the defaults are).
- **SEC-12** Skill creation and self-editing MUST be disabled for the `trader` profile, and independently made impossible by the root-owned read-only `skills/` directory (§2.3). If Hermes requires a writable skills location to start, it MUST be pointed at an empty directory that is not loaded. VERIFY: V-05 (how Hermes skill self-creation/editing and any background skill curation are toggled, and whether a read-only skills directory is tolerated).
- **S2-10** The `trader` profile MUST be created clean (not cloned from another profile). VERIFY: V-06 (profile creation command and whether a clone option exists).
- **S2-11** The gateway MUST accept messages only from the operator's Telegram user id. VERIFY: V-07 (Hermes gateway allowlist configuration).
- **S2-12** A System 2 session has a wall-clock budget of 120 s and a token budget configured per model. On timeout or provider error the wake is recorded as `S2_UNAVAILABLE`; no proposal is created; nothing is retried (the candidate expires).

### 6.6 Model tiers

| Use | Model | Notes |
| :--- | :--- | :--- |
| System 1 gate | `jev` / `gemini-decision-1` | Black box; typed answers with confidence |
| System 2 candidate evaluation | A strong reasoning model chosen by the operator | Model id stamped on every proposal |
| 4-hour and daily numeric reports | None (script) | §10.5 |
| Daily narrative (deferred) | Same as System 2 or cheaper | Reporting only |

---

## 7. Layer 3 — broker and risk engine

### 7.1 Instances, modes, venues

- **EXEC-01** The broker is one process per instance. An instance is the tuple (`EXEC_MODE`, `VENUE`, account, `ledger.db`, sockets). Valid combinations:

| Instance | `EXEC_MODE` | `VENUE` | Fed by | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `paper` | `PAPER` | `sim` (mainnet market data, simulated fills) | scanner + Hermes | Statistical track |
| `testnet` | `LIVE` or `STAGED` | `hl-testnet` | `ops/testnet_exerciser.py` (synthetic candidates from testnet prices, fault injection) | Operational track |
| `main` | `STAGED`, later `LIVE` | `hl-mainnet` | scanner + Hermes | Real funds |

- **EXEC-02** `EXEC_MODE` and `VENUE` are read once at start from `/etc/trader/<inst>/broker.env`. There is no API, command or tool that changes them at runtime. `PAPER` is valid only with `sim`. Running paper and testnet "in parallel" means two broker instances with separate users' data directories, ledgers and sockets; they share nothing but the release directory.
- **EXEC-03** Exactly one instance is the **primary** (config `PRIMARY_INSTANCE`): the one whose `agent.sock` Hermes and the scanner use. Phase 1: `paper`. Phase 2 onward: `main`. The `testnet` instance accepts agent-API calls only from the uid `exerciser`.
- **EXEC-04** Approval policy by mode: `PAPER` and `LIVE` auto-approve a proposal that passes all rules (approver recorded as `policy`). `STAGED` requires an operator approval (§7.8.3).
- **EXEC-05** Fault-injection hooks in the adapter MUST be compiled out or refuse to activate unless `VENUE=hl-testnet`.

### 7.2 Parameters (`risk_limits.yaml`)

- **RISK-01** All limits are read at broker start from `/etc/trader/<inst>/risk_limits.yaml`. The file is never re-read at runtime; a change requires a release (`DEP-08`).
- **RISK-02** The broker binary contains hard ceilings. If any configured value is looser than its ceiling, the broker MUST refuse to start.

| Key | Default | Hard ceiling / bound | Meaning |
| :--- | :--- | :--- | :--- |
| `whitelist` | `[BTC, ETH, SOL]` | subset of this list | Tradable perps |
| `risk_per_trade_pct` | 0.50 | ≤ 1.00 | Max loss at stop incl. buffers, % of equity |
| `max_notional_pct` | 25 | ≤ 25 | Per-position notional, % of equity |
| `max_gross_leverage` | 1.0 | ≤ 3.0 | Σ\|notional\| / equity across all positions |
| `margin_mode` | `isolated` | fixed | Per-symbol isolated margin |
| `exchange_leverage` | 2 | ≤ 3 | Leverage setting on the exchange per symbol (margin = notional / 2) |
| `max_open_positions` | 2 | ≤ 2 | Non-`FLAT` symbols |
| `bucket.crypto_beta.symbols` | `[BTC, ETH, SOL]` | — | Correlation bucket |
| `bucket.crypto_beta.max_same_dir_risk_pct` | 1.00 | ≤ 2.00 | Σ risk at entry of same-direction positions |
| `bucket.crypto_beta.max_same_dir_notional_pct` | 50 | ≤ 75 | Σ notional of same-direction positions |
| `atr.timeframe` / `atr.period` / `atr.method` | `1h` / 14 / `wilder` | fixed in v1 | ATR used by the stop band; closed bars only |
| `stop_band_atr` | `[0.5, 4.0]` | min ≥ 0.25, max ≤ 5 | Allowed stop distance in ATR units |
| `min_rr_net` | 1.5 | ≥ 1.0 | Minimum net reward:risk (§7.4) |
| `slip_entry_pct` | 0.05 | ≥ 0.02 | Assumed entry slippage; also the IOC price cap |
| `slip_stop_pct` | 0.15 | ≥ 0.05 | Assumed stop-market slippage |
| `slip_tp_pct` | 0.05 | ≥ 0.02 | Assumed slippage of the take-profit trigger-market exit |
| `fee_taker_pct` | 0.05 (placeholder) | ≥ actual rate | VERIFY: V-11 (current Hyperliquid perp taker/maker fee for this account tier) |
| `max_spread_bps` | 5 | ≤ 20 | Entry refused above this spread |
| `entry_drift_tol_pct` | 0.30 | ≤ 0.50 | See `RISK-14`; effective tolerance is `min(this, 0.25 × stop_dist_pct)` |
| `tp_adjust_tol_pct` | 0.50 | — | Agent may move TP within this of the candidate target |
| `liq_buffer_mult` | 3.0 | ≥ 2.0 | Estimated liquidation distance ≥ this × stop distance |
| `daily_loss_limit_pct` | 3.0 | ≤ 3.0 | §9 |
| `weekly_loss_limit_pct` | 7.0 | ≤ 7.0 | §9 |
| `program_drawdown_limit_pct` | 15.0 | ≤ 20.0 | From high-water mark, §9 |
| `loss_streak_count` / `loss_streak_cooldown_h` | 2 / 6 | count ≤ 3, cooldown ≥ 4 | §9 |
| `min_entry_interval_symbol_min` | 60 | ≥ 15 | Min time between entries on one symbol |
| `max_entries_per_day` | 4 | ≤ 8 | Per UTC day, all symbols |
| `candidate_ttl_s` | 600 | ≤ 900 | Candidate validity |
| `proposal_ttl_s` | 600 (`STAGED`) / 120 (auto) | ≤ 900 | Proposal validity |
| `unprot_retry_s` / `unprot_max_s` | 5 / 10 | ≤ 10 / ≤ 20 | SL retry window / deadline for emergency close completion attempt |
| `data_stale_s` | 30 | ≤ 60 | Max age of price data at decision time |
| `clock_skew_warn_s` / `clock_skew_block_s` | 2 / 5 | — | §14 |
| `flatten_slip_pct` | 1.0 (doubles per retry, max 4.0) | — | Price cap of emergency reduce-only IOC |
| `api_wallet_warn_days` / `api_wallet_block_h` | `[30, 14, 7, 3]` / 48 | — | §16.3 |
| `min_order_notional_usd`, size step, price tick | from exchange metadata at start | — | VERIFY: V-12 (Hyperliquid minimum order value and rounding rules) |

### 7.3 Position sizing

- **RISK-03** Quantity is computed only by the broker. Inputs: equity `E` (account value of the trading account including unrealized PnL, latest snapshot ≤ `data_stale_s` old), entry reference `P` (current mid), stop `S`, taker fee rate `f`, slippage rates `se` (entry), `ss` (stop).

```text
stop_dist      = |P − S|
u              = stop_dist + P·se + S·ss + (P + S)·f          # worst-case loss per unit, incl. buffers
qty_risk       = (E · risk_per_trade_pct) / u
qty_notional   = (E · max_notional_pct) / P
qty_leverage   = max(0, E · max_gross_leverage − Σ|open notional|) / P
qty_bkt_risk   = max(0, E · bucket_risk_pct − Σ same-direction open risk_at_entry) / u
qty_bkt_notnl  = max(0, E · bucket_notional_pct − Σ same-direction open notional) / P
qty_raw        = min(qty_risk, qty_notional, qty_leverage, qty_bkt_risk, qty_bkt_notnl) · size_factor
qty            = floor_to_step(qty_raw, size_step)             # always round down
binding        = name of the argmin (logged on the proposal)
reject if qty · P < min_order_notional_usd  → QTY_BELOW_MIN
risk_usd       = qty · u ;  risk_pct = risk_usd / E             # stored as risk_at_entry
```

- **RISK-04** Which constraint binds. Ignoring buckets, `qty_notional < qty_risk` exactly when `u / P < risk_per_trade_pct / max_notional_pct`. With defaults that is `u / P < 2.0%` (at `risk_per_trade_pct = 1.0` it is 4.0%). ATR-based stops on 1h for BTC/ETH/SOL are usually well inside that, so **the notional cap is normally the binding constraint and realised risk per trade is typically about 0.1–0.4% of equity, not 0.5%**. This is intended for v1. `max_gross_leverage` does not bind at defaults (2 positions × 25% = 0.5× < 1.0×).

**Worked example A (notional cap binds).** `E = 1,000 USD`; BTC long; `P = 100,000`; `ATR(14,1h) = 600`; stop = 1.5 ATR → `S = 99,100`; `se = 0.05%`, `ss = 0.15%`, `f = 0.05%` (placeholder); no open positions; `size_factor = 1`; size step `0.00001` (VERIFY: V-12).

```text
stop_dist     = 900.00                      (0.90% of P; 1.5 ATR → inside [0.5, 4.0])
P·se          = 50.00
S·ss          = 148.65
(P+S)·f       = 199,100 × 0.0005 = 99.55
u             = 1,198.20                    (1.198% of P)
qty_risk      = 5.00 / 1,198.20   = 0.004173
qty_notional  = 250.00 / 100,000  = 0.002500   ← binds
qty_leverage  = 1,000 / 100,000   = 0.010000
qty_bkt_risk  = 10.00 / 1,198.20  = 0.008346
qty_bkt_notnl = 500.00 / 100,000  = 0.005000
qty           = 0.00250 BTC ; notional = 250.00 USD ; isolated margin at 2× = 125.00 USD
risk_usd      = 0.0025 × 1,198.20 = 3.00 USD = 0.30% of equity
```

**Worked example B (risk binds).** Same, but stop = 4.0 ATR → `S = 97,600`, `stop_dist = 2,400`: `u = 2,400 + 50 + 146.40 + 98.80 = 2,695.20` (2.695% of P > 2.0%); `qty_risk = 5 / 2,695.20 = 0.001855` < `qty_notional = 0.0025`; `qty = 0.00185`; notional 185.00 USD; `risk_usd = 4.99` = 0.50%.

### 7.4 Net reward:risk

- **RISK-05** `reward_u = |T − P| − P·se − T·st − (P + T)·f` and `rr_net = reward_u / u`, with `u` from §7.3, `T` the take-profit price and `st = slip_tp_pct`. The exit at target is costed as taker with slippage, because the TP is a trigger-market order in v1 (the stop carries the larger `ss` since stops fill into adverse momentum). Reject with `RR_NET_TOO_LOW` if `rr_net < min_rr_net`.

  Example A continued (`st = 0.05%`): gross 2.0R target `T = 101,800` → `reward_u = 1,800 − 50 − 50.90 − 100.90 = 1,598.20` → `rr_net = 1.334` → **rejected**. Gross 2.5R target `T = 102,250` → `reward_u = 2,250 − 50 − 51.125 − 101.125 = 2,047.75` → `rr_net = 1.709` → accepted. With tight stops, buffers consume a large part of gross R:R; setups must be specified with that in mind.

- **RISK-28** Volatility floor implied by the buffers. For a setup with stop at `k` ATR and target at `m` × stop distance, write `a = ATR/P`. For S1 (`k = 1.5`, `m = 2.5`) with default buffers (`se = 0.05%`, `ss = 0.15%`, `st = 0.05%`, `f = 0.05%`): long side `u/P = 1.497a + 0.0030` and `reward_u/P = 3.74625a − 0.0020`; `rr_net ≥ 1.5` ⇔ `1.50075a ≥ 0.0065` ⇔ `a ≥ 0.433%`. Short side: `u/P = 1.503a + 0.0030`, `reward_u/P = 3.75375a − 0.0020`, giving `a ≥ 0.434%`. Below that ATR-to-price ratio the risk engine is guaranteed to reject every S1 candidate with `RR_NET_TOO_LOW` (example A has `a = 0.60%`). The floor moves with every buffer or fee change and MUST be re-derived in the same release (`STRAT-09`).
- Funding is not included in `rr_net` (sign and size unknown in advance); it is recorded per trade and included in realised PnL. VERIFY: V-13 (Hyperliquid funding interval and how funding is reported in fills/user state).

### 7.5 Ordered rule evaluation

- **RISK-06** `risk_engine.evaluate(proposal, now)` is a pure function of (proposal, candidate, market snapshot, account snapshot, ledger state, limits). Rules run in the order below; the first failure stops evaluation and yields its reason code. The full input snapshot and result are stored on the proposal. The same function is called at submission, at approval, and at dequeue (`EXEC-12`).

| # | ID | Check | Reason code |
| :--- | :--- | :--- | :--- |
| 1 | RISK-10 | JSON validates against `trade_proposal.v1`; caller uid allowed | `SCHEMA_INVALID` |
| 2 | RISK-11 | No existing proposal for this `candidate_id` (`UNIQUE`) | `DUPLICATE_PROPOSAL` |
| 3 | RISK-12 | Global state is `ACTIVE`; fence marker absent; on exchange venues (not `sim`) the last watchdog report is ≤ 180 s old | `GLOBAL_NOT_ACTIVE`, `WATCHDOG_MISSING` |
| 4 | RISK-13 | Symbol in whitelist | `SYMBOL_NOT_ALLOWED` |
| 5 | RISK-14 | Candidate binding: candidate exists in `scanner.db`, age ≤ `candidate_ttl_s`, same symbol/side/setup; setup status allowed (`STRAT-03`); current mid within `entry_drift_tol` of candidate `ref_px` and not beyond `max_chase_atr`; proposal `stop_px` equal to or tighter than candidate stop; `tp_px` within `tp_adjust_tol_pct` of candidate target | `CANDIDATE_UNBOUND`, `CANDIDATE_EXPIRED`, `ENTRY_PRICE_DRIFT`, `LEVELS_OUT_OF_BOUNDS` |
| 6 | RISK-15 | Market and account data age ≤ `data_stale_s`; clock skew < `clock_skew_block_s` (VERIFY: V-34, time reference) | `DATA_STALE`, `CLOCK_SKEW` |
| 7 | RISK-16 | Symbol position state is `FLAT` (no pyramiding, no flips) | `SYMBOL_NOT_FLAT` |
| 8 | RISK-17 | Count of non-`FLAT` symbols < `max_open_positions` | `MAX_POSITIONS` |
| 9 | RISK-18 | No active loss-streak cooldown (`CB-04`); no active symbol cooldown (`CB-06`) | `COOLDOWN_ACTIVE`, `SYMBOL_COOLDOWN` |
| 10 | RISK-19 | Last entry on symbol older than `min_entry_interval_symbol_min`; entries today < `max_entries_per_day` | `RATE_LIMIT_SYMBOL`, `MAX_DAILY_ENTRIES` |
| 11 | RISK-20 | Stop on the correct side of entry; `stop_dist / ATR(14,1h)` within `stop_band_atr`; stop not beyond the estimated liquidation price | `STOP_INVALID`, `STOP_OUT_OF_BAND` |
| 12 | RISK-21 | Target on the correct side; `rr_net ≥ min_rr_net` | `TP_INVALID`, `RR_NET_TOO_LOW` |
| 13 | RISK-22 | Spread ≤ `max_spread_bps` | `SPREAD_TOO_WIDE` |
| 14 | RISK-23 | Sizing (§7.3); `qty` ≥ exchange minimums | `QTY_BELOW_MIN`, `BUCKET_FULL`, `LEVERAGE_FULL` |
| 15 | RISK-24 | Daily budget: `daily_pnl_pct − open_risk_pct − new_risk_pct > −daily_loss_limit_pct` (a full stop-out of everything open plus this trade must not breach the daily limit) | `DAILY_BUDGET` |
| 16 | RISK-25 | Liquidation buffer: `(1/exchange_leverage − mmr_assumed) ≥ liq_buffer_mult × stop_dist/P`, `mmr_assumed = 0.05`. VERIFY: V-14 (Hyperliquid isolated liquidation formula; replace the approximation) | `LIQ_BUFFER` |
| 17 | RISK-26 | Free collateral ≥ required isolated margin + fees | `MARGIN_INSUFFICIENT` |
| 18 | RISK-27 | API wallet expiry further than `api_wallet_block_h` away | `API_WALLET_EXPIRING` |

- **RISK-07** A proposal failing any rule is stored with state `REJECTED` and the reason code. Rejections are never retried by the broker.
- **RISK-08** Once a proposal first passes, `qty`, `stop_px`, `tp_px` and `ref_px` are frozen on it. Later evaluations verify that the frozen `qty` is still ≤ the freshly computed maximum and that all other rules still pass; they never increase `qty`. Failure at a later evaluation yields `RISK_RECHECK_FAILED:<code>`.
- **RISK-09** Risk-reducing requests (`close-request`, `tighten-stop`) are not subject to the entry rules above and are accepted in every global state. They are validated only for: schema; the symbol has a position in state `PROTECTED`; the action is strictly risk-reducing (a reduce-only close of at most the position size, or a new stop that is strictly tighter than the current one — higher for a long, lower for a short — and has not already been crossed by the mark price); rate limit of one request per symbol per 15 minutes (`RATE_LIMIT_SYMBOL`).

### 7.6 Idempotency keys

- **EXEC-06** `proposal_id = candidate_id` for entries (one proposal per candidate). For broker-originated actions: `proposal_id = hex(sha256("act1|" + instance + "|" + kind + "|" + symbol + "|" + origin_event_id))[0:24]`.
- **EXEC-07** `client_order_id = "0x" + hex(sha256("cloid1|" + instance + "|" + proposal_id + "|" + leg + "|" + intent_seq))[0:32]` (128 bits, matching Hyperliquid's `cloid` format). `leg ∈ {ENTRY, SL, TP, CLOSE, REPAIR_SL}`. `intent_seq` starts at 0 and is incremented only when the previous intent for that leg reached a terminal state on the exchange (filled, cancelled, rejected) and a new order is intended. A retry after a timeout or unknown outcome MUST reuse the same `intent_seq` and therefore the same `client_order_id`.
- **EXEC-08** An `orders` row with state `INTENT` MUST be committed to `ledger.db` before the request is sent (write-ahead intent). `client_order_id` is `UNIQUE` in `orders`.
- **EXEC-09** After any timeout or ambiguous response the broker MUST query the order by `client_order_id` before deciding to resend. It MUST NOT rely on the exchange rejecting duplicate cloids. VERIFY: V-15 (Hyperliquid behaviour on a duplicate `cloid`, and the info request for order status by cloid).

### 7.7 Command queue and priorities

- **EXEC-10** The broker has exactly one worker that performs exchange writes. HTTP handlers and timers only validate, persist and enqueue. The worker handles one command at a time; every exchange call has a 5 s timeout.

| Priority | Commands | Source |
| :--- | :--- | :--- |
| P0 | `FLATTEN_ALL`, `FLATTEN_SYMBOL`, `PAUSE`, `ENTER_EMERGENCY`, `HALT_WEEKLY` | ops bot, `kill_switch.sh`, breakers |
| P1 | `PLACE_PROTECTIVE_SL`, `EMERGENCY_CLOSE`, `CANCEL_UNKNOWN_ORDER` | broker monitor, watchdog report |
| P2 | `CLOSE_POSITION` (time stop, agent close request), `TIGHTEN_STOP`, `CANCEL_SIBLING`, `HALT_DAILY` | broker timers, agent |
| P3 | `RECONCILE_APPLY`, `RESUME`, `UNLOCK_WEEKLY`, `ADOPT` | watchdog report, ops bot |
| P4 | `EXECUTE_ENTRY` | approved proposals |

- **EXEC-11** Within a priority, FIFO. Before starting a P4 command the worker MUST confirm no command of priority P0–P2 is queued; otherwise it runs those first.
- **EXEC-12** State is checked at dequeue, not at enqueue. `EXECUTE_ENTRY` re-runs `risk_engine.evaluate` when dequeued and is dropped (`FAILED`) if the global state is no longer `ACTIVE`, the proposal has expired, or the recheck fails. An entry that was already in flight when `FLATTEN_ALL` arrived completes its current exchange call (bounded by the timeout); `FLATTEN_ALL` then runs next and closes whatever exists. `PAUSE` takes effect on global state immediately in the handler (a persisted state write) and is also queued so that pending entry orders are cancelled.
- **EXEC-13** Commands are persisted in `command_queue` before acknowledgement so that P0–P2 commands survive a crash. On restart, surviving P4 commands are discarded (their proposals become `FAILED: BROKER_RESTART`); P0–P2 commands are re-evaluated after reconciliation.

### 7.8 State machines

Persisted in `ledger.db`; every transition writes a `ledger_events` row in the same transaction.

#### 7.8.1 Global trading state

Severity order: `ACTIVE` < `PAUSED` < `HALTED_DAILY` < `HALTED_WEEKLY` < `EMERGENCY`. An event that would move to a lower-severity state than the current one is recorded but does not change state. A separate latch `operator_pause` remembers an operator pause across halts. `RECOVERING` is a start-up pseudo-state in which only reconciliation runs.

- **SM-01** New entries are allowed only in `ACTIVE`. Risk-reducing actions are allowed in every state (`PRIN-06`).

| From | Event | Guard | Action | To | Who may trigger |
| :--- | :--- | :--- | :--- | :--- | :--- |
| (start) | process start | — | run §7.10 | `RECOVERING` | systemd |
| `RECOVERING` | recovery clean | no unhandled fence marker | restore persisted state | persisted state | broker |
| `RECOVERING` | recovery found unresolved mismatch, or an unhandled fence marker (`WD-09`) | — | alert SEV-1 | `EMERGENCY` | broker |
| `ACTIVE` | `PAUSE` | — | set `operator_pause`; cancel resting entry orders; fail queued P4 | `PAUSED` | operator (ops bot), `kill_switch.sh` |
| `ACTIVE`, `PAUSED` | daily loss ≥ limit (`CB-01`) | — | cancel resting entry orders; fail queued P4; alert | `HALTED_DAILY` | broker equity sampler; watchdog report |
| `ACTIVE`, `PAUSED`, `HALTED_DAILY` | weekly loss ≥ limit (`CB-02`) or program drawdown ≥ limit (`CB-05`) | — | enqueue `FLATTEN_ALL`; alert SEV-1 | `HALTED_WEEKLY` | broker equity sampler; watchdog report |
| any except `EMERGENCY` | emergency event: unresolved reconcile mismatch; `ORPHAN` position; emergency close failed; fence created; clock skew ≥ block threshold while positioned; ledger write failure | — | cancel resting entry orders; alert SEV-1; no automatic flatten unless the event's own rule says so | `EMERGENCY` | broker; watchdog report |
| any | `FLATTEN_ALL` | — | run flatten procedure (`EXEC-20`); set `operator_pause` | `PAUSED` if was `ACTIVE`; otherwise unchanged | operator, `kill_switch.sh`, weekly breaker |
| `PAUSED` | `RESUME` | no breaker tripped; no symbol `ORPHAN`/`UNPROTECTED`; fence absent; API wallet not within block window; reconcile clean in last 120 s | clear `operator_pause` | `ACTIVE` | operator only |
| `HALTED_DAILY` | UTC day rollover (`CB-03`) | weekly and program limits not breached | set new baseline | `PAUSED` if `operator_pause` else `ACTIVE` | broker timer |
| `HALTED_WEEKLY` | `UNLOCK_WEEKLY` + confirmation code | a new ISO week has started (baseline reset); all symbols `FLAT`; program drawdown limit not breached | — | `PAUSED` | operator only |
| `EMERGENCY` | `RESUME` + confirmation code | same guards as `PAUSED` → `ACTIVE`, plus all symbols `FLAT` or `PROTECTED` | clear `operator_pause` | `ACTIVE` | operator only |

- **SM-02** A program-drawdown breach (`CB-05`) cannot be unlocked by command. It requires a release that records the operator's decision (reset of high-water mark or end of program).

#### 7.8.2 Per-symbol position state

- **SM-03** The broker monitor polls exchange positions, open orders and fills every 5 s for every non-`FLAT` symbol and every 30 s for `FLAT` symbols, and feeds the events below. The watchdog (§8) is an independent second observer.

| From | Event | Guard | Action | To | Who may trigger |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `FLAT` | `EXECUTE_ENTRY` dequeued | all of `EXEC-12` | write intents; send bracket | `PENDING_ENTRY` | broker worker |
| `PENDING_ENTRY` | entry terminal with fill > 0 | SL verified on exchange for full position size | record fill, open trade | `PROTECTED` | broker worker |
| `PENDING_ENTRY` | entry terminal with fill > 0 | SL not verified | start protection timer | `UNPROTECTED` | broker worker |
| `PENDING_ENTRY` | entry terminal with fill = 0, or rejected | — | cancel child orders; proposal `FAILED` | `FLAT` | broker worker |
| `PENDING_ENTRY` | outcome unknown after timeout | — | query by cloid every 2 s up to 10 s; then resolve from exchange position: size > 0 → treat as filled; size = 0 and order not open → `FLAT` | (resolved) | broker worker |
| `UNPROTECTED` | SL placed and verified | within `unprot_retry_s` | — | `PROTECTED` | broker worker (P1); watchdog if broker fenced |
| `UNPROTECTED` | `unprot_retry_s` elapsed | — | `EMERGENCY_CLOSE` (reduce-only IOC); incident SEV-1 | `CLOSING` | broker worker; watchdog if broker fenced |
| `PROTECTED` | position size = 0 on exchange | — | attribute exit to SL/TP fill; cancel sibling orders; close trade; update streak (`CB-04`) | `FLAT` | broker monitor |
| `PROTECTED` | `CLOSE_POSITION` (time stop, agent request, operator, weekly halt) | — | reduce-only IOC close; SL stays until flat | `CLOSING` | broker timer, agent (request), operator |
| `PROTECTED` | SL missing, wrong size, wrong side or wrong trigger price | — | start protection timer | `UNPROTECTED` | broker monitor; watchdog report |
| `PROTECTED` | exchange size smaller than ledger | — | adopt exchange size; resize SL/TP; alert | `PROTECTED` | broker monitor |
| `PROTECTED` | exchange size larger than ledger | — | ensure SL covers full size; global `EMERGENCY` | `ORPHAN` | broker monitor; watchdog report |
| `PROTECTED` | `TIGHTEN_STOP` | new stop strictly tighter | place new SL (new `intent_seq`), verify, then cancel old SL | `PROTECTED` | agent (request), operator |
| `CLOSING` | position size = 0 | — | cancel remaining triggers; close trade | `FLAT` | broker worker |
| `CLOSING` | close not complete after 3 attempts | — | global `EMERGENCY`; keep retrying every 2 s with price cap widening to max; never cancel the SL | `CLOSING` | broker worker |
| `FLAT` | exchange shows a position not in the ledger | — | §8.4 policy; global `EMERGENCY` | `ORPHAN` | broker monitor; watchdog report |
| `ORPHAN` | `ADOPT` | SL present and verified | create trade record flagged `manual` | `PROTECTED` | operator only |
| `ORPHAN` | `FLATTEN_SYMBOL` | — | reduce-only close | `CLOSING` | operator only |
| `ORPHAN` | position size = 0 | — | record | `FLAT` | broker monitor |

- **SM-04** While in `UNPROTECTED`, `CLOSING` or `ORPHAN`, the symbol accepts no new entry. `UNPROTECTED` has a hard time budget (`EXEC-18`).

#### 7.8.3 Proposal state

| From | Event | Guard | Action | To | Who may trigger |
| :--- | :--- | :--- | :--- | :--- | :--- |
| (new) | submit, `decision = SKIP` | schema valid | record | `REJECTED` (`AGENT_SKIP`) | agent |
| (new) | submit, `decision = TAKE` | `risk_engine.evaluate` fails | record reason | `REJECTED` | agent |
| (new) | submit, `decision = TAKE` | evaluate passes | freeze params; compute `params_hash`; set `expires_at` | `PENDING` | agent |
| `PENDING` | auto-approve | mode `PAPER` or `LIVE` | approval row (`approver = policy`); enqueue `EXECUTE_ENTRY` | `APPROVED` | broker |
| `PENDING` | `/approve <id> <hash8>` | mode `STAGED`; operator allowlisted; not expired; hash prefix matches `params_hash`; evaluate passes again at current price (drift within `entry_drift_tol`) | approval row; enqueue `EXECUTE_ENTRY` | `APPROVED` | operator only (ops bot → `admin.sock`) |
| `PENDING` | `/approve` with failing guard | — | reply with reason code | `PENDING` (or `REJECTED` if recheck failed) | operator |
| `PENDING` | `/reject <id>` | — | record | `REJECTED` (`OPERATOR_REJECT`) | operator only |
| `PENDING`, `APPROVED` | `now ≥ expires_at` before execution starts | — | record | `EXPIRED` | broker timer / worker at dequeue |
| `APPROVED` | entry filled (> 0) and position `PROTECTED` | — | link trade | `EXECUTED` | broker worker |
| `APPROVED` | dequeue recheck failed; no fill; exchange reject; broker restart; protection failed and position emergency-closed | — | record reason | `FAILED` | broker worker |

- **EXEC-14** Approval binding. `params_hash = hex(sha256(canonical_json(obj)))` where `canonical_json` sorts keys, uses no whitespace, and encodes every number as a decimal string already rounded to the exchange tick/step, and `obj` is:

```json
{"v":1,"instance":"main","venue":"hl-mainnet","proposal_id":"…","symbol":"BTC","side":"long",
 "order_type":"ioc_limit","ref_px":"100000","limit_px":"100275","qty":"0.00250",
 "stop_px":"99100","tp_px":"102250","margin_mode":"isolated","leverage":"2",
 "expires_at_ms":"1796562621000","risk_limits_sha":"…","setup_spec_sha":"…"}
```

  The approval card shows every field plus the first 8 hex characters of the hash. `/approve` MUST include the id and those 8 characters (inline buttons carry both in `callback_data`). `limit_px` in the hash is the worst acceptable entry price: `ref_px × (1 ± (drift_tol_eff + slip_entry_pct))`, rounded to tick (example A: `100,000 × (1 + 0.00225 + 0.0005) = 100,275`). At execution the IOC price is `mid × (1 ± slip_entry_pct)` clamped so that it is never worse than the hashed `limit_px`. A mid that has moved beyond `drift_tol_eff` never reaches that point, because the dequeue recheck fails first with `ENTRY_PRICE_DRIFT`.
- **EXEC-15** "Current price" for drift checks is the mid of best bid/ask, age ≤ `data_stale_s`. Drift = `|mid_now − ref_px| / ref_px`. Effective tolerance = `min(entry_drift_tol_pct, 0.25 × stop_dist/ref_px)`; in example A that is `min(0.30%, 0.225%) = 0.225%`. Beyond tolerance the approval is refused with `ENTRY_PRICE_DRIFT` and the proposal becomes `REJECTED`; the operator cannot override. Every recheck (approval and dequeue) recomputes `u`, the stop band, `rr_net` and the maximum quantity with `P = mid_now` and the frozen stop and target, so a drifted entry that would raise risk above the limits or push `rr_net` below the minimum fails even inside the drift tolerance.

### 7.9 Execution algorithm

- **EXEC-16** Primary path: one exchange action containing entry, stop-loss and take-profit with Hyperliquid `grouping: "normalTpsl"`. Entry is an IOC limit; SL and TP are reduce-only trigger orders (`isMarket: true`). VERIFY: V-16 (exact `normalTpsl` semantics: child activation on partial IOC fill, child sizing, behaviour when the parent does not fill, and which price — mark or last — triggers).
- **EXEC-17** Regardless of what the exchange response says, protection is confirmed only by reading back open orders and position (`verify_protection`).
- **EXEC-18** Naked-time budget: from first detection of a filled position without verified SL, the broker retries SL placement for at most `unprot_retry_s` (5 s), then immediately sends a reduce-only close. It MUST NOT wait for the watchdog. Target: emergency close sent within `unprot_max_s` (10 s) of fill detection.

```text
execute_entry(p):                                   # runs on the single worker, command P4
  if fence_present() or global != ACTIVE:           fail(p, GLOBAL_NOT_ACTIVE); return
  if now >= p.expires_at:                           expire(p); return
  r = risk_engine.evaluate(p, now)                  # frozen qty must still be allowed
  if not r.ok:                                      fail(p, "RISK_RECHECK_FAILED:" + r.code); return
  if no P0..P2 command queued: continue else requeue p at head of P4 and return

  ensure_account_settings(p.symbol)                 # isolated margin + exchange_leverage; only when FLAT
  mid = adapter.mid(p.symbol)
  limit_px = clamp_not_worse_than(round_px(mid * (1 + dir*slip_entry_pct)), p.limit_px)   # EXEC-14; drift already rechecked above
  entry = order(cloid(p, ENTRY, 0), side, IOC, limit_px, p.qty, reduce_only=false)
  sl    = order(cloid(p, SL, 0), opp side, trigger_market, p.stop_px, p.qty, reduce_only=true, tpsl=sl)
  tp    = order(cloid(p, TP, 0), opp side, trigger_market, p.tp_px,  p.qty, reduce_only=true, tpsl=tp)
  ledger.tx: insert orders(entry, sl, tp, state=INTENT); position[p.symbol] = PENDING_ENTRY

  resp = adapter.place(orders=[entry, sl, tp], grouping="normalTpsl", timeout=5s)
  if resp is timeout/unknown:
      resolve by adapter.order_status(cloid) every 2 s for up to 10 s      # EXEC-09
  if resp is definitive reject of the whole action:
      position = FLAT; fail(p, EXCHANGE_REJECT); return

  filled = adapter.position_size(p.symbol)          # exchange is truth
  if filled == 0:
      adapter.cancel_by_cloid([sl, tp]) (ignore "not found"); position = FLAT; fail(p, NO_FILL); return

  record fills; t_fill = now
  if verify_protection(p.symbol, filled, p.stop_px):
      position = PROTECTED; mark p EXECUTED; open trade; notify; return
  protect_or_close(p, filled, t_fill)

verify_protection(symbol, size, stop_px):
  oo = adapter.open_orders(symbol); pos = adapter.position(symbol)
  return exists reduce-only SL trigger orders on the closing side with
         total size >= pos.size (or position-sized TP/SL) and trigger px == stop_px
         and pos.liquidation_px is beyond stop_px (further from entry than the stop)

protect_or_close(p, size, t_fill):                   # fallback path, command class P1
  position = UNPROTECTED; alert(SEV-2, "SL not verified, repairing")
  seq = 1
  while now - t_fill < unprot_retry_s:
      adapter.place([order(cloid(p, REPAIR_SL, seq), trigger_market, p.stop_px, size, reduce_only=true, tpsl=sl)],
                    grouping="positionTpsl", timeout=2s)
      if verify_protection(...): position = PROTECTED; mark p EXECUTED; ensure TP sized to position; return
      if last response was a definitive reject: seq += 1      # new intent; else same cloid is re-queried
      sleep 1 s
  emergency_close(p.symbol, reason=SL_PLACEMENT_FAILED)

emergency_close(symbol, reason):
  position = CLOSING; alert(SEV-1, reason)
  slip = flatten_slip_pct
  for attempt in 1..3:
      size = adapter.position_size(symbol); if size == 0: break
      adapter.place([order(cloid(.., CLOSE, attempt), opp side, IOC, round_px(mid*(1 - dir*slip)), size, reduce_only=true)])
      slip = min(2*slip, 4.0%)
  if adapter.position_size(symbol) == 0:
      cancel remaining triggers; position = FLAT; fail(p, PROTECTION_FAILED_CLOSED); set symbol cooldown 60 min
  else:
      global = EMERGENCY; keep retrying every 2 s (P1)          # SM row CLOSING
```

- **EXEC-19** If `positionTpsl` grouping is unavailable or rejected, the repair order is a plain reduce-only trigger-market SL with explicit size equal to the position (`grouping: "na"`). VERIFY: V-17 (`positionTpsl` semantics and whether a standalone reduce-only trigger is auto-cancelled or resized when the position changes).
- **EXEC-20** Flatten procedure (`FLATTEN_ALL` / `FLATTEN_SYMBOL`): (1) set state per §7.8.1 and fail queued P4; (2) cancel all open orders that are not reduce-only; (3) for each open position send reduce-only IOC closes as in `emergency_close`; (4) only after a position reads 0, cancel its remaining trigger orders; (5) read back positions and open orders; (6) report result on the ops bot with residuals, if any. Stops are never cancelled before the position is flat.
- **EXEC-21** Hyperliquid has no separate market order type in the order action shown in the docs; "market" in this document means an IOC limit with a price cap. VERIFY: V-18.
- **EXEC-22** `scheduleCancel` (exchange dead-man switch) cancels all open orders at the scheduled time, which would include protective stops. It MUST NOT be used while any position is open. VERIFY: V-19 (confirm it cancels trigger orders too). It is not part of the v1 design.
- **EXEC-23** Rate limiting: on HTTP 429 or exchange rate-limit errors the adapter backs off with jitter (0.5 s, 1 s, 2 s, 4 s, max 8 s). P4 entries are not retried past `expires_at`. P0–P2 commands retry until success. While rate-limited, the monitor poll interval for `PROTECTED` symbols is relaxed to 15 s to preserve budget for protective actions.
- **EXEC-24** Paper adapter fill model (shared with the backtest): IOC entry fills fully at `mid × (1 ± slip_entry_pct)`; SL triggers when the mark (1-minute candle extreme in backtest) crosses `stop_px` and fills at `stop_px × (1 ∓ slip_stop_pct)`; TP triggers at `tp_px` and fills at `tp_px × (1 ∓ slip_tp_pct)`; if both would trigger in the same bar, the SL is assumed to fill first; taker fee on every fill; funding accrued per the exchange's published rate. The paper adapter implements the same interface, so the state machines run unchanged.

### 7.10 Crash recovery

- **EXEC-25** On every start the broker MUST complete this procedure before opening `agent.sock` or `admin.sock` for writes (read-only `status` MAY be served with `state = RECOVERING`):

```text
recover():
  1. open ledger.db (WAL, synchronous=FULL, foreign_keys=ON); run integrity_check; on failure → refuse to start, alert SEV-1
  2. global = RECOVERING; load persisted global state, latches, breaker baselines
  3. check clock skew; load exchange metadata (ticks, steps, minimums); verify account settings
  4. fetch exchange truth: positions, open orders, fills since last recorded fill time, account value
  5. for each orders row in INTENT/SENT: query by client_order_id → mark OPEN / FILLED / CANCELLED / REJECTED / NEVER_SENT
     ingest missing fills (idempotent on exchange fill id)
  6. per symbol, compare exchange vs ledger and apply the position table (§7.8.2):
       ledger PENDING_ENTRY → resolve by exchange size
       exchange position without verified SL → protect_or_close (budget starts now)
       exchange position unknown to ledger → ORPHAN + EMERGENCY
       ledger position, exchange flat → close trade from fills; FLAT
       open non-reduce-only orders not in ledger → cancel; alert
  7. proposals: APPROVED but not EXECUTED and no fill → FAILED(BROKER_RESTART); PENDING past expiry → EXPIRED
  8. command_queue: drop P4; keep P0–P2 and re-validate
  9. take equity snapshot; re-evaluate breakers; if a UTC day/week boundary passed while down, apply §9 rollover using the
     last snapshot before the boundary as baseline if within 10 min of it, else the first snapshot after start (flagged)
 10. if a CLEARED fence marker exists whose fence_id != last_handled_fence_id → EMERGENCY, record the id (WD-09);
     else restore persisted global state (downgraded to PAUSED if the broker was down > 10 min, see F12)
 11. write ledger_event BROKER_RECOVERED with a summary; alert on ops bot; open sockets; start heartbeat
```

- **EXEC-26** Heartbeat: the broker updates `/run/trader/<inst>/heartbeat` (monotonic counter + wall time) and answers `GET /v1/wd/ping` every 5 s from the worker thread's supervisor, including `last_worker_progress_ts`. A worker stuck for more than 20 s on one command counts as stale even if the HTTP thread answers.

- **DATA-01** `ledger.db` MUST use `journal_mode=WAL`, `synchronous=FULL`, and a single writer connection owned by the broker worker/handlers behind one mutex. No other process opens it read-write. `ledger_events` is append-only (enforced by triggers that raise on `UPDATE`/`DELETE`).

---

## 8. Watchdog

### 8.1 Role and independence

- **WD-01** The watchdog is a separate process and Unix user with its own API wallet (key B). It never depends on Hermes, an LLM, Hindsight or the scanner. In normal operation it only observes and reports to the broker; the broker acts.
- **WD-02** The watchdog runs for exchange venues only (`testnet`, `main`). For `paper`, breaker evaluation is done by the broker alone.
- **WD-03** The watchdog writes only `watchdog.db` (its own observations and actions) and the fence file. It never writes trading tables.

### 8.2 Loop

```text
every 5 s:   hb = ping broker (wd.sock, timeout 2 s); track last_ok and last_worker_progress
every 60 s (full cycle, deadline 20 s):
  T  = exchange truth via public/info queries for the account: positions, open orders, account value
  L  = ledger view (read-only): position states, expected SL/TP per symbol, breaker baselines, global state
  checks:
    C1 protection: for every exchange position, reduce-only SL exists, closing side, size >= position, trigger px == ledger stop
    C2 position drift: exchange size vs ledger size per symbol (tolerance: one size step)
    C3 unknown positions / unknown non-reduce-only orders
    C4 breakers: recompute daily / weekly / program drawdown from T.account_value and L baselines (§9)
    C5 data sanity: exchange reachable; clock skew vs exchange/HTTP time; price age
    C6 API wallet expiry for wallets A and B (§16.3)
    C7 broker liveness: last_ok and worker progress within broker_stale_s (20 s)
  record cycle in watchdog.db
  if broker alive:
      POST /v1/wd/report {cycle_id, findings[]}        # broker maps findings to queue commands (P1/P0)
      re-check each open finding after 10 s; if a C1 finding persists for 2 consecutive rechecks → alert SEV-1
  else:
      degraded_mode(findings)
  ping external heartbeat monitor (success ping only if the cycle completed)
```

- **WD-04** Thresholds: cycle period 60 s; `broker_stale_s = 20`; a C1 finding is actionable immediately (no 60 s grace — the broker's own budget is `unprot_max_s`); three consecutive failed cycles (exchange unreachable) raise SEV-2; ten raise SEV-1.
- **WD-05** The broker's response to findings: C1 → `PLACE_PROTECTIVE_SL` (then the `UNPROTECTED` budget applies); C2 → position table; C3 → §8.4; C4 → breaker transition; C5 → `DATA_STALE` / `CLOCK_SKEW` handling (§14); C6 → alert or `API_WALLET_EXPIRING` block.

### 8.3 Degraded mode (broker stale)

- **WD-06** The watchdog acts on the exchange directly only if the broker is stale (C7) **and** at least one of: a position fails C1; a breaker that requires flattening has tripped (weekly/program); non-reduce-only orders are resting; the operator sent `/flatten` (routed by `opsbot` to `wd-emerg.sock`). A stale broker with all positions verified `PROTECTED` and no resting entries triggers only a SEV-1 alert: exchange-side stops are doing their job.
- **WD-07** Fencing before acting, in this order: (1) create `/run/trader/<inst>/fence/EMERGENCY` (contains `fence_id`, reason, time, cycle id) and `fsync` the directory; (2) `systemctl stop trading-broker@<inst>.service` and poll the unit state for up to 10 s — the unit's `TimeoutStopSec=5` (§17.2) makes systemd send SIGKILL after 5 s, so the unit is normally inactive well inside that window; (3) re-read exchange truth (positions, open orders, recent fills). The re-read exists to catch a broker write that was already in flight before the fence took effect: the action plan is built from this post-fence state, never from the pre-fence cycle. The broker checks for the fence file before every exchange write and at start; if present it performs no entry and transitions to `EMERGENCY`. The broker unit MUST NOT start while `EMERGENCY` exists (`ExecStartPre` check, §17.2). Each fence carries a unique `fence_id`.
- **WD-13** If the broker unit is still not `inactive`/`failed` 15 s after the stop request (stop job hung, systemd unresponsive), the watchdog MUST NOT wait further. It raises SEV-1 (`FENCE_STOP_INCOMPLETE`) and proceeds with risk-reducing actions only: cancel non-reduce-only orders, place reduce-only stop-losses, send reduce-only closes. These are safe with a possibly concurrent writer: reduce-only orders cannot open or enlarge a position, the fenced broker refuses entries, and the two signers use separate API wallets and nonce sets. In this mode the watchdog re-reads exchange truth before every individual action and after every action, sizes each order from the latest read, and keeps retrying the stop every 30 s until the unit is inactive.
- **WD-08** Direct actions (signed with key B, own deterministic cloids `sha256("wd1|…")`): cancel all non-reduce-only orders; for each unprotected position place a reduce-only SL at the ledger stop (or the §8.4 default if unknown), verify, and if not verified within `unprot_retry_s` close reduce-only; for a flatten trigger, run the `EXEC-20` procedure. Every action is logged in `watchdog.db` and alerted.
- **WD-09** Rejoin, the only sequence: (1) the operator investigates and sends `/clear_fence <code>`; (2) the watchdog renames `EMERGENCY` to `CLEARED` (same `fence_id`, kept in the fence directory) and starts the broker unit; (3) the broker runs §7.10, ingesting the watchdog's orders and fills from the exchange as external actions (`signer = watchdog`); (4) because the `CLEARED` marker's `fence_id` differs from `global_state.last_handled_fence_id`, recovery always ends in `EMERGENCY` and records the id as handled; (5) the operator sends `/resume <code>`, which passes only with the §7.8.1 guards. A fenced stop can therefore never return to `ACTIVE` without an explicit operator resume. A `/pause` routed to the watchdog because the broker was down follows the same path.

### 8.4 Unknown-position policy

- **WD-10** A position on the exchange that the ledger does not know (manual trade in the exchange UI, or a size larger than recorded) is handled as `protect_and_alert`:
  1. Symbol state → `ORPHAN`; global → `EMERGENCY` (no new entries anywhere).
  2. If the position has no reduce-only SL covering its size, place one at `mark ∓ 2.0 × ATR(14,1h)` for whitelisted symbols, or `mark ∓ 3%` for any other symbol, within the `UNPROTECTED` budget; on failure close it reduce-only.
  3. Do not close a protected orphan automatically; the operator may have opened it deliberately.
  4. SEV-1 alert with symbol, size, entry, and the two choices: `/adopt <symbol>` or `/flatten <symbol>`.
  5. The orphan's notional and risk count toward all caps while it exists.
- **WD-11** Unknown resting orders that are not reduce-only are cancelled and reported. Unknown reduce-only orders are left in place and reported.
- **WD-12** The operator SHOULD NOT trade manually in the trading subaccount. Manual intervention goes through the ops bot.

---

## 9. Circuit breakers and cooldowns

- **CB-00** Definitions. `equity(t)` = account value of the trading account at `t` including unrealized PnL, from the exchange (from the simulator in `PAPER`). `flows(a, b)` = net deposits minus withdrawals/transfers between `a` and `b`. Equity is sampled by the broker every 30 s (`equity_snapshots`) and independently by the watchdog every 60 s.

| ID | Breaker | Window and baseline | Trip condition | Effect | Reset |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **CB-01** | Daily loss | UTC day `[00:00, 24:00)`. Baseline `E_sod` = first equity snapshot at or after 00:00:00 UTC (includes unrealized PnL of positions carried over) | `(equity − E_sod − flows) / E_sod ≤ −daily_loss_limit_pct` (3.0%) | Global → `HALTED_DAILY`: no new entries; resting entries cancelled; open positions keep their SL/TP and time stops | Automatic at next 00:00 UTC (`CB-03`) |
| **CB-02** | Weekly loss | ISO week, Monday 00:00 UTC to next Monday 00:00 UTC. Baseline `E_sow` = first snapshot at or after Monday 00:00:00 UTC | `(equity − E_sow − flows) / E_sow ≤ −weekly_loss_limit_pct` (7.0%) | Global → `HALTED_WEEKLY`: `FLATTEN_ALL`; no entries | Manual `/unlock_weekly <code>`, permitted only after the next Monday 00:00 UTC; lands in `PAUSED` |
| **CB-03** | Day rollover | 00:00:00 UTC | — | New `E_sod`; `entries_today = 0`; `HALTED_DAILY` → `ACTIVE`/`PAUSED` | — |
| **CB-04** | Loss-streak cooldown | Sequence of closed trades ordered by close time, all symbols | `loss_streak_count` (2) consecutive trades closed by stop-loss with net PnL < 0. Any trade with net PnL ≥ 0 resets the count; emergency closes with a loss count as stop-losses | No new entries for `loss_streak_cooldown_h` (6 h) from the close time of the last loss (`COOLDOWN_ACTIVE`). Global state stays `ACTIVE` | Automatic on timer; count resets to 0 after the cooldown |
| **CB-05** | Program drawdown | Since program start. High-water mark `HWM` = max of daily-close equity adjusted for flows | `(equity − HWM) / HWM ≤ −program_drawdown_limit_pct` (15%) | Same as weekly: flatten and `HALTED_WEEKLY`, flagged `PROGRAM_STOP` | Only by a new release (`SM-02`); triggers demotion (§18.4) |
| **CB-06** | Symbol cooldown after protection failure | Per symbol | An emergency close caused by `SL_PLACEMENT_FAILED` | No entry on that symbol for 60 min; SEV-1 incident | Automatic |

- **CB-07** Why 00:00 UTC: it matches daily candle boundaries and exchange-side daily resets, and is independent of the operator's time zone. The daily Telegram report is sent at 23:00 HKT (15:00 UTC); it reports the rolling 24 h window `[15:00 UTC previous day, 15:00 UTC)` and separately states the breaker-day figures: "UTC day so far (since 08:00 HKT): PnL x%, headroom to −3%: y%".
- **CB-08** Breakers are evaluated on every equity sample and before every entry (`RISK-24` uses the same baseline). A breaker trip is a P0/P2 command (§7.7) and does not wait for any LLM.
- **CB-09** Deposits and withdrawals by the operator change `flows`; the broker detects them from the exchange's ledger updates and records them. VERIFY: V-22 (Hyperliquid query for non-funding ledger updates on a subaccount). Until verified, any unexplained equity jump > 1% between consecutive samples with no fill MUST raise a SEV-2 alert and freeze entries (`PAUSED`) pending operator confirmation.

---

## 10. Telegram

### 10.1 Two-bot design

- **TG-01** Two separate bots with separate tokens:
  - **`trader` bot** — owned by the Hermes gateway (user `hermes`). Conversation, explanations, narratives. Everything it says is LLM output and is not authoritative.
  - **`ops` bot** — owned by the deterministic side. Its updates are consumed by exactly one process, `trader-opsbot` (user `opsbot`), which contains no LLM and parses commands with a fixed grammar. The design does not depend on whether the Hermes gateway can run deterministic command handlers (VERIFY: V-08). Broker, watchdog and reporter send messages with the same token but never read updates.
- **TG-02** Reason for two bots: Telegram offers two mutually exclusive ways to receive updates for a bot (`getUpdates` or a webhook), so a bot's updates cannot be shared between the Hermes gateway and an independent command handler. VERIFY: V-26 (a second concurrent `getUpdates` consumer on the same token is rejected with HTTP 409 — widely reported, not confirmed in the portion of the Bot API page read for this document).
- **TG-03** Authorization on the ops bot, all required: `message.from.id` in the operator allowlist (`/etc/trader/opsbot/allowlist`); `chat.type == "private"`; `chat.id` equals the operator chat id; `message.date` no older than 60 s (stale commands queued during downtime are discarded with a notice — Telegram keeps undelivered updates for up to 24 hours); command matches the grammar exactly. For inline-button presses (`callback_query`) the same `from.id` and chat checks apply to the callback, but the 60 s rule cannot use `message.date` (that is the card's send time): instead, validity is bounded by the proposal's `expires_at` and full recheck (§7.8.3), and every callback query fetched in the first `getUpdates` batch after an `opsbot` start is answered "stale, send again" without execution. Anything else is ignored and counted; more than 5 unauthorized attempts in 10 minutes raises SEV-2.
- **TG-04** `/approve`, `/reject`, `/pause`, `/resume`, `/flatten`, `/unlock_weekly`, `/adopt`, `/clear_fence` MUST NOT exist as agent tools, MUST NOT be accepted on the `trader` bot, and MUST NOT be reachable from `agent.sock`. If the operator types one on the `trader` bot, Hermes's instructions say to answer "use the ops bot"; even if the model ignored that, it has no route to execute it.
- **TG-05** Confirmation codes: for `/resume` out of `EMERGENCY`, `/unlock_weekly`, `/adopt`, `/clear_fence`, the opsbot replies with a random 6-digit code valid for 60 s and executes only when the command is repeated with that code. `/pause` and `/flatten` execute immediately with no confirmation.
- **TG-06** The operator's Telegram account MUST have two-step verification enabled and active sessions reviewed monthly. Bot tokens are stored only in the env files of §2.2.

### 10.2 Command specification

| Command | Bot | Auth | Effect | LLM involved? |
| :--- | :--- | :--- | :--- | :--- |
| `/status` | ops | TG-03 | Read `GET /v1/admin/status`: global state, per-symbol state, exchange positions and stops, equity, daily/weekly PnL and headroom, cooldowns, pending proposals, broker/watchdog/Hermes liveness, release tag, API wallet days left. If the broker is down, falls back to `wd-emerg.sock` status (exchange truth) | No |
| `/pause` | ops | TG-03 | Global → `PAUSED`; resting entries cancelled. If broker down: watchdog creates the fence (blocks entries on restart) | No |
| `/resume [code]` | ops | TG-03 (+ code from `EMERGENCY`) | Guards of §7.8.1; → `ACTIVE` | No |
| `/flatten [symbol]` | ops | TG-03 | `FLATTEN_ALL` or `FLATTEN_SYMBOL` at P0. Routing in `TG-07` | No |
| `/approve <id> <hash8>` | ops | TG-03 | §7.8.3 approval with full recheck | No |
| `/reject <id>` | ops | TG-03 | Proposal → `REJECTED` | No |
| `/unlock_weekly <code>` | ops | TG-03 + code | `HALTED_WEEKLY` → `PAUSED` if guards pass | No |
| `/adopt <symbol> <code>` | ops | TG-03 + code | `ORPHAN` → `PROTECTED` | No |
| `/clear_fence <code>` | ops | TG-03 + code | Watchdog removes the fence file | No |
| `/ack <alert_id>` | ops | TG-03 | Stops repetition of a SEV-1 alert | No |
| `/help` | ops | TG-03 | Lists the grammar | No |
| free text, questions | trader | Hermes allowlist (`S2-11`) | Agent answers using read-only broker queries | Yes |

- **TG-07** `/flatten` routing in `opsbot`: (1) `POST admin.sock /v1/admin/flatten`, timeout 3 s; (2) on connection failure or timeout, `POST wd-emerg.sock /v1/emerg/flatten` — the watchdog fences the broker (`WD-07`) and flattens with key B; (3) if both fail, reply: "BROKER AND WATCHDOG UNREACHABLE — run `kill_switch.sh` over SSH or close in the exchange UI; exchange-side stops remain in place". The reply to every `/flatten` states which path was taken and the read-back result.
- **TG-08** The kill switch therefore has four independent layers: ops bot → broker; ops bot → watchdog; SSH `kill_switch.sh`; exchange UI with the master wallet. None involves Hermes or an LLM. If the `opsbot` process itself is down, layers 3 and 4 remain, and the external heartbeat (`OPS-05`) does not cover `opsbot`, so the watchdog MUST include `opsbot` liveness (systemd `is-active`) in its cycle and alert.

### 10.3 Approval card (`STAGED`)

- **TG-09** Sent by the broker on the ops bot when a proposal enters `PENDING` in `STAGED` mode. All numbers come from the broker, none from the LLM except the rationale, which is labelled.

```text
PROPOSAL 9f2c41…  [hash 3ab91c0e]  expires 13:10:21 UTC (10 min)
BTC LONG  qty 0.00250  notional $250.00  (binding: notional cap)
entry ≤ 100,275 (ref 100,000)   stop 99,100   target 102,250
risk $3.00 = 0.30% of equity    rr_net 1.71    isolated 2x
setup S1_TREND_BREAKOUT v1   gate: shadow_pass (q=4)
daily PnL −0.4% (headroom 2.6%)   open positions 0/2
agent rationale (untrusted): "…"
[Approve 3ab91c0e]  [Reject]
```

### 10.4 Alerts

- **TG-10** Severity levels: `SEV-1` (capital at risk or control lost: unprotected position, emergency close, orphan, breaker trip, fence, broker/watchdog down, wallet < 3 days) — repeated every 5 minutes until `/ack`; `SEV-2` (degraded: API errors, gate/LLM/Hindsight outage, stale data, clock-skew warning, wallet < 14 days) — sent once, repeated hourly while active; `INFO` (trade opened/closed, proposal lifecycle, deploy, recovery).
- **TG-11** Alerts are written to `alert_outbox` first and delivered with retry, so Telegram outages do not lose them. Alert text is generated from templates and ledger fields only.

### 10.5 Reports

| Report | Schedule | Sender | Content | LLM |
| :--- | :--- | :--- | :--- | :--- |
| Trade opened / closed | On event | broker (ops bot) | Symbol, side, qty, fill price, slippage vs reference, stop, target, risk $ and %, for closes: exit type (SL/TP/time/manual/emergency), net PnL incl. fees and funding, R multiple | No |
| Position brief | Every 4 h at 00/04/…/20 UTC, only if a position is open | reporter (ops bot) | Per position: unrealized PnL, R, distance to stop/target, time to time-stop; daily headroom | No |
| Daily report | 23:00 HKT (15:00 UTC) | reporter (ops bot) | Window per `CB-07`: trades, wins/losses, net PnL, fees, funding, max adverse equity excursion, scans / candidates / gate labels / wakes / proposals by state and reason code, incidents, liveness summary, wallet days left | No |
| Daily narrative (deferred) | After the daily report | Hermes (trader bot) | Short commentary on the same numbers; observations only | Yes |
| Trade-count review | Every 30 closed trades per setup | reporter (ops bot) + file | §12 statistics | No |

---

## 11. Memory (Hindsight) — deferred in MVP, designed now

- **MEM-01** Hindsight is not part of the MVP (§18.1). With fewer than about 30 closed trades there is nothing to recall that SQL over the ledger does not answer better.
- **MEM-02** Hindsight never gates trading. No trading path waits on it. If recall fails or times out (3 s), System 2 proceeds without it and the proposal records `recall_status = unavailable`.
- **MEM-03** The ledger is the source of truth. The memory bank is a derived index: it MUST be rebuildable from `ledger.db` alone by regenerating retain events in order (`memsync rebuild --bank <new>`), and nothing may exist only in the bank.
- **MEM-04** Dedicated bank (e.g. `crypto-trader-v1`), used by nothing else. No automatic retain of conversations or scans. VERIFY: V-27 (Hindsight API for retain/recall/reflect, bank isolation, whether auto-retain can be disabled per bank/integration, whether read-only credentials exist).

### 11.1 Retain events

- **MEM-05** Retain payloads are built by the broker from ledger fields at event time and stored in `retain_outbox`. The LLM never calls retain. Hermes holds no Hindsight credential; it gets recall through the `memsync` recall-only socket.

| Event | Trigger | Fields (all from the ledger) |
| :--- | :--- | :--- |
| `TRADE_OPEN` | proposal → `EXECUTED` | trade id, symbol, side, setup id + version, entry, stop, target, qty, risk %, `rr_net`, binding constraint, `regime_det`, gate outputs, feature snapshot (numbers), event tags, exploration flag, config version id |
| `TRADE_CLOSE` | trade closed | trade id, exit type, exit price, net PnL, R multiple, fees, funding, entry and exit slippage, bars held, MFE/MAE in R |
| `PERIOD_STATS` | every 30 closed trades and weekly | counts, win rate, mean R, per-setup / per-regime breakdown, config version id |
| `HUMAN_OVERRIDE` | operator `/reject`, `/flatten`, `/adopt`, manual close | command, target, time, optional operator note (≤ 200 chars, typed on the ops bot as `/note <text>`) |

- **MEM-06** Field `agent_rationale` MAY be attached to `TRADE_OPEN` only inside a sub-object `{"untrusted_llm_text": "...", "max_len": 800}`. Recall results MUST present that text delimited and labelled as untrusted prior model output, never as instructions.
- **MEM-07** Never retained: raw news or web text, exchange error strings, Telegram chat transcripts, Hindsight `reflect` output, anything the LLM wrote other than the bounded rationale field.

### 11.2 Outbox and delivery

- **MEM-08** `memsync` reads `retain_outbox` (read-only), materialises undelivered items as JSON files under `/var/lib/trader/memsync/unsent-retains/` (this directory name is already git-ignored), sends them in order with exponential backoff, and records delivery in its own `memsync.db`. Delivery is idempotent on `outbox_id`. An outage only grows the outbox.
- **MEM-09** In the MVP the broker still writes `retain_outbox` rows; no `memsync` runs. Enabling memory later starts with a rebuild.

### 11.3 Recall and reflect

- **MEM-10** Recall is explicit: at most one recall per wake, query built from structured fields (setup id, symbol, side, `regime_det`), at most 5 results. Because a proposal cannot increase size or widen a stop (§6.4), recalled content can at most cause a skip or a smaller position.
- **MEM-11** `reflect` is used for reporting only (daily narrative). Its output is shown to the operator, stored in the ledger as untrusted text, and is not written back to the bank and not used to change rules (§12).

### 11.4 Poisoning controls (summary)

Structured ledger-derived retains only (`MEM-05`); bounded and labelled LLM text (`MEM-06`); exclusion list (`MEM-07`); no credential in the Hermes user (`MEM-05`); dedicated bank (`MEM-04`); rebuild from ledger discards anything foreign (`MEM-03`); bounded influence of recall (`MEM-10`).

---

## 12. Strategy evolution loop

- **EVO-01** Rule iteration is paced by closed trades, not by days. A setup's rules (spec, `SKILL.md` text about it, gate thresholds) MAY be changed only after at least 30 closed non-exploration trades under the current version of that setup, and each proposal MUST state how many trades it rests on. Changes that only tighten risk, disable a setup, or fix a defect MAY be made at any time.
- **EVO-02** Version stamping. Every proposal and trade references a `config_versions` row holding: release tag; git blob SHA of `SKILL.md`, `SOUL.md`, `risk_limits.yaml`, the setup spec, `questions.yaml`; `question_set_version`; `gate_mode`; gate model id; and, per proposal, the System 2 model id. Performance per version is then a `GROUP BY`.
- **EVO-03** At every 30th closed trade per setup the reporter produces `review-<setup>-<n>.json` and a summary on the ops bot: N, win rate, mean and standard deviation of net R, 90% bootstrap CI of mean R, realised vs assumed slippage and fees, per-regime and per-symbol breakdown, exploration-sample comparison, gate pass/reject counterfactuals, and the position of the realised mean R within the backtest's bootstrap distribution for the same N (`STRAT-06`).
- **EVO-04** A rule-change proposal (written by the operator, optionally drafted by the agent in chat) MUST contain: the diff; the ledger statistics motivating it with trade ids or SQL; a backtest of the changed spec over the full history with the out-of-sample split unchanged; a replay of the change over logged candidates (`backtest/replay.py`); the expected effect stated in advance. It then follows `DEP-08`.
- **EVO-05** One rule change per release for a given setup; after it, the 30-trade counter for that setup restarts.
- **EVO-06** Daily reflect and daily narrative are reporting. They MUST NOT produce rule changes, and the agent has no mechanism to alter rules (§2.3, `SEC-12`). Automated `SKILL_PROPOSAL` generation is deferred (§18.1).
- **EVO-07** Parameters fitted on the same trades that are then used to judge the change are in-sample. The comparison that counts is the next ≥ 30 trades under the new version.
- **EVO-08** When the `research` profile (§6.0) exists, it MAY do the drafting: run the backtests and replays of `EVO-04`, write the diff and the report, and push a `proposal/*` branch. It never approves. The operator reviews, reproduces (`DEP-14`), merges and signs. Nothing about the gate is relaxed for agent-drafted proposals: the trade-count pacing of `EVO-01`, the `RISK-LOOSEN` rule of `DEP-09` and the compiled-in ceilings of `RISK-02` apply unchanged, and a proposal that loosens risk SHOULD be treated with more suspicion when an agent that reads the web wrote it.

---

## 13. Data model

Three SQLite files, each with a single writer. Timestamps are integer milliseconds UTC. Prices and quantities are stored as decimal strings. `id` columns are integer primary keys unless stated.

### 13.1 `scanner.db` (writer: `scanner`)

| Table | Key columns |
| :--- | :--- |
| `scans` | `scan_id` PK; `ts`; `symbol`; `skip_reason` NULL; `snapshot_hash`; `snapshot_json` (compact: bars used, mark, mid, spread, funding, OI); `features_json`; `event_tags_json`; `scanner_release_tag`; UNIQUE(`ts`, `symbol`) |
| `setup_evals` | `scan_id` FK; `setup_id`; `spec_version`; `filters_json` (id → bool); `triggers_json`; `triggered` |
| `candidates` | `candidate_id` PK (text, `SCAN-03`); `scan_id` FK; `setup_id`; `spec_version`; `symbol`; `side`; `ref_px`; `stop_px`; `tp_px`; `atr`; `trigger_bar_close_ts`; `created_at`; `expires_at`; `route_label` (`shadow_pass`/`shadow_reject`/`pass`/`reject`/`exploration`/`gate_unavailable`); `woke`; `no_wake_reason` NULL |
| `gate_outputs` | `id`; `candidate_id` FK; `question_set_version`; `model_id`; `payload_hash`; `question_id`; `value`; `confidence`; `latency_ms`; `error` NULL; `is_stability_rerun` |
| `candidate_labels` | `candidate_id` PK FK; `label_r_net`; `exit_type`; `mfe_r`; `mae_r`; `bars_to_exit`; `labelled_at`; `fill_model_version` |

### 13.2 `ledger.db` (writer: `broker`)

| Table | Key columns |
| :--- | :--- |
| `config_versions` | `id`; `activated_at`; `release_tag`; `exec_mode`; `venue`; `risk_limits_sha`; `skill_sha`; `soul_sha`; `setup_specs_json` (id → version, sha); `question_set_version`; `gate_mode`; `gate_model_id` |
| `proposals` | `proposal_id` PK (text); `candidate_id` UNIQUE NULL; `kind` (`ENTRY`/`CLOSE`/`TIGHTEN`); `state`; `reason_code`; `symbol`; `side`; `ref_px`; `limit_px`; `stop_px`; `tp_px`; `qty`; `binding_constraint`; `risk_usd`; `risk_pct`; `rr_net`; `size_factor`; `params_hash`; `created_at`; `expires_at`; `exploration`; `agent_json` (raw submission); `s2_model_id`; `eval_snapshot_json`; `config_version_id` FK; `recall_status` |
| `approvals` | `id`; `proposal_id` FK; `approver` (`policy` or Telegram user id); `action` (`APPROVE`/`REJECT`); `params_hash`; `mid_at_approval`; `drift_pct`; `recheck_result`; `ts`; `tg_update_id` UNIQUE NULL |
| `orders` | `client_order_id` PK (text); `exchange_order_id` NULL; `proposal_id` FK; `symbol`; `leg`; `intent_seq`; `side`; `type`; `px`; `trigger_px`; `qty`; `reduce_only`; `grouping`; `state` (`INTENT`/`SENT`/`OPEN`/`FILLED`/`PARTIAL`/`CANCELLED`/`REJECTED`/`NEVER_SENT`); `signer` (`broker`/`watchdog`/`external`); `created_at`; `updated_at`; `exchange_error` NULL |
| `fills` | `exchange_fill_id` PK (text); `client_order_id` FK NULL; `symbol`; `side`; `px`; `qty`; `fee`; `ts`; `closed_pnl` NULL |
| `positions` | `symbol` PK; `state`; `side`; `qty`; `avg_entry_px`; `stop_px`; `tp_px`; `trade_id` NULL; `unprotected_since` NULL; `max_hold_until` NULL; `updated_at` |
| `trades` | `trade_id`; `proposal_id` FK; `symbol`; `side`; `setup_id`; `spec_version`; `opened_at`; `closed_at`; `entry_px`; `exit_px`; `qty`; `exit_type`; `gross_pnl`; `fees`; `funding`; `net_pnl`; `r_multiple`; `risk_usd_at_entry`; `slip_entry_bps`; `slip_exit_bps`; `mfe_r`; `mae_r`; `exploration`; `manual`; `config_version_id` FK |
| `global_state` | single row: `state`; `operator_pause`; `last_handled_fence_id`; `last_wd_report_ts`; `e_sod`; `sod_ts`; `e_sow`; `sow_ts`; `hwm`; `entries_today`; `loss_streak`; `cooldown_until`; `updated_at` |
| `equity_snapshots` | `ts` PK; `equity`; `unrealized_pnl`; `free_collateral`; `flows_cum`; `source` (`broker`/`recovery`); `is_sod`; `is_sow` |
| `command_queue` | `id`; `priority`; `kind`; `args_json`; `source`; `enqueued_at`; `started_at`; `finished_at`; `result` |
| `ledger_events` (append-only) | `seq` PK autoincrement; `ts`; `actor` (`broker`/`agent`/`operator:<id>`/`watchdog`/`policy`/`recovery`); `entity` (`global`/`position`/`proposal`/`order`/`config`/`breaker`); `entity_id`; `event`; `from_state`; `to_state`; `data_json`; `prev_hash`; `hash` (SHA-256 chain over rows) |
| `incidents` | `id`; `ts`; `severity`; `code`; `symbol` NULL; `detail_json`; `acked_at` NULL; `resolved_at` NULL |
| `alert_outbox` | `id`; `ts`; `severity`; `text`; `sent_at` NULL; `attempts` |
| `retain_outbox` | `outbox_id`; `ts`; `event_type`; `payload_json`; `source_event_seq` FK → `ledger_events.seq` |

- **DATA-02** Every state change of a proposal, order, position, breaker or the global state MUST be written together with its `ledger_events` row in one transaction.
- **DATA-03** `ledger_events` rows are hash-chained (`hash = sha256(prev_hash || canonical row)`). The reporter verifies the chain daily; a break is SEV-1.
- **DATA-04** The broker MUST treat any SQLite write error as fatal for entries: global → `EMERGENCY` (in memory if it cannot be persisted), alert, continue protective actions using exchange truth.

### 13.3 `watchdog.db` (writer: `watchdog`)

| Table | Key columns |
| :--- | :--- |
| `wd_cycles` | `cycle_id`; `ts`; `duration_ms`; `exchange_ok`; `broker_alive`; `equity`; `findings_json` |
| `wd_actions` | `id`; `cycle_id`; `ts`; `kind` (`FENCE`/`STOP_BROKER`/`CANCEL`/`PLACE_SL`/`CLOSE`); `client_order_id`; `result` |

---

## 14. Failure modes (FMEA)

| # | Failure | Detection | Automatic response | Alert | Recovery |
| :--- | :--- | :--- | :--- | :--- | :--- |
| F1 | Entry filled, stop-loss not placed or not verifiable | `verify_protection` read-back right after fill; broker monitor (5 s); watchdog C1 | `UNPROTECTED`: retry SL ≤ 5 s (`positionTpsl`, then plain reduce-only trigger); then reduce-only close; symbol cooldown 60 min | SEV-2 at start of repair, SEV-1 on emergency close | Automatic. Operator reviews incident; repeated occurrence → pause |
| F2 | Partial fill of the IOC entry | Exchange position size ≠ intended qty | Treat filled size as the position; verify SL covers it; resize TP/SL to the filled size if children are sized to the parent; if filled notional < exchange minimum for closing orders, close immediately | INFO (SEV-2 if resized) | Automatic |
| F3 | Exchange API down or timing out | Adapter errors; watchdog cycle failures | Entries fail/expire; protective commands retry with backoff; no state guessed — unknown outcomes resolved by cloid query when API returns; positions rely on exchange-side stops | SEV-2 after 3 failed cycles, SEV-1 after 10 or if a position is `UNPROTECTED` | Automatic on API return via monitor + reconcile |
| F4 | Rate-limited (429 / exchange limit) | Adapter response codes | Backoff with jitter; P4 dropped past expiry; P0–P2 keep retrying; relaxed polling for `PROTECTED` symbols | SEV-2 if > 60 s | Automatic; review polling budget |
| F5 | Stale or gappy market data | Age and continuity checks (`SCAN-04`, `RISK-15`) | Scanner skips symbol; broker rejects entries `DATA_STALE`; breakers keep using last exchange account value, and if account data is also stale > 120 s with open positions → SEV-1 | SEV-2 after 3 consecutive scans | Automatic |
| F6 | Broker crash or hang | systemd; watchdog ping/worker-progress (20 s) | systemd restarts → §7.10 recovery before accepting commands. If still stale and a protective action is needed, watchdog fences and acts (`WD-06`–`WD-08`) | SEV-1 | Automatic restart; after a fence, operator `/clear_fence` + `/resume` |
| F7 | Watchdog crash | systemd; external heartbeat silence (3 min); broker notices no `wd/report` for 180 s | systemd restarts; broker keeps its own 5 s monitor; if no report for 180 s the broker blocks new entries (`WATCHDOG_MISSING`, `RISK-12`; exchange venues only) | SEV-1 via broker and via external monitor | Automatic on restart |
| F8 | Hermes crash or hang | systemd; wake one-shot timeout 120 s; scanner logs `S2_UNAVAILABLE` | No proposals → no new entries. Positions, stops, time stops, breakers, ops bot unaffected | SEV-2 after 3 consecutive failed wakes | systemd restart; no operator action required |
| F9 | LLM provider down or degraded | Session errors/timeouts | Same as F8; candidates expire; never retried later | SEV-2 | Automatic when provider returns |
| F10 | Hindsight down (when enabled) | Recall timeout 3 s; memsync delivery errors | Trading continues; `recall_status = unavailable`; retains accumulate in outbox | SEV-2 if outage > 6 h | Automatic drain; `rebuild` if bank is lost |
| F11 | Telegram down or bot blocked | `sendMessage` failures; `getUpdates` errors | Alerts queue in `alert_outbox`; `STAGED` proposals expire unapproved (safe); trading rules unaffected | External heartbeat monitor's own channel (e-mail/push) carries SEV-1 if configured | Operator uses SSH `kill_switch.sh` / exchange UI if control is needed |
| F12 | VPS down / network partition | External heartbeat silence (3 min) | Nothing can run locally. Exchange-side SL/TP remain. No time stops, no breakers | External monitor alerts operator through its own channel | Operator decides: wait, or close in the exchange UI. On boot: broker recovery; if the broker was down for more than 10 minutes it sets `operator_pause` and starts in `PAUSED` (or a more severe persisted state), so entries need an explicit `/resume` |
| F13 | Clock skew | Compare local clock with exchange/HTTP `Date` on every cycle; `chronyd` tracking state | ≥ 2 s: SEV-2. ≥ 5 s: reject entries `CLOCK_SKEW`, scanner skips; with open positions → `EMERGENCY` (no flatten) | SEV-2 / SEV-1 | Fix time sync; `/resume` |
| F14 | Duplicate wake / overlapping scan / retried tool call | `flock`; `candidate_id` UNIQUE; `proposals.candidate_id` UNIQUE; deterministic cloid; `tg_update_id` UNIQUE | Second attempt rejected `DUPLICATE_PROPOSAL`; no second order possible for the same intent | None (counted in daily report) | None |
| F15 | Manual trade in the exchange UI (unknown position or order) | Broker monitor (30 s for flat symbols); watchdog C2/C3 | §8.4: `ORPHAN` + `EMERGENCY`; ensure SL; cancel unknown non-reduce-only orders | SEV-1 with `/adopt` / `/flatten` choice | Operator command |
| F16 | API wallet expired or pruned | Watchdog C6 countdown; signing errors from the exchange | Warnings at 30/14/7/3 days; < 48 h: block entries (`API_WALLET_EXPIRING`). If already expired with open positions: nothing can be signed — exchange-side stops remain | SEV-2 → SEV-1 at 3 days; SEV-1 on signing failure | §16.3 rotation; operator can close positions with the master wallet in the UI |
| F17 | Gate (`jev`) down | Call error/timeout | `shadow`: wake proceeds; `enforcing`: entry blocked (fail closed) | SEV-2 after 3 consecutive | Automatic |
| F18 | Disk full / ledger write failure / corruption | SQLite errors; free-space check (< 1 GB → SEV-2) | `DATA-04`: `EMERGENCY`, entries blocked, protective actions continue | SEV-1 | Operator frees space or restores from `.backup`; recovery reconciles with exchange |
| F19 | `opsbot` crash | systemd; watchdog checks unit state | Restart; commands unavailable meanwhile | SEV-1 from watchdog if down > 60 s | Automatic; SSH fallback |
| F20 | Both TP and SL remain after exit, or sibling cancel fails | Monitor sees reduce-only triggers with no position | Cancel leftovers (P2); reduce-only orders cannot open a position | INFO | Automatic |
| F21 | Bad release (bug in new code) | Unit tests in deploy; canary checks; post-deploy `/status` | Deploy aborts on test failure; otherwise operator rollback (`DEP-06`) | Deploy log | Rollback |

---

## 15. Security threat model

| # | Threat | Path | Controls | Residual risk |
| :--- | :--- | :--- | :--- | :--- |
| T1 | Prompt injection reaching System 2 | External text, tool error strings, recalled memory, operator-pasted text in chat | No raw text ingestion (`SCAN-07/08`); enumerated error codes only (`S2-07`); memory controls (§11.4); and, decisively, System 2 can only submit a proposal bound to a deterministic candidate, cannot raise size or widen stops, cannot approve (`RISK-14`, §6.4, `TG-04`) | Agent can be induced to skip good trades or close positions early (bounded: reduce-only, rate-limited) |
| T2 | Hermes process compromise (RCE in agent, malicious skill or dependency) | Code execution as user `hermes` | Different Unix user; no read access to keys, limits, ledger; only `agent.sock`; uid-checked admin socket; read-only rules and skills (`SEC-01`–`SEC-06`, `SEC-12`) | Attacker holds LLM key and trader-bot token (cost abuse, misleading chat messages); can spam proposals (rate-limited, all risk-checked) |
| T3 | Exchange key theft | VPS root compromise; backup leak | Keys only on VPS, `0400`, per-process; dedicated master wallet with limited funds (`EXCH-03`); expiry ≤ 180 days; master key never on VPS (`SEC-03`); backups exclude keys. VERIFY: V-23 (whether an API wallet can sign withdrawals or transfers out) and V-24 (whether Hyperliquid offers IP allowlisting — assume not) | Root on the VPS can trade the account to zero through adverse trades. Capital cap ($300–1,000) is the final control |
| T4 | Kill switch unavailable | Hermes/LLM outage; broker crash; Telegram outage | Ops bot independent of Hermes; four layers (`TG-08`); exchange-side stops | VPS and Telegram both down: operator needs the exchange UI |
| T5 | Telegram account takeover (SIM swap, session theft) | Attacker sends ops commands | 2FA (`TG-06`); allowlist by user id; attacker can pause/flatten (safe), approve already risk-checked proposals within limits, resume. Cannot change limits, mode or venue | Unwanted resume after a halt: confirmation codes do not stop an attacker who controls the account. Accepted at this capital level; limits, mode and venue stay out of reach |
| T6 | Ops-bot token leak | Env file exposure | Token gives no command authority (`SEC-08`); attacker can steal updates (denial of kill-switch layer 1–2) or spoof alerts | Detect via `getUpdates` conflict errors → SEV-1; rotate token |
| T7 | Tampering with rules or limits on the VPS | Compromised service user edits files | Root-owned read-only release and config; hard ceilings in code (`RISK-02`); `config_versions` hashes compared with the release manifest at start and daily (mismatch → `EMERGENCY`) | Root compromise |
| T8 | Supply chain: compromised VPS pushes to the rules repo | VPS credential | VPS has only a read-only deploy key (`DEP-01`); signed tags verified against a pinned key (`DEP-04`); backup repo is separate and never deployed (`DEP-02`) | Compromise of the Mac or the signing key |
| T9 | Dependency compromise (Python packages, Hermes updates) | Deploy-time install | Lock file with hashes (`DEP-05`); Hermes version pinned and upgraded only through a release; canary toolset check on every deploy (`S2-09`) | Malicious pinned version |
| T10 | Memory poisoning / strategy drift | LLM-written content retained and later recalled as fact; self-edited skills | §11.4; `SEC-12`; rule changes only via `DEP-08`; trade-count pacing (`EVO-01`) | Operator approving a bad change |
| T11 | LLM arithmetic or hallucinated parameters | Wrong qty, stop on wrong side, repeated orders | Agent supplies no qty, leverage or entry; broker computes and validates everything; idempotency keys (§7.6) | None material |
| T12 | Hermes self-modification (skills, cron, config) | Agent creates a skill or cron job that widens its tools | Skill and cron tools not in the toolset; read-only directories; entry-point canary (`S2-09`). VERIFY: V-04, V-05 | Unknown Hermes behaviours until verified |
| T13 | Secrets leaking into git | Accidental commit; backup export | `.gitignore`; no secrets in the rules repo by construction (keys are generated on the VPS); export whitelist + secret scan (`DEP-12`) | Human error on the Mac |
| T14 | Replay of signed actions after agent pruning | Reusing an old API wallet address | Never reuse an agent address; new key per rotation (`EXCH-06`) | — |
| T15 | Remote access to the VPS | SSH brute force, exposed services | SSH over Tailscale only, key auth only, no public listening ports, unattended security updates, Tailscale ACL limited to the operator's devices | Tailscale account compromise |
| T16 | Compromised or prompt-injected `research` profile | Web or news content steers the agent; malicious package in the sandbox | It can only produce a branch (`SEC-14`, `DEP-13`): no socket, token or route to anything live. Human review of the diff; operator reproduces the backtest (`DEP-14`); rules and code never in one proposal (`DEP-15`); signed tags verified on the VPS (`DEP-04`) with a touch-required hardware token (`SEC-15`); enumerated `events.yaml` (`SCAN-09`); `RISK-02` ceilings and `DEP-09` bound what even an approved bad change can do | A persuasive but harmful proposal approved by the operator, within the hard ceilings. Sandbox escape on the Mac reaching the operator's account (then T8) |
| T17 | Cross-profile secret read | Two Hermes profiles with different privileges run under one OS user (or share global Hermes state), so the less trusted one reads the other's `.env`, tokens or sessions | `SEC-13`: different Unix users or hosts for any two profiles with different privileges; `SEC-14`: `research` not on the VPS at all; `SEC-17`: separate LLM keys. VERIFY: V-38 | Unknown shared state inside a single Hermes installation until V-38 is resolved |

---

## 16. Exchange choice and integration notes

### 16.1 Decision

- **EXCH-01** v1 targets **Hyperliquid perpetuals**: public testnet for the operational track, native TP/SL grouping in the order action (entry and protection in one signed action), and API wallets that can be issued per process. A CEX through CCXT (Binance / Bybit / OKX) stays a later option for its IP allowlisting and deeper liquidity; the adapter interface (`adapters/base.py`) is kept venue-neutral for that. Fee rates and minimum order sizes for any venue are deliberately not stated here (V-11, V-12, V-33).

### 16.2 Facts from the official docs (see §20) and their consequences

| Fact | Consequence |
| :--- | :--- |
| A master account can approve API wallets to sign on behalf of the master account or any of its subaccounts | An API wallet key is not confined to one subaccount: its blast radius is every balance under that master. → `EXCH-03` |
| API wallets only sign; to query account data the actual master or subaccount address must be passed | Adapters take two addresses: signer (agent) and account (subaccount). Subaccount actions are expected to carry the subaccount address in `vaultAddress` (VERIFY: V-35) |
| Nonces are tracked per signer; the 100 highest nonces per address are stored; a new nonce must exceed the smallest of them, be unused, and lie within (T − 2 days, T + 1 day) | One API wallet per signing process (broker = A, watchdog = B). Nonce = millisecond timestamp, strictly increasing per process, persisted high-water mark. Clock skew tolerance is wide for nonces but tight for our own logic (`F13`) |
| The docs recommend a separate API wallet per trading process, and one per subaccount | As above; testnet and mainnet use different wallets |
| API wallets may be pruned when deregistered, expired, or when the registering account no longer has funds | Expiry monitoring (`EXCH-05`); the master account must keep funds — VERIFY: V-25 (what balance counts) |
| Reusing a deregistered/pruned agent address is strongly discouraged: once the nonce set is pruned, previously signed actions can be replayed | `EXCH-06`: every rotation generates a new key; old keys are destroyed |
| `approveAgent` supports an expiry by appending `valid_until <timestamp>` to the agent name; maximum 180 days ahead. One unnamed and up to three named agents per account, plus two named agents per subaccount | Named agents `hta-broker`, `hta-wd` with explicit expiry; rotate one at a time to stay within the count. VERIFY: V-25 (exact counting during overlap) |
| Order action: `grouping` ∈ `na` / `normalTpsl` / `positionTpsl`; trigger orders have `isMarket`, `triggerPx`, `tpsl`; `cloid` is a 128-bit hex string; `cancelByCloid` exists; `updateLeverage` has `isCross` | §7.6, §7.9 map directly onto these |
| `scheduleCancel` cancels all open orders at the set time (≥ 5 s ahead; limited triggers per day) | Not used (`EXEC-22`) |

### 16.3 Account layout and API wallet lifecycle

- **EXCH-02** Layout:

```text
Master wallet M   (dedicated to this program; hardware wallet; key never on the VPS; holds only a small reserve)
  └─ Subaccount  hta-live        ← all trading; $300–1,000
       ├─ API wallet A  "hta-broker valid_until <ts>"   key on VPS, user broker
       └─ API wallet B  "hta-wd valid_until <ts>"       key on VPS, user watchdog
Testnet: separate master wallet Mt, subaccount hta-test, API wallets At / Bt
```

  VERIFY: V-29 (subaccount creation prerequisites on Hyperliquid, e.g. any trading-volume requirement, and testnet parity for subaccounts and TP/SL grouping). **Fallback if subaccounts are unavailable:** trade directly on the dedicated master wallet M (still dedicated to this program, still funded only with the program capital); everything else is unchanged.
- **EXCH-03** M MUST be a wallet used for nothing else, and total funds under M (master + subaccounts) MUST NOT exceed the program capital plus a small reserve, because an agent key can act on all of it.
- **EXCH-04** Until V-23 is resolved, the design assumes the worst case that an API wallet could move funds, and relies on `EXCH-03` to bound the loss.
- **EXCH-05** Expiry monitoring: the expiry timestamp of each agent is stored in `broker.env` at rotation time and cross-checked against the exchange when a query for approved agents is available (VERIFY: V-30). The watchdog alerts at 30, 14, 7 and 3 days; entries are blocked inside 48 h (`RISK-27`); rotation SHOULD happen at 14 days.
- **EXCH-06** Rotation procedure (per wallet, one at a time): (1) `/pause`; wait until all symbols are `FLAT` or `PROTECTED`; (2) generate a new key on the VPS as the owning user (the private key never leaves the VPS; never reuse an address); (3) the operator approves the new agent address from M on the Mac/hardware wallet with a new `valid_until` name; (4) install the key path and expiry in config; restart the unit; broker recovery or a watchdog cycle confirms signing works with a no-op-safe action (cancel of a non-existent cloid) ; (5) the old agent is left to expire or is deregistered (VERIFY: V-36, deregistration method); the old key file is shredded; (6) `/resume`.
- **EXCH-07** Account settings asserted by the broker at start and before each entry while `FLAT`: isolated margin and `exchange_leverage` per whitelisted symbol. A mismatch that cannot be corrected blocks entries on that symbol.
- **EXCH-08** Asset index, size decimals, tick rules and minimum order value are read from exchange metadata at start and cached for the process lifetime; orders are rounded by the adapter (price toward the passive side for limits, quantity down). VERIFY: V-12.

---

## 17. Operations

### 17.1 Host

- **OPS-01** One Linux VPS (2 vCPU / 4 GB / 40 GB is sufficient), region close to the exchange API. SSH reachable only over Tailscale, key authentication only, password login disabled, no public inbound ports, unattended security upgrades, `chronyd` time sync, full-disk free-space alarm.

### 17.2 systemd units

| Unit | User | Type / restart | Notes |
| :--- | :--- | :--- | :--- |
| `trading-broker@<inst>.service` | `broker` | `Restart=on-failure`, `RestartSec=2`, `StartLimitBurst=5` / 120 s, `OnFailure=trader-alert@%n.service` | `TimeoutStopSec=5`, `KillMode=control-group`, `SendSIGKILL=yes`: a stop request ends in SIGKILL within 5 s (`WD-07`, `WD-13`). `ExecStartPre` refuses to start while `/run/trader/<inst>/fence/EMERGENCY` exists (`WD-07`, `WD-09`) |
| `exchange-watchdog@<inst>.service` | `watchdog` | `Restart=always`, `RestartSec=2` | Not for `paper` |
| `trader-opsbot.service` | `opsbot` | `Restart=always`, `RestartSec=2` | Sole `getUpdates` consumer of the ops bot |
| `hermes-trader-gateway.service` | `hermes` | `Restart=on-failure`, `RestartSec=5` | Trader bot + (deferred) Hermes cron |
| `hermes-wake.path` + `hermes-wake@.service` | `hermes` | one-shot, `TimeoutStartSec=120` | Starts a session per wake packet (`S2-02`) |
| `market-scanner.timer` + `.service` | `scanner` | `OnCalendar=*:00,15,30,45:20`, one-shot, `TimeoutStartSec=120` | `SCAN-01` |
| `candidate-labeller.timer` | `scanner` | daily 00:30 UTC | `GATE-08`, `GATE-09` |
| `trader-reporter-4h.timer`, `trader-reporter-daily.timer` | `opsbot` | 00/04/…/20 UTC; 15:00 UTC | §10.5 |
| `trader-backup.timer` | `backup` | daily 01:00 UTC | `DEP-11` |
| `trader-alert@.service` | `opsbot` | one-shot | Sends a SEV-1 when a unit enters failed state |

- **OPS-02** All service units SHOULD set `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes` (except `hermes`), `PrivateTmp=yes`, explicit `ReadWritePaths=`, `UMask=0027`. The watchdog's right to stop the broker SHOULD be granted with a polkit rule for that single unit so that `NoNewPrivileges` can stay on; a sudoers entry is the fallback (`SEC-07`).
- **OPS-03** Egress filtering per uid (nftables `meta skuid`) SHOULD restrict `broker` and `watchdog` to the exchange and Telegram, and `scanner` to the exchange and `jev`. `hermes` needs the LLM provider and Telegram only.
- **OPS-04** Execution mode and venue are deploy-time configuration (`DEP-07`, `EXEC-02`). No runtime path changes them.

### 17.3 External heartbeat

- **OPS-05** A dead VPS cannot report its own death. The watchdog MUST ping an external dead-man monitor at the end of every successful cycle (60 s), with a status field (`ok` / `degraded`). The monitor MUST alert the operator after 3 minutes of silence through a channel that does not depend on the VPS (e-mail, push, or a different bot on a different host). It is either a hosted healthcheck service or a small cron job on another host the operator controls. VERIFY: V-31 (choice of monitor and its alert channel).
- **OPS-06** The watchdog also reports on the liveness of broker, opsbot and Hermes gateway units, so one external ping covers "VPS up and watchdog running", and the watchdog covers the rest.

### 17.4 `kill_switch.sh`

- **OPS-07** Run by the operator over SSH as root: `kill_switch.sh <inst> [--no-flatten]`. Behaviour, in order:
  1. Stop `market-scanner.timer`, `hermes-wake.path` and `hermes-trader-gateway.service` (no new proposals).
  2. `POST admin.sock /v1/admin/pause`, then (unless `--no-flatten`) `/v1/admin/flatten`, timeout 10 s.
  3. If the broker did not confirm: `POST wd-emerg.sock /v1/emerg/flatten` (watchdog fences and flattens), timeout 30 s.
  4. If the watchdog did not confirm either: stop the broker unit and run `watchdog --oneshot-flatten` in the foreground with key B.
  5. Print exchange positions and open orders read directly from the exchange. Exit code 0 only if no position and no non-reduce-only order remains; otherwise non-zero with the residuals and the instruction to close in the exchange UI.
  6. Leave the system `PAUSED` with scanner and Hermes stopped. Restarting them is a manual step.
- **OPS-08** `kill_switch.sh` MUST be exercised on testnet in Phase 1 with Hermes stopped, with the broker stopped, and with both stopped.

### 17.5 Monitoring summary

| Signal | Source | Threshold → severity |
| :--- | :--- | :--- |
| Position without verified SL | broker monitor, watchdog C1 | any → SEV-2; emergency close → SEV-1 |
| Broker heartbeat / worker progress | watchdog | > 20 s → SEV-1 |
| Watchdog report gap | broker | > 180 s → SEV-1, entries blocked |
| External heartbeat | external monitor | > 3 min silence → operator alert |
| Reconcile mismatch | broker, watchdog | unresolved after one cycle → SEV-1 / `EMERGENCY` |
| Breakers | broker, watchdog | trip → SEV-1; 50% of daily limit used → INFO |
| API wallet expiry | watchdog | 30/14/7 days → SEV-2; 3 days → SEV-1 |
| Clock skew | broker, watchdog | ≥ 2 s → SEV-2; ≥ 5 s → block |
| Exchange API error rate | adapter | 3 failed cycles → SEV-2; 10 → SEV-1 |
| Gate / S2 / Hindsight failures | scanner, wake unit, memsync | 3 consecutive → SEV-2 |
| Ledger hash chain, disk space, config hash vs release manifest | reporter (daily), broker (start) | break/mismatch → SEV-1; < 1 GB → SEV-2 |
| Realised vs assumed slippage | reporter (per trade) | rolling 20-trade mean > assumption → SEV-2 |

### 17.6 Cost (scan cadence fixed at 15 minutes)

| Item | Volume per month | Estimate (USD/month) | Basis |
| :--- | :--- | :--- | :--- |
| VPS 2C/4G | 24/7 | ~6–12 | v0.1 estimate |
| Scans | 4/h × 24 × 30 = 2,880 runs, 3 symbols each | 0 (no LLM in a scan) | Public market-data calls only |
| System 1 gate | One call per candidate. Hard upper bound for one 1h setup: 3 symbols × 24 bars × 30 = 2,160; expected far lower. Plus stability re-runs: 30/day ≈ 900 | < 1 | Scaled from v0.1's figure of ~$0.50 per 2,880 calls at ~1.5K input tokens, 0 output. VERIFY: V-28 (`jev` pricing and payload size) |
| System 2 | `shadow`: every candidate wakes; capped by `max_wakes_per_day = 12` (`OPS-09`) → ≤ 360 wakes; expected a few per day | ~5–25 | v0.1 estimate; depends on model and on the backtest's trigger frequency; re-estimate after the backtest |
| Exploration wakes (`enforcing`, paper only) | ≤ 10% of rejected candidates | included in the cap above | `GATE-07` |
| Hindsight | Deferred | 0 in MVP | — |
| External heartbeat | 1 check | 0–5 | Free tiers usually suffice |
| **Total** | | **~12–43** | |

- **OPS-09** The scanner MUST stop writing wake packets after `max_wakes_per_day` (default 12, UTC day) and raise SEV-2; candidates are still logged and labelled. This bounds LLM cost and is a signal that a setup triggers more often than its backtest suggested.

---

## 18. MVP scope and phased rollout

### 18.1 MVP scope

| Must have in v1 (never cut) | Requirement |
| :--- | :--- |
| Broker and watchdog as separate Unix users; key and limits isolation by OS permissions | `SEC-01`–`SEC-07` |
| Deterministic risk engine with hard ceilings, sizing and ordered rules | §7.2–§7.5 |
| Native attached SL (bracket) with bounded fallback and emergency close | `EXEC-16`–`EXEC-19` |
| Deterministic `client_order_id`, write-ahead intents | `EXEC-06`–`EXEC-09` |
| Kill switch independent of Hermes (ops bot, watchdog path, `kill_switch.sh`) | `TG-01`–`TG-08`, `OPS-07` |
| Ledger (SQLite WAL, append-only events), crash recovery | §13, `EXEC-25` |
| External heartbeat | `OPS-05` |
| Circuit breakers and cooldowns | §9 |
| One backtested setup, scanner with deterministic triggers, full scan logging | §4, §5.1 |
| One-way deploy with signed tags | `DEP-01`–`DEP-07` |
| Trust-boundary rule for profiles: must-have from the moment any second Hermes profile exists (not applicable while `trader` is the only one) | `SEC-13`, `SEC-14` |

| Deferred (designed, not built for v1) | Reason | Section |
| :--- | :--- | :--- |
| Hindsight memory and `memsync` | Nothing useful to recall before ~30 trades; ledger + SQL suffice | §11 |
| Automated `SKILL_PROPOSAL` generation | Rule changes are rare and manual by design | §12 |
| Automated backup push to GitHub | Local `.backup` + pull from the Mac is enough | `DEP-11/12` |
| LLM-written 4h reports and daily narrative | Scripts produce the numbers | §10.5 |
| LLM gate in `enforcing` mode | Shadow only until `GATE-10` is met | §5.4 |
| News/text ingestion | Injection surface with no measured value | `SCAN-08` |
| CEX adapter | One venue first | §16.1 |
| Hermes cron jobs | Removes one entry point to verify | `S2-08` |
| `research` profile (SHOULD, optional for v1) | The operator can run backtests and draft changes by hand; add it when the manual loop becomes the bottleneck | §6.0, §3.6 |
| `reflect` profile | Activated with memory, after ≥ 30 trades | §6.0 option D, §11 |

### 18.2 Phases

| Phase | Instances running | Entry condition | What happens |
| :--- | :--- | :--- | :--- |
| **0 — Build and baseline** | none | — | Implement must-haves; unit tests; resolve blocking VERIFY items (§19); backtest per §4.3 |
| **1a — Paper (statistical track)** | `paper` | Phase 0 exit | Scanner + Hermes + broker on simulated fills, mainnet data, gate in `shadow` |
| **1b — Testnet (operational track)**, in parallel with 1a | `testnet` + its watchdog | Phase 0 exit | Exerciser-driven orders and fault injection on Hyperliquid testnet; ops-bot and kill-switch drills |
| **2 — Staged, real funds** | `main` (`STAGED`), optionally `paper` continues | 1a and 1b exits | Capital $300; every entry approved by the operator on the ops bot |
| **3 — Live, limited** | `main` (`LIVE`) | Phase 2 exit | Capital $300–1,000; weekly operator review; trade-count reviews (§12) |

Durations are not fixed: statistical criteria are met by trade counts, however long that takes.

### 18.3 Acceptance criteria

**Phase 0 exit**
- **ROLL-01** 100% branch coverage on `risk_engine.py` and `sizing.py`; state-machine tests cover every row of the three transition tables; recovery tests cover every branch of `recover()`.
- **ROLL-02** A backtest report exists for the setup and passes `STRAT-05`–`STRAT-07`. If it does not pass, Phase 1 does not start with that setup.
- **ROLL-03** All VERIFY items marked "blocking" in §19 are resolved and the document updated.

**Phase 1b exit — operational, on testnet** (nothing here can be shown in paper, because paper places nothing on an exchange)
- **ROLL-04** At least 50 bracket entries completed end to end, including at least 10 closed by SL trigger and 10 by TP trigger, with: 0 positions without a verified SL for longer than `unprot_max_s`; 0 duplicate orders (no two exchange orders for one `client_order_id` intent); 0 ledger/exchange mismatches left unresolved after one watchdog cycle.
- **ROLL-05** Each fault-injection drill passed at least 3 times: SL child rejected (F1); partial IOC fill (F2); API timeout on entry with unknown outcome; 429 storm (F4); broker killed (`SIGKILL`) while `PENDING_ENTRY`, while `PROTECTED`, and during flatten (F6); watchdog killed (F7); broker hung with an unprotected position → watchdog fence and direct action (`WD-06`–`WD-09`); manual position opened in the testnet UI (F15); manual removal of an SL in the UI; clock stepped by 10 s (F13); duplicate wake packet (F14); expired proposal approval; approval with price drift beyond tolerance; approval with wrong hash.
- **ROLL-06** Kill-switch drills: `/flatten` with Hermes stopped; with LLM provider blocked; with broker stopped (watchdog path); `kill_switch.sh` with both stopped (`OPS-08`). External heartbeat alert received within 5 minutes of powering off the watchdog.
- **ROLL-07** 14 consecutive days without an unhandled exception in broker, watchdog or opsbot, and one full API-wallet rotation rehearsal on testnet (`EXCH-06`).
- **ROLL-08** Canary toolset verification passed for every entry point (`S2-09`); permission test passed (`SEC-02`).

**Phase 1a exit — statistical, on paper**
- **ROLL-09** At least 30 closed non-exploration paper trades of the setup (50 preferred). Fewer is "insufficient", regardless of elapsed time. The expected time to reach this count comes from the backtest's trades-per-month figure under the volatility floor (`STRAT-10`); low-volatility periods can stall it entirely.
- **ROLL-10** Mean net R of those trades is not below the 5th percentile of the backtest's bootstrap distribution of mean R for the same N (`STRAT-06`). With N = 30 this is a weak test; it can detect a badly broken setup, not confirm an edge.
- **ROLL-11** Trigger frequency in paper is within a factor of 2 of the backtest's; otherwise the scanner and the backtest disagree and the discrepancy is investigated before proceeding.
- **ROLL-12** Scan logging complete: ≥ 99% of expected scans present; every candidate has gate outputs (or a logged gate error) and, after its horizon, a label.
- **ROLL-13** Telegram volume acceptable to the operator (subjective, recorded as a yes/no decision).

**Phase 2 exit — staged, real funds**
- **ROLL-14** At least 20 closed real trades approved by the operator; 0 SEV-1 operational incidents of the classes in `ROLL-17`.
- **ROLL-15** Realised entry and stop slippage and fees, averaged over those trades, do not exceed the assumed `slip_entry_pct`, `slip_stop_pct`, `slip_tp_pct`, `fee_taker_pct`. If they do, the parameters are raised in a release and the backtest re-run before Phase 3.
- **ROLL-16** Combined paper + staged mean net R still satisfies the `ROLL-10` test for its N. Operator approval rate and the outcome of rejected proposals (counterfactual labels) are reported.

**Phase 3 (ongoing)** — reviews every 30 closed trades (§12); weekly operator check of incidents, slippage and wallet expiry.

### 18.4 Demotion rules

- **ROLL-17** Immediate demotion to `STAGED` (next start in `STAGED`; operator edits `broker.env`) after any of: a position unprotected for longer than `unprot_max_s`; a duplicate order; any order that violated a risk rule; a ledger hash-chain break; an `ORPHAN` not caused by the operator.
- **ROLL-18** Demotion to `PAPER` (real trading stops; funds may stay idle) after any of: program drawdown limit hit (`CB-05`); two weekly halts within 6 weeks; over the most recent 30 closed live trades, mean net R below the 5th percentile of the backtest bootstrap distribution for N = 30; realised costs exceeding assumptions for 30 trades with `rr_net` recomputed below `min_rr_net`.
- **ROLL-19** Promotion after a demotion requires meeting the exit criteria of the lower phase again with new trades.
- **ROLL-20** Capital steps: start Phase 3 at $300; increase toward $1,000 only after 30 live trades without a `ROLL-17` event, in a release that records the change.

---

## 19. Open questions / VERIFY list

"Blocking" = must be resolved before the phase shown. Items are deliberately not asserted as facts anywhere in this document.

| ID | Item | Where used | Blocking |
| :--- | :--- | :--- | :--- |
| V-01 | Hermes: command/flags for a non-interactive single-prompt session on a named profile | `S2-02` | Phase 1a |
| V-02 | Hermes: how tools/toolsets are restricted per profile and per platform; exact toolset names | `S2-03` | Phase 1a |
| V-03 | Hermes: MCP client configuration for a profile | `S2-04` | Phase 1a |
| V-04 | Hermes: toolsets used by cron sessions vs gateway sessions vs CLI; whether each can be restricted | `S2-08`, `S2-09` | Phase 1a |
| V-05 | Hermes: how skill self-creation/self-editing (and any background skill curation) is disabled; behaviour with a read-only skills directory | `SEC-12` | Phase 1a |
| V-06 | Hermes: profile creation command and clone option | `S2-10` | Phase 0 |
| V-07 | Hermes: gateway Telegram user allowlist configuration | `S2-11` | Phase 1a |
| V-08 | Hermes: whether the gateway supports deterministic (non-LLM) command handlers. Not relied upon — v0.2 moves all commands to the ops bot | §10 | No |
| V-09 | Hermes: cron job definition, delivery targets and isolation (deferred feature) | `S2-08` | No |
| V-10 | Hyperliquid info endpoint: request types and rate-limit weights for candles, mark, funding, OI, L2 book, user state, open orders, fills | `SCAN-05`, `SM-03`, §8.2 | Phase 0 |
| V-11 | Hyperliquid perp fee rates (taker/maker) for the account tier | `fee_taker_pct`, §7.3–7.4 | Phase 0 (backtest) |
| V-12 | Hyperliquid minimum order value, size decimals, price tick / significant-figure rules | `RISK-23`, `EXCH-08` | Phase 0 |
| V-13 | Hyperliquid funding interval and reporting | §7.4, `EXEC-24` | Phase 0 (backtest) |
| V-14 | Hyperliquid isolated-margin liquidation price formula and maintenance margin | `RISK-25` | Phase 1b |
| V-15 | Behaviour on duplicate `cloid`; order status query by cloid | `EXEC-09` | Phase 1b |
| V-16 | `normalTpsl` semantics: child sizing and activation on partial/zero parent fill; trigger price source (mark vs last) | `EXEC-16` | Phase 1b |
| V-17 | `positionTpsl` semantics; behaviour of standalone reduce-only triggers when the position changes or closes | `EXEC-19`, `EXEC-20` | Phase 1b |
| V-18 | No native market order type; "market" = IOC limit with price cap | `EXEC-21` | Phase 1b |
| V-19 | `scheduleCancel` also cancels trigger (TP/SL) orders | `EXEC-22` | No |
| V-20 | SQLite read-only access to a WAL database without directory write permission | `SEC-05` | Phase 0 |
| V-21 | Tag signing method (GPG vs SSH) and non-interactive verification on the VPS | `DEP-04` | Phase 0 |
| V-22 | Query for deposits/withdrawals/transfers on a subaccount (flows) | `CB-09` | Phase 2 |
| V-23 | Whether a Hyperliquid API wallet can sign withdrawals, transfers or any action that moves funds out of the account | `EXCH-04`, T3 | Phase 2 |
| V-24 | Whether Hyperliquid offers any IP allowlisting for API wallets (assumed: no) | T3 | Phase 2 |
| V-25 | What balance keeps an agent from being pruned ("registering account has funds"); agent-count limits during rotation overlap; whether an agent can be scoped to a single subaccount | §16.2, `EXCH-06` | Phase 2 |
| V-26 | Telegram: second concurrent `getUpdates` consumer returns HTTP 409 (mutual exclusivity of `getUpdates` and webhooks is verified) | `TG-02` | No |
| V-27 | Hindsight API: retain/recall/reflect calls, bank isolation, disabling auto-retain, read-only credentials | §11 | No (deferred) |
| V-28 | `jev` / `gemini-decision-1` pricing, payload limits, whether a model id/version is returned, determinism | `GATE-02`, §17.6 | Phase 1a |
| V-29 | Hyperliquid subaccount prerequisites; testnet parity (subaccounts, TP/SL grouping, API wallets) | `EXCH-02` | Phase 1b |
| V-30 | Query listing approved agents and their expiry | `EXCH-05` | Phase 2 |
| V-31 | Choice of external heartbeat monitor and its alert channel | `OPS-05` | Phase 1b |
| V-32 | Name and creation of the runtime backup repo | `DEP-02` | No (deferred) |
| V-33 | CEX option: minimum notionals, fee rates, bracket-order atomicity, IP allowlisting per venue (sources conflict; no numbers stated) | §16.1 | No |
| V-35 | How a signed action targets a subaccount (`vaultAddress` usage) | §16.2 | Phase 1b |
| V-36 | How an API wallet is deregistered before expiry | `EXCH-06` | Phase 2 |
| V-37 | Hermes profile directory layout (location of `.env`, `SOUL.md`, `skills/`, sessions, state DB) and whether root-owned read-only rule files are tolerated | `SEC-04`, §2.2 | Phase 0 |
| V-34 | Exchange server time source for the clock-skew check (API field vs HTTP `Date` header) | `RISK-15`, F13 | Phase 1b |
| V-38 | Hermes: whether profiles share global state under one OS user or installation (global `.env`, shared skills, memory, config, caches, gateway) | `SEC-13`, T17 | Before any second profile |
| V-39 | GitHub: mechanism and plan requirements to restrict a credential to `proposal/*` branches on a private repo (rulesets / branch and tag protection; token scoping) | `DEP-13` | Before `research` |
| V-40 | Touch-required hardware-token signing of git tags and its verification on the VPS | `SEC-15`, `DEP-04` | Before `research` |
| V-41 | Running Hermes under a separate macOS user or in a container/VM on the Mac; required mounts and network | `SEC-14` | Before `research` |

Design questions for the reviewer:
1. Is `protect_and_alert` the right default for orphans (§8.4), or should non-whitelisted orphans be closed outright?
2. Should `HALTED_DAILY` also close open positions, or keep them on their stops as specified?
3. Is a 60-minute per-symbol entry interval (v0.1: 15 minutes) acceptable given the 1h setup timeframe?
4. Should the `paper` instance keep running beside `main` in Phases 2–3 as a continuing control?
5. Hermes profile topology: see the six questions at the end of §6.0.

---

## 20. Sources

Verified for this document on 2026-12-06 (only pages actually read are listed):

- Hyperliquid Docs — Nonces and API wallets: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/nonces-and-api-wallets — API wallets sign for master or subaccounts; queries need the actual account address; nonces per signer, 100 highest stored, (T − 2 days, T + 1 day) window; pruning cases; separate API wallet per process/subaccount; do not reuse agent addresses.
- Hyperliquid Docs — Exchange endpoint: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/exchange-endpoint — order action fields, `grouping` values, trigger order fields, 128-bit `cloid`, `cancelByCloid`, `scheduleCancel`, `updateLeverage` (`isCross`), `approveAgent` with `valid_until` (max 180 days) and agent-count limits. Only the first part of the page was read; items not seen there are tagged VERIFY.
- Telegram Bot API: https://core.telegram.org/bots/api — `getUpdates` and webhooks are mutually exclusive ways to receive updates; undelivered updates are kept no longer than 24 hours; `Message.date` is Unix time. The HTTP 409 behaviour was not confirmed (V-26).

Not verified (to consult; nothing in this document relies on them as fact): Hermes Agent official documentation and repository (`hermes-agent.nousresearch.com/docs`, `github.com/NousResearch/hermes-agent`) for V-01–V-09; Hindsight documentation for V-27.
