"""Unit tests for §4.1 pricing/NPV gate, §5.1 risk table, and §7.2 breakeven economics."""

from __future__ import annotations

from decimal import Decimal
import importlib.resources
import json
from pathlib import Path

import httpx
import pytest

from poly_arb.clients.polymarket_ro import PolymarketReadOnlyClient
from poly_arb.config import default_freeze_manifest_path, load_config
from poly_arb.models import BookLevel, FeeSchedule, MarketParamsEpoch, OrderBookSnapshot
from poly_arb.phase0 import day0_probe
from poly_arb.pricing import (
    UnknownFeeScheduleError,
    compute_breakeven_capital_usdc,
    compute_buy_fee_shares,
    compute_conservative_nav,
    compute_market_reference_edge,
    compute_min_edge,
    compute_sell_fee_usdc,
    compute_unit_npv,
    evaluate_ladder_opportunity,
    sweep_asks_for_gross_shares,
    sweep_bids_for_unwind,
)


def test_section_5_1_risk_table_exact_phase2_and_phase3_values() -> None:
    cfg = load_config()

    p2 = cfg.risk_limits.evaluate(Decimal("200"))
    assert p2.max_in_flight_intents == 1
    assert p2.max_deployed_usdc == Decimal("140.00")
    assert p2.max_intent_cost_usdc == Decimal("20.00")
    assert p2.max_single_leg_cost_usdc == Decimal("12.00")
    assert p2.max_pair_cost_usdc == Decimal("20.00")
    assert p2.max_cluster_cost_usdc == Decimal("30.00")
    assert p2.max_rescue_locked_loss_usdc == Decimal("2.000")
    assert p2.max_unwind_realized_loss_usdc == Decimal("5.000")
    assert p2.max_quarantine_exit_loss_usdc == Decimal("6.000")
    assert p2.rolling_24h_loss_halt_usdc == Decimal("10.000")
    assert p2.peak_drawdown_halt_usdc == Decimal("16.00")

    p3 = cfg.risk_limits.evaluate(Decimal("2000"))
    assert p3.max_in_flight_intents == 1
    assert p3.max_deployed_usdc == Decimal("1400.00")
    assert p3.max_intent_cost_usdc == Decimal("80.0")
    assert p3.max_single_leg_cost_usdc == Decimal("45.0")
    assert p3.max_pair_cost_usdc == Decimal("120.0")
    assert p3.max_cluster_cost_usdc == Decimal("250.0")
    assert p3.max_rescue_locked_loss_usdc == Decimal("4.0")
    assert p3.max_unwind_realized_loss_usdc == Decimal("10.0")
    assert p3.max_quarantine_exit_loss_usdc == Decimal("12.0")
    assert p3.rolling_24h_loss_halt_usdc == Decimal("40.0")
    assert p3.peak_drawdown_halt_usdc == Decimal("160.00")


def test_section_7_2_breakeven_capital_formula() -> None:
    b_be = compute_breakeven_capital_usdc(
        monthly_infra_cost_usdc=Decimal("15"),
        avg_utilization=Decimal("0.60"),
        realized_deployed_apy=Decimal("0.25"),
    )
    assert b_be == Decimal("1200")


def test_min_edge_and_unit_npv_odds_ratio_equivalence() -> None:
    # At exact theoretical MinEdge (above e_abs=0.020), unit NPV must be ~0
    t_rem = Decimal("30")
    p_m = Decimal("0.01")
    p_miss = Decimal("0.15")
    l_miss = Decimal("0.03")
    min_edge = compute_min_edge(
        t_rem_days=t_rem,
        p_m=p_m,
        p_miss=p_miss,
        l_miss_usdc=l_miss,
        annual_hurdle_h=Decimal("0.25"),
        edge_abs_floor=Decimal("0.020"),
    )
    assert min_edge > Decimal("0.020")

    npv_at_boundary = compute_unit_npv(
        c_max=Decimal("1") - min_edge,
        t_rem_days=t_rem,
        p_m=p_m,
        p_miss=p_miss,
        l_miss_usdc=l_miss,
        annual_hurdle_h=Decimal("0.25"),
    )
    assert abs(npv_at_boundary) < Decimal("1e-9")

    # Slightly cheaper than boundary -> strictly positive NPV; slightly costlier -> negative NPV
    assert compute_unit_npv(
        c_max=Decimal("1") - min_edge - Decimal("0.001"),
        t_rem_days=t_rem,
        p_m=p_m,
        p_miss=p_miss,
        l_miss_usdc=l_miss,
    ) > 0
    assert compute_unit_npv(
        c_max=Decimal("1") - min_edge + Decimal("0.001"),
        t_rem_days=t_rem,
        p_m=p_m,
        p_miss=p_miss,
        l_miss_usdc=l_miss,
    ) < 0


def test_buy_fee_shares_and_sellability_rejection() -> None:
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))

    sched = FeeSchedule(fees_enabled=True, rate=Decimal("0.01"), exponent=Decimal("1"))
    # Buy 100 shares at $0.50: fee_usdc = 100 * 0.01 * 0.25 = 0.25 -> fee_shares = 0.50
    assert compute_buy_fee_shares(Decimal("100"), Decimal("0.50"), sched) == Decimal("0.500000")

    params = MarketParamsEpoch(
        minimum_tick_size=Decimal("0.01"),
        minimum_order_size=Decimal("5"),
        fee_rate_bps=1000,
        fee_schedule=sched,
    )
    now_ms = 10_000
    # Exactly 5.00 shares available on asks -> after share fee, net_shares < 5.00 -> MUST reject!
    b1 = OrderBookSnapshot(
        asset_id="t1",
        bids=(BookLevel(Decimal("0.40"), Decimal("100"), 1_000),),
        asks=(BookLevel(Decimal("0.42"), Decimal("5.00"), 1_000),),
        timestamp_ms=now_ms,
    )
    b2 = OrderBookSnapshot(
        asset_id="t2",
        bids=(BookLevel(Decimal("0.45"), Decimal("100"), 1_000),),
        asks=(BookLevel(Decimal("0.48"), Decimal("5.00"), 1_000),),
        timestamp_ms=now_ms,
    )
    ev = evaluate_ladder_opportunity(
        book_leg1=b1,
        book_leg2=b2,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
    )
    assert not ev.accepted


