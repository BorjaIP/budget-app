import logging
from datetime import datetime, timedelta

import pytest

from dashboard.banking.client import EnableBankingClient
from dashboard.banking.connect import complete_connection
from dashboard.banking.models import STATUS_NEEDS_REAUTH, SyncRun
from dashboard.banking.repository import BankingRepository
from dashboard.banking.sync import (
    STATUS_BUDGET_EXHAUSTED,
    STATUS_OK,
    STATUS_PAUSED,
    STATUS_RATE_LIMITED,
    STATUS_REAUTH,
    due_accounts,
    run_sync,
)
from tests.banking_fakes import APP_ID, FakeBank, session_answer, tx, write_key

NOW = datetime(2026, 4, 10, 8, 0, 0)
TX_PATH = "/accounts/uid-1/transactions"
BAL_PATH = "/accounts/uid-1/balances"
CLOSING = {"balances": [{"balance_type": "CLBD", "balance_amount": {"currency": "EUR", "amount": "1000.00"}}]}

PAGE_ONE = {
    "transactions": [
        tx("2026-04-01", "20.00", ref="r1", text="Supermercado sintetico"),
        tx("2026-04-02", "1500.00", "CRDT", ref="r2", text="Nomina sintetica"),
        tx("2026-04-09", "9.99", status="PDNG", text="Pendiente sintetico"),
    ],
    "continuation_key": "next-1",
}
PAGE_TWO = {"transactions": [tx("2026-04-05", "30.00", ref="r3", text="Gasolina sintetica")], "continuation_key": None}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from dashboard.database.operations import DatabaseManager

    db = DatabaseManager(database_url=f"sqlite:///{tmp_path}/bank.db")
    bank = FakeBank().on("POST", "/sessions", (200, session_answer()))
    key_path, _ = write_key(tmp_path)
    client = EnableBankingClient(APP_ID, key_path, transport=bank.transport())
    repo = BankingRepository(db)
    repo.create_auth_state("st", timedelta(minutes=30), NOW)
    complete_connection(db, client, code="code-1", state="st", now=NOW)
    account = repo.list_accounts()[0]
    bank.requests.clear()
    return db, bank, client, repo, account


def _runs(db) -> list[SyncRun]:
    from sqlmodel import select

    with db.get_session() as session:
        return list(session.exec(select(SyncRun).order_by(SyncRun.id)).all())


def test_first_sync_backfills_two_pages_of_booked_rows_with_balances(setup):
    db, bank, client, repo, account = setup
    bank.on("GET", TX_PATH, (200, PAGE_ONE), (200, PAGE_TWO)).on("GET", BAL_PATH, (200, CLOSING))

    result = run_sync(db, client, account, now=NOW)

    assert result.status == STATUS_OK
    assert (result.fetched, result.inserted, result.skipped) == (4, 3, 0)
    first = bank.calls("GET", TX_PATH)[0]
    assert first.url.params["strategy"] == "longest" and "date_from" not in first.url.params
    rows = {e.concept: e for e in db.get_all_expenses()}
    assert set(rows) == {"Supermercado sintetico", "Nomina sintetica", "Gasolina sintetica"}  # PDNG never stored
    assert rows["Gasolina sintetica"].balance == 1000.0
    assert rows["Nomina sintetica"].balance == 1030.0
    assert rows["Supermercado sintetico"].balance == -470.0
    assert {e.source for e in rows.values()} == {"bank"}
    assert repo.latest_balance(account.id).amount == 1000.0
    run = _runs(db)[-1]
    assert (run.fetched, run.inserted, run.skipped, run.api_calls, run.error_code) == (4, 3, 0, 3, None)


def test_without_a_balance_snapshot_rows_get_zero(setup):
    db, bank, client, _, account = setup
    bank.on("GET", TX_PATH, (200, PAGE_TWO)).on("GET", BAL_PATH, (200, {"balances": []}))

    run_sync(db, client, account, now=NOW)

    assert [e.balance for e in db.get_all_expenses()] == [0.0]


def test_an_empty_page_with_a_continuation_key_keeps_going(setup):
    db, bank, client, _, account = setup
    bank.on("GET", TX_PATH, (200, {"transactions": [], "continuation_key": "k"}), (200, PAGE_TWO)).on("GET", BAL_PATH, (200, CLOSING))

    result = run_sync(db, client, account, now=NOW)

    assert result.inserted == 1
    assert len(bank.calls("GET", TX_PATH)) == 2


def test_a_second_sync_over_the_same_window_inserts_no_duplicates(setup):
    db, bank, client, _, account = setup
    bank.on("GET", TX_PATH, (200, PAGE_ONE), (200, PAGE_TWO), (200, PAGE_ONE), (200, PAGE_TWO)).on("GET", BAL_PATH, (200, CLOSING))
    run_sync(db, client, account, now=NOW)
    bank.requests.clear()

    result = run_sync(db, client, account, now=NOW + timedelta(hours=25))  # past the 24 h budget window

    assert result.status == STATUS_OK
    assert (result.inserted, result.skipped) == (0, 3)
    assert len(db.get_all_expenses()) == 3
    params = bank.calls("GET", TX_PATH)[0].url.params
    assert params["strategy"] == "default"
    assert params["date_from"] == "2026-03-29"  # newest booked 2026-04-05 minus 7 days


