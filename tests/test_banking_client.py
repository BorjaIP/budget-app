import logging

import httpx
import jwt
import pytest

from dashboard.banking import client as client_module
from dashboard.banking.client import (
    BankingConfigError,
    BankingError,
    EnableBankingClient,
    RateLimitError,
    SessionInvalidError,
)
from tests.banking_fakes import APP_ID, FakeBank, tx, write_key


def _client(tmp_path, bank: FakeBank) -> EnableBankingClient:
    key_path, _ = write_key(tmp_path)
    return EnableBankingClient(APP_ID, key_path, transport=bank.transport())


def test_every_request_carries_a_fresh_rs256_token_for_the_application(tmp_path):
    key_path, public_key = write_key(tmp_path)
    bank = FakeBank().on("GET", "/aspsps", (200, {"aspsps": [{"name": "Banco Sintetico", "country": "ES"}]}))
    client = EnableBankingClient(APP_ID, key_path, transport=bank.transport())

    assert client.list_aspsps("ES") == [{"name": "Banco Sintetico", "country": "ES"}]

    request = bank.requests[0]
    assert request.url.params["country"] == "ES"
    token = request.headers["Authorization"].removeprefix("Bearer ")
    header = jwt.get_unverified_header(token)
    assert header["kid"] == APP_ID and header["alg"] == "RS256"
    claims = jwt.decode(token, public_key, algorithms=["RS256"], audience="api.enablebanking.com", issuer="enablebanking.com")
    assert 0 < claims["exp"] - claims["iat"] <= 86400


def test_a_token_lifetime_over_24_hours_is_refused(tmp_path):
    key_path, _ = write_key(tmp_path)
    with pytest.raises(ValueError):
        EnableBankingClient(APP_ID, key_path, token_ttl=86401)


def test_missing_settings_or_key_raise_a_config_error(tmp_path):
    with pytest.raises(BankingConfigError):
        EnableBankingClient("", tmp_path / "key.pem")
    client = EnableBankingClient(APP_ID, tmp_path / "missing.pem", transport=FakeBank().transport())
    with pytest.raises(BankingConfigError) as error:
        client.list_aspsps()
    assert error.value.code == "KEY_UNREADABLE"


def test_iter_transactions_follows_continuation_keys_through_an_empty_page(tmp_path):
    bank = FakeBank().on(
        "GET",
        "/accounts/uid-1/transactions",
        (200, {"transactions": [tx("2026-01-02", "1.00", ref="a"), tx("2026-01-03", "2.00", ref="b")], "continuation_key": "k1"}),
        (200, {"transactions": [], "continuation_key": "k2"}),
        (200, {"transactions": [tx("2026-01-04", "3.00", ref="c")], "continuation_key": None}),
    )
    client = _client(tmp_path, bank)

    rows = list(client.iter_transactions("uid-1", strategy="longest"))

    assert [r["entry_reference"] for r in rows] == ["a", "b", "c"]
    keys = [r.url.params.get("continuation_key") for r in bank.requests]
    assert keys == [None, "k1", "k2"]
    assert all(r.url.params["strategy"] == "longest" for r in bank.requests)
    assert client.request_count == 3


@pytest.mark.parametrize(
    ("status", "code", "error_type"),
    [
        (401, "EXPIRED_SESSION", SessionInvalidError),
        (401, "CLOSED_SESSION", SessionInvalidError),
        (401, "REVOKED_SESSION", SessionInvalidError),
        (429, "ASPSP_RATE_LIMIT_EXCEEDED", RateLimitError),
        (422, "PSU_HEADER_NOT_PROVIDED", BankingError),
        (422, "WRONG_TRANSACTIONS_PERIOD", BankingError),
    ],
)
def test_http_errors_carry_the_vendor_error_code(tmp_path, status, code, error_type):
    bank = FakeBank().on("GET", "/accounts/uid-1/balances", (status, {"code": status, "error": code, "message": "x"}))
    client = _client(tmp_path, bank)

    with pytest.raises(error_type) as error:
        client.get_balances("uid-1")

    assert error.value.code == code
    assert error.value.status_code == status


def test_an_error_without_a_vendor_code_and_a_network_failure_get_local_codes(tmp_path):
    key_path, _ = write_key(tmp_path)
    plain = EnableBankingClient(APP_ID, key_path, transport=httpx.MockTransport(lambda r: httpx.Response(500, text="oops")))
    with pytest.raises(BankingError) as error:
        plain.get_session("s")
    assert error.value.code == "HTTP_500"

    def offline(request):
        raise httpx.ConnectError("offline", request=request)

    broken = EnableBankingClient(APP_ID, key_path, transport=httpx.MockTransport(offline))
    with pytest.raises(BankingError) as error:
        broken.get_session("s")
    assert error.value.code == "NETWORK_ERROR"


def test_response_bodies_never_reach_the_logs(tmp_path, caplog):
    bank = FakeBank().on("GET", "/accounts/uid-1/balances", (429, {"error": "ASPSP_RATE_LIMIT_EXCEEDED", "message": "SECRET-BODY"}))
    client = _client(tmp_path, bank)

    with caplog.at_level(logging.DEBUG, logger="dashboard.banking"), pytest.raises(RateLimitError):
        client.get_balances("uid-1")

    assert "SECRET-BODY" not in caplog.text
    assert "ASPSP_RATE_LIMIT_EXCEEDED" in caplog.text


def test_a_key_readable_by_others_warns_once(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(client_module, "_warned_keys", set())
    loose, _ = write_key(tmp_path, mode=0o644)

    with caplog.at_level(logging.WARNING, logger="dashboard.banking"):
        assert client_module.key_permissions_ok(loose) is False
        assert client_module.key_permissions_ok(loose) is False

    assert caplog.text.count("chmod 600") == 1


def test_a_private_key_passes_the_permission_check(tmp_path, caplog):
    tight, _ = write_key(tmp_path, mode=0o600)
    with caplog.at_level(logging.WARNING, logger="dashboard.banking"):
        assert client_module.key_permissions_ok(tight) is True
    assert caplog.text == ""


def test_delete_session_accepts_an_empty_answer(tmp_path):
    bank = FakeBank().on("DELETE", "/sessions/sess-1", (200, {}))
    _client(tmp_path, bank).delete_session("sess-1")
    assert len(bank.calls("DELETE", "/sessions/sess-1")) == 1


def test_a_429_without_a_vendor_code_is_still_a_rate_limit(tmp_path):
    key_path, _ = write_key(tmp_path)
    client = EnableBankingClient(APP_ID, key_path, transport=httpx.MockTransport(lambda r: httpx.Response(429, text="slow down")))
    with pytest.raises(RateLimitError) as error:
        client.get_balances("uid-1")
    assert error.value.code == "HTTP_429"


def test_httpx_request_urls_stay_out_of_info_logs():
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
