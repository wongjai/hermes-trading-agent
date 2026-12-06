"""Unit tests for §1.2 9-cell payout matrix, §7.3 Clopper–Pearson UCB95, and Gate 0A hardening."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from poly_arb.clients.polymarket_ro import PolymarketReadOnlyClient
from poly_arb.config import load_config
from poly_arb.phase0.historical_audit import (
    _fetch_historical_events,
    main as audit_main,
    run_historical_audit_on_events,
)
from poly_arb.slow.template_verifier import ParserFreezeError, write_freeze_manifest
from poly_arb.stats import (
    clopper_pearson_ucb,
    evaluate_gate0a_verdict,
    is_payout_mismatch,
    payout_per_share,
)


_HOURLY_DESC = (
    'This market will resolve to "Yes" if the "Close" price for the BTC/USDT 1 hour candle '
    "that ends on the time and date specified in the title is higher than the price specified "
    'in the title. Otherwise, this market will resolve to "No".\n\n'
    'The resolution source for this market is Binance, specifically the BTC/USDT "Close" prices '
    'currently available at https://www.binance.com/en/trade/BTC_USDT with "1h" and "Candles" '
    "selected on the top bar."
)


def _et_title_from_utc_iso(end_iso: str) -> str:
    dt = datetime.fromisoformat(end_iso.replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))
    hour12 = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%B')} {dt.day}, {hour12}{ampm} ET"


def _closed_cluster_event(
    idx: int,
    end_iso: str,
    price_a: list[str],
    price_b: list[str],
    *,
    uma_a: str = "resolved",
    closed_a: bool = True,
    question_time_label: str | None = None,
) -> dict:
    tlabel = question_time_label or _et_title_from_utc_iso(end_iso)
    return {
        "id": f"ev_{idx}",
        "slug": f"btc-above-{idx}",
        "title": f"BTC above {idx}",
        "endDate": end_iso,
        "negRisk": False,
        "negRiskAugmented": False,
        "series": [{"slug": f"btc-series-{idx % 3}"}],
        "tags": [{"slug": "crypto"}],
        "markets": [
            {
                "id": f"m_{idx}_a",
                "conditionId": f"0xa{idx:04d}",
                "question": f"Bitcoin above 46,000 on {tlabel}?",
                "description": _HOURLY_DESC,
                "endDate": end_iso,
                "createdAt": "2026-10-01T00:00:00Z",
                "active": True,
                "closed": closed_a,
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
                "question": f"Bitcoin above 45,800 on {tlabel}?",
                "description": _HOURLY_DESC,
                "endDate": end_iso,
                "createdAt": "2026-10-01T00:00:00Z",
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


def test_nine_cell_payout_matrix_exact() -> None:
    expected = {
        (Decimal("0"), Decimal("0")): (Decimal("1.0"), False),
        (Decimal("0"), Decimal("0.5")): (Decimal("1.5"), False),
        (Decimal("0"), Decimal("1")): (Decimal("2.0"), False),
        (Decimal("0.5"), Decimal("0")): (Decimal("0.5"), True),
        (Decimal("0.5"), Decimal("0.5")): (Decimal("1.0"), False),
        (Decimal("0.5"), Decimal("1")): (Decimal("1.5"), False),
        (Decimal("1"), Decimal("0")): (Decimal("0.0"), True),
        (Decimal("1"), Decimal("0.5")): (Decimal("0.5"), True),
        (Decimal("1"), Decimal("1")): (Decimal("1.0"), False),
    }
    for (a_s, b_s), (exp_pay, exp_mm) in expected.items():
        assert payout_per_share(a_s, b_s) == exp_pay
        assert is_payout_mismatch(a_s, b_s) is exp_mm


def test_clopper_pearson_ucb95_exact_values() -> None:
    # Closed form k=0: 1 - 0.05^(1/n)
    assert math.isclose(clopper_pearson_ucb(0, 50, 0.95), 1.0 - 0.05 ** (1 / 50), rel_tol=1e-9)
    assert math.isclose(clopper_pearson_ucb(0, 100, 0.95), 1.0 - 0.05 ** (1 / 100), rel_tol=1e-9)
    # Known exact Beta(k+1, n-k) quantile for k=1, n=50, 95% one-sided ~= 0.091418
    u_1_50 = clopper_pearson_ucb(1, 50, 0.95)
    assert 0.0913 < u_1_50 < 0.0916
    # Verify exact binomial tail P(Bin(50, u) <= 1) == 0.05
    p = u_1_50
    tail = (1 - p) ** 50 + 50 * p * ((1 - p) ** 49)
    assert abs(tail - 0.05) < 1e-9


def test_gate0a_verdict_rules() -> None:
    # N_c < 50 -> INCONCLUSIVE
    v_inc = evaluate_gate0a_verdict(n_clusters=30, k_mismatch_clusters=0)
    assert v_inc.verdict == "INCONCLUSIVE"

    # N_c = 100, k = 0 -> UCB95 (~0.029514) > 0.025 -> NO-GO (Claude H-1 fix!)
    v_100 = evaluate_gate0a_verdict(n_clusters=100, k_mismatch_clusters=0)
    assert v_100.verdict == "NO-GO"
    assert v_100.p_m_effective == v_100.ucb95
    assert v_100.p_m_effective > Decimal("0.025")

    # Exact threshold for k=0: N_c=118 -> NO-GO, N_c=119 -> GO
    assert evaluate_gate0a_verdict(n_clusters=118, k_mismatch_clusters=0).verdict == "NO-GO"
    v_119 = evaluate_gate0a_verdict(n_clusters=119, k_mismatch_clusters=0)
    assert v_119.verdict == "GO"
    assert v_119.p_m_effective <= Decimal("0.025")

    # N_c = 700, k = 0 -> GO with floor p_m = 0.005
    v_floor = evaluate_gate0a_verdict(n_clusters=700, k_mismatch_clusters=0)
    assert v_floor.verdict == "GO"
    assert v_floor.p_m_effective == Decimal("0.005")

    # N_c = 100, k = 1 -> UCB95 ~ 0.0466 > 0.025 -> NO-GO
    v_nogo = evaluate_gate0a_verdict(n_clusters=100, k_mismatch_clusters=1)
    assert v_nogo.verdict == "NO-GO"
    assert v_nogo.p_m_effective > Decimal("0.025")


def test_gate0a_ucb95_round_ceiling_and_unrounded_comparison() -> None:
    # For k=0, n=50: 1 - 0.05^(1/50) = 0.058155365...
    # Round-nearest would give 0.058155; ROUND_CEILING MUST give 0.058156!
    v_50 = evaluate_gate0a_verdict(n_clusters=50, k_mismatch_clusters=0)
    assert v_50.ucb95 == Decimal("0.058156")
    assert v_50.verdict == "NO-GO"

    # Unrounded comparison: set max_pm_go just below exact UCB95 of n=119 (0.0248597...)
    exact_119 = Decimal(str(clopper_pearson_ucb(0, 119, 0.95)))
    v_strict = evaluate_gate0a_verdict(
        n_clusters=119,
        k_mismatch_clusters=0,
        max_pm_go=exact_119 - Decimal("1e-9"),
    )
    assert v_strict.verdict == "NO-GO"


def test_historical_audit_hardening_unfrozen_expired_dispute_and_exit_codes(tmp_path: Path) -> None:
    cfg = load_config()
    events = []
    # Build 125 distinct clean clusters across multiple months/days so OOS >= 119 can GO
    for i in range(125):
        month = 10 if i < 5 else 11
        day = 1 + (i % 28)
        hour = (i // 28) % 24
        end_iso = f"2026-{month:02d}-{day:02d}T{hour:02d}:00:00Z"
        events.append(_closed_cluster_event(i, end_iso, ["0", "1"], ["0", "1"]))

    manifest = tmp_path / "parser_freeze.json"
    write_freeze_manifest(
        manifest,
        notes="test freeze",
        holdout_cutoff_utc="2026-11-01T00:00:00Z",
        allow_dirty_dev=True,
    )

    # 1. Unfrozen dev run MUST return DEV_UNFROZEN even with 125 clean clusters
    rep_dev = run_historical_audit_on_events(
        events,
        cfg=cfg,
        dev_unfrozen=True,
        holdout_cutoff_utc="2026-11-01T00:00:00Z",
    )
    assert rep_dev["freeze_verified"] is False
    assert rep_dev["final_verdict"] == "DEV_UNFROZEN"
    assert rep_dev["input_dataset_sha256"]

    # 2. Mismatched holdout_cutoff_utc against manifest raises ParserFreezeError
    with pytest.raises(ParserFreezeError):
        run_historical_audit_on_events(
            events,
            cfg=cfg,
            manifest_path=manifest,
            holdout_cutoff_utc="2026-11-15T00:00:00Z",
        )

    # 3. Clean frozen OOS run (120 OOS clusters, k=0) -> GO and exit code 0
    rep_go = run_historical_audit_on_events(
        events,
        cfg=cfg,
        manifest_path=manifest,
    )
    assert rep_go["freeze_verified"] is True
    assert rep_go["temporal_holdout"]["out_of_sample_resolved"]["n_clusters"] == 120
    assert rep_go["temporal_holdout"]["out_of_sample_resolved"]["n_distinct_days"] == 28
    assert rep_go["temporal_holdout"]["out_of_sample_resolved"]["n_distinct_series"] == 3
    assert rep_go["final_verdict"] == "GO"

    in_jsonl = tmp_path / "events.jsonl"
    in_jsonl.write_text("\n".join(json.dumps(ev) for ev in events) + "\n", encoding="utf-8")
    rc_go = audit_main(
        [
            "--manifest",
            str(manifest),
            "--input-jsonl",
            str(in_jsonl),
            "--out-json",
            str(tmp_path / "go.json"),
            "--out-md",
            str(tmp_path / "go.md"),
        ]
    )
    assert rc_go == 0

    # 4. Codex H18: Add expired (endDate <= as_of) but unclosed (closed=False) DISPUTED market ->
    # MUST be included in historical mode and force conservative NO-GO & CLI exit code 2!
    disputed_expired = _closed_cluster_event(
        999,
        "2026-11-29T12:00:00Z",
        ["0.5", "0.5"],
        ["0", "1"],
        uma_a="disputed",
        closed_a=False,
    )
    events_with_disp = [*events, disputed_expired]
    rep_nogo = run_historical_audit_on_events(
        events_with_disp,
        cfg=cfg,
        manifest_path=manifest,
        as_of_utc=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
    )
    assert rep_nogo["non_clean_pairs"] == 1
    assert rep_nogo["temporal_holdout"]["out_of_sample_conservative"]["k_mismatch_clusters"] == 1
    assert rep_nogo["final_verdict"] == "NO-GO"

    disp_jsonl = tmp_path / "events_disp.jsonl"
    disp_jsonl.write_text("\n".join(json.dumps(ev) for ev in events_with_disp) + "\n", encoding="utf-8")
    rc_nogo = audit_main(
        [
            "--manifest",
            str(manifest),
            "--input-jsonl",
            str(disp_jsonl),
            "--as-of-utc",
            "2026-12-01T00:00:00Z",
            "--out-json",
            str(tmp_path / "nogo.json"),
            "--out-md",
            str(tmp_path / "nogo.md"),
        ]
    )
    assert rc_nogo == 2

    # 5. min_age_days=2.0 excludes the 2026-11-29 disputed event when as_of_utc=2026-12-01T00:00:00Z
    # (1.5 days old < 2.0 days), while keeping older events >= 2 days old!
    rep_aged = run_historical_audit_on_events(
        events_with_disp,
        cfg=cfg,
        manifest_path=manifest,
        as_of_utc=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
        min_age_days=2.0,
    )
    assert rep_aged["non_clean_pairs"] == 0
    assert rep_aged["stage1_rejected_counts"].get("market_too_recent_for_min_age", 0) >= 2
    assert rep_aged["risk_limits_sha256"]


def test_r2_m5_fallback_event_slug_clusters_collapse_conservatively(tmp_path: Path) -> None:
    """R2-M5: 120 same-day events lacking `series` cannot inflate N_c to pass GO."""
    cfg = load_config()
    manifest = tmp_path / "parser_freeze.json"
    write_freeze_manifest(
        manifest,
        notes="r2-m5 test",
        holdout_cutoff_utc="2026-11-01T00:00:00Z",
        allow_dirty_dev=True,
    )

    events = []
    for i in range(125):
        # All events lack `series` (fall back to distinct event_slug) and settle on the same UTC day
        ev = _closed_cluster_event(i, f"2026-11-15T{i % 24:02d}:{i % 60:02d}:00Z", ["0", "1"], ["0", "1"])
        del ev["series"]
        events.append(ev)

    rep = run_historical_audit_on_events(events, cfg=cfg, manifest_path=manifest)
    # Conservative OOS collapses all 125 same-day same-symbol fallback events into 1 cluster -> INCONCLUSIVE!
    assert rep["temporal_holdout"]["out_of_sample_conservative"]["n_clusters"] == 1
    assert rep["temporal_holdout"]["out_of_sample_conservative"]["verdict"] == "INCONCLUSIVE"
    assert rep["final_verdict"] == "INCONCLUSIVE"


@pytest.mark.asyncio
async def test_r2_h5_fetch_historical_events_includes_expired_unclosed_disputes(monkeypatch: pytest.MonkeyPatch) -> None:
    """R2-H5: _fetch_historical_events MUST fetch both closed=True and expired closed=False events."""
    cfg = load_config()
    closed_ev = {"id": "ev_closed", "endDate": "2026-11-01T00:00:00Z", "markets": []}
    expired_open_ev = {"id": "ev_expired_open", "endDate": "2026-11-10T00:00:00Z", "markets": []}
    future_open_ev = {"id": "ev_future_open", "endDate": "2026-12-20T00:00:00Z", "markets": []}

    calls: list[bool | None] = []

    async def _fake_fetch(self, *, closed=None, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(closed)
        if closed is True:
            return [closed_ev]
        return [closed_ev, expired_open_ev, future_open_ev]

    monkeypatch.setattr(PolymarketReadOnlyClient, "fetch_gamma_events", _fake_fetch)

    merged = await _fetch_historical_events(
        cfg,
        tag_slug="crypto",
        max_events=50,
        offset_start=0,
        as_of_utc=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
    )
    assert set(calls) == {True, False}
    merged_ids = [ev["id"] for ev in merged]
    assert merged_ids == ["ev_closed", "ev_expired_open"]


def test_cx3_enddate_jitter_cluster_collapse_blank_series_and_future_closed(tmp_path: Path) -> None:
    """CX-3 (POC #63, #91, #192): 1s endDate jitter collapses to 1 cluster, blank series falls back, future closed rejected."""
    cfg = load_config()
    manifest = tmp_path / "parser_freeze.json"
    write_freeze_manifest(
        manifest,
        notes="cx3 test",
        holdout_cutoff_utc="2026-11-01T00:00:00Z",
        allow_dirty_dev=True,
    )

    # 120 events all watching the exact same December 6, 3AM ET (2026-12-06T08:00:00Z) candle,
    # with +1s staggered Gamma endDate and identical series slug -> MUST collapse to 1 cluster!
    jitter_events = []
    for i in range(120):
        mm = i // 60
        ss = i % 60
        end_iso = f"2026-12-06T08:{mm:02d}:{ss:02d}Z"
        ev = _closed_cluster_event(
            i,
            end_iso,
            ["0", "1"],
            ["0", "1"],
            question_time_label="December 6, 3AM ET",
        )
        ev["series"] = [{"slug": "btc-hourly"}]
        jitter_events.append(ev)

    rep_jitter = run_historical_audit_on_events(
        jitter_events,
        cfg=cfg,
        manifest_path=manifest,
        as_of_utc=datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc),
    )
    assert rep_jitter["temporal_holdout"]["out_of_sample_resolved"]["n_clusters"] == 1
    assert rep_jitter["temporal_holdout"]["out_of_sample_resolved"]["verdict"] == "INCONCLUSIVE"
    assert rep_jitter["final_verdict"] == "INCONCLUSIVE"

    # Blank series `[{"slug": " "}]` across 120 same-day events MUST collapse conservatively to 1 cluster!
    blank_events = []
    for i in range(120):
        end_iso = f"2026-11-15T{i % 24:02d}:00:00Z"
        ev = _closed_cluster_event(i, end_iso, ["0", "1"], ["0", "1"])
        ev["series"] = [{"slug": "   "}]
        blank_events.append(ev)
    rep_blank = run_historical_audit_on_events(blank_events, cfg=cfg, manifest_path=manifest)
    assert rep_blank["temporal_holdout"]["out_of_sample_conservative"]["n_clusters"] == 1
    assert rep_blank["final_verdict"] == "INCONCLUSIVE"

    # POC #192: closed=True event with endDate > as_of_utc MUST be rejected
    fut_ev = _closed_cluster_event(500, "2026-12-20T08:00:00Z", ["0", "1"], ["0", "1"])
    rep_fut = run_historical_audit_on_events(
        [fut_ev],
        cfg=cfg,
        manifest_path=manifest,
        as_of_utc=datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc),
    )
    assert rep_fut["stage1_accepted_markets"] == 0
    assert rep_fut["stage1_rejected_counts"].get("market_after_as_of_utc") == 2


