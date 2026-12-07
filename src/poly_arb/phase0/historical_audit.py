"""§7.3 Gate 0A — Frozen Parser Historical Resolved Market Cluster Replay (`historical_audit.py`).

Protocol:
  1. Verifies the entire parsing/settlement dependency set SHA-256 against `config/parser_freeze.json`
     BEFORE replay (never trusts caller-supplied freeze flags; `--allow-unfrozen-dev` forces
     `final_verdict = "DEV_UNFROZEN"`).
  2. Loads cached historical Gamma events JSONL (recording `input_dataset_sha256`) or fetches
     closed events from public Gamma API.
  3. Runs Stage 1 (`mode="historical"`, including expired unclosed/disputed markets and optional
     `min_age_days`) + Stage 2 (`discover_ladder_pairs`).
  4. Aggregates verified pairs by normalized UTC `cluster_key = (normalized_series_slug, resolution_end_utc)`.
  5. Evaluates 9-cell/continuous payout invariant a_s <= b_s (1 - a_s + b_s >= $1.00) under:
       (a) resolved_only: cleanly resolved markets
       (b) conservative_with_disputed: disputed/unresolved/PROPOSED pairs treated as worst-case mismatch
  6. Supports temporal holdout split (`--holdout-cutoff-utc`, enforced against manifest if frozen).
  7. Computes exact one-sided 95% Clopper–Pearson UCB95 (rounded UP) and authoritative `final_verdict`.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from typing import Any

from poly_arb.clients.polymarket_ro import PolymarketReadOnlyClient
from poly_arb.config import AppConfig, load_config
from poly_arb.models import ClusterKey, LadderPair, OracleStatus, canonical_utc_iso, parse_utc_datetime
from poly_arb.slow.gamma_crawler import enrich_markets_with_clob_and_ctf, filter_gamma_events_stage1
from poly_arb.slow.template_verifier import (
    ParserFreezeError,
    compute_dependency_hashes,
    compute_verifier_sha256,
    discover_ladder_pairs,
    verify_freeze_manifest,
)
from poly_arb.stats import (
    Gate0AStatsVerdict,
    evaluate_gate0a_verdict,
    is_payout_mismatch,
    payout_per_share,
)


def _worst_verdict(v1: str, v2: str) -> str:
    rank = {"GO": 1, "INCONCLUSIVE": 2, "NO-GO": 3}
    r1 = rank.get(v1, 3)
    r2 = rank.get(v2, 3)
    return v1 if r1 >= r2 else v2


@dataclass(frozen=True)
class PairOutcomeRecord:
    pair_id: str
    cluster_key: str
    end_date_iso: str
    question_a: str
    question_b: str
    implication_reason: str
    oracle_status_a: str
    oracle_status_b: str
    a_s: Decimal | None
    b_s: Decimal | None
    payout: Decimal | None
    clean_resolved: bool
    mismatch_clean: bool
    mismatch_conservative: bool
    note: str
    series_is_fallback: bool = False
    symbol_or_oracle: str = ""


def evaluate_pair_settlement(pair: LadderPair) -> PairOutcomeRecord:
    oa = pair.market_a.oracle_state
    ob = pair.market_b.oracle_state
    sym_oracle = f"{pair.parsed_a.symbol_or_metric}|{pair.parsed_a.oracle_source}".lower()

    canonical_end = pair.parsed_a.window_end_utc or pair.cluster_key.resolution_end_utc or pair.market_a.end_date_iso
    cluster_key_str = ClusterKey(
        normalized_series_slug=pair.cluster_key.normalized_series_slug,
        resolution_end_utc=canonical_end,
    ).as_str()

    clean = (
        oa.status == OracleStatus.RESOLVED
        and ob.status == OracleStatus.RESOLVED
        and oa.yes_payout is not None
        and ob.yes_payout is not None
        and Decimal("0") <= oa.yes_payout <= Decimal("1")
        and Decimal("0") <= ob.yes_payout <= Decimal("1")
        and (oa.no_payout is None or (Decimal("0") <= oa.no_payout <= Decimal("1") and (oa.yes_payout + oa.no_payout) == Decimal("1")))
        and (ob.no_payout is None or (Decimal("0") <= ob.no_payout <= Decimal("1") and (ob.yes_payout + ob.no_payout) == Decimal("1")))
    )

    if clean:
        a_s = oa.yes_payout
        b_s = ob.yes_payout
        assert a_s is not None and b_s is not None
        pay = payout_per_share(a_s, b_s)
        mm = is_payout_mismatch(a_s, b_s)
        note = "MISMATCH(a_s > b_s)" if mm else ("JACKPOT($2.00)" if pay == Decimal("2") else "OK")
        return PairOutcomeRecord(
            pair_id=pair.pair_id,
            cluster_key=cluster_key_str,
            end_date_iso=canonical_end,
            question_a=pair.market_a.question,
            question_b=pair.market_b.question,
            implication_reason=pair.implication_reason,
            oracle_status_a=oa.status.value,
            oracle_status_b=ob.status.value,
            a_s=a_s,
            b_s=b_s,
            payout=pay,
            clean_resolved=True,
            mismatch_clean=mm,
            mismatch_conservative=mm,
            note=note,
            series_is_fallback=pair.market_a.series_is_fallback_event_slug,
            symbol_or_oracle=sym_oracle,
        )

    # Unresolved, proposed, non-discrete, or disputed market -> conservative sensitivity treats as worst-case mismatch
    return PairOutcomeRecord(
        pair_id=pair.pair_id,
        cluster_key=cluster_key_str,
        end_date_iso=canonical_end,
        question_a=pair.market_a.question,
        question_b=pair.market_b.question,
        implication_reason=pair.implication_reason,
        oracle_status_a=oa.status.value,
        oracle_status_b=ob.status.value,
        a_s=oa.yes_payout,
        b_s=ob.yes_payout,
        payout=None,
        clean_resolved=False,
        mismatch_clean=False,
        mismatch_conservative=True,
        note=f"NON_CLEAN_SETTLEMENT({oa.status.value},{ob.status.value})_CONSERVATIVE_MISMATCH",
        series_is_fallback=pair.market_a.series_is_fallback_event_slug,
        symbol_or_oracle=sym_oracle,
    )


def _effective_cluster_key(rec: PairOutcomeRecord, *, conservative: bool) -> str:
    """R2-M5: Conservatively collapse fallback event-slug clusters by (symbol_or_oracle, date_utc)."""
    if conservative and rec.series_is_fallback:
        date_part = rec.end_date_iso[:10] if rec.end_date_iso else "unknown"
        sym_or = rec.symbol_or_oracle or "unknown"
        return f"fallback:{sym_or}|{date_part}"
    return rec.cluster_key


def summarize_clusters(
    records: list[PairOutcomeRecord],
    *,
    cfg: AppConfig,
    conservative: bool,
) -> tuple[Gate0AStatsVerdict, list[dict[str, Any]]]:
    by_cluster: dict[str, list[PairOutcomeRecord]] = defaultdict(list)
    for rec in records:
        if not conservative and not rec.clean_resolved:
            continue
        ckey = _effective_cluster_key(rec, conservative=conservative)
        by_cluster[ckey].append(rec)

    mismatch_clusters: list[dict[str, Any]] = []
    for ckey, recs in sorted(by_cluster.items()):
        bad = [r for r in recs if (r.mismatch_conservative if conservative else r.mismatch_clean)]
        if bad:
            mismatch_clusters.append(
                {
                    "cluster_key": ckey,
                    "total_pairs": len(recs),
                    "mismatch_pairs": len(bad),
                    "sample_mismatch": {
                        "pair_id": bad[0].pair_id,
                        "question_a": bad[0].question_a,
                        "question_b": bad[0].question_b,
                        "a_s": str(bad[0].a_s) if bad[0].a_s is not None else None,
                        "b_s": str(bad[0].b_s) if bad[0].b_s is not None else None,
                        "payout": str(bad[0].payout) if bad[0].payout is not None else None,
                        "note": bad[0].note,
                    },
                }
            )

    verdict = evaluate_gate0a_verdict(
        n_clusters=len(by_cluster),
        k_mismatch_clusters=len(mismatch_clusters),
        min_clusters=cfg.gate0a.min_independent_clusters,
        confidence=cfg.gate0a.ucb_confidence,
        p_m_floor=cfg.gate0a.p_m_floor,
        max_pm_go=cfg.gate0a.max_pm_go,
    )
    return verdict, mismatch_clusters


def _cluster_diversity_counts(records: list[PairOutcomeRecord], *, conservative: bool) -> dict[str, int]:
    days: set[str] = set()
    series: set[str] = set()
    for rec in records:
        if not conservative and not rec.clean_resolved:
            continue
        ckey = _effective_cluster_key(rec, conservative=conservative)
        if "|" in ckey:
            s_slug, end_part = ckey.rsplit("|", 1)
            if s_slug:
                series.add(s_slug)
            if len(end_part) >= 10:
                days.add(end_part[:10])
    return {
        "n_distinct_days": len(days),
        "n_distinct_series": len(series),
    }


def _compute_events_sha256(raw_events: list[dict[str, Any]]) -> str:
    canonical = json.dumps(raw_events, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def run_historical_audit_on_events(
    raw_events: list[dict[str, Any]],
    *,
    cfg: AppConfig,
    manifest_path: str | Path | None = None,
    dev_unfrozen: bool = False,
    holdout_cutoff_utc: str | None = None,
    adjacent_only: bool = False,
    as_of_utc: datetime | None = None,
    min_age_days: float = 0.0,
    input_dataset_sha256: str | None = None,
    clob_markets_by_cid: dict[str, dict[str, Any]] | None = None,
    ctf_onchain_by_cid: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Audit runner over raw Gamma events (computes freeze verification internally)."""
    manifest_cutoff: str | None = None
    if dev_unfrozen:
        freeze_verified = False
        parser_sha256 = compute_verifier_sha256()
        risk_limits_sha256 = compute_dependency_hashes().get("config/risk_limits.yaml", "")
    else:
        mpath = Path(manifest_path) if manifest_path is not None else Path(cfg.gate0a.freeze_manifest_path)
        manifest_info = verify_freeze_manifest(mpath)
        freeze_verified = True
        parser_sha256 = str(manifest_info["sha256"])
        risk_limits_sha256 = str(manifest_info["files"].get("config/risk_limits.yaml") or "")
        raw_m_cutoff = manifest_info.get("holdout_cutoff_utc")
        if raw_m_cutoff:
            manifest_cutoff = canonical_utc_iso(str(raw_m_cutoff))

    effective_cutoff: str | None = None
    if holdout_cutoff_utc is not None and holdout_cutoff_utc.strip():
        if parse_utc_datetime(holdout_cutoff_utc) is None:
            raise ValueError(f"Invalid --holdout-cutoff-utc: {holdout_cutoff_utc}")
        effective_cutoff = canonical_utc_iso(holdout_cutoff_utc)

    if manifest_cutoff is not None:
        if effective_cutoff is not None and effective_cutoff != manifest_cutoff:
            raise ParserFreezeError(
                f"holdout_cutoff_utc={effective_cutoff!r} does not match frozen manifest "
                f"holdout_cutoff_utc={manifest_cutoff!r}."
            )
        effective_cutoff = manifest_cutoff

    dataset_hash = input_dataset_sha256 or _compute_events_sha256(raw_events)

    s1 = filter_gamma_events_stage1(
        raw_events,
        chain_cfg=cfg.chain,
        mode="historical",
        as_of_utc=as_of_utc,
        min_age_days=min_age_days,
    )
    accepted_markets = s1.accepted
    if clob_markets_by_cid is not None or ctf_onchain_by_cid is not None:
        accepted_markets = enrich_markets_with_clob_and_ctf(
            accepted_markets,
            clob_markets_by_cid=clob_markets_by_cid,
            ctf_onchain_by_cid=ctf_onchain_by_cid,
        )
    s2 = discover_ladder_pairs(
        accepted_markets,
        adjacent_only=adjacent_only,
        allow_market_creation_window=True,
    )
    outcomes = [evaluate_pair_settlement(p) for p in s2.pairs]

    clean_verdict, clean_mm = summarize_clusters(outcomes, cfg=cfg, conservative=False)
    clean_div = _cluster_diversity_counts(outcomes, conservative=False)
    cons_verdict, cons_mm = summarize_clusters(outcomes, cfg=cfg, conservative=True)
    cons_div = _cluster_diversity_counts(outcomes, conservative=True)

    payout_dist: dict[str, int] = defaultdict(int)
    for r in outcomes:
        key = str(r.payout) if r.payout is not None else "NON_CLEAN"
        payout_dist[key] += 1

    def _verdict_dict(
        v: Gate0AStatsVerdict,
        mm: list[dict[str, Any]],
        div: dict[str, int],
    ) -> dict[str, Any]:
        return {
            "verdict": v.verdict,
            "reason": v.reason,
            "n_clusters": v.n_clusters,
            "n_distinct_days": div["n_distinct_days"],
            "n_distinct_series": div["n_distinct_series"],
            "k_mismatch_clusters": v.k_mismatch_clusters,
            "ucb95": str(v.ucb95),
            "p_m_effective": str(v.p_m_effective),
            "mismatch_clusters": mm,
        }

    report: dict[str, Any] = {
        "blueprint_version": cfg.blueprint_version,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "parser_sha256": parser_sha256,
        "risk_limits_sha256": risk_limits_sha256,
        "freeze_verified": freeze_verified,
        "contracts_verified_pairs": sum(
            1 for p in s2.pairs if p.market_a.contracts_verified_on_payload and p.market_b.contracts_verified_on_payload
        ),
        "input_dataset_sha256": dataset_hash,
        "min_age_days": min_age_days,
        "raw_events_count": len(raw_events),
        "stage1_accepted_markets": len(s1.accepted),
        "stage1_rejected_counts": s1.rejected_counts,
        "stage2_parsed_markets": s2.parsed_markets,
        "stage2_rejected_counts": s2.rejected_markets,
        "verified_ladder_pairs": len(s2.pairs),
        "clean_resolved_pairs": sum(1 for r in outcomes if r.clean_resolved),
        "non_clean_pairs": sum(1 for r in outcomes if not r.clean_resolved),
        "payout_distribution": dict(sorted(payout_dist.items())),
        "resolved_only": _verdict_dict(clean_verdict, clean_mm, clean_div),
        "conservative_with_disputed": _verdict_dict(cons_verdict, cons_mm, cons_div),
    }

    if effective_cutoff is not None:
        cutoff_dt = parse_utc_datetime(effective_cutoff)
        assert cutoff_dt is not None
        in_sample = []
        out_of_sample = []
        for r in outcomes:
            dt = parse_utc_datetime(r.end_date_iso)
            if dt is not None and dt >= cutoff_dt:
                out_of_sample.append(r)
            else:
                in_sample.append(r)
        is_v, is_mm = summarize_clusters(in_sample, cfg=cfg, conservative=False)
        is_div = _cluster_diversity_counts(in_sample, conservative=False)
        oos_v, oos_mm = summarize_clusters(out_of_sample, cfg=cfg, conservative=False)
        oos_div = _cluster_diversity_counts(out_of_sample, conservative=False)
        oos_cons_v, oos_cons_mm = summarize_clusters(out_of_sample, cfg=cfg, conservative=True)
        oos_cons_div = _cluster_diversity_counts(out_of_sample, conservative=True)
        report["temporal_holdout"] = {
            "cutoff_utc": effective_cutoff,
            "in_sample_pairs": len(in_sample),
            "out_of_sample_pairs": len(out_of_sample),
            "in_sample_resolved": _verdict_dict(is_v, is_mm, is_div),
            "out_of_sample_resolved": _verdict_dict(oos_v, oos_mm, oos_div),
            "out_of_sample_conservative": _verdict_dict(oos_cons_v, oos_cons_mm, oos_cons_div),
        }

    # Authoritative single final verdict
    if not freeze_verified:
        final_verdict = "DEV_UNFROZEN"
        final_pm = (
            max(oos_v.p_m_effective, oos_cons_v.p_m_effective)
            if "temporal_holdout" in report
            else cons_verdict.p_m_effective
        )
    elif "temporal_holdout" in report:
        final_verdict = _worst_verdict(oos_v.verdict, oos_cons_v.verdict)
        final_pm = max(oos_v.p_m_effective, oos_cons_v.p_m_effective)
    else:
        final_verdict = cons_verdict.verdict
        final_pm = cons_verdict.p_m_effective

    report["final_verdict"] = final_verdict
    report["final_p_m_effective"] = str(final_pm)
    return report


