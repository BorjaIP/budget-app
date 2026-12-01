"""Database operations for the banking tables, on top of DatabaseManager's engine and sessions."""

import json
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func
from sqlmodel import desc, select

from dashboard.database.models import Expense

from .models import (
    STATUS_AUTHORIZED,
    Account,
    AccountBalance,
    AccountSessionLink,
    AuthState,
    BankConnection,
    BankSession,
    SyncRun,
    utcnow,
)


def iban_last4(account: dict[str, Any]) -> str:
    """Last four characters of the account's IBAN or other identifier; the full value is never kept."""
    identifier = (account.get("account_id") or {}).get("iban") or ""
    if not identifier:
        other = (account.get("account_id") or {}).get("other") or {}
        identifier = other.get("identification") or ""
    identifier = "".join(str(identifier).split())
    return identifier[-4:]


class BankingRepository:
    def __init__(self, db_manager) -> None:
        self.db = db_manager

    # ------------------------------------------------------------------ auth state (CSRF)
    def create_auth_state(self, state: str, ttl: timedelta, now: datetime | None = None) -> None:
        now = now or utcnow()
        with self.db.get_session() as session:
            session.add(AuthState(state=state, created_at=now, expires_at=now + ttl))
            session.commit()

    def consume_auth_state(self, state: str, now: datetime | None = None) -> bool:
        """True once for a known, unexpired state; it is spent on the first try, valid or not."""
        now = now or utcnow()
        if not state:
            return False
        with self.db.get_session() as session:
            row = session.get(AuthState, state)
            if row is None or row.used_at is not None:
                return False
            row.used_at = now
            session.add(row)
            session.commit()
            return row.expires_at > now

    # ------------------------------------------------------------------ connections and sessions
    def upsert_connection(self, aspsp_name: str, aspsp_country: str, valid_until: datetime | None) -> BankConnection:
        with self.db.get_session() as session:
            connection = session.exec(
                select(BankConnection).where(
                    BankConnection.aspsp_name == aspsp_name, BankConnection.aspsp_country == aspsp_country
                )
            ).first()
            if connection is None:
                connection = BankConnection(aspsp_name=aspsp_name, aspsp_country=aspsp_country)
            connection.status = STATUS_AUTHORIZED
            connection.valid_until = valid_until
            connection.last_error_code = None
            session.add(connection)
            session.commit()
            session.refresh(connection)
            return connection

    def get_connection(self, connection_id: int) -> BankConnection | None:
        with self.db.get_session() as session:
            return session.get(BankConnection, connection_id)

    def list_connections(self) -> list[BankConnection]:
        with self.db.get_session() as session:
            return list(session.exec(select(BankConnection).order_by(BankConnection.aspsp_name)).all())

    def set_connection_status(self, connection_id: int, status: str, error_code: str | None = None) -> None:
        with self.db.get_session() as session:
            connection = session.get(BankConnection, connection_id)
            if connection is None:
                return
            connection.status = status
            connection.last_error_code = error_code
            session.add(connection)
            session.commit()

    def add_session(self, session_id: str, connection_id: int, valid_until: datetime | None, now: datetime | None = None) -> None:
        """Store the new session and close the older ones: Redsys keeps one active session per user."""
        now = now or utcnow()
        self.close_sessions(connection_id, now)
        with self.db.get_session() as session:
            session.add(BankSession(session_id=session_id, connection_id=connection_id, valid_until=valid_until, created_at=now))
            session.commit()

    def open_session_ids(self, connection_id: int) -> list[str]:
        with self.db.get_session() as session:
            return list(
                session.exec(
                    select(BankSession.session_id).where(
                        BankSession.connection_id == connection_id,
                        BankSession.closed_at.is_(None),  # type: ignore[union-attr]
                    )
                ).all()
            )

    def close_sessions(self, connection_id: int, now: datetime | None = None) -> None:
        now = now or utcnow()
        with self.db.get_session() as session:
            rows = session.exec(
                select(BankSession).where(
                    BankSession.connection_id == connection_id,
                    BankSession.closed_at.is_(None),  # type: ignore[union-attr]
                )
            ).all()
            for row in rows:
                row.closed_at = now
                session.add(row)
            session.commit()

    # ------------------------------------------------------------------ accounts
    def upsert_account(self, connection: BankConnection, data: dict[str, Any]) -> Account:
        """Find the account by any of its identification hashes, or create it. Never stores the full IBAN."""
        primary = data["identification_hash"]
        hashes = [h for h in [primary, *(data.get("identification_hashes") or [])] if h]
        with self.db.get_session() as session:
            account = session.exec(select(Account).where(Account.identification_hash.in_(hashes))).first()  # type: ignore[attr-defined]
            if account is None:
                for candidate in session.exec(select(Account)).all():
                    if set(json.loads(candidate.identification_hashes or "[]")) & set(hashes):
                        account = candidate
                        break
            if account is None:
                account = Account(identification_hash=primary, aspsp_name=connection.aspsp_name, aspsp_country=connection.aspsp_country)
            known = json.loads(account.identification_hashes or "[]")
            account.identification_hashes = json.dumps(sorted(set(known) | set(hashes)))
            account.connection_id = connection.id
            account.aspsp_name = connection.aspsp_name
            account.aspsp_country = connection.aspsp_country
            account.display_name = data.get("name") or data.get("product") or account.display_name or ""
            account.iban_last4 = iban_last4(data) or account.iban_last4
            account.currency = data.get("currency") or account.currency or "EUR"
            account.active = True
            session.add(account)
            session.commit()
            session.refresh(account)
            return account

    def link(self, session_id: str, account_uid: str, account_id: int) -> None:
        with self.db.get_session() as session:
            exists = session.exec(
                select(AccountSessionLink).where(
                    AccountSessionLink.session_id == session_id,
                    AccountSessionLink.account_uid == account_uid,
                    AccountSessionLink.account_id == account_id,
                )
            ).first()
            if exists is None:
                session.add(AccountSessionLink(session_id=session_id, account_uid=account_uid, account_id=account_id))
                session.commit()

    def get_account(self, account_id: int) -> Account | None:
        with self.db.get_session() as session:
            return session.get(Account, account_id)

    def list_accounts(self, connection_id: int | None = None, active_only: bool = True) -> list[Account]:
        with self.db.get_session() as session:
            statement = select(Account).order_by(Account.id)
            if connection_id is not None:
                statement = statement.where(Account.connection_id == connection_id)
            if active_only:
                statement = statement.where(Account.active == True)  # noqa: E712
            return list(session.exec(statement).all())

    def current_uid(self, account_id: int) -> str | None:
        """The account's uid in its newest open session, or None when it must be authorised again."""
        with self.db.get_session() as session:
            row = session.exec(
                select(AccountSessionLink.account_uid)
                .join(BankSession, BankSession.session_id == AccountSessionLink.session_id)  # type: ignore[arg-type]
                .where(AccountSessionLink.account_id == account_id, BankSession.closed_at.is_(None))  # type: ignore[union-attr]
                .order_by(desc(BankSession.created_at), desc(BankSession.id))
            ).first()
            return row

    # ------------------------------------------------------------------ balances and rows
    def record_balance(self, account_id: int, amount: float, balance_type: str, currency: str, as_of: datetime | None = None) -> None:
        with self.db.get_session() as session:
            session.add(
                AccountBalance(account_id=account_id, amount=amount, balance_type=balance_type, currency=currency, as_of=as_of or utcnow())
            )
            session.commit()

    def latest_balance(self, account_id: int) -> AccountBalance | None:
        with self.db.get_session() as session:
            return session.exec(
                select(AccountBalance)
                .where(AccountBalance.account_id == account_id)
                .order_by(desc(AccountBalance.as_of), desc(AccountBalance.id))
            ).first()

    def newest_booked_date(self, account_id: int) -> str | None:
        with self.db.get_session() as session:
            return session.exec(select(func.max(Expense.operation_date)).where(Expense.account_id == account_id)).first()

    # ------------------------------------------------------------------ sync runs
    def start_run(self, account_id: int, kind: str, now: datetime) -> int:
        with self.db.get_session() as session:
            run = SyncRun(account_id=account_id, kind=kind, started_at=now)
            session.add(run)
            session.commit()
            session.refresh(run)
            return run.id  # type: ignore[return-value]

    def finish_run(self, run_id: int, **fields: Any) -> SyncRun:
        with self.db.get_session() as session:
            run = session.get(SyncRun, run_id)
            for name, value in fields.items():
                setattr(run, name, value)
            session.add(run)
            session.commit()
            session.refresh(run)
            return run

    def api_calls_since(self, account_id: int, since: datetime) -> int:
        with self.db.get_session() as session:
            total = session.exec(
                select(func.coalesce(func.sum(SyncRun.api_calls), 0)).where(
                    SyncRun.account_id == account_id, SyncRun.started_at >= since
                )
            ).first()
            return int(total or 0)

    def next_allowed_at(self, account_id: int) -> datetime | None:
        with self.db.get_session() as session:
            return session.exec(
                select(func.max(SyncRun.next_allowed_at)).where(SyncRun.account_id == account_id)
            ).first()

    def last_run(self, account_id: int, successful: bool = False) -> SyncRun | None:
        with self.db.get_session() as session:
            statement = select(SyncRun).where(SyncRun.account_id == account_id, SyncRun.finished_at.is_not(None))  # type: ignore[union-attr]
            if successful:
                statement = statement.where(SyncRun.error_code.is_(None))  # type: ignore[union-attr]
            return session.exec(statement.order_by(desc(SyncRun.started_at), desc(SyncRun.id))).first()
