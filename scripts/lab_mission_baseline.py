"""Measure disposable Lattice missions in one process, including SQLite I/O."""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from agency.lab.mission import prepare, resume
from agency.work_queue import WorkQueue


def main() -> None:
    timings: dict[str, list[float]] = {"prepare": [], "resume": [], "retry": []}
    rounds = 5
    for _ in range(rounds):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            start = perf_counter()
            pins = prepare(root)
            ready = perf_counter()
            count = resume(root, pins)
            done = perf_counter()
            retry = resume(root, pins)
            end = perf_counter()
            if (
                count != 13
                or retry != 13
                or len(WorkQueue(root / "queue.db").pending_outbox()) != 1
            ):
                raise RuntimeError("unexpected count or publication count")
            timings["prepare"].append(ready - start)
            timings["resume"].append(done - ready)
            timings["retry"].append(end - done)

    blocked = []
    for missing, approvals, reason in [
        (True, 4, "community decision is open"),
        (False, 2, "validator quorum missing"),
    ]:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pins = prepare(root, missing_input=missing, approvals=approvals)
            try:
                resume(root, pins)
            except ValueError as exc:
                if reason not in str(exc) or (root / "effect.claim").exists():
                    raise
                blocked.append(reason)
            else:
                raise RuntimeError(f"failed to block when {reason}")

    milliseconds = {name: round(1000 * median(values), 2) for name, values in timings.items()}
    print(json.dumps({"rounds": rounds, "median_ms": milliseconds, "blocked": blocked}))


if __name__ == "__main__":
    main()
