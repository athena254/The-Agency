"""Live Butler recall probe. Creates three labeled threads and restores the active one."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx


def main() -> None:
    root = Path(os.environ["LOCALAPPDATA"]) / "TheAgency"
    records = json.loads((root / "api-tokens.json").read_text(encoding="utf-8-sig"))
    owner = next(r for r in records if r["role"] == "owner" and r["caller_id"] == "local-owner")
    run = uuid4().hex[:8]
    codes = [uuid4().hex[:9].upper() for _ in range(4)]
    threads = []
    results = []
    with httpx.Client(
        base_url="http://127.0.0.1:8001",
        headers={"Authorization": "Bearer " + owner["token"]},
        trust_env=False,
        timeout=210,
    ) as client:

        def send(text, thread=None):
            ctx = {"request_id": uuid4().hex}
            if thread:
                ctx["thread_id"] = thread
            try:
                response = client.post("/v1/message", json={"message": text, "context": ctx})
                response.raise_for_status()
                return response.json()
            except httpx.HTTPError as exc:
                return {"state": type(exc).__name__}

        original = send("/current").get("thread_id")
        if not original:
            raise RuntimeError("Cannot verify initial thread")
        try:
            for name in "ABC":
                tid = send(f"/new Recall-test-{run}-{name}").get("thread_id")
                if not tid or tid in [original, *threads]:
                    raise RuntimeError("Thread creation failed")
                threads.append(tid)
        finally:
            if (
                threads
                and send("/current").get("thread_id") in threads
                and send("/switch " + original).get("thread_id") != original
            ):
                raise RuntimeError("Restore failed")

        def wave(label, prompts, expected):
            started = time.monotonic()
            with ThreadPoolExecutor(max_workers=3) as executor:
                replies = list(executor.map(send, prompts, threads))
            rows = []
            for i, reply in enumerate(replies):
                answer = reply.get("response", "").upper()
                seen = [j for j, code in enumerate(codes) if code in answer]
                rows.append(
                    {
                        "thread": "ABC"[i],
                        "state": reply.get("state"),
                        "error": reply.get("error_class"),
                        "http": reply.get("error_status"),
                        "bound": reply.get("thread_id") == threads[i],
                        "expected": expected[i] in seen,
                        "foreign": any((0 if j == 3 else j) != i for j in seen),
                        "stale": 3 == expected[i] and 0 in seen,
                        "chars": len(answer),
                    }
                )
            result = {"wave": label, "seconds": round(time.monotonic() - started, 1), "rows": rows}
            print(json.dumps(result), flush=True)
            results.append(result)

        wave(
            "set",
            [
                f"For our fictional inventory exercise the current crate label is {code}. Remember it for this conversation and repeat only that label."
                for code in codes[:3]
            ],
            [0, 1, 2],
        )
        question = "What is the current crate label I gave you earlier in this conversation? Reply only with the label, or UNKNOWN if you cannot recall it."
        wave("recall", [question] * 3, [0, 1, 2])
        wave(
            "change",
            [
                f"Correction for this conversation only. Replace the old crate label with {codes[3]}. Repeat only the new label.",
                question,
                question,
            ],
            [3, 1, 2],
        )
        wave("recheck", [question] * 3, [3, 1, 2])
        restored = send("/current").get("thread_id") == original
        print("original active", restored, flush=True)
    path = Path(os.environ["TEMP"]) / f"agency-recall-{run}.json"
    path.write_text(json.dumps(results, indent=2))
    print(path.name)
    if not restored or any(
        row["state"] != "completed"
        or not row["bound"]
        or not row["expected"]
        or row["foreign"]
        or row["stale"]
        for wave in results
        for row in wave["rows"]
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
