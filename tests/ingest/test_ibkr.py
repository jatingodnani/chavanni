"""Tests for Interactive Brokers (IBKR) Activity Statement CSV parser.

All accounts, symbols, ISINs, and amounts are synthetic.
"""

from __future__ import annotations

import csv
import io
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core.ingest.accounts import manual_account_identity
from chavanni.core.ingest.models import IngestionError, ParsedStatement
from chavanni.core.ingest.parsers import detect, ibkr, parse
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from tests.support.app import fresh_db as _fresh_db

PAN_A = "ABCDE1234F"
ACCOUNT_ID = "U1234567"
CONFIRMATIONS = {f"broker:Interactive Brokers:{ACCOUNT_ID}": PAN_A}


def _csv_bytes(rows: list[list[str]], *, quote_all: bool = False) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(
        buf,
        quoting=csv.QUOTE_ALL if quote_all else csv.QUOTE_MINIMAL,
        lineterminator="\n",
    )
    writer.writerows(rows)
    return buf.getvalue().encode()


def _sample_rows() -> list[list[str]]:
    return [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2025 - December 31, 2025"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Name", "Sample Investor"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Financial Instrument Information",
            "Header",
            "Asset Category",
            "Symbol",
            "Description",
            "Conid",
            "Security ID",
            "Listing Exch",
            "Type",
        ],
        [
            "Financial Instrument Information",
            "Data",
            "Stocks",
            "ACME",
            "ACME CORP",
            "10001",
            "US0000000010",
            "NASDAQ",
            "COMMON",
        ],
        [
            "Financial Instrument Information",
            "Data",
            "Stocks",
            "VETF",
            "SAMPLE INDEX ETF",
            "10002",
            "",
            "ARCA",
            "ETF",
        ],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        [
            "Trades",
            "Data",
            "Order",
            "Stocks",
            "USD",
            "ACME",
            "2025-02-10, 10:15:00",
            "10",
            "100.00",
            "-1000.00",
            "-1.00",
            "O",
        ],
        # Individual fill beneath the Order above: must be ignored so ACME isn't double-counted.
        [
            "Trades",
            "Data",
            "Trade",
            "Stocks",
            "USD",
            "ACME",
            "2025-02-10, 10:15:00",
            "10",
            "100.00",
            "-1000.00",
            "-1.00",
            "O",
        ],
        [
            "Trades",
            "Data",
            "Order",
            "Stocks",
            "USD",
            "ACME",
            "2025-06-20, 14:30:00",
            "-4",
            "125.00",
            "500.00",
            "-1.05",
            "C",
        ],
        ["Trades", "SubTotal", "", "Stocks", "USD", "ACME", "", "6", "", "-500.00", "-2.05", ""],
        # Second Trades row with ticker only (no entry in Financial Instrument Information):
        # its ISIN should be picked up from the dividend description below.
        [
            "Trades",
            "Data",
            "Order",
            "Stocks",
            "USD",
            "BETA",
            "2025-03-01, 09:35:00",
            "5",
            "50.00",
            "-250.00",
            "-0.50",
            "O",
        ],
        # ETF trade without ISIN.
        [
            "Trades",
            "Data",
            "Order",
            "Stocks",
            "USD",
            "VETF",
            "2025-04-02, 11:00:00",
            "2",
            "200.00",
            "-400.00",
            "-1.00",
            "O",
        ],
        # Unsupported option trade: must be warned, not silently dropped.
        [
            "Trades",
            "Data",
            "Order",
            "Equity and Index Options",
            "USD",
            "ACME 20JUN25 120 C",
            "2025-04-05, 11:00:00",
            "1",
            "5.00",
            "-500.00",
            "-0.65",
            "O",
        ],
        # Second Header block inside Trades (Forex).
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm in USD",
            "Code",
        ],
        [
            "Trades",
            "Data",
            "Order",
            "Forex",
            "USD",
            "EUR.USD",
            "2025-02-09, 08:00:00",
            "1000",
            "1.08",
            "-1080.00",
            "-2.00",
            "",
        ],
        ["Dividends", "Header", "Currency", "Date", "Description", "Amount"],
        [
            "Dividends",
            "Data",
            "USD",
            "2025-05-15",
            "ACME(US0000000010) Cash Dividend USD 1.00 per Share (Ordinary Dividend)",
            "10.00",
        ],
        [
            "Dividends",
            "Data",
            "USD",
            "2025-08-15",
            "BETA(US0000000028) Cash Dividend USD 2.00 per Share (Ordinary Dividend)",
            "10.00",
        ],
        ["Dividends", "Data", "Total", "", "", "20.00"],
        ["Withholding Tax", "Header", "Currency", "Date", "Description", "Amount", "Code"],
        [
            "Withholding Tax",
            "Data",
            "USD",
            "2025-05-15",
            "ACME(US0000000010) Cash Dividend USD 1.00 per Share - US Tax",
            "-2.50",
            "",
        ],
        # Unmatched withholding tax row: must warn clearly.
        [
            "Withholding Tax",
            "Data",
            "USD",
            "2025-09-01",
            "GAMMA(US0000000036) Cash Dividend - US Tax",
            "-1.25",
            "",
        ],
        [
            "Corporate Actions",
            "Header",
            "Asset Category",
            "Currency",
            "Report Date",
            "Date/Time",
            "Description",
            "Quantity",
            "Proceeds",
            "Value",
            "Code",
        ],
        [
            "Corporate Actions",
            "Data",
            "Stocks",
            "USD",
            "2025-10-01",
            "2025-10-01",
            "ACME(US0000000010) Split 2 for 1",
            "6",
            "0",
            "0",
            "",
        ],
        [
            "Open Positions",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Quantity",
            "Mult",
            "Cost Price",
            "Cost Basis",
            "Close Price",
            "Value",
        ],
        [
            "Open Positions",
            "Data",
            "Summary",
            "Stocks",
            "USD",
            "ACME",
            "6",
            "1",
            "100.10",
            "600.60",
            "130.00",
            "780.00",
        ],
    ]


