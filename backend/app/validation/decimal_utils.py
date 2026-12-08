"""Strict Decimal parsing and ISO 4217 currency precision utilities."""

import re
from decimal import Decimal, InvalidOperation
from typing import Any

CURRENCY_DECIMALS: dict[str, int] = {
    "BHD": 3,
    "CLP": 0,
    "IQD": 3,
    "ISK": 0,
    "JOD": 3,
    "JPY": 0,
    "KRW": 0,
    "KWD": 3,
    "LYD": 3,
    "OMR": 3,
    "TND": 3,
    "VND": 0,
}

ISO_4217_CURRENCIES: frozenset[str] = frozenset(
    {
        "AED",
        "AFN",
        "ALL",
        "AMD",
        "ANG",
        "AOA",
        "ARS",
        "AUD",
        "AWG",
        "AZN",
        "BAM",
        "BBD",
        "BDT",
        "BGN",
        "BHD",
        "BIF",
        "BMD",
        "BND",
        "BOB",
        "BRL",
        "BSD",
        "BTN",
        "BWP",
        "BYN",
        "BZD",
        "CAD",
        "CDF",
        "CHF",
        "CLP",
        "CNY",
        "COP",
        "CRC",
        "CUP",
        "CVE",
        "CZK",
        "DJF",
        "DKK",
        "DOP",
        "DZD",
        "EGP",
        "ERN",
        "ETB",
        "EUR",
        "FJD",
        "FKP",
        "GBP",
        "GEL",
        "GHS",
        "GIP",
        "GMD",
        "GNF",
        "GTQ",
        "GYD",
        "HKD",
        "HNL",
        "HRK",
        "HTG",
        "HUF",
        "IDR",
        "ILS",
        "INR",
        "IQD",
        "IRR",
        "ISK",
        "JMD",
        "JOD",
        "JPY",
        "KES",
        "KGS",
        "KHR",
        "KMF",
        "KPW",
        "KRW",
        "KWD",
        "KYD",
        "KZT",
        "LAK",
        "LBP",
        "LKR",
        "LRD",
        "LSL",
        "LYD",
        "MAD",
        "MDL",
        "MGA",
        "MKD",
        "MMK",
        "MNT",
        "MOP",
        "MRU",
        "MUR",
        "MVR",
        "MWK",
        "MXN",
        "MYR",
        "MZN",
        "NAD",
        "NGN",
        "NIO",
        "NOK",
        "NPR",
        "NZD",
        "OMR",
        "PAB",
        "PEN",
        "PGK",
        "PHP",
        "PKR",
        "PLN",
        "PYG",
        "QAR",
        "RON",
        "RSD",
        "RUB",
        "RWF",
        "SAR",
        "SBD",
        "SCR",
        "SDG",
        "SEK",
        "SGD",
        "SHP",
        "SLE",
        "SOS",
        "SRD",
        "SSP",
        "STN",
        "SYP",
        "SZL",
        "THB",
        "TJS",
        "TMT",
        "TND",
        "TOP",
        "TRY",
        "TTD",
        "TWD",
        "TZS",
        "UAH",
        "UGX",
        "USD",
        "UYU",
        "UZS",
        "VES",
        "VND",
        "VUV",
        "WST",
        "XAF",
        "XCD",
        "XOF",
        "XPF",
        "YER",
        "ZAR",
        "ZMW",
        "ZWL",
    }
)

_CURRENCY_PREFIX_RE = re.compile(r"^([$€£¥₹])\s*(.+)$")
_PLAIN_DECIMAL_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_GROUPED_DECIMAL_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")


class InvalidDecimalError(ValueError):
    """Raised when a value cannot be parsed strictly as a finite Decimal."""


def get_currency_decimals(currency: str | None) -> int:
    """Return maximum allowed fractional decimal places for an ISO 4217 currency."""
    if not currency:
        return 2
    return CURRENCY_DECIMALS.get(currency.strip().upper(), 2)


def count_decimal_places(value: Decimal) -> int:
    """Return the number of fractional decimal places represented by a Decimal."""
    if not value.is_finite():
        raise InvalidDecimalError("Non-finite Decimal is not allowed.")
    exp = value.as_tuple().exponent
    if not isinstance(exp, int):
        raise InvalidDecimalError("Non-finite Decimal exponent.")
    return max(0, -exp)


def parse_strict_decimal(
    raw: Any,
    *,
    allow_negative: bool = False,
    max_decimals: int | None = None,
) -> Decimal:
    """Parse Decimal/int/str into a finite Decimal without ever using float."""
    if raw is None or isinstance(raw, bool):
        raise InvalidDecimalError("Missing or boolean value cannot be parsed as Decimal.")
    if isinstance(raw, float):
        raise InvalidDecimalError("Float values are forbidden for monetary/numeric precision.")

    if isinstance(raw, Decimal):
        val = raw
    elif isinstance(raw, int):
        val = Decimal(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise InvalidDecimalError("Empty string cannot be parsed as Decimal.")
        if text.lower() in {
            "nan",
            "+nan",
            "-nan",
            "inf",
            "+inf",
            "-inf",
            "infinity",
            "+infinity",
            "-infinity",
        }:
            raise InvalidDecimalError(f"Non-finite numeric literal: {raw!r}")

        sign = ""
        if text[0] in "+-":
            sign = text[0]
            text = text[1:].strip()

        prefix_match = _CURRENCY_PREFIX_RE.match(text)
        if prefix_match:
            text = prefix_match.group(2).strip()

        if sign == "" and text and text[0] in "+-":
            sign = text[0]
            text = text[1:].strip()

        candidate = f"{sign}{text}"
        if not (_PLAIN_DECIMAL_RE.match(candidate) or _GROUPED_DECIMAL_RE.match(candidate)):
            raise InvalidDecimalError(f"Invalid or ambiguous numeric format: {raw!r}")

        normalized = candidate.replace(",", "")
        try:
            val = Decimal(normalized)
        except InvalidOperation as exc:
            raise InvalidDecimalError(f"Invalid decimal literal: {raw!r}") from exc
    else:
        raise InvalidDecimalError(f"Unsupported type for Decimal parsing: {type(raw).__name__}")

    if not val.is_finite():
        raise InvalidDecimalError("Non-finite Decimal (NaN/Inf) is not allowed.")
    if not allow_negative and val < Decimal("0"):
        raise InvalidDecimalError(f"Negative value {val} is not allowed.")
    if max_decimals is not None and count_decimal_places(val) > max_decimals:
        raise InvalidDecimalError(f"Value {val} exceeds maximum {max_decimals} decimal places.")
    return val
