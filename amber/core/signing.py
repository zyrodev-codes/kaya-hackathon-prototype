"""The server's signing secret and the human approval code.

The HMAC secret signs every approval. It is never a literal in the code:

1. `AMBER_HMAC_SECRET` in the environment wins (use it in production, from a secret store).
2. Otherwise the secret is read from a file: `AMBER_SECRET_FILE`, or `.amber_secret` next to the database (`data/.amber_secret`).
3. If there is no file yet, 32 random bytes are generated on first start and written there (owner-only permissions where the system supports it).

The file must never be committed: add `data/.amber_secret` to `.gitignore` (the repository's `.gitignore` is the team's to edit).

The **human approval code** is what a person reads in the approval card and types into an agent client (MCP) to let that agent record their decision.
It is derived from the secret and the approval id (HMAC, 6 characters of an alphabet without look-alike letters), so it is never stored in the
database and cannot be guessed without the secret.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets as _secrets
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger("amber.secrets")

_lock = threading.Lock()
_cache: dict = {}
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # no 0/O, 1/I
CODE_LENGTH = 6


def secret_file_path() -> Path:
    explicit = os.getenv("AMBER_SECRET_FILE", "").strip()
    if explicit:
        return Path(explicit)
    from amber.core.db import DEFAULT_DB_PATH

    return Path(os.getenv("AMBER_DB_PATH", DEFAULT_DB_PATH)).resolve().parent / ".amber_secret"


def hmac_secret() -> bytes:
    """The signing secret as bytes (environment, then file, else generated once and stored)."""
    env = os.getenv("AMBER_HMAC_SECRET", "").strip()
    if env:
        return env.encode("utf-8")
    path = secret_file_path()
    key = str(path)
    with _lock:
        if key in _cache:
            return _cache[key]
        if path.exists() and path.read_text(encoding="utf-8").strip():
            value = path.read_text(encoding="utf-8").strip()
        else:
            value = _secrets.token_hex(32)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
            try:
                os.chmod(path, 0o600)
            except OSError:                       # Windows: the attribute is not supported; the folder permissions apply
                pass
            logger.warning("AMBER_HMAC_SECRET is not set: generated a signing secret and stored it in %s (do not commit this file)", path)
        _cache[key] = value.encode("utf-8")
        return _cache[key]


def reset_cache() -> None:
    with _lock:
        _cache.clear()


def sign(message: str) -> str:
    return hmac.new(hmac_secret(), message.encode("utf-8"), hashlib.sha256).hexdigest()


def approval_code(approval_id: str, job_id: str, payload_hash: Optional[str] = None) -> str:
    """The 6-character code a person reads in the approval card. Changes if the approval id, the job or the payload differ."""
    digest = hmac.new(hmac_secret(), f"code:{approval_id}:{job_id}:{payload_hash or ''}".encode("utf-8"), hashlib.sha256).digest()
    n = int.from_bytes(digest[:8], "big")
    chars = []
    for _ in range(CODE_LENGTH):
        n, r = divmod(n, len(CODE_ALPHABET))
        chars.append(CODE_ALPHABET[r])
    return "".join(chars)


def code_matches(supplied: Optional[str], approval_id: str, job_id: str, payload_hash: Optional[str] = None) -> bool:
    cleaned = "".join((supplied or "").split()).upper()
    return bool(cleaned) and hmac.compare_digest(cleaned, approval_code(approval_id, job_id, payload_hash))
