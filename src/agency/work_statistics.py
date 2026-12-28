"""Deterministic answers for standalone descriptive statistics on explicit lists."""

import re
from decimal import Decimal, localcontext
from statistics import mean, median, pstdev, stdev

_OPERATIONS = {
    "average": mean,
    "mean": mean,
    "median": median,
    "population standard deviation": pstdev,
    "sample standard deviation": stdev,
}
_OPERATION = "(?:" + "|".join(_OPERATIONS) + ")"
_LIST = r"\[[-+0-9.,\s]+\]"
_REQUEST = re.compile(
    rf"(?:please\s+)?(?:"
    rf"(?:what is |calculate |find |compute )?(?:the )?(?P<op>{_OPERATION}) (?:of |for )?(?:the )?(?:numbers )?(?P<values>{_LIST})"
    rf"|for (?:the )?(?:numbers )?(?P<data>{_LIST}), (?:what is |calculate |find |compute )?(?:the )?(?P<stat>{_OPERATION})"
    r")(?:,? rounded to (?P<places>[0-9]|1[0-2]) decimal places?)?[?.]?"
    r"(?: reply with just the number\.?)?",
    re.IGNORECASE,
)


def descriptive_answer(message: str) -> str | None:
    """Decline ambiguous, contextual, compound and unsupported requests."""
    if len(message) > 8000:
        return None
    request = _REQUEST.fullmatch(" ".join(message.split()))
    if not request:
        return None
    terms = [term.strip() for term in (request["values"] or request["data"])[1:-1].split(",")]
    if len(terms) > 500 or not all(
        re.fullmatch(r"[-+]?[0-9]{1,16}(?:\.[0-9]{1,12})?", term) for term in terms
    ):
        return None
    operation = _OPERATIONS[(request["op"] or request["stat"]).lower()]
    if operation is stdev and len(terms) < 2:
        return None
    with localcontext() as ctx:
        ctx.prec = 48
        value = operation([Decimal(term) for term in terms])
        if request["places"] is not None:
            return format(value, f".{request['places']}f")
        return format(value.normalize(), "f")
