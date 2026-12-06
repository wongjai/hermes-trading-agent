"""Unit tests for §3.2 three-layer metadata separation and §3.3 relative SUSPECT_HOLD."""

from __future__ import annotations

from decimal import Decimal

from poly_arb.config import load_config
from poly_arb.metadata import (
    compute_market_params_epoch,
    compute_rules_hash,
    evaluate_pair_metadata_transition,
    normalize_rules_text,
)
from poly_arb.models import FeeSchedule, MarketParamsEpoch, OracleState, OracleStatus
from poly_arb.suspect_hold import PairHoldStatus, SuspectHoldTracker


def test_three_layer_metadata_separation() -> None:
    base_kwargs = dict(
        question="Bitcoin above 90,000 on December 6, 3AM ET?",
        description_norm=normalize_rules_text('Resolve "Yes" if Binance BTC/USDT 1h Close > title price.'),
        extracted_oracle_source="binance",
        end_date_iso="2026-12-06T08:00:00Z",
        condition_id="0xaaa",
        yes_token_id="101",
        no_token_id="102",
        neg_risk=False,
    )
    rh_a = compute_rules_hash(**base_kwargs)
    rh_b = compute_rules_hash(**{**base_kwargs, "condition_id": "0xbbb", "yes_token_id": "201", "no_token_id": "202"})

    p1 = MarketParamsEpoch(Decimal("0.01"), Decimal("5"), 1000, FeeSchedule(True, Decimal("0.01")))
    p2 = MarketParamsEpoch(Decimal("0.001"), Decimal("5"), 1000, FeeSchedule(True, Decimal("0.01")))
    e1 = compute_market_params_epoch(p1)
    e2 = compute_market_params_epoch(p2)
    assert e1 != e2

    # 1. Tick size hot change -> hot_update_params=True, quarantine=False
    v_hot = evaluate_pair_metadata_transition(
        prev_rules_hash_a=rh_a,
        prev_rules_hash_b=rh_b,
        curr_rules_hash_a=rh_a,
        curr_rules_hash_b=rh_b,
        prev_params_epoch_a=e1,
        prev_params_epoch_b=e1,
        curr_params_epoch_a=e2,
        curr_params_epoch_b=e1,
        oracle_a=OracleState(OracleStatus.UNRESOLVED),
        oracle_b=OracleState(OracleStatus.UNRESOLVED),
    )
    assert v_hot.hot_update_params is True
    assert v_hot.quarantine is False
    assert v_hot.stop_new_entries is False

    # 2. Clean early B=YES touch resolution -> stop_new_entries=True, quarantine=False
    v_early_b = evaluate_pair_metadata_transition(
        prev_rules_hash_a=rh_a,
        prev_rules_hash_b=rh_b,
        curr_rules_hash_a=rh_a,
        curr_rules_hash_b=rh_b,
        prev_params_epoch_a=e1,
        prev_params_epoch_b=e1,
        curr_params_epoch_a=e1,
        curr_params_epoch_b=e1,
        oracle_a=OracleState(OracleStatus.UNRESOLVED),
        oracle_b=OracleState(OracleStatus.RESOLVED, yes_payout=Decimal("1"), no_payout=Decimal("0")),
    )
    assert v_early_b.quarantine is False
    assert v_early_b.stop_new_entries is True

    # 3. 1-byte rules_hash change -> QUARANTINED immediately
    rh_a_mut = compute_rules_hash(**{**base_kwargs, "description_norm": base_kwargs["description_norm"] + "!"})
    assert rh_a_mut != rh_a
    v_mut = evaluate_pair_metadata_transition(
        prev_rules_hash_a=rh_a,
        prev_rules_hash_b=rh_b,
        curr_rules_hash_a=rh_a_mut,
        curr_rules_hash_b=rh_b,
        prev_params_epoch_a=e1,
        prev_params_epoch_b=e1,
        curr_params_epoch_a=e1,
        curr_params_epoch_b=e1,
        oracle_a=OracleState(OracleStatus.UNRESOLVED),
        oracle_b=OracleState(OracleStatus.UNRESOLVED),
    )
    assert v_mut.quarantine is True

    # 4. A proposed YES ahead of B -> QUARANTINED immediately
    v_inv = evaluate_pair_metadata_transition(
        prev_rules_hash_a=rh_a,
        prev_rules_hash_b=rh_b,
        curr_rules_hash_a=rh_a,
        curr_rules_hash_b=rh_b,
        prev_params_epoch_a=e1,
        prev_params_epoch_b=e1,
        curr_params_epoch_a=e1,
        curr_params_epoch_b=e1,
        oracle_a=OracleState(OracleStatus.PROPOSED, yes_payout=Decimal("1")),
        oracle_b=OracleState(OracleStatus.UNRESOLVED),
    )
    assert v_inv.quarantine is True
    assert "oracle_a_yes_ahead_of_b" in v_inv.reasons


