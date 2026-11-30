#!/usr/bin/env python3
"""Load the unpacked bridge extension into a dedicated Chrome profile via CDP.

Chrome 137+ refuses `--load-extension`; the only automated way left is the
DevTools Protocol `Extensions.loadUnpacked` command, which requires Chrome to be
started with `--enable-unsafe-extension-debugging --remote-debugging-pipe`.

This helper spawns Chrome with those flags (pipes on fd 3/4), issues the command,
then detaches and keeps the pipes open for the lifetime of the browser.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

CHROME = os.environ.get("GWB_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def send(fd: int, msg: dict) -> None:
    os.write(fd, json.dumps(msg).encode() + b"\0")


def recv(f: "os.FileIO") -> dict:
    buf = b""
    while True:
        ch = f.read(1)
        if not ch:
            raise RuntimeError("pipe closed")
        if ch == b"\0":
            return json.loads(buf.decode())
        buf += ch


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    profile = os.environ.get("GWB_PROFILE", "default")
    profile_dir = Path(os.environ.get("GWB_PROFILE_DIR") or (root / "profiles" / profile))
    ext_dir = root / "extension"
    url = sys.argv[1] if len(sys.argv) > 1 else "https://gemini.google.com/app"

    if not ext_dir.is_dir():
        print(f"[gwb] extension dir missing: {ext_dir}", file=sys.stderr)
        return 1
    profile_dir.mkdir(parents=True, exist_ok=True)

    cmd_r, cmd_w = os.pipe()
    resp_r, resp_w = os.pipe()

    def setup_fds() -> None:
        os.dup2(cmd_r, 3)
        os.dup2(resp_w, 4)

    proc = subprocess.Popen(
        [
            CHROME,
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--enable-unsafe-extension-debugging",
            "--remote-debugging-pipe",
            f"--load-extension={ext_dir}",
            url,
        ],
        pass_fds=(cmd_r, resp_w, 3, 4),
        preexec_fn=setup_fds,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=open(Path(os.environ.get("GWB_CHROME_LOG", "/dev/null")), "ab"),
        close_fds=True,
    )
    os.close(cmd_r)
    os.close(resp_w)

    rf = os.fdopen(resp_r, "rb", buffering=0)
    try:
        send(cmd_w, {"id": 1, "method": "Extensions.loadUnpacked", "params": {"path": str(ext_dir)}})
        deadline = time.time() + 30
        while time.time() < deadline:
            msg = recv(rf)
            if msg.get("id") == 1:
                if "error" in msg:
                    print(f"[gwb] loadUnpacked failed: {msg['error']}", file=sys.stderr)
                    return 1
                print(f"[gwb] extension loaded: {msg.get('result', {}).get('id', '?')}")
                break
        else:
            print("[gwb] loadUnpacked timed out", file=sys.stderr)
            return 1
        # Keep pipes alive until Chrome exits so the debugging session is not torn down.
        while proc.poll() is None:
            try:
                recv(rf)
            except Exception:
                break
    finally:
        try:
            os.close(cmd_w)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
