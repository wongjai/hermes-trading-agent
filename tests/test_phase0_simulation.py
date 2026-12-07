"""End-to-end tests for Gate 0A historical cluster audit, Book Recorder, & Gate 0B $2,000 replay."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import json
from pathlib import Path
import time
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from poly_arb.config import load_config
from poly_arb.models import BookLevel, OrderBookSnapshot
from poly_arb.phase0.book_recorder import (
    DailyRotatingWriter,
    LiveOrderBookState,
    ReadOnlyBookRecorder,
)
from poly_arb.phase0.gate0b_simulator import (
    load_recorded_events,
    load_recorded_events_with_stats,
    main as gate0b_main,
    run_gate0b_simulation,
    run_gate0b_simulation_from_files,
)
from poly_arb.phase0.historical_audit import run_historical_audit_on_events
from poly_arb.slow.template_verifier import ParserFreezeError, write_freeze_manifest

_HOURLY_DESC = (
    'This market will resolve to "Yes" if the "Close" price for the BTC/USDT 1 hour candle '
    "that ends on the time and date specified in the title is higher than the price specified "
    'in the title. Otherwise, this market will resolve to "No".\n\n'
    'The resolution source for this market is Binance, specifically the BTC/USDT "Close" prices '
    'currently available at https://www.binance.com/en/trade/BTC_USDT with "1h" and "Candles" '
    "selected on the top bar."
)


def _closed_cluster_event(
    idx: int,
    end_iso: str,
    price_a: list[str],
    price_b: list[str],
    uma_a: str = "resolved",
) -> dict[str, Any]:
    dt_utc = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
    dt_et = dt_utc.astimezone(ZoneInfo("America/New_York"))
    hour_12 = dt_et.hour % 12 or 12
    ampm = "AM" if dt_et.hour < 12 else "PM"
    q_time = f"{dt_et.strftime('%B')} {dt_et.day}, {hour_12}{ampm} ET"
    return {
        "id": f"ev_{idx}",
        "slug": f"btc-above-{idx}",
        "title": f"BTC above {idx}",
        "endDate": end_iso,
        "negRisk": False,
        "negRiskAugmented": False,
        "series": [{"slug": "bitcoin-multi-strikes-hourly"}],
        "tags": [{"slug": "crypto"}],
        "markets": [
            {
                "id": f"m_{idx}_a",
                "conditionId": f"0xa{idx:04d}",
                "question": f"Bitcoin above 46,000 on {q_time}?",
                "description": _HOURLY_DESC,
                "endDate": end_iso,
                "createdAt": "2026-09-01T00:00:00Z",
                "active": True,
                "closed": True,
                "acceptingOrders": False,
                "negRisk": False,
                "outcomes": json.dumps(["Yes", "No"]),
                "outcomePrices": json.dumps(price_a),
                "umaResolutionStatus": uma_a,
                "clobTokenIds": json.dumps([f"y_a_{idx}", f"n_a_{idx}"]),
                "orderMinSize": 5,
                "orderPriceMinTickSize": 0.01,
            },
            {
                "id": f"m_{idx}_b",
                "conditionId": f"0xb{idx:04d}",
                "question": f"Bitcoin above 45,800 on {q_time}?",
                "description": _HOURLY_DESC,
                "endDate": end_iso,
                "createdAt": "2026-09-01T00:00:00Z",
                "active": True,
                "closed": True,
                "acceptingOrders": False,
                "negRisk": False,
                "outcomes": json.dumps(["Yes", "No"]),
                "outcomePrices": json.dumps(price_b),
                "umaResolutionStatus": "resolved",
                "clobTokenIds": json.dumps([f"y_b_{idx}", f"n_b_{idx}"]),
                "orderMinSize": 5,
                "orderPriceMinTickSize": 0.01,
            },
        ],
    }


def _live_gamma_event(
    *,
    ev_id: str = "ev_live_1",
    strike_a: str = "46,000",
    strike_b: str = "45,800",
    desc_a: str = _HOURLY_DESC,
    desc_b: str = _HOURLY_DESC,
    uma_a: str = "",
    uma_b: str = "",
    neg_risk_a: bool = False,
    anc_a: str = "anc_a_hex",
    anc_b: str = "anc_b_hex",
) -> dict[str, Any]:
    return {
        "id": ev_id,
        "slug": f"btc-live-hourly-{ev_id}",
        "title": f"BTC above strikes {ev_id}",
        "endDate": "2026-12-06T08:00:00Z",
        "startDate": "2026-12-06T07:00:00Z",
        "negRisk": False,
        "negRiskAugmented": False,
        "series": [{"slug": "bitcoin-multi-strikes-hourly"}],
        "tags": [{"slug": "crypto"}],
        "markets": [
            {
                "id": f"{ev_id}_a",
                "conditionId": f"0x1111{ev_id}",
                "question": f"Bitcoin above {strike_a} on December 6, 3AM ET?",
                "description": desc_a,
                "endDate": "2026-12-06T08:00:00Z",
                "startDate": "2026-12-06T07:00:00Z",
                "createdAt": "2026-12-01T00:00:00Z",
                "active": True,
                "closed": False,
                "acceptingOrders": True,
                "negRisk": neg_risk_a,
                "outcomes": json.dumps(["Yes", "No"]),
                "outcomePrices": json.dumps(["0.5", "0.5"]),
                "umaResolutionStatus": uma_a,
                "ancillaryData": anc_a,
                "clobTokenIds": json.dumps([f"y_a_{ev_id}", f"n_a_{ev_id}"]),
                "orderMinSize": 5,
                "orderPriceMinTickSize": 0.01,
            },
            {
                "id": f"{ev_id}_b",
                "conditionId": f"0x2222{ev_id}",
                "question": f"Bitcoin above {strike_b} on December 6, 3AM ET?",
                "description": desc_b,
                "endDate": "2026-12-06T08:00:00Z",
                "startDate": "2026-12-06T07:00:00Z",
                "createdAt": "2026-12-01T00:00:00Z",
                "active": True,
                "closed": False,
                "acceptingOrders": True,
                "negRisk": False,
                "outcomes": json.dumps(["Yes", "No"]),
                "outcomePrices": json.dumps(["0.5", "0.5"]),
                "umaResolutionStatus": uma_b,
                "ancillaryData": anc_b,
                "clobTokenIds": json.dumps([f"y_b_{ev_id}", f"n_b_{ev_id}"]),
                "orderMinSize": 5,
                "orderPriceMinTickSize": 0.01,
            },
        ],
    }


def _pair_meta_dict(
    pair_id: str,
    *,
    leg1_tok: str,
    leg2_tok: str,
    cluster_key: str = "btc-hourly|2026-12-02T00:00:00Z",
    end_iso: str = "2026-12-02T00:00:00Z",
    tick: str = "0.01",
    min_sz: str = "5",
    oracle_a: str = "UNRESOLVED",
    oracle_b: str = "UNRESOLVED",
    raw_prices_a: list[str] | None = None,
    raw_prices_b: list[str] | None = None,
    rules_hash_a: str = "r1",
    rules_hash_b: str = "r2",
) -> dict[str, Any]:
    d: dict[str, Any] = {
        "pair_id": pair_id,
        "cluster_key": cluster_key,
        "end_date_iso": end_iso,
        "leg1_token_id": leg1_tok,
        "leg2_token_id": leg2_tok,
        "rules_hash_a": rules_hash_a,
        "rules_hash_b": rules_hash_b,
        "oracle_status_a": oracle_a,
        "oracle_status_b": oracle_b,
        "leg1_params": {
            "minimum_tick_size": tick,
            "minimum_order_size": min_sz,
            "fee_rate_bps": 0,
            "fees_enabled": False,
        },
        "leg2_params": {
            "minimum_tick_size": tick,
            "minimum_order_size": min_sz,
            "fee_rate_bps": 0,
            "fees_enabled": False,
        },
    }
    if raw_prices_a is not None:
        d["raw_outcome_prices_a"] = raw_prices_a
    if raw_prices_b is not None:
        d["raw_outcome_prices_b"] = raw_prices_b
    return d


def _build_continuous_14d_stream(
    *,
    t0: int,
    days: float,
    pair_metas_fn,
    initial_books: dict[str, tuple[list[list[Any]], list[list[Any]]]],
    extra_events: list[dict[str, Any]] | None = None,
    parser_sha256: str = "sha_go_test",
    freeze_verified: bool = True,
    emit_checksums: bool = True,
) -> list[dict[str, Any]]:
    """Generate a valid continuously covered stream (ws_ping every 10s, geo+meta+checksum every 60s)."""
    end_ms = t0 + int(days * 86_400_000)
    records: list[dict[str, Any]] = []
    seq = 0

    def _emit(rtype: str, ts_ms: int, data: dict[str, Any]) -> None:
        nonlocal seq
        seq += 1
        records.append({"type": rtype, "seq": seq, "ts_ms": ts_ms, "ws_epoch": 1, "data": data})

    _emit(
        "session_start",
        t0,
        {
            "run_id": "run_test_14d",
            "boot_id": "boot_test_14d",
            "parser_sha256": parser_sha256,
            "freeze_verified": freeze_verified,
        },
    )
    _emit("ws_connected", t0, {"tokens_count": len(initial_books)})
    _emit("geoblock", t0, {"blocked": False, "country": "IE"})
    _emit("ws_ping", t0, {"rtt_ms": 50.0, "within_budget": True})
    init_pairs = pair_metas_fn(t0)
    _emit("meta_snapshot", t0, {"request_start_ts_ms": t0, "pairs": init_pairs})
    for aid, (bids, asks) in initial_books.items():
        _emit("book_snapshot", t0, {"asset_id": aid, "bids": bids, "asks": asks})
        if emit_checksums:
            _emit("checksum_result", t0, {"asset_id": aid, "matched": True, "top_n": 5})

    for ts in range(t0 + 10_000, end_ms + 1, 10_000):
        _emit("ws_ping", ts, {"rtt_ms": 50.0, "within_budget": True})
        if (ts - t0) % 60_000 == 0:
            _emit("geoblock", ts, {"blocked": False, "country": "IE"})
            cur_pairs = pair_metas_fn(ts)
            _emit("meta_snapshot", ts, {"request_start_ts_ms": ts, "pairs": cur_pairs})
            if emit_checksums:
                toks = set(initial_books.keys())
                for pm in cur_pairs:
                    toks.add(pm["leg1_token_id"])
                    toks.add(pm["leg2_token_id"])
                for aid in sorted(toks):
                    _emit("checksum_result", ts, {"asset_id": aid, "matched": True, "top_n": 5})

    if extra_events:
        for ev in extra_events:
            seq += 1
            records.append({"seq": seq, "ws_epoch": 1, **ev})

    records.sort(key=lambda r: (int(r["ts_ms"]), int(r["seq"])))
    for i, r in enumerate(records, start=1):
        r["seq"] = i
    return records


# ---------------------------------------------------------------------------
# Gate 0A test
# ---------------------------------------------------------------------------


def test_gate0a_cluster_audit_clean_disputed_and_holdout(tmp_path: Path) -> None:
    cfg = load_config()
    manifest = tmp_path / "parser_freeze.json"
    write_freeze_manifest(
        manifest,
        notes="test freeze",
        holdout_cutoff_utc="2026-11-01T00:00:00Z",
        allow_dirty_dev=True,
    )

    events: list[dict[str, Any]] = []
    for i in range(125):
        month = 10 if i < 5 else 11
        day = 1 + (i % 28)
        hour = (i // 28) % 24
        end_iso = f"2026-{month:02d}-{day:02d}T{hour:02d}:00:00Z"
        if i % 10 == 0:
            events.append(_closed_cluster_event(i, end_iso, ["0", "1"], ["1", "0"]))
        elif i % 15 == 0:
            events.append(_closed_cluster_event(i, end_iso, ["0.5", "0.5"], ["0.5", "0.5"]))
        else:
            events.append(_closed_cluster_event(i, end_iso, ["0", "1"], ["0", "1"]))

    rep_clean = run_historical_audit_on_events(
        events,
        cfg=cfg,
        manifest_path=manifest,
    )
    assert rep_clean["freeze_verified"] is True
    assert rep_clean["resolved_only"]["n_clusters"] == 125
    assert rep_clean["resolved_only"]["verdict"] == "GO"
    assert rep_clean["temporal_holdout"]["out_of_sample_resolved"]["n_clusters"] == 120
    assert rep_clean["temporal_holdout"]["out_of_sample_resolved"]["verdict"] == "GO"
    assert rep_clean["final_verdict"] == "GO"

    events_with_disp = [
        *events,
        _closed_cluster_event(999, "2026-11-29T00:00:00Z", ["0.5", "0.5"], ["0", "1"], uma_a="disputed"),
    ]
    rep_disp = run_historical_audit_on_events(
        events_with_disp,
        cfg=cfg,
        manifest_path=manifest,
    )
    assert rep_disp["resolved_only"]["n_clusters"] == 125
    assert rep_disp["resolved_only"]["verdict"] == "GO"
    assert rep_disp["conservative_with_disputed"]["n_clusters"] == 126
    assert rep_disp["conservative_with_disputed"]["k_mismatch_clusters"] == 1
    assert rep_disp["conservative_with_disputed"]["verdict"] == "NO-GO"
    assert rep_disp["temporal_holdout"]["out_of_sample_conservative"]["verdict"] == "NO-GO"
    assert rep_disp["final_verdict"] == "NO-GO"

    rep_dev = run_historical_audit_on_events(
        events,
        cfg=cfg,
        dev_unfrozen=True,
        holdout_cutoff_utc="2026-11-01T00:00:00Z",
    )
    assert rep_dev["freeze_verified"] is False
    assert rep_dev["final_verdict"] == "DEV_UNFROZEN"


# ---------------------------------------------------------------------------
# Book Recorder regression tests (Round 1 + Round 2: R2-B2, R2-H4, R2-M3, R2-L2)
# ---------------------------------------------------------------------------


def test_book_recorder_first_seen_stability_direction_and_reconnect_reset() -> None:
    st = LiveOrderBookState("tok1")
    snap1 = OrderBookSnapshot(
        asset_id="tok1",
        bids=(BookLevel(Decimal("0.40"), Decimal("50"), 1000),),
        asks=(BookLevel(Decimal("0.42"), Decimal("50"), 1000),),
        timestamp_ms=1000,
    )
    st.apply_snapshot(snap1, now_ts_ms=1000)
    assert st.delta_seq == 1
    assert st.asks[Decimal("0.42")] == (Decimal("50"), 1000)

    snap_shrink = OrderBookSnapshot(
        asset_id="tok1",
        bids=(BookLevel(Decimal("0.40"), Decimal("20"), 2000),),
        asks=(BookLevel(Decimal("0.42"), Decimal("20"), 2000),),
        timestamp_ms=2000,
    )
    st.apply_snapshot(snap_shrink, now_ts_ms=2000)
    assert st.delta_seq == 2
    assert st.asks[Decimal("0.42")] == (Decimal("20"), 1000)
    assert st.bids[Decimal("0.40")] == (Decimal("20"), 1000)

    snap_bait = OrderBookSnapshot(
        asset_id="tok1",
        bids=(BookLevel(Decimal("0.40"), Decimal("500"), 3000),),
        asks=(BookLevel(Decimal("0.42"), Decimal("500"), 3000),),
        timestamp_ms=3000,
    )
    st.apply_snapshot(snap_bait, now_ts_ms=3000)
    assert st.delta_seq == 3
    assert st.asks[Decimal("0.42")] == (Decimal("500"), 3000)
    assert st.bids[Decimal("0.40")] == (Decimal("500"), 3000)

    st.reset_stability(5000)
    assert st.asks[Decimal("0.42")] == (Decimal("500"), 5000)
    assert st.bids[Decimal("0.40")] == (Decimal("500"), 5000)


async def test_book_recorder_rest_checksum_barrier_taint_and_no_stale_resurrection(tmp_path: Path) -> None:
    cfg = load_config()
    manifest = tmp_path / "freeze.json"
    write_freeze_manifest(manifest, allow_dirty_dev=True)

    rec = ReadOnlyBookRecorder(
        cfg,
        out_dir=tmp_path / "rec",
        manifest_path=manifest,
        compress=False,
    )
    try:
        ws_snap_msg = json.dumps(
            {
                "event_type": "book",
                "asset_id": "tok1",
                "timestamp": "1000",
                "hash": "h1",
                "bids": [{"price": "0.40", "size": "100"}],
                "asks": [{"price": "0.42", "size": "100"}],
            }
        )
        rec._handle_ws_payload(ws_snap_msg, now_ms=1000)

        class _InflightMockClient:
            def __init__(self) -> None:
                self.calls = 0

            async def get_book(self, token_id: str) -> OrderBookSnapshot:
                self.calls += 1
                if self.calls == 1:
                    delta_msg = json.dumps(
                        {
                            "event_type": "price_change",
                            "asset_id": "tok1",
                            "timestamp": "1050",
                            "hash": "h2",
                            "price_changes": [{"asset_id": "tok1", "side": "SELL", "price": "0.42", "size": "0"}],
                        }
                    )
                    rec._handle_ws_payload(delta_msg, now_ms=1050)
                    return OrderBookSnapshot(
                        asset_id=token_id,
                        bids=(BookLevel(Decimal("0.40"), Decimal("100"), 1000),),
                        asks=(BookLevel(Decimal("0.42"), Decimal("100"), 1000),),
                        timestamp_ms=1000,
                    )
                return OrderBookSnapshot(
                    asset_id=token_id,
                    bids=(BookLevel(Decimal("0.40"), Decimal("100"), 1050),),
                    asks=(),
                    timestamp_ms=1050,
                )

        c1 = _InflightMockClient()
        res1 = await rec._verify_token_checksum(c1, "tok1", top_n=5)  # type: ignore[arg-type]
        assert res1 == "matched"
        assert Decimal("0.42") not in rec._books["tok1"].asks
        assert rec.stats["checksum_mismatch"] == 0

        class _MismatchMockClient:
            def __init__(self, asks: tuple[BookLevel, ...]) -> None:
                self._asks = asks

            async def get_book(self, token_id: str) -> OrderBookSnapshot:
                return OrderBookSnapshot(
                    asset_id=token_id,
                    bids=(BookLevel(Decimal("0.40"), Decimal("100"), 1050),),
                    asks=self._asks,
                    timestamp_ms=2000,
                )

        c_bad = _MismatchMockClient((BookLevel(Decimal("0.43"), Decimal("50"), 2000),))
        res_bad = await rec._verify_token_checksum(c_bad, "tok1", top_n=5)  # type: ignore[arg-type]
        assert res_bad == "mismatch"
        assert rec._books["tok1"].tainted is True
        assert rec._books["tok1"].frozen_for_resync is True
        assert "tok1" in rec._pending_resync_tokens
        assert Decimal("0.43") not in rec._books["tok1"].asks

        ws_resync_msg = json.dumps(
            {
                "event_type": "book",
                "asset_id": "tok1",
                "timestamp": "2100",
                "hash": "h3",
                "bids": [{"price": "0.40", "size": "100"}],
                "asks": [{"price": "0.43", "size": "50"}],
            }
        )
        rec._handle_ws_payload(ws_resync_msg, now_ms=2100)
        assert rec._books["tok1"].frozen_for_resync is False
        res_ok = await rec._verify_token_checksum(c_bad, "tok1", top_n=5)  # type: ignore[arg-type]
        assert res_ok == "matched"
        assert rec._books["tok1"].tainted is False
    finally:
        rec.close()

    files = list((tmp_path / "rec").glob("stream_*.jsonl"))
    events = load_recorded_events(files)
    taints = [e for e in events if e["type"] == "book_taint"]
    assert len(taints) == 2
    assert taints[0]["data"]["tainted"] is True
    assert taints[0]["data"]["reason"] == "checksum_mismatch"
    assert taints[1]["data"]["tainted"] is False


async def test_book_recorder_freeze_header_causal_seq_lossless_ip_redaction_and_tracked_mutation(
    tmp_path: Path,
) -> None:
    cfg = load_config()
    with pytest.raises(ParserFreezeError):
        ReadOnlyBookRecorder(
            cfg,
            out_dir=tmp_path / "bad",
            manifest_path=tmp_path / "missing_freeze.json",
            allow_unfrozen_dev=False,
        )

    manifest = tmp_path / "freeze.json"
    write_freeze_manifest(manifest, allow_dirty_dev=True)

    rec = ReadOnlyBookRecorder(
        cfg,
        out_dir=tmp_path / "rec",
        manifest_path=manifest,
        compress=False,
    )

    class _GammaRefreshClient:
        def __init__(self) -> None:
            self.round = 0

        async def get_geoblock(self) -> dict[str, Any]:
            return {"blocked": False, "ip": "1.2.3.4", "country": "IE", "region": "Leinster"}

        async def fetch_gamma_events(self, **kwargs: Any) -> list[dict[str, Any]]:
            self.round += 1
            if self.round == 1:
                return [_live_gamma_event()]
            if self.round == 2:
                return [
                    _live_gamma_event(
                        desc_a=_HOURLY_DESC + "\n\nExtra non-whitelisted rule modification.",
                    )
                ]
            return [_live_gamma_event()]

    client = _GammaRefreshClient()
    try:
        await rec._refresh_metadata_once(client)  # type: ignore[arg-type]
        assert len(rec._pairs) == 1
        assert rec.stats["metadata_anomalies"] == 0

        t_ws = int(time.time() * 1000)
        levels = [{"price": f"0.{i:02d}", "size": "10"} for i in range(10, 36)]
        rec._handle_ws_payload(
            json.dumps(
                {
                    "event_type": "book",
                    "asset_id": "n_a_ev_live_1",
                    "timestamp": str(t_ws),
                    "hash": "snap_h",
                    "bids": levels,
                    "asks": [{"price": f"0.{i:02d}", "size": "10"} for i in range(40, 66)],
                }
            ),
            now_ms=t_ws,
        )
        rec._handle_ws_payload(
            json.dumps(
                {
                    "event_type": "price_change",
                    "asset_id": "n_a_ev_live_1",
                    "timestamp": str(t_ws + 100),
                    "hash": "delta_h",
                    "price_changes": [{"asset_id": "n_a_ev_live_1", "side": "SELL", "price": "0.40", "size": "5"}],
                }
            ),
            now_ms=t_ws + 100,
        )
        # Unknown WS event must be logged as ws_other_event
        rec._handle_ws_payload(
            json.dumps({"event_type": "last_trade_price", "asset_id": "n_a_ev_live_1", "price": "0.41"}),
            now_ms=t_ws + 150,
        )

        await rec._refresh_metadata_once(client)  # type: ignore[arg-type]
        assert len(rec._pairs) == 0
        assert rec.stats["metadata_anomalies"] >= 1
        assert len(rec._quarantined_pairs) == 1

        await rec._refresh_metadata_once(client)  # type: ignore[arg-type]
        assert len(rec._quarantined_pairs) == 1
    finally:
        rec.close()

    files = list((tmp_path / "rec").glob("stream_*.jsonl"))
    events = load_recorded_events(files)
    assert events[0]["type"] == "session_start"
    assert events[0]["seq"] == 1
    sess = events[0]["data"]
    for key in ("run_id", "boot_id", "parser_sha256", "freeze_verified", "git_commit", "config_sha256", "blueprint_version", "clock_skew_s"):
        assert key in sess
    assert sess["freeze_verified"] is True

    metas = [e for e in events if e["type"] == "meta_snapshot"]
    assert metas
    is_v2 = metas[0]["data"].get("schema_version") == 2

    seqs = [e["seq"] for e in events]
    assert seqs == list(range(1, len(events) + 1))
    if is_v2:
        assert all("recv_mono_ns" not in e and "ws_epoch" in e and "ts_ms" in e for e in events)
    else:
        assert all("recv_mono_ns" in e and "ws_epoch" in e and "ts_ms" in e for e in events)

    geo_evs = [e for e in events if e["type"] == "geoblock"]
    assert geo_evs
    assert "ip" not in geo_evs[0]["data"]
    assert geo_evs[0]["data"]["country"] == "IE"
    assert geo_evs[0]["ts_ms"] >= geo_evs[0]["data"]["request_start_ts_ms"]

    snaps = [e for e in events if e["type"] == "book_snapshot"]
    assert len(snaps[0]["data"]["bids"]) == 26
    assert len(snaps[0]["data"]["asks"]) == 26

    deltas = [e for e in events if e["type"] == "book_delta"]
    assert deltas
    if is_v2:
        assert "exch_ts" not in deltas[0]["data"]
        assert "book_hash" not in deltas[0]["data"]
        assert "raw_event_type" not in deltas[0]["data"]
        assert deltas[0]["data"]["changes"][0]["asset_id"] == "n_a_ev_live_1"
    else:
        assert int(deltas[0]["data"]["exch_ts"]) == t_ws + 100
        assert deltas[0]["data"]["book_hash"] == "delta_h"
        assert deltas[0]["data"]["raw_event_type"] == "price_change"

    others = [e for e in events if e["type"] == "ws_other_event"]
    if is_v2:
        assert len(others) == 0
    else:
        assert len(others) == 1
        assert others[0]["data"]["raw_event_type"] == "last_trade_price"

    if is_v2:
        m0 = metas[0]["data"]
        assert m0["active_pair_ids"]
        assert m0["pair_defs"]
        assert m0["market_defs"]
        assert any(md["description"] == _HOURLY_DESC for md in m0["market_defs"])
        assert any(md["condition_id"].startswith("0x1111") for md in m0["market_defs"])
        assert "verified_at_ts_ms" in m0
    else:
        p0 = metas[0]["data"]["pairs"][0]
        assert p0["description_a"] == _HOURLY_DESC
        assert p0["description_b"] == _HOURLY_DESC
        assert p0["ancillary_data_hash_a"]
        assert p0["market_uid_a"]["condition_id"].startswith("0x1111")
        assert "verified_at_ts_ms" in p0
    assert metas[0]["ts_ms"] >= metas[0]["data"]["request_start_ts_ms"]

    anoms = [e for e in events if e["type"] == "metadata_anomaly"]
    assert any(a["data"]["quarantine"] is True for a in anoms)
    assert any("quarantine_latched" in a["data"]["reasons"] for a in anoms)


async def test_book_recorder_r2_b2_post_close_settlement_polling_and_pinned_tokens(tmp_path: Path) -> None:
    """R2-B2 & R2-M3: Poll Gamma/CLOB for closed tracked pairs & pin subscribed pairs under max_tokens."""
    cfg = load_config()
    rec = ReadOnlyBookRecorder(
        cfg,
        out_dir=tmp_path / "rec",
        allow_unfrozen_dev=True,
        max_tokens=2,
        compress=False,
    )

    class _SettlementClient:
        def __init__(self) -> None:
            self.round = 0
            self.gamma_batch_calls = 0

        async def get_geoblock(self) -> dict[str, Any]:
            return {"blocked": False, "country": "IE"}

        async def fetch_gamma_events(self, **kwargs: Any) -> list[dict[str, Any]]:
            self.round += 1
            if self.round == 1:
                # Pair "z_first" discovered first
                return [_live_gamma_event(ev_id="z_first")]
            if self.round == 2:
                # New event "a_second" appears with smaller pair_id, while "z_first" is still active:
                # max_tokens=2 MUST keep "z_first" pinned rather than evicting it!
                return [_live_gamma_event(ev_id="a_second"), _live_gamma_event(ev_id="z_first")]
            # Round 3+: "z_first" closed & dropped from active=True scan!
            return []

        async def get_gamma_markets_by_condition_ids(self, condition_ids: list[str]) -> list[dict[str, Any]]:
            self.gamma_batch_calls += 1
            return [
                {
                    "conditionId": "0x1111z_first",
                    "closed": True,
                    "umaResolutionStatus": "resolved",
                    "outcomePrices": json.dumps(["0", "1"]),
                },
                {
                    "conditionId": "0x2222z_first",
                    "closed": True,
                    "umaResolutionStatus": "resolved",
                    "outcomePrices": json.dumps(["1", "0"]),
                },
            ]

        async def verify_clob_market_structure(self, condition_id: str) -> dict[str, Any]:
            if "1111" in condition_id:
                return {
                    "condition_id": condition_id,
                    "closed": True,
                    "is_50_50_outcome": False,
                    "tokens": [
                        {"token_id": "y_a_z_first", "outcome": "Yes", "winner": False},
                        {"token_id": "n_a_z_first", "outcome": "No", "winner": True},
                    ],
                }
            return {
                "condition_id": condition_id,
                "closed": True,
                "is_50_50_outcome": False,
                "tokens": [
                    {"token_id": "y_b_z_first", "outcome": "Yes", "winner": True},
                    {"token_id": "n_b_z_first", "outcome": "No", "winner": False},
                ],
            }

    client = _SettlementClient()
    try:
        await rec._refresh_metadata_once(client)  # type: ignore[arg-type]
        assert rec._subscribed_tokens == {"n_a_z_first", "y_b_z_first"}

        # Round 2: z_first MUST stay pinned despite a_second having smaller lexicographic pair_id!
        await rec._refresh_metadata_once(client)  # type: ignore[arg-type]
        assert rec._subscribed_tokens == {"n_a_z_first", "y_b_z_first"}

        # Round 3: z_first closed -> polls Gamma + CLOB and emits tracked_pair_settlement + settlement_confirmed!
        await rec._refresh_metadata_once(client)  # type: ignore[arg-type]
        assert client.gamma_batch_calls == 1
        assert rec.stats["settlements_confirmed"] == 1

        # Round 4: terminal pair MUST NOT poll again!
        await rec._refresh_metadata_once(client)  # type: ignore[arg-type]
        assert client.gamma_batch_calls == 1
    finally:
        rec.close()

    files = list((tmp_path / "rec").glob("stream_*.jsonl"))
    events = load_recorded_events(files)
    tps = [e for e in events if e["type"] == "tracked_pair_settlement"]
    scs = [e for e in events if e["type"] == "settlement_confirmed"]
    assert len(tps) == 1
    assert tps[0]["data"]["payout_per_share"] == "2"
    assert len(scs) == 1
    assert scs[0]["data"]["a_s"] == "0"
    assert scs[0]["data"]["b_s"] == "1"
    assert scs[0]["data"]["payout_per_share"] == "2"


async def test_book_recorder_r2_h4_rest_checksum_loop_does_not_starve_full_sweep(tmp_path: Path) -> None:
    """R2-H4: Repeated _reverify_event wakeups MUST NOT starve periodic full checksum sweeps."""
    cfg = load_config()
    # Short interval for fast async test
    object.__setattr__(cfg.pricing, "rest_checksum_interval_s", 0.08)
    rec = ReadOnlyBookRecorder(
        cfg,
        out_dir=tmp_path / "rec",
        allow_unfrozen_dev=True,
        compress=False,
    )
    rec._subscribed_tokens = {"tok_reverify", "tok_other"}
    rec._books["tok_reverify"] = LiveOrderBookState("tok_reverify")
    rec._books["tok_reverify"].last_ts_ms = 1000
    rec._books["tok_other"] = LiveOrderBookState("tok_other")
    rec._books["tok_other"].last_ts_ms = 1000

    seen_calls: list[str] = []

    class _MockSweepClient:
        async def get_book(self, token_id: str) -> OrderBookSnapshot:
            seen_calls.append(token_id)
            return OrderBookSnapshot(asset_id=token_id, bids=(), asks=(), timestamp_ms=1000)

    async def _hammer_reverify() -> None:
        for _ in range(5):
            await asyncio.sleep(0.02)
            rec._reverify_tokens.add("tok_reverify")
            rec._reverify_event.set()
        await asyncio.sleep(0.12)
        rec.request_stop()

    try:
        await asyncio.gather(
            rec._rest_checksum_loop(_MockSweepClient()),  # type: ignore[arg-type]
            _hammer_reverify(),
        )
    finally:
        rec.close()

    assert "tok_reverify" in seen_calls
    # Even under constant reverify wakeups, full sweep MUST still check tok_other!
    assert "tok_other" in seen_calls


# ---------------------------------------------------------------------------
# Gate 0B Simulator regression tests (Round 1 + Round 2)
# ---------------------------------------------------------------------------


def test_gate0b_simulator_shared_depth_latency_deduction_and_lockup() -> None:
    cfg = load_config()
    day_ms = 86_400_000
    t0 = 1_796_000_000_000

    pair_meta_1 = _pair_meta_dict("p1", leg1_tok="T_A1_NO", leg2_tok="T_SHARED")

    records = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 100.0, "within_budget": True}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"pairs": [pair_meta_1]}},
        {
            "type": "book_snapshot",
            "ts_ms": t0,
            "data": {"asset_id": "T_A1_NO", "bids": [["0.40", "100", t0]], "asks": [["0.42", "80", t0]]},
        },
        {
            "type": "book_snapshot",
            "ts_ms": t0,
            "data": {"asset_id": "T_SHARED", "bids": [["0.58", "100", t0]], "asks": [["0.60", "80", t0]]},
        },
        {
            "type": "book_delta",
            "ts_ms": t0 + 6000,
            "data": {
                "changes": [
                    {"asset_id": "T_SHARED", "side": "SELL", "price": "0.60", "size": "0"},
                    {"asset_id": "T_SHARED", "side": "SELL", "price": "0.48", "size": "80"},
                ]
            },
        },
        {
            "type": "book_delta",
            "ts_ms": t0 + 6450,
            "data": {"changes": [{"asset_id": "T_SHARED", "side": "SELL", "price": "0.48", "size": "0"}]},
        },
        {"type": "ws_ping", "ts_ms": t0 + 15 * day_ms, "data": {"rtt_ms": 100.0, "within_budget": True}},
    ]

    rep = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"), default_rtt_ms=100.0)
    assert rep["recorded_duration_days"] >= 14.0

    by_key = {(s["scenario"], s["latency_deduction"]): s for s in rep["scenarios"]}
    assert by_key[("baseline", True)]["trades_executed"] == 0
    assert by_key[("baseline", False)]["trades_executed"] == 1
    assert rep["verdict"] == "INSUFFICIENT_COVERAGE"


def test_gate0b_coverage_16_event_gap_and_truncated_gzip_and_seq_ordering(tmp_path: Path) -> None:
    cfg = load_config()
    day_ms = 86_400_000
    t0 = 1_796_000_000_000
    pair_meta = _pair_meta_dict("p1", leg1_tok="T1", leg2_tok="T2", end_iso="2026-12-01T00:00:00Z")

    sparse_records = [
        {"type": "geoblock", "seq": 1, "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "seq": 2, "ts_ms": t0, "data": {"rtt_ms": 20.0}},
        {"type": "meta_snapshot", "seq": 3, "ts_ms": t0, "data": {"pairs": [pair_meta]}},
        {"type": "book_snapshot", "seq": 4, "ts_ms": t0, "data": {"asset_id": "T1", "bids": [["0.20", "500", t0]], "asks": [["0.25", "500", t0]]}},
        {"type": "book_snapshot", "seq": 5, "ts_ms": t0, "data": {"asset_id": "T2", "bids": [["0.20", "500", t0]], "asks": [["0.25", "500", t0]]}},
        {"type": "ws_ping", "seq": 6, "ts_ms": t0 + 15 * day_ms, "data": {"rtt_ms": 20.0}},
    ]
    rep = run_gate0b_simulation(sparse_records, cfg=cfg, p_m=Decimal("0.005"))
    assert rep["verdict"] == "INSUFFICIENT_COVERAGE"
    assert rep["effective_coverage_frac"] < 0.01
    assert rep["max_blind_gap_s"] > 1_000_000.0

    gz_path = tmp_path / "stream_2026-11-24.jsonl.gz"
    raw_lines = (
        json.dumps({"type": "ws_ping", "seq": 2, "ts_ms": 1000, "data": {"rtt_ms": 10.0}}) + "\n"
        + json.dumps({"type": "geoblock", "seq": 1, "ts_ms": 1050, "data": {"blocked": False}}) + "\n"
    ).encode("utf-8")
    compressed = gzip.compress(raw_lines)
    gz_path.write_bytes(compressed[:-5])
    recs, lstats = load_recorded_events_with_stats([gz_path])
    assert lstats["truncated_tail_lines"] >= 1
    assert [r["seq"] for r in recs] == [1, 2]


def test_gate0b_codex_b03_four_month_unmatured_cannot_pass_1_dollar_day() -> None:
    """Codex B03 counterexample: 4-month unmatured positions CANNOT pass $1.00/day GO."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    end_iso_4m = datetime.fromtimestamp((t0 + 120 * 86_400_000) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    pair_4m = _pair_meta_dict(
        "p_4m",
        leg1_tok="T1_4M",
        leg2_tok="T2_4M",
        end_iso=end_iso_4m,
    )
    records = _build_continuous_14d_stream(
        t0=t0,
        days=14.1,
        pair_metas_fn=lambda _: [pair_4m],
        initial_books={
            "T1_4M": ([["0.30", "200", t0]], [["0.32", "200", t0]]),
            "T2_4M": ([["0.30", "200", t0]], [["0.32", "200", t0]]),
        },
    )
    rep = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"))
    assert rep["effective_coverage_frac"] >= 0.99
    by_key = {(s["scenario"], s["latency_deduction"]): s for s in rep["scenarios"]}
    b_lat = by_key[("baseline", True)]
    assert b_lat["trades_executed"] >= 1
    assert b_lat["matured_positions"] == 0
    assert Decimal(b_lat["upfront_booked_daily_usdc"]) > Decimal("1.00")
    assert Decimal(b_lat["pro_rata_accrued_daily_usdc"]) < Decimal("1.00")
    assert Decimal(b_lat["steady_state_daily_usdc"]) < Decimal("1.00")
    assert rep["verdict"] == "NO-GO"


