"""Local-only client shared by the T3 adapter and Antigravity MCP tool."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import threading
import time
import uuid

import httpx

ROOT = Path(os.environ.get("GEMINI_BRIDGE_ROOT", Path(__file__).resolve().parent.parent)).resolve()


class BridgeError(Exception):
    pass


def _connection():
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
        token = json.loads((ROOT / "secrets.json").read_text(encoding="utf-8-sig"))["bridge_token"]
        host = cfg.get("host", "127.0.0.1")
        if host not in ("127.0.0.1", "localhost"):
            raise BridgeError("桥接地址不是本机地址，已拒绝连接。")
        return f"http://{host}:{int(cfg.get('port', 18765))}", token
    except BridgeError:
        raise
    except Exception as exc:
        raise BridgeError("桥接尚未启动，请先打开 Gemini 网页桥接。") from exc


def get_profile():
    base, _ = _connection()
    try:
        with httpx.Client(trust_env=False, timeout=4) as client:
            try:
                data = client.get(base + "/api/health").json()
            except httpx.HTTPError:
                data = {}
            if not data.get("ok") or not data.get("extension_connected"):
                # Only a user-initiated prompt starts the dedicated engine; T3's
                # provider discovery never opens a browser. The launcher keeps
                # the local server hidden and the interactive browser visible.
                script = ROOT / "scripts" / "Start-Engine.ps1"
                if os.name == "nt" and script.is_file():
                    subprocess.Popen(
                        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                        cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    for _ in range(20):
                        time.sleep(1)
                        try:
                            data = client.get(base + "/api/health").json()
                            if data.get("ok") and data.get("extension_connected"):
                                break
                        except httpx.HTTPError:
                            continue
            if not data.get("ok") or not data.get("extension_connected"):
                raise BridgeError("当前账号未连接：请打开 Gemini 网页桥接，在专用浏览器中登录并启用扩展。")
        return str(data["active_profile"])
    except BridgeError:
        raise
    except Exception as exc:
        raise BridgeError("本机 Gemini 网页桥接未运行，请先打开它。") from exc


def make_request_id():
    return "client_" + uuid.uuid4().hex


def stop_request(profile, request_id):
    base, token = _connection()
    headers = {"x-goog-api-key": token, "x-gemini-bridge-profile": profile,
               "x-gemini-bridge-request-id": request_id}
    with httpx.Client(trust_env=False, timeout=7) as client:
        return client.post(base + "/api/turn/stop", headers=headers).status_code == 200


def generate(text, profile, request_id=None, on_chunk=None, cancelled=None, timeout_s=630):
    if len(text) > 300000:
        raise BridgeError("对话内容过长，请新建对话并提供必要背景。")
    base, token = _connection()
    request_id = request_id or make_request_id()
    headers = {"x-goog-api-key": token, "x-gemini-bridge-profile": profile,
               "x-gemini-bridge-request-id": request_id}
    body = {"contents": [{"role": "user", "parts": [{"text": "/new\n" + text}]}]}
    full = []
    timed_out = threading.Event()
    def cancel_timed_out_request():
        timed_out.set()
        try:
            stop_request(profile, request_id)
        except Exception:
            pass
    timer = threading.Timer(timeout_s, cancel_timed_out_request)
    timer.daemon = True
    timer.start()
    try:
        with httpx.Client(trust_env=False, timeout=httpx.Timeout(timeout_s, connect=5)) as client:
            with client.stream("POST", base + "/v1beta/models/gemini-web:streamGenerateContent?alt=sse", headers=headers, json=body) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if timed_out.is_set():
                        raise BridgeError("Gemini 网页回复超时，已尝试停止本次请求。请检查网页状态后重试。")
                    if cancelled and cancelled.is_set():
                        return "".join(full)
                    if not line.startswith("data:"):
                        continue
                    event = json.loads(line[5:].strip())
                    for candidate in event.get("candidates", []):
                        for part in candidate.get("content", {}).get("parts", []):
                            chunk = part.get("text", "")
                            if part.get("thought") or not chunk:
                                continue
                            if (chunk.startswith("[BRIDGE_") or chunk.startswith("**Gemini Web Bridge is not connected")
                                    or chunk.startswith("**Gemini Web tab is busy") or chunk.startswith("Failed to open new chat")
                                    or "**Gemini Web Error (`" in chunk):
                                raise BridgeError(chunk)
                            full.append(chunk)
                            if on_chunk:
                                on_chunk(chunk)
    except BridgeError:
        raise
    except httpx.TimeoutException as exc:
        if not timed_out.is_set():
            cancel_timed_out_request()
        raise BridgeError("Gemini 网页回复超时，已尝试停止本次请求。请检查网页状态后重试。") from exc
    except Exception as exc:
        raise BridgeError("连接 Gemini 网页桥接失败，请检查本机桥接及登录状态。") from exc
    finally:
        timer.cancel()
    if timed_out.is_set():
        raise BridgeError("Gemini 网页回复超时，已尝试停止本次请求。请检查网页状态后重试。")
    if not full and not (cancelled and cancelled.is_set()):
        raise BridgeError("Gemini 网页没有返回可用内容。")
    return "".join(full)
