"""
main.py
-------
RBC → GnuCash + Actual Budget importer.

Usage:
    python main.py

Flow:
  1. Open Firefox to RBC login page
  2. Poll Firefox cookies until authenticated
  3. Download Checking / Savings / Visa CSVs from RBC
  4. Merge CSVs + stamp deterministic transaction IDs
  5. Prompt to close GnuCash
  6. Import to GnuCash via subprocess (separate venv_gnucash to avoid
     SQLAlchemy version conflict between piecash and actualpy)
  7. Import to Actual Budget
  8. Print summary

Setup (one time):
    python setup_envs.py
"""

import csv
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib  # type: ignore

from finance_ids import generate_transaction_id
from actual_importer import import_to_actual

MEMO_COLUMN = "Memo"
CONFIG_PATH = Path(__file__).parent / "config.toml"
GNUCASH_VENV_PYTHON = Path(__file__).parent / "venv_gnucash" / "Scripts" / "python.exe"
GNUCASH_IMPORTER_SCRIPT = Path(__file__).parent / "gnucash_importer.py"


# ── config ────────────────────────────────────────────────────────────────────

def load_config() -> dict:
    if not CONFIG_PATH.exists():
        sys.exit(f"ERROR: config.toml not found at {CONFIG_PATH}")
    with open(CONFIG_PATH, "rb") as f:
        return tomllib.load(f)


# ── merge ─────────────────────────────────────────────────────────────────────

def _build_memo(row: dict, seen: dict) -> str:
    try:
        amount_str = row.get("CAD$", "").strip()
        amount = float(amount_str) if amount_str else 0.0
        from datetime import datetime as dt
        txn_date = dt.strptime(row["Transaction Date"].strip(), "%m/%d/%Y").date()
        base = generate_transaction_id(
            account_number=row["Account Number"],
            transaction_date=txn_date,
            amount_cad=amount,
            description_1=row["Description 1"],
        )
    except (KeyError, ValueError):
        return ""
    count = seen.get(base, 0) + 1
    seen[base] = count
    return base if count == 1 else f"{base}-{count}"


