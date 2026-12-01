import sqlite3

from sqlalchemy import inspect

BANKING_TABLES = {"account", "bankconnection", "banksession", "accountsessionlink", "accountbalance", "syncrun", "authstate"}
NEW_EXPENSE_COLUMNS = {"account_id", "source", "external_ref", "transfer_group"}


def test_a_fresh_database_gets_every_banking_table_and_column(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from dashboard.database.operations import DatabaseManager

    manager = DatabaseManager(database_url=f"sqlite:///{tmp_path}/fresh.db")
    inspector = inspect(manager.engine)

    assert BANKING_TABLES <= set(inspector.get_table_names())
    assert NEW_EXPENSE_COLUMNS <= {c["name"] for c in inspector.get_columns("expense")}


def test_migrating_a_pre_banking_database_keeps_its_rows(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE expense (id INTEGER PRIMARY KEY, operation_date VARCHAR NOT NULL, value_date VARCHAR NOT NULL, "
            "concept VARCHAR NOT NULL, amount FLOAT NOT NULL, balance FLOAT NOT NULL, category VARCHAR, subcategory VARCHAR, "
            "bank_name VARCHAR, is_categorized BOOLEAN NOT NULL, category_source VARCHAR, note VARCHAR, "
            "category_confidence FLOAT, dedupe_hash VARCHAR NOT NULL UNIQUE, created_at DATETIME NOT NULL, file_source VARCHAR)"
        )
        conn.execute(
            "INSERT INTO expense (operation_date, value_date, concept, amount, balance, category, bank_name, is_categorized, "
            "category_source, dedupe_hash, created_at, file_source) VALUES "
            "('2025-05-01', '2025-05-01', 'Compra sintetica', -42.5, 957.5, 'Compras', 'Banco Sintetico', 1, 'manual', "
            "'old-hash', '2025-05-02 10:00:00', 'sintetico.xlsx')"
        )
    from dashboard.database.operations import DatabaseManager

    manager = DatabaseManager(database_url=f"sqlite:///{path}")
    rows = manager.get_all_expenses()

    assert len(rows) == 1
    row = rows[0]
    assert (row.concept, row.amount, row.balance, row.category, row.category_source, row.dedupe_hash) == (
        "Compra sintetica", -42.5, 957.5, "Compras", "manual", "old-hash"
    )
    assert (row.account_id, row.source, row.external_ref, row.transfer_group) == (None, None, None, None)
    assert BANKING_TABLES <= set(inspect(manager.engine).get_table_names())
