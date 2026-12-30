"""Optional private chat classification. Only existing routes can perform work."""

import asyncio
import logging
import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from agency.system_knowledge import butler_answer

if TYPE_CHECKING:
    from agency.butler.decision import JevClient

_CRITERIA = {
    "chat": "Social conversation, greeting or checking in, with no work requested",
    "thanks": "Gratitude or acknowledgment only",
    "role": "Who Butler is, what it can do or how delegation works",
    "agency": "Overview of The Agency itself",
    "forge": "Explanation of the Forge workshop itself",
    "progress": "Asking about the status or assignee of previous work in this conversation",
    "work": "Concrete assignment or factual question requiring a specialist",
    "clarify": "Ambiguous, missing details or explicitly requests no handoff",
}
_RESPONSES = {
    "chat": "I'm listening. What's on your mind?",
    "thanks": "You're welcome!",
    "role": "who are you",
    "agency": "what is the agency",
    "forge": "what is forge",
    "progress": "progress",
    "clarify": "Should we keep chatting, check progress, or give a specialist a task? "
    "For an assignment, please include what you want done.",
}


class DecisionModel(Protocol):
    """Return one allowed label and a confidence score between zero and one."""

    async def choose(self, message: str, criteria: Mapping[str, str]) -> tuple[str, float]: ...


class JevIntake:
    def __init__(self, client: "JevClient") -> None:
        self.client = client

    async def choose(self, message: str, criteria: Mapping[str, str]) -> tuple[str, float]:
        scores = await self.client.judge(
            {"message": message},
            {
                name: {"instructions": f"Is this the sender's primary intent? {detail}"}
                for name, detail in criteria.items()
            },
        )
        # Independent yes/no judgments can disagree. Require one clear yes.
        if (
            scores.keys() != criteria.keys()
            or not all(type(v) in (int, float) and 0 <= v <= 1 for v in scores.values())
            or sum(v >= 0.5 for v in scores.values()) != 1
        ):
            raise ValueError("Ambiguous judgments")
        return max(scores.items(), key=lambda item: item[1])


class SystemOne:
    def __init__(self, endpoint: str, model: str, key: str) -> None:
        self.endpoint = endpoint
        self.model = model
        self._key = key

    async def choose(self, message: str, criteria: Mapping[str, str]) -> tuple[str, float]:
        url = urlsplit(self.endpoint)
        if (
            not self.model
            or not self._key
            or not url.hostname
            or url.username is not None
            or url.scheme != "https"
            and not (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"})
        ):
            raise ValueError("Invalid decision model configuration")
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.post(
                self.endpoint,
                headers={"Authorization": f"Bearer {self._key}"},
                json={
                    "model": self.model,
                    "state": message,
                    "questions": {
                        "intent": {
                            "type": "choice",
                            "question": "What does the sender want from Butler?",
                            "criteria": dict(criteria),
                        }
                    },
                },
            )
            response.raise_for_status()
            answer = response.json()["answers"]["intent"]
        choice = answer["choice"]
        scores = answer["probabilities"]
        if (
            answer["type"] != "choice"
            or choice not in criteria
            or not isinstance(scores, dict)
            or scores.keys() != criteria.keys()
            or not all(type(v) in (int, float) and 0 <= v <= 1 for v in scores.values())
            or abs(sum(scores.values()) - 1) > 0.01
            or scores[choice] != max(scores.values())
        ):
            raise ValueError("Invalid decision response")
        return choice, scores[choice]


class ChatIntake:
    def __init__(self, model: DecisionModel | None, threshold: float = 0.85) -> None:
        self.model = model
        self.threshold = threshold

    @classmethod
    def configured(cls) -> "ChatIntake | None":
        settings = {**dotenv_values(".env"), **os.environ}
        provider = (settings.get("BUTLER_INTAKE_PROVIDER") or "none").strip().lower()
        if provider == "none":
            return None
        try:
            threshold = float(settings.get("BUTLER_INTAKE_THRESHOLD") or "0.85")
            if provider == "local":
                from agency.butler.local_intake import LocalIntake

                return cls(
                    LocalIntake(settings.get("BUTLER_INTAKE_EXAMPLES") or "{}", _CRITERIA),
                    threshold,
                )
        except (TypeError, ValueError):
            return cls(None)
        model = settings.get("BUTLER_INTAKE_MODEL") or ""
        if not model:
            return cls(None)
        if provider == "jev":
            from agency.butler.decision import TypeSafeJevClient

            return cls(JevIntake(TypeSafeJevClient(model)), threshold)
        if provider == "systemone":
            endpoint = settings.get("BUTLER_INTAKE_ENDPOINT") or ""
            key_env = settings.get("BUTLER_INTAKE_KEY_ENV") or ""
            if (
                key_env.upper() == "HALX_API_KEY"
                and endpoint != "https://api.hal-x.ai/v1/systemone"
            ):
                return cls(None)
            return cls(SystemOne(endpoint, model, settings.get(key_env) or ""), threshold)
        return cls(None)

    async def answer(self, message: str) -> str | None:
        """None keeps normal routing. Uncertain decisions cannot create work."""
        if not self.model or len(message) > 2000 or not 0.5 < self.threshold <= 1:
            return _RESPONSES["clarify"]
        try:
            async with asyncio.timeout(2):
                choice, score = await self.model.choose(message, _CRITERIA)
            if (
                choice not in _CRITERIA
                or type(score) not in (int, float)
                or not self.threshold <= score <= 1
            ):
                return _RESPONSES["clarify"]
        except Exception as exc:  # noqa: BLE001 - provider errors cannot authorize dispatch
            logging.getLogger(__name__).warning(
                "Butler intake unavailable (%s)", type(exc).__name__
            )
            return _RESPONSES["clarify"]
        if choice == "work":
            return None
        reply = _RESPONSES[choice]
        return butler_answer(reply) or reply
