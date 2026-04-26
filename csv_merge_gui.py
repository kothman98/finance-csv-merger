import csv
import os
import sys
import tkinter as tk
from datetime import datetime, date
from pathlib import Path
from tkinter import filedialog

# Ensure the finance module is importable when running this script directly
sys.path.insert(0, str(Path(__file__).parent))

from finance.matching.ids import generate_transaction_id

MEMO_COLUMN = "Memo"


def _parse_date(value: str) -> date:
    """Parse RBC date format M/D/YYYY (e.g. 4/17/2026)."""
    return datetime.strptime(value.strip(), "%m/%d/%Y").date()


def _build_memo(row: dict) -> str:
    """Return the deterministic transaction ID for a CSV row, or '' on error."""
    try:
        amount_str = row.get("CAD$", "").strip()
        amount = float(amount_str) if amount_str else 0.0
        txn_date = _parse_date(row["Transaction Date"])
        return generate_transaction_id(
            account_number=row["Account Number"],
            transaction_date=txn_date,
            amount_cad=amount,
            description_1=row["Description 1"],
        )
    except (KeyError, ValueError):
        return ""


def merge_csv(files: list) -> None:
    if len(files) < 2:
        print("Select at least two CSV files.")
        return

    output_dir = os.path.dirname(files[0])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_file = os.path.join(output_dir, f"merged_{timestamp}.csv")

    fieldnames = None
    rows_written = 0

    with open(output_file, "w", newline="", encoding="utf-8") as out_f:
        writer = None

        for file in files:
            with open(file, "r", newline="", encoding="utf-8") as in_f:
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
                        continue  # skip blank rows
                    row[MEMO_COLUMN] = _build_memo(row)
                    writer.writerow(row)
                    rows_written += 1

    print(f"Merged {len(files)} files into {output_file}")
    print(f"Rows written: {rows_written}")
    input("Press Enter to exit...")


if __name__ == "__main__":
    root = tk.Tk()
    root.withdraw()
    files = filedialog.askopenfilenames(
        title="Select CSV files to merge",
        filetypes=[("CSV files", "*.csv")],
    )
    if files:
        merge_csv(list(files))