"""§3.1 Stage 2 Deterministic Template Verifier & §7.3 Gate 0A Frozen Parser Lock.

STRICT ANTI-OVERFITTING CONTRACT (§7.3 Gate 0A):
  Before running Gate 0A historical audit, lock the SHA-256 of the entire parsing,
  settlement, and risk-threshold dependency set via:
    poly-freeze-parser --freeze
  Any subsequent edit invalidates the frozen hash and MUST be re-frozen with
  `--refreeze --reason` + `--holdout-cutoff-utc` and validated on a strictly
  out-of-sample temporal holdout split.

DETERMINISTIC VERIFICATION RULES (§3.1 Stage 2):
  1. Strict sentence-structure AST match on `description` + `question` with whitelisted
     observation-window clauses (no lazy wildcard `wspec`), strict secondary-paragraph
     boilerplate whitelist, and explicit rejection of negations, exceptions, band/capped
     bounds, knockout conditions, and unrecognized modifiers.
  2. Extract non-empty: oracle_source, symbol_or_metric, price_field, explicit candle_interval,
     comparator, strike (Decimal), explicit UTC observation window (window_start_utc, window_end_utc)
     differentiated by sentence kind (`candle_end` vs `any_candle` vs `explicit_price`),
     and optional market-wide 50-50/fallback clauses.
  3. Strictly reject exact-equality ("== K"), range/bucket markets ("between X and Y", "$X-$Y"),
     and relative market-creation/listing/open windows unless explicitly allowed AND proven
     identical start timestamps.
  4. Span-Only Masking Invariant: replace ONLY the AST-identified strike token span(s) with
     "<STRIKE>", preserving all other numbers; BOTH normalized `description_masked` AND
     `question_masked` of A and B MUST match 100% verbatim.
  5. Strict Monotonic Implication Direction (A => B, buy NO(A) + YES(B)):
       - Upper-bound (`>=`, `>`): A => B iff K_A > K_B.
       - Lower-bound (`<=`, `<`): A => B iff K_A < K_B.
"""

from __future__ import annotations

import argparse
import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Iterable
import urllib.parse
from zoneinfo import ZoneInfo

from poly_arb.metadata import (
    build_market_rules_hash,
    compute_pair_rules_hash,
    normalize_rules_text,
)
from poly_arb.models import (
    BinaryMarket,
    ClusterKey,
    Comparator,
    LadderPair,
    ParsedTemplate,
    WindowStartMode,
    canonical_utc_iso,
    parse_utc_datetime,
)

# --- Dependency set locked by §7.3 Gate 0A SHA-256 freeze manifest (R2-H6) ---
FREEZE_DEPENDENCY_FILES: tuple[str, ...] = (
    "src/poly_arb/slow/template_verifier.py",
    "src/poly_arb/slow/gamma_crawler.py",
    "src/poly_arb/metadata.py",
    "src/poly_arb/models.py",
    "src/poly_arb/stats.py",
    "src/poly_arb/phase0/historical_audit.py",
    "config/risk_limits.yaml",
)

_ET_TZ = ZoneInfo("America/New_York")
_MONTH_MAP: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_MONTH_NAMES_PATTERN = (
    r"(?:January|Jan|February|Feb|March|Mar|April|Apr|May|June|Jun|July|Jul|"
    r"August|Aug|September|Sept|Sep|October|Oct|November|Nov|December|Dec)"
)

# --- Rejection patterns for non-monotonic structures (buckets, exact equality) ---
_RANGE_BUCKET_RE = re.compile(
    r"(?:"
    r"\bbetween\s+\$?\d[\d,]*(?:\.\d+)?[kKmMbB]?%?\s+and\s+\$?\d[\d,]*(?:\.\d+)?[kKmMbB]?%?"
    r"|\$\d[\d,]*(?:\.\d+)?[kKmMbB]?\s*(?:-|–|—|\bto\b)\s*\$?\d[\d,]*(?:\.\d+)?[kKmMbB]?"
    r"|\bexactly\s+\$?\d[\d,]*(?:\.\d+)?[kKmMbB]?%?"
    r"|\bequal\s+to\s+\$?\d[\d,]*(?:\.\d+)?[kKmMbB]?%?(?:\s|$|\?|\.)(?!\s*or\s+(?:greater|higher|more|lower|less))"
    r")",
    re.IGNORECASE,
)

# --- Rejection patterns for negations, exceptions, conditional/band bounds ---
_FORBIDDEN_NEGATION_RE = re.compile(
    r"(?:"
    r"\b(?:not|never|neither|nor)\s+(?:higher|greater|more|above|lower|less|below|exceed|reach|hit|touch|dip|drop|fall|equal|at\s+least|at\s+most)\b"
    r"|\b(?:does\s+not|did\s+not|do\s+not|will\s+not|cannot|can't|won't|would\s+not|is\s+not|are\s+not)\s+"
    r"(?:exceed|reach|hit|touch|dip|drop|fall|close|resolve|be\s+(?:above|below|higher|lower|greater|less|at))\b"
    r"|\b(?:unless|except|excluding|other\s+than|provided\s+that|subject\s+to|fails?\s+to|instead\s+of|without)\b"
    r")",
    re.IGNORECASE,
)

_FORBIDDEN_BAND_RE = re.compile(
    r"(?:"
    r"\b(?:but\s+no\s+more\s+than|but\s+no\s+less\s+than|and\s+no\s+more\s+than|and\s+no\s+less\s+than|"
    r"no\s+more\s+than|no\s+less\s+than|capped\s+at|within\s+\$?\d|range\s+of|in\s+(?:a|the)\s+range|price\s+range)\b"
    r"|\b(?:but\s+not|and\s+not)\b"
    r")",
    re.IGNORECASE,
)

# --- Relative market creation / open / launch / listing window phrasing ---
_MARKET_CREATION_WINDOW_RE = re.compile(
    r"(?:"
    r"\b(?:from|between|since|after|starting(?:\s+from)?|beginning(?:\s+(?:at|from))?)\s+"
    r"(?:the\s+)?(?:creation|launch|opening|start|inception|listing|deployment|time\s+(?:this|the)\s+market\s+(?:is|was)\s+(?:listed|created|opened|launched))\s*"
    r"(?:of\s+(?:this|the)\s+market|date)?\b"
    r"|\b(?:starting|beginning|from|since|after|once|while)\s+(?:when\s+)?(?:this|the)\s+market\s+"
    r"(?:opens|opened|is\s+open|is\s+created|was\s+created|is\s+listed|was\s+listed|launches|launched|goes\s+live|went\s+live|starts|started)\b"
    r"|\b(?:from|since|at)\s+(?:market\s+(?:open|opening|creation|launch|start|listing)|listing)\b"
    r")",
    re.IGNORECASE,
)

# --- Oracle source & URL extraction ---
_URL_RE = re.compile(r"https?://[^\s\)\],;\"'>]+", re.IGNORECASE)
_ORACLE_SOURCE_RE = re.compile(
    r"(?:resolution\s+source(?:\s+for\s+this\s+market)?\s+(?:is|will\s+be)\s+)"
    r"([A-Za-z0-9][A-Za-z0-9 .&/'\-]{1,60}?)(?:,|\.|;|\n|\s+specifically\b|\s+available\b)",
    re.IGNORECASE,
)
_KNOWN_EXCHANGE_RE = re.compile(
    r"\b(Binance|Coinbase|Kraken|Bitstamp|Bybit|OKX|Deribit|Chainlink|Pyth|CoinGecko|Yahoo\s+Finance|NASDAQ|NYSE|Federal\s+Reserve|BLS|BEA)\b",
    re.IGNORECASE,
)

# --- Trading pair / symbol extraction ---
_SYM_TOKEN = (
    r"(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{2,10}/(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{2,10}"
    r"|(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{2,10}USDT"
)
_PAIR_SYMBOL_RE = re.compile(rf"(?<![A-Za-z0-9])({_SYM_TOKEN})(?![A-Za-z0-9])", re.IGNORECASE)
_ASSET_SYM_CAPTURE = rf"(?:[A-Za-z0-9$.\- ]{{2,35}}?\s*\(\s*(?P<sym>{_SYM_TOKEN})\s*\)|(?P<sym2>{_SYM_TOKEN}))"

# --- Price field & candle interval ---
_INTERVAL_PATTERN = (
    r"1[\s-]?minute|1m|5[\s-]?minute|5m|15[\s-]?minute|15m|1[\s-]?hour|1h|4[\s-]?hour|4h|daily|1d|weekly|1w"
)

# --- Strict monotonic comparator alternatives ---
_COMP_GE_ALT = (
    r"equal\s+to\s+or\s+(?:greater|higher|more)\s+than|"
    r"greater\s+than\s+or\s+equal\s+to|"
    r"at\s+or\s+above|"
    r"at\s+least"
)
_COMP_GT_ALT = (
    r"strictly\s+(?:higher|greater|above)(?:\s+than)?|"
    r"higher\s+than|"
    r"greater\s+than|"
    r"above"
)
_COMP_LE_ALT = (
    r"equal\s+to\s+or\s+(?:lower|less)\s+than|"
    r"less\s+than\s+or\s+equal\s+to|"
    r"at\s+or\s+below|"
    r"at\s+most"
)
_COMP_LT_ALT = (
    r"strictly\s+(?:lower|less|below)(?:\s+than)?|"
    r"lower\s+than|"
    r"less\s+than|"
    r"below"
)
_ALL_COMP_ALT = rf"{_COMP_GE_ALT}|{_COMP_GT_ALT}|{_COMP_LE_ALT}|{_COMP_LT_ALT}"
_TARGET_ALT = r"the\s+price\s+specified\s+in\s+the\s+title|\$?\d[\d,]*(?:\.\d+)?[kKmMbB]?%?"

# --- Strict whitelisted time/date-range window specs (NO lazy `.+?`, R2-B1) ---
_TIME_TOKEN = r"\d{1,2}(?::\d{2})?\s*(?:AM|PM)\s*(?:ET|EST|EDT|UTC|GMT)"
_MDY_TIME_TOKEN = rf"{_MONTH_NAMES_PATTERN}\s+\d{{1,2}}(?:,\s*\d{{4}})?(?:,|\s+at|\s+)\s*{_TIME_TOKEN}"
_MDY_24H_TOKEN = rf"{_MONTH_NAMES_PATTERN}\s+\d{{1,2}}(?:,\s*\d{{4}})?(?:,|\s+at|\s+)\s*\d{{1,2}}:\d{{2}}"
_TZ_SUFFIX_TOKEN = r"(?:in\s+the\s+(?:ET|EST|EDT|UTC|GMT)\s+timezone|(?:ET|EST|EDT|UTC|GMT))"
_TIME_ON_MDY_TOKEN = rf"{_TIME_TOKEN}\s+on\s+{_MONTH_NAMES_PATTERN}\s+\d{{1,2}}(?:,\s*\d{{4}})?"
_ISO_TOKEN = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?"
_ENDPOINT_TOKEN = rf"(?:{_MDY_TIME_TOKEN}|{_TIME_ON_MDY_TOKEN}|{_ISO_TOKEN})"

