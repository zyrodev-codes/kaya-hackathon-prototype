"""List the models the configured key can use:  python -m amber.llm.list_models  [provider]

Use it at setup time to choose AMBER_PLANNER_MODEL / AMBER_WORKER_MODEL. Prints ids and, when pricing.py knows the
model, its list price. Never prints the key.
"""

from __future__ import annotations

import sys

from amber import config
from amber.llm.pricing import price_for
from amber.llm.providers import build_provider
from amber.llm.types import LLMError


def main(argv: list) -> int:
    config.load_env()
    name = argv[1] if len(argv) > 1 else config.llm_provider()
    if name == "none":
        print("No LLM provider configured (set GEMINI_API_KEY or similar in .env). The agent runs deterministically.")
        return 1
    try:
        models = build_provider(name).list_models()
    except LLMError as exc:
        print(f"Could not list models for provider '{name}': {exc}")
        return 2
    print(f"Models available to provider '{name}' ({len(models)}):")
    for model in models:
        price = price_for(model)
        note = f"  list price ${price.usd_per_1m_in}/1M in, ${price.usd_per_1m_out}/1M out (checked {price.checked_on})" if price else ""
        print(f"  {model}{note}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
