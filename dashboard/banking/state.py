"""State of the Cuentas page and of the bank callback."""

import asyncio
import logging
from datetime import datetime, timedelta

import pydantic
import reflex as rx

from dashboard.config import settings
from dashboard.database.operations import db_manager

from .client import BankingConfigError, BankingError, client_from_settings, is_configured
from .connect import InvalidStateError, complete_connection, consent_valid_until, disconnect, start_connection
from .models import STATUS_AUTHORIZED, STATUS_NEEDS_REAUTH, STATUS_REVOKED, utcnow
from .repository import BankingRepository
from .sync import (
    STATUS_BUDGET_EXHAUSTED,
    STATUS_OK,
    STATUS_PAUSED,
    STATUS_RATE_LIMITED,
    STATUS_REAUTH,
    run_sync,
)

logger = logging.getLogger(__name__)

COUNTRY = "ES"
EXPIRY_WARNING = timedelta(days=15)
AGGREGATOR_HELP_URL = "https://enablebanking.com/data-sharing-consents/"  # where the user withdraws a consent

_MONTHS = [
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]

_STATUS_LABELS = {
    STATUS_AUTHORIZED: "Activa",
    STATUS_NEEDS_REAUTH: "Hay que volver a autorizar",
    STATUS_REVOKED: "Desconectada",
}


def format_day(value: datetime | None) -> str:
    """12 de junio de 2027"""
    if value is None:
        return ""
    return f"{value.day} de {_MONTHS[value.month - 1]} de {value.year}"


def format_moment(value: datetime | None) -> str:
    if value is None:
        return "Nunca"
    return f"{format_day(value)}, {value:%H:%M} UTC"


def sync_message(bank: str, status: str, inserted: int, next_allowed_at: datetime | None) -> str:
    if status == STATUS_OK:
        noun = "movimiento nuevo" if inserted == 1 else "movimientos nuevos"
        return f"{bank}: {inserted} {noun}."
    if status == STATUS_BUDGET_EXHAUSTED:
        return f"{bank}: el banco solo permite 4 consultas al día por cuenta. Vuelve a intentarlo mañana."
    if status == STATUS_PAUSED:
        return f"{bank}: el banco ha pedido esperar. Podrás sincronizar después de las {next_allowed_at:%H:%M} UTC."
    if status == STATUS_RATE_LIMITED:
        return f"{bank}: el banco ha alcanzado su límite diario. Vuelve a intentarlo dentro de 6 horas."
    if status == STATUS_REAUTH:
        return f"{bank}: el permiso ha caducado o se ha retirado. Vuelve a conectar el banco."
    return f"{bank}: no se pudo sincronizar. Inténtalo más tarde."


class AccountRow(pydantic.BaseModel):
    name: str = ""
    last4: str = ""


class ConnectionRow(pydantic.BaseModel):
    id: int = 0
    bank: str = ""
    status: str = ""
    status_label: str = ""
    valid_until: str = ""
    expires_soon: bool = False
    last_sync: str = ""
    accounts: list[AccountRow] = []


def _connection_rows(now: datetime) -> list[ConnectionRow]:
    repo = BankingRepository(db_manager)
    rows = []
    for connection in repo.list_connections():
        accounts = repo.list_accounts(connection.id, active_only=False)
        runs = [run for run in (repo.last_run(a.id) for a in accounts) if run is not None]
        last = max((run.finished_at or run.started_at for run in runs), default=None)
        status = connection.status
        expires_soon = bool(
            status == STATUS_AUTHORIZED and connection.valid_until and connection.valid_until - now <= EXPIRY_WARNING
        )
        rows.append(
            ConnectionRow(
                id=connection.id,
                bank=connection.aspsp_name,
                status=status,
                status_label=_STATUS_LABELS.get(status, status),
                valid_until=format_day(connection.valid_until),
                expires_soon=expires_soon,
                last_sync=format_moment(last),
                accounts=[AccountRow(name=a.display_name or "Cuenta", last4=a.iban_last4) for a in accounts],
            )
        )
    return rows


def _sync_connection(connection_id: int) -> list[tuple[str, int]]:
    """Blocking: sync every account of the connection; one (message, inserted) pair per account."""
    repo = BankingRepository(db_manager)
    client = client_from_settings()
    messages = []
    try:
        for account in repo.list_accounts(connection_id):
            result = run_sync(db_manager, client, account)
            messages.append((sync_message(account.aspsp_name, result.status, result.inserted, result.next_allowed_at), result.inserted))
    finally:
        client.close()
    return messages