def render_markdown_report(report: dict[str, Any]) -> str:
    res = report["resolved_only"]
    cons = report["conservative_with_disputed"]
    lines = [
        "# Phase 0 — Gate 0A Historical Cluster Audit Report",
        "",
        f"- **Blueprint Version**: `{report['blueprint_version']}`",
        f"- **Generated UTC**: `{report['generated_at_utc']}`",
        f"- **Frozen Parser SHA-256**: `{report['parser_sha256']}` (verified: `{report['freeze_verified']}`)",
        f"- **Input Dataset SHA-256**: `{report['input_dataset_sha256']}`",
        f"- **Final Authoritative Verdict**: **{report['final_verdict']}** (effective $p_m$: `{report['final_p_m_effective']}`)",
        f"- **Raw Events Scanned**: `{report['raw_events_count']}`",
        f"- **Stage 1 Accepted Markets**: `{report['stage1_accepted_markets']}`",
        f"- **Stage 2 Verified Ladder Pairs**: `{report['verified_ladder_pairs']}` "
        f"(clean resolved: `{report['clean_resolved_pairs']}`, non-clean: `{report['non_clean_pairs']}`)",
        "",
        "## Cluster-Level Clopper–Pearson UCB95 Verdicts",
        "",
        "| Sensitivity Mode | Clusters ($N_c$) | Distinct Days | Distinct Series | Mismatches ($k$) | $\\text{UCB}_{95}$ | Effective $p_m$ | Verdict |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        f"| Resolved Only | {res['n_clusters']} | {res['n_distinct_days']} | {res['n_distinct_series']} | {res['k_mismatch_clusters']} | {res['ucb95']} | **{res['p_m_effective']}** | **{res['verdict']}** |",
        f"| Conservative (Disputed/Unresolved = Worst Mismatch) | {cons['n_clusters']} | {cons['n_distinct_days']} | {cons['n_distinct_series']} | {cons['k_mismatch_clusters']} | {cons['ucb95']} | **{cons['p_m_effective']}** | **{cons['verdict']}** |",
        "",
        "## Payout Vector Distribution (`1 - a_s + b_s`)",
        "",
    ]
    for pay_k, cnt in report["payout_distribution"].items():
        lines.append(f"- `${pay_k}`: `{cnt}` pairs")

    if "temporal_holdout" in report:
        th = report["temporal_holdout"]
        oos = th["out_of_sample_resolved"]
        oos_c = th["out_of_sample_conservative"]
        lines.extend(
            [
                "",
                f"## Temporal Holdout Split (Cutoff: `{th['cutoff_utc']}`)",
                "",
                f"- In-sample pairs: `{th['in_sample_pairs']}`",
                f"- Out-of-sample pairs: `{th['out_of_sample_pairs']}`",
                f"- Out-of-sample (Resolved Only): `N_c={oos['n_clusters']} (days={oos['n_distinct_days']}, series={oos['n_distinct_series']}), k={oos['k_mismatch_clusters']}, UCB95={oos['ucb95']}, p_m={oos['p_m_effective']}` -> **{oos['verdict']}**",
                f"- Out-of-sample (Conservative): `N_c={oos_c['n_clusters']} (days={oos_c['n_distinct_days']}, series={oos_c['n_distinct_series']}), k={oos_c['k_mismatch_clusters']}, UCB95={oos_c['ucb95']}, p_m={oos_c['p_m_effective']}` -> **{oos_c['verdict']}**",
            ]
        )

    if cons["mismatch_clusters"]:
        lines.extend(["", "## Mismatch / Non-Clean Forensic Samples (Top 10)", ""])
        for item in cons["mismatch_clusters"][:10]:
            s = item["sample_mismatch"]
            lines.append(
                f"- `{item['cluster_key']}` ({item['mismatch_pairs']}/{item['total_pairs']} pairs): "
                f"`{s['note']}` | A=`{s['question_a']}` (a_s={s['a_s']}) | B=`{s['question_b']}` (b_s={s['b_s']})"
            )

    return "\n".join(lines) + "\n"


