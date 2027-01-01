"""Per-identity text files and restricted shell. Never starts a host process."""

import hashlib
import os
import shlex
import stat
from pathlib import Path, PureWindowsPath
from typing import Any

from agency.tools.base import ToolContext, ToolResult, ToolRisk, ToolSpec
from agency.tools.registry import ToolRegistry

DEFAULT_LIMIT = 1024 * 1024
DEFAULT_QUOTA = 32 * 1024 * 1024
_MIN_LIMIT = 1024
_DEFAULT_LINES = 20


def _resolve_positive_bytes(configured: int | None, env_var: str, default: int) -> int:
    if (
        isinstance(configured, int)
        and not isinstance(configured, bool)
        and configured >= _MIN_LIMIT
    ):
        return configured
    raw_env = os.environ.get(env_var, "").strip()
    if raw_env:
        try:
            parsed = int(raw_env)
            if parsed >= _MIN_LIMIT:
                return parsed
        except ValueError:
            pass
    return default


def resolve_workspace_limit(configured: int | None = None) -> int:
    """Resolve the per-file byte limit from config, env, or default (1024 KiB)."""
    return _resolve_positive_bytes(configured, "AGENCY_WORKSPACE_LIMIT_BYTES", DEFAULT_LIMIT)


def resolve_workspace_quota(configured: int | None = None) -> int:
    """Resolve the total per-agent workspace quota from config, env, or default (32 MiB)."""
    return _resolve_positive_bytes(configured, "AGENCY_WORKSPACE_QUOTA_BYTES", DEFAULT_QUOTA)


def _describe(name: str, limit: int) -> str:
    kib = limit // 1024
    if name == "read_file":
        return (
            f"Read a UTF-8 file in your own workspace ({kib} KiB maximum, "
            f"or pass start_line/end_line to read a slice; optional line_numbers=true)."
        )
    if name == "write_file":
        return (
            f"Create or replace a UTF-8 file in your workspace, creating parent directories "
            f"({kib} KiB maximum)."
        )
    if name == "edit_file":
        return (
            f"Replace exact text in an existing UTF-8 workspace file ({kib} KiB maximum). "
            f"Requires target to match once unless replace_all is true."
        )
    return (
        "Restricted workspace shell (no host programs or pipes). Commands: "
        "pwd, ls [path], find [path], stat path, cat path, head [-n N] path, "
        "tail [-n N] path, wc path, grep [-i] pattern [path], mkdir path, touch path, "
        "cp src dst, mv src dst, rm [-r] path, rmdir path, echo text, "
        "echo text > path, echo text >> path. Use / separators."
    )