def test_stability_300ms_and_single_leg_hard_cap() -> None:
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("200"))  # max_single_leg_cost_usdc = $12.00
    params = MarketParamsEpoch(
        minimum_tick_size=Decimal("0.01"),
        minimum_order_size=Decimal("5"),
        fee_rate_bps=0,
        fee_schedule=FeeSchedule(fees_enabled=False),
    )
    now_ms = 10_000
    # Ask appeared only 100ms ago (< 300ms stability) -> must reject
    b1_flash = OrderBookSnapshot(
        asset_id="t1",
        bids=(BookLevel(Decimal("0.40"), Decimal("100"), 1_000),),
        asks=(BookLevel(Decimal("0.42"), Decimal("100"), 9_900),),
        timestamp_ms=now_ms,
    )
    b2_stable = OrderBookSnapshot(
        asset_id="t2",
        bids=(BookLevel(Decimal("0.45"), Decimal("100"), 1_000),),
        asks=(BookLevel(Decimal("0.48"), Decimal("100"), 1_000),),
        timestamp_ms=now_ms,
    )
    ev_flash = evaluate_ladder_opportunity(
        book_leg1=b1_flash,
        book_leg2=b2_stable,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
    )
    assert not ev_flash.accepted
    assert ev_flash.reject_reason == "insufficient_stable_depth"

    # Once stable, first leg worst cost must be <= $12.00 (Phase 2 single-leg cap)
    b1_stable = OrderBookSnapshot(
        asset_id="t1",
        bids=(BookLevel(Decimal("0.40"), Decimal("100"), 1_000),),
        asks=(BookLevel(Decimal("0.42"), Decimal("100"), 1_000),),
        timestamp_ms=now_ms,
    )
    ev_ok = evaluate_ladder_opportunity(
        book_leg1=b1_stable,
        book_leg2=b2_stable,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
    )
    assert ev_ok.accepted
    assert ev_ok.leg1_quote is not None and ev_ok.leg2_quote is not None
    first_cost = ev_ok.leg1_quote.max_signed_cost_usdc if ev_ok.first_leg == 1 else ev_ok.leg2_quote.max_signed_cost_usdc
    assert first_cost <= limits.max_single_leg_cost_usdc
    assert ev_ok.c_max_total_usdc <= limits.max_intent_cost_usdc


def test_conservative_nav_no_double_counting() -> None:
    nav = compute_conservative_nav(
        free_unreserved_usdc=Decimal("500"),
        reserved_unspent_usdc=Decimal("100"),
        hedged_confirmed_pv=Decimal("1350"),
        pending_settle_floor_value=Decimal("40"),
        unhedged_conservative_bid=Decimal("10"),
    )
    assert nav == Decimal("2000")


def test_codex_h04_multilevel_fee_counterexample() -> None:
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))
    sched = FeeSchedule(fees_enabled=True, rate=Decimal("0.25"), exponent=Decimal("2"))
    params = MarketParamsEpoch(
        minimum_tick_size=Decimal("0.01"),
        minimum_order_size=Decimal("5"),
        fee_rate_bps=0,
        fee_schedule=sched,
    )
    now_ms = 10_000
    asks_multi = (
        BookLevel(Decimal("0.10"), Decimal("1.00"), 1_000),
        BookLevel(Decimal("0.33"), Decimal("2.00"), 1_000),
        BookLevel(Decimal("0.70"), Decimal("2.11"), 1_000),
    )
    quote = sweep_asks_for_gross_shares(
        asks=asks_multi,
        bids=(BookLevel(Decimal("0.09"), Decimal("100"), 1_000),),
        target_gross_shares=Decimal("5.11"),
        params=params,
        unwind_haircut_frac=cfg.pricing.unwind_bid_haircut_frac,
        now_ts_ms=now_ms,
        min_stability_ms=cfg.pricing.level_stability_ms,
    )
    assert quote is not None
    # Peak fee over [0.10, 0.70] occurs at p* = 1/3 -> net_shares < 5.00 (never 5.029517!)
    assert quote.net_shares < Decimal("5.00")

    b1 = OrderBookSnapshot(
        asset_id="t1",
        bids=(BookLevel(Decimal("0.09"), Decimal("100"), 1_000),),
        asks=asks_multi,
        timestamp_ms=now_ms,
    )
    b2 = OrderBookSnapshot(
        asset_id="t2",
        bids=(BookLevel(Decimal("0.14"), Decimal("100"), 1_000),),
        asks=(BookLevel(Decimal("0.15"), Decimal("50"), 1_000),),
        timestamp_ms=now_ms,
    )
    ev = evaluate_ladder_opportunity(
        book_leg1=b1,
        book_leg2=b2,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
    )
    assert not ev.accepted


def test_m5_exponent1_price_improvement_upper_bound_and_pure_decimal_fees() -> None:
    cfg = load_config()
    sched_e1 = FeeSchedule(fees_enabled=True, rate=Decimal("0.02"), exponent=Decimal("1"))
    params = MarketParamsEpoch(
        minimum_tick_size=Decimal("0.01"),
        minimum_order_size=Decimal("5"),
        fee_rate_bps=0,
        fee_schedule=sched_e1,
    )
    q = sweep_asks_for_gross_shares(
        asks=(
            BookLevel(Decimal("0.40"), Decimal("50"), 1_000),
            BookLevel(Decimal("0.44"), Decimal("50"), 1_000),
        ),
        bids=(BookLevel(Decimal("0.38"), Decimal("100"), 1_000),),
        target_gross_shares=Decimal("100"),
        params=params,
        unwind_haircut_frac=cfg.pricing.unwind_bid_haircut_frac,
        now_ts_ms=10_000,
        min_stability_ms=300,
    )
    assert q is not None
    # Exponent=1 over [minimum_tick_size=0.01, p_lim=0.44] maximizes fee at 0.01:
    # 100 * 0.02 * (1 - 0.01) = 1.980000 + dynamic buffer ceil(100/0.05)*MICRO (0.002000) = 1.982000
    assert q.fee_shares == Decimal("1.982000")
    assert q.net_shares == Decimal("98.018000")

    # Fractional Decimal exponent via pure Decimal ln/exp
    sched_frac = FeeSchedule(fees_enabled=True, rate=Decimal("0.10"), exponent=Decimal("1.5"))
    buy_fee = compute_buy_fee_shares(Decimal("100"), Decimal("0.50"), sched_frac)
    sell_fee = compute_sell_fee_usdc(Decimal("100"), Decimal("0.50"), sched_frac)
    # 100 * 0.10 * 0.25^1.5 = 10 * 0.125 = 1.25 USDC -> buy fee shares = 2.500000, sell fee = 1.250000
    assert buy_fee == Decimal("2.500000")
    assert sell_fee == Decimal("1.250000")


