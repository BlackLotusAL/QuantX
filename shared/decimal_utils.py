"""Exact Decimal parsing, formatting, and deterministic hashing utilities."""

from __future__ import annotations

import hashlib
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

ZERO = Decimal("0")
ALERT_THRESHOLD = Decimal("0.01")


def to_decimal(val: Any, default: Decimal = ZERO) -> Decimal:
    if val is None:
        return default
    if isinstance(val, Decimal):
        return val
    s = str(val).strip().replace(",", "").replace("¥", "").replace("$", "").replace(" ", "")
    if not s or s in ("--", "-", "/", "N/A", "nan", "None"):
        return default
    m = re.match(r"^([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", s)
    if not m:
        return default
    try:
        return Decimal(m.group(1))
    except InvalidOperation:
        return default


def split_qty_and_asset(raw: str) -> tuple[Decimal, str]:
    """Parse strings like '0.416QQQB' or '270.82016USDT' or '0.00003942 BNB'."""
    s = str(raw or "").strip().replace(",", "")
    m = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*([A-Za-z0-9_]+)?$", s)
    if not m:
        return ZERO, ""
    return to_decimal(m.group(1)), (m.group(2) or "").strip()


def fmt_dec(val: Decimal, places: int = 2, strip_trailing: bool = False) -> str:
    q = Decimal("10") ** (-places)
    rounded = val.quantize(q, rounding=ROUND_HALF_UP)
    if rounded == ZERO:
        rounded = ZERO.quantize(q)
    s = f"{rounded:f}"
    if strip_trailing and "." in s:
        s = s.rstrip("0").rstrip(".")
        if not s or s == "-0":
            s = "0"
    return s


def make_dedup_hash(*parts: Any) -> str:
    raw = "|".join(str(p).strip() for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
