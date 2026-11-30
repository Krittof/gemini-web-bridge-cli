"""Safety and protocol checks for this machine's local T3/MCP integration."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from bridge import server
from bridge.gemini_sse import extract_latest_user_turn


def test_never_fallback_to_another_account(monkeypatch):
    other = SimpleNamespace(profile_id="other", editor_ready=True, url="x", last_seen=9)
    selected = SimpleNamespace(profile_id="work", editor_ready=False, url="", last_seen=1)
    monkeypatch.setattr(server.state, "config", {"profiles": {"active": "work"}})
    monkeypatch.setattr(server.state, "extensions", {"other": other})
    assert server.state.get_active_extension() is None
    server.state.extensions["work"] = selected
    assert server.state.get_active_extension() is selected


def test_t3_text_does_not_unwrap_or_load_image_directives(tmp_path):
    image = tmp_path / "private.png"
    image.write_bytes(b"private test data")
    text = f"/new earlier <USER_REQUEST>keep these tags</USER_REQUEST> @img:{image}"
    body = {"contents": [{"role": "user", "parts": [{"text": text}]}]}
    parsed = extract_latest_user_turn(body, plain_text=True)
    assert parsed.text == text
    assert parsed.images == []
    assert parsed.image_errors == []


def test_busy_account_switch_and_untrusted_browser_blocked(monkeypatch):
    config = {"port": 18765, "profiles": {"active": "default", "items": {"default": {}, "work": {}}}}
    monkeypatch.setattr(server.state, "config", config)
    monkeypatch.setattr(server.state, "turn_lock", SimpleNamespace(locked=lambda: True))
    with TestClient(server.app) as client:
        r = client.post("/api/profiles/switch", json={"id": "work", "launch": False})
        assert r.status_code == 409
        assert config["profiles"]["active"] == "default"
        r = client.post("/api/profiles/switch", headers={"origin": "https://untrusted.example"}, json={"id": "work"})
        assert r.status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/companion", headers={"origin": "https://untrusted.example"}):
                pass


def test_changed_profile_and_failed_new_chat_stop_before_prompt(monkeypatch):
    ext = SimpleNamespace(profile_id="work", editor_ready=True, url="x", last_seen=1)
    monkeypatch.setattr(server.state, "config", {"profiles": {"active": "work"}})
    monkeypatch.setattr(server.state, "extensions", {"work": ext})
    monkeypatch.setattr(server.state, "turn_lock", asyncio.Lock())
    sender = AsyncMock(return_value={"type": "NEW_CHAT_DONE", "ok": False})
    monkeypatch.setattr(server.state, "send_ext_request", sender)
    body = {"contents": [{"role": "user", "parts": [{"text": "/new hello"}]}]}

    async def collect(profile):
        return [x async for x in server.stream_turn_chunks(body, "gemini-web", profile)]

    changed = asyncio.run(collect("old"))
    assert "BRIDGE_ACCOUNT_CHANGED" in str(changed)
    assert sender.await_count == 0
    failed = asyncio.run(collect("work"))
    assert "BRIDGE_NEW_CHAT_FAILED" in str(failed)
    assert sender.await_count == 1
    assert sender.await_args.args[1]["type"] == "NEW_CHAT"


def test_local_acp_prompt_does_not_activate_web_mcp(monkeypatch):
    ext = SimpleNamespace(profile_id="test", editor_ready=True, url="x", last_seen=1)
    monkeypatch.setattr(server.state, "config", {"profiles": {"active": "test"}, "mcp_prefix": {"mode": "always"}})
    monkeypatch.setattr(server.state, "extensions", {"test": ext})
    monkeypatch.setattr(server.state, "turn_lock", asyncio.Lock())
    monkeypatch.setattr(server.state, "session", server.SessionMetrics())
    monkeypatch.setattr(server.state, "send_ext_request", AsyncMock(return_value={"type": "NEW_CHAT_DONE", "ok": True}))
    monkeypatch.setattr(server.state, "broadcast_companion", AsyncMock())
    monkeypatch.setattr(server.state, "snapshot", lambda: {})
    observed = []

    async def fake_turn(*_args, **kwargs):
        observed.append(kwargs["apply_prefix"])
        yield {"kind": "done"}

    monkeypatch.setattr(server, "execute_web_turn", fake_turn)
    body = {"contents": [{"role": "user", "parts": [{"text": "/new hello"}]}]}

    async def collect():
        return [chunk async for chunk in server.stream_turn_chunks(body, "gemini-web", "test")]

    asyncio.run(collect())
    assert observed == [False]


def test_t3_adapter_acp_and_account_switch(tmp_path):
    received = []
    active = {"profile": "default"}

    class FakeBridge(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            data = json.dumps({"ok": True, "extension_connected": True, "active_profile": active["profile"]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.headers.get("x-gemini-bridge-profile"), body))
            frame = {"candidates": [{"content": {"parts": [{"text": "mock reply"}]}}]}
            data = ("data: " + json.dumps(frame) + "\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    mock = ThreadingHTTPServer(("127.0.0.1", 0), FakeBridge)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    (tmp_path / "config.json").write_text(json.dumps({"host": "127.0.0.1", "port": mock.server_port}))
    (tmp_path / "secrets.json").write_text(json.dumps({"bridge_token": "test-only"}))
    env = os.environ.copy()
    env["GEMINI_BRIDGE_ROOT"] = str(tmp_path)
    script = Path(__file__).resolve().parents[1] / "integration" / "t3_acp.py"
    proc = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env)

    def call(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    try:
        assert call({"id": 1, "method": "initialize"})["result"]["protocolVersion"] == 1
        created = call({"id": 2, "method": "session/new"})["result"]
        assert created["configOptions"][0]["currentValue"] == "gemini-web"
        sid = created["sessionId"]
        assert json.loads(proc.stdout.readline())["params"]["update"]["sessionUpdate"] == "available_commands_update"
        assert json.loads(proc.stdout.readline())["params"]["update"]["sessionUpdate"] == "config_option_update"
        prompt = {"id": 3, "method": "session/prompt", "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "first"}]}}
        event = call(prompt)
        assert event["params"]["update"]["content"]["text"] == "mock reply"
        assert json.loads(proc.stdout.readline())["result"]["stopReason"] == "end_turn"
        assert received[0][0] == "default"
        assert "/new\n" in received[0][1]["contents"][0]["parts"][0]["text"]
        active["profile"] = "other"
        prompt["id"] = 4
        assert "error" in call(prompt)
        assert len(received) == 1
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        mock.shutdown()
        mock.server_close()