_CANDLE_END_WSPEC_ALT = (
    rf"the\s+(?:time\s+and\s+date|date\s+and\s+time)\s+specified\s+in\s+the\s+title|"
    rf"{_MDY_TIME_TOKEN}|{_TIME_ON_MDY_TOKEN}|{_ISO_TOKEN}"
)
_CANDLE_CLOSING_AT_TIME_ALT = (
    r"closing\s+at\s+\d{1,2}:\d{2}\s+in\s+the\s+(?:ET|EST|EDT|UTC|GMT)\s+timezone(?:\s*\((?:noon|midnight)\))?"
    r"|closing\s+at\s+(?:\d{1,2}:\d{2}(?:\s*(?:AM|PM))?|\d{1,2}\s*(?:AM|PM))\s*(?:ET|EST|EDT|UTC|GMT)(?:\s*\((?:noon|midnight)\))?"
)
_CANDLE_CLOSING_WSPEC_ALT = (
    rf"(?:{_CANDLE_CLOSING_AT_TIME_ALT})\s+on\s+"
    rf"(?:the\s+date\s+specified\s+in\s+the\s+title|{_MONTH_NAMES_PATTERN}\s+\d{{1,2}}(?:,\s*\d{{4}})?)"
)
_CREATION_START_ALT = (
    r"(?:from|between|since|starting)\s+"
    r"(?:the\s+creation\s+of\s+this\s+market|market\s+creation|when\s+this\s+market\s+opens|this\s+market\s+opened)"
)
_CREATION_END_ALT = (
    rf"{_ENDPOINT_TOKEN}"
    rf"|{_MDY_24H_TOKEN}\s+{_TZ_SUFFIX_TOKEN}"
    rf"|{_TIME_TOKEN}\s+on\s+the\s+(?:last\s+day\s+of\s+the\s+(?:year|month|date\s+range)|date)\s+specified\s+in\s+the\s+title"
    rf"|{_TIME_TOKEN}\s+on\s+{_MONTH_NAMES_PATTERN}\s+\d{{1,2}}(?:,\s*\d{{4}})?"
    rf"|{_TIME_TOKEN}"
)
_ANY_CANDLE_WSPEC_ALT = (
    rf"during\s+the\s+date\s+range\s+specified\s+in\s+the\s+title\s*\(\s*from\s+{_TIME_TOKEN}\s+on\s+the\s+first\s+date\s+to\s+{_TIME_TOKEN}\s+on\s+the\s+last(?:\s+date)?\s*\)|"
    rf"during\s+the\s+month\s+specified\s+in\s+the\s+title\s*\(\s*from\s+{_TIME_TOKEN}\s+on\s+the\s+first\s+day\s+to\s+{_TIME_TOKEN}\s+on\s+the\s+last(?:\s+day)?\s*\)|"
    rf"on\s+the\s+date\s+specified\s+in\s+the\s+title,?\s+between\s+{_TIME_TOKEN}\s+and\s+{_TIME_TOKEN}|"
    rf"from\s+{_ENDPOINT_TOKEN}\s+(?:to|through|until)\s+{_ENDPOINT_TOKEN}|"
    rf"between\s+{_ENDPOINT_TOKEN}\s+and\s+{_ENDPOINT_TOKEN}|"
    rf"between\s+{_MDY_24H_TOKEN}\s+and\s+{_MDY_24H_TOKEN}\s+{_TZ_SUFFIX_TOKEN}|"
    rf"{_CREATION_START_ALT}\s+(?:to|through|until|and)\s+(?:{_CREATION_END_ALT})"
)
_EXPLICIT_PRICE_WSPEC_ALT = (
    rf"(?:that\s+ends\s+on|ending\s+on|on|at)\s+(?:{_CANDLE_END_WSPEC_ALT})|"
    rf"from\s+{_ENDPOINT_TOKEN}\s+(?:to|through|until)\s+{_ENDPOINT_TOKEN}|"
    rf"between\s+{_ENDPOINT_TOKEN}\s+and\s+{_ENDPOINT_TOKEN}"
)

# --- Strict official Polymarket YES-condition sentence structures ---
_YES_SENTENCE_CANDLE_END_RE = re.compile(
    rf'^This\s+market\s+will\s+(?:immediately\s+)?resolve\s+to\s+"Yes"\s+if\s+'
    rf'(?:the\s+)?"?(?P<pf>High|Low|Close|Open)"?\s+price\s+(?:for|of)\s+(?:the\s+)?'
    rf'(?P<sym>[A-Z]{{2,10}}/[A-Z]{{2,10}})\s+(?P<interval>{_INTERVAL_PATTERN})\s+candle\s+'
    rf'(?:that\s+ends\s+on|ending\s+on|at)\s+(?P<wspec>{_CANDLE_END_WSPEC_ALT})\s+'
    rf'is\s+(?P<comp>{_ALL_COMP_ALT})\s+(?P<target>{_TARGET_ALT})\.'
    rf'(?:\s+Otherwise,\s+(?:this\s+market|the\s+market|it)\s+will\s+resolve\s+to\s+"No\.?"\.?)?$',
    re.IGNORECASE,
)

_YES_SENTENCE_CANDLE_END_CLOSING_RE = re.compile(
    rf'^This\s+market\s+will\s+(?:immediately\s+)?resolve\s+to\s+"Yes"\s+if\s+'
    rf'(?:the\s+)?(?P<exch>[A-Za-z0-9 .&/\'\-]{{2,40}}?)\s+(?P<interval>{_INTERVAL_PATTERN})\s+candle\s+'
    rf'(?:for|of)\s+{_ASSET_SYM_CAPTURE}\s+'
    rf'(?P<wspec>{_CANDLE_CLOSING_WSPEC_ALT})\s+'
    rf'has\s+a\s+(?:final\s+)?"?(?P<pf>High|Low|Close|Open)"?\s+price\s+'
    rf'(?P<comp>{_ALL_COMP_ALT})\s+(?P<target>{_TARGET_ALT})\.'
    rf'(?:\s+Otherwise,\s+(?:this\s+market|the\s+market|it)\s+will\s+resolve\s+to\s+"No\.?"\.?)?$',
    re.IGNORECASE,
)

_YES_SENTENCE_ANY_CANDLE_RE = re.compile(
    rf'^This\s+market\s+will\s+(?:immediately\s+)?resolve\s+to\s+"Yes"\s+if\s+'
    rf'any\s+(?P<exch>[A-Za-z0-9 .&/\'\-]{{2,40}}?)\s+(?P<interval>{_INTERVAL_PATTERN})\s+candle\s+'
    rf'(?:for|of)\s+{_ASSET_SYM_CAPTURE}\s+'
    rf'(?P<wspec>{_ANY_CANDLE_WSPEC_ALT}),?\s+'
    rf'has\s+a\s+(?:final\s+)?"?(?P<pf>High|Low|Close|Open)"?\s+price\s+'
    rf'(?P<comp>{_ALL_COMP_ALT})\s+(?P<target>{_TARGET_ALT})\.'
    rf'(?:\s+Otherwise,\s+(?:this\s+market|the\s+market|it)\s+will\s+resolve\s+to\s+"No\.?"\.?)?'
    rf'(?P<creation_tail>\s+Price\s+action\s+before\s+this\s+market\'?s\s+creation\s+will\s+not\s+be\s+considered\.)?$',
    re.IGNORECASE,
)

_YES_SENTENCE_EXPLICIT_PRICE_RE = re.compile(
    rf'^This\s+market\s+will\s+(?:immediately\s+)?resolve\s+to\s+"Yes"\s+if\s+'
    rf'(?:the\s+)?(?:(?P<exch>[A-Za-z0-9 .&/\'\-]{{2,40}}?)\s+)?'
    rf'(?P<sym>[A-Z]{{2,10}}/[A-Z]{{2,10}})\s+(?P<interval>{_INTERVAL_PATTERN}|spot|official\s+closing)\s+'
    rf'"?(?P<pf>High|Low|Close|Open)"?(?:\s+price)?\s+'
    rf'(?P<wspec>{_EXPLICIT_PRICE_WSPEC_ALT})\s+'
    rf'is\s+(?P<comp>{_ALL_COMP_ALT})\s+(?P<target>{_TARGET_ALT})\.'
    rf'(?:\s+Otherwise,\s+(?:this\s+market|the\s+market|it)\s+will\s+resolve\s+to\s+"No\.?"\.?)?$',
    re.IGNORECASE,
)

_QUESTION_UPPER_RE = re.compile(
    r"\b(above|reach|exceed|over|greater\s+than|higher\s+than|at\s+least)\s+"
    r"(?P<strike>\$?\d[\d,]*(?:\.\d+)?[kKmMbB]?%?)",
    re.IGNORECASE,
)
_QUESTION_LOWER_RE = re.compile(
    r"\b(below|dip\s+to|drop\s+to|fall\s+to|under|less\s+than|lower\s+than|at\s+most)\s+"
    r"(?P<strike>\$?\d[\d,]*(?:\.\d+)?[kKmMbB]?%?)",
    re.IGNORECASE,
)
_DOLLAR_TOKEN_RE = re.compile(r"\$\d[\d,]*(?:\.\d+)?[kKmMbB]?")

