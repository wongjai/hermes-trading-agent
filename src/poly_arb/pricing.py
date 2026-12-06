"""§4.1 Exact Decimal fee-adjusted sizing, sellability, and Full-Branch Discounted NPV Gate."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, ROUND_UP, localcontext

from poly_arb.config import EvaluatedRiskLimits, PricingConfig
from poly_arb.models import BookLevel, FeeSchedule, MarketParamsEpoch, OrderBookSnapshot

MICRO = Decimal("0.000001")
ZERO = Decimal("0")
ONE = Decimal("1")
MAX_MULTI_FILL_FEE_BUFFER = Decimal("0.01")
MIN_MULTI_FILL_FEE_BUFFER = Decimal("100") * MICRO
MIN_MAKER_FILL_SHARES = Decimal("0.05")


class UnknownFeeScheduleError(ValueError):
    """Raised when fees_enabled=True but neither rate nor fallback bps is configured."""


def _validate_fee_schedule(schedule: FeeSchedule) -> None:
    if schedule.fees_enabled and schedule.rate <= ZERO and schedule.fee_rate_bps_fallback <= 0:
        raise UnknownFeeScheduleError("unknown_fee_schedule")


def _decimal_pow(base: Decimal, exponent: Decimal) -> Decimal:
    """Compute base**exponent using pure high-precision Decimal arithmetic."""
    if exponent < ZERO:
        raise ValueError(f"exponent must be non-negative, got {exponent}")
    if exponent == ZERO:
        return ONE
    if base <= ZERO:
        return ZERO
    if exponent == ONE:
        return base
    with localcontext() as ctx:
        ctx.prec = 50
        if exponent == exponent.to_integral_value():
            return base ** int(exponent)
        return (exponent * base.ln()).exp()


def round_down_to_tick(price: Decimal, tick: Decimal) -> Decimal:
    if tick <= ZERO:
        raise ValueError(f"tick must be positive, got {tick}")
    steps = (price / tick).to_integral_value(rounding=ROUND_DOWN)
    return steps * tick


def round_up_to_tick(price: Decimal, tick: Decimal) -> Decimal:
    if tick <= ZERO:
        raise ValueError(f"tick must be positive, got {tick}")
    steps = (price / tick).to_integral_value(rounding=ROUND_CEILING)
    return steps * tick


def compute_buy_fee_shares(gross_shares: Decimal, price: Decimal, schedule: FeeSchedule) -> Decimal:
    """Polymarket CLOB taker buy fee denominated in shares (conservatively rounded UP to 1e-6).

    Verified formula:
      fee_usdc = C * rate * (p * (1 - p))^exponent
      fee_shares = fee_usdc / p
    Fallback when fees_enabled=True without explicit fee_schedule:
      fee_shares = C * (fee_rate_bps_fallback / 10000)
    """
    _validate_fee_schedule(schedule)
    if gross_shares <= ZERO or price <= ZERO or price >= ONE:
        return ZERO
    if not schedule.fees_enabled:
        return ZERO
    if schedule.rate > ZERO:
        with localcontext() as ctx:
            ctx.prec = 50
            pq = price * (ONE - price)
            factor = _decimal_pow(pq, schedule.exponent)
            fee_usdc = gross_shares * schedule.rate * factor
            fee_shares = fee_usdc / price
        return fee_shares.quantize(MICRO, rounding=ROUND_UP)
    if schedule.fee_rate_bps_fallback > 0:
        with localcontext() as ctx:
            ctx.prec = 50
            fee_shares = gross_shares * Decimal(schedule.fee_rate_bps_fallback) / Decimal("10000")
        return fee_shares.quantize(MICRO, rounding=ROUND_UP)
    raise UnknownFeeScheduleError("unknown_fee_schedule")


def compute_sell_fee_usdc(shares: Decimal, price: Decimal, schedule: FeeSchedule) -> Decimal:
    """Polymarket CLOB taker sell fee denominated in USDC (conservatively rounded UP to 1e-6)."""
    _validate_fee_schedule(schedule)
    if shares <= ZERO or price <= ZERO or price >= ONE:
        return ZERO
    if not schedule.fees_enabled:
        return ZERO
    if schedule.rate > ZERO:
        with localcontext() as ctx:
            ctx.prec = 50
            pq = price * (ONE - price)
            factor = _decimal_pow(pq, schedule.exponent)
            fee_usdc = shares * schedule.rate * factor
        return fee_usdc.quantize(MICRO, rounding=ROUND_UP)
    if schedule.fee_rate_bps_fallback > 0:
        with localcontext() as ctx:
            ctx.prec = 50
            fee_usdc = shares * price * Decimal(schedule.fee_rate_bps_fallback) / Decimal("10000")
        return fee_usdc.quantize(MICRO, rounding=ROUND_UP)
    raise UnknownFeeScheduleError("unknown_fee_schedule")


def discount_factor(t_rem_days: Decimal, annual_hurdle_h: Decimal) -> Decimal:
    """D = (1 + h)^(T_rem / 365) in pure high-precision Decimal."""
    if t_rem_days < ZERO:
        raise ValueError(f"t_rem_days must be non-negative, got {t_rem_days}")
    if annual_hurdle_h < ZERO:
        raise ValueError(f"annual_hurdle_h must be non-negative, got {annual_hurdle_h}")
    if t_rem_days == ZERO or annual_hurdle_h == ZERO:
        return ONE.quantize(Decimal("0.000000000001"))
    with localcontext() as ctx:
        ctx.prec = 50
        val = ((t_rem_days / Decimal("365")) * (ONE + annual_hurdle_h).ln()).exp()
    return val.quantize(Decimal("0.000000000001"))


def compute_min_edge(
    *,
    t_rem_days: Decimal,
    p_m: Decimal,
    p_miss: Decimal,
    l_miss_usdc: Decimal,
    annual_hurdle_h: Decimal = Decimal("0.25"),
    edge_abs_floor: Decimal = Decimal("0.020"),
) -> Decimal:
    """§4.1 exact MinEdge(T_rem, p_miss, l_miss):

    MinEdge = max(e_abs, 1 - (1 - p_m)/D + (p_miss / (1 - p_miss)) * l_miss)
    """
    if not (ZERO <= p_miss < ONE):
        raise ValueError(f"p_miss must lie in [0, 1), got {p_miss}")
    if not (ZERO <= p_m < ONE):
        raise ValueError(f"p_m must lie in [0, 1), got {p_m}")
    if l_miss_usdc < ZERO:
        raise ValueError(f"l_miss_usdc must be non-negative, got {l_miss_usdc}")

    d = discount_factor(t_rem_days, annual_hurdle_h)
    odds_penalty = (p_miss / (ONE - p_miss)) * l_miss_usdc
    theoretical = ONE - (ONE - p_m) / d + odds_penalty
    return max(edge_abs_floor, theoretical)


def compute_unit_npv(
    *,
    c_max: Decimal,
    t_rem_days: Decimal,
    p_m: Decimal,
    p_miss: Decimal,
    l_miss_usdc: Decimal,
    annual_hurdle_h: Decimal = Decimal("0.25"),
) -> Decimal:
    """§4.1 Full-Branch Discounted Unit NPV:

    NPV_unit = (1 - p_miss) * ((1 - p_m) / D - c_max) - p_miss * l_miss
    """
    d = discount_factor(t_rem_days, annual_hurdle_h)
    return (ONE - p_miss) * ((ONE - p_m) / d - c_max) - p_miss * l_miss_usdc


@dataclass(frozen=True)
class LegFillQuote:
    gross_shares: Decimal
    net_shares: Decimal
    fee_shares: Decimal
    worst_limit_price: Decimal
    vwap_price: Decimal
    total_cost_usdc: Decimal
    max_signed_cost_usdc: Decimal
    best_bid_price: Decimal | None
    unwind_floor_price: Decimal


def _is_level_stable(lvl: BookLevel, now_ts_ms: int | None, min_stability_ms: int) -> bool:
    if min_stability_ms <= 0:
        return True
    if now_ts_ms is None or now_ts_ms <= 0 or lvl.first_seen_ts_ms <= 0:
        return False
    return (now_ts_ms - lvl.first_seen_ts_ms) >= min_stability_ms


def _first_stable_ask(
    book: OrderBookSnapshot,
    now_ts_ms: int | None,
    min_stability_ms: int,
) -> BookLevel | None:
    for lvl in book.asks:
        if lvl.price <= ZERO or lvl.price >= ONE or lvl.size <= ZERO:
            continue
        if not _is_level_stable(lvl, now_ts_ms, min_stability_ms):
            continue
        return lvl
    return None


def _conservative_buy_fee_upper_bound(
    *,
    target_gross_shares: Decimal,
    fills: list[tuple[Decimal, Decimal]],
    p_lim: Decimal,
    min_tick_size: Decimal,
    schedule: FeeSchedule,
) -> Decimal:
    """Return max(per_level_fee, worst_range_fee over [minimum_tick_size, p_lim]) + buffer.

    A Limit Buy FOK @ p_lim can legally fill at any price in [minimum_tick_size, p_lim].
    For exponent <= 1, fee_shares = C * r * p^(e-1) * (1-p)^e is monotonically decreasing
    and maximized at minimum_tick_size. For exponent > 1, it is unimodal with global peak
    at p* = (e - 1) / (2e - 1), so evaluating {minimum_tick_size, p_lim} and p* (if in range)
    gives the exact analytic supremum, plus a dynamic multi-maker fill ceiling buffer
    min(0.01, max(100*MICRO, ceil(C / 0.05) * MICRO)).
    """
    _validate_fee_schedule(schedule)
    if not schedule.fees_enabled or target_gross_shares <= ZERO:
        return ZERO

    per_level_fee = sum(
        (compute_buy_fee_shares(take_qty, fill_price, schedule) for fill_price, take_qty in fills),
        ZERO,
    )
    p_lo = min(min_tick_size, p_lim)
    p_hi = max(min_tick_size, p_lim)
    candidates = [p_lo, p_hi]
    if schedule.rate > ZERO and schedule.exponent > ONE:
        with localcontext() as ctx:
            ctx.prec = 50
            p_star = (schedule.exponent - ONE) / (Decimal("2") * schedule.exponent - ONE)
        if p_lo < p_star < p_hi:
            candidates.append(p_star)

    worst_range_fee = max(
        compute_buy_fee_shares(target_gross_shares, p_cand, schedule)
        for p_cand in candidates
    )
    fill_count_buffer = (target_gross_shares / MIN_MAKER_FILL_SHARES).to_integral_value(rounding=ROUND_CEILING) * MICRO
    fee_buffer = min(MAX_MULTI_FILL_FEE_BUFFER, max(MIN_MULTI_FILL_FEE_BUFFER, fill_count_buffer))
    return max(per_level_fee, worst_range_fee) + fee_buffer


def sweep_asks_for_gross_shares(
    *,
    asks: tuple[BookLevel, ...],
    bids: tuple[BookLevel, ...],
    target_gross_shares: Decimal,
    params: MarketParamsEpoch,
    unwind_haircut_frac: Decimal,
    now_ts_ms: int,
    min_stability_ms: int = 0,
    deducted_shares: Decimal = ZERO,
) -> LegFillQuote | None:
    """Simulate a FOK limit buy sweeping stable ask levels, deducting shared-token depth."""
    _validate_fee_schedule(params.fee_schedule)
    if target_gross_shares <= ZERO:
        return None
    if min_stability_ms > 0 and (now_ts_ms is None or now_ts_ms <= 0):
        return None

    remaining = target_gross_shares
    skip_shares = max(ZERO, deducted_shares)
    total_cost = ZERO
    worst_price = ZERO
    fills: list[tuple[Decimal, Decimal]] = []

    for lvl in asks:
        if lvl.price <= ZERO or lvl.price >= ONE or lvl.size <= ZERO:
            continue
        if not _is_level_stable(lvl, now_ts_ms, min_stability_ms):
            continue
        avail = lvl.size
        if skip_shares > ZERO:
            used_skip = min(avail, skip_shares)
            avail -= used_skip
            skip_shares -= used_skip
        if avail <= ZERO:
            continue

        take = min(avail, remaining)
        total_cost += take * lvl.price
        worst_price = lvl.price
        fills.append((lvl.price, take))
        remaining -= take
        if remaining <= ZERO:
            break

    if remaining > ZERO or worst_price <= ZERO or not fills:
        return None

    # Worst signed FOK limit price aligned to live tick
    p_lim = min(ONE - params.minimum_tick_size, round_up_to_tick(worst_price, params.minimum_tick_size))
    if p_lim <= ZERO or worst_price > p_lim:
        return None

    fee_shares = _conservative_buy_fee_upper_bound(
        target_gross_shares=target_gross_shares,
        fills=fills,
        p_lim=p_lim,
        min_tick_size=params.minimum_tick_size,
        schedule=params.fee_schedule,
    )
    net_shares = target_gross_shares - fee_shares
    if net_shares <= ZERO:
        return None

    best_bid = next(
        (
            b.price
            for b in bids
            if b.price > ZERO and b.size > ZERO and _is_level_stable(b, now_ts_ms, min_stability_ms)
        ),
        None,
    )
    if best_bid is not None:
        unwind_floor = round_down_to_tick(best_bid * (ONE - unwind_haircut_frac), params.minimum_tick_size)
    else:
        unwind_floor = ZERO

    return LegFillQuote(
        gross_shares=target_gross_shares,
        net_shares=net_shares,
        fee_shares=fee_shares,
        worst_limit_price=p_lim,
        vwap_price=total_cost / target_gross_shares,
        total_cost_usdc=total_cost,
        max_signed_cost_usdc=target_gross_shares * p_lim,
        best_bid_price=best_bid,
        unwind_floor_price=unwind_floor,
    )


def available_stable_ask_depth(
    book: OrderBookSnapshot,
    *,
    now_ts_ms: int,
    min_stability_ms: int = 0,
    max_price: Decimal = Decimal("0.99"),
    deducted_shares: Decimal = ZERO,
) -> tuple[Decimal, Decimal]:
    """Return (total_shares, total_notional_usdc) on stable asks up to max_price."""
    if min_stability_ms > 0 and (now_ts_ms is None or now_ts_ms <= 0):
        return ZERO, ZERO
    skip = max(ZERO, deducted_shares)
    shares = ZERO
    notional = ZERO
    for lvl in book.asks:
        if lvl.price <= ZERO or lvl.price > max_price or lvl.size <= ZERO:
            continue
        if not _is_level_stable(lvl, now_ts_ms, min_stability_ms):
            continue
        avail = lvl.size
        if skip > ZERO:
            used = min(avail, skip)
            avail -= used
            skip -= used
        if avail <= ZERO:
            continue
        shares += avail
        notional += avail * lvl.price
    return shares, notional


def sweep_bids_for_unwind(
    bids: tuple[BookLevel, ...],
    *,
    required_shares: Decimal,
    params: MarketParamsEpoch,
    now_ts_ms: int,
    min_stability_ms: int,
    unwind_haircut_frac: Decimal,
    min_notional_usdc: Decimal = Decimal("1.05"),
) -> tuple[bool, Decimal, Decimal]:
    """Sweep stable Bid levels for unwind sellability.

    Returns (sellable, net_proceeds_usdc, worst_bid_price).
    Only consumes Bids satisfying first_seen_ts_ms > 0 and (now_ts_ms - first_seen_ts_ms) >= min_stability_ms.
    """
    _validate_fee_schedule(params.fee_schedule)
    if required_shares <= ZERO:
        return False, ZERO, ZERO
    if min_stability_ms > 0 and (now_ts_ms is None or now_ts_ms <= 0):
        return False, ZERO, ZERO

    remaining = required_shares
    total_net_proceeds = ZERO
    worst_bid_price = ZERO

    for lvl in sorted(bids, key=lambda b: b.price, reverse=True):
        if lvl.price <= ZERO or lvl.price >= ONE or lvl.size <= ZERO:
            continue
        if not _is_level_stable(lvl, now_ts_ms, min_stability_ms):
            continue
        floored_price = round_down_to_tick(lvl.price * (ONE - unwind_haircut_frac), params.minimum_tick_size)
        if floored_price <= ZERO:
            break

        take = min(lvl.size, remaining)
        sell_fee = compute_sell_fee_usdc(take, floored_price, params.fee_schedule)
        level_proceeds = take * floored_price - sell_fee
        if level_proceeds <= ZERO:
            continue
        total_net_proceeds += level_proceeds
        worst_bid_price = floored_price
        remaining -= take
        if remaining <= ZERO:
            break

    if remaining > ZERO or worst_bid_price <= ZERO:
        return False, ZERO, ZERO

    signed_sell_notional = required_shares * worst_bid_price
    sellable = (
        (required_shares >= params.minimum_order_size)
        and (total_net_proceeds >= min_notional_usdc)
        and (signed_sell_notional >= min_notional_usdc)
    )
    return sellable, total_net_proceeds, worst_bid_price


def gross_shares_for_net_target(
    net_target: Decimal,
    price: Decimal,
    schedule: FeeSchedule,
    min_tick_size: Decimal | None = None,
) -> Decimal:
    """Invert share-fee deduction to compute gross buy shares yielding >= net_target net shares."""
    _validate_fee_schedule(schedule)
    if not schedule.fees_enabled:
        return net_target
    # Iterative refinement (exact in <= 6 steps)
    gross = net_target
    for _ in range(6):
        if min_tick_size is not None:
            fee = _conservative_buy_fee_upper_bound(
                target_gross_shares=gross,
                fills=[(price, gross)],
                p_lim=price,
                min_tick_size=min_tick_size,
                schedule=schedule,
            )
        else:
            fee = compute_buy_fee_shares(gross, price, schedule)
        deficit = net_target - (gross - fee)
        if deficit <= ZERO:
            break
        gross = (gross + deficit).quantize(MICRO, rounding=ROUND_UP)
    return gross


def _is_unwind_sellable(
    quote: LegFillQuote,
    bids: tuple[BookLevel, ...],
    params: MarketParamsEpoch,
    pricing_cfg: PricingConfig,
    risk_limits: EvaluatedRiskLimits,
    now_ts_ms: int,
) -> bool:
    if quote.net_shares < params.minimum_order_size:
        return False
    sellable, net_proceeds, _ = sweep_bids_for_unwind(
        bids,
        required_shares=quote.net_shares,
        params=params,
        now_ts_ms=now_ts_ms,
        min_stability_ms=pricing_cfg.level_stability_ms,
        unwind_haircut_frac=pricing_cfg.unwind_bid_haircut_frac,
        min_notional_usdc=pricing_cfg.min_notional_usdc,
    )
    if not sellable:
        return False
    expected_unwind_loss = quote.max_signed_cost_usdc - net_proceeds
    return expected_unwind_loss <= risk_limits.max_unwind_realized_loss_usdc


def compute_market_reference_edge(
    book_leg1: OrderBookSnapshot,
    book_leg2: OrderBookSnapshot,
    params_leg1: MarketParamsEpoch,
    params_leg2: MarketParamsEpoch,
    pricing_cfg: PricingConfig,
    now_ts_ms: int,
    ref_shares: Decimal = Decimal("10"),
) -> tuple[Decimal, Decimal]:
    """Compute (unit_edge, min_side_depth_usdc) strictly from market books for SUSPECT_HOLD.

    Independent of account free cash, portfolio caps, and shared-token deductions.
    """
    _validate_fee_schedule(params_leg1.fee_schedule)
    _validate_fee_schedule(params_leg2.fee_schedule)

    if ref_shares <= ZERO:
        return ZERO, ZERO

    best_ask1 = _first_stable_ask(book_leg1, now_ts_ms, pricing_cfg.level_stability_ms)
    best_ask2 = _first_stable_ask(book_leg2, now_ts_ms, pricing_cfg.level_stability_ms)
    if best_ask1 is None or best_ask2 is None:
        return ZERO, ZERO

    # Only count stable ask levels that can actually contribute to an arb against the opposite best ask.
    max_arb_price_1 = max(
        ZERO,
        min(ONE - params_leg1.minimum_tick_size, ONE - best_ask2.price - pricing_cfg.edge_abs_floor_usdc),
    )
    max_arb_price_2 = max(
        ZERO,
        min(ONE - params_leg2.minimum_tick_size, ONE - best_ask1.price - pricing_cfg.edge_abs_floor_usdc),
    )

    avail1_sh, avail1_usdc = available_stable_ask_depth(
        book_leg1,
        now_ts_ms=now_ts_ms,
        min_stability_ms=pricing_cfg.level_stability_ms,
        max_price=max_arb_price_1,
    )
    avail2_sh, avail2_usdc = available_stable_ask_depth(
        book_leg2,
        now_ts_ms=now_ts_ms,
        min_stability_ms=pricing_cfg.level_stability_ms,
        max_price=max_arb_price_2,
    )
    min_depth_usdc = min(avail1_usdc, avail2_usdc)
    if avail1_sh <= ZERO or avail2_sh <= ZERO:
        return ZERO, min_depth_usdc

    max_net1 = avail1_sh - _conservative_buy_fee_upper_bound(
        target_gross_shares=avail1_sh,
        fills=[(best_ask1.price, avail1_sh)],
        p_lim=best_ask1.price,
        min_tick_size=params_leg1.minimum_tick_size,
        schedule=params_leg1.fee_schedule,
    )
    max_net2 = avail2_sh - _conservative_buy_fee_upper_bound(
        target_gross_shares=avail2_sh,
        fills=[(best_ask2.price, avail2_sh)],
        p_lim=best_ask2.price,
        min_tick_size=params_leg2.minimum_tick_size,
        schedule=params_leg2.fee_schedule,
    )
    target_net = min(ref_shares, max_net1, max_net2)
    if target_net <= ZERO:
        return ZERO, min_depth_usdc

    g1 = min(
        avail1_sh,
        gross_shares_for_net_target(
            target_net, best_ask1.price, params_leg1.fee_schedule, min_tick_size=params_leg1.minimum_tick_size
        ),
    )
    g2 = min(
        avail2_sh,
        gross_shares_for_net_target(
            target_net, best_ask2.price, params_leg2.fee_schedule, min_tick_size=params_leg2.minimum_tick_size
        ),
    )

    q1 = sweep_asks_for_gross_shares(
        asks=book_leg1.asks,
        bids=book_leg1.bids,
        target_gross_shares=g1,
        params=params_leg1,
        unwind_haircut_frac=pricing_cfg.unwind_bid_haircut_frac,
        now_ts_ms=now_ts_ms,
        min_stability_ms=pricing_cfg.level_stability_ms,
    )
    q2 = sweep_asks_for_gross_shares(
        asks=book_leg2.asks,
        bids=book_leg2.bids,
        target_gross_shares=g2,
        params=params_leg2,
        unwind_haircut_frac=pricing_cfg.unwind_bid_haircut_frac,
        now_ts_ms=now_ts_ms,
        min_stability_ms=pricing_cfg.level_stability_ms,
    )
    if q1 is None or q2 is None:
        return ZERO, min_depth_usdc

    q_hedged = min(q1.net_shares, q2.net_shares)
    if q_hedged <= ZERO:
        return ZERO, min_depth_usdc

    c_max_total = q1.max_signed_cost_usdc + q2.max_signed_cost_usdc + pricing_cfg.gas_estimate_usdc
    c_max_unit = c_max_total / q_hedged
    return ONE - c_max_unit, min_depth_usdc


@dataclass(frozen=True)
class EvaluatedOpportunity:
    accepted: bool
    reject_reason: str
    first_leg: int  # 1 = NO(A) first, 2 = YES(B) first
    q_hedged: Decimal
    leg1_quote: LegFillQuote | None
    leg2_quote: LegFillQuote | None
    c_max_total_usdc: Decimal
    c_max_unit: Decimal
    unit_edge: Decimal
    min_edge_required: Decimal
    unit_npv: Decimal
    expected_total_dollar_npv: Decimal
    t_rem_days: Decimal
    min_side_depth_usdc: Decimal


def _cumulative_ask_net_breakpoints(
    asks: tuple[BookLevel, ...],
    params: MarketParamsEpoch,
    now_ts_ms: int,
    min_stability_ms: int,
    deducted_shares: Decimal,
) -> list[Decimal]:
    """Return cumulative net-share breakpoints across stable ask levels (quantized down to 0.01)."""
    skip = max(ZERO, deducted_shares)
    cum_gross = ZERO
    fills: list[tuple[Decimal, Decimal]] = []
    breakpoints: list[Decimal] = []
    max_price = ONE - params.minimum_tick_size
    for lvl in asks:
        if lvl.price <= ZERO or lvl.price > max_price or lvl.size <= ZERO:
            continue
        if not _is_level_stable(lvl, now_ts_ms, min_stability_ms):
            continue
        avail = lvl.size
        if skip > ZERO:
            used = min(avail, skip)
            avail -= used
            skip -= used
        if avail <= ZERO:
            continue
        cum_gross += avail
        fills.append((lvl.price, avail))
        p_lim = min(max_price, round_up_to_tick(lvl.price, params.minimum_tick_size))
        if p_lim <= ZERO or lvl.price > p_lim:
            continue
        fee = _conservative_buy_fee_upper_bound(
            target_gross_shares=cum_gross,
            fills=fills,
            p_lim=p_lim,
            min_tick_size=params.minimum_tick_size,
            schedule=params.fee_schedule,
        )
        net_sh = (cum_gross - fee).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if net_sh > ZERO:
            breakpoints.append(net_sh)
    return breakpoints


def evaluate_ladder_opportunity(
    *,
    book_leg1: OrderBookSnapshot,  # NO(A)
    book_leg2: OrderBookSnapshot,  # YES(B)
    params_leg1: MarketParamsEpoch,
    params_leg2: MarketParamsEpoch,
    t_rem_days: Decimal,
    p_m: Decimal,
    p_miss: Decimal,
    l_miss_usdc: Decimal,
    pricing_cfg: PricingConfig,
    risk_limits: EvaluatedRiskLimits,
    remaining_pair_cap_usdc: Decimal,
    remaining_cluster_cap_usdc: Decimal,
    remaining_deploy_cap_usdc: Decimal,
    now_ts_ms: int,
    size_multiplier: Decimal = ONE,
    deducted_leg1_shares: Decimal = ZERO,
    deducted_leg2_shares: Decimal = ZERO,
    require_unwind_sellable: bool = True,
) -> EvaluatedOpportunity:
    """Evaluate a Type-A ladder pair against every §4.1 and §5.1 hard constraint.

    Checks:
      1. Stable ask liquidity on both legs (>= level_stability_ms, deducting shared-token depth).
      2. Capital caps: intent cap, single-leg hard cap, pair cap, cluster cap, deploy cap, cooldown multiplier.
      3. Both-side minimum order size AND $1.05 minimum notional on buy AND fee-adjusted net share sellability.
      4. Full-Branch Discounted NPV > 0 and unit edge >= MinEdge(T_rem, p_miss, l_miss).
      5. Selects leg ordering (1->2 vs 2->1) maximizing expected total dollar NPV subject to
         C_{first_leg,max} <= max_single_leg_cost_usdc.
    """
    min_edge_req = compute_min_edge(
        t_rem_days=t_rem_days,
        p_m=p_m,
        p_miss=p_miss,
        l_miss_usdc=l_miss_usdc,
        annual_hurdle_h=pricing_cfg.annual_hurdle_h,
        edge_abs_floor=pricing_cfg.edge_abs_floor_usdc,
    )

    def _reject(reason: str, depth_usdc: Decimal = ZERO, c_unit: Decimal = ONE) -> EvaluatedOpportunity:
        return EvaluatedOpportunity(
            accepted=False,
            reject_reason=reason,
            first_leg=1,
            q_hedged=ZERO,
            leg1_quote=None,
            leg2_quote=None,
            c_max_total_usdc=ZERO,
            c_max_unit=c_unit,
            unit_edge=ONE - c_unit,
            min_edge_required=min_edge_req,
            unit_npv=Decimal("-1"),
            expected_total_dollar_npv=ZERO,
            t_rem_days=t_rem_days,
            min_side_depth_usdc=depth_usdc,
        )

    try:
        _validate_fee_schedule(params_leg1.fee_schedule)
        _validate_fee_schedule(params_leg2.fee_schedule)
    except UnknownFeeScheduleError:
        return _reject("unknown_fee_schedule", ZERO)

    if pricing_cfg.level_stability_ms > 0 and (now_ts_ms is None or now_ts_ms <= 0):
        return _reject("missing_now_ts_ms", ZERO)

    avail1_sh, avail1_usdc = available_stable_ask_depth(
        book_leg1,
        now_ts_ms=now_ts_ms,
        min_stability_ms=pricing_cfg.level_stability_ms,
        max_price=ONE - params_leg1.minimum_tick_size,
        deducted_shares=deducted_leg1_shares,
    )
    avail2_sh, avail2_usdc = available_stable_ask_depth(
        book_leg2,
        now_ts_ms=now_ts_ms,
        min_stability_ms=pricing_cfg.level_stability_ms,
        max_price=ONE - params_leg2.minimum_tick_size,
        deducted_shares=deducted_leg2_shares,
    )
    min_depth_usdc = min(avail1_usdc, avail2_usdc)
    if avail1_sh <= ZERO or avail2_sh <= ZERO:
        return _reject("insufficient_stable_depth", min_depth_usdc)

    effective_intent_cap = min(
        risk_limits.max_intent_cost_usdc * size_multiplier,
        remaining_pair_cap_usdc,
        remaining_cluster_cap_usdc,
        remaining_deploy_cap_usdc,
    )
    if effective_intent_cap <= pricing_cfg.min_notional_usdc * Decimal("2"):
        return _reject("capital_cap_exhausted", min_depth_usdc)

    best_ask1 = _first_stable_ask(book_leg1, now_ts_ms, pricing_cfg.level_stability_ms)
    best_ask2 = _first_stable_ask(book_leg2, now_ts_ms, pricing_cfg.level_stability_ms)
    if best_ask1 is None or best_ask2 is None:
        return _reject("empty_ask_book", min_depth_usdc)

    # Quick top-of-book sanity bound for upper share search
    top_sum = best_ask1.price + best_ask2.price
    if top_sum <= ZERO or top_sum >= ONE:
        return _reject("no_positive_gross_spread", min_depth_usdc, top_sum)

    # Pre-deduct conservative buy share fees when sizing q_hi on shallow books (R2-M4)
    full_q1 = sweep_asks_for_gross_shares(
        asks=book_leg1.asks,
        bids=book_leg1.bids,
        target_gross_shares=avail1_sh,
        params=params_leg1,
        unwind_haircut_frac=pricing_cfg.unwind_bid_haircut_frac,
        now_ts_ms=now_ts_ms,
        min_stability_ms=pricing_cfg.level_stability_ms,
        deducted_shares=deducted_leg1_shares,
    )
    full_q2 = sweep_asks_for_gross_shares(
        asks=book_leg2.asks,
        bids=book_leg2.bids,
        target_gross_shares=avail2_sh,
        params=params_leg2,
        unwind_haircut_frac=pricing_cfg.unwind_bid_haircut_frac,
        now_ts_ms=now_ts_ms,
        min_stability_ms=pricing_cfg.level_stability_ms,
        deducted_shares=deducted_leg2_shares,
    )
    if full_q1 is None or full_q2 is None:
        return _reject("insufficient_stable_depth", min_depth_usdc)
    max_net_avail_1 = full_q1.net_shares
    max_net_avail_2 = full_q2.net_shares

    # Determine candidate hedged share grid from minimum valid size up to cap/net-depth/single-leg bound
    max_affordable_shares = min(
        (effective_intent_cap - pricing_cfg.gas_estimate_usdc) / top_sum,
        risk_limits.max_single_leg_cost_usdc / best_ask1.price,
        risk_limits.max_single_leg_cost_usdc / best_ask2.price,
    )
    max_candidate_q = min(max_net_avail_1, max_net_avail_2, max_affordable_shares)
    min_net_q = max(params_leg1.minimum_order_size, params_leg2.minimum_order_size)
    if max_candidate_q < min_net_q:
        return _reject("below_min_order_size_or_cap", min_depth_usdc, top_sum)

    # Search discrete candidate sizes (largest affordable down to min_net_q) to maximize dollar NPV
    # while respecting single-leg hard cap & exact multi-level book sweep.
    q_hi = max_candidate_q.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    q_lo = min_net_q.quantize(Decimal("0.01"), rounding=ROUND_UP)
    if q_hi < q_lo:
        return _reject("below_min_order_size", min_depth_usdc, top_sum)

    candidates: list[Decimal] = [q_hi]
    if require_unwind_sellable:
        stable_bid_sh1 = sum(
            (
                b.size
                for b in book_leg1.bids
                if b.price > ZERO
                and b.price < ONE
                and b.size > ZERO
                and _is_level_stable(b, now_ts_ms, pricing_cfg.level_stability_ms)
                and round_down_to_tick(b.price * (ONE - pricing_cfg.unwind_bid_haircut_frac), params_leg1.minimum_tick_size) > ZERO
            ),
            ZERO,
        )
        stable_bid_sh2 = sum(
            (
                b.size
                for b in book_leg2.bids
                if b.price > ZERO
                and b.price < ONE
                and b.size > ZERO
                and _is_level_stable(b, now_ts_ms, pricing_cfg.level_stability_ms)
                and round_down_to_tick(b.price * (ONE - pricing_cfg.unwind_bid_haircut_frac), params_leg2.minimum_tick_size) > ZERO
            ),
            ZERO,
        )
        bid_bound = min(stable_bid_sh1, stable_bid_sh2).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if q_lo <= bid_bound < q_hi and bid_bound not in candidates:
            candidates.append(bid_bound)
    for frac in (Decimal("0.75"), Decimal("0.50"), Decimal("0.35"), Decimal("0.20")):
        q_try = (q_hi * frac).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if q_lo <= q_try < q_hi and q_try not in candidates:
            candidates.append(q_try)

    # Include cumulative stable ask-level breakpoints from both legs (catches shallow profitable levels)
    for leg_asks, leg_params, leg_deducted in (
        (book_leg1.asks, params_leg1, deducted_leg1_shares),
        (book_leg2.asks, params_leg2, deducted_leg2_shares),
    ):
        for bp in _cumulative_ask_net_breakpoints(
            leg_asks,
            leg_params,
            now_ts_ms,
            pricing_cfg.level_stability_ms,
            leg_deducted,
        ):
            if q_lo <= bp <= q_hi and bp not in candidates:
                candidates.append(bp)

    # Include minimum buy-notional share thresholds on both legs (clamped to [q_lo, q_hi])
    for best_ask_p in (best_ask1.price, best_ask2.price):
        if best_ask_p > ZERO:
            raw_min_sh = pricing_cfg.min_notional_usdc / best_ask_p
            for q_thresh in (
                raw_min_sh.quantize(Decimal("0.01"), rounding=ROUND_UP),
                raw_min_sh.to_integral_value(rounding=ROUND_CEILING),
            ):
                clamped = min(q_hi, max(q_lo, q_thresh))
                if clamped not in candidates:
                    candidates.append(clamped)

    if q_lo not in candidates:
        candidates.append(q_lo)
    candidates = sorted(set(candidates), reverse=True)

    best_eval: EvaluatedOpportunity | None = None
    last_reason = "negative_npv"
    last_c_unit = top_sum

    for q_target_net in candidates:
        g1 = gross_shares_for_net_target(
            q_target_net,
            best_ask1.price,
            params_leg1.fee_schedule,
            min_tick_size=params_leg1.minimum_tick_size,
        )
        g2 = gross_shares_for_net_target(
            q_target_net,
            best_ask2.price,
            params_leg2.fee_schedule,
            min_tick_size=params_leg2.minimum_tick_size,
        )
        g1 = min(avail1_sh, max(g1, params_leg1.minimum_order_size).quantize(Decimal("0.01"), rounding=ROUND_UP))
        g2 = min(avail2_sh, max(g2, params_leg2.minimum_order_size).quantize(Decimal("0.01"), rounding=ROUND_UP))

        q1 = sweep_asks_for_gross_shares(
            asks=book_leg1.asks,
            bids=book_leg1.bids,
            target_gross_shares=g1,
            params=params_leg1,
            unwind_haircut_frac=pricing_cfg.unwind_bid_haircut_frac,
            now_ts_ms=now_ts_ms,
            min_stability_ms=pricing_cfg.level_stability_ms,
            deducted_shares=deducted_leg1_shares,
        )
        q2 = sweep_asks_for_gross_shares(
            asks=book_leg2.asks,
            bids=book_leg2.bids,
            target_gross_shares=g2,
            params=params_leg2,
            unwind_haircut_frac=pricing_cfg.unwind_bid_haircut_frac,
            now_ts_ms=now_ts_ms,
            min_stability_ms=pricing_cfg.level_stability_ms,
            deducted_shares=deducted_leg2_shares,
        )
        if q1 is None or q2 is None:
            last_reason = "sweep_depth_insufficient"
            continue

        # §4.1 buy notional >= $1.05 & gross >= min_order_size
        if q1.max_signed_cost_usdc < pricing_cfg.min_notional_usdc or q2.max_signed_cost_usdc < pricing_cfg.min_notional_usdc:
            last_reason = "below_min_buy_notional"
            continue

        # §4.1 fee-adjusted net shares must STILL satisfy minimum sellable order size
        if q1.net_shares < params_leg1.minimum_order_size or q2.net_shares < params_leg2.minimum_order_size:
            last_reason = "net_shares_below_min_sell_size"
            continue

        # §4.1 / §4.2 symmetric single-leg hard cap & unwind sellability on BOTH legs (either can be held_leg)
        if (
            q1.max_signed_cost_usdc > risk_limits.max_single_leg_cost_usdc
            or q2.max_signed_cost_usdc > risk_limits.max_single_leg_cost_usdc
        ):
            last_reason = "exceeds_max_single_leg_cost"
            continue

        if require_unwind_sellable:
            if (
                not _is_unwind_sellable(q1, book_leg1.bids, params_leg1, pricing_cfg, risk_limits, now_ts_ms)
                or not _is_unwind_sellable(q2, book_leg2.bids, params_leg2, pricing_cfg, risk_limits, now_ts_ms)
            ):
                last_reason = "unsellable_unwind_leg"
                continue

        q_hedged = min(q1.net_shares, q2.net_shares)
        c_max_total = q1.max_signed_cost_usdc + q2.max_signed_cost_usdc + pricing_cfg.gas_estimate_usdc
        if c_max_total > effective_intent_cap:
            last_reason = "exceeds_intent_or_portfolio_cap"
            continue

        c_max_unit = c_max_total / q_hedged
        last_c_unit = c_max_unit
        unit_edge = ONE - c_max_unit
        unit_npv = compute_unit_npv(
            c_max=c_max_unit,
            t_rem_days=t_rem_days,
            p_m=p_m,
            p_miss=p_miss,
            l_miss_usdc=l_miss_usdc,
            annual_hurdle_h=pricing_cfg.annual_hurdle_h,
        )
        if unit_npv <= ZERO or unit_edge < min_edge_req:
            last_reason = "below_min_edge_or_negative_npv"
            continue

        # Evaluate both leg orderings (1 -> 2) and (2 -> 1) maximizing expected total dollar NPV
        order_candidates: list[tuple[int, Decimal]] = []
        for first_leg in (1, 2):
            exp_dollar_npv = q_hedged * unit_npv
            order_candidates.append((first_leg, exp_dollar_npv))

        if not order_candidates:
            last_reason = "exceeds_max_single_leg_cost_or_unsellable"
            continue

        # Sort by highest dollar NPV, tie-breaking by lower first-leg worst cost (safer exposure)
        order_candidates.sort(
            key=lambda item: (
                item[1],
                -(q1.max_signed_cost_usdc if item[0] == 1 else q2.max_signed_cost_usdc),
            ),
            reverse=True,
        )
        chosen_first, chosen_npv = order_candidates[0]
        ev = EvaluatedOpportunity(
            accepted=True,
            reject_reason="",
            first_leg=chosen_first,
            q_hedged=q_hedged,
            leg1_quote=q1,
            leg2_quote=q2,
            c_max_total_usdc=c_max_total,
            c_max_unit=c_max_unit,
            unit_edge=unit_edge,
            min_edge_required=min_edge_req,
            unit_npv=unit_npv,
            expected_total_dollar_npv=chosen_npv,
            t_rem_days=t_rem_days,
            min_side_depth_usdc=min_depth_usdc,
        )
        if best_eval is None or ev.expected_total_dollar_npv > best_eval.expected_total_dollar_npv:
            best_eval = ev

    if best_eval is not None:
        return best_eval
    return _reject(last_reason, min_depth_usdc, last_c_unit)


def compute_conservative_nav(
    *,
    free_unreserved_usdc: Decimal,
    reserved_unspent_usdc: Decimal,
    hedged_confirmed_pv: Decimal,
    pending_settle_floor_value: Decimal,
    unhedged_conservative_bid: Decimal,
) -> Decimal:
    """§5.1 non-double-counted conservative NAV_c equation."""
    return (
        free_unreserved_usdc
        + reserved_unspent_usdc
        + hedged_confirmed_pv
        + pending_settle_floor_value
        + unhedged_conservative_bid
    )


def compute_breakeven_capital_usdc(
    *,
    monthly_infra_cost_usdc: Decimal,
    avg_utilization: Decimal,
    realized_deployed_apy: Decimal,
) -> Decimal:
    """§7.2 B_breakeven = (12 * F_infra) / (u_bar * r_dep)."""
    denom = avg_utilization * realized_deployed_apy
    if denom <= ZERO:
        raise ValueError("avg_utilization * realized_deployed_apy must be positive")
    return (Decimal("12") * monthly_infra_cost_usdc) / denom
