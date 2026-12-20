"""Non-coding scorecard: submit checkable tasks through the real task intake, then score them.

Every task enters through ``POST /v1/tasks`` with an owner-issued bearer token, is
executed by the running Agency, and is read back from ``GET /v1/tasks/{id}``. Nothing
here calls a model or an agent directly, so the score reflects the whole pipeline:
intake, routing, tools, execution and result delivery.

Usage::

    python scripts/noncoding_scorecard.py --base http://127.0.0.1:8010 \\
        --tokens tokens.json --out results.json [--only M01,R03] [--concurrency 3] \\
        [--audit-db audit.db]

Tasks live beside this script in ``noncoding_scorecard_tasks.json``. A task answer is
either ``{"number": "...", "tolerance": "..."}`` (the last number in the reply must be
within tolerance of the expected value; both are exact decimals, so big integers do not
lose precision) or ``{"contains_any": [...]}`` (the normalised reply must contain one of
the strings). ``source_required`` additionally demands a URL in the reply.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx

TERMINAL = frozenset({"completed", "failed", "blocked"})
# A task result puts the agent's reply in ``summary``; the other keys are fallbacks.
_REPLY_KEYS = ("final", "summary", "answer", "result", "output", "text", "content", "response")
_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
_CITATION = re.compile(r"\[\d+\]")
_SOURCES = re.compile(r"(?im)^\s*sources?\s*:.*\Z", re.DOTALL)


def load_tasks(path: Path) -> list[dict[str, Any]]:
    """Read the task list; every answer must be one of the two supported shapes."""
    tasks = json.loads(path.read_text(encoding="utf-8"))["tasks"]
    for task in tasks:
        answer = task.get("answer")
        if not isinstance(answer, dict) or not ({"number", "contains_any"} & set(answer)):
            raise ValueError(f"task {task.get('id')!r} has no usable answer")
    return tasks


def pick_token(tokens_file: Path) -> tuple[str, str]:
    """Return ``(token, caller_id)``; an agent-role token is preferred, else the first."""
    entries = json.loads(tokens_file.read_text(encoding="utf-8"))
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{tokens_file}: token file must be a non-empty JSON array")
    chosen = next((e for e in entries if e.get("role") == "agent"), entries[0])
    return str(chosen["token"]), str(chosen["caller_id"])


def normalise(text: str) -> str:
    """Lowercase, drop accents and punctuation, collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", plain.casefold()).strip()


def _unwrap_final(text: str) -> str:
    """Return the ``final`` field when the reply is a ``{"final": "..."}`` envelope."""
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            payload = json.loads(stripped)
        except ValueError:
            return text
        if isinstance(payload, dict):
            for key in _REPLY_KEYS:
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    return value
    return text


def reply_text(output: Any) -> str:
    """Pull the agent's reply out of a task output record."""
    if isinstance(output, dict):
        for key in _REPLY_KEYS:
            value = output.get(key)
            if isinstance(value, str) and value.strip():
                return _unwrap_final(value)
        return _unwrap_final(json.dumps(output, ensure_ascii=False, default=str))
    if output is None:
        return ""
    return _unwrap_final(output if isinstance(output, str) else json.dumps(output, default=str))


def answer_numbers(text: str) -> list[str]:
    """Numbers in a reply, with citation markers and the trailing source list removed."""
    cleaned = _SOURCES.sub("", _CITATION.sub("", text))
    return [number.replace(",", "") for number in _NUMBER.findall(cleaned)]


def _within(candidate: str, expected: Decimal, tolerance: Decimal) -> bool:
    try:
        return abs(Decimal(candidate) - expected) <= tolerance
    except InvalidOperation:
        return False