# --- Time window component regexes ---
_DATE_RANGE_RE = re.compile(
    rf"\b(?P<m1>{_MONTH_NAMES_PATTERN})\s+(?P<d1>\d{{1,2}})\s*[-–—]\s*"
    rf"(?:(?P<m2>{_MONTH_NAMES_PATTERN})\s+)?(?P<d2>\d{{1,2}})(?:,\s*(?P<year>\d{{4}}))?\b",
    re.IGNORECASE,
)
_DESC_FROM_TO_TIME_RE = re.compile(
    r"\bfrom\s+(?P<h1>\d{1,2})(?::(?P<min1>\d{2}))?\s*(?P<ap1>AM|PM)\s*(?P<tz1>ET|EST|EDT|UTC|GMT)\b"
    r".*?\bto\s+(?P<h2>\d{1,2})(?::(?P<min2>\d{2}))?\s*(?P<ap2>AM|PM)\s*(?P<tz2>ET|EST|EDT|UTC|GMT)\b",
    re.IGNORECASE,
)
_DESC_BETWEEN_TIME_RE = re.compile(
    rf"\bbetween\s+(?P<h1>\d{{1,2}})(?::(?P<min1>\d{{2}}))?\s*(?P<ap1>AM|PM)\s*(?P<tz1>ET|EST|EDT|UTC|GMT)\s+"
    rf"and\s+(?P<h2>\d{{1,2}})(?::(?P<min2>\d{{2}}))?\s*(?P<ap2>AM|PM)\s*(?P<tz2>ET|EST|EDT|UTC|GMT)\b",
    re.IGNORECASE,
)
_DUAL_ENDPOINT_RANGE_RE = re.compile(
    rf"^(?:from|between)\s+(?P<ep1>{_ENDPOINT_TOKEN})\s+(?:to|through|until|and)\s+(?P<ep2>{_ENDPOINT_TOKEN})$",
    re.IGNORECASE,
)
_DUAL_24H_RANGE_RE = re.compile(
    rf"^between\s+(?P<m1>{_MONTH_NAMES_PATTERN})\s+(?P<d1>\d{{1,2}})(?:,\s*(?P<y1>\d{{4}}))?(?:,|\s+at|\s+)\s*"
    rf"(?P<h1>\d{{1,2}}):(?P<min1>\d{{2}})\s+and\s+"
    rf"(?P<m2>{_MONTH_NAMES_PATTERN})\s+(?P<d2>\d{{1,2}})(?:,\s*(?P<y2>\d{{4}}))?(?:,|\s+at|\s+)\s*"
    rf"(?P<h2>\d{{1,2}}):(?P<min2>\d{{2}})\s+(?:in\s+the\s+)?(?P<tz>ET|EST|EDT|UTC|GMT)(?:\s+timezone)?$",
    re.IGNORECASE,
)
_CANDLE_CLOSING_AT_RE = re.compile(
    rf"^closing\s+at\s+(?P<hour>\d{{1,2}})(?::(?P<minute>\d{{2}}))?\s*(?:(?P<ampm>AM|PM)\s*)?"
    rf"(?:in\s+the\s+)?(?P<tz>ET|EST|EDT|UTC|GMT)(?:\s+timezone)?(?:\s*\((?P<hint>noon|midnight)\))?\s+on\s+"
    rf"(?P<date_part>the\s+date\s+specified\s+in\s+the\s+title|{_MONTH_NAMES_PATTERN}\s+\d{{1,2}}(?:,\s*\d{{4}})?)$",
    re.IGNORECASE,
)
_MONTH_IN_TITLE_RE = re.compile(
    rf"\bin\s+(?P<month>{_MONTH_NAMES_PATTERN})(?:\s+(?P<year>\d{{4}}))?\b",
    re.IGNORECASE,
)
_MDY_24H_WITH_TZ_RE = re.compile(
    rf"\b(?P<month>{_MONTH_NAMES_PATTERN})\s+(?P<day>\d{{1,2}})(?:,\s*(?P<year>\d{{4}}))?(?:,|\s+at|\s+)\s*"
    rf"(?P<hour>\d{{1,2}}):(?P<minute>\d{{2}})\s+(?:in\s+the\s+)?(?P<tz>ET|EST|EDT|UTC|GMT)(?:\s+timezone)?\b",
    re.IGNORECASE,
)
_MONTH_DAY_TIME_RE = re.compile(
    rf"\b(?P<month>{_MONTH_NAMES_PATTERN})\s+(?P<day>\d{{1,2}})(?:,\s*(?P<year>\d{{4}}))?"
    rf"(?:,|\s+at|\s+)\s*(?P<hour>\d{{1,2}})(?::(?P<minute>\d{{2}}))?\s*(?P<ampm>AM|PM)\s*(?P<tz>ET|EST|EDT|UTC|GMT)\b",
    re.IGNORECASE,
)
_TIME_ON_MONTH_DAY_RE = re.compile(
    rf"\b(?P<hour>\d{{1,2}})(?::(?P<minute>\d{{2}}))?\s*(?P<ampm>AM|PM)\s*(?P<tz>ET|EST|EDT|UTC|GMT)\s+on\s+"
    rf"(?P<month>{_MONTH_NAMES_PATTERN})\s+(?P<day>\d{{1,2}})(?:,\s*(?P<year>\d{{4}}))?\b",
    re.IGNORECASE,
)
_MONTH_DAY_ONLY_RE = re.compile(
    rf"\b(?P<month>{_MONTH_NAMES_PATTERN})\s+(?P<day>\d{{1,2}})(?:,\s*(?P<year>\d{{4}}))?\b",
    re.IGNORECASE,
)
_TIME_ONLY_RE = re.compile(
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>AM|PM)\s*(?P<tz>ET|EST|EDT|UTC|GMT)\b",
    re.IGNORECASE,
)
_ISO_TS_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)\b")

# --- Strict secondary paragraph sentence-level boilerplate whitelist (CX-1 & Carbon R3-L1) ---
_SAFE_SOURCE_NAME = r"[A-Za-z0-9][A-Za-z0-9 &/'\-]{1,40}(?:\.[A-Za-z]{2,10})?"
_STRICT_URL_TOKEN = r"https?://[^\s\)\],;\"'>]+"
_ALLOWED_SECONDARY_SENTENCE_RE = re.compile(
    rf"^(?:"
    rf"(?:The\s+)?resolution\s+source(?:\s+for\s+this\s+market)?\s+(?:is|will\s+be)\s+{_SAFE_SOURCE_NAME},\s+"
    rf'specifically\s+(?:the\s+)?(?:{_SYM_TOKEN})\s+"?(?:High|Low|Close|Open)"?\s+prices?\s+'
    rf"(?:(?:currently\s+)?available\s+)?at:?\s+{_STRICT_URL_TOKEN}"
    rf"(?:,?\s+with\s+(?:"
    rf'the\s+chart\s+settings\s+on\s+"?(?:{_INTERVAL_PATTERN})"?(?:\s+for\s+[A-Za-z0-9\-]+\s+candles|\s+candles|\s*\([A-Za-z0-9\-]+\s+candles\))|'
    rf'the\s+chart\s+set\s+to\s+"?(?:{_INTERVAL_PATTERN})"?(?:\s*\([A-Za-z0-9\-]+\s+candles\))?|'
    rf'"?(?:{_INTERVAL_PATTERN})"?\s+and\s+"?Candles"?'
    rf")(?:\s+selected)?\s+on\s+the\s+top\s+bar)?\.?"
    rf"|(?:The\s+)?resolution\s+source(?:\s+for\s+this\s+market)?\s+(?:is|will\s+be)\s+{_SAFE_SOURCE_NAME}"
    rf"(?:\s+(?:(?:currently\s+)?available\s+)?at:?\s+{_STRICT_URL_TOKEN})?\.?"
    rf"|Source:\s*{_STRICT_URL_TOKEN}\.?"
    rf"|Please\s+note\s+that\s+this\s+market\s+is\s+about\s+the\s+price\s+according\s+to\s+{_SAFE_SOURCE_NAME},\s+"
    rf"not\s+according\s+to\s+other\s+exchanges\s+or\s+trading\s+pairs\.?"
    rf"|Please\s+note\s+that\s+the\s+outcome\s+of\s+this\s+market\s+depends\s+solely\s+on\s+the\s+price\s+data\s+"
    rf"from\s+the\s+{_SAFE_SOURCE_NAME}\s+(?:{_SYM_TOKEN})\s+trading\s+pair\.?"
    rf"|Prices\s+from\s+other\s+exchanges,\s+(?:different\s+)?trading\s+pairs,\s+or\s+spot\s+markets\s+"
    rf"will\s+not\s+be\s+considered(?:\s+for\s+the\s+resolution\s+of\s+this\s+market)?\.?"
    rf"|Price\s+precision\s+is\s+determined\s+by\s+the\s+number\s+of\s+decimal\s+places\s+in\s+the\s+source\.?"
    rf")$",
    re.IGNORECASE,
)
_SECONDARY_META_EXTRACT_RE = re.compile(
    rf"specifically\s+(?:the\s+)?(?P<sym>{_SYM_TOKEN})\s+\"?(?P<pf>High|Low|Close|Open)\"?\s+prices?"
    rf"(?:.*?\bwith\s+(?:the\s+chart\s+(?:settings\s+on|set\s+to)\s+)?\"?(?P<iv>{_INTERVAL_PATTERN})\"?)?",
    re.IGNORECASE,
)
_UNCONDITIONAL_BOILERPLATE_SENTENCE_RE = re.compile(
    rf"^(?:"
    rf"If\s+(?:the\s+resolution\s+source|{_SAFE_SOURCE_NAME})\s+(?:is|becomes)\s+permanently\s+unavailable,\s*"
    rf"this\s+market\s+will\s+resolve\s+(?:based\s+on\s+a\s+consensus\s+of\s+credible\s+sources|50[\s-]50)\.?"
    rf"|If\s+(?:this\s+market|the\s+event)\s+is\s+(?:cancelled|canceled|postponed),\s*this\s+market\s+will\s+resolve\s+50[\s-]50\.?"
    rf")$",
    re.IGNORECASE,
)
_SUSPICIOUS_SECONDARY_MODIFIER_RE = re.compile(
    r"(?:"
    r"\b(?:resolves?|without|exceeds?|exceeding|stays?|staying|void|unless|except|title)\b"
    r"|\b(?:odd|even|only|qualify|qualifies|qualified|strike|strikes|next|previous|prior|opening)\b"
    r"|\$|%|\b\d[\d,]*(?:\.\d+)?\s*(?:usd|usdt|usdc)\b"
    r"|\b(?:higher|lower|greater|less|above|below|at\s+least|at\s+most|between)\b"
    r")",
    re.IGNORECASE,
)
_BOILERPLATE_FORBIDDEN_RE = re.compile(
    r"(?:"
    r"\b(?:without|exceeds?|exceeding|stays?|staying|void|unless|except|title)\b"
    r"|\b(?:odd|even|only|qualify|qualifies|qualified|strike|strikes|next|previous|prior|opening)\b"
    r"|\$|%|\d|\b(?:higher|lower|greater|less|above|below|at\s+least|at\s+most|between|and|or)\b"
    r")",
    re.IGNORECASE,
)


_ONLY_FEED_BOILERPLATE_RE = re.compile(
    rf"^Only\s+the\s+{_SAFE_SOURCE_NAME}\s+(?:{_SYM_TOKEN})\s+price\s+feed\s+will\s+be\s+used\.?$",
    re.IGNORECASE,
)


def _split_secondary_sentences(para: str) -> list[str]:
    """Split a secondary paragraph into sentences without breaking dots/punctuation inside URLs."""
    urls: list[str] = []

    def _mask_url(match: re.Match[str]) -> str:
        tok = match.group(0)
        core = tok.rstrip(".,;:!?")
        trail = tok[len(core) :]
        idx = len(urls)
        urls.append(core)
        return f"<__URL_{idx}__>{trail}"

    masked = _URL_RE.sub(_mask_url, para.strip())
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", masked) if p.strip()]
    restored: list[str] = []
    for part in parts:
        sent = part
        for idx, url in enumerate(urls):
            sent = sent.replace(f"<__URL_{idx}__>", url)
        restored.append(sent)
    return restored


def _is_valid_secondary_sentence(sent: str) -> bool:
    if _ALLOWED_SECONDARY_SENTENCE_RE.match(sent):
        return not _SUSPICIOUS_SECONDARY_MODIFIER_RE.search(sent)
    if _ONLY_FEED_BOILERPLATE_RE.match(sent):
        body = re.sub(r"^Only\s+", "", sent.strip(), flags=re.IGNORECASE)
        return not _SUSPICIOUS_SECONDARY_MODIFIER_RE.search(body)
    if _UNCONDITIONAL_BOILERPLATE_SENTENCE_RE.match(sent):
        # Allow literal 50-50 / resolve in exact unconditional boilerplate, forbid any numbers/conditions/title/strikes.
        body = re.sub(r"\b50[\s-]50\.?$", "", sent.strip(), flags=re.IGNORECASE)
        return not _BOILERPLATE_FORBIDDEN_RE.search(body)
    return False


