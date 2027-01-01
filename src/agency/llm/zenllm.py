"""Opt-in free inference ahead of the installed TokenRouter free route."""

import asyncio
import os
from itertools import count
from typing import Any

import httpx
import structlog

MODELS = ("deepseek-v4.1-flash-1214:free", "hy4.1-flash:free")
_URL = "https://api.zenllm.org/v1/chat/completions"
_log = structlog.get_logger(__name__)


class FreeRotation:
    """Choose a primary once per generation, before any await or retry."""

    def __init__(self, source: str) -> None:
        self.source = source
        self._turn = count()

    async def try_chat(
        self, messages: list[dict[str, str]], *, timeout: float, max_tokens: int
    ) -> dict[str, Any] | None:
        key = os.environ.get("ZENLLM_API_KEY", "").strip()
        if not key:
            return None
        start = next(self._turn) % len(MODELS)
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            for offset in range(len(MODELS)):
                model = MODELS[(start + offset) % len(MODELS)]
                try:
                    async with asyncio.timeout(timeout):
                        response = await client.post(
                            _URL,
                            headers={"Authorization": "Bearer " + key},
                            json={
                                "model": model,
                                "messages": messages,
                                "max_tokens": max_tokens,
                                "stream": False,
                            },
                        )
                    if response.status_code == 401:
                        break
                    response.raise_for_status()
                    data = response.json()
                    if not isinstance(data, dict):
                        raise TypeError("Invalid completion response")
                    answer = data["choices"][0]["message"]["content"]
                    if not isinstance(answer, str) or not answer.strip():
                        raise ValueError("Empty completion")
                except (
                    httpx.HTTPError,
                    TimeoutError,
                    ValueError,
                    TypeError,
                    IndexError,
                    KeyError,
                ) as exc:
                    _log.warning(
                        "zenllm.unavailable",
                        source=self.source,
                        model=model,
                        reason=type(exc).__name__,
                    )
                    continue
                _log.info("zenllm.completed", source=self.source, model=model, backup=bool(offset))
                return data
        _log.warning("zenllm.exhausted", source=self.source)
        return None


def free_rotation(source: str, base_url: str, model: str) -> FreeRotation | None:
    if (
        os.environ.get("AGENCY_ZENLLM_FREE") == "1"
        and base_url.rstrip("/") == "https://api.tokenrouter.com/v1"
        and model == "deepseek/deepseek-v4.1-flash-1214-free"
    ):
        return FreeRotation(source)
    return None