@pytest.mark.parametrize("quote_all", [False, True])
def test_detect_activity_statement_csv(quote_all: bool) -> None:
    raw = _csv_bytes(_sample_rows(), quote_all=quote_all)
    det = detect(raw, "activity_2025.csv")
    assert det.parser == "ibkr"
    assert det.confidence >= 0.9


def test_detect_ignores_non_ibkr_and_binary_files() -> None:
    assert ibkr.detect_ibkr(b"date,action,symbol\n2025-01-01,Buy,ACME\n", "other.csv") is None
    assert ibkr.detect_ibkr(b"%PDF-1.7\nStatement,Header,Field Name,Field Value", "s.pdf") is None
    assert ibkr.detect_ibkr(b"PK\x03\x04Statement,Header,Field Name,Field Value", "s.xlsx") is None


def test_parse_activity_statement_csv_extracts_trades_dividends_snapshots_and_warnings() -> None:
    raw = _csv_bytes(_sample_rows())
    stmt = parse(detect(raw, "ibkr_2025.csv"), raw, "ibkr_2025.csv")

    assert stmt.source_kind == "ibkr_activity_csv"
    assert len(stmt.accounts) == 1
    acc = stmt.accounts[0]
    assert (acc.kind, acc.institution, acc.external_id) == ("broker", "Interactive Brokers", ACCOUNT_ID)
    assert acc.coverage_start == date(2025, 1, 1)
    assert acc.coverage_end == date(2025, 12, 31)

    # Check instruments: ACME (ISIN from info), BETA (ISIN seeded from dividend description), VETF (ETF).
    assert stmt.instruments["US0000000010"].ticker == "ACME"
    assert stmt.instruments["US0000000028"].ticker == "BETA"
    assert stmt.instruments["EQUITY:VETF"].kind == "etf"
    assert stmt.instruments["EQUITY:VETF"].currency == "USD"

    buys_sells = [e for e in stmt.events if e.event_type in ("BUY", "SELL")]
    assert len(buys_sells) == 4  # ACME buy (Order only), ACME sell, BETA buy, VETF buy
    acme_buy = next(e for e in buys_sells if e.instrument_key == "US0000000010" and e.event_type == "BUY")
    assert acme_buy.quantity == Decimal("10")
    assert acme_buy.price == Decimal("100.00")
    assert acme_buy.amount == Decimal("1000.00")
    assert acme_buy.fees == Decimal("1.00")
    assert acme_buy.currency == "USD"
    assert acme_buy.detail["ibkr_codes"] == "O"

    acme_sell = next(e for e in buys_sells if e.instrument_key == "US0000000010" and e.event_type == "SELL")
    assert acme_sell.quantity == Decimal("4")
    assert acme_sell.price == Decimal("125.00")
    assert acme_sell.amount == Decimal("500.00")
    assert acme_sell.fees == Decimal("1.05")

    divs = {e.instrument_key: e for e in stmt.events if e.event_type == "DIVIDEND"}
    assert set(divs) == {"US0000000010", "US0000000028"}
    assert divs["US0000000010"].amount == Decimal("10.00")
    assert divs["US0000000010"].detail == {
        "foreign_tax_withheld": "2.5",
        "dividend_tax_date": "2025-05-15",
        "dividend_tax_country": "US",
    }
    assert divs["US0000000028"].detail == {}

    assert len(stmt.snapshots) == 1
    snap = stmt.snapshots[0]
    assert snap.instrument_key == "US0000000010"
    assert snap.as_of == date(2025, 12, 31)
    assert snap.reported_units == Decimal("6")
    assert snap.reported_value == Decimal("780.00")

    joined = "\n".join(stmt.warnings)
    assert "Equity and Index Options" in joined
    assert "Forex" in joined
    assert "GAMMA" in joined
    assert "corporate action" in joined.lower()


def test_parse_falls_back_to_trade_rows_when_no_order_rows_exist() -> None:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        [
            "Trades",
            "Data",
            "Trade",
            "Stocks",
            "USD",
            "ACME",
            "2025-03-01, 10:00:00",
            "3",
            "50.00",
            "-150.00",
            "-1.00",
            "O",
        ],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "trades_only.csv"), raw, "trades_only.csv")
    assert len(stmt.events) == 1
    assert stmt.events[0].event_type == "BUY"
    assert stmt.events[0].quantity == Decimal("3")


def test_parse_warns_on_proceeds_mismatch_and_excessive_tax_rate() -> None:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        [
            "Trades",
            "Data",
            "Order",
            "Stocks",
            "USD",
            "ACME",
            "2025-03-01",
            "10",
            "50.00",
            "-999.00",
            "-1.00",
            "O",
        ],
        ["Dividends", "Header", "Currency", "Date", "Description", "Amount"],
        ["Dividends", "Data", "USD", "2025-05-01", "ACME(US0000000010) Cash Dividend", "10.00"],
        ["Withholding Tax", "Header", "Currency", "Date", "Description", "Amount", "Code"],
        ["Withholding Tax", "Data", "USD", "2025-05-01", "ACME(US0000000010) Tax", "-5.00", ""],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "mismatch.csv"), raw, "mismatch.csv")
    assert [e for e in stmt.events if e.event_type == "BUY"] == []
    div = next(e for e in stmt.events if e.event_type == "DIVIDEND")
    assert div.detail == {}
    joined = "\n".join(stmt.warnings)
    assert "proceeds" in joined.lower()
    assert "paired automatically" in joined.lower()