def _check_entry(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError
    if not stat.S_ISDIR(info.st_mode) and not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
        raise ValueError


def _target(root: Path, agent_id: str, name: str) -> Path:
    if not agent_id or not name or len(name) > 512 or "\\" in name or ":" in name:
        raise ValueError
    relative = Path(name)
    if relative.anchor or PureWindowsPath(name).anchor:
        raise ValueError
    path = root / hashlib.sha256(agent_id.encode()).hexdigest()
    _check_entry(root)
    _check_entry(path)
    for part in relative.parts:
        if (
            part.endswith((" ", "."))
            or PureWindowsPath(part).is_reserved()
            or any(c in part for c in '<>"|?*')
        ):
            raise ValueError
        path /= part
        _check_entry(path)
    return path


def _read_bounded(path: Path, limit: int = DEFAULT_LIMIT) -> str:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data.decode("utf-8")


def _workspace_bytes(ws_root: Path) -> int:
    if not ws_root.exists():
        return 0
    total = 0
    for entry in _walk_entries(ws_root):
        if entry.is_file():
            total += entry.lstat().st_size
    return total


def _write_bounded(
    root: Path,
    path: Path,
    content: str,
    limit: int = DEFAULT_LIMIT,
    quota: int = DEFAULT_QUOTA,
    ws_root: Path | None = None,
) -> str:
    data = content.encode("utf-8")
    if len(data) > limit or path.parent == root:
        raise ValueError
    if ws_root is not None:
        current_file = path.lstat().st_size if path.exists() else 0
        if _workspace_bytes(ws_root) - current_file + len(data) > quota:
            raise ValueError
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return f"wrote {len(data)} bytes"


def _walk_entries(base: Path) -> list[Path]:
    """Return sorted relative-safe entries under *base*, validating each entry."""
    _check_entry(base)
    results: list[Path] = []
    if base.is_file():
        return [base]
    for entry in sorted(base.iterdir()):
        _check_entry(entry)
        results.append(entry)
        if entry.is_dir():
            results.extend(_walk_entries(entry))
    return results


def _remove_tree(path: Path) -> None:
    """Safely remove a directory tree after validating every entry."""
    _check_entry(path)
    for entry in sorted(path.iterdir()):
        _check_entry(entry)
        if entry.is_dir():
            _remove_tree(entry)
        else:
            entry.unlink()
    path.rmdir()


def _parse_line_slice(args: list[str]) -> tuple[int, str]:
    match args:
        case [name]:
            return _DEFAULT_LINES, name
        case ["-n", raw_n, name]:
            count = int(raw_n)
            if count < 1:
                raise ValueError
            return count, name
        case _:
            raise ValueError


def _run_shell(
    root: Path,
    agent_id: str,
    command: str,
    limit: int = DEFAULT_LIMIT,
    quota: int = DEFAULT_QUOTA,
) -> tuple[str | None, str, dict[str, Any]]:
    if len(command) > limit or any(c in command for c in "\r\n;|&`$<"):
        raise ValueError
    words = shlex.split(command)
    ws_root = root / hashlib.sha256(agent_id.encode()).hexdigest()

    match words:
        case ["pwd"]:
            return "/", "", {}
        case ["ls"] | ["ls", _]:
            folder = _target(root, agent_id, words[1] if len(words) == 2 else ".")
            if not folder.exists() and folder.parent == root:
                return "", "", {}
            return "\n".join(sorted(p.name for p in folder.iterdir()))[:limit], "", {}
        case ["find"] | ["find", _]:
            base = _target(root, agent_id, words[1] if len(words) == 2 else ".")
            if not base.exists() and base.parent == root:
                return "", "", {}
            lines = [p.relative_to(ws_root).as_posix() for p in _walk_entries(base)]
            return "\n".join(lines)[:limit], "", {}
        case ["stat", name]:
            target = _target(root, agent_id, name)
            info = target.lstat()
            kind = "dir" if stat.S_ISDIR(info.st_mode) else "file"
            return f"{kind} {info.st_size} bytes", "", {}
        case ["mkdir", name]:
            _target(root, agent_id, name).mkdir(parents=True, exist_ok=True)
            return "created", "", {}
        case ["touch", name]:
            target = _target(root, agent_id, name)
            if target.parent == root:
                raise ValueError
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch(exist_ok=True)
            return "touched", "", {}
        case ["cat", name]:
            return None, "read_file", {"path": name}
        case ["head", *rest]:
            count, name = _parse_line_slice(rest)
            text = _read_bounded(_target(root, agent_id, name), limit)
            return "\n".join(text.splitlines()[:count]), "", {}
        case ["tail", *rest]:
            count, name = _parse_line_slice(rest)
            text = _read_bounded(_target(root, agent_id, name), limit)
            return "\n".join(text.splitlines()[-count:]), "", {}
        case ["wc", name]:
            text = _read_bounded(_target(root, agent_id, name), limit)
            n_lines = len(text.splitlines())
            n_words = len(text.split())
            n_bytes = len(text.encode("utf-8"))
            return f"{n_lines} {n_words} {n_bytes} {name}", "", {}
        case ["grep", *rest] if rest:
            ignore_case = rest[0] == "-i"
            grep_args = rest[1:] if ignore_case else rest
            if len(grep_args) not in (1, 2):
                raise ValueError
            pattern = grep_args[0]
            target = _target(root, agent_id, grep_args[1] if len(grep_args) == 2 else ".")
            if not target.exists() and target.parent == root:
                return "", "", {}
            needle = pattern.lower() if ignore_case else pattern
            hits: list[str] = []
            for entry in _walk_entries(target):
                if entry.is_file():
                    try:
                        text = _read_bounded(entry, limit)
                    except (OSError, ValueError):
                        continue
                    rel = entry.relative_to(ws_root).as_posix()
                    for idx, line in enumerate(text.splitlines(), 1):
                        haystack = line.lower() if ignore_case else line
                        if needle in haystack:
                            hits.append(f"{rel}:{idx}:{line}")
            return "\n".join(hits)[:limit], "", {}
        case ["cp", src_name, dst_name]:
            src = _target(root, agent_id, src_name)
            dst = _target(root, agent_id, dst_name)
            if not src.is_file():
                raise ValueError
            return (
                _write_bounded(root, dst, _read_bounded(src, limit), limit, quota, ws_root),
                "",
                {},
            )
        case ["mv", src_name, dst_name]:
            src = _target(root, agent_id, src_name)
            dst = _target(root, agent_id, dst_name)
            if src.parent == root or dst.parent == root or not src.exists():
                raise ValueError
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.replace(dst)
            return "moved", "", {}
        case ["rm", name]:
            target = _target(root, agent_id, name)
            if target.parent == root or not target.is_file():
                raise ValueError
            target.unlink()
            return "removed", "", {}
        case ["rm", "-r", name]:
            target = _target(root, agent_id, name)
            if target.parent == root or not target.exists():
                raise ValueError
            if target.is_dir():
                _remove_tree(target)
            else:
                target.unlink()
            return "removed", "", {}
        case ["rmdir", name]:
            target = _target(root, agent_id, name)
            if target.parent == root or not target.is_dir():
                raise ValueError
            target.rmdir()
            return "removed", "", {}
        case ["echo", *text, ">>", name] if ">" not in text and ">>" not in text:
            target = _target(root, agent_id, name)
            existing = _read_bounded(target, limit) if target.exists() else ""
            return (
                _write_bounded(
                    root, target, existing + " ".join(text) + "\n", limit, quota, ws_root
                ),
                "",
                {},
            )
        case ["echo", *text, ">", name] if ">" not in text and ">>" not in text:
            return None, "write_file", {"path": name, "content": " ".join(text) + "\n"}
        case ["echo", *text] if ">" not in text and ">>" not in text:
            return " ".join(text), "", {}
        case _:
            raise ValueError


def _read_lines_bounded(
    path: Path,
    start_line: int | None,
    end_line: int | None,
    limit: int = DEFAULT_LIMIT,
    line_numbers: bool = False,
) -> str:
    if not isinstance(line_numbers, bool):
        raise TypeError
    if start_line is None and end_line is None and not line_numbers:
        return _read_bounded(path, limit)
    for val in (start_line, end_line):
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 1):
            raise ValueError
    start = start_line or 1
    if end_line is not None and end_line < start:
        raise ValueError
    chunks: list[str] = []
    total_bytes = 0
    with path.open("r", encoding="utf-8") as stream:
        for lineno, line in enumerate(stream, 1):
            if end_line is not None and lineno > end_line:
                break
            if lineno >= start:
                out_line = f"{lineno}: {line}" if line_numbers else line
                total_bytes += len(out_line.encode("utf-8"))
                if total_bytes > limit:
                    raise ValueError
                chunks.append(out_line)
    return "".join(chunks)


