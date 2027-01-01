"""Interactive Brokers (IBKR) Activity Statement CSV parser.

Built in two layers so a future Flex Query XML reader can reuse the same normalization:
1. Section reader (`_read_activity_csv`) decodes an IBKR multi-section Activity Statement CSV
   into normalized dataclasses (`_IbkrStatementData`).
2. Statement builder (`_build_statement`) maps those dataclasses into Chavanni's `ParsedStatement`
   (broker account, instruments, BUY/SELL trades, dividends paired with withholding tax, open
   position snapshots, and held-out warnings for corporate actions or unsupported asset classes).

All amounts, prices, quantities, and commissions are parsed strictly as `Decimal`.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from chavanni.core.ingest.accounts import (
    IBKR_ACCOUNT_ID_RE,
    IBKR_INSTITUTION,
    account_key,
)
from chavanni.core.ingest.models import (
    MAX_FIELD_CHARS,
    IngestionError,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
    ParsedSnapshot,
    ParsedStatement,
    compute_dedup_key,
)
from chavanni.core.ingest.parsers.csv_guard import (
    CsvRecord,
    decode_head_text,
    decode_statement_text,
    read_csv_strict,
)
from chavanni.core.ingest.parsers.interface import Detection, Parser
from chavanni.core.ingest.parsers.us_shares import norm_heading, us_share
from chavanni.core.ledger.disclosure_rows import valid_isin
from chavanni.core.number_format import normalized_decimal

NAME = "ibkr"
IBKR_ACTIVITY_CSV = "ibkr_activity_csv"
PARSER_VERSION = "ibkr-activity-csv-v1"
IBKR_ACCOUNT_KIND = "broker"

_MAX_BYTES = 5 * 1024 * 1024
_ZERO = Decimal("0")
_CENT = Decimal("0.01")
_PROCEEDS_TOLERANCE = Decimal("0.05")
_MAX_DIVIDEND_TAX_RATE = Decimal("0.35")
_MAX_QUANTITY = Decimal("1e9")
_MAX_PRICE = Decimal("1e7")
_MAX_MONEY = Decimal("1e12")

_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-/ ]{0,19}$")
_NUMBER_RE = re.compile(r"^-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,10})?$")
_DIVIDEND_DESC_RE = re.compile(
    r"^\s*([A-Z0-9][A-Z0-9.\-]{0,19})\s*\(\s*([A-Z0-9]{12})\s*\)",
    re.IGNORECASE,
)
_DIVIDEND_NO_ISIN_RE = re.compile(r"^\s*([A-Z][A-Z0-9.\-]{0,11})\s+(?:cash|ordinary|qualified)\b", re.IGNORECASE)
_PERIOD_DATE_RE = re.compile(r"([A-Za-z]+ \d{1,2}, \d{4}|\d{4}-\d{2}-\d{2})")
_IBKR_HEAD_MARKER_RE = re.compile(
    r'^"?statement"?\s*,\s*"?header"?\s*,\s*"?field name"?\s*,\s*"?field value"?\b',
    re.IGNORECASE | re.MULTILINE,
)
_IBKR_ACCOUNT_HEAD_RE = re.compile(r'"?account information"?\s*,\s*"?header"?', re.IGNORECASE)
_IBKR_TRADES_HEAD_RE = re.compile(r'"?trades"?\s*,\s*"?header"?', re.IGNORECASE)

# Stock/ETF asset categories that Chavanni replays directly; everything else is surfaced as a
# held-out warning rather than silently misread or dropped.
_EQUITY_CATEGORIES = frozenset(
    {
        "stocks",
        "stock",
        "stk",
        "etfs",
        "etf",
        "equity and index stocks",
    }
)
_IGNORED_DATA_DISCRIMINATORS = frozenset({"subtotal", "total", "notes", "closedlot", "washsale"})
_KNOWN_SKIPPED_SECTIONS = frozenset(
    {
        "change in nav",
        "mark-to-market performance summary",
        "realized & unrealized performance summary",
        "net asset value",
        "cash report",
        "codes",
        "notes/legal notes",
        "fees",
        "interest",
        "interest accruals",
        "deposits & withdrawals",
        "mtm performance summary",
        "forex balances",
        "stock loan",
        "change in dividend accruals",
        "dividend accruals",
        "withholding tax accruals",
        "broker interest paid",
        "broker interest received",
    }
)
_HELD_OUT_TRADE_CODES = ("CA", "A", "EX")
_TRADE_CODE_LABELS = {
    "CA": "cancelled trade (Ca)",
    "A": "option assignment (A)",
    "EX": "option exercise (Ex)",
}
_DATE_FORMATS = ("%Y-%m-%d", "%Y%m%d", "%m/%d/%Y", "%d-%b-%Y", "%B %d, %Y", "%b %d, %Y")
_TIME_FORMATS = ("%H:%M:%S", "%H:%M", "%H%M%S", "%H%M")
_DEFAULT_COUNTRY_BY_CURRENCY = {"USD": "US", "INR": "IN", "GBP": "GB"}
# Withholding rows end "- TW Tax", sometimes followed by a note in parentheses.
_TAX_ROW_COUNTRY_RE = re.compile(r"\s-\s*([A-Z]{2})\s+Tax(?:\s*\([^()]*\))*$", re.IGNORECASE)
# "Split 2 for 1"; the number keeps a company named "... Split ..." from matching.
_SPLIT_RE = re.compile(r"\bsplit\s+\d", re.IGNORECASE)


# --- Shared IBKR normalized model (reusable by a future Flex Query XML reader) ---------------------


@dataclass(frozen=True, slots=True)
class _IbkrInstrumentInfo:
    symbol: str
    description: str
    conid: str | None
    security_id: str | None
    listing_exchange: str | None
    asset_category: str
    security_type: str | None = None


@dataclass(frozen=True, slots=True)
class _IbkrTrade:
    trade_date: date
    settle_date: date | None
    symbol: str
    asset_category: str
    currency: str
    quantity: Decimal  # signed: >0 buy, <0 sell
    price: Decimal
    proceeds: Decimal | None
    commission: Decimal
    order_codes: str
    description: str
    line: int
    discriminator: str = "order"
    exec_time: str | None = None


@dataclass(frozen=True, slots=True)
class _IbkrCashEvent:
    pay_date: date
    symbol: str | None
    isin: str | None
    currency: str
    amount: Decimal
    description: str
    line: int


@dataclass(frozen=True, slots=True)
class _IbkrPosition:
    symbol: str
    asset_category: str
    currency: str
    quantity: Decimal
    position_value: Decimal | None
    line: int


@dataclass(frozen=True, slots=True)
class _IbkrCorporateAction:
    action_date: date | None
    symbol: str | None
    asset_category: str
    currency: str
    description: str
    line: int


@dataclass(slots=True)
class _IbkrStatementData:
    account_id: str
    period_start: date | None = None
    period_end: date | None = None
    instruments: dict[str, _IbkrInstrumentInfo] = field(default_factory=dict)
    instrument_isin_conflicts: set[str] = field(default_factory=set)
    trades: list[_IbkrTrade] = field(default_factory=list)
    dividends: list[_IbkrCashEvent] = field(default_factory=list)
    withholding_taxes: list[_IbkrCashEvent] = field(default_factory=list)
    positions: list[_IbkrPosition] = field(default_factory=list)
    corporate_actions: list[_IbkrCorporateAction] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    info_notes: list[str] = field(default_factory=list)


# --- Parsing helpers -------------------------------------------------------------------------------


def _clean_text(val: object) -> str:
    text = " ".join(str(val or "").split())
    return text[:MAX_FIELD_CHARS]


def _parse_decimal(raw: str, *, field_name: str, line: int, allow_blank: bool = False) -> Decimal | None:
    text = raw.strip()
    if not text or text in ("-", "--"):
        if allow_blank:
            return None
        raise IngestionError(f"IBKR CSV line {line}: missing {field_name}.")
    if not _NUMBER_RE.fullmatch(text):
        raise IngestionError(f"IBKR CSV line {line}: invalid {field_name} value.")
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation as exc:
        raise IngestionError(f"IBKR CSV line {line}: invalid {field_name} value.") from exc


def _parse_date(raw: str, *, field_name: str, line: int, allow_blank: bool = False) -> date | None:
    text = raw.strip()
    if not text or text in ("-", "--"):
        if allow_blank:
            return None
        raise IngestionError(f"IBKR CSV line {line}: missing {field_name}.")
    # Trade Date/Time values look like "2025-05-06, 10:15:23" or "2025-05-06;101523",
    # while full dates may look like "February 10, 2026".
    date_part = text.split(";", 1)[0].strip()
    if date_part.count(",") >= 2:
        date_part = date_part.rsplit(",", 1)[0].strip()
    elif "," in date_part:
        left, right = date_part.split(",", 1)
        if not re.fullmatch(r"\d{4}", right.strip()):
            date_part = left.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(date_part, fmt).date()
        except ValueError:
            continue
    raise IngestionError(f"IBKR CSV line {line}: unrecognized {field_name} format.")


def _parse_trade_datetime(raw: str, *, field_name: str, line: int) -> tuple[date, str | None]:
    """Parse an IBKR trade `Date/Time` cell into `(trade_date, iso_exec_time_or_None)`."""
    text = raw.strip()
    if not text or text in ("-", "--"):
        raise IngestionError(f"IBKR CSV line {line}: missing {field_name}.")
    if ";" in text:
        date_part, time_part = text.split(";", 1)
        trade_date = _parse_date(date_part, field_name=field_name, line=line)
        time_raw = time_part.strip()
    elif text.count(",") >= 2:
        # e.g. "February 10, 2026, 09:30:00"
        date_part, time_part = text.rsplit(",", 1)
        trade_date = _parse_date(date_part, field_name=field_name, line=line)
        time_raw = time_part.strip()
    elif "," in text:
        # Either "2026-02-10, 09:30:00" (date + time) or "February 10, 2026" (date only).
        left, right = text.split(",", 1)
        if re.fullmatch(r"\d{4}", right.strip()):
            trade_date = _parse_date(text, field_name=field_name, line=line)
            time_raw = ""
        else:
            trade_date = _parse_date(left, field_name=field_name, line=line)
            time_raw = right.strip()
    else:
        parts = text.split(None, 1)
        trade_date = _parse_date(parts[0], field_name=field_name, line=line)
        time_raw = parts[1].strip() if len(parts) > 1 else ""
    assert trade_date is not None
    if not time_raw:
        return trade_date, None
    # Strip trailing timezone abbreviation or fractional seconds if present.
    time_token = time_raw.split()[0].split(".", 1)[0].strip()
    for fmt in _TIME_FORMATS:
        try:
            parsed_t = datetime.strptime(time_token, fmt).time()
            return trade_date, f"{trade_date.isoformat()}T{parsed_t.strftime('%H:%M:%S')}"
        except ValueError:
            continue
    return trade_date, None


def _parse_period(raw: str) -> tuple[date | None, date | None]:
    matches = _PERIOD_DATE_RE.findall(raw or "")
    parsed: list[date] = []
    for token in matches[:2]:
        for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
            try:
                parsed.append(datetime.strptime(token, fmt).date())
                break
            except ValueError:
                continue
    if len(parsed) == 2:
        return parsed[0], parsed[1]
    if len(parsed) == 1:
        return parsed[0], parsed[0]
    return None, None


def _extract_symbol_isin(description: str) -> tuple[str | None, str | None]:
    """Extract `(symbol, isin)` from IBKR dividend/withholding description text."""
    text = _clean_text(description)
    match = _DIVIDEND_DESC_RE.match(text)
    if match:
        symbol = match.group(1).upper()
        cand_isin = valid_isin(match.group(2))
        return symbol, cand_isin
    match_plain = _DIVIDEND_NO_ISIN_RE.match(text)
    if match_plain:
        return match_plain.group(1).upper(), None
    return None, None


def _is_equity_category(category: str) -> bool:
    return norm_heading(category) in _EQUITY_CATEGORIES


def _code_tokens(order_codes: str) -> set[str]:
    return {tok.upper() for tok in re.split(r"[;,\s]+", order_codes.strip()) if tok}


def _special_trade_code(order_codes: str) -> str | None:
    tokens = _code_tokens(order_codes)
    for code in _HELD_OUT_TRADE_CODES:
        if code in tokens:
            return code
    return None


def _proceeds_matches(trade: _IbkrTrade) -> bool:
    if trade.proceeds is None:
        return True
    expected = -trade.quantity * trade.price
    # Check sign independently of tolerance so tiny fractional trades cannot pass inverted.
    if (expected < _ZERO and trade.proceeds >= _ZERO) or (
        expected > _ZERO and trade.proceeds <= _ZERO
    ):
        return False
    return abs(trade.proceeds - expected) <= _PROCEEDS_TOLERANCE


def _is_suppressing_order(trade: _IbkrTrade) -> bool:
    """Return True if an `Order` row is valid enough to suppress matching `Trade` fills."""
    if not _SYMBOL_RE.fullmatch(trade.symbol.upper()):
        return False
    if _special_trade_code(trade.order_codes) is not None:
        return False
    if trade.quantity == _ZERO or trade.commission > _ZERO or trade.price <= _ZERO:
        return False
    codes = _code_tokens(trade.order_codes)
    has_o = "O" in codes
    has_c = "C" in codes
    if (has_o and has_c) or (trade.quantity < _ZERO and has_o) or (trade.quantity > _ZERO and has_c):
        return False
    qty = abs(trade.quantity)
    fees = -trade.commission
    if (
        qty > _MAX_QUANTITY
        or trade.price > _MAX_PRICE
        or fees > _MAX_MONEY
        or qty * trade.price > _MAX_MONEY
    ):
        return False
    return _proceeds_matches(trade)


def _cancel_dividend_reversals(
    divs: list[_IbkrCashEvent],
) -> tuple[list[_IbkrCashEvent], bool]:
    """Cancel exact `(pos, neg)` dividend reversals; return `(survivors, ambiguous)`."""
    if not any(d.amount < _ZERO for d in divs):
        return list(divs), False
    positives = [d for d in divs if d.amount > _ZERO]
    negatives = [d for d in divs if d.amount < _ZERO]
    used_pos: set[int] = set()
    for neg in negatives:
        target = -neg.amount
        match_idx = next(
            (i for i, pos in enumerate(positives) if i not in used_pos and pos.amount == target),
            None,
        )
        if match_idx is None:
            return [], True
        used_pos.add(match_idx)
    survivors = [pos for i, pos in enumerate(positives) if i not in used_pos]
    return survivors, False


def _select_active_trades(
    trades: list[_IbkrTrade],
    warnings: list[str],
) -> list[_IbkrTrade]:
    """Suppress `Trade` fills only when matching `Order` rows cover them."""
    grouped: dict[tuple[str, date, str, int], list[_IbkrTrade]] = defaultdict(list)
    active_ids: set[int] = set()
    for trade in trades:
        if not _is_equity_category(trade.asset_category):
            active_ids.add(id(trade))
            continue
        side = 1 if trade.quantity > _ZERO else -1 if trade.quantity < _ZERO else 0
        key = (trade.symbol.upper(), trade.trade_date, trade.currency.upper(), side)
        grouped[key].append(trade)

    for key, group in grouped.items():
        orders = [t for t in group if t.discriminator == "order" and _is_suppressing_order(t)]
        held_out_orders = [
            t for t in group if t.discriminator == "order" and not _is_suppressing_order(t)
        ]
        fills = [t for t in group if t.discriminator != "order"]
        # Always keep held-out/invalid Order rows so their own warnings still fire,
        # without letting them suppress valid Trade fills.
        for t in held_out_orders:
            active_ids.add(id(t))
        if not orders or not fills:
            for t in (*orders, *fills):
                active_ids.add(id(t))
            continue
        for t in orders:
            active_ids.add(id(t))
        order_total = sum((t.quantity for t in orders), _ZERO)
        fill_total = sum((t.quantity for t in fills), _ZERO)
        if order_total != fill_total:
            symbol, trade_date, currency, _side = key
            for t in fills:
                if currency == "USD":
                    warnings.append(
                        f"Line {t.line} ({symbol} on {trade_date.isoformat()}) was held out: "
                        "individual Trade fill does not match the day's Order total; check for "
                        "missing or extra fills by hand."
                    )

    return [t for t in trades if id(t) in active_ids]


def _resolve_instrument(
    symbol: str,
    currency: str,
    info: _IbkrInstrumentInfo | None,
    *,
    fallback_isin: str | None = None,
) -> ParsedInstrument:
    sym = symbol.strip().upper()
    ccy = currency.strip().upper() or "USD"
    isin = valid_isin(info.security_id) if info and info.security_id else None
    if isin is None and fallback_isin:
        isin = valid_isin(fallback_isin)
    is_etf = bool(
        info
        and (
            norm_heading(info.asset_category) in ("etf", "etfs")
            or norm_heading(info.security_type or "") == "etf"
        )
    )
    kind = "etf" if is_etf else "equity"
    exchange = info.listing_exchange.upper() if info and info.listing_exchange else None
    name = info.description if info and info.description else sym
    indian_listed = bool(isin and isin.startswith("IN")) or exchange in ("NSE", "BSE")
    if isin is None and ccy == "USD" and not indian_listed:
        base = us_share(sym)
        if name != sym or kind != "equity" or exchange:
            return ParsedInstrument(
                instrument_key=base.instrument_key,
                kind=kind,
                isin=None,
                amfi_code=None,
                ticker=base.ticker,
                exchange=exchange,
                name=name,
                currency="USD",
                metadata={"indian_listed": False},
            )
        return base
    inst_key = isin if isin else f"{kind.upper()}:{sym}" if ccy == "USD" else f"{kind.upper()}:{ccy}:{sym}"
    metadata: dict[str, Any] = {"indian_listed": indian_listed}
    if info and info.conid:
        metadata["ibkr_conid"] = info.conid
    return ParsedInstrument(
        instrument_key=inst_key,
        kind=kind,
        isin=isin,
        amfi_code=None,
        ticker=sym,
        exchange=exchange,
        name=name,
        currency=ccy,
        metadata=metadata,
    )


def _tax_country(currency: str, isin: str | None, taxes: list[_IbkrCashEvent]) -> tuple[str | None, bool]:
    """Return `(country, unclear)` for the tax withheld on one dividend."""
    # An ADR has a US ISIN but foreign tax, so the country named on the tax row comes first.
    totals: dict[str | None, Decimal] = defaultdict(Decimal)
    for tax in taxes:
        match = _TAX_ROW_COUNTRY_RE.search(tax.description)
        totals[match.group(1).upper() if match else None] += tax.amount
    if any(code is not None for code in totals):
        # A country whose charges were all reversed took no tax.
        left = [code for code, total in totals.items() if total != _ZERO]
        if len(left) == 1 and left[0] is not None:
            return left[0], False
        return None, True
    if isin and len(isin) >= 2 and isin[:2].isalpha():
        return isin[:2].upper(), False
    return _DEFAULT_COUNTRY_BY_CURRENCY.get(currency.upper()), False


# --- Shared normalization -> ParsedStatement -------------------------------------------------------


def _build_statement(data: _IbkrStatementData) -> ParsedStatement:
    acc_id = data.account_id.strip().upper()
    if not acc_id or not IBKR_ACCOUNT_ID_RE.fullmatch(acc_id):
        raise IngestionError(
            "This IBKR statement does not include a valid account ID in Account Information."
        )
    acc_key = account_key(IBKR_ACCOUNT_KIND, IBKR_INSTITUTION, acc_id)
    account = ParsedAccount(
        account_key=acc_key,
        kind=IBKR_ACCOUNT_KIND,
        institution=IBKR_INSTITUTION,
        external_id=acc_id,
        detected_pan=None,
        coverage_start=data.period_start,
        coverage_end=data.period_end,
    )
    instruments: dict[str, ParsedInstrument] = {}
    events: list[ParsedEvent] = []
    snapshots: list[ParsedSnapshot] = []
    warnings = list(data.warnings)
    info_notes = list(data.info_notes)
    occurrences: Counter[str] = Counter()

    def ensure_instrument(symbol: str, currency: str, *, isin: str | None = None) -> ParsedInstrument:
        sym = symbol.strip().upper()
        info = data.instruments.get(sym)
        inst = _resolve_instrument(sym, currency, info, fallback_isin=isin)
        existing = instruments.get(inst.instrument_key)
        if existing is None:
            instruments[inst.instrument_key] = inst
            return inst
        return existing

    # Detect conflicting valid ISINs across Financial Instrument Information and USD cash rows
    # before registering instruments or attributing dividends/withholding tax.
    conflicting_symbols: set[str] = set(data.instrument_isin_conflicts)
    info_isins: dict[str, str] = {}
    for sym_key, info in data.instruments.items():
        if sym_key in conflicting_symbols:
            continue
        isin = valid_isin(info.security_id) if info.security_id else None
        if isin:
            info_isins[sym_key] = isin

    cash_isins_by_symbol: dict[str, set[str]] = defaultdict(set)
    for cash_ev in (*data.dividends, *data.withholding_taxes):
        if cash_ev.currency.upper() == "USD" and cash_ev.symbol and cash_ev.isin:
            cash_isins_by_symbol[cash_ev.symbol.upper()].add(cash_ev.isin)

    cash_conflict_symbols: set[str] = set()
    for sym, cash_isins in sorted(cash_isins_by_symbol.items()):
        known_isin = info_isins.get(sym)
        all_isins = set(cash_isins)
        if known_isin:
            all_isins.add(known_isin)
        if len(all_isins) > 1:
            cash_conflict_symbols.add(sym)
            warnings.append(
                f"Conflicting ISINs found for {sym} ({', '.join(sorted(all_isins))}); "
                "affected dividend and withholding tax rows were held out for manual review."
            )
            continue
        if sym in conflicting_symbols:
            continue
        only_isin = next(iter(cash_isins))
        info = data.instruments.get(sym)
        if info is None:
            data.instruments[sym] = _IbkrInstrumentInfo(
                symbol=sym,
                description=sym,
                conid=None,
                security_id=only_isin,
                listing_exchange=None,
                asset_category="Stocks",
            )
        elif sym not in info_isins:
            data.instruments[sym] = _IbkrInstrumentInfo(
                symbol=info.symbol,
                description=info.description,
                conid=info.conid,
                security_id=only_isin,
                listing_exchange=info.listing_exchange,
                asset_category=info.asset_category,
                security_type=info.security_type,
            )

    # Suppress `Trade` fills only when matching `Order` rows on the same
    # (symbol, trade_date, currency, side) cover them.
    active_trades = _select_active_trades(data.trades, warnings)

    for trade in active_trades:
        if not _is_equity_category(trade.asset_category):
            warnings.append(
                f"Line {trade.line} ({trade.asset_category} {trade.symbol} on "
                f"{trade.trade_date.isoformat()}) was not imported: only stocks and ETFs are supported."
            )
            continue
        if not _SYMBOL_RE.fullmatch(trade.symbol.upper()):
            warnings.append(
                f"Line {trade.line} (trade on {trade.trade_date.isoformat()}) was not imported: "
                "unrecognized symbol."
            )
            continue
        if trade.symbol.upper() in conflicting_symbols:
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was held "
                "out: conflicting ISINs in Financial Instrument Information."
            )
            continue
        if trade.currency.upper() != "USD":
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was not "
                f"imported: only USD trades are supported in v1 (found {trade.currency.upper() or 'blank'})."
            )
            continue
        special_code = _special_trade_code(trade.order_codes)
        if special_code is not None:
            label = _TRADE_CODE_LABELS.get(special_code, special_code)
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was held "
                f"out: {label} should be checked and entered by hand."
            )
            continue
        if trade.quantity == _ZERO:
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was not "
                "imported: zero quantity."
            )
            continue
        codes = _code_tokens(trade.order_codes)
        has_o = "O" in codes
        has_c = "C" in codes
        if has_o and has_c:
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was held "
                "out: mixed opening and closing codes (C;O) should be entered by hand."
            )
            continue
        if trade.quantity < _ZERO and has_o:
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was held "
                "out: short sale (O) is not supported."
            )
            continue
        if trade.quantity > _ZERO and has_c:
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was held "
                "out: buy-to-cover trade (C) is not supported."
            )
            continue
        if trade.commission > _ZERO:
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was held "
                "out: positive commission/fee rebate needs to be entered by hand."
            )
            continue
        if trade.price <= _ZERO:
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was not "
                "imported: non-positive trade price."
            )
            continue
        qty = abs(trade.quantity)
        price = trade.price
        # In IBKR statements, commissions paid are negative (e.g. -1.70); normalize to positive fees.
        fees = -trade.commission
        if qty > _MAX_QUANTITY or price > _MAX_PRICE or fees > _MAX_MONEY:
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was not "
                "imported: amount or quantity out of range."
            )
            continue
        computed_amount = qty * price
        if computed_amount > _MAX_MONEY:
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was not "
                "imported: trade total out of range."
            )
            continue
        if not _proceeds_matches(trade):
            warnings.append(
                f"Line {trade.line} ({trade.symbol} on {trade.trade_date.isoformat()}) was not "
                "imported: reported proceeds do not match -quantity × price."
            )
            continue
        # Prefer IBKR's exact reported Proceeds when present and consistent with -qty × price,
        # so totals match Cash Report and Cost Basis even when T. Price is rounded.
        amount = abs(trade.proceeds) if trade.proceeds is not None else computed_amount
        event_type = "BUY" if trade.quantity > _ZERO else "SELL"
        inst = ensure_instrument(trade.symbol, trade.currency)
        detail: dict[str, Any] = {}
        if trade.order_codes:
            detail["ibkr_codes"] = trade.order_codes
        if trade.exec_time:
            detail["order_execution_time"] = trade.exec_time
        dedup = compute_dedup_key(
            event_type=event_type,
            instrument_key=inst.instrument_key,
            trade_date=trade.trade_date,
            quantity=qty,
            amount=amount,
            external_ref=f"IBKR:{acc_id}:FEES:{normalized_decimal(fees)}",
            currency=trade.currency.upper(),
        )
        occ = occurrences[dedup]
        occurrences[dedup] += 1
        events.append(
            ParsedEvent(
                account_key=acc_key,
                instrument_key=inst.instrument_key,
                event_type=event_type,
                trade_date=trade.trade_date,
                settle_date=trade.settle_date,
                quantity=qty,
                price=price,
                amount=amount,
                fees=fees,
                currency=trade.currency.upper(),
                dedup_key=dedup,
                occurrence_index=occ,
                detail=detail,
                description=trade.description,
            )
        )

    # Group USD withholding taxes by (symbol, pay_date, currency) to attach cleanly to dividends.
    tax_groups: dict[tuple[str, date, str], list[_IbkrCashEvent]] = defaultdict(list)
    unmatched_taxes: list[_IbkrCashEvent] = []
    for tax in data.withholding_taxes:
        ccy = tax.currency.upper()
        if ccy != "USD":
            warnings.append(
                f"Line {tax.line} (withholding tax on {tax.pay_date.isoformat()}) was not "
                f"imported: only USD rows are supported in v1 (found {ccy or 'blank'})."
            )
            continue
        if tax.symbol:
            sym = tax.symbol.upper()
            if sym in conflicting_symbols or sym in cash_conflict_symbols:
                continue
            tax_groups[(sym, tax.pay_date, ccy)].append(tax)
        else:
            unmatched_taxes.append(tax)

    used_tax_keys: set[tuple[str, date, str]] = set()
    div_groups: dict[tuple[str, date, str], list[_IbkrCashEvent]] = defaultdict(list)
    for div in data.dividends:
        ccy = div.currency.upper()
        if ccy != "USD":
            warnings.append(
                f"Line {div.line} (dividend on {div.pay_date.isoformat()}) was not imported: "
                f"only USD rows are supported in v1 (found {ccy or 'blank'})."
            )
            continue
        if not div.symbol:
            warnings.append(
                f"Line {div.line} (dividend on {div.pay_date.isoformat()}) was not imported: "
                "could not identify the symbol from its description."
            )
            continue
        sym = div.symbol.upper()
        if sym in conflicting_symbols or sym in cash_conflict_symbols:
            continue
        if div.amount == _ZERO or abs(div.amount) > _MAX_MONEY:
            warnings.append(
                f"Line {div.line} ({div.symbol} dividend on {div.pay_date.isoformat()}) was not "
                "imported: zero or out-of-range dividend amount."
            )
            continue
        div_groups[(sym, div.pay_date, ccy)].append(div)

    for key, raw_divs in sorted(div_groups.items(), key=lambda kv: (kv[0][1], kv[0][0], kv[0][2])):
        symbol, pay_date, currency = key
        taxes = tax_groups.get(key, [])
        divs, ambiguous = _cancel_dividend_reversals(raw_divs)
        if ambiguous:
            if taxes:
                used_tax_keys.add(key)
            warnings.append(
                f"Dividend reversal for {symbol} on {pay_date.isoformat()} could not be matched "
                "cleanly; the affected dividend and tax rows were held out for manual review."
            )
            continue
        if not divs:
            # All dividend rows cancelled out exactly. If tax also nets to zero, consume it cleanly.
            if taxes and sum((t.amount for t in taxes), _ZERO) == _ZERO:
                used_tax_keys.add(key)
            continue
        if taxes:
            used_tax_keys.add(key)
        # In IBKR statements, withholding tax is negative and reversals/refunds are positive.
        net_tax = -sum((t.amount for t in taxes), _ZERO)
        paired_tax = _ZERO
        if len(divs) == 1 and taxes:
            if _ZERO <= net_tax <= divs[0].amount * _MAX_DIVIDEND_TAX_RATE:
                paired_tax = net_tax
            else:
                warnings.append(
                    f"Withholding tax for {symbol} on {pay_date.isoformat()} could not be paired "
                    "automatically; check and enter the tax by hand."
                )
        elif len(divs) > 1 and taxes:
            warnings.append(
                f"Multiple {symbol} dividends share {pay_date.isoformat()} with withholding tax; "
                "enter the tax split by hand."
            )

        for idx, div in enumerate(divs):
            inst = ensure_instrument(symbol, currency, isin=div.isin)
            tax_amt = paired_tax if idx == 0 else _ZERO
            detail = {}
            if tax_amt > _ZERO:
                country, unclear = _tax_country(currency, inst.isin, taxes)
                detail = {
                    "foreign_tax_withheld": normalized_decimal(tax_amt),
                    "dividend_tax_date": pay_date.isoformat(),
                }
                if country:
                    detail["dividend_tax_country"] = country
                if unclear:
                    warnings.append(
                        f"Tax country for {symbol} on {pay_date.isoformat()} is not clear from the "
                        "withholding tax rows; fill in the tax country by hand."
                    )
            dedup = compute_dedup_key(
                event_type="DIVIDEND",
                instrument_key=inst.instrument_key,
                trade_date=pay_date,
                quantity=_ZERO,
                amount=div.amount,
                external_ref=f"IBKR:{acc_id}:TAX:{normalized_decimal(tax_amt)}",
                currency=currency,
            )
            occ = occurrences[dedup]
            occurrences[dedup] += 1
            events.append(
                ParsedEvent(
                    account_key=acc_key,
                    instrument_key=inst.instrument_key,
                    event_type="DIVIDEND",
                    trade_date=pay_date,
                    settle_date=None,
                    quantity=_ZERO,
                    price=_ZERO,
                    amount=div.amount,
                    fees=_ZERO,
                    currency=currency,
                    dedup_key=dedup,
                    occurrence_index=occ,
                    detail=detail,
                    description=div.description,
                )
            )

    for key, taxes in sorted(tax_groups.items(), key=lambda kv: (kv[0][1], kv[0][0], kv[0][2])):
        if key in used_tax_keys:
            continue
        for tax in taxes:
            warnings.append(
                f"Line {tax.line} (withholding tax for {key[0]} on {key[1].isoformat()}) had no "
                "matching dividend row on the same date; check and enter it by hand."
            )
    for tax in unmatched_taxes:
        warnings.append(
            f"Line {tax.line} (withholding tax on {tax.pay_date.isoformat()}) could not be matched "
            "to a symbol; check and enter it by hand."
        )

    for ca in data.corporate_actions:
        day_label = ca.action_date.isoformat() if ca.action_date else "unknown date"
        sym_label = ca.symbol or "unknown symbol"
        warnings.append(
            f"Line {ca.line} corporate action for {sym_label} on {day_label} was held out: "
            "enter the split, bonus, or merger on the holding in Chavanni."
        )

    if data.period_end is not None:
        for pos in data.positions:
            if not _is_equity_category(pos.asset_category):
                continue
            if not _SYMBOL_RE.fullmatch(pos.symbol.upper()):
                continue
            ccy = pos.currency.upper()
            if ccy != "USD":
                warnings.append(
                    f"Line {pos.line} (open position for {pos.symbol.upper()}) was not imported: "
                    f"only USD positions are supported in v1 (found {ccy or 'blank'})."
                )
                continue
            if pos.quantity < _ZERO:
                warnings.append(
                    f"Line {pos.line} (open position for {pos.symbol.upper()}) was held out: "
                    "short/negative positions are not supported."
                )
                continue
            if pos.symbol.upper() in conflicting_symbols:
                warnings.append(
                    f"Line {pos.line} (open position for {pos.symbol.upper()}) was held out: "
                    "conflicting ISINs in Financial Instrument Information."
                )
                continue
            inst = ensure_instrument(pos.symbol, ccy)
            snapshots.append(
                ParsedSnapshot(
                    account_key=acc_key,
                    instrument_key=inst.instrument_key,
                    as_of=data.period_end,
                    reported_units=pos.quantity,
                    reported_value=pos.position_value,
                )
            )
    elif data.positions:
        info_notes.append(
            "Open Positions were skipped for reconciliation because the statement Period end date "
            "could not be read."
        )

    if not events and not snapshots and not warnings:
        raise IngestionError(
            "No supported stock or ETF trades, dividends, or open positions were found in this "
            "IBKR Activity Statement."
        )

    return ParsedStatement(
        source_kind=IBKR_ACTIVITY_CSV,
        parser_version=PARSER_VERSION,
        accounts=[account],
        instruments=instruments,
        events=events,
        snapshots=snapshots,
        warnings=warnings,
        info_notes=info_notes,
    )


# --- Activity Statement CSV section reader ---------------------------------------------------------


def _row_map(header: list[str], cells: list[str]) -> dict[str, str]:
    mapped: dict[str, str] = {}
    for idx, heading in enumerate(header):
        key = norm_heading(heading)
        if not key:
            continue
        mapped[key] = cells[idx].strip() if idx < len(cells) else ""
    return mapped


def _parse_trades_row(row: dict[str, str], line: int, warnings: list[str]) -> _IbkrTrade | None:
    disc = norm_heading(row.get("datadiscriminator", ""))
    if disc in _IGNORED_DATA_DISCRIMINATORS:
        return None
    if disc and disc not in ("order", "trade"):
        return None
    symbol = _clean_text(row.get("symbol", "")).upper()
    asset_category = _clean_text(row.get("asset category", ""))
    currency = _clean_text(row.get("currency", "")).upper()
    if not _is_equity_category(asset_category):
        dt = _parse_date(row.get("date/time", ""), field_name="trade date", line=line, allow_blank=True)
        warnings.append(
            f"Line {line} ({asset_category or 'non-equity'} {symbol or 'row'}"
            f"{f' on {dt.isoformat()}' if dt else ''}) was not imported: only stocks and ETFs are supported."
        )
        return None
    trade_date, exec_time = _parse_trade_datetime(
        row.get("date/time", ""), field_name="trade date", line=line
    )
    qty = _parse_decimal(row.get("quantity", ""), field_name="quantity", line=line)
    assert qty is not None
    price = _parse_decimal(row.get("t. price", "") or row.get("price", ""), field_name="price", line=line)
    assert price is not None
    proceeds = _parse_decimal(row.get("proceeds", ""), field_name="proceeds", line=line, allow_blank=True)
    commission = (
        _parse_decimal(
            row.get("comm/fee", "") or row.get("comm in usd", "") or row.get("commission", ""),
            field_name="commission",
            line=line,
            allow_blank=True,
        )
        or _ZERO
    )
    order_codes = _clean_text(row.get("code", ""))
    return _IbkrTrade(
        trade_date=trade_date,
        settle_date=None,
        symbol=symbol,
        asset_category=asset_category,
        currency=currency,
        quantity=qty,
        price=price,
        proceeds=proceeds,
        commission=commission,
        order_codes=order_codes,
        description=_clean_text(f"{asset_category} {symbol} {order_codes}".strip()),
        line=line,
        discriminator=disc or "trade",
        exec_time=exec_time,
    )


def _read_activity_csv(data: bytes, filename: str) -> _IbkrStatementData:
    if len(data) > _MAX_BYTES:
        raise IngestionError(
            f"This IBKR file is larger than {_MAX_BYTES // (1024 * 1024)} MB. Export a shorter "
            "date range and import each file."
        )
    text = decode_statement_text(data, filename or "IBKR CSV")
    records: list[CsvRecord] = read_csv_strict(text, ",", filename or "IBKR CSV")
    headers: dict[str, list[str]] = {}
    accounts_seen: set[str] = set()
    period_start: date | None = None
    period_end: date | None = None
    instruments: dict[str, _IbkrInstrumentInfo] = {}
    instrument_isin_conflicts: set[str] = set()
    trades: list[_IbkrTrade] = []
    dividends: list[_IbkrCashEvent] = []
    withholding_taxes: list[_IbkrCashEvent] = []
    positions: list[_IbkrPosition] = []
    corporate_actions: list[_IbkrCorporateAction] = []
    warnings: list[str] = []
    seen_statement_header = False

    for rec in records:
        if len(rec.cells) < 2:
            continue
        section = rec.cells[0].strip()
        section_key = norm_heading(section)
        row_type = norm_heading(rec.cells[1])
        if not section_key or not row_type:
            continue
        if row_type == "header":
            headers[section_key] = rec.cells[2:]
            if section_key == "statement":
                seen_statement_header = True
            continue
        if row_type != "data":
            continue
        header = headers.get(section_key)
        if not header:
            continue
        row = _row_map(header, rec.cells[2:])

        if section_key == "statement":
            field_name = norm_heading(row.get("field name", ""))
            field_val = _clean_text(row.get("field value", ""))
            if field_name == "period":
                period_start, period_end = _parse_period(field_val)
        elif section_key == "account information":
            field_name = norm_heading(row.get("field name", ""))
            field_val = _clean_text(row.get("field value", ""))
            if field_name in ("account", "account id", "account number") and field_val:
                accounts_seen.add(field_val.upper())
        elif section_key == "financial instrument information":
            symbol = _clean_text(row.get("symbol", "")).upper()
            if not symbol:
                continue
            incoming = _IbkrInstrumentInfo(
                symbol=symbol,
                description=_clean_text(row.get("description", "")) or symbol,
                conid=_clean_text(row.get("conid", "")) or None,
                security_id=_clean_text(row.get("security id", "")) or None,
                listing_exchange=_clean_text(row.get("listing exch", "")) or None,
                asset_category=_clean_text(row.get("asset category", "")),
                security_type=_clean_text(row.get("type", "")) or None,
            )
            prev = instruments.get(symbol)
            if prev is None:
                instruments[symbol] = incoming
                continue
            prev_isin = valid_isin(prev.security_id) if prev.security_id else None
            new_isin = valid_isin(incoming.security_id) if incoming.security_id else None
            if prev_isin and new_isin and prev_isin != new_isin:
                if symbol not in instrument_isin_conflicts:
                    instrument_isin_conflicts.add(symbol)
                    warnings.append(
                        f"Line {rec.line} ({symbol}) has conflicting ISINs in Financial Instrument "
                        f"Information ({prev_isin} vs {new_isin}); rows for {symbol} were held out."
                    )
                continue
            if not prev_isin and new_isin:
                instruments[symbol] = _IbkrInstrumentInfo(
                    symbol=prev.symbol,
                    description=prev.description,
                    conid=prev.conid or incoming.conid,
                    security_id=new_isin,
                    listing_exchange=prev.listing_exchange or incoming.listing_exchange,
                    asset_category=prev.asset_category or incoming.asset_category,
                    security_type=prev.security_type or incoming.security_type,
                )
        elif section_key == "trades":
            parsed_trade = _parse_trades_row(row, rec.line, warnings)
            if parsed_trade is not None:
                trades.append(parsed_trade)
        elif section_key == "dividends":
            currency = _clean_text(row.get("currency", "")).upper()
            if not currency or currency == "TOTAL" or norm_heading(currency).startswith("total"):
                continue
            pay_date = _parse_date(row.get("date", ""), field_name="dividend date", line=rec.line)
            assert pay_date is not None
            amount = _parse_decimal(row.get("amount", ""), field_name="dividend amount", line=rec.line)
            assert amount is not None
            desc = _clean_text(row.get("description", ""))
            symbol, isin = _extract_symbol_isin(desc)
            dividends.append(
                _IbkrCashEvent(
                    pay_date=pay_date,
                    symbol=symbol,
                    isin=isin,
                    currency=currency,
                    amount=amount,
                    description=desc,
                    line=rec.line,
                )
            )
        elif section_key == "withholding tax":
            currency = _clean_text(row.get("currency", "")).upper()
            if not currency or currency == "TOTAL" or norm_heading(currency).startswith("total"):
                continue
            pay_date = _parse_date(row.get("date", ""), field_name="withholding tax date", line=rec.line)
            assert pay_date is not None
            amount = _parse_decimal(row.get("amount", ""), field_name="withholding tax amount", line=rec.line)
            assert amount is not None
            desc = _clean_text(row.get("description", ""))
            symbol, isin = _extract_symbol_isin(desc)
            withholding_taxes.append(
                _IbkrCashEvent(
                    pay_date=pay_date,
                    symbol=symbol,
                    isin=isin,
                    currency=currency,
                    amount=amount,
                    description=desc,
                    line=rec.line,
                )
            )
        elif section_key == "open positions":
            disc = norm_heading(row.get("datadiscriminator", ""))
            if disc and disc != "summary":
                continue
            symbol = _clean_text(row.get("symbol", "")).upper()
            asset_category = _clean_text(row.get("asset category", ""))
            currency = _clean_text(row.get("currency", "")).upper()
            if not symbol or not _is_equity_category(asset_category):
                continue
            qty = _parse_decimal(row.get("quantity", ""), field_name="open position quantity", line=rec.line)
            assert qty is not None
            value = _parse_decimal(row.get("value", ""), field_name="open position value", line=rec.line, allow_blank=True)
            positions.append(
                _IbkrPosition(
                    symbol=symbol,
                    asset_category=asset_category,
                    currency=currency,
                    quantity=qty,
                    position_value=value,
                    line=rec.line,
                )
            )
        elif section_key == "corporate actions":
            asset_category = _clean_text(row.get("asset category", ""))
            if norm_heading(asset_category).startswith("total"):
                continue
            desc = _clean_text(row.get("description", ""))
            date_text = row.get("date/time", "") or row.get("report date", "")
            if _SPLIT_RE.search(desc):
                # A split's Report Date is its ex-date; Date/Time is often the evening before.
                date_text = row.get("report date", "") or date_text
            action_date = _parse_date(
                date_text,
                field_name="corporate action date",
                line=rec.line,
                allow_blank=True,
            )
            symbol, _isin = _extract_symbol_isin(desc)
            corporate_actions.append(
                _IbkrCorporateAction(
                    action_date=action_date,
                    symbol=symbol,
                    asset_category=asset_category,
                    currency=_clean_text(row.get("currency", "")).upper(),
                    description=desc,
                    line=rec.line,
                )
            )
        elif section_key in _KNOWN_SKIPPED_SECTIONS:
            continue

    if not seen_statement_header:
        raise IngestionError(
            "This file does not look like an Interactive Brokers Activity Statement CSV. "
            "Export Statements → Activity → CSV from IBKR Portal and upload it as downloaded."
        )
    if len(accounts_seen) > 1:
        raise IngestionError(
            "This IBKR Activity Statement contains multiple accounts. Export one account per CSV "
            "and import each file separately."
        )
    if not accounts_seen:
        raise IngestionError(
            "Could not find the Account ID in this IBKR Activity Statement's Account Information section."
        )

    return _IbkrStatementData(
        account_id=next(iter(accounts_seen)),
        period_start=period_start,
        period_end=period_end,
        instruments=instruments,
        instrument_isin_conflicts=instrument_isin_conflicts,
        trades=trades,
        dividends=dividends,
        withholding_taxes=withholding_taxes,
        positions=positions,
        corporate_actions=corporate_actions,
        warnings=warnings,
    )


# --- Parser interface entry points -----------------------------------------------------------------


def detect_ibkr(data: bytes, filename: str, source_kind: str | None = None) -> Detection | None:
    if source_kind == IBKR_ACTIVITY_CSV:
        return Detection(NAME, "Selected IBKR Activity Statement CSV.", 1.0)
    if source_kind is not None:
        return None
    if data.startswith((b"%PDF", b"PK\x03\x04")):
        return None
    head = decode_head_text(data)
    if not _IBKR_HEAD_MARKER_RE.search(head):
        return None
    head_fold = head.casefold()
    if "interactive brokers" in head_fold or "activity statement" in head_fold:
        return Detection(NAME, "IBKR Activity Statement CSV.", 0.96)
    if _IBKR_ACCOUNT_HEAD_RE.search(head) and _IBKR_TRADES_HEAD_RE.search(head):
        return Detection(NAME, "IBKR Activity Statement CSV.", 0.92)
    return None


def parse_ibkr(
    data: bytes,
    filename: str | None = None,
    password: str | None = None,
    source_kind: str | None = None,
) -> ParsedStatement:
    del password  # IBKR Activity Statement CSVs are not encrypted.
    if source_kind is not None and source_kind != IBKR_ACTIVITY_CSV:
        raise IngestionError(f"Unsupported IBKR source_kind '{source_kind}'.")
    parsed = _read_activity_csv(data, filename or "IBKR Activity Statement.csv")
    return _build_statement(parsed)


PARSER = Parser(NAME, detect_ibkr, parse_ibkr)
