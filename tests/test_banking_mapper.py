from dashboard.banking.dedupe import bank_dedupe_hash, number_repeats
from dashboard.banking.mapper import FALLBACK_CONCEPT, assign_balances, concept_of, is_booked, pick_balance, to_expense
from dashboard.utils.file_reader import compute_dedupe_hash
from tests.banking_fakes import tx


def _row(transaction, identification_hash="hash-a"):
    return to_expense(transaction, account_id=7, identification_hash=identification_hash, bank_name="Banco Sintetico")


def test_debits_are_negative_and_credits_positive_whatever_the_string_sign():
    assert _row(tx("2026-02-01", "12.50", "DBIT")).amount == -12.5
    assert _row(tx("2026-02-01", "-12.50", "DBIT")).amount == -12.5
    assert _row(tx("2026-02-01", "1000.00", "CRDT")).amount == 1000.0


def test_a_bank_row_carries_its_account_source_and_reference():
    row = _row(tx("2026-02-01", "3.20", ref="ref-1", text="  Cafe   sintetico "))

    assert row.operation_date == "2026-02-01" and row.value_date == "2026-02-01"
    assert row.concept == "Cafe sintetico"
    assert (row.account_id, row.source, row.external_ref, row.bank_name) == (7, "bank", "ref-1", "Banco Sintetico")
    assert row.balance == 0.0


def test_concept_falls_back_to_the_counterparty_then_a_fixed_label():
    debit = {"credit_debit_indicator": "DBIT", "creditor": {"name": "Tienda Sintetica"}}
    credit = {"credit_debit_indicator": "CRDT", "debtor": {"name": "Empresa Sintetica"}}
    assert concept_of(debit) == "Tienda Sintetica"
    assert concept_of(credit) == "Empresa Sintetica"
    assert concept_of({"credit_debit_indicator": "DBIT"}) == FALLBACK_CONCEPT


def test_only_booked_rows_count_as_booked():
    assert is_booked(tx("2026-02-01", "1.00", status="BOOK"))
    assert not is_booked(tx("2026-02-01", "1.00", status="PDNG"))


def test_dedupe_key_uses_the_entry_reference_within_its_account():
    one = bank_dedupe_hash("hash-a", "ref-1", operation_date="2026-02-01", amount=-1.0, concept="x")
    same = bank_dedupe_hash("hash-a", "ref-1", operation_date="2026-02-02", amount=-9.0, concept="y")
    other_account = bank_dedupe_hash("hash-b", "ref-1", operation_date="2026-02-01", amount=-1.0, concept="x")
    assert one == same
    assert one != other_account


def test_dedupe_key_without_reference_is_the_app_hash_keyed_by_the_account():
    key = bank_dedupe_hash("hash-a", None, operation_date="2026-02-01", amount=-1.0, concept="Cafe")
    assert key == compute_dedupe_hash("2026-02-01", -1.0, "Cafe", "hash-a")


def test_identical_rows_without_reference_are_numbered_and_referenced_ones_are_not():
    assert number_repeats(["h", "h", "x", "h"], [False, False, False, False]) == ["h", "h-2", "x", "h-3"]
    assert number_repeats(["r", "r"], [True, True]) == ["r", "r"]


def test_balances_walk_back_from_the_newest_snapshot():
    # The bank answers newest first here; the walk orders by date itself.
    rows = [
        _row(tx("2026-03-03", "10.00", "DBIT", ref="c")),
        _row(tx("2026-03-02", "500.00", "CRDT", ref="b")),
        _row(tx("2026-03-01", "20.00", "DBIT", ref="a")),
    ]

    result = assign_balances(rows, closing_balance=1000.0)

    by_ref = {r.external_ref: r.balance for r in result}
    assert by_ref == {"c": 1000.0, "b": 1010.0, "a": 510.0}
    assert [r.external_ref for r in result] == ["c", "b", "a"]  # input order kept


def test_without_a_snapshot_every_balance_is_zero():
    rows = [_row(tx("2026-03-01", "20.00", ref="a")), _row(tx("2026-03-02", "5.00", ref="b"))]
    assert [r.balance for r in assign_balances(rows, None)] == [0.0, 0.0]


def test_pick_balance_prefers_the_closing_booked_balance():
    answer = [
        {"balance_type": "ITAV", "balance_amount": {"currency": "EUR", "amount": "90.00"}},
        {"balance_type": "CLBD", "balance_amount": {"currency": "EUR", "amount": "80.00"}},
    ]
    assert pick_balance(answer) == {"amount": 80.0, "balance_type": "CLBD", "currency": "EUR"}
    assert pick_balance([]) is None