def test_unknown_fee_schedule_fails_closed() -> None:
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))
    unknown_sched = FeeSchedule(fees_enabled=True, rate=Decimal("0"), fee_rate_bps_fallback=0)

    with pytest.raises(UnknownFeeScheduleError):
        compute_buy_fee_shares(Decimal("10"), Decimal("0.50"), unknown_sched)
    with pytest.raises(UnknownFeeScheduleError):
        compute_sell_fee_usdc(Decimal("10"), Decimal("0.50"), unknown_sched)

    params_bad = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, unknown_sched)
    params_ok = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, FeeSchedule(fees_enabled=False))
    now_ms = 10_000
    b1 = OrderBookSnapshot("t1", (BookLevel(Decimal("0.40"), Decimal("100"), 1_000),), (BookLevel(Decimal("0.42"), Decimal("100"), 1_000),), now_ms)
    b2 = OrderBookSnapshot("t2", (BookLevel(Decimal("0.45"), Decimal("100"), 1_000),), (BookLevel(Decimal("0.48"), Decimal("100"), 1_000),), now_ms)

    ev = evaluate_ladder_opportunity(
        book_leg1=b1,
        book_leg2=b2,
        params_leg1=params_bad,
        params_leg2=params_ok,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
    )
    assert not ev.accepted
    assert ev.reject_reason == "unknown_fee_schedule"


def test_empty_and_zero_tick_bid_rejected_when_unwind_sellable_required() -> None:
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))
    params = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, FeeSchedule(fees_enabled=False))
    now_ms = 10_000

    b1_empty_bid = OrderBookSnapshot("t1", (), (BookLevel(Decimal("0.30"), Decimal("100"), 1_000),), now_ms)
    b2_valid = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.55"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.58"), Decimal("100"), 1_000),),
        now_ms,
    )

    ev_empty = evaluate_ladder_opportunity(
        book_leg1=b1_empty_bid,
        book_leg2=b2_valid,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=True,
    )
    assert not ev_empty.accepted
    assert ev_empty.reject_reason == "unsellable_unwind_leg"

    # Bid at 0.01 -> round_down(0.01 * 0.95, 0.01) == 0.00 -> must ALSO reject!
    b1_tiny_bid = OrderBookSnapshot(
        "t1",
        (BookLevel(Decimal("0.01"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.30"), Decimal("100"), 1_000),),
        now_ms,
    )
    ev_tiny = evaluate_ladder_opportunity(
        book_leg1=b1_tiny_bid,
        book_leg2=b2_valid,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=True,
    )
    assert not ev_tiny.accepted
    assert ev_tiny.reject_reason == "unsellable_unwind_leg"

    # Explicit require_unwind_sellable=False permits empty bid
    ev_allowed = evaluate_ladder_opportunity(
        book_leg1=b1_empty_bid,
        book_leg2=b2_valid,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=False,
    )
    assert ev_allowed.accepted


def test_symmetric_leg2_single_leg_cap_and_sell_fee_sellability() -> None:
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))  # max_single_leg_cost_usdc = $45.00, intent cap = $80.00
    now_ms = 10_000

    # Leg 1 = 0.05 * 55 = $2.75 (<= $45), Leg 2 = 0.85 * 55 = $46.75 (> $45!), total = $49.51 <= $80
    params_55 = MarketParamsEpoch(Decimal("0.01"), Decimal("55"), 0, FeeSchedule(fees_enabled=False))
    b1 = OrderBookSnapshot("t1", (BookLevel(Decimal("0.04"), Decimal("100"), 1_000),), (BookLevel(Decimal("0.05"), Decimal("100"), 1_000),), now_ms)
    b2 = OrderBookSnapshot("t2", (BookLevel(Decimal("0.80"), Decimal("100"), 1_000),), (BookLevel(Decimal("0.85"), Decimal("100"), 1_000),), now_ms)
    ev_leg2_cap = evaluate_ladder_opportunity(
        book_leg1=b1,
        book_leg2=b2,
        params_leg1=params_55,
        params_leg2=params_55,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
    )
    assert not ev_leg2_cap.accepted

    # Sell-fee deduction on leg 2 pushes unwind notional below $1.05:
    # 5.307 net shares * $0.20 unwind floor = $1.0614 gross (>= $1.05), minus sell fee ($0.127368) = $0.934032 < $1.05
    sched_fee = FeeSchedule(fees_enabled=True, rate=Decimal("0.15"), exponent=Decimal("1"))
    params_leg1_nofee = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, FeeSchedule(fees_enabled=False))
    params_sell = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, sched_fee)
    b1_ok = OrderBookSnapshot(
        "t1",
        (BookLevel(Decimal("0.50"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.30"), Decimal("5.30"), 1_000),),
        now_ms,
    )
    b2_tight_bid = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.22"), Decimal("100"), 1_000),),  # round_down(0.22 * 0.95) = 0.20
        (BookLevel(Decimal("0.23"), Decimal("6.00"), 1_000),),  # net_shares ~5.307 >= 5.00
        now_ms,
    )
    ev_sell_fee = evaluate_ladder_opportunity(
        book_leg1=b1_ok,
        book_leg2=b2_tight_bid,
        params_leg1=params_leg1_nofee,
        params_leg2=params_sell,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=True,
    )
    assert not ev_sell_fee.accepted
    assert ev_sell_fee.reject_reason == "unsellable_unwind_leg"

    # Without sellability constraint, the exact same trade is otherwise valid
    ev_no_unwind = evaluate_ladder_opportunity(
        book_leg1=b1_ok,
        book_leg2=b2_tight_bid,
        params_leg1=params_leg1_nofee,
        params_leg2=params_sell,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=False,
    )
    assert ev_no_unwind.accepted


def test_mandatory_now_ts_ms_and_reject_zero_first_seen_ts() -> None:
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))
    params = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, FeeSchedule(fees_enabled=False))
    now_ms = 10_000

    # Default first_seen_ts_ms=0 must be rejected when level_stability_ms > 0
    b1_zero_ts = OrderBookSnapshot(
        "t1",
        (BookLevel(Decimal("0.40"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.42"), Decimal("100"), 0),),
        now_ms,
    )
    b2_ok = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.45"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.48"), Decimal("100"), 1_000),),
        now_ms,
    )
    ev_zero = evaluate_ladder_opportunity(
        book_leg1=b1_zero_ts,
        book_leg2=b2_ok,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
    )
    assert not ev_zero.accepted
    assert ev_zero.reject_reason == "insufficient_stable_depth"

    # Passing now_ts_ms=None fails closed; omitting now_ts_ms raises TypeError
    b1_ok = OrderBookSnapshot("t1", (BookLevel(Decimal("0.40"), Decimal("100"), 1_000),), (BookLevel(Decimal("0.42"), Decimal("100"), 1_000),), now_ms)
    ev_none = evaluate_ladder_opportunity(
        book_leg1=b1_ok,
        book_leg2=b2_ok,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=None,  # type: ignore[arg-type]
    )
    assert not ev_none.accepted
    assert ev_none.reject_reason == "missing_now_ts_ms"

    with pytest.raises(TypeError):
        evaluate_ladder_opportunity(  # type: ignore[call-arg]
            book_leg1=b1_ok,
            book_leg2=b2_ok,
            params_leg1=params,
            params_leg2=params,
            t_rem_days=Decimal("1"),
            p_m=Decimal("0.005"),
            p_miss=Decimal("0.15"),
            l_miss_usdc=Decimal("0.03"),
            pricing_cfg=cfg.pricing,
            risk_limits=limits,
            remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
            remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
            remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        )


