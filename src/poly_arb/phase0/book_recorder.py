"""§4.1 & §7.3 Gate 0B — Live Read-Only L2 Orderbook & Metadata Recorder (`book_recorder.py`).

Strictly zero-key, zero-order-submission recorder for continuous 14-day Phase 0 observation:
  1. Verifies the frozen parser manifest at startup (`verify_freeze_manifest`) unless explicitly
     bypassed for dev/tests (`allow_unfrozen_dev=True`), probes `/time` for clock skew, and emits
     `session_start` first.
  2. Periodically (every 60s) discovers active Stage 1 + Stage 2 Type-A ladder pairs via Gamma API,
     pins currently subscribed active pairs before sorting by `pair_id`, computes §3.2 3-layer
     metadata, monitors all tracked pairs against immutable baseline hashes with a quarantine latch,
     polls post-close/off-page tracked pairs via Gamma/CLOB/CTF for `tracked_pair_settlement` &
     `settlement_confirmed`, and refreshes `/api/geoblock` (with raw IP redacted).
  3. Maintains live CLOB Market WebSocket subscription with dynamic subscribe/unsubscribe (clearing
     unsubscribed local books), per-iteration PING/PONG timeout checks, lossless full L2 snapshots,
     raw delta metadata, and `ws_other_event` logging for unrecognized WS event types.
  4. Performs bounded-concurrency 60s REST `/book` Top-5 checksum verification on a fixed monotonic
     schedule (never starved by single-asset reverifies) with a strict `delta_seq` in-flight barrier.
  5. Persists all events with monotonic `seq`, write-time `ts_ms`, `recv_mono_ns`, and `ws_epoch`
     to daily-rotated append-only `.jsonl.gz` (or `.jsonl`) streams.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import platform
import signal
import subprocess
import time
from typing import Any, Callable, TextIO
import uuid

import websockets

from poly_arb.clients.polymarket_ro import PolymarketReadOnlyClient, parse_clob_book_payload
from poly_arb.config import AppConfig, default_freeze_manifest_path, load_config
from poly_arb.metadata import (
    compute_market_params_epoch,
    compute_rules_hash,
    evaluate_pair_metadata_transition,
    normalize_rules_text,
)
from poly_arb.models import (
    BinaryMarket,
    BookLevel,
    FeeSchedule,
    LadderPair,
    MarketParamsEpoch,
    MarketUID,
    OracleState,
    OracleStatus,
    OrderBookSnapshot,
    canonical_utc_iso,
)
from poly_arb.slow.gamma_crawler import (
    _is_truthy_or_invalid_neg_risk,
    _parse_fee_schedule,
    _parse_json_list,
    _parse_oracle_state,
    _parse_strict_bool,
    _to_decimal,
    filter_gamma_events_stage1,
)
from poly_arb.slow.template_verifier import (
    compute_verifier_sha256,
    discover_ladder_pairs,
    get_git_commit,
    verify_freeze_manifest,
)


def _get_os_boot_id() -> str:
    proc_boot = Path("/proc/sys/kernel/random/boot_id")
    try:
        if proc_boot.is_file():
            val = proc_boot.read_text(encoding="utf-8").strip()
            if val:
                return val
    except OSError:
        pass
    if platform.system() == "Darwin":
        try:
            proc = subprocess.run(
                ["sysctl", "-n", "kern.bootsessionuuid"],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except Exception:
            pass
    return f"{platform.node() or 'host'}-{uuid.uuid4().hex[:12]}"


def _compute_config_sha256(cfg: AppConfig) -> str:
    try:
        if cfg.source_path.is_file():
            return hashlib.sha256(cfg.source_path.read_bytes()).hexdigest()
    except OSError:
        pass
    fallback = json.dumps(
        {
            "blueprint_version": cfg.blueprint_version,
            "chain_id": cfg.chain.chain_id,
            "p_m_floor": str(cfg.pricing.p_m_floor),
            "sim_initial_nav_usdc": str(cfg.gate0b.sim_initial_nav_usdc),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(fallback.encode("utf-8")).hexdigest()


def _redact_geoblock_payload(geo: dict[str, Any], *, request_start_ts_ms: int) -> dict[str, Any]:
    """Strip raw client IP fields while preserving compliance/region metadata."""
    cleaned = {
        k: v
        for k, v in geo.items()
        if str(k).lower() not in ("ip", "ip_address", "client_ip", "remote_ip")
    }
    cleaned["request_start_ts_ms"] = int(request_start_ts_ms)
    return cleaned


class LiveOrderBookState:
    """Mutable per-asset L2 orderbook tracking exact per-level stability timestamps."""

    def __init__(self, asset_id: str) -> None:
        self.asset_id = asset_id
        self.bids: dict[Decimal, tuple[Decimal, int]] = {}  # price -> (size, first_seen_ts_ms)
        self.asks: dict[Decimal, tuple[Decimal, int]] = {}
        self.last_ts_ms: int = 0
        self.last_ok_ts_ms: int = 0
        self.book_hash: str = ""
        self.tick_size: Decimal | None = None
        self.min_order_size: Decimal | None = None
        self.frozen_for_resync: bool = False
        self.tainted: bool = False
        self.delta_seq: int = 0

    def reset_stability(self, now_ts_ms: int) -> None:
        """Reset all resting levels' stability timestamps (used on reconnect/resync)."""
        self.bids = {p: (sz, now_ts_ms) for p, (sz, _) in self.bids.items()}
        self.asks = {p: (sz, now_ts_ms) for p, (sz, _) in self.asks.items()}

    def apply_snapshot(
        self,
        snap: OrderBookSnapshot,
        now_ts_ms: int,
        *,
        preserve_stability: bool = True,
    ) -> None:
        new_bids: dict[Decimal, tuple[Decimal, int]] = {}
        for lv in snap.bids:
            prev = self.bids.get(lv.price)
            # Only resting or shrinking size preserves first_seen; any size increase resets to now_ts_ms
            first_seen = (
                prev[1]
                if (preserve_stability and prev is not None and lv.size <= prev[0])
                else now_ts_ms
            )
            new_bids[lv.price] = (lv.size, first_seen)

        new_asks: dict[Decimal, tuple[Decimal, int]] = {}
        for lv in snap.asks:
            prev = self.asks.get(lv.price)
            first_seen = (
                prev[1]
                if (preserve_stability and prev is not None and lv.size <= prev[0])
                else now_ts_ms
            )
            new_asks[lv.price] = (lv.size, first_seen)

        self.bids = new_bids
        self.asks = new_asks
        self.last_ts_ms = snap.timestamp_ms or now_ts_ms
        if self.last_ok_ts_ms == 0:
            self.last_ok_ts_ms = now_ts_ms
        self.book_hash = snap.book_hash
        if snap.tick_size is not None:
            self.tick_size = snap.tick_size
        if snap.min_order_size is not None:
            self.min_order_size = snap.min_order_size
        self.frozen_for_resync = False
        self.delta_seq += 1

    def apply_level_delta(
        self,
        *,
        side: str,
        price: Decimal,
        size: Decimal,
        ts_ms: int,
        new_hash: str = "",
    ) -> None:
        side_u = side.upper()
        book = self.bids if side_u in ("BUY", "BID", "BIDS") else self.asks
        if size <= 0:
            book.pop(price, None)
        else:
            prev = book.get(price)
            first_seen = prev[1] if (prev is not None and size <= prev[0]) else ts_ms
            book[price] = (size, first_seen)
        self.last_ts_ms = ts_ms
        if self.last_ok_ts_ms == 0:
            self.last_ok_ts_ms = ts_ms
        if new_hash:
            self.book_hash = new_hash
        self.delta_seq += 1

    def snapshot(self, *, top_n: int | None = None) -> OrderBookSnapshot:
        b_sorted = sorted(self.bids.items(), key=lambda kv: kv[0], reverse=True)
        a_sorted = sorted(self.asks.items(), key=lambda kv: kv[0])
        if top_n is not None:
            b_sorted = b_sorted[:top_n]
            a_sorted = a_sorted[:top_n]
        return OrderBookSnapshot(
            asset_id=self.asset_id,
            bids=tuple(BookLevel(price=p, size=sz, first_seen_ts_ms=ts) for p, (sz, ts) in b_sorted),
            asks=tuple(BookLevel(price=p, size=sz, first_seen_ts_ms=ts) for p, (sz, ts) in a_sorted),
            timestamp_ms=self.last_ts_ms,
            book_hash=self.book_hash,
            tick_size=self.tick_size,
            min_order_size=self.min_order_size,
        )


def serialize_book_snapshot(snap: OrderBookSnapshot, *, top_n: int | None = None) -> dict[str, Any]:
    bids_seq = snap.bids if top_n is None else snap.bids[:top_n]
    asks_seq = snap.asks if top_n is None else snap.asks[:top_n]
    return {
        "asset_id": snap.asset_id,
        "timestamp_ms": snap.timestamp_ms,
        "tick_size": str(snap.tick_size) if snap.tick_size is not None else None,
        "min_order_size": str(snap.min_order_size) if snap.min_order_size is not None else None,
        "bids": [[str(lv.price), str(lv.size), lv.first_seen_ts_ms] for lv in bids_seq],
        "asks": [[str(lv.price), str(lv.size), lv.first_seen_ts_ms] for lv in asks_seq],
    }


