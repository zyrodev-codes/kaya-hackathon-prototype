# Evaluation results

Produced by `python scripts/eval.py` (14 scenarios from `eval/scenarios.yaml`, both projects, run through the same service API as the UI and MCP). File names carry the **UTC** date of the run.

| File | What it is |
|---|---|
| `2026-12-05_deterministic.{json,md}` | No model. 14/14 pass, 1798/1798 citations verified, 0 duplicate actions. Repeatable by anyone: `python scripts/eval.py --mode deterministic`. |
| `2026-12-05_llm_recorded.md` | Live Gemini (`--cache readwrite`). 14/14 pass, 1930/1930 citations verified, 0 duplicate actions. Real calls were made for prompts not yet cached; calls answered from the cache show 0 tokens and 0 cost, so the token and cost totals cover only the fresh calls. Saved from the program's printed scorecard. |
| `2026-12-05_llm_uncached_quota_limited.{json,md}` | Live Gemini with the cache **off**, run right after the recorded run. **9/14 pass.** The primary model `gemini-3.8-flash` answered HTTP 429 (free-tier quota used up), the agent fell back to `gemini-3.5-flash-lite`, that model misread some bid options, the cross-check disagreed with the data files, and the agent **escalated to a human instead of acting**. The five failures all show 0 purchase orders where 1 was expected; no wrong action was taken, 1722/1722 citations were still verified, 0 duplicate actions. |

Read the two live results together: with the stronger model available the agent passes every scenario; with only the weaker model it stops and asks for a human rather than guessing. To get a clean uncached live scorecard, run it after the free-tier quota resets (about 13:30 IST) with `python scripts/eval.py --mode llm --cache off`.
