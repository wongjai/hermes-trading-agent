"""§7.3 Gate 0B — Full-State $2,000 Phase-3 Portfolio Replay Simulator (`gate0b_simulator.py`).

Replays recorded Gate 0B L2 orderbook + metadata streams under complete Phase-3 rules:
  - Initial NAV: $2,000 USDC (config/risk_limits.yaml §5.1)
  - Full §5.1 dynamic caps: max_deployed_frac=0.70, max_intent_cost, max_single_leg_cost,
    max_pair_cost, max_cluster_cost, MAX_IN_FLIGHT=1 (30s confirm_latency_s),
    rolling_24h_loss_halt_usdc, and peak_drawdown_halt_frac
  - Per-(token_id, price) shared Ask depth deduction across overlapping pairs in the same ladder
    (never reset by unrelated Bid updates or identical snapshots)
  - Strict fail-closed §4.1 WS liveness (PING/PONG <= 2000ms within 15s in current ws_epoch),
    geoblock freshness (<= 120s), §3.2 metadata 90s lease, crash-restart `session_start` lease/book
    reset, retroactive `book_taint.from_ts_ms` exclusion, REST checksum 120s lease & `checksum_error`
    handling, `ws_unsubscribe` cleanup, and hot `tick_size_change` updates
  - §3.3 shared relative `SUSPECT_HOLD` circuit breaker using market-only `compute_market_reference_edge`
    and delayed post-trigger `meta_snapshot` verification (`request_start_ts_ms >= trig_ms`)
  - §7.3 Latency competition deduction: rolling p95 RTT + rest_order_latency_ms + 300ms on Leg 1,
    plus extra (p95 RTT + rest_order_latency_ms) on Leg 2, with virtual +300ms/+30s timer wakeups
  - Honest revenue recognition: settles ONLY on observed clean `RESOLVED` / `tracked_pair_settlement` /
    `settlement_confirmed` (zero zombie capital/accrual past maturity); requires `post_24h_trades_executed >= 1`,
    `pending_settlement_past_maturity == 0`, mandatory Gate 0A `GO` + `freeze_verified=True`; exit code 2 on non-GO
"""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import gzip
import heapq
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Iterable

from poly_arb.config import AppConfig, MissPrior, load_config
from poly_arb.models import BookLevel, FeeSchedule, MarketParamsEpoch, OrderBookSnapshot
from poly_arb.phase0.book_recorder import LiveOrderBookState
from poly_arb.pricing import (
    ONE,
    ZERO,
    compute_conservative_nav,
    compute_market_reference_edge,
    compute_min_edge,
    evaluate_ladder_opportunity,
    sweep_bids_for_unwind,
)
from poly_arb.suspect_hold import PairHoldStatus, SuspectHoldTracker


def _parse_iso_ts_ms(iso_str: str) -> int | None:
    if not iso_str:
        return None
    s = iso_str.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.astimezone(timezone.utc).timestamp() * 1000)
    except ValueError:
        return None