def _serialize_market_uid(uid: MarketUID) -> dict[str, Any]:
    return {
        "chain_id": uid.chain_id,
        "collateral_address": uid.collateral_address,
        "ctf_address": uid.ctf_address,
        "exchange_address": uid.exchange_address,
        "condition_id": uid.condition_id,
        "yes_token_id": uid.yes_token_id,
        "no_token_id": uid.no_token_id,
    }


def _serialize_leg_params(p: MarketParamsEpoch) -> dict[str, Any]:
    return {
        "minimum_tick_size": str(p.minimum_tick_size),
        "minimum_order_size": str(p.minimum_order_size),
        "fee_rate_bps": p.fee_rate_bps,
        "fees_enabled": p.fee_schedule.fees_enabled,
        "fee_rate": str(p.fee_schedule.rate),
        "fee_exponent": str(p.fee_schedule.exponent),
    }


def serialize_market_def(m: BinaryMarket) -> dict[str, Any]:
    return {
        "condition_id": m.uid.condition_id,
        "event_id": m.event_id,
        "event_slug": m.event_slug,
        "question": m.question,
        "description": m.description,
        "yes_token_id": m.uid.yes_token_id,
        "no_token_id": m.uid.no_token_id,
        "end_date_iso": m.end_date_iso,
    }


def serialize_compact_pair_def(pair: LadderPair) -> dict[str, Any]:
    ma = pair.market_a
    mb = pair.market_b
    return {
        "pair_id": pair.pair_id,
        "cluster_key": pair.cluster_key.as_str(),
        "end_date_iso": ma.end_date_iso,
        "leg1_token_id": pair.leg1_token_id,
        "leg2_token_id": pair.leg2_token_id,
        "leg1_params": _serialize_leg_params(ma.params),
        "leg2_params": _serialize_leg_params(mb.params),
        "rules_hash_a": pair.rules_hash_a,
        "rules_hash_b": pair.rules_hash_b,
    }


def serialize_pair_meta(pair: LadderPair, *, verified_at_ts_ms: int | None = None) -> dict[str, Any]:
    ma = pair.market_a
    mb = pair.market_b
    pa = ma.params
    pb = mb.params
    oa = ma.oracle_state
    ob = mb.oracle_state
    v_ts = int(verified_at_ts_ms if verified_at_ts_ms is not None else time.time() * 1000)
    return {
        "pair_id": pair.pair_id,
        "cluster_key": pair.cluster_key.as_str(),
        "event_id": ma.event_id,
        "event_slug": ma.event_slug,
        "end_date_iso": ma.end_date_iso,
        "question_a": ma.question,
        "question_b": mb.question,
        "description_a": ma.description,
        "description_b": mb.description,
        "created_at_a": ma.created_at_iso,
        "created_at_b": mb.created_at_iso,
        "start_date_a": ma.start_date_iso,
        "start_date_b": mb.start_date_iso,
        "implication_reason": pair.implication_reason,
        "leg1_token_id": pair.leg1_token_id,  # NO(A)
        "leg2_token_id": pair.leg2_token_id,  # YES(B)
        "market_uid_a": _serialize_market_uid(ma.uid),
        "market_uid_b": _serialize_market_uid(mb.uid),
        "contracts_verified_a": ma.contracts_verified_on_payload,
        "contracts_verified_b": mb.contracts_verified_on_payload,
        "rules_hash_a": pair.rules_hash_a,
        "rules_hash_b": pair.rules_hash_b,
        "pair_rules_hash": pair.pair_rules_hash,
        "params_epoch_a": compute_market_params_epoch(pa),
        "params_epoch_b": compute_market_params_epoch(pb),
        "oracle_status_a": oa.status.value,
        "oracle_status_b": ob.status.value,
        "raw_uma_status_a": oa.raw_uma_status,
        "raw_uma_status_b": ob.raw_uma_status,
        "raw_uma_statuses_a": list(oa.raw_uma_statuses),
        "raw_uma_statuses_b": list(ob.raw_uma_statuses),
        "raw_outcome_prices_a": list(oa.raw_outcome_prices),
        "raw_outcome_prices_b": list(ob.raw_outcome_prices),
        "proposed_yes_payout_a": str(oa.proposed_yes_payout) if oa.proposed_yes_payout is not None else None,
        "proposed_yes_payout_b": str(ob.proposed_yes_payout) if ob.proposed_yes_payout is not None else None,
        "ancillary_data_hash_a": oa.ancillary_data_hash,
        "ancillary_data_hash_b": ob.ancillary_data_hash,
        "verified_at_ts_ms": v_ts,
        "leg1_params": _serialize_leg_params(pa),
        "leg2_params": _serialize_leg_params(pb),
    }


