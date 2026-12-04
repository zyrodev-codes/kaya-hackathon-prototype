"""Test doubles for the LLM client: replay recorded planner responses, no network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List

from amber.llm.types import LLMResult

FIXTURES = Path(__file__).parent / "fixtures" / "llm"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class FakeLLM:
    """Stands in for LLMClient: replays responses (fixture names, dicts or exceptions), validating them like the real client does."""

    enabled = True

    def __init__(self, *responses: Any):
        self.responses = list(responses)
        self.calls: List[dict] = []

    def complete_json(self, role, system, user, schema=None, **kw):
        self.calls.append({"role": role, "system": system, "user": user, **kw})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        data = fixture(item) if isinstance(item, str) else item
        return LLMResult(parsed=schema.model_validate(data) if schema is not None else data, provider="fake", model="fake-planner", role=role)


class NoLLM:
    """Deterministic mode: no provider configured."""

    enabled = False
    calls: List[dict] = []

    def complete_json(self, *a, **k):  # pragma: no cover - must never be called
        raise AssertionError("the LLM must not be called in deterministic mode")
