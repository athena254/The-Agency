"""Deterministic, closed-schema Markdown projection for Agency memory records.

The rendered file carries no checksum: digests live in the export manifest or
the projection metadata table. Imports are untrusted input and are parsed with a
safe YAML loader under a strict, closed field schema.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from yaml.nodes import (  # type: ignore[import-untyped]
    MappingNode,
    Node,
    ScalarNode,
    SequenceNode,
)

from agency.memory.service.models import (
    KINDS,
    SAFE_ID,
    VISIBILITIES,
    MemoryValidationError,
    safe_component,
)

SCHEMA = "agency-memory/v1"
MAX_FILE_BYTES = 512_000
MAX_BODY_CHARS = 100_000
MAX_TITLE_CHARS = 500
MAX_SOURCES = 8
_FIELDS = frozenset(
    {
        "schema",
        "id",
        "workspace_id",
        "revision",
        "kind",
        "visibility",
        "title",
        "updated_at",
        "sources",
    }
)
_ALLOWED_TAGS = frozenset(
    {
        "tag:yaml.org,2002:map",
        "tag:yaml.org,2002:seq",
        "tag:yaml.org,2002:str",
        "tag:yaml.org,2002:int",
    }
)
_PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._/-]*\Z")
_RESERVED = frozenset({"true", "false", "null", "yes", "no", "on", "off", "~"})


class MarkdownConflict(Exception):
    """Destination file changed outside the managed projector."""

    def __init__(self, current_digest: str | None = None) -> None:
        super().__init__("markdown_external_edit")
        self.current_digest = current_digest


class MarkdownInvalid(MemoryValidationError):
    """Frontmatter, encoding or size validation failed."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scalar(value: str) -> str:
    """Render a YAML scalar deterministically without emitting custom tags."""

    if not isinstance(value, str) or len(value) > 256:
        raise MarkdownInvalid("invalid_scalar")
    if _PLAIN.fullmatch(value) and value.lower() not in _RESERVED and value.strip() == value:
        return value
    return "'" + value.replace("'", "''") + "'"


def render_markdown(record: dict[str, Any]) -> str:
    """Render one current revision as deterministic UTF-8/LF Markdown."""

    title = record.get("title")
    body = record.get("body_md")
    if not isinstance(title, str) or not 1 <= len(title) <= MAX_TITLE_CHARS:
        raise MarkdownInvalid("invalid_title")
    if not isinstance(body, str) or not 1 <= len(body) <= MAX_BODY_CHARS:
        raise MarkdownInvalid("invalid_body")
    normalized_body = body.replace("\r\n", "\n").rstrip()
    if not normalized_body:
        raise MarkdownInvalid("invalid_body")
    sources = record.get("source_refs") or []
    if not isinstance(sources, list) or len(sources) > MAX_SOURCES:
        raise MarkdownInvalid("invalid_sources")
    rendered_id = record.get("id", record.get("record_id"))
    lines = [
        "---",
        f"schema: {SCHEMA}",
        f"id: {scalar(str(rendered_id))}",
        f"workspace_id: {scalar(str(record['workspace_id']))}",
        f"revision: {int(record['revision'])}",
        f"kind: {scalar(str(record['kind']))}",
        f"visibility: {scalar(str(record['visibility']))}",
        f"title: {scalar(title)}",
        f"updated_at: '{str(record['updated_at']).replace(chr(39), chr(39) * 2)}'",
    ]
    if sources:
        lines.append("sources:")
        for source in sources:
            if not isinstance(source, dict) or not {"kind", "id"} <= set(source):
                raise MarkdownInvalid("invalid_sources")
            lines.append(f"  - kind: {scalar(str(source['kind']))}")
            lines.append(f"    id: {scalar(str(source['id']))}")
    lines.extend(["---", "", f"# {title}", "", normalized_body, ""])
    return "\n".join(lines)


def _scalar_value(node: Node) -> str:
    if not isinstance(node, ScalarNode) or node.tag not in _ALLOWED_TAGS:
        raise MarkdownInvalid("unsafe_frontmatter")
    value = str(node.value)
    if any(ord(char) < 32 and char not in "\t\n" for char in value):
        raise MarkdownInvalid("unsafe_frontmatter")
    return value


def _mapping(node: Node) -> dict[str, Node]:
    if not isinstance(node, MappingNode) or node.tag != "tag:yaml.org,2002:map":
        raise MarkdownInvalid("unsafe_frontmatter")
    result: dict[str, Node] = {}
    for key_node, value_node in node.value:
        key = _scalar_value(key_node)
        if key in result:
            raise MarkdownInvalid("duplicate_frontmatter_key")
        result[key] = value_node
    return result


