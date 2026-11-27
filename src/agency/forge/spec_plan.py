"""Bounded, read-only reader for ordered task waves in a feature spec.

Pure Python: no shelling out, no dynamic code execution, no dynamic imports.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

MAX_FILE_BYTES = 1_000_000
MAX_WAVES = 20
MAX_TASKS_PER_WAVE = 50
MAX_TASK_CHARS = 200
MAX_FEATURE_CHARS = 64

BoundedTask = Annotated[str, Field(min_length=1, max_length=MAX_TASK_CHARS)]

_WAVE_HEADING = re.compile(r"^#{2,3}\s+Wave\s+(\d+)\s*:\s*(.*?)\s*$")
_FEATURE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


class TaskWave(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    index: int = Field(ge=1)
    title: str
    tasks: list[BoundedTask] = Field(min_length=1, max_length=MAX_TASKS_PER_WAVE)


class PlanBundle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: str
    waves: list[TaskWave] = Field(max_length=MAX_WAVES)
    source: str
    caveats: list[str] = Field(default_factory=list)


class _WaveDraft(NamedTuple):
    number: int
    title: str
    tasks: list[str]


def read_task_waves(repo: Path, feature: str, *, spec_root: str = "specs") -> PlanBundle:
    if not isinstance(feature, str) or _FEATURE_RE.fullmatch(feature) is None:
        raise ValueError(f"invalid feature name: {feature!r}")
    rel = Path(spec_root) / feature / "tasks.md"
    path = Path(repo) / rel
    if not path.is_file():
        raise ValueError(f"tasks file not found: {path}")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ValueError(f"cannot stat tasks file: {path}") from exc
    if size > MAX_FILE_BYTES:
        raise ValueError(f"tasks file exceeds {MAX_FILE_BYTES} bytes: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read tasks file: {path}") from exc

    drafts: list[_WaveDraft] = []
    caveats: list[str] = []
    previous_number: int | None = None
    for line in text.splitlines():
        heading = _WAVE_HEADING.match(line)
        if heading is not None:
            number = int(heading.group(1))
            if previous_number is not None and number <= previous_number:
                raise ValueError(f"wave indices must be strictly increasing: {number}")
            previous_number = number
            drafts.append(_WaveDraft(number=number, title=heading.group(2), tasks=[]))
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(("- ", "* ")):
            if not drafts:
                raise ValueError("task line found before any Wave heading")
            task = stripped[2:].strip()
            if len(task) > MAX_TASK_CHARS:
                raise ValueError(f"task line exceeds {MAX_TASK_CHARS} characters")
            drafts[-1].tasks.append(task)
            continue
        caveats.append(f"skipped non-bullet prose: {stripped[:MAX_TASK_CHARS]}")

    if not drafts:
        raise ValueError(f"no valid Wave headings in {path}")
    for draft in drafts:
        if not draft.tasks:
            raise ValueError(f"wave {draft.number} has zero tasks")

    waves = [TaskWave(index=d.number, title=d.title, tasks=d.tasks) for d in drafts]
    return PlanBundle(feature=feature, waves=waves, source=rel.as_posix(), caveats=caveats)
