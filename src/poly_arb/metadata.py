"""§3.2 Three-Layer Metadata Separation: rules_hash, market_params_epoch, oracle_state."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal

from poly_arb.models import BinaryMarket, MarketParamsEpoch, OracleState, OracleStatus

_SMART_QUOTES = str.maketrans(
    {
        "\u201c": '"',
        "\u201d": '"',
        "\u2018": "'",
        "\u2019": "'",
        "\u00a0": " ",
    }
)


def normalize_rules_text(text: str) -> str:
    """Deterministic text normalizer for rules_hash & template matching.

    Normalizes typographic quotes, CRLF, and redundant whitespace without
    altering numbers, punctuation, or semantic tokens.
    """
    cleaned = (text or "").translate(_SMART_QUOTES).replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.split("\n")]
    # Collapse consecutive blank lines to a single newline while keeping paragraph boundaries
    non_empty = [ln for ln in lines if ln]
    return "\n".join(non_empty)


def compute_rules_hash(
    *,
    question: str,
    description_norm: str,
    extracted_oracle_source: str,
    end_date_iso: str,
    condition_id: str,
    yes_token_id: str,
    no_token_id: str,
    neg_risk: bool,
) -> str:
    """§3.2 Layer 1 immutable rules_hash (canonical sorted JSON SHA-256).

    Strictly excludes mutable trading params (tick, min_order_size, fee_rate_bps)
    and oracle lifecycle status so routine tick/fee updates never cause false quarantine.
    """
    payload = {
        "condition_id": condition_id.lower(),
        "description_norm": description_norm,
        "end_date_iso": end_date_iso,
        "extracted_oracle_source": extracted_oracle_source,
        "neg_risk": bool(neg_risk),
        "no_token_id": str(no_token_id),
        "question": normalize_rules_text(question),
        "yes_token_id": str(yes_token_id),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_pair_rules_hash(rules_hash_a: str, rules_hash_b: str) -> str:
    canonical = json.dumps(
        {"rules_hash_a": rules_hash_a, "rules_hash_b": rules_hash_b},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_market_params_epoch(params: MarketParamsEpoch) -> str:
    """§3.2 Layer 2 hot-updatable trading params digest."""
    payload = {
        "fee_rate_bps": int(params.fee_rate_bps),
        "fee_schedule": {
            "exponent": str(params.fee_schedule.exponent.normalize()),
            "fees_enabled": bool(params.fee_schedule.fees_enabled),
            "rate": str(params.fee_schedule.rate.normalize()),
            "taker_only": bool(params.fee_schedule.taker_only),
        },
        "minimum_order_size": str(params.minimum_order_size.normalize()),
        "minimum_tick_size": str(params.minimum_tick_size.normalize()),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class MetadataTransitionVerdict:
    quarantine: bool
    stop_new_entries: bool
    hot_update_params: bool
    reasons: tuple[str, ...]


def evaluate_pair_metadata_transition(
    *,
    prev_rules_hash_a: str,
    prev_rules_hash_b: str,
    curr_rules_hash_a: str,
    curr_rules_hash_b: str,
    prev_params_epoch_a: str,
    prev_params_epoch_b: str,
    curr_params_epoch_a: str,
    curr_params_epoch_b: str,
    oracle_a: OracleState,
    oracle_b: OracleState,
    prev_ancillary_a: str = "",
    prev_ancillary_b: str = "",
) -> MetadataTransitionVerdict:
    """§3.2 Layer 1/2/3 transition rules for a verified Type-A pair (A => B).

    - Any 1-byte rules_hash change -> QUARANTINED.
    - market_params_epoch change -> hot update only, NEVER quarantine.
    - B resolved YES cleanly without dispute while A unresolved -> healthy early touch,
      stop new entries only (wait to redeem YES(B) & hold NO(A)), NEVER quarantine.
    - Either leg DISPUTED, unexpected ancillaryData patch, or A proposed/resolved YES
      while B is not YES -> QUARANTINED immediately.
    """
    reasons: list[str] = []
    quarantine = False
    stop_new_entries = False
    hot_update = (prev_params_epoch_a != curr_params_epoch_a) or (
        prev_params_epoch_b != curr_params_epoch_b
    )

    if prev_rules_hash_a != curr_rules_hash_a:
        quarantine = True
        reasons.append("rules_hash_a_changed")
    if prev_rules_hash_b != curr_rules_hash_b:
        quarantine = True
        reasons.append("rules_hash_b_changed")

    if oracle_a.status == OracleStatus.DISPUTED:
        quarantine = True
        reasons.append("oracle_a_disputed")
    if oracle_b.status == OracleStatus.DISPUTED:
        quarantine = True
        reasons.append("oracle_b_disputed")

    if prev_ancillary_a:
        if not oracle_a.ancillary_data_hash:
            quarantine = True
            reasons.append("ancillary_data_a_missing")
        elif oracle_a.ancillary_data_hash != prev_ancillary_a:
            quarantine = True
            reasons.append("ancillary_data_a_changed")
    if prev_ancillary_b:
        if not oracle_b.ancillary_data_hash:
            quarantine = True
            reasons.append("ancillary_data_b_missing")
        elif oracle_b.ancillary_data_hash != prev_ancillary_b:
            quarantine = True
            reasons.append("ancillary_data_b_changed")

    # Implication violation signal: A proposed/resolved YES ahead of B
    a_payout = oracle_a.yes_payout if oracle_a.yes_payout is not None else oracle_a.proposed_yes_payout
    b_payout = oracle_b.yes_payout if oracle_b.yes_payout is not None else oracle_b.proposed_yes_payout
    a_yes = a_payout is not None and a_payout >= Decimal("0.5")
    b_resolved_yes = (
        oracle_b.status == OracleStatus.RESOLVED
        and oracle_b.yes_payout is not None
        and oracle_b.yes_payout >= Decimal("1")
    )
    if oracle_a.status in (OracleStatus.PROPOSED, OracleStatus.RESOLVED) and a_yes:
        if (
            oracle_b.status == OracleStatus.UNRESOLVED
            or (b_payout is not None and b_payout < a_payout)
            or (oracle_b.status == OracleStatus.PROPOSED and b_payout is None)
        ):
            quarantine = True
            reasons.append("oracle_a_yes_ahead_of_b")

    # R2-H5: Unverified PROPOSED oracle (e.g. Gamma lacked proposedPrice / on-chain UMA read)
    if oracle_a.status == OracleStatus.PROPOSED and oracle_a.proposal_unverified:
        if oracle_b.status == OracleStatus.UNRESOLVED or (
            b_payout is not None and b_payout < Decimal("1")
        ):
            quarantine = True
            reasons.append("oracle_a_unverified_proposal_ahead_of_b")
        else:
            stop_new_entries = True
            reasons.append("oracle_a_unverified_proposal_stop_entries")
    if oracle_b.status == OracleStatus.PROPOSED and oracle_b.proposal_unverified:
        stop_new_entries = True
        reasons.append("oracle_b_unverified_proposal_stop_entries")

    # Healthy early resolution of B=YES in touch markets (no dispute)
    if (
        not quarantine
        and b_resolved_yes
        and oracle_a.status != OracleStatus.DISPUTED
    ):
        stop_new_entries = True
        reasons.append("b_resolved_yes_clean_stop_entries")
    elif not quarantine and (
        oracle_a.status == OracleStatus.RESOLVED or oracle_b.status == OracleStatus.RESOLVED
    ):
        stop_new_entries = True
        reasons.append("leg_resolved_stop_entries")

    return MetadataTransitionVerdict(
        quarantine=quarantine,
        stop_new_entries=quarantine or stop_new_entries,
        hot_update_params=hot_update,
        reasons=tuple(reasons),
    )


def build_market_rules_hash(market: BinaryMarket, extracted_oracle_source: str) -> str:
    return compute_rules_hash(
        question=market.question,
        description_norm=normalize_rules_text(market.description),
        extracted_oracle_source=extracted_oracle_source,
        end_date_iso=market.end_date_iso,
        condition_id=market.uid.condition_id,
        yes_token_id=market.uid.yes_token_id,
        no_token_id=market.uid.no_token_id,
        neg_risk=market.neg_risk,
    )