def _normalize_oracle_url(raw_url: str) -> str:
    """Lowercase only scheme and hostname, preserving case-sensitive path, query, and fragment (CX-2)."""
    u = raw_url.strip()
    if not u:
        return ""
    parts = urllib.parse.urlsplit(u)
    if not parts.scheme and not parts.netloc:
        return u
    scheme = parts.scheme.lower()
    if parts.hostname is not None:
        host_l = parts.hostname.lower()
        auth = ""
        if parts.username is not None:
            auth = parts.username
            if parts.password is not None:
                auth += f":{parts.password}"
            auth += "@"
        port = f":{parts.port}" if parts.port is not None else ""
        netloc = f"{auth}{host_l}{port}"
    else:
        netloc = parts.netloc.lower()
    return urllib.parse.urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))

# --- Edge / 50-50 / cancel clauses ---
_EDGE_CLAUSE_KEYWORDS = (
    ("50_50_clause", re.compile(r"\b50[\s-]50\b", re.IGNORECASE)),
    ("cancel_or_void_clause", re.compile(r"\b(?:cancel(?:led|ed)?|void|invalid|postponed)\b", re.IGNORECASE)),
    ("early_resolve_clause", re.compile(r"\b(?:immediately\s+resolve|resolve\s+immediately)\b", re.IGNORECASE)),
    ("precision_clause", re.compile(r"\bprice\s+precision\b", re.IGNORECASE)),
    ("fallback_source_clause", re.compile(r"\b(?:permanently\s+unavailable|consensus\s+of\s+credible\s+sources)\b", re.IGNORECASE)),
)


def _normalize_candle_interval(raw: str) -> str:
    s = re.sub(r"[\s-]+", "", raw.lower())
    mapping = {
        "1minute": "1m",
        "5minute": "5m",
        "15minute": "15m",
        "1hour": "1h",
        "4hour": "4h",
        "daily": "1d",
        "weekly": "1w",
        "officialclosing": "spot_close",
        "spot": "spot_close",
    }
    return mapping.get(s, s)


def _interval_timedelta(interval_norm: str) -> timedelta | None:
    return {
        "1m": timedelta(minutes=1),
        "5m": timedelta(minutes=5),
        "15m": timedelta(minutes=15),
        "1h": timedelta(hours=1),
        "4h": timedelta(hours=4),
        "1d": timedelta(days=1),
        "1w": timedelta(days=7),
    }.get(interval_norm)


def _tz_from_abbrev(abbrev: str) -> tzinfo:
    u = abbrev.strip().upper()
    if u in ("UTC", "GMT", "Z"):
        return timezone.utc
    if u == "EST":
        return timezone(timedelta(hours=-5))
    if u == "EDT":
        return timezone(timedelta(hours=-4))
    return _ET_TZ


def _to_24h(
    hour: int,
    ampm: str | None,
    *,
    minute: int = 0,
    meridiem_hint: str | None = None,
) -> int | None:
    resolved: int | None
    if ampm:
        ap = ampm.upper()
        if not (0 <= hour <= 12):
            return None
        if ap == "AM":
            resolved = 0 if hour in (0, 12) else hour
        elif hour == 0:
            return None
        else:
            resolved = 12 if hour == 12 else hour + 12
    else:
        if meridiem_hint and meridiem_hint.lower() == "midnight" and hour == 12:
            resolved = 0
        elif not (0 <= hour <= 23):
            return None
        else:
            resolved = hour

    if meridiem_hint:
        hint = meridiem_hint.lower()
        if minute != 0:
            return None
        if hint == "noon" and resolved != 12:
            return None
        if hint == "midnight" and resolved != 0:
            return None
    return resolved


def _closest_month_end_year(mon: int, hr: int, mn: int, tz: tzinfo, end_dt: datetime) -> int | None:
    best_yr: int | None = None
    best_diff: float | None = None
    for yr in (end_dt.year - 1, end_dt.year, end_dt.year + 1):
        last_d = calendar.monthrange(yr, mon)[1]
        cand = _local_to_utc_strict(yr, mon, last_d, hr, mn, tz)
        if cand is None:
            continue
        diff = abs((cand - end_dt).total_seconds())
        if best_yr is None or best_diff is None or diff < best_diff:
            best_yr = yr
            best_diff = diff
    return best_yr


def _local_to_utc_strict(
    year: int, month: int, day: int, hour: int, minute: int, tz: tzinfo
) -> datetime | None:
    """Convert local wall-clock time to UTC, rejecting nonexistent or ambiguous DST times (CX-2)."""
    try:
        naive = datetime(year, month, day, hour, minute, 0)
    except ValueError:
        return None
    utc0 = naive.replace(tzinfo=tz, fold=0).astimezone(timezone.utc)
    utc1 = naive.replace(tzinfo=tz, fold=1).astimezone(timezone.utc)
    if utc0.astimezone(tz).replace(tzinfo=None) != naive:
        return None
    if utc0 != utc1:
        return None
    return utc0


def _closest_year_dt(month: int, day: int, hour: int, minute: int, tz: tzinfo, ref_utc: datetime) -> datetime | None:
    ref_naive = ref_utc.replace(tzinfo=None)
    best_yr: int | None = None
    best_diff: float | None = None
    for yr in (ref_utc.year - 1, ref_utc.year, ref_utc.year + 1):
        try:
            approx = datetime(yr, month, 1, hour, minute, 0) + timedelta(days=day - 1)
        except ValueError:
            continue
        diff = abs((approx - ref_naive).total_seconds())
        if best_yr is None or best_diff is None or diff < best_diff:
            best_yr = yr
            best_diff = diff
    if best_yr is None:
        return None
    return _local_to_utc_strict(best_yr, month, day, hour, minute, tz)


def _has_multiple_title_times(q_norm: str) -> bool:
    """Reject titles containing >1 date/time or date-range token (CX-2)."""
    endpoint_matches = (
        list(_MONTH_DAY_TIME_RE.finditer(q_norm))
        + list(_TIME_ON_MONTH_DAY_RE.finditer(q_norm))
        + list(_ISO_TS_RE.finditer(q_norm))
    )
    if len(endpoint_matches) > 1:
        return True
    if len(list(_TIME_ONLY_RE.finditer(q_norm))) > 1:
        return True
    date_ranges = list(_DATE_RANGE_RE.finditer(q_norm))
    if len(date_ranges) > 1:
        return True
    standalone_md = [
        m
        for m in _MONTH_DAY_ONLY_RE.finditer(q_norm)
        if not any(dr.start() <= m.start() and m.end() <= dr.end() for dr in date_ranges)
    ]
    if len(standalone_md) > 1:
        return True
    if len(list(_MONTH_IN_TITLE_RE.finditer(q_norm))) > 1:
        return True
    return False


def _parse_single_endpoint(text: str, ref_utc: datetime) -> datetime | None:
    s = text.strip()
    m_iso = _ISO_TS_RE.fullmatch(s)
    if m_iso:
        return parse_utc_datetime(m_iso.group(1))

    m_mdt = _MONTH_DAY_TIME_RE.fullmatch(s) or _TIME_ON_MONTH_DAY_RE.fullmatch(s)
    if m_mdt:
        yr = int(m_mdt.group("year")) if m_mdt.group("year") else None
        mon = _MONTH_MAP[m_mdt.group("month").lower()]
        day = int(m_mdt.group("day"))
        hr = _to_24h(int(m_mdt.group("hour")), m_mdt.group("ampm"))
        mn = int(m_mdt.group("minute") or 0)
        if hr is None or not (0 <= mn <= 59):
            return None
        tz = _tz_from_abbrev(m_mdt.group("tz"))
        if yr is not None:
            return _local_to_utc_strict(yr, mon, day, hr, mn, tz)
        return _closest_year_dt(mon, day, hr, mn, tz, ref_utc)

    m_24h = _MDY_24H_WITH_TZ_RE.fullmatch(s)
    if m_24h:
        yr = int(m_24h.group("year")) if m_24h.group("year") else None
        mon = _MONTH_MAP[m_24h.group("month").lower()]
        day = int(m_24h.group("day"))
        hr = _to_24h(int(m_24h.group("hour")), None)
        mn = int(m_24h.group("minute"))
        if hr is None or not (0 <= mn <= 59):
            return None
        tz = _tz_from_abbrev(m_24h.group("tz"))
        if yr is not None:
            return _local_to_utc_strict(yr, mon, day, hr, mn, tz)
        return _closest_year_dt(mon, day, hr, mn, tz, ref_utc)
    return None


