"""Select verified test models for one Agency process. Never writes .env."""

import argparse
import os
import subprocess
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
HOSTS = {
    "google": ("https://generativelanguage.googleapis.com/v1beta/openai", "GOOGLE_API_KEY"),
    "nv": ("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
}
MODELS = {
    "small": ("nv", "thinkingmachines/inkling-2-small"),
    "qwen": ("nv", "qwen/qwen4-35b-a3b"),
    "nano": ("nv", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"),
    "lightning": ("nv", "nvidia/nemotron-3.5-lightning-30b-a3b"),
    "super": ("nv", "nvidia/nemotron-3.5-super-vl-120b-a12b"),
    "mini": ("nv", "thinkingmachines/inkling-2-mini"),
    "laguna": ("nv", "poolside/laguna-xs-2.1"),
    "lite": ("google", "gemini-3.5-flash-lite"),
    "flash": ("google", "gemini-3-flash-preview"),
    "latest": ("google", "gemini-flash-lite-latest"),
    "robotics": ("google", "gemini-robotics-er-2-preview"),
}


def configure(env, butler, task, forge):
    # Resolve all credentials before overriding the generic task settings.
    updates = {}
    for prefix, name in (("BUTLER_", butler), ("AGENCY_", task), ("AGENCY_FORGE_", forge)):
        source, model = MODELS[name]
        url, key = HOSTS[source]
        if not env.get(key):
            raise ValueError(f"Missing {key}")
        for field, value in {
            "PROVIDER": "openai",
            "BASE_URL": url,
            "MODEL": model,
            "API_KEY": env[key],
        }.items():
            updates[prefix + "LLM_" + field] = value
    for field in ("PROVIDER", "BASE_URL", "MODEL", "API_KEY"):
        updates["LLM_" + field] = updates["AGENCY_LLM_" + field]
    env.update(updates)
    env.update(
        BUTLER_API_KEY_ENV_VAR="BUTLER_LLM_API_KEY",
        BUTLER_LLM_STARTUP_CHECK="off",
        AGENCY_FORGE_REVIEW_PROVIDER="agency",
        AGENCY_FORGE_REVIEW_API_KEYS="",
        AGENCY_FORGE_ENABLE_REMOTE_OPS="0",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for role in ("butler", "task", "forge"):
        parser.add_argument("--" + role, choices=MODELS, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if len(args.command) < 2 or args.command[0] != "--":
        parser.error("Use -- followed by a test command")
    env = os.environ.copy()
    values = dotenv_values(ROOT / ".env")
    for _, key in HOSTS.values():
        if values.get(key):
            env[key] = values[key]
    configure(env, args.butler, args.task, args.forge)
    raise SystemExit(subprocess.call(args.command[1:], env=env, cwd=ROOT))
