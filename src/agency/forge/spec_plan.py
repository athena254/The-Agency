"""Bounded, read-only reader for ordered task waves in a feature spec.

Pure Python: no shelling out, no dynamic code execution, no dynamic imports.

Wave order is *not* graph validation. A separate, optional convention on task
bullets declares the graph explicitly::

    - Build the store [id=T1] [paths=src/store.py] [test=tests/test_store.py] [stop=one item round-trips]
    - Seed it [id=T2] [depends=T1] [paths=src/seed.py] [acceptance=seeded rows] [stop=rows visible]

``id`` names the task, ``depends`` lists prerequisite ids, ``paths`` lists the
files the task may touch, ``test``/``acceptance`` declares the testable
behavior and ``stop`` the bounded stop condition. :func:`read_task_waves`
keeps plain bullets unchanged; only :func:`validate_task_graph` interprets
the tags.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

MAX_FILE_BYTES = 1_000_000
MAX_WAVES = 20
MAX_TASKS_PER_WAVE = 50
MAX_TASK_CHARS = 200

BoundedTask = Annotated[str, Field(min_length=1, max_length=MAX_TASK_CHARS)]

_WAVE_HEADING = re.compile(r"^#{2,3}\s+Wave\s+(\d+)\s*:\s*(.*?)\s*$")
_FEATURE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

MAX_GRAPH_FINDINGS = 100
_GRAPH_TAG_RE = re.compile(r"\[([a-z_]+)=([^\]]*)\]")
_GRAPH_TAGS = frozenset({"id", "depends", "paths", "test", "acceptance", "stop"})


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


class TaskNode(BaseModel):
    """One task bullet with its optional graph declaration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str
    wave: int = Field(ge=1)
    text: str
    depends_on: tuple[BoundedTask, ...] = ()
    paths: tuple[BoundedTask, ...] = ()
    test: str = ""
    stop: str = ""