def test_gate0b_r2_b2_carbon_poc_d_unsettled_hour1_zombie_positions_cannot_go() -> None:
    """Carbon PoC D: Hour-1 short-dated zombie positions (0 matured, 0 post-24h trades) MUST NOT get GO."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    end_iso_1h = datetime.fromtimestamp((t0 + 3_600_000) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p_zombie = _pair_meta_dict("p_zombie", leg1_tok="TZ1", leg2_tok="TZ2", end_iso=end_iso_1h)

    # Market never emits settlement_confirmed / RESOLVED!
    records = _build_continuous_14d_stream(
        t0=t0,
        days=14.1,
        pair_metas_fn=lambda ts: [p_zombie] if ts < t0 + 3_600_000 else [],
        initial_books={
            "TZ1": ([["0.30", "200", t0]], [["0.32", "200", t0]]),
            "TZ2": ([["0.30", "200", t0]], [["0.32", "200", t0]]),
        },
    )
    g0a_go = {
        "final_verdict": "GO",
        "freeze_verified": True,
        "parser_sha256": "sha_go_test",
        "final_p_m_effective": "0.005",
        "conservative_with_disputed": {"p_m_effective": "0.005"},
    }
    rep = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"), gate0a_report=g0a_go)
    by_key = {(s["scenario"], s["latency_deduction"]): s for s in rep["scenarios"]}
    b_lat = by_key[("baseline", True)]
    assert b_lat["trades_executed"] >= 1
    assert b_lat["matured_positions"] == 0
    assert b_lat["pending_settlement_past_maturity"] >= 1
    assert b_lat["post_24h_trades_executed"] == 0
    # Zombie unsettled positions accrue $0!
    assert Decimal(b_lat["pro_rata_accrued_daily_usdc"]) == Decimal("0.0000")
    assert rep["verdict"] == "NO-GO"


def test_gate0b_continuous_14d_clean_resolved_passes_go(tmp_path: Path) -> None:
    """Verify honest GO requires Gate 0A GO, frozen session_start, checksums, settlement_confirmed, & post-24h trades."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    day_ms = 86_400_000

    def _pair_for_ts(ts_ms: int) -> list[dict[str, Any]]:
        day_idx = (ts_ms - t0) // day_ms
        end_ts = t0 + (day_idx + 1) * day_ms
        end_iso = datetime.fromtimestamp(end_ts / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return [
            _pair_meta_dict(
                f"p_d{day_idx}",
                leg1_tok=f"A_{day_idx}",
                leg2_tok=f"B_{day_idx}",
                cluster_key=f"btc|d{day_idx}",
                end_iso=end_iso,
            )
        ]

    extra_events: list[dict[str, Any]] = []
    for d in range(15):
        ts_d = t0 + d * day_ms + 1000
        extra_events.append(
            {
                "type": "book_snapshot",
                "ts_ms": ts_d,
                "data": {"asset_id": f"A_{d}", "bids": [["0.40", "200", ts_d]], "asks": [["0.42", "200", ts_d]]},
            }
        )
        extra_events.append(
            {
                "type": "book_snapshot",
                "ts_ms": ts_d,
                "data": {"asset_id": f"B_{d}", "bids": [["0.42", "200", ts_d]], "asks": [["0.44", "200", ts_d]]},
            }
        )
        # Emit explicit settlement_confirmed after each day resolves cleanly
        if d < 14:
            extra_events.append(
                {
                    "type": "settlement_confirmed",
                    "ts_ms": t0 + (d + 1) * day_ms,
                    "data": {"pair_id": f"p_d{d}", "a_s": "0", "b_s": "0", "payout_per_share": "1"},
                }
            )

    records = _build_continuous_14d_stream(
        t0=t0,
        days=14.1,
        pair_metas_fn=_pair_for_ts,
        initial_books={},
        extra_events=extra_events,
        parser_sha256="sha_go_test",
        freeze_verified=True,
    )
    g0a_go = {
        "final_verdict": "GO",
        "freeze_verified": True,
        "parser_sha256": "sha_go_test",
        "final_p_m_effective": "0.005",
        "conservative_with_disputed": {"p_m_effective": "0.005"},
    }

    # With Gate 0A GO + frozen session -> formal GO
    rep = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"), gate0a_report=g0a_go)
    assert rep["verdict"] == "GO"
    by_key = {(s["scenario"], s["latency_deduction"]): s for s in rep["scenarios"]}
    b_lat = by_key[("baseline", True)]
    assert b_lat["matured_positions"] >= 10
    assert b_lat["post_24h_trades_executed"] >= 10
    assert Decimal(b_lat["effective_daily_net_profit_usdc"]) >= Decimal("1.00")

    # R2-H3: Omitting Gate 0A report MUST NEVER produce GO!
    rep_no_g0a = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"))
    assert rep_no_g0a["verdict"] == "NO-GO"
    rep_dev = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"), allow_standalone_dev=True)
    assert rep_dev["verdict"] == "DEV_STANDALONE"


def test_gate0b_r2_h3_session_start_resets_leases_and_books_on_restart() -> None:
    """Carbon Restart PoC 3: new session_start wipes pre-crash leases and books (0 trades until re-verified)."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    end_iso = datetime.fromtimestamp((t0 + 2 * 86_400_000) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p1 = _pair_meta_dict("p1", leg1_tok="T1", leg2_tok="T2", end_iso=end_iso)

    records = [
        {"type": "session_start", "seq": 1, "ts_ms": t0, "data": {"run_id": "r1", "freeze_verified": True, "parser_sha256": "s1"}},
        {"type": "geoblock", "seq": 2, "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "seq": 3, "ts_ms": t0, "data": {"rtt_ms": 50.0}},
        {"type": "meta_snapshot", "seq": 4, "ts_ms": t0, "data": {"pairs": [p1]}},
        # Process crashes & restarts at t0 + 100ms BEFORE any book arrives, or books arrived before crash
        {"type": "book_snapshot", "seq": 5, "ts_ms": t0 + 50, "data": {"asset_id": "T1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        # Crash & restart at t0 + 500ms: clears ALL leases & books!
        {"type": "session_start", "seq": 6, "ts_ms": t0 + 500, "data": {"run_id": "r2", "freeze_verified": True, "parser_sha256": "s1"}},
        # Post-restart: only T2 book arrives without new geoblock/pong/meta/T1 -> MUST NOT trade!
        {"type": "book_snapshot", "seq": 7, "ts_ms": t0 + 1000, "data": {"asset_id": "T2", "bids": [["0.40", "200", t0 + 1000]], "asks": [["0.42", "200", t0 + 1000]]}},
        {"type": "ws_ping", "seq": 8, "ts_ms": t0 + 2000, "data": {"rtt_ms": 50.0}},
    ]
    rep = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"))
    assert rep["scenarios"][0]["trades_executed"] == 0


def test_gate0b_r2_h4_retroactive_book_taint_and_missing_checksum_enforcement() -> None:
    """Carbon PoC E: book_taint.from_ts_ms retroactively blocks phantom trades in [from_ts_ms, detect_ts_ms)."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    end_iso = datetime.fromtimestamp((t0 + 2 * 86_400_000) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p1 = _pair_meta_dict("p1", leg1_tok="T1", leg2_tok="T2", end_iso=end_iso)

    records = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"pairs": [p1]}},
        {"type": "checksum_result", "ts_ms": t0, "data": {"asset_id": "T1", "matched": True}},
        {"type": "checksum_result", "ts_ms": t0, "data": {"asset_id": "T2", "matched": True}},
        # At t0 + 100ms: T1 book snapshot has phantom stale ask 0.42
        {"type": "book_snapshot", "ts_ms": t0 + 100, "data": {"asset_id": "T1", "bids": [["0.40", "200", t0 + 100]], "asks": [["0.42", "200", t0 + 100]]}},
        {"type": "book_snapshot", "ts_ms": t0 + 100, "data": {"asset_id": "T2", "bids": [["0.40", "200", t0 + 100]], "asks": [["0.42", "200", t0 + 100]]}},
        # At t0 + 10_000ms: REST checksum catches mismatch and marks tainted FROM t0 + 50ms!
        {"type": "book_taint", "ts_ms": t0 + 10_000, "data": {"asset_id": "T1", "tainted": True, "from_ts_ms": t0 + 50, "reason": "checksum_mismatch"}},
    ]
    rep = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"))
    # Trade at t0 + 400ms falls inside [t0 + 50, t0 + 10_000) -> MUST be retroactively blocked!
    assert rep["scenarios"][0]["trades_executed"] == 0

    # Also verify missing checksum_result over a 14-day stream fails with INSUFFICIENT_COVERAGE
    no_cs_records = _build_continuous_14d_stream(
        t0=t0,
        days=14.1,
        pair_metas_fn=lambda _: [],
        initial_books={},
        emit_checksums=False,
    )
    rep_nocs = run_gate0b_simulation(no_cs_records, cfg=cfg, p_m=Decimal("0.005"))
    assert rep_nocs["verdict"] == "INSUFFICIENT_COVERAGE"
    assert "checksum" in rep_nocs["reason"]


