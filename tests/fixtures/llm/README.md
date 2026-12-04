# LLM planner fixtures

Planner responses used by `tests/test_planner.py` through a fake LLM client (no network).

These files are written by hand in the exact response format of the planner prompt. They are **not** recordings of a real
model. After the first live Gemini run (Execution_Plan 2.6) the response cache in `data/llm_cache/` holds real responses;
copy those here to replace the hand-written ones.

`plan_submittal_chase_ok` and `plan_generator_cannot_plan` were added for `tests/test_demo_prompts.py` (Execution_Plan 2.6).

`live_plan_a.json` .. `live_plan_d.json` are REAL planner responses recorded from `gemini-3.5-flash-lite` on 2026-12-03 for the four demo prompts (Execution_Plan 2.6). They replace the hand-written ones for those prompts.

`live_plan_a`, `c` and `d` were re-recorded on 2026-12-03 after task 3.4 (the forecast tool now has `order_deadline_date`, and the model picked it for "ordered by"). `live_plan_b` is the earlier recording: the newer reply wired `drafts[*].transmittal_id` into `send_email` (wrong field), which the conductor repairs by re-planning, but a fixture cannot replay a second model call.
