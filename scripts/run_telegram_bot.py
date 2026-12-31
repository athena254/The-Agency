"""Run the Telegram bot from this canonical checkout (main).

This is the single supported start command for the bot. It replaces the previous
pattern of several throwaway launchers in %TEMP% that pinned separate deployment
checkouts which no longer exist.

Guarantees before starting:

* the ``src`` and ``tests`` git tree ids match the tested release,
  so documentation-only commits on main cannot invalidate the pin while any real
  source change refuses to start;
* the working tree has no local edits under ``src`` or ``tests``;
* the private ``.env`` supplies ``TELEGRAM_BOT_TOKEN``;
* ``TELEGRAM_ALLOWED_USER_IDS`` is a nonempty list of positive numeric IDs
  (``assert_allowlist_configured``), and ``TELEGRAM_POLL_DB_PATH`` defaults
  to ``data/telegram_poll.db`` so the poll offset survives restarts;
* non-beta runtime settings are preserved exactly as the previous deployment used
  them: ``AGENCY_BETA_MODE=0`` and no ``TELEGRAM_WEBHOOK_URL``;
* the process working directory is this checkout, so the same runtime databases
  are used.

Use ``--check`` to run the preflight and exit without starting the bot.
"""

from __future__ import annotations

import os
import runpy
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]

# Workboard bridge and Telegram notifications, tested at 0c384d9a.
# See docs/operations/agency-local.md for scope and re-pinning.
VERIFIED_SRC_TREE = "21fe14ad1a722be657e8fea47f54ea471ff97937"
VERIFIED_TESTS_TREE = "ce5b768190ca73e30ecfd07d0c46ad63578dfdf5"


def git(*args: str) -> str:
    """Return stripped stdout of ``git -C ROOT <args>``."""
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def assert_allowlist_configured() -> None:
    """Refuse to start the canonical launcher with an empty/malformed allowlist.

    This is the packaged/production path: a configured bot token with no
    ``TELEGRAM_ALLOWED_USER_IDS`` would be an open relay. Library-level
    construction (unit tests, direct dev use) stays usable with an empty
    allowlist, and ``AGENCY_REQUIRE_TELEGRAM_ALLOWLIST=1`` enforces the same
    refusal inside ``TelegramConfig``; here it is unconditional.
    """
    raw = os.environ.get("TELEGRAM_ALLOWED_USER_IDS", "")
    if not raw.strip():
        raise RuntimeError(
            "TELEGRAM_ALLOWED_USER_IDS is empty; refusing to start. "
            "Set it to the owner's numeric Telegram user ID(s), comma-separated."
        )
    for part in raw.split(","):
        entry = part.strip()
        if not entry.isdigit() or int(entry) <= 0:
            raise RuntimeError(f"invalid TELEGRAM_ALLOWED_USER_IDS entry: {entry!r}")


def verify() -> None:
    """Refuse to start unless this checkout is the verified revision and is clean."""
    src_tree = git("rev-parse", "HEAD:src")
    tests_tree = git("rev-parse", "HEAD:tests")

    if src_tree != VERIFIED_SRC_TREE:
        raise RuntimeError(f"src tree {src_tree} does not match the verified revision")
    if tests_tree != VERIFIED_TESTS_TREE:
        raise RuntimeError(f"tests tree {tests_tree} does not match the verified revision")
    if git("status", "--porcelain", "--", "src", "tests"):
        raise RuntimeError("checkout has local edits under src/ or tests/; refusing to start")


def main() -> None:
    """Run the preflight, then execute the bot from this checkout."""
    verify()
    stacked = "--stack" in sys.argv
    if stacked:
        gateway = os.environ["AGENCY_STACK_BUTLER_URL"]
        registry_path = os.environ["AGENCY_STACK_REGISTRY"]
    paths = {
        key: os.environ[key]
        for key in ("TELEGRAM_POLL_DB_PATH", "REMEX_PROFILE_DB_PATH")
        if stacked and key in os.environ
    }
    load_dotenv(ROOT / ".env", override=True)
    os.environ.update(paths)
    if stacked:
        os.environ["BUTLER_SERVER_URL"] = gateway
        os.environ["TELEGRAM_BUTLER_REGISTRY"] = registry_path
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not available; refusing to start")
    assert_allowlist_configured()

    if not os.environ.get("BUTLER_CHANNEL_TOKEN"):
        from agency.telegram.gateway_client import sender_tokens

        registry = os.environ.get("TELEGRAM_BUTLER_REGISTRY")
        if not registry:
            registry = (
                str(Path(os.environ["LOCALAPPDATA"]) / "TheAgency" / "api-tokens.json")
                if os.environ.get("LOCALAPPDATA")
                else os.environ.get("AGENCY_API_TOKENS")
            )
        if not registry:
            raise RuntimeError("A Telegram Butler registry is required")
        users = {
            "telegram:" + str(int(u)) for u in os.environ["TELEGRAM_ALLOWED_USER_IDS"].split(",")
        }
        if not users <= sender_tokens(registry).keys():
            raise RuntimeError("Each allowed user needs a separate Butler identity")
        os.environ["TELEGRAM_BUTLER_REGISTRY"] = registry
    revision = git("rev-parse", "HEAD")
    if "--check" in sys.argv:
        print(
            f"preflight ok: revision={revision} src_tree_verified=True "
            f"tests_tree_verified=True local_src_edits=False"
        )
        return

    if stacked:
        import httpx

        deadline = time.monotonic() + 90
        with httpx.Client(timeout=2, trust_env=False) as client:
            while time.monotonic() < deadline:
                try:
                    if client.get(gateway + "/v1/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("Butler did not become ready for Telegram")

    os.environ["AGENCY_BETA_MODE"] = "0"
    os.environ.pop("TELEGRAM_WEBHOOK_URL", None)
    os.environ.setdefault("TELEGRAM_PARSE_MODE", "HTML")
    # P0-2: durable poll offset by default on the canonical path; an explicit
    # TELEGRAM_POLL_DB_PATH in the environment still wins.
    os.environ.setdefault("TELEGRAM_POLL_DB_PATH", str(ROOT / "data" / "telegram_poll.db"))
    os.chdir(ROOT)
    print(f"agency_deployment_revision={revision}", flush=True)
    print(f"agency_deployment_source={ROOT / 'src' / 'telegram_bot.py'}", flush=True)
    runpy.run_path(str(ROOT / "src" / "telegram_bot.py"), run_name="__main__")


if __name__ == "__main__":
    main()
