"""Per-identity text files and restricted shell. Never starts a host process."""

import hashlib
import shlex
import stat
from pathlib import Path, PureWindowsPath
from typing import Any

from agency.tools.base import ToolContext, ToolResult, ToolRisk, ToolSpec
from agency.tools.registry import ToolRegistry

_LIMIT = 256 * 1024
_DEFAULT_LINES = 20
_DESCRIPTIONS = {
    "read_file": "Read a UTF-8 file in your own workspace (256 KiB maximum).",
    "write_file": "Create or replace a UTF-8 file in your workspace, creating parent directories (256 KiB maximum).",
    "shell": (
        "Restricted workspace shell (no host programs or pipes). Commands: "
        "pwd, ls [path], find [path], stat path, cat path, head [-n N] path, "
        "tail [-n N] path, wc path, grep pattern [path], mkdir path, touch path, "
        "cp src dst, mv src dst, rm [-r] path, rmdir path, echo text, "
        "echo text > path, echo text >> path. Use / separators."
    ),
}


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


def _read_bounded(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError
    return data.decode("utf-8")


def _write_bounded(root: Path, path: Path, content: str) -> str:
    data = content.encode("utf-8")
    if len(data) > _LIMIT or path.parent == root:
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


def _run_shell(root: Path, agent_id: str, command: str) -> tuple[str | None, str, dict[str, Any]]:
    if len(command) > _LIMIT or any(c in command for c in "\r\n;|&`$<"):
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
            return "\n".join(sorted(p.name for p in folder.iterdir()))[:_LIMIT], "", {}
        case ["find"] | ["find", _]:
            base = _target(root, agent_id, words[1] if len(words) == 2 else ".")
            if not base.exists() and base.parent == root:
                return "", "", {}
            lines = [p.relative_to(ws_root).as_posix() for p in _walk_entries(base)]
            return "\n".join(lines)[:_LIMIT], "", {}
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
            text = _read_bounded(_target(root, agent_id, name))
            return "\n".join(text.splitlines()[:count]), "", {}
        case ["tail", *rest]:
            count, name = _parse_line_slice(rest)
            text = _read_bounded(_target(root, agent_id, name))
            return "\n".join(text.splitlines()[-count:]), "", {}
        case ["wc", name]:
            text = _read_bounded(_target(root, agent_id, name))
            n_lines = len(text.splitlines())
            n_words = len(text.split())
            n_bytes = len(text.encode("utf-8"))
            return f"{n_lines} {n_words} {n_bytes} {name}", "", {}
        case ["grep", pattern] | ["grep", pattern, _]:
            target = _target(root, agent_id, words[2] if len(words) == 3 else ".")
            if not target.exists() and target.parent == root:
                return "", "", {}
            hits: list[str] = []
            for entry in _walk_entries(target):
                if entry.is_file():
                    try:
                        text = _read_bounded(entry)
                    except (OSError, ValueError):
                        continue
                    rel = entry.relative_to(ws_root).as_posix()
                    for idx, line in enumerate(text.splitlines(), 1):
                        if pattern in line:
                            hits.append(f"{rel}:{idx}:{line}")
            return "\n".join(hits)[:_LIMIT], "", {}
        case ["cp", src_name, dst_name]:
            src = _target(root, agent_id, src_name)
            dst = _target(root, agent_id, dst_name)
            if not src.is_file():
                raise ValueError
            return _write_bounded(root, dst, _read_bounded(src)), "", {}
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
            existing = _read_bounded(target) if target.exists() else ""
            return _write_bounded(root, target, existing + " ".join(text) + "\n"), "", {}
        case ["echo", *text, ">", name] if ">" not in text and ">>" not in text:
            return None, "write_file", {"path": name, "content": " ".join(text) + "\n"}
        case ["echo", *text] if ">" not in text and ">>" not in text:
            return " ".join(text), "", {}
        case _:
            raise ValueError


def _execute(root: Path, agent_id: str, tool: str, args: dict[str, Any]) -> str:
    if tool == "shell":
        direct, next_tool, next_args = _run_shell(root, agent_id, args["command"])
        if direct is not None:
            return direct
        tool, args = next_tool, next_args
    path = _target(root, agent_id, args["path"])
    if tool == "read_file":
        return _read_bounded(path)
    return _write_bounded(root, path, args["content"])


class WorkspaceTool:
    def __init__(self, root: Path, name: str, fields: list[str]) -> None:
        self.root = root
        self.spec = ToolSpec(
            name=name,
            description=_DESCRIPTIONS[name],
            parameters={
                "type": "object",
                "properties": {k: {"type": "string"} for k in fields},
                "required": fields,
                "additionalProperties": False,
            },
            risk=ToolRisk.READ_ONLY if name == "read_file" else ToolRisk.MUTATES_STATE,
        )

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = self.spec.name
        try:
            output = _execute(self.root, ctx.agent_id, name, args)
        except (OSError, ValueError, KeyError, TypeError):
            return ToolResult(
                tool=name, ok=False, error="Invalid workspace path, command, file or size"
            )
        return ToolResult(tool=name, ok=True, output=output)


def register_workspace_tools(registry: ToolRegistry, root: Path) -> None:
    registry.register(WorkspaceTool(root, "read_file", ["path"]))
    registry.register(WorkspaceTool(root, "write_file", ["path", "content"]))
    registry.register(WorkspaceTool(root, "shell", ["command"]))