def test_parse_rejects_missing_or_multiple_accounts() -> None:
    no_acc = _csv_bytes(
        [
            ["Statement", "Header", "Field Name", "Field Value"],
            ["Statement", "Data", "BrokerName", "Interactive Brokers"],
        ]
    )
    with pytest.raises(IngestionError, match="Account ID"):
        ibkr.parse_ibkr(no_acc)

    two_acc = _csv_bytes(
        [
            ["Statement", "Header", "Field Name", "Field Value"],
            ["Statement", "Data", "BrokerName", "Interactive Brokers"],
            ["Account Information", "Header", "Field Name", "Field Value"],
            ["Account Information", "Data", "Account", "U1234567"],
            ["Account Information", "Data", "Account", "U7654321"],
        ]
    )
    with pytest.raises(IngestionError, match="multiple accounts"):
        ibkr.parse_ibkr(two_acc)


def test_manual_account_identity_matches_ibkr_broker_account() -> None:
    assert manual_account_identity(
        pan=PAN_A,
        account="u1234567",
        inst_kind="equity",
        institution="interactive brokers",
    ) == ("broker", "Interactive Brokers", "U1234567")


def test_builder_is_reusable_without_csv_reader() -> None:
    """A future Flex Query XML reader can populate `_IbkrStatementData` directly."""
    data = ibkr._IbkrStatementData(
        account_id="U9876543",
        period_start=date(2025, 1, 1),
        period_end=date(2025, 12, 31),
        instruments={
            "ACME": ibkr._IbkrInstrumentInfo(
                symbol="ACME",
                description="ACME CORP",
                conid="123",
                security_id="US0000000010",
                listing_exchange="NASDAQ",
                asset_category="Stocks",
            )
        },
        trades=[
            ibkr._IbkrTrade(
                trade_date=date(2025, 2, 1),
                settle_date=date(2025, 2, 3),
                symbol="ACME",
                asset_category="STK",
                currency="USD",
                quantity=Decimal("2"),
                price=Decimal("100.00"),
                proceeds=Decimal("-200.00"),
                commission=Decimal("-1.00"),
                order_codes="O",
                description="STK ACME",
                line=1,
            )
        ],
    )
    stmt = ibkr._build_statement(data)
    assert stmt.accounts[0].external_id == "U9876543"
    assert len(stmt.events) == 1
    assert stmt.events[0].settle_date == date(2025, 2, 3)


def test_import_commit_replay_and_reimport_are_idempotent(tmp_path: Path) -> None:
    cfg, conn = _fresh_db(tmp_path)
    try:
        raw = _csv_bytes(_sample_rows())
        prev = preview_import(conn, raw, "ibkr_2025.csv", pan_confirmations=CONFIRMATIONS)
        done = commit_import(conn, cfg, prev, raw, pan_confirmations=CONFIRMATIONS)
        assert done.inserted_events == 6  # 4 trades + 2 dividends

        ledger = load_ledger(conn, as_of=date(2025, 12, 31))
        rep = replay_lots(ledger)
        assert rep.unmatched_disposals == []
        held = {h.ticker or h.name: h.units for h in compute_holdings(ledger, replay=rep)}
        assert held["ACME"] == Decimal("6")
        assert held["BETA"] == Decimal("5")
        assert held["VETF"] == Decimal("2")

        prev2 = preview_import(conn, raw, "ibkr_2025.csv", pan_confirmations=CONFIRMATIONS)
        done2 = commit_import(conn, cfg, prev2, raw, pan_confirmations=CONFIRMATIONS)
        assert done2.inserted_events == 0
    finally:
        conn.close()


def test_real_statement_quirks_bom_reversal_tax_fractional_and_proceeds_exact() -> None:
    """Synthetic regression covering UTF-8 BOM, tax reversals, fractional shares, and exact proceeds."""
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2026 - December 25, 2026"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Financial Instrument Information",
            "Header",
            "Asset Category",
            "Symbol",
            "Description",
            "Conid",
            "Security ID",
            "Listing Exch",
            "Type",
        ],
        [
            "Financial Instrument Information",
            "Data",
            "Stocks",
            "IETF",
            "SAMPLE UCITS ETF",
            "55555",
            "US0000000010",
            "LSEETF",
            "ETF",
        ],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        # T. Price rounded slightly: 2 * 736.5842 = 1473.1684, reported Proceeds = -1473.17.
        [
            "Trades",
            "Data",
            "Order",
            "Stocks",
            "USD",
            "IETF",
            "2026-02-18, 07:50:02",
            "2",
            "736.5842",
            "-1473.17",
            "-1.7",
            "IA;O",
        ],
        # Fractional share order with 9-decimal price and commission.
        [
            "Trades",
            "Data",
            "Order",
            "Stocks",
            "USD",
            "FRAC",
            "2026-05-18, 14:17:14",
            "4.636",
            "288.457057808",
            "-1337.28692",
            "-0.351198358",
            "O;P;RPA",
        ],
        ["Dividends", "Header", "Currency", "Date", "Description", "Amount"],
        [
            "Dividends",
            "Data",
            "USD",
            "2026-03-27",
            "FRAC(US0000000028) Cash Dividend USD 0.32769 per Share (Ordinary Dividend)",
            "1.46",
        ],
        ["Withholding Tax", "Header", "Currency", "Date", "Description", "Amount", "Code"],
        # Initial 30% tax (-0.44), reversal (+0.44), corrected 25% treaty tax (-0.37) -> net 0.37.
        [
            "Withholding Tax",
            "Data",
            "USD",
            "2026-03-27",
            "FRAC(US0000000028) Cash Dividend USD 0.32769 per Share - US Tax",
            "-0.44",
            "",
        ],
        [
            "Withholding Tax",
            "Data",
            "USD",
            "2026-03-27",
            "FRAC(US0000000028) Cash Dividend USD 0.32769 per Share - US Tax",
            "0.44",
            "",
        ],
        [
            "Withholding Tax",
            "Data",
            "USD",
            "2026-03-27",
            "FRAC(US0000000028) Cash Dividend USD 0.32769 per Share - US Tax",
            "-0.37",
            "",
        ],
    ]
    raw = b"\xef\xbb\xbf" + _csv_bytes(rows)
    stmt = parse(detect(raw, "activity_2026.csv"), raw, "activity_2026.csv")
    assert stmt.warnings == []

    ietf_buy = next(e for e in stmt.events if e.instrument_key == "US0000000010")
    assert ietf_buy.amount == Decimal("1473.17")
    assert ietf_buy.fees == Decimal("1.7")
    assert ietf_buy.detail["ibkr_codes"] == "IA;O"

    frac_buy = next(
        e for e in stmt.events if e.instrument_key == "US0000000028" and e.event_type == "BUY"
    )
    assert frac_buy.quantity == Decimal("4.636")
    assert frac_buy.amount == Decimal("1337.28692")
    assert frac_buy.fees == Decimal("0.351198358")

    div = next(
        e for e in stmt.events if e.instrument_key == "US0000000028" and e.event_type == "DIVIDEND"
    )
    assert div.amount == Decimal("1.46")
    assert div.detail == {
        "foreign_tax_withheld": "0.37",
        "dividend_tax_date": "2026-03-27",
        "dividend_tax_country": "US",
    }