def test_suspect_hold_relative_thresholds_and_lifecycle() -> None:
    cfg = load_config()
    tracker = SuspectHoldTracker(cfg.suspect_hold)
    pid = "pair_long_horizon"

    # Long-dated market with MinEdge = $0.055: normal edge $0.060 must NOT trigger SUSPECT_HOLD (fixes R-03!)
    d0 = tracker.observe(
        pair_id=pid,
        ts_s=100.0,
        unit_edge=Decimal("0.040"),
        min_edge=Decimal("0.055"),
        min_side_depth_usdc=Decimal("500"),
    )
    assert d0.allow_entry and d0.status == PairHoldStatus.NORMAL

    d1 = tracker.observe(
        pair_id=pid,
        ts_s=101.0,
        unit_edge=Decimal("0.060"),
        min_edge=Decimal("0.055"),
        min_side_depth_usdc=Decimal("500"),
    )
    assert d1.allow_entry and d1.status == PairHoldStatus.NORMAL

    # Trigger 1: rapid jump from no-arb (<0.055) to > 0.055 + 0.05 = 0.105 within <5s
    tracker.observe(
        pair_id=pid,
        ts_s=200.0,
        unit_edge=Decimal("0.010"),
        min_edge=Decimal("0.055"),
        min_side_depth_usdc=Decimal("500"),
    )
    d_jump = tracker.observe(
        pair_id=pid,
        ts_s=202.0,
        unit_edge=Decimal("0.110"),
        min_edge=Decimal("0.055"),
        min_side_depth_usdc=Decimal("500"),
    )
    assert d_jump.status == PairHoldStatus.SUSPECT_HOLD
    assert d_jump.needs_forced_reverify is True
    assert not d_jump.allow_entry

    # Clean re-verify -> auto release with 10-minute half cap (0.5)
    d_rel = tracker.resolve_verification(pair_id=pid, ts_s=203.0, rules_and_oracle_clean=True)
    assert d_rel.status == PairHoldStatus.COOLDOWN_HALF_CAP
    assert d_rel.allow_entry is True
    assert d_rel.size_multiplier == Decimal("0.5")

    # Trigger 2 (2nd time in 1h) + Trigger 3 (3rd time in 1h) -> MANUAL_HOLD_LOCKED
    for base_t in (300.0, 400.0):
        tracker.observe(
            pair_id=pid, ts_s=base_t, unit_edge=Decimal("0.010"), min_edge=Decimal("0.055"), min_side_depth_usdc=Decimal("500")
        )
        t_dec = tracker.observe(
            pair_id=pid, ts_s=base_t + 1.0, unit_edge=Decimal("0.120"), min_edge=Decimal("0.055"), min_side_depth_usdc=Decimal("500")
        )
        assert t_dec.status == PairHoldStatus.SUSPECT_HOLD
        r_dec = tracker.resolve_verification(pair_id=pid, ts_s=base_t + 2.0, rules_and_oracle_clean=True)

    assert r_dec.status == PairHoldStatus.MANUAL_HOLD_LOCKED
    assert not r_dec.allow_entry

    # Operator /unhold clears MANUAL_HOLD_LOCKED
    tracker.manual_unhold(pid)
    d_after = tracker.observe(
        pair_id=pid, ts_s=500.0, unit_edge=Decimal("0.060"), min_edge=Decimal("0.055"), min_side_depth_usdc=Decimal("50")
    )
    assert d_after.status == PairHoldStatus.NORMAL
    assert d_after.size_multiplier == Decimal("1")