def load_recorded_events_with_stats(paths: Iterable[Path]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Load recorded JSONL[.gz] streams gracefully, handling truncated tails and causal ordering."""
    raw_items: list[tuple[int, int, dict[str, Any]]] = []
    truncated_tail_lines = 0
    files_read = 0

    session_idx = 0
    last_run_id: str | None = None
    prev_file_max_seq: int = 0
    orig_idx = 0

    for p in sorted(paths):
        files_read += 1
        file_first_seq: int | None = None
        file_max_seq: int = prev_file_max_seq
        opener = gzip.open if p.suffix == ".gz" else open
        try:
            with opener(p, "rt", encoding="utf-8") as fh:
                while True:
                    try:
                        line = fh.readline()
                    except (EOFError, OSError, gzip.BadGzipFile):
                        truncated_tail_lines += 1
                        break
                    if not line:
                        break
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        rec = json.loads(stripped)
                    except json.JSONDecodeError:
                        truncated_tail_lines += 1
                        continue
                    if not isinstance(rec, dict):
                        continue

                    if rec.get("type") == "session_start":
                        run_id = str((rec.get("data") or {}).get("run_id") or "")
                        if orig_idx > 0 and (not run_id or run_id != last_run_id):
                            session_idx += 1
                        last_run_id = run_id or last_run_id
                        file_first_seq = None
                    elif "seq" in rec:
                        cur_seq = int(rec["seq"])
                        if file_first_seq is None:
                            file_first_seq = cur_seq
                            if orig_idx > 0 and prev_file_max_seq > 0 and cur_seq <= prev_file_max_seq:
                                session_idx += 1
                        file_max_seq = max(file_max_seq, cur_seq)

                    raw_items.append((session_idx, orig_idx, rec))
                    orig_idx += 1
        except (EOFError, OSError, gzip.BadGzipFile):
            truncated_tail_lines += 1
        prev_file_max_seq = max(prev_file_max_seq, file_max_seq)

    all_have_seq = bool(raw_items) and all("seq" in item[2] for item in raw_items)
    if all_have_seq:
        raw_items.sort(
            key=lambda item: (
                item[0],
                int(item[2]["seq"]),
                int(item[2].get("ts_ms", 0)),
                item[1],
            )
        )
    else:
        raw_items.sort(
            key=lambda item: (
                int(item[2].get("ts_ms", 0)),
                int(item[2].get("seq", 0)),
                item[1],
            )
        )

    return [item[2] for item in raw_items], {
        "files_read": files_read,
        "truncated_tail_lines": truncated_tail_lines,
    }


def load_recorded_events(paths: Iterable[Path]) -> list[dict[str, Any]]:
    records, _ = load_recorded_events_with_stats(paths)
    return records


@dataclass(frozen=True)
class _SimPairMeta:
    pair_id: str
    cluster_key: str
    end_date_ms: int
    leg1_token_id: str
    leg2_token_id: str
    leg1_params: MarketParamsEpoch
    leg2_params: MarketParamsEpoch
    rules_hash_a: str
    rules_hash_b: str
    oracle_status_a: str
    oracle_status_b: str
    oracle_clean: bool
    raw_outcome_prices_a: tuple[str, ...] = ()
    raw_outcome_prices_b: tuple[str, ...] = ()


@dataclass
class _OpenPosition:
    pair_id: str
    cluster_key: str
    leg1_token_id: str
    leg2_token_id: str
    entry_ts_ms: int
    maturity_ts_ms: int
    cost_usdc: Decimal
    q_hedged: Decimal
    expected_net_profit_usdc: Decimal
    raw_hedged_edge_usdc: Decimal
    settled: bool = False
    realized_net_profit_usdc: Decimal = ZERO


def _params_from_meta(d: dict[str, Any]) -> MarketParamsEpoch:
    return MarketParamsEpoch(
        minimum_tick_size=Decimal(str(d["minimum_tick_size"])),
        minimum_order_size=Decimal(str(d["minimum_order_size"])),
        fee_rate_bps=int(d.get("fee_rate_bps", 0)),
        fee_schedule=FeeSchedule(
            fees_enabled=bool(d.get("fees_enabled", False)),
            rate=Decimal(str(d.get("fee_rate", "0"))),
            exponent=Decimal(str(d.get("fee_exponent", "1"))),
            taker_only=True,
            fee_rate_bps_fallback=int(d.get("fee_rate_bps", 0)),
        ),
    )


def _is_level_stable(lvl: BookLevel, now_ts_ms: int, min_stability_ms: int) -> bool:
    if min_stability_ms <= 0:
        return True
    if now_ts_ms <= 0 or lvl.first_seen_ts_ms <= 0:
        return False
    return (now_ts_ms - lvl.first_seen_ts_ms) >= min_stability_ms


def _is_level_stable_raw(first_seen_ts_ms: int, now_ts_ms: int, min_stability_ms: int) -> bool:
    if min_stability_ms <= 0:
        return True
    if now_ts_ms <= 0 or first_seen_ts_ms <= 0:
        return False
    return (now_ts_ms - first_seen_ts_ms) >= min_stability_ms


_SEQ_RE = re.compile(r'"seq"\s*:\s*(-?\d+)')
_TS_RE = re.compile(r'"ts_ms"\s*:\s*(-?\d+)')
_TWO = Decimal("2")
_MS_PER_DAY = Decimal("86400000")
_MS_PER_YEAR = Decimal("31536000000")


def _p95_rtt(samples: deque[float], fallback: float) -> float:
    if not samples:
        return fallback
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return ordered[idx]


def _update_taint_state(
    rtype: str,
    ts_ms: int,
    data: dict[str, Any],
    open_taint: dict[str, int],
    intervals: dict[str, list[tuple[int, int | None]]],
) -> None:
    if rtype == "book_taint":
        aid = str(data.get("asset_id") or "")
        if not aid:
            return
        if data.get("tainted"):
            from_ts = int(data["from_ts_ms"]) if data.get("from_ts_ms") is not None else ts_ms
            if aid not in open_taint:
                open_taint[aid] = from_ts
            else:
                open_taint[aid] = min(open_taint[aid], from_ts)
        elif aid in open_taint:
            intervals[aid].append((open_taint.pop(aid), ts_ms))
    elif rtype == "checksum_result":
        aid = str(data.get("asset_id") or "")
        if not aid:
            return
        matched = data.get("matched")
        if matched is False:
            if aid not in open_taint:
                from_ts = int(data["from_ts_ms"]) if data.get("from_ts_ms") is not None else ts_ms
                open_taint[aid] = from_ts
        elif matched is True and aid in open_taint:
            intervals[aid].append((open_taint.pop(aid), ts_ms))


def _build_taint_intervals(records: list[dict[str, Any]]) -> dict[str, list[tuple[int, int | None]]]:
    """Pre-scan retroactive book_taint [from_ts_ms, untaint_ts_ms) intervals per asset (R2-H4)."""
    open_taint: dict[str, int] = {}
    intervals: dict[str, list[tuple[int, int | None]]] = defaultdict(list)

    for rec in records:
        rtype = str(rec.get("type") or "")
        if rtype in ("book_taint", "checksum_result"):
            _update_taint_state(
                rtype,
                int(rec.get("ts_ms", 0)),
                rec.get("data") or {},
                open_taint,
                intervals,
            )

    for aid, start_t in open_taint.items():
        intervals[aid].append((start_t, None))
    return dict(intervals)


def _is_in_taint_interval(
    aid: str,
    eval_ts_ms: int,
    taint_intervals: dict[str, list[tuple[int, int | None]]],
) -> bool:
    for start_t, end_t in taint_intervals.get(aid, ()):
        if start_t <= eval_ts_ms and (end_t is None or eval_ts_ms < end_t):
            return True
    return False


def _build_ask_timeline(
    records: list[dict[str, Any]],
) -> dict[str, tuple[list[int], list[dict[Decimal, Decimal]]]]:
    """Pre-compute per-asset ask depth maps over time for O(log N) latency competition lookahead."""
    states: dict[str, LiveOrderBookState] = {}
    timelines_ts: dict[str, list[int]] = defaultdict(list)
    timelines_asks: dict[str, list[dict[Decimal, Decimal]]] = defaultdict(list)

    for rec in records:
        rtype = rec.get("type")
        ts_ms = int(rec.get("ts_ms", 0))
        data = rec.get("data") or {}
        if rtype == "session_start":
            for aid in sorted(states):
                timelines_ts[aid].append(ts_ms)
                timelines_asks[aid].append({})
            states.clear()
        elif rtype == "ws_unsubscribe":
            for tok in data.get("assets_ids") or []:
                t_str = str(tok)
                if t_str in states:
                    states.pop(t_str, None)
                    timelines_ts[t_str].append(ts_ms)
                    timelines_asks[t_str].append({})
        elif rtype == "book_snapshot":
            aid = str(data.get("asset_id") or "")
            if not aid:
                continue
            st = states.setdefault(aid, LiveOrderBookState(aid))
            bids = tuple(
                BookLevel(Decimal(str(p)), Decimal(str(s)), int(f))
                for p, s, f in (data.get("bids") or [])
            )
            asks = tuple(
                BookLevel(Decimal(str(p)), Decimal(str(s)), int(f))
                for p, s, f in (data.get("asks") or [])
            )
            st.apply_snapshot(
                OrderBookSnapshot(
                    asset_id=aid,
                    bids=bids,
                    asks=asks,
                    timestamp_ms=int(data.get("timestamp_ms") or ts_ms),
                    book_hash=str(data.get("book_hash") or ""),
                ),
                ts_ms,
            )
            timelines_ts[aid].append(ts_ms)
            timelines_asks[aid].append({p: sz for p, (sz, _) in st.asks.items()})
        elif rtype == "book_delta":
            touched_asks: set[str] = set()
            for ch in data.get("changes") or []:
                aid = str(ch.get("asset_id") or "")
                if not aid:
                    continue
                side = str(ch.get("side") or "")
                st = states.setdefault(aid, LiveOrderBookState(aid))
                st.apply_level_delta(
                    side=side,
                    price=Decimal(str(ch["price"])),
                    size=Decimal(str(ch["size"])),
                    ts_ms=ts_ms,
                )
                if side.upper() not in ("BUY", "BID", "BIDS"):
                    touched_asks.add(aid)
            for aid in sorted(touched_asks):
                st = states[aid]
                timelines_ts[aid].append(ts_ms)
                timelines_asks[aid].append({p: sz for p, (sz, _) in st.asks.items()})

    return {aid: (timelines_ts[aid], timelines_asks[aid]) for aid in timelines_ts}


def _filter_snap_against_future_asks(
    snap: OrderBookSnapshot,
    future_asks: list[dict[Decimal, Decimal]],
) -> OrderBookSnapshot:
    if not future_asks:
        return snap

    filtered_asks: list[BookLevel] = []
    for lv in snap.asks:
        min_surviving = lv.size
        for future_map in future_asks:
            future_sz = future_map.get(lv.price, ZERO)
            if future_sz < min_surviving:
                min_surviving = future_sz
            if min_surviving <= ZERO:
                break
        if min_surviving > ZERO:
            filtered_asks.append(
                BookLevel(price=lv.price, size=min_surviving, first_seen_ts_ms=lv.first_seen_ts_ms)
            )

    return OrderBookSnapshot(
        asset_id=snap.asset_id,
        bids=snap.bids,
        asks=tuple(filtered_asks),
        timestamp_ms=snap.timestamp_ms,
        book_hash=snap.book_hash,
        tick_size=snap.tick_size,
        min_order_size=snap.min_order_size,
    )


def _apply_latency_competition_filter(
    snap: OrderBookSnapshot,
    *,
    ts_ms: int,
    latency_window_ms: int,
    ask_timeline: dict[str, tuple[list[int], list[dict[Decimal, Decimal]]]],
) -> OrderBookSnapshot:
    """§7.3 Latency competition deduction: remove ask depth that disappears within latency_window_ms."""
    if latency_window_ms <= 0:
        return snap
    entry = ask_timeline.get(snap.asset_id)
    if entry is None:
        return snap
    ts_list, asks_list = entry
    idx_start = bisect_right(ts_list, ts_ms)
    idx_end = bisect_right(ts_list, ts_ms + latency_window_ms)
    if idx_start >= idx_end:
        return snap
    return _filter_snap_against_future_asks(snap, asks_list[idx_start:idx_end])


def _deduct_consumed_asks(
    snap: OrderBookSnapshot,
    consumed_ask_depth: dict[tuple[str, Decimal], Decimal],
) -> OrderBookSnapshot:
    """Subtract per-(token_id, price) consumed Ask depth from snapshot asks."""
    if not consumed_ask_depth:
        return snap
    adjusted: list[BookLevel] = []
    for lv in snap.asks:
        used = consumed_ask_depth.get((snap.asset_id, lv.price), ZERO)
        rem = lv.size - used
        if rem > ZERO:
            adjusted.append(
                BookLevel(price=lv.price, size=rem, first_seen_ts_ms=lv.first_seen_ts_ms)
            )
    return OrderBookSnapshot(
        asset_id=snap.asset_id,
        bids=snap.bids,
        asks=tuple(adjusted),
        timestamp_ms=snap.timestamp_ms,
        book_hash=snap.book_hash,
        tick_size=snap.tick_size,
        min_order_size=snap.min_order_size,
    )


def _record_consumed_asks(
    snap: OrderBookSnapshot,
    gross_shares: Decimal,
    *,
    now_ts_ms: int,
    min_stability_ms: int,
    consumed_ask_depth: dict[tuple[str, Decimal], Decimal],
) -> None:
    """Record simulated Ask consumption per (token_id, price) on the exact levels swept."""
    remaining = gross_shares
    for lv in snap.asks:
        if lv.price <= ZERO or lv.price >= ONE or lv.size <= ZERO:
            continue
        if not _is_level_stable(lv, now_ts_ms, min_stability_ms):
            continue
        take = min(lv.size, remaining)
        if take > ZERO:
            consumed_ask_depth[(snap.asset_id, lv.price)] += take
            remaining -= take
        if remaining <= ZERO:
            break


def _parse_decimal_in_range(val: Any, *, lo: Decimal, hi: Decimal) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not d.is_finite() or d < lo or d > hi:
        return None
    return d


def _parse_explicit_settlement_payout(data: dict[str, Any]) -> Decimal | None:
    """Extract validated payout_per_share in [0, 2] ONLY when explicit (a_s, b_s) or payout_per_share is present."""
    a_raw = data.get("a_s") if data.get("a_s") is not None else data.get("yes_payout_a")
    b_raw = data.get("b_s") if data.get("b_s") is not None else data.get("yes_payout_b")
    p_raw = data.get("payout_per_share")

    if a_raw is not None or b_raw is not None:
        a_s = _parse_decimal_in_range(a_raw, lo=ZERO, hi=ONE)
        b_s = _parse_decimal_in_range(b_raw, lo=ZERO, hi=ONE)
        if a_s is None or b_s is None:
            return None
        computed = ONE - a_s + b_s
        if p_raw is not None:
            p_chk = _parse_decimal_in_range(p_raw, lo=ZERO, hi=_TWO)
            if p_chk is None:
                return None
            return p_chk
        return computed

    if p_raw is not None:
        return _parse_decimal_in_range(p_raw, lo=ZERO, hi=_TWO)
    return None


def _parse_clean_resolution_payout(pm: dict[str, Any]) -> Decimal | None:
    """Compute per-share payout (1 - a_s + b_s) from clean RESOLVED pair metadata, or None if missing/invalid."""
    pa_raw = pm.get("raw_outcome_prices_a") or []
    pb_raw = pm.get("raw_outcome_prices_b") or []
    if len(pa_raw) == 2 and len(pb_raw) == 2:
        a_yes = _parse_decimal_in_range(pa_raw[0], lo=ZERO, hi=ONE)
        a_no = _parse_decimal_in_range(pa_raw[1], lo=ZERO, hi=ONE)
        b_yes = _parse_decimal_in_range(pb_raw[0], lo=ZERO, hi=ONE)
        b_no = _parse_decimal_in_range(pb_raw[1], lo=ZERO, hi=ONE)
        if (
            a_yes is not None
            and a_no is not None
            and b_yes is not None
            and b_no is not None
            and (a_yes + a_no) == ONE
            and (b_yes + b_no) == ONE
        ):
            return ONE - a_yes + b_yes

    return _parse_explicit_settlement_payout(pm)


def _extract_leg_yes_payout(
    pm: dict[str, Any],
    *,
    status: str,
    yes_key: str,
    prop_key: str,
    prices_key: str,
) -> Decimal | None:
    explicit = _parse_decimal_in_range(pm.get(yes_key), lo=ZERO, hi=ONE)
    if explicit is not None:
        return explicit
    prop = _parse_decimal_in_range(pm.get(prop_key), lo=ZERO, hi=ONE)
    if prop is not None:
        return prop
    if status == "RESOLVED":
        raw_p = pm.get(prices_key) or ()
        if len(raw_p) == 2:
            y = _parse_decimal_in_range(raw_p[0], lo=ZERO, hi=ONE)
            n = _parse_decimal_in_range(raw_p[1], lo=ZERO, hi=ONE)
            if y is not None and n is not None and (y + n) == ONE and y in (ZERO, Decimal("0.5"), ONE):
                return y
    return None


def _is_initial_oracle_violation(pm: dict[str, Any]) -> tuple[bool, bool, str]:
    """Return (quarantine, stop_new_entries, reason) from pair oracle statuses (§3.2 / metadata.py)."""
    sa = str(pm.get("oracle_status_a") or "UNRESOLVED").upper()
    sb = str(pm.get("oracle_status_b") or "UNRESOLVED").upper()
    if sa == "DISPUTED" or sb == "DISPUTED":
        return True, True, "oracle_disputed"

    a_payout = _extract_leg_yes_payout(
        pm,
        status=sa,
        yes_key="yes_payout_a",
        prop_key="proposed_yes_payout_a",
        prices_key="raw_outcome_prices_a",
    )
    b_payout = _extract_leg_yes_payout(
        pm,
        status=sb,
        yes_key="yes_payout_b",
        prop_key="proposed_yes_payout_b",
        prices_key="raw_outcome_prices_b",
    )

    if sa in ("PROPOSED", "RESOLVED") and a_payout is not None and a_payout >= Decimal("0.5"):
        if (
            sb == "UNRESOLVED"
            or (b_payout is not None and b_payout < a_payout)
            or (sb == "PROPOSED" and b_payout is None)
        ):
            return True, True, "oracle_a_yes_ahead_of_b"

    unver_a = bool(pm.get("proposal_unverified_a")) or (sa == "PROPOSED" and a_payout is None)
    unver_b = bool(pm.get("proposal_unverified_b")) or (sb == "PROPOSED" and b_payout is None)
    if sa == "PROPOSED" and unver_a:
        if sb == "UNRESOLVED" or (b_payout is not None and b_payout < ONE):
            return True, True, "oracle_a_unverified_proposal_ahead_of_b"
        return False, True, "oracle_a_unverified_proposal_stop_entries"
    if sb == "PROPOSED" and unver_b:
        return False, True, "oracle_b_unverified_proposal_stop_entries"

    if sa == "RESOLVED" or sb == "RESOLVED":
        return False, True, "oracle_resolved_stop_entries"

    return False, False, ""


def _empty_scenario_result(
    *,
    cfg: AppConfig,
    p_m: Decimal,
    prior: MissPrior,
    apply_latency_deduction: bool,
    default_rtt_ms: float,
) -> dict[str, Any]:
    initial_nav = cfg.gate0b.sim_initial_nav_usdc
    return {
        "scenario": prior.name,
        "p_miss": str(prior.p_miss),
        "l_miss_usdc": str(prior.l_miss_usdc),
        "p_m": str(max(cfg.pricing.p_m_floor, p_m)),
        "latency_deduction": apply_latency_deduction,
        "avg_measured_rtt_ms": default_rtt_ms,
        "p95_measured_rtt_ms": default_rtt_ms,
        "duration_days": 0.0,
        "duration_ms": 0,
        "effective_coverage_frac": 0.0,
        "covered_ms": 0,
        "max_blind_gap_s": 0.0,
        "max_blind_gap_ms": 0,
        "initial_nav_usdc": str(initial_nav),
        "final_conservative_nav_usdc": str(initial_nav),
        "trades_executed": 0,
        "matured_positions": 0,
        "open_positions_at_end": 0,
        "pending_settlement_past_maturity": 0,
        "post_24h_fresh_opportunities_count": 0,
        "post_24h_trades_executed": 0,
        "total_checksum_ok_events": 0,
        "traded_tokens_count": 0,
        "traded_tokens_with_checksum_ok_count": 0,
        "traded_tokens_missing_checksum": [],
        "checksum_coverage_ok": True,
        "_exact_final_nav_usdc": str(initial_nav),
        "total_deployed_volume_usdc": "0.00",
        "peak_deployed_usdc": "0.00",
        "avg_utilization": "0",
        "realized_deployed_apy": "0",
        "total_expected_net_profit_usdc": "0",
        "matured_expected_net_profit_usdc": "0",
        "matured_realized_daily_usdc": "0",
        "pro_rata_accrued_daily_usdc": "0",
        "steady_state_daily_usdc": "0",
        "upfront_booked_daily_usdc": "0",
        "effective_daily_net_profit_usdc": "0",
        "daily_expected_net_profit_usdc": "0",
        "total_raw_hedged_edge_usdc": "0",
        "daily_raw_hedged_edge_usdc": "0",
        "suspect_hold_triggers": 0,
        "risk_halted": False,
        "risk_halt_reason": "",
        "top_reject_reasons": {},
    }


def _has_invalid_fee_schedule(schedule: FeeSchedule) -> bool:
    return schedule.fees_enabled and schedule.rate <= ZERO and schedule.fee_rate_bps_fallback <= 0


class _ScenarioStepper:
    """Single-scenario Phase-3 $2,000 portfolio state machine supporting both in-memory & streaming replay."""

    def __init__(
        self,
        *,
        cfg: AppConfig,
        p_m: Decimal,
        prior: MissPrior,
        apply_latency_deduction: bool,
        default_rtt_ms: float,
        taint_intervals: dict[str, list[tuple[int, int | None]]],
        start_ms: int,
        end_ms: int,
        future_asks_fn: Callable[[str, int, int], list[dict[Decimal, Decimal]]] | None,
    ) -> None:
        self.cfg = cfg
        self.p_m = max(cfg.pricing.p_m_floor, p_m)
        self.prior = prior
        self.apply_latency_deduction = apply_latency_deduction
        self.default_rtt_ms = default_rtt_ms
        self.resolved_taint_intervals = taint_intervals
        self.start_ms = start_ms
        self.end_ms = end_ms
        self.future_asks_fn = future_asks_fn

        self.initial_nav = cfg.gate0b.sim_initial_nav_usdc
        self.free_usdc = self.initial_nav
        self.open_positions: list[_OpenPosition] = []
        self.executed_positions: list[_OpenPosition] = []
        self.pair_deployed: dict[str, Decimal] = defaultdict(lambda: ZERO)
        self.cluster_deployed: dict[str, Decimal] = defaultdict(lambda: ZERO)

        self.books: dict[str, LiveOrderBookState] = {}
        self.known_pair_defs: dict[str, dict[str, Any]] = {}
        self.pairs: dict[str, _SimPairMeta] = {}
        self.token_to_pairs: dict[str, list[str]] = defaultdict(list)
        self.quarantined_pairs: set[str] = set()
        self.stopped_pairs: set[str] = set()
        self.tainted_assets: set[str] = set()
        self.checksum_error_assets: set[str] = set()
        self.last_checksum_ok_ms: dict[str, int] = {}
        self.token_first_seen_ms: dict[str, int] = {}
        self.total_checksum_ok_events = 0
        self.traded_tokens: set[str] = set()
        self.tokens_with_checksum_ok: set[str] = set()
        self.suspect_tracker = SuspectHoldTracker(cfg.suspect_hold)
        self.pending_verify: dict[str, tuple[int, int, str, str]] = {}

        self.consumed_ask_depth: dict[tuple[str, Decimal], Decimal] = defaultdict(lambda: ZERO)
        self.last_known_asks: dict[str, dict[Decimal, Decimal]] = {}

        self.tick_overrides: dict[str, tuple[Decimal, int]] = {}
        self.min_size_overrides: dict[str, tuple[Decimal, int]] = {}
        self.meta_tick_seq: dict[str, tuple[Decimal, int]] = {}
        self.meta_min_size_seq: dict[str, tuple[Decimal, int]] = {}
        self.tick_updated_at_ms: dict[str, int] = {}
        self.min_size_updated_at_ms: dict[str, int] = {}

        self.geoblock_ok = False
        self.last_geoblock_ms: int | None = None
        self.geo_valid_until_ms: int = 0

        self.ws_alive = False
        self.last_ws_pong_ms: int | None = None
        self.ws_valid_until_ms: int = 0
        self.current_ws_epoch: int | None = None

        self.meta_fresh = False
        self.last_meta_ok_ms: int | None = None
        self.meta_valid_until_ms: int = 0

        self.recent_rtts: deque[float] = deque(maxlen=100)
        self.all_rtts: list[float] = []
        self.in_flight_until_ms: int = 0

        self.realized_loss_events: deque[tuple[int, Decimal]] = deque()
        self.halted_risk = False
        self.risk_halt_reason = ""

        self.trades_executed = 0
        self.matured_positions = 0
        self.suspect_triggers = 0
        self.matured_net_profit = ZERO
        self.matured_raw_edge = ZERO
        self.total_expected_net_profit = ZERO
        self.total_raw_edge = ZERO
        self.total_capital_deployed_volume = ZERO
        self.peak_deployed_usdc = ZERO
        self.peak_nav_usdc = self.initial_nav
        self.reject_counts: dict[str, int] = defaultdict(int)
        self.seen_opportunity_pairs: set[str] = set()
        self.post_24h_fresh_opportunities_count = 0
        self.post_24h_trades_executed = 0

        self.session_start_ts_ms = start_ms
        self.duration_ms = max(0, end_ms - start_ms)
        self.duration_days = self.duration_ms / 86_400_000.0
        self.settle_buf_ms = int(round(float(cfg.pricing.settle_buffer_days) * 86_400_000.0))

        self.ws_alive_window_ms = int(cfg.pricing.ws_alive_window_s * 1000)
        self.geo_stale_halt_ms = int(cfg.pricing.geoblock_stale_halt_s * 1000)
        self.meta_lease_max_age_ms = int(round(cfg.gate0b.meta_lease_max_age_s * 1000.0))
        self.confirm_latency_ms = int(round(cfg.gate0b.confirm_latency_s * 1000.0))
        self.checksum_grace_ms = int(round(cfg.pricing.rest_checksum_interval_s * 1000.0))
        self.checksum_max_age_ms = 2 * int(cfg.pricing.rest_checksum_interval_s) * 1000

        self.prev_ms = start_ms
        self.covered_ms = 0
        self.current_blind_gap_ms = 0
        self.max_blind_gap_ms = 0
        self.deployed_time_ms = ZERO

        self.timer_heap: list[tuple[int, str, str]] = []
        self.scheduled_stability_wakes: set[tuple[str, int]] = set()
        self.latest_suspect_wake: dict[str, int] = {}

    def _effective_params(self, base: MarketParamsEpoch, token_id: str) -> MarketParamsEpoch:
        tick = base.minimum_tick_size
        min_sz = base.minimum_order_size
        t_ovr = self.tick_overrides.get(token_id)
        t_meta = self.meta_tick_seq.get(token_id)
        if t_ovr is not None and (t_meta is None or t_ovr[1] >= t_meta[1]):
            tick = t_ovr[0]
        m_ovr = self.min_size_overrides.get(token_id)
        m_meta = self.meta_min_size_seq.get(token_id)
        if m_ovr is not None and (m_meta is None or m_ovr[1] >= m_meta[1]):
            min_sz = m_ovr[0]
        if tick == base.minimum_tick_size and min_sz == base.minimum_order_size:
            return base
        return MarketParamsEpoch(
            minimum_tick_size=tick,
            minimum_order_size=min_sz,
            fee_rate_bps=base.fee_rate_bps,
            fee_schedule=base.fee_schedule,
        )

    def _quarantined_pos_floor_value(self, pos: _OpenPosition, now_ms: int) -> Decimal:
        """Conservative unwind liquidation value capped at cost_usdc using real stable Bid depth & sell fee (R2-M2)."""
        b1 = self.books.get(pos.leg1_token_id)
        b2 = self.books.get(pos.leg2_token_id)
        if b1 is None or b2 is None:
            return ZERO
        meta = self.pairs.get(pos.pair_id)
        p1 = self._effective_params(meta.leg1_params, pos.leg1_token_id) if meta else MarketParamsEpoch(
            minimum_tick_size=b1.tick_size or Decimal("0.01"),
            minimum_order_size=b1.min_order_size or Decimal("5"),
            fee_rate_bps=0,
        )
        p2 = self._effective_params(meta.leg2_params, pos.leg2_token_id) if meta else MarketParamsEpoch(
            minimum_tick_size=b2.tick_size or Decimal("0.01"),
            minimum_order_size=b2.min_order_size or Decimal("5"),
            fee_rate_bps=0,
        )
        ok1, proc1, _ = sweep_bids_for_unwind(
            b1.snapshot().bids,
            required_shares=pos.q_hedged,
            params=p1,
            now_ts_ms=now_ms,
            min_stability_ms=self.cfg.pricing.level_stability_ms,
            unwind_haircut_frac=self.cfg.pricing.unwind_bid_haircut_frac,
            min_notional_usdc=ZERO,
        )
        ok2, proc2, _ = sweep_bids_for_unwind(
            b2.snapshot().bids,
            required_shares=pos.q_hedged,
            params=p2,
            now_ts_ms=now_ms,
            min_stability_ms=self.cfg.pricing.level_stability_ms,
            unwind_haircut_frac=self.cfg.pricing.unwind_bid_haircut_frac,
            min_notional_usdc=ZERO,
        )
        floor_total = (proc1 if ok1 else ZERO) + (proc2 if ok2 else ZERO)
        return min(pos.cost_usdc, floor_total)

    def _current_nav_and_deployed(self, now_ms: int) -> tuple[Decimal, Decimal]:
        clean_deployed = ZERO
        quar_floor = ZERO
        total_cost_deployed = ZERO
        for pos in self.open_positions:
            total_cost_deployed += pos.cost_usdc
            if pos.pair_id in self.quarantined_pairs:
                quar_floor += self._quarantined_pos_floor_value(pos, now_ms)
            else:
                clean_deployed += pos.cost_usdc
        nav_c = compute_conservative_nav(
            free_unreserved_usdc=self.free_usdc,
            reserved_unspent_usdc=ZERO,
            hedged_confirmed_pv=clean_deployed,
            pending_settle_floor_value=quar_floor,
            unhedged_conservative_bid=ZERO,
        )
        return nav_c, total_cost_deployed

    def _check_and_update_risk_halts(self, now_ms: int) -> None:
        nav_c, _ = self._current_nav_and_deployed(now_ms)
        self.peak_nav_usdc = max(self.peak_nav_usdc, nav_c)
        limits = self.cfg.risk_limits.evaluate(nav_c)
        if self.peak_nav_usdc > ZERO and (self.peak_nav_usdc - nav_c) >= (
            self.peak_nav_usdc * self.cfg.risk_limits.peak_drawdown_halt_frac
        ):
            self.halted_risk = True
            self.risk_halt_reason = "peak_drawdown_halt"
            return
        cutoff_24h = now_ms - 86_400_000
        while self.realized_loss_events and self.realized_loss_events[0][0] < cutoff_24h:
            self.realized_loss_events.popleft()
        loss_24h = sum((amt for _, amt in self.realized_loss_events), ZERO)
        if loss_24h >= limits.rolling_24h_loss_halt_usdc and limits.rolling_24h_loss_halt_usdc > ZERO:
            self.halted_risk = True
            self.risk_halt_reason = "rolling_24h_loss_halt"

    def _settle_pair_positions(self, pair_id: str, payout_per_share: Decimal, now_ms: int) -> None:
        if not payout_per_share.is_finite() or payout_per_share < ZERO or payout_per_share > _TWO:
            return
        still_open: list[_OpenPosition] = []
        settled_any = False
        for pos in self.open_positions:
            if pos.pair_id == pair_id:
                proceeds = pos.q_hedged * payout_per_share
                realized_net = proceeds - pos.cost_usdc
                self.free_usdc += proceeds
                self.pair_deployed[pos.pair_id] = max(ZERO, self.pair_deployed[pos.pair_id] - pos.cost_usdc)
                self.cluster_deployed[pos.cluster_key] = max(
                    ZERO, self.cluster_deployed[pos.cluster_key] - pos.cost_usdc
                )
                self.matured_net_profit += realized_net
                self.matured_raw_edge += realized_net
                self.matured_positions += 1
                pos.settled = True
                pos.realized_net_profit_usdc = realized_net
                settled_any = True
                if realized_net < ZERO:
                    self.realized_loss_events.append((now_ms, -realized_net))
            else:
                still_open.append(pos)
        self.open_positions[:] = still_open
        if settled_any:
            self._check_and_update_risk_halts(now_ms)

    def _advance_time(self, to_ms: int) -> None:
        if to_ms <= self.prev_ms:
            return
        # R2-B2 & CX-9: Do NOT count quarantined or past-maturity unsettled capital as productive earning capital!
        for pos in self.open_positions:
            if pos.pair_id in self.quarantined_pairs:
                continue
            if self.prev_ms < pos.maturity_ts_ms:
                eff_end = min(to_ms, pos.maturity_ts_ms)
                self.deployed_time_ms += pos.cost_usdc * Decimal(eff_end - self.prev_ms)

        if self.ws_alive and self.geoblock_ok and self.meta_fresh:
            cov_end = min(
                to_ms,
                self.ws_valid_until_ms,
                self.geo_valid_until_ms,
                self.meta_valid_until_ms,
            )
            if cov_end > self.prev_ms:
                self.covered_ms += cov_end - self.prev_ms
                self.current_blind_gap_ms = 0
                if to_ms > cov_end:
                    self.current_blind_gap_ms += to_ms - cov_end
                    self.max_blind_gap_ms = max(self.max_blind_gap_ms, self.current_blind_gap_ms)
            else:
                self.current_blind_gap_ms += to_ms - self.prev_ms
                self.max_blind_gap_ms = max(self.max_blind_gap_ms, self.current_blind_gap_ms)
        else:
            self.current_blind_gap_ms += to_ms - self.prev_ms
            self.max_blind_gap_ms = max(self.max_blind_gap_ms, self.current_blind_gap_ms)

        if self.ws_alive and to_ms > self.ws_valid_until_ms:
            self.ws_alive = False
        if self.geoblock_ok and to_ms > self.geo_valid_until_ms:
            self.geoblock_ok = False
        if self.meta_fresh and to_ms > self.meta_valid_until_ms:
            self.meta_fresh = False
        self.prev_ms = to_ms

    def _check_global_liveness(self, now_ms: int) -> str | None:
        if not self.geoblock_ok or self.last_geoblock_ms is None:
            return "geoblock_blocked_or_missing"
        if (now_ms - self.last_geoblock_ms) > self.geo_stale_halt_ms:
            return "geoblock_stale"
        if not self.ws_alive or self.last_ws_pong_ms is None:
            return "ws_not_alive"
        if (now_ms - self.last_ws_pong_ms) > self.ws_alive_window_ms:
            return "ws_not_alive"
        if (
            not self.meta_fresh
            or self.last_meta_ok_ms is None
            or (now_ms - self.last_meta_ok_ms) > self.meta_lease_max_age_ms
        ):
            return "meta_lease_stale"
        if self.halted_risk:
            return self.risk_halt_reason or "risk_halt_triggered"
        return None

    def _schedule_stability_wake(self, asset_id: str, wake_ms: int) -> None:
        if self.cfg.pricing.level_stability_ms <= 0 or wake_ms > self.end_ms:
            return
        key_w = (asset_id, wake_ms)
        if key_w not in self.scheduled_stability_wakes:
            self.scheduled_stability_wakes.add(key_w)
            heapq.heappush(self.timer_heap, (wake_ms, "stability", asset_id))

    def _schedule_suspect_wake(self, pair_id: str, wake_ms: int) -> None:
        if wake_ms > self.end_ms:
            return
        prev_w = self.latest_suspect_wake.get(pair_id)
        if prev_w is None or wake_ms != prev_w:
            self.latest_suspect_wake[pair_id] = wake_ms
            heapq.heappush(self.timer_heap, (wake_ms, "suspect_persist", pair_id))

    def _evaluate_candidates_at(
        self,
        eval_ts_ms: int,
        candidate_pids: list[str],
        *,
        count_rejects: bool = True,
    ) -> None:
        if not candidate_pids:
            return

        self._check_and_update_risk_halts(eval_ts_ms)
        liveness_err = self._check_global_liveness(eval_ts_ms)
        if liveness_err is not None:
            if count_rejects:
                self.reject_counts[liveness_err] += 1
            return

        if eval_ts_ms < self.in_flight_until_ms:
            if count_rejects:
                self.reject_counts["max_in_flight_locked"] += 1
            return

        p95_rtt = _p95_rtt(self.recent_rtts, self.default_rtt_ms)
        if self.apply_latency_deduction:
            lat1_ms = int(round(p95_rtt)) + self.cfg.gate0b.rest_order_latency_ms + self.cfg.gate0b.latency_extra_ms
            lat2_ms = lat1_ms + int(round(p95_rtt)) + self.cfg.gate0b.rest_order_latency_ms
        else:
            lat1_ms = 0
            lat2_ms = 0

        min_stab_ms = self.cfg.pricing.level_stability_ms
        min_notional_2x = self.cfg.pricing.min_notional_usdc * _TWO
        nav_c, deployed_usdc = self._current_nav_and_deployed(eval_ts_ms)
        self.peak_nav_usdc = max(self.peak_nav_usdc, nav_c)
        limits = self.cfg.risk_limits.evaluate(nav_c)
        rem_deploy = max(ZERO, limits.max_deployed_usdc - deployed_usdc)

        for pid in sorted(dict.fromkeys(candidate_pids)):
            if eval_ts_ms < self.in_flight_until_ms or self.halted_risk:
                break
            if self.p_m >= ONE:
                if count_rejects:
                    self.reject_counts["invalid_pm_ge_1"] += 1
                continue
            if pid in self.quarantined_pairs:
                if count_rejects:
                    self.reject_counts["pair_quarantined"] += 1
                continue
            if pid in self.stopped_pairs:
                if count_rejects:
                    self.reject_counts["pair_stopped_new_entries"] += 1
                continue
            meta = self.pairs.get(pid)
            if meta is None or eval_ts_ms >= meta.end_date_ms:
                continue
            if not meta.oracle_clean:
                if count_rejects:
                    self.reject_counts["oracle_not_clean"] += 1
                continue

            # R2-H4: Retroactive book_taint.from_ts_ms, checksum_error, and 120s REST checksum lease
            t1 = meta.leg1_token_id
            t2 = meta.leg2_token_id
            if (
                t1 in self.tainted_assets
                or t2 in self.tainted_assets
                or t1 in self.checksum_error_assets
                or t2 in self.checksum_error_assets
                or _is_in_taint_interval(t1, eval_ts_ms, self.resolved_taint_intervals)
                or _is_in_taint_interval(t2, eval_ts_ms, self.resolved_taint_intervals)
            ):
                if count_rejects:
                    self.reject_counts["book_tainted"] += 1
                continue

            if (eval_ts_ms - self.session_start_ts_ms) > self.checksum_grace_ms:
                last_ok1 = self.last_checksum_ok_ms.get(t1)
                last_ok2 = self.last_checksum_ok_ms.get(t2)
                if (
                    last_ok1 is None
                    or (eval_ts_ms - last_ok1) > self.checksum_max_age_ms
                    or last_ok2 is None
                    or (eval_ts_ms - last_ok2) > self.checksum_max_age_ms
                ):
                    if count_rejects:
                        self.reject_counts["checksum_stale"] += 1
                    continue

            if pid in self.pending_verify:
                if count_rejects:
                    self.reject_counts["suspect_hold:pending_reverify"] += 1
                continue

            b1_state = self.books.get(t1)
            b2_state = self.books.get(t2)
            if b1_state is None or b2_state is None:
                continue
            if b1_state.frozen_for_resync or b2_state.frozen_for_resync:
                if count_rejects:
                    self.reject_counts["book_tainted"] += 1
                continue

            eff_p1 = self._effective_params(meta.leg1_params, t1)
            eff_p2 = self._effective_params(meta.leg2_params, t2)

            # Fast-path: check min stabilized ask prices directly on dicts without building OrderBookSnapshot
            min_stable_ask_1 = min(
                (
                    p
                    for p, (sz, fs) in b1_state.asks.items()
                    if ZERO < p < ONE and sz > ZERO and _is_level_stable_raw(fs, eval_ts_ms, min_stab_ms)
                ),
                default=None,
            )
            min_stable_ask_2 = min(
                (
                    p
                    for p, (sz, fs) in b2_state.asks.items()
                    if ZERO < p < ONE and sz > ZERO and _is_level_stable_raw(fs, eval_ts_ms, min_stab_ms)
                ),
                default=None,
            )
            if min_stable_ask_1 is None or min_stable_ask_2 is None:
                if count_rejects:
                    self.reject_counts["insufficient_stable_depth"] += 1
                continue

            if _has_invalid_fee_schedule(eff_p1.fee_schedule) or _has_invalid_fee_schedule(eff_p2.fee_schedule):
                if count_rejects:
                    self.reject_counts["unknown_fee_schedule"] += 1
                continue

            rem_pair = max(ZERO, limits.max_pair_cost_usdc - self.pair_deployed[pid])
            rem_cluster = max(ZERO, limits.max_cluster_cost_usdc - self.cluster_deployed[meta.cluster_key])
            t_rem_days = (
                Decimal(max(0, meta.end_date_ms - eval_ts_ms)) / _MS_PER_DAY
            ) + self.cfg.pricing.settle_buffer_days

            min_edge_req = compute_min_edge(
                t_rem_days=t_rem_days,
                p_m=self.p_m,
                p_miss=self.prior.p_miss,
                l_miss_usdc=self.prior.l_miss_usdc,
                annual_hurdle_h=self.cfg.pricing.annual_hurdle_h,
                edge_abs_floor=self.cfg.pricing.edge_abs_floor_usdc,
            )

            # CPU fast-path: if best_stable_ask_1 + best_stable_ask_2 >= 1.00, gross unit cost >= $1.00,
            # so ref_edge <= 0 < min_edge_req. Observe SUSPECT_HOLD with unit_edge=ZERO without snapshot alloc!
            if min_stable_ask_1 + min_stable_ask_2 >= ONE and min_edge_req > ZERO:
                sh_dec = self.suspect_tracker.observe(
                    pair_id=pid,
                    ts_s=eval_ts_ms / 1000.0,
                    unit_edge=ZERO,
                    min_edge=min_edge_req,
                    min_side_depth_usdc=ZERO,
                )
                if sh_dec.needs_forced_reverify:
                    if pid not in self.pending_verify:
                        self.suspect_triggers += 1
                        self.pending_verify[pid] = (
                            eval_ts_ms,
                            sh_dec.trigger_seq,
                            meta.rules_hash_a,
                            meta.rules_hash_b,
                        )
                    if count_rejects:
                        self.reject_counts[f"suspect_hold:{sh_dec.status.value}"] += 1
                    continue

                if not sh_dec.allow_entry:
                    if count_rejects:
                        self.reject_counts[f"suspect_hold:{sh_dec.status.value}"] += 1
                    continue

                effective_intent_cap = min(
                    limits.max_intent_cost_usdc * sh_dec.size_multiplier,
                    rem_pair,
                    rem_cluster,
                    rem_deploy,
                )
                if effective_intent_cap <= min_notional_2x:
                    if count_rejects:
                        self.reject_counts["capital_cap_exhausted"] += 1
                elif count_rejects:
                    self.reject_counts["no_positive_gross_spread"] += 1
                continue

            # Full evaluation path (only reached when min_stable_ask_1 + min_stable_ask_2 < 1.00)
            raw_snap1 = b1_state.snapshot()
            raw_snap2 = b2_state.snapshot()

            # §3.3 SUSPECT_HOLD observation uses pure market-only reference edge (M-1)
            try:
                ref_edge, ref_depth_usdc = compute_market_reference_edge(
                    raw_snap1,
                    raw_snap2,
                    eff_p1,
                    eff_p2,
                    self.cfg.pricing,
                    now_ts_ms=eval_ts_ms,
                )
            except Exception:
                if count_rejects:
                    self.reject_counts["unknown_fee_schedule"] += 1
                continue

            sh_dec = self.suspect_tracker.observe(
                pair_id=pid,
                ts_s=eval_ts_ms / 1000.0,
                unit_edge=ref_edge,
                min_edge=min_edge_req,
                min_side_depth_usdc=ref_depth_usdc,
            )

            watch_st = self.suspect_tracker._pairs.get(pid)
            if (
                watch_st is not None
                and watch_st.persistent_start_ts is not None
                and watch_st.status in (PairHoldStatus.NORMAL, PairHoldStatus.COOLDOWN_HALF_CAP)
            ):
                wake_persist_ms = int(
                    math.floor(watch_st.persistent_start_ts * 1000.0)
                    + round(self.cfg.suspect_hold.persistent_duration_s * 1000.0)
                    + 1
                )
                if wake_persist_ms > eval_ts_ms:
                    self._schedule_suspect_wake(pid, wake_persist_ms)

            # H-4 / H14: NEVER resolve in the same tick! Park in pending_verify until LATER post-trigger meta_snapshot
            if sh_dec.needs_forced_reverify:
                if pid not in self.pending_verify:
                    self.suspect_triggers += 1
                    self.pending_verify[pid] = (
                        eval_ts_ms,
                        sh_dec.trigger_seq,
                        meta.rules_hash_a,
                        meta.rules_hash_b,
                    )
                if count_rejects:
                    self.reject_counts[f"suspect_hold:{sh_dec.status.value}"] += 1
                continue

            if not sh_dec.allow_entry:
                if count_rejects:
                    self.reject_counts[f"suspect_hold:{sh_dec.status.value}"] += 1
                continue

            # Evaluate actual execution under latency competition + per-(token_id, price) consumed depth
            if self.apply_latency_deduction:
                f1_l1 = (
                    self.future_asks_fn(t1, eval_ts_ms, lat1_ms)
                    if self.future_asks_fn is not None and lat1_ms > 0
                    else []
                )
                f2_l2 = (
                    self.future_asks_fn(t2, eval_ts_ms, lat2_ms)
                    if self.future_asks_fn is not None and lat2_ms > 0
                    else []
                )
                s1_l1 = _deduct_consumed_asks(
                    _filter_snap_against_future_asks(raw_snap1, f1_l1),
                    self.consumed_ask_depth,
                )
                s2_l2 = _deduct_consumed_asks(
                    _filter_snap_against_future_asks(raw_snap2, f2_l2),
                    self.consumed_ask_depth,
                )
                ev_12 = evaluate_ladder_opportunity(
                    book_leg1=s1_l1,
                    book_leg2=s2_l2,
                    params_leg1=eff_p1,
                    params_leg2=eff_p2,
                    t_rem_days=t_rem_days,
                    p_m=self.p_m,
                    p_miss=self.prior.p_miss,
                    l_miss_usdc=self.prior.l_miss_usdc,
                    pricing_cfg=self.cfg.pricing,
                    risk_limits=limits,
                    remaining_pair_cap_usdc=rem_pair,
                    remaining_cluster_cap_usdc=rem_cluster,
                    remaining_deploy_cap_usdc=rem_deploy,
                    size_multiplier=sh_dec.size_multiplier,
                    now_ts_ms=eval_ts_ms,
                )
                f1_l2 = (
                    self.future_asks_fn(t1, eval_ts_ms, lat2_ms)
                    if self.future_asks_fn is not None and lat2_ms > 0
                    else []
                )
                f2_l1 = (
                    self.future_asks_fn(t2, eval_ts_ms, lat1_ms)
                    if self.future_asks_fn is not None and lat1_ms > 0
                    else []
                )
                s1_l2 = _deduct_consumed_asks(
                    _filter_snap_against_future_asks(raw_snap1, f1_l2),
                    self.consumed_ask_depth,
                )
                s2_l1 = _deduct_consumed_asks(
                    _filter_snap_against_future_asks(raw_snap2, f2_l1),
                    self.consumed_ask_depth,
                )
                ev_21 = evaluate_ladder_opportunity(
                    book_leg1=s1_l2,
                    book_leg2=s2_l1,
                    params_leg1=eff_p1,
                    params_leg2=eff_p2,
                    t_rem_days=t_rem_days,
                    p_m=self.p_m,
                    p_miss=self.prior.p_miss,
                    l_miss_usdc=self.prior.l_miss_usdc,
                    pricing_cfg=self.cfg.pricing,
                    risk_limits=limits,
                    remaining_pair_cap_usdc=rem_pair,
                    remaining_cluster_cap_usdc=rem_cluster,
                    remaining_deploy_cap_usdc=rem_deploy,
                    size_multiplier=sh_dec.size_multiplier,
                    now_ts_ms=eval_ts_ms,
                )

                candidates_ev: list[tuple[Any, OrderBookSnapshot, OrderBookSnapshot]] = []
                if ev_12.accepted:
                    candidates_ev.append((ev_12, s1_l1, s2_l2))
                if ev_21.accepted:
                    candidates_ev.append((ev_21, s1_l2, s2_l1))
                if candidates_ev:
                    candidates_ev.sort(key=lambda t: t[0].expected_total_dollar_npv, reverse=True)
                    ev, snap1_used, snap2_used = candidates_ev[0]
                else:
                    ev = ev_12
                    snap1_used, snap2_used = s1_l1, s2_l2
            else:
                snap1_used = _deduct_consumed_asks(raw_snap1, self.consumed_ask_depth)
                snap2_used = _deduct_consumed_asks(raw_snap2, self.consumed_ask_depth)
                ev = evaluate_ladder_opportunity(
                    book_leg1=snap1_used,
                    book_leg2=snap2_used,
                    params_leg1=eff_p1,
                    params_leg2=eff_p2,
                    t_rem_days=t_rem_days,
                    p_m=self.p_m,
                    p_miss=self.prior.p_miss,
                    l_miss_usdc=self.prior.l_miss_usdc,
                    pricing_cfg=self.cfg.pricing,
                    risk_limits=limits,
                    remaining_pair_cap_usdc=rem_pair,
                    remaining_cluster_cap_usdc=rem_cluster,
                    remaining_deploy_cap_usdc=rem_deploy,
                    size_multiplier=sh_dec.size_multiplier,
                    now_ts_ms=eval_ts_ms,
                )

            if not ev.accepted or ev.leg1_quote is None or ev.leg2_quote is None:
                if count_rejects:
                    self.reject_counts[ev.reject_reason] += 1
                continue

            if pid not in self.seen_opportunity_pairs:
                self.seen_opportunity_pairs.add(pid)
                if eval_ts_ms > self.start_ms + 86_400_000:
                    self.post_24h_fresh_opportunities_count += 1

            if ev.c_max_total_usdc > self.free_usdc:
                if count_rejects:
                    self.reject_counts["insufficient_free_cash"] += 1
                continue

            raw_edge_usd = ev.q_hedged * (ONE - ev.c_max_unit)
            exp_net_usd = ev.q_hedged * (
                (ONE - self.prior.p_miss) * ((ONE - self.p_m) - ev.c_max_unit)
                - self.prior.p_miss * self.prior.l_miss_usdc
            )

            self.free_usdc -= ev.c_max_total_usdc
            self.pair_deployed[pid] += ev.c_max_total_usdc
            self.cluster_deployed[meta.cluster_key] += ev.c_max_total_usdc

            # R2-M2: Accrue conservative expected miss-leg drag into rolling 24h loss pool
            miss_drag = ev.q_hedged * self.prior.p_miss * self.prior.l_miss_usdc
            if miss_drag > ZERO:
                self.realized_loss_events.append((eval_ts_ms, miss_drag))

            _record_consumed_asks(
                snap1_used,
                ev.leg1_quote.gross_shares,
                now_ts_ms=eval_ts_ms,
                min_stability_ms=min_stab_ms,
                consumed_ask_depth=self.consumed_ask_depth,
            )
            _record_consumed_asks(
                snap2_used,
                ev.leg2_quote.gross_shares,
                now_ts_ms=eval_ts_ms,
                min_stability_ms=min_stab_ms,
                consumed_ask_depth=self.consumed_ask_depth,
            )

            pos = _OpenPosition(
                pair_id=pid,
                cluster_key=meta.cluster_key,
                leg1_token_id=t1,
                leg2_token_id=t2,
                entry_ts_ms=eval_ts_ms,
                maturity_ts_ms=meta.end_date_ms + self.settle_buf_ms,
                cost_usdc=ev.c_max_total_usdc,
                q_hedged=ev.q_hedged,
                expected_net_profit_usdc=exp_net_usd,
                raw_hedged_edge_usdc=raw_edge_usd,
            )
            self.open_positions.append(pos)
            self.executed_positions.append(pos)
            self.traded_tokens.add(t1)
            self.traded_tokens.add(t2)
            self.trades_executed += 1
            if eval_ts_ms > self.start_ms + 86_400_000:
                self.post_24h_trades_executed += 1
            self.total_expected_net_profit += exp_net_usd
            self.total_raw_edge += raw_edge_usd
            self.total_capital_deployed_volume += ev.c_max_total_usdc
            _, now_dep = self._current_nav_and_deployed(eval_ts_ms)
            self.peak_deployed_usdc = max(self.peak_deployed_usdc, now_dep)
            self._check_and_update_risk_halts(eval_ts_ms)

            # Enforce MAX_IN_FLIGHT=1 until HEDGED_CONFIRMED (confirm_latency_s, default 30s)
            self.in_flight_until_ms = eval_ts_ms + max(200, self.confirm_latency_ms)
            if self.in_flight_until_ms <= self.end_ms:
                heapq.heappush(self.timer_heap, (self.in_flight_until_ms, "in_flight", pid))

    def _process_timers_before(self, limit_ts_ms: int) -> None:
        while self.timer_heap and self.timer_heap[0][0] < limit_ts_ms:
            wake_ms, kind, key = heapq.heappop(self.timer_heap)
            if kind == "stability":
                self.scheduled_stability_wakes.discard((key, wake_ms))
            if wake_ms < self.prev_ms:
                continue
            if kind == "stability":
                self._advance_time(wake_ms)
                cand_pids = sorted(self.token_to_pairs.get(key, ()))
                if cand_pids:
                    self._evaluate_candidates_at(wake_ms, cand_pids, count_rejects=False)
                else:
                    self._check_and_update_risk_halts(wake_ms)
            elif kind == "suspect_persist":
                if self.latest_suspect_wake.get(key) != wake_ms:
                    continue
                self._advance_time(wake_ms)
                self._evaluate_candidates_at(wake_ms, [key], count_rejects=False)
            elif kind == "in_flight":
                self._advance_time(wake_ms)
                all_pids = sorted(self.pairs.keys())
                self._evaluate_candidates_at(wake_ms, all_pids, count_rejects=False)

    def step(self, order_idx: int, rec: dict[str, Any]) -> None:
        rtype = rec.get("type")
        ts_ms = int(rec.get("ts_ms", 0))
        data = rec.get("data") or {}

        self._process_timers_before(ts_ms)
        self._advance_time(ts_ms)

        if rtype == "session_start":
            # R2-H3: §3.2 crash-restart clears ALL leases and stale local books!
            self.session_start_ts_ms = ts_ms
            self.ws_alive = False
            self.geoblock_ok = False
            self.meta_fresh = False
            self.last_ws_pong_ms = None
            self.last_geoblock_ms = None
            self.last_meta_ok_ms = None
            self.ws_valid_until_ms = ts_ms
            self.geo_valid_until_ms = ts_ms
            self.meta_valid_until_ms = ts_ms
            self.current_ws_epoch = None
            self.known_pair_defs.clear()
            self.last_checksum_ok_ms.clear()
            self.checksum_error_assets.clear()
            self.token_first_seen_ms.clear()
            self.tick_overrides.clear()
            self.min_size_overrides.clear()
            self.meta_tick_seq.clear()
            self.meta_min_size_seq.clear()
            self.tick_updated_at_ms.clear()
            self.min_size_updated_at_ms.clear()
            for aid_b, b in self.books.items():
                self.last_known_asks[aid_b] = {p: sz for p, (sz, _) in b.asks.items()}
                b.reset_stability(ts_ms)
            self.books.clear()
            return

        if rtype == "geoblock":
            self.geoblock_ok = data.get("blocked") is False
            self.last_geoblock_ms = ts_ms
            self.geo_valid_until_ms = (ts_ms + self.geo_stale_halt_ms) if self.geoblock_ok else ts_ms
            return

        if rtype == "geoblock_error":
            self.geoblock_ok = False
            self.geo_valid_until_ms = ts_ms
            return

        if rtype == "ws_connected":
            self.current_ws_epoch = int(rec.get("ws_epoch", data.get("ws_epoch", 0)))
            self.ws_alive = False
            for st in self.books.values():
                st.reset_stability(ts_ms)
            return

        if rtype == "ws_gap":
            self.ws_alive = False
            self.ws_valid_until_ms = ts_ms
            for st in self.books.values():
                st.reset_stability(ts_ms)
            return

        if rtype in ("ws_disconnected", "ws_ping_timeout"):
            self.ws_alive = False
            self.ws_valid_until_ms = ts_ms
            return

        if rtype == "ws_unsubscribe":
            for tok in data.get("assets_ids") or []:
                t_str = str(tok)
                b_old = self.books.pop(t_str, None)
                if b_old is not None:
                    self.last_known_asks[t_str] = {p: sz for p, (sz, _) in b_old.asks.items()}
                self.last_checksum_ok_ms.pop(t_str, None)
                self.checksum_error_assets.discard(t_str)
                self.token_first_seen_ms.pop(t_str, None)
            return

        if rtype == "ws_ping":
            rec_epoch = rec.get("ws_epoch")
            if self.current_ws_epoch is not None and rec_epoch is not None and int(rec_epoch) < self.current_ws_epoch:
                return
            raw_rtt = data.get("rtt_ms")
            within_budget = data.get("within_budget")
            rtt: float | None = None
            if raw_rtt is not None and not isinstance(raw_rtt, bool):
                try:
                    cand_rtt = float(raw_rtt)
                    if math.isfinite(cand_rtt) and cand_rtt >= 0.0:
                        rtt = cand_rtt
                except (TypeError, ValueError):
                    rtt = None
            if (
                rtt is None
                or within_budget is False
                or rtt > float(self.cfg.pricing.ws_ping_max_rtt_ms)
            ):
                self.ws_alive = False
                self.ws_valid_until_ms = ts_ms
                return
            self.recent_rtts.append(rtt)
            self.all_rtts.append(rtt)
            self.ws_alive = True
            self.last_ws_pong_ms = ts_ms
            self.ws_valid_until_ms = ts_ms + self.ws_alive_window_ms
            return

        if rtype == "book_taint":
            aid = str(data.get("asset_id") or "")
            if aid:
                if data.get("tainted"):
                    self.tainted_assets.add(aid)
                else:
                    self.tainted_assets.discard(aid)
            return

        if rtype == "checksum_result":
            aid = str(data.get("asset_id") or "")
            matched = data.get("matched")
            if aid:
                if matched is False:
                    self.tainted_assets.add(aid)
                elif matched is True:
                    self.tainted_assets.discard(aid)
                    self.checksum_error_assets.discard(aid)
                    self.last_checksum_ok_ms[aid] = ts_ms
                    self.total_checksum_ok_events += 1
                    self.tokens_with_checksum_ok.add(aid)
            return

        if rtype == "checksum_error":
            aid = str(data.get("asset_id") or "")
            if aid:
                self.checksum_error_assets.add(aid)
            return

        if rtype == "metadata_anomaly":
            pid = str(data.get("pair_id") or "")
            if pid:
                if data.get("quarantine"):
                    self.quarantined_pairs.add(pid)
                    self.suspect_tracker.quarantine(pid, reason="metadata_anomaly_quarantine")
                    self.pending_verify.pop(pid, None)
                elif data.get("stop_new_entries"):
                    self.stopped_pairs.add(pid)
            self._check_and_update_risk_halts(ts_ms)
            return

        if rtype == "meta_refresh_error":
            self.meta_fresh = False
            self.meta_valid_until_ms = ts_ms
            return

        if rtype == "settlement_confirmed":
            pid = str(data.get("pair_id") or "")
            if pid:
                p_sh = _parse_explicit_settlement_payout(data)
                if p_sh is not None:
                    if p_sh < ONE:
                        self.quarantined_pairs.add(pid)
                        self.suspect_tracker.quarantine(pid, reason="settlement_payout_mismatch")
                    self._settle_pair_positions(pid, p_sh, ts_ms)
            return

        if rtype == "tracked_pair_settlement":
            pid = str(data.get("pair_id") or "")
            if pid:
                sa = str(data.get("oracle_status_a") or "UNRESOLVED").upper()
                sb = str(data.get("oracle_status_b") or "UNRESOLVED").upper()
                if sa == "DISPUTED" or sb == "DISPUTED":
                    self.quarantined_pairs.add(pid)
                    self.suspect_tracker.quarantine(pid, reason="settlement_disputed")
                elif sa == "RESOLVED" and sb == "RESOLVED":
                    p_sh = _parse_explicit_settlement_payout(data)
                    if p_sh is not None:
                        if p_sh < ONE:
                            self.quarantined_pairs.add(pid)
                            self.suspect_tracker.quarantine(pid, reason="settlement_payout_mismatch")
                        self._settle_pair_positions(pid, p_sh, ts_ms)
            return

        if rtype == "meta_snapshot":
            req_start_ms_raw = data.get("request_start_ts_ms")
            req_start_ms = int(req_start_ms_raw) if req_start_ms_raw is not None else None
            verified_at_raw = data.get("verified_at_ts_ms")
            verified_at_ms = int(verified_at_raw) if verified_at_raw is not None else None
            meta_anchor_ms = ts_ms
            if verified_at_ms is not None:
                meta_anchor_ms = min(meta_anchor_ms, verified_at_ms)
            if req_start_ms is not None:
                meta_anchor_ms = min(meta_anchor_ms, req_start_ms)
            self.last_meta_ok_ms = meta_anchor_ms
            self.meta_valid_until_ms = meta_anchor_ms + self.meta_lease_max_age_ms
            self.meta_fresh = ts_ms <= self.meta_valid_until_ms

            for q_pid_raw in data.get("quarantined_pairs") or []:
                q_pid = str(q_pid_raw)
                if q_pid:
                    self.quarantined_pairs.add(q_pid)
                    self.suspect_tracker.quarantine(q_pid, reason="meta_snapshot_quarantined")
                    self.pending_verify.pop(q_pid, None)

            if data.get("pair_defs"):
                for pd in data["pair_defs"]:
                    self.known_pair_defs[str(pd["pair_id"])] = pd

            if "active_pair_ids" in data:
                oracle_states = data.get("oracle_states") or {}
                raw_pairs: list[dict[str, Any]] = []
                for raw_pid in data["active_pair_ids"] or []:
                    pid_s = str(raw_pid)
                    base_def = self.known_pair_defs.get(pid_s)
                    if base_def is None:
                        continue
                    ost = oracle_states.get(pid_s) or {}
                    raw_pairs.append(
                        {
                            **base_def,
                            "oracle_status_a": ost.get("oracle_status_a", "UNRESOLVED"),
                            "oracle_status_b": ost.get("oracle_status_b", "UNRESOLVED"),
                            "yes_payout_a": ost.get("yes_payout_a"),
                            "yes_payout_b": ost.get("yes_payout_b"),
                            "proposed_yes_payout_a": ost.get("proposed_yes_payout_a"),
                            "proposed_yes_payout_b": ost.get("proposed_yes_payout_b"),
                            "proposal_unverified_a": bool(ost.get("proposal_unverified_a", False)),
                            "proposal_unverified_b": bool(ost.get("proposal_unverified_b", False)),
                            "raw_outcome_prices_a": ost.get("raw_outcome_prices_a") or (),
                            "raw_outcome_prices_b": ost.get("raw_outcome_prices_b") or (),
                        }
                    )
            else:
                raw_pairs = data.get("pairs") or []

            new_pairs: dict[str, _SimPairMeta] = {}
            new_tok_map: dict[str, list[str]] = defaultdict(list)
            for pm in raw_pairs:
                end_dt_ms = _parse_iso_ts_ms(str(pm.get("end_date_iso") or ""))
                if end_dt_ms is None:
                    continue
                pid = str(pm["pair_id"])
                sa = str(pm.get("oracle_status_a") or "UNRESOLVED").upper()
                sb = str(pm.get("oracle_status_b") or "UNRESOLVED").upper()
                o_quar, o_stop, o_reason = _is_initial_oracle_violation(pm)
                if o_quar:
                    self.quarantined_pairs.add(pid)
                    self.suspect_tracker.quarantine(pid, reason=o_reason or "oracle_violation")
                elif o_stop:
                    self.stopped_pairs.add(pid)

                if sa == "RESOLVED" and sb == "RESOLVED" and pid not in self.quarantined_pairs:
                    clean_payout = _parse_clean_resolution_payout(pm)
                    if clean_payout is not None:
                        if clean_payout < ONE:
                            self.quarantined_pairs.add(pid)
                            self.suspect_tracker.quarantine(pid, reason="settlement_payout_mismatch")
                        self._settle_pair_positions(pid, clean_payout, ts_ms)

                l1_p = _params_from_meta(pm["leg1_params"])
                l2_p = _params_from_meta(pm["leg2_params"])
                l1_tok = str(pm["leg1_token_id"])
                l2_tok = str(pm["leg2_token_id"])
                if req_start_ms is None or req_start_ms >= self.tick_updated_at_ms.get(l1_tok, -1):
                    self.meta_tick_seq[l1_tok] = (l1_p.minimum_tick_size, order_idx)
                if req_start_ms is None or req_start_ms >= self.min_size_updated_at_ms.get(l1_tok, -1):
                    self.meta_min_size_seq[l1_tok] = (l1_p.minimum_order_size, order_idx)
                if req_start_ms is None or req_start_ms >= self.tick_updated_at_ms.get(l2_tok, -1):
                    self.meta_tick_seq[l2_tok] = (l2_p.minimum_tick_size, order_idx)
                if req_start_ms is None or req_start_ms >= self.min_size_updated_at_ms.get(l2_tok, -1):
                    self.meta_min_size_seq[l2_tok] = (l2_p.minimum_order_size, order_idx)

                meta = _SimPairMeta(
                    pair_id=pid,
                    cluster_key=str(pm["cluster_key"]),
                    end_date_ms=end_dt_ms,
                    leg1_token_id=l1_tok,
                    leg2_token_id=l2_tok,
                    leg1_params=l1_p,
                    leg2_params=l2_p,
                    rules_hash_a=str(pm["rules_hash_a"]),
                    rules_hash_b=str(pm["rules_hash_b"]),
                    oracle_status_a=sa,
                    oracle_status_b=sb,
                    oracle_clean=(not o_quar and not o_stop and pid not in self.quarantined_pairs),
                    raw_outcome_prices_a=tuple(str(x) for x in (pm.get("raw_outcome_prices_a") or [])),
                    raw_outcome_prices_b=tuple(str(x) for x in (pm.get("raw_outcome_prices_b") or [])),
                )
                new_pairs[pid] = meta
                new_tok_map[meta.leg1_token_id].append(pid)
                new_tok_map[meta.leg2_token_id].append(pid)

            self.pairs = new_pairs
            self.token_to_pairs = new_tok_map

            # R2-M1: Resolve pending SUSPECT_HOLD ONLY when request_start_ts_ms >= trig_ms (or ts_ms >= trig_ms + 60s)
            released_pids: list[str] = []
            for p_pid, (trig_ms, trig_seq, trig_rh_a, trig_rh_b) in sorted(self.pending_verify.items()):
                if req_start_ms is not None:
                    if req_start_ms < trig_ms:
                        continue
                elif ts_ms < trig_ms + 60_000:
                    continue

                curr_meta = self.pairs.get(p_pid)
                clean_ok = (
                    curr_meta is not None
                    and p_pid not in self.quarantined_pairs
                    and curr_meta.rules_hash_a == trig_rh_a
                    and curr_meta.rules_hash_b == trig_rh_b
                    and curr_meta.oracle_clean
                )
                dec = self.suspect_tracker.resolve_verification(
                    pair_id=p_pid,
                    ts_s=ts_ms / 1000.0,
                    rules_and_oracle_clean=clean_ok,
                    verified_at_s=ts_ms / 1000.0,
                    trigger_seq=trig_seq,
                )
                self.pending_verify.pop(p_pid, None)
                if dec.status == PairHoldStatus.QUARANTINED or not clean_ok:
                    self.quarantined_pairs.add(p_pid)
                elif dec.allow_entry:
                    released_pids.append(p_pid)

            self._check_and_update_risk_halts(ts_ms)
            if released_pids:
                self._evaluate_candidates_at(ts_ms, sorted(released_pids), count_rejects=False)
            return

        touched_tokens: set[str] = set()
        if rtype == "tick_size_change":
            aid = str(data.get("asset_id") or "")
            new_tick = data.get("new_tick_size")
            if aid and new_tick is not None:
                tick_val = Decimal(str(new_tick))
                st = self.books.setdefault(aid, LiveOrderBookState(aid))
                st.tick_size = tick_val
                self.tick_overrides[aid] = (tick_val, order_idx)
                self.tick_updated_at_ms[aid] = ts_ms
                if data.get("new_min_order_size") is not None:
                    min_val = Decimal(str(data["new_min_order_size"]))
                    st.min_order_size = min_val
                    self.min_size_overrides[aid] = (min_val, order_idx)
                    self.min_size_updated_at_ms[aid] = ts_ms
                touched_tokens.add(aid)

        elif rtype == "book_snapshot":
            aid = str(data.get("asset_id") or "")
            if not aid:
                return
            self.token_first_seen_ms.setdefault(aid, ts_ms)
            had_book = aid in self.books
            st = self.books.setdefault(aid, LiveOrderBookState(aid))
            prev_asks = (
                {p: sz for p, (sz, _) in st.asks.items()}
                if had_book
                else self.last_known_asks.pop(aid, {})
            )

            bids = tuple(
                BookLevel(Decimal(str(p)), Decimal(str(s)), int(f))
                for p, s, f in (data.get("bids") or [])
            )
            asks = tuple(
                BookLevel(Decimal(str(p)), Decimal(str(s)), int(f))
                for p, s, f in (data.get("asks") or [])
            )
            snap_tick = Decimal(str(data["tick_size"])) if data.get("tick_size") is not None else None
            snap_min_sz = Decimal(str(data["min_order_size"])) if data.get("min_order_size") is not None else None
            if snap_tick is not None:
                self.tick_overrides[aid] = (snap_tick, order_idx)
            if snap_min_sz is not None:
                self.min_size_overrides[aid] = (snap_min_sz, order_idx)

            is_resync = str(data.get("source") or "") in ("ws_resync", "rest_resync")
            st.apply_snapshot(
                OrderBookSnapshot(
                    asset_id=aid,
                    bids=bids,
                    asks=asks,
                    timestamp_ms=int(data.get("timestamp_ms") or ts_ms),
                    book_hash=str(data.get("book_hash") or ""),
                    tick_size=snap_tick,
                    min_order_size=snap_min_sz,
                ),
                ts_ms,
                preserve_stability=not is_resync,
            )
            for t_aid, pr in list(self.consumed_ask_depth.keys()):
                if t_aid != aid:
                    continue
                if pr not in st.asks:
                    self.consumed_ask_depth.pop((aid, pr), None)
                else:
                    new_sz = st.asks[pr][0]
                    prev_sz = prev_asks.get(pr, ZERO)
                    self.consumed_ask_depth[(aid, pr)] = min(
                        self.consumed_ask_depth[(aid, pr)],
                        min(prev_sz, new_sz),
                    )

            if self.cfg.pricing.level_stability_ms > 0 and (
                any(f_ts == ts_ms for _, f_ts in st.asks.values())
                or any(f_ts == ts_ms for _, f_ts in st.bids.values())
            ):
                self._schedule_stability_wake(aid, ts_ms + self.cfg.pricing.level_stability_ms)
            touched_tokens.add(aid)

        elif rtype == "book_delta":
            for ch in data.get("changes") or []:
                aid = str(ch.get("asset_id") or "")
                if not aid:
                    continue
                self.token_first_seen_ms.setdefault(aid, ts_ms)
                side = str(ch.get("side") or "")
                price = Decimal(str(ch["price"]))
                size = Decimal(str(ch["size"]))
                had_book = aid in self.books
                st = self.books.setdefault(aid, LiveOrderBookState(aid))
                is_bid = side.upper() in ("BUY", "BID", "BIDS")
                if is_bid:
                    prev_ask_sz = ZERO
                elif price in st.asks:
                    prev_ask_sz = st.asks[price][0]
                elif not had_book:
                    prev_ask_sz = self.last_known_asks.get(aid, {}).get(price, ZERO)
                else:
                    prev_ask_sz = ZERO

                st.apply_level_delta(
                    side=side,
                    price=price,
                    size=size,
                    ts_ms=ts_ms,
                )
                if is_bid:
                    if (
                        self.cfg.pricing.level_stability_ms > 0
                        and price in st.bids
                        and st.bids[price][1] == ts_ms
                    ):
                        self._schedule_stability_wake(aid, ts_ms + self.cfg.pricing.level_stability_ms)
                else:
                    key_ap = (aid, price)
                    if size <= ZERO:
                        self.consumed_ask_depth.pop(key_ap, None)
                    elif key_ap in self.consumed_ask_depth:
                        if size < prev_ask_sz:
                            self.consumed_ask_depth[key_ap] = min(self.consumed_ask_depth[key_ap], size)
                        else:
                            self.consumed_ask_depth[key_ap] = min(self.consumed_ask_depth[key_ap], prev_ask_sz)
                    if (
                        self.cfg.pricing.level_stability_ms > 0
                        and price in st.asks
                        and st.asks[price][1] == ts_ms
                    ):
                        self._schedule_stability_wake(aid, ts_ms + self.cfg.pricing.level_stability_ms)

                touched_tokens.add(aid)
        else:
            return

        seen_pid: set[str] = set()
        for aid in sorted(touched_tokens):
            for pid in self.token_to_pairs.get(aid, ()):
                seen_pid.add(pid)
        candidate_pids = sorted(seen_pid)

        self._evaluate_candidates_at(ts_ms, candidate_pids, count_rejects=True)

    def finish(self) -> dict[str, Any]:
        self._process_timers_before(self.end_ms + 1)
        self._advance_time(self.end_ms)

        denom_days = (Decimal(self.duration_ms) / _MS_PER_DAY) if self.duration_ms > 0 else ZERO

        # 1. Cash-realized matured daily rate
        matured_realized_daily = (self.matured_net_profit / denom_days) if denom_days > ZERO else ZERO

        # 2. Pro-rata accrued daily rate & §7.2 steady-state daily rate (R2-B2: zero accrual for zombie unsettled past maturity!)
        pro_rata_total = ZERO
        net_for_rdep = ZERO
        weighted_capital_years = ZERO
        for pos in self.executed_positions:
            if pos.settled:
                pos_span_ms = max(1, pos.maturity_ts_ms - pos.entry_ts_ms)
                t_rem_years = Decimal(pos_span_ms) / _MS_PER_YEAR
                weighted_capital_years += pos.cost_usdc * t_rem_years
                pro_rata_total += pos.realized_net_profit_usdc
                net_for_rdep += pos.realized_net_profit_usdc
            elif pos.pair_id in self.quarantined_pairs:
                # CX-9 (POC #77/#189/#190): Quarantined unsettled position accrues conservative loss <= $0, never positive!
                floor_val = self._quarantined_pos_floor_value(pos, self.end_ms)
                unrealized_pnl = min(ZERO, floor_val - pos.cost_usdc)
                pos_span_ms = max(1, max(self.end_ms, pos.maturity_ts_ms) - pos.entry_ts_ms)
                t_rem_years = Decimal(pos_span_ms) / _MS_PER_YEAR
                weighted_capital_years += pos.cost_usdc * t_rem_years
                pro_rata_total += unrealized_pnl
                net_for_rdep += unrealized_pnl
            elif self.end_ms > pos.maturity_ts_ms:
                # Past-maturity unsettled zombie position -> accrues $0!
                pos_span_ms = max(1, self.end_ms - pos.entry_ts_ms)
                t_rem_years = Decimal(pos_span_ms) / _MS_PER_YEAR
                weighted_capital_years += pos.cost_usdc * t_rem_years
            else:
                pos_span_ms = max(1, pos.maturity_ts_ms - pos.entry_ts_ms)
                t_rem_years = Decimal(pos_span_ms) / _MS_PER_YEAR
                weighted_capital_years += pos.cost_usdc * t_rem_years
                ov_start = max(self.start_ms, pos.entry_ts_ms)
                ov_end = min(self.end_ms, pos.maturity_ts_ms)
                overlap_ms = max(0, ov_end - ov_start)
                frac = min(ONE, Decimal(overlap_ms) / Decimal(pos_span_ms))
                pro_rata_total += pos.expected_net_profit_usdc * frac
                net_for_rdep += pos.expected_net_profit_usdc

        pro_rata_accrued_daily = (pro_rata_total / denom_days) if denom_days > ZERO else ZERO

        if self.duration_ms > 0 and self.initial_nav > ZERO:
            avg_deployed_usdc = self.deployed_time_ms / Decimal(self.duration_ms)
            u_bar = avg_deployed_usdc / self.initial_nav
        else:
            avg_deployed_usdc = ZERO
            u_bar = ZERO
        r_dep = (net_for_rdep / weighted_capital_years) if weighted_capital_years > ZERO else ZERO
        steady_state_daily = (
            (self.initial_nav * u_bar * r_dep / Decimal("365")) if self.duration_ms > 0 else ZERO
        )

        upfront_booked_daily = (
            (self.total_expected_net_profit / denom_days) if denom_days > ZERO else ZERO
        )
        daily_raw_edge = (self.total_raw_edge / denom_days) if denom_days > ZERO else ZERO

        effective_daily_net = min(pro_rata_accrued_daily, steady_state_daily)

        avg_rtt = round(sum(self.all_rtts) / len(self.all_rtts), 2) if self.all_rtts else self.default_rtt_ms
        p95_rtt_all = (
            round(_p95_rtt(deque(self.all_rtts), self.default_rtt_ms), 2)
            if self.all_rtts
            else self.default_rtt_ms
        )
        cov_frac = (self.covered_ms / self.duration_ms) if self.duration_ms > 0 else 0.0
        max_gap_s = self.max_blind_gap_ms / 1000.0
        final_nav_c, _ = self._current_nav_and_deployed(self.end_ms)
        past_maturity_unsettled = sum(1 for p in self.open_positions if self.end_ms >= p.maturity_ts_ms)
        traded_tokens_missing_checksum = sorted(self.traded_tokens - self.tokens_with_checksum_ok)
        checksum_coverage_ok = (
            (self.total_checksum_ok_events > 0 and not traded_tokens_missing_checksum)
            if self.duration_ms > self.checksum_max_age_ms
            else True
        )

        return {
            "scenario": self.prior.name,
            "p_miss": str(self.prior.p_miss),
            "l_miss_usdc": str(self.prior.l_miss_usdc),
            "p_m": str(self.p_m),
            "latency_deduction": self.apply_latency_deduction,
            "avg_measured_rtt_ms": avg_rtt,
            "p95_measured_rtt_ms": p95_rtt_all,
            "duration_days": round(self.duration_days, 4),
            "duration_ms": self.duration_ms,
            "effective_coverage_frac": round(cov_frac, 6),
            "covered_ms": self.covered_ms,
            "max_blind_gap_s": round(max_gap_s, 3),
            "max_blind_gap_ms": self.max_blind_gap_ms,
            "initial_nav_usdc": str(self.initial_nav),
            "final_conservative_nav_usdc": str(final_nav_c.quantize(Decimal("0.01"))),
            "_exact_final_nav_usdc": str(final_nav_c),
            "trades_executed": self.trades_executed,
            "matured_positions": self.matured_positions,
            "open_positions_at_end": len(self.open_positions),
            "pending_settlement_past_maturity": past_maturity_unsettled,
            "post_24h_fresh_opportunities_count": self.post_24h_fresh_opportunities_count,
            "post_24h_trades_executed": self.post_24h_trades_executed,
            "total_checksum_ok_events": self.total_checksum_ok_events,
            "traded_tokens_count": len(self.traded_tokens),
            "traded_tokens_with_checksum_ok_count": len(self.traded_tokens & self.tokens_with_checksum_ok),
            "traded_tokens_missing_checksum": traded_tokens_missing_checksum,
            "checksum_coverage_ok": checksum_coverage_ok,
            "total_deployed_volume_usdc": str(self.total_capital_deployed_volume.quantize(Decimal("0.01"))),
            "peak_deployed_usdc": str(self.peak_deployed_usdc.quantize(Decimal("0.01"))),
            "avg_utilization": str(u_bar.quantize(Decimal("0.0001"))),
            "realized_deployed_apy": str(r_dep.quantize(Decimal("0.0001"))),
            "total_expected_net_profit_usdc": str(self.total_expected_net_profit.quantize(Decimal("0.0001"))),
            "matured_expected_net_profit_usdc": str(self.matured_net_profit.quantize(Decimal("0.0001"))),
            "matured_realized_daily_usdc": str(matured_realized_daily.quantize(Decimal("0.0001"))),
            "pro_rata_accrued_daily_usdc": str(pro_rata_accrued_daily.quantize(Decimal("0.0001"))),
            "steady_state_daily_usdc": str(steady_state_daily.quantize(Decimal("0.0001"))),
            "upfront_booked_daily_usdc": str(upfront_booked_daily.quantize(Decimal("0.0001"))),
            "effective_daily_net_profit_usdc": str(effective_daily_net.quantize(Decimal("0.0001"))),
            "daily_expected_net_profit_usdc": str(effective_daily_net.quantize(Decimal("0.0001"))),
            "_exact_effective_daily_usdc": str(effective_daily_net),
            "total_raw_hedged_edge_usdc": str(self.total_raw_edge.quantize(Decimal("0.0001"))),
            "daily_raw_hedged_edge_usdc": str(daily_raw_edge.quantize(Decimal("0.0001"))),
            "suspect_hold_triggers": self.suspect_triggers,
            "risk_halted": self.halted_risk,
            "risk_halt_reason": self.risk_halt_reason,
            "top_reject_reasons": dict(sorted(self.reject_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]),
        }


def simulate_single_scenario(
    records: list[dict[str, Any]],
    *,
    cfg: AppConfig,
    p_m: Decimal,
    prior: MissPrior,
    apply_latency_deduction: bool,
    ask_timeline: dict[str, tuple[list[int], list[dict[Decimal, Decimal]]]],
    default_rtt_ms: float = 200.0,
    taint_intervals: dict[str, list[tuple[int, int | None]]] | None = None,
) -> dict[str, Any]:
    """Run full-state Phase-3 $2,000 portfolio replay for one (prior, latency_mode) scenario."""
    if not records:
        return _empty_scenario_result(
            cfg=cfg,
            p_m=p_m,
            prior=prior,
            apply_latency_deduction=apply_latency_deduction,
            default_rtt_ms=default_rtt_ms,
        )

    resolved_taint_intervals = (
        taint_intervals if taint_intervals is not None else _build_taint_intervals(records)
    )
    start_ms = int(records[0]["ts_ms"])
    end_ms = int(records[-1]["ts_ms"])

    def _future_asks_from_timeline(asset_id: str, eval_ts_ms: int, window_ms: int) -> list[dict[Decimal, Decimal]]:
        if window_ms <= 0:
            return []
        entry = ask_timeline.get(asset_id)
        if entry is None:
            return []
        ts_list, asks_list = entry
        idx_start = bisect_right(ts_list, eval_ts_ms)
        idx_end = bisect_right(ts_list, eval_ts_ms + window_ms)
        if idx_start >= idx_end:
            return []
        return asks_list[idx_start:idx_end]

    stepper = _ScenarioStepper(
        cfg=cfg,
        p_m=p_m,
        prior=prior,
        apply_latency_deduction=apply_latency_deduction,
        default_rtt_ms=default_rtt_ms,
        taint_intervals=resolved_taint_intervals,
        start_ms=start_ms,
        end_ms=end_ms,
        future_asks_fn=_future_asks_from_timeline,
    )
    for order_idx, rec in enumerate(records):
        stepper.step(order_idx, rec)
    return stepper.finish()


def _inspect_stream_sessions(records: list[dict[str, Any]]) -> tuple[bool, bool, set[str]]:
    sessions = [r for r in records if r.get("type") == "session_start"]
    if not sessions:
        return False, False, set()
    all_frozen = all((r.get("data") or {}).get("freeze_verified") is True for r in sessions)
    shas = {
        str((r.get("data") or {}).get("parser_sha256") or "")
        for r in sessions
        if (r.get("data") or {}).get("parser_sha256")
    }
    return True, all_frozen, shas


def _extract_gate0a_pm(g0a: dict[str, Any], *, floor: Decimal) -> Decimal:
    th = g0a.get("temporal_holdout")
    if isinstance(th, dict) and "out_of_sample_conservative" in th:
        pm = Decimal(str(th["out_of_sample_conservative"]["p_m_effective"]))
        if "out_of_sample_resolved" in th:
            pm = max(pm, Decimal(str(th["out_of_sample_resolved"]["p_m_effective"])))
    else:
        pm = Decimal(str(g0a["conservative_with_disputed"]["p_m_effective"]))
    if g0a.get("final_p_m_effective") is not None:
        pm = max(pm, Decimal(str(g0a["final_p_m_effective"])))
    return max(floor, pm)


def _finalize_gate0b_report(
    *,
    scenarios: list[dict[str, Any]],
    baseline_lat: dict[str, Any] | None,
    records_replayed: int,
    cfg: AppConfig,
    effective_p_m: Decimal,
    gate0a_report: dict[str, Any] | None,
    load_stats: dict[str, int] | None,
    allow_standalone_dev: bool,
    has_session_start: bool,
    all_sessions_frozen: bool,
    stream_shas: set[str],
) -> dict[str, Any]:
    duration_ms = int(baseline_lat["duration_ms"]) if baseline_lat else 0
    duration_days = baseline_lat["duration_days"] if baseline_lat else 0.0
    covered_ms = int(baseline_lat["covered_ms"]) if baseline_lat else 0
    max_blind_gap_ms = int(baseline_lat["max_blind_gap_ms"]) if baseline_lat else 0
    cov_frac = baseline_lat["effective_coverage_frac"] if baseline_lat else 0.0
    max_gap_s = baseline_lat["max_blind_gap_s"] if baseline_lat else 0.0
    total_checksum_ok = int(baseline_lat["total_checksum_ok_events"]) if baseline_lat else 0
    baseline_checksum_cov_ok = bool(baseline_lat.get("checksum_coverage_ok", False)) if baseline_lat else False
    missing_cs_toks = baseline_lat.get("traded_tokens_missing_checksum", []) if baseline_lat else []
    post_24h_trades = int(baseline_lat["post_24h_trades_executed"]) if baseline_lat else 0
    matured_positions_cnt = int(baseline_lat["matured_positions"]) if baseline_lat else 0
    zombie_unsettled = int(baseline_lat["pending_settlement_past_maturity"]) if baseline_lat else 0
    baseline_risk_halted = bool(baseline_lat.get("risk_halted")) if baseline_lat else False
    baseline_risk_reason = str(baseline_lat.get("risk_halt_reason") or "") if baseline_lat else ""
    baseline_final_nav = (
        Decimal(str(baseline_lat.get("_exact_final_nav_usdc", baseline_lat["final_conservative_nav_usdc"])))
        if baseline_lat
        else cfg.gate0b.sim_initial_nav_usdc
    )

    baseline_daily_exact = (
        Decimal(str(baseline_lat["_exact_effective_daily_usdc"]))
        if baseline_lat and "_exact_effective_daily_usdc" in baseline_lat
        else ZERO
    )
    baseline_daily_disp = Decimal(baseline_lat["effective_daily_net_profit_usdc"]) if baseline_lat else ZERO
    min_daily = cfg.gate0b.min_daily_net_profit_usdc
    req_days = cfg.gate0b.required_duration_days
    req_duration_ms = int(round(req_days * 86_400_000.0))
    min_cov_dec = Decimal(str(cfg.gate0b.min_coverage_frac))
    actual_cov_dec = (Decimal(covered_ms) / Decimal(duration_ms)) if duration_ms > 0 else ZERO
    max_gap_ms_allowed = int(round(cfg.gate0b.max_gap_s * 1000.0))
    checksum_req_window_ms = 2 * int(cfg.pricing.rest_checksum_interval_s) * 1000

    stream_parser_sha = (
        sorted(stream_shas)[0]
        if len(stream_shas) == 1
        else (",".join(sorted(stream_shas)) if stream_shas else None)
    )
    g0a_final_verdict = str(gate0a_report.get("final_verdict") or "") if gate0a_report is not None else None
    g0a_parser_sha = str(gate0a_report.get("parser_sha256") or "") if gate0a_report is not None else None

    if effective_p_m >= ONE:
        verdict = "NO-GO"
        reason = f"gate0a_not_go: invalid_pm_ge_1 (p_m={effective_p_m} >= 1)"
    elif gate0a_report is not None and (
        g0a_final_verdict != "GO" or gate0a_report.get("freeze_verified") is not True
    ):
        verdict = "NO-GO"
        reason = f"gate0a_not_go (final_verdict={g0a_final_verdict!r}, freeze_verified={gate0a_report.get('freeze_verified')})"
    elif (
        g0a_parser_sha
        and stream_shas
        and stream_shas != {g0a_parser_sha}
    ):
        verdict = "NO-GO"
        reason = f"gate0a_parser_sha256_mismatch (gate0a={g0a_parser_sha[:12]}, stream={stream_parser_sha})"
    elif duration_ms < req_duration_ms:
        verdict = "INSUFFICIENT_DURATION"
        reason = (
            f"Recorded span {duration_days:.2f}d < required {req_days:.1f}d "
            f"(provisional baseline+latency daily net = ${baseline_daily_disp}/day vs threshold ${min_daily}/day)"
        )
    elif actual_cov_dec < min_cov_dec or max_blind_gap_ms > max_gap_ms_allowed:
        verdict = "INSUFFICIENT_COVERAGE"
        reason = (
            f"Coverage {float(actual_cov_dec):.4f} < {cfg.gate0b.min_coverage_frac:.2f} "
            f"or max blind gap {max_gap_s:.1f}s > {cfg.gate0b.max_gap_s:.1f}s"
        )
    elif duration_ms > checksum_req_window_ms and (total_checksum_ok == 0 or not baseline_checksum_cov_ok):
        verdict = "INSUFFICIENT_COVERAGE"
        if total_checksum_ok == 0:
            reason = "missing_rest_checksum_verification (0 matched checksum_result events over multi-minute stream)"
        else:
            reason = f"missing_per_token_rest_checksum_verification (traded_tokens_missing_checksum={missing_cs_toks})"
    elif baseline_risk_halted or baseline_final_nav < cfg.gate0b.sim_initial_nav_usdc:
        verdict = "NO-GO"
        reason = (
            f"risk_halted_or_nav_drawdown (risk_halted={baseline_risk_halted}, "
            f"risk_halt_reason={baseline_risk_reason!r}, final_nav={baseline_final_nav}, initial_nav={cfg.gate0b.sim_initial_nav_usdc})"
        )
    elif zombie_unsettled > 0:
        verdict = "NO-GO"
        reason = f"unsettled_past_maturity_positions={zombie_unsettled} (zombie positions cannot qualify for GO)"
    elif matured_positions_cnt < 1:
        verdict = "NO-GO"
        reason = "INSUFFICIENT_MATURED_SETTLEMENTS (matured_positions=0; formal GO requires >= 1 matured settlement)"
    elif post_24h_trades < 1:
        verdict = "NO-GO"
        reason = f"post_24h_trades_executed={post_24h_trades} < 1 (initial-stock-only distortion rejected)"
    elif baseline_daily_exact < min_daily:
        verdict = "NO-GO"
        reason = f"Baseline+latency effective daily net profit ${baseline_daily_disp}/day < ${min_daily}/day threshold (§7.3)"
    elif gate0a_report is None:
        if allow_standalone_dev:
            verdict = "DEV_STANDALONE"
            reason = "Standalone dev mode without Gate 0A report (provisional simulation passed; formal GO blocked)"
        else:
            verdict = "NO-GO"
            reason = "missing_gate0a_report (formal Gate 0B GO requires verified Gate 0A GO report)"
    elif not has_session_start or not all_sessions_frozen:
        if allow_standalone_dev:
            verdict = "DEV_STANDALONE"
            reason = "Unfrozen or missing session_start in standalone dev mode (formal GO blocked)"
        else:
            verdict = "NO-GO"
            reason = "unfrozen_or_missing_session_start (every session_start must have freeze_verified=True)"
    elif not g0a_parser_sha or stream_shas != {g0a_parser_sha}:
        verdict = "NO-GO"
        reason = "gate0a_parser_sha256_mismatch"
    elif allow_standalone_dev:
        verdict = "DEV_STANDALONE"
        reason = "Standalone dev flag set (formal GO blocked)"
    else:
        verdict = "GO"
        reason = (
            f"Recorded {duration_days:.2f}d >= {req_days:.1f}d, coverage={cov_frac:.4f}, "
            f"post_24h_trades={post_24h_trades}, and baseline+latency effective daily net ${baseline_daily_disp}/day >= ${min_daily}/day"
        )

    clean_scenarios = [
        {k: v for k, v in sc.items() if not k.startswith("_")}
        for sc in scenarios
    ]

    return {
        "blueprint_version": cfg.blueprint_version,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "records_replayed": records_replayed,
        "load_stats": load_stats or {},
        "recorded_duration_days": duration_days,
        "required_duration_days": req_days,
        "effective_coverage_frac": cov_frac,
        "min_coverage_frac": cfg.gate0b.min_coverage_frac,
        "max_blind_gap_s": max_gap_s,
        "max_gap_s_allowed": cfg.gate0b.max_gap_s,
        "p_m_input": str(effective_p_m),
        "gate0a_final_verdict": g0a_final_verdict,
        "gate0a_parser_sha256": g0a_parser_sha,
        "stream_parser_sha256": stream_parser_sha,
        "stream_freeze_verified": all_sessions_frozen,
        "elimination_threshold_daily_usdc": str(min_daily),
        "verdict": verdict,
        "reason": reason,
        "scenarios": clean_scenarios,
    }


def run_gate0b_simulation(
    records: list[dict[str, Any]],
    *,
    cfg: AppConfig,
    p_m: Decimal,
    default_rtt_ms: float = 200.0,
    gate0a_report: dict[str, Any] | None = None,
    load_stats: dict[str, int] | None = None,
    allow_standalone_dev: bool = False,
) -> dict[str, Any]:
    """Run the complete §7.3 Gate 0B sensitivity grid and compute Elimination Gate 2 verdict."""
    effective_p_m = max(cfg.pricing.p_m_floor, p_m)
    if gate0a_report is not None:
        effective_p_m = max(effective_p_m, _extract_gate0a_pm(gate0a_report, floor=cfg.pricing.p_m_floor))

    ask_timeline = _build_ask_timeline(records)
    taint_intervals = _build_taint_intervals(records)
    scenarios: list[dict[str, Any]] = []
    baseline_lat: dict[str, Any] | None = None

    for prior_name in ("baseline", "stress", "optimistic_ref"):
        prior = cfg.gate0b.prior_grid.get(prior_name)
        if prior is None:
            continue
        for lat_flag in (True, False):
            res = simulate_single_scenario(
                records,
                cfg=cfg,
                p_m=effective_p_m,
                prior=prior,
                apply_latency_deduction=lat_flag,
                ask_timeline=ask_timeline,
                default_rtt_ms=default_rtt_ms,
                taint_intervals=taint_intervals,
            )
            scenarios.append(res)
            if prior_name == "baseline" and lat_flag:
                baseline_lat = res

    has_session_start, all_sessions_frozen, stream_shas = _inspect_stream_sessions(records)
    return _finalize_gate0b_report(
        scenarios=scenarios,
        baseline_lat=baseline_lat,
        records_replayed=len(records),
        cfg=cfg,
        effective_p_m=effective_p_m,
        gate0a_report=gate0a_report,
        load_stats=load_stats,
        allow_standalone_dev=allow_standalone_dev,
        has_session_start=has_session_start,
        all_sessions_frozen=all_sessions_frozen,
        stream_shas=stream_shas,
    )


@dataclass
class _Pass1ScanResult:
    monotonic_ok: bool
    records_count: int
    load_stats: dict[str, int]
    start_ms: int
    end_ms: int
    taint_intervals: dict[str, list[tuple[int, int | None]]]
    has_session_start: bool
    all_sessions_frozen: bool
    stream_shas: set[str]


def _pass1_scan_files(file_list: list[Path]) -> _Pass1ScanResult:
    """Lightweight O(1)-memory Pass 1 scan for seq monotonicity, bounds, taints, and session headers."""
    truncated_tail_lines = 0
    files_read = 0
    records_count = 0
    monotonic_ok = True

    start_ms = 0
    end_ms = 0

    has_session_start = False
    all_sessions_frozen = True
    stream_shas: set[str] = set()
    open_taint: dict[str, int] = {}
    intervals: dict[str, list[tuple[int, int | None]]] = defaultdict(list)

    last_run_id: str | None = None
    prev_seq_in_session: int | None = None
    prev_file_max_seq = 0

    for p in file_list:
        files_read += 1
        file_first_seq: int | None = None
        file_max_seq = prev_file_max_seq
        opener = gzip.open if p.suffix == ".gz" else open
        try:
            with opener(p, "rt", encoding="utf-8") as fh:
                while True:
                    try:
                        line = fh.readline()
                    except (EOFError, OSError, gzip.BadGzipFile):
                        truncated_tail_lines += 1
                        break
                    if not line:
                        break
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        rec = json.loads(stripped)
                    except json.JSONDecodeError:
                        truncated_tail_lines += 1
                        continue
                    if not isinstance(rec, dict):
                        continue

                    rtype = str(rec.get("type") or "")
                    cur_seq = int(rec["seq"]) if ("seq" in rec and rec["seq"] is not None) else None
                    cur_ts_ms = int(rec["ts_ms"]) if ("ts_ms" in rec and rec["ts_ms"] is not None) else 0

                    if rtype == "session_start":
                        data = rec.get("data") or {}
                        has_session_start = True
                        if data.get("freeze_verified") is not True:
                            all_sessions_frozen = False
                        psha = data.get("parser_sha256")
                        if psha:
                            stream_shas.add(str(psha))
                        run_id = str(data.get("run_id") or "")
                        if records_count > 0 and (not run_id or run_id != last_run_id):
                            prev_seq_in_session = None
                        last_run_id = run_id or last_run_id
                        file_first_seq = None
                    elif rtype in ("book_taint", "checksum_result"):
                        data = rec.get("data") or {}
                        _update_taint_state(rtype, cur_ts_ms, data, open_taint, intervals)

                    if cur_seq is None:
                        monotonic_ok = False
                    else:
                        if rtype != "session_start" and file_first_seq is None:
                            file_first_seq = cur_seq
                            if records_count > 0 and prev_file_max_seq > 0 and cur_seq <= prev_file_max_seq:
                                prev_seq_in_session = None
                        if prev_seq_in_session is not None and cur_seq <= prev_seq_in_session:
                            monotonic_ok = False
                        prev_seq_in_session = cur_seq
                        file_max_seq = max(file_max_seq, cur_seq)

                    if records_count > 0 and cur_ts_ms < end_ms:
                        monotonic_ok = False
                    if records_count == 0:
                        start_ms = cur_ts_ms
                    end_ms = cur_ts_ms
                    records_count += 1
        except (EOFError, OSError, gzip.BadGzipFile):
            truncated_tail_lines += 1
        prev_file_max_seq = max(prev_file_max_seq, file_max_seq)

    if not has_session_start:
        all_sessions_frozen = False

    for aid, start_t in open_taint.items():
        intervals[aid].append((start_t, None))

    return _Pass1ScanResult(
        monotonic_ok=monotonic_ok,
        records_count=records_count,
        load_stats={"files_read": files_read, "truncated_tail_lines": truncated_tail_lines},
        start_ms=start_ms,
        end_ms=end_ms,
        taint_intervals=dict(intervals),
        has_session_start=has_session_start,
        all_sessions_frozen=all_sessions_frozen,
        stream_shas=stream_shas,
    )


def _iter_records_from_files(file_list: list[Path]) -> Iterable[tuple[int, dict[str, Any]]]:
    """Stream valid JSON dict records one-by-one from sorted JSONL[.gz] files."""
    order_idx = 0
    for p in file_list:
        opener = gzip.open if p.suffix == ".gz" else open
        try:
            with opener(p, "rt", encoding="utf-8") as fh:
                while True:
                    try:
                        line = fh.readline()
                    except (EOFError, OSError, gzip.BadGzipFile):
                        break
                    if not line:
                        break
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        rec = json.loads(stripped)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    yield order_idx, rec
                    order_idx += 1
        except (EOFError, OSError, gzip.BadGzipFile):
            continue


def _update_lookahead_asks(
    rec: dict[str, Any],
    ts_ms: int,
    ask_states: dict[str, dict[Decimal, Decimal]],
    lookahead_asks: dict[str, deque[tuple[int, dict[Decimal, Decimal]]]],
) -> None:
    rtype = rec.get("type")
    data = rec.get("data") or {}
    if rtype == "session_start":
        for aid in sorted(ask_states):
            lookahead_asks[aid].append((ts_ms, {}))
        ask_states.clear()
    elif rtype == "ws_unsubscribe":
        for tok in data.get("assets_ids") or []:
            t_str = str(tok)
            if t_str in ask_states:
                ask_states.pop(t_str, None)
                lookahead_asks[t_str].append((ts_ms, {}))
    elif rtype == "book_snapshot":
        aid = str(data.get("asset_id") or "")
        if not aid:
            return
        asks_map = {Decimal(str(p)): Decimal(str(s)) for p, s, _ in (data.get("asks") or [])}
        ask_states[aid] = asks_map
        lookahead_asks[aid].append((ts_ms, dict(asks_map)))
    elif rtype == "book_delta":
        touched_asks: set[str] = set()
        for ch in data.get("changes") or []:
            aid = str(ch.get("asset_id") or "")
            if not aid:
                continue
            side = str(ch.get("side") or "")
            if side.upper() not in ("BUY", "BID", "BIDS"):
                asks_map = ask_states.setdefault(aid, {})
                pr = Decimal(str(ch["price"]))
                sz = Decimal(str(ch["size"]))
                if sz <= ZERO:
                    asks_map.pop(pr, None)
                else:
                    asks_map[pr] = sz
                touched_asks.add(aid)
        for aid in sorted(touched_asks):
            lookahead_asks[aid].append((ts_ms, dict(ask_states[aid])))


def run_gate0b_simulation_from_files(
    paths: Iterable[Path],
    *,
    cfg: AppConfig,
    p_m: Decimal,
    default_rtt_ms: float = 200.0,
    gate0a_report: dict[str, Any] | None = None,
    allow_standalone_dev: bool = False,
) -> dict[str, Any]:
    """O(1)-memory streaming Gate 0B simulation over JSONL[.gz] recording files."""
    file_list = sorted(paths)
    effective_p_m = max(cfg.pricing.p_m_floor, p_m)
    if gate0a_report is not None:
        effective_p_m = max(effective_p_m, _extract_gate0a_pm(gate0a_report, floor=cfg.pricing.p_m_floor))

    scan = _pass1_scan_files(file_list)
    if not scan.monotonic_ok:
        records, load_stats = load_recorded_events_with_stats(file_list)
        return run_gate0b_simulation(
            records,
            cfg=cfg,
            p_m=p_m,
            default_rtt_ms=default_rtt_ms,
            gate0a_report=gate0a_report,
            load_stats=load_stats,
            allow_standalone_dev=allow_standalone_dev,
        )

    scenario_specs: list[tuple[str, MissPrior, bool]] = []
    for prior_name in ("baseline", "stress", "optimistic_ref"):
        prior = cfg.gate0b.prior_grid.get(prior_name)
        if prior is None:
            continue
        for lat_flag in (True, False):
            scenario_specs.append((prior_name, prior, lat_flag))

    if scan.records_count == 0:
        scenarios: list[dict[str, Any]] = []
        baseline_lat: dict[str, Any] | None = None
        for prior_name, prior, lat_flag in scenario_specs:
            res = _empty_scenario_result(
                cfg=cfg,
                p_m=effective_p_m,
                prior=prior,
                apply_latency_deduction=lat_flag,
                default_rtt_ms=default_rtt_ms,
            )
            scenarios.append(res)
            if prior_name == "baseline" and lat_flag:
                baseline_lat = res
        return _finalize_gate0b_report(
            scenarios=scenarios,
            baseline_lat=baseline_lat,
            records_replayed=0,
            cfg=cfg,
            effective_p_m=effective_p_m,
            gate0a_report=gate0a_report,
            load_stats=scan.load_stats,
            allow_standalone_dev=allow_standalone_dev,
            has_session_start=scan.has_session_start,
            all_sessions_frozen=scan.all_sessions_frozen,
            stream_shas=scan.stream_shas,
        )

    lookahead_ms = max(
        10_000,
        int(
            2.0 * max(float(cfg.pricing.ws_ping_max_rtt_ms), float(default_rtt_ms))
            + 2 * cfg.gate0b.rest_order_latency_ms
            + cfg.gate0b.latency_extra_ms
            + 1_000
        ),
    )

    rec_iter = iter(_iter_records_from_files(file_list))
    pending: deque[tuple[int, dict[str, Any]]] = deque()
    lookahead_ask_states: dict[str, dict[Decimal, Decimal]] = {}
    lookahead_asks: dict[str, deque[tuple[int, dict[Decimal, Decimal]]]] = defaultdict(deque)
    eof = False
    last_buffered_ts_ms = scan.start_ms

    def _fill_lookahead(target_ts_ms: int) -> None:
        nonlocal eof, last_buffered_ts_ms
        limit_ts = target_ts_ms + lookahead_ms
        while not eof and (not pending or last_buffered_ts_ms <= limit_ts):
            try:
                item = next(rec_iter)
            except StopIteration:
                eof = True
                break
            _, rec_item = item
            r_ts = int(rec_item.get("ts_ms", 0))
            _update_lookahead_asks(rec_item, r_ts, lookahead_ask_states, lookahead_asks)
            pending.append(item)
            last_buffered_ts_ms = r_ts

    def _future_asks(asset_id: str, eval_ts_ms: int, window_ms: int) -> list[dict[Decimal, Decimal]]:
        if window_ms <= 0:
            return []
        dq = lookahead_asks.get(asset_id)
        if not dq:
            return []
        hi = eval_ts_ms + window_ms
        return [asks_map for t_k, asks_map in dq if eval_ts_ms < t_k <= hi]

    steppers: list[tuple[str, bool, _ScenarioStepper]] = [
        (
            prior_name,
            lat_flag,
            _ScenarioStepper(
                cfg=cfg,
                p_m=effective_p_m,
                prior=prior,
                apply_latency_deduction=lat_flag,
                default_rtt_ms=default_rtt_ms,
                taint_intervals=scan.taint_intervals,
                start_ms=scan.start_ms,
                end_ms=scan.end_ms,
                future_asks_fn=_future_asks if lat_flag else None,
            ),
        )
        for prior_name, prior, lat_flag in scenario_specs
    ]

    records_replayed = 0
    while True:
        if not pending and not eof:
            _fill_lookahead(scan.start_ms)
        if not pending:
            break
        order_idx, rec = pending.popleft()
        records_replayed += 1
        ts_ms = int(rec.get("ts_ms", 0))
        _fill_lookahead(ts_ms)
        for _, _, stp in steppers:
            stp.step(order_idx, rec)

        evict_before = ts_ms - 1_000
        if lookahead_asks:
            dead_aids: list[str] = []
            for aid, dq in lookahead_asks.items():
                while dq and dq[0][0] <= evict_before:
                    dq.popleft()
                if not dq:
                    dead_aids.append(aid)
            for aid in dead_aids:
                lookahead_asks.pop(aid, None)

    scenarios = []
    baseline_lat = None
    for prior_name, lat_flag, stp in steppers:
        res = stp.finish()
        scenarios.append(res)
        if prior_name == "baseline" and lat_flag:
            baseline_lat = res

    return _finalize_gate0b_report(
        scenarios=scenarios,
        baseline_lat=baseline_lat,
        records_replayed=records_replayed,
        cfg=cfg,
        effective_p_m=effective_p_m,
        gate0a_report=gate0a_report,
        load_stats=scan.load_stats,
        allow_standalone_dev=allow_standalone_dev,
        has_session_start=scan.has_session_start,
        all_sessions_frozen=scan.all_sessions_frozen,
        stream_shas=scan.stream_shas,
    )


def render_gate0b_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Phase 0 — Gate 0B Full-State $2,000 Replay Report",
        "",
        f"- **Blueprint Version**: `{report['blueprint_version']}`",
        f"- **Recorded Span**: `{report['recorded_duration_days']} days` (required: `{report['required_duration_days']} days`)",
        f"- **Effective Coverage**: `{report.get('effective_coverage_frac', 0.0)}` (min: `{report.get('min_coverage_frac', 0.95)}`, max blind gap: `{report.get('max_blind_gap_s', 0.0)}s`)",
        f"- **Input $p_m$ (from Gate 0A)**: `{report['p_m_input']}`",
        f"- **Elimination Gate 2 Verdict**: **{report['verdict']}** — {report['reason']}",
        "",
        "## Prior & Latency Sensitivity Grid",
        "",
        "| Scenario | $p_{\\text{miss}}$ | $\\ell_{\\text{miss}}$ | Latency | Trades | Matured / Open | Matured Daily | Pro-Rata Daily | Steady-State Daily | Effective Daily | Upfront (Diag) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for sc in report["scenarios"]:
        lines.append(
            f"| `{sc['scenario']}` | {sc['p_miss']} | ${sc['l_miss_usdc']} | "
            f"{'YES' if sc['latency_deduction'] else 'NO'} | {sc['trades_executed']} | "
            f"{sc.get('matured_positions', 0)}/{sc['open_positions_at_end']} | "
            f"${sc.get('matured_realized_daily_usdc', '0')}/d | "
            f"${sc.get('pro_rata_accrued_daily_usdc', '0')}/d | "
            f"${sc.get('steady_state_daily_usdc', '0')}/d | "
            f"**${sc.get('effective_daily_net_profit_usdc', sc['daily_expected_net_profit_usdc'])}/d** | "
            f"${sc.get('upfront_booked_daily_usdc', '0')}/d |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gate 0B: Full-state $2,000 Phase-3 portfolio simulator (§7.3)"
    )
    parser.add_argument("--config", default=None, help="Path to config/risk_limits.yaml")
    parser.add_argument("--recordings-dir", default="data/recordings", help="Directory containing stream_*.jsonl[.gz]")
    parser.add_argument("--p-m", default=None, help="Conservative mismatch upper bound p_m (clamped >= p_m_floor)")
    parser.add_argument("--gate0a-report", default=None, help="Gate 0A JSON report (required for formal GO)")
    parser.add_argument(
        "--allow-standalone-dev",
        action="store_true",
        help="Allow running without Gate 0A report / frozen session in dev mode (always returns exit code 2)",
    )
    parser.add_argument("--default-rtt-ms", type=float, default=200.0, help="Fallback RTT ms if no WS pings in stream")
    parser.add_argument("--out-json", default="data/reports/gate0b_report.json", help="Output JSON report path")
    parser.add_argument("--out-md", default="data/reports/gate0b_report.md", help="Output Markdown report path")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    p_m = cfg.pricing.p_m_floor
    g0a_report: dict[str, Any] | None = None
    if args.gate0a_report:
        g0a_report = json.loads(Path(args.gate0a_report).read_text(encoding="utf-8"))
        p_m = max(p_m, _extract_gate0a_pm(g0a_report, floor=cfg.pricing.p_m_floor))
    if args.p_m is not None:
        p_m = max(p_m, cfg.pricing.p_m_floor, Decimal(str(args.p_m)))

    rec_dir = Path(args.recordings_dir)
    files = sorted(list(rec_dir.glob("stream_*.jsonl.gz")) + list(rec_dir.glob("stream_*.jsonl")))
    if not files:
        raise FileNotFoundError(f"No recorded stream_*.jsonl[.gz] files found in {rec_dir}")

    report = run_gate0b_simulation_from_files(
        files,
        cfg=cfg,
        p_m=p_m,
        default_rtt_ms=args.default_rtt_ms,
        gate0a_report=g0a_report,
        allow_standalone_dev=bool(args.allow_standalone_dev),
    )

    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    out_md = Path(args.out_md)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    md = render_gate0b_markdown(report)
    out_md.write_text(md, encoding="utf-8")
    print(md)
    return 0 if report["verdict"] == "GO" else 2


if __name__ == "__main__":
    raise SystemExit(main())
