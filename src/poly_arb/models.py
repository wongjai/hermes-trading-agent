"""Core domain models for Polymarket Type-A logical ladder arbitrage (§1.1, §3.2, §4.1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum


def parse_utc_datetime(ts: str) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not ts:
        return None
    s = ts.strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def canonical_utc_iso(ts: str) -> str:
    """Normalize an ISO-8601 timestamp to canonical `YYYY-MM-DDTHH:MM:SSZ` UTC format."""
    if not ts or not ts.strip():
        return ""
    dt = parse_utc_datetime(ts)
    if dt is None:
        return ts.strip()
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class OracleStatus(str, Enum):
    UNRESOLVED = "UNRESOLVED"
    PROPOSED = "PROPOSED"
    DISPUTED = "DISPUTED"
    RESOLVED = "RESOLVED"


class Comparator(str, Enum):
    GE = ">="
    GT = ">"
    LE = "<="
    LT = "<"


class WindowStartMode(str, Enum):
    FIXED = "FIXED"
    MARKET_CREATION = "MARKET_CREATION"


@dataclass(frozen=True)
class MarketUID:
    """§1.1 canonical market identity tuple."""

    chain_id: int
    collateral_address: str
    ctf_address: str
    exchange_address: str
    condition_id: str
    yes_token_id: str
    no_token_id: str

    def as_tuple(self) -> tuple[int, str, str, str, str, str, str]:
        return (
            self.chain_id,
            self.collateral_address.lower(),
            self.ctf_address.lower(),
            self.exchange_address.lower(),
            self.condition_id.lower(),
            self.yes_token_id,
            self.no_token_id,
        )


@dataclass(frozen=True)
class ClusterKey:
    """§1.1 independent cluster key: (normalized_series_slug, resolution_end_utc)."""

    normalized_series_slug: str
    resolution_end_utc: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "normalized_series_slug", self.normalized_series_slug.strip().lower())
        object.__setattr__(self, "resolution_end_utc", canonical_utc_iso(self.resolution_end_utc))

    def as_str(self) -> str:
        return f"{self.normalized_series_slug}|{self.resolution_end_utc}"


@dataclass(frozen=True)
class FeeSchedule:
    """Polymarket CLOB taker fee parameters (verified against live Gamma feeSchedule)."""

    fees_enabled: bool = False
    rate: Decimal = Decimal("0")
    exponent: Decimal = Decimal("1")
    taker_only: bool = True
    fee_rate_bps_fallback: int = 0


@dataclass(frozen=True)
class MarketParamsEpoch:
    """§3.2 Layer 2: hot-updatable trading parameters (never trigger quarantine)."""

    minimum_tick_size: Decimal
    minimum_order_size: Decimal
    fee_rate_bps: int
    fee_schedule: FeeSchedule = field(default_factory=FeeSchedule)


@dataclass(frozen=True)
class OracleState:
    """§3.2 Layer 3: oracle resolution lifecycle + ancillary data digest."""

    status: OracleStatus
    ancillary_data_hash: str = ""
    yes_payout: Decimal | None = None
    no_payout: Decimal | None = None
    raw_uma_status: str = ""
    raw_uma_statuses: tuple[str, ...] = ()
    raw_outcome_prices: tuple[str, ...] = ()
    proposed_yes_payout: Decimal | None = None
    proposed_no_payout: Decimal | None = None
    proposal_unverified: bool = False


@dataclass(frozen=True)
class BinaryMarket:
    """Normalized representation of a Polymarket standard binary CTF market."""

    market_id: str
    event_id: str
    event_slug: str
    event_title: str
    series_slug: str
    question: str
    description: str
    end_date_iso: str
    created_at_iso: str
    active: bool
    closed: bool
    accepting_orders: bool
    neg_risk: bool
    augmented_neg_risk: bool
    seconds_delay: int
    uid: MarketUID
    params: MarketParamsEpoch
    oracle_state: OracleState
    resolution_source_field: str = ""
    tags: tuple[str, ...] = ()
    volume_usdc: Decimal = Decimal("0")
    liquidity_usdc: Decimal = Decimal("0")
    start_date_iso: str = ""
    contracts_verified_on_payload: bool = False
    series_is_fallback_event_slug: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "end_date_iso", canonical_utc_iso(self.end_date_iso))
        object.__setattr__(self, "created_at_iso", canonical_utc_iso(self.created_at_iso))
        object.__setattr__(self, "start_date_iso", canonical_utc_iso(self.start_date_iso))

    @property
    def cluster_key(self) -> ClusterKey:
        slug = (self.series_slug.strip() or self.event_slug.strip()).lower()
        return ClusterKey(normalized_series_slug=slug, resolution_end_utc=self.end_date_iso)


@dataclass(frozen=True)
class ParsedTemplate:
    """Deterministic AST extracted by Stage 2 template_verifier.py (§3.1)."""

    oracle_source: str
    oracle_url: str
    symbol_or_metric: str
    price_field: str
    candle_interval: str
    comparator: Comparator
    strike: Decimal
    strike_unit: str
    time_window_label: str
    window_start_mode: WindowStartMode
    edge_clauses: tuple[str, ...]
    question_masked: str
    description_norm: str
    description_masked: str
    window_start_utc: str = ""
    window_end_utc: str = ""
    sentence_kind: str = ""


@dataclass(frozen=True)
class LadderPair:
    """Verified Type-A monotonic implication pair: A => B, trade buys NO(A) + YES(B)."""

    pair_id: str
    cluster_key: ClusterKey
    market_a: BinaryMarket
    market_b: BinaryMarket
    parsed_a: ParsedTemplate
    parsed_b: ParsedTemplate
    rules_hash_a: str
    rules_hash_b: str
    pair_rules_hash: str
    implication_reason: str

    @property
    def leg1_token_id(self) -> str:
        """NO(A) token id."""
        return self.market_a.uid.no_token_id

    @property
    def leg2_token_id(self) -> str:
        """YES(B) token id."""
        return self.market_b.uid.yes_token_id


@dataclass(frozen=True)
class BookLevel:
    """Single price level with stability timestamp (§4.1 >= 300ms filter)."""

    price: Decimal
    size: Decimal
    first_seen_ts_ms: int = 0


@dataclass(frozen=True)
class OrderBookSnapshot:
    """Explicitly sorted L2 orderbook snapshot (bids DESC, asks ASC)."""

    asset_id: str
    bids: tuple[BookLevel, ...]  # sorted descending by price
    asks: tuple[BookLevel, ...]  # sorted ascending by price
    timestamp_ms: int
    book_hash: str = ""
    tick_size: Decimal | None = None
    min_order_size: Decimal | None = None

    @property
    def best_bid(self) -> BookLevel | None:
        return self.bids[0] if self.bids else None

    @property
    def best_ask(self) -> BookLevel | None:
        return self.asks[0] if self.asks else None

    def top_n_signature(self, n: int = 5) -> tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]:
        """Deterministic Top-N signature for §4.1 60s REST checksum verification."""
        b = tuple((str(lvl.price.normalize()), str(lvl.size.normalize())) for lvl in self.bids[:n])
        a = tuple((str(lvl.price.normalize()), str(lvl.size.normalize())) for lvl in self.asks[:n])
        return (b, a)
