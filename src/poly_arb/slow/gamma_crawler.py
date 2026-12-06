"""§3.1 Stage 1 Structural Hard Filter (`gamma_crawler.py`).

Filters raw Polymarket Gamma events into strictly compliant standard binary CTF markets:
  - Non-negRisk (`negRisk=False`, `negRiskAugmented=False`, `enableNegRisk=False`, `negRiskOther=False`)
  - Exact binary `Yes`/`No` outcomes (`outcomeSlotCount == 2`)
  - On-payload chain/contract identity verification when present (`collateralAddress`, `ctfAddress`, `exchangeAddress`)
  - Non-sports in-play (rejects `seconds_delay > 0` or sports/in-play tags)
  - Live mode requires `active=True`, `closed=False`, `acceptingOrders=True`
  - Historical mode accepts `closed=True` OR expired (`end_date_utc <= as_of_utc`) markets for conservative sensitivity
  - Cross-event deduplication by `(condition_id, MarketUID)`
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Any

from poly_arb.config import ChainConfig
from poly_arb.models import (
    BinaryMarket,
    FeeSchedule,
    MarketParamsEpoch,
    MarketUID,
    OracleState,
    OracleStatus,
    canonical_utc_iso,
    parse_utc_datetime,
)

# Tags indicating live in-play sports markets excluded by §1.1 & §3.1
_EXCLUDED_INPLAY_TAGS = frozenset(
    {
        "sports",
        "nba",
        "nfl",
        "mlb",
        "nhl",
        "soccer",
        "football",
        "tennis",
        "ufc",
        "mma",
        "esports",
        "live-sports",
        "ncaa",
        "premier-league",
        "champions-league",
    }
)

_DISCRETE_PAYOUTS = (Decimal("0"), Decimal("0.5"), Decimal("1"))


def _parse_json_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            return []
    return []


def _to_decimal(val: Any, default: Decimal = Decimal("0")) -> Decimal:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return default
    try:
        d = Decimal(str(val))
        return d if d.is_finite() else default
    except (InvalidOperation, ValueError):
        return default


def _parse_strict_decimal(val: Any) -> Decimal | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        d = Decimal(str(val))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _is_truthy_or_invalid_neg_risk(val: Any) -> bool:
    """Return True (reject) if negRisk flag is True, non-zero, or suspicious non-bool."""
    if val is None:
        return False
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("", "false", "0", "no"):
            return False
        return True
    return True


def _parse_strict_bool(val: Any, *, default: bool) -> bool | None:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "1", "yes"):
            return True
        if s in ("false", "0", "no"):
            return False
        return None
    if isinstance(val, int) and val in (0, 1):
        return bool(val)
    return None


def _parse_nonneg_int(val: Any, *, default: int = 0) -> int | None:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return None
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d < 0 or d != int(d):
        return None
    return int(d)


def _extract_ancillary_hash(raw_market: dict[str, Any]) -> str:
    raw_hash = str(
        raw_market.get("ancillaryDataHash") or raw_market.get("ancillary_data_hash") or ""
    ).strip().lower()
    if raw_hash:
        return raw_hash
    raw_anc = raw_market.get("ancillaryData")
    if raw_anc is None:
        raw_anc = raw_market.get("ancillary_data")
    if raw_anc is not None:
        s = str(raw_anc).strip()
        if s:
            return hashlib.sha256(s.encode("utf-8")).hexdigest()
    return ""


def _parse_oracle_state(raw_market: dict[str, Any], closed: bool) -> OracleState:
    raw_uma = str(raw_market.get("umaResolutionStatus") or "").strip().lower()
    raw_uma_list = _parse_json_list(raw_market.get("umaResolutionStatuses"))
    raw_uma_statuses = tuple(
        str(x).strip().lower() for x in raw_uma_list if x is not None and str(x).strip()
    )
    uma_tokens = ({raw_uma} if raw_uma else set()) | set(raw_uma_statuses)

    prices = _parse_json_list(raw_market.get("outcomePrices"))
    raw_outcome_prices = tuple(str(p) for p in prices)
    yes_p: Decimal | None = None
    no_p: Decimal | None = None
    if len(prices) == 2:
        y = _parse_strict_decimal(prices[0])
        n = _parse_strict_decimal(prices[1])
        if y is not None and n is not None and Decimal("0") <= y <= Decimal("1") and Decimal("0") <= n <= Decimal("1"):
            yes_p, no_p = y, n

    prop_raw = raw_market.get("proposedPrice")
    if prop_raw is None:
        prop_raw = raw_market.get("umaProposedPrice")
    prop_price = _parse_strict_decimal(prop_raw)
    if prop_price is not None and not (Decimal("0") <= prop_price <= Decimal("1")):
        prop_price = None

    if any("disput" in tok for tok in uma_tokens):
        status = OracleStatus.DISPUTED
    elif "resolved" in uma_tokens:
        status = OracleStatus.RESOLVED
    elif any("propos" in tok for tok in uma_tokens):
        status = OracleStatus.PROPOSED
    elif (
        closed
        and yes_p is not None
        and no_p is not None
        and (yes_p + no_p) == Decimal("1")
        and yes_p in _DISCRETE_PAYOUTS
    ):
        status = OracleStatus.RESOLVED
    else:
        status = OracleStatus.UNRESOLVED

    final_yes: Decimal | None = None
    final_no: Decimal | None = None
    proposed_yes: Decimal | None = None
    proposed_no: Decimal | None = None
    proposal_unverified = False

    if status == OracleStatus.RESOLVED:
        if (
            yes_p is not None
            and no_p is not None
            and (yes_p + no_p) == Decimal("1")
            and yes_p in _DISCRETE_PAYOUTS
        ):
            final_yes, final_no = yes_p, no_p
    elif status == OracleStatus.PROPOSED:
        # R2-H5: Only trust explicit proposedPrice / umaProposedPrice; NEVER fall back to CLOB outcomePrices.
        if prop_price is not None:
            proposed_yes = prop_price
            proposed_no = Decimal("1") - prop_price
            final_yes, final_no = proposed_yes, proposed_no
        else:
            proposal_unverified = True

    return OracleState(
        status=status,
        ancillary_data_hash=_extract_ancillary_hash(raw_market),
        yes_payout=final_yes,
        no_payout=final_no,
        raw_uma_status=raw_uma,
        raw_uma_statuses=raw_uma_statuses,
        raw_outcome_prices=raw_outcome_prices,
        proposed_yes_payout=proposed_yes,
        proposed_no_payout=proposed_no,
        proposal_unverified=proposal_unverified,
    )


def _extract_series_slug(raw_event: dict[str, Any]) -> tuple[str, bool]:
    """Return (series_slug, is_fallback_event_slug)."""
    series = raw_event.get("series")
    if isinstance(series, list) and series:
        first = series[0]
        if isinstance(first, dict):
            slug = str(first.get("slug") or "").strip().lower()
            if slug:
                return slug, False
    if isinstance(series, dict):
        slug = str(series.get("slug") or "").strip().lower()
        if slug:
            return slug, False
    return str(raw_event.get("slug") or "").strip().lower(), True


def _parse_fee_schedule(raw_market: dict[str, Any]) -> tuple[int, FeeSchedule] | None:
    """Safely parse takerBaseFee & feeSchedule; return None on malformed fee fields."""
    explicit_fe = _parse_strict_bool(raw_market.get("feesEnabled"), default=False)
    if raw_market.get("feesEnabled") is None:
        explicit_fe_opt: bool | None = None
    elif explicit_fe is None:
        return None
    else:
        explicit_fe_opt = explicit_fe

    taker_bps = _parse_nonneg_int(raw_market.get("takerBaseFee"), default=0)
    if taker_bps is None:
        return None

    raw_sched = raw_market.get("feeSchedule")
    if raw_sched is not None and not isinstance(raw_sched, dict):
        return None

    if isinstance(raw_sched, dict) and raw_sched.get("rate") is not None:
        rate = _parse_strict_decimal(raw_sched.get("rate"))
        if rate is None or rate < 0:
            return None
        raw_exp = raw_sched.get("exponent", "1")
        exponent = _parse_strict_decimal(raw_exp)
        if exponent is None or exponent <= 0:
            return None
        taker_only = _parse_strict_bool(raw_sched.get("takerOnly"), default=True)
        if taker_only is None:
            return None
        fees_enabled = (
            (explicit_fe_opt is True)
            or (rate > Decimal("0"))
            or (explicit_fe_opt is None and taker_bps > 0)
        )
        return taker_bps, FeeSchedule(
            fees_enabled=fees_enabled,
            rate=rate,
            exponent=exponent,
            taker_only=taker_only,
            fee_rate_bps_fallback=taker_bps,
        )

    fees_enabled = (explicit_fe_opt is True) or (explicit_fe_opt is None and taker_bps > 0)
    return taker_bps, FeeSchedule(
        fees_enabled=fees_enabled,
        rate=Decimal("0"),
        exponent=Decimal("1"),
        taker_only=True,
        fee_rate_bps_fallback=taker_bps,
    )


def _extract_address_field(primary: dict[str, Any], secondary: dict[str, Any], *keys: str) -> str:
    for src in (primary, secondary):
        for k in keys:
            val = src.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


@dataclass(frozen=True)
class Stage1FilterResult:
    accepted: list[BinaryMarket]
    rejected_counts: dict[str, int]


def filter_gamma_events_stage1(
    raw_events: list[dict[str, Any]],
    *,
    chain_cfg: ChainConfig,
    mode: str = "live",  # "live" | "historical"
    as_of_utc: datetime | None = None,
    min_age_days: float = 0.0,
) -> Stage1FilterResult:
    """Run §3.1 Stage 1 structural hard filter over raw Gamma events."""
    if mode not in ("live", "historical"):
        raise ValueError(f"mode must be 'live' or 'historical', got {mode!r}")

    if as_of_utc is None:
        as_of = datetime.now(timezone.utc)
    elif as_of_utc.tzinfo is None:
        as_of = as_of_utc.replace(tzinfo=timezone.utc)
    else:
        as_of = as_of_utc.astimezone(timezone.utc)

    accepted: list[BinaryMarket] = []
    rejected: dict[str, int] = {}
    seen_condition_ids: set[str] = set()
    seen_uids: set[tuple[int, str, str, str, str, str, str]] = set()

    def _rej(reason: str) -> None:
        rejected[reason] = rejected.get(reason, 0) + 1

    for ev in raw_events:
        if any(
            _is_truthy_or_invalid_neg_risk(ev.get(k))
            for k in ("negRisk", "negRiskAugmented", "enableNegRisk", "negRiskOther", "augmentedNegRisk")
        ):
            _rej("event_neg_risk")
            continue

        raw_tags = ev.get("tags") or []
        tag_slugs = tuple(
            str(t.get("slug") or "").strip().lower()
            for t in raw_tags
            if isinstance(t, dict) and t.get("slug")
        )
        if any(t in _EXCLUDED_INPLAY_TAGS for t in tag_slugs):
            _rej("event_sports_inplay_tag")
            continue

        ev_id = str(ev.get("id") or "")
        ev_slug = str(ev.get("slug") or "").strip().lower()
        ev_title = str(ev.get("title") or "").strip()
        series_slug, series_is_fallback = _extract_series_slug(ev)

        markets = ev.get("markets") or []
        if len(markets) < 2:
            _rej("event_single_market")
            continue

        for m in markets:
            if any(
                _is_truthy_or_invalid_neg_risk(m.get(k))
                for k in ("negRisk", "negRiskAugmented", "enableNegRisk", "negRiskOther", "augmentedNegRisk")
            ):
                _rej("market_neg_risk")
                continue

            sec_delay = _parse_nonneg_int(m.get("secondsDelay"), default=0)
            if m.get("gameStartTime") or sec_delay is None or sec_delay > 0:
                _rej("market_inplay_delay")
                continue

            active = _parse_strict_bool(m.get("active"), default=False)
            closed = _parse_strict_bool(m.get("closed"), default=False)
            accepting = _parse_strict_bool(m.get("acceptingOrders"), default=False)
            enable_ob = _parse_strict_bool(m.get("enableOrderBook"), default=True)
            if active is None or closed is None or accepting is None or enable_ob is None:
                _rej("market_invalid_status_flag")
                continue

            raw_end_iso = str(m.get("endDate") or ev.get("endDate") or m.get("endDateIso") or "").strip()
            if not raw_end_iso:
                _rej("market_missing_end_date")
                continue
            end_dt = parse_utc_datetime(raw_end_iso)
            if end_dt is None:
                _rej("market_invalid_end_date")
                continue
            end_date_iso = canonical_utc_iso(raw_end_iso)

            if mode == "live":
                if not active or closed or not accepting or not enable_ob:
                    _rej("market_not_live_accepting")
                    continue
            else:
                if as_of_utc is not None and end_dt > as_of:
                    _rej("market_after_as_of_utc")
                    continue
                if not closed and end_dt > as_of:
                    _rej("market_not_closed_or_expired")
                    continue
                if min_age_days > 0 and (as_of - end_dt).total_seconds() < min_age_days * 86400.0:
                    _rej("market_too_recent_for_min_age")
                    continue

            # Verify outcomeSlotCount if explicitly supplied on payload
            raw_slot_count = m.get("outcomeSlotCount")
            if raw_slot_count is None:
                raw_slot_count = ev.get("outcomeSlotCount")
            if raw_slot_count is not None and raw_slot_count != "":
                slot_cnt = _parse_nonneg_int(raw_slot_count, default=-1)
                if slot_cnt != 2:
                    _rej("market_not_binary_slot_count")
                    continue

            outcomes = _parse_json_list(m.get("outcomes"))
            if len(outcomes) != 2:
                _rej("market_not_binary_slot_count")
                continue
            out_norm = [str(o).strip().lower() for o in outcomes]
            if out_norm != ["yes", "no"]:
                _rej("market_non_yes_no_outcomes")
                continue

            token_ids = _parse_json_list(m.get("clobTokenIds"))
            if len(token_ids) != 2 or not token_ids[0] or not token_ids[1] or token_ids[0] == token_ids[1]:
                _rej("market_invalid_token_ids")
                continue

            condition_id = str(m.get("conditionId") or "").strip()
            if not condition_id:
                _rej("market_missing_condition_id")
                continue

            # Verify chain & contract addresses if present on payload (never silently overwrite mismatches)
            raw_chain_id = m.get("chainId") if m.get("chainId") is not None else ev.get("chainId")
            if raw_chain_id is not None and raw_chain_id != "":
                parsed_cid = _parse_nonneg_int(raw_chain_id, default=-1)
                if parsed_cid != chain_cfg.chain_id:
                    _rej("market_chain_mismatch")
                    continue

            raw_collateral = _extract_address_field(m, ev, "collateralAddress", "collateralToken")
            if not raw_collateral:
                cand_coll = m.get("collateral")
                if isinstance(cand_coll, str) and cand_coll.strip().startswith("0x"):
                    raw_collateral = cand_coll.strip()
            raw_ctf = _extract_address_field(m, ev, "ctfAddress")
            raw_exchange = _extract_address_field(m, ev, "exchangeAddress")

            if raw_collateral and raw_collateral.lower() != chain_cfg.collateral_address.lower():
                _rej("market_contract_mismatch")
                continue
            if raw_ctf and raw_ctf.lower() != chain_cfg.ctf_address.lower():
                _rej("market_contract_mismatch")
                continue
            if raw_exchange and raw_exchange.lower() != chain_cfg.exchange_address.lower():
                _rej("market_contract_mismatch")
                continue
            contracts_verified = bool(raw_collateral and raw_ctf and raw_exchange)

            tick_size = _to_decimal(m.get("orderPriceMinTickSize"), Decimal("0.01"))
            min_size = _to_decimal(m.get("orderMinSize"), Decimal("5"))
            if tick_size <= 0 or min_size <= 0:
                _rej("market_invalid_tick_or_min_size")
                continue

            fee_parsed = _parse_fee_schedule(m)
            if fee_parsed is None:
                _rej("market_invalid_fee_schedule")
                continue
            taker_bps, fee_sched = fee_parsed

            oracle_state = _parse_oracle_state(m, closed=closed)

            uid = MarketUID(
                chain_id=chain_cfg.chain_id,
                collateral_address=raw_collateral or chain_cfg.collateral_address,
                ctf_address=raw_ctf or chain_cfg.ctf_address,
                exchange_address=raw_exchange or chain_cfg.exchange_address,
                condition_id=condition_id,
                yes_token_id=str(token_ids[0]),
                no_token_id=str(token_ids[1]),
            )

            cid_key = uid.condition_id.lower()
            uid_tuple = uid.as_tuple()
            if cid_key in seen_condition_ids or uid_tuple in seen_uids:
                _rej("market_duplicate_condition_id")
                continue
            seen_condition_ids.add(cid_key)
            seen_uids.add(uid_tuple)

            start_date_iso = str(m.get("startDate") or ev.get("startDate") or m.get("startDateIso") or "").strip()

            accepted.append(
                BinaryMarket(
                    market_id=str(m.get("id") or ""),
                    event_id=ev_id,
                    event_slug=ev_slug,
                    event_title=ev_title,
                    series_slug=series_slug,
                    question=str(m.get("question") or "").strip(),
                    description=str(m.get("description") or "").strip(),
                    end_date_iso=end_date_iso,
                    created_at_iso=str(m.get("createdAt") or "").strip(),
                    active=active,
                    closed=closed,
                    accepting_orders=accepting,
                    neg_risk=False,
                    augmented_neg_risk=False,
                    seconds_delay=sec_delay,
                    uid=uid,
                    params=MarketParamsEpoch(
                        minimum_tick_size=tick_size,
                        minimum_order_size=min_size,
                        fee_rate_bps=taker_bps,
                        fee_schedule=fee_sched,
                    ),
                    oracle_state=oracle_state,
                    resolution_source_field=str(m.get("resolutionSource") or "").strip(),
                    tags=tag_slugs,
                    volume_usdc=_to_decimal(m.get("volumeNum") or m.get("volume")),
                    liquidity_usdc=_to_decimal(m.get("liquidityNum") or m.get("liquidity")),
                    start_date_iso=start_date_iso,
                    contracts_verified_on_payload=contracts_verified,
                    series_is_fallback_event_slug=series_is_fallback,
                )
            )

    return Stage1FilterResult(accepted=accepted, rejected_counts=rejected)


def enrich_markets_with_clob_and_ctf(
    markets: list[BinaryMarket],
    clob_markets_by_cid: dict[str, dict[str, Any]] | None = None,
    ctf_onchain_by_cid: dict[str, dict[str, Any]] | None = None,
) -> list[BinaryMarket]:
    """Enrich Stage-1 BinaryMarkets with CLOB `/markets/{cid}` and read-only CTF on-chain state (R2-H5, CX-4)."""
    clob_map = {k.lower(): v for k, v in (clob_markets_by_cid or {}).items()}
    ctf_map = {k.lower(): v for k, v in (ctf_onchain_by_cid or {}).items()}
    enriched: list[BinaryMarket] = []

    for m in markets:
        cid_l = m.uid.condition_id.lower()
        clob = clob_map.get(cid_l)
        ctf = ctf_map.get(cid_l)

        closed = m.closed
        accepting_orders = m.accepting_orders
        oracle = m.oracle_state
        params = m.params
        clob_verified = False
        ctf_verified = False
        rejected = False

        if isinstance(clob, dict):
            if any(
                _is_truthy_or_invalid_neg_risk(clob.get(k))
                for k in ("neg_risk", "neg_risk_augmented", "enable_neg_risk", "augmented_neg_risk")
            ):
                continue

            if clob.get("seconds_delay") is not None:
                sd = _parse_nonneg_int(clob.get("seconds_delay"), default=-1)
                if sd is None or sd != 0:
                    continue

            clob_closed = _parse_strict_bool(clob.get("closed"), default=closed)
            if clob_closed is not None:
                closed = clob_closed
            clob_accepting = _parse_strict_bool(clob.get("accepting_orders"), default=accepting_orders)
            if clob_accepting is not None:
                accepting_orders = clob_accepting

            tokens = clob.get("tokens")
            if tokens is not None:
                if not isinstance(tokens, list) or len(tokens) != 2:
                    continue
                tok_by_out = {
                    str(t.get("outcome") or "").strip().lower(): t
                    for t in tokens
                    if isinstance(t, dict)
                }
                yt = tok_by_out.get("yes")
                nt = tok_by_out.get("no")
                if not yt or not nt:
                    continue
                if (
                    str(yt.get("token_id") or "") != m.uid.yes_token_id
                    or str(nt.get("token_id") or "") != m.uid.no_token_id
                ):
                    continue
                clob_verified = True

                yw = _parse_strict_bool(yt.get("winner"), default=False) if yt.get("winner") is not None else None
                nw = _parse_strict_bool(nt.get("winner"), default=False) if nt.get("winner") is not None else None
                is_50_50 = _parse_strict_bool(clob.get("is_50_50_outcome"), default=False)
                if yw is not None and nw is not None and oracle.status != OracleStatus.DISPUTED:
                    if yw and not nw:
                        oracle = replace(
                            oracle,
                            status=OracleStatus.RESOLVED,
                            yes_payout=Decimal("1"),
                            no_payout=Decimal("0"),
                        )
                    elif nw and not yw:
                        oracle = replace(
                            oracle,
                            status=OracleStatus.RESOLVED,
                            yes_payout=Decimal("0"),
                            no_payout=Decimal("1"),
                        )
                    elif is_50_50 is True and closed:
                        oracle = replace(
                            oracle,
                            status=OracleStatus.RESOLVED,
                            yes_payout=Decimal("0.5"),
                            no_payout=Decimal("0.5"),
                        )

            tick_raw = _parse_strict_decimal(clob.get("minimum_tick_size"))
            min_sz_raw = _parse_strict_decimal(clob.get("minimum_order_size"))
            if tick_raw is not None and tick_raw > 0:
                params = replace(params, minimum_tick_size=tick_raw)
            if min_sz_raw is not None and min_sz_raw > 0:
                params = replace(params, minimum_order_size=min_sz_raw)

        if isinstance(ctf, dict):
            raw_slot = ctf.get("outcome_slot_count") if ctf.get("outcome_slot_count") is not None else ctf.get("outcomeSlotCount")
            slot_cnt = _parse_nonneg_int(raw_slot, default=-1)
            if raw_slot is not None:
                if slot_cnt != 2:
                    continue
                ctf_verified = True

            raw_ctf_addr = str(ctf.get("ctf_address") or ctf.get("ctfAddress") or "").strip()
            if raw_ctf_addr and raw_ctf_addr.lower() != m.uid.ctf_address.lower():
                continue

            anc_hash = str(ctf.get("ancillary_data_hash") or "").strip().lower()
            if not anc_hash and ctf.get("ancillary_data"):
                anc_hash = hashlib.sha256(str(ctf["ancillary_data"]).strip().encode("utf-8")).hexdigest()
            if anc_hash:
                oracle = replace(oracle, ancillary_data_hash=anc_hash)

            has_denom = ("payout_denominator" in ctf and ctf.get("payout_denominator") is not None) or (
                "payoutDenominator" in ctf and ctf.get("payoutDenominator") is not None
            )
            raw_denom = ctf.get("payout_denominator") if ctf.get("payout_denominator") is not None else ctf.get("payoutDenominator")
            denom = _parse_nonneg_int(raw_denom, default=0) if has_denom else None
            if has_denom and denom is None:
                continue

            nums = ctf.get("payout_numerators")
            if nums is None:
                nums = ctf.get("payoutNumerators")

            if denom is not None and denom > 0:
                if isinstance(nums, list) and len(nums) == 2:
                    n_y = _parse_strict_decimal(nums[0])
                    n_n = _parse_strict_decimal(nums[1])
                    if n_y is not None and n_n is not None and n_y >= 0 and n_n >= 0 and (n_y + n_n) == Decimal(denom):
                        y_pay = n_y / Decimal(denom)
                        n_pay = n_n / Decimal(denom)
                        if (
                            Decimal("0") <= y_pay <= Decimal("1")
                            and Decimal("0") <= n_pay <= Decimal("1")
                            and (y_pay + n_pay) == Decimal("1")
                        ):
                            oracle = replace(
                                oracle,
                                status=OracleStatus.RESOLVED,
                                yes_payout=y_pay,
                                no_payout=n_pay,
                                proposal_unverified=False,
                            )
                        else:
                            rejected = True
                    else:
                        rejected = True
                else:
                    rejected = True
            elif denom == 0:
                prop_ctf = _parse_strict_decimal(ctf.get("proposed_price"))
                if prop_ctf is not None and Decimal("0") <= prop_ctf <= Decimal("1") and oracle.status == OracleStatus.PROPOSED:
                    oracle = replace(
                        oracle,
                        proposed_yes_payout=prop_ctf,
                        proposed_no_payout=Decimal("1") - prop_ctf,
                        yes_payout=prop_ctf,
                        no_payout=Decimal("1") - prop_ctf,
                        proposal_unverified=False,
                    )
                elif oracle.status == OracleStatus.DISPUTED:
                    oracle = replace(oracle, yes_payout=None, no_payout=None)
                else:
                    oracle = replace(
                        oracle,
                        status=OracleStatus.UNRESOLVED,
                        yes_payout=None,
                        no_payout=None,
                        proposed_yes_payout=None,
                        proposed_no_payout=None,
                        proposal_unverified=False,
                    )
            else:
                prop_ctf = _parse_strict_decimal(ctf.get("proposed_price"))
                if prop_ctf is not None and Decimal("0") <= prop_ctf <= Decimal("1") and oracle.status == OracleStatus.PROPOSED:
                    oracle = replace(
                        oracle,
                        proposed_yes_payout=prop_ctf,
                        proposed_no_payout=Decimal("1") - prop_ctf,
                        yes_payout=prop_ctf,
                        no_payout=Decimal("1") - prop_ctf,
                        proposal_unverified=False,
                    )

        if rejected:
            continue

        if isinstance(clob, dict) and isinstance(ctf, dict):
            contracts_verified = bool(clob_verified and ctf_verified)
        elif isinstance(ctf, dict):
            contracts_verified = bool(ctf_verified)
        elif isinstance(clob, dict):
            contracts_verified = bool(m.contracts_verified_on_payload and clob_verified)
        else:
            contracts_verified = m.contracts_verified_on_payload

        enriched.append(
            replace(
                m,
                neg_risk=False,
                seconds_delay=0,
                closed=closed,
                accepting_orders=accepting_orders,
                contracts_verified_on_payload=contracts_verified,
                oracle_state=oracle,
                params=params,
            )
        )

    return enriched
