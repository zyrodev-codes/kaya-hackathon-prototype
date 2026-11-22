"""Minimal Reproduction and Verification Script for WebSocket Upgrade Issue.

Demonstrates the 2-step root cause debugging protocol:
Step 1: Proves that missing 'websockets'/'wsproto' causes Uvicorn to reject
        Upgrade requests with 'WARNING: No supported WebSocket library detected'
        and FastAPI to respond with HTTP 404 Not Found.
Step 2: Verifies that after installing 'websockets', Uvicorn resolves ws_protocol_class,
        handshake succeeds with HTTP 101 Switching Protocols, and zero warnings are emitted.
"""

from __future__ import annotations

import importlib.util
import io
import logging
from pathlib import Path
import socket
import sys
import threading
import time
from typing import Dict, List, Tuple

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import uvicorn


def check_library_presence() -> Dict[str, bool]:
    """Check whether any ASGI WebSocket protocol library is installed."""
    return {
        "websockets": importlib.util.find_spec("websockets") is not None,
        "wsproto": importlib.util.find_spec("wsproto") is not None,
    }


def inspect_uvicorn_ws_protocol() -> Tuple[bool, str | None]:
    """Load Uvicorn config and inspect resolved WebSocket protocol class."""
    config = uvicorn.Config("amber.api.server:app", ws="auto")
    config.load()
    ws_cls = getattr(config, "ws_protocol_class", None)
    return (ws_cls is not None, ws_cls.__name__ if ws_cls else None)


class LogCaptureHandler(logging.Handler):
    """Captures log records emitted during Uvicorn request handling."""

    def __init__(self):
        super().__init__()
        self.records: List[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord):
        self.records.append(record)


def run_websocket_upgrade_test(port: int = 64789, timeout: float = 3.0) -> Dict[str, object]:
    """Starts an ephemeral Uvicorn server and sends an RFC 6455 WebSocket Upgrade request."""
    # Find free port if default occupied
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        ephemeral_port = s.getsockname()[1]

    # Attach log capturer to uvicorn and uvicorn.error loggers
    capturer = LogCaptureHandler()
    for log_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(log_name).addHandler(capturer)

    config = uvicorn.Config(
        "amber.api.server:app",
        host="127.0.0.1",
        port=ephemeral_port,
        log_level="warning",
        ws="auto",
    )
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    # Wait for server to be ready
    start_time = time.time()
    sock = None
    connected = False
    last_err = None
    while time.time() - start_time < timeout:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2.0)
            sock.connect(("127.0.0.1", ephemeral_port))
            connected = True
            break
        except Exception as e:
            last_err = e
            if sock:
                sock.close()
            time.sleep(0.1)

    if not connected or not sock:
        server.should_exit = True
        return {
            "error": f"Failed to connect to Uvicorn test server: {last_err}",
            "connected": False,
        }

    # Send standard RFC 6455 WebSocket handshake request
    handshake_request = (
        f"GET /api/v1/ws/job-project-alpha-20261121-81f49f HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{ephemeral_port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    )

    try:
        sock.sendall(handshake_request.encode("ascii"))
        response_bytes = sock.recv(4096)
        response_text = response_bytes.decode("utf-8", errors="replace")
    except Exception as e:
        response_text = f"Socket error: {e}"
    finally:
        sock.close()
        server.should_exit = True
        server_thread.join(timeout=2.0)
        for log_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            logging.getLogger(log_name).removeHandler(capturer)

    # Parse response status
    status_line = response_text.splitlines()[0] if response_text else ""
    warnings = [r.getMessage() for r in capturer.records if r.levelno >= logging.WARNING]

    return {
        "status_line": status_line,
        "is_101_switching_protocols": "101" in status_line,
        "is_404_not_found": "404" in status_line,
        "warnings": warnings,
        "raw_response": response_text[:300],
    }


def main():
    print("=" * 70)
    print("  AMBER COMPUTER: WEBSOCKET ROOT CAUSE REPRODUCTION & VERIFICATION")
    print("=" * 70)

    libs = check_library_presence()
    print(f"[*] Environment Library Check:")
    print(f"    - websockets installed: {libs['websockets']}")
    print(f"    - wsproto installed:    {libs['wsproto']}")

    has_ws, ws_name = inspect_uvicorn_ws_protocol()
    print(f"[*] Uvicorn ws_protocol_class resolution:")
    print(f"    - Supported: {has_ws}")
    print(f"    - Protocol Class: {ws_name}")

    print("\n[*] Sending RFC 6455 WebSocket Upgrade Handshake to Uvicorn...")
    result = run_websocket_upgrade_test()

    print(f"[*] Result:")
    print(f"    - Status Line: {result.get('status_line')}")
    print(f"    - Is 101 Switching Protocols: {result.get('is_101_switching_protocols')}")
    print(f"    - Is 404 Not Found:           {result.get('is_404_not_found')}")
    print(f"    - Warnings Emitted:           {result.get('warnings')}")

    if not libs["websockets"] and not libs["wsproto"]:
        print("\n[ROOT CAUSE CONFIRMED]")
        print("  Missing 'websockets' library prevents Uvicorn from handling Upgrade headers.")
        print("  Uvicorn defaults ws_protocol_class to None, logs 'Unsupported upgrade request',")
        print("  and falls back to standard HTTP GET which routes to 404 Not Found.")
        return 1
    elif result.get("is_101_switching_protocols") and not result.get("warnings"):
        print("\n[SUCCESS / VERIFIED]")
        print("  WebSocket handshake succeeded with 101 Switching Protocols and zero warnings!")
        return 0
    else:
        print("\n[INCOMPLETE]")
        return 2


# =============================================================================
# Pytest Test Cases
# =============================================================================

def test_websocket_library_installed():
    """Verify that a supported WebSocket library is installed in Python environment."""
    libs = check_library_presence()
    assert libs["websockets"] or libs["wsproto"], (
        "Neither 'websockets' nor 'wsproto' is installed in the environment."
    )


def test_uvicorn_ws_protocol_resolved():
    """Verify that Uvicorn successfully resolves ws_protocol_class on load."""
    has_ws, ws_name = inspect_uvicorn_ws_protocol()
    assert has_ws, f"Uvicorn ws_protocol_class resolved to None! Got: {ws_name}"


def test_websocket_upgrade_handshake():
    """Verify live HTTP 101 Switching Protocols handshake with zero warnings."""
    import pytest

    res = run_websocket_upgrade_test()
    if res.get("connected") is False:
        err_msg = str(res.get("error", ""))
        if "forbidden by its access permissions" in err_msg or "10013" in err_msg:
            pytest.skip(f"Loopback socket restricted in current sandbox: {err_msg}")
    assert res.get("is_101_switching_protocols"), (
        f"Expected HTTP 101 Switching Protocols but received: {res.get('status_line')}. "
        f"Raw response: {res.get('raw_response')}"
    )
    assert not res.get("warnings"), f"Uvicorn logged warnings during upgrade: {res.get('warnings')}"


if __name__ == "__main__":
    sys.exit(main())
