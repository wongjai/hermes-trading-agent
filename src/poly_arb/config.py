"""Configuration loader and §5.1 dynamic risk-limit calculator."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import importlib.resources
from pathlib import Path
from typing import Any

import yaml


def _dec(v: Any) -> Decimal:
    return Decimal(str(v))


@dataclass(frozen=True)
class ChainConfig:
    chain_id: int
    collateral_address: str
    ctf_address: str
    exchange_address: str


@dataclass(frozen=True)
class CapRule:
    hard_cap_usdc: Decimal
    nav_frac: Decimal

    def limit_for(self, nav_c: Decimal) -> Decimal:
        if nav_c <= 0:
            return Decimal("0")
        return min(self.hard_cap_usdc, self.nav_frac * nav_c)


@dataclass(frozen=True)
class RiskLimitsConfig:
    max_in_flight_intents: int
    max_deployed_frac: Decimal
    max_intent_cost: CapRule
    max_single_leg_cost: CapRule
    max_pair_cost: CapRule
    max_cluster_cost: CapRule
    max_rescue_locked_loss: CapRule
    max_unwind_realized_loss: CapRule
    max_quarantine_exit_loss: CapRule
    rolling_24h_loss_halt: CapRule
    peak_drawdown_halt_frac: Decimal

    def evaluate(self, nav_c: Decimal) -> "EvaluatedRiskLimits":
        if nav_c < 0:
            raise ValueError(f"NAV_c must be non-negative, got {nav_c}")
        return EvaluatedRiskLimits(
            nav_c=nav_c,
            max_in_flight_intents=self.max_in_flight_intents,
            max_deployed_usdc=self.max_deployed_frac * nav_c,
            max_intent_cost_usdc=self.max_intent_cost.limit_for(nav_c),
            max_single_leg_cost_usdc=self.max_single_leg_cost.limit_for(nav_c),
            max_pair_cost_usdc=self.max_pair_cost.limit_for(nav_c),
            max_cluster_cost_usdc=self.max_cluster_cost.limit_for(nav_c),
            max_rescue_locked_loss_usdc=self.max_rescue_locked_loss.limit_for(nav_c),
            max_unwind_realized_loss_usdc=self.max_unwind_realized_loss.limit_for(nav_c),
            max_quarantine_exit_loss_usdc=self.max_quarantine_exit_loss.limit_for(nav_c),
            rolling_24h_loss_halt_usdc=self.rolling_24h_loss_halt.limit_for(nav_c),
            peak_drawdown_halt_usdc=self.peak_drawdown_halt_frac * nav_c,
        )


@dataclass(frozen=True)
class EvaluatedRiskLimits:
    nav_c: Decimal
    max_in_flight_intents: int
    max_deployed_usdc: Decimal
    max_intent_cost_usdc: Decimal
    max_single_leg_cost_usdc: Decimal
    max_pair_cost_usdc: Decimal
    max_cluster_cost_usdc: Decimal
    max_rescue_locked_loss_usdc: Decimal
    max_unwind_realized_loss_usdc: Decimal
    max_quarantine_exit_loss_usdc: Decimal
    rolling_24h_loss_halt_usdc: Decimal
    peak_drawdown_halt_usdc: Decimal


@dataclass(frozen=True)
class PricingConfig:
    annual_hurdle_h: Decimal
    edge_abs_floor_usdc: Decimal
    p_m_floor: Decimal
    settle_buffer_days: Decimal
    gas_estimate_usdc: Decimal
    min_notional_usdc: Decimal
    unwind_bid_haircut_frac: Decimal
    level_stability_ms: int
    ws_ping_max_rtt_ms: int
    ws_alive_window_s: int
    rest_checksum_interval_s: int
    rest_checksum_top_n: int
    geoblock_refresh_interval_s: int
    geoblock_stale_halt_s: int


@dataclass(frozen=True)
class SuspectHoldConfig:
    rapid_jump_offset_usdc: Decimal
    rapid_jump_window_s: float
    persistent_offset_usdc: Decimal
    persistent_min_depth_usdc: Decimal
    persistent_duration_s: float
    cooldown_half_cap_s: float
    max_triggers_per_hour: int


@dataclass(frozen=True)
class MissPrior:
    name: str
    p_miss: Decimal
    l_miss_usdc: Decimal


@dataclass(frozen=True)
class Gate0AConfig:
    min_independent_clusters: int
    ucb_confidence: float
    max_pm_go: Decimal
    p_m_floor: Decimal
    freeze_manifest_path: str


@dataclass(frozen=True)
class Gate0BConfig:
    required_duration_days: float
    sim_initial_nav_usdc: Decimal
    min_daily_net_profit_usdc: Decimal
    infra_daily_cost_usdc: Decimal
    latency_extra_ms: int
    prior_grid: dict[str, MissPrior]
    confirm_latency_s: float = 30.0
    rest_order_latency_ms: int = 150
    min_coverage_frac: float = 0.95
    max_gap_s: float = 120.0
    meta_lease_max_age_s: float = 90.0
    day0_max_clock_skew_s: float = 2.0


@dataclass(frozen=True)
class EndpointsConfig:
    gamma_base_url: str
    clob_base_url: str
    clob_ws_market_url: str
    geoblock_url: str
    gamma_page_limit: int
    polygon_rpc_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppConfig:
    blueprint_version: str
    chain: ChainConfig
    risk_limits: RiskLimitsConfig
    pricing: PricingConfig
    suspect_hold: SuspectHoldConfig
    gate0a: Gate0AConfig
    gate0b: Gate0BConfig
    endpoints: EndpointsConfig
    source_path: Path


def _repo_config_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / "risk_limits.yaml"


def _repo_freeze_manifest_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / "parser_freeze.json"


def default_config_path() -> Path:
    repo_cfg = _repo_config_path()
    if repo_cfg.is_file():
        return repo_cfg
    pkg_res = importlib.resources.files("poly_arb").joinpath("risk_limits.yaml")
    pkg_path = Path(str(pkg_res))
    if pkg_path.is_file():
        return pkg_path
    return repo_cfg


def default_freeze_manifest_path() -> Path:
    repo_manifest = _repo_freeze_manifest_path()
    if repo_manifest.is_file():
        return repo_manifest
    pkg_res = importlib.resources.files("poly_arb").joinpath("parser_freeze.json")
    pkg_path = Path(str(pkg_res))
    if pkg_path.is_file():
        return pkg_path
    return repo_manifest


def load_config(path: str | Path | None = None) -> AppConfig:
    if path is not None:
        cfg_path = Path(path)
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    else:
        repo_cfg = _repo_config_path()
        if repo_cfg.is_file():
            cfg_path = repo_cfg
            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        else:
            pkg_res = importlib.resources.files("poly_arb").joinpath("risk_limits.yaml")
            with importlib.resources.as_file(pkg_res) as pkg_path:
                cfg_path = Path(pkg_path)
                raw = yaml.safe_load(pkg_path.read_text(encoding="utf-8"))

    ch = raw["chain"]
    rl = raw["risk_limits"]
    pr = raw["pricing"]
    sh = raw["suspect_hold"]
    g0a = raw["phase0"]["gate0a"]
    g0b = raw["phase0"]["gate0b"]
    ep = raw["endpoints"]

    def _cap(d: dict[str, Any]) -> CapRule:
        return CapRule(hard_cap_usdc=_dec(d["hard_cap_usdc"]), nav_frac=_dec(d["nav_frac"]))

    priors = {
        name: MissPrior(name=name, p_miss=_dec(v["p_miss"]), l_miss_usdc=_dec(v["l_miss_usdc"]))
        for name, v in g0b["prior_grid"].items()
    }

    return AppConfig(
        blueprint_version=str(raw["blueprint_version"]),
        chain=ChainConfig(
            chain_id=int(ch["chain_id"]),
            collateral_address=str(ch["collateral_address"]),
            ctf_address=str(ch["ctf_address"]),
            exchange_address=str(ch["exchange_address"]),
        ),
        risk_limits=RiskLimitsConfig(
            max_in_flight_intents=int(rl["max_in_flight_intents"]),
            max_deployed_frac=_dec(rl["max_deployed_frac"]),
            max_intent_cost=_cap(rl["max_intent_cost"]),
            max_single_leg_cost=_cap(rl["max_single_leg_cost"]),
            max_pair_cost=_cap(rl["max_pair_cost"]),
            max_cluster_cost=_cap(rl["max_cluster_cost"]),
            max_rescue_locked_loss=_cap(rl["max_rescue_locked_loss"]),
            max_unwind_realized_loss=_cap(rl["max_unwind_realized_loss"]),
            max_quarantine_exit_loss=_cap(rl["max_quarantine_exit_loss"]),
            rolling_24h_loss_halt=_cap(rl["rolling_24h_loss_halt"]),
            peak_drawdown_halt_frac=_dec(rl["peak_drawdown_halt_frac"]),
        ),
        pricing=PricingConfig(
            annual_hurdle_h=_dec(pr["annual_hurdle_h"]),
            edge_abs_floor_usdc=_dec(pr["edge_abs_floor_usdc"]),
            p_m_floor=_dec(pr["p_m_floor"]),
            settle_buffer_days=_dec(pr["settle_buffer_days"]),
            gas_estimate_usdc=_dec(pr["gas_estimate_usdc"]),
            min_notional_usdc=_dec(pr["min_notional_usdc"]),
            unwind_bid_haircut_frac=_dec(pr["unwind_bid_haircut_frac"]),
            level_stability_ms=int(pr["level_stability_ms"]),
            ws_ping_max_rtt_ms=int(pr["ws_ping_max_rtt_ms"]),
            ws_alive_window_s=int(pr["ws_alive_window_s"]),
            rest_checksum_interval_s=int(pr["rest_checksum_interval_s"]),
            rest_checksum_top_n=int(pr["rest_checksum_top_n"]),
            geoblock_refresh_interval_s=int(pr["geoblock_refresh_interval_s"]),
            geoblock_stale_halt_s=int(pr["geoblock_stale_halt_s"]),
        ),
        suspect_hold=SuspectHoldConfig(
            rapid_jump_offset_usdc=_dec(sh["rapid_jump_offset_usdc"]),
            rapid_jump_window_s=float(sh["rapid_jump_window_s"]),
            persistent_offset_usdc=_dec(sh["persistent_offset_usdc"]),
            persistent_min_depth_usdc=_dec(sh["persistent_min_depth_usdc"]),
            persistent_duration_s=float(sh["persistent_duration_s"]),
            cooldown_half_cap_s=float(sh["cooldown_half_cap_s"]),
            max_triggers_per_hour=int(sh["max_triggers_per_hour"]),
        ),
        gate0a=Gate0AConfig(
            min_independent_clusters=int(g0a["min_independent_clusters"]),
            ucb_confidence=float(g0a["ucb_confidence"]),
            max_pm_go=_dec(g0a["max_pm_go"]),
            p_m_floor=_dec(g0a["p_m_floor"]),
            freeze_manifest_path=str(g0a["freeze_manifest_path"]),
        ),
        gate0b=Gate0BConfig(
            required_duration_days=float(g0b["required_duration_days"]),
            sim_initial_nav_usdc=_dec(g0b["sim_initial_nav_usdc"]),
            min_daily_net_profit_usdc=_dec(g0b["min_daily_net_profit_usdc"]),
            infra_daily_cost_usdc=_dec(g0b["infra_daily_cost_usdc"]),
            latency_extra_ms=int(g0b["latency_extra_ms"]),
            prior_grid=priors,
            confirm_latency_s=float(g0b.get("confirm_latency_s", 30.0)),
            rest_order_latency_ms=int(g0b.get("rest_order_latency_ms", 150)),
            min_coverage_frac=float(g0b.get("min_coverage_frac", 0.95)),
            max_gap_s=float(g0b.get("max_gap_s", 120.0)),
            meta_lease_max_age_s=float(g0b.get("meta_lease_max_age_s", 90.0)),
            day0_max_clock_skew_s=float(g0b.get("day0_max_clock_skew_s", 2.0)),
        ),
        endpoints=EndpointsConfig(
            gamma_base_url=str(ep["gamma_base_url"]).rstrip("/"),
            clob_base_url=str(ep["clob_base_url"]).rstrip("/"),
            clob_ws_market_url=str(ep["clob_ws_market_url"]),
            geoblock_url=str(ep["geoblock_url"]),
            gamma_page_limit=int(ep["gamma_page_limit"]),
            polygon_rpc_urls=tuple(
                str(u).rstrip("/") for u in (ep.get("polygon_rpc_urls") or ()) if str(u).strip()
            ),
        ),
        source_path=cfg_path,
    )
