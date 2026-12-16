"""Text generation for a local Agency using its Codex ChatGPT sign-in."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
from contextlib import suppress

DEFAULT_CODEX_MODEL = "gpt-6-luna"


async def generate_with_codex(prompt: str, model: str, timeout: float) -> str:
    """Run a single text turn with tools disabled and credentials managed by Codex."""
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", model):
        raise ValueError("Invalid Codex model name")
    executable = shutil.which("codex")
    if not executable:
        raise RuntimeError("Codex CLI is unavailable")
    env = os.environ.copy()
    for key in ("CODEX_API_KEY", "OPENAI_API_KEY", "CODEX_ACCESS_TOKEN"):
        env.pop(key, None)
    with tempfile.TemporaryDirectory(prefix="agency-codex-") as cwd:
        process = await asyncio.create_subprocess_exec(
            executable,
            "-a",
            "never",
            "-c",
            'forced_login_method="chatgpt"',
            "-c",
            'web_search="disabled"',
            "-c",
            "features.shell_tool=false",
            "-c",
            "features.view_image=false",
            "-c",
            "features.shell_snapshot=false",
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--model",
            model,
            "-",
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(prompt.encode("utf-8")), timeout)
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
    if process.returncode:
        raise RuntimeError(f"Codex CLI generation failed (exit {process.returncode})")
    reply = stdout.decode("utf-8").strip()
    if not reply:
        raise RuntimeError("Codex CLI returned an empty reply")
    return reply
