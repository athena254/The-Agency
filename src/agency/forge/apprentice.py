"""Forge apprentice builder: the factory's own LLM applies bounded edits.

The apprentice is the Agency's task LLM (a factory-issued spawn, not an
external CLI striker). It receives the rendered work order plus
language-specific implementation notes and writes ONE FILE PER CALL (small
generations finish inside the free provider's duration window; one long
multi-file call does not). The files are applied through the existing gated
coding agent
(worktree isolation, protected paths, inspection, security scan, tests).
An independent review round then scores the result. Fail-closed throughout:
an unparsable answer, an LLM error, or a gate failure yields a FAIL report
whose bounded ``failure_detail`` feeds the orchestrator's retry note. No LLM
prose is ever persisted (test-enforced invariant).
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import structlog

from agency.forge.apprentice_policy import DEFAULT_TOOL_BUDGET_CAP, ToolBudgetMeter
from agency.forge.apprentice_policy import tool_budget as _policy_tool_budget
from agency.forge.checkpoints import CheckpointStore, digest_matches
from agency.forge.coding_agent import MAX_EDITS, run_coding_agent
from agency.forge.external_agent import (
    MAX_REPORTED_TOKENS,
    ExternalAgentReport,
    TokenUsage,
    _failure_detail,
)
from agency.forge.inspection import MAX_FILE_BYTES, MAX_FILES, InspectionReport, inspect_changes
from agency.forge.pipeline import CAVEATS as _PIPELINE_CAVEATS
from agency.forge.promotion_ledger import PromotionLedger
from agency.forge.reviewer import ReviewReport, build_hermes_judge, run_review
from agency.forge.security_scan import SecurityReport, scan_changes

logger = structlog.get_logger(__name__)

APPRENTICE_MODEL = "hy4-flash:free"
DEFAULT_TEST_TIMEOUT_S = 240

_BASE_CAVEATS = (
    "apprentice_generated",
    "agent_output_unverified",
    *_PIPELINE_CAVEATS,
    "review_not_run",
)

_OUTPUT_CONTRACT = (
    "\n\nOUTPUT FORMAT (binding): respond with ONLY one JSON object, no prose,"
    ' no code fences:\n{"files": [{"path": "relative/path", "content": "full'
    ' file content"}], "summary": "one line"}\n'
    "Every file is created or overwritten inside the isolated worktree. No"
    " shell commands, no patches, no diffs — full file contents only. At most"
    f" {MAX_EDITS} files; each file under 1 MiB."
)

_FILE_CONTRACT = (
    "\n\nOUTPUT FORMAT (binding): respond with ONLY one JSON object, no prose,"
    ' no code fences:\n{"content": "<the complete file content>"}\n'
    "Full file contents only — no shell commands, no patches, no explanations."
)

# The file plan per language is fixed (the work order and notes already pin
# the layout), so the apprentice generates ONE FILE PER CALL. Small calls
# stay under the free provider's ~90s generation kill-switch; one long
# multi-file call does not. This is also the context-economy doctrine: the
# model never re-carries earlier files.
COMPACT_CONTRACT = (
    "SERVICE CONTRACT (binding):\n"
    "- URL shortener; standard library ONLY; no external dependencies; no network installs.\n"
    "- Read HOST (default 127.0.0.1) and PORT (default 8080) from the environment.\n"
    "- GET / -> 200 with a small JSON status body.\n"
    '- POST /shorten, JSON body {"url": "<absolute http(s) url>"} -> 200 with JSON'
    ' {"short": "<id>", "url": "<original>"}; missing/invalid url -> 400.\n'
    "- GET /<id> -> 302 with Location header to the stored url; unknown id -> 404.\n"
    "- In-memory map storage; short unique id (base62/counter/hash prefix).\n"
)

FILE_PLANS: dict[str, tuple[tuple[str, str], ...]] = {
    "rust": (
        (
            "Cargo.toml",
            (
                'the crate manifest: [package] name = "shorty", version = "0.1.0",'
                ' edition = "2021"; NO [dependencies] section.'
            ),
        ),
        (
            "src/lib.rs",
            (
                "the logic library: `pub struct Shortener` (HashMap<String,String> behind"
                " std::sync::Mutex, AtomicU64 counter), `pub fn new()`, `pub fn shorten(&self,"
                " url: &str) -> String` (counter-based id, validate scheme http/https else"
                " panic-free empty result), `pub fn resolve(&self, id: &str) ->"
                " Option<String>`; end with `#[cfg(test)] mod tests` covering roundtrip +"
                " unknown + distinct ids. Keep it small and simple (KISS)."
            ),
        ),
        (
            "src/main.rs",
            (
                "factory-provided transport shim (see STATIC_FILES): the apprentice owns"
                " the logic and tests in src/lib.rs; the fixed HTTP shell is"
                " infrastructure, not creative work."
            ),
        ),
    ),
    "go": (
        ("go.mod", "the module manifest: module shorty; go 1.22."),
        (
            "shorty.go",
            (
                "package main. The whole service logic: `func NewMux() *http.ServeMux`"
                " registering GET / -> 200 JSON status, POST /shorten -> 200 JSON"
                ' {"short":"<id>"} (400 on missing/invalid url; reject urls containing'
                " control chars), GET /<id> -> http.Redirect 302 to the stored url (404"
                " unknown). In-memory map + counter id in a struct with a sync.Mutex."
                " Do NOT declare func main() — main.go is factory-provided and declares"
                " it already. Keep it small (KISS)."
            ),
        ),
        (
            "main_test.go",
            (
                "tests via net/http/httptest against NewMux(): shorten 200+id, resolve 302"
                " Location, unknown 404, invalid 400. NO subprocesses."
            ),
        ),
        (
            "main.go",
            (
                "factory-provided server shim (see STATIC_FILES): main() reads HOST/PORT"
                " and serves NewMux()."
            ),
        ),
    ),
    "python": (
        (
            "app.py",
            (
                "the service logic. Expose `def make_store() -> dict`,"
                " `def handle_shorten(store, body_bytes: bytes) -> tuple[int, dict]`"
                " (200 with {'short': id} for a valid http(s) url in the JSON body;"
                " 400 otherwise), `def handle_resolve(store, short_id: str) ->"
                " tuple[int, dict, dict]` ((302, {'Location': url}, {}) or"
                " (404, {}, {'error': ...})), and `def make_handler(store)` returning a"
                " http.server.BaseHTTPRequestHandler subclass that uses those functions."
                " Keep it small (KISS)."
            ),
        ),
        (
            "test_app.py",
            (
                "pytest tests importing app and exercising handle_shorten/handle_resolve"
                " directly on make_store() (shorten 200+id, resolve 302 Location, unknown"
                " 404, invalid 400). NO subprocesses, NO real sockets."
            ),
        ),
        (
            "server.py",
            (
                "factory-provided server shim (see STATIC_FILES): imports app.make_handler,"
                " serves on HOST/PORT."
            ),
        ),
    ),
    "node": (
        (
            "package.json",
            (
                'the manifest: {"name": "shorty", "type": "module", "scripts": {"test":'
                ' "node --test test/app.test.ts"}}. No dependencies.'
            ),
        ),
        (
            "src/app.ts",
            (
                "the service logic. Export `export function shorten(url: string): string`"
                " (returns a short id; throws/returns empty on invalid), `export function"
                " resolve(id: string): string | null`, and `export function createHandler():"
                " (req: import('node:http').IncomingMessage, res: import('node:http').ServerResponse)"
                " => void` implementing the routes. Erasable TypeScript only (no"
                " enums/namespaces). Keep it small."
            ),
        ),
        (
            "test/app.test.ts",
            (
                "node:test tests importing src/app.ts: shorten returns an id,"
                " resolve returns the url / null for unknown, invalid input handled. NO"
                " subprocesses, NO real sockets."
            ),
        ),
        (
            "src/server.ts",
            (
                "factory-provided server shim (see STATIC_FILES): imports createHandler,"
                " serves on HOST/PORT."
            ),
        ),
    ),
}

_FILE_RETRY_DELAY_S = 30.0

# Factory-provided files: fixed infrastructure the apprentice does not
# regenerate (a reasoning model burns its whole duration window reasoning
# about raw HTTP parsing). Everything meaningful — the logic and the tests —
# stays apprentice-owned.
STATIC_FILES: dict[tuple[str, str], str] = {
    ("rust", "src/main.rs"): r"""use shorty::Shortener;
