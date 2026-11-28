"""Forge-only LLM configuration, isolated from the Agency task LLM.

The Agency/Butler task LLM may point at one provider while Forge keeps its own
models. Forge callers use :func:`load_forge_config` instead of the generic
``load_config()`` so a change to ``AGENCY_LLM_*`` cannot silently retarget a
Forge worker, reviewer or apprentice.
"""

from __future__ import annotations

import os
from typing import Any

from agency.llm import config as llm_config

_GENERIC_KEYS = (
    "LLM_PROVIDER",
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "AGENCY_LLM_PROVIDER",
    "AGENCY_LLM_API_KEY",
    "AGENCY_LLM_BASE_URL",
    "AGENCY_LLM_MODEL",
)

_FORGE_TO_GENERIC = {
    "LLM_PROVIDER": "AGENCY_FORGE_LLM_PROVIDER",
    "LLM_API_KEY": "AGENCY_FORGE_LLM_API_KEY",
    "LLM_BASE_URL": "AGENCY_FORGE_LLM_BASE_URL",
    "LLM_MODEL": "AGENCY_FORGE_LLM_MODEL",
}


def load_forge_config() -> Any:
    """Build the Forge LLM config from its own env vars, never the task LLM's."""
    env = {key: value for key, value in os.environ.items() if key not in _GENERIC_KEYS}
    for generic, forge in _FORGE_TO_GENERIC.items():
        value = os.environ.get(forge, "")
        if value:
            env[generic] = value
    return llm_config.load_config(load_dotenv=False, env=env)
