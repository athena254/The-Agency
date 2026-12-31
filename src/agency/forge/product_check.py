"""Bounded startup checks for static pages and conventional FastAPI apps."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit


@dataclass(frozen=True)
class ProductCheck:
    gate: str = "SKIP"
    kind: str = ""
    issue: str = ""
    png: bytes = b""
    repairable: bool = False

    @property
    def feedback(self) -> str:
        return self.issue if self.repairable else ""

    def preview(self, candidate: str) -> str:
        if not candidate or not self.png or self.gate != "PASS":
            return ""
        path = Path(candidate).with_suffix(".png")
        try:
            with path.open("xb") as output:
                output.write(self.png)
        except OSError:
            return ""
        return str(path)


def _browser(root: Path, pages: list[str]) -> int:
    from playwright.sync_api import Error, Route, sync_playwright

    errors = []

    def serve(route: Route) -> None:
        url = urlsplit(route.request.url)
        if url.netloc != "forge.invalid" or url.scheme != "https":
            if route.request.resource_type in {"stylesheet", "script"}:
                errors.append("external dependency")
            route.abort()
            return
        relative = unquote(url.path).lstrip("/")
        if "\\" in relative or ":" in relative:
            errors.append("path")
            route.abort()
            return
        path = (root / relative).resolve()
        if (
            not path.is_relative_to(root)
            or not path.is_file()
            or any(part.startswith(".") for part in path.relative_to(root).parts)
            or path.stat().st_size > 8_000_000
        ):
            errors.append("asset")
            route.abort()
            return
        route.fulfill(path=path)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(chromium_sandbox=True)
        try:
            page = browser.new_page(
                service_workers="block", viewport={"width": 1280, "height": 800}
            )
            page.context.route("**/*", serve)
            page.context.route_web_socket("**/*", lambda ws: ws.close())
            page.on("pageerror", lambda _: errors.append("script"))
            page.set_default_timeout(5000)
            image = b""
            for index, name in enumerate(pages):
                url = "https://forge.invalid/" + quote(name)
                try:
                    page.goto(url)
                    page.wait_for_function("""() => document.body &&
                        (document.body.innerText.trim() || document.querySelector('canvas,svg,img'))""")
                    if name == "index.html":
                        image = page.screenshot(timeout=4000)
                except Error:
                    errors.append("render")
                if errors or page.url.split("#")[0] != url:
                    print(index)
                    return 2
            sys.stdout.buffer.write(image)
            return 0
        finally:
            browser.close()


def check_product(root: Path, changed: tuple[str, ...]) -> ProductCheck:
    from agency.forge.runtime_verify import verify_runtime
    from agency.forge.smoke import _free_port
    from agency.forge.test_runner import _prepare_workdir

    html = next((p for p in changed if Path(p).name == "index.html"), None)
    if (
        not html
        and any(p.endswith((".css", ".js", ".html")) for p in changed)
        and (root / "index.html").is_file()
    ):
        html = "index.html"
    api = next(
        (
            p
            for p in ("app.py", "main.py", "server.py")
            if p in changed
            and (root / p).is_file()
            and "FastAPI" in (root / p).read_text(encoding="utf-8", errors="replace")
        ),
        None,
    )
    if not html and not api:
        return ProductCheck()
    kind = "static" if html else "fastapi"
    tmp, copy, error = _prepare_workdir(root)
    try:
        if error:
            return ProductCheck("FAIL", kind, "Could not isolate app files")
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "SYSTEMROOT",
                "PATH",
                "TEMP",
                "TMP",
                "LOCALAPPDATA",
                "USERPROFILE",
                "HOME",
                "PLAYWRIGHT_BROWSERS_PATH",
            }
        }
        if html:
            site = (copy / html).resolve().parent
            if not site.is_relative_to(copy.resolve()):
                return ProductCheck("FAIL", kind, "Invalid site path")
            base = Path(html).parent
            pages = ["index.html"]
            for path in map(Path, changed):
                if path.suffix == ".html" and path.is_relative_to(base) and path != Path(html):
                    relative = path.relative_to(base)
                    if ".." in relative.parts:
                        return ProductCheck("FAIL", kind, "Invalid site path")
                    pages.append(relative.as_posix())
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(site)],
                cwd=tmp,
                input=json.dumps(pages).encode(),
                env=env,
                capture_output=True,
                check=False,
                # Allow a cold Chromium launch and bounded navigation across the site.
                timeout=min(120, 60 + 5 * len(pages)),
            )
            if proc.returncode == 2:
                failed = proc.stdout.strip()
                page = pages[int(failed)] if failed.isdigit() and int(failed) < len(pages) else html
                return ProductCheck(
                    "FAIL",
                    kind,
                    f"{page}: Page did not render, "
                    "a local asset failed, or JavaScript raised an error",
                    repairable=True,
                )
            if proc.returncode or not proc.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
                return ProductCheck(
                    "FAIL", kind, "Browser unavailable. Install the preview extra and Chromium"
                )
            return ProductCheck("PASS", kind, png=proc.stdout)
        assert api is not None
        port = _free_port()
        command = [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "uvicorn",
            f"{Path(api).stem}:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ]
        result = verify_runtime(
            copy,
            command,
            [f"http://127.0.0.1:{port}/openapi.json"],
            timeout_s=8,
            expected_body='"openapi"',
            popen=partial(subprocess.Popen, env=env),
        )
        return ProductCheck(
            result.gate,
            kind,
            "" if result.gate == "PASS" else "FastAPI did not serve /openapi.json",
            repairable=result.gate == "FAIL",
        )
    except (OSError, subprocess.TimeoutExpired):
        return ProductCheck("FAIL", kind, "Runtime probe unavailable or timed out")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(_browser(Path(sys.argv[1]), json.load(sys.stdin.buffer)))
