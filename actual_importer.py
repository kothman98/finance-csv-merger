"""
actual_importer.py
------------------
Imports merged RBC CSV transactions into Actual Budget via the actualpy library.

Deduplication: reconcile_transaction() matches on imported_id (the deterministic
transaction ID already in the Memo column) — Actual skips any transaction whose
imported_id is already in the database.
"""

import csv
import decimal
from datetime import datetime
from pathlib import Path

import keyring
from actual import Actual
from actual.queries import get_account, reconcile_transaction


def _parse_date(value: str):
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date format: {value!r}")


def _parse_amount(value: str) -> decimal.Decimal:
    try:
        return decimal.Decimal(value.strip()) if value.strip() else decimal.Decimal("0")
    except decimal.InvalidOperation:
        return decimal.Decimal("0")


def import_to_actual(merged_csv_path: Path, config: dict) -> dict:
    """
    Read the merged CSV and import transactions into Actual Budget.
    Uses reconcile_transaction with imported_id for deduplication —
    transactions already in Actual (by imported_id) are skipped automatically.

    Returns a stats dict: total, added, skipped
    """
    acfg = config["actual"]
    server_url = acfg["server_url"]
    budget_sync_id = acfg["budget_sync_id"]
    actual_account_name = acfg["actual_account_name"]

    password = keyring.get_password("actual-budget", "server")
    if not password:
        raise RuntimeError(
            "Actual Budget password not found in Credential Manager. "
            "Run: python -c \"import keyring; keyring.set_password('actual-budget', 'server', 'YOUR_PASSWORD')\""
        )

    # ── read CSV ──────────────────────────────────────────────────────────
    with open(merged_csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    stats = dict(total=0, added=0, skipped=0)

    with Actual(base_url=server_url, password=password, file=budget_sync_id) as actual:
        actual.download_budget()

        account = get_account(actual.session, actual_account_name)
        if account is None:
            raise RuntimeError(
                f"Account '{actual_account_name}' not found in Actual Budget. "
                "Check actual.actual_account_name in config.toml."
            )

        already_matched = []

        for row in rows:
            stats["total"] += 1

            transaction_id = row.get("Memo", "").strip()
            if not transaction_id:
                stats["skipped"] += 1
                continue

            date_str = row.get("Transaction Date", "").strip()
            if not date_str:
                stats["skipped"] += 1
                continue

            try:
                txn_date = _parse_date(date_str)
            except ValueError:
                stats["skipped"] += 1
                continue

            amount = _parse_amount(row.get("CAD$", ""))
            desc1 = row.get("Description 1", "").strip()
            desc2 = row.get("Description 2", "").strip()
            notes = f"{desc1} / {desc2}" if desc2 else desc1

            t = reconcile_transaction(
                actual.session,
                txn_date,
                account,
                payee=desc1 or None,
                notes=notes,
                amount=amount,
                imported_id=transaction_id,
                imported_payee=desc1 or None,
                cleared=True,
                already_matched=already_matched,
            )
            already_matched.append(t)

            if t.changed():
                stats["added"] += 1
            else:
                stats["skipped"] += 1

        actual.commit()

    return stats
