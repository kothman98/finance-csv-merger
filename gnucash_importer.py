"""
gnucash_importer.py
-------------------
Imports merged RBC CSV transactions into a GnuCash SQLite book via piecash.

Offset account resolution order:
  1. Learned history: scan existing transactions, find most-frequent account
     paired with this description. Use it if confidence >= min_confidence.
  2. Fallback: config gnucash.default_offset_account (usually "Imbalance-CAD").

Deduplication: each split stores the deterministic transaction ID in its memo
field. Any transaction whose ID already exists as a split memo is skipped.
"""

import csv
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import piecash


# ── helpers ──────────────────────────────────────────────────────────────────

def _normalize(text: str) -> str:
    return text.strip().lower()


def _parse_date(value: str):
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date format: {value!r}")


def _parse_amount(value: str) -> Decimal:
    try:
        return Decimal(value.strip()) if value.strip() else Decimal("0")
    except InvalidOperation:
        return Decimal("0")


# ── history map ──────────────────────────────────────────────────────────────

def _build_history_map(book, bank_account_names: set) -> dict:
    """
    Iterate all existing transactions.  For each transaction, find splits
    whose account is NOT a bank account — those are the offset/category sides.
    Return: {normalized_description: Counter({account_fullname: count})}
    """
    history: dict = defaultdict(Counter)
    for txn in book.transactions:
        offset_splits = [
            s for s in txn.splits
            if s.account.fullname not in bank_account_names
        ]
        if not offset_splits:
            continue
        key = _normalize(txn.description)
        for split in offset_splits:
            history[key][split.account.fullname] += 1
    return history


def _resolve_offset(description: str, history: dict, min_confidence: float,
                    default_name: str, book) -> tuple:
    """
    Returns (piecash.Account, fullname: str, confidence: float).
    Falls back to default_name when confidence < threshold or no history found.
    """
    key = _normalize(description)
    counter = history.get(key)
    if counter:
        top_name, top_count = counter.most_common(1)[0]
        total = sum(counter.values())
        confidence = top_count / total
        if confidence >= min_confidence:
            try:
                return book.accounts(fullname=top_name), top_name, confidence
            except KeyError:
                pass  # account was deleted — fall through to default

    try:
        return book.accounts(fullname=default_name), default_name, 0.0
    except KeyError:
        raise RuntimeError(
            f"Default offset account '{default_name}' not found in GnuCash. "
            "Check gnucash.default_offset_account in config.toml."
        )


# ── main entry point ──────────────────────────────────────────────────────────

