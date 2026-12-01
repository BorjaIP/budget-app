"""Tables for bank connections through Enable Banking. Additive: nothing here changes an existing table.

Timestamps are naive UTC. A full IBAN, a username or a password is never stored; the session id is
sensitive (with the application key it reads the account) and never reaches a log.
"""

from datetime import datetime, timezone
from typing import Optional

from pydantic import NaiveDatetime
from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

STATUS_AUTHORIZED = "authorized"
STATUS_NEEDS_REAUTH = "needs_reauth"
STATUS_REVOKED = "revoked"

KIND_SCHEDULED = "scheduled"
KIND_MANUAL = "manual"


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Account(SQLModel, table=True):
    """A bank account, recognised across sessions by its identification hash (the uid changes every session)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    identification_hash: str = Field(unique=True, index=True)
    identification_hashes: str = Field(default="[]", description="JSON list of every hash the bank reported")
    connection_id: Optional[int] = Field(default=None, description="BankConnection this account was last authorized in")
    aspsp_name: str
    aspsp_country: str
    display_name: str = ""
    iban_last4: str = ""
    currency: str = "EUR"
    active: bool = True
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class BankConnection(SQLModel, table=True):
    """One per bank; it outlives the sessions, so re-authorising keeps the same connection."""

    __table_args__ = (UniqueConstraint("aspsp_name", "aspsp_country"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    aspsp_name: str
    aspsp_country: str
    status: str = Field(default=STATUS_AUTHORIZED, description="authorized | needs_reauth | revoked")
    valid_until: Optional[NaiveDatetime] = None
    last_error_code: Optional[str] = None
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class BankSession(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    session_id: str = Field(unique=True, index=True)
    connection_id: int = Field(index=True)
    valid_until: Optional[NaiveDatetime] = None
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    closed_at: Optional[NaiveDatetime] = None


class AccountSessionLink(SQLModel, table=True):
    """The account uid is only valid inside its session; this maps it back to the durable account."""

    __table_args__ = (UniqueConstraint("session_id", "account_uid", "account_id"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    session_id: str = Field(index=True)
    account_uid: str
    account_id: int = Field(index=True)


class AccountBalance(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    account_id: int = Field(index=True)
    as_of: NaiveDatetime = Field(default_factory=utcnow)
    balance_type: str = ""
    amount: float
    currency: str = "EUR"


class SyncRun(SQLModel, table=True):
    """Audit of one sync with counts only. It also drives the daily fetch budget and the retry pause."""

    id: Optional[int] = Field(default=None, primary_key=True)
    account_id: int = Field(index=True)
    started_at: NaiveDatetime = Field(default_factory=utcnow)
    finished_at: Optional[NaiveDatetime] = None
    kind: str = Field(default=KIND_MANUAL, description="scheduled | manual")
    api_calls: int = Field(default=0, description="Requests sent to the bank, counted against the daily budget")
    fetched: int = 0
    inserted: int = 0
    skipped: int = 0
    error_code: Optional[str] = None
    next_allowed_at: Optional[NaiveDatetime] = None


class AuthState(SQLModel, table=True):
    """Single-use, short-lived `state` sent to /auth and checked on the callback (CSRF guard)."""

    state: str = Field(primary_key=True)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    expires_at: NaiveDatetime
    used_at: Optional[NaiveDatetime] = None