def _extract_observation_window_utc(
    *,
    q_norm: str,
    d_norm: str,
    wspec: str,
    sentence_kind: str,
    candle_interval: str,
    end_dt: datetime,
    start_mode: WindowStartMode,
    market_start_dt: datetime | None,
) -> tuple[str, str] | None:
    """Extract canonical UTC (window_start_utc, window_end_utc) strictly per sentence_kind."""
    wspec_s = wspec.strip()

    if start_mode == WindowStartMode.MARKET_CREATION:
        if market_start_dt is None:
            return None
        win_end: datetime | None = None
        m_tm_w = _TIME_ONLY_RE.search(wspec_s)
        if re.search(r"\blast\s+day\s+of\s+the\s+year\s+specified\s+in\s+the\s+title\b", wspec_s, re.IGNORECASE):
            if not m_tm_w:
                return None
            hr = _to_24h(int(m_tm_w.group("hour")), m_tm_w.group("ampm"))
            mn = int(m_tm_w.group("minute") or 0)
            if hr is None or not (0 <= mn <= 59):
                return None
            tz = _tz_from_abbrev(m_tm_w.group("tz"))
            m_md = _MONTH_DAY_ONLY_RE.search(q_norm)
            m_in_yr = re.search(r"\bin\s+(?P<year>\d{4})\b", q_norm, re.IGNORECASE)
            if m_md and m_md.group("year"):
                yr = int(m_md.group("year"))
                win_end = _local_to_utc_strict(yr, 12, 31, hr, mn, tz)
            elif m_in_yr:
                yr = int(m_in_yr.group("year"))
                win_end = _local_to_utc_strict(yr, 12, 31, hr, mn, tz)
            else:
                yr_c = _closest_month_end_year(12, hr, mn, tz, end_dt)
                win_end = _local_to_utc_strict(yr_c, 12, 31, hr, mn, tz) if yr_c is not None else None
        elif re.search(r"\blast\s+day\s+of\s+the\s+month\s+specified\s+in\s+the\s+title\b", wspec_s, re.IGNORECASE):
            if not m_tm_w:
                return None
            m_mon = _MONTH_IN_TITLE_RE.search(q_norm)
            if not m_mon:
                return None
            hr = _to_24h(int(m_tm_w.group("hour")), m_tm_w.group("ampm"))
            mn = int(m_tm_w.group("minute") or 0)
            if hr is None or not (0 <= mn <= 59):
                return None
            tz = _tz_from_abbrev(m_tm_w.group("tz"))
            mon = _MONTH_MAP[m_mon.group("month").lower()]
            yr_opt = int(m_mon.group("year")) if m_mon.group("year") else _closest_month_end_year(mon, hr, mn, tz, end_dt)
            if yr_opt is None:
                return None
            last_day = calendar.monthrange(yr_opt, mon)[1]
            win_end = _local_to_utc_strict(yr_opt, mon, last_day, hr, mn, tz)
        elif re.search(r"\blast\s+day\s+of\s+the\s+date\s+range\s+specified\s+in\s+the\s+title\b", wspec_s, re.IGNORECASE):
            if not m_tm_w:
                return None
            m_dr = _DATE_RANGE_RE.search(q_norm)
            if not m_dr:
                return None
            hr = _to_24h(int(m_tm_w.group("hour")), m_tm_w.group("ampm"))
            mn = int(m_tm_w.group("minute") or 0)
            if hr is None or not (0 <= mn <= 59):
                return None
            tz = _tz_from_abbrev(m_tm_w.group("tz"))
            m2 = _MONTH_MAP[(m_dr.group("m2") or m_dr.group("m1")).lower()]
            d2 = int(m_dr.group("d2"))
            if m_dr.group("year"):
                win_end = _local_to_utc_strict(int(m_dr.group("year")), m2, d2, hr, mn, tz)
            else:
                win_end = _closest_year_dt(m2, d2, hr, mn, tz, end_dt)
        elif re.search(r"\bon\s+the\s+date\s+specified\s+in\s+the\s+title\b", wspec_s, re.IGNORECASE):
            if not m_tm_w:
                return None
            m_md = _MONTH_DAY_ONLY_RE.search(q_norm)
            if not m_md:
                return None
            hr = _to_24h(int(m_tm_w.group("hour")), m_tm_w.group("ampm"))
            mn = int(m_tm_w.group("minute") or 0)
            if hr is None or not (0 <= mn <= 59):
                return None
            tz = _tz_from_abbrev(m_tm_w.group("tz"))
            mon = _MONTH_MAP[m_md.group("month").lower()]
            day = int(m_md.group("day"))
            if m_md.group("year"):
                win_end = _local_to_utc_strict(int(m_md.group("year")), mon, day, hr, mn, tz)
            else:
                win_end = _closest_year_dt(mon, day, hr, mn, tz, end_dt)
        else:
            m_mdt = (
                _MONTH_DAY_TIME_RE.search(wspec_s)
                or _TIME_ON_MONTH_DAY_RE.search(wspec_s)
                or _MDY_24H_WITH_TZ_RE.search(wspec_s)
                or _ISO_TS_RE.search(wspec_s)
                or _MONTH_DAY_TIME_RE.search(q_norm)
                or _TIME_ON_MONTH_DAY_RE.search(q_norm)
                or _MDY_24H_WITH_TZ_RE.search(q_norm)
                or _ISO_TS_RE.search(q_norm)
            )
            if m_mdt:
                win_end = _parse_single_endpoint(m_mdt.group(0), end_dt)
            else:
                m_md = _MONTH_DAY_ONLY_RE.search(wspec_s) or _MONTH_DAY_ONLY_RE.search(q_norm)
                if m_md and m_tm_w:
                    mon = _MONTH_MAP[m_md.group("month").lower()]
                    day = int(m_md.group("day"))
                    hr = _to_24h(int(m_tm_w.group("hour")), m_tm_w.group("ampm"))
                    mn = int(m_tm_w.group("minute") or 0)
                    if hr is None or not (0 <= mn <= 59):
                        return None
                    tz = _tz_from_abbrev(m_tm_w.group("tz"))
                    if m_md.group("year"):
                        win_end = _local_to_utc_strict(int(m_md.group("year")), mon, day, hr, mn, tz)
                    else:
                        win_end = _closest_year_dt(mon, day, hr, mn, tz, end_dt)
                elif m_tm_w is not None:
                    return None
                else:
                    win_end = end_dt
        if win_end is None or market_start_dt > win_end:
            return None
        return (
            market_start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            win_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )

    # 1a. Dual explicit endpoints in wspec (e.g. "from December 1, 2026, 12:00 AM ET to December 31, 2026, 11:59 PM ET")
    m_dual = _DUAL_ENDPOINT_RANGE_RE.fullmatch(wspec_s)
    if m_dual:
        ep2 = _parse_single_endpoint(m_dual.group("ep2"), end_dt)
        if ep2 is None:
            return None
        ep1 = _parse_single_endpoint(m_dual.group("ep1"), ep2)
        if ep1 is None or ep1 > ep2:
            return None
        return ep1.strftime("%Y-%m-%dT%H:%M:%SZ"), ep2.strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1b. Dual 24h endpoints with trailing timezone ("between November 24, 2025, 14:00 and December 31, 2026, 23:59 in the ET timezone")
    m_dual24 = _DUAL_24H_RANGE_RE.fullmatch(wspec_s)
    if m_dual24:
        tz = _tz_from_abbrev(m_dual24.group("tz"))
        h1 = _to_24h(int(m_dual24.group("h1")), None)
        min1 = int(m_dual24.group("min1"))
        h2 = _to_24h(int(m_dual24.group("h2")), None)
        min2 = int(m_dual24.group("min2"))
        if h1 is None or h2 is None or not (0 <= min1 <= 59) or not (0 <= min2 <= 59):
            return None
        m1 = _MONTH_MAP[m_dual24.group("m1").lower()]
        d1 = int(m_dual24.group("d1"))
        m2 = _MONTH_MAP[m_dual24.group("m2").lower()]
        d2 = int(m_dual24.group("d2"))
        if m_dual24.group("y2"):
            ep2 = _local_to_utc_strict(int(m_dual24.group("y2")), m2, d2, h2, min2, tz)
        else:
            ep2 = _closest_year_dt(m2, d2, h2, min2, tz, end_dt)
        if ep2 is None:
            return None
        if m_dual24.group("y1"):
            ep1 = _local_to_utc_strict(int(m_dual24.group("y1")), m1, d1, h1, min1, tz)
        else:
            ep1 = _closest_year_dt(m1, d1, h1, min1, tz, ep2)
        if ep1 is None or ep1 > ep2:
            return None
        return ep1.strftime("%Y-%m-%dT%H:%M:%SZ"), ep2.strftime("%Y-%m-%dT%H:%M:%SZ")

    # 2a. Title date-range + explicit description start/end time (weekly reach/dip)
    if re.match(r"^during\s+the\s+date\s+range\s+specified\s+in\s+the\s+title\b", wspec_s, re.IGNORECASE):
        m_dr = _DATE_RANGE_RE.search(q_norm)
        m_ft = _DESC_FROM_TO_TIME_RE.search(wspec_s)
        if not m_dr or not m_ft:
            return None
        m1 = _MONTH_MAP[m_dr.group("m1").lower()]
        d1 = int(m_dr.group("d1"))
        m2 = _MONTH_MAP[m_dr.group("m2").lower()] if m_dr.group("m2") else m1
        d2 = int(m_dr.group("d2"))
        explicit_yr = int(m_dr.group("year")) if m_dr.group("year") else None

        h1 = _to_24h(int(m_ft.group("h1")), m_ft.group("ap1"))
        min1 = int(m_ft.group("min1") or 0)
        tz1 = _tz_from_abbrev(m_ft.group("tz1"))
        h2 = _to_24h(int(m_ft.group("h2")), m_ft.group("ap2"))
        min2 = int(m_ft.group("min2") or 0)
        tz2 = _tz_from_abbrev(m_ft.group("tz2"))
        if h1 is None or h2 is None or not (0 <= min1 <= 59) or not (0 <= min2 <= 59):
            return None

        if explicit_yr is not None:
            yr_end = explicit_yr
            win_end = _local_to_utc_strict(yr_end, m2, d2, h2, min2, tz2)
            if win_end is None:
                return None
        else:
            win_end = _closest_year_dt(m2, d2, h2, min2, tz2, end_dt)
            if win_end is None:
                return None
            yr_end = win_end.astimezone(tz2).year
        yr_start = yr_end - 1 if m1 > m2 else yr_end
        win_start = _local_to_utc_strict(yr_start, m1, d1, h1, min1, tz1)
        if win_start is None or win_start > win_end:
            return None
        return win_start.strftime("%Y-%m-%dT%H:%M:%SZ"), win_end.strftime("%Y-%m-%dT%H:%M:%SZ")

    # 2b. Title month + explicit description start/end time (monthly reach/dip)
    if re.match(r"^during\s+the\s+month\s+specified\s+in\s+the\s+title\b", wspec_s, re.IGNORECASE):
        m_mon = _MONTH_IN_TITLE_RE.search(q_norm)
        m_ft = _DESC_FROM_TO_TIME_RE.search(wspec_s)
        if not m_mon or not m_ft:
            return None
        mon = _MONTH_MAP[m_mon.group("month").lower()]
        h1 = _to_24h(int(m_ft.group("h1")), m_ft.group("ap1"))
        min1 = int(m_ft.group("min1") or 0)
        tz1 = _tz_from_abbrev(m_ft.group("tz1"))
        h2 = _to_24h(int(m_ft.group("h2")), m_ft.group("ap2"))
        min2 = int(m_ft.group("min2") or 0)
        tz2 = _tz_from_abbrev(m_ft.group("tz2"))
        if h1 is None or h2 is None or not (0 <= min1 <= 59) or not (0 <= min2 <= 59):
            return None
        yr_opt = int(m_mon.group("year")) if m_mon.group("year") else _closest_month_end_year(mon, h2, min2, tz2, end_dt)
        if yr_opt is None:
            return None
        last_day = calendar.monthrange(yr_opt, mon)[1]
        win_start = _local_to_utc_strict(yr_opt, mon, 1, h1, min1, tz1)
        win_end = _local_to_utc_strict(yr_opt, mon, last_day, h2, min2, tz2)
        if win_start is None or win_end is None or win_start > win_end:
            return None
        return win_start.strftime("%Y-%m-%dT%H:%M:%SZ"), win_end.strftime("%Y-%m-%dT%H:%M:%SZ")

    # 2c. Title single date + between T1 and T2 (daily reach/dip)
    if re.match(r"^on\s+the\s+date\s+specified\s+in\s+the\s+title\b", wspec_s, re.IGNORECASE):
        m_md = _MONTH_DAY_ONLY_RE.search(q_norm)
        m_bt = _DESC_BETWEEN_TIME_RE.search(wspec_s)
        if not m_md or not m_bt:
            return None
        mon = _MONTH_MAP[m_md.group("month").lower()]
        day = int(m_md.group("day"))
        explicit_yr = int(m_md.group("year")) if m_md.group("year") else None
        h1 = _to_24h(int(m_bt.group("h1")), m_bt.group("ap1"))
        min1 = int(m_bt.group("min1") or 0)
        tz1 = _tz_from_abbrev(m_bt.group("tz1"))
        h2 = _to_24h(int(m_bt.group("h2")), m_bt.group("ap2"))
        min2 = int(m_bt.group("min2") or 0)
        tz2 = _tz_from_abbrev(m_bt.group("tz2"))
        if h1 is None or h2 is None or not (0 <= min1 <= 59) or not (0 <= min2 <= 59):
            return None
        if explicit_yr is not None:
            yr = explicit_yr
            win_end = _local_to_utc_strict(yr, mon, day, h2, min2, tz2)
            if win_end is None:
                return None
        else:
            win_end = _closest_year_dt(mon, day, h2, min2, tz2, end_dt)
            if win_end is None:
                return None
            yr = win_end.astimezone(tz2).year
        win_start = _local_to_utc_strict(yr, mon, day, h1, min1, tz1)
        if win_start is None or win_start > win_end:
            return None
        return win_start.strftime("%Y-%m-%dT%H:%M:%SZ"), win_end.strftime("%Y-%m-%dT%H:%M:%SZ")

    # 3. Single-candle ending timestamp (ONLY allowed for candle_end or explicit_price ending-on!)
    delta = _interval_timedelta(candle_interval)
    if sentence_kind in ("candle_end", "explicit_price") and delta is not None:
        m_close = _CANDLE_CLOSING_AT_RE.fullmatch(wspec_s)
        if m_close:
            if m_close.group("minute") is None and m_close.group("ampm") is None:
                return None
            mn = int(m_close.group("minute") or 0)
            hr = _to_24h(
                int(m_close.group("hour")),
                m_close.group("ampm"),
                minute=mn,
                meridiem_hint=m_close.group("hint"),
            )
            if hr is None or not (0 <= mn <= 59):
                return None
            tz = _tz_from_abbrev(m_close.group("tz"))
            date_part = m_close.group("date_part").strip()
            if date_part.lower() == "the date specified in the title":
                m_md = _MONTH_DAY_ONLY_RE.search(q_norm)
            else:
                m_md = _MONTH_DAY_ONLY_RE.fullmatch(date_part)
            if not m_md:
                return None
            mon = _MONTH_MAP[m_md.group("month").lower()]
            day = int(m_md.group("day"))
            if m_md.group("year"):
                win_end = _local_to_utc_strict(int(m_md.group("year")), mon, day, hr, mn, tz)
            else:
                win_end = _closest_year_dt(mon, day, hr, mn, tz, end_dt)
            if win_end is None:
                return None
            win_start = win_end - delta
            return win_start.strftime("%Y-%m-%dT%H:%M:%SZ"), win_end.strftime("%Y-%m-%dT%H:%M:%SZ")

        clean_w = re.sub(r"^(?:that\s+ends\s+on|ending\s+on|on|at)\s+", "", wspec_s, flags=re.IGNORECASE).strip()
        if re.fullmatch(r"the\s+(?:time\s+and\s+date|date\s+and\s+time)\s+specified\s+in\s+the\s+title", clean_w, re.IGNORECASE):
            m_ep = _MONTH_DAY_TIME_RE.search(q_norm) or _TIME_ON_MONTH_DAY_RE.search(q_norm) or _ISO_TS_RE.search(q_norm)
            if not m_ep:
                return None
            win_end = _parse_single_endpoint(m_ep.group(0), end_dt)
        else:
            win_end = _parse_single_endpoint(clean_w, end_dt)
        if win_end is None:
            return None
        win_start = win_end - delta
        return win_start.strftime("%Y-%m-%dT%H:%M:%SZ"), win_end.strftime("%Y-%m-%dT%H:%M:%SZ")

    return None