class BankingState(rx.State):
    configured: bool = False
    is_loading: bool = True
    load_error: bool = False
    connections: list[ConnectionRow] = []
    syncing_id: int = -1

    show_connect: bool = False
    aspsps: list[str] = []
    aspsp_validity: dict[str, int] = {}
    aspsp_choice: str = ""
    aspsps_loading: bool = False
    connect_error: str = ""

    show_disconnect: bool = False
    disconnect_id: int = -1
    disconnect_bank: str = ""

    callback_status: str = "loading"  # loading | ok | error
    callback_message: str = ""
    callback_bank: str = ""
    callback_valid_until: str = ""
    callback_accounts: list[AccountRow] = []

    @rx.var
    def consent_expiry(self) -> str:
        seconds = self.aspsp_validity.get(self.aspsp_choice)
        return format_day(consent_valid_until({"maximum_consent_validity": seconds}))

    # ------------------------------------------------------------------ list
    @rx.event
    def load_accounts(self):
        self.configured = is_configured()
        self.load_error = False
        if not self.configured:
            self.is_loading = False
            return
        try:
            self.connections = _connection_rows(utcnow())
        except Exception:
            logger.exception("Could not load the bank connections")
            self.load_error = True
        self.is_loading = False

    # ------------------------------------------------------------------ connect
    @rx.event
    def open_connect(self, bank: str = ""):
        self.show_connect = True
        self.connect_error = ""
        self.aspsp_choice = bank
        if self.aspsps:
            return
        self.aspsps_loading = True
        yield
        try:
            client = client_from_settings()
            try:
                listing = [a for a in client.list_aspsps(COUNTRY) if "personal" in (a.get("psu_types") or ["personal"])]
            finally:
                client.close()
            self.aspsps = sorted({a["name"] for a in listing if a.get("name")})
            self.aspsp_validity = {a["name"]: int(a.get("maximum_consent_validity") or 0) for a in listing if a.get("name")}
        except BankingConfigError:
            self.connect_error = "Falta configurar la clave de Enable Banking."
        except (BankingError, KeyError, ValueError):
            logger.exception("Could not load the bank list")
            self.connect_error = "No se pudo cargar la lista de bancos. Inténtalo de nuevo."
        self.aspsps_loading = False

    @rx.event
    def set_show_connect(self, value: bool):
        self.show_connect = value

    @rx.event
    def set_aspsp_choice(self, value: str):
        self.aspsp_choice = value

    @rx.event
    def start_connect(self):
        if not self.aspsp_choice:
            return
        self.connect_error = ""
        try:
            client = client_from_settings()
            try:
                url = start_connection(
                    db_manager,
                    client,
                    aspsp_name=self.aspsp_choice,
                    country=COUNTRY,
                    redirect_url=settings.enable_banking_redirect_url,
                    valid_until=consent_valid_until({"maximum_consent_validity": self.aspsp_validity.get(self.aspsp_choice)}),
                )
            finally:
                client.close()
        except Exception:
            logger.exception("Could not start the bank authorisation")
            self.connect_error = "No se pudo iniciar la conexión con el banco. Inténtalo de nuevo."
            return
        return rx.redirect(url)

    # ------------------------------------------------------------------ callback
    @rx.event
    def finish_connect(self):
        params = self.router.url.query_parameters
        self.callback_status = "loading"
        self.callback_accounts = []
        if params.get("error"):
            self.callback_status = "error"
            self.callback_message = (
                "Has cancelado la autorización en el banco. No se ha conectado nada."
                if params.get("error") == "access_denied"
                else "El banco no completó la autorización. No se ha conectado nada."
            )
            return
        try:
            client = client_from_settings()
            try:
                result = complete_connection(db_manager, client, code=params.get("code", ""), state=params.get("state", ""))
            finally:
                client.close()
        except InvalidStateError:
            self.callback_status = "error"
            self.callback_message = "Este enlace de vuelta no es válido o ha caducado. Empieza de nuevo desde Cuentas."
            return
        except Exception:
            logger.exception("Could not finish the bank authorisation")
            self.callback_status = "error"
            self.callback_message = "No se pudo completar la conexión con el banco. Inténtalo de nuevo desde Cuentas."
            return
        self.callback_status = "ok"
        self.callback_bank = result.aspsp_name
        self.callback_valid_until = format_day(result.valid_until)
        self.callback_accounts = [AccountRow(name=a.display_name or "Cuenta", last4=a.iban_last4) for a in result.accounts]

    # ------------------------------------------------------------------ sync and disconnect
    @rx.event(background=True)
    async def sync_now(self, connection_id: int):
        async with self:
            if self.syncing_id != -1:
                return
            self.syncing_id = connection_id
        try:
            messages = await asyncio.to_thread(_sync_connection, connection_id)
        except Exception:
            logger.exception("Could not sync the bank connection")
            messages = [("No se pudo sincronizar. Inténtalo más tarde.", 0)]
        async with self:
            self.syncing_id = -1
        events = [rx.toast.info(text) for text, _ in messages]
        events.append(BankingState.load_accounts)
        if any(inserted for _, inserted in messages):
            from dashboard.expenses.state import TableState

            events.append(TableState.categorize_pending_expenses)
        for event in events:
            yield event

    @rx.event
    def ask_disconnect(self, connection_id: int, bank: str):
        self.disconnect_id = connection_id
        self.disconnect_bank = bank
        self.show_disconnect = True

    @rx.event
    def set_show_disconnect(self, value: bool):
        self.show_disconnect = value

    @rx.event
    def confirm_disconnect(self):
        self.show_disconnect = False
        try:
            client = client_from_settings()
            try:
                disconnect(db_manager, client, self.disconnect_id)
            finally:
                client.close()
        except Exception:
            logger.exception("Could not disconnect the bank")
            return rx.toast.error("No se pudo desconectar. Inténtalo de nuevo.")
        return [rx.toast.success("Banco desconectado. Los movimientos ya importados se quedan."), BankingState.load_accounts]