def import_to_gnucash(merged_csv_path: Path, config: dict) -> dict:
    """
    Read the merged CSV, import new transactions into GnuCash, and annotate
    the CSV with GnuCash Account + GnuCash Confidence columns.

    Returns a stats dict:
      total, added, skipped, matched_by_history, imbalance_fallback, avg_confidence
    """
    gcfg = config["gnucash"]
    gnucash_file = gcfg["file"]
    account_map: dict = gcfg["account_map"]
    min_confidence = float(gcfg.get("min_confidence", 0.75))
    default_offset = gcfg.get("default_offset_account", "Imbalance-CAD")
    bank_account_names = set(account_map.values())

    stats = dict(total=0, added=0, skipped=0,
                 matched_by_history=0, imbalance_fallback=0,
                 _confidence_sum=0.0)

    # ── read CSV ──────────────────────────────────────────────────────────
    with open(merged_csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        original_fieldnames = list(reader.fieldnames or [])

    fieldnames = original_fieldnames.copy()
    for col in ("GnuCash Account", "GnuCash Confidence"):
        if col not in fieldnames:
            fieldnames.append(col)

    # ── open GnuCash book ─────────────────────────────────────────────────
    with piecash.open_book(gnucash_file, readonly=False) as book:

        history = _build_history_map(book, bank_account_names)

        # Build memo set once for fast O(1) dedup
        existing_memos: set = {
            s.memo
            for txn in book.transactions
            for s in txn.splits
            if s.memo
        }

        try:
            cad = book.commodities(mnemonic="CAD")
        except KeyError:
            raise RuntimeError(
                "CAD commodity not found in GnuCash book. "
                "Make sure your accounts use CAD as their currency."
            )

        annotated: list = []

        for row in rows:
            stats["total"] += 1
            transaction_id = row.get("Memo", "").strip()

            # ── dedup ──────────────────────────────────────────────────────
            if transaction_id and transaction_id in existing_memos:
                row["GnuCash Account"] = row.get("GnuCash Account", "")
                row["GnuCash Confidence"] = "skipped"
                annotated.append(row)
                stats["skipped"] += 1
                continue

            # ── account lookup ─────────────────────────────────────────────
            acct_number = row.get("Account Number", "").strip()
            bank_name = account_map.get(acct_number)
            if not bank_name:
                print(f"  WARNING: No GnuCash mapping for account {acct_number!r} — skipping.")
                row["GnuCash Account"] = "UNMAPPED"
                row["GnuCash Confidence"] = ""
                annotated.append(row)
                stats["skipped"] += 1
                continue

            try:
                bank_account = book.accounts(fullname=bank_name)
            except KeyError:
                print(f"  WARNING: GnuCash account '{bank_name}' not found — skipping.")
                row["GnuCash Account"] = "NOT FOUND"
                row["GnuCash Confidence"] = ""
                annotated.append(row)
                stats["skipped"] += 1
                continue

            # ── parse fields ───────────────────────────────────────────────
            amount = _parse_amount(row.get("CAD$", ""))

            try:
                txn_date = _parse_date(row.get("Transaction Date", ""))
            except ValueError as exc:
                print(f"  WARNING: {exc} — skipping row.")
                stats["skipped"] += 1
                annotated.append(row)
                continue

            desc1 = row.get("Description 1", "").strip()
            desc2 = row.get("Description 2", "").strip()
            description = f"{desc1} / {desc2}" if desc2 else desc1

            # ── resolve offset account ─────────────────────────────────────
            offset_account, offset_name, confidence = _resolve_offset(
                desc1, history, min_confidence, default_offset, book
            )

            if offset_name == default_offset:
                stats["imbalance_fallback"] += 1
            else:
                stats["matched_by_history"] += 1
                stats["_confidence_sum"] += confidence

            # ── create transaction ─────────────────────────────────────────
            piecash.Transaction(
                currency=cad,
                description=description,
                post_date=txn_date,
                splits=[
                    piecash.Split(
                        account=bank_account,
                        value=amount,
                        memo=transaction_id,
                    ),
                    piecash.Split(
                        account=offset_account,
                        value=-amount,
                    ),
                ],
            )

            if transaction_id:
                existing_memos.add(transaction_id)

            stats["added"] += 1
            row["GnuCash Account"] = offset_name
            row["GnuCash Confidence"] = f"{confidence:.0%}" if confidence > 0 else "fallback"
            annotated.append(row)

        book.save()

    # ── annotate CSV ──────────────────────────────────────────────────────
    with open(merged_csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(annotated)

    matched = stats["matched_by_history"]
    stats["avg_confidence"] = (
        stats["_confidence_sum"] / matched if matched > 0 else 0.0
    )
    del stats["_confidence_sum"]

    return stats


# ── subprocess entry point ────────────────────────────────────────────────────
# Called by main.py via: python gnucash_importer.py <merged_csv> <config_toml>
# Prints JSON stats to stdout; exits non-zero on error.

if __name__ == "__main__":
    import json
    import sys

    if sys.version_info >= (3, 11):
        import tomllib
    else:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib  # type: ignore

    if len(sys.argv) != 3:
        print("Usage: python gnucash_importer.py <merged_csv_path> <config_toml_path>", file=sys.stderr)
        sys.exit(1)

    merged_csv = Path(sys.argv[1])
    config_toml = Path(sys.argv[2])

    if not merged_csv.exists():
        print(f"ERROR: merged CSV not found: {merged_csv}", file=sys.stderr)
        sys.exit(1)
    if not config_toml.exists():
        print(f"ERROR: config.toml not found: {config_toml}", file=sys.stderr)
        sys.exit(1)

    with open(config_toml, "rb") as _f:
        _config = tomllib.load(_f)

    try:
        _stats = import_to_gnucash(merged_csv, _config)
        print(json.dumps(_stats))
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