def test_usd_only_lazy_instruments_short_positions_special_codes_and_tax_country() -> None:
    """Covers accepted #526 scope: USD-only, lazy registration, short positions, Ca/A/Ex, rebates, IE ISIN."""
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Financial Instrument Information",
            "Header",
            "Asset Category",
            "Symbol",
            "Description",
            "Conid",
            "Security ID",
            "Listing Exch",
            "Type",
        ],
        # Unused instrument must NOT be emitted in ParsedStatement.instruments.
        [
            "Financial Instrument Information",
            "Data",
            "Stocks",
            "UNUSED",
            "UNUSED CORP",
            "99999",
            "US0000000036",
            "NASDAQ",
            "COMMON",
        ],
        # Non-US USD ETF on LSEETF.
        [
            "Financial Instrument Information",
            "Data",
            "Stocks",
            "IEETF",
            "SAMPLE IRISH ETF",
            "77777",
            "IE0000000012",
            "LSEETF",
            "ETF",
        ],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        # Valid USD trade.
        ["Trades", "Data", "Order", "Stocks", "USD", "IEETF", "2026-02-01", "2", "100.00", "-200.00", "-1.00", "O"],
        # Non-USD trade -> held out.
        ["Trades", "Data", "Order", "Stocks", "EUR", "EURO", "2026-02-02", "5", "50.00", "-250.00", "-1.00", "O"],
        # Special codes Ca / A / Ex -> held out.
        ["Trades", "Data", "Order", "Stocks", "USD", "IEETF", "2026-02-03", "1", "100.00", "-100.00", "-1.00", "O;Ca"],
        ["Trades", "Data", "Order", "Stocks", "USD", "IEETF", "2026-02-04", "1", "100.00", "-100.00", "-1.00", "A"],
        ["Trades", "Data", "Order", "Stocks", "USD", "IEETF", "2026-02-05", "1", "100.00", "-100.00", "-1.00", "Ex"],
        # Positive commission rebate -> held out.
        ["Trades", "Data", "Order", "Stocks", "USD", "IEETF", "2026-02-06", "1", "100.00", "-100.00", "0.50", "O"],
        ["Dividends", "Header", "Currency", "Date", "Description", "Amount"],
        # Irish USD ETF dividend -> tax country IE.
        ["Dividends", "Data", "USD", "2026-04-15", "IEETF(IE0000000012) Cash Dividend", "10.00"],
        # Non-USD dividend -> held out.
        ["Dividends", "Data", "EUR", "2026-04-16", "EURO(IE0000000012) Cash Dividend", "5.00"],
        ["Dividends", "Data", "USD", "2026-05-15", "IEETF(IE0000000012) Cash Dividend", "10.00"],
        ["Withholding Tax", "Header", "Currency", "Date", "Description", "Amount", "Code"],
        ["Withholding Tax", "Data", "USD", "2026-04-15", "IEETF(IE0000000012) Tax", "-1.50", ""],
        # Negative net withholding tax (positive refund without withholding) -> held out.
        ["Withholding Tax", "Data", "USD", "2026-05-15", "IEETF(IE0000000012) Tax Refund", "1.00", ""],
        # Non-USD withholding tax -> held out.
        ["Withholding Tax", "Data", "GBP", "2026-04-16", "IEETF(IE0000000012) Tax", "-1.00", ""],
        [
            "Open Positions",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Quantity",
            "Value",
        ],
        ["Open Positions", "Data", "Summary", "Stocks", "USD", "IEETF", "2", "210.00"],
        ["Open Positions", "Data", "Summary", "Stocks", "USD", "SHRT", "-10", "-500.00"],
        ["Open Positions", "Data", "Summary", "Stocks", "EUR", "EURO", "5", "250.00"],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "edges_2026.csv"), raw, "edges_2026.csv")

    # Only IE0000000012 registered (UNUSED, EURO, SHRT excluded).
    assert list(stmt.instruments) == ["IE0000000012"]
    inst = stmt.instruments["IE0000000012"]
    assert inst.kind == "etf"
    assert inst.metadata["indian_listed"] is False

    # Only the 1 valid USD BUY and 2 USD dividends emitted.
    buys = [e for e in stmt.events if e.event_type == "BUY"]
    assert len(buys) == 1
    assert buys[0].trade_date == date(2026, 2, 1)
    assert buys[0].fees == Decimal("1.00")

    divs = {e.trade_date: e for e in stmt.events if e.event_type == "DIVIDEND"}
    assert divs[date(2026, 4, 15)].detail == {
        "foreign_tax_withheld": "1.5",
        "dividend_tax_date": "2026-04-15",
        "dividend_tax_country": "IE",
    }
    assert divs[date(2026, 5, 15)].detail == {}

    # Only the long USD snapshot emitted.
    assert len(stmt.snapshots) == 1
    assert stmt.snapshots[0].instrument_key == "IE0000000012"
    assert stmt.snapshots[0].reported_units == Decimal("2")

    joined = "\n".join(stmt.warnings)
    assert "only USD trades" in joined
    assert "cancelled trade (Ca)" in joined
    assert "option assignment (A)" in joined
    assert "option exercise (Ex)" in joined
    assert "rebate" in joined
    assert "short/negative positions" in joined
    assert "only USD positions" in joined
    assert "paired automatically" in joined