def test_compute_market_reference_edge_independent_of_caps() -> None:
    cfg = load_config()
    params = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, FeeSchedule(fees_enabled=False))
    now_ms = 10_000
    b1 = OrderBookSnapshot("t1", (BookLevel(Decimal("0.40"), Decimal("100"), 1_000),), (BookLevel(Decimal("0.42"), Decimal("500"), 1_000),), now_ms)
    b2 = OrderBookSnapshot("t2", (BookLevel(Decimal("0.45"), Decimal("100"), 1_000),), (BookLevel(Decimal("0.48"), Decimal("500"), 1_000),), now_ms)

    unit_edge, min_depth = compute_market_reference_edge(
        b1, b2, params, params, cfg.pricing, now_ms, ref_shares=Decimal("10")
    )
    # 10 * (0.42 + 0.48) + 0.01 gas = 9.01 -> c_unit = 0.901 -> edge = 0.099
    assert unit_edge == Decimal("0.099")
    assert min_depth == Decimal("210.00")


def test_carbon_r2_h2_stable_bid_unwind_and_full_tick_range_buy_fee() -> None:
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))
    now_ms = 10_000

    # Carbon Pricing PoC A: 0.01-share, 0ms spoof Bid MUST be rejected for an $80 / 88-share entry!
    params_nofee = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, FeeSchedule(fees_enabled=False))
    b1_spoof_bid = OrderBookSnapshot(
        "t1",
        (BookLevel(Decimal("0.40"), Decimal("0.01"), now_ms),),  # 0.01 shares, 0ms old!
        (BookLevel(Decimal("0.42"), Decimal("100"), 1_000),),
        now_ms,
    )
    b2_spoof_bid = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.45"), Decimal("0.01"), now_ms),),  # 0.01 shares, 0ms old!
        (BookLevel(Decimal("0.48"), Decimal("100"), 1_000),),
        now_ms,
    )
    sellable_spoof, proceeds_spoof, _ = sweep_bids_for_unwind(
        b1_spoof_bid.bids,
        required_shares=Decimal("88"),
        params=params_nofee,
        now_ts_ms=now_ms,
        min_stability_ms=cfg.pricing.level_stability_ms,
        unwind_haircut_frac=cfg.pricing.unwind_bid_haircut_frac,
    )
    assert sellable_spoof is False
    assert proceeds_spoof == Decimal("0")

    ev_spoof = evaluate_ladder_opportunity(
        book_leg1=b1_spoof_bid,
        book_leg2=b2_spoof_bid,
        params_leg1=params_nofee,
        params_leg2=params_nofee,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=True,
    )
    assert not ev_spoof.accepted
    assert ev_spoof.reject_reason == "unsellable_unwind_leg"

    # Excessive expected unwind loss (> max_unwind_realized_loss_usdc = $10.00) must ALSO reject!
    # Buy 50 shares @ 0.42 = $21.00; Bid @ 0.15 -> floor 0.14 -> proceeds = $7.00 -> loss = $14.00 > $10.00
    params_min50 = MarketParamsEpoch(Decimal("0.01"), Decimal("50"), 0, FeeSchedule(fees_enabled=False))
    b1_wide_spread = OrderBookSnapshot(
        "t1",
        (BookLevel(Decimal("0.15"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.42"), Decimal("100"), 1_000),),
        now_ms,
    )
    b2_tight = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.46"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.48"), Decimal("100"), 1_000),),
        now_ms,
    )
    ev_loss_cap = evaluate_ladder_opportunity(
        book_leg1=b1_wide_spread,
        book_leg2=b2_tight,
        params_leg1=params_min50,
        params_leg2=params_min50,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=True,
    )
    assert not ev_loss_cap.accepted
    assert ev_loss_cap.reject_reason == "unsellable_unwind_leg"

    # Carbon Pricing PoC B: rate=0.02, exp=1, tick=0.01, gross=5.07 @ 0.40
    # Under [0.01, 0.40] price improvement bound, 5.07 shares -> net < 5.00 -> MUST reject!
    sched_poc_b = FeeSchedule(fees_enabled=True, rate=Decimal("0.02"), exponent=Decimal("1"))
    params_poc_b = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, sched_poc_b)
    q_poc_b = sweep_asks_for_gross_shares(
        asks=(BookLevel(Decimal("0.40"), Decimal("5.07"), 1_000),),
        bids=(BookLevel(Decimal("0.38"), Decimal("100"), 1_000),),
        target_gross_shares=Decimal("5.07"),
        params=params_poc_b,
        unwind_haircut_frac=cfg.pricing.unwind_bid_haircut_frac,
        now_ts_ms=now_ms,
        min_stability_ms=cfg.pricing.level_stability_ms,
    )
    assert q_poc_b is not None
    assert q_poc_b.net_shares < Decimal("5.00")

    b1_poc_b = OrderBookSnapshot(
        "t1",
        (BookLevel(Decimal("0.38"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.40"), Decimal("5.07"), 1_000),),
        now_ms,
    )
    b2_poc_b = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.38"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.40"), Decimal("20"), 1_000),),
        now_ms,
    )
    ev_poc_b = evaluate_ladder_opportunity(
        book_leg1=b1_poc_b,
        book_leg2=b2_poc_b,
        params_leg1=params_poc_b,
        params_leg2=params_poc_b,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
    )
    assert not ev_poc_b.accepted