def _classify_comparator(comp_phrase: str) -> Comparator | None:
    s = re.sub(r"\s+", " ", comp_phrase.strip().lower())
    if re.fullmatch(_COMP_GE_ALT, s):
        return Comparator.GE
    if re.fullmatch(_COMP_GT_ALT, s):
        return Comparator.GT
    if re.fullmatch(_COMP_LE_ALT, s):
        return Comparator.LE
    if re.fullmatch(_COMP_LT_ALT, s):
        return Comparator.LT
    return None


def _parse_strike_token(token: str) -> tuple[Decimal, str] | None:
    raw = token.strip()
    if raw.startswith("$") and raw.endswith("%"):
        return None
    unit = ""
    if raw.startswith("$"):
        unit = "USD"
        raw = raw[1:]
    if raw.endswith("%"):
        unit = "PCT"
        raw = raw[:-1]

    mult = Decimal("1")
    if raw and raw[-1] in ("k", "K"):
        mult = Decimal("1000")
        raw = raw[:-1]
    elif raw and raw[-1] in ("m", "M"):
        mult = Decimal("1000000")
        raw = raw[:-1]
    elif raw and raw[-1] in ("b", "B"):
        mult = Decimal("1000000000")
        raw = raw[:-1]

    raw = raw.replace(",", "")
    try:
        val = Decimal(raw) * mult
    except InvalidOperation:
        return None
    if not val.is_finite() or val <= 0:
        return None
    return val, (unit or "PRICE")


def _mask_strike_preserving_unit(token: str) -> str:
    """Replace only the numeric strike portion so `$46000` -> `$<STRIKE>` and `45800%` -> `<STRIKE>%`."""
    raw = token.strip()
    prefix = "$" if raw.startswith("$") else ""
    suffix = "%" if raw.endswith("%") else ""
    return f"{prefix}<STRIKE>{suffix}"


@dataclass(frozen=True)
class ParseResult:
    ok: bool
    template: ParsedTemplate | None = None
    reject_reason: str = ""


def parse_market_template(
    market: BinaryMarket,
    *,
    allow_market_creation_window: bool = False,
) -> ParseResult:
    """Deterministically parse a Stage-1 BinaryMarket into a strict ParsedTemplate AST."""
    if market.neg_risk or market.augmented_neg_risk or market.seconds_delay > 0:
        return ParseResult(ok=False, reject_reason="stage1_invariant_failed")

    q_norm = normalize_rules_text(market.question)
    d_norm = normalize_rules_text(market.description)

    if not q_norm or not d_norm:
        return ParseResult(ok=False, reject_reason="empty_question_or_description")

    end_dt = parse_utc_datetime(market.end_date_iso)
    if end_dt is None:
        return ParseResult(ok=False, reject_reason="invalid_end_date")

    # 1. Reject range buckets, exact-equality, negations, and band/conditional bounds
    if _RANGE_BUCKET_RE.search(q_norm) or _RANGE_BUCKET_RE.search(d_norm):
        return ParseResult(ok=False, reject_reason="range_bucket_or_exact_equality_rejected")
    if (
        _FORBIDDEN_NEGATION_RE.search(q_norm)
        or _FORBIDDEN_NEGATION_RE.search(d_norm)
        or _FORBIDDEN_BAND_RE.search(q_norm)
        or _FORBIDDEN_BAND_RE.search(d_norm)
    ):
        return ParseResult(ok=False, reject_reason="negated_or_conditional_rule_rejected")

    # 2. Detect market-creation / listing / open relative start window
    if _MARKET_CREATION_WINDOW_RE.search(q_norm) or _MARKET_CREATION_WINDOW_RE.search(d_norm):
        start_mode = WindowStartMode.MARKET_CREATION
        if not allow_market_creation_window:
            return ParseResult(ok=False, reject_reason="relative_market_creation_window_rejected")
    else:
        start_mode = WindowStartMode.FIXED

    # 3. Strictly parse primary YES-condition sentence AST & validate secondary paragraphs
    yes_clauses = re.findall(r'resolves?\s+to\s+"?yes"?', d_norm, re.IGNORECASE)
    if len(yes_clauses) != 1:
        return ParseResult(ok=False, reject_reason="missing_or_multiple_yes_conditions")

    paragraphs = d_norm.split("\n")
    primary_para = paragraphs[0]

    sentence_kind = ""
    yes_match = _YES_SENTENCE_CANDLE_END_RE.match(primary_para)
    if yes_match is None:
        yes_match = _YES_SENTENCE_CANDLE_END_CLOSING_RE.match(primary_para)
    if yes_match is not None:
        sentence_kind = "candle_end"
    else:
        yes_match = _YES_SENTENCE_ANY_CANDLE_RE.match(primary_para)
        if yes_match is not None:
            sentence_kind = "any_candle"
        else:
            yes_match = _YES_SENTENCE_EXPLICIT_PRICE_RE.match(primary_para)
            if yes_match is not None:
                sentence_kind = "explicit_price"

    if yes_match is None:
        return ParseResult(ok=False, reject_reason="unrecognized_template_structure")
    if yes_match.groupdict().get("creation_tail") and start_mode != WindowStartMode.MARKET_CREATION:
        return ParseResult(ok=False, reject_reason="unrecognized_template_structure")

    # CX-1 & Carbon R3-L1: Split secondary paragraphs into sentences & validate every sentence strictly
    secondary_blob = "\n".join(paragraphs[1:])
    if secondary_blob:
        secondary_blob = re.sub(r":\s*\n\s*(?=https?://)", ": ", secondary_blob)
        secondary_blob = re.sub(
            r"\n\s*(?=with\s+(?:the\s+chart|\"?[A-Za-z0-9\-]+\"?\s+and\s+\"?Candles\"?))",
            " ",
            secondary_blob,
            flags=re.IGNORECASE,
        )
        for extra_para in secondary_blob.split("\n"):
            sentences = _split_secondary_sentences(extra_para)
            if not sentences:
                return ParseResult(ok=False, reject_reason="unrecognized_or_ambiguous_clause")
            for sent in sentences:
                if not _is_valid_secondary_sentence(sent):
                    return ParseResult(ok=False, reject_reason="unrecognized_or_ambiguous_clause")

    # 4. Extract AST fields from matched primary sentence + description
    price_field = yes_match.group("pf").strip().lower()
    raw_sym = yes_match.groupdict().get("sym") or yes_match.groupdict().get("sym2") or ""
    symbol = raw_sym.strip().upper()
    raw_interval = yes_match.group("interval").strip()
    candle_interval = _normalize_candle_interval(raw_interval)
    if not candle_interval or candle_interval == "unspecified":
        return ParseResult(ok=False, reject_reason="missing_candle_interval")

    comparator = _classify_comparator(yes_match.group("comp"))
    if comparator is None:
        return ParseResult(ok=False, reject_reason="missing_comparator_in_description")

    wspec = yes_match.group("wspec").strip()
    target_text = yes_match.group("target").strip()

    # 5. Extract oracle source & URL
    url_match = _URL_RE.search(d_norm)
    oracle_url = url_match.group(0).rstrip(".,;:") if url_match else market.resolution_source_field.strip()

    oracle_source = ""
    m_src = _ORACLE_SOURCE_RE.search(d_norm)
    if m_src:
        oracle_source = m_src.group(1).strip()
    if not oracle_source and "exch" in yes_match.groupdict() and yes_match.group("exch"):
        oracle_source = yes_match.group("exch").strip()
    if not oracle_source:
        m_ex = _KNOWN_EXCHANGE_RE.search(d_norm)
        if m_ex:
            oracle_source = m_ex.group(1).strip()
    if not oracle_source:
        return ParseResult(ok=False, reject_reason="missing_oracle_source")
    oracle_source_norm = re.sub(r"\s+", " ", oracle_source).lower()

    # Cross-check symbol, price_field, and candle_interval consistency across description
    d_without_urls = _URL_RE.sub(" ", d_norm)
    desc_syms = {m.group(1).upper() for m in _PAIR_SYMBOL_RE.finditer(d_without_urls)}
    if desc_syms and desc_syms != {symbol}:
        return ParseResult(ok=False, reject_reason="ambiguous_multiple_symbols")
    if secondary_blob:
        sec_clean = _URL_RE.sub(" ", secondary_blob)
        for m_sec in _SECONDARY_META_EXTRACT_RE.finditer(sec_clean):
            if m_sec.group("sym").strip().upper() != symbol:
                return ParseResult(ok=False, reject_reason="ambiguous_multiple_symbols")
            if m_sec.group("pf").strip().lower() != price_field:
                return ParseResult(ok=False, reject_reason="secondary_price_field_mismatch")
            if m_sec.group("iv") and candle_interval != "spot_close":
                if _normalize_candle_interval(m_sec.group("iv")) != candle_interval:
                    return ParseResult(ok=False, reject_reason="secondary_interval_mismatch")

    # 6. Extract comparator & strike from question AND cross-verify against description AST
    upper_matches = list(_QUESTION_UPPER_RE.finditer(q_norm))
    lower_matches = list(_QUESTION_LOWER_RE.finditer(q_norm))
    if upper_matches and lower_matches:
        return ParseResult(ok=False, reject_reason="ambiguous_dual_direction_question")
    if not upper_matches and not lower_matches:
        return ParseResult(ok=False, reject_reason="no_strike_comparator_in_question")
    if len(upper_matches) > 1 or len(lower_matches) > 1:
        return ParseResult(ok=False, reject_reason="multiple_strikes_in_question")

    if upper_matches:
        q_match = upper_matches[0]
        q_dir = "UPPER"
    else:
        q_match = lower_matches[0]
        q_dir = "LOWER"

    strike_raw = q_match.group("strike")
    parsed_strike = _parse_strike_token(strike_raw)
    if parsed_strike is None:
        return ParseResult(ok=False, reject_reason="unparseable_strike")
    strike_val, strike_unit = parsed_strike

    # Reject any extra dollar-denominated numbers in question outside the single strike span
    s_start, s_end = q_match.span("strike")
    for dm in _DOLLAR_TOKEN_RE.finditer(q_norm):
        if dm.span() != (s_start, s_end):
            return ParseResult(ok=False, reject_reason="multiple_strikes_in_question")

    desc_is_upper = comparator in (Comparator.GE, Comparator.GT)
    if q_dir == "UPPER":
        if not desc_is_upper:
            return ParseResult(ok=False, reject_reason="question_description_direction_mismatch")
        if price_field == "low":
            return ParseResult(ok=False, reject_reason="upper_comparator_with_low_price_field")
    else:
        if desc_is_upper:
            return ParseResult(ok=False, reject_reason="question_description_direction_mismatch")
        if price_field == "high":
            return ParseResult(ok=False, reject_reason="lower_comparator_with_high_price_field")

    # 7. Extract explicit UTC observation window (window_start_utc, window_end_utc)
    if _has_multiple_title_times(q_norm):
        return ParseResult(ok=False, reject_reason="multiple_timestamps_in_question")
    market_start_dt = parse_utc_datetime(market.start_date_iso or market.created_at_iso)
    win = _extract_observation_window_utc(
        q_norm=q_norm,
        d_norm=d_norm,
        wspec=wspec,
        sentence_kind=sentence_kind,
        candle_interval=candle_interval,
        end_dt=end_dt,
        start_mode=start_mode,
        market_start_dt=market_start_dt,
    )
    if win is None:
        return ParseResult(ok=False, reject_reason="missing_observation_window")
    window_start_utc, window_end_utc = win
    time_window_label = f"{window_start_utc}..{window_end_utc}"

    # 8. Extract edge/cancel/50-50 clauses (optional; preserved for strict A == B equality)
    edge_clauses = tuple(name for name, pat in _EDGE_CLAUSE_KEYWORDS if pat.search(d_norm))

    # 9. Span-only strike masking (§3.1 100% character-for-character invariant, Codex H02 & CX-2)
    question_masked = q_norm[:s_start] + _mask_strike_preserving_unit(strike_raw) + q_norm[s_end:]

    if target_text.lower() == "the price specified in the title":
        description_masked = d_norm
    else:
        parsed_desc_strike = _parse_strike_token(target_text)
        if parsed_desc_strike is None or parsed_desc_strike[0] != strike_val:
            return ParseResult(ok=False, reject_reason="question_description_strike_mismatch")
        if parsed_desc_strike[1] != strike_unit:
            return ParseResult(ok=False, reject_reason="question_description_strike_unit_mismatch")
        t_start, t_end = yes_match.span("target")
        description_masked = (
            d_norm[:t_start] + _mask_strike_preserving_unit(target_text) + d_norm[t_end:]
        )

    return ParseResult(
        ok=True,
        template=ParsedTemplate(
            oracle_source=oracle_source_norm,
            oracle_url=_normalize_oracle_url(oracle_url),
            symbol_or_metric=symbol,
            price_field=price_field,
            candle_interval=candle_interval,
            comparator=comparator,
            strike=strike_val,
            strike_unit=strike_unit,
            time_window_label=time_window_label,
            window_start_mode=start_mode,
            edge_clauses=edge_clauses,
            question_masked=question_masked,
            description_norm=d_norm,
            description_masked=description_masked,
            window_start_utc=window_start_utc,
            window_end_utc=window_end_utc,
            sentence_kind=sentence_kind,
        ),
    )


