"""Offline signals for private Butler intake. Scores are heuristic, not calibrated."""

import json
import math
import re
from collections.abc import Mapping

from agency.system_knowledge import NO_HANDOFF, butler_intent

# Strong signals can stand alone. A lone topic word cannot trigger a handoff.
_RULES = (
    (
        "thanks",
        4,
        r"^(?:much obliged|cheers|many thanks|i (?:really )?appreciate (?:it|that|your help))$",
    ),
    (
        "chat",
        4,
        (
            r"^(?:just checking in|anyone (?:home|there)|you around|long time no see|"
            r"can we (?:just )?talk.*|i (?:just )?(?:want|need) to (?:talk|vent|chat).*)$"
        ),
    ),
    (
        "role",
        4,
        (
            r"^(?:why|how|when|do|can|what)\b.*\b(?:you|butler)\b.*\b"
            r"(?:delegate|delegating|handoffs?|research agent|yourself|allowed to do|capabilities)\b"
        ),
    ),
    (
        "progress",
        4,
        (
            r"^(?:how|where|what|who|has|have|did|is|are|any|can you check)\b.*\b"
            r"(?:my (?:tasks?|requests?|jobs?|assignments?)|the (?:task|job|request)|"
            r"working on (?:it|this)|finished yet|still running|progress so far|status update|"
            r"news yet|updates? on (?:it|this|that))\b"
        ),
    ),
    ("agency", 4, r"^(?:explain|describe|introduce|give me an overview of) (?:the )?agency$"),
    ("forge", 4, r"^(?:explain|describe|introduce|give me an overview of) (?:the )?forge$"),
    (
        "work",
        4,
        (
            r"^(?:(?:thanks|thank you)[, ]+(?:butler[, ]+)?)?"
            r"(?:(?:could|would|can|will) you |i (?:want|need) you to )?(?:please )?"
            r"(?:look (?:into|up)|find out|investigate|research|write|build|implement|create|fix|"
            r"review|analy[sz]e|compare|draft|design|test|deploy|search|find|explain|summari[sz]e|"
            r"calculate|remember|memorize|organize|translate|plan|prepare|reply with|return|"
            r"tell me about|check out|give me a list of)"
            r"\s+(?!(?:the )?(?:agency|forge)$)\S"
        ),
    ),
    (
        "work",
        4,
        (
            r"^(?:what|which)\b.*\b(?:did i (?:just )?(?:tell|say|mention)|"
            r"have i (?:told|said|mentioned)|in this conversation|earlier in (?:this|our) conversation)\b"
        ),
    ),
    (
        "work",
        2,
        (
            r"^(?:what (?:is|are|causes)|how (?:does|do|can|to)|where (?:is|are)|"
            r"who (?:is|was)|when (?:is|was|did)|why (?:is|are|does))\s+\S"
        ),
    ),
    (
        "work",
        2,
        (
            r"^(?:what|how|where|who|when|why)\b"
            r"(?!.*\b(?:me|you|your|i|my|we|this|that|it|butler|agents?|task|job|request)\b).*\b[a-z]{5,}\b"
        ),
    ),
)


class LocalIntake:
    def __init__(self, examples: str, criteria: Mapping[str, str]) -> None:
        groups = json.loads(examples)
        if not isinstance(groups, dict):
            raise TypeError("Expected intake examples by category")
        self.examples: dict[str, str] = {}
        for label, phrases in groups.items():
            if label not in criteria or not isinstance(phrases, list):
                raise ValueError("Invalid intake category or phrase list")
            for phrase in phrases:
                if not isinstance(phrase, str) or not phrase.strip():
                    raise ValueError("Invalid intake phrase")
                key = butler_intent(phrase)
                if self.examples.setdefault(key, label) != label:
                    raise ValueError("Conflicting intake examples")

    async def choose(self, message: str, criteria: Mapping[str, str]) -> tuple[str, float]:
        text = butler_intent(message)
        if NO_HANDOFF.search(text):
            return "clarify", 1.0
        if text in self.examples:
            return self.examples[text], 1.0
        scores = dict.fromkeys(criteria, 0)
        for label, weight, pattern in _RULES:
            if label in scores and re.search(pattern, text):
                scores[label] += weight
        if scores.get("work") == 2:
            scores["work"] = 0
        best = max(scores.values())
        winners = [key for key, score in scores.items() if score == best]
        if best < 4 or len(winners) != 1:
            return "clarify", 0.0
        confidence = 1 / sum(math.exp(score - best) for score in scores.values())
        return winners[0], confidence
