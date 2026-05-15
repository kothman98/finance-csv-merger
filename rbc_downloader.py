"""
rbc_downloader.py
-----------------
Downloads CSV exports from RBC's internal API using an automated Playwright
Firefox browser window.  The user logs in visually; Playwright captures the
live session cookies (including session-only cookies that Firefox never writes
to cookies.sqlite) and uses them for the API requests.

Account tokens are read from Windows Credential Manager via keyring.
"""

import json
import keyring
import time
from pathlib import Path

from playwright.sync_api import sync_playwright, BrowserContext

# Public-facing login page (no existing session required)
RBC_LOGIN_URL = "https://www.rbcroyalbank.com/personal.html"
# Post-login dashboard — used only as the Referer header in API requests
RBC_OLB_URL = "https://www1.royalbank.com/sgw1/olb/index-en/"
RBC_DOWNLOAD_URL = (
    "https://www1.royalbank.com/sgw5/digital/"
    "transaction-presentation-service-v3-dbb/v3/transactions/download"
)
RBC_HOST = "www1.royalbank.com"
POLL_INTERVAL = 3  # seconds

# Module-level state — holds the live browser session across the three public calls
_playwright = None
_browser = None
_context: BrowserContext | None = None


def _start_browser() -> BrowserContext:
    """Launch a headed Firefox browser and return its context."""
    global _playwright, _browser, _context
    _playwright = sync_playwright().start()
    _browser = _playwright.firefox.launch(headless=False)
    _context = _browser.new_context()
    return _context


def _get_rbc_cookies() -> dict[str, str]:
    """Return all royalbank.com cookies from the live Playwright browser context."""
    if _context is None:
        raise RuntimeError("Browser not started — call open_rbc_login() first.")
    raw = _context.cookies(urls=[f"https://{RBC_HOST}"])
    return {c["name"]: c["value"] for c in raw}


def is_logged_in() -> bool:
    """Return True when the XSRF-TOKEN session cookie is present (requires login)."""
    try:
        return "XSRF-TOKEN" in _get_rbc_cookies()
    except Exception:
        return False


def open_rbc_login() -> None:
    """Open a headed Firefox window at the RBC login page."""
    ctx = _start_browser()
    page = ctx.new_page()
    page.goto(RBC_LOGIN_URL)
    print("Browser opened — please log in to RBC Online Banking.")


def wait_for_login(poll_interval: int = POLL_INTERVAL) -> None:
    """
    Block until the XSRF-TOKEN cookie appears in the live browser session.
    Prints status dots while waiting.
    """
    print("Waiting for RBC login", end="", flush=True)
    while not is_logged_in():
        print(".", end="", flush=True)
        time.sleep(poll_interval)
    print("\nLogin detected!")


def download_rbc_csvs(config: dict, download_dir: Path) -> list[Path]:
    """
    Download a CSV for each account in config['rbc_accounts'] using the
    live Playwright browser context (which has all session cookies).
    Saves files to download_dir.  Closes the browser when done.

    Returns a list of Paths to the downloaded CSV files.
    """
    if _context is None:
        raise RuntimeError("Browser not started — call open_rbc_login() first.")

    cookies = _get_rbc_cookies()
    xsrf_token = cookies.get("XSRF-TOKEN", "")
    if not xsrf_token:
        raise RuntimeError(
            "XSRF-TOKEN not found in browser cookies — are you logged in?"
        )

    lookback_days = config.get("lookback_days", 14)
    download_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[Path] = []

    for account in config["rbc_accounts"]:
        label = account["label"]
        account_type = account["account_type"]

        token = keyring.get_password("rbc-token", label)
        if not token:
            raise RuntimeError(
                f"No token found in Credential Manager for '{label}'. "
                f"Run: python -c \"import keyring; keyring.set_password('rbc-token', '{label}', 'PASTE_TOKEN')\""
            )

        payload = {
            "accounts": [{"account": token, "accountType": account_type}],
            "filter": {"intervalType": "DAY", "intervalValue": lookback_days},
            "fileType": "csv",
        }

        print(f"  Downloading {label}...", end=" ", flush=True)

        # Use Playwright's API request client — it automatically sends all
        # browser cookies for the domain (including session-only ones).
        response = _context.request.post(
            RBC_DOWNLOAD_URL,
            data=json.dumps(payload),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-XSRF-TOKEN": xsrf_token,
                "Origin": f"https://{RBC_HOST}",
                "Referer": RBC_OLB_URL,
            },
        )

        if not response.ok:
            raise RuntimeError(
                f"Download failed for {label}: HTTP {response.status}\n"
                f"Body: {response.text()[:500]}"
            )

        body = response.body()

        # Detect a login-redirect JSON response (RBC returns {"operation":"login"})
        if body.startswith(b"{"):
            try:
                data = json.loads(body)
                if data.get("operation") == "login":
                    raise RuntimeError(
                        f"RBC returned a login redirect for {label} — "
                        "session may have expired. Re-run main.py."
                    )
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass

        out_path = download_dir / f"rbc_{label.lower()}.csv"
        out_path.write_bytes(body)
        print(f"done → {out_path.name}")
        downloaded.append(out_path)

    # Close the browser now that downloads are complete
    _close_browser()
    return downloaded


def _close_browser() -> None:
    """Close the Playwright browser and clean up module-level state."""
    global _playwright, _browser, _context
    try:
        if _browser:
            _browser.close()
        if _playwright:
            _playwright.stop()
    finally:
        _playwright = None
        _browser = None
        _context = None
