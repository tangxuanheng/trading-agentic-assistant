"""Normalize A-share symbols across user inputs and provider-specific formats.

Supported inputs: ``600519``, ``sh600519``, ``SH600519``, ``600519.SH``,
``SH.600519``, ``000001.SZ``. Unqualified codes are inferred as stocks, so
``000001`` is Ping An Bank (SZ); indices such as the Shanghai Composite must be
written explicitly as ``000001.SH``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CODE_PATTERN = re.compile(r"^\d{6}$")
_PREFIX_PATTERN = re.compile(r"^(sh|sz|bj)\.?(\d{6})$", re.IGNORECASE)
_SUFFIX_PATTERN = re.compile(r"^(\d{6})\.(sh|sz|bj)$", re.IGNORECASE)

# Eastmoney uses 1 for Shanghai and 0 for Shenzhen/Beijing.
_EASTMONEY_MARKET_IDS = {"SH": "1", "SZ": "0", "BJ": "0"}


@dataclass(frozen=True)
class CanonicalSymbol:
    """Canonical representation, e.g. ``CanonicalSymbol("600519.SH", "600519", "SH")``."""

    symbol: str
    code: str
    exchange: str


def infer_exchange(code: str) -> str:
    """Infer the exchange from a six-digit code.

    A-share stocks: 6xxxxx -> SH, 0xxxxx/3xxxxx -> SZ, 4xxxxx/8xxxxx/92xxxx ->
    BJ. B-shares: 200xxx -> SZ, 900xxx -> SH.
    """
    digits = code.strip()
    if not _CODE_PATTERN.fullmatch(digits):
        raise ValueError(f"invalid symbol code: {code!r}")

    if digits.startswith("6"):
        return "SH"
    if digits.startswith(("0", "3")):
        return "SZ"
    if digits.startswith(("4", "8", "92")):
        return "BJ"
    if digits.startswith("200"):
        return "SZ"
    if digits.startswith("900"):
        return "SH"
    raise ValueError(f"cannot infer exchange for code: {code!r}")


def parse_symbol(value: str) -> CanonicalSymbol:
    """Parse any supported input form into a :class:`CanonicalSymbol`.

    An explicit prefix/suffix exchange always wins over inference, which allows
    index codes like ``000001.SH``.
    """
    if not isinstance(value, str):
        raise ValueError(f"invalid symbol: {value!r}")

    raw = value.strip()
    if not raw:
        raise ValueError(f"invalid symbol: {value!r}")

    if _CODE_PATTERN.fullmatch(raw):
        exchange = infer_exchange(raw)
        return CanonicalSymbol(symbol=f"{raw}.{exchange}", code=raw, exchange=exchange)

    match = _PREFIX_PATTERN.fullmatch(raw)
    if match:
        exchange = match.group(1).upper()
        code = match.group(2)
        return CanonicalSymbol(symbol=f"{code}.{exchange}", code=code, exchange=exchange)

    match = _SUFFIX_PATTERN.fullmatch(raw)
    if match:
        code = match.group(1)
        exchange = match.group(2).upper()
        return CanonicalSymbol(symbol=f"{code}.{exchange}", code=code, exchange=exchange)

    raise ValueError(
        f"invalid symbol: {value!r} "
        "(expected 600519, sh600519, 600519.SH or SH.600519)"
    )


def _coerce(symbol: str | CanonicalSymbol) -> CanonicalSymbol:
    if isinstance(symbol, CanonicalSymbol):
        return symbol
    return parse_symbol(symbol)


def normalize_symbol(value: str) -> str:
    """Return the canonical ``code.EXCHANGE`` form."""
    return parse_symbol(value).symbol


def to_tencent(symbol: str | CanonicalSymbol) -> str:
    """Tencent quote format, e.g. ``sh600519``."""
    item = _coerce(symbol)
    return f"{item.exchange.lower()}{item.code}"


def to_sina(symbol: str | CanonicalSymbol) -> str:
    """Sina quote format, e.g. ``sh600519``."""
    item = _coerce(symbol)
    return f"{item.exchange.lower()}{item.code}"


def to_eastmoney_secid(symbol: str | CanonicalSymbol) -> str:
    """Eastmoney secid format, e.g. ``1.600519``, ``0.000001``, ``0.430047``."""
    item = _coerce(symbol)
    return f"{_EASTMONEY_MARKET_IDS[item.exchange]}.{item.code}"


def to_baostock(symbol: str | CanonicalSymbol) -> str:
    """Baostock format, e.g. ``sh.600519``."""
    item = _coerce(symbol)
    return f"{item.exchange.lower()}.{item.code}"