def _canonical_cluster_key(market: BinaryMarket, parsed: ParsedTemplate) -> ClusterKey:
    end_utc = parsed.window_end_utc or market.end_date_iso
    return ClusterKey(
        normalized_series_slug=market.cluster_key.normalized_series_slug,
        resolution_end_utc=end_utc,
    )


def verify_monotonic_pair(
    market_1: BinaryMarket,
    parsed_1: ParsedTemplate,
    market_2: BinaryMarket,
    parsed_2: ParsedTemplate,
) -> LadderPair | None:
    """Verify whether two Stage-2 parsed markets form a strict Type-A ladder pair (A => B).

    Returns a canonical LadderPair with `market_a => market_b` (trade buys NO(A) + YES(B)),
    or None if ANY deterministic invariant fails.
    """
    if market_1.uid.condition_id == market_2.uid.condition_id:
        return None
    if market_1.event_id != market_2.event_id:
        return None
    token_ids = (
        market_1.uid.yes_token_id.strip(),
        market_1.uid.no_token_id.strip(),
        market_2.uid.yes_token_id.strip(),
        market_2.uid.no_token_id.strip(),
    )
    if any(not tid for tid in token_ids) or len(set(token_ids)) != 4:
        return None
    if _canonical_cluster_key(market_1, parsed_1) != _canonical_cluster_key(market_2, parsed_2):
        return None
    if market_1.neg_risk or market_2.neg_risk or market_1.augmented_neg_risk or market_2.augmented_neg_risk:
        return None

    # Same chain/collateral/CTF/exchange contract
    if (
        market_1.uid.chain_id != market_2.uid.chain_id
        or market_1.uid.collateral_address.lower() != market_2.uid.collateral_address.lower()
        or market_1.uid.ctf_address.lower() != market_2.uid.ctf_address.lower()
        or market_1.uid.exchange_address.lower() != market_2.uid.exchange_address.lower()
    ):
        return None

    # §3.1 100% character-for-character equality after span-only strike masking
    if parsed_1.description_masked != parsed_2.description_masked:
        return None
    if parsed_1.question_masked != parsed_2.question_masked:
        return None

    # Identical semantic AST fields & UTC observation window
    if (
        parsed_1.oracle_source != parsed_2.oracle_source
        or parsed_1.oracle_url != parsed_2.oracle_url
        or parsed_1.symbol_or_metric != parsed_2.symbol_or_metric
        or parsed_1.price_field != parsed_2.price_field
        or parsed_1.candle_interval != parsed_2.candle_interval
        or parsed_1.comparator != parsed_2.comparator
        or parsed_1.strike_unit != parsed_2.strike_unit
        or parsed_1.window_end_utc != parsed_2.window_end_utc
        or parsed_1.window_start_mode != parsed_2.window_start_mode
        or parsed_1.sentence_kind != parsed_2.sentence_kind
        or parsed_1.edge_clauses != parsed_2.edge_clauses
        or not parsed_1.window_start_utc
        or not parsed_2.window_start_utc
        or not parsed_1.window_end_utc
    ):
        return None

    if parsed_1.window_start_mode == WindowStartMode.FIXED and (
        parsed_1.time_window_label != parsed_2.time_window_label
        or parsed_1.window_start_utc != parsed_2.window_start_utc
    ):
        return None

    if parsed_1.strike == parsed_2.strike:
        return None

    # Determine strict implication direction A => B before checking window inclusion W_A subseteq W_B
    if parsed_1.comparator in (Comparator.GE, Comparator.GT):
        if parsed_1.strike > parsed_2.strike:
            m_a, p_a, m_b, p_b = market_1, parsed_1, market_2, parsed_2
        else:
            m_a, p_a, m_b, p_b = market_2, parsed_2, market_1, parsed_1
        reason = (
            f"{p_a.price_field} {p_a.comparator.value} {p_a.strike} => "
            f"{p_b.price_field} {p_b.comparator.value} {p_b.strike} (K_A > K_B)"
        )
    elif parsed_1.comparator in (Comparator.LE, Comparator.LT):
        if parsed_1.strike < parsed_2.strike:
            m_a, p_a, m_b, p_b = market_1, parsed_1, market_2, parsed_2
        else:
            m_a, p_a, m_b, p_b = market_2, parsed_2, market_1, parsed_1
        reason = (
            f"{p_a.price_field} {p_a.comparator.value} {p_a.strike} => "
            f"{p_b.price_field} {p_b.comparator.value} {p_b.strike} (K_A < K_B)"
        )
    else:
        return None

    # Start / creation timestamp compatibility & strict W_A subseteq W_B checks
    req_lead = max(timedelta(seconds=60), _interval_timedelta(p_a.candle_interval) or timedelta(seconds=60))
    c_a = parse_utc_datetime(m_a.created_at_iso)
    c_b = parse_utc_datetime(m_b.created_at_iso)
    s_a = parse_utc_datetime(m_a.start_date_iso) if m_a.start_date_iso else None
    s_b = parse_utc_datetime(m_b.start_date_iso) if m_b.start_date_iso else None
    if (m_a.start_date_iso and s_a is None) or (m_b.start_date_iso and s_b is None):
        return None
    if (m_a.created_at_iso and c_a is None) or (m_b.created_at_iso and c_b is None):
        return None

    if p_a.window_start_mode == WindowStartMode.MARKET_CREATION:
        if c_a is None or c_b is None:
            return None
        min_a = min(dt for dt in (c_a, s_a) if dt is not None)
        max_b = max(dt for dt in (c_b, s_b) if dt is not None)
        same_timestamps = (
            m_a.created_at_iso == m_b.created_at_iso
            and m_a.start_date_iso == m_b.start_date_iso
        )
        if not (same_timestamps or max_b + req_lead <= min_a):
            return None
    else:
        win_start_dt = parse_utc_datetime(p_a.window_start_utc)
        win_end_dt = parse_utc_datetime(p_a.window_end_utc)
        if win_end_dt is not None and any(
            dt is not None and dt > win_end_dt for dt in (c_a, c_b, s_a, s_b)
        ):
            return None
        if p_a.sentence_kind == "any_candle" and win_start_dt is not None:
            any_after_start = (
                c_a is None
                or c_b is None
                or any(dt is not None and dt > win_start_dt for dt in (c_a, c_b, s_a, s_b))
            )
            if any_after_start:
                if c_a is None or c_b is None:
                    return None
                same_c = abs((c_a - c_b).total_seconds()) <= 30
                same_s = (s_a is None and s_b is None) or (
                    s_a is not None and s_b is not None and abs((s_a - s_b).total_seconds()) <= 30
                )
                if not (same_c and same_s):
                    min_a = min(dt for dt in (c_a, s_a) if dt is not None)
                    max_b = max(dt for dt in (c_b, s_b) if dt is not None)
                    if max_b + req_lead > min_a:
                        return None

    rh_a = build_market_rules_hash(m_a, p_a.oracle_source)
    rh_b = build_market_rules_hash(m_b, p_b.oracle_source)
    pair_rh = compute_pair_rules_hash(rh_a, rh_b)
    pair_digest = hashlib.sha256(
        f"{m_a.uid.condition_id.lower()}|{m_b.uid.condition_id.lower()}".encode("utf-8")
    ).hexdigest()[:16]
    pair_id = f"{m_a.uid.condition_id[:10]}_{m_b.uid.condition_id[:10]}_{pair_digest}"
    pair_cluster_key = _canonical_cluster_key(m_a, p_a)

    return LadderPair(
        pair_id=pair_id,
        cluster_key=pair_cluster_key,
        market_a=m_a,
        market_b=m_b,
        parsed_a=p_a,
        parsed_b=p_b,
        rules_hash_a=rh_a,
        rules_hash_b=rh_b,
        pair_rules_hash=pair_rh,
        implication_reason=reason,
    )


