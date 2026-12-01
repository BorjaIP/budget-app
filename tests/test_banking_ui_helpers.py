import importlib
from datetime import datetime

from dashboard.banking.state import format_day, sync_message
from dashboard.banking.sync import STATUS_BUDGET_EXHAUSTED, STATUS_OK, STATUS_PAUSED, STATUS_REAUTH


def test_dates_read_in_spanish():
    assert format_day(datetime(2027, 6, 12)) == "12 de junio de 2027"
    assert format_day(None) == ""


def test_sync_messages_explain_each_outcome():
    assert sync_message("Banco", STATUS_OK, 1, None) == "Banco: 1 movimiento nuevo."
    assert sync_message("Banco", STATUS_OK, 3, None) == "Banco: 3 movimientos nuevos."
    assert "4 consultas al día" in sync_message("Banco", STATUS_BUDGET_EXHAUSTED, 0, None)
    assert "14:30" in sync_message("Banco", STATUS_PAUSED, 0, datetime(2026, 1, 1, 14, 30))
    assert "Vuelve a conectar" in sync_message("Banco", STATUS_REAUTH, 0, None)


def test_banking_settings_default_to_off_and_read_the_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("ENABLE_BANKING_APP_ID", "ENABLE_BANKING_KEY_PATH", "BANKING_SYNC_HOURS"):
        monkeypatch.delenv(name, raising=False)
    import dashboard.config as config

    config = importlib.reload(config)
    defaults = config.Settings()
    assert (defaults.enable_banking_app_id, defaults.enable_banking_key_path, defaults.banking_sync_hours) == ("", "", 12)

    monkeypatch.setenv("ENABLE_BANKING_APP_ID", "app-id")
    monkeypatch.setenv("ENABLE_BANKING_KEY_PATH", "/keys/app.pem")
    configured = config.Settings()
    assert (configured.enable_banking_app_id, configured.enable_banking_key_path) == ("app-id", "/keys/app.pem")


def test_is_configured_follows_the_settings(monkeypatch):
    from dashboard.banking import client
    from dashboard.config import settings

    monkeypatch.setattr(settings, "enable_banking_app_id", "")
    monkeypatch.setattr(settings, "enable_banking_key_path", "")
    assert client.is_configured() is False
    monkeypatch.setattr(settings, "enable_banking_app_id", "app-id")
    monkeypatch.setattr(settings, "enable_banking_key_path", "/keys/app.pem")
    assert client.is_configured() is True