def test_suspect_hold_quarantined_and_manual_locked_cannot_resurrect() -> None:
    cfg = load_config()
    tracker = SuspectHoldTracker(cfg.suspect_hold)

    # 1. Explicit quarantine() cannot be resurrected by late resolve_verification(clean=True) or manual_unhold()
    q_dec = tracker.quarantine("pair_q", reason="rules_changed")
    assert q_dec.status == PairHoldStatus.QUARANTINED
    assert not q_dec.allow_entry

    late_clean = tracker.resolve_verification(pair_id="pair_q", ts_s=100.0, rules_and_oracle_clean=True)
    assert late_clean.status == PairHoldStatus.QUARANTINED
    assert not late_clean.allow_entry
    tracker.manual_unhold("pair_q")
    obs_q = tracker.observe(
        pair_id="pair_q", ts_s=101.0, unit_edge=Decimal("0.01"), min_edge=Decimal("0.05"), min_side_depth_usdc=Decimal("10")
    )
    assert obs_q.status == PairHoldStatus.QUARANTINED

    # 2. Failed re-verification -> QUARANTINED; subsequent clean re-verification cannot resurrect
    tracker.observe(pair_id="pair_q2", ts_s=10.0, unit_edge=Decimal("0.01"), min_edge=Decimal("0.05"), min_side_depth_usdc=Decimal("500"))
    trig = tracker.observe(pair_id="pair_q2", ts_s=11.0, unit_edge=Decimal("0.12"), min_edge=Decimal("0.05"), min_side_depth_usdc=Decimal("500"))
    assert trig.status == PairHoldStatus.SUSPECT_HOLD
    fail_rel = tracker.resolve_verification(pair_id="pair_q2", ts_s=12.0, rules_and_oracle_clean=False)
    assert fail_rel.status == PairHoldStatus.QUARANTINED
    late_rel = tracker.resolve_verification(pair_id="pair_q2", ts_s=13.0, rules_and_oracle_clean=True)
    assert late_rel.status == PairHoldStatus.QUARANTINED
    assert not late_rel.allow_entry

    # 3. MANUAL_HOLD_LOCKED cannot be resurrected by late resolve_verification even after 1h pruning window
    pid_lock = "pair_locked"
    for base_t in (100.0, 200.0, 300.0):
        tracker.observe(pair_id=pid_lock, ts_s=base_t, unit_edge=Decimal("0.01"), min_edge=Decimal("0.05"), min_side_depth_usdc=Decimal("500"))
        tracker.observe(pair_id=pid_lock, ts_s=base_t + 1.0, unit_edge=Decimal("0.12"), min_edge=Decimal("0.05"), min_side_depth_usdc=Decimal("500"))
        res_lock = tracker.resolve_verification(pair_id=pid_lock, ts_s=base_t + 2.0, rules_and_oracle_clean=True)
    assert res_lock.status == PairHoldStatus.MANUAL_HOLD_LOCKED

    late_after_hour = tracker.resolve_verification(pair_id=pid_lock, ts_s=5000.0, rules_and_oracle_clean=True)
    assert late_after_hour.status == PairHoldStatus.MANUAL_HOLD_LOCKED
    assert not late_after_hour.allow_entry


def test_suspect_hold_single_jump_cannot_triple_count_and_rejects_stale_verify() -> None:
    cfg = load_config()
    tracker = SuspectHoldTracker(cfg.suspect_hold)
    pid = "pair_single_jump"

    tracker.observe(pair_id=pid, ts_s=0.0, unit_edge=Decimal("0.01"), min_edge=Decimal("0.055"), min_side_depth_usdc=Decimal("50"))
    d1 = tracker.observe(pair_id=pid, ts_s=1.0, unit_edge=Decimal("0.12"), min_edge=Decimal("0.055"), min_side_depth_usdc=Decimal("50"))
    assert d1.status == PairHoldStatus.SUSPECT_HOLD
    assert d1.trigger_seq == 1

    # Stale verification before trigger timestamp or mismatched seq must NOT release SUSPECT_HOLD
    stale_ts = tracker.resolve_verification(
        pair_id=pid, ts_s=1.5, verified_at_s=0.5, rules_and_oracle_clean=True
    )
    assert stale_ts.status == PairHoldStatus.SUSPECT_HOLD
    assert stale_ts.needs_forced_reverify is True

    stale_seq = tracker.resolve_verification(
        pair_id=pid, ts_s=1.5, trigger_seq=99, rules_and_oracle_clean=True
    )
    assert stale_seq.status == PairHoldStatus.SUSPECT_HOLD

    # Valid post-trigger verification releases into COOLDOWN_HALF_CAP
    rel = tracker.resolve_verification(
        pair_id=pid, ts_s=1.5, verified_at_s=1.2, trigger_seq=d1.trigger_seq, rules_and_oracle_clean=True
    )
    assert rel.status == PairHoldStatus.COOLDOWN_HALF_CAP

    # Subsequent ticks at same high edge WITHOUT returning to no-arb must NOT re-trigger Trigger 1
    for t_s in (2.0, 2.5, 3.0):
        d_stay = tracker.observe(
            pair_id=pid, ts_s=t_s, unit_edge=Decimal("0.12"), min_edge=Decimal("0.055"), min_side_depth_usdc=Decimal("50")
        )
        assert d_stay.status == PairHoldStatus.COOLDOWN_HALF_CAP
        assert d_stay.allow_entry is True

    # Returning to no-arb re-arms Trigger 1
    tracker.observe(pair_id=pid, ts_s=3.5, unit_edge=Decimal("0.01"), min_edge=Decimal("0.055"), min_side_depth_usdc=Decimal("50"))
    d2 = tracker.observe(pair_id=pid, ts_s=4.0, unit_edge=Decimal("0.12"), min_edge=Decimal("0.055"), min_side_depth_usdc=Decimal("50"))
    assert d2.status == PairHoldStatus.SUSPECT_HOLD
    assert d2.trigger_seq == 2