def test_rate_limit_pauses_the_account_for_six_hours(setup):
    db, bank, client, _, account = setup
    bank.on("GET", TX_PATH, (429, {"error": "ASPSP_RATE_LIMIT_EXCEEDED"}))

    result = run_sync(db, client, account, now=NOW)

    assert result.status == STATUS_RATE_LIMITED
    assert result.next_allowed_at == NOW + timedelta(hours=6)
    assert _runs(db)[-1].error_code == "ASPSP_RATE_LIMIT_EXCEEDED"
    bank.requests.clear()
    paused = run_sync(db, client, account, now=NOW + timedelta(hours=5))
    assert paused.status == STATUS_PAUSED and bank.requests == []


def test_an_expired_session_marks_the_connection_for_reauthorisation(setup):
    db, bank, client, repo, account = setup
    bank.on("GET", TX_PATH, (401, {"error": "EXPIRED_SESSION"}))

    result = run_sync(db, client, account, now=NOW)

    assert result.status == STATUS_REAUTH and result.error_code == "EXPIRED_SESSION"
    connection = repo.get_connection(account.connection_id)
    assert (connection.status, connection.last_error_code) == (STATUS_NEEDS_REAUTH, "EXPIRED_SESSION")
    assert repo.open_session_ids(account.connection_id) == []
    bank.requests.clear()
    assert run_sync(db, client, account, now=NOW).status == STATUS_REAUTH
    assert bank.requests == []
    assert due_accounts(db, timedelta(hours=12), NOW) == []


def test_the_daily_budget_stops_a_third_run_without_calling_the_bank(setup):
    db, bank, client, _, account = setup
    bank.on("GET", TX_PATH, (200, PAGE_TWO)).on("GET", BAL_PATH, (200, CLOSING))
    assert run_sync(db, client, account, now=NOW).status == STATUS_OK
    assert run_sync(db, client, account, now=NOW + timedelta(hours=1)).status == STATUS_OK
    bank.requests.clear()

    result = run_sync(db, client, account, now=NOW + timedelta(hours=2))

    assert result.status == STATUS_BUDGET_EXHAUSTED and bank.requests == []
    assert run_sync(db, client, account, now=NOW + timedelta(hours=25)).status == STATUS_OK


def test_sync_logs_hold_no_concepts_session_ids_or_amounts(setup, caplog):
    db, bank, client, _, account = setup
    bank.on("GET", TX_PATH, (200, PAGE_ONE), (200, PAGE_TWO)).on("GET", BAL_PATH, (200, CLOSING))

    with caplog.at_level(logging.INFO, logger="dashboard"):
        run_sync(db, client, account, now=NOW)

    assert "fetched=4 inserted=3" in caplog.text
    for secret in ("sintetic", "sess-1", "uid-1", "1500", account.identification_hash):
        assert secret not in caplog.text


def test_due_accounts_skips_accounts_synced_recently(setup):
    db, bank, client, _, account = setup
    bank.on("GET", TX_PATH, (200, PAGE_TWO)).on("GET", BAL_PATH, (200, CLOSING))
    assert [a.id for a in due_accounts(db, timedelta(hours=12), NOW)] == [account.id]

    run_sync(db, client, account, now=NOW)

    assert due_accounts(db, timedelta(hours=12), NOW + timedelta(hours=1)) == []
    assert [a.id for a in due_accounts(db, timedelta(hours=12), NOW + timedelta(hours=13))] == [account.id]


def test_a_non_numeric_amount_is_skipped_and_the_rest_imported(setup):
    db, bank, client, _, account = setup
    page = {"transactions": [tx("2026-04-01", "NaN", ref="bad"), tx("2026-04-02", "5.00", ref="ok")], "continuation_key": None}
    bank.on("GET", TX_PATH, (200, page)).on("GET", BAL_PATH, (200, CLOSING))

    result = run_sync(db, client, account, now=NOW)

    assert (result.status, result.inserted, result.skipped) == (STATUS_OK, 1, 1)
    assert [e.balance for e in db.get_all_expenses()] == [1000.0]


def test_an_unexpected_failure_still_records_the_run_and_its_requests(setup, monkeypatch):
    db, bank, client, _, account = setup
    bank.on("GET", TX_PATH, (200, PAGE_TWO)).on("GET", BAL_PATH, (200, CLOSING))

    def broken(*args, **kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(db, "bulk_insert_with_dedupe", broken)

    result = run_sync(db, client, account, now=NOW)

    run = _runs(db)[-1]
    assert result.error_code == "UNEXPECTED_ERROR"
    assert (run.api_calls, run.error_code) == (2, "UNEXPECTED_ERROR")
    assert run.finished_at is not None
