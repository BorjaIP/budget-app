"""Pure mapping from Enable Banking transactions and balances to the app's rows. No I/O."""

from decimal import Decimal, InvalidOperation
from typing import Any

from dashboard.database.models import ExpenseCreate

from .dedupe import bank_dedupe_hash

STATUS_BOOKED = "BOOK"
FALLBACK_CONCEPT = "Movimiento bancario"

# Booked balances first: the rows that reach `expense` are booked, so their running balance must be too.
BALANCE_PREFERENCE = ("CLBD", "ITBD", "XPCD", "OPBD", "CLAV", "ITAV", "OPAV", "OTHR")


def is_booked(transaction: dict[str, Any]) -> bool:
    """Only booked rows reach `expense`; pending ones change or vanish. A missing status counts as booked."""
    return (transaction.get("status") or STATUS_BOOKED) == STATUS_BOOKED


def signed_amount(transaction: dict[str, Any]) -> float:
    """Debits are negative and credits positive, whatever sign the bank wrote on the string."""
    raw = (transaction.get("transaction_amount") or {}).get("amount", "0")
    try:
        value = abs(Decimal(str(raw)))
    except InvalidOperation as exc:
        raise ValueError("transaction amount is not a number") from exc
    if not value.is_finite():
        raise ValueError("transaction amount is not a finite number")
    if transaction.get("credit_debit_indicator") == "DBIT":
        value = -value
    return float(value)


def _clean(text: Any) -> str:
    return " ".join(str(text).split()) if text else ""


def concept_of(transaction: dict[str, Any]) -> str:
    remittance = transaction.get("remittance_information") or []
    if isinstance(remittance, str):
        remittance = [remittance]
    text = _clean(" ".join(str(part) for part in remittance if part))
    if text:
        return text
    party = transaction.get("creditor" if transaction.get("credit_debit_indicator") == "DBIT" else "debtor") or {}
    for candidate in (party.get("name"), transaction.get("note"), (transaction.get("bank_transaction_code") or {}).get("description")):
        if _clean(candidate):
            return _clean(candidate)
    return FALLBACK_CONCEPT


def to_expense(
    transaction: dict[str, Any],
    *,
    account_id: int,
    identification_hash: str,
    bank_name: str,
    balance: float = 0.0,
) -> ExpenseCreate:
    operation_date = transaction.get("booking_date") or transaction.get("value_date") or transaction.get("transaction_date")
    if not operation_date:
        raise ValueError("transaction has no date")
    value_date = transaction.get("value_date") or operation_date
    amount = signed_amount(transaction)
    concept = concept_of(transaction)
    entry_reference = transaction.get("entry_reference") if is_booked(transaction) else None
    return ExpenseCreate(
        operation_date=str(operation_date)[:10],
        value_date=str(value_date)[:10],
        concept=concept,
        amount=amount,
        balance=balance,
        bank_name=bank_name,
        account_id=account_id,
        source="bank",
        external_ref=entry_reference,
        dedupe_hash=bank_dedupe_hash(
            identification_hash, entry_reference, operation_date=str(operation_date)[:10], amount=amount, concept=concept
        ),
    )


def assign_balances(rows: list[ExpenseCreate], closing_balance: float | None) -> list[ExpenseCreate]:
    """Fill each row's balance after its movement, walking back from the newest snapshot.

    The newest row gets the snapshot; each older row gets the next row's balance minus the next row's amount.
    Rows are ordered by date and then by their position in the bank's answer. Without a snapshot every row
    gets 0.0 (known limitation, see docs/banking.md).
    """
    ordered = sorted(enumerate(rows), key=lambda item: (item[1].operation_date, item[1].value_date, item[0]))
    result: list[ExpenseCreate | None] = [None] * len(rows)
    running = closing_balance
    for index, row in reversed(ordered):
        if running is None:
            result[index] = row.model_copy(update={"balance": 0.0})
            continue
        result[index] = row.model_copy(update={"balance": round(running, 2)})
        running = running - row.amount
    return [row for row in result if row is not None]


def pick_balance(balances: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The most useful balance of a /balances answer as {amount, balance_type, currency}, or None."""
    usable = []
    for item in balances or []:
        try:
            value = Decimal(str((item.get("balance_amount") or {}).get("amount")))
        except (InvalidOperation, TypeError):
            continue
        if not value.is_finite():
            continue
        amount = float(value)
        balance_type = item.get("balance_type") or "OTHR"
        rank = BALANCE_PREFERENCE.index(balance_type) if balance_type in BALANCE_PREFERENCE else len(BALANCE_PREFERENCE)
        usable.append(
            (rank, {"amount": amount, "balance_type": balance_type, "currency": (item.get("balance_amount") or {}).get("currency") or "EUR"})
        )
    if not usable:
        return None
    return min(usable, key=lambda pair: pair[0])[1]