@pytest.mark.asyncio
async def test_cx3_fetch_historical_events_ascending_enddate_pagination(monkeypatch: pytest.MonkeyPatch) -> None:
    """CX-3 (POC #91): open events paginate with order='endDate', ascending=True, offset_start=0 and stop after as_of_utc."""
    cfg = load_config()
    as_of = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    open_calls: list[dict] = []

    # 60 expired unclosed events + 400 future active events; max_events=50, closed offset_start=200
    expired_all = [
        {"id": f"exp_{i}", "endDate": f"2026-11-{(i % 28) + 1:02d}T00:00:00Z", "markets": []}
        for i in range(60)
    ]
    future_all = [
        {"id": f"fut_{i}", "endDate": "2026-12-20T00:00:00Z", "markets": []}
        for i in range(400)
    ]
    open_sorted = [*expired_all, *future_all]

    async def _fake_fetch(self, *, closed=None, order="id", ascending=False, max_events=50, offset_start=0, **kwargs):  # type: ignore[no-untyped-def]
        if closed is True:
            return [{"id": "closed_1", "endDate": "2026-11-01T00:00:00Z", "markets": []}]
        open_calls.append({"order": order, "ascending": ascending, "max_events": max_events, "offset_start": offset_start})
        return open_sorted[offset_start : offset_start + max_events]

    monkeypatch.setattr(PolymarketReadOnlyClient, "fetch_gamma_events", _fake_fetch)

    merged = await _fetch_historical_events(
        cfg,
        tag_slug="crypto",
        max_events=50,
        offset_start=200,
        as_of_utc=as_of,
    )
    assert len(open_calls) == 2
    assert open_calls[0] == {"order": "endDate", "ascending": True, "max_events": 50, "offset_start": 0}
    assert open_calls[1] == {"order": "endDate", "ascending": True, "max_events": 50, "offset_start": 50}
    merged_ids = {ev["id"] for ev in merged}
    assert "closed_1" in merged_ids
    assert all(f"exp_{i}" in merged_ids for i in range(60))
    assert not any(ev_id.startswith("fut_") for ev_id in merged_ids)


