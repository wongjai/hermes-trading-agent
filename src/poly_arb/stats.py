"""§1.2 Nine-cell/continuous payout verification & §7.3 exact Clopper–Pearson UCB95."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING


def payout_per_share(a_s: Decimal, b_s: Decimal) -> Decimal:
    """§1.2 continuous payout for holding 1 hedged share of NO(A) + YES(B): 1 - a_s + b_s."""
    if not (Decimal("0") <= a_s <= Decimal("1")) or not (Decimal("0") <= b_s <= Decimal("1")):
        raise ValueError(f"Payouts must lie in [0, 1], got a_s={a_s}, b_s={b_s}")
    return Decimal("1") - a_s + b_s


def is_payout_mismatch(a_s: Decimal, b_s: Decimal) -> bool:
    """True iff a_s > b_s (equivalently payout_per_share(a_s, b_s) < $1.00)."""
    return payout_per_share(a_s, b_s) < Decimal("1")


def _binomial_cdf(k: int, n: int, p: float) -> float:
    """Exact P(Binomial(n, p) <= k) using log-space summation for numerical stability."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    log_p = math.log(p)
    log_q = math.log1p(-p)
    log_n_fact = math.lgamma(n + 1)
    total = 0.0
    for i in range(k + 1):
        log_term = (
            log_n_fact
            - math.lgamma(i + 1)
            - math.lgamma(n - i + 1)
            + i * log_p
            + (n - i) * log_q
        )
        total += math.exp(log_term)
    return min(1.0, max(0.0, total))


def clopper_pearson_ucb(k: int, n: int, confidence: float = 0.95) -> float:
    """Exact one-sided Clopper–Pearson upper confidence bound UCB(k, n, confidence).

    Solves P(Binomial(n, p_u) <= k) = alpha where alpha = 1 - confidence.
    - When k == 0: exact closed form p_u = 1 - alpha^(1/n).
    - When k == n: p_u = 1.0.
    - For 0 < k < n: monotonic bisection on exact binomial CDF to 1e-12 precision.
    """
    if n <= 0:
        raise ValueError(f"Sample size n must be positive, got {n}")
    if k < 0 or k > n:
        raise ValueError(f"k must satisfy 0 <= k <= n, got k={k}, n={n}")
    if not (0.0 < confidence < 1.0):
        raise ValueError(f"confidence must be in (0, 1), got {confidence}")

    alpha = 1.0 - confidence
    if k == n:
        return 1.0
    if k == 0:
        return 1.0 - (alpha ** (1.0 / n))

    lo, hi = k / n, 1.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if _binomial_cdf(k, n, mid) > alpha:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-13:
            break
    return hi


@dataclass(frozen=True)
class Gate0AStatsVerdict:
    n_clusters: int
    k_mismatch_clusters: int
    ucb95: Decimal
    p_m_effective: Decimal
    verdict: str  # "GO" | "NO-GO" | "INCONCLUSIVE"
    reason: str


def evaluate_gate0a_verdict(
    *,
    n_clusters: int,
    k_mismatch_clusters: int,
    min_clusters: int = 50,
    confidence: float = 0.95,
    p_m_floor: Decimal = Decimal("0.005"),
    max_pm_go: Decimal = Decimal("0.025"),
) -> Gate0AStatsVerdict:
    """§7.3 Gate 0A cluster-level statistical verdict."""
    if n_clusters <= 0:
        return Gate0AStatsVerdict(
            n_clusters=0,
            k_mismatch_clusters=0,
            ucb95=Decimal("1"),
            p_m_effective=Decimal("1"),
            verdict="INCONCLUSIVE",
            reason=f"n_clusters=0 < {min_clusters}",
        )

    ucb_exact = Decimal(str(clopper_pearson_ucb(k_mismatch_clusters, n_clusters, confidence)))
    ucb_val = ucb_exact.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
    p_m_exact = max(p_m_floor, ucb_exact)
    p_m_eff = max(p_m_floor, ucb_val)

    if n_clusters < min_clusters:
        return Gate0AStatsVerdict(
            n_clusters=n_clusters,
            k_mismatch_clusters=k_mismatch_clusters,
            ucb95=ucb_val,
            p_m_effective=p_m_eff,
            verdict="INCONCLUSIVE",
            reason=f"n_clusters={n_clusters} < min_independent_clusters={min_clusters}",
        )

    if p_m_exact > max_pm_go:
        return Gate0AStatsVerdict(
            n_clusters=n_clusters,
            k_mismatch_clusters=k_mismatch_clusters,
            ucb95=ucb_val,
            p_m_effective=p_m_eff,
            verdict="NO-GO",
            reason=(
                f"k={k_mismatch_clusters}, n={n_clusters} yields "
                f"p_m={p_m_eff} (exact {p_m_exact:.8f}) > max_pm_go={max_pm_go}"
            ),
        )

    return Gate0AStatsVerdict(
        n_clusters=n_clusters,
        k_mismatch_clusters=k_mismatch_clusters,
        ucb95=ucb_val,
        p_m_effective=p_m_eff,
        verdict="GO",
        reason=f"n_clusters={n_clusters} >= {min_clusters}, k={k_mismatch_clusters}, p_m={p_m_eff}",
    )