def parse_markdown(text: str) -> dict[str, Any]:
    """Parse a generated or exported note under a strict closed schema."""

    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise MarkdownInvalid("markdown_too_large")
    normalized = text.replace("\r\n", "\n")
    if "\r" in normalized or "\x00" in normalized:
        raise MarkdownInvalid("unsafe_encoding")
    lines = normalized.split("\n")
    if not lines or lines[0] != "---":
        raise MarkdownInvalid("missing_frontmatter")
    try:
        close = lines.index("---", 1)
    except ValueError as exc:
        raise MarkdownInvalid("missing_frontmatter") from exc
    frontmatter = "\n".join(lines[1:close])
    body = "\n".join(lines[close + 1 :]).strip("\n")
    try:
        root = yaml.compose(frontmatter, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise MarkdownInvalid("unsafe_yaml") from exc
    if root is None:
        raise MarkdownInvalid("missing_frontmatter")
    fields = _mapping(root)
    # `sources` is optional: a record with no source references renders no
    # sources block, and that projection must still round-trip through import.
    if set(fields) - {"sources"} != _FIELDS - {"sources"}:
        raise MarkdownInvalid("unexpected_frontmatter_field")
    if _scalar_value(fields["schema"]) != SCHEMA:
        raise MarkdownInvalid("unsupported_schema")
    record_id = _scalar_value(fields["id"])
    workspace_id = _scalar_value(fields["workspace_id"])
    if SAFE_ID.fullmatch(record_id) is None or SAFE_ID.fullmatch(workspace_id) is None:
        raise MarkdownInvalid("invalid_identifier")
    revision_node = fields["revision"]
    if not isinstance(revision_node, ScalarNode) or revision_node.tag != "tag:yaml.org,2002:int":
        raise MarkdownInvalid("invalid_revision")
    try:
        revision = int(_scalar_value(revision_node))
    except ValueError as exc:
        raise MarkdownInvalid("invalid_revision") from exc
    if not 1 <= revision <= 1_000_000:
        raise MarkdownInvalid("invalid_revision")
    kind = _scalar_value(fields["kind"])
    visibility = _scalar_value(fields["visibility"])
    if kind not in KINDS or visibility not in VISIBILITIES:
        raise MarkdownInvalid("invalid_kind_or_visibility")
    title = _scalar_value(fields["title"])
    heading = f"# {title}\n\n"
    body = body.removeprefix(heading)
    updated_at = _scalar_value(fields["updated_at"])
    if not 1 <= len(title) <= MAX_TITLE_CHARS or not 1 <= len(updated_at) <= 64:
        raise MarkdownInvalid("invalid_field_length")
    try:
        datetime.fromisoformat(updated_at)
    except ValueError as exc:
        raise MarkdownInvalid("invalid_updated_at") from exc
    sources_node = fields.get("sources")
    if sources_node is None:
        sources: list[dict[str, str]] = []
    elif isinstance(sources_node, ScalarNode) and sources_node.value == "":
        sources = []
    elif isinstance(sources_node, SequenceNode) and sources_node.tag == "tag:yaml.org,2002:seq":
        sources = []
        for item in sources_node.value:
            entry = _mapping(item)
            if set(entry) != {"kind", "id"}:
                raise MarkdownInvalid("invalid_source_ref")
            ref_kind = _scalar_value(entry["kind"])
            ref_id = _scalar_value(entry["id"])
            if not ref_kind or SAFE_ID.fullmatch(ref_id) is None:
                raise MarkdownInvalid("invalid_source_ref")
            sources.append({"kind": ref_kind, "id": ref_id})
        if len(sources) > MAX_SOURCES:
            raise MarkdownInvalid("too_many_sources")
    else:
        raise MarkdownInvalid("invalid_sources")
    if not 1 <= len(body) <= MAX_BODY_CHARS:
        raise MarkdownInvalid("invalid_body")
    return {
        "id": record_id,
        "workspace_id": workspace_id,
        "revision": revision,
        "kind": kind,
        "visibility": visibility,
        "title": title,
        "updated_at": updated_at,
        "source_refs": sources,
        "body_md": body,
    }


def decode_utf8(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MarkdownInvalid("invalid_utf8") from exc


def markdown_path(root: Path, workspace_id: str, record_id: str) -> Path:
    """Build an ID-only path under the managed root, refusing path escapes."""

    base = root.resolve()
    target = (
        base
        / "workspaces"
        / safe_component(workspace_id)
        / "records"
        / (safe_component(record_id) + ".md")
    )
    resolved = target.resolve()
    if not resolved.is_relative_to(base):
        raise MarkdownInvalid("path_escape")
    return target


def read_markdown(path: Path) -> tuple[str, str] | None:
    """Return ``(digest, text)`` for a safe current file, or ``None``."""

    if path.is_symlink() or not path.is_file():
        return None
    data = path.read_bytes()
    if len(data) > MAX_FILE_BYTES:
        raise MarkdownInvalid("markdown_too_large")
    return sha256_bytes(data), decode_utf8(data)


def atomic_write(path: Path, data: bytes, expected_digest: str | None) -> str:
    """Write via a same-filesystem temp file and atomic rename.

    A byte-identical destination is a no-op: that is how a restart between
    rename and acknowledgement reconciles. Any other unexpected digest is an
    external edit and is preserved as a conflict.
    """

    if len(data) > MAX_FILE_BYTES:
        raise MarkdownInvalid("markdown_too_large")
    digest = sha256_bytes(data)
    if path.is_symlink():
        raise MarkdownConflict(None)
    if path.exists():
        existing = path.read_bytes()
        if existing == data:
            return digest
        current = sha256_bytes(existing)
        if expected_digest is None or current != expected_digest:
            raise MarkdownConflict(current)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=str(path.parent), prefix=".tmp-", delete=False
        ) as handle:
            tmp_name = handle.name
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(path))
        tmp_name = ""
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return digest


def unlink_markdown(path: Path) -> bool:
    """Remove a managed file only when it is a regular file inside the root."""

    if path.is_symlink() or not path.is_file():
        return False
    path.unlink()
    return True


__all__ = [
    "MAX_BODY_CHARS",
    "MAX_FILE_BYTES",
    "MAX_SOURCES",
    "SCHEMA",
    "MarkdownConflict",
    "MarkdownInvalid",
    "atomic_write",
    "decode_utf8",
    "markdown_path",
    "parse_markdown",
    "read_markdown",
    "render_markdown",
    "scalar",
    "sha256_bytes",
    "unlink_markdown",
]
