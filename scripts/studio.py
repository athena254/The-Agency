"""Send a task to the installed Studio workspace and wait for its private answer."""

import argparse
import json
import os
import time
from pathlib import Path
from uuid import uuid4

import httpx


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("message", nargs="?", help="Task text, or omit to enter it privately")
    parser.add_argument("--request-id", help="Reuse with identical text to check a previous task")
    parser.add_argument("--parent", help="Continue from this completed Studio request ID")
    args = parser.parse_args()
    message = args.message or input("Studio task > ")
    root = Path(os.environ["LOCALAPPDATA"]) / "TheAgency"
    entries = json.loads((root / "api-tokens.json").read_text(encoding="utf-8-sig"))
    owner = next(
        row for row in entries if row["role"] == "owner" and row["caller_id"] == "local-owner"
    )
    request_id = args.request_id or uuid4().hex
    session = "/v1/requests/workspaces/session"
    with httpx.Client(
        base_url="http://127.0.0.1:8001",
        headers={"Authorization": "Bearer " + owner["token"]},
        trust_env=False,
        timeout=20,
    ) as client:
        client.post(
            session,
            json={
                "human_id": owner["caller_id"],
                "secret": (root / "butler-workers.token").read_text().strip(),
            },
        ).raise_for_status()
        print("Request", request_id, flush=True)
        context = {"workspace_id": "studio", "request_id": request_id}
        if args.parent:
            context["parent_request_id"] = args.parent
        response = client.post(
            "/v1/message",
            json={
                "message": message,
                "context": context,
            },
        ).raise_for_status()
        link = response.json()["status_link"]
        if not link.startswith("/v1/requests/workspaces/studio/"):
            raise SystemExit("Unexpected workspace response")
        # A pending task needs its original session. Let that session expire if interrupted.
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            result = client.get(link).raise_for_status().json()
            state = result["state"]
            if state in {"completed", "failed", "blocked", "cancelled", "uncertain"}:
                client.delete(session).raise_for_status()
                print(result.get("answer") or state)
                if state != "completed":
                    raise SystemExit(1)
                return
            time.sleep(2)
        raise SystemExit("Still pending. Recheck with the same request ID and message.")


if __name__ == "__main__":
    main()
