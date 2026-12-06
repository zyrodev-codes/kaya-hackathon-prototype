"""Test-suite wide settings: the suite must never call a network API."""

import os

os.environ["AMBER_OFFLINE_MODE"] = "1"
os.environ["AMBER_TEST_MODE"] = "1"
os.environ["AMBER_LLM_CACHE"] = "off"
os.environ["AMBER_HMAC_SECRET"] = "test-suite-signing-secret-not-for-production"   # tests use their own secret
# keep a developer's local keys out of the test process even if the shell exports them
for _var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AMBER_LLM_PROVIDER", "OLLAMA_MODEL"):
    os.environ.pop(_var, None)