def _edit_bounded(
    root: Path,
    path: Path,
    target: str,
    replacement: str,
    replace_all: bool = False,
    limit: int = DEFAULT_LIMIT,
    quota: int = DEFAULT_QUOTA,
    ws_root: Path | None = None,
) -> str:
    if not target or isinstance(replace_all, bool) is False:
        raise ValueError
    existing = _read_bounded(path, limit)
    count = existing.count(target)
    if count == 0 or (not replace_all and count != 1):
        raise ValueError
    updated = (
        existing.replace(target, replacement)
        if replace_all
        else existing.replace(target, replacement, 1)
    )
    wrote = _write_bounded(root, path, updated, limit, quota, ws_root)
    return f"edited {count} occurrence(s); {wrote}"


def _execute(
    root: Path,
    agent_id: str,
    tool: str,
    args: dict[str, Any],
    limit: int = DEFAULT_LIMIT,
    quota: int = DEFAULT_QUOTA,
) -> str:
    if tool == "shell":
        direct, next_tool, next_args = _run_shell(root, agent_id, args["command"], limit, quota)
        if direct is not None:
            return direct
        tool, args = next_tool, next_args
    ws_root = root / hashlib.sha256(agent_id.encode()).hexdigest()
    path = _target(root, agent_id, args["path"])
    if tool == "read_file":
        return _read_lines_bounded(
            path,
            args.get("start_line"),
            args.get("end_line"),
            limit,
            args.get("line_numbers", False),
        )
    if tool == "edit_file":
        return _edit_bounded(
            root,
            path,
            args["target"],
            args["replacement"],
            args.get("replace_all", False),
            limit,
            quota,
            ws_root,
        )
    return _write_bounded(root, path, args["content"], limit, quota, ws_root)


