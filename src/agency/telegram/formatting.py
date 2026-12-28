"""Markdown-to-Telegram-HTML conversion and tag-aware message splitting."""

from __future__ import annotations

import html
import re
from collections.abc import Iterable

_FENCE_RE = re.compile(
    r"(^|\n)(?P<fence>`{3,}|~{3,})(?P<lang>[A-Za-z0-9_+-]*)[ \t]*\n(?P<body>[\s\S]*?)\n(?P=fence)[ \t]*(?=\n|$)"
)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)
_BOLD_STAR_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_BOLD_UNDER_RE = re.compile(r"__(?=\S)(.+?)(?<=\S)__")
_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)")
_STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_ALLOWED_SCHEMES = ("http://", "https://", "tg://")
_OPEN_TAG_RE = re.compile(r"<(/?)(b|i|s|u|code|pre|blockquote|a)(\s[^>]*)?>", re.IGNORECASE)
_SELF_CLOSING_VOID = frozenset()


def _utf16_len(text: str) -> int:
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)


def _is_table_row(line: str) -> bool:
    stripped = line.strip()
    return "|" in stripped and not stripped.startswith(">")


def _parse_table_cells(line: str) -> list[str]:
    stripped = line.strip().removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in stripped.split("|")]


def convert_tables_to_bullets(text: str) -> str:
    """Convert Markdown pipe tables into mobile-friendly bullet lists."""
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        if i + 1 < len(lines) and _is_table_row(lines[i]) and _TABLE_SEP_RE.match(lines[i + 1]):
            headers = _parse_table_cells(lines[i])
            i += 2
            while i < len(lines) and _is_table_row(lines[i]) and lines[i].strip():
                cells = _parse_table_cells(lines[i])
                pairs: list[str] = []
                for idx, cell in enumerate(cells):
                    if not cell:
                        continue
                    header = headers[idx] if idx < len(headers) else f"Col {idx + 1}"
                    if idx == 0:
                        pairs.append(f"**{cell}**")
                    elif header:
                        pairs.append(f"{header}: {cell}")
                    else:
                        pairs.append(cell)
                if pairs:
                    out.append(
                        f"• {pairs[0]}" + (f" — {', '.join(pairs[1:])}" if len(pairs) > 1 else "")
                    )
                i += 1
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def _stash_token(stash: list[str], rendered: str) -> str:
    idx = len(stash)
    stash.append(rendered)
    return f"\x00TG{idx}\x00"


def _restore_stash(text: str, stash: list[str]) -> str:
    for idx, rendered in enumerate(stash):
        text = text.replace(f"\x00TG{idx}\x00", rendered)
    return text


def _convert_blockquotes(text: str) -> str:
    lines = text.split("\n")
    out: list[str] = []
    quote_buf: list[str] = []

    def flush() -> None:
        if quote_buf:
            out.append("<blockquote>" + "\n".join(quote_buf) + "</blockquote>")
            quote_buf.clear()

    for line in lines:
        if line.startswith("&gt;"):
            content = line[4:].removeprefix(" ")
            quote_buf.append(content)
        else:
            flush()
            out.append(line)
    flush()
    return "\n".join(out)


