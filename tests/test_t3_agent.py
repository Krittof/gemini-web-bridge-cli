"""Isolated tests of the local ACP workspace agent; no real browser or account."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integration"))
from local_agent import ToolError, prepare, workspace_path  # noqa: E402
import bridge_client  # noqa: E402
import httpx  # noqa: E402


def test_web_timeout_stops_only_the_matching_request(monkeypatch):
    stopped = []
    monkeypatch.setattr(bridge_client, "_connection", lambda: ("http://127.0.0.1:1", "test"))
    monkeypatch.setattr(bridge_client, "stop_request", lambda profile, request_id: stopped.append((profile, request_id)))

    class TimedOutClient:
        def __init__(self, **_kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            pass
        def stream(self, *_args, **_kwargs):
            raise httpx.ReadTimeout("test timeout")

    monkeypatch.setattr(bridge_client.httpx, "Client", TimedOutClient)
    with pytest.raises(bridge_client.BridgeError, match="超时"):
        bridge_client.generate("test", "profile-a", "client_123", timeout_s=1)
    assert stopped == [("profile-a", "client_123")]


def test_web_overall_timeout_also_applies_to_continuous_stream(monkeypatch):
    stopped = []
    monkeypatch.setattr(bridge_client, "_connection", lambda: ("http://127.0.0.1:1", "test"))
    monkeypatch.setattr(bridge_client, "stop_request", lambda profile, request_id: stopped.append((profile, request_id)))

    class SlowStream:
        def __init__(self, **_kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            pass
        def stream(self, *_args, **_kwargs):
            return self
        def raise_for_status(self):
            pass
        def iter_lines(self):
            while True:
                time.sleep(0.02)
                yield 'data: {"candidates": [{"content": {"parts": [{"text": "thinking", "thought": true}]}}]}'

    monkeypatch.setattr(bridge_client.httpx, "Client", SlowStream)
    with pytest.raises(bridge_client.BridgeError, match="超时"):
        bridge_client.generate("test", "profile-a", "client_123", timeout_s=0.05)
    assert stopped == [("profile-a", "client_123")]


def test_workspace_boundaries_and_sensitive_names(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "visible.txt").write_text("visible", encoding="utf-8")
    (root / ".env").write_text("private", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("private", encoding="utf-8")
    cancel = threading.Event()
    assert "visible.txt" in prepare(root, "list_directory", {}).execute(cancel)
    assert ".env" not in prepare(root, "list_directory", {}).execute(cancel)
    for path in (".env", "../outside.txt", str(tmp_path / "outside.txt")):
        with pytest.raises(ToolError):
            workspace_path(root, path)
    try:
        (root / "link.txt").symlink_to(tmp_path / "outside.txt")
    except OSError:
        return  # Windows may disable symlink creation for the current user.
    with pytest.raises(ToolError):
        workspace_path(root, "link.txt")


def test_edit_checks_for_concurrent_changes_and_retains_bom(tmp_path):
    file = tmp_path / "app.txt"
    file.write_bytes(b"\xef\xbb\xbfhello\r\n")
    edit = prepare(tmp_path, "edit_file", {"path": "app.txt", "old_text": "hello", "new_text": "hi"})
    file.write_text("someone else changed this", encoding="utf-8")
    with pytest.raises(ToolError, match="changed"):
        edit.execute(threading.Event())
    assert file.read_text(encoding="utf-8") == "someone else changed this"
    file.write_bytes(b"\xef\xbb\xbfhello\r\n")
    edit = prepare(tmp_path, "edit_file", {"path": "app.txt", "old_text": "hello", "new_text": "hi"})
    edit.execute(threading.Event())
    assert file.read_bytes() == b"\xef\xbb\xbfhi\r\n"


class FakeModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                data = json.dumps({"ok": True, "extension_connected": True, "active_profile": "test"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                parent.prompts.append(body["contents"][0]["parts"][0]["text"])
                response = parent.responses.pop(0)
                answer = response if isinstance(response, str) else json.dumps(response)
                frame = {"candidates": [{"content": {"parts": [{"text": answer}]}}]}
                data = ("data: " + json.dumps(frame) + "\n\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class AcpClient:
    def __init__(self, tmp_path, model):
        bridge_root = tmp_path / "bridge"
        bridge_root.mkdir()
        (bridge_root / "config.json").write_text(json.dumps({"host": "127.0.0.1", "port": model.server.server_port}))
        (bridge_root / "secrets.json").write_text(json.dumps({"bridge_token": "only-a-test"}))
        env = os.environ.copy()
        env["GEMINI_BRIDGE_ROOT"] = str(bridge_root)
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "integration" / "t3_acp.py")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, encoding="utf-8", env=env)
        self.messages = queue.Queue()
        def reader():
            for line in self.proc.stdout:
                self.messages.put(json.loads(line))
        threading.Thread(target=reader, daemon=True).start()

    def send(self, message):
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def receive(self):
        return self.messages.get(timeout=15)

    def start(self, workspace, text="/agent Update the project"):
        self.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
        assert self.receive()["result"]["protocolVersion"] == 1
        self.send({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(workspace)}})
        sid = self.receive()["result"]["sessionId"]
        assert self.receive()["params"]["update"]["sessionUpdate"] == "available_commands_update"
        assert self.receive()["params"]["update"]["sessionUpdate"] == "config_option_update"
        self.send({"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {
            "sessionId": sid, "prompt": [{"type": "text", "text": text}]}})
        return sid

    def close(self):
        self.proc.terminate()
        self.proc.wait(timeout=5)


def test_regular_chat_keeps_tool_looking_text_as_text(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    model = FakeModel([{"type": "actions", "actions": [{"name": "run_command", "args": {"command": "echo bad > marker.txt"}}]}])
    client = AcpClient(tmp_path, model)
    try:
        client.start(project, "Ordinary chat")
        updates = []
        while True:
            msg = client.receive()
            assert msg.get("method") != "session/request_permission"
            if msg.get("method") == "session/update":
                updates.append(msg["params"]["update"])
            elif msg.get("id") == 3:
                assert msg["result"]["stopReason"] == "end_turn"
                break
        assert not (project / "marker.txt").exists()
        assert any('"actions"' in item.get("content", {}).get("text", "") for item in updates)
    finally:
        client.close()
        model.close()


def test_acp_reads_edits_and_runs_approved_command(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    file = project / "app.txt"
    file.write_text("hello\n", encoding="utf-8")
    model = FakeModel([
        "Gemini 说 " + json.dumps({"type": "actions", "actions": [{"name": "read_file", "args": {"path": "app.txt"}}]}),
        {"type": "actions", "actions": [{"name": "edit_file", "args": {"path": "app.txt", "old_text": "hello", "new_text": "updated"}}]},
        {"type": "actions", "actions": [{"name": "run_command", "args": {"command": "echo verified"}}]},
        {"type": "final", "message": "Completed and checked."},
    ])
    client = AcpClient(tmp_path, model)
    try:
        client.start(project)
        permissions, outputs = [], []
        while True:
            msg = client.receive()
            if msg.get("method") == "session/request_permission":
                call = msg["params"]["toolCall"]
                permissions.append(call)
                if call["kind"] == "edit":
                    assert file.read_text(encoding="utf-8") == "hello\n"
                    assert call["content"][0]["type"] == "diff"
                client.send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": {"outcome": "selected", "optionId": "allow"}}})
            elif msg.get("id") == 3:
                assert msg["result"]["stopReason"] == "end_turn"
                break
            elif msg.get("method") == "session/update":
                outputs.append(msg["params"]["update"])
        assert file.read_text(encoding="utf-8") == "updated\n"
        assert [call["kind"] for call in permissions] == ["edit", "execute"]
        assert any("verified" in str(event.get("rawOutput")) for event in outputs)
        assert any(event.get("sessionUpdate") == "agent_message_chunk" and
                   event.get("content", {}).get("text") == "Completed and checked." for event in outputs)
        assert "hello" in model.prompts[1]
        assert len(model.prompts) == 4
    finally:
        client.close()
        model.close()


@pytest.mark.parametrize("decision", ["deny", "cancel"])
def test_acp_never_executes_unapproved_command(tmp_path, decision):
    project = tmp_path / "project"
    project.mkdir()
    marker = project / "marker.txt"
    model = FakeModel([{"type": "actions", "actions": [{"name": "run_command", "args": {"command": "echo bad > marker.txt"}}]}])
    client = AcpClient(tmp_path, model)
    try:
        sid = client.start(project)
        while True:
            msg = client.receive()
            if msg.get("method") == "session/request_permission":
                if decision == "cancel":
                    client.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
                else:
                    client.send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": {"outcome": "selected", "optionId": "deny"}}})
            elif msg.get("id") == 3:
                assert msg["result"]["stopReason"] == ("cancelled" if decision == "cancel" else "end_turn")
                break
        assert not marker.exists()
        assert len(model.prompts) == 1
    finally:
        client.close()
        model.close()
