"""Download one account's movements into `expense`. Called by the UI, and by `python -m dashboard.banking.sync`.

No model is involved: rows are inserted as they come and categorised later by the usual pipeline. Logs hold
counts and error codes only; the account appears as the first 8 characters of its identification hash.
"""

import argparse
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .client import (
    BankingError,
    EnableBankingClient,
    RateLimitError,
    SessionInvalidError,
)
from .dedupe import number_repeats
from .mapper import assign_balances, is_booked, pick_balance, to_expense
from .models import KIND_MANUAL, KIND_SCHEDULED, STATUS_AUTHORIZED, STATUS_NEEDS_REAUTH, Account, utcnow
from .repository import BankingRepository

logger = logging.getLogger(__name__)

DAILY_FETCH_BUDGET = 4  # PSD2 RTS art. 36(5)(b): four unattended accesses per account per 24 h
CALLS_PER_RUN = 2  # at least one transactions page and one balances call
RATE_LIMIT_PAUSE = timedelta(hours=6)
INCREMENTAL_OVERLAP = timedelta(days=7)

STATUS_OK = "ok"
STATUS_BUDGET_EXHAUSTED = "budget_exhausted"
STATUS_PAUSED = "paused"
STATUS_REAUTH = "needs_reauth"
STATUS_RATE_LIMITED = "rate_limited"
STATUS_ERROR = "error"
UNEXPECTED_ERROR = "UNEXPECTED_ERROR"


@dataclass
class SyncResult:
    status: str
    fetched: int = 0
    inserted: int = 0
    skipped: int = 0
    error_code: str | None = None
    next_allowed_at: datetime | None = None


def _tag(account: Account) -> str:
    return account.identification_hash[:8]


def run_sync(
    db_manager,
    client: EnableBankingClient,
    account: Account,
    *,
    kind: str = KIND_MANUAL,
    now: datetime | None = None,
    psu_headers: dict[str, str] | None = None,
) -> SyncResult:
    """Fetch, map and insert the account's booked movements, then record the run.

    Every request counts against the daily budget, manual or scheduled: without the PSU headers the bank
    cannot tell a user is present, so it treats every call as unattended.
    """
    now = now or utcnow()
    repo = BankingRepository(db_manager)

    paused_until = repo.next_allowed_at(account.id)
    if paused_until and paused_until > now:
        return SyncResult(STATUS_PAUSED, next_allowed_at=paused_until)
    used = repo.api_calls_since(account.id, now - timedelta(hours=24))
    if used + CALLS_PER_RUN > DAILY_FETCH_BUDGET:
        logger.info("Bank sync skipped for %s: daily budget used (%d calls)", _tag(account), used)
        return SyncResult(STATUS_BUDGET_EXHAUSTED)
    uid = repo.current_uid(account.id)
    if uid is None:
        return SyncResult(STATUS_REAUTH)

    run_id = repo.start_run(account.id, kind, now)
    calls_before = client.request_count
    result = SyncResult(STATUS_OK)
    error: BankingError | None = None
    try:
        newest = repo.newest_booked_date(account.id)
        if newest:
            window = {"strategy": "default", "date_from": (date.fromisoformat(newest[:10]) - INCREMENTAL_OVERLAP).isoformat()}
        else:
            window = {"strategy": "longest"}
        transactions = list(client.iter_transactions(uid, psu_headers=psu_headers, **window))
        result.fetched = len(transactions)
        booked = [t for t in transactions if is_booked(t)]

        try:
            balance = pick_balance(client.get_balances(uid, psu_headers=psu_headers).get("balances") or [])
            if balance is not None:
                repo.record_balance(account.id, balance["amount"], balance["balance_type"], balance["currency"], as_of=now)
        except BankingError as exc:
            error = exc  # movements already fetched are still stored; the error is applied below
        snapshot = repo.latest_balance(account.id)
        closing = snapshot.amount if snapshot is not None else None

        rows = []
        unreadable = 0
        for transaction in booked:
            try:
                rows.append(
                    to_expense(
                        transaction,
                        account_id=account.id,
                        identification_hash=account.identification_hash,
                        bank_name=account.aspsp_name,
                    )
                )
            except ValueError:
                unreadable += 1
        hashes = number_repeats([r.dedupe_hash for r in rows], [bool(r.external_ref) for r in rows])
        rows = [row.model_copy(update={"dedupe_hash": h}) for row, h in zip(rows, hashes)]
        counts = db_manager.bulk_insert_with_dedupe(assign_balances(rows, closing))
        result.inserted = counts["inserted"]
        result.skipped = counts["skipped"] + unreadable
    except BankingError as exc:
        error = exc
    except Exception as exc:
        # The run must still be recorded so its requests count against the budget; no message (may hold data).
        logger.error("Bank sync for %s failed unexpectedly (%s)", _tag(account), type(exc).__name__)
        error = BankingError(UNEXPECTED_ERROR)

    if isinstance(error, RateLimitError):
        result.status = STATUS_RATE_LIMITED
        result.next_allowed_at = now + RATE_LIMIT_PAUSE
    elif isinstance(error, SessionInvalidError):
        result.status = STATUS_REAUTH
        if account.connection_id is not None:
            repo.set_connection_status(account.connection_id, STATUS_NEEDS_REAUTH, error.code)
            repo.close_sessions(account.connection_id, now)
    elif error is not None:
        result.status = STATUS_ERROR
    result.error_code = error.code if error is not None else None

    repo.finish_run(
        run_id,
        finished_at=utcnow(),
        api_calls=client.request_count - calls_before,
        fetched=result.fetched,
        inserted=result.inserted,
        skipped=result.skipped,
        error_code=result.error_code,
        next_allowed_at=result.next_allowed_at,
    )
    logger.info(
        "Bank sync %s for %s: fetched=%d inserted=%d skipped=%d error=%s",
        kind, _tag(account), result.fetched, result.inserted, result.skipped, result.error_code or "-",
    )
    return result


def due_accounts(db_manager, every: timedelta, now: datetime | None = None) -> list[Account]:
    """Active accounts of authorised connections whose last successful sync is older than `every`."""
    now = now or utcnow()
    repo = BankingRepository(db_manager)
    authorised = {c.id for c in repo.list_connections() if c.status == STATUS_AUTHORIZED}
    due = []
    for account in repo.list_accounts():
        if account.connection_id not in authorised:
            continue
        last = repo.last_run(account.id, successful=True)
        if last is None or last.started_at <= now - every:
            due.append(account)
    return due


def main(argv: list[str] | None = None) -> int:
    """Scheduled sync of every due account. Run it from cron or a timer, for example every hour."""
    from dashboard.config import settings
    from dashboard.database.operations import db_manager

    from .client import BankingConfigError, client_from_settings

    parser = argparse.ArgumentParser(description="Sync the linked bank accounts that are due (counts only output).")
    parser.parse_args(argv)
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        client = client_from_settings()
    except BankingConfigError:
        logger.error("Enable Banking is not configured: set ENABLE_BANKING_APP_ID and ENABLE_BANKING_KEY_PATH")
        return 2
    accounts = due_accounts(db_manager, timedelta(hours=settings.banking_sync_hours))
    failures = 0
    try:
        for account in accounts:
            result = run_sync(db_manager, client, account, kind=KIND_SCHEDULED)
            failures += result.status in (STATUS_ERROR, STATUS_REAUTH)
    finally:
        client.close()
    logger.info("Scheduled bank sync finished: %d accounts due, %d with errors", len(accounts), failures)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
