"""
setup_envs.py
-------------
One-time setup: creates the two virtual environments needed to run main.py.

Why two venvs?
  piecash (GnuCash) requires SQLAlchemy < 1.5
  actualpy requires SQLAlchemy >= 2
  They are permanently incompatible in the same environment.
  The solution is to run the GnuCash import in a subprocess using venv_gnucash,
  while main.py runs in the current environment (which has actualpy).

Run once:
    python setup_envs.py
Then use:
    python main.py
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
VENV_GNUCASH = HERE / "venv_gnucash"
FINANCE_IDS_URL = "finance-ids @ git+https://github.com/kothman98/finance-ids.git"


def run(args: list, **kwargs):
    print(f"  > {' '.join(str(a) for a in args)}")
    subprocess.run(args, check=True, **kwargs)


def setup_gnucash_venv():
    print("\n[1/2] Creating venv_gnucash (piecash + SQLAlchemy 1.x)...")
    if not VENV_GNUCASH.exists():
        run([sys.executable, "-m", "venv", str(VENV_GNUCASH)])
    python = VENV_GNUCASH / "Scripts" / "python.exe"
    run([str(python), "-m", "pip", "install", "--upgrade", "pip"])
    run([str(python), "-m", "pip", "install",
         f"finance-ids @ git+https://github.com/kothman98/finance-ids.git",
         "piecash",
         "keyring",
         "tomli",   # fallback for Python < 3.11 (no-op on 3.11+)
    ])
    print("  venv_gnucash ready.")


def setup_main_env():
    print("\n[2/2] Installing main environment packages (actualpy etc.)...")
    run([sys.executable, "-m", "pip", "install",
         "actualpy",
         "keyring",
         "finance-ids @ git+https://github.com/kothman98/finance-ids.git",
    ])
    print("  Main environment ready.")


if __name__ == "__main__":
    print("Setting up finance-csv-merger environments...")
    setup_gnucash_venv()
    setup_main_env()
    print("\nAll done. Run 'python main.py' to start the importer.")