use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::{Arc, Mutex};

fn respond(stream: &mut std::net::TcpStream, status_line: &str, body: &str, extra: &str) {
    let resp = format!(
        "HTTP/1.1 {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\n{}Connection: close\r\n\r\n{}",
        status_line,
        body.len(),
        extra,
        body
    );
    let _ = stream.write_all(resp.as_bytes());
}

fn extract_json_string_field(body: &str, field: &str) -> Option<String> {
    // Parse only the JSON body (never the request head) and match the key
    // followed by a colon, so a "url" mentioned inside another string or a
    // header line cannot hijack the value.
    let key = format!("\"{}\"", field);
    let mut search_from = 0usize;
    while let Some(pos) = body[search_from..].find(&key) {
        let abs = search_from + pos;
        let after_key = &body[abs + key.len()..];
        if let Some(rest) = after_key.trim_start().strip_prefix(':') {
            if let Some(value) = rest.trim_start().strip_prefix('"') {
                let mut out = String::new();
                let mut chars = value.chars();
                while let Some(c) = chars.next() {
                    match c {
                        '"' => return Some(out),
                        '\\' => match chars.next() {
                            Some('n') => out.push('\n'),
                            Some('r') => out.push('\r'),
                            Some('t') => out.push('\t'),
                            Some('"') => out.push('"'),
                            Some('\\') => out.push('\\'),
                            Some('/') => out.push('/'),
                            Some('u') => {
                                let hex: String = chars.by_ref().take(4).collect();
                                if let Ok(cp) = u32::from_str_radix(&hex, 16) {
                                    if let Some(ch) = char::from_u32(cp) {
                                        out.push(ch);
                                    }
                                }
                            }
                            _ => {}
                        },
                        other => out.push(other),
                    }
                }
                return None;
            }
        }
        search_from = abs + key.len();
    }
    None
}

fn read_request(stream: &mut std::net::TcpStream) -> Option<String> {
    let mut buf: Vec<u8> = Vec::new();
    let mut chunk = [0u8; 4096];
    loop {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => buf.extend_from_slice(&chunk[..n]),
            Err(_) => return None,
        }
        if buf.len() > 512 * 1024 {
            return None;
        }
        let text = String::from_utf8_lossy(&buf).to_string();
        if let Some(idx) = text.find("\r\n\r\n") {
            let headers = &text[..idx];
            let content_length: usize = headers
                .lines()
                .find_map(|line| {
                    let mut it = line.split(':');
                    let name = it.next()?.trim();
                    if name.eq_ignore_ascii_case("content-length") {
                        it.next()?.trim().parse().ok()
                    } else {
                        None
                    }
                })
                .unwrap_or(0)
                .min(1024 * 1024);
            let body_start = idx + 4;
            while buf.len() < body_start + content_length {
                match stream.read(&mut chunk) {
                    Ok(0) => break,
                    Ok(m) => buf.extend_from_slice(&chunk[..m]),
                    Err(_) => break,
                }
            }
            break;
        }
    }
    Some(String::from_utf8_lossy(&buf).to_string())
}