def test_gate0b_codex_h09_bid_delta_does_not_reset_shared_ask_depth() -> None:
    """Codex H09 counterexample: Bid update on shared token MUST NOT replenish consumed Ask depth."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    end_iso = datetime.fromtimestamp((t0 + 2 * 86_400_000) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    p1 = _pair_meta_dict("p1", leg1_tok="T_A1", leg2_tok="T_SHARED", cluster_key="c1|e1", end_iso=end_iso)
    p2 = _pair_meta_dict("p2", leg1_tok="T_A2", leg2_tok="T_SHARED", cluster_key="c2|e1", end_iso=end_iso)

    records = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"pairs": [p1, p2]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T_A1", "bids": [["0.38", "200", t0]], "asks": [["0.40", "200", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T_A2", "bids": [["0.38", "200", t0]], "asks": [["0.40", "200", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T_SHARED", "bids": [["0.45", "100", t0]], "asks": [["0.48", "80", t0]]}},
        {
            "type": "book_delta",
            "ts_ms": t0 + 35_000,
            "data": {"changes": [{"asset_id": "T_SHARED", "side": "BUY", "price": "0.45", "size": "150"}]},
        },
        {"type": "geoblock", "ts_ms": t0 + 35_000, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0 + 35_000, "data": {"rtt_ms": 50.0}},
        {"type": "meta_snapshot", "ts_ms": t0 + 35_000, "data": {"pairs": [p1, p2]}},
    ]

    rep = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"))
    by_key = {(s["scenario"], s["latency_deduction"]): s for s in rep["scenarios"]}
    assert by_key[("baseline", False)]["trades_executed"] == 1
    assert by_key[("baseline", True)]["trades_executed"] == 1


def test_gate0b_suspect_hold_delays_until_post_trigger_meta_and_blocks_pretrigger_poll() -> None:
    """Claude H-4, Codex H14, & R2-M1: SUSPECT_HOLD rejects pre-trigger request_start_ts_ms polls."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    end_iso = datetime.fromtimestamp((t0 + 2 * 86_400_000) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p1 = _pair_meta_dict("p1", leg1_tok="T1", leg2_tok="T2", end_iso=end_iso)

    records = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"request_start_ts_ms": t0, "pairs": [p1]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T1", "bids": [["0.48", "200", t0]], "asks": [["0.50", "200", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T2", "bids": [["0.50", "200", t0]], "asks": [["0.52", "200", t0]]}},
        # t0 + 2000ms: jump triggers SUSPECT_HOLD at t0 + 2300ms
        {
            "type": "book_delta",
            "ts_ms": t0 + 2000,
            "data": {
                "changes": [
                    {"asset_id": "T1", "side": "SELL", "price": "0.40", "size": "200"},
                    {"asset_id": "T2", "side": "SELL", "price": "0.40", "size": "200"},
                ]
            },
        },
        # R2-M1: In-flight poll started BEFORE trigger (request_start_ts_ms = t0 + 2100 < t0 + 2300) MUST NOT release!
        {"type": "meta_snapshot", "ts_ms": t0 + 3000, "data": {"request_start_ts_ms": t0 + 2100, "pairs": [p1]}},
        {"type": "ws_ping", "ts_ms": t0 + 3100, "data": {"rtt_ms": 50.0}},
    ]

    rep_blocked = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"))
    by_key = {(s["scenario"], s["latency_deduction"]): s for s in rep_blocked["scenarios"]}
    assert by_key[("baseline", False)]["suspect_hold_triggers"] == 1
    assert by_key[("baseline", False)]["trades_executed"] == 0

    # Post-trigger poll (request_start_ts_ms >= t0 + 2300) releases into half-cap cooldown (<= $40)
    records_with_reverify = [
        *records,
        {"type": "meta_snapshot", "ts_ms": t0 + 5000, "data": {"request_start_ts_ms": t0 + 4900, "pairs": [p1]}},
    ]
    rep_released = run_gate0b_simulation(records_with_reverify, cfg=cfg, p_m=Decimal("0.005"))
    b_rel = {(s["scenario"], s["latency_deduction"]): s for s in rep_released["scenarios"]}[("baseline", False)]
    assert b_rel["trades_executed"] == 1
    assert Decimal(b_rel["peak_deployed_usdc"]) <= Decimal("40.00")


