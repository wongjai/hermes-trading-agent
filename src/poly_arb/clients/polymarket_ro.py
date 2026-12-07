"""Strictly read-only public HTTP client for Polymarket Gamma, CLOB, and Geoblock endpoints.

Phase 0 security invariant:
  - Performs ONLY HTTP GET requests against public read-only endpoints.
  - Accepts NO private keys, NO CLOB L2 API secrets, and contains NO order submission logic.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
import time
from typing import Any, Awaitable, Callable

import httpx

from poly_arb.config import EndpointsConfig
from poly_arb.models import BookLevel, OrderBookSnapshot

# Verified Gnosis ConditionalTokens (CTF) ABI 4-byte Keccak-256 selectors (read-only eth_call)
_SEL_GET_OUTCOME_SLOT_COUNT = "0xd42dc0c2"  # getOutcomeSlotCount(bytes32)
_SEL_PAYOUT_DENOMINATOR = "0xdd34de67"      # payoutDenominator(bytes32)
_SEL_PAYOUT_NUMERATORS = "0x0504c814"       # payoutNumerators(bytes32,uint256)


def _normalize_bytes32_hex(condition_id: str) -> str:
    raw = condition_id.strip().lower()
    if raw.startswith("0x"):
        raw = raw[2:]
    if not raw or len(raw) > 64:
        raise ValueError(f"Invalid bytes32 condition_id: {condition_id!r}")
    int(raw, 16)
    return raw.rjust(64, "0")


def _parse_bool(val: Any, default: bool = False) -> bool:
    """Parse boolean values strictly without Python truthiness traps such as bool('false')."""
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "1"):
            return True
        if s in ("false", "0", ""):
            return False
        return default
    if isinstance(val, (int, float)):
        if val == 1:
            return True
        if val == 0:
            return False
    return default


def _parse_eth_uint256(result_hex: str) -> int:
    s = str(result_hex or "").strip().lower()
    if not s or s == "0x":
        return 0
    if s.startswith("0x"):
        s = s[2:]
    return int(s, 16)


def parse_clob_book_payload(
    asset_id: str,
    payload: dict[str, Any],
    *,
    received_ts_ms: int | None = None,
) -> OrderBookSnapshot:
    """Parse CLOB REST/WS book payload with explicit sorting (bids DESC, asks ASC).

    Verified live behavior: Polymarket REST /book returns bids ascending and asks
    descending, so callers MUST never trust raw array ordering.
    """
    ts_raw = payload.get("timestamp")
    try:
        ts_ms = int(ts_raw) if ts_raw is not None else int(received_ts_ms or time.time() * 1000)
    except (TypeError, ValueError):
        ts_ms = int(received_ts_ms or time.time() * 1000)

    seen_ms = int(received_ts_ms if received_ts_ms is not None else ts_ms)

    bids_list: list[BookLevel] = []
    for item in payload.get("bids") or []:
        p = Decimal(str(item["price"]))
        s = Decimal(str(item["size"]))
        if p > 0 and s > 0:
            bids_list.append(BookLevel(price=p, size=s, first_seen_ts_ms=seen_ms))
    bids_list.sort(key=lambda lv: lv.price, reverse=True)

    asks_list: list[BookLevel] = []
    for item in payload.get("asks") or []:
        p = Decimal(str(item["price"]))
        s = Decimal(str(item["size"]))
        if p > 0 and s > 0:
            asks_list.append(BookLevel(price=p, size=s, first_seen_ts_ms=seen_ms))
    asks_list.sort(key=lambda lv: lv.price)

    tick = Decimal(str(payload["tick_size"])) if payload.get("tick_size") is not None else None
    min_sz = Decimal(str(payload["min_order_size"])) if payload.get("min_order_size") is not None else None

    return OrderBookSnapshot(
        asset_id=str(payload.get("asset_id") or asset_id),
        bids=tuple(bids_list),
        asks=tuple(asks_list),
        timestamp_ms=ts_ms,
        book_hash=str(payload.get("hash") or ""),
        tick_size=tick,
        min_order_size=min_sz,
    )


class PolymarketReadOnlyClient:
    """Async read-only Polymarket HTTP client with conservative retry/backoff."""

    def __init__(
        self,
        endpoints: EndpointsConfig,
        *,
        timeout_s: float = 20.0,
        max_retries: int = 3,
        trust_env: bool = False,
    ) -> None:
        self._ep = endpoints
        self._max_retries = max(1, int(max_retries))
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s),
            headers={"User-Agent": "poly-arb-phase0-readonly/0.3.1"},
            follow_redirects=True,
            trust_env=trust_env,
        )

    async def __aenter__(self) -> "PolymarketReadOnlyClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _retry_json(self, send: Callable[[], Awaitable[httpx.Response]]) -> Any:
        last_err: Exception | None = None
        resp: httpx.Response | None = None
        for attempt in range(self._max_retries):
            try:
                resp = await send()
                if resp.status_code in (429, 500, 502, 503, 504):
                    if attempt + 1 < self._max_retries:
                        await asyncio.sleep(0.5 * (2**attempt))
                    continue
                resp.raise_for_status()
                return resp.json()
            except (httpx.TransportError, httpx.TimeoutException) as err:
                last_err = err
                if attempt + 1 < self._max_retries:
                    await asyncio.sleep(0.5 * (2**attempt))
        if last_err is not None:
            raise last_err
        assert resp is not None
        resp.raise_for_status()
        return resp.json()

    async def _get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        return await self._retry_json(lambda: self._client.get(url, params=params))

    async def get_geoblock(self) -> dict[str, Any]:
        """§7.1 GET https://polymarket.com/api/geoblock."""
        data = await self._get_json(self._ep.geoblock_url)
        return dict(data)

    async def get_clob_time(self) -> tuple[int, float]:
        """GET /time returning (server_epoch_s, rtt_ms)."""
        t0 = time.monotonic()
        val = await self._get_json(f"{self._ep.clob_base_url}/time")
        rtt_ms = (time.monotonic() - t0) * 1000.0
        return int(val), rtt_ms

    async def get_book(self, token_id: str) -> OrderBookSnapshot:
        """GET /book?token_id=... returning explicitly sorted OrderBookSnapshot."""
        payload = await self._get_json(f"{self._ep.clob_base_url}/book", params={"token_id": token_id})
        return parse_clob_book_payload(token_id, payload, received_ts_ms=int(time.time() * 1000))

    async def get_books_batch(self, token_ids: list[str]) -> dict[str, OrderBookSnapshot]:
        """Read-only POST /books batch query returning {asset_id: OrderBookSnapshot}."""
        if not token_ids:
            return {}
        url = f"{self._ep.clob_base_url}/books"
        body = [{"token_id": str(t)} for t in token_ids]
        data = await self._retry_json(lambda: self._client.request("POST", url, json=body))
        now_ms = int(time.time() * 1000)
        out: dict[str, OrderBookSnapshot] = {}
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                aid = str(item.get("asset_id") or "")
                if not aid:
                    continue
                out[aid] = parse_clob_book_payload(aid, item, received_ts_ms=now_ms)
        return out

    async def get_clob_market(self, condition_id: str) -> dict[str, Any]:
        return dict(await self._get_json(f"{self._ep.clob_base_url}/markets/{condition_id}"))

    async def verify_clob_market_structure(self, condition_id: str) -> dict[str, Any]:
        """Strictly read-only CLOB /markets/{condition_id} structural verifier (R2-H5)."""
        raw = await self.get_clob_market(condition_id)
        tokens_raw = raw.get("tokens") or []
        tokens = [
            {
                "token_id": str(t.get("token_id") or ""),
                "outcome": str(t.get("outcome") or ""),
                "price": t.get("price"),
                "winner": _parse_bool(t.get("winner"), default=False),
            }
            for t in tokens_raw
            if isinstance(t, dict)
        ]
        return {
            "condition_id": str(raw.get("condition_id") or condition_id),
            "neg_risk": _parse_bool(raw.get("neg_risk"), default=False),
            "seconds_delay": int(raw.get("seconds_delay") or 0),
            "closed": _parse_bool(raw.get("closed"), default=False),
            "accepting_orders": _parse_bool(raw.get("accepting_orders"), default=False),
            "active": _parse_bool(raw.get("active"), default=False),
            "is_50_50_outcome": _parse_bool(raw.get("is_50_50_outcome"), default=False),
            "minimum_tick_size": raw.get("minimum_tick_size"),
            "minimum_order_size": raw.get("minimum_order_size"),
            "tokens": tokens,
            "raw": raw,
        }

    async def get_gamma_markets_by_condition_ids(self, condition_ids: list[str]) -> list[dict[str, Any]]:
        """Read-only batched GET /markets?condition_ids=... (batches <= 20)."""
        cleaned: list[str] = []
        seen: set[str] = set()
        for cid in condition_ids:
            c = str(cid or "").strip()
            if c and c not in seen:
                seen.add(c)
                cleaned.append(c)
        if not cleaned:
            return []

        results: list[dict[str, Any]] = []
        for idx in range(0, len(cleaned), 20):
            batch = cleaned[idx : idx + 20]
            page = await self._get_json(
                f"{self._ep.gamma_base_url}/markets",
                params={"condition_ids": ",".join(batch)},
            )
            if isinstance(page, list):
                results.extend(dict(item) for item in page if isinstance(item, dict))
        return results

    async def _rpc_eth_call(self, rpc_url: str, *, to: str, data: str) -> str:
        """Strictly read-only Ethereum JSON-RPC `eth_call` (never hits Polymarket/CLOB)."""
        url = str(rpc_url or "").strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"Invalid Polygon RPC URL: {rpc_url!r}")
        lowered = url.lower()
        if any(host in lowered for host in ("polymarket.com", "clob.", "gamma-")):
            raise ValueError(f"Refusing JSON-RPC call against Polymarket domain: {rpc_url!r}")

        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "eth_call",
            "params": [{"to": to, "data": data}, "latest"],
        }
        last_err: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                resp = await self._client.request("POST", url, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504):
                    if attempt + 1 < self._max_retries:
                        await asyncio.sleep(0.5 * (2**attempt))
                    continue
                resp.raise_for_status()
                body = resp.json()
                if not isinstance(body, dict):
                    raise ValueError(f"Unexpected JSON-RPC response type: {type(body).__name__}")
                if body.get("error") is not None:
                    raise RuntimeError(f"Polygon eth_call RPC error: {body['error']}")
                return str(body.get("result") or "0x")
            except (httpx.TransportError, httpx.TimeoutException) as err:
                last_err = err
                if attempt + 1 < self._max_retries:
                    await asyncio.sleep(0.5 * (2**attempt))
        if last_err is not None:
            raise last_err
        resp.raise_for_status()
        return "0x"

    async def get_ctf_onchain_state(
        self,
        condition_id: str,
        rpc_url: str,
        *,
        ctf_address: str = "0x4D97DCd97eC945f40cF65F87097ACe5EA0476045",
    ) -> dict[str, Any]:
        """Read-only Polygon CTF verification via eth_call (slot count + payout vector)."""
        cid_hex = _normalize_bytes32_hex(condition_id)
        slot_hex = await self._rpc_eth_call(
            rpc_url,
            to=ctf_address,
            data=f"{_SEL_GET_OUTCOME_SLOT_COUNT}{cid_hex}",
        )
        slot_count = _parse_eth_uint256(slot_hex)

        denom_hex = await self._rpc_eth_call(
            rpc_url,
            to=ctf_address,
            data=f"{_SEL_PAYOUT_DENOMINATOR}{cid_hex}",
        )
        denom = _parse_eth_uint256(denom_hex)

        numerators: list[int] = []
        for idx in range(min(slot_count, 8)):
            num_hex = await self._rpc_eth_call(
                rpc_url,
                to=ctf_address,
                data=f"{_SEL_PAYOUT_NUMERATORS}{cid_hex}{idx:064x}",
            )
            numerators.append(_parse_eth_uint256(num_hex))

        return {
            "condition_id": condition_id,
            "ctf_address": ctf_address,
            "outcome_slot_count": slot_count,
            "payout_denominator": denom,
            "payout_numerators": numerators,
            "resolved": denom > 0 and slot_count > 0 and len(numerators) == slot_count,
        }

    async def get_fee_rate_bps(self, token_id: str) -> int:
        data = await self._get_json(f"{self._ep.clob_base_url}/fee-rate", params={"token_id": token_id})
        return int(data.get("base_fee", 0))

    async def fetch_gamma_events(
        self,
        *,
        active: bool | None = None,
        closed: bool | None = None,
        tag_slug: str | None = None,
        series_slug: str | None = None,
        order: str = "id",
        ascending: bool = False,
        max_events: int = 500,
        offset_start: int = 0,
    ) -> list[dict[str, Any]]:
        """Paginated Gamma /events fetch respecting verified max page limit (<= 50)."""
        page_limit = min(50, max(1, self._ep.gamma_page_limit))
        results: list[dict[str, Any]] = []
        offset = offset_start

        while len(results) < max_events:
            batch_lim = min(page_limit, max_events - len(results))
            params: dict[str, Any] = {
                "limit": batch_lim,
                "offset": offset,
                "order": order,
                "ascending": "true" if ascending else "false",
            }
            if active is not None:
                params["active"] = "true" if active else "false"
            if closed is not None:
                params["closed"] = "true" if closed else "false"
            if tag_slug:
                params["tag_slug"] = tag_slug
            if series_slug:
                params["series_slug"] = series_slug

            page = await self._get_json(f"{self._ep.gamma_base_url}/events", params=params)
            if not isinstance(page, list) or not page:
                break
            results.extend(page)
            if len(page) < batch_lim:
                break
            offset += len(page)
        return results