@dataclass(frozen=True)
class PairDiscoverySummary:
    pairs: list[LadderPair]
    parsed_markets: int
    rejected_markets: dict[str, int]


def discover_ladder_pairs(
    markets: Iterable[BinaryMarket],
    *,
    adjacent_only: bool = False,
    allow_market_creation_window: bool = False,
) -> PairDiscoverySummary:
    """Group Stage-1 markets by template signature and emit verified Type-A LadderPairs."""
    grouped: dict[tuple[str, str, str, str, str, str], list[tuple[BinaryMarket, ParsedTemplate]]] = defaultdict(list)
    rejected: dict[str, int] = {}
    parsed_count = 0

    for m in markets:
        res = parse_market_template(m, allow_market_creation_window=allow_market_creation_window)
        if not res.ok or res.template is None:
            rejected[res.reject_reason] = rejected.get(res.reject_reason, 0) + 1
            continue
        parsed_count += 1
        t = res.template
        start_key = (
            "MARKET_CREATION"
            if t.window_start_mode == WindowStartMode.MARKET_CREATION
            else t.window_start_utc
        )
        key = (
            m.event_id,
            t.question_masked,
            t.description_masked,
            t.comparator.value,
            start_key,
            t.window_end_utc,
        )
        grouped[key].append((m, t))

    pairs: list[LadderPair] = []
    for group_items in grouped.values():
        if len(group_items) < 2:
            continue
        by_strike: dict[Decimal, tuple[BinaryMarket, ParsedTemplate]] = {}
        for m, t in sorted(group_items, key=lambda x: (x[1].strike, x[0].uid.condition_id)):
            by_strike.setdefault(t.strike, (m, t))
        ordered = [by_strike[k] for k in sorted(by_strike.keys())]
        if len(ordered) < 2:
            continue

        n = len(ordered)
        for i in range(n):
            j_end = min(n, i + 2) if adjacent_only else n
            for j in range(i + 1, j_end):
                pair = verify_monotonic_pair(ordered[i][0], ordered[i][1], ordered[j][0], ordered[j][1])
                if pair is not None:
                    pairs.append(pair)

    return PairDiscoverySummary(pairs=pairs, parsed_markets=parsed_count, rejected_markets=rejected)


# --- §7.3 Gate 0A Multi-File Frozen Parser SHA-256 Lock ---


class ParserFreezeError(RuntimeError):
    """Raised when parser/settlement/risk dependencies do not match the frozen SHA-256 manifest."""


def verifier_source_path() -> Path:
    return Path(__file__).resolve()


def repo_root_path() -> Path:
    return Path(__file__).resolve().parents[3]


def compute_dependency_hashes(root: Path | None = None) -> dict[str, str]:
    base = root or repo_root_path()
    hashes: dict[str, str] = {}
    for rel in FREEZE_DEPENDENCY_FILES:
        fpath = base / rel
        if not fpath.exists():
            raise ParserFreezeError(f"Frozen dependency missing: {fpath}")
        hashes[rel] = hashlib.sha256(fpath.read_bytes()).hexdigest()
    return hashes


def compute_verifier_sha256(root: Path | None = None) -> str:
    """Compute combined SHA-256 over the entire parsing, settlement, and Gate 0A config dependency set."""
    file_hashes = compute_dependency_hashes(root)
    canonical = json.dumps(file_hashes, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def is_git_dirty(root: Path | None = None) -> bool:
    """Return True if any dependency file is untracked or modified in git."""
    base = root or repo_root_path()
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", *FREEZE_DEPENDENCY_FILES],
            cwd=base,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode != 0:
            return True
        return bool(proc.stdout.strip())
    except Exception:
        return True


def get_git_commit(root: Path | None = None) -> str:
    base = root or repo_root_path()
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=base,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            commit = proc.stdout.strip()
            return f"{commit}-dirty" if is_git_dirty(base) else commit
    except Exception:
        pass
    return "untracked"


def write_freeze_manifest(
    manifest_path: str | Path,
    *,
    notes: str = "",
    refreeze: bool = False,
    reason: str = "",
    holdout_cutoff_utc: str | None = None,
    allow_dirty_dev: bool = False,
) -> dict[str, Any]:
    dirty = is_git_dirty()
    if dirty and not allow_dirty_dev:
        raise ParserFreezeError(
            "Working tree has untracked or uncommitted changes in frozen dependency files. "
            "Commit changes before freezing or pass --allow-dirty-dev."
        )

    path = Path(manifest_path)
    history: list[dict[str, Any]] = []
    prev_cutoff_dt: datetime | None = None

    if path.exists():
        if not refreeze:
            raise ParserFreezeError(
                f"Freeze manifest already exists at {path}. "
                "Refusing silent overwrite; pass --refreeze --reason <non-empty>."
            )
        if not reason.strip():
            raise ParserFreezeError("Refreeze requires a non-empty --reason.")
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ParserFreezeError(f"Existing freeze manifest at {path} is unreadable: {exc}") from exc
        if isinstance(existing.get("freeze_history"), list):
            history = list(existing["freeze_history"])
        prior_entry = {k: v for k, v in existing.items() if k != "freeze_history"}
        history.append(prior_entry)
        if existing.get("holdout_cutoff_utc"):
            prev_cutoff_dt = parse_utc_datetime(str(existing["holdout_cutoff_utc"]))

    normalized_cutoff: str | None = None
    if holdout_cutoff_utc is not None and holdout_cutoff_utc.strip():
        new_cutoff_dt = parse_utc_datetime(holdout_cutoff_utc)
        if new_cutoff_dt is None:
            raise ValueError(f"Invalid holdout_cutoff_utc: {holdout_cutoff_utc!r}")
        if prev_cutoff_dt is not None and new_cutoff_dt < prev_cutoff_dt:
            raise ParserFreezeError(
                f"Refreeze holdout_cutoff_utc={holdout_cutoff_utc!r} cannot be earlier than "
                f"prior cutoff {prev_cutoff_dt.strftime('%Y-%m-%dT%H:%M:%SZ')!r}."
            )
        normalized_cutoff = canonical_utc_iso(holdout_cutoff_utc)
    elif refreeze or history:
        raise ParserFreezeError(
            "Refreeze (or manifest with freeze_history) requires a non-empty --holdout-cutoff-utc."
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    file_hashes = compute_dependency_hashes()
    digest = compute_verifier_sha256()
    payload: dict[str, Any] = {
        "blueprint_version": "0.3.1",
        "file": "src/poly_arb/slow/template_verifier.py",
        "files": file_hashes,
        "sha256": digest,
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": get_git_commit(),
        "git_dirty": dirty,
        "holdout_cutoff_utc": normalized_cutoff,
        "notes": notes,
        "reason": reason.strip() if refreeze else (notes.strip() or "initial_freeze"),
        "freeze_history": history,
    }
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return payload


def verify_freeze_manifest(manifest_path: str | Path) -> dict[str, Any]:
    path = Path(manifest_path)
    if not path.exists():
        raise ParserFreezeError(
            f"Freeze manifest not found at {path}. Run `poly-freeze-parser --freeze` before Gate 0A."
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    expected = str(data.get("sha256") or "")
    expected_files = data.get("files")
    if not isinstance(expected_files, dict) or set(expected_files.keys()) != set(FREEZE_DEPENDENCY_FILES):
        raise ParserFreezeError(
            f"Freeze manifest at {path} is missing the full dependency file map {FREEZE_DEPENDENCY_FILES}. "
            "Re-freeze with multi-file lock."
        )

    if data.get("freeze_history") and not data.get("holdout_cutoff_utc"):
        raise ParserFreezeError(
            f"Freeze manifest at {path} has non-empty freeze_history without holdout_cutoff_utc."
        )

    actual_files = compute_dependency_hashes()
    mismatched = [k for k in FREEZE_DEPENDENCY_FILES if actual_files.get(k) != expected_files.get(k)]
    actual = compute_verifier_sha256()
    if mismatched or actual != expected:
        raise ParserFreezeError(
            f"Frozen parser dependency SHA-256 mismatch!\n"
            f"  mismatched files: {mismatched}\n"
            f"  frozen: {expected}\n"
            f"  actual: {actual}\n"
            "Per §7.3 Gate 0A, any parser/settlement/risk modification MUST be re-frozen with --refreeze --reason "
            "and validated on a temporal holdout split."
        )
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Freeze or verify Gate 0A parser dependencies SHA-256 (§7.3)")
    parser.add_argument(
        "--manifest",
        default="config/parser_freeze.json",
        help="Path to parser freeze manifest JSON",
    )
    parser.add_argument("--freeze", action="store_true", help="Write initial SHA-256 freeze manifest")
    parser.add_argument("--refreeze", action="store_true", help="Append prior entry and update freeze manifest")
    parser.add_argument("--reason", default="", help="Required non-empty reason when using --refreeze")
    parser.add_argument("--holdout-cutoff-utc", default=None, help="Optional ISO-8601 UTC temporal holdout cutoff")
    parser.add_argument("--allow-dirty-dev", action="store_true", help="Allow freezing on uncommitted/untracked dev tree")
    parser.add_argument("--verify", action="store_true", help="Verify current files match freeze manifest")
    parser.add_argument("--notes", default="", help="Optional freeze note")
    args = parser.parse_args(argv)

    if args.freeze or args.refreeze:
        info = write_freeze_manifest(
            args.manifest,
            notes=args.notes,
            refreeze=bool(args.refreeze),
            reason=args.reason,
            holdout_cutoff_utc=args.holdout_cutoff_utc,
            allow_dirty_dev=bool(args.allow_dirty_dev),
        )
        print(json.dumps(info, indent=2))
        return 0

    if args.verify:
        info = verify_freeze_manifest(args.manifest)
        print(f"OK: parser dependency set matches frozen SHA-256 {info['sha256']}")
        return 0

    print(compute_verifier_sha256())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