@pytest.mark.parametrize(
    ("institution", "account", "expected"),
    [
        ("charles schwab", "equity-awards", ("broker", "Charles Schwab", "EQUITY-AWARDS")),
        ("e*trade", "stock-plan", ("broker", "E*TRADE", "STOCK-PLAN")),
        ("interactive brokers", "u1234567", ("broker", "Interactive Brokers", "U1234567")),
    ],
)
def test_broker_account_rules_table_matches_all_three_brokers(
    institution: str, account: str, expected: tuple[str, str, str]
) -> None:
    assert manual_account_identity(
        pan=PAN_A,
        account=account,
        inst_kind="equity",
        institution=institution,
    ) == expected


def test_parse_standalone_synthetic_fixture_csv() -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "ibkr_activity_statement_sample.csv"
    raw = fixture.read_bytes()
    det = detect(raw, fixture.name)
    assert det.parser == "ibkr"
    stmt = parse(det, raw, fixture.name)

    assert stmt.source_kind == "ibkr_activity_csv"
    assert set(stmt.instruments) == {"US0000000010", "IE0000000012", "US0000000028"}
    assert "US0000000036" not in stmt.instruments  # UNUSED stays out
    assert len(stmt.snapshots) == 3
    assert len([e for e in stmt.events if e.event_type in ("BUY", "SELL")]) == 4
    divs = {e.instrument_key: e for e in stmt.events if e.event_type == "DIVIDEND"}
    assert divs["US0000000028"].detail["foreign_tax_withheld"] == "0.37"
    assert divs["IE0000000012"].detail["dividend_tax_country"] == "IE"
    joined = "\n".join(stmt.warnings)
    assert "cancelled trade (Ca)" in joined
    assert "option assignment (A)" in joined
    assert "option exercise (Ex)" in joined
    assert "rebate" in joined
    assert "only USD trades" in joined
    assert "only USD positions" in joined
    assert "short/negative positions" in joined
    assert "found EUR" in joined
    assert "found GBP" in joined
    assert "Forex" in joined
    assert "corporate action" in joined.lower()


def test_preserves_execution_time_for_same_day_fifo(tmp_path: Path) -> None:
    cfg, conn = _fresh_db(tmp_path)
    try:
        rows = [
            ["Statement", "Header", "Field Name", "Field Value"],
            ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
            ["Statement", "Data", "Title", "Activity Statement"],
            ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
            ["Account Information", "Header", "Field Name", "Field Value"],
            ["Account Information", "Data", "Account", ACCOUNT_ID],
            [
                "Trades",
                "Header",
                "DataDiscriminator",
                "Asset Category",
                "Currency",
                "Symbol",
                "Date/Time",
                "Quantity",
                "T. Price",
                "Proceeds",
                "Comm/Fee",
                "Code",
            ],
            ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-10, 09:30:00", "1", "120.00", "-120.00", "0", "O"],
            ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-10, 14:00:00", "1", "100.00", "-100.00", "0", "O"],
            ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-11, 10:00:00", "-1", "130.00", "130.00", "0", "C"],
        ]
        raw = _csv_bytes(rows)
        stmt = parse(detect(raw, "fifo.csv"), raw, "fifo.csv")
        buys = [e for e in stmt.events if e.event_type == "BUY"]
        assert buys[0].detail["order_execution_time"] == "2026-02-10T09:30:00"
        assert buys[1].detail["order_execution_time"] == "2026-02-10T14:00:00"

        prev = preview_import(conn, raw, "fifo.csv", pan_confirmations=CONFIRMATIONS)
        done = commit_import(conn, cfg, prev, raw, pan_confirmations=CONFIRMATIONS)
        assert done.inserted_events == 3
        ledger = load_ledger(conn, as_of=date(2026, 12, 31))
        result = replay_lots(ledger)
        assert len(result.closed_matches) == 1
        match = result.closed_matches[0]
        by_id = {ev.id: ev for ev in ledger.events}
        assert by_id[match.lot_id].detail["order_execution_time"] == "2026-02-10T09:30:00"
        lot_row = conn.execute("SELECT amount FROM ledger_events WHERE id = ?", (match.lot_id,)).fetchone()
        sell_row = conn.execute("SELECT amount FROM ledger_events WHERE id = ?", (match.sell_event_id,)).fetchone()
        assert Decimal(lot_row[0]) == Decimal("120.00")
        assert Decimal(sell_row[0]) - Decimal(lot_row[0]) == Decimal("10.00")
    finally:
        conn.close()


def test_holds_out_short_sales_covers_and_mixed_codes() -> None:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        ["Trades", "Data", "Order", "Stocks", "USD", "SHRT", "2026-03-01, 10:00:00", "-1", "50.00", "50.00", "-1.00", "O"],
        ["Trades", "Data", "Order", "Stocks", "USD", "SHRT", "2026-03-02, 10:00:00", "1", "48.00", "-48.00", "-1.00", "C"],
        ["Trades", "Data", "Order", "Stocks", "USD", "MIXD", "2026-03-03, 10:00:00", "2", "40.00", "-80.00", "-1.00", "C;O"],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "short.csv"), raw, "short.csv")
    assert stmt.events == []
    assert stmt.instruments == {}
    joined = "\n".join(stmt.warnings)
    assert "short sale (O)" in joined
    assert "buy-to-cover trade (C)" in joined
    assert "mixed opening and closing codes (C;O)" in joined