def test_carbon_r2_m4_shallow_book_fee_pre_deduction() -> None:
    """Carbon Pricing Grid PoC 2: shallow book 0.15 x 7.10 with rate=0.02, exp=1 MUST accept."""
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))
    now_ms = 10_000
    sched = FeeSchedule(fees_enabled=True, rate=Decimal("0.02"), exponent=Decimal("1"))
    params = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, sched)

    # Leg 1: 7.10 shares @ 0.15 -> gross $1.065 >= $1.05, net ~6.959 >= 5.00
    b1 = OrderBookSnapshot(
        "t1",
        (BookLevel(Decimal("0.19"), Decimal("100"), 1_000),),  # floor 0.18 * 6.95 = $1.251 >= $1.05
        (BookLevel(Decimal("0.15"), Decimal("7.10"), 1_000),),
        now_ms,
    )
    b2 = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.22"), Decimal("100"), 1_000),),  # floor 0.20 * 6.95 = $1.39 >= $1.05
        (BookLevel(Decimal("0.25"), Decimal("20"), 1_000),),
        now_ms,
    )
    ev = evaluate_ladder_opportunity(
        book_leg1=b1,
        book_leg2=b2,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=True,
    )
    assert ev.accepted
    assert ev.q_hedged >= Decimal("5.00")


def test_config_gate0b_operational_params_and_wheel_resource_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_config()
    assert cfg.gate0b.min_daily_net_profit_usdc == Decimal("1.00")
    assert cfg.gate0b.confirm_latency_s == 30.0
    assert cfg.gate0b.rest_order_latency_ms == 150
    assert cfg.gate0b.min_coverage_frac == 0.95
    assert cfg.gate0b.max_gap_s == 120.0
    assert cfg.gate0b.meta_lease_max_age_s == 90.0
    assert cfg.gate0b.day0_max_clock_skew_s == 2.0
    assert cfg.endpoints.polygon_rpc_urls == ()

    # Simulate wheel install where repo-root config/* is absent -> uses importlib.resources
    repo_root_cfg = Path(__file__).resolve().parents[1] / "config" / "risk_limits.yaml"
    repo_root_freeze = Path(__file__).resolve().parents[1] / "config" / "parser_freeze.json"
    monkeypatch.setattr("poly_arb.config._repo_config_path", lambda: Path("/nonexistent/risk_limits.yaml"))
    monkeypatch.setattr("poly_arb.config._repo_freeze_manifest_path", lambda: Path("/nonexistent/parser_freeze.json"))

    class _PkgStub:
        def joinpath(self, name: str) -> Path:
            if name == "risk_limits.yaml":
                return repo_root_cfg
            if name == "parser_freeze.json":
                return repo_root_freeze
            raise AssertionError(f"Unexpected resource name: {name}")

    monkeypatch.setattr(importlib.resources, "files", lambda pkg: _PkgStub())
    cfg_wheel = load_config()
    assert cfg_wheel.gate0b.confirm_latency_s == 30.0
    assert cfg_wheel.gate0b.day0_max_clock_skew_s == 2.0
    assert default_freeze_manifest_path() == repo_root_freeze


async def test_polymarket_ro_max_retries_zero_and_trust_env_false() -> None:
    cfg = load_config()
    client = PolymarketReadOnlyClient(cfg.endpoints, max_retries=0)
    assert client._max_retries == 1
    assert client._client.trust_env is False

    async def _fake_get(url: str, params: dict | None = None) -> httpx.Response:
        return httpx.Response(404, request=httpx.Request("GET", url))

    client._client.get = _fake_get  # type: ignore[method-assign]
    with pytest.raises(httpx.HTTPStatusError):
        await client._get_json("https://example.invalid/test")
    await client.aclose()


async def test_polymarket_ro_gamma_batch_clob_verify_and_ctf_eth_call() -> None:
    cfg = load_config()
    client = PolymarketReadOnlyClient(cfg.endpoints)

    get_calls: list[tuple[str, Any]] = []
    rpc_calls: list[tuple[str, str, dict[str, Any]]] = []

    async def _fake_get(url: str, params: dict | None = None) -> httpx.Response:
        get_calls.append((url, params))
        if url.endswith("/markets") and params and "condition_ids" in params:
            cids = str(params["condition_ids"]).split(",")
            return httpx.Response(200, json=[{"conditionId": c} for c in cids], request=httpx.Request("GET", url))
        if "/markets/0xabc" in url:
            return httpx.Response(
                200,
                json={
                    "condition_id": "0xabc",
                    "neg_risk": False,
                    "seconds_delay": 0,
                    "closed": False,
                    "accepting_orders": True,
                    "is_50_50_outcome": False,
                    "minimum_tick_size": "0.01",
                    "minimum_order_size": "5",
                    "tokens": [
                        {"token_id": "1", "outcome": "Yes", "price": 0.6, "winner": False},
                        {"token_id": "2", "outcome": "No", "price": 0.4, "winner": False},
                    ],
                },
                request=httpx.Request("GET", url),
            )
        return httpx.Response(404, request=httpx.Request("GET", url))

    async def _fake_request(method: str, url: str, json: dict[str, Any] | None = None) -> httpx.Response:
        assert method == "POST"
        assert json is not None
        assert json["method"] == "eth_call"
        rpc_calls.append((method, url, json))
        call_data = json["params"][0]["data"]
        if call_data.startswith("0xd42dc0c2"):  # getOutcomeSlotCount -> 2
            res = "0x" + (2).to_bytes(32, "big").hex()
        elif call_data.startswith("0xdd34de67"):  # payoutDenominator -> 1
            res = "0x" + (1).to_bytes(32, "big").hex()
        elif call_data.startswith("0x0504c814"):  # payoutNumerators(cid, i) -> [0, 1]
            idx = int(call_data[-64:], 16)
            res = "0x" + idx.to_bytes(32, "big").hex()
        else:
            raise AssertionError(f"Unexpected selector: {call_data}")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": res}, request=httpx.Request("POST", url))

    client._client.get = _fake_get  # type: ignore[method-assign]
    client._client.request = _fake_request  # type: ignore[method-assign]

    # 1. Batched <=20 GET /markets?condition_ids=...
    cids = [f"0x{i:04x}" for i in range(25)]
    gm = await client.get_gamma_markets_by_condition_ids(cids)
    assert len(gm) == 25
    assert len(get_calls) == 2  # 20 + 5

    # 2. CLOB /markets/{cid} verifier
    clob_info = await client.verify_clob_market_structure("0xabc")
    assert clob_info["neg_risk"] is False
    assert clob_info["accepting_orders"] is True
    assert len(clob_info["tokens"]) == 2

    # 3. Polygon CTF eth_call verifier (refuses Polymarket URLs, reads slot count & payout vector)
    with pytest.raises(ValueError):
        await client.get_ctf_onchain_state("0xabc", "https://clob.polymarket.com")

    ctf_state = await client.get_ctf_onchain_state("0xabc", "https://polygon-rpc.example")
    assert ctf_state["outcome_slot_count"] == 2
    assert ctf_state["payout_denominator"] == 1
    assert ctf_state["payout_numerators"] == [0, 1]
    assert ctf_state["resolved"] is True
    assert len(rpc_calls) == 4
    await client.aclose()