def merge_csvs(csv_files: list[Path], output_dir: Path) -> tuple[Path, int]:
    """Merge downloaded CSVs into a single timestamped file with Memo column."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_path = output_dir / f"merged_{timestamp}.csv"

    fieldnames = None
    rows_written = 0

    seen_memos: dict = {}
    with open(output_path, "w", newline="", encoding="utf-8") as out_f:
        writer = None
        for csv_file in csv_files:
            with open(csv_file, "r", newline="", encoding="utf-8") as in_f:
                reader = csv.DictReader(in_f)
                if fieldnames is None:
                    fieldnames = list(reader.fieldnames or [])
                    if MEMO_COLUMN not in fieldnames:
                        fieldnames.append(MEMO_COLUMN)
                    writer = csv.DictWriter(
                        out_f, fieldnames=fieldnames, extrasaction="ignore"
                    )
                    writer.writeheader()
                for row in reader:
                    if not any(row.values()):
                        continue
                    row[MEMO_COLUMN] = _build_memo(row, seen_memos)
                    writer.writerow(row)
                    rows_written += 1

    return output_path, rows_written


# ── main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-open", "--no", action="store_true", dest="no_open", help="Don't open the merged CSV after completion")
    args = parser.parse_args()

    if not args.no_open:
        print("Tip: run with --no to skip opening the merged CSV at the end.\n")

    config = load_config()

    # Step 1 — collect manually downloaded CSVs from the drop folder
    drop_folder = Path(config.get("downloads_folder", Path(__file__).parent / "rbc_imports"))
    drop_folder.mkdir(parents=True, exist_ok=True)

    csv_files = sorted(drop_folder.glob("*.csv"))
    if not csv_files:
        print(f"Drop folder is empty: {drop_folder}")
        print("Please download your RBC account CSVs (Chequing, Savings, Visa) from")
        print("RBC Online Banking → My Accounts → Export, place them in that folder,")
        print("then re-run main.py.")
        sys.exit(0)

    print(f"[1/4] Found {len(csv_files)} CSV file(s) in {drop_folder}:")
    for f in csv_files:
        print(f"       {f.name}")

    # Step 2 — merge
    print(f"\n[2/4] Merging {len(csv_files)} files...")
    output_dir = Path(__file__).parent
    merged_path, row_count = merge_csvs(csv_files, output_dir)
    print(f"      {row_count} rows → {merged_path.name}")

    # Archive source CSVs now that they're safely merged
    archive_dir = drop_folder / "archive"
    try:
        archive_dir.mkdir(exist_ok=True)
    except OSError as e:
        print(f"      WARNING: Could not create archive folder: {e}")
        archive_dir = None

    if archive_dir:
        today = datetime.now().strftime("%Y-%m-%d")
        for f in csv_files:
            # Collect all unique account types from the file
            try:
                with open(f, newline="", encoding="utf-8-sig") as _fh:
                    acct_types = sorted({
                        row.get("Account Type", "").strip().lower()
                        for row in csv.DictReader(_fh)
                        if row.get("Account Type", "").strip()
                    })
                acct_label = "_".join(acct_types) if acct_types else "unknown"
            except OSError:
                acct_label = "unknown"

            # Build a unique archive name, e.g. chequing_savings_visa_2026-05-14.csv
            base_name = f"{acct_label}_{today}"
            dest = archive_dir / f"{base_name}.csv"
            counter = 2
            while dest.exists():
                dest = archive_dir / f"{base_name}_{counter}.csv"
                counter += 1

            try:
                f.rename(dest)
            except OSError as e:
                print(f"      WARNING: Could not archive {f.name}: {e}")
        print(f"      Source files archived to {archive_dir}")

        # Clean up archive files older than 14 days
        import time
        cutoff = time.time() - (14 * 86400)
        removed = 0
        for old in archive_dir.glob("*.csv"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
                    removed += 1
            except OSError as e:
                print(f"      WARNING: Could not delete old archive {old.name}: {e}")
        if removed:
            print(f"      Cleaned up {removed} archive file(s) older than 14 days")

    # Step 4 — GnuCash import (requires GnuCash to be closed)
    print("\n[3/4] GnuCash import")
    input("      Close GnuCash now, then press Enter to continue...")

    if not GNUCASH_VENV_PYTHON.exists():
        sys.exit(
            f"ERROR: GnuCash venv not found at {GNUCASH_VENV_PYTHON}\n"
            "Run 'python setup_envs.py' first to create both virtual environments."
        )

    result = subprocess.run(
        [str(GNUCASH_VENV_PYTHON), str(GNUCASH_IMPORTER_SCRIPT),
         str(merged_path), str(CONFIG_PATH)],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        print(f"GnuCash import failed:\n{result.stderr}", file=sys.stderr)
        sys.exit(1)
    gc_stats = json.loads(result.stdout.strip())

    matched = gc_stats["matched_by_history"]
    avg_conf = gc_stats["avg_confidence"]
    fallback = gc_stats["imbalance_fallback"]
    print(
        f"      {gc_stats['added']} added, {gc_stats['skipped']} skipped  |  "
        f"{matched} auto-categorised ({avg_conf:.0%} avg confidence), "
        f"{fallback} → Imbalance-CAD"
    )

    # Step 5 — Actual Budget import
    print("\n[4/4] Actual Budget import...")
    ab_stats = import_to_actual(merged_path, config)
    print(f"      {ab_stats['added']} added, {ab_stats['skipped']} skipped")

    # Summary
    print("\n" + "─" * 52)
    print("Done.")
    print(f"  Merged:        {row_count} rows  ({merged_path.name})")
    print(f"  GnuCash:       {gc_stats['added']} added, {gc_stats['skipped']} skipped")
    if matched:
        print(f"                 {matched} auto-categorised ({avg_conf:.0%} avg confidence)")
    if fallback:
        print(f"                 {fallback} → Imbalance-CAD (review in GnuCash)")
    print(f"  Actual Budget: {ab_stats['added']} added, {ab_stats['skipped']} skipped")
    print("─" * 52)

    if not args.no_open:
        import os
        os.startfile(merged_path)


if __name__ == "__main__":
    main()
