"""Dedupe key of a synced bank row.

`entry_reference` is immutable but only unique inside one account, so it is paired with the account's
identification hash. `transaction_id` changes between downloads and is never used.
"""

import hashlib

from dashboard.utils.file_reader import compute_dedupe_hash


def bank_dedupe_hash(
    identification_hash: str,
    entry_reference: str | None,
    *,
    operation_date: str,
    amount: float,
    concept: str,
) -> str:
    if entry_reference:
        payload = f"eb|{identification_hash}|{entry_reference}"
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()
    return compute_dedupe_hash(operation_date, amount, concept, identification_hash)


def number_repeats(hashes: list[str], keyed: list[bool]) -> list[str]:
    """Tell apart identical rows of one download that have no entry_reference (two equal coffees on one day).

    The first keeps its hash and the n-th gets `<hash>-<n>`. A sync window always starts on a day boundary, so
    the same day's rows arrive together and the numbering is stable across syncs. Rows with an entry_reference
    keep their hash: a repeat there is the same movement sent twice.
    """
    seen: dict[str, int] = {}
    result: list[str] = []
    for value, has_reference in zip(hashes, keyed):
        if has_reference:
            result.append(value)
            continue
        seen[value] = seen.get(value, 0) + 1
        result.append(value if seen[value] == 1 else f"{value}-{seen[value]}")
    return result