def test_day0_probe_cli_samples_zero_exit_code_2(capsys: pytest.CaptureFixture[str]) -> None:
    rc = day0_probe.main(["--samples", "0"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "FAIL"


async def test_day0_probe_fail_closed_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_config()

    # 1. samples=0 must fail cleanly
    res_zero = await day0_probe.run_day0_probe(cfg, samples=0)
    assert res_zero["verdict"] == "FAIL"
    assert res_zero["error"] is not None

    # 2. Empty probe_tokens -> structured FAIL without crashing
    class _EmptyTokClient:
        def __init__(self, *a: object, **kw: object) -> None:
            pass

        async def __aenter__(self) -> "_EmptyTokClient":
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def get_geoblock(self) -> dict:
            return {"blocked": False}

        async def fetch_gamma_events(self, **kw: object) -> list:
            return []

        async def get_clob_time(self) -> tuple[int, float]:
            return int(1_796_000_000), 10.0

    monkeypatch.setattr(day0_probe, "PolymarketReadOnlyClient", _EmptyTokClient)
    monkeypatch.setattr(day0_probe.time, "time", lambda: 1_796_000_000.0)
    res_empty_tok = await day0_probe.run_day0_probe(cfg, samples=2)
    assert res_empty_tok["verdict"] == "FAIL"
    assert "empty_probe_tokens" in (res_empty_tok["error"] or "")

    # 3. WS PONG timeout -> structured FAIL without traceback
    class _ValidTokClient(_EmptyTokClient):
        async def fetch_gamma_events(self, **kw: object) -> list:
            return [{"markets": [{"acceptingOrders": True, "closed": False, "clobTokenIds": json.dumps(["tok1"])}]}]

    async def _timeout_ws(*a: object, **kw: object) -> list[float]:
        raise TimeoutError("Timed out waiting for CLOB WS PONG")

    monkeypatch.setattr(day0_probe, "PolymarketReadOnlyClient", _ValidTokClient)
    monkeypatch.setattr(day0_probe, "measure_ws_ping_rtts", _timeout_ws)
    res_ws_timeout = await day0_probe.run_day0_probe(cfg, samples=2)
    assert res_ws_timeout["verdict"] == "FAIL"
    assert "TimeoutError" in (res_ws_timeout["error"] or "")

    # 4. Excessive clock skew -> FAIL even when geoblock=False and WS RTT is fast
    async def _fast_ws(*a: object, **kw: object) -> list[float]:
        return [12.0, 15.0] * 5

    monkeypatch.setattr(day0_probe, "measure_ws_ping_rtts", _fast_ws)
    monkeypatch.setattr(day0_probe.time, "time", lambda: 1_796_000_010.0)  # 10s skew > 2.0s max
    res_skew = await day0_probe.run_day0_probe(cfg, samples=10)
    assert res_skew["verdict"] == "FAIL"
    assert res_skew["clock_skew_ok"] is False

    # 5. Low sample count (1 <= samples < 10) -> INCONCLUSIVE (never PASS!)
    monkeypatch.setattr(day0_probe.time, "time", lambda: 1_796_000_000.2)
    monkeypatch.setattr(day0_probe, "measure_ws_ping_rtts", lambda *a, **kw: _async_list([12.0, 15.0]))
    res_low_samples = await day0_probe.run_day0_probe(cfg, samples=2)
    assert res_low_samples["verdict"] == "INCONCLUSIVE"
    assert "insufficient_samples_for_p99" in (res_low_samples["error"] or "")

    # 6. Clean with samples >= 10 within clock skew & RTT budget -> PASS
    monkeypatch.setattr(day0_probe, "measure_ws_ping_rtts", _fast_ws)
    res_pass = await day0_probe.run_day0_probe(cfg, samples=10)
    assert res_pass["verdict"] == "PASS"


async def _async_list(vals: list[float]) -> list[float]:
    return vals


def test_static_zero_key_read_only_boundary() -> None:
    src_root = Path(__file__).resolve().parents[1] / "src" / "poly_arb"
    forbidden = (
        ".post(",
        "private_key",
        "eth_account",
        "py_clob_client",
        "eth_sendRawTransaction",
        "eth_sendTransaction",
        "eth_sign",
        "personal_sign",
    )
    hits: list[str] = []
    request_files: list[Path] = []
    for py_file in sorted(src_root.rglob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        for needle in forbidden:
            if needle in text:
                hits.append(f"{py_file}: {needle}")
        if ".request(" in text:
            request_files.append(py_file)
    assert hits == []

    # Only PolymarketReadOnlyClient may call .request(), strictly for read-only /books and eth_call
    ro_path = src_root / "clients" / "polymarket_ro.py"
    assert request_files == [ro_path]
    ro_text = ro_path.read_text(encoding="utf-8")
    assert ro_text.count(".request(") == 2
    assert '"method": "eth_call"' in ro_text
    assert 'f"{self._ep.clob_base_url}/books"' in ro_text
    assert "/order" not in ro_text


def test_codex_poc_61_signed_sell_order_notional_floor() -> None:
    """CX-5 / PoC #61: FOK sell order signed notional (shares * worst_bid_floor) < $1.05 MUST reject."""
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))
    params = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, FeeSchedule(fees_enabled=False))
    now_ms = 10_000

    # 2 shares @ 0.50 (floor 0.47 -> $0.94) + 3 shares @ 0.20 (floor 0.19 -> $0.57)
    # Total proceeds = $1.51 >= $1.05, BUT signed FOK sell order is 5 * $0.19 = $0.95 < $1.05!
    bids_split = (
        BookLevel(Decimal("0.50"), Decimal("2"), 1_000),
        BookLevel(Decimal("0.20"), Decimal("10"), 1_000),
    )
    sellable, proceeds, worst_floor = sweep_bids_for_unwind(
        bids_split,
        required_shares=Decimal("5"),
        params=params,
        now_ts_ms=now_ms,
        min_stability_ms=cfg.pricing.level_stability_ms,
        unwind_haircut_frac=cfg.pricing.unwind_bid_haircut_frac,
        min_notional_usdc=cfg.pricing.min_notional_usdc,
    )
    assert proceeds == Decimal("1.51")
    assert worst_floor == Decimal("0.19")
    assert sellable is False

    # Same split bid inside evaluate_ladder_opportunity must reject as unsellable_unwind_leg
    b1 = OrderBookSnapshot(
        "t1",
        bids_split,
        (BookLevel(Decimal("0.30"), Decimal("5"), 1_000),),
        now_ms,
    )
    b2 = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.40"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.45"), Decimal("100"), 1_000),),
        now_ms,
    )
    ev = evaluate_ladder_opportunity(
        book_leg1=b1,
        book_leg2=b2,
        params_leg1=params,
        params_leg2=params,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=True,
    )
    assert not ev.accepted
    assert ev.reject_reason == "unsellable_unwind_leg"

    # Positive control: worst floor $0.21 -> 5 * $0.21 = $1.05 >= $1.05 -> sellable
    bids_ok = (
        BookLevel(Decimal("0.50"), Decimal("2"), 1_000),
        BookLevel(Decimal("0.23"), Decimal("10"), 1_000),  # round_down(0.23 * 0.95, 0.01) = 0.21
    )
    sellable_ok, _, worst_floor_ok = sweep_bids_for_unwind(
        bids_ok,
        required_shares=Decimal("5"),
        params=params,
        now_ts_ms=now_ms,
        min_stability_ms=cfg.pricing.level_stability_ms,
        unwind_haircut_frac=cfg.pricing.unwind_bid_haircut_frac,
        min_notional_usdc=cfg.pricing.min_notional_usdc,
    )
    assert worst_floor_ok == Decimal("0.21")
    assert sellable_ok is True