def test_cx4_historical_audit_continuous_ctf_payouts_and_denom_zero(tmp_path: Path) -> None:
    """CX-4: CTF [3,1]/4 vs [1,3]/4 triggers continuous MISMATCH; denom=0 triggers conservative NON_CLEAN."""
    cfg = load_config()
    manifest = tmp_path / "parser_freeze.json"
    write_freeze_manifest(
        manifest,
        notes="cx4 audit test",
        holdout_cutoff_utc="2026-11-01T00:00:00Z",
        allow_dirty_dev=True,
    )

    events = [
        _closed_cluster_event(i, f"2026-11-{(i % 28) + 1:02d}T{(i // 28) % 24:02d}:00:00Z", ["0", "1"], ["0", "1"])
        for i in range(1, 121)
    ]
    rep_mm = run_historical_audit_on_events(
        events,
        cfg=cfg,
        manifest_path=manifest,
        ctf_onchain_by_cid={
            "0xa0001": {"outcome_slot_count": 2, "payout_denominator": 4, "payout_numerators": [3, 1]},
            "0xb0001": {"outcome_slot_count": 2, "payout_denominator": 4, "payout_numerators": [1, 3]},
        },
    )
    assert rep_mm["clean_resolved_pairs"] == 120
    assert rep_mm["resolved_only"]["k_mismatch_clusters"] == 1
    assert rep_mm["payout_distribution"] == {"0.50": 1, "1": 119}
    assert rep_mm["final_verdict"] == "NO-GO"

    rep_d0 = run_historical_audit_on_events(
        events,
        cfg=cfg,
        manifest_path=manifest,
        ctf_onchain_by_cid={
            "0xa0001": {"outcome_slot_count": 2, "payout_denominator": 0, "payout_numerators": [0, 0]},
            "0xb0001": {"outcome_slot_count": 2, "payout_denominator": 1, "payout_numerators": [0, 1]},
        },
    )
    assert rep_d0["clean_resolved_pairs"] == 119
    assert rep_d0["non_clean_pairs"] == 1
    assert rep_d0["conservative_with_disputed"]["k_mismatch_clusters"] == 1
    assert rep_d0["final_verdict"] == "NO-GO"