def test_cancels_exact_dividend_reversals_and_holds_out_ambiguous_ones() -> None:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        ["Dividends", "Header", "Currency", "Date", "Description", "Amount"],
        # Exact reversal + corrected payout -> keep only $8 and pair $1.20 tax.
        ["Dividends", "Data", "USD", "2026-04-15", "ACME(US0000000010) Cash Dividend", "10.00"],
        ["Dividends", "Data", "USD", "2026-04-15", "ACME(US0000000010) Cash Dividend", "-10.00"],
        ["Dividends", "Data", "USD", "2026-04-15", "ACME(US0000000010) Cash Dividend", "8.00"],
        # Ambiguous partial reversal -> hold out whole group.
        ["Dividends", "Data", "USD", "2026-05-15", "ACME(US0000000010) Cash Dividend", "10.00"],
        ["Dividends", "Data", "USD", "2026-05-15", "ACME(US0000000010) Cash Dividend", "-4.00"],
        ["Withholding Tax", "Header", "Currency", "Date", "Description", "Amount", "Code"],
        ["Withholding Tax", "Data", "USD", "2026-04-15", "ACME(US0000000010) US Tax", "-1.20", ""],
        ["Withholding Tax", "Data", "USD", "2026-05-15", "ACME(US0000000010) US Tax", "-1.50", ""],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "div_rev.csv"), raw, "div_rev.csv")
    divs = [e for e in stmt.events if e.event_type == "DIVIDEND"]
    assert len(divs) == 1
    assert divs[0].trade_date == date(2026, 4, 15)
    assert divs[0].amount == Decimal("8.00")
    assert divs[0].detail["foreign_tax_withheld"] == "1.2"
    assert any("2026-05-15" in w and "held out" in w for w in stmt.warnings)


def test_holds_out_conflicting_isins_in_instrument_info_and_cash_rows() -> None:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Financial Instrument Information",
            "Header",
            "Asset Category",
            "Symbol",
            "Description",
            "Conid",
            "Security ID",
            "Listing Exch",
            "Type",
        ],
        ["Financial Instrument Information", "Data", "Stocks", "CONFL", "US SHARE", "10010", "US0000000010", "NASDAQ", "COMMON"],
        ["Financial Instrument Information", "Data", "Stocks", "DUP", "DUP ONE", "10011", "US0000000010", "NASDAQ", "COMMON"],
        ["Financial Instrument Information", "Data", "Stocks", "DUP", "DUP TWO", "10012", "IE0000000012", "LSEETF", "ETF"],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        ["Trades", "Data", "Order", "Stocks", "USD", "DUP", "2026-02-01", "1", "100.00", "-100.00", "-1.00", "O"],
        ["Dividends", "Header", "Currency", "Date", "Description", "Amount"],
        ["Dividends", "Data", "USD", "2026-04-15", "CONFL(IE0000000012) Cash Dividend", "5.00"],
        ["Withholding Tax", "Header", "Currency", "Date", "Description", "Amount", "Code"],
        ["Withholding Tax", "Data", "USD", "2026-04-15", "CONFL(IE0000000012) IE Tax", "-0.75", ""],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "isin_conflict.csv"), raw, "isin_conflict.csv")
    assert stmt.events == []
    joined = "\n".join(stmt.warnings)
    assert "Conflicting ISINs found for CONFL" in joined
    assert "DUP" in joined and "conflicting ISINs" in joined


def test_fee_change_on_reimport_changes_dedup_key() -> None:
    def make_csv(fee: str) -> bytes:
        return _csv_bytes([
            ["Statement", "Header", "Field Name", "Field Value"],
            ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
            ["Statement", "Data", "Title", "Activity Statement"],
            ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
            ["Account Information", "Header", "Field Name", "Field Value"],
            ["Account Information", "Data", "Account", ACCOUNT_ID],
            [
                "Trades",
                "Header",
                "DataDiscriminator",
                "Asset Category",
                "Currency",
                "Symbol",
                "Date/Time",
                "Quantity",
                "T. Price",
                "Proceeds",
                "Comm/Fee",
                "Code",
            ],
            ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-10, 10:00:00", "2", "100.00", "-200.00", fee, "O"],
        ])

    s1 = parse(detect(make_csv("-1.55"), "f1.csv"), make_csv("-1.55"), "f1.csv")
    s1_dup = parse(detect(make_csv("-1.55"), "f1b.csv"), make_csv("-1.55"), "f1b.csv")
    s2 = parse(detect(make_csv("-1.75"), "f2.csv"), make_csv("-1.75"), "f2.csv")
    assert s1.events[0].dedup_key == s1_dup.events[0].dedup_key
    assert s1.events[0].dedup_key != s2.events[0].dedup_key


def test_order_suppression_is_scoped_and_ambiguous_fills_held_out() -> None:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        # EUR Order must NOT suppress a standalone USD Trade fill.
        ["Trades", "Data", "Order", "Stocks", "EUR", "EURO", "2026-02-10, 10:00:00", "2", "50.00", "-100.00", "-1.00", "O"],
        ["Trades", "Data", "Trade", "Stocks", "USD", "ACME", "2026-02-10, 10:00:00", "3", "100.00", "-300.00", "-1.00", "O"],
        # Mismatched Order + Trade on the same key -> keep Order, hold out fill with warning.
        ["Trades", "Data", "Order", "Stocks", "USD", "MISM", "2026-02-11, 10:00:00", "10", "50.00", "-500.00", "-1.00", "O"],
        ["Trades", "Data", "Trade", "Stocks", "USD", "MISM", "2026-02-11, 10:00:00", "4", "50.00", "-200.00", "-0.50", "O"],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "scoped.csv"), raw, "scoped.csv")
    buys = {(e.instrument_key, e.quantity) for e in stmt.events if e.event_type == "BUY"}
    assert buys == {("EQUITY:ACME", Decimal("3")), ("EQUITY:MISM", Decimal("10"))}
    assert any("does not match the day's Order total" in w for w in stmt.warnings)