def test_codex_poc_76_ask_breakpoint_and_min_notional_grid() -> None:
    """CX-5 / PoC #76: Shallow profitable ask level q=12 MUST NOT be skipped by coarse size grid."""
    cfg = load_config()
    limits = cfg.risk_limits.evaluate(Decimal("2000"))
    now_ms = 10_000

    params_nofee = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, FeeSchedule(fees_enabled=False))
    b1 = OrderBookSnapshot(
        "t1",
        (BookLevel(Decimal("0.11"), Decimal("100"), 1_000),),  # floor 0.10 * 12 = $1.20 >= $1.05
        (
            BookLevel(Decimal("0.12"), Decimal("12"), 1_000),
            BookLevel(Decimal("0.59"), Decimal("88"), 1_000),
        ),
        now_ms,
    )
    b2 = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.48"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.50"), Decimal("100"), 1_000),),
        now_ms,
    )
    ev = evaluate_ladder_opportunity(
        book_leg1=b1,
        book_leg2=b2,
        params_leg1=params_nofee,
        params_leg2=params_nofee,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=True,
    )
    assert ev.accepted
    assert ev.q_hedged == Decimal("12.00")
    assert ev.leg1_quote is not None and ev.leg1_quote.worst_limit_price == Decimal("0.12")

    # Also verify with fees enabled: breakpoint conversion stays inside the 0.12 level without spilling to 0.59
    params_fee = MarketParamsEpoch(
        Decimal("0.01"),
        Decimal("5"),
        0,
        FeeSchedule(fees_enabled=True, rate=Decimal("0.02"), exponent=Decimal("1")),
    )
    ev_fee = evaluate_ladder_opportunity(
        book_leg1=b1,
        book_leg2=b2,
        params_leg1=params_fee,
        params_leg2=params_fee,
        t_rem_days=Decimal("1"),
        p_m=Decimal("0.005"),
        p_miss=Decimal("0.15"),
        l_miss_usdc=Decimal("0.03"),
        pricing_cfg=cfg.pricing,
        risk_limits=limits,
        remaining_pair_cap_usdc=limits.max_pair_cost_usdc,
        remaining_cluster_cap_usdc=limits.max_cluster_cost_usdc,
        remaining_deploy_cap_usdc=limits.max_deployed_usdc,
        now_ts_ms=now_ms,
        require_unwind_sellable=True,
    )
    assert ev_fee.accepted
    assert ev_fee.leg1_quote is not None and ev_fee.leg1_quote.worst_limit_price == Decimal("0.12")


def test_codex_poc_92_many_micro_fills_fee_buffer() -> None:
    """CX-5 / PoC #92: 83+ tiny 0.05-0.06 share maker fills rounding up by 1e-6 cannot break min_order_size."""
    from poly_arb.pricing import gross_shares_for_net_target

    cfg = load_config()
    sched = FeeSchedule(fees_enabled=True, rate=Decimal("0.02"), exponent=Decimal("1"))
    params = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, sched)

    gross = gross_shares_for_net_target(
        Decimal("5.00"),
        Decimal("0.40"),
        sched,
        min_tick_size=params.minimum_tick_size,
    )
    quote = sweep_asks_for_gross_shares(
        asks=(BookLevel(Decimal("0.40"), gross, 1_000),),
        bids=(BookLevel(Decimal("0.38"), Decimal("100"), 1_000),),
        target_gross_shares=gross,
        params=params,
        unwind_haircut_frac=cfg.pricing.unwind_bid_haircut_frac,
        now_ts_ms=10_000,
        min_stability_ms=cfg.pricing.level_stability_ms,
    )
    assert quote is not None
    assert quote.net_shares >= Decimal("5.00")

    # Simulate 83 (and 102) tiny maker fills at worst price improvement tick 0.01, each rounding UP to 1e-6
    for num_fills in (83, 102):
        chunk = (gross / Decimal(num_fills)).quantize(Decimal("0.000001"))
        remainder = gross - chunk * Decimal(num_fills - 1)
        actual_fee_sum = (
            Decimal(num_fills - 1) * compute_buy_fee_shares(chunk, Decimal("0.01"), sched)
            + compute_buy_fee_shares(remainder, Decimal("0.01"), sched)
        )
        assert gross - actual_fee_sum >= Decimal("5.00")


