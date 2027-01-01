"""Offline Sovereign Gold Bond tranche table and issue details.

The tranche details live in `sgb_tranches.csv`, shipped inside the package, keyed by ISIN. They are
worked out from the ISIN whenever needed and are not copied into the database. An instrument's own
`metadata` is read only where the table has nothing (an unknown ISIN whose details the user
entered), so the built-in table wins wherever it has a value.

The NSE capital-market circular CMTR/32540 (9 June 2016) says trading in Sovereign Gold Bonds is
"inclusive of accrued interest i.e. dirty price". Purchase costs and sale proceeds include it too, so
holdings are valued at the published close as it is, with no accrued coupon taken out.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from importlib.resources import files

ZERO = Decimal("0")
# Only series 2015-I is the Sovereign Gold Bond Scheme, 2015 (the later FY 2015-16 tranches were
# notified under separate titles; issue #23 fix round).
SGB_2015_SCHEME_SERIES = frozenset({"2015-I"})


@dataclass(frozen=True, slots=True)
class SgbTranche:
    """One row of the built-in RBI/NSE/BSE tranche table."""

    isin: str
    nse_symbol: str
    series_name: str
    issue_date: date
    maturity_date: date
    issue_price_per_gram: Decimal
    coupon_pct: Decimal
    source_issue: str
    source_isin: str


@dataclass(frozen=True, slots=True)
class SgbDetails:
    """Effective details of one SGB: the built-in row where present, else user metadata."""

    isin: str | None
    issue_date: date | None
    maturity_date: date | None
    face_value: Decimal | None
    coupon_pct: Decimal | None
    nse_symbol: str | None = None
    series_name: str | None = None
    source_issue: str | None = None
    source_isin: str | None = None
    from_builtin_table: bool = False
    has_user_details: bool = False

    @property
    def complete(self) -> bool:
        return all(
            value is not None
            for value in (self.issue_date, self.maturity_date, self.face_value, self.coupon_pct)
        )

    @property
    def is_2015_scheme(self) -> bool | None:
        """True for the 2015 Scheme tranches, False for a known later series, None if unknown."""
        if not self.series_name:
            return None
        return self.series_name in SGB_2015_SCHEME_SERIES


def _parse_date(value: object) -> date | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and parsed >= ZERO else None


@lru_cache(maxsize=1)
def load_sgb_table() -> dict[str, SgbTranche]:
    """Load the shipped tranche table keyed by ISIN."""

    text = files("chavanni.core").joinpath("sgb_tranches.csv").read_text(encoding="utf-8-sig")
    out: dict[str, SgbTranche] = {}
    for row in csv.DictReader(io.StringIO(text)):
        isin = (row.get("isin") or "").strip().upper()
        if not isin:
            continue
        issue = _parse_date(row.get("issue_date"))
        maturity = _parse_date(row.get("maturity_date"))
        price = _parse_decimal(row.get("issue_price_per_gram"))
        coupon = _parse_decimal(row.get("coupon_pct"))
        if issue is None or maturity is None or price is None or coupon is None:
            raise ValueError(f"Invalid SGB tranche row for ISIN {isin}")
        out[isin] = SgbTranche(
            isin=isin,
            nse_symbol=(row.get("nse_symbol") or "").strip(),
            series_name=(row.get("series_name") or "").strip(),
            issue_date=issue,
            maturity_date=maturity,
            issue_price_per_gram=price,
            coupon_pct=coupon,
            source_issue=(row.get("source_issue") or "").strip(),
            source_isin=(row.get("source_isin") or "").strip(),
        )
    return out


def tranche_for_isin(isin: str | None) -> SgbTranche | None:
    clean = (isin or "").strip().upper()
    if not clean:
        return None
    return load_sgb_table().get(clean)


def tranche_for_symbol(symbol: str | None) -> SgbTranche | None:
    """The tranche with this NSE symbol, also written with its series (SGBFEB24-GB)."""
    clean = (symbol or "").strip().upper().partition("-")[0]
    if not clean:
        return None
    return next((t for t in load_sgb_table().values() if t.nse_symbol == clean), None)


def _metadata_sgb_values(metadata: Mapping[str, object] | None) -> dict[str, object]:
    """Read user-entered SGB details from instrument metadata (unknown ISINs only)."""

    meta = metadata if isinstance(metadata, Mapping) else {}
    issue = meta.get("issue_date")
    maturity = meta.get("maturity_date")
    face = meta.get("face_value")
    if face is None:
        face = meta.get("issue_price_per_gram")
    coupon = meta.get("coupon_pct")
    if coupon is None:
        coupon = meta.get("coupon")
    has_user_details = any(
        value not in (None, "") for value in (issue, maturity, face, coupon)
    )
    return {
        "issue_date": _parse_date(issue),
        "maturity_date": _parse_date(maturity),
        "face_value": _parse_decimal(face),
        "coupon_pct": _parse_decimal(coupon),
        "has_user_details": has_user_details,
    }


def effective_sgb_details(
    isin: str | None,
    metadata: Mapping[str, object] | None = None,
) -> SgbDetails:
    """Effective tranche details for an SGB: table first, user metadata only where it is absent."""

    clean_isin = (isin or "").strip().upper() or None
    row = tranche_for_isin(clean_isin)
    user = _metadata_sgb_values(metadata)
    if row is not None:
        # Every field the built-in table has wins; user metadata only fills a field it lacks.
        return SgbDetails(
            isin=clean_isin,
            issue_date=row.issue_date,
            maturity_date=row.maturity_date,
            face_value=row.issue_price_per_gram,
            coupon_pct=row.coupon_pct,
            nse_symbol=row.nse_symbol or None,
            series_name=row.series_name or None,
            source_issue=row.source_issue or None,
            source_isin=row.source_isin or None,
            from_builtin_table=True,
        )
    return SgbDetails(
        isin=clean_isin,
        issue_date=user["issue_date"],
        maturity_date=user["maturity_date"],
        face_value=user["face_value"],
        coupon_pct=user["coupon_pct"],
        has_user_details=bool(user["has_user_details"]),
    )
