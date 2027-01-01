"""Fixed deposits that pay their interest at maturity (#618). All names and amounts are made up."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from chavanni.core import clock
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.ledger.fixed_deposits import interest_payout
from chavanni.core.ledger.quality import FD_BALANCE_ESTIMATED, FD_INTEREST_AT_MATURITY
from tests.support.app import mcp_call

from .test_manual_account_ownership import (
    _FD_HEADER,
    ORIGIN,
    PAN,
    _fd_manual,
    _fd_row,
    chavanni,
    client_for,
    import_file,
    setup,
)

MATURITY = "2027-12-31"


def on(monkeypatch, day: date) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(day.year, day.month, day.day, 6, tzinfo=UTC))


@pytest.fixture
def app(tmp_path, monkeypatch):
    on(monkeypatch, date(2027, 1, 1))
    cfg, conn = setup(tmp_path)
    with conn, client_for(cfg, conn) as client:
        yield cfg, conn, client
    conn.close()


def open_fd(client, reference="FD-A", *, amount="50000", day="2025-01-01", rate="7", maturity=MATURITY):
    response = _fd_manual(
        client, amount, trade_date=day, fd_reference=reference, fd_rate_pct=rate,
        fd_maturity_date=maturity,
    )
    assert response.status_code == 200, response.text
    return response.json()


def move(client, fd, event_type, day, amount, **extra):
    response = _fd_manual(
        client, amount, event_type=event_type, trade_date=day,
        fd_instrument_id=fd["instrument_id"], account_id=fd["account_id"], **extra,
    )
    assert response.status_code == 200, response.text


def patch(client, fd, **fields):
    return client.patch(
        f"/api/fixed-deposits/{fd['instrument_id']}",
        json={"account_id": fd["account_id"], **fields}, headers=ORIGIN,
    )


def choose(client, fd):
    response = patch(client, fd, interest_payout="at_maturity")
    assert response.status_code == 200, response.text


def choose_frequency(client, fd, frequency):
    response = patch(client, fd, interest_payout=frequency)
    assert response.status_code == 200, response.text


def holding(client, fd) -> dict:
    return next(
        h for h in client.get("/api/holdings").json() if h["instrument_id"] == fd["instrument_id"]
    )


def codes(client, fd) -> set[str]:
    return {r["code"] for r in holding(client, fd)["quality"]["reasons"]}


def payout(client, fd) -> str | None:
    detail = client.get(f"/api/holdings/{fd['instrument_id']}").json()
    (deposit,) = detail["fixed_deposits"]
    return deposit["interest_payout"]


def health_codes(client) -> set[str]:
    return {item["code"] for item in client.get("/api/data-health").json()["items"]}


def returns(client, *deposits) -> tuple:
    overview = client.get("/api/overview").json()
    return (
        overview["xirr_pct"], overview["twr_pct"], overview["xirr_excluded_count"],
        overview["twr_excluded_count"],
        *(holding(client, fd)["xirr_pct"] for fd in deposits),
    )


def test_at_maturity_leaves_quality_without_changing_any_return(app):
    cfg, _conn, client = app
    waiting = open_fd(client, "FD-A")
    paid = open_fd(client, "FD-B")
    move(client, paid, "INTEREST", "2026-01-01", "3500")
    move(client, paid, "INTEREST", "2027-01-01", "3745")

    before = returns(client, waiting, paid)
    assert before[0] == "7.0" and before[2] == 1 and before[-2:] == (None, "7.0")
    assert codes(client, waiting) == {FD_BALANCE_ESTIMATED}
    assert FD_BALANCE_ESTIMATED in health_codes(client)

    choose(client, waiting)

    assert returns(client, waiting, paid) == before
    held = holding(client, waiting)
    assert held["quality"]["state"] == "estimated"
    assert codes(client, waiting) == {FD_INTEREST_AT_MATURITY}
    assert "31 Dec 2027" in held["quality_note"]
    assert held["market_value"] == "50000.00"
    assert not health_codes(client) & {FD_BALANCE_ESTIMATED, FD_INTEREST_AT_MATURITY}
    left_out = client.get("/api/overview").json()["returns_left_out"]
    assert [(r["code"], r["count"], r["twr"]) for r in left_out] == [(FD_INTEREST_AT_MATURITY, 1, True)]

    health = mcp_call(cfg, "get_data_health", {})
    assert health["summary"]["attention_count"] == client.get("/api/data-health").json()["summary"]["attention_count"]
    assert not {i["code"] for i in health["items"]} & {FD_BALANCE_ESTIMATED, FD_INTEREST_AT_MATURITY}
    rows = {r["instrument_id"]: r for r in mcp_call(cfg, "get_holdings", {})["rows"]}
    assert rows[waiting["instrument_id"]]["fd_interest_payout"] == "at_maturity"
    assert rows[paid["instrument_id"]]["fd_interest_payout"] is None
    assert {r["code"] for r in rows[waiting["instrument_id"]]["quality"]["reasons"]} == {FD_INTEREST_AT_MATURITY}


def test_past_maturity_warning_returns_the_day_after_maturity(app, monkeypatch):
    _cfg, _conn, client = app
    fd = open_fd(client)
    choose(client, fd)

    on(monkeypatch, date.fromisoformat(MATURITY))
    assert codes(client, fd) == {FD_INTEREST_AT_MATURITY}
    assert FD_BALANCE_ESTIMATED not in health_codes(client)

    on(monkeypatch, date.fromisoformat(MATURITY) + timedelta(days=1))
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}
    assert FD_BALANCE_ESTIMATED in health_codes(client)
    assert payout(client, fd) == "at_maturity"


def test_young_and_zero_rate_deposits_are_unchanged(app):
    _cfg, _conn, client = app
    young = open_fd(client, "FD-YOUNG", day="2026-10-01")
    zero = open_fd(client, "FD-ZERO", rate="0")
    for fd in (young, zero):
        before = returns(client, fd)
        choose(client, fd)
        assert returns(client, fd) == before
        assert holding(client, fd)["quality"]["state"] == "exact"


def test_a_bank_snapshot_deposit_has_no_payout_choice(app):
    cfg, conn, client = app
    header = "account,pan,kind,name,event_type,trade_date,amount,fd_reference,maturity_date\n"
    row = ("Example Bank", PAN, "fixed_deposit", "Snapshot FD", "VALUATION", "2025-01-01", "10000",
           "FD-SNAP", MATURITY)
    import_file(conn, cfg, chavanni(row, header=header), "snap.csv", pan=PAN)
    (held,) = client.get("/api/holdings").json()
    (account,) = conn.execute("SELECT DISTINCT account_id FROM ledger_events")
    fd = {"instrument_id": held["instrument_id"], "account_id": account["account_id"]}
    assert patch(client, fd, interest_payout="at_maturity").status_code == 400
    assert payout(client, fd) is None
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}


def test_the_choice_survives_edits_and_new_transactions(app):
    _cfg, _conn, client = app
    fd = open_fd(client)
    choose(client, fd)

    assert patch(client, fd, rate_pct="7.5").status_code == 200
    assert payout(client, fd) == "at_maturity"
    move(client, fd, "CONTRIBUTION", "2026-02-01", "1000")
    move(client, fd, "CONTRIBUTION", "2026-03-01", "1000", fd_rate_pct="7.6")
    move(client, fd, "CONTRIBUTION", "2026-04-01", "1000", fd_maturity_date="2028-06-30")
    assert payout(client, fd) == "at_maturity"

    assert patch(client, fd, interest_payout=None).status_code == 200
    assert payout(client, fd) is None
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}


def test_invalid_payout_choices_are_refused(app):
    _cfg, _conn, client = app
    fd = open_fd(client, maturity=None)
    assert patch(client, fd, interest_payout="monthly").status_code == 200
    assert payout(client, fd) == "monthly"
    assert patch(client, fd, interest_payout="quarterly").status_code == 200
    assert payout(client, fd) == "quarterly"
    assert patch(client, fd, interest_payout="weekly").status_code == 400
    assert payout(client, fd) == "quarterly"
    assert patch(client, fd, interest_payout="at_maturity").status_code == 400
    assert patch(client, fd, maturity_date=MATURITY, interest_payout="at_maturity").status_code == 200
    assert patch(client, fd, maturity_date=None).status_code == 400
    assert patch(client, fd, maturity_date=None, interest_payout="at_maturity").status_code == 400
    assert payout(client, fd) == "at_maturity"
    assert patch(client, fd, maturity_date=None, interest_payout=None).status_code == 200
    assert payout(client, fd) is None


@pytest.mark.parametrize(("frequency", "days"), [
    ("monthly", 61),
    ("quarterly", 122),
])
def test_monthly_and_quarterly_freshness_uses_opening_then_latest_credit(app, monkeypatch, frequency, days):
    _cfg, _conn, client = app
    fd = open_fd(client, maturity=None, day="2026-01-01")
    choose_frequency(client, fd, frequency)

    on(monkeypatch, date(2026, 1, 1) + timedelta(days=days - 1))
    assert codes(client, fd) == set()
    on(monkeypatch, date(2026, 1, 1) + timedelta(days=days))
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}
    item = next(item for item in client.get("/api/data-health").json()["items"]
                if item["code"] == FD_BALANCE_ESTIMATED)
    assert item["instrument_id"] == fd["instrument_id"]
    assert "Interest records may be incomplete" in holding(client, fd)["quality_note"]
    assert holding(client, fd)["quality"]["state"] == "estimated"
    overview = client.get("/api/overview").json()
    assert overview["xirr_excluded_count"] == overview["twr_excluded_count"] == 1
    left_out = overview["returns_left_out"]
    assert [(row["code"], row["count"], row["twr"]) for row in left_out] == [
        (FD_BALANCE_ESTIMATED, 1, True),
    ]

    credit_day = date(2026, 1, 1) + timedelta(days=days + 1)
    on(monkeypatch, credit_day)
    move(client, fd, "INTEREST", credit_day.isoformat(), "100")
    assert codes(client, fd) == set()
    (past,) = mcp_call(
        _cfg, "get_holdings", {"as_of": (date(2026, 1, 1) + timedelta(days=days)).isoformat()}
    )["rows"]
    assert {reason["code"] for reason in past["quality"]["reasons"]} == {FD_BALANCE_ESTIMATED}
    on(monkeypatch, date(2026, 1, 1) + timedelta(days * 2))
    assert codes(client, fd) == set()
    on(monkeypatch, date(2026, 1, 1) + timedelta(days * 2 + 1))
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}


@pytest.mark.parametrize("final_interest", [False, True])
def test_same_day_renewal_starts_fresh_without_a_new_cycle_interest_credit(app, monkeypatch, final_interest):
    _cfg, _conn, client = app
    fd = open_fd(client, day="2025-01-01", maturity=None)
    choose_frequency(client, fd, "monthly")
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}
    if final_interest:
        renew_by_hand(client, fd, closed_on="2026-12-01", reopened_on="2026-12-01")
    else:
        move(client, fd, "WITHDRAWAL", "2026-12-01", "50000")
        move(client, fd, "CONTRIBUTION", "2026-12-01", "50000")
    assert payout(client, fd) is None
    assert codes(client, fd) == set()
    choose_frequency(client, fd, "monthly")

    on(monkeypatch, date(2027, 1, 1))
    assert codes(client, fd) == set()
    assert not any(item["code"] == FD_BALANCE_ESTIMATED
                   for item in client.get("/api/data-health").json()["items"])

    on(monkeypatch, date(2027, 1, 31))  # 61 days after the new cycle opened.
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}


def test_closing_an_overdue_monthly_deposit_clears_quality_warning(app):
    _cfg, _conn, client = app
    fd = open_fd(client, day="2026-01-01", maturity=None)
    choose_frequency(client, fd, "monthly")
    assert FD_BALANCE_ESTIMATED in health_codes(client)

    move(client, fd, "WITHDRAWAL", "2026-12-01", "50000")

    assert FD_BALANCE_ESTIMATED not in health_codes(client)


@pytest.mark.parametrize("frequency", ["monthly", "quarterly"])
def test_frequency_choice_uses_cycle_marker_for_same_day_renewal_and_past_reports(app, frequency):
    cfg, _conn, client = app
    fd = open_fd(client, day="2023-01-01", maturity=None)
    choose_frequency(client, fd, frequency)
    assert payout(client, fd) == frequency

    renew_by_hand(client, fd, closed_on="2025-06-01", reopened_on="2025-06-01")
    assert payout(client, fd) is None
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}

    choose_frequency(client, fd, frequency)
    assert payout(client, fd) == frequency
    (past,) = mcp_call(cfg, "get_holdings", {"as_of": "2024-12-31"})["rows"]
    assert past["fd_interest_payout"] is None


def test_a_deposit_without_its_opening_contribution_refuses_the_choice(app):
    _cfg, _conn, client = app
    response = _fd_manual(
        client, "100", event_type="INTEREST", trade_date="2025-01-01", fd_reference="FD-A",
        fd_rate_pct="7", fd_maturity_date=MATURITY,
    )
    assert response.status_code == 200, response.text
    fd = response.json()
    refused = patch(client, fd, interest_payout="at_maturity")
    assert refused.status_code == 400
    assert "opening contribution" in refused.json()["detail"]

    move(client, fd, "CONTRIBUTION", "2025-01-01", "50000")
    choose(client, fd)
    assert payout(client, fd) == "at_maturity"


def test_a_closed_cycle_does_not_take_a_choice_made_before_the_renewal_is_recorded(app):
    cfg, _conn, client = app
    fd = open_fd(client, day="2022-01-01")
    move(client, fd, "INTEREST", "2024-01-01", "7000")
    move(client, fd, "WITHDRAWAL", "2024-01-01", "57000")
    assert not any(h["instrument_id"] == fd["instrument_id"] for h in client.get("/api/holdings").json())
    move(client, fd, "INTEREST", "2026-01-01", "100")
    assert patch(client, fd, interest_payout="at_maturity").status_code == 400
    (past,) = mcp_call(cfg, "get_holdings", {"as_of": "2023-12-31"})["rows"]
    assert {r["code"] for r in past["quality"]["reasons"]} == {FD_BALANCE_ESTIMATED}

    move(client, fd, "CONTRIBUTION", "2025-01-01", "57000")
    choose(client, fd)
    assert payout(client, fd) == "at_maturity"


def renew_by_hand(client, fd, *, closed_on: str, reopened_on: str) -> None:
    move(client, fd, "INTEREST", closed_on, "7000")
    move(client, fd, "WITHDRAWAL", closed_on, "57000")
    move(client, fd, "CONTRIBUTION", reopened_on, "57000")


@pytest.mark.parametrize("reopened_on", ["2025-06-01", "2025-06-05"])
def test_a_renewed_deposit_does_not_inherit_the_choice(app, reopened_on):
    _cfg, _conn, client = app
    fd = open_fd(client, day="2023-01-01")
    choose(client, fd)
    assert codes(client, fd) == {FD_INTEREST_AT_MATURITY}

    renew_by_hand(client, fd, closed_on="2025-06-01", reopened_on=reopened_on)
    # A rate-only edit must not bring the old choice back.
    assert patch(client, fd, rate_pct="6.5").status_code == 200
    assert payout(client, fd) is None
    assert FD_INTEREST_AT_MATURITY not in codes(client, fd)

    choose(client, fd)
    assert payout(client, fd) == "at_maturity"


@pytest.mark.parametrize("how", ["transaction", "edit"])
@pytest.mark.parametrize(("day", "kept"), [("2027-12-30", True), (MATURITY, False), ("2028-01-05", False)])
def test_moving_the_maturity_date_is_a_renewal_only_once_matured(app, monkeypatch, how, day, kept):
    _cfg, _conn, client = app
    fd = open_fd(client)
    choose(client, fd)
    on(monkeypatch, date.fromisoformat(day))
    if how == "transaction":
        move(client, fd, "INTEREST", day, "10000", fd_maturity_date="2030-12-31")
    else:
        assert patch(client, fd, maturity_date="2030-12-31").status_code == 200
    assert payout(client, fd) == ("at_maturity" if kept else None)


def test_a_same_day_renewal_after_tax_drops_the_choice(app):
    _cfg, _conn, client = app
    fd = open_fd(client, day="2023-01-01")
    choose(client, fd)
    for event_type, amount in (("INTEREST", "7000"), ("WITHDRAWAL", "56300"), ("CONTRIBUTION", "56300")):
        move(client, fd, event_type, "2025-06-01", amount)
    assert payout(client, fd) is None


def test_a_renewal_imported_from_csv_drops_the_choice(app):
    cfg, conn, client = app
    fd = open_fd(client, "FD-A", day="2023-01-01")
    choose(client, fd)
    rows = [
        _fd_row(kind, "2025-06-01", amount, "FD-A")
        for kind, amount in (("INTEREST", "7000"), ("WITHDRAWAL", "57000"), ("CONTRIBUTION", "57000"))
    ]
    _preview, result = import_file(conn, cfg, chavanni(*rows, header=_FD_HEADER), "renew.csv", pan=PAN)
    assert result.inserted_events == 3
    assert payout(client, fd) is None
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}


def test_top_ups_part_withdrawals_and_earlier_entries_keep_the_choice(app):
    _cfg, _conn, client = app
    fd = open_fd(client)
    choose(client, fd)
    move(client, fd, "INTEREST", "2025-06-01", "500")
    move(client, fd, "WITHDRAWAL", "2025-06-01", "500")
    move(client, fd, "CONTRIBUTION", "2025-06-01", "100")
    move(client, fd, "WITHDRAWAL", "2025-07-01", "20000")
    move(client, fd, "CONTRIBUTION", "2025-07-01", "5000")
    assert payout(client, fd) == "at_maturity"
    # An earlier deposit cycle entered afterwards is not a renewal of the chosen one.
    move(client, fd, "CONTRIBUTION", "2022-01-01", "1000")
    move(client, fd, "WITHDRAWAL", "2022-02-01", "1000")
    assert payout(client, fd) == "at_maturity"


def test_reversing_the_renewal_entries_restores_the_choice(app):
    _cfg, conn, client = app
    fd = open_fd(client, day="2023-01-01")
    choose(client, fd)
    renew_by_hand(client, fd, closed_on="2025-06-01", reopened_on="2025-06-05")
    assert payout(client, fd) is None
    reverse_entries(client, conn, "trade_date > '2024-01-01'")
    assert payout(client, fd) == "at_maturity"


def reverse_entries(client, conn, where: str) -> None:
    ids = [r["id"] for r in conn.execute(f"SELECT id FROM ledger_events WHERE {where}")]
    response = client.post("/api/events/bulk-delete", json={"event_ids": ids}, headers=ORIGIN)
    assert response.status_code == 200, response.text


def test_reversing_the_first_deposit_does_not_give_its_choice_to_the_renewal(app):
    _cfg, conn, client = app
    fd = open_fd(client, day="2022-01-01")
    choose(client, fd)
    renew_by_hand(client, fd, closed_on="2025-06-01", reopened_on="2025-06-05")
    reverse_entries(client, conn, "trade_date < '2025-06-05'")
    assert payout(client, fd) is None
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}


def test_a_choice_made_for_the_renewal_does_not_reach_the_first_deposit(app):
    cfg, conn, client = app
    fd = open_fd(client, day="2022-01-01")
    renew_by_hand(client, fd, closed_on="2025-06-01", reopened_on="2025-06-05")
    choose(client, fd)
    assert payout(client, fd) == "at_maturity"

    (past,) = mcp_call(cfg, "get_holdings", {"as_of": "2024-12-31"})["rows"]
    assert past["fd_interest_payout"] is None
    assert {r["code"] for r in past["quality"]["reasons"]} == {FD_BALANCE_ESTIMATED}

    reverse_entries(client, conn, "trade_date >= '2025-06-01'")
    assert payout(client, fd) is None
    assert codes(client, fd) == {FD_BALANCE_ESTIMATED}


@pytest.mark.parametrize("saved", [
    {"interest_payout": "at_maturity"},
    {"interest_payout": "at_maturity", "interest_payout_from": "soon"},
    {"interest_payout": "at_maturity", "interest_payout_from": 5},
    {"interest_payout": ["x"], "interest_payout_from": "2025-01-01"},
])
def test_malformed_saved_choice_reads_as_unspecified(app, saved):
    _cfg, conn, client = app
    fd = open_fd(client)
    ledger = load_ledger(conn)
    inst = ledger.instruments[fd["instrument_id"]]
    terms = {**inst.metadata["fixed_deposit"], **saved}
    broken = replace(ledger, instruments={
        **ledger.instruments, inst.id: replace(inst, metadata={"fixed_deposit": terms}),
    })
    assert interest_payout(broken, inst.id) is None
    assert Decimal(holding(client, fd)["market_value"]) == 50000
