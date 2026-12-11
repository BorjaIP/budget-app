"""Linking a bank: start the authorisation, finish it on the callback, and disconnect.

The browser goes to the bank's own page; the app only ever sees a one-time code and a session id.
"""

import logging
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .client import EnableBankingClient, SessionInvalidError
from .models import STATUS_REVOKED, utcnow
from .repository import BankingRepository

logger = logging.getLogger(__name__)

AUTH_STATE_TTL = timedelta(minutes=30)
DEFAULT_CONSENT = timedelta(days=180)
CONSENT_MARGIN = timedelta(minutes=5)


class InvalidStateError(Exception):
    """The callback's state is unknown, expired or already used."""


@dataclass
class LinkedAccount:
    display_name: str
    iban_last4: str


@dataclass
class ConnectionResult:
    connection_id: int
    aspsp_name: str
    valid_until: datetime | None
    accounts: list[LinkedAccount] = field(default_factory=list)


def parse_api_datetime(value: str | None) -> datetime | None:
    """ISO 8601 from the API as naive UTC."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def consent_valid_until(aspsp: dict, now: datetime | None = None) -> datetime:
    """The longest consent the bank allows (`maximum_consent_validity`, in seconds), minus a small margin."""
    now = now or utcnow()
    seconds = aspsp.get("maximum_consent_validity")
    span = timedelta(seconds=int(seconds)) if seconds else DEFAULT_CONSENT
    return now + span - CONSENT_MARGIN


def start_connection(
    db_manager,
    client: EnableBankingClient,
    *,
    aspsp_name: str,
    country: str,
    redirect_url: str,
    valid_until: datetime,
    now: datetime | None = None,
) -> str:
    """Create a single-use state and return the URL the browser must open."""
    state = secrets.token_urlsafe(32)
    BankingRepository(db_manager).create_auth_state(state, AUTH_STATE_TTL, now)
    answer = client.start_authorization(
        aspsp_name=aspsp_name,
        country=country,
        redirect_url=redirect_url,
        state=state,
        valid_until=valid_until.replace(tzinfo=timezone.utc),
    )
    return answer["url"]


def complete_connection(
    db_manager, client: EnableBankingClient, *, code: str, state: str, now: datetime | None = None
) -> ConnectionResult:
    """Check the state, exchange the code for a session, and store the accounts and their links."""
    now = now or utcnow()
    repo = BankingRepository(db_manager)
    if not code or not repo.consume_auth_state(state, now):
        raise InvalidStateError()
    data = client.create_session(code)
    aspsp = data.get("aspsp") or {}
    valid_until = parse_api_datetime((data.get("access") or {}).get("valid_until"))
    connection = repo.upsert_connection(aspsp.get("name") or "", aspsp.get("country") or "", valid_until)
    session_id = data["session_id"]
    repo.add_session(session_id, connection.id, valid_until, now)
    result = ConnectionResult(connection_id=connection.id, aspsp_name=connection.aspsp_name, valid_until=valid_until)
    for item in data.get("accounts") or []:
        if not item.get("uid") or not item.get("identification_hash"):
            continue
        account = repo.upsert_account(connection, item)
        repo.link(session_id, item["uid"], account.id)
        result.accounts.append(LinkedAccount(account.display_name, account.iban_last4))
    logger.info("Bank linked: %d accounts", len(result.accounts))
    return result


def disconnect(db_manager, client: EnableBankingClient, connection_id: int, now: datetime | None = None) -> None:
    """Revoke the open sessions at the aggregator (and the bank where it can). Movements stay."""
    now = now or utcnow()
    repo = BankingRepository(db_manager)
    for session_id in repo.open_session_ids(connection_id):
        try:
            client.delete_session(session_id)
        except SessionInvalidError:
            pass  # already closed on their side
    repo.close_sessions(connection_id, now)
    repo.set_connection_status(connection_id, STATUS_REVOKED)