def test_gate0b_fail_closed_liveness_taint_tick_in_flight_and_quarantine_floor() -> None:
    cfg = load_config()
    t0 = 1_796_000_000_000
    end_iso = datetime.fromtimestamp((t0 + 2 * 86_400_000) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p1 = _pair_meta_dict("p1", leg1_tok="T1", leg2_tok="T2", end_iso=end_iso, tick="0.001")
    p2 = _pair_meta_dict("p2", leg1_tok="T3", leg2_tok="T4", end_iso=end_iso, tick="0.01")

    no_geo = [
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"pairs": [p1]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T1", "bids": [["0.40", "100", t0]], "asks": [["0.42", "100", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T2", "bids": [["0.40", "100", t0]], "asks": [["0.42", "100", t0]]}},
        {"type": "ws_ping", "ts_ms": t0 + 1000, "data": {"rtt_ms": 50.0}},
    ]
    assert run_gate0b_simulation(no_geo, cfg=cfg, p_m=Decimal("0.005"))["scenarios"][0]["trades_executed"] == 0

    stale_meta = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"pairs": [p1]}},
        {"type": "geoblock", "ts_ms": t0 + 95_000, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0 + 95_000, "data": {"rtt_ms": 50.0}},
        {"type": "book_snapshot", "ts_ms": t0 + 95_000, "data": {"asset_id": "T1", "bids": [["0.40", "100", t0]], "asks": [["0.42", "100", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0 + 95_000, "data": {"asset_id": "T2", "bids": [["0.40", "100", t0]], "asks": [["0.42", "100", t0]]}},
        {"type": "ws_ping", "ts_ms": t0 + 96_000, "data": {"rtt_ms": 50.0}},
    ]
    assert run_gate0b_simulation(stale_meta, cfg=cfg, p_m=Decimal("0.005"))["scenarios"][0]["trades_executed"] == 0

    two_pairs = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"pairs": [p1, p2]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T2", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        {"type": "ws_ping", "ts_ms": t0 + 5_000, "data": {"rtt_ms": 50.0}},
        {"type": "book_snapshot", "ts_ms": t0 + 5_000, "data": {"asset_id": "T3", "bids": [["0.40", "200", t0 + 5_000]], "asks": [["0.42", "200", t0 + 5_000]]}},
        {"type": "book_snapshot", "ts_ms": t0 + 5_000, "data": {"asset_id": "T4", "bids": [["0.40", "200", t0 + 5_000]], "asks": [["0.42", "200", t0 + 5_000]]}},
        {"type": "ws_ping", "ts_ms": t0 + 10_000, "data": {"rtt_ms": 50.0}},
    ]
    rep_inflight = run_gate0b_simulation(two_pairs, cfg=cfg, p_m=Decimal("0.005"))
    assert {(s["scenario"], s["latency_deduction"]): s for s in rep_inflight["scenarios"]}[("baseline", True)]["trades_executed"] == 1

    # R2-M2: Quarantined position with high spoof Bids cannot inflate NAV_c above initial_nav
    quar_inflate = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"pairs": [p1]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T2", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        # At t0 + 1000ms (after trade at t0+300ms): huge spoof bids 0.90 + 0.90 = 1.80, then quarantined!
        {"type": "book_delta", "ts_ms": t0 + 1000, "data": {"changes": [{"asset_id": "T1", "side": "BUY", "price": "0.90", "size": "500"}]}},
        {"type": "book_delta", "ts_ms": t0 + 1000, "data": {"changes": [{"asset_id": "T2", "side": "BUY", "price": "0.90", "size": "500"}]}},
        {"type": "metadata_anomaly", "ts_ms": t0 + 1500, "data": {"pair_id": "p1", "quarantine": True, "reasons": ["rules_changed"]}},
    ]
    rep_q = run_gate0b_simulation(quar_inflate, cfg=cfg, p_m=Decimal("0.005"))
    assert Decimal(rep_q["scenarios"][0]["final_conservative_nav_usdc"]) <= Decimal("2000.00")