class DailyRotatingWriter:
    """Append-only daily-rotated JSONL (gzipped or plain) stream writer."""

    def __init__(
        self,
        out_dir: Path,
        *,
        compress: bool = True,
        on_rotate: Callable[[str], None] | None = None,
    ) -> None:
        self._dir = out_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._compress = compress
        self._on_rotate = on_rotate
        self._current_day: str = ""
        self._fh: TextIO | None = None
        self.events_written: int = 0
        self._seq: int = 0
        self._last_ts_ms: int = 0

    def _rotate_if_needed(self, ts_ms: int) -> None:
        clamped_ms = max(self._last_ts_ms, ts_ms)
        day = datetime.fromtimestamp(clamped_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        if self._current_day and day < self._current_day:
            day = self._current_day
        if day == self._current_day and self._fh is not None:
            return
        prev_day = self._current_day
        self.close()
        ext = ".jsonl.gz" if self._compress else ".jsonl"
        path = self._dir / f"stream_{day}{ext}"
        if self._compress:
            self._fh = gzip.open(path, "at", encoding="utf-8")
        else:
            self._fh = path.open("a", encoding="utf-8")
        self._current_day = day
        if day != prev_day and self._on_rotate is not None:
            self._on_rotate(day)

    def write(
        self,
        record_type: str,
        payload: dict[str, Any],
        *,
        ts_ms: int | None = None,
        recv_mono_ns: int | None = None,
        ws_epoch: int = 0,
    ) -> None:
        del recv_mono_ns
        raw_ms = int(ts_ms if ts_ms is not None else time.time() * 1000)
        now_ms = max(self._last_ts_ms, raw_ms)
        self._last_ts_ms = now_ms
        self._rotate_if_needed(now_ms)
        assert self._fh is not None
        self._seq += 1
        rec = {
            "type": record_type,
            "seq": self._seq,
            "ts_ms": now_ms,
            "ws_epoch": int(ws_epoch),
            "data": payload,
        }
        self._fh.write(json.dumps(rec, separators=(",", ":"), ensure_ascii=False) + "\n")
        self._fh.flush()
        self.events_written += 1

    def close(self) -> None:
        if self._fh is not None:
            self._fh.flush()
            self._fh.close()
            self._fh = None


def _inspect_raw_market_for_tracked(
    raw_ev: dict[str, Any],
    raw_m: dict[str, Any],
    *,
    oracle_source: str,
    fallback_yes_token: str,
    fallback_no_token: str,
    fallback_end_iso: str,
) -> tuple[str, str, OracleState, bool, bool]:
    """Compute (rules_hash, params_epoch, oracle_state, neg_risk, closed) from raw Gamma dicts."""
    closed = bool(_parse_strict_bool(raw_m.get("closed"), default=False))
    neg_risk = any(
        _is_truthy_or_invalid_neg_risk(src.get(k))
        for src in (raw_ev, raw_m)
        for k in ("negRisk", "negRiskAugmented", "enableNegRisk", "negRiskOther", "augmentedNegRisk")
    )
    token_ids = _parse_json_list(raw_m.get("clobTokenIds"))
    yes_tok = str(token_ids[0]) if len(token_ids) >= 1 and token_ids[0] else fallback_yes_token
    no_tok = str(token_ids[1]) if len(token_ids) >= 2 and token_ids[1] else fallback_no_token
    raw_end = str(raw_m.get("endDate") or raw_ev.get("endDate") or raw_m.get("endDateIso") or fallback_end_iso).strip()
    end_iso = canonical_utc_iso(raw_end)
    cid = str(raw_m.get("conditionId") or "").strip()
    rules_hash = compute_rules_hash(
        question=str(raw_m.get("question") or "").strip(),
        description_norm=normalize_rules_text(str(raw_m.get("description") or "").strip()),
        extracted_oracle_source=oracle_source,
        end_date_iso=end_iso,
        condition_id=cid,
        yes_token_id=yes_tok,
        no_token_id=no_tok,
        neg_risk=neg_risk,
    )
    tick_sz = _to_decimal(raw_m.get("orderPriceMinTickSize"), Decimal("0.01"))
    min_sz = _to_decimal(raw_m.get("orderMinSize"), Decimal("5"))
    fee_parsed = _parse_fee_schedule(raw_m)
    if fee_parsed is None:
        taker_bps, fee_sched = 0, FeeSchedule()
    else:
        taker_bps, fee_sched = fee_parsed
    params_epoch = compute_market_params_epoch(
        MarketParamsEpoch(
            minimum_tick_size=tick_sz if tick_sz > 0 else Decimal("0.01"),
            minimum_order_size=min_sz if min_sz > 0 else Decimal("5"),
            fee_rate_bps=taker_bps,
            fee_schedule=fee_sched,
        )
    )
    oracle_state = _parse_oracle_state(raw_m, closed=closed)
    return rules_hash, params_epoch, oracle_state, neg_risk, closed


def _resolve_leg_settlement(
    *,
    gamma_m: dict[str, Any] | None,
    clob_m: dict[str, Any] | None,
    ctf_m: dict[str, Any] | None,
    yes_token_id: str,
    no_token_id: str,
) -> tuple[OracleState, bool, bool, str]:
    """Combine Gamma, CLOB, and optional CTF on-chain data into leg settlement status."""
    closed = bool(_parse_strict_bool((gamma_m or {}).get("closed"), default=False))
    if isinstance(clob_m, dict) and isinstance(clob_m.get("closed"), bool):
        closed = closed or bool(clob_m["closed"])

    oracle = _parse_oracle_state(gamma_m, closed=closed) if isinstance(gamma_m, dict) else OracleState(status=OracleStatus.UNRESOLVED)
    is_50_50 = bool(clob_m.get("is_50_50_outcome", False)) if isinstance(clob_m, dict) else False
    source = "gamma" if isinstance(gamma_m, dict) else "none"

    if isinstance(clob_m, dict):
        source = "clob+gamma" if isinstance(gamma_m, dict) else "clob"
        if oracle.status != OracleStatus.DISPUTED:
            if is_50_50 and closed:
                oracle = OracleState(
                    status=OracleStatus.RESOLVED,
                    ancillary_data_hash=oracle.ancillary_data_hash,
                    yes_payout=Decimal("0.5"),
                    no_payout=Decimal("0.5"),
                    raw_uma_status=oracle.raw_uma_status,
                    raw_uma_statuses=oracle.raw_uma_statuses,
                    raw_outcome_prices=oracle.raw_outcome_prices,
                )
            else:
                tokens = clob_m.get("tokens")
                if isinstance(tokens, list) and len(tokens) == 2:
                    by_id = {str(t.get("token_id") or ""): t for t in tokens if isinstance(t, dict)}
                    yt = by_id.get(yes_token_id)
                    nt = by_id.get(no_token_id)
                    if yt and nt and isinstance(yt.get("winner"), bool) and isinstance(nt.get("winner"), bool):
                        if yt["winner"] and not nt["winner"]:
                            oracle = OracleState(
                                status=OracleStatus.RESOLVED,
                                ancillary_data_hash=oracle.ancillary_data_hash,
                                yes_payout=Decimal("1"),
                                no_payout=Decimal("0"),
                                raw_uma_status=oracle.raw_uma_status,
                                raw_uma_statuses=oracle.raw_uma_statuses,
                                raw_outcome_prices=oracle.raw_outcome_prices,
                            )
                        elif nt["winner"] and not yt["winner"]:
                            oracle = OracleState(
                                status=OracleStatus.RESOLVED,
                                ancillary_data_hash=oracle.ancillary_data_hash,
                                yes_payout=Decimal("0"),
                                no_payout=Decimal("1"),
                                raw_uma_status=oracle.raw_uma_status,
                                raw_uma_statuses=oracle.raw_uma_statuses,
                                raw_outcome_prices=oracle.raw_outcome_prices,
                            )

    if isinstance(ctf_m, dict):
        denom = int(ctf_m.get("payout_denominator") or 0)
        nums = ctf_m.get("payout_numerators") or []
        if denom == 0:
            # CX-8 (POC #59): On-chain CTF payout_denominator == 0 is explicitly unresolved;
            # never fall back to Gamma closed=True or CLOB RESOLVED (preserve DISPUTED if Gamma flagged it).
            if oracle.status != OracleStatus.DISPUTED:
                oracle = OracleState(
                    status=OracleStatus.UNRESOLVED,
                    ancillary_data_hash=oracle.ancillary_data_hash,
                    raw_uma_status=oracle.raw_uma_status,
                    raw_uma_statuses=oracle.raw_uma_statuses,
                    raw_outcome_prices=oracle.raw_outcome_prices,
                )
            source = "ctf"
        elif ctf_m.get("resolved") and denom > 0 and len(nums) == 2 and oracle.status != OracleStatus.DISPUTED:
            y_pay = Decimal(int(nums[0])) / Decimal(denom)
            n_pay = Decimal(int(nums[1])) / Decimal(denom)
            oracle = OracleState(
                status=OracleStatus.RESOLVED,
                ancillary_data_hash=oracle.ancillary_data_hash,
                yes_payout=y_pay,
                no_payout=n_pay,
                raw_uma_status=oracle.raw_uma_status,
                raw_uma_statuses=oracle.raw_uma_statuses,
                raw_outcome_prices=oracle.raw_outcome_prices,
            )
            source = "ctf"

    return oracle, closed, is_50_50, source


class ReadOnlyBookRecorder:
    """Gate 0B continuous read-only L2 orderbook and metadata recorder."""

    def __init__(
        self,
        cfg: AppConfig,
        *,
        out_dir: Path,
        tag_slug: str | None = "crypto",
        max_events: int = 300,
        max_tokens: int = 1500,
        compress: bool = True,
        adjacent_only: bool = False,
        top_n_record: int | None = None,
        manifest_path: str | Path | None = None,
        allow_unfrozen_dev: bool = False,
    ) -> None:
        self._cfg = cfg
        self._tag_slug = tag_slug
        self._max_events = max_events
        self._max_tokens = max_tokens
        self._adjacent_only = adjacent_only
        self._top_n_record = top_n_record
        self._allow_unfrozen_dev = bool(allow_unfrozen_dev)

        if self._allow_unfrozen_dev:
            self._freeze_verified = False
            self._parser_sha256 = compute_verifier_sha256()
            self._git_commit = get_git_commit()
        else:
            if manifest_path is not None:
                mpath = Path(manifest_path)
            else:
                cfg_mpath = Path(cfg.gate0a.freeze_manifest_path)
                mpath = cfg_mpath if cfg_mpath.is_file() else default_freeze_manifest_path()
            manifest_info = verify_freeze_manifest(mpath)
            self._freeze_verified = True
            self._parser_sha256 = str(manifest_info["sha256"])
            self._git_commit = str(manifest_info.get("git_commit") or get_git_commit())

        self._run_id = uuid.uuid4().hex
        self._boot_id = _get_os_boot_id()
        self._config_sha256 = _compute_config_sha256(cfg)

        self._emitted_market_cids: dict[str, str] = {}
        self._emitted_pair_def_sigs: dict[str, str] = {}
        self._writer = DailyRotatingWriter(
            out_dir,
            compress=compress,
            on_rotate=self._on_daily_rotate,
        )
        self._session_started = False
        self._clock_skew_s: float | None = None
        self._books: dict[str, LiveOrderBookState] = {}
        self._pairs: dict[str, LadderPair] = {}
        # Persistent baseline initialized ONLY on first discovery (immutable rules_hash_a/b & quarantine latch)
        self._tracked_baseline_meta: dict[str, dict[str, Any]] = {}
        self._quarantined_pairs: set[str] = set()
        self._subscribed_tokens: set[str] = set()
        self._pending_resync_tokens: set[str] = set()
        self._reverify_tokens: set[str] = set()
        self._stop_event = asyncio.Event()
        self._tokens_changed_event = asyncio.Event()
        self._resync_event = asyncio.Event()
        self._reverify_event = asyncio.Event()
        self._ws_epoch: int = 0
        self._last_ws_activity_ms: int = 0
        self._last_pong_mono: float = 0.0
        self._last_ping_rtt_ms: float = 0.0
        self.stats: dict[str, int] = {
            "meta_refreshes": 0,
            "ws_messages": 0,
            "ws_pongs": 0,
            "checksum_ok": 0,
            "checksum_mismatch": 0,
            "checksum_skipped_inflight": 0,
            "metadata_anomalies": 0,
            "settlements_confirmed": 0,
        }

    def _on_daily_rotate(self, _day: str) -> None:
        self._emitted_market_cids.clear()
        self._emitted_pair_def_sigs.clear()

    def _write_event(
        self,
        record_type: str,
        payload: dict[str, Any],
        *,
        ts_ms: int | None = None,
    ) -> None:
        self._ensure_session_started()
        self._writer.write(record_type, payload, ts_ms=ts_ms, ws_epoch=self._ws_epoch)

    def _ensure_session_started(self, *, clock_skew_s: float | None = None) -> None:
        if self._session_started:
            return
        if clock_skew_s is not None:
            self._clock_skew_s = clock_skew_s
        self._session_started = True
        self._writer.write(
            "session_start",
            {
                "run_id": self._run_id,
                "boot_id": self._boot_id,
                "parser_sha256": self._parser_sha256,
                "freeze_verified": self._freeze_verified,
                "git_commit": self._git_commit,
                "config_sha256": self._config_sha256,
                "blueprint_version": self._cfg.blueprint_version,
                "allow_unfrozen_dev": self._allow_unfrozen_dev,
                "clock_skew_s": self._clock_skew_s,
            },
            ws_epoch=self._ws_epoch,
        )

    def close(self) -> None:
        self._writer.close()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _emit_anomaly(
        self,
        *,
        pair_id: str,
        quarantine: bool,
        stop_new_entries: bool,
        reasons: list[str],
    ) -> None:
        self.stats["metadata_anomalies"] += 1
        if quarantine:
            self._quarantined_pairs.add(pair_id)
            base = self._tracked_baseline_meta.get(pair_id)
            if base is not None:
                base["quarantined"] = True
        self._write_event(
            "metadata_anomaly",
            {
                "pair_id": pair_id,
                "quarantine": bool(quarantine),
                "stop_new_entries": bool(stop_new_entries or quarantine),
                "reasons": list(reasons),
            },
        )

    async def _poll_tracked_pair_settlements(
        self,
        client: PolymarketReadOnlyClient,
        missing_unsettled: list[dict[str, Any]],
    ) -> None:
        """Poll Gamma /markets, CLOB /markets/{cid}, and optional Polygon CTF for closed/missing tracked pairs."""
        if not missing_unsettled:
            return

        cids: list[str] = []
        for base in missing_unsettled:
            cids.append(base["condition_id_a"])
            cids.append(base["condition_id_b"])

        gamma_by_cid: dict[str, dict[str, Any]] = {}
        if hasattr(client, "get_gamma_markets_by_condition_ids"):
            try:
                g_markets = await client.get_gamma_markets_by_condition_ids(cids)
                for gm in g_markets:
                    cid = str(gm.get("conditionId") or gm.get("condition_id") or "").strip().lower()
                    if cid:
                        gamma_by_cid[cid] = gm
            except Exception:
                pass

        clob_by_cid: dict[str, dict[str, Any]] = {}
        if hasattr(client, "verify_clob_market_structure"):
            for cid in sorted(set(cids)):
                try:
                    clob_by_cid[cid.lower()] = await client.verify_clob_market_structure(cid)
                except Exception:
                    pass

        ctf_by_cid: dict[str, dict[str, Any]] = {}
        rpc_urls = getattr(self._cfg.endpoints, "polygon_rpc_urls", ()) or ()
        if rpc_urls and hasattr(client, "get_ctf_onchain_state"):
            rpc_url = rpc_urls[0]
            for cid in sorted(set(cids)):
                try:
                    ctf_by_cid[cid.lower()] = await client.get_ctf_onchain_state(
                        cid,
                        rpc_url,
                        ctf_address=self._cfg.chain.ctf_address,
                    )
                except Exception:
                    pass

        for base in missing_unsettled:
            pid = base["pair_id"]
            cid_a = base["condition_id_a"].lower()
            cid_b = base["condition_id_b"].lower()
            gm_a = gamma_by_cid.get(cid_a)
            gm_b = gamma_by_cid.get(cid_b)
            cm_a = clob_by_cid.get(cid_a)
            cm_b = clob_by_cid.get(cid_b)
            ct_a = ctf_by_cid.get(cid_a)
            ct_b = ctf_by_cid.get(cid_b)

            if gm_a is None and gm_b is None and cm_a is None and cm_b is None and ct_a is None and ct_b is None:
                continue

            oa, closed_a, is_50_a, src_a = _resolve_leg_settlement(
                gamma_m=gm_a,
                clob_m=cm_a,
                ctf_m=ct_a,
                yes_token_id=base["yes_token_a"],
                no_token_id=base["no_token_a"],
            )
            ob, closed_b, is_50_b, src_b = _resolve_leg_settlement(
                gamma_m=gm_b,
                clob_m=cm_b,
                ctf_m=ct_b,
                yes_token_id=base["yes_token_b"],
                no_token_id=base["no_token_b"],
            )
            verified_source = src_a if src_a == src_b else f"{src_a}|{src_b}"

            payout_per_share: Decimal | None = None
            if oa.yes_payout is not None and ob.yes_payout is not None:
                payout_per_share = Decimal("1") - oa.yes_payout + ob.yes_payout

            self._write_event(
                "tracked_pair_settlement",
                {
                    "pair_id": pid,
                    "condition_id_a": cid_a,
                    "condition_id_b": cid_b,
                    "oracle_status_a": oa.status.value,
                    "oracle_status_b": ob.status.value,
                    "yes_payout_a": str(oa.yes_payout) if oa.yes_payout is not None else None,
                    "yes_payout_b": str(ob.yes_payout) if ob.yes_payout is not None else None,
                    "closed_a": closed_a,
                    "closed_b": closed_b,
                    "is_50_50_a": is_50_a,
                    "is_50_50_b": is_50_b,
                    "payout_per_share": str(payout_per_share) if payout_per_share is not None else None,
                    "verified_source": verified_source,
                },
            )

            anomaly_reasons: list[str] = []
            if oa.status == OracleStatus.DISPUTED:
                anomaly_reasons.append("settlement_oracle_a_disputed")
            if ob.status == OracleStatus.DISPUTED:
                anomaly_reasons.append("settlement_oracle_b_disputed")
            if oa.yes_payout is not None and ob.yes_payout is not None and oa.yes_payout > ob.yes_payout:
                anomaly_reasons.append("settlement_payout_mismatch_a_gt_b")
            a_prop_or_res = oa.yes_payout if oa.yes_payout is not None else oa.proposed_yes_payout
            if (
                oa.status in (OracleStatus.PROPOSED, OracleStatus.RESOLVED)
                and a_prop_or_res is not None
                and a_prop_or_res >= Decimal("0.5")
                and ob.status == OracleStatus.UNRESOLVED
            ):
                anomaly_reasons.append("settlement_oracle_a_ahead_of_b")

            if anomaly_reasons:
                self._emit_anomaly(
                    pair_id=pid,
                    quarantine=True,
                    stop_new_entries=True,
                    reasons=anomaly_reasons,
                )

            if (
                oa.status == OracleStatus.RESOLVED
                and ob.status == OracleStatus.RESOLVED
                and oa.yes_payout is not None
                and ob.yes_payout is not None
            ):
                assert payout_per_share is not None
                self._write_event(
                    "settlement_confirmed",
                    {
                        "pair_id": pid,
                        "condition_id_a": cid_a,
                        "condition_id_b": cid_b,
                        "a_s": str(oa.yes_payout),
                        "b_s": str(ob.yes_payout),
                        "payout_per_share": str(payout_per_share),
                        "verified_source": verified_source,
                    },
                )
                base["settled_terminal"] = True
                self.stats["settlements_confirmed"] += 1

    async def _refresh_metadata_once(self, client: PolymarketReadOnlyClient) -> None:
        self._ensure_session_started()

        # 1. Geoblock 60s check (§7.1) — stamp ts_ms at write time, keep request_start_ts_ms in payload, redact IP
        geo_req_start_ms = int(time.time() * 1000)
        try:
            geo = await client.get_geoblock()
            self._write_event(
                "geoblock",
                _redact_geoblock_payload(geo, request_start_ts_ms=geo_req_start_ms),
            )
        except Exception as exc:
            self._write_event(
                "geoblock_error",
                {"error": str(exc), "request_start_ts_ms": geo_req_start_ms},
            )

        # 2. Discover active Stage 1 + Stage 2 ladder pairs
        meta_req_start_ms = int(time.time() * 1000)
        raw_events = await client.fetch_gamma_events(
            active=True,
            closed=False,
            tag_slug=self._tag_slug,
            order="volume24hr",
            ascending=False,
            max_events=self._max_events,
        )
        s1 = filter_gamma_events_stage1(raw_events, chain_cfg=self._cfg.chain, mode="live")
        s2 = discover_ladder_pairs(
            s1.accepted,
            adjacent_only=self._adjacent_only,
            allow_market_creation_window=True,
        )

        # Index raw markets and Stage-1 markets by condition_id so disappearing pairs are still audited
        s1_by_cid: dict[str, BinaryMarket] = {
            m.uid.condition_id.lower(): m for m in s1.accepted
        }
        raw_by_cid: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        for ev in raw_events:
            for rm in ev.get("markets") or []:
                cid = str(rm.get("conditionId") or "").strip().lower()
                if cid and cid not in raw_by_cid:
                    raw_by_cid[cid] = (ev, rm)

        # R2-M3: Pin currently-subscribed active Stage-2 pairs first, then sort remaining by pair_id
        sorted_pairs = sorted(s2.pairs, key=lambda p: p.pair_id)
        pinned_pairs = [
            p
            for p in sorted_pairs
            if p.leg1_token_id in self._subscribed_tokens and p.leg2_token_id in self._subscribed_tokens
        ]
        new_candidates = [
            p
            for p in sorted_pairs
            if not (p.leg1_token_id in self._subscribed_tokens and p.leg2_token_id in self._subscribed_tokens)
        ]
        ordered_pairs = pinned_pairs + new_candidates
        active_s2_by_id: dict[str, LadderPair] = {p.pair_id: p for p in sorted_pairs}

        new_pairs: dict[str, LadderPair] = {}
        seen_tok: set[str] = set()

        for pair in ordered_pairs:
            t1, t2 = pair.leg1_token_id, pair.leg2_token_id
            if len(seen_tok) + (t1 not in seen_tok) + (t2 not in seen_tok) > self._max_tokens:
                continue
            seen_tok.add(t1)
            seen_tok.add(t2)
            new_pairs[pair.pair_id] = pair

            pe_a = compute_market_params_epoch(pair.market_a.params)
            pe_b = compute_market_params_epoch(pair.market_b.params)
            base = self._tracked_baseline_meta.get(pair.pair_id)
            if base is None:
                # Initialize immutable baseline on FIRST discovery
                self._tracked_baseline_meta[pair.pair_id] = {
                    "pair_id": pair.pair_id,
                    "condition_id_a": pair.market_a.uid.condition_id.lower(),
                    "condition_id_b": pair.market_b.uid.condition_id.lower(),
                    "rules_hash_a": pair.rules_hash_a,
                    "rules_hash_b": pair.rules_hash_b,
                    "oracle_source_a": pair.parsed_a.oracle_source,
                    "oracle_source_b": pair.parsed_b.oracle_source,
                    "ancillary_a": pair.market_a.oracle_state.ancillary_data_hash,
                    "ancillary_b": pair.market_b.oracle_state.ancillary_data_hash,
                    "params_epoch_a": pe_a,
                    "params_epoch_b": pe_b,
                    "yes_token_a": pair.market_a.uid.yes_token_id,
                    "no_token_a": pair.market_a.uid.no_token_id,
                    "yes_token_b": pair.market_b.uid.yes_token_id,
                    "no_token_b": pair.market_b.uid.no_token_id,
                    "end_date_iso_a": pair.market_a.end_date_iso,
                    "end_date_iso_b": pair.market_b.end_date_iso,
                    "quarantined": False,
                    "settled_terminal": False,
                }
                init_verdict = evaluate_pair_metadata_transition(
                    prev_rules_hash_a=pair.rules_hash_a,
                    prev_rules_hash_b=pair.rules_hash_b,
                    curr_rules_hash_a=pair.rules_hash_a,
                    curr_rules_hash_b=pair.rules_hash_b,
                    prev_params_epoch_a=pe_a,
                    prev_params_epoch_b=pe_b,
                    curr_params_epoch_a=pe_a,
                    curr_params_epoch_b=pe_b,
                    oracle_a=pair.market_a.oracle_state,
                    oracle_b=pair.market_b.oracle_state,
                    prev_ancillary_a=pair.market_a.oracle_state.ancillary_data_hash,
                    prev_ancillary_b=pair.market_b.oracle_state.ancillary_data_hash,
                )
                if init_verdict.quarantine or init_verdict.stop_new_entries:
                    reasons_init = list(init_verdict.reasons)
                    if (
                        pair.market_a.oracle_state.status == OracleStatus.DISPUTED
                        or pair.market_b.oracle_state.status == OracleStatus.DISPUTED
                    ) and "initial_oracle_disputed" not in reasons_init:
                        reasons_init.insert(0, "initial_oracle_disputed")
                    self._emit_anomaly(
                        pair_id=pair.pair_id,
                        quarantine=init_verdict.quarantine,
                        stop_new_entries=True,
                        reasons=reasons_init or ["initial_oracle_anomaly"],
                    )
            else:
                verdict = evaluate_pair_metadata_transition(
                    prev_rules_hash_a=base["rules_hash_a"],
                    prev_rules_hash_b=base["rules_hash_b"],
                    curr_rules_hash_a=pair.rules_hash_a,
                    curr_rules_hash_b=pair.rules_hash_b,
                    prev_params_epoch_a=base["params_epoch_a"],
                    prev_params_epoch_b=base["params_epoch_b"],
                    curr_params_epoch_a=pe_a,
                    curr_params_epoch_b=pe_b,
                    oracle_a=pair.market_a.oracle_state,
                    oracle_b=pair.market_b.oracle_state,
                    prev_ancillary_a=base["ancillary_a"],
                    prev_ancillary_b=base["ancillary_b"],
                )
                latched_quarantine = bool(base["quarantined"] or verdict.quarantine)
                if latched_quarantine or verdict.stop_new_entries:
                    reasons = list(verdict.reasons)
                    if base["quarantined"] and "quarantine_latched" not in reasons and not verdict.quarantine:
                        reasons.append("quarantine_latched")
                    self._emit_anomaly(
                        pair_id=pair.pair_id,
                        quarantine=latched_quarantine,
                        stop_new_entries=True,
                        reasons=reasons,
                    )
                base["params_epoch_a"] = pe_a
                base["params_epoch_b"] = pe_b
                curr_anc_a = pair.market_a.oracle_state.ancillary_data_hash
                curr_anc_b = pair.market_b.oracle_state.ancillary_data_hash
                if not base["ancillary_a"] and curr_anc_a:
                    base["ancillary_a"] = curr_anc_a
                if not base["ancillary_b"] and curr_anc_b:
                    base["ancillary_b"] = curr_anc_b

        # Audit ALL previously tracked pairs that disappeared from Stage 2 (Codex H13 / Claude M-8 / R2-B2)
        missing_unsettled_for_settlement: list[dict[str, Any]] = []
        for pid, base in list(self._tracked_baseline_meta.items()):
            if pid in active_s2_by_id:
                continue
            cid_a = base["condition_id_a"]
            cid_b = base["condition_id_b"]
            m_a = s1_by_cid.get(cid_a)
            m_b = s1_by_cid.get(cid_b)
            raw_a = raw_by_cid.get(cid_a)
            raw_b = raw_by_cid.get(cid_b)

            if not base.get("settled_terminal"):
                if raw_a is None or raw_b is None or (
                    bool(_parse_strict_bool(raw_a[1].get("closed"), default=False))
                    or bool(_parse_strict_bool(raw_b[1].get("closed"), default=False))
                ):
                    missing_unsettled_for_settlement.append(base)

            if raw_a is None and raw_b is None:
                if not base.get("settled_terminal"):
                    self._emit_anomaly(
                        pair_id=pid,
                        quarantine=bool(base["quarantined"]),
                        stop_new_entries=True,
                        reasons=["pair_missing_from_gamma_scan"],
                    )
                continue

            reasons: list[str] = []
            quarantine = bool(base["quarantined"])
            stop_entries = True

            if m_a is not None:
                curr_rh_a = compute_rules_hash(
                    question=m_a.question,
                    description_norm=normalize_rules_text(m_a.description),
                    extracted_oracle_source=base["oracle_source_a"],
                    end_date_iso=m_a.end_date_iso,
                    condition_id=m_a.uid.condition_id,
                    yes_token_id=m_a.uid.yes_token_id,
                    no_token_id=m_a.uid.no_token_id,
                    neg_risk=m_a.neg_risk,
                )
                curr_pe_a = compute_market_params_epoch(m_a.params)
                oa = m_a.oracle_state
                nr_a = m_a.neg_risk
            elif raw_a is not None:
                curr_rh_a, curr_pe_a, oa, nr_a, _ = _inspect_raw_market_for_tracked(
                    raw_a[0],
                    raw_a[1],
                    oracle_source=base["oracle_source_a"],
                    fallback_yes_token=base["yes_token_a"],
                    fallback_no_token=base["no_token_a"],
                    fallback_end_iso=base["end_date_iso_a"],
                )
            else:
                curr_rh_a = base["rules_hash_a"]
                curr_pe_a = base["params_epoch_a"]
                oa = OracleState(status=OracleStatus.UNRESOLVED)
                nr_a = False
                reasons.append("leg_a_missing_from_gamma")

            if m_b is not None:
                curr_rh_b = compute_rules_hash(
                    question=m_b.question,
                    description_norm=normalize_rules_text(m_b.description),
                    extracted_oracle_source=base["oracle_source_b"],
                    end_date_iso=m_b.end_date_iso,
                    condition_id=m_b.uid.condition_id,
                    yes_token_id=m_b.uid.yes_token_id,
                    no_token_id=m_b.uid.no_token_id,
                    neg_risk=m_b.neg_risk,
                )
                curr_pe_b = compute_market_params_epoch(m_b.params)
                ob = m_b.oracle_state
                nr_b = m_b.neg_risk
            elif raw_b is not None:
                curr_rh_b, curr_pe_b, ob, nr_b, _ = _inspect_raw_market_for_tracked(
                    raw_b[0],
                    raw_b[1],
                    oracle_source=base["oracle_source_b"],
                    fallback_yes_token=base["yes_token_b"],
                    fallback_no_token=base["no_token_b"],
                    fallback_end_iso=base["end_date_iso_b"],
                )
            else:
                curr_rh_b = base["rules_hash_b"]
                curr_pe_b = base["params_epoch_b"]
                ob = OracleState(status=OracleStatus.UNRESOLVED)
                nr_b = False
                reasons.append("leg_b_missing_from_gamma")

            verdict = evaluate_pair_metadata_transition(
                prev_rules_hash_a=base["rules_hash_a"],
                prev_rules_hash_b=base["rules_hash_b"],
                curr_rules_hash_a=curr_rh_a,
                curr_rules_hash_b=curr_rh_b,
                prev_params_epoch_a=base["params_epoch_a"],
                prev_params_epoch_b=base["params_epoch_b"],
                curr_params_epoch_a=curr_pe_a,
                curr_params_epoch_b=curr_pe_b,
                oracle_a=oa,
                oracle_b=ob,
                prev_ancillary_a=base["ancillary_a"],
                prev_ancillary_b=base["ancillary_b"],
            )
            reasons.extend(verdict.reasons)
            if nr_a or nr_b:
                quarantine = True
                reasons.append("market_became_neg_risk")
            if verdict.quarantine:
                quarantine = True
            if not quarantine and not (
                oa.status == OracleStatus.RESOLVED or ob.status == OracleStatus.RESOLVED
            ):
                quarantine = True
                reasons.append("dropped_from_stage2_verified_pairs")
            if not base["ancillary_a"] and oa.ancillary_data_hash:
                base["ancillary_a"] = oa.ancillary_data_hash
            if not base["ancillary_b"] and ob.ancillary_data_hash:
                base["ancillary_b"] = ob.ancillary_data_hash

            self._emit_anomaly(
                pair_id=pid,
                quarantine=quarantine,
                stop_new_entries=stop_entries,
                reasons=list(dict.fromkeys(reasons)) or ["dropped_from_stage2_verified_pairs"],
            )

        # R2-B2: Poll post-close / missing tracked pairs for final settlement & dispute resolution
        if missing_unsettled_for_settlement:
            await self._poll_tracked_pair_settlements(client, missing_unsettled_for_settlement)

        self._pairs = new_pairs
        for tok in seen_tok:
            self._books.setdefault(tok, LiveOrderBookState(tok))

        verified_at_ms = int(time.time() * 1000)
        self._writer._rotate_if_needed(verified_at_ms)

        market_defs_to_emit: list[dict[str, Any]] = []
        pair_defs_to_emit: list[dict[str, Any]] = []
        oracle_states: dict[str, dict[str, Any]] = {}

        for pair in new_pairs.values():
            for m in (pair.market_a, pair.market_b):
                cid_lower = m.uid.condition_id.lower()
                m_def = serialize_market_def(m)
                m_sig = json.dumps(m_def, sort_keys=True, separators=(",", ":"))
                if self._emitted_market_cids.get(cid_lower) != m_sig:
                    self._emitted_market_cids[cid_lower] = m_sig
                    market_defs_to_emit.append(m_def)

            p_def = serialize_compact_pair_def(pair)
            sig = json.dumps(p_def, sort_keys=True, separators=(",", ":"))
            if self._emitted_pair_def_sigs.get(pair.pair_id) != sig:
                self._emitted_pair_def_sigs[pair.pair_id] = sig
                pair_defs_to_emit.append(p_def)

            oa = pair.market_a.oracle_state
            ob = pair.market_b.oracle_state
            if (
                oa.status.value != "UNRESOLVED"
                or ob.status.value != "UNRESOLVED"
                or oa.yes_payout is not None
                or ob.yes_payout is not None
                or oa.proposed_yes_payout is not None
                or ob.proposed_yes_payout is not None
                or oa.proposal_unverified
                or ob.proposal_unverified
            ):
                oracle_states[pair.pair_id] = {
                    "oracle_status_a": oa.status.value,
                    "oracle_status_b": ob.status.value,
                    "yes_payout_a": str(oa.yes_payout) if oa.yes_payout is not None else None,
                    "yes_payout_b": str(ob.yes_payout) if ob.yes_payout is not None else None,
                    "proposed_yes_payout_a": str(oa.proposed_yes_payout) if oa.proposed_yes_payout is not None else None,
                    "proposed_yes_payout_b": str(ob.proposed_yes_payout) if ob.proposed_yes_payout is not None else None,
                    "proposal_unverified_a": bool(oa.proposal_unverified),
                    "proposal_unverified_b": bool(ob.proposal_unverified),
                    "raw_outcome_prices_a": list(oa.raw_outcome_prices),
                    "raw_outcome_prices_b": list(ob.raw_outcome_prices),
                }

        self._write_event(
            "meta_snapshot",
            {
                "schema_version": 2,
                "request_start_ts_ms": meta_req_start_ms,
                "verified_at_ts_ms": verified_at_ms,
                "parser_sha256": self._parser_sha256,
                "active_pairs_count": len(new_pairs),
                "subscribed_tokens_count": len(seen_tok),
                "quarantined_pairs": sorted(self._quarantined_pairs),
                "market_defs": market_defs_to_emit,
                "pair_defs": pair_defs_to_emit,
                "active_pair_ids": sorted(new_pairs.keys()),
                "oracle_states": oracle_states,
            },
            ts_ms=verified_at_ms,
        )
        self.stats["meta_refreshes"] += 1

        if seen_tok != self._subscribed_tokens:
            self._subscribed_tokens = seen_tok
            self._tokens_changed_event.set()

    def _emit_checksum_skipped(
        self,
        tok: str,
        *,
        top_n: int,
        now_ms: int,
        req_start_ms: int | None = None,
        seq_before: int | None = None,
        seq_after: int | None = None,
        ws_epoch_before: int | None = None,
        ws_epoch_after: int | None = None,
        book_replaced: bool | None = None,
    ) -> None:
        self.stats["checksum_skipped_inflight"] += 1
        payload: dict[str, Any] = {
            "asset_id": tok,
            "matched": None,
            "status": "skipped_inflight_delta",
            "top_n": top_n,
        }
        if seq_before is not None:
            payload["seq_before"] = seq_before
        if seq_after is not None:
            payload["seq_after"] = seq_after
        if ws_epoch_before is not None:
            payload["ws_epoch_before"] = ws_epoch_before
        if ws_epoch_after is not None:
            payload["ws_epoch_after"] = ws_epoch_after
        if book_replaced is not None:
            payload["book_replaced"] = book_replaced
        if req_start_ms is not None:
            payload["request_start_ts_ms"] = req_start_ms
        self._write_event("checksum_result", payload, ts_ms=now_ms)

    def _emit_checksum_matched(
        self,
        tok: str,
        book_obj: LiveOrderBookState,
        *,
        top_n: int,
        req_start_ms: int,
        now_ms: int,
    ) -> None:
        self.stats["checksum_ok"] += 1
        book_obj.last_ok_ts_ms = now_ms
        if book_obj.tainted:
            book_obj.tainted = False
            book_obj.frozen_for_resync = False
            self._write_event(
                "book_taint",
                {"asset_id": tok, "tainted": False, "reason": "checksum_matched"},
                ts_ms=now_ms,
            )
        self._write_event(
            "checksum_result",
            {
                "asset_id": tok,
                "matched": True,
                "status": "matched",
                "top_n": top_n,
                "request_start_ts_ms": req_start_ms,
            },
            ts_ms=now_ms,
        )

    def _emit_checksum_mismatch(
        self,
        tok: str,
        book_obj: LiveOrderBookState,
        *,
        top_n: int,
        req_start_ms: int,
        now_ms: int,
    ) -> None:
        # Confirmed mismatch with zero intervening WS updates -> taint & freeze, NEVER overwrite with stale REST!
        self.stats["checksum_mismatch"] += 1
        from_ts = book_obj.last_ok_ts_ms or book_obj.last_ts_ms
        if not book_obj.tainted:
            book_obj.tainted = True
            self._write_event(
                "book_taint",
                {
                    "asset_id": tok,
                    "tainted": True,
                    "from_ts_ms": from_ts,
                    "reason": "checksum_mismatch",
                },
                ts_ms=now_ms,
            )
        book_obj.frozen_for_resync = True
        self._pending_resync_tokens.add(tok)
        self._resync_event.set()
        self._write_event(
            "checksum_result",
            {
                "asset_id": tok,
                "matched": False,
                "status": "mismatch",
                "top_n": top_n,
                "from_ts_ms": from_ts,
                "request_start_ts_ms": req_start_ms,
            },
            ts_ms=now_ms,
        )

    async def _verify_token_checksum(
        self,
        client: PolymarketReadOnlyClient,
        tok: str,
        top_n: int,
    ) -> str:
        """Verify a single token's L2 book against REST /book with a strict delta_seq & book-identity barrier."""
        for attempt in range(2):
            book_obj_before = self._books.get(tok)
            if book_obj_before is None or book_obj_before.last_ts_ms == 0:
                if attempt > 0:
                    self._emit_checksum_skipped(
                        tok,
                        top_n=top_n,
                        now_ms=int(time.time() * 1000),
                        book_replaced=True,
                    )
                    return "skipped_inflight_delta"
                return "skipped_uninitialized"

            ws_epoch_before = self._ws_epoch
            seq_before = book_obj_before.delta_seq
            local_sig_before = book_obj_before.snapshot(top_n=top_n).top_n_signature(top_n)
            req_start_ms = int(time.time() * 1000)
            rest_snap = await client.get_book(tok)
            now_ms = int(time.time() * 1000)

            book_obj_after = self._books.get(tok)
            ws_epoch_after = self._ws_epoch
            seq_after = book_obj_before.delta_seq

            # CX-8 (POC #69): Never compare/match if the book object or ws_epoch changed mid-flight.
            if book_obj_after is not book_obj_before or ws_epoch_after != ws_epoch_before:
                self._emit_checksum_skipped(
                    tok,
                    top_n=top_n,
                    now_ms=now_ms,
                    req_start_ms=req_start_ms,
                    seq_before=seq_before,
                    seq_after=seq_after,
                    ws_epoch_before=ws_epoch_before,
                    ws_epoch_after=ws_epoch_after,
                    book_replaced=book_obj_after is not book_obj_before,
                )
                return "skipped_inflight_delta"

            if seq_after != seq_before:
                if attempt == 0:
                    continue
                self._emit_checksum_skipped(
                    tok,
                    top_n=top_n,
                    now_ms=now_ms,
                    req_start_ms=req_start_ms,
                    seq_before=seq_before,
                    seq_after=seq_after,
                )
                return "skipped_inflight_delta"

            rest_sig = rest_snap.top_n_signature(top_n)
            if local_sig_before == rest_sig:
                self._emit_checksum_matched(
                    tok,
                    book_obj_before,
                    top_n=top_n,
                    req_start_ms=req_start_ms,
                    now_ms=now_ms,
                )
                return "matched"

            self._emit_checksum_mismatch(
                tok,
                book_obj_before,
                top_n=top_n,
                req_start_ms=req_start_ms,
                now_ms=now_ms,
            )
            return "mismatch"
        return "skipped_inflight_delta"

    async def _verify_chunk_checksum(
        self,
        client: PolymarketReadOnlyClient,
        chunk: list[str],
        top_n: int,
    ) -> None:
        """Verify a chunk of tokens against POST /books with per-token barrier and 1 retry."""
        pending = list(chunk)
        for attempt in range(2):
            if not pending or self._stop_event.is_set():
                return
            captured: list[tuple[str, LiveOrderBookState, int, int, Any]] = []
            for tok in pending:
                book_obj_before = self._books.get(tok)
                if book_obj_before is None or book_obj_before.last_ts_ms == 0:
                    if attempt > 0:
                        self._emit_checksum_skipped(
                            tok,
                            top_n=top_n,
                            now_ms=int(time.time() * 1000),
                            book_replaced=True,
                        )
                    continue
                captured.append(
                    (
                        tok,
                        book_obj_before,
                        self._ws_epoch,
                        book_obj_before.delta_seq,
                        book_obj_before.snapshot(top_n=top_n).top_n_signature(top_n),
                    )
                )
            if not captured:
                return

            batch_tokens = [item[0] for item in captured]
            req_start_ms = int(time.time() * 1000)
            try:
                rest_books = await client.get_books_batch(batch_tokens)
            except Exception as exc:
                for tok in batch_tokens:
                    self._write_event("checksum_error", {"asset_id": tok, "error": str(exc)})
                return
            now_ms = int(time.time() * 1000)

            retry_tokens: list[str] = []
            for tok, book_obj_before, ws_epoch_before, seq_before, local_sig_before in captured:
                book_obj_after = self._books.get(tok)
                ws_epoch_after = self._ws_epoch
                seq_after = book_obj_before.delta_seq

                if book_obj_after is not book_obj_before or ws_epoch_after != ws_epoch_before:
                    self._emit_checksum_skipped(
                        tok,
                        top_n=top_n,
                        now_ms=now_ms,
                        req_start_ms=req_start_ms,
                        seq_before=seq_before,
                        seq_after=seq_after,
                        ws_epoch_before=ws_epoch_before,
                        ws_epoch_after=ws_epoch_after,
                        book_replaced=book_obj_after is not book_obj_before,
                    )
                    continue

                if seq_after != seq_before:
                    if attempt == 0:
                        retry_tokens.append(tok)
                    else:
                        self._emit_checksum_skipped(
                            tok,
                            top_n=top_n,
                            now_ms=now_ms,
                            req_start_ms=req_start_ms,
                            seq_before=seq_before,
                            seq_after=seq_after,
                        )
                    continue

                rest_snap = rest_books.get(tok)
                if rest_snap is None:
                    self._write_event(
                        "checksum_error",
                        {"asset_id": tok, "error": "missing_from_batch_books_404"},
                        ts_ms=now_ms,
                    )
                    continue

                rest_sig = rest_snap.top_n_signature(top_n)
                if local_sig_before == rest_sig:
                    self._emit_checksum_matched(
                        tok,
                        book_obj_before,
                        top_n=top_n,
                        req_start_ms=req_start_ms,
                        now_ms=now_ms,
                    )
                elif attempt == 0:
                    retry_tokens.append(tok)
                else:
                    self._emit_checksum_mismatch(
                        tok,
                        book_obj_before,
                        top_n=top_n,
                        req_start_ms=req_start_ms,
                        now_ms=now_ms,
                    )
            pending = retry_tokens

    async def _run_checksum_batch(
        self,
        client: PolymarketReadOnlyClient,
        tokens: list[str],
        top_n: int,
    ) -> None:
        if not hasattr(client, "get_books_batch"):
            sem = asyncio.Semaphore(10)

            async def _worker(tok: str) -> None:
                if self._stop_event.is_set():
                    return
                async with sem:
                    try:
                        await self._verify_token_checksum(client, tok, top_n)
                    except Exception as exc:
                        self._write_event("checksum_error", {"asset_id": tok, "error": str(exc)})

            await asyncio.gather(*(_worker(tok) for tok in tokens), return_exceptions=True)
            return

        init_tokens = [
            tok
            for tok in tokens
            if (bk := self._books.get(tok)) is not None and bk.last_ts_ms != 0
        ]
        for idx in range(0, len(init_tokens), 50):
            if self._stop_event.is_set():
                break
            if idx > 0:
                await asyncio.sleep(0.1)
            chunk = init_tokens[idx : idx + 50]
            await self._verify_chunk_checksum(client, chunk, top_n)

    async def _rest_checksum_loop(self, client: PolymarketReadOnlyClient) -> None:
        """§4.1 60s REST /book Top-5 bounded-concurrency checksum loop with fixed deadline (R2-H4)."""
        interval = float(self._cfg.pricing.rest_checksum_interval_s)
        top_n = self._cfg.pricing.rest_checksum_top_n
        next_full_sweep_mono = time.monotonic() + interval
        while not self._stop_event.is_set():
            wait_s = max(0.0, next_full_sweep_mono - time.monotonic())
            stop_task = asyncio.create_task(self._stop_event.wait())
            reverify_task = asyncio.create_task(self._reverify_event.wait())
            try:
                done, pending = await asyncio.wait(
                    {stop_task, reverify_task},
                    timeout=wait_s,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                if self._stop_event.is_set():
                    break
                if reverify_task in done and self._reverify_tokens:
                    self._reverify_event.clear()
                    reverify_list = sorted(self._reverify_tokens)
                    self._reverify_tokens.clear()
                    await self._run_checksum_batch(client, reverify_list, top_n)
            except asyncio.CancelledError:
                stop_task.cancel()
                reverify_task.cancel()
                raise

            if time.monotonic() >= next_full_sweep_mono and not self._stop_event.is_set():
                tokens = sorted(self._subscribed_tokens)
                if tokens:
                    await self._run_checksum_batch(client, tokens, top_n)
                next_full_sweep_mono = time.monotonic() + interval

    async def _meta_refresh_loop(self, client: PolymarketReadOnlyClient) -> None:
        interval = float(self._cfg.pricing.geoblock_refresh_interval_s)
        while not self._stop_event.is_set():
            try:
                await self._refresh_metadata_once(client)
            except Exception as exc:
                self._write_event("meta_refresh_error", {"error": str(exc)})
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass

    def _handle_ws_payload(self, raw_text: str, now_ms: int) -> None:
        self._ensure_session_started()
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            return
        items = parsed if isinstance(parsed, list) else [parsed]
        for msg in items:
            if not isinstance(msg, dict):
                continue
            ev_type = str(msg.get("event_type") or "").lower()
            self.stats["ws_messages"] += 1
            self._last_ws_activity_ms = now_ms

            if ev_type == "book":
                asset_id = str(msg.get("asset_id") or "")
                if not asset_id:
                    continue
                snap = parse_clob_book_payload(asset_id, msg, received_ts_ms=now_ms)
                st = self._books.setdefault(asset_id, LiveOrderBookState(asset_id))
                was_resync = st.frozen_for_resync or st.tainted
                st.apply_snapshot(snap, now_ms, preserve_stability=not was_resync)
                self._write_event(
                    "book_snapshot",
                    {
                        "source": "ws_resync" if was_resync else "ws",
                        **serialize_book_snapshot(
                            st.snapshot(top_n=self._top_n_record),
                            top_n=self._top_n_record,
                        ),
                    },
                    ts_ms=now_ms,
                )
                if was_resync:
                    self._reverify_tokens.add(asset_id)
                    self._reverify_event.set()

            elif ev_type == "price_change":
                changes = msg.get("price_changes") or msg.get("changes") or []
                default_asset = str(msg.get("asset_id") or "")
                msg_hash = str(msg.get("hash") or "")
                recorded_changes: list[dict[str, Any]] = []
                for ch in changes:
                    if not isinstance(ch, dict):
                        continue
                    aid = str(ch.get("asset_id") or default_asset)
                    if not aid:
                        continue
                    price = Decimal(str(ch["price"]))
                    size = Decimal(str(ch["size"]))
                    side = str(ch.get("side") or "")
                    ch_hash = str(ch.get("hash") or msg_hash)
                    st = self._books.setdefault(aid, LiveOrderBookState(aid))
                    st.apply_level_delta(
                        side=side,
                        price=price,
                        size=size,
                        ts_ms=now_ms,
                        new_hash=ch_hash,
                    )
                    recorded_changes.append(
                        {
                            "asset_id": aid,
                            "side": side,
                            "price": str(price),
                            "size": str(size),
                        }
                    )
                if recorded_changes:
                    self._write_event(
                        "book_delta",
                        {
                            "changes": recorded_changes,
                        },
                        ts_ms=now_ms,
                    )

            elif ev_type == "tick_size_change":
                aid = str(msg.get("asset_id") or "")
                new_tick = msg.get("new_tick_size")
                if aid and new_tick is not None:
                    st = self._books.setdefault(aid, LiveOrderBookState(aid))
                    st.tick_size = Decimal(str(new_tick))
                    self._write_event(
                        "tick_size_change",
                        {
                            "asset_id": aid,
                            "new_tick_size": str(new_tick),
                        },
                        ts_ms=now_ms,
                    )

            elif ev_type == "last_trade_price":
                continue

            else:
                # Lossless recording of unrecognized WS events (Codex B02 / R2-B2)
                self._write_event(
                    "ws_other_event",
                    {
                        "raw_event_type": msg.get("event_type"),
                        "ws_epoch": self._ws_epoch,
                        "payload": msg,
                    },
                    ts_ms=now_ms,
                )

    async def _ws_loop(self) -> None:
        ws_url = self._cfg.endpoints.clob_ws_market_url
        ping_interval = 5.0
        while not self._stop_event.is_set():
            if not self._subscribed_tokens:
                try:
                    await asyncio.wait_for(self._tokens_changed_event.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
            self._tokens_changed_event.clear()
            tokens = sorted(self._subscribed_tokens)
            if not tokens:
                continue

            ws_sub_chunk = 100
            try:
                async with websockets.connect(
                    ws_url,
                    ping_interval=None,
                    open_timeout=15.0,
                    max_size=16 * 1024 * 1024,
                ) as ws:
                    conn_ms = int(time.time() * 1000)
                    prev_epoch = self._ws_epoch
                    self._ws_epoch += 1
                    stale_reconnect_toks = sorted(set(self._books) - set(tokens))
                    if stale_reconnect_toks:
                        for tok in stale_reconnect_toks:
                            self._books.pop(tok, None)
                        self._write_event("ws_unsubscribe", {"assets_ids": stale_reconnect_toks}, ts_ms=conn_ms)
                    if prev_epoch >= 1:
                        gap_from = self._last_ws_activity_ms or conn_ms
                        for st in self._books.values():
                            st.reset_stability(conn_ms)
                        self._write_event(
                            "ws_gap",
                            {
                                "ws_epoch": self._ws_epoch,
                                "from_ts_ms": gap_from,
                                "to_ts_ms": conn_ms,
                            },
                            ts_ms=conn_ms,
                        )
                    self._last_ws_activity_ms = conn_ms

                    # Polymarket CLOB WS drops initial `book` snapshots if a single subscribe frame >= 500 tokens;
                    # chunk by 100 so every subscribed token receives its initial L2 snapshot.
                    await ws.send(json.dumps({"assets_ids": tokens[:ws_sub_chunk], "type": "market"}))
                    for idx in range(ws_sub_chunk, len(tokens), ws_sub_chunk):
                        await asyncio.sleep(0.05)
                        await ws.send(
                            json.dumps(
                                {
                                    "assets_ids": tokens[idx : idx + ws_sub_chunk],
                                    "operation": "subscribe",
                                }
                            )
                        )
                    active_ws_tokens = set(tokens)
                    sub_done_ms = int(time.time() * 1000)
                    self._last_ws_activity_ms = sub_done_ms
                    self._write_event(
                        "ws_connected",
                        {"tokens_count": len(tokens), "connect_start_ts_ms": conn_ms},
                        ts_ms=sub_done_ms,
                    )
                    last_ping_sent = 0.0
                    pending_ping_t0: float | None = None
                    max_rtt_s = self._cfg.pricing.ws_ping_max_rtt_ms / 1000.0

                    while not self._stop_event.is_set():
                        # Dynamic subscribe/unsubscribe without dropping the WS connection (Claude H-12 / R2-M3)
                        if self._tokens_changed_event.is_set():
                            self._tokens_changed_event.clear()
                            desired = set(self._subscribed_tokens)
                            removed = sorted(active_ws_tokens - desired)
                            added = sorted(desired - active_ws_tokens)
                            if removed:
                                for tok in removed:
                                    self._books.pop(tok, None)
                                active_ws_tokens -= set(removed)
                                self._write_event("ws_unsubscribe", {"assets_ids": removed})
                                for idx in range(0, len(removed), ws_sub_chunk):
                                    await ws.send(
                                        json.dumps(
                                            {
                                                "assets_ids": removed[idx : idx + ws_sub_chunk],
                                                "operation": "unsubscribe",
                                            }
                                        )
                                    )
                            if added:
                                for idx in range(0, len(added), ws_sub_chunk):
                                    if idx > 0:
                                        await asyncio.sleep(0.05)
                                    await ws.send(
                                        json.dumps(
                                            {
                                                "assets_ids": added[idx : idx + ws_sub_chunk],
                                                "operation": "subscribe",
                                            }
                                        )
                                    )
                                active_ws_tokens |= set(added)
                                self._write_event("ws_subscribe", {"assets_ids": added})

                        if self._resync_event.is_set() or self._pending_resync_tokens:
                            self._resync_event.clear()
                            resync_list = sorted(self._pending_resync_tokens & active_ws_tokens)
                            self._pending_resync_tokens.clear()
                            if resync_list:
                                for idx in range(0, len(resync_list), ws_sub_chunk):
                                    chunk_r = resync_list[idx : idx + ws_sub_chunk]
                                    await ws.send(json.dumps({"assets_ids": chunk_r, "operation": "unsubscribe"}))
                                    await ws.send(json.dumps({"assets_ids": chunk_r, "operation": "subscribe"}))
                                self._write_event("ws_resubscribe", {"assets_ids": resync_list})

                        now_mono = time.monotonic()
                        # Check PONG timeout on EVERY loop iteration (heavy traffic cannot mask missing PONG!)
                        if pending_ping_t0 is not None and (now_mono - pending_ping_t0) > max_rtt_s:
                            self._write_event(
                                "ws_ping_timeout",
                                {"timeout_ms": self._cfg.pricing.ws_ping_max_rtt_ms},
                            )
                            break

                        if pending_ping_t0 is None and (now_mono - last_ping_sent) >= ping_interval:
                            await ws.send("PING")
                            pending_ping_t0 = now_mono
                            last_ping_sent = now_mono

                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        except asyncio.TimeoutError:
                            if pending_ping_t0 is not None and (time.monotonic() - pending_ping_t0) > max_rtt_s:
                                self._write_event(
                                    "ws_ping_timeout",
                                    {"timeout_ms": self._cfg.pricing.ws_ping_max_rtt_ms},
                                )
                                break
                            continue

                        now_ms = int(time.time() * 1000)
                        if raw == "PONG":
                            self._last_ws_activity_ms = now_ms
                            if pending_ping_t0 is not None:
                                rtt_ms = (time.monotonic() - pending_ping_t0) * 1000.0
                                self._last_ping_rtt_ms = rtt_ms
                                self._last_pong_mono = time.monotonic()
                                pending_ping_t0 = None
                                self.stats["ws_pongs"] += 1
                                self._write_event(
                                    "ws_ping",
                                    {
                                        "rtt_ms": round(rtt_ms, 2),
                                        "within_budget": rtt_ms <= self._cfg.pricing.ws_ping_max_rtt_ms,
                                    },
                                    ts_ms=now_ms,
                                )
                        elif isinstance(raw, str):
                            self._handle_ws_payload(raw, now_ms)
            except Exception as exc:
                self._write_event("ws_disconnected", {"error": str(exc)})
                await asyncio.sleep(2.0)

    async def run(self, *, duration_seconds: float = 0.0) -> dict[str, Any]:
        started = time.monotonic()
        try:
            async with PolymarketReadOnlyClient(self._cfg.endpoints) as client:
                clock_skew_s: float | None = None
                try:
                    srv_epoch_s, _ = await client.get_clob_time()
                    clock_skew_s = round(time.time() - float(srv_epoch_s), 3)
                except Exception:
                    clock_skew_s = None
                self._ensure_session_started(clock_skew_s=clock_skew_s)

                await self._refresh_metadata_once(client)
                tasks = [
                    asyncio.create_task(self._meta_refresh_loop(client)),
                    asyncio.create_task(self._ws_loop()),
                    asyncio.create_task(self._rest_checksum_loop(client)),
                ]
                if duration_seconds > 0:
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=duration_seconds)
                    except asyncio.TimeoutError:
                        self._stop_event.set()
                else:
                    await self._stop_event.wait()

                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._writer.close()

        return {
            "run_id": self._run_id,
            "boot_id": self._boot_id,
            "parser_sha256": self._parser_sha256,
            "freeze_verified": self._freeze_verified,
            "clock_skew_s": self._clock_skew_s,
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "events_written": self._writer.events_written,
            "active_pairs_last": len(self._pairs),
            "subscribed_tokens_last": len(self._subscribed_tokens),
            "last_ping_rtt_ms": round(self._last_ping_rtt_ms, 2),
            "stats": dict(self.stats),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gate 0B: Live read-only Polymarket L2 orderbook & metadata recorder (§4.1 & §7.3)"
    )
    parser.add_argument("--config", default=None, help="Path to config/risk_limits.yaml")
    parser.add_argument("--manifest", default=None, help="Path to parser_freeze.json")
    parser.add_argument(
        "--allow-unfrozen-dev",
        action="store_true",
        help="Bypass parser freeze check ONLY during development",
    )
    parser.add_argument("--out-dir", default="data/recordings", help="Output directory for daily-rotated JSONL streams")
    parser.add_argument("--tag-slug", default="crypto", help="Gamma tag_slug filter (empty string for all)")
    parser.add_argument("--max-events", type=int, default=300, help="Max active Gamma events to scan per refresh")
    parser.add_argument("--max-tokens", type=int, default=1500, help="Max unique CLOB token IDs to subscribe")
    parser.add_argument("--duration-seconds", type=float, default=0.0, help="Run duration in seconds (0 = continuous)")
    parser.add_argument("--no-compress", action="store_true", help="Write plain .jsonl instead of .jsonl.gz")
    parser.add_argument("--adjacent-only", action="store_true", help="Subscribe only adjacent strike pairs")
    parser.add_argument(
        "--top-n-record",
        type=int,
        default=None,
        help="Optional L2 depth cap for snapshots (default: None = full lossless book)",
    )
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    tag = args.tag_slug.strip() or None
    recorder = ReadOnlyBookRecorder(
        cfg,
        out_dir=Path(args.out_dir),
        tag_slug=tag,
        max_events=args.max_events,
        max_tokens=args.max_tokens,
        compress=not args.no_compress,
        adjacent_only=args.adjacent_only,
        top_n_record=args.top_n_record,
        manifest_path=args.manifest,
        allow_unfrozen_dev=bool(args.allow_unfrozen_dev),
    )

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    sig_list = [signal.SIGINT, signal.SIGTERM] + ([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])
    for sig in sig_list:
        try:
            loop.add_signal_handler(sig, recorder.request_stop)
        except NotImplementedError:
            pass

    try:
        summary = loop.run_until_complete(recorder.run(duration_seconds=args.duration_seconds))
    finally:
        loop.close()

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