def markdown_to_telegram_html(text: str) -> str:
    """Convert standard/legacy Markdown into safe Telegram HTML."""
    if not text:
        return ""

    stash: list[str] = []

    def stash_fence(match: re.Match[str]) -> str:
        prefix = match.group(1)
        lang = match.group("lang")
        body = html.escape(match.group("body"), quote=False)
        if lang:
            tag = f'<pre><code class="language-{html.escape(lang, quote=True)}">{body}</code></pre>'
        else:
            tag = f"<pre>{body}</pre>"
        return prefix + _stash_token(stash, tag)

    working = _FENCE_RE.sub(stash_fence, text)

    def stash_inline_code(match: re.Match[str]) -> str:
        code = html.escape(match.group(1), quote=False)
        return _stash_token(stash, f"<code>{code}</code>")

    working = _INLINE_CODE_RE.sub(stash_inline_code, working)
    working = convert_tables_to_bullets(working)

    def stash_link(match: re.Match[str]) -> str:
        label = html.escape(match.group(1), quote=False)
        url = match.group(2).strip()
        if not url.lower().startswith(_ALLOWED_SCHEMES):
            return label
        safe_url = html.escape(url, quote=True)
        return _stash_token(stash, f'<a href="{safe_url}">{label}</a>')

    working = _LINK_RE.sub(stash_link, working)

    # Escape remaining HTML characters before introducing Telegram HTML tags.
    working = html.escape(working, quote=False)
    working = _convert_blockquotes(working)

    # Headings -> bold line
    working = _HEADING_RE.sub(lambda m: f"<b>{m.group(1)}</b>", working)
    # Bold, strike, italic
    working = _BOLD_STAR_RE.sub(lambda m: f"<b>{m.group(1)}</b>", working)
    working = _BOLD_UNDER_RE.sub(lambda m: f"<b>{m.group(1)}</b>", working)
    working = _STRIKE_RE.sub(lambda m: f"<s>{m.group(1)}</s>", working)
    working = _ITALIC_STAR_RE.sub(lambda m: f"<i>{m.group(1)}</i>", working)

    return _restore_stash(working, stash)


def _open_tags_at_end(
    chunk: str, initial_stack: Iterable[tuple[str, str]] = ()
) -> list[tuple[str, str]]:
    """Return stack of ``(tag_name, full_open_tag)`` still open at the end of *chunk*."""
    stack: list[tuple[str, str]] = list(initial_stack)
    for match in _OPEN_TAG_RE.finditer(chunk):
        closing = bool(match.group(1))
        name = match.group(2).lower()
        if closing:
            for idx in range(len(stack) - 1, -1, -1):
                if stack[idx][0] == name:
                    del stack[idx:]
                    break
        else:
            stack.append((name, match.group(0)))
    return stack


def _avoid_splitting_tag(text: str, cut: int) -> int:
    """Never cut inside an HTML tag ``<...>`` or entity ``&...;``."""
    last_lt = text.rfind("<", 0, cut)
    last_gt = text.rfind(">", 0, cut)
    if last_lt > last_gt:
        cut = last_lt
    last_amp = text.rfind("&", 0, cut)
    last_semi = text.rfind(";", 0, cut)
    if last_amp > last_semi and (cut - last_amp) <= 10:
        cut = last_amp
    return max(cut, 1)


def split_html_for_delivery(text: str, limit: int) -> list[str]:
    """Split Telegram HTML into chunks <= *limit* UTF-16 units, keeping tags balanced."""
    if limit < 1:
        raise ValueError("limit must be positive")
    if not text:
        return []
    if _utf16_len(text) <= limit:
        return [text]

    parts: list[str] = []
    remaining = text
    carry_open: list[tuple[str, str]] = []
    # Reserve room for closing tags at the end of a chunk.
    reserve = 64 if limit > 128 else 0

    while remaining:
        prefix = "".join(tag for _, tag in carry_open)
        candidate = prefix + remaining
        if _utf16_len(candidate) <= limit:
            parts.append(candidate)
            break

        effective_limit = max(1, limit - reserve)
        units = 0
        cut = 0
        for index, char in enumerate(candidate):
            width = _utf16_len(char)
            if units + width > effective_limit:
                break
            units += width
            cut = index + 1

        for separator in ("\n\n", "\n", " "):
            boundary = candidate.rfind(separator, len(prefix), cut)
            if boundary >= cut // 2 and boundary > len(prefix):
                cut = boundary + len(separator)
                break

        cut = _avoid_splitting_tag(candidate, cut)
        if cut <= len(prefix):
            cut = min(len(candidate), len(prefix) + max(1, effective_limit // 2))
            cut = _avoid_splitting_tag(candidate, cut)

        chunk_body = candidate[:cut]
        still_open = _open_tags_at_end(chunk_body)
        closing_tags = "".join(f"</{name}>" for name, _ in reversed(still_open))
        parts.append(chunk_body + closing_tags)

        consumed = max(0, cut - len(prefix))
        remaining = remaining[consumed:]
        carry_open = still_open

    return parts