def test_gate0b_gate0a_nogo_coupling_pm_floor_and_exit_code_2(tmp_path: Path) -> None:
    rec_dir = tmp_path / "rec"
    rec_dir.mkdir(parents=True, exist_ok=True)
    t0 = 1_796_000_000_000
    day_str = datetime.fromtimestamp(t0 / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    stream_file = rec_dir / f"stream_{day_str}.jsonl"
    writer = DailyRotatingWriter(rec_dir, compress=False)
    writer.write("session_start", {"parser_sha256": "sha_abc", "freeze_verified": True}, ts_ms=t0)
    writer.write("ws_ping", {"rtt_ms": 50.0}, ts_ms=t0 + 1000)
    writer.close()
    assert stream_file.exists()

    g0a_path = tmp_path / "gate0a.json"
    g0a_path.write_text(
        json.dumps(
            {
                "parser_sha256": "sha_abc",
                "freeze_verified": True,
                "final_verdict": "NO-GO",
                "final_p_m_effective": "0.091398",
                "conservative_with_disputed": {"p_m_effective": "0.005"},
                "temporal_holdout": {
                    "out_of_sample_resolved": {"p_m_effective": "0.005"},
                    "out_of_sample_conservative": {"p_m_effective": "0.091398"},
                },
            }
        ),
        encoding="utf-8",
    )

    rc = gate0b_main(
        [
            "--recordings-dir",
            str(rec_dir),
            "--gate0a-report",
            str(g0a_path),
            "--p-m",
            "0",
            "--out-json",
            str(tmp_path / "out.json"),
            "--out-md",
            str(tmp_path / "out.md"),
        ]
    )
    assert rc == 2
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert out["verdict"] == "NO-GO"
    assert "gate0a_not_go" in out["reason"]
    assert Decimal(out["p_m_input"]) == Decimal("0.091398")

    # Standalone dev mode without Gate 0A report MUST STILL exit 2
    rc2 = gate0b_main(
        [
            "--recordings-dir",
            str(rec_dir),
            "--allow-standalone-dev",
            "--p-m",
            "0",
            "--out-json",
            str(tmp_path / "out2.json"),
            "--out-md",
            str(tmp_path / "out2.md"),
        ]
    )
    assert rc2 == 2
    out2 = json.loads((tmp_path / "out2.json").read_text(encoding="utf-8"))
    assert Decimal(out2["p_m_input"]) == Decimal("0.005")


# ---------------------------------------------------------------------------
# CX-8, CX-9, CX-10 Codex PoC Regression Tests
# ---------------------------------------------------------------------------


async def test_cx8_book_recorder_ctf_denom0_checksum_race_and_ancillary_latch(tmp_path: Path) -> None:
    """CX-8 (POC #59, #69, #90): CTF denom=0 stays UNRESOLVED, replaced book/epoch skips, ancillary latches."""
    from poly_arb.models import OracleStatus
    from poly_arb.phase0.book_recorder import _resolve_leg_settlement

    # POC #59: CTF payout_denominator == 0 MUST NOT fall back to Gamma closed=True or CLOB RESOLVED
    oa_unres, _, _, src_unres = _resolve_leg_settlement(
        gamma_m={"closed": True, "umaResolutionStatus": "resolved", "outcomePrices": json.dumps(["0", "1"])},
        clob_m={
            "closed": True,
            "is_50_50_outcome": False,
            "tokens": [
                {"token_id": "y1", "outcome": "Yes", "winner": False},
                {"token_id": "n1", "outcome": "No", "winner": True},
            ],
        },
        ctf_m={"resolved": False, "payout_denominator": 0, "payout_numerators": [0, 0]},
        yes_token_id="y1",
        no_token_id="n1",
    )
    assert oa_unres.status == OracleStatus.UNRESOLVED
    assert oa_unres.yes_payout is None
    assert src_unres == "ctf"

    # Preserves DISPUTED if Gamma explicitly says disputed even when CTF denom == 0
    oa_disp, _, _, _ = _resolve_leg_settlement(
        gamma_m={"closed": True, "umaResolutionStatus": "disputed", "outcomePrices": json.dumps(["0.5", "0.5"])},
        clob_m=None,
        ctf_m={"resolved": False, "payout_denominator": 0, "payout_numerators": [0, 0]},
        yes_token_id="y1",
        no_token_id="n1",
    )
    assert oa_disp.status == OracleStatus.DISPUTED

    # POC #69: REST checksum race when _books[tok] object or _ws_epoch is replaced mid-flight
    cfg = load_config()
    rec = ReadOnlyBookRecorder(cfg, out_dir=tmp_path / "rec_race", allow_unfrozen_dev=True, compress=False)
    try:
        rec._ws_epoch = 1
        rec._handle_ws_payload(
            json.dumps(
                {
                    "event_type": "book",
                    "asset_id": "tok_r",
                    "timestamp": "1000",
                    "hash": "h1",
                    "bids": [{"price": "0.40", "size": "100"}],
                    "asks": [{"price": "0.42", "size": "100"}],
                }
            ),
            now_ms=1000,
        )

        class _BookReplaceClient:
            async def get_book(self, token_id: str) -> OrderBookSnapshot:
                # Replace _books[tok] mid-flight with a fresh object!
                new_st = LiveOrderBookState(token_id)
                snap = OrderBookSnapshot(
                    asset_id=token_id,
                    bids=(BookLevel(Decimal("0.40"), Decimal("100"), 1000),),
                    asks=(BookLevel(Decimal("0.42"), Decimal("100"), 1000),),
                    timestamp_ms=1000,
                )
                new_st.apply_snapshot(snap, 2000)
                rec._books[token_id] = new_st
                return snap

        res_rep = await rec._verify_token_checksum(_BookReplaceClient(), "tok_r", top_n=5)  # type: ignore[arg-type]
        assert res_rep == "skipped_inflight_delta"

        class _EpochBumpClient:
            async def get_book(self, token_id: str) -> OrderBookSnapshot:
                rec._ws_epoch += 1
                return OrderBookSnapshot(
                    asset_id=token_id,
                    bids=(BookLevel(Decimal("0.40"), Decimal("100"), 1000),),
                    asks=(BookLevel(Decimal("0.42"), Decimal("100"), 1000),),
                    timestamp_ms=1000,
                )

        res_ep = await rec._verify_token_checksum(_EpochBumpClient(), "tok_r", top_n=5)  # type: ignore[arg-type]
        assert res_ep == "skipped_inflight_delta"
        assert rec.stats["checksum_ok"] == 0
    finally:
        rec.close()

    # POC #90: Ancillary data "" -> "first" -> "second" MUST latch and quarantine!
    rec_anc = ReadOnlyBookRecorder(cfg, out_dir=tmp_path / "rec_anc", allow_unfrozen_dev=True, compress=False)

    class _AncillaryClient:
        def __init__(self) -> None:
            self.round = 0

        async def get_geoblock(self) -> dict[str, Any]:
            return {"blocked": False, "country": "IE"}

        async def fetch_gamma_events(self, **kwargs: Any) -> list[dict[str, Any]]:
            self.round += 1
            if self.round == 1:
                return [_live_gamma_event(ev_id="anc_ev", anc_a="", anc_b="")]
            if self.round == 2:
                return [_live_gamma_event(ev_id="anc_ev", anc_a="first_anc", anc_b="")]
            return [_live_gamma_event(ev_id="anc_ev", anc_a="second_anc", anc_b="")]

    anc_client = _AncillaryClient()
    try:
        await rec_anc._refresh_metadata_once(anc_client)  # type: ignore[arg-type]
        assert not rec_anc._quarantined_pairs
        await rec_anc._refresh_metadata_once(anc_client)  # type: ignore[arg-type]
        # Latched "first_anc" -> next change to "second_anc" MUST quarantine!
        await rec_anc._refresh_metadata_once(anc_client)  # type: ignore[arg-type]
        assert len(rec_anc._quarantined_pairs) == 1
    finally:
        rec_anc.close()

    anc_events = load_recorded_events(list((tmp_path / "rec_anc").glob("stream_*.jsonl")))
    anoms = [e for e in anc_events if e["type"] == "metadata_anomaly"]
    assert any(a["data"]["quarantine"] is True and "ancillary_data_a_changed" in a["data"]["reasons"] for a in anoms)


def test_cx9_quarantine_risk_halt_per_token_checksum_freeze_and_matured_settlements() -> None:
    """CX-9 (POC #64, #65, #72, #77, #180, #189, #190): All critical false-GO vectors fail closed."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    day_ms = 86_400_000
    g0a_go = {
        "final_verdict": "GO",
        "freeze_verified": True,
        "parser_sha256": "sha_go_test",
        "final_p_m_effective": "0.005",
        "conservative_with_disputed": {"p_m_effective": "0.005"},
    }

    # 1. POC #77 / #189 / #190: Quarantined positions + peak_drawdown_halt MUST be NO-GO
    def _quar_pair_fn(ts_ms: int) -> list[dict[str, Any]]:
        if ts_ms < t0 + day_ms:
            end_iso = datetime.fromtimestamp((t0 + day_ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            return [_pair_meta_dict("p_d0", leg1_tok="A0", leg2_tok="B0", cluster_key="c|0", end_iso=end_iso)]
        end_iso_q = datetime.fromtimestamp((t0 + 16 * day_ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return [
            _pair_meta_dict(f"p_q{k}", leg1_tok=f"AQ{k}", leg2_tok=f"BQ{k}", cluster_key=f"c|q{k}", end_iso=end_iso_q)
            for k in (1, 2, 3)
        ]

    extra_q = [
        {"type": "book_snapshot", "ts_ms": t0 + 1000, "data": {"asset_id": "A0", "bids": [["0.30", "200", t0 + 1000]], "asks": [["0.32", "200", t0 + 1000]]}},
        {"type": "book_snapshot", "ts_ms": t0 + 1000, "data": {"asset_id": "B0", "bids": [["0.30", "200", t0 + 1000]], "asks": [["0.32", "200", t0 + 1000]]}},
        {"type": "settlement_confirmed", "ts_ms": t0 + day_ms, "data": {"pair_id": "p_d0", "a_s": "0", "b_s": "0", "payout_per_share": "1"}},
    ]
    for k in (1, 2, 3):
        ts_qk = t0 + day_ms + k * 60_000 + 1000
        extra_q.extend(
            [
                {"type": "book_snapshot", "ts_ms": ts_qk, "data": {"asset_id": f"AQ{k}", "bids": [["0.40", "500", ts_qk]], "asks": [["0.32", "500", ts_qk]]}},
                {"type": "book_snapshot", "ts_ms": ts_qk, "data": {"asset_id": f"BQ{k}", "bids": [["0.40", "500", ts_qk]], "asks": [["0.32", "500", ts_qk]]}},
                {"type": "book_snapshot", "ts_ms": t0 + 2 * day_ms - 5000, "data": {"asset_id": f"AQ{k}", "bids": [["0.01", "500", t0 + 2 * day_ms - 5000]], "asks": [["0.32", "500", ts_qk]]}},
                {"type": "book_snapshot", "ts_ms": t0 + 2 * day_ms - 5000, "data": {"asset_id": f"BQ{k}", "bids": [["0.01", "500", t0 + 2 * day_ms - 5000]], "asks": [["0.32", "500", ts_qk]]}},
                {"type": "metadata_anomaly", "ts_ms": t0 + 2 * day_ms, "data": {"pair_id": f"p_q{k}", "quarantine": True, "reasons": ["rules_changed"]}},
            ]
        )
    rec_q = _build_continuous_14d_stream(t0=t0, days=14.1, pair_metas_fn=_quar_pair_fn, initial_books={}, extra_events=extra_q)
    rep_q = run_gate0b_simulation(rec_q, cfg=cfg, p_m=Decimal("0.005"), gate0a_report=g0a_go)
    b_q = {(s["scenario"], s["latency_deduction"]): s for s in rep_q["scenarios"]}[("baseline", True)]
    assert b_q["risk_halted"] is True
    assert Decimal(b_q["final_conservative_nav_usdc"]) < Decimal("2000.00")
    assert rep_q["verdict"] == "NO-GO"
    assert "risk_halted_or_nav_drawdown" in rep_q["reason"]

    # 2. POC #64 / #72 / #189: Single unrelated checksum_result MUST NOT pass GO
    def _clean_daily_pair_fn(ts_ms: int) -> list[dict[str, Any]]:
        d = (ts_ms - t0) // day_ms
        end_iso = datetime.fromtimestamp((t0 + (d + 1) * day_ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return [_pair_meta_dict(f"p_d{d}", leg1_tok=f"A_{d}", leg2_tok=f"B_{d}", cluster_key=f"btc|d{d}", end_iso=end_iso)]

    extra_clean: list[dict[str, Any]] = []
    for d in range(15):
        ts_d = t0 + d * day_ms + 1000
        extra_clean.append({"type": "book_snapshot", "ts_ms": ts_d, "data": {"asset_id": f"A_{d}", "bids": [["0.40", "200", ts_d]], "asks": [["0.42", "200", ts_d]]}})
        extra_clean.append({"type": "book_snapshot", "ts_ms": ts_d, "data": {"asset_id": f"B_{d}", "bids": [["0.42", "200", ts_d]], "asks": [["0.44", "200", ts_d]]}})
        if d < 14:
            extra_clean.append({"type": "settlement_confirmed", "ts_ms": t0 + (d + 1) * day_ms, "data": {"pair_id": f"p_d{d}", "a_s": "0", "b_s": "0", "payout_per_share": "1"}})

    rec_unrel = _build_continuous_14d_stream(
        t0=t0,
        days=14.1,
        pair_metas_fn=_clean_daily_pair_fn,
        initial_books={},
        extra_events=[
            *extra_clean,
            {"type": "checksum_result", "ts_ms": t0, "data": {"asset_id": "UNRELATED_TOK", "matched": True}},
        ],
        emit_checksums=False,
    )
    rep_unrel = run_gate0b_simulation(rec_unrel, cfg=cfg, p_m=Decimal("0.005"), gate0a_report=g0a_go)
    assert rep_unrel["verdict"] != "GO"
    assert rep_unrel["verdict"] == "INSUFFICIENT_COVERAGE"

    # 3. POC #64 / #72 / #189: Missing freeze_verified key in gate0a_report MUST NOT pass GO
    rec_go = _build_continuous_14d_stream(
        t0=t0,
        days=14.1,
        pair_metas_fn=_clean_daily_pair_fn,
        initial_books={},
        extra_events=extra_clean,
    )
    g0a_missing_freeze = {k: v for k, v in g0a_go.items() if k != "freeze_verified"}
    rep_mf = run_gate0b_simulation(rec_go, cfg=cfg, p_m=Decimal("0.005"), gate0a_report=g0a_missing_freeze)
    assert rep_mf["verdict"] == "NO-GO"
    assert "gate0a_not_go" in rep_mf["reason"]

    # 4. POC #189: 0 matured settlements over 14-day recording MUST NOT pass GO
    end_16d = datetime.fromtimestamp((t0 + 16 * day_ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p_16d_a = _pair_meta_dict("p_16a", leg1_tok="U1", leg2_tok="U2", cluster_key="c|16a", end_iso=end_16d)
    p_16d_b = _pair_meta_dict("p_16b", leg1_tok="U3", leg2_tok="U4", cluster_key="c|16b", end_iso=end_16d)
    rec_unmat = _build_continuous_14d_stream(
        t0=t0,
        days=14.1,
        pair_metas_fn=lambda ts: [p_16d_a, p_16d_b],
        initial_books={
            "U1": ([["0.10", "500", t0]], [["0.15", "500", t0]]),
            "U2": ([["0.10", "500", t0]], [["0.15", "500", t0]]),
        },
        extra_events=[
            {"type": "book_snapshot", "ts_ms": t0 + 2 * day_ms, "data": {"asset_id": "U3", "bids": [["0.10", "500", t0 + 2 * day_ms]], "asks": [["0.15", "500", t0 + 2 * day_ms]]}},
            {"type": "book_snapshot", "ts_ms": t0 + 2 * day_ms, "data": {"asset_id": "U4", "bids": [["0.10", "500", t0 + 2 * day_ms]], "asks": [["0.15", "500", t0 + 2 * day_ms]]}},
        ],
    )
    rep_unmat = run_gate0b_simulation(rec_unmat, cfg=cfg, p_m=Decimal("0.005"), gate0a_report=g0a_go)
    b_unmat = {(s["scenario"], s["latency_deduction"]): s for s in rep_unmat["scenarios"]}[("baseline", True)]
    assert b_unmat["post_24h_trades_executed"] >= 1
    assert b_unmat["matured_positions"] == 0
    assert rep_unmat["verdict"] == "NO-GO"
    assert "INSUFFICIENT_MATURED_SETTLEMENTS" in rep_unmat["reason"]

    # 5. POC #65 & #180: settlement_confirmed / meta_snapshot(RESOLVED) without explicit payouts MUST NOT settle/$1.00
    end_2d = datetime.fromtimestamp((t0 + 2 * day_ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p_nopay = _pair_meta_dict("p_np", leg1_tok="NP1", leg2_tok="NP2", end_iso=end_2d)
    p_nopay_res = _pair_meta_dict("p_np", leg1_tok="NP1", leg2_tok="NP2", end_iso=end_2d, oracle_a="RESOLVED", oracle_b="RESOLVED")
    rec_nopay = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0, "within_budget": True}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"request_start_ts_ms": t0, "pairs": [p_nopay]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "NP1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "NP2", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        {"type": "settlement_confirmed", "ts_ms": t0 + 5_000, "data": {"pair_id": "p_np"}},
        {"type": "meta_snapshot", "ts_ms": t0 + 6_000, "data": {"request_start_ts_ms": t0 + 6_000, "pairs": [p_nopay_res]}},
    ]
    rep_nopay = run_gate0b_simulation(rec_nopay, cfg=cfg, p_m=Decimal("0.005"))
    b_np = {(s["scenario"], s["latency_deduction"]): s for s in rep_nopay["scenarios"]}[("baseline", False)]
    assert b_np["trades_executed"] == 1
    assert b_np["matured_positions"] == 0


def test_cx10_ws_ping_meta_freshness_determinism_pm1_unsub_and_bid_wake() -> None:
    """CX-10 (POC #71, #79, #80..#85, #163): strict ws_ping, tick/meta freshness, determinism, p_m=1, unsub, bid wake."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    end_iso = datetime.fromtimestamp((t0 + 2 * 86_400_000) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p1 = _pair_meta_dict("p1", leg1_tok="T1", leg2_tok="T2", end_iso=end_iso, tick="0.01")

    # 1. POC #163: ws_ping {} or within_budget=False or >2000.01 fails closed
    for bad_ping in ({}, {"rtt_ms": 50.0, "within_budget": False}, {"rtt_ms": 2000.01}):
        rec_ping = [
            {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
            {"type": "ws_ping", "ts_ms": t0, "data": bad_ping},
            {"type": "meta_snapshot", "ts_ms": t0, "data": {"request_start_ts_ms": t0, "pairs": [p1]}},
            {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
            {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T2", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
            {"type": "ws_ping", "ts_ms": t0 + 1000, "data": bad_ping},
        ]
        rep_p = run_gate0b_simulation(rec_ping, cfg=cfg, p_m=Decimal("0.005"))
        assert rep_p["scenarios"][0]["trades_executed"] == 0

    # 2. POC #79: lagged meta_snapshot does NOT overwrite newer WS tick_size_change; 200s-stale req_start rejected
    rec_tick = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0, "within_budget": True}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"request_start_ts_ms": t0, "pairs": [p1]}},
        {"type": "tick_size_change", "ts_ms": t0 + 1000, "data": {"asset_id": "T1", "new_tick_size": "0.001"}},
        # Lagged meta_snapshot started at t0 + 500 < t0 + 1000 with old tick 0.01 MUST NOT overwrite 0.001!
        {"type": "meta_snapshot", "ts_ms": t0 + 1500, "data": {"request_start_ts_ms": t0 + 500, "pairs": [p1]}},
        {"type": "book_snapshot", "ts_ms": t0 + 2000, "data": {"asset_id": "T1", "bids": [["0.400", "200", t0 + 2000]], "asks": [["0.415", "200", t0 + 2000]]}},
        {"type": "book_snapshot", "ts_ms": t0 + 2000, "data": {"asset_id": "T2", "bids": [["0.40", "200", t0 + 2000]], "asks": [["0.42", "200", t0 + 2000]]}},
        {"type": "ws_ping", "ts_ms": t0 + 3000, "data": {"rtt_ms": 50.0, "within_budget": True}},
    ]
    rep_tick = run_gate0b_simulation(rec_tick, cfg=cfg, p_m=Decimal("0.005"))
    b_tick = {(s["scenario"], s["latency_deduction"]): s for s in rep_tick["scenarios"]}[("baseline", False)]
    assert b_tick["trades_executed"] == 1

    rec_stale_meta = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0, "within_budget": True}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"request_start_ts_ms": t0 - 200_000, "pairs": [p1]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T2", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        {"type": "ws_ping", "ts_ms": t0 + 1000, "data": {"rtt_ms": 50.0, "within_budget": True}},
    ]
    rep_sm = run_gate0b_simulation(rec_stale_meta, cfg=cfg, p_m=Decimal("0.005"))
    assert rep_sm["scenarios"][0]["trades_executed"] == 0

    # 3. POC #80..#85: Deterministic output across pair order
    p_a = _pair_meta_dict("p_a", leg1_tok="TA", leg2_tok="TS", cluster_key="ca|1", end_iso=end_iso)
    p_b = _pair_meta_dict("p_b", leg1_tok="TB", leg2_tok="TS", cluster_key="cb|1", end_iso=end_iso)

    def _run_with_pair_order(plist: list[dict[str, Any]]) -> dict[str, Any]:
        recs = [
            {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
            {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0, "within_budget": True}},
            {"type": "meta_snapshot", "ts_ms": t0, "data": {"request_start_ts_ms": t0, "pairs": plist}},
            {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "TA", "bids": [["0.38", "200", t0]], "asks": [["0.40", "200", t0]]}},
            {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "TB", "bids": [["0.38", "200", t0]], "asks": [["0.40", "200", t0]]}},
            {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "TS", "bids": [["0.40", "200", t0]], "asks": [["0.45", "80", t0]]}},
            {"type": "ws_ping", "ts_ms": t0 + 1000, "data": {"rtt_ms": 50.0, "within_budget": True}},
        ]
        return run_gate0b_simulation(recs, cfg=cfg, p_m=Decimal("0.005"))

    rep_ab = _run_with_pair_order([p_a, p_b])
    rep_ba = _run_with_pair_order([p_b, p_a])
    assert rep_ab["scenarios"] == rep_ba["scenarios"]

    # 4. POC #71: p_m = 1 returns clean NO-GO (never crashes with ValueError)
    rep_pm1 = run_gate0b_simulation(
        [{"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0}}],
        cfg=cfg,
        p_m=Decimal("1"),
    )
    assert rep_pm1["verdict"] == "NO-GO"
    assert "invalid_pm_ge_1" in rep_pm1["reason"]

    # 5. POC #71: ws_unsubscribe + resubscribe MUST NOT double-buy same 80 shares
    rec_unsub = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0, "within_budget": True}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"request_start_ts_ms": t0, "pairs": [p1]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "80", t0]]}},
        {"type": "book_snapshot", "ts_ms": t0, "data": {"asset_id": "T2", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        # Trade executes at t0 + 300 consuming all 80 shares of T1 @ 0.42
        {"type": "ws_unsubscribe", "ts_ms": t0 + 35_000, "data": {"assets_ids": ["T1"]}},
        # Resubscribe with identical 80 shares @ 0.42 -> MUST NOT double-buy!
        {"type": "book_snapshot", "ts_ms": t0 + 36_000, "data": {"asset_id": "T1", "bids": [["0.40", "200", t0 + 36_000]], "asks": [["0.42", "80", t0 + 36_000]]}},
        {"type": "checksum_result", "ts_ms": t0 + 36_100, "data": {"asset_id": "T1", "matched": True}},
        {"type": "checksum_result", "ts_ms": t0 + 36_100, "data": {"asset_id": "T2", "matched": True}},
        {"type": "ws_ping", "ts_ms": t0 + 37_000, "data": {"rtt_ms": 50.0, "within_budget": True}},
    ]
    rep_unsub = run_gate0b_simulation(rec_unsub, cfg=cfg, p_m=Decimal("0.005"))
    b_unsub = {(s["scenario"], s["latency_deduction"]): s for s in rep_unsub["scenarios"]}[("baseline", False)]
    assert b_unsub["trades_executed"] == 1

    # 6. POC #71: Bid +300ms virtual wakeup evaluates newly matured Bid without external event at +300ms
    q_pairs = [
        _pair_meta_dict(f"pq{k}", leg1_tok=f"Q1_{k}", leg2_tok=f"Q2_{k}", cluster_key=f"cq|{k}", end_iso=end_iso)
        for k in (1, 2, 3)
    ]
    rec_bid_wake: list[dict[str, Any]] = [
        {"type": "geoblock", "ts_ms": t0, "data": {"blocked": False}},
        {"type": "ws_ping", "ts_ms": t0, "data": {"rtt_ms": 50.0, "within_budget": True}},
        {"type": "meta_snapshot", "ts_ms": t0, "data": {"request_start_ts_ms": t0, "pairs": q_pairs}},
    ]
    for k in (1, 2, 3):
        ts_e = t0 + (k - 1) * 35_000
        if k > 1:
            rec_bid_wake.append({"type": "geoblock", "ts_ms": ts_e, "data": {"blocked": False}})
            rec_bid_wake.append({"type": "ws_ping", "ts_ms": ts_e, "data": {"rtt_ms": 50.0, "within_budget": True}})
            rec_bid_wake.append({"type": "meta_snapshot", "ts_ms": ts_e, "data": {"request_start_ts_ms": ts_e, "pairs": q_pairs}})
            rec_bid_wake.append({"type": "checksum_result", "ts_ms": ts_e, "data": {"asset_id": f"Q1_{k}", "matched": True}})
            rec_bid_wake.append({"type": "checksum_result", "ts_ms": ts_e, "data": {"asset_id": f"Q2_{k}", "matched": True}})
        rec_bid_wake.append({"type": "book_snapshot", "ts_ms": ts_e, "data": {"asset_id": f"Q1_{k}", "bids": [["0.42", "500", ts_e]], "asks": [["0.42", "500", ts_e]]}})
        rec_bid_wake.append({"type": "book_snapshot", "ts_ms": ts_e, "data": {"asset_id": f"Q2_{k}", "bids": [["0.42", "500", ts_e]], "asks": [["0.42", "500", ts_e]]}})
        rec_bid_wake.append({"type": "metadata_anomaly", "ts_ms": ts_e + 1000, "data": {"pair_id": f"pq{k}", "quarantine": True, "reasons": ["rules"]}})
    # At t0 + 75_000: bids on all 3 pairs drop to 0.01 (takes 300ms -> t0 + 75_300 to stabilize); last event is ws_ping at t0 + 75_350
    for k in (1, 2, 3):
        rec_bid_wake.append({"type": "book_snapshot", "ts_ms": t0 + 75_000, "data": {"asset_id": f"Q1_{k}", "bids": [["0.01", "500", t0 + 75_000]], "asks": [["0.42", "500", t0]]}})
        rec_bid_wake.append({"type": "book_snapshot", "ts_ms": t0 + 75_000, "data": {"asset_id": f"Q2_{k}", "bids": [["0.01", "500", t0 + 75_000]], "asks": [["0.42", "500", t0]]}})
    rec_bid_wake.append({"type": "ws_ping", "ts_ms": t0 + 75_350, "data": {"rtt_ms": 50.0, "within_budget": True}})

    rep_bw = run_gate0b_simulation(rec_bid_wake, cfg=cfg, p_m=Decimal("0.005"))
    b_bw = {(s["scenario"], s["latency_deduction"]): s for s in rep_bw["scenarios"]}[("baseline", False)]
    assert b_bw["trades_executed"] == 3
    assert b_bw["risk_halted"] is True
    assert b_bw["risk_halt_reason"] == "peak_drawdown_halt"


def _compact_pair_def(
    pair_id: str,
    *,
    leg1_tok: str,
    leg2_tok: str,
    cluster_key: str = "btc-hourly|2026-12-02T00:00:00Z",
    end_iso: str = "2026-12-02T00:00:00Z",
    tick: str = "0.01",
    min_sz: str = "5",
    rules_hash_a: str = "r1",
    rules_hash_b: str = "r2",
) -> dict[str, Any]:
    return {
        "pair_id": pair_id,
        "cluster_key": cluster_key,
        "end_date_iso": end_iso,
        "leg1_token_id": leg1_tok,
        "leg2_token_id": leg2_tok,
        "rules_hash_a": rules_hash_a,
        "rules_hash_b": rules_hash_b,
        "leg1_params": {
            "minimum_tick_size": tick,
            "minimum_order_size": min_sz,
            "fee_rate_bps": 0,
            "fees_enabled": False,
            "fee_rate": "0",
            "fee_exponent": "1",
        },
        "leg2_params": {
            "minimum_tick_size": tick,
            "minimum_order_size": min_sz,
            "fee_rate_bps": 0,
            "fees_enabled": False,
            "fee_rate": "0",
            "fee_exponent": "1",
        },
    }


def _write_gzip_stream(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")


def test_gate0b_v2_compact_meta_snapshot_and_daily_rotation_replay(tmp_path: Path) -> None:
    """Verify v2 compact meta_snapshot (pair_defs + active_pair_ids + oracle_states), session reset, and daily rotation."""
    cfg = load_config()
    day_ms = 86_400_000
    t0 = 1_796_000_000_000  # 2026-11-30T...
    end_iso = datetime.fromtimestamp((t0 + 3 * day_ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    p1_def = _compact_pair_def("p1", leg1_tok="T1", leg2_tok="T2", end_iso=end_iso)
    p2_def = _compact_pair_def("p2", leg1_tok="T3", leg2_tok="T4", cluster_key="c2|e", end_iso=end_iso)

    day1_records = [
        {"type": "session_start", "seq": 1, "ts_ms": t0, "ws_epoch": 1, "data": {"run_id": "run_v2", "parser_sha256": "sha_v2", "freeze_verified": True}},
        {"type": "geoblock", "seq": 2, "ts_ms": t0, "ws_epoch": 1, "data": {"blocked": False}},
        {"type": "ws_ping", "seq": 3, "ts_ms": t0, "ws_epoch": 1, "data": {"rtt_ms": 40.0, "within_budget": True}},
        {
            "type": "meta_snapshot",
            "seq": 4,
            "ts_ms": t0,
            "ws_epoch": 1,
            "data": {
                "schema_version": 2,
                "request_start_ts_ms": t0,
                "verified_at_ts_ms": t0,
                "pair_defs": [p1_def],
                "active_pair_ids": ["p1"],
                "oracle_states": {},
            },
        },
        {"type": "book_snapshot", "seq": 5, "ts_ms": t0, "ws_epoch": 1, "data": {"asset_id": "T1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        {"type": "book_snapshot", "seq": 6, "ts_ms": t0, "ws_epoch": 1, "data": {"asset_id": "T2", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]}},
        {"type": "checksum_result", "seq": 7, "ts_ms": t0, "ws_epoch": 1, "data": {"asset_id": "T1", "matched": True}},
        {"type": "checksum_result", "seq": 8, "ts_ms": t0, "ws_epoch": 1, "data": {"asset_id": "T2", "matched": True}},
        # Second meta_snapshot omits pair_defs (already emitted) -> simulator must retain known_pair_defs["p1"]!
        {
            "type": "meta_snapshot",
            "seq": 9,
            "ts_ms": t0 + 40_000,
            "ws_epoch": 1,
            "data": {
                "schema_version": 2,
                "request_start_ts_ms": t0 + 40_000,
                "verified_at_ts_ms": t0 + 40_000,
                "pair_defs": [],
                "active_pair_ids": ["p1"],
                "oracle_states": {},
            },
        },
        {"type": "ws_ping", "seq": 10, "ts_ms": t0 + 40_000, "ws_epoch": 1, "data": {"rtt_ms": 40.0, "within_budget": True}},
    ]

    t_day2 = t0 + day_ms
    day2_records = [
        {"type": "geoblock", "seq": 11, "ts_ms": t_day2, "ws_epoch": 1, "data": {"blocked": False}},
        {"type": "ws_ping", "seq": 12, "ts_ms": t_day2, "ws_epoch": 1, "data": {"rtt_ms": 40.0, "within_budget": True}},
        # Daily rotation file re-emits active pair_defs and settles p1 via oracle_states RESOLVED!
        {
            "type": "meta_snapshot",
            "seq": 13,
            "ts_ms": t_day2,
            "ws_epoch": 1,
            "data": {
                "schema_version": 2,
                "request_start_ts_ms": t_day2,
                "verified_at_ts_ms": t_day2,
                "pair_defs": [p1_def, p2_def],
                "active_pair_ids": ["p1", "p2"],
                "oracle_states": {
                    "p1": {
                        "oracle_status_a": "RESOLVED",
                        "oracle_status_b": "RESOLVED",
                        "proposed_yes_payout_a": "0",
                        "proposed_yes_payout_b": "0",
                        "raw_outcome_prices_a": ["0", "1"],
                        "raw_outcome_prices_b": ["0", "1"],
                    }
                },
            },
        },
        {"type": "book_snapshot", "seq": 14, "ts_ms": t_day2, "ws_epoch": 1, "data": {"asset_id": "T3", "bids": [["0.40", "200", t_day2]], "asks": [["0.42", "200", t_day2]]}},
        {"type": "book_snapshot", "seq": 15, "ts_ms": t_day2, "ws_epoch": 1, "data": {"asset_id": "T4", "bids": [["0.40", "200", t_day2]], "asks": [["0.42", "200", t_day2]]}},
        {"type": "checksum_result", "seq": 16, "ts_ms": t_day2, "ws_epoch": 1, "data": {"asset_id": "T3", "matched": True}},
        {"type": "checksum_result", "seq": 17, "ts_ms": t_day2, "ws_epoch": 1, "data": {"asset_id": "T4", "matched": True}},
        # New session_start clears known_pair_defs; p2 omitted from pair_defs on next snapshot must NOT trade!
        {"type": "session_start", "seq": 1, "ts_ms": t_day2 + 1000, "ws_epoch": 2, "data": {"run_id": "run_v2_restart", "parser_sha256": "sha_v2", "freeze_verified": True}},
        {"type": "geoblock", "seq": 2, "ts_ms": t_day2 + 1000, "ws_epoch": 2, "data": {"blocked": False}},
        {"type": "ws_ping", "seq": 3, "ts_ms": t_day2 + 1000, "ws_epoch": 2, "data": {"rtt_ms": 40.0, "within_budget": True}},
        {
            "type": "meta_snapshot",
            "seq": 4,
            "ts_ms": t_day2 + 1000,
            "ws_epoch": 2,
            "data": {
                "schema_version": 2,
                "request_start_ts_ms": t_day2 + 1000,
                "verified_at_ts_ms": t_day2 + 1000,
                "pair_defs": [],
                "active_pair_ids": ["p2"],
                "oracle_states": {},
            },
        },
        {"type": "ws_ping", "seq": 5, "ts_ms": t_day2 + 2000, "ws_epoch": 2, "data": {"rtt_ms": 40.0, "within_budget": True}},
    ]

    f1 = tmp_path / "stream_2026-11-30.jsonl.gz"
    f2 = tmp_path / "stream_2026-12-01.jsonl.gz"
    _write_gzip_stream(f1, day1_records)
    _write_gzip_stream(f2, day2_records)

    rep_stream = run_gate0b_simulation_from_files([f1, f2], cfg=cfg, p_m=Decimal("0.005"))
    rep_mem = run_gate0b_simulation(load_recorded_events([f1, f2]), cfg=cfg, p_m=Decimal("0.005"))
    assert rep_stream["scenarios"] == rep_mem["scenarios"]

    b_lat = {(s["scenario"], s["latency_deduction"]): s for s in rep_stream["scenarios"]}[("baseline", True)]
    assert b_lat["trades_executed"] == 2
    assert b_lat["matured_positions"] == 1


def test_gate0b_streaming_vs_inmemory_bit_for_bit_identical(tmp_path: Path) -> None:
    """Streaming file replay MUST be bit-for-bit identical to in-memory replay across all complex mechanics."""
    cfg = load_config()
    day_ms = 86_400_000
    t0 = 1_796_000_000_000
    end_iso = datetime.fromtimestamp((t0 + 5 * day_ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    p_trade = _compact_pair_def("p_trade", leg1_tok="A1", leg2_tok="B1", cluster_key="c|1", end_iso=end_iso)
    p_lat = _compact_pair_def("p_lat", leg1_tok="A2", leg2_tok="B2", cluster_key="c|2", end_iso=end_iso)
    p_taint = _compact_pair_def("p_taint", leg1_tok="A3", leg2_tok="B3", cluster_key="c|3", end_iso=end_iso)
    p_suspect = _compact_pair_def("p_susp", leg1_tok="A4", leg2_tok="B4", cluster_key="c|4", end_iso=end_iso)
    all_defs = [p_trade, p_lat, p_taint, p_suspect]
    all_pids = [d["pair_id"] for d in all_defs]

    recs: list[dict[str, Any]] = []
    seq = 0

    def _add(rtype: str, ts_ms: int, data: dict[str, Any], ws_epoch: int = 1) -> None:
        nonlocal seq
        seq += 1
        recs.append({"type": rtype, "seq": seq, "ts_ms": ts_ms, "ws_epoch": ws_epoch, "data": data})

    _add("session_start", t0, {"run_id": "r_bit", "parser_sha256": "sha_bit", "freeze_verified": True})
    _add("geoblock", t0, {"blocked": False})
    _add("ws_ping", t0, {"rtt_ms": 100.0, "within_budget": True})
    _add(
        "meta_snapshot",
        t0,
        {
            "schema_version": 2,
            "request_start_ts_ms": t0,
            "verified_at_ts_ms": t0,
            "pair_defs": all_defs,
            "active_pair_ids": all_pids,
            "oracle_states": {},
        },
    )
    for tok in ("A1", "B1", "A2", "B2", "A3", "B3", "A4", "B4"):
        _add("checksum_result", t0, {"asset_id": tok, "matched": True})

    # 1. p_trade: stable trade at t0 + 300ms (cost ~ 0.84)
    _add("book_snapshot", t0, {"asset_id": "A1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]})
    _add("book_snapshot", t0, {"asset_id": "B1", "bids": [["0.40", "200", t0]], "asks": [["0.42", "200", t0]]})

    # 2. p_suspect starts in no-arb zone (0.50 + 0.52 = 1.02 >= 1.00)
    _add("book_snapshot", t0, {"asset_id": "A4", "bids": [["0.48", "200", t0]], "asks": [["0.50", "200", t0]]})
    _add("book_snapshot", t0, {"asset_id": "B4", "bids": [["0.50", "200", t0]], "asks": [["0.52", "200", t0]]})

    # 3. p_taint gets phantom asks at t0 + 500ms, retroactively tainted from t0 + 400ms at t0 + 10_000ms
    _add("book_snapshot", t0 + 500, {"asset_id": "A3", "bids": [["0.40", "200", t0 + 500]], "asks": [["0.42", "200", t0 + 500]]})
    _add("book_snapshot", t0 + 500, {"asset_id": "B3", "bids": [["0.40", "200", t0 + 500]], "asks": [["0.42", "200", t0 + 500]]})
    _add("book_taint", t0 + 10_000, {"asset_id": "A3", "tainted": True, "from_ts_ms": t0 + 400, "reason": "checksum_mismatch"})

    # 4. p_lat: ephemeral liquidity disappears within 450ms (0.42 + 0.52 = 0.94, below rapid-jump threshold) -> latency=True blocks, latency=False trades!
    _add("book_snapshot", t0 + 35_000, {"asset_id": "A2", "bids": [["0.40", "200", t0 + 35_000]], "asks": [["0.42", "200", t0 + 35_000]]})
    _add("book_snapshot", t0 + 35_000, {"asset_id": "B2", "bids": [["0.50", "200", t0 + 35_000]], "asks": [["0.60", "200", t0 + 35_000]]})
    _add("ws_ping", t0 + 35_000, {"rtt_ms": 100.0, "within_budget": True})
    _add("geoblock", t0 + 35_000, {"blocked": False})
    _add("meta_snapshot", t0 + 35_000, {"schema_version": 2, "request_start_ts_ms": t0 + 35_000, "active_pair_ids": all_pids, "oracle_states": {}})
    _add("book_delta", t0 + 36_000, {"changes": [{"asset_id": "B2", "side": "SELL", "price": "0.60", "size": "0"}, {"asset_id": "B2", "side": "SELL", "price": "0.52", "size": "200"}]})
    _add("book_delta", t0 + 36_450, {"changes": [{"asset_id": "B2", "side": "SELL", "price": "0.52", "size": "0"}]})

    # 5. p_suspect jumps into arb at t0 + 70_000 -> SUSPECT_HOLD trigger at +70_300, pre-trigger poll ignored, post-trigger releases!
    _add("ws_ping", t0 + 70_000, {"rtt_ms": 100.0, "within_budget": True})
    _add("geoblock", t0 + 70_000, {"blocked": False})
    _add("meta_snapshot", t0 + 70_000, {"schema_version": 2, "request_start_ts_ms": t0 + 70_000, "active_pair_ids": all_pids, "oracle_states": {}})
    for tok in ("A1", "B1", "A2", "B2", "A3", "B3", "A4", "B4"):
        _add("checksum_result", t0 + 70_000, {"asset_id": tok, "matched": True})
    _add("book_delta", t0 + 70_000, {"changes": [{"asset_id": "A4", "side": "SELL", "price": "0.40", "size": "200"}, {"asset_id": "B4", "side": "SELL", "price": "0.40", "size": "200"}]})
    # Pre-trigger poll (request_start_ts_ms < t0 + 70_300)
    _add("meta_snapshot", t0 + 71_000, {"schema_version": 2, "request_start_ts_ms": t0 + 70_100, "active_pair_ids": all_pids, "oracle_states": {}})
    # Post-trigger poll releases into half-cap cooldown
    _add("meta_snapshot", t0 + 72_000, {"schema_version": 2, "request_start_ts_ms": t0 + 71_500, "active_pair_ids": all_pids, "oracle_states": {}})

    # 6. Settlement on p_trade & quarantine + bid collapse risk halt on p_susp
    _add("settlement_confirmed", t0 + 110_000, {"pair_id": "p_trade", "a_s": "0", "b_s": "0", "payout_per_share": "1"})
    _add("book_snapshot", t0 + 111_000, {"asset_id": "A4", "bids": [["0.01", "500", t0 + 111_000]], "asks": [["0.40", "200", t0 + 70_000]]})
    _add("book_snapshot", t0 + 111_000, {"asset_id": "B4", "bids": [["0.01", "500", t0 + 111_000]], "asks": [["0.40", "200", t0 + 70_000]]})
    _add("metadata_anomaly", t0 + 112_000, {"pair_id": "p_susp", "quarantine": True, "reasons": ["rules_changed"]})
    _add("ws_ping", t0 + 113_000, {"rtt_ms": 100.0, "within_budget": True})

    mid = len(recs) // 2
    f1 = tmp_path / "stream_2026-11-30.jsonl.gz"
    f2 = tmp_path / "stream_2026-12-01.jsonl.gz"
    _write_gzip_stream(f1, recs[:mid])
    _write_gzip_stream(f2, recs[mid:])

    loaded_recs, load_stats = load_recorded_events_with_stats([f1, f2])
    rep_mem = run_gate0b_simulation(loaded_recs, cfg=cfg, p_m=Decimal("0.005"), load_stats=load_stats)
    rep_stream = run_gate0b_simulation_from_files([f1, f2], cfg=cfg, p_m=Decimal("0.005"))

    assert rep_stream["verdict"] == rep_mem["verdict"]
    assert rep_stream["reason"] == rep_mem["reason"]
    assert rep_stream["records_replayed"] == rep_mem["records_replayed"]
    assert rep_stream["load_stats"] == rep_mem["load_stats"]
    assert rep_stream["stream_parser_sha256"] == rep_mem["stream_parser_sha256"]
    assert rep_stream["stream_freeze_verified"] == rep_mem["stream_freeze_verified"]
    assert rep_stream["scenarios"] == rep_mem["scenarios"]

    by_key = {(s["scenario"], s["latency_deduction"]): s for s in rep_stream["scenarios"]}
    assert by_key[("baseline", True)]["suspect_hold_triggers"] == 1
    assert by_key[("baseline", True)]["matured_positions"] == 1
    assert by_key[("baseline", False)]["trades_executed"] > by_key[("baseline", True)]["trades_executed"]


def test_gate0b_streaming_20k_book_deltas_speed_benchmark(tmp_path: Path) -> None:
    """Benchmark: 20,000 book_delta events replayed across all 6 scenarios MUST complete in < 2.0s."""
    cfg = load_config()
    t0 = 1_796_000_000_000
    end_iso = datetime.fromtimestamp((t0 + 2 * 86_400_000) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p1 = _compact_pair_def("p_bench", leg1_tok="TB1", leg2_tok="TB2", end_iso=end_iso)

    gz_path = tmp_path / "stream_2026-11-30.jsonl.gz"
    seq = 0

    def _row(rtype: str, ts_ms: int, data: dict[str, Any]) -> str:
        nonlocal seq
        seq += 1
        return json.dumps({"type": rtype, "seq": seq, "ts_ms": ts_ms, "ws_epoch": 1, "data": data}, separators=(",", ":")) + "\n"

    with gzip.open(gz_path, "wt", encoding="utf-8") as fh:
        fh.write(_row("session_start", t0, {"run_id": "bench", "parser_sha256": "sha_b", "freeze_verified": True}))
        fh.write(_row("geoblock", t0, {"blocked": False}))
        fh.write(_row("ws_ping", t0, {"rtt_ms": 50.0, "within_budget": True}))
        fh.write(
            _row(
                "meta_snapshot",
                t0,
                {
                    "schema_version": 2,
                    "request_start_ts_ms": t0,
                    "verified_at_ts_ms": t0,
                    "pair_defs": [p1],
                    "active_pair_ids": ["p_bench"],
                    "oracle_states": {},
                },
            )
        )
        fh.write(_row("book_snapshot", t0, {"asset_id": "TB1", "bids": [["0.48", "500", t0]], "asks": [["0.51", "500", t0]]}))
        fh.write(_row("book_snapshot", t0, {"asset_id": "TB2", "bids": [["0.48", "500", t0]], "asks": [["0.51", "500", t0]]}))
        fh.write(_row("checksum_result", t0, {"asset_id": "TB1", "matched": True}))
        fh.write(_row("checksum_result", t0, {"asset_id": "TB2", "matched": True}))

        for i in range(1, 20_001):
            ts_i = t0 + i * 20
            if i % 500 == 0:
                fh.write(_row("ws_ping", ts_i, {"rtt_ms": 50.0, "within_budget": True}))
                fh.write(_row("geoblock", ts_i, {"blocked": False}))
                fh.write(_row("meta_snapshot", ts_i, {"schema_version": 2, "request_start_ts_ms": ts_i, "active_pair_ids": ["p_bench"], "oracle_states": {}}))
                fh.write(_row("checksum_result", ts_i, {"asset_id": "TB1", "matched": True}))
                fh.write(_row("checksum_result", ts_i, {"asset_id": "TB2", "matched": True}))
            if i == 10_000:
                # One genuine sub-$1.00 opportunity (0.45 + 0.51 = 0.96, below rapid-jump SUSPECT_HOLD threshold, lasts 3s)
                fh.write(_row("book_delta", ts_i, {"changes": [{"asset_id": "TB1", "side": "SELL", "price": "0.45", "size": "200"}]}))
            elif i == 10_150:
                fh.write(_row("book_delta", ts_i, {"changes": [{"asset_id": "TB1", "side": "SELL", "price": "0.45", "size": "0"}]}))
            elif 10_000 < i < 10_150:
                # Shrinking ask size keeps first_seen_ts_ms stable so TB2 @ 0.51 stays >= 300ms stable
                fh.write(_row("book_delta", ts_i, {"changes": [{"asset_id": "TB2", "side": "SELL", "price": "0.51", "size": str(200 - (i - 10_000))}]}))
            else:
                sz = str(100 + (i % 50))
                fh.write(_row("book_delta", ts_i, {"changes": [{"asset_id": "TB2", "side": "SELL", "price": "0.51", "size": sz}]}))

    t_start = time.perf_counter()
    rep = run_gate0b_simulation_from_files([gz_path], cfg=cfg, p_m=Decimal("0.005"))
    elapsed = time.perf_counter() - t_start

    assert rep["records_replayed"] >= 20_200
    assert elapsed < 2.0, f"20k book_delta replay took {elapsed:.3f}s (>= 2.0s)"
    b_lat = {(s["scenario"], s["latency_deduction"]): s for s in rep["scenarios"]}[("baseline", True)]
    assert b_lat["trades_executed"] == 1
    print(f"[benchmark 20k book_deltas / 6 scenarios] elapsed={elapsed:.3f}s")


def test_review_regressions_quarantined_list_resolved_ahead_and_nonmonotonic_ts(tmp_path: Path) -> None:
    """Verify meta_snapshot quarantined_pairs, A=RESOLVED(YES) ahead of B=UNRESOLVED, and non-monotonic ts_ms fallback."""
    cfg = load_config()
    t0 = 1_796_600_000_000
    end_iso = "2026-12-08T00:00:00Z"
    fee_free_params = {
        "minimum_tick_size": "0.01",
        "minimum_order_size": "5",
        "fee_rate_bps": 0,
        "fees_enabled": False,
        "fee_rate": "0",
        "fee_exponent": "1",
    }
    p_def_q = {
        "pair_id": "p_quar",
        "cluster_key": "btc|2026-12-08T00:00:00Z",
        "end_date_iso": end_iso,
        "leg1_token_id": "Q1",
        "leg2_token_id": "Q2",
        "leg1_params": fee_free_params,
        "leg2_params": fee_free_params,
        "rules_hash_a": "rha",
        "rules_hash_b": "rhb",
    }
    p_def_ahead = {
        **p_def_q,
        "pair_id": "p_ahead",
        "leg1_token_id": "A1",
        "leg2_token_id": "A2",
    }

    records = [
        {"type": "session_start", "seq": 1, "ts_ms": t0, "ws_epoch": 1, "data": {"run_id": "r1", "freeze_verified": True, "parser_sha256": "abc"}},
        {"type": "geoblock", "seq": 2, "ts_ms": t0 + 10, "ws_epoch": 1, "data": {"blocked": False}},
        {"type": "ws_connected", "seq": 3, "ts_ms": t0 + 20, "ws_epoch": 1, "data": {"tokens_count": 4}},
        {"type": "ws_ping", "seq": 4, "ts_ms": t0 + 30, "ws_epoch": 1, "data": {"rtt_ms": 20.0, "within_budget": True}},
        {
            "type": "meta_snapshot",
            "seq": 5,
            "ts_ms": t0 + 40,
            "ws_epoch": 1,
            "data": {
                "schema_version": 2,
                "request_start_ts_ms": t0 + 35,
                "quarantined_pairs": ["p_quar"],
                "pair_defs": [p_def_q, p_def_ahead],
                "active_pair_ids": ["p_quar", "p_ahead"],
                "oracle_states": {
                    "p_ahead": {
                        "oracle_status_a": "RESOLVED",
                        "oracle_status_b": "UNRESOLVED",
                        "raw_outcome_prices_a": ["1", "0"],
                        "raw_outcome_prices_b": ["0.5", "0.5"],
                    }
                },
            },
        },
        {"type": "book_snapshot", "seq": 6, "ts_ms": t0 + 100, "ws_epoch": 1, "data": {"source": "ws", "asset_id": "Q1", "bids": [["0.40", "200", t0]], "asks": [["0.45", "200", t0]]}},
        {"type": "book_snapshot", "seq": 7, "ts_ms": t0 + 100, "ws_epoch": 1, "data": {"source": "ws", "asset_id": "Q2", "bids": [["0.40", "200", t0]], "asks": [["0.50", "200", t0]]}},
        {"type": "book_snapshot", "seq": 8, "ts_ms": t0 + 100, "ws_epoch": 1, "data": {"source": "ws", "asset_id": "A1", "bids": [["0.40", "200", t0]], "asks": [["0.45", "200", t0]]}},
        {"type": "book_snapshot", "seq": 9, "ts_ms": t0 + 100, "ws_epoch": 1, "data": {"source": "ws", "asset_id": "A2", "bids": [["0.40", "200", t0]], "asks": [["0.50", "200", t0]]}},
        {"type": "checksum_result", "seq": 10, "ts_ms": t0 + 110, "ws_epoch": 1, "data": {"asset_id": "Q1", "matched": True}},
        {"type": "checksum_result", "seq": 11, "ts_ms": t0 + 110, "ws_epoch": 1, "data": {"asset_id": "Q2", "matched": True}},
        {"type": "checksum_result", "seq": 12, "ts_ms": t0 + 110, "ws_epoch": 1, "data": {"asset_id": "A1", "matched": True}},
        {"type": "checksum_result", "seq": 13, "ts_ms": t0 + 110, "ws_epoch": 1, "data": {"asset_id": "A2", "matched": True}},
        # Regressing ts_ms on seq=15 vs seq=14 tests Pass-1 non-monotonic ts_ms detection & exact fallback
        {"type": "book_delta", "seq": 14, "ts_ms": t0 + 2_000, "ws_epoch": 1, "data": {"changes": [{"asset_id": "Q1", "side": "SELL", "price": "0.45", "size": "200"}]}},
        {"type": "book_delta", "seq": 15, "ts_ms": t0 + 1_500, "ws_epoch": 1, "data": {"changes": [{"asset_id": "A1", "side": "SELL", "price": "0.45", "size": "200"}]}},
    ]

    fp = tmp_path / "stream_2026-12-07.jsonl.gz"
    with gzip.open(fp, "wt", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")

    rep_file = run_gate0b_simulation_from_files([fp], cfg=cfg, p_m=Decimal("0.005"), allow_standalone_dev=True)
    rep_mem = run_gate0b_simulation(records, cfg=cfg, p_m=Decimal("0.005"), allow_standalone_dev=True)
    assert rep_file["scenarios"] == rep_mem["scenarios"]
    for sc in rep_file["scenarios"]:
        assert sc["trades_executed"] == 0

