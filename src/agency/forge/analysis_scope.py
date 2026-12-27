"""Share pure file analysis within a single nested Forge build."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from hashlib import sha256
from typing import Any, TypeVar

_T = TypeVar("_T")
_results: ContextVar[dict[tuple[object, str, str], Any] | None] = ContextVar(
    "forge_analysis", default=None
)


@contextmanager
def analysis_scope() -> Iterator[None]:
    """Nested pipeline and reviewer calls share results until the build exits."""
    if _results.get() is not None:
        yield
        return
    token = _results.set({})
    try:
        yield
    finally:
        _results.reset(token)


def reuse_analysis(
    analyze: Callable[[str, bytes], _T],
) -> Callable[[str, bytes], _T]:
    """Memoize immutable findings only. Never cache files, path checks or verdicts."""

    @wraps(analyze)
    def run(path: str, payload: bytes) -> _T:
        results = _results.get()
        if results is None:
            return analyze(path, payload)
        key = (analyze, path, sha256(payload).hexdigest())
        if key not in results:
            if len(results) >= 256:
                return analyze(path, payload)
            results[key] = analyze(path, payload)
        result: _T = results[key]
        return result

    return run