class TaskGraphReport(BaseModel):
    """Graph validation over a parsed plan; wave order alone never passes it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: str
    nodes: tuple[TaskNode, ...] = ()
    topological_order: tuple[str, ...] = ()
    cycles: tuple[tuple[str, ...], ...] = ()
    missing_prerequisites: tuple[str, ...] = ()
    overlapping_paths: tuple[str, ...] = ()
    serialized_paths: tuple[str, ...] = ()
    untestable: tuple[str, ...] = ()
    duplicate_ids: tuple[str, ...] = ()
    missing_fields: tuple[str, ...] = ()
    findings: tuple[str, ...] = ()


def parse_task_tags(task: str) -> tuple[str, dict[str, str]]:
    """Split ``[key=value]`` graph tags from a task bullet.

    Unknown keys are ignored, the task text keeps everything else, and both
    sides are bounded. Pure: no I/O.
    """
    tags: dict[str, str] = {}
    for match in _GRAPH_TAG_RE.finditer(task):
        key = match.group(1)
        if key in _GRAPH_TAGS:
            tags.setdefault(key, match.group(2).strip()[:MAX_TASK_CHARS])
    text = _GRAPH_TAG_RE.sub("", task).strip()
    return text[:MAX_TASK_CHARS], tags


def _csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _topological(graph: dict[str, list[str]]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Deterministic Kahn order, plus the nodes left over (cycle participants)."""
    indegree = {node: len(deps) for node, deps in graph.items()}
    dependents: dict[str, list[str]] = {node: [] for node in graph}
    for node, deps in graph.items():
        for dep in deps:
            dependents[dep].append(node)
    ready = sorted(node for node, degree in indegree.items() if degree == 0)
    order: list[str] = []
    while ready:
        node = ready.pop(0)
        order.append(node)
        for child in sorted(dependents[node]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
        ready.sort()
    remaining = tuple(sorted(node for node, degree in indegree.items() if degree > 0))
    return tuple(order), remaining


def _normalize_task_path(raw: str) -> str:
    path = raw.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def validate_task_graph(
    bundle: PlanBundle, *, isolation_proof: Sequence[str] = ()
) -> TaskGraphReport:
    """Block cycles, missing prerequisites, shared files and incomplete units.

    This is the graph check, separate from (and never implied by) wave order.
    ``topological_order`` is the deterministic dependency order (cycle
    participants are omitted). Two tasks touching one file are reported as
    serialized across waves too, unless that path is named in
    ``isolation_proof``; no existing coordinator supplies such a proof, so the
    default is to serialize. Every unit must declare an allowed path, a test
    and a stop condition.

    Legacy bullets without tags still validate structurally: they get a stable
    synthetic id and are reported as incomplete until they declare the fields.
    """
    nodes: list[TaskNode] = []
    findings: list[str] = []
    known: dict[str, TaskNode] = {}
    duplicates: list[str] = []
    for wave in bundle.waves:
        for position, task in enumerate(wave.tasks, 1):
            text, tags = parse_task_tags(task)
            task_id = tags.get("id") or f"w{wave.index}-{position}"
            node = TaskNode(
                task_id=task_id,
                wave=wave.index,
                text=text,
                depends_on=_csv(tags.get("depends", "")),
                paths=_csv(tags.get("paths", "")),
                test=(tags.get("test") or tags.get("acceptance") or "")[:MAX_TASK_CHARS],
                stop=tags.get("stop", "")[:MAX_TASK_CHARS],
            )
            if task_id in known:
                if task_id not in duplicates:
                    duplicates.append(task_id)
                findings.append(f"duplicate task id: {task_id}")
            else:
                known[task_id] = node
            nodes.append(node)

    ids = set(known)
    missing = sorted({dep for node in nodes for dep in node.depends_on if dep not in ids})
    findings.extend(f"missing prerequisite: {dep}" for dep in missing)

    graph = {node.task_id: sorted({dep for dep in node.depends_on if dep in ids}) for node in nodes}
    order, cycle_nodes = _topological(graph)
    cycles: tuple[tuple[str, ...], ...] = (cycle_nodes,) if cycle_nodes else ()
    if cycle_nodes:
        findings.append(f"dependency cycle among: {', '.join(cycle_nodes)}")

    overlaps: list[str] = []
    owners: dict[int, dict[str, str]] = {}
    shared: dict[str, list[tuple[int, str]]] = {}
    for node in nodes:
        for raw in node.paths:
            path = _normalize_task_path(raw)
            wave_owners = owners.setdefault(node.wave, {})
            prior = wave_owners.get(path)
            if prior is not None and prior != node.task_id:
                overlaps.append(
                    f"overlapping open changes in wave {node.wave}: "
                    f"{prior} and {node.task_id} both touch {path}"
                )
            else:
                wave_owners[path] = node.task_id
            touched = shared.setdefault(path, [])
            if (node.wave, node.task_id) not in touched:
                touched.append((node.wave, node.task_id))

    proven = {_normalize_task_path(path) for path in isolation_proof}
    serialized: list[str] = []
    for path, touched in sorted(shared.items()):
        if len(touched) < 2 or len({wave for wave, _ in touched}) < 2 or path in proven:
            continue
        labels = [f"{task_id}(w{wave})" for wave, task_id in touched]
        serialized.append(f"{path}: {', '.join(labels)}")
        findings.append(
            f"serialized path (no isolation proof): {path} touched by {', '.join(labels)}"
        )

    missing_fields: list[str] = []
    for node in nodes:
        for field_name, present in (
            ("paths", bool(node.paths)),
            ("test", bool(node.test)),
            ("stop", bool(node.stop)),
        ):
            if not present:
                missing_fields.append(f"{node.task_id}:{field_name}")
                findings.append(f"task {node.task_id} missing required field: {field_name}")

    untestable = tuple(node.task_id for node in nodes if not node.test)
    findings.extend(
        f"untestable task: {task_id} declares no acceptance/test" for task_id in untestable
    )
    findings.extend(overlaps)

    unique = tuple(dict.fromkeys(findings))[:MAX_GRAPH_FINDINGS]
    return TaskGraphReport(
        gate="PASS" if not unique else "FAIL",
        nodes=tuple(nodes),
        topological_order=order,
        cycles=cycles,
        missing_prerequisites=tuple(missing),
        overlapping_paths=tuple(overlaps),
        serialized_paths=tuple(serialized),
        untestable=untestable,
        duplicate_ids=tuple(duplicates),
        missing_fields=tuple(missing_fields),
        findings=unique,
    )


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
