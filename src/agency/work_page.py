"""Static page delivery for explicit workspace team builds."""

import asyncio
import json
import re
from html.parser import HTMLParser
from pathlib import Path

PAGE_LIMIT = 64000
PAGE_HEADERS = {
    "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "private, no-store",
}


def page_requested(message: str) -> bool:
    return bool(
        re.search(
            r"^\s*(?:please\s+)?(?:build|create|make|generate|implement)\s+(?!(?:a |an )?(?:plan|brief|proposal|review|outline)\b)"
            r"[^.!?\n]{0,120}\b(?:landing[ -]page|website|web[ -]?page|html page|index\.html)\b",
            message,
            re.IGNORECASE,
        )
    )


class _Document(HTMLParser):
    """Check document structure. Browser isolation comes from PAGE_HEADERS."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: set[str] = set()
        self.closed: set[str] = set()
        self.in_body = False
        self.text = False
        self.actions = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {
            "script",
            "iframe",
            "object",
            "embed",
            "base",
            "form",
            "frame",
            "link",
            "foreignobject",
        }:
            raise ValueError("Only static pages are supported")
        for name, raw in attrs:
            value = (raw or "").strip()
            if (
                name.startswith("on")
                or name in {"http-equiv", "srcset", "ping", "action", "formaction", "srcdoc"}
                or (name in {"href", "xlink:href"} and not value.startswith("#"))
                or (name == "src" and not value.startswith("data:image/"))
            ):
                raise ValueError("External or active content")
        if tag in {"summary", "button"} or dict(attrs).get("role") == "button":
            self.actions += 1
        self.tags.add(tag)
        if tag == "body":
            self.in_body = True

    def handle_endtag(self, tag: str) -> None:
        self.closed.add(tag)
        if tag == "body":
            self.in_body = False

    def handle_data(self, data: str) -> None:
        if self.in_body and data.strip():
            self.text = True


def checked_page(raw: str, *, brief: str = "") -> str:
    html = raw.strip()
    if html.startswith("```html") and html.endswith("```"):
        html = html[7:-3].strip()
    if (
        len(html) > PAGE_LIMIT
        or not html.lower().startswith("<!doctype html>")
        or not html.lower().endswith("</html>")
    ):
        raise ValueError("Expected a complete HTML file")
    doc = _Document()
    doc.feed(html)
    doc.close()
    if not doc.text or not {"html", "head", "title", "body", "h1"} <= doc.tags & doc.closed:
        raise ValueError("Incomplete HTML document")
    if (
        re.search(r"\b(?:one|single)(?:\s+[\w-]+){0,3}\s+button\b", brief, re.IGNORECASE)
        and doc.actions != 1
    ):
        raise ValueError("Expected exactly one action control")
    return html


async def browser_check(html: str) -> str | None:
    """Optional local Playwright gate for source deployments with the GUI installed."""
    script = Path(__file__).resolve().parents[2] / "gui" / "check-page.cjs"
    proc = await asyncio.create_subprocess_exec(
        "node",
        str(script),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        payload = json.dumps({"html": html, "headers": PAGE_HEADERS}).encode()
        stdout, _ = await proc.communicate(payload)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise RuntimeError("Page browser check failed")
    result = stdout.decode().strip()
    if result not in {"ok", "horizontal overflow", "missing visible heading"}:
        raise RuntimeError("Invalid browser result")
    return None if result == "ok" else result


def main() -> None:
    """Serve only the selected static page on loopback, never its directory."""
    import argparse

    import uvicorn
    from starlette.applications import Starlette
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from starlette.requests import Request
    from starlette.responses import HTMLResponse
    from starlette.routing import Route

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("page", type=Path)
    parser.add_argument("--port", type=int, default=18847)
    args = parser.parse_args()
    html = checked_page(args.page.read_text(encoding="utf-8-sig"))

    async def preview(request: Request) -> HTMLResponse:
        return HTMLResponse(html, headers=PAGE_HEADERS)

    app = Starlette(routes=[Route("/", preview), Route("/index.html", preview)])
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
