"""Read-only Telegram diagnostics. Never poll updates, send messages or start the bot."""

import subprocess
from pathlib import Path
from typing import Any

import httpx
from dotenv import dotenv_values
from run_telegram_bot import verify


def main() -> int:
    cfg = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    token = cfg.get("TELEGRAM_BOT_TOKEN")
    users = [s.strip() for s in (cfg.get("TELEGRAM_ALLOWED_USER_IDS") or "").split(",")]
    if not token or not all(
        u.isascii() and u.isdigit() and 0 < len(u) <= 19 and int(u) for u in users
    ):
        print("Missing bot token or invalid Telegram allowlist")
        return 1
    print(f"Allowed users: {len(set(users))}")
    try:
        verify()
        approved = True
        print("Launcher source and test checks passed")
    except (OSError, RuntimeError, subprocess.SubprocessError):
        approved = False
        print("Launcher blocked. Run scripts/run_telegram_bot.py --check for details")

    def read(method: str, **params: str) -> dict[str, Any]:
        response = client.get(f"https://api.telegram.org/bot{token}/{method}", params=params)
        response.raise_for_status()
        payload = response.json()
        if payload.get("ok") is not True:
            raise ValueError("Telegram rejected request")
        return dict(payload["result"])

    try:
        with httpx.Client(timeout=8, trust_env=False, follow_redirects=False) as client:
            bot = read("getMe")
            if bot.get("is_bot") is not True:
                return 1
            print("Bot authenticated: @" + bot["username"])
            info = read("getWebhookInfo")
            webhook = bool(info.get("url"))
            print(f"Webhook active: {webhook}, pending updates: {info.get('pending_update_count')}")
            for user in set(users):
                chat = read("getChat", chat_id=user)
                if chat.get("type") != "private" or chat.get("id") != int(user):
                    print("Private chat identity could not be verified")
                    return 1
            print("Private chats resolved. Polling and delivery untested")
            return 2 if webhook or not approved else 0
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # Telegram embeds the token in request URLs. Never print exceptions or bodies.
        print(f"Telegram check failed ({type(exc).__name__})")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