def _load_events_jsonl(path: Path) -> tuple[list[dict[str, Any]], str]:
    raw_bytes = path.read_bytes()
    file_sha = hashlib.sha256(raw_bytes).hexdigest()
    events: list[dict[str, Any]] = []
    for line in raw_bytes.decode("utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events, file_sha


def _save_events_jsonl(path: Path, events: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev, separators=(",", ":"), ensure_ascii=False) + "\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _fetch_historical_events(
    cfg: AppConfig,
    *,
    tag_slug: str | None,
    max_events: int,
    offset_start: int,
    as_of_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    """Fetch closed events AND expired unclosed events so open disputes are never dropped (R2-H5)."""
    if as_of_utc is None:
        as_of = datetime.now(timezone.utc)
    elif as_of_utc.tzinfo is None:
        as_of = as_of_utc.replace(tzinfo=timezone.utc)
    else:
        as_of = as_of_utc.astimezone(timezone.utc)

    async with PolymarketReadOnlyClient(cfg.endpoints) as client:
        closed_events = await client.fetch_gamma_events(
            closed=True,
            tag_slug=tag_slug,
            order="id",
            ascending=False,
            max_events=max_events,
            offset_start=offset_start,
        )

        merged: list[dict[str, Any]] = []
        seen_ev_ids: set[str] = set()
        for ev in closed_events:
            ev_id = str(ev.get("id") or ev.get("slug") or "")
            if ev_id:
                seen_ev_ids.add(ev_id)
            merged.append(ev)

        # CX-3 (POC #91): Paginate open events in ascending endDate order starting from offset_start=0
        # and stop once endDate > as_of_utc so expired unclosed disputes are never buried behind 400+ future markets.
        page_size = min(50, max(1, max_events))
        open_offset = 0
        max_open_scan = max(max_events * 10, 2000)
        while open_offset < max_open_scan:
            open_page = await client.fetch_gamma_events(
                closed=False,
                tag_slug=tag_slug,
                order="endDate",
                ascending=True,
                max_events=page_size,
                offset_start=open_offset,
            )
            if not open_page:
                break

            reached_future = False
            made_progress = False
            for ev in open_page:
                ev_id = str(ev.get("id") or ev.get("slug") or "")
                ev_end = parse_utc_datetime(str(ev.get("endDate") or ""))
                has_expired_mkt = any(
                    (dt := parse_utc_datetime(str(m.get("endDate") or ev.get("endDate") or ""))) is not None
                    and dt <= as_of
                    for m in (ev.get("markets") or [])
                )
                is_expired = (ev_end is not None and ev_end <= as_of) or has_expired_mkt
                if is_expired:
                    if not ev_id or ev_id not in seen_ev_ids:
                        if ev_id:
                            seen_ev_ids.add(ev_id)
                        merged.append(ev)
                        made_progress = True
                elif ev_end is not None and ev_end > as_of:
                    reached_future = True

            if reached_future or len(open_page) < page_size:
                break
            if not made_progress:
                break
            open_offset += len(open_page)

    return merged


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gate 0A: Frozen-parser historical resolved market cluster audit (§7.3)"
    )
    parser.add_argument("--config", default=None, help="Path to config/risk_limits.yaml")
    parser.add_argument("--manifest", default=None, help="Path to parser_freeze.json")
    parser.add_argument("--input-jsonl", default=None, help="Load cached Gamma events JSONL instead of fetching")
    parser.add_argument("--save-events-jsonl", default=None, help="Save fetched Gamma events JSONL for reproducible replay")
    parser.add_argument("--tag-slug", default="crypto", help="Gamma tag_slug filter (empty string for all tags)")
    parser.add_argument("--max-events", type=int, default=600, help="Max closed Gamma events to fetch")
    parser.add_argument("--offset-start", type=int, default=0, help="Starting offset for Gamma pagination")
    parser.add_argument("--holdout-cutoff-utc", default=None, help="Optional ISO-8601 UTC cutoff for temporal holdout")
    parser.add_argument("--as-of-utc", default=None, help="Reference UTC timestamp for expired/min-age checks")
    parser.add_argument("--min-age-days", type=float, default=0.0, help="Exclude clusters newer than min_age_days")
    parser.add_argument("--adjacent-only", action="store_true", help="Only form adjacent strike pairs")
    parser.add_argument("--out-json", default="data/reports/gate0a_report.json", help="Output JSON report path")
    parser.add_argument("--out-md", default="data/reports/gate0a_report.md", help="Output Markdown report path")
    parser.add_argument(
        "--allow-unfrozen-dev",
        action="store_true",
        help="Bypass freeze check ONLY during development (forces final_verdict=DEV_UNFROZEN)",
    )
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    manifest_path = Path(args.manifest or cfg.gate0a.freeze_manifest_path)

    as_of_dt: datetime | None = None
    if args.as_of_utc:
        as_of_dt = parse_utc_datetime(args.as_of_utc)
        if as_of_dt is None:
            raise ValueError(f"Invalid --as-of-utc: {args.as_of_utc}")

    dataset_sha: str | None = None
    if args.input_jsonl:
        raw_events, dataset_sha = _load_events_jsonl(Path(args.input_jsonl))
    else:
        tag = args.tag_slug.strip() or None
        raw_events = asyncio.run(
            _fetch_historical_events(
                cfg,
                tag_slug=tag,
                max_events=args.max_events,
                offset_start=args.offset_start,
                as_of_utc=as_of_dt,
            )
        )
        if args.save_events_jsonl:
            dataset_sha = _save_events_jsonl(Path(args.save_events_jsonl), raw_events)

    report = run_historical_audit_on_events(
        raw_events,
        cfg=cfg,
        manifest_path=manifest_path,
        dev_unfrozen=bool(args.allow_unfrozen_dev),
        holdout_cutoff_utc=args.holdout_cutoff_utc,
        adjacent_only=args.adjacent_only,
        as_of_utc=as_of_dt,
        min_age_days=args.min_age_days,
        input_dataset_sha256=dataset_sha,
    )

    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    out_md = Path(args.out_md)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    md = render_markdown_report(report)
    out_md.write_text(md, encoding="utf-8")

    print(md)
    return 0 if report["final_verdict"] == "GO" else 2


if __name__ == "__main__":
    raise SystemExit(main())
