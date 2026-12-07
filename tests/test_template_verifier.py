"""Unit tests for Stage 1 crawler + Stage 2 deterministic template_verifier + multi-file SHA-256 lock."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path

import pytest

from poly_arb.config import load_config
from poly_arb.metadata import (
    compute_market_params_epoch,
    compute_rules_hash,
    evaluate_pair_metadata_transition,
    normalize_rules_text,
)
from poly_arb.models import ClusterKey, OracleState, OracleStatus
from poly_arb.slow.gamma_crawler import enrich_markets_with_clob_and_ctf, filter_gamma_events_stage1
from poly_arb.slow.template_verifier import (
    FREEZE_DEPENDENCY_FILES,
    ParserFreezeError,
    discover_ladder_pairs,
    get_git_commit,
    parse_market_template,
    verify_freeze_manifest,
    write_freeze_manifest,
)


_REAL_HOURLY_DESC = (
    'This market will resolve to "Yes" if the "Close" price for the BTC/USDT 1 hour candle '
    "that ends on the time and date specified in the title is higher than the price specified "
    'in the title. Otherwise, this market will resolve to "No".\n\n'
    'The resolution source for this market is Binance, specifically the BTC/USDT "Close" prices '
    'currently available at https://www.binance.com/en/trade/BTC_USDT with "1h" and "Candles" '
    "selected on the top bar.\n\n"
    "Please note that this market is about the price according to Binance BTC/USDT, not according "
    "to other exchanges or trading pairs.\n\n"
    "Price precision is determined by the number of decimal places in the source."
)

_REAL_WEEKLY_REACH_DESC = (
    'This market will immediately resolve to "Yes" if any Binance 1-minute candle for SOL/USDT '
    "during the date range specified in the title (from 12:00 AM ET on the first date to 11:59 PM ET "
    'on the last) has a final "High" price equal to or greater than the price specified in the title. '
    'Otherwise, this market will resolve to "No".\n\n'
    'The resolution source for this market is Binance, specifically the SOL/USDT "High" prices '
    'available at https://www.binance.com/en/trade/SOL_USDT, with the chart settings on "1m" candles '
    "selected on the top bar."
)

_REAL_WEEKLY_DIP_DESC = (
    'This market will immediately resolve to "Yes" if any Binance 1-minute candle for SOL/USDT '
    "during the date range specified in the title (from 12:00 AM ET on the first date to 11:59 PM ET "
    'on the last) has a final "Low" price equal to or lower than the price specified in the title. '
    'Otherwise, this market will resolve to "No".\n\n'
    'The resolution source for this market is Binance, specifically the SOL/USDT "Low" prices '
    'available at https://www.binance.com/en/trade/SOL_USDT, with the chart settings on "1m" candles '
    "selected on the top bar."
)


def _make_event(
    *,
    event_id: str,
    slug: str,
    series_slug: str,
    end_date: str,
    markets_spec: list[tuple[str, str, str, list[str]]],
    neg_risk: bool = False,
    closed: bool = False,
    created_at: str = "2026-12-01T00:00:00Z",
    extra_market_fields: dict | None = None,
) -> dict:
    mkts = []
    for idx, (cid, q, desc, prices) in enumerate(markets_spec):
        m = {
            "id": f"{event_id}_{idx}",
            "conditionId": cid,
            "question": q,
            "description": desc,
            "endDate": end_date,
            "createdAt": created_at,
            "active": True,
            "closed": closed,
            "acceptingOrders": not closed,
            "enableOrderBook": True,
            "negRisk": neg_risk,
            "outcomes": json.dumps(["Yes", "No"]),
            "outcomePrices": json.dumps(prices),
            "clobTokenIds": json.dumps([f"{cid}_YES", f"{cid}_NO"]),
            "orderMinSize": 5,
            "orderPriceMinTickSize": 0.01,
            "takerBaseFee": 1000,
            "feesEnabled": True,
            "feeSchedule": {"exponent": 1, "rate": 0.01, "takerOnly": True},
        }
        if extra_market_fields:
            m.update(extra_market_fields)
        mkts.append(m)
    return {
        "id": event_id,
        "slug": slug,
        "title": slug,
        "endDate": end_date,
        "negRisk": neg_risk,
        "negRiskAugmented": False,
        "series": [{"slug": series_slug}],
        "tags": [{"slug": "crypto"}],
        "markets": mkts,
    }


def test_real_polymarket_upper_and_lower_ladders_verify_direction() -> None:
    cfg = load_config()
    ev_upper = _make_event(
        event_id="ev1",
        slug="bitcoin-above-dec-6-3am",
        series_slug="bitcoin-multi-strikes-hourly",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0x100", "Bitcoin above 46,000 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.3", "0.7"]),
            ("0x101", "Bitcoin above 45,800 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
        ],
    )
    ev_mixed_reach_dip = _make_event(
        event_id="ev2",
        slug="sol-hit-weekly",
        series_slug="solana-hit-price-weekly",
        end_date="2026-12-07T05:00:00Z",
        markets_spec=[
            ("0x200", "Will Solana reach $140 November 30-December 6?", _REAL_WEEKLY_REACH_DESC, ["0.2", "0.8"]),
            ("0x201", "Will Solana reach $130 November 30-December 6?", _REAL_WEEKLY_REACH_DESC, ["0.4", "0.6"]),
            ("0x202", "Will Solana dip to $100 November 30-December 6?", _REAL_WEEKLY_DIP_DESC, ["0.3", "0.7"]),
            ("0x203", "Will Solana dip to $90 November 30-December 6?", _REAL_WEEKLY_DIP_DESC, ["0.1", "0.9"]),
        ],
    )

    s1 = filter_gamma_events_stage1([ev_upper, ev_mixed_reach_dip], chain_cfg=cfg.chain, mode="live")
    assert len(s1.accepted) == 6

    s2 = discover_ladder_pairs(s1.accepted)
    # Expect exactly 3 pairs: (46000 => 45800), (reach $140 => reach $130), (dip $90 => dip $100)
    assert len(s2.pairs) == 3

    btc_pair = [p for p in s2.pairs if p.parsed_a.symbol_or_metric == "BTC/USDT"][0]
    assert btc_pair.parsed_a.strike == Decimal("46000")
    assert btc_pair.parsed_b.strike == Decimal("45800")
    assert btc_pair.parsed_a.window_start_utc == "2026-12-06T07:00:00Z"
    assert btc_pair.parsed_a.window_end_utc == "2026-12-06T08:00:00Z"
    assert btc_pair.parsed_a.edge_clauses == ("precision_clause",)

    sol_reach = [p for p in s2.pairs if p.parsed_a.comparator.value == ">="][0]
    assert sol_reach.parsed_a.window_start_utc == "2026-11-30T05:00:00Z"
    assert sol_reach.parsed_a.window_end_utc == "2026-12-07T04:59:00Z"

    # Check SOL dip lower: dip to $90 => dip to $100 (A=90, B=100 because Low <= 90 => Low <= 100!)
    sol_dip = [p for p in s2.pairs if p.parsed_a.comparator.value == "<="][0]
    assert sol_dip.parsed_a.strike == Decimal("90")
    assert sol_dip.parsed_b.strike == Decimal("100")


def test_adversarial_rejections() -> None:
    cfg = load_config()
    creation_desc = (
        'This market will resolve to "Yes" if any Binance 1 minute candle for BTC/USDT '
        "from the creation of this market through 11:59 PM ET has a final High price equal to "
        'or greater than the price specified in the title. Source: https://www.binance.com/en/trade/BTC_USDT'
    )
    ev = _make_event(
        event_id="ev_bad",
        slug="bad-cases",
        series_slug="bad-series",
        end_date="2026-12-31T05:00:00Z",
        markets_spec=[
            # Range bucket -> MUST reject
            ("0xb1", "Will Bitcoin be between $90,000 and $95,000 on December 31?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
            # Relative market creation window -> MUST reject
            ("0xb2", "Will Bitcoin reach $100,000 by December 31, 2026?", creation_desc, ["0.5", "0.5"]),
            # Description mismatch between two strikes -> MUST NOT pair
            ("0xb3", "Bitcoin above 46,000 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.3", "0.7"]),
            ("0xb4", "Bitcoin above 45,800 on December 6, 3AM ET?", _REAL_HOURLY_DESC + " Extra clause.", ["0.5", "0.5"]),
        ],
    )
    s1 = filter_gamma_events_stage1([ev], chain_cfg=cfg.chain, mode="live")
    s2 = discover_ladder_pairs(s1.accepted)
    assert len(s2.pairs) == 0
    assert s2.rejected_markets.get("range_bucket_or_exact_equality_rejected") == 1
    assert s2.rejected_markets.get("relative_market_creation_window_rejected") == 1


def test_stage2_rejects_negations_band_bounds_and_ambiguous_clauses() -> None:
    cfg = load_config()
    # Codex B01 counterexamples:
    negated_desc = _REAL_HOURLY_DESC.replace("is higher than", "is not higher than")
    band_desc = _REAL_HOURLY_DESC.replace(
        "the price specified in the title.",
        "the price specified in the title, but no more than 100 USD above it.",
    )
    capped_desc = _REAL_HOURLY_DESC.replace(
        "the price specified in the title.",
        "the price specified in the title, capped at $50,000.",
    )
    unless_desc = _REAL_HOURLY_DESC + "\n\nUnless the price drops below $40,000 before close."
    no_interval_desc = _REAL_HOURLY_DESC.replace("1 hour candle", "candle").replace('"1h"', '"Candles"')

    ev = _make_event(
        event_id="ev_b01",
        slug="b01-counterexamples",
        series_slug="b01-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xc1", "Bitcoin above 46,000 on December 6, 3AM ET?", negated_desc, ["0.5", "0.5"]),
            ("0xc2", "Bitcoin above 45,800 on December 6, 3AM ET?", negated_desc, ["0.5", "0.5"]),
            ("0xc3", "Bitcoin above 46,000 on December 6, 3AM ET?", band_desc, ["0.5", "0.5"]),
            ("0xc4", "Bitcoin above 45,800 on December 6, 3AM ET?", band_desc, ["0.5", "0.5"]),
            ("0xc5", "Bitcoin above 46,000 on December 6, 3AM ET?", capped_desc, ["0.5", "0.5"]),
            ("0xc6", "Bitcoin above 45,800 on December 6, 3AM ET?", unless_desc, ["0.5", "0.5"]),
            ("0xc7", "Bitcoin above 46,000 on December 6, 3AM ET?", no_interval_desc, ["0.5", "0.5"]),
        ],
    )
    s1 = filter_gamma_events_stage1([ev], chain_cfg=cfg.chain, mode="live")
    s2 = discover_ladder_pairs(s1.accepted)
    assert len(s2.pairs) == 0
    assert s2.parsed_markets == 0


def test_stage2_span_only_strike_masking_rejects_unrelated_number_difference() -> None:
    """Codex H02 counterexample: strike $2000/$1000 vs unrelated '2000'/'1000' query param."""
    cfg = load_config()
    desc_a = (
        'This market will resolve to "Yes" if the "Close" price for the BTC/USDT 1 hour candle '
        "that ends on December 6, 3AM ET is higher than $2000.\n\n"
        'The resolution source for this market is Binance, specifically the BTC/USDT "Close" prices '
        "at https://www.binance.com/en/trade/BTC_USDT?window=2000."
    )
    desc_b = (
        'This market will resolve to "Yes" if the "Close" price for the BTC/USDT 1 hour candle '
        "that ends on December 6, 3AM ET is higher than $1000.\n\n"
        'The resolution source for this market is Binance, specifically the BTC/USDT "Close" prices '
        "at https://www.binance.com/en/trade/BTC_USDT?window=1000."
    )
    ev = _make_event(
        event_id="ev_h02",
        slug="h02-span-masking",
        series_slug="h02-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xd1", "Bitcoin above $2000 on December 6, 3AM ET?", desc_a, ["0.5", "0.5"]),
            ("0xd2", "Bitcoin above $1000 on December 6, 3AM ET?", desc_b, ["0.5", "0.5"]),
        ],
    )
    s1 = filter_gamma_events_stage1([ev], chain_cfg=cfg.chain, mode="live")
    assert len(s1.accepted) == 2

    res_a = parse_market_template(s1.accepted[0])
    res_b = parse_market_template(s1.accepted[1])
    assert res_a.ok and res_a.template is not None
    assert res_b.ok and res_b.template is not None
    # Strike span replaced, unrelated duration number preserved!
    assert "higher than $<STRIKE>." in res_a.template.description_masked
    assert "window=2000" in res_a.template.description_masked
    assert "window=1000" in res_b.template.description_masked
    assert res_a.template.description_masked != res_b.template.description_masked

    s2 = discover_ladder_pairs(s1.accepted)
    assert len(s2.pairs) == 0


def test_r2_b1_carbon_three_stage2_bypass_pocs_rejected() -> None:
    """Round-2 Carbon R2-B1: ALL 3 $0.00-payout Stage 2 bypasses MUST be deterministically rejected."""
    cfg = load_config()

    # PoC 1a: Secondary knockout clause disguised with 'Note:', 'void', and singular 'resolves to'
    poc_1a_desc = (
        _REAL_HOURLY_DESC
        + '\n\nNote: If BTC/USDT exceeds the price specified in the title by 300 USDT, this market is void and resolves to "No".'
    )
    # PoC 1b: Condition smuggled inside wspec ('without exceeding ...')
    poc_1b_desc = _REAL_HOURLY_DESC.replace(
        "the time and date specified in the title is higher than",
        "December 6, 3AM ET without exceeding the price specified in the title by 300 USDT is higher than",
    )
    # PoC 1c: Unlisted relative start ('from the time this market is listed') on any-candle touch market
    poc_1c_desc = (
        'This market will immediately resolve to "Yes" if any Binance 1-minute candle for BTC/USDT '
        'from the time this market is listed through December 31, 2026, 11:59 PM ET has a final "High" price '
        'equal to or greater than the price specified in the title. Otherwise, this market will resolve to "No".\n\n'
        "The resolution source for this market is Binance at https://www.binance.com/en/trade/BTC_USDT."
    )
    # Also test a novel unlisted phrase that isn't in _MARKET_CREATION_WINDOW_RE ('during active trading until ...')
    poc_1c_alt = poc_1c_desc.replace(
        "from the time this market is listed through December 31, 2026, 11:59 PM ET",
        "during active trading until December 31, 2026, 11:59 PM ET",
    )

    ev = _make_event(
        event_id="ev_r2_b1",
        slug="r2-b1-pocs",
        series_slug="r2-b1-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xr1", "Bitcoin above 46,000 on December 6, 3AM ET?", poc_1a_desc, ["0.5", "0.5"]),
            ("0xr2", "Bitcoin above 45,800 on December 6, 3AM ET?", poc_1a_desc, ["0.5", "0.5"]),
            ("0xr3", "Bitcoin above 46,000 on December 6, 3AM ET?", poc_1b_desc, ["0.5", "0.5"]),
            ("0xr4", "Bitcoin above 45,800 on December 6, 3AM ET?", poc_1b_desc, ["0.5", "0.5"]),
        ],
    )
    s1 = filter_gamma_events_stage1([ev], chain_cfg=cfg.chain, mode="live")
    s2 = discover_ladder_pairs(s1.accepted)
    assert len(s2.pairs) == 0
    assert s2.parsed_markets == 0

    ev_c = _make_event(
        event_id="ev_r2_b1_c",
        slug="r2-b1-poc-c",
        series_slug="r2-b1-series-c",
        end_date="2027-01-01T04:59:00Z",
        markets_spec=[
            ("0xr5", "Will Bitcoin reach $100,000 by December 31, 2026, 11:59 PM ET?", poc_1c_desc, ["0.5", "0.5"]),
            ("0xr6", "Will Bitcoin reach $90,000 by December 31, 2026, 11:59 PM ET?", poc_1c_desc, ["0.5", "0.5"]),
            ("0xr7", "Will Bitcoin reach $100,000 by December 31, 2026, 11:59 PM ET?", poc_1c_alt, ["0.5", "0.5"]),
            ("0xr8", "Will Bitcoin reach $90,000 by December 31, 2026, 11:59 PM ET?", poc_1c_alt, ["0.5", "0.5"]),
        ],
    )
    ev_c["markets"][1]["createdAt"] = "2026-12-20T00:00:00Z"
    ev_c["markets"][3]["createdAt"] = "2026-12-20T00:00:00Z"
    s1_c = filter_gamma_events_stage1([ev_c], chain_cfg=cfg.chain, mode="live")
    s2_c = discover_ladder_pairs(s1_c.accepted)
    assert len(s2_c.pairs) == 0
    assert s2_c.parsed_markets == 0


def test_r2_h1_fixed_window_allows_1s_db_offset_and_parses_monthly_range() -> None:
    """Round-2 Carbon R2-H1: 1s Gamma startDate/createdAt jitter on FIXED candles & full monthly range."""
    cfg = load_config()
    ev = _make_event(
        event_id="ev_r2_h1",
        slug="eth-above-dec-6",
        series_slug="ethereum-multi-strikes-hourly",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xh1a", "Ethereum above 1,470 on December 6, 3AM ET?", _REAL_HOURLY_DESC.replace("BTC/USDT", "ETH/USDT").replace("BTC_USDT", "ETH_USDT"), ["0.3", "0.7"]),
            ("0xh1b", "Ethereum above 1,460 on December 6, 3AM ET?", _REAL_HOURLY_DESC.replace("BTC/USDT", "ETH/USDT").replace("BTC_USDT", "ETH_USDT"), ["0.5", "0.5"]),
        ],
    )
    ev["markets"][0]["startDate"] = "2026-12-06T06:10:20Z"
    ev["markets"][0]["createdAt"] = "2026-12-06T06:10:08Z"
    ev["markets"][1]["startDate"] = "2026-12-06T06:10:21Z"
    ev["markets"][1]["createdAt"] = "2026-12-06T06:10:09Z"

    s1 = filter_gamma_events_stage1([ev], chain_cfg=cfg.chain, mode="live")
    s2 = discover_ladder_pairs(s1.accepted)
    assert len(s2.pairs) == 1
    assert s2.pairs[0].parsed_a.window_start_utc == "2026-12-06T07:00:00Z"
    assert s2.pairs[0].parsed_a.window_end_utc == "2026-12-06T08:00:00Z"

    # Monthly dual-endpoint window parsing
    monthly_desc = (
        'This market will immediately resolve to "Yes" if any Binance 1-minute candle for BTC/USDT '
        "from December 1, 2026, 12:00 AM ET to December 31, 2026, 11:59 PM ET has a final \"High\" price "
        'equal to or greater than the price specified in the title. Otherwise, this market will resolve to "No".\n\n'
        "The resolution source for this market is Binance at https://www.binance.com/en/trade/BTC_USDT."
    )
    ev_mon = _make_event(
        event_id="ev_r2_mon",
        slug="btc-dec-monthly",
        series_slug="btc-monthly-touch",
        end_date="2027-01-01T04:59:00Z",
        created_at="2026-11-30T12:00:00Z",
        markets_spec=[
            ("0xm1", "Will Bitcoin reach $120,000 in December 2026?", monthly_desc, ["0.2", "0.8"]),
            ("0xm2", "Will Bitcoin reach $110,000 in December 2026?", monthly_desc, ["0.4", "0.6"]),
        ],
    )
    ev_mon["markets"][1]["createdAt"] = "2026-11-30T12:00:01Z"
    s1_m = filter_gamma_events_stage1([ev_mon], chain_cfg=cfg.chain, mode="live")
    s2_m = discover_ladder_pairs(s1_m.accepted)
    assert len(s2_m.pairs) == 1
    assert s2_m.pairs[0].parsed_a.window_start_utc == "2026-12-01T05:00:00Z"
    assert s2_m.pairs[0].parsed_a.window_end_utc == "2027-01-01T04:59:00Z"

    # Real data cache verification if present (900/900 markets, 7750 pairs, 850 adjacent)
    cache_path = Path("data/cache/closed_crypto_400.jsonl")
    if cache_path.exists():
        raw_events = [json.loads(line) for line in cache_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        rs1 = filter_gamma_events_stage1(raw_events, chain_cfg=cfg.chain, mode="historical")
        assert len(rs1.accepted) == 900
        rs2 = discover_ladder_pairs(rs1.accepted)
        assert rs2.parsed_markets == 900
        assert len(rs2.pairs) == 7750
        rs2_adj = discover_ladder_pairs(rs1.accepted, adjacent_only=True)
        assert len(rs2_adj.pairs) == 850


def test_stage2_rejects_relative_start_variants_and_async_creation_windows() -> None:
    """Claude B-1 & Codex H03 counterexamples: 'starting when this market opens' / 'since this market opened'."""
    cfg = load_config()
    opens_desc = (
        'This market will immediately resolve to "Yes" if any Binance 1-minute candle for BTC/USDT '
        "starting when this market opens through 11:59 PM ET on December 31 has a final \"High\" price "
        'equal to or greater than the price specified in the title. Otherwise, this market will resolve to "No".\n\n'
        'The resolution source for this market is Binance at https://www.binance.com/en/trade/BTC_USDT.'
    )
    since_opened_desc = opens_desc.replace("starting when this market opens", "since this market opened")
    no_start_desc = opens_desc.replace(
        "starting when this market opens through 11:59 PM ET on December 31",
        "during the period ending December 31, 2026",
    )

    ev = _make_event(
        event_id="ev_b1",
        slug="b1-async-creation",
        series_slug="b1-series",
        end_date="2027-01-01T04:59:00Z",
        markets_spec=[
            ("0xe1", "Will Bitcoin reach $100,000 by December 31, 2026?", opens_desc, ["0.3", "0.7"]),
            ("0xe2", "Will Bitcoin reach $90,000 by December 31, 2026?", since_opened_desc, ["0.5", "0.5"]),
            ("0xe3", "Will Bitcoin reach $80,000 by December 31, 2026?", no_start_desc, ["0.6", "0.4"]),
        ],
    )
    # Give market 0xe2 a different createdAt than 0xe1
    ev["markets"][1]["createdAt"] = "2026-12-20T00:00:00Z"

    s1 = filter_gamma_events_stage1([ev], chain_cfg=cfg.chain, mode="live")
    # Default allow_market_creation_window=False MUST reject 0xe1 and 0xe2, and 0xe3 lacks start window!
    s2_default = discover_ladder_pairs(s1.accepted)
    assert len(s2_default.pairs) == 0
    assert s2_default.rejected_markets.get("relative_market_creation_window_rejected") == 2
    assert s2_default.rejected_markets.get("unrecognized_template_structure") == 1

    # Even if allow_market_creation_window=True, mismatched createdAt MUST NOT pair!
    ev_same_text = _make_event(
        event_id="ev_b1_b",
        slug="b1-async-same-text",
        series_slug="b1-series",
        end_date="2027-01-01T04:59:00Z",
        markets_spec=[
            ("0xe4", "Will Bitcoin reach $100,000 by December 31, 2026?", opens_desc, ["0.3", "0.7"]),
            ("0xe5", "Will Bitcoin reach $90,000 by December 31, 2026?", opens_desc, ["0.5", "0.5"]),
        ],
    )
    ev_same_text["markets"][1]["createdAt"] = "2026-12-20T00:00:00Z"
    s1_b = filter_gamma_events_stage1([ev_same_text], chain_cfg=cfg.chain, mode="live")
    s2_allowed = discover_ladder_pairs(s1_b.accepted, allow_market_creation_window=True)
    assert s2_allowed.parsed_markets == 2
    assert len(s2_allowed.pairs) == 0

    # Only when BOTH allow_market_creation_window=True AND createdAt matches identically can they pair
    ev_same_text["markets"][1]["createdAt"] = ev_same_text["markets"][0]["createdAt"]
    s1_c = filter_gamma_events_stage1([ev_same_text], chain_cfg=cfg.chain, mode="live")
    s2_same_created = discover_ladder_pairs(s1_c.accepted, allow_market_creation_window=True)
    assert len(s2_same_created.pairs) == 1


def test_stage1_hardening_contracts_negrisk_fees_dedup_utc_and_oracle_proposed() -> None:
    """Codex H01, H12, H20 & Claude H-10, M-3, M-4 regression checks."""
    cfg = load_config()

    # 1. ClusterKey canonical UTC normalization (.0Z / .000Z / +00:00 / -05:00 collapse)
    k1 = ClusterKey("BTC-Hourly", "2026-12-06T08:00:00.000Z")
    k2 = ClusterKey("btc-hourly", "2026-12-06T08:00:00.0Z")
    k3 = ClusterKey("btc-hourly", "2026-12-06T03:00:00-05:00")
    assert k1 == k2 == k3
    assert k1.resolution_end_utc == "2026-12-06T08:00:00Z"

    # 2. Stage 1 rejects: negRiskAugmented="true", outcomeSlotCount=3, collateralAddress mismatch, bad takerBaseFee
    bad_ev = _make_event(
        event_id="ev_s1_bad",
        slug="s1-bad",
        series_slug="s1-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xf1", "Bitcoin above 46,000 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
            ("0xf2", "Bitcoin above 45,800 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
            ("0xf3", "Bitcoin above 45,600 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
            ("0xf4", "Bitcoin above 45,400 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
        ],
    )
    bad_ev["markets"][0]["negRiskAugmented"] = "true"
    bad_ev["markets"][1]["outcomeSlotCount"] = 3
    bad_ev["markets"][2]["collateralAddress"] = "0x000000000000000000000000000000000000dead"
    bad_ev["markets"][3]["takerBaseFee"] = "not-a-number"

    res_bad = filter_gamma_events_stage1([bad_ev], chain_cfg=cfg.chain, mode="live")
    assert len(res_bad.accepted) == 0
    assert res_bad.rejected_counts.get("market_neg_risk") == 1
    assert res_bad.rejected_counts.get("market_not_binary_slot_count") == 1
    assert res_bad.rejected_counts.get("market_contract_mismatch") == 1
    assert res_bad.rejected_counts.get("market_invalid_fee_schedule") == 1

    # 3. Fees-enabled fail-conservative + cross-event deduplication + on-payload contract verification
    good_ev = _make_event(
        event_id="ev_s1_good",
        slug="s1-good",
        series_slug="s1-series",
        end_date="2026-12-06T08:00:00.000Z",
        markets_spec=[
            ("0xg1", "Bitcoin above 46,000 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.3", "0.7"]),
            ("0xg2", "Bitcoin above 45,800 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
        ],
        extra_market_fields={
            "collateralAddress": cfg.chain.collateral_address,
            "ctfAddress": cfg.chain.ctf_address,
            "exchangeAddress": cfg.chain.exchange_address,
            "outcomeSlotCount": 2,
        },
    )
    # Remove feesEnabled on market 0 -> takerBaseFee=1000 must force fees_enabled=True
    del good_ev["markets"][0]["feesEnabled"]
    del good_ev["markets"][0]["feeSchedule"]
    # Explicit feesEnabled=False + rate=0 + takerBaseFee=1000 on market 1 -> stays False
    good_ev["markets"][1]["feesEnabled"] = False
    good_ev["markets"][1]["feeSchedule"] = {"exponent": 1, "rate": 0, "takerOnly": True}

    dup_ev = json.loads(json.dumps(good_ev))
    dup_ev["id"] = "ev_s1_good_dup"

    res_good = filter_gamma_events_stage1([good_ev, dup_ev], chain_cfg=cfg.chain, mode="live")
    assert len(res_good.accepted) == 2
    assert res_good.rejected_counts.get("market_duplicate_condition_id") == 2
    assert res_good.accepted[0].contracts_verified_on_payload is True
    assert res_good.accepted[0].params.fee_schedule.fees_enabled is True
    assert res_good.accepted[1].params.fee_schedule.fees_enabled is False
    assert res_good.accepted[0].cluster_key.resolution_end_utc == "2026-12-06T08:00:00Z"

    # 4. Oracle PROPOSED (verified proposedPrice vs unverified without proposedPrice) + ancillaryData + non-discrete RESOLVED
    hist_ev = _make_event(
        event_id="ev_oracle",
        slug="oracle-test",
        series_slug="oracle-series",
        end_date="2026-12-05T08:00:00Z",
        closed=True,
        markets_spec=[
            ("0xh1", "Bitcoin above 46,000 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.05", "0.95"]),
            ("0xh2", "Bitcoin above 45,800 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.9995", "0.0005"]),
            ("0xh3", "Bitcoin above 45,600 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.05", "0.95"]),
        ],
    )
    hist_ev["markets"][0]["umaResolutionStatus"] = "proposed"
    hist_ev["markets"][0]["proposedPrice"] = "1"
    hist_ev["markets"][0]["ancillaryData"] = "q: BTC > 46000"
    hist_ev["markets"][1]["umaResolutionStatus"] = "resolved"
    # Market 2 has PROPOSED status WITHOUT explicit proposedPrice -> MUST NOT trust outcomePrices ["0.05", "0.95"]!
    hist_ev["markets"][2]["umaResolutionStatus"] = "proposed"

    res_hist = filter_gamma_events_stage1(
        [hist_ev],
        chain_cfg=cfg.chain,
        mode="historical",
        as_of_utc=datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc),
    )
    m_prop, m_nondisc, m_prop_unver = res_hist.accepted
    assert m_prop.oracle_state.status == OracleStatus.PROPOSED
    assert m_prop.oracle_state.proposal_unverified is False
    assert m_prop.oracle_state.proposed_yes_payout == Decimal("1")
    assert m_prop.oracle_state.yes_payout == Decimal("1")
    assert m_prop.oracle_state.ancillary_data_hash == hashlib.sha256(b"q: BTC > 46000").hexdigest()
    # Non-discrete RESOLVED ["0.9995", "0.0005"] must NOT set clean yes_payout
    assert m_nondisc.oracle_state.status == OracleStatus.RESOLVED
    assert m_nondisc.oracle_state.yes_payout is None
    # Unverified PROPOSED must set proposal_unverified=True and proposed_yes_payout=None
    assert m_prop_unver.oracle_state.status == OracleStatus.PROPOSED
    assert m_prop_unver.oracle_state.proposal_unverified is True
    assert m_prop_unver.oracle_state.proposed_yes_payout is None
    assert m_prop_unver.oracle_state.yes_payout is None

    # Metadata transition catches PROPOSED A=YES ahead of B AND missing ancillaryData!
    rh_a = compute_rules_hash(
        question=m_prop.question,
        description_norm=normalize_rules_text(m_prop.description),
        extracted_oracle_source="binance",
        end_date_iso=m_prop.end_date_iso,
        condition_id=m_prop.uid.condition_id,
        yes_token_id=m_prop.uid.yes_token_id,
        no_token_id=m_prop.uid.no_token_id,
        neg_risk=False,
    )
    ep = compute_market_params_epoch(m_prop.params)
    verdict = evaluate_pair_metadata_transition(
        prev_rules_hash_a=rh_a,
        prev_rules_hash_b=rh_a,
        curr_rules_hash_a=rh_a,
        curr_rules_hash_b=rh_a,
        prev_params_epoch_a=ep,
        prev_params_epoch_b=ep,
        curr_params_epoch_a=ep,
        curr_params_epoch_b=ep,
        oracle_a=m_prop.oracle_state,
        oracle_b=OracleState(OracleStatus.UNRESOLVED),
        prev_ancillary_a=m_prop.oracle_state.ancillary_data_hash,
        prev_ancillary_b="prev_hash_b",
    )
    assert verdict.quarantine is True
    assert "oracle_a_yes_ahead_of_b" in verdict.reasons
    assert "ancillary_data_b_missing" in verdict.reasons

    # R2-H5: Unverified PROPOSED on leg A while B is UNRESOLVED MUST quarantine conservatively!
    v_unver = evaluate_pair_metadata_transition(
        prev_rules_hash_a=rh_a,
        prev_rules_hash_b=rh_a,
        curr_rules_hash_a=rh_a,
        curr_rules_hash_b=rh_a,
        prev_params_epoch_a=ep,
        prev_params_epoch_b=ep,
        curr_params_epoch_a=ep,
        curr_params_epoch_b=ep,
        oracle_a=m_prop_unver.oracle_state,
        oracle_b=OracleState(OracleStatus.UNRESOLVED),
    )
    assert v_unver.quarantine is True
    assert "oracle_a_unverified_proposal_ahead_of_b" in v_unver.reasons

    # R2-H5: enrich_markets_with_clob_and_ctf upgrades verified contracts & CTF payout vectors
    enriched = enrich_markets_with_clob_and_ctf(
        [m_prop_unver],
        clob_markets_by_cid={
            m_prop_unver.uid.condition_id: {
                "neg_risk": False,
                "seconds_delay": 0,
                "tokens": [
                    {"outcome": "Yes", "token_id": m_prop_unver.uid.yes_token_id, "winner": False},
                    {"outcome": "No", "token_id": m_prop_unver.uid.no_token_id, "winner": False},
                ],
            }
        },
        ctf_onchain_by_cid={
            m_prop_unver.uid.condition_id: {
                "outcome_slot_count": 2,
                "payout_denominator": 1,
                "payout_numerators": [1, 0],
                "ancillary_data": "onchain ancillary",
            }
        },
    )
    assert enriched[0].contracts_verified_on_payload is True
    assert enriched[0].oracle_state.status == OracleStatus.RESOLVED
    assert enriched[0].oracle_state.yes_payout == Decimal("1")
    assert enriched[0].oracle_state.ancillary_data_hash == hashlib.sha256(b"onchain ancillary").hexdigest()


def test_multifile_freeze_manifest_roundtrip_refreeze_and_tamper_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import poly_arb.slow.template_verifier as tv_mod

    manifest = tmp_path / "parser_freeze.json"

    # R2-H6: Refusing dirty freeze when dependency files are untracked/dirty unless allow_dirty_dev=True
    assert "config/risk_limits.yaml" in FREEZE_DEPENDENCY_FILES
    monkeypatch.setattr(tv_mod, "is_git_dirty", lambda *a, **k: True)
    git_ver = get_git_commit()
    assert git_ver == "untracked" or git_ver.endswith("-dirty")
    with pytest.raises(ParserFreezeError):
        write_freeze_manifest(
            manifest,
            notes="dirty attempt",
            holdout_cutoff_utc="2026-11-01T00:00:00Z",
            allow_dirty_dev=False,
        )

    info = write_freeze_manifest(
        manifest,
        notes="unit test initial freeze",
        holdout_cutoff_utc="2026-11-01T00:00:00.000Z",
        allow_dirty_dev=True,
    )
    assert set(info["files"].keys()) == set(FREEZE_DEPENDENCY_FILES)
    assert info["holdout_cutoff_utc"] == "2026-11-01T00:00:00Z"
    assert info["git_dirty"] is True

    # Clean git tree allows allow_dirty_dev=False and records git_dirty=False
    clean_manifest = tmp_path / "parser_freeze_clean.json"
    monkeypatch.setattr(tv_mod, "is_git_dirty", lambda *a, **k: False)
    clean_info = write_freeze_manifest(
        clean_manifest,
        notes="clean commit freeze",
        holdout_cutoff_utc="2026-11-01T00:00:00Z",
        allow_dirty_dev=False,
    )
    assert clean_info["git_dirty"] is False
    assert not str(clean_info["git_commit"]).endswith("-dirty")
    monkeypatch.setattr(tv_mod, "is_git_dirty", lambda *a, **k: True)

    verified = verify_freeze_manifest(manifest)
    assert verified["sha256"] == info["sha256"]

    # Silent overwrite without --refreeze MUST be rejected
    with pytest.raises(ParserFreezeError):
        write_freeze_manifest(manifest, notes="overwrite attempt", allow_dirty_dev=True)

    # --refreeze without reason MUST be rejected
    with pytest.raises(ParserFreezeError):
        write_freeze_manifest(
            manifest,
            refreeze=True,
            reason="  ",
            holdout_cutoff_utc="2026-11-15T00:00:00Z",
            allow_dirty_dev=True,
        )

    # R2-H6: --refreeze without holdout_cutoff_utc OR with earlier cutoff MUST be rejected
    with pytest.raises(ParserFreezeError):
        write_freeze_manifest(
            manifest,
            refreeze=True,
            reason="missing cutoff",
            holdout_cutoff_utc=None,
            allow_dirty_dev=True,
        )
    with pytest.raises(ParserFreezeError):
        write_freeze_manifest(
            manifest,
            refreeze=True,
            reason="earlier cutoff",
            holdout_cutoff_utc="2026-10-15T00:00:00Z",
            allow_dirty_dev=True,
        )

    # --refreeze with valid reason and monotonic cutoff preserves prior entry in append-only freeze_history
    info2 = write_freeze_manifest(
        manifest,
        refreeze=True,
        reason="validated new holdout split",
        holdout_cutoff_utc="2026-11-15T00:00:00Z",
        allow_dirty_dev=True,
    )
    assert len(info2["freeze_history"]) == 1
    assert info2["freeze_history"][0]["sha256"] == info["sha256"]
    assert verify_freeze_manifest(manifest)["holdout_cutoff_utc"] == "2026-11-15T00:00:00Z"

    # Tamper with config/risk_limits.yaml hash -> MUST raise ParserFreezeError
    tampered = json.loads(manifest.read_text(encoding="utf-8"))
    tampered["files"]["config/risk_limits.yaml"] = "0" * 64
    manifest.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ParserFreezeError):
        verify_freeze_manifest(manifest)


def test_cx1_secondary_sentence_whitelist_and_carbon_r3_l1() -> None:
    """CX-1 & Carbon R3-L1: Reject trailing secondary sentences while allowing exact unconditional boilerplate."""
    cfg = load_config()
    base_res_para = (
        'This market will resolve to "Yes" if the "Close" price for the BTC/USDT 1 hour candle '
        "that ends on the time and date specified in the title is higher than the price specified "
        'in the title. Otherwise, this market will resolve to "No".\n\n'
        'The resolution source for this market is Binance, specifically the BTC/USDT "Close" prices '
        'currently available at https://www.binance.com/en/trade/BTC_USDT with "1h" and "Candles" '
        "selected on the top bar."
    )

    # All 3 CX-1 trailing-sentence PoCs MUST be rejected
    for idx, bad_tail in enumerate(
        [
            "Only candles opening at the strike qualify.",
            "Odd strikes use Kraken candles.",
            "Odd strikes use the next candle.",
        ]
    ):
        ev_bad = _make_event(
            event_id=f"ev_cx1_bad_{idx}",
            slug=f"cx1-bad-{idx}",
            series_slug="cx1-series",
            end_date="2026-12-06T08:00:00Z",
            markets_spec=[
                (f"0xcx1a{idx}", "Bitcoin above 46,000 on December 6, 3AM ET?", f"{base_res_para} {bad_tail}", ["0.5", "0.5"]),
                (f"0xcx1b{idx}", "Bitcoin above 45,800 on December 6, 3AM ET?", f"{base_res_para} {bad_tail}", ["0.5", "0.5"]),
            ],
        )
        s1_bad = filter_gamma_events_stage1([ev_bad], chain_cfg=cfg.chain, mode="live")
        s2_bad = discover_ladder_pairs(s1_bad.accepted)
        assert s2_bad.parsed_markets == 0
        assert len(s2_bad.pairs) == 0

    # Carbon R3-L1: Exact unconditional market-wide boilerplate sentences (consensus & 50-50) MUST pass,
    # and URLs with dots/query params must NOT break sentence splitting.
    valid_extra_desc = (
        'This market will resolve to "Yes" if the "Close" price for the BTC/USDT 1 hour candle '
        "that ends on the time and date specified in the title is higher than the price specified "
        'in the title. Otherwise, this market will resolve to "No".\n\n'
        'The resolution source for this market is Binance, specifically the BTC/USDT "Close" prices '
        'currently available at https://www.binance.com/en/trade/BTC_USDT?v=1.2.3 with "1h" and "Candles" '
        "selected on the top bar. "
        "If Binance becomes permanently unavailable, this market will resolve based on a consensus of credible sources.\n\n"
        "If this market is cancelled, this market will resolve 50-50."
    )
    # Conditional/strike-dependent 50-50 MUST still be rejected
    bad_cond_5050 = (
        base_res_para
        + "\n\nIf Binance becomes permanently unavailable when BTC is above $50,000, this market will resolve 50-50."
    )
    ev_good = _make_event(
        event_id="ev_cx1_good",
        slug="cx1-good",
        series_slug="cx1-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xcx1g1", "Bitcoin above 46,000 on December 6, 3AM ET?", valid_extra_desc, ["0.3", "0.7"]),
            ("0xcx1g2", "Bitcoin above 45,800 on December 6, 3AM ET?", valid_extra_desc, ["0.5", "0.5"]),
            ("0xcx1g3", "Bitcoin above 45,600 on December 6, 3AM ET?", bad_cond_5050, ["0.6", "0.4"]),
        ],
    )
    s1_good = filter_gamma_events_stage1([ev_good], chain_cfg=cfg.chain, mode="live")
    s2_good = discover_ladder_pairs(s1_good.accepted)
    assert s2_good.parsed_markets == 2
    assert len(s2_good.pairs) == 1
    assert s2_good.pairs[0].parsed_a.edge_clauses == ("50_50_clause", "cancel_or_void_clause", "fallback_source_clause")


def test_cx2_stage2_invariants_tokens_url_units_dst_and_title_times() -> None:
    """CX-2: Reject same-token, case-sensitive URL path diffs, $ vs % strike units, nonexistent DST, and 2-title-times."""
    cfg = load_config()

    # 1. same-token PoC: shared token_id across legs -> MUST return 0 pairs
    ev_same_tok = _make_event(
        event_id="ev_same_tok",
        slug="same-tok",
        series_slug="cx2-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xst1", "Bitcoin above 46,000 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.3", "0.7"]),
            ("0xst2", "Bitcoin above 45,800 on December 6, 3AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
        ],
    )
    ev_same_tok["markets"][1]["clobTokenIds"] = json.dumps(["0xst1_NO", "0xst2_NO"])
    s1_st = filter_gamma_events_stage1([ev_same_tok], chain_cfg=cfg.chain, mode="live")
    assert len(discover_ladder_pairs(s1_st.accepted).pairs) == 0

    # 2. case-sensitive URL paths PoC: /Spot vs /spot MUST NOT pair; scheme/host case only -> pairs
    desc_spot_upper = _REAL_HOURLY_DESC.replace("https://www.binance.com/en/trade/BTC_USDT", "https://prices.example/Spot")
    desc_spot_lower = _REAL_HOURLY_DESC.replace("https://www.binance.com/en/trade/BTC_USDT", "https://prices.example/spot")
    desc_spot_host_case = _REAL_HOURLY_DESC.replace("https://www.binance.com/en/trade/BTC_USDT", "HTTPS://PRICES.EXAMPLE/Spot")
    ev_url = _make_event(
        event_id="ev_url_case",
        slug="url-case",
        series_slug="cx2-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xuc1", "Bitcoin above 46,000 on December 6, 3AM ET?", desc_spot_upper, ["0.3", "0.7"]),
            ("0xuc2", "Bitcoin above 45,800 on December 6, 3AM ET?", desc_spot_lower, ["0.5", "0.5"]),
        ],
    )
    s1_url = filter_gamma_events_stage1([ev_url], chain_cfg=cfg.chain, mode="live")
    assert len(discover_ladder_pairs(s1_url.accepted).pairs) == 0
    res_u1 = parse_market_template(s1_url.accepted[0])
    res_u2 = parse_market_template(s1_url.accepted[1])
    assert res_u1.template is not None and res_u2.template is not None
    assert res_u1.template.oracle_url == "https://prices.example/Spot"
    assert res_u2.template.oracle_url == "https://prices.example/spot"
    assert res_u1.template.oracle_url != res_u2.template.oracle_url

    ev_url_host = _make_event(
        event_id="ev_url_host",
        slug="url-host",
        series_slug="cx2-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xuh1", "Bitcoin above 46,000 on December 6, 3AM ET?", desc_spot_upper, ["0.3", "0.7"]),
            ("0xuh2", "Bitcoin above 45,800 on December 6, 3AM ET?", desc_spot_host_case, ["0.5", "0.5"]),
        ],
    )
    # Different raw description text still mismatches description_masked; check oracle_url normalizes host/scheme
    s1_uh = filter_gamma_events_stage1([ev_url_host], chain_cfg=cfg.chain, mode="live")
    res_uh2 = parse_market_template(s1_uh.accepted[1])
    assert res_uh2.template is not None
    assert res_uh2.template.oracle_url == "https://prices.example/Spot"

    # 3. Inline strike unit consistency ($46000 vs 45800% PoC)
    desc_usd_inline = (
        'This market will resolve to "Yes" if the "Close" price for the BTC/USDT 1 hour candle '
        "that ends on December 6, 3AM ET is higher than $46000.\n\n"
        "The resolution source for this market is Binance at https://www.binance.com/en/trade/BTC_USDT."
    )
    desc_pct_inline = desc_usd_inline.replace("$46000", "45800%")
    ev_units = _make_event(
        event_id="ev_units",
        slug="units-mismatch",
        series_slug="cx2-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0xun1", "Bitcoin above 46,000 on December 6, 3AM ET?", desc_usd_inline, ["0.3", "0.7"]),
            ("0xun2", "Bitcoin above 45,800 on December 6, 3AM ET?", desc_pct_inline, ["0.5", "0.5"]),
            ("0xun3", "Bitcoin above $46,000 on December 6, 3AM ET?", desc_usd_inline, ["0.3", "0.7"]),
            ("0xun4", "Bitcoin above 45,800% on December 6, 3AM ET?", desc_pct_inline, ["0.5", "0.5"]),
        ],
    )
    s1_un = filter_gamma_events_stage1([ev_units], chain_cfg=cfg.chain, mode="live")
    s2_un = discover_ladder_pairs(s1_un.accepted)
    assert len(s2_un.pairs) == 0
    res_un3 = parse_market_template(s1_un.accepted[2])
    res_un4 = parse_market_template(s1_un.accepted[3])
    assert res_un3.template is not None and res_un4.template is not None
    assert "higher than $<STRIKE>." in res_un3.template.description_masked
    assert "higher than <STRIKE>%." in res_un4.template.description_masked

    # 4. Nonexistent DST wall clock (March 8, 2026, 2:30AM ET spring-forward) & ambiguous fall-back
    ev_dst = _make_event(
        event_id="ev_dst",
        slug="dst-bad",
        series_slug="cx2-series",
        end_date="2026-03-08T07:30:00Z",
        created_at="2026-03-01T00:00:00Z",
        markets_spec=[
            ("0xdst1", "Bitcoin above 46,000 on March 8, 2026, 2:30AM ET?", _REAL_HOURLY_DESC, ["0.3", "0.7"]),
            ("0xdst2", "Bitcoin above 45,800 on March 8, 2:30AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
            ("0xdst3", "Bitcoin above 45,600 on November 1, 2026, 1:30AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
        ],
    )
    s1_dst = filter_gamma_events_stage1([ev_dst], chain_cfg=cfg.chain, mode="live")
    s2_dst = discover_ladder_pairs(s1_dst.accepted)
    assert s2_dst.parsed_markets == 0
    assert s2_dst.rejected_markets.get("missing_observation_window") == 3

    # 5. Multiple conflicting timestamps in title (2-title-times PoC)
    ev_2t = _make_event(
        event_id="ev_2t",
        slug="two-title-times",
        series_slug="cx2-series",
        end_date="2026-12-06T08:00:00Z",
        markets_spec=[
            ("0x2t1", "Bitcoin above 46,000 on December 6, 3AM ET (or December 7, 3AM ET)?", _REAL_HOURLY_DESC, ["0.3", "0.7"]),
            ("0x2t2", "Bitcoin above 45,800 on December 6, 3AM ET or 4AM ET?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
            ("0x2t3", "Bitcoin above 45,600 on 2026-12-06T08:00Z vs 2026-12-06T09:00Z?", _REAL_HOURLY_DESC, ["0.5", "0.5"]),
        ],
    )
    s1_2t = filter_gamma_events_stage1([ev_2t], chain_cfg=cfg.chain, mode="live")
    s2_2t = discover_ladder_pairs(s1_2t.accepted)
    assert s2_2t.parsed_markets == 0
    assert s2_2t.rejected_markets.get("multiple_timestamps_in_question") == 3


def test_cx3_blank_series_future_closed_and_pair_id_collision() -> None:
    """CX-3: Blank series slug falls back, future closed market rejected under as_of_utc, full condition_id pair_id."""
    cfg = load_config()

    # Blank series slug `series: [{"slug": " "}]` -> series_is_fallback_event_slug=True
    ev_blank = _make_event(
        event_id="ev_blank",
        slug="blank-series-ev",
        series_slug="   ",
        end_date="2026-12-05T08:00:00Z",
        closed=True,
        markets_spec=[
            ("0xdeadbeef000000000001", "Bitcoin above 46,000 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
            ("0xdeadbeef000000000002", "Bitcoin above 45,800 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
            ("0xdeadbeef000000000003", "Bitcoin above 45,600 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
        ],
    )
    # Also a future closed event after as_of_utc (POC #192)
    ev_future_closed = _make_event(
        event_id="ev_fut",
        slug="future-closed-ev",
        series_slug="real-series",
        end_date="2026-12-20T08:00:00Z",
        closed=True,
        markets_spec=[
            ("0xfut1", "Bitcoin above 46,000 on December 20, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
            ("0xfut2", "Bitcoin above 45,800 on December 20, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
        ],
    )
    s1 = filter_gamma_events_stage1(
        [ev_blank, ev_future_closed],
        chain_cfg=cfg.chain,
        mode="historical",
        as_of_utc=datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc),
    )
    assert len(s1.accepted) == 3
    assert s1.rejected_counts.get("market_after_as_of_utc") == 2
    assert all(m.series_is_fallback_event_slug is True for m in s1.accepted)
    assert all(m.series_slug == "blank-series-ev" for m in s1.accepted)

    # pair_id must NOT collide when condition_id[:10] prefixes are identical
    s2 = discover_ladder_pairs(s1.accepted)
    assert len(s2.pairs) == 3
    assert len({p.pair_id for p in s2.pairs}) == 3


def test_cx4_enrich_markets_with_clob_and_ctf_strictness() -> None:
    """CX-4 (POC #63, #170, #171): Strict drop on CTF slot!=2 / CLOB mismatch, denom=0 UNRESOLVED, continuous payouts."""
    cfg = load_config()
    ev = _make_event(
        event_id="ev_cx4",
        slug="cx4-enrich",
        series_slug="cx4-series",
        end_date="2026-12-05T08:00:00Z",
        closed=True,
        markets_spec=[
            ("0xbad_slot", "Bitcoin above 46,000 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
            ("0xbad_negrisk", "Bitcoin above 45,800 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
            ("0xbad_delay", "Bitcoin above 45,600 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
            ("0xbad_tok", "Bitcoin above 45,400 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
            ("0xdenom0", "Bitcoin above 45,200 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
            ("0xcont_a", "Bitcoin above 45,000 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
            ("0xcont_b", "Bitcoin above 44,800 on December 5, 3AM ET?", _REAL_HOURLY_DESC, ["0", "1"]),
        ],
    )
    s1 = filter_gamma_events_stage1([ev], chain_cfg=cfg.chain, mode="historical")
    assert len(s1.accepted) == 7

    def _ok_clob(cid: str) -> dict:
        return {
            "neg_risk": False,
            "seconds_delay": 0,
            "tokens": [
                {"outcome": "Yes", "token_id": f"{cid}_YES", "winner": False},
                {"outcome": "No", "token_id": f"{cid}_NO", "winner": False},
            ],
        }

    clob_map = {
        "0xbad_slot": _ok_clob("0xbad_slot"),
        "0xbad_negrisk": {**_ok_clob("0xbad_negrisk"), "neg_risk": True},
        "0xbad_delay": {**_ok_clob("0xbad_delay"), "seconds_delay": 3},
        "0xbad_tok": {
            "neg_risk": False,
            "seconds_delay": 0,
            "tokens": [
                {"outcome": "Yes", "token_id": "WRONG_YES", "winner": False},
                {"outcome": "No", "token_id": "0xbad_tok_NO", "winner": False},
            ],
        },
        "0xdenom0": _ok_clob("0xdenom0"),
        "0xcont_a": _ok_clob("0xcont_a"),
        "0xcont_b": _ok_clob("0xcont_b"),
    }
    ctf_map = {
        "0xbad_slot": {"outcome_slot_count": 3, "payout_denominator": 1, "payout_numerators": [1, 0]},
        "0xbad_negrisk": {"outcome_slot_count": 2, "payout_denominator": 1, "payout_numerators": [0, 1]},
        "0xbad_delay": {"outcome_slot_count": 2, "payout_denominator": 1, "payout_numerators": [0, 1]},
        "0xbad_tok": {"outcome_slot_count": 2, "payout_denominator": 1, "payout_numerators": [0, 1]},
        "0xdenom0": {"outcome_slot_count": 2, "payout_denominator": 0, "payout_numerators": [0, 0]},
        "0xcont_a": {"outcome_slot_count": 2, "payout_denominator": 4, "payout_numerators": [3, 1]},
        "0xcont_b": {"outcome_slot_count": 2, "payout_denominator": 4, "payout_numerators": [1, 3]},
    }

    enriched = enrich_markets_with_clob_and_ctf(s1.accepted, clob_markets_by_cid=clob_map, ctf_onchain_by_cid=ctf_map)
    by_cid = {m.uid.condition_id: m for m in enriched}
    assert set(by_cid.keys()) == {"0xdenom0", "0xcont_a", "0xcont_b"}

    # denom == 0 overwrites closed=True Gamma RESOLVED -> UNRESOLVED
    assert by_cid["0xdenom0"].oracle_state.status == OracleStatus.UNRESOLVED
    assert by_cid["0xdenom0"].oracle_state.yes_payout is None
    assert by_cid["0xdenom0"].oracle_state.no_payout is None
    assert by_cid["0xdenom0"].contracts_verified_on_payload is True

    # Continuous CTF payouts [3, 1]/4 and [1, 3]/4 overwrite Gamma RESOLVED payouts
    assert by_cid["0xcont_a"].oracle_state.status == OracleStatus.RESOLVED
    assert by_cid["0xcont_a"].oracle_state.yes_payout == Decimal("0.75")
    assert by_cid["0xcont_a"].oracle_state.no_payout == Decimal("0.25")
    assert by_cid["0xcont_b"].oracle_state.yes_payout == Decimal("0.25")
    assert by_cid["0xcont_b"].oracle_state.no_payout == Decimal("0.75")


def test_all_timeframe_crypto_ladders_noon_daily_monthly_yearly_and_creation() -> None:
    """Track 1: Verify daily noon close, daily touch, monthly touch, yearly 24h touch, and W_A subseteq W_B."""
    cfg = load_config()

    # 1. Daily Noon Close (sentence_kind="candle_end", closing at 12:00 ET (noon) & 00:00 (midnight))
    noon_above_desc = (
        'This market will resolve to "Yes" if the Binance 1 minute candle for BTC/USDT closing at 12:00 '
        'in the ET timezone (noon) on the date specified in the title has a final "Close" price higher than '
        'the price specified in the title. Otherwise, this market will resolve to "No".\n\n'
        'The resolution source for this market is Binance, specifically the BTC/USDT "Close" prices '
        'currently available at https://www.binance.com/en/trade/BTC_USDT with "1m" and "Candles" '
        "selected on the top bar.\n\n"
        "Please note that this market is about the price according to Binance BTC/USDT, not according "
        "to other exchanges or trading pairs.\n\n"
        "Price precision is determined by the number of decimal places in the source."
    )
    noon_below_desc = noon_above_desc.replace("higher than", "lower than")
    midnight_desc = noon_above_desc.replace("12:00 in the ET timezone (noon)", "00:00 in the ET timezone (midnight)")
    ev_noon = _make_event(
        event_id="ev_noon",
        slug="btc-multi-strikes-dec-7",
        series_slug="btc-multi-strikes-weekly",
        end_date="2026-12-07T17:00:00Z",
        markets_spec=[
            ("0xn1", "Will the price of Bitcoin be above $49,000 on December 7?", noon_above_desc, ["0.2", "0.8"]),
            ("0xn2", "Will the price of Bitcoin be above $48,000 on December 7?", noon_above_desc, ["0.4", "0.6"]),
            ("0xn3", "Will the price of Bitcoin be below $45,000 on December 7, 2026?", noon_below_desc, ["0.3", "0.7"]),
            ("0xn4", "Will the price of Bitcoin be below $46,000 on December 7, 2026?", noon_below_desc, ["0.5", "0.5"]),
        ],
    )
    s1_noon = filter_gamma_events_stage1([ev_noon], chain_cfg=cfg.chain, mode="live")
    s2_noon = discover_ladder_pairs(s1_noon.accepted)
    assert s2_noon.parsed_markets == 4
    assert len(s2_noon.pairs) == 2
    noon_upper = [p for p in s2_noon.pairs if p.parsed_a.comparator.value == ">"][0]
    assert noon_upper.parsed_a.sentence_kind == "candle_end"
    assert noon_upper.parsed_a.strike == Decimal("49000")
    assert noon_upper.parsed_b.strike == Decimal("48000")
    assert noon_upper.parsed_a.window_start_utc == "2026-12-07T16:59:00Z"
    assert noon_upper.parsed_a.window_end_utc == "2026-12-07T17:00:00Z"

    ev_mid = _make_event(
        event_id="ev_midnight",
        slug="btc-midnight",
        series_slug="btc-multi-strikes-weekly",
        end_date="2026-12-07T05:00:00Z",
        markets_spec=[
            ("0xmn1", "Will the price of Bitcoin be above $48,000 on December 7?", midnight_desc, ["0.4", "0.6"]),
            ("0xmn2", "Will the price of Bitcoin be above $47,000 on December 7?", midnight_desc, ["0.5", "0.5"]),
        ],
    )
    s1_mid = filter_gamma_events_stage1([ev_mid], chain_cfg=cfg.chain, mode="live")
    res_mid = parse_market_template(s1_mid.accepted[0])
    assert res_mid.ok and res_mid.template is not None
    assert res_mid.template.window_start_utc == "2026-12-07T04:59:00Z"
    assert res_mid.template.window_end_utc == "2026-12-07T05:00:00Z"

    # 2. Daily Touch (asset name + (SYM), period inside "No.", batch-created FIXED createdAt jitter)
    daily_touch_high = (
        'This market will immediately resolve to "Yes" if any Binance 1-minute candle for Bitcoin (BTC/USDT) '
        'on the date specified in the title, between 12:00 AM ET and 11:59 PM ET has a final "High" price '
        'equal to or greater than the price specified in the title. Otherwise, this market will resolve to "No."\n\n'
        'The resolution source for this market is Binance, specifically the BTC/USDT "High" prices available at '
        'https://www.binance.com/en/trade/BTC_USDT, with the chart settings on "1m" candles selected on the top bar.\n\n'
        "Please note that the outcome of this market depends solely on the price data from the Binance BTC/USDT "
        "trading pair. Prices from other exchanges, different trading pairs, or spot markets will not be considered "
        "for the resolution of this market."
    )
    daily_touch_low = daily_touch_high.replace('"High"', '"Low"').replace("equal to or greater than", "equal to or lower than")
    ev_daily = _make_event(
        event_id="ev_daily_touch",
        slug="btc-daily-dec-6",
        series_slug="bitcoin-hit-price-daily",
        end_date="2026-12-07T05:00:00Z",
        created_at="2026-12-06T05:00:01Z",
        markets_spec=[
            ("0xdt1", "Will Bitcoin reach $52,000 on December 6?", daily_touch_high, ["0.2", "0.8"]),
            ("0xdt2", "Will Bitcoin reach $50,000 on December 6?", daily_touch_high, ["0.4", "0.6"]),
            ("0xdt3", "Will Bitcoin dip to $44,000 on December 6?", daily_touch_low, ["0.3", "0.7"]),
            ("0xdt4", "Will Bitcoin dip to $42,000 on December 6?", daily_touch_low, ["0.1", "0.9"]),
        ],
    )
    ev_daily["markets"][1]["createdAt"] = "2026-12-06T05:00:05Z"
    ev_daily["markets"][3]["createdAt"] = "2026-12-06T05:00:08Z"
    s1_daily = filter_gamma_events_stage1([ev_daily], chain_cfg=cfg.chain, mode="live")
    s2_daily = discover_ladder_pairs(s1_daily.accepted)
    assert s2_daily.parsed_markets == 4
    assert len(s2_daily.pairs) == 2
    for p in s2_daily.pairs:
        assert p.parsed_a.window_start_utc == "2026-12-06T05:00:00Z"
        assert p.parsed_a.window_end_utc == "2026-12-07T04:59:00Z"

    # 3. Monthly Touch (00:00 AM ET, comma before 'has a', missing year inferred from end_dt - 1s, February leap/non-leap)
    monthly_touch_desc = (
        'This market will immediately resolve to "Yes" if any Binance 1 minute candle for BTC/USDT '
        "during the month specified in the title (from 00:00 AM ET on the first day to 11:59 PM ET on the last), "
        'has a final High price equal to or greater than the price specified in the title. Otherwise, this market will resolve to "No."\n\n'
        "The resolution source for this market is Binance, specifically the BTC/USDT High prices available at "
        'https://www.binance.com/en/trade/BTC_USDT, with the chart settings on "1m" for one-minute candles selected on the top bar.\n\n'
        "Please note that the outcome of this market depends solely on the price data from the Binance BTC/USDT "
        "trading pair. Prices from other exchanges, different trading pairs, or spot markets will not be considered "
        "for the resolution of this market."
    )
    ev_monthly = _make_event(
        event_id="ev_monthly_touch",
        slug="btc-monthly-dec",
        series_slug="bitcoin-hit-price-monthly",
        end_date="2027-01-01T05:00:00Z",
        created_at="2026-12-01T07:23:00Z",
        markets_spec=[
            ("0xmt1", "Will Bitcoin reach $100,000 in December?", monthly_touch_desc, ["0.2", "0.8"]),
            ("0xmt2", "Will Bitcoin reach $90,000 in December?", monthly_touch_desc, ["0.4", "0.6"]),
        ],
    )
    ev_monthly["markets"][1]["createdAt"] = "2026-12-01T07:23:04Z"
    s1_monthly = filter_gamma_events_stage1([ev_monthly], chain_cfg=cfg.chain, mode="live")
    s2_monthly = discover_ladder_pairs(s1_monthly.accepted)
    assert len(s2_monthly.pairs) == 1
    assert s2_monthly.pairs[0].parsed_a.window_start_utc == "2026-12-01T05:00:00Z"
    assert s2_monthly.pairs[0].parsed_a.window_end_utc == "2027-01-01T04:59:00Z"

    ev_feb = _make_event(
        event_id="ev_feb",
        slug="btc-monthly-feb",
        series_slug="bitcoin-hit-price-monthly",
        end_date="2024-03-01T05:00:00Z",
        created_at="2024-02-01T05:00:00Z",
        markets_spec=[
            ("0xfeb1", "Will Bitcoin reach $60,000 in February?", monthly_touch_desc, ["0.2", "0.8"]),
            ("0xfeb2", "Will Bitcoin reach $55,000 in February?", monthly_touch_desc, ["0.4", "0.6"]),
        ],
    )
    s1_feb = filter_gamma_events_stage1([ev_feb], chain_cfg=cfg.chain, mode="live")
    s2_feb = discover_ladder_pairs(s1_feb.accepted)
    assert len(s2_feb.pairs) == 1
    assert s2_feb.pairs[0].parsed_a.window_start_utc == "2024-02-01T05:00:00Z"
    assert s2_feb.pairs[0].parsed_a.window_end_utc == "2024-03-01T04:59:00Z"

    # 4. Yearly / Explicit 24h Range Touch + wrapped URL/chart settings
    yearly_24h_desc = (
        'This market will immediately resolve to "Yes" if any Binance 1-minute candle for Ethereum (ETH/USDT) '
        'between November 24, 2025, 14:00 and December 31, 2026, 23:59 in the ET timezone has a final "High" price '
        'equal to or greater than the price specified in the title. Otherwise, this market will resolve to "No."\n\n'
        'The resolution source for this market is Binance, specifically the ETH/USDT "High" prices available at:\n'
        'https://www.binance.com/en/trade/ETH_USDT\nwith the chart settings on "1m" (one-minute candles) selected on the top bar.\n\n'
        "Please note that the outcome of this market depends solely on the price data from the Binance ETH/USDT "
        "trading pair. Prices from other exchanges, different trading pairs, or spot markets will not be considered "
        "for the resolution of this market."
    )
    ev_yr24 = _make_event(
        event_id="ev_yr24",
        slug="eth-2026-24h",
        series_slug="ethereum-hit-price-monthly",
        end_date="2027-01-01T05:00:00Z",
        created_at="2025-11-24T19:21:32Z",
        markets_spec=[
            ("0xy1", "Will Ethereum reach $10,000 by December 31, 2026?", yearly_24h_desc, ["0.1", "0.9"]),
            ("0xy2", "Will Ethereum reach $8,000 by December 31, 2026?", yearly_24h_desc, ["0.2", "0.8"]),
        ],
    )
    s1_yr24 = filter_gamma_events_stage1([ev_yr24], chain_cfg=cfg.chain, mode="live")
    s2_yr24 = discover_ladder_pairs(s1_yr24.accepted)
    assert len(s2_yr24.pairs) == 1
    assert s2_yr24.pairs[0].parsed_a.window_start_utc == "2025-11-24T19:00:00Z"
    assert s2_yr24.pairs[0].parsed_a.window_end_utc == "2027-01-01T04:59:00Z"

    # 5. Market-Creation windows (D1 year, D2 month, D3 date range, D4 date) & strict W_A subseteq W_B
    mc_year_desc = (
        'This market will resolve to "Yes" if any Binance 1 minute candle for Bitcoin (BTC/USDT) '
        'between the creation of this market through 11:59 PM ET on the last day of the year specified in the title '
        'has a final "High" price equal to or greater than the price specified in the title. '
        'Otherwise, this market will resolve to "No". Price action before this market\'s creation will not be considered.\n\n'
        'The resolution source for this market is Binance, specifically the BTC/USDT "High" prices available at '
        'https://www.binance.com/en/trade/BTC_USDT, with the chart settings on "1m" for one-minute candles selected on the top bar.\n\n'
        "Please note that the outcome of this market depends solely on the price data from the Binance BTC/USDT "
        "trading pair. Prices from other exchanges, different trading pairs, or spot markets will not be considered "
        "for the resolution of this market."
    )
    ev_mc = _make_event(
        event_id="ev_mc",
        slug="btc-mc-yearly",
        series_slug="bitcoin-hit-price-monthly",
        end_date="2027-01-01T05:00:00Z",
        markets_spec=[
            # K=105k created LATER (July 15) => K=95k created EARLIER (June 8): W_A subseteq W_B -> VALID!
            ("0xmc1", "Will Bitcoin reach $105,000 by December 31, 2026?", mc_year_desc, ["0.2", "0.8"]),
            ("0xmc2", "Will Bitcoin reach $95,000 by December 31, 2026?", mc_year_desc, ["0.4", "0.6"]),
            # K=85k created EVEN LATER (Aug 1): (105k => 85k) invalid because B(Aug 1) started AFTER A(July 15);
            # (95k => 85k) invalid too!
            ("0xmc3", "Will Bitcoin reach $85,000 by December 31, 2026?", mc_year_desc, ["0.6", "0.4"]),
        ],
    )
    ev_mc["markets"][0]["createdAt"] = "2026-07-15T10:00:00Z"
    ev_mc["markets"][1]["createdAt"] = "2026-06-08T01:48:14Z"
    ev_mc["markets"][2]["createdAt"] = "2026-08-01T10:00:00Z"
    s1_mc = filter_gamma_events_stage1([ev_mc], chain_cfg=cfg.chain, mode="live")
    # Default False still rejects
    assert len(discover_ladder_pairs(s1_mc.accepted).pairs) == 0
    s2_mc = discover_ladder_pairs(s1_mc.accepted, allow_market_creation_window=True)
    assert s2_mc.parsed_markets == 3
    assert len(s2_mc.pairs) == 1
    assert s2_mc.pairs[0].parsed_a.strike == Decimal("105000")
    assert s2_mc.pairs[0].parsed_b.strike == Decimal("95000")
    assert s2_mc.pairs[0].parsed_a.window_end_utc == "2027-01-01T04:59:00Z"

    # D2 monthly low, D3 date range, D4 specific date market-creation windows
    mc_month_low = mc_year_desc.replace(
        "between the creation of this market through 11:59 PM ET on the last day of the year specified in the title",
        "from the creation of this market through 11:59 PM ET on the last day of the month specified in the title",
    ).replace('"High"', '"Low"').replace("equal to or greater than", "equal to or lower than")
    mc_range_low = mc_month_low.replace(
        "last day of the month specified in the title",
        "last day of the date range specified in the title",
    )
    mc_date_high = mc_year_desc.replace(
        "between the creation of this market through 11:59 PM ET on the last day of the year specified in the title",
        "from the creation of this market until 11:59 PM ET on the date specified in the title",
    )
    ev_mc_variants = _make_event(
        event_id="ev_mc_v",
        slug="btc-mc-variants",
        series_slug="bitcoin-hit-price-weekly",
        end_date="2026-12-07T05:00:00Z",
        markets_spec=[
            ("0xmv1", "Will Bitcoin dip to $36,000 November 30-December 6?", mc_range_low, ["0.1", "0.9"]),
            ("0xmv2", "Will Bitcoin dip to $38,000 November 30-December 6?", mc_range_low, ["0.2", "0.8"]),
            ("0xmv3", "Will Bitcoin dip to $30,000 in December?", mc_month_low, ["0.1", "0.9"]),
            ("0xmv4", "Will Bitcoin reach $60,000 on December 6?", mc_date_high, ["0.1", "0.9"]),
        ],
    )
    ev_mc_variants["markets"][0]["createdAt"] = "2026-12-06T17:57:02Z"
    ev_mc_variants["markets"][1]["createdAt"] = "2026-12-05T17:57:03Z"
    s1_mv = filter_gamma_events_stage1([ev_mc_variants], chain_cfg=cfg.chain, mode="live")
    s2_mv = discover_ladder_pairs(s1_mv.accepted, allow_market_creation_window=True)
    assert s2_mv.parsed_markets == 4
    assert len(s2_mv.pairs) == 1
    assert s2_mv.pairs[0].parsed_a.strike == Decimal("36000")
    assert s2_mv.pairs[0].parsed_b.strike == Decimal("38000")
    assert s2_mv.pairs[0].parsed_a.window_end_utc == "2026-12-07T04:59:00Z"

    # Trailing 'Price action before this market\'s creation...' MUST be rejected with FIXED window wording!
    bad_fixed_tail = (
        daily_touch_high.replace(
            'Otherwise, this market will resolve to "No."',
            'Otherwise, this market will resolve to "No". Price action before this market\'s creation will not be considered.',
        )
    )
    ev_bad_tail = _make_event(
        event_id="ev_bad_tail",
        slug="bad-tail",
        series_slug="bitcoin-hit-price-daily",
        end_date="2026-12-07T05:00:00Z",
        markets_spec=[
            ("0xbt1", "Will Bitcoin reach $52,000 on December 6?", bad_fixed_tail, ["0.2", "0.8"]),
            ("0xbt2", "Will Bitcoin reach $50,000 on December 6?", bad_fixed_tail, ["0.4", "0.6"]),
        ],
    )
    s1_bt = filter_gamma_events_stage1([ev_bad_tail], chain_cfg=cfg.chain, mode="live")
    assert parse_market_template(s1_bt.accepted[0], allow_market_creation_window=True).ok is False

    # 6. MARKET_CREATION staggered <60s apart MUST NOT pair; FIXED >5m apart with B created after A MUST NOT pair
    ev_stagger = _make_event(
        event_id="ev_stagger",
        slug="btc-mc-stagger",
        series_slug="bitcoin-hit-price-monthly",
        end_date="2027-01-01T05:00:00Z",
        markets_spec=[
            ("0xsg1", "Will Bitcoin reach $105,000 by December 31, 2026?", mc_year_desc, ["0.2", "0.8"]),
            ("0xsg2", "Will Bitcoin reach $95,000 by December 31, 2026?", mc_year_desc, ["0.4", "0.6"]),
        ],
    )
    ev_stagger["markets"][0]["createdAt"] = "2026-06-08T01:48:18Z"
    ev_stagger["markets"][1]["createdAt"] = "2026-06-08T01:48:14Z"
    s1_sg = filter_gamma_events_stage1([ev_stagger], chain_cfg=cfg.chain, mode="live")
    assert len(discover_ladder_pairs(s1_sg.accepted, allow_market_creation_window=True).pairs) == 0

    ev_fixed_late_b = _make_event(
        event_id="ev_fixed_late_b",
        slug="btc-fixed-late-b",
        series_slug="bitcoin-hit-price-daily",
        end_date="2026-12-07T05:00:00Z",
        markets_spec=[
            ("0xfl1", "Will Bitcoin reach $52,000 on December 6?", daily_touch_high, ["0.2", "0.8"]),
            ("0xfl2", "Will Bitcoin reach $50,000 on December 6?", daily_touch_high, ["0.4", "0.6"]),
        ],
    )
    ev_fixed_late_b["markets"][0]["createdAt"] = "2026-12-06T05:00:01Z"
    ev_fixed_late_b["markets"][1]["createdAt"] = "2026-12-06T09:00:00Z"
    s1_fl = filter_gamma_events_stage1([ev_fixed_late_b], chain_cfg=cfg.chain, mode="live")
    assert len(discover_ladder_pairs(s1_fl.accepted).pairs) == 0

    # 7. Unslashed HYPEUSDT symbol (hyperliquid-hit-price-monthly)
    hype_desc = (
        monthly_touch_desc.replace("BTC/USDT", "HYPEUSDT")
        .replace("trade/BTC_USDT", "futures/HYPEUSDT")
    )
    ev_hype = _make_event(
        event_id="ev_hype",
        slug="hype-monthly-dec",
        series_slug="hyperliquid-hit-price-monthly",
        end_date="2027-01-01T05:00:00Z",
        created_at="2026-12-01T07:23:00Z",
        markets_spec=[
            ("0xhy1", "Will Hyperliquid reach $92 in December?", hype_desc, ["0.2", "0.8"]),
            ("0xhy2", "Will Hyperliquid reach $80 in December?", hype_desc, ["0.4", "0.6"]),
        ],
    )
    s1_hy = filter_gamma_events_stage1([ev_hype], chain_cfg=cfg.chain, mode="live")
    s2_hy = discover_ladder_pairs(s1_hy.accepted)
    assert len(s2_hy.pairs) == 1
    assert s2_hy.pairs[0].parsed_a.symbol_or_metric == "HYPEUSDT"

    # 8. Review regression tests:
    # (a) FIXED any_candle with same createdAt batch (2s apart) MUST reject if startDate_B is days later!
    ev_late_sdate = _make_event(
        event_id="ev_late_sdate",
        slug="btc-late-sdate",
        series_slug="bitcoin-hit-price-monthly",
        end_date="2027-01-01T05:05:00Z",  # >1s buffer past midnight ET must still infer Dec 2026!
        created_at="2026-12-01T07:23:00Z",
        markets_spec=[
            ("0xls1", "Will Bitcoin reach $100,000 in December?", monthly_touch_desc, ["0.2", "0.8"]),
            ("0xls2", "Will Bitcoin reach $90,000 in December?", monthly_touch_desc, ["0.4", "0.6"]),
        ],
    )
    ev_late_sdate["markets"][0]["startDate"] = "2026-12-01T07:23:00Z"
    ev_late_sdate["markets"][1]["createdAt"] = "2026-12-01T07:23:02Z"
    ev_late_sdate["markets"][1]["startDate"] = "2026-12-10T00:00:00Z"
    s1_ls = filter_gamma_events_stage1([ev_late_sdate], chain_cfg=cfg.chain, mode="live")
    p_ls0 = parse_market_template(s1_ls.accepted[0])
    assert p_ls0.ok and p_ls0.template is not None
    assert p_ls0.template.window_end_utc == "2027-01-01T04:59:00Z"  # Dec 2026, NOT Dec 2027!
    assert len(discover_ladder_pairs(s1_ls.accepted).pairs) == 0

    # (b) Secondary symbol / price_field / interval mismatch MUST reject
    bad_sec_sym = monthly_touch_desc.replace("specifically the BTC/USDT", "specifically the ETHUSDT")
    bad_sec_pf = noon_above_desc.replace('"Close" prices', '"High" prices')
    bad_sec_iv = noon_above_desc.replace('with "1m"', 'with "1h"')
    ev_sec_bad = _make_event(
        event_id="ev_sec_bad",
        slug="btc-sec-bad",
        series_slug="bitcoin-daily",
        end_date="2026-12-07T17:00:00Z",
        markets_spec=[
            ("0xsb1", "Will Bitcoin reach $100,000 in December?", bad_sec_sym, ["0.2", "0.8"]),
            ("0xsb2", "Will the price of Bitcoin be above $48,000 on December 7?", bad_sec_pf, ["0.2", "0.8"]),
            ("0xsb3", "Will the price of Bitcoin be above $46,000 on December 7?", bad_sec_iv, ["0.4", "0.6"]),
        ],
    )
    s1_sb = filter_gamma_events_stage1([ev_sec_bad], chain_cfg=cfg.chain, mode="live")
    for m_sb in s1_sb.accepted:
        assert parse_market_template(m_sb).ok is False

    # (c) Contradictory meridiem hint (12:00 AM ET (noon), 14:00 (noon), bare hour 4 ET) MUST reject
    for bad_close in (
        noon_above_desc.replace("12:00 in the ET timezone (noon)", "14:00 in the ET timezone (noon)"),
        noon_above_desc.replace("12:00 in the ET timezone (noon)", "12:00 AM ET (noon)"),
        noon_above_desc.replace("12:00 in the ET timezone (noon)", "4 ET"),
    ):
        ev_bc = _make_event(
            event_id="ev_bc",
            slug="btc-bc",
            series_slug="bitcoin-daily",
            end_date="2026-12-07T17:00:00Z",
            markets_spec=[
                ("0xbc1", "Will the price of Bitcoin be above $48,000 on December 7?", bad_close, ["0.2", "0.8"]),
                ("0xbc2", "Will the price of Bitcoin be above $46,000 on December 7?", bad_close, ["0.4", "0.6"]),
            ],
        )
        s1_bc = filter_gamma_events_stage1([ev_bc], chain_cfg=cfg.chain, mode="live")
        assert parse_market_template(s1_bc.accepted[0]).ok is False