fn main() {
    let host = std::env::var("HOST").unwrap_or_else(|_| "127.0.0.1".into());
    let port: u16 = std::env::var("PORT").ok().and_then(|p| p.parse().ok()).unwrap_or(8080);
    let shortener = Arc::new(Mutex::new(Shortener::new()));
    let listener = TcpListener::bind((host.as_str(), port)).expect("bind failed");
    for stream in listener.incoming() {
        let mut stream = match stream { Ok(s) => s, Err(_) => continue };
        let req = read_request(&mut stream).unwrap_or_default();
        let (head, body) = req.split_once("\r\n\r\n").unwrap_or((req.as_str(), ""));
        let mut parts = head.split_whitespace();
        let method = parts.next().unwrap_or("").to_string();
        let path = parts.next().unwrap_or("/").to_string();
        if method == "GET" && (path == "/" || path.is_empty()) {
            respond(&mut stream, "200 OK", "{\"status\":\"ok\",\"service\":\"shorty\"}", "");
        } else if method == "POST" && path == "/shorten" {
            let url = extract_json_string_field(body, "url").unwrap_or_default();
            let id = if url.is_empty()
                || !(url.starts_with("http://") || url.starts_with("https://"))
                || url.contains('\r')
                || url.contains('\n')
            {
                String::new()
            } else {
                shortener.lock().unwrap().shorten(&url)
            };
            if id.is_empty() {
                respond(&mut stream, "400 Bad Request", "{\"error\":\"invalid url\"}", "");
            } else {
                respond(&mut stream, "200 OK", &format!("{{\"short\":\"{}\"}}", id), "");
            }
        } else if method == "GET" && path.len() > 1 {
            let id = path.get(1..).unwrap_or("").to_string();
            if id.is_empty() {
                respond(&mut stream, "404 Not Found", "{\"error\":\"not found\"}", "");
            } else {
                let resolved = {
                    let guard = shortener.lock().unwrap();
                    guard.resolve(&id)
                };
                match resolved {
                    Some(url) => respond(&mut stream, "302 Found", "", &format!("Location: {}\r\n", url)),
                    None => respond(&mut stream, "404 Not Found", "{\"error\":\"not found\"}", ""),
                }
            }
        } else {
            respond(&mut stream, "404 Not Found", "{\"error\":\"not found\"}", "");
        }
    }
}
""",
    ("go", "main.go"): r"""package main

import (
	"log"
	"net/http"
	"os"
)