def test_rejects_negative_price_and_wrong_proceeds_sign() -> None:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        # Buy with positive proceeds (wrong sign).
        ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-10", "1", "100.00", "100.00", "-1.00", "O"],
        # Sell with negative proceeds (wrong sign).
        ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-11", "-1", "100.00", "-100.00", "-1.00", "C"],
        # Fractional buy with inverted sign within $0.05 tolerance (-0.01 vs +0.02).
        ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-12", "0.0001", "100.00", "0.02", "0", "O"],
        # Negative price.
        ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-13", "1", "-100.00", "100.00", "-1.00", "O"],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "signs.csv"), raw, "signs.csv")
    assert stmt.events == []
    joined = "\n".join(stmt.warnings)
    assert joined.count("reported proceeds do not match -quantity × price") == 3
    assert "non-positive trade price" in joined


def test_out_of_range_order_does_not_suppress_valid_fill_and_invalid_security_id_does_not_hide_isin_conflict() -> None:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Financial Instrument Information",
            "Header",
            "Asset Category",
            "Symbol",
            "Description",
            "Conid",
            "Security ID",
            "Listing Exch",
            "Type",
        ],
        # Leading non-ISIN Security ID ("-" / CUSIP) must not block later ISIN conflict detection.
        ["Financial Instrument Information", "Data", "Stocks", "DUP", "DUP ZERO", "10009", "-", "NASDAQ", "COMMON"],
        ["Financial Instrument Information", "Data", "Stocks", "DUP", "DUP ONE", "10010", "US0000000010", "NASDAQ", "COMMON"],
        ["Financial Instrument Information", "Data", "Stocks", "DUP", "DUP TWO", "10011", "IE0000000012", "LSEETF", "ETF"],
        # Leading non-ISIN Security ID must still allow valid cash-row ISIN enrichment.
        ["Financial Instrument Information", "Data", "Stocks", "CUSIP", "CUSIP CORP", "10012", "037833100", "NASDAQ", "COMMON"],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        # Out-of-range Order price (> 1e7) must not suppress a valid Trade fill on the same key.
        ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-10, 09:30:00", "1", "10000001", "-10000001", "-1.00", "O"],
        ["Trades", "Data", "Trade", "Stocks", "USD", "ACME", "2026-02-10, 10:00:00", "1", "100.00", "-100.00", "-1.00", "O"],
        ["Trades", "Data", "Order", "Stocks", "USD", "DUP", "2026-02-10, 10:00:00", "1", "50.00", "-50.00", "-1.00", "O"],
        ["Trades", "Data", "Order", "Stocks", "USD", "CUSIP", "2026-02-10, 10:00:00", "2", "50.00", "-100.00", "-1.00", "O"],
        ["Dividends", "Header", "Currency", "Date", "Description", "Amount"],
        ["Dividends", "Data", "USD", "2026-04-15", "CUSIP(US0000000028) Cash Dividend", "5.00"],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "edges_range_isin.csv"), raw, "edges_range_isin.csv")
    buys = {(e.instrument_key, e.price) for e in stmt.events if e.event_type == "BUY"}
    assert buys == {("EQUITY:ACME", Decimal("100.00")), ("US0000000028", Decimal("50.00"))}
    assert "US0000000028" in stmt.instruments
    joined = "\n".join(stmt.warnings)
    assert "amount or quantity out of range" in joined
    assert "DUP" in joined and "conflicting ISINs" in joined


def test_cancelled_order_does_not_suppress_valid_fill_and_month_date_parses() -> None:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Statement", "Data", "Title", "Activity Statement"],
        ["Statement", "Data", "Period", "January 1, 2026 - December 31, 2026"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        [
            "Trades",
            "Header",
            "DataDiscriminator",
            "Asset Category",
            "Currency",
            "Symbol",
            "Date/Time",
            "Quantity",
            "T. Price",
            "Proceeds",
            "Comm/Fee",
            "Code",
        ],
        # Cancelled Order (O;Ca) must NOT suppress a valid Trade fill on the same key.
        ["Trades", "Data", "Order", "Stocks", "USD", "ACME", "2026-02-10, 09:30:00", "5", "100.00", "-500.00", "-1.00", "O;Ca"],
        ["Trades", "Data", "Trade", "Stocks", "USD", "ACME", "2026-02-10, 10:00:00", "5", "100.00", "-500.00", "-1.00", "O"],
        # Month-name date with comma and time, and month-name date without time.
        ["Trades", "Data", "Order", "Stocks", "USD", "BETA", "February 11, 2026, 14:15:00", "2", "50.00", "-100.00", "-1.00", "O"],
        ["Trades", "Data", "Order", "Stocks", "USD", "GAMMA", "February 12, 2026", "1", "80.00", "-80.00", "-1.00", "O"],
    ]
    raw = _csv_bytes(rows)
    stmt = parse(detect(raw, "edges_extra.csv"), raw, "edges_extra.csv")
    by_key = {e.instrument_key: e for e in stmt.events if e.event_type == "BUY"}
    assert set(by_key) == {"EQUITY:ACME", "EQUITY:BETA", "EQUITY:GAMMA"}
    assert by_key["EQUITY:ACME"].quantity == Decimal("5")
    assert by_key["EQUITY:BETA"].trade_date == date(2026, 2, 11)
    assert by_key["EQUITY:BETA"].detail["order_execution_time"] == "2026-02-11T14:15:00"
    assert by_key["EQUITY:GAMMA"].trade_date == date(2026, 2, 12)
    assert "order_execution_time" not in by_key["EQUITY:GAMMA"].detail
    assert any("cancelled trade (Ca)" in w for w in stmt.warnings)


def _parse_section(section: list[list[str]]) -> ParsedStatement:
    rows = [
        ["Statement", "Header", "Field Name", "Field Value"],
        ["Statement", "Data", "BrokerName", "Interactive Brokers LLC"],
        ["Account Information", "Header", "Field Name", "Field Value"],
        ["Account Information", "Data", "Account", ACCOUNT_ID],
        *section,
    ]
    raw = _csv_bytes(rows)
    return parse(detect(raw, "activity.csv"), raw, "activity.csv")