def score(task: dict[str, Any], output: Any) -> dict[str, Any]:
    """Score one reply against the task's answer."""
    text = reply_text(output).replace("\u2212", "-")
    lowered = text.casefold()
    result: dict[str, Any] = {"correct": False, "candidate": None, "cited": "http" in lowered}
    answer = task["answer"]
    if "number" in answer:
        found = answer_numbers(text)
        if found:
            # ``candidate`` is the final number; a reply may also state the value earlier.
            result["candidate"] = found[-1]
            expected = Decimal(str(answer["number"]))
            tolerance = Decimal(str(answer.get("tolerance", "0")))
            matched = [number for number in found if _within(number, expected, tolerance)]
            result["correct"] = bool(matched)
            result["matched"] = matched[-1] if matched else None
    else:
        norm = normalise(text)
        compact = norm.replace(" ", "")
        keys = [normalise(str(key)) for key in answer["contains_any"]]
        result["correct"] = any(k in norm or k.replace(" ", "") in compact for k in keys)
    if task.get("source_required") and not result["cited"]:
        result["correct"] = False
    return result


def run_one(
    client: httpx.Client,
    base: str,
    headers: dict[str, str],
    task: dict[str, Any],
    task_id: str,
    *,
    timeout: float,
    poll: float,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Submit one task, wait for a terminal state, and score it.

    ``agent_id`` (argument or task field) pins the task to one registered agent;
    without it the Agency's own routing chooses.
    """
    started = time.perf_counter()
    pinned = agent_id or task.get("agent_id")
    body: dict[str, Any] = {"title": task["id"], "input": {"description": task["prompt"]}}
    if pinned:
        body["agent_id"] = pinned
    record: dict[str, Any] = {
        "id": task["id"],
        "category": task["category"],
        "task_id": task_id,
        "status": "submit_failed",
        "correct": False,
        "candidate": None,
        "cited": False,
        "seconds": 0.0,
        "output": "",
        "error": None,
        "expected": task["answer"],
    }
    try:
        response = client.post(
            f"{base}/v1/tasks",
            headers=headers,
            json=body,
        )
    except httpx.HTTPError as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
        return record
    if response.status_code != 201:
        record["error"] = f"POST /v1/tasks -> {response.status_code}: {response.text[:300]}"
        return record
    # The server assigns the id; poll that one, never a locally invented id.
    record["task_id"] = str(response.json().get("task_id") or task_id)
    task_id = record["task_id"]
    state: dict[str, Any] = {}
    while state.get("status") not in TERMINAL:
        if time.perf_counter() - started > timeout:
            record["status"] = "timeout"
            record["error"] = f"still {state.get('status', '?')} after {timeout:.0f}s"
            break
        time.sleep(poll)
        try:
            got = client.get(f"{base}/v1/tasks/{task_id}", headers=headers)
        except httpx.HTTPError:
            continue
        if got.status_code != 200:
            record["error"] = f"GET /v1/tasks/{{id}} -> {got.status_code}: {got.text[:300]}"
            break
        state = got.json()
    else:
        record["status"] = str(state.get("status"))
        record["error"] = state.get("error")
        output = state.get("output")
        record.update(score(task, output))
        # The Agency's own verdict, to compare with the scorecard's.
        record["verification"] = output.get("verification") if isinstance(output, dict) else None
    # ``reply`` is the full agent reply (a caller may parse artefacts out of it);
    # ``output`` is the same text capped, for the summary.
    record["reply"] = reply_text(state.get("output"))
    record["output"] = record["reply"][:800]
    record["seconds"] = round(time.perf_counter() - started, 1)
    return record


def tool_calls(audit_db: Path | None, task_ids: list[str]) -> dict[str, list[str]]:
    """Read ``tool.*`` audit rows per task (read-only); empty when no audit file is given."""
    if audit_db is None or not audit_db.exists() or not task_ids:
        return {}
    try:
        connection = sqlite3.connect(f"file:{audit_db.as_posix()}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return {}
    found: dict[str, list[str]] = {}
    try:
        tables = [
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        marks = ",".join("?" * len(task_ids))
        for table in tables:
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            if not {"task", "action", "target"} <= columns:
                continue
            rows = connection.execute(
                f"SELECT task, action, target FROM {table} WHERE task IN ({marks})", task_ids
            )
            for task_id, action, target in rows:
                if action and str(action).startswith("tool."):
                    found.setdefault(str(task_id), []).append(f"{action}:{target}")
    finally:
        connection.close()
    return found


def summary_lines(results: list[dict[str, Any]]) -> list[str]:
    """One line per category with its score, then one line per task."""
    lines: list[str] = []
    for category in sorted({r["category"] for r in results}):
        rows = [r for r in results if r["category"] == category]
        correct = sum(1 for r in rows if r["correct"])
        avg = sum(r["seconds"] for r in rows) / len(rows)
        lines.append(f"{category:<9} {correct}/{len(rows)} correct   avg {avg:.0f}s")
    for r in results:
        expected = r["expected"].get("number") or "|".join(r["expected"]["contains_any"])
        tools = ",".join(t.split(":", 1)[1] for t in r.get("tools", []))
        # ``~`` marks a value that matched although it was not the reply's final number.
        matched = r.get("matched")
        got = r["candidate"] if matched in (None, r["candidate"]) else f"{r['candidate']}~{matched}"
        lines.append(
            f"{r['id']} {r['status']:<9} {'ok ' if r['correct'] else 'MISS'} "
            f"got={got!s:<24} want={expected!s:<22} {r['seconds']:>6.1f}s  {tools}"
        )
    total = sum(1 for r in results if r["correct"])
    verified = sum(1 for r in results if r.get("verification") not in (None, "not_performed"))
    lines.insert(0, f"TOTAL {total}/{len(results)} correct; the Agency itself verified {verified}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Non-coding scorecard (real task intake)")
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--tokens", required=True, help="AGENCY_API_TOKENS JSON file")
    parser.add_argument("--out", required=True, help="where to write the JSON results")
    parser.add_argument(
        "--tasks", default=str(Path(__file__).with_name("noncoding_scorecard_tasks.json"))
    )
    parser.add_argument("--only", default="", help="comma list of task ids, e.g. M01,R03")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=420.0, help="seconds per task")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument("--audit-db", default="", help="audit db, to list tool calls per task")
    parser.add_argument("--agent-id", default="", help="pin every task to this registered agent")
    args = parser.parse_args(argv)

    tasks = load_tasks(Path(args.tasks))
    if args.only:
        wanted = {part.strip().casefold() for part in args.only.split(",") if part.strip()}
        tasks = [task for task in tasks if task["id"].casefold() in wanted]
    token, caller_id = pick_token(Path(args.tokens))
    headers = {"Authorization": f"Bearer {token}"}
    run_id = f"{int(time.time()) % 100000:x}{caller_id[:4]}".replace(" ", "")
    audit_db = Path(args.audit_db) if args.audit_db else None

    started = time.perf_counter()
    with (
        httpx.Client(timeout=30.0) as client,
        ThreadPoolExecutor(max_workers=args.concurrency) as pool,
    ):
        results = list(
            pool.map(
                lambda task: run_one(
                    client,
                    args.base,
                    headers,
                    task,
                    f"sc-{run_id}-{task['id'].casefold()}",
                    timeout=args.timeout,
                    poll=args.poll_seconds,
                    agent_id=args.agent_id or None,
                ),
                tasks,
            )
        )
    calls = tool_calls(audit_db, [r["task_id"] for r in results])
    for record in results:
        record["tools"] = calls.get(record["task_id"], [])
    payload = {
        "base": args.base,
        "caller": caller_id,
        "agent_id": args.agent_id or None,
        "seconds": round(time.perf_counter() - started, 1),
        "results": results,
    }
    Path(args.out).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n".join(summary_lines(results)))
    print(f"wrote {args.out} in {payload['seconds']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
