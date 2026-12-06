# QA tools (not part of the test suite)

- `audit_user_facing_copy.py`: static scan of the UI and server messages for raw API routes, database jargon and unfilled placeholders. Fast, needs nothing extra; `tests/test_user_facing_copy.py` runs it inside pytest.
- `ui_smoke.py`: opens the workstation in a real browser for every project on the server (its own server, no model, a throw-away database), runs the first example request, checks the approval card, source panel, matrices, forecast and footer, approves, and fails on any JavaScript error. Needs `pip install playwright==1.65.2` and `python -m playwright install chromium`; run it from the repo root: `python scripts/qa/ui_smoke.py`.

- `demo_rehearsal.py`: plays the demo-video storyline in the real workstation (buyout, approval card and source panel, bids and schedule tabs, clock +3 days, a submittal chase, a price change that re-issues the approval card, an RFI, an impossible request) and saves screenshots to `submission/shots/`. `--cached-model` uses the model settings in `.env` but replays saved answers from `data/llm_cache` with a fake key, so a cache miss fails instead of using quota, and it prints every model call with its cache hit. Same install as `ui_smoke.py`.

All exit non-zero on failure.
