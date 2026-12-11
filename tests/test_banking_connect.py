import json
from datetime import datetime, timedelta

import pytest

from dashboard.banking.client import EnableBankingClient
from dashboard.banking.connect import (
    InvalidStateError,
    complete_connection,
    consent_valid_until,
    disconnect,
    start_connection,
)
from dashboard.banking.models import STATUS_AUTHORIZED, STATUS_REVOKED, Account, AccountSessionLink
from dashboard.banking.repository import BankingRepository
from tests.banking_fakes import APP_ID, FAKE_HASH, FakeBank, json_body, session_answer, write_key

NOW = datetime(2026, 4, 10, 8, 0, 0)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from dashboard.database.operations import DatabaseManager

    db = DatabaseManager(database_url=f"sqlite:///{tmp_path}/bank.db")
    bank = FakeBank()
    key_path, _ = write_key(tmp_path)
    client = EnableBankingClient(APP_ID, key_path, transport=bank.transport())
    return db, bank, client, BankingRepository(db)


def _rows(db, model):
    from sqlmodel import select

    with db.get_session() as session:
        return list(session.exec(select(model)).all())


def test_start_connection_stores_a_state_and_returns_the_bank_url(env):
    db, bank, client, repo = env
    bank.on("POST", "/auth", (200, {"url": "https://bank.example/auth", "authorization_id": "a"}))
    valid_until = consent_valid_until({"maximum_consent_validity": 15552000}, NOW)

    url = start_connection(
        db, client, aspsp_name="Banco Sintetico", country="ES", redirect_url="https://app.example/banking/callback",
        valid_until=valid_until, now=NOW,
    )

    assert url == "https://bank.example/auth"
    body = json_body(bank.calls("POST", "/auth")[0])
    assert body["aspsp"] == {"name": "Banco Sintetico", "country": "ES"}
    assert body["redirect_url"] == "https://app.example/banking/callback"
    assert body["psu_type"] == "personal" and body["language"] == "es"
    assert body["access"]["valid_until"].startswith("2026-10-07")  # 180 days later
    assert repo.consume_auth_state(body["state"], NOW + timedelta(minutes=1)) is True


@pytest.mark.parametrize("case", ["unknown", "expired", "reused"])
def test_the_callback_rejects_a_bad_state_without_calling_the_api(env, case):
    db, bank, client, repo = env
    bank.on("POST", "/sessions", (200, session_answer()))
    repo.create_auth_state("st", timedelta(minutes=30), NOW)
    when = NOW
    if case == "expired":
        when = NOW + timedelta(minutes=31)
    if case == "reused":
        complete_connection(db, client, code="c", state="st", now=NOW)
        bank.requests.clear()

    with pytest.raises(InvalidStateError):
        complete_connection(db, client, code="c", state="nope" if case == "unknown" else "st", now=when)

    assert bank.requests == []


def test_the_callback_links_accounts_by_identification_hash_across_sessions(env):
    db, bank, client, repo = env
    bank.on(
        "POST", "/sessions",
        (200, session_answer(session_id="sess-1", uid="uid-1")),
        (200, session_answer(session_id="sess-2", uid="uid-2")),
    )
    repo.create_auth_state("s1", timedelta(minutes=30), NOW)
    repo.create_auth_state("s2", timedelta(minutes=30), NOW + timedelta(days=1))

    first = complete_connection(db, client, code="c1", state="s1", now=NOW)
    second = complete_connection(db, client, code="c2", state="s2", now=NOW + timedelta(days=1))

    accounts = _rows(db, Account)
    assert len(accounts) == 1 and accounts[0].identification_hash == FAKE_HASH
    assert accounts[0].iban_last4 == "1234"
    assert "ES0000000000000000001234" not in json.dumps([a.model_dump(mode="json") for a in accounts])
    assert first.connection_id == second.connection_id
    assert [(l.session_id, l.account_uid) for l in _rows(db, AccountSessionLink)] == [("sess-1", "uid-1"), ("sess-2", "uid-2")]
    assert repo.open_session_ids(second.connection_id) == ["sess-2"]  # one active session per bank
    assert repo.current_uid(accounts[0].id) == "uid-2"
    connection = repo.get_connection(second.connection_id)
    assert connection.status == STATUS_AUTHORIZED and connection.valid_until == datetime(2027, 6, 1, 10, 0)


def test_disconnect_revokes_the_session_and_keeps_the_movements(env):
    db, bank, client, repo = env
    bank.on("POST", "/sessions", (200, session_answer())).on("DELETE", "/sessions/sess-1", (404, {"error": "CLOSED_SESSION"}))
    repo.create_auth_state("st", timedelta(minutes=30), NOW)
    result = complete_connection(db, client, code="c", state="st", now=NOW)

    disconnect(db, client, result.connection_id, now=NOW)

    assert len(bank.calls("DELETE", "/sessions/sess-1")) == 1
    assert repo.get_connection(result.connection_id).status == STATUS_REVOKED
    assert repo.open_session_ids(result.connection_id) == []
    assert repo.current_uid(_rows(db, Account)[0].id) is None