async def test_codex_poc_169_clob_strict_bool_parsing() -> None:
    """CX-6 / PoC #169: verify_clob_market_structure must parse 'false'/'0'/'' as False, never bool('false')==True."""
    cfg = load_config()
    client = PolymarketReadOnlyClient(cfg.endpoints)

    async def _fake_get(url: str, params: dict | None = None) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "condition_id": "0xpoc169",
                "neg_risk": "false",
                "seconds_delay": 0,
                "closed": "False",
                "accepting_orders": "TRUE",
                "active": "1",
                "is_50_50_outcome": "0",
                "minimum_tick_size": "0.01",
                "minimum_order_size": "5",
                "tokens": [
                    {"token_id": "1", "outcome": "Yes", "price": 0.6, "winner": "false"},
                    {"token_id": "2", "outcome": "No", "price": 0.4, "winner": "0"},
                    {"token_id": "3", "outcome": "Alt", "price": 0.0, "winner": ""},
                    {"token_id": "4", "outcome": "Win", "price": 1.0, "winner": "true"},
                ],
            },
            request=httpx.Request("GET", url),
        )

    client._client.get = _fake_get  # type: ignore[method-assign]
    info = await client.verify_clob_market_structure("0xpoc169")
    assert info["neg_risk"] is False
    assert info["closed"] is False
    assert info["accepting_orders"] is True
    assert info["active"] is True
    assert info["is_50_50_outcome"] is False
    assert [t["winner"] for t in info["tokens"]] == [False, False, False, True]
    await client.aclose()


async def test_codex_poc_69_day0_probe_strict_geoblock_and_unrounded_budgets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CX-6 / PoC #69: None/'false' geoblock and sub-rounding budget overruns (2000.004ms / 2.0004s) MUST FAIL."""
    cfg = load_config()

    class _BaseClient:
        geoblock_payload: dict = {"blocked": False}

        def __init__(self, *a: object, **kw: object) -> None:
            pass

        async def __aenter__(self) -> "_BaseClient":
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def get_geoblock(self) -> dict:
            return dict(self.geoblock_payload)

        async def fetch_gamma_events(self, **kw: object) -> list:
            return [{"markets": [{"acceptingOrders": True, "closed": False, "clobTokenIds": json.dumps(["tok1"])}]}]

        async def get_clob_time(self) -> tuple[int, float]:
            return int(1_796_000_000), 10.0

    monkeypatch.setattr(day0_probe, "PolymarketReadOnlyClient", _BaseClient)
    monkeypatch.setattr(day0_probe.time, "time", lambda: 1_796_000_000.0)
    monkeypatch.setattr(day0_probe, "measure_ws_ping_rtts", lambda *a, **kw: _async_list([12.0] * 10))

    # 1. geoblock={"blocked": None}, {"blocked": "false"}, or {} MUST FAIL CLOSED
    for bad_geo in ({"blocked": None}, {"blocked": "false"}, {}):
        _BaseClient.geoblock_payload = bad_geo
        res = await day0_probe.run_day0_probe(cfg, samples=10)
        assert res["geoblock_ok"] is False
        assert res["verdict"] == "FAIL"

    # 2. Raw WS p99 = 2000.004ms (rounds to 2000.0 in ws_stats["p99_ms"]) MUST FAIL against 2000ms budget
    _BaseClient.geoblock_payload = {"blocked": False}
    monkeypatch.setattr(day0_probe, "measure_ws_ping_rtts", lambda *a, **kw: _async_list([2000.004] * 10))
    res_ws = await day0_probe.run_day0_probe(cfg, samples=10)
    assert res_ws["clob_ws_ping_rtt"]["p99_ms"] == 2000.0
    assert res_ws["verdict"] == "FAIL"

    # 3. Raw median skew = 2.0004s (rounds to 2.0 in median_abs_clock_skew_s) MUST FAIL against 2.0s max
    monkeypatch.setattr(day0_probe, "measure_ws_ping_rtts", lambda *a, **kw: _async_list([12.0] * 10))
    monkeypatch.setattr(day0_probe.time, "time", lambda: 1_796_000_002.0004)
    res_skew = await day0_probe.run_day0_probe(cfg, samples=10)
    assert res_skew["median_abs_clock_skew_s"] == 2.0
    assert res_skew["clock_skew_ok"] is False
    assert res_skew["verdict"] == "FAIL"


def test_codex_poc_78_reference_edge_depth_excludes_non_arb_asks() -> None:
    """CX-7 / PoC #78: $0.95 junk asks must not inflate min_side_depth_usdc into false SUSPECT_HOLD Trigger 2."""
    from poly_arb.suspect_hold import PairHoldStatus, SuspectHoldTracker

    cfg = load_config()
    params = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 0, FeeSchedule(fees_enabled=False))
    now_ms = 10_000

    # Leg 1 has only 10 cheap shares @ 0.40 ($4.00) plus junk asks @ 0.95 x 300 ($285.00) and @ 0.50 x 500
    b1 = OrderBookSnapshot(
        "t1",
        (BookLevel(Decimal("0.38"), Decimal("100"), 1_000),),
        (
            BookLevel(Decimal("0.40"), Decimal("10"), 1_000),
            BookLevel(Decimal("0.50"), Decimal("500"), 1_000),
            BookLevel(Decimal("0.95"), Decimal("300"), 1_000),
        ),
        now_ms,
    )
    b2 = OrderBookSnapshot(
        "t2",
        (BookLevel(Decimal("0.48"), Decimal("100"), 1_000),),
        (BookLevel(Decimal("0.50"), Decimal("500"), 1_000),),
        now_ms,
    )

    unit_edge, min_depth = compute_market_reference_edge(
        b1, b2, params, params, cfg.pricing, now_ms, ref_shares=Decimal("10")
    )
    assert unit_edge == Decimal("0.099")
    assert min_depth == Decimal("4.00")

    # Feeding into SuspectHoldTracker for >30s must NOT trigger SUSPECT_HOLD Trigger 2 (>= $200 depth)
    tracker = SuspectHoldTracker(cfg.suspect_hold)
    for ts_s in (0.0, 20.0, 45.0):
        dec = tracker.observe(
            pair_id="pair_poc78",
            ts_s=ts_s,
            unit_edge=unit_edge,
            min_edge=Decimal("0.020"),
            min_side_depth_usdc=min_depth,
        )
        assert dec.status == PairHoldStatus.NORMAL
        assert dec.allow_entry is True
