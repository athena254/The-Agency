"""Per-identity text files and restricted shell. Never starts a host process."""

import hashlib
import shlex
import stat
from pathlib import Path, PureWindowsPath
from typing import Any

from agency.tools.base import ToolContext, ToolResult, ToolRisk, ToolSpec
from agency.tools.registry import ToolRegistry

_LIMIT = 64 * 1024
_DESCRIPTIONS = {
    "read_file": "Read a UTF-8 file in your own workspace (64 KiB maximum).",
    "write_file": "Create or replace a UTF-8 file in your workspace, creating parent directories (64 KiB maximum).",
    "shell": "Restricted workspace shell. One command: pwd, ls [path], cat path, mkdir path, echo text, echo text > path. Use / separators. No host programs or pipes.",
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


def _execute(root: Path, agent_id: str, tool: str, args: dict[str, Any]) -> str:
    if tool == "shell":
        command = args["command"]
        if len(command) > _LIMIT or any(c in command for c in "\r\n;|&`$<"):
            raise ValueError
        words = shlex.split(command)
        match words:
            case ["pwd"]:
                return "/"
            case ["ls"] | ["ls", _]:
                folder = _target(root, agent_id, words[1] if len(words) == 2 else ".")
                if not folder.exists() and folder.parent == root:
                    return ""
                return "\n".join(sorted(p.name for p in folder.iterdir()))[:_LIMIT]
            case ["mkdir", name]:
                _target(root, agent_id, name).mkdir(parents=True, exist_ok=True)
                return "created"
            case ["cat", name]:
                tool, args = "read_file", {"path": name}
            case ["echo", *text, ">", name] if ">" not in text:
                tool, args = "write_file", {"path": name, "content": " ".join(text) + "\n"}
            case ["echo", *text] if ">" not in text:
                return " ".join(text)
            case _:
                raise ValueError
    path = _target(root, agent_id, args["path"])
    if tool == "read_file":
        with path.open("rb") as stream:
            data = stream.read(_LIMIT + 1)
        if len(data) > _LIMIT:
            raise ValueError
        return data.decode("utf-8")
    data = args["content"].encode("utf-8")
    if len(data) > _LIMIT or path.parent == root:
        raise ValueError
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return f"wrote {len(data)} bytes"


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