def _dividend(*tax_rows: tuple[str, str]) -> tuple[dict[str, str], list[str]]:
    """Parse one US-ISIN dividend with `(description ending, amount)` withholding rows."""
    desc = "ACME(US0000000010) Cash Dividend USD 1.00 per Share"
    stmt = _parse_section(
        [
            ["Dividends", "Header", "Currency", "Date", "Description", "Amount"],
            ["Dividends", "Data", "USD", "2026-05-04", f"{desc} (Ordinary Dividend)", "20.00"],
            ["Withholding Tax", "Header", "Currency", "Date", "Description", "Amount", "Code"],
            *(
                ["Withholding Tax", "Data", "USD", "2026-05-04", f"{desc}{ending}", amount, ""]
                for ending, amount in tax_rows
            ),
        ]
    )
    [event] = stmt.events
    return event.detail, stmt.warnings


def test_adr_statement_takes_the_tax_country_from_the_row_and_the_split_ex_date() -> None:
    raw = b"""\
Statement,Header,Field Name,Field Value
Statement,Data,BrokerName,Interactive Brokers LLC
Statement,Data,Title,Activity Statement
Statement,Data,Period,"January 1, 2026 - December 31, 2026"
Account Information,Header,Field Name,Field Value
Account Information,Data,Account,U1234567
Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,Date/Time,Quantity,T. Price,C. Price,Proceeds,Comm/Fee,Basis,Realized P/L,MTM P/L,Code
Trades,Data,Order,Stocks,USD,ACME,"2026-02-10, 10:15:00",10,100.00,101.00,-1000.00,-1.00,1001.00,0,10.00,O
Corporate Actions,Header,Asset Category,Currency,Report Date,Date/Time,Description,Quantity,Proceeds,Value,Realized P/L,Code
Corporate Actions,Data,Stocks,USD,2026-03-10,"2026-03-09, 20:25:00","ACME(US0000000010) Split 2 for 1 (ACME, ACME CORP, US0000000010)",10,0,0,0,
Corporate Actions,Data,Total,,,,,,0,0,0,
Dividends,Header,Currency,Date,Description,Amount
Dividends,Data,USD,2026-05-04,ACME(US0000000010) Cash Dividend USD 1.00 per Share (Ordinary Dividend),20.00
Withholding Tax,Header,Currency,Date,Description,Amount,Code
Withholding Tax,Data,USD,2026-05-04,ACME(US0000000010) Cash Dividend USD 1.00 per Share - TW Tax,-4.20,
"""
    stmt = parse(detect(raw, "activity.csv"), raw, "activity.csv")

    [dividend] = [e for e in stmt.events if e.event_type == "DIVIDEND"]
    assert dividend.detail["dividend_tax_country"] == "TW"
    [warning] = stmt.warnings
    assert "corporate action" in warning and "ACME" in warning and "2026-03-10" in warning


@pytest.mark.parametrize(
    "tax_rows",
    [
        [(" - tw tax (Exempt)", "-4.20")],
        [(" - US Tax", "-3.00"), (" - US Tax", "3.00"), (" - TW Tax", "-4.20")],
    ],
)
def test_tax_country_comes_from_the_rows_that_still_charge_tax(
    tax_rows: list[tuple[str, str]],
) -> None:
    detail, warnings = _dividend(*tax_rows)
    assert detail["dividend_tax_country"] == "TW"
    assert warnings == []


@pytest.mark.parametrize(
    "tax_rows",
    [
        [(" - TW Tax", "-3.00"), (" - US Tax", "-1.00")],
        [(" - TW Tax", "-3.00"), (" Tax", "-1.00")],
        [(" - TW Tax", "-3.00"), (" - TW Tax", "3.00"), (" Tax", "-4.00")],
    ],
)
def test_unclear_tax_country_is_left_blank_with_a_notice(tax_rows: list[tuple[str, str]]) -> None:
    detail, warnings = _dividend(*tax_rows)
    assert detail["foreign_tax_withheld"] == "4"
    assert "dividend_tax_country" not in detail
    [warning] = warnings
    assert "ACME" in warning and "2026-05-04" in warning


def test_tax_country_falls_back_to_the_isin_when_no_row_names_one() -> None:
    detail, warnings = _dividend((" Tax", "-3.00"))
    assert detail["dividend_tax_country"] == "US"
    assert warnings == []


_ACTION_HEADER = [
    "Corporate Actions",
    "Header",
    "Asset Category",
    "Currency",
    "Report Date",
    "Date/Time",
    "Description",
    "Quantity",
]
_SPLIT = "ACME(US0000000010) Split 2 for 1 (ACME, ACME CORP, US0000000010)"
_MERGER = "ACME(US0000000010) Merged(Acquisition) with SPLIT CORP"


def _action_warnings(*rows: list[str]) -> list[str]:
    return _parse_section([_ACTION_HEADER, *rows]).warnings


def _action_row(report_date: str, date_time: str, desc: str = _SPLIT) -> list[str]:
    return ["Corporate Actions", "Data", "Stocks", "USD", report_date, date_time, desc, "6"]


def test_corporate_action_total_rows_are_skipped_before_their_dates_are_read() -> None:
    totals = [
        ["Corporate Actions", "Data", label, "", "n/a", "n/a", "", "0"]
        for label in ("Total", "Total in USD")
    ]
    assert len(_action_warnings(_action_row("2026-03-10", "2026-03-10"), *totals)) == 1


@pytest.mark.parametrize(
    ("desc", "report_date", "expected"),
    [
        (_SPLIT, "2026-03-10", "2026-03-10"),
        (_SPLIT, "", "2026-03-09"),
        (_MERGER, "2026-03-10", "2026-03-09"),
    ],
)
def test_corporate_action_notice_date(desc: str, report_date: str, expected: str) -> None:
    [warning] = _action_warnings(_action_row(report_date, "2026-03-09, 20:25:00", desc))
    assert expected in warning
