"""§3.3 Shared Relative SUSPECT_HOLD Circuit Breaker (Scan / Replay / Live)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum

from poly_arb.config import SuspectHoldConfig


class PairHoldStatus(str, Enum):
    NORMAL = "NORMAL"
    SUSPECT_HOLD = "SUSPECT_HOLD"
    COOLDOWN_HALF_CAP = "COOLDOWN_HALF_CAP"
    MANUAL_HOLD_LOCKED = "MANUAL_HOLD_LOCKED"
    QUARANTINED = "QUARANTINED"


@dataclass
class _PairWatchState:
    status: PairHoldStatus = PairHoldStatus.NORMAL
    last_no_arb_ts: float | None = None
    persistent_start_ts: float | None = None
    cooldown_until_ts: float = 0.0
    trigger_timestamps: deque[float] = field(default_factory=deque)
    last_trigger_reason: str = ""
    trigger_seq: int = 0
    last_trigger_ts_s: float | None = None


@dataclass(frozen=True)
class SuspectHoldDecision:
    status: PairHoldStatus
    allow_entry: bool
    size_multiplier: Decimal
    needs_forced_reverify: bool
    reason: str = ""
    trigger_seq: int = 0


class SuspectHoldTracker:
    """§3.3 relative anomaly detector anchored to MinEdge(T_rem).

    Trigger 1: unit edge jumps from no-arb (< MinEdge) to > MinEdge + $0.05 within < 5s.
    Trigger 2: unit edge > MinEdge + $0.03 AND min-side depth >= $200 for > 30s.
    Resolution:
      - Verification fails / rules or oracle anomaly -> QUARANTINED.
      - Verification clean -> auto-release into 10m half-cap cooldown, UNLESS
        triggered >= 3 times within 1 hour -> MANUAL_HOLD_LOCKED (/unhold required).
    """

    def __init__(self, cfg: SuspectHoldConfig) -> None:
        self._cfg = cfg
        self._pairs: dict[str, _PairWatchState] = {}

    def _state(self, pair_id: str) -> _PairWatchState:
        st = self._pairs.get(pair_id)
        if st is None:
            st = _PairWatchState()
            self._pairs[pair_id] = st
        return st

    def _non_suspect_decision(self, st: _PairWatchState) -> SuspectHoldDecision:
        if st.status == PairHoldStatus.QUARANTINED:
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=False,
                size_multiplier=Decimal("0"),
                needs_forced_reverify=False,
                reason=st.last_trigger_reason or "quarantined",
                trigger_seq=st.trigger_seq,
            )
        if st.status == PairHoldStatus.MANUAL_HOLD_LOCKED:
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=False,
                size_multiplier=Decimal("0"),
                needs_forced_reverify=False,
                reason="manual_unhold_required",
                trigger_seq=st.trigger_seq,
            )
        if st.status == PairHoldStatus.COOLDOWN_HALF_CAP:
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=True,
                size_multiplier=Decimal("0.5"),
                needs_forced_reverify=False,
                reason="cooldown_half_cap",
                trigger_seq=st.trigger_seq,
            )
        return SuspectHoldDecision(
            status=PairHoldStatus.NORMAL,
            allow_entry=True,
            size_multiplier=Decimal("1"),
            needs_forced_reverify=False,
            reason="not_in_suspect_hold",
            trigger_seq=st.trigger_seq,
        )

    def quarantine(self, pair_id: str, reason: str = "external_quarantine") -> SuspectHoldDecision:
        """Immediately quarantine a pair (cannot be resurrected by resolve_verification or manual_unhold)."""
        st = self._state(pair_id)
        st.status = PairHoldStatus.QUARANTINED
        st.last_trigger_reason = reason
        st.persistent_start_ts = None
        st.last_no_arb_ts = None
        return SuspectHoldDecision(
            status=st.status,
            allow_entry=False,
            size_multiplier=Decimal("0"),
            needs_forced_reverify=False,
            reason=reason,
            trigger_seq=st.trigger_seq,
        )

    def observe(
        self,
        *,
        pair_id: str,
        ts_s: float,
        unit_edge: Decimal,
        min_edge: Decimal,
        min_side_depth_usdc: Decimal,
    ) -> SuspectHoldDecision:
        st = self._state(pair_id)

        if st.status == PairHoldStatus.QUARANTINED:
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=False,
                size_multiplier=Decimal("0"),
                needs_forced_reverify=False,
                reason=st.last_trigger_reason or "quarantined",
                trigger_seq=st.trigger_seq,
            )
        if st.status == PairHoldStatus.MANUAL_HOLD_LOCKED:
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=False,
                size_multiplier=Decimal("0"),
                needs_forced_reverify=False,
                reason="manual_unhold_required",
                trigger_seq=st.trigger_seq,
            )
        if st.status == PairHoldStatus.SUSPECT_HOLD:
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=False,
                size_multiplier=Decimal("0"),
                needs_forced_reverify=True,
                reason=st.last_trigger_reason,
                trigger_seq=st.trigger_seq,
            )

        # Expire cooldown if elapsed
        if st.status == PairHoldStatus.COOLDOWN_HALF_CAP and ts_s >= st.cooldown_until_ts:
            st.status = PairHoldStatus.NORMAL

        # Track no-arb zone timestamp for Trigger 1
        if unit_edge < min_edge:
            st.last_no_arb_ts = ts_s
            st.persistent_start_ts = None
        else:
            # Trigger 1: rapid jump from no-arb to > MinEdge + $0.05 within < 5s
            jump_threshold = min_edge + self._cfg.rapid_jump_offset_usdc
            if (
                st.last_no_arb_ts is not None
                and (ts_s - st.last_no_arb_ts) < self._cfg.rapid_jump_window_s
                and unit_edge > jump_threshold
            ):
                return self._trigger(st, ts_s, "rapid_edge_jump_over_min_edge_plus_0.05")

            # Trigger 2: persistent edge > MinEdge + $0.03 with depth >= $200 for > 30s
            persist_threshold = min_edge + self._cfg.persistent_offset_usdc
            if (
                unit_edge > persist_threshold
                and min_side_depth_usdc >= self._cfg.persistent_min_depth_usdc
            ):
                if st.persistent_start_ts is None:
                    st.persistent_start_ts = ts_s
                elif (ts_s - st.persistent_start_ts) > self._cfg.persistent_duration_s:
                    return self._trigger(st, ts_s, "persistent_deep_edge_over_30s")
            else:
                st.persistent_start_ts = None

        if st.status == PairHoldStatus.COOLDOWN_HALF_CAP:
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=True,
                size_multiplier=Decimal("0.5"),
                needs_forced_reverify=False,
                reason="cooldown_half_cap",
                trigger_seq=st.trigger_seq,
            )
        return SuspectHoldDecision(
            status=PairHoldStatus.NORMAL,
            allow_entry=True,
            size_multiplier=Decimal("1"),
            needs_forced_reverify=False,
            trigger_seq=st.trigger_seq,
        )

    def _trigger(self, st: _PairWatchState, ts_s: float, reason: str) -> SuspectHoldDecision:
        st.status = PairHoldStatus.SUSPECT_HOLD
        st.last_trigger_reason = reason
        st.persistent_start_ts = None
        # Consume no-arb baseline so a single jump cannot be re-counted multiple times
        st.last_no_arb_ts = None
        st.trigger_seq += 1
        st.last_trigger_ts_s = ts_s
        # Prune triggers older than 1 hour
        while st.trigger_timestamps and (ts_s - st.trigger_timestamps[0]) > 3600.0:
            st.trigger_timestamps.popleft()
        st.trigger_timestamps.append(ts_s)
        return SuspectHoldDecision(
            status=st.status,
            allow_entry=False,
            size_multiplier=Decimal("0"),
            needs_forced_reverify=True,
            reason=reason,
            trigger_seq=st.trigger_seq,
        )

    def resolve_verification(
        self,
        *,
        pair_id: str,
        ts_s: float,
        rules_and_oracle_clean: bool,
        verified_at_s: float | None = None,
        trigger_seq: int | None = None,
    ) -> SuspectHoldDecision:
        """Apply result of forced Gamma + UMA re-verification (§3.3)."""
        st = self._state(pair_id)
        if st.status != PairHoldStatus.SUSPECT_HOLD:
            return self._non_suspect_decision(st)

        if trigger_seq is not None and trigger_seq != st.trigger_seq:
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=False,
                size_multiplier=Decimal("0"),
                needs_forced_reverify=True,
                reason="stale_verification_seq",
                trigger_seq=st.trigger_seq,
            )

        eff_verified_at_s = ts_s if verified_at_s is None else verified_at_s
        if st.last_trigger_ts_s is not None and eff_verified_at_s < st.last_trigger_ts_s:
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=False,
                size_multiplier=Decimal("0"),
                needs_forced_reverify=True,
                reason="stale_verification_before_trigger",
                trigger_seq=st.trigger_seq,
            )

        if not rules_and_oracle_clean:
            st.status = PairHoldStatus.QUARANTINED
            st.last_trigger_reason = "reverify_failed_quarantined"
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=False,
                size_multiplier=Decimal("0"),
                needs_forced_reverify=False,
                reason="reverify_failed_quarantined",
                trigger_seq=st.trigger_seq,
            )

        # Clean rules & oracle: check 1-hour repeat trigger cap
        while st.trigger_timestamps and (ts_s - st.trigger_timestamps[0]) > 3600.0:
            st.trigger_timestamps.popleft()
        if len(st.trigger_timestamps) >= self._cfg.max_triggers_per_hour:
            st.status = PairHoldStatus.MANUAL_HOLD_LOCKED
            return SuspectHoldDecision(
                status=st.status,
                allow_entry=False,
                size_multiplier=Decimal("0"),
                needs_forced_reverify=False,
                reason="repeat_triggers_locked_manual_unhold",
                trigger_seq=st.trigger_seq,
            )

        st.status = PairHoldStatus.COOLDOWN_HALF_CAP
        st.cooldown_until_ts = ts_s + self._cfg.cooldown_half_cap_s
        return SuspectHoldDecision(
            status=st.status,
            allow_entry=True,
            size_multiplier=Decimal("0.5"),
            needs_forced_reverify=False,
            reason="clean_release_half_cap_10m",
            trigger_seq=st.trigger_seq,
        )

    def manual_unhold(self, pair_id: str) -> None:
        """Operator /unhold clears MANUAL_HOLD_LOCKED (never clears QUARANTINED)."""
        st = self._state(pair_id)
        if st.status == PairHoldStatus.MANUAL_HOLD_LOCKED:
            st.status = PairHoldStatus.NORMAL
            st.trigger_timestamps.clear()
            st.persistent_start_ts = None
            st.last_no_arb_ts = None