func getenv(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

func main() {
	host := getenv("HOST", "127.0.0.1")
	port := getenv("PORT", "8080")
	addr := host + ":" + port
	log.Printf("shorty listening on %s", addr)
	if err := http.ListenAndServe(addr, NewMux()); err != nil {
		log.Fatal(err)
	}
}
""",
    (
        "python",
        "server.py",
    ): r'''"""Factory-provided server shim: serve the apprentice-built handler."""

import os
from http.server import HTTPServer

from app import make_handler


def main() -> None:
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8080"))
    server = HTTPServer((host, port), make_handler({}))
    server.serve_forever()


if __name__ == "__main__":
    main()
''',
    ("node", "src/server.ts"): r"""import { createServer } from "node:http";
import { createHandler } from "./app.ts";

const host = process.env.HOST ?? "127.0.0.1";
const port = Number(process.env.PORT ?? "8080");

createServer(createHandler()).listen(port, host, () => {
  console.log(`shorty listening on ${host}:${port}`);
});
""",
}


def detect_apprentice_language(root: str | Path) -> str:
    """Language key for implementation notes, from repo-root manifests."""
    base = Path(root)
    if (base / "Cargo.toml").is_file():
        return "rust"
    if (base / "go.mod").is_file():
        return "go"
    if (base / "package.json").is_file():
        return "node"
    return "python"


def build_apprentice_llm() -> Any | None:
    """The task LLM drives the apprentice; echo/offline means not configured."""
    try:
        from agency.forge.model_config import load_forge_config
        from agency.llm.adapter import LLMAdapter
        from agency.llm.config import ProviderKind

        config = load_forge_config()
        if config.provider is ProviderKind.ECHO:
            return None
        return LLMAdapter(config=config)
    except Exception:  # noqa: BLE001
        logger.warning("forge.apprentice_llm_unavailable")
        return None


def _budget_meter(requested: int) -> ToolBudgetMeter:
    """Meter for one run: the policy cap applied to the requested budget.

    One metered unit is one LLM generation call — the apprentice loop's tool
    invocation (policy: "at most N tool calls"). 0 means unset and falls back
    to the default cap, mirroring the external runner's convention.
    """
    return ToolBudgetMeter(_policy_tool_budget("apprentice", requested or DEFAULT_TOOL_BUDGET_CAP))


def _budget_detail(meter: ToolBudgetMeter) -> str:
    return (
        "tool_budget_exceeded: apprentice tool call refused before exceeding "
        f"budget (used={meter.used}, limit={meter.limit})"
    )


class _UsageMeter:
    """Accumulates only the usage the LLM actually reported.

    Absent usage stays ``None`` on the report - never an invented zero. Bools,
    negatives and out-of-range numbers are not counts and are ignored; cost is
    carried only when a price was reported alongside a token count.
    """

    def __init__(self) -> None:
        self._prompt = 0
        self._completion = 0
        self._cost = 0.0
        self._cost_reported = False
        self._tokens_reported = False

    @staticmethod
    def _count(value: object) -> int | None:
        if type(value) is int and 0 <= value <= MAX_REPORTED_TOKENS:
            return value
        return None

    def record(self, usage: object) -> None:
        """Sink for one call's reported usage; malformed payloads are ignored."""
        if not isinstance(usage, dict):
            return
        prompt = self._count(usage.get("prompt_tokens"))
        if prompt is not None:
            self._prompt += prompt
            self._tokens_reported = True
        completion = self._count(usage.get("completion_tokens"))
        if completion is not None:
            self._completion += completion
            self._tokens_reported = True
        cost = usage.get("cost_usd")
        if type(cost) is int or type(cost) is float:
            price = float(cost)
            if math.isfinite(price) and price >= 0:
                self._cost += price
                self._cost_reported = True

    def usage(self) -> TokenUsage | None:
        if not self._tokens_reported:
            return None
        return TokenUsage(
            prompt_tokens=self._prompt,
            completion_tokens=self._completion,
            cost_usd=self._cost if self._cost_reported else None,
        )


def _accepts_usage_sink(llm: Any) -> bool:
    """Whether this LLM's ``generate`` declares the ``usage_sink`` keyword."""
    try:
        parameters = inspect.signature(llm.generate).parameters
    except (TypeError, ValueError):
        return False
    return "usage_sink" in parameters


def _generate(llm: Any, prompt: str, *, usage_sink: Callable[[object], None] | None = None) -> str:
    """Bridge the async LLM adapter from sync code (reviewer's pattern)."""

    async def _call() -> str:
        if usage_sink is not None and _accepts_usage_sink(llm):
            reply: str = await llm.generate(prompt, usage_sink=usage_sink)
            return reply
        result: str = await llm.generate(prompt)
        return result

    reply: str
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        reply = asyncio.run(_call())
    else:
        with ThreadPoolExecutor(max_workers=1) as executor:
            reply = executor.submit(lambda: asyncio.run(_call())).result()
    return reply


# SG-2: reasoning prose around the JSON answer (live test_app.py shape) used
# to sink the whole parse — the old first-"{" to last-"}" slice only parses
# when the answer is exactly one JSON object. The scan below tries each "{"
# candidate with raw_decode (bounded) and callers keep the expected shape.
_MAX_JSON_CANDIDATES = 64


def _scan_json_objects(response: str) -> Iterator[dict[str, Any]]:
    """Yield each JSON object parseable at a "{" candidate, prose aside.

    Every "{" position is tried (bounded by ``_MAX_JSON_CANDIDATES``) until
    the text runs out; callers validate the expected shape per candidate and
    stop at the first fit, so brace-laden prose or a wrong-shape object
    before the real payload no longer fails the answer closed.
    """
    text = (response or "").strip()
    if text.startswith("```"):
        first_newline = text.find("\n")
        if first_newline != -1:
            text = text[first_newline + 1 :]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    decoder = json.JSONDecoder()
    attempts = 0
    index = 0
    while attempts < _MAX_JSON_CANDIDATES:
        start = text.find("{", index)
        if start == -1:
            return
        attempts += 1
        try:
            value, _end = decoder.raw_decode(text[start:])
        except ValueError:
            index = start + 1
            continue
        if isinstance(value, dict):
            yield value
        index = start + 1


def _parse_files(response: str) -> list[tuple[str, str]] | None:
    """Extract the bounded file list from the apprentice's JSON answer.

    Per-item shape validation stays fail-closed, but one malformed item no
    longer sinks the valid ones (SG-2 salvage); None only when no candidate
    yields at least one valid file.
    """
    for data in _scan_json_objects(response):
        raw_files = data.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            continue
        files: list[tuple[str, str]] = []
        for item in raw_files[:MAX_FILES]:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path", "")).strip().replace("\\", "/")
            content = item.get("content")
            if not path or not isinstance(content, str) or not content.strip():
                continue
            files.append((path, content))
        if files:
            return files
    return None


def _parse_content(response: str) -> str | None:
    """Extract one file's content from the per-file JSON contract."""
    for data in _scan_json_objects(response):
        content = data.get("content")
        if isinstance(content, str) and content.strip():
            return content
    return None


def _parse_edits(response: str) -> list[dict[str, str]] | None:
    """Extract bounded edits from the apprentice's JSON answer (edit lane).

    Unlike the files list, an edit candidate stays all-or-nothing: any
    malformed item rejects that candidate (the scan then tries the next).
    """
    for data in _scan_json_objects(response):
        raw = data.get("edits")
        if not isinstance(raw, list) or not raw:
            continue
        edits: list[dict[str, str]] = []
        valid = True
        for item in raw[:MAX_EDITS]:
            if not isinstance(item, dict):
                valid = False
                break
            op = str(item.get("op") or "").strip()
            path = str(item.get("path") or "").strip().replace("\\", "/")
            if not path:
                valid = False
                break
            if op == "write_file":
                content = item.get("content")
                if not isinstance(content, str):
                    valid = False
                    break
                edits.append({"op": "write_file", "path": path, "content": content})
            elif op == "patch":
                old = item.get("old_string")
                new = item.get("new_string")
                if not isinstance(old, str) or not isinstance(new, str) or not old:
                    valid = False
                    break
                edits.append({"op": "patch", "path": path, "old_string": old, "new_string": new})
            else:
                valid = False
                break
        if valid and edits:
            return edits
    return None


def _empty_reports(root: Path) -> tuple[Any, Any]:
    return inspect_changes(root, []), scan_changes(root, [])


def _checkpoint_binding(store: Any, job_id: str, contract_sha256: str) -> bool:
    """Checkpoints exist only bound to a job AND an approved contract."""
    return (
        store is not None
        and bool(str(job_id or "").strip())
        and bool(str(contract_sha256 or "").strip())
    )


def _replay_checkpoint(
    store: CheckpointStore | None, job_id: str, contract_sha256: str, step_key: str
) -> str | None:
    """Verified, digest-valid checkpoint content for one step, else None.

    A digest mismatch or unverified row is refused (logged) and the caller
    regenerates the step — replay never trusts stored bytes blindly.
    """
    if not _checkpoint_binding(store, job_id, contract_sha256):
        return None
    assert store is not None
    checkpoint = store.load(job_id, contract_sha256, step_key)
    if checkpoint is None:
        return None
    if not checkpoint.verified or not digest_matches(checkpoint):
        logger.warning(
            "forge.apprentice_checkpoint_refused",
            file=step_key,
            verified=checkpoint.verified,
            digest_ok=digest_matches(checkpoint),
        )
        return None
    if len(checkpoint.content.encode("utf-8")) > MAX_FILE_BYTES:
        logger.warning("forge.apprentice_checkpoint_oversized", file=step_key)
        return None
    return checkpoint.content


def _record_checkpoint(
    store: CheckpointStore | None,
    *,
    job_id: str,
    contract_sha256: str,
    step_key: str,
    content: str,
    attempt_no: int,
    lease_gen: int,
) -> None:
    """Record a completed substep; recording never fails the build itself."""
    if not _checkpoint_binding(store, job_id, contract_sha256):
        return
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        return
    assert store is not None
    try:
        store.record(
            job_id=job_id,
            contract_sha256=contract_sha256,
            step_key=step_key,
            content=content,
            attempt_no=attempt_no,
            lease_gen=lease_gen,
            verified=True,
        )
    except Exception as exc:  # noqa: BLE001 - checkpointing is best-effort
        logger.warning(
            "forge.apprentice_checkpoint_record_failed",
            file=step_key,
            error_class=type(exc).__name__,
        )


def run_apprentice(
    repo_root: str | Path,
    command: str | list[str],
    task: str,
    *,
    branch: str | None = None,
    worktree_root: str | Path | None = None,
    base_ref: str = "HEAD",
    run_tests_flag: bool = False,
    test_paths: list[str] | None = None,
    test_timeout_s: int = DEFAULT_TEST_TIMEOUT_S,
    run_review_flag: bool = True,
    llm: Any = None,
    language: str = "",
    acceptance: tuple[str, ...] | list[str] = (),
    checkpoint_store: CheckpointStore | None = None,
    job_id: str = "",
    contract_sha256: str = "",
    attempt_no: int = 0,
    lease_gen: int = 0,
    tool_budget: int = DEFAULT_TOOL_BUDGET_CAP,
    **kwargs: Any,
) -> ExternalAgentReport:
    """One apprentice build: LLM files -> gated coding agent -> LLM review.

    Signature-compatible with the external-agent runner so BlacksmithOps can
    dispatch apprentices exactly like strikers; ``command`` is accepted but
    ignored (the apprentice is in-process). ``tool_budget`` meters LLM
    generation calls: the call that would exceed the (policy-capped) budget
    is refused before it is made and the run fails honestly.
    """
    del command  # in-process builder; the CLI command does not apply
    real_repo = Path(repo_root)
    report_id = str(uuid4())
    created_at = datetime.now(UTC)
    model_name = ""
    provider_name = ""
    meter = _budget_meter(tool_budget)
    usage = _UsageMeter()

    def _fail(detail: str, *, review: ReviewReport | None = None) -> ExternalAgentReport:
        inspection, security = _empty_reports(real_repo)
        caveats = list(_BASE_CAVEATS)
        if review is not None:
            caveats = [c for c in caveats if c != "review_not_run"]
        caveats.append(f"tool_budget_used={meter.used}")
        return ExternalAgentReport(
            report_id=report_id,
            created_at=created_at,
            worktree_path=str(real_repo),
            branch=str(branch or "forge-apprentice"),
            command=("apprentice", model_name) if model_name else ("apprentice",),
            role="apprentice",
            model=model_name,
            model_applied=model_name,
            model_mechanism="native-config" if model_name else "unknown",
            worker_provider=provider_name,
            task=task,
            exit_code=1,
            changed_paths=(),
            failure_detail=detail[:500],
            token_usage=usage.usage(),
            effective_tool_budget=meter.limit,
            inspection=inspection,
            security=security,
            review=review,
            gate="FAIL",
            caveats=tuple(caveats),
        )

    llm = llm if llm is not None else build_apprentice_llm()
    if llm is None:
        return _fail("no apprentice LLM configured; run refused (fail closed)")
    model_name = str(getattr(llm, "model", "") or "")[:160]
    provider_name = str(getattr(llm, "provider", "") or "")[:80]

    # Empty target repos cannot reveal their language: the job carries it.
    lang = (language or "").strip().lower()
    if lang == "typescript":
        lang = "node"
    if lang not in FILE_PLANS:
        lang = detect_apprentice_language(real_repo)
    plan = FILE_PLANS[lang]
    for path, _ in plan:
        existing = real_repo / path
        if existing.exists() or existing.is_symlink():
            return _fail(f"scaffolding would overwrite existing file: {path}")

    goal = task.strip()[:1600]
    criteria = "\n".join(f"- {item[:240]}" for item in acceptance[:8])

    # One file per call keeps the provider request bounded and the scaffold coherent.
    files: list[tuple[str, str]] = []
    for path, purpose in plan:
        static_content = STATIC_FILES.get((lang, path))
        if static_content is not None:
            files.append((path, static_content))
            logger.info("forge.apprentice_static_file", file=path)
            continue
        # FM-1 replay: a verified checkpoint for this exact (job, contract,
        # file) skips the LLM call; its content still goes through the same
        # gated run_coding_agent batch below in this attempt.
        replayed = _replay_checkpoint(checkpoint_store, job_id, contract_sha256, path)
        if replayed is not None:
            files.append((path, replayed))
            logger.info("forge.apprentice_checkpoint_replayed", file=path)
            continue
        prompt = (
            f"{COMPACT_CONTRACT}\nApproved scaffold goal: {goal}\n"
            f"Acceptance criteria:\n{criteria or 'Use the scaffold contract above.'}\n"
            f"NOW WRITE exactly one file: {path} — {purpose}.{_FILE_CONTRACT}"
        )
        response: str | None = None
        last_error: str | None = None
        for attempt in range(2):
            if not meter.acquire():
                return _fail(f"{path}: {_budget_detail(meter)}")
            try:
                response = _generate(llm, prompt, usage_sink=usage.record)
                last_error = None
            except Exception as exc:  # noqa: BLE001 - provider bursts fail honestly
                last_error = f"LLM call failed: {type(exc).__name__}"
                logger.warning(
                    "forge.apprentice_file_call_failed", file=path, error_class=type(exc).__name__
                )
            if response is not None and _parse_content(response) is not None:
                break
            if attempt == 0:
                import time as _time

                _time.sleep(_FILE_RETRY_DELAY_S)
        if last_error is not None and response is None:
            return _fail(f"{path}: {last_error}")
        content = _parse_content(response or "")
        if content is None:
            return _fail(f"{path}: apprentice returned unparsable output (file contract)")
        files.append((path, content))
        # The substep's immediate check (parsed per-file contract, bounded)
        # passed: checkpoint now so a later file's failure cannot lose it.
        _record_checkpoint(
            checkpoint_store,
            job_id=job_id,
            contract_sha256=contract_sha256,
            step_key=path,
            content=content,
            attempt_no=attempt_no,
            lease_gen=lease_gen,
        )
        logger.info("forge.apprentice_file_generated", file=path, chars=len(content))

    # run_coding_agent enforces worktree isolation, protected paths, size caps
    # and per-file limits; write_file creates-or-overwrites inside the worktree.
    edits: list[tuple[str, str, str]] = [("write_file", path, content) for path, content in files]
    try:
        coding = run_coding_agent(
            real_repo,
            edits,
            branch=branch or "forge-apprentice",
            worktree_root=worktree_root,
            base_ref=base_ref,
            run_tests_flag=run_tests_flag,
            test_paths=list(test_paths or []),
            test_timeout_s=test_timeout_s,
        )
    except ValueError as exc:  # protected path / invalid input: honest build failure
        return _fail(f"apprentice build refused: {exc}")
    applied_paths = tuple(path for path, _content in files)

    if coding.gate != "PASS":
        tests_state = "not_run" if coding.tests is None else coding.tests.gate
        detail = (
            "apprentice build failed:"
            f" inspection={coding.inspection.gate}"
            f" security={coding.security.gate}"
            f" tests={tests_state}"
            f" edits_applied={coding.edits_applied}"
            f" | {coding.note}"
        )
        if coding.tests is not None and coding.tests.gate != "PASS":
            tail = _failure_detail(coding.tests.stdout, coding.tests.stderr, limit=400)
            if tail:
                detail = f"{detail} | test output tail: {tail}"
        inspection, security = _empty_reports(real_repo)
        return ExternalAgentReport(
            report_id=report_id,
            created_at=created_at,
            worktree_path=coding.worktree_path,
            branch=coding.branch,
            command=("apprentice", model_name) if model_name else ("apprentice",),
            role="apprentice",
            model=model_name,
            model_applied=model_name,
            model_mechanism="native-config" if model_name else "unknown",
            worker_provider=provider_name,
            task=task,
            exit_code=1,
            changed_paths=applied_paths,
            failure_detail=_failure_detail(detail, "", limit=500) or detail[:500],
            token_usage=usage.usage(),
            effective_tool_budget=meter.limit,
            inspection=inspection,
            security=security,
            tests=coding.tests,
            gate="FAIL",
            caveats=(*_BASE_CAVEATS, f"tool_budget_used={meter.used}"),
        )

    review: ReviewReport | None = None
    review_error = False
    if run_review_flag:
        try:
            review = run_review(
                coding.worktree_path,
                list(applied_paths),
                use_llm=True,
                tests_report=coding.tests,
                fallback_llm=build_hermes_judge(),
            )
        except Exception:  # noqa: BLE001
            review_error = True
            logger.error("forge.apprentice_review_error")

    overall = "PASS"
    review_note = ""
    if review is not None and review.gate != "PASS":
        overall = "FAIL"
    if review_error:
        overall = "FAIL"
        # Name the judge outage honestly so the retry note (and any fleet
        # logic) can tell "reviewer down" from "code rejected".
        review_note = "review_llm_call_failed: reviewer provider unavailable; build gates passed"

    caveats = list(_BASE_CAVEATS)
    if coding.tests is not None:
        caveats = [c for c in caveats if c != "tests_not_run"]
    if review is not None:
        caveats = [c for c in caveats if c != "review_not_run"]
    if review_error:
        caveats.append("review_error")
    caveats.append(f"tool_budget_used={meter.used}")

    report = ExternalAgentReport(
        report_id=report_id,
        created_at=created_at,
        worktree_path=coding.worktree_path,
        branch=coding.branch,
        command=("apprentice", model_name) if model_name else ("apprentice",),
        role="apprentice",
        model=model_name,
        model_applied=model_name,
        model_mechanism="native-config" if model_name else "unknown",
        worker_provider=provider_name,
        task=task,
        exit_code=0 if overall == "PASS" else 1,
        changed_paths=applied_paths,
        failure_detail=review_note,
        token_usage=usage.usage(),
        effective_tool_budget=meter.limit,
        inspection=coding.inspection,
        security=coding.security,
        tests=coding.tests,
        review=review,
        gate="PASS" if overall == "PASS" else "FAIL",
        caveats=tuple(caveats),
    )
    logger.info(
        "forge.apprentice_done",
        root=coding.worktree_path,
        files=len(files),
        gate=report.gate,
    )
    return report


_EDIT_CONTRACT = (
    "\n\nOUTPUT FORMAT (binding): respond with ONLY one JSON object, no prose,"
    ' no code fences:\n{"edits": [{"op": "patch", "path": "relative/path",'
    ' "old_string": "<exact existing text>", "new_string": "<replacement>"}]}'
    ' or {"op": "write_file", "path": "relative/path", "content": "<full file>\\"}.'
    " patch requires the exact current file text, single occurrence. Full file"
    " contents only for write_file — no shell commands, no diffs."
    " Use patch edits for existing files. If the task needs new files, return"
    ' {"files": [{"path": "relative/path", "content": "<full file>"}]} instead,'
    " listing EVERY new file in that one JSON object with complete contents."
)

_FILE_PHASE_CONTRACT = (
    "\n\nOUTPUT FORMAT (binding): respond with ONLY one JSON object, no prose,"
    ' no code fences, no reasoning:\n{"files": [{"path": "relative/path",'
    ' "content": "<complete file content>"}]}\n'
    "List EVERY file the task needs in that one JSON object, each with its"
    " complete file content — new files and any file you would rewrite."
    " Full file contents only — no shell commands, no patches, no diffs,"
    " no explanations."
)


def run_apprentice_edit(
    repo_root: str | Path,
    command: str | list[str],
    task: str,
    *,
    branch: str | None = None,
    worktree_root: str | Path | None = None,
    base_ref: str = "HEAD",
    run_tests_flag: bool = False,
    test_paths: list[str] | None = None,
    test_timeout_s: int = DEFAULT_TEST_TIMEOUT_S,
    run_review_flag: bool = True,
    llm: Any = None,
    acceptance: tuple[str, ...] | list[str] = (),
    failure_tail: str = "",
    checkpoint_store: CheckpointStore | None = None,
    job_id: str = "",
    contract_sha256: str = "",
    attempt_no: int = 0,
    lease_gen: int = 0,
    tool_budget: int = DEFAULT_TOOL_BUDGET_CAP,
    **kwargs: Any,
) -> ExternalAgentReport:
    """Apprentice edit lane: LLM bounded edits -> gated coding agent -> review.

    The non-scaffold counterpart of :func:`run_apprentice`: instead of a
    fixed file plan, the model proposes exact ``patch``/``write_file`` edits
    against the current tree (it is shown the task, acceptance criteria and
    bounded file snippets), applied through the same gated coding agent.
    Two phases: one patch-edit call, then — only if that is unparsable — the
    bounded ``{"files": [...]}`` shape converted to ``write_file`` edits.
    Signature-compatible with the runner so Blacksmith can dispatch
    apprentice jobs of any class through it; ``command`` is ignored.
    ``tool_budget`` meters LLM generation calls: the call that would exceed
    the (policy-capped) budget is refused before it is made, so no file is
    ever partially written at the refusal boundary.
    """
    del command, kwargs
    real_repo = Path(repo_root)
    report_id = str(uuid4())
    created_at = datetime.now(UTC)
    model_name = ""
    provider_name = ""
    meter = _budget_meter(tool_budget)
    usage = _UsageMeter()

    def _fail(detail: str) -> ExternalAgentReport:
        inspection, security = _empty_reports(real_repo)
        return ExternalAgentReport(
            report_id=report_id,
            created_at=created_at,
            worktree_path=str(real_repo),
            branch=str(branch or "forge-apprentice"),
            command=("apprentice", model_name) if model_name else ("apprentice",),
            role="apprentice",
            model=model_name,
            model_applied=model_name,
            model_mechanism="native-config" if model_name else "unknown",
            worker_provider=provider_name,
            task=task,
            exit_code=1,
            changed_paths=(),
            failure_detail=detail[:500],
            token_usage=usage.usage(),
            effective_tool_budget=meter.limit,
            inspection=inspection,
            security=security,
            gate="FAIL",
            caveats=(*_BASE_CAVEATS, f"tool_budget_used={meter.used}"),
        )

    llm = llm if llm is not None else build_apprentice_llm()
    if llm is None:
        return _fail("no apprentice LLM configured; run refused (fail closed)")
    model_name = str(getattr(llm, "model", "") or "")[:160]
    provider_name = str(getattr(llm, "provider", "") or "")[:80]

    goal = task.strip()[:1600]
    criteria = "\n".join(f"- {item[:240]}" for item in acceptance[:8])
    snippets: list[str] = []
    try:
        names = sorted(
            p.relative_to(real_repo).as_posix()
            for p in real_repo.rglob("*")
            if p.is_file() and ".git" not in p.parts and p.suffix in {".py", ".md", ".toml"}
        )[:12]
    except OSError:
        names = []
    for name in names:
        try:
            text = (real_repo / name).read_text(encoding="utf-8", errors="replace")[:1200]
        except OSError:
            continue
        snippets.append(f"--- {name} ---\n{text}")
    retry_note = ""
    if failure_tail.strip():
        retry_note = (
            "\nRETRY NOTE: a previous attempt failed with the gate breakdown below. "
            "Fix THAT failure; do not repeat the same approach.\n"
            f"{failure_tail.strip()[:600]}\n"
        )
    base_prompt = (
        f"Task: {goal}\nAcceptance criteria:\n{criteria or 'satisfy the task'}\n"
        f"{retry_note}"
        f"Repository files (bounded snippets):\n{chr(10).join(snippets) or '(empty repo)'}"
    )
    edits: list[dict[str, str]] | None = None
    saw_response = False
    budget_refused = False
    last_error: str | None = None

    def _call(prompt: str) -> str | None:
        nonlocal last_error, saw_response, budget_refused
        if not meter.acquire():
            budget_refused = True
            logger.warning(
                "forge.apprentice_tool_budget_refused", used=meter.used, limit=meter.limit
            )
            return None
        try:
            reply = _generate(llm, prompt, usage_sink=usage.record)
        except Exception as exc:  # noqa: BLE001 - provider bursts fail honestly
            last_error = f"LLM call failed: {type(exc).__name__}"
            logger.warning("forge.apprentice_edit_call_failed", error_class=type(exc).__name__)
            return None
        saw_response = True
        last_error = None
        return reply

    def _edits_from_files(files: list[tuple[str, str]]) -> list[dict[str, str]]:
        return [{"op": "write_file", "path": path, "content": content} for path, content in files]

    # FM-1 replay (edit lane): verified write_file checkpoints for this exact
    # (job, contract) replace the LLM calls; they still go through the same
    # gated run_coding_agent below. Patch ops are never checkpointed (their
    # old_string anchor is attempt-specific), so an all-patch job simply
    # regenerates here as before.
    if _checkpoint_binding(checkpoint_store, job_id, contract_sha256):
        assert checkpoint_store is not None
        replayed = checkpoint_store.load_verified(job_id, contract_sha256)
        if replayed:
            edits = [
                {"op": "write_file", "path": path, "content": cp.content}
                for path, cp in sorted(replayed.items())
            ]
            logger.info("forge.apprentice_checkpoints_replayed", files=len(edits))

    # Phase 1 (patch, one call): patch-style single edits to existing files
    # work live; a {"files": [...]} reply to the same prompt is accepted too.
    if edits is None:
        response = _call(f"{base_prompt}{_EDIT_CONTRACT}")
        if response is not None:
            edits = _parse_edits(response)
            if edits is None:
                parsed_files = _parse_files(response)
                if parsed_files is not None:
                    edits = _edits_from_files(parsed_files)

    # Phase 2 (files, up to 2 calls): multi-file creation through the edit
    # contract reliably returned prose/partial JSON live, so ask for the
    # scaffold lane's bounded {"files": [...]} shape instead.
    if edits is None and not budget_refused:
        for attempt in range(2):
            response = _call(f"{base_prompt}{_FILE_PHASE_CONTRACT}")
            if response is not None:
                parsed_files = _parse_files(response)
                if parsed_files is not None:
                    edits = _edits_from_files(parsed_files)
                    break
                edits = _parse_edits(response)
                if edits is not None:
                    break
            if budget_refused:
                break
            if attempt == 0:
                import time as _time

                _time.sleep(_FILE_RETRY_DELAY_S)

    if edits is None:
        if budget_refused:
            return _fail(_budget_detail(meter))
        if last_error is not None and not saw_response:
            return _fail(last_error)
        return _fail("apprentice returned unparsable output (edit contract)")

    # FM-1: parsed write_file ops are completed substeps; checkpoint each so a
    # failed gate/attempt can replay them without another LLM call.
    for edit in edits:
        if edit.get("op") == "write_file":
            _record_checkpoint(
                checkpoint_store,
                job_id=job_id,
                contract_sha256=contract_sha256,
                step_key=str(edit.get("path", "")),
                content=str(edit.get("content", "")),
                attempt_no=attempt_no,
                lease_gen=lease_gen,
            )

    try:
        coding = run_coding_agent(
            real_repo,
            edits,
            branch=branch or "forge-apprentice",
            worktree_root=worktree_root,
            base_ref=base_ref,
            run_tests_flag=run_tests_flag,
            test_paths=list(test_paths or []),
            test_timeout_s=test_timeout_s,
        )
    except ValueError as exc:  # protected path / invalid input: honest build failure
        return _fail(f"apprentice build refused: {exc}")
    applied_paths = tuple(sorted({str(e.get("path", "")) for e in edits if e.get("path")}))

    if coding.gate != "PASS":
        tests_state = "not_run" if coding.tests is None else coding.tests.gate
        detail = (
            "apprentice build failed:"
            f" inspection={coding.inspection.gate}"
            f" security={coding.security.gate}"
            f" tests={tests_state}"
            f" edits_applied={coding.edits_applied}"
            f" | {coding.note}"
        )
        inspection, security = _empty_reports(real_repo)
        return ExternalAgentReport(
            report_id=report_id,
            created_at=created_at,
            worktree_path=coding.worktree_path,
            branch=coding.branch,
            command=("apprentice", model_name) if model_name else ("apprentice",),
            role="apprentice",
            model=model_name,
            model_applied=model_name,
            model_mechanism="native-config" if model_name else "unknown",
            worker_provider=provider_name,
            task=task,
            exit_code=1,
            changed_paths=applied_paths,
            failure_detail=_failure_detail(detail, "", limit=500) or detail[:500],
            token_usage=usage.usage(),
            effective_tool_budget=meter.limit,
            inspection=inspection,
            security=security,
            tests=coding.tests,
            gate="FAIL",
            caveats=(*_BASE_CAVEATS, f"tool_budget_used={meter.used}"),
        )

    review: ReviewReport | None = None
    review_error = False
    if run_review_flag:
        try:
            review = run_review(
                coding.worktree_path,
                list(applied_paths),
                use_llm=True,
                tests_report=coding.tests,
                fallback_llm=build_hermes_judge(),
            )
        except Exception:  # noqa: BLE001
            review_error = True
            logger.error("forge.apprentice_review_error")

    overall = "PASS"
    review_note = ""
    if review is not None and review.gate != "PASS":
        overall = "FAIL"
    if review_error:
        overall = "FAIL"
        review_note = "review_llm_call_failed: reviewer provider unavailable; build gates passed"

    caveats = list(_BASE_CAVEATS)
    if coding.tests is not None:
        caveats = [c for c in caveats if c != "tests_not_run"]
    if review is not None:
        caveats = [c for c in caveats if c != "review_not_run"]
    if review_error:
        caveats.append("review_error")
    caveats.append(f"tool_budget_used={meter.used}")

    report = ExternalAgentReport(
        report_id=report_id,
        created_at=created_at,
        worktree_path=coding.worktree_path,
        branch=coding.branch,
        command=("apprentice", model_name) if model_name else ("apprentice",),
        role="apprentice",
        model=model_name,
        model_applied=model_name,
        model_mechanism="native-config" if model_name else "unknown",
        worker_provider=provider_name,
        task=task,
        exit_code=0 if overall == "PASS" else 1,
        changed_paths=applied_paths,
        failure_detail=review_note,
        token_usage=usage.usage(),
        effective_tool_budget=meter.limit,
        inspection=coding.inspection,
        security=coding.security,
        tests=coding.tests,
        review=review,
        gate="PASS" if overall == "PASS" else "FAIL",
        caveats=tuple(caveats),
    )
    logger.info(
        "forge.apprentice_edit_done",
        root=coding.worktree_path,
        files=len(applied_paths),
        gate=report.gate,
    )
    return report


def run_apprentice_edit_a2(
    repo_root: str | Path,
    command: str | list[str],
    task: str,
    *,
    promotion_ledger: PromotionLedger | None = None,
    apprentice_identity: str = "",
    **kwargs: Any,
) -> ExternalAgentReport:
    """A2 rung gate around :func:`run_apprentice_edit`.

    A2 = edit inside the assigned worktree via the gated coding-agent path
    (``forge.edit``, protected paths enforced there) plus the isolated test
    run (``forge.test``). Refused fail-closed — before any LLM call — unless
    the named apprentice identity is ledger-promoted at A2 or higher. A1
    (read/analysis) never satisfies this edit lane; no sandbox_exec, web or
    memory tools are granted (A3 is design-only).
    """
    identity = str(apprentice_identity or "").strip()
    if promotion_ledger is None or not identity or not promotion_ledger.is_promoted(identity, "A2"):
        real_repo = Path(repo_root)
        try:
            inspection, security = _empty_reports(real_repo)
        except Exception:  # noqa: BLE001 - refusal must fail closed, never crash
            now = datetime.now(UTC)
            inspection = InspectionReport(
                report_id=str(uuid4()), created_at=now, root=str(real_repo), gate="FAIL"
            )
            security = SecurityReport(
                report_id=str(uuid4()),
                created_at=now,
                root=str(real_repo),
                gate="FAIL",
                scanned_files=0,
                skipped_files=0,
            )
        return ExternalAgentReport(
            report_id=str(uuid4()),
            created_at=datetime.now(UTC),
            worktree_path=str(real_repo),
            branch=str(kwargs.get("branch") or "forge-apprentice"),
            command=("apprentice",),
            role="apprentice",
            task=task,
            exit_code=1,
            changed_paths=(),
            failure_detail=(
                "apprentice A2 rung required for edit lane "
                f"(identity {identity!r} is not promoted at A2)"
            )[:500],
            inspection=inspection,
            security=security,
            gate="FAIL",
            caveats=(*_BASE_CAVEATS, "apprentice_a2_rung_refused"),
        )
    return run_apprentice_edit(repo_root, command, task, **kwargs)


apprentice = run_apprentice

__all__ = [
    "APPRENTICE_MODEL",
    "FILE_PLANS",
    "apprentice",
    "build_apprentice_llm",
    "detect_apprentice_language",
    "run_apprentice",
    "run_apprentice_edit",
    "run_apprentice_edit_a2",
]
