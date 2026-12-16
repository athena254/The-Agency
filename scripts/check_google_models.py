#!/usr/bin/env python3
"""Check the Gemini models listed in GOOGLE_MODELS.

Reads GOOGLE_API_KEY / GEMINI_API_KEY and GOOGLE_MODELS from .env (or the
environment). For each model it fetches metadata (input/output limits) and
sends a tiny generateContent probe, printing the result and token usage.

The API does not report whether a model is free or paid, and it does not
report quota/rate limits. 429 means quota/rate exhaustion, 503 means capacity,
and 404 often means the model is retired or unavailable to new users.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from dotenv import load_dotenv

load_dotenv()

BASE = "https://generativelanguage.googleapis.com/v1beta"
KEY = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
MODELS = [
    part for part in (os.environ.get("GOOGLE_MODELS") or "").replace(",", " ").split() if part
]


def request(url: str, payload: dict | None = None, timeout: int = 20):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"x-goog-api-key": KEY or "", "Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(raw or "{}")
        except (json.JSONDecodeError, ValueError):
            return exc.code, {"error": {"message": raw[:500]}}
    except (TimeoutError, urllib.error.URLError) as exc:
        return None, {"error": {"message": f"network/timeout: {exc}"}}


def metadata(model: str) -> dict:
    status, data = request(f"{BASE}/models/{model}", timeout=15)
    if status != 200:
        return {}
    return {
        "input": data.get("inputTokenLimit"),
        "output": data.get("outputTokenLimit"),
        "thinking": data.get("thinking"),
    }


def probe(model: str):
    payload = {
        "contents": [{"parts": [{"text": "Reply OK"}]}],
        "generationConfig": {"maxOutputTokens": 16},
    }
    return request(f"{BASE}/models/{model}:generateContent", payload, timeout=25)


def classify(status: int | None, data: dict) -> str:
    if status == 200:
        return "OK"
    err = data.get("error", {}) if isinstance(data, dict) else {}
    reason = err.get("status", "")
    if status == 429 or reason == "RESOURCE_EXHAUSTED":
        return "QUOTA"
    if status == 404 or reason == "NOT_FOUND":
        return "RETIRED"
    if status == 503 or reason == "UNAVAILABLE":
        return "CAPACITY"
    return "ERROR"


def main() -> int:
    if not KEY:
        print("Set GOOGLE_API_KEY (or GEMINI_API_KEY) in .env first.")
        return 2
    if not MODELS:
        print("Set GOOGLE_MODELS in .env (comma/space separated model names).")
        return 2

    print(f"Checking {len(MODELS)} model(s) against the Google Gemini endpoint\n")
    good = 0
    for model in MODELS:
        meta = metadata(model)
        status, data = probe(model)
        kind = classify(status, data)
        text = ""
        usage: dict = {}
        if status == 200 and isinstance(data, dict):
            try:
                candidates = data.get("candidates") or []
                first = candidates[0] if candidates else {}
                content = first.get("content") or {}
                parts = content.get("parts") or []
                text = parts[0].get("text", "") if parts and isinstance(parts[0], dict) else ""
            except (KeyError, IndexError, TypeError, AttributeError):
                text = ""
            usage = data.get("usageMetadata") or {}
            if text.strip():
                good += 1
            else:
                kind = "EMPTY"

        note = ""
        if kind == "OK" and not text.strip():
            note = " (200 but no visible text; reasoning-only probe)"
        elif kind == "QUOTA":
            note = " (quota/rate limit)"
        elif kind == "CAPACITY":
            note = " (high demand/temporarily unavailable)"
        elif kind == "RETIRED":
            note = " (not available to new users / retired)"
        elif kind == "ERROR":
            note = " " + (data.get("error", {}) or {}).get("message", "")[:160].replace("\n", " ")

        limits = f"input={meta.get('input')} output={meta.get('output')}"
        print(
            f"{kind:9} {model:34} {limits} "
            f"text_chars={len(text):3} tokens={usage.get('totalTokenCount', '?')}:{note}"
        )
        if kind == "OK" and text.strip():
            print(f"         reply: {text[:120]!r}")

    print(f"\n{good}/{len(MODELS)} returned visible text.")
    print(
        "Note: the API does not label free vs paid or expose quota numbers; "
        "429/503/404 are runtime outcomes."
    )
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