class WorkspaceTool:
    def __init__(
        self,
        root: Path,
        name: str,
        fields: list[str],
        limit: int | None = None,
        optional_properties: dict[str, dict[str, str]] | None = None,
        quota: int | None = None,
    ) -> None:
        self.root = root
        self.limit = resolve_workspace_limit(limit)
        self.quota = resolve_workspace_quota(quota)
        properties: dict[str, Any] = {k: {"type": "string"} for k in fields}
        if optional_properties:
            properties.update(optional_properties)
        self.spec = ToolSpec(
            name=name,
            description=_describe(name, self.limit),
            parameters={
                "type": "object",
                "properties": properties,
                "required": fields,
                "additionalProperties": False,
            },
            risk=ToolRisk.READ_ONLY if name == "read_file" else ToolRisk.MUTATES_STATE,
        )

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = self.spec.name
        override = ctx.metadata.get("workspace_limit_bytes")
        limit = resolve_workspace_limit(override) if override is not None else self.limit
        quota_override = ctx.metadata.get("workspace_quota_bytes")
        quota = (
            resolve_workspace_quota(quota_override) if quota_override is not None else self.quota
        )
        try:
            output = _execute(self.root, ctx.agent_id, name, args, limit, quota)
        except (OSError, ValueError, KeyError, TypeError):
            return ToolResult(
                tool=name, ok=False, error="Invalid workspace path, command, file or size"
            )
        return ToolResult(tool=name, ok=True, output=output)


def register_workspace_tools(
    registry: ToolRegistry,
    root: Path,
    limit: int | None = None,
    quota: int | None = None,
) -> None:
    resolved = resolve_workspace_limit(limit)
    resolved_quota = resolve_workspace_quota(quota)
    registry.register(
        WorkspaceTool(
            root,
            "read_file",
            ["path"],
            limit=resolved,
            optional_properties={
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
                "line_numbers": {"type": "boolean"},
            },
            quota=resolved_quota,
        )
    )
    registry.register(
        WorkspaceTool(root, "write_file", ["path", "content"], limit=resolved, quota=resolved_quota)
    )
    registry.register(
        WorkspaceTool(
            root,
            "edit_file",
            ["path", "target", "replacement"],
            limit=resolved,
            optional_properties={"replace_all": {"type": "boolean"}},
            quota=resolved_quota,
        )
    )
    registry.register(
        WorkspaceTool(root, "shell", ["command"], limit=resolved, quota=resolved_quota)
    )
