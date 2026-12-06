"""§7.1 Day-0 Compliance Geoblock & Cloud Region Latency Probe (`day0_probe.py`).

Run across 2-3 compliant candidate cloud regions to verify:
  1. GET https://polymarket.com/api/geoblock returns `{"blocked": false}`.
  2. CLOB REST `/time` p50/p95/p99 RTT and local clock skew.
  3. CLOB Market WebSocket application-level PING/PONG p50/p95/p99 RTT (must stay <= 2000ms).
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time
from typing import Any

import websockets

from poly_arb.clients.polymarket_ro import PolymarketReadOnlyClient
from poly_arb.config import AppConfig, load_config


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(len(ordered) - 1, lo + 1)
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _summarize_rtts(samples: list[float]) -> dict[str, float]:
    if not samples:
        return {"count": 0, "min_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0}
    return {
        "count": len(samples),
        "min_ms": round(min(samples), 2),
        "p50_ms": round(_percentile(samples, 50), 2),
        "p95_ms": round(_percentile(samples, 95), 2),
        "p99_ms": round(_percentile(samples, 99), 2),
        "max_ms": round(max(samples), 2),
    }


async def measure_ws_ping_rtts(
    ws_url: str,
    *,
    asset_ids: list[str] | None = None,
    samples: int = 10,
    timeout_s: float = 5.0,
) -> list[float]:
    if samples < 1:
        raise ValueError(f"samples must be >= 1, got {samples}")
    if not asset_ids:
        raise ValueError("asset_ids must be non-empty for CLOB WS probe")
    rtts: list[float] = []
    async with websockets.connect(ws_url, ping_interval=None, open_timeout=timeout_s) as ws:
        # Polymarket CLOB Market WS requires an initial subscription payload before PING frames.
        await ws.send(json.dumps({"assets_ids": list(asset_ids), "type": "market"}))
        for _ in range(samples):
            t0 = time.monotonic()
            await ws.send("PING")
            deadline = t0 + timeout_s
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Timed out waiting for CLOB WS PONG")
                msg = await asyncio.wait_for(ws.recv(), timeout=remaining)
                if msg == "PONG":
                    rtts.append((time.monotonic() - t0) * 1000.0)
                    break
            await asyncio.sleep(0.15)
    return rtts


MIN_SAMPLES_FOR_PASS = 10


async def run_day0_probe(cfg: AppConfig, *, samples: int = 20) -> dict[str, Any]:
    rest_rtts: list[float] = []
    clock_skews_s: list[float] = []
    probe_tokens: list[str] = []
    geoblock: dict[str, Any] = {"blocked": True}
    error: str | None = None

    max_ws_budget = float(cfg.pricing.ws_ping_max_rtt_ms)
    max_clock_skew_s = float(cfg.gate0b.day0_max_clock_skew_s)

    if samples < 1:
        error = f"invalid_sample_count: samples must be >= 1, got {samples}"
    else:
        try:
            async with PolymarketReadOnlyClient(cfg.endpoints) as client:
                geoblock = await client.get_geoblock()
                # Pick 1 active token_id so WS subscription is realistic and valid
                try:
                    evs = await client.fetch_gamma_events(active=True, closed=False, max_events=10)
                    for ev in evs:
                        for m in ev.get("markets") or []:
                            if m.get("acceptingOrders") and not m.get("closed") and m.get("clobTokenIds"):
                                raw_t = m["clobTokenIds"]
                                toks = json.loads(raw_t) if isinstance(raw_t, str) else raw_t
                                if toks:
                                    probe_tokens = [str(toks[0])]
                                    break
                        if probe_tokens:
                            break
                except Exception:
                    probe_tokens = []

                for _ in range(samples):
                    local_before = time.time()
                    server_epoch, rtt_ms = await client.get_clob_time()
                    local_mid = 0.5 * (local_before + time.time())
                    rest_rtts.append(rtt_ms)
                    clock_skews_s.append(local_mid - float(server_epoch))
                    await asyncio.sleep(0.1)
        except Exception as exc:
            error = f"rest_probe_error: {type(exc).__name__}: {exc}"

    ws_rtts: list[float] = []
    if error is None:
        if not probe_tokens:
            error = "empty_probe_tokens: no active market token found for WS probe"
        else:
            try:
                ws_rtts = await measure_ws_ping_rtts(
                    cfg.endpoints.clob_ws_market_url,
                    asset_ids=probe_tokens,
                    samples=samples,
                )
            except Exception as exc:
                error = f"ws_probe_error: {type(exc).__name__}: {exc}"

    rest_stats = _summarize_rtts(rest_rtts)
    ws_stats = _summarize_rtts(ws_rtts)
    blocked = True if not isinstance(geoblock, dict) else (geoblock.get("blocked") is not False)
    p99_ws_raw = _percentile(ws_rtts, 99) if ws_rtts else 0.0
    ws_budget_ok = bool(ws_rtts) and math.isfinite(p99_ws_raw) and (p99_ws_raw <= max_ws_budget)
    median_skew_raw = _percentile([abs(x) for x in clock_skews_s], 50) if clock_skews_s else 0.0
    median_skew = round(median_skew_raw, 3) if clock_skews_s else 0.0
    clock_skew_ok = bool(clock_skews_s) and math.isfinite(median_skew_raw) and (median_skew_raw <= max_clock_skew_s)

    checks_ok = (
        error is None
        and samples >= 1
        and (not blocked)
        and bool(probe_tokens)
        and rest_stats["count"] >= samples
        and ws_stats["count"] >= samples
        and ws_budget_ok
        and clock_skew_ok
    )
    if not checks_ok:
        verdict = "FAIL"
    elif samples < MIN_SAMPLES_FOR_PASS:
        verdict = "INCONCLUSIVE"
        error = f"insufficient_samples_for_p99: got {samples}, require >= {MIN_SAMPLES_FOR_PASS}"
    else:
        verdict = "PASS"

    return {
        "blueprint_version": cfg.blueprint_version,
        "probed_at_utc": datetime.now(timezone.utc).isoformat(),
        "samples_requested": samples,
        "min_samples_for_pass": MIN_SAMPLES_FOR_PASS,
        "probe_tokens": probe_tokens,
        "geoblock": geoblock,
        "geoblock_ok": not blocked,
        "clob_rest_time_rtt": rest_stats,
        "clob_ws_ping_rtt": ws_stats,
        "ws_rtt_budget_ms": max_ws_budget,
        "median_abs_clock_skew_s": median_skew,
        "max_clock_skew_s": max_clock_skew_s,
        "clock_skew_ok": clock_skew_ok,
        "error": error,
        "verdict": verdict,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Day-0 Geoblock & Region Latency Probe (§7.1)")
    parser.add_argument("--config", default=None, help="Path to config/risk_limits.yaml")
    parser.add_argument("--samples", type=int, default=20, help="Number of REST/WS latency samples (min 10 for PASS)")
    parser.add_argument("--out-json", default=None, help="Optional output JSON report path")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    result = asyncio.run(run_day0_probe(cfg, samples=args.samples))
    text = json.dumps(result, indent=2, ensure_ascii=False)
    print(text)
    if args.out_json:
        out = Path(args.out_json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    return 0 if result["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
