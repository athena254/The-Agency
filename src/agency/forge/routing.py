"""Job routing: spend the right amount of worker on the right job."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from agency.forge.assignment_policy import ASSIGNABLE_WORKER_ROLES

JobClass = str  # trivial | standard | risky


@dataclass(frozen=True)
class JobRoute:
    job_class: JobClass
    role: str
    model: str
    tool_budget: int
    require_quorum: bool
    gates: tuple[str, ...]


# Apprentice-preferred Forge (owner decision): routes assign the internal
# apprentice first (no route model -- the native forge LLM config
# AGENCY_FORGE_LLM_* is the model source). When the apprentice lane cannot
# work, dispatch fails over to an external striker (see dispatch fallback).
# Risky work is refused to apprentices and blocks at dispatch; no human
# gate runs it.
_ROUTES = {
    "trivial": JobRoute("trivial", "apprentice", "", 12, False, ("inspection", "tests")),
    "standard": JobRoute(
        "standard",
        "apprentice",
        "",
        40,
        False,
        ("inspection", "security", "tests", "review"),
    ),
    "risky": JobRoute(
        "risky",
        "apprentice",
        "",
        60,
        True,
        ("inspection", "security", "tests", "review", "runtime"),
    ),
}

_RISKY = ("security", "auth", "payment", "permission", "migration", "deploy", "secret")
_TRIVIAL = ("docs", "typo", "readme", "rename", "comment", "formatting")
# A public API / code-symbol change is never trivial, even when the prose says
# "rename". Docs-only changes stay trivial.
_PUBLIC_API_HINTS = ("api", "public", "interface", "export", "symbol", "contract")
_CODE_SUFFIXES = (
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".cs",
    ".rb",
    ".php",
    ".c",
    ".h",
    ".cpp",
    ".swift",
)
_DOC_SUFFIXES = (".md", ".rst", ".txt", ".adoc")
_DOC_PARTS = ("docs", "doc", "readme")


def _is_doc_path(path: str) -> bool:
    parts = path.split("/")
    return path.endswith(_DOC_SUFFIXES) or any(p in _DOC_PARTS for p in parts)


def _is_code_path(path: str) -> bool:
    return path.endswith(_CODE_SUFFIXES)


# Worker CLIs whose flag for pinned models is known. A route's model is pinned
# automatically ONLY for these command shapes; every other command must opt in
# with a ``{model}`` placeholder in its template. We never guess a flag for an
# unknown executable — that would be an unsafe change to an arbitrary command.
_MODEL_FLAG_COMMANDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("codex", "exec"), "--model"),
    (("hermes", "chat"), "--model"),
    (("opencode",), "--model"),
)


def route_job(
    title: str,
    task: str = "",
    risk_hint: str = "",
    changed_paths: tuple[str, ...] | list[str] = (),
) -> JobRoute:
    """Classify a job deterministically from its prose and changed paths.

    Protected paths escalate to ``risky``; docs-only changes stay ``trivial``;
    public-API/code-symbol changes are at least ``standard``. Named classes
    supplied through :func:`resolve_route` remain authoritative.
    """
    text = f"{title} {task} {risk_hint}".lower()
    paths = tuple(str(p).replace("\\", "/").lower() for p in changed_paths)
    if any(word in text for word in _RISKY) or any(word in p for p in paths for word in _RISKY):
        return _ROUTES["risky"]
    docs_only = bool(paths) and all(_is_doc_path(p) for p in paths)
    api_or_code = (
        any(hint in text for hint in _PUBLIC_API_HINTS)
        or any(_is_code_path(p) for p in paths)
        or any(hint in p for p in paths for hint in _PUBLIC_API_HINTS if not _is_doc_path(p))
    )
    if docs_only and not api_or_code:
        return _ROUTES["trivial"]
    if api_or_code:
        return _ROUTES["standard"]
    if any(word in text for word in _TRIVIAL):
        return _ROUTES["trivial"]
    return _ROUTES["standard"]


def resolve_route(
    route: str,
    task: str = "",
    changed_paths: tuple[str, ...] | list[str] = (),
    *,
    requested_role: str = "",
) -> JobRoute:
    """Resolve the effective route from an explicit name, then fall back to text.

    An explicit, known route name (``trivial``/``standard``/``risky``) is
    authoritative and ignores prose/paths; anything else is classified from
    the task text and changed paths for callers that only supply prose.

    ``requested_role`` lets a caller explicitly request an assignable worker
    identity (for example an external Striker). The job class, budget and gates
    are preserved; a non-assignable identity (``c02``) is refused here, before
    any work.

    Known disagreement, deliberately not papered over: the ``risky`` route
    names the apprentice lane while the apprentice policy refuses risky work.
    The assignment check is the authority, so such a job is refused there.
    """
    key = str(route or "").strip().lower()
    base = _ROUTES[key] if key in _ROUTES else route_job("", task, changed_paths=changed_paths)
    role = str(requested_role or "").strip().lower()
    if not role:
        return base
    if role not in ASSIGNABLE_WORKER_ROLES:
        raise ValueError(f"requested role {requested_role!r} is not an assignable worker identity")
    return replace(base, role=role)


@dataclass(frozen=True)
class ModelCandidate:
    """One launchable model with the properties a fallback must preserve."""

    model: str
    independence: int = 0
    tool_budget: int = 0
    permissions: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelSelection:
    """Chosen model after availability, or an explicit refusal."""

    model: str = ""
    independence: int = 0
    tool_budget: int = 0
    permissions: tuple[str, ...] = ()
    fallback_used: bool = False
    refused: bool = False
    log: tuple[str, ...] = ()


def select_available_model(
    primary: ModelCandidate,
    fallbacks: Sequence[ModelCandidate],
    *,
    available: Callable[[str], bool],
) -> ModelSelection:
    """Pick an available model without reducing independence or adding privilege.

    The requested model is kept when available. A fallback is accepted only
    when it is at least as independent, no more privileged and no more
    expensive (tool budget) than the primary; every rejection is logged. If
    nothing qualifies the launch is refused - never silently downgraded.
    """
    if not primary.model.strip():
        raise ValueError("primary model must be named")
    log: list[str] = []
    if available(primary.model):
        return ModelSelection(
            model=primary.model,
            independence=primary.independence,
            tool_budget=primary.tool_budget,
            permissions=primary.permissions,
            log=(f"model_available:{primary.model}",),
        )
    log.append(f"model_unavailable:{primary.model}")
    for candidate in fallbacks:
        if candidate.independence < primary.independence:
            log.append(f"fallback_rejected:{candidate.model}:less_independent")
            continue
        if not set(candidate.permissions) <= set(primary.permissions):
            log.append(f"fallback_rejected:{candidate.model}:more_privileged")
            continue
        if candidate.tool_budget > primary.tool_budget:
            log.append(f"fallback_rejected:{candidate.model}:over_budget")
            continue
        if not available(candidate.model):
            log.append(f"fallback_unavailable:{candidate.model}")
            continue
        log.append(f"fallback_selected:{candidate.model}")
        return ModelSelection(
            model=candidate.model,
            independence=candidate.independence,
            tool_budget=candidate.tool_budget,
            permissions=candidate.permissions,
            fallback_used=True,
            log=tuple(log),
        )
    log.append("no_safe_fallback")
    return ModelSelection(refused=True, log=tuple(log))


def apply_route_model(command: list[str], model: str) -> tuple[list[str], str]:
    """Pin ``model`` into a worker command and report how it was applied.

    Precedence:
      1. A ``{model}`` placeholder in any token is substituted in place
         (mechanism ``"placeholder"``).
      2. A known worker command (``codex exec``, ``hermes chat`` or ``opencode``) gets
         ``--model <model>`` appended (mechanism ``"flag"``), unless the
         command already pins a model (``"already-set"``).
      3. Any other command is left untouched (``"unsupported"``), and an empty
         model preserves an existing pin. Unpinned Codex defaults to Luna.

    The input list is never mutated. The mechanism label is safe to record as
    evidence — it describes *how* the model was applied, never a credential.
    """
    out = [str(part) for part in command]
    executable = Path(out[0]).stem.lower() if out else ""
    second = out[1].lower() if len(out) > 1 else ""
    if not model and (executable, second) == ("codex", "exec"):
        from agency.llm.codex_cli import DEFAULT_CODEX_MODEL

        model = DEFAULT_CODEX_MODEL
    if not model:
        return out, "already-set" if pinned_model(out) else "none"
    if any("{model}" in part for part in out):
        return [part.replace("{model}", model) for part in out], "placeholder"
    # Never clobber an explicit model already in the command (e.g. the
    # orchestrator's default ``opencode run ... --model X``).
    if any(part in ("--model", "-m") or part.startswith("--model=") for part in out):
        return out, "already-set"
    if not out:
        return out, "unsupported"
    # ``command[0]`` may already be a PATH-resolved absolute path with a .cmd
    # shim suffix; the stem keeps detection working on Windows and POSIX alike.
    for prefix, flag in _MODEL_FLAG_COMMANDS:
        if len(prefix) == 1 and executable == prefix[0]:
            return [*out, flag, model], "flag"
        if len(prefix) == 2 and executable == prefix[0] and second == prefix[1]:
            return [*out, flag, model], "flag"
    return out, "unsupported"


def pinned_model(command: list[str] | tuple[str, ...]) -> str:
    """Return the exact model token already pinned in *command*, or ``""``.

    Evidence only: it never guesses a model for an unknown executable, never
    returns a placeholder such as ``{model}``, and treats ``-m`` as a model
    flag only for commands known to use one (so ``python -m server`` is not
    reported as a model pin).
    """
    parts = [str(part) for part in command]
    if not parts:
        return ""
    executable = Path(parts[0]).stem.lower()
    second = parts[1].lower() if len(parts) > 1 else ""
    known_model_flag = any(
        (len(prefix) == 1 and executable == prefix[0])
        or (len(prefix) == 2 and executable == prefix[0] and second == prefix[1])
        for prefix, _flag in _MODEL_FLAG_COMMANDS
    )

    def _value(candidate: str) -> str:
        value = candidate.strip()
        if not value or value.startswith(("{", "-")):
            return ""
        return value

    for index, part in enumerate(parts):
        if part.startswith("--model="):
            value = _value(part.split("=", 1)[1])
            if value:
                return value
        if part in ("--model", "-m") and index + 1 < len(parts):
            if part == "-m" and not known_model_flag:
                continue
            value = _value(parts[index + 1])
            if value:
                return value
    return ""
