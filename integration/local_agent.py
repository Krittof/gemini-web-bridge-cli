"""Small, permission-aware workspace tools for the Gemini Web ACP adapter.

The workspace check limits the built-in file tools. Approved shell commands are
ordinary local processes and are not an operating-system sandbox.
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import fnmatch
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
from typing import Callable


MAX_FILE_BYTES = 256_000
MAX_OUTPUT = 12_000
MAX_CHANGE = 20_000
SKIP_NAMES = {".git", ".hg", ".svn", ".ssh", ".aws", ".azure", ".venv", "venv",
              "node_modules", "__pycache__", ".pytest_cache", "profiles", "profile-extensions"}
SKIP_PATTERNS = (".env", ".env.*", "*credential*", "secret*", "*secret*.json",
                 "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "id_rsa", "id_ed25519")


class ToolError(Exception):
    pass


def hidden(name: str) -> bool:
    name = name.casefold()
    return name in SKIP_NAMES or any(fnmatch.fnmatchcase(name, pattern) for pattern in SKIP_PATTERNS)


def workspace_path(root: Path, value: str) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ToolError("Expected a non-empty workspace path.")
    root = root.resolve(strict=True)
    original = Path(value)
    candidate = original if original.is_absolute() else root / original
    try:
        lexical = Path(os.path.abspath(candidate)).relative_to(root)
        resolved = candidate.resolve(strict=False)
        relative = resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        raise ToolError("Path is outside the workspace or cannot be resolved.") from None
    if any(hidden(part) for part in (*lexical.parts, *relative.parts)):
        raise ToolError("This path is excluded from automatic workspace tools.")
    return resolved


def read_text(path: Path) -> str:
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            raise ToolError("File is missing or too large to read.")
        data = path.read_bytes()
        if b"\x00" in data:
            raise ToolError("Binary files are not supported.")
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError("File is not UTF-8 text.") from None
    except OSError as exc:
        raise ToolError(f"Cannot read file: {type(exc).__name__}") from None


def shorten(text: str, limit: int = MAX_OUTPUT) -> str:
    return text if len(text) <= limit else text[:limit] + "\n[Output truncated.]"


@dataclass
class Action:
    name: str
    title: str
    kind: str
    raw_input: dict
    needs_permission: bool
    execute: Callable
    diff: dict | None = None


def _stop_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        proc.kill()


def _run_command(root: Path, command: str, cancelled) -> str:
    args = (["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command]
            if os.name == "nt" else ["/bin/sh", "-c", command])
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    with tempfile.TemporaryFile() as output:
        proc = subprocess.Popen(args, cwd=str(root), stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT, **kwargs)
        deadline = time.monotonic() + 60
        while proc.poll() is None:
            if cancelled.is_set() or time.monotonic() >= deadline:
                _stop_process(proc)
                proc.wait(timeout=5)
                return "Command cancelled." if cancelled.is_set() else "Command stopped after 60 seconds."
            time.sleep(0.1)
        output.seek(0)
        data = output.read(MAX_OUTPUT * 4 + 1)
        text = data.decode("utf-8", errors="replace")
        return f"Exit code: {proc.returncode}\n" + shorten(text)


def prepare(root: Path, name: str, args: dict) -> Action:
    """Validate and prepare an action without modifying the workspace."""
    if not isinstance(args, dict):
        raise ToolError("Tool arguments must be an object.")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ToolError("The workspace directory is unavailable.")
    if name == "run_command":
        command = args.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > 4_000:
            raise ToolError("Expected a command of at most 4000 characters.")
        return Action(name, "Run command: " + shorten(command, 160), "execute",
                      {"command": command, "cwd": str(root)}, True,
                      lambda cancelled: _run_command(root, command, cancelled))

    if name not in {"list_directory", "read_file", "search_files", "edit_file", "write_file"}:
        raise ToolError("Unknown tool.")
    value = args.get("path", ".")
    path = workspace_path(root, value)
    rel = str(path.relative_to(root)) or "."

    if name == "list_directory":
        def listing(_cancelled):
            try:
                entries = sorted((p for p in path.iterdir() if not hidden(p.name) and not p.is_symlink()),
                                 key=lambda p: (not p.is_dir(), p.name.casefold()))
                return shorten("\n".join(p.name + ("/" if p.is_dir() else "") for p in entries[:200])
                               + ("\n[More entries omitted.]" if len(entries) > 200 else "")) or "(empty)"
            except OSError as exc:
                raise ToolError(f"Cannot list directory: {type(exc).__name__}") from None
        return Action(name, f"List {rel}", "read", {"path": rel}, False, listing)

    if name == "read_file":
        start = args.get("start_line", 1)
        count = args.get("line_count", 150)
        if type(start) is not int or type(count) is not int or not (1 <= start <= 1_000_000 and 1 <= count <= 200):
            raise ToolError("start_line and line_count must be positive integers; line_count is at most 200.")
        def reading(_cancelled):
            lines = read_text(path).splitlines()
            return shorten("\n".join(f"{i}: {line}" for i, line in enumerate(lines[start-1:start-1+count], start))) or "(empty)"
        return Action(name, f"Read {rel}", "read", {"path": rel, "start_line": start, "line_count": count}, False, reading)

    if name == "search_files":
        query = args.get("query")
        if not isinstance(query, str) or not query or len(query) > 300 or "\n" in query:
            raise ToolError("Expected a single-line search query of at most 300 characters.")
        def searching(cancelled):
            if not path.is_dir():
                raise ToolError("Search path must be a directory.")
            results, scanned = [], 0
            for directory, dirs, files in os.walk(path, followlinks=False):
                dirs[:] = [d for d in dirs if not hidden(d) and not (Path(directory) / d).is_symlink()]
                for file in files:
                    if cancelled.is_set():
                        return "Search cancelled."
                    if hidden(file):
                        continue
                    candidate = Path(directory) / file
                    if candidate.is_symlink():
                        continue
                    scanned += 1
                    if scanned > 1000:
                        return shorten("\n".join(results) + "\n[Search stopped after 1000 files.]")
                    try:
                        content = read_text(candidate)
                    except ToolError:
                        continue
                    for line_no, line in enumerate(content.splitlines(), 1):
                        if query.casefold() in line.casefold():
                            results.append(f"{candidate.relative_to(root)}:{line_no}: {line[:500]}")
                            if len(results) >= 80:
                                return shorten("\n".join(results) + "\n[More matches omitted.]")
            return shorten("\n".join(results)) or "No matches."
        return Action(name, f"Search for {shorten(query, 100)} in {rel}", "search",
                      {"path": rel, "query": query}, False, searching)

    if name == "write_file":
        content = args.get("content")
        if not isinstance(content, str) or len(content) > MAX_CHANGE:
            raise ToolError("New file content must be text of at most 20000 characters.")
        if path.exists() or not path.parent.is_dir():
            raise ToolError("write_file only creates a new file in an existing directory.")
        def writing(_cancelled):
            try:
                with path.open("x", encoding="utf-8", newline="") as f:
                    f.write(content)
                return f"Created {rel}."
            except OSError as exc:
                raise ToolError(f"Cannot create file: {type(exc).__name__}") from None
        return Action(name, f"Create {rel}", "edit", {"path": rel}, True, writing,
                      {"type": "diff", "path": str(path), "oldText": "", "newText": content})

    old = args.get("old_text")
    new = args.get("new_text")
    if not isinstance(old, str) or not old or not isinstance(new, str) or len(old) + len(new) > MAX_CHANGE:
        raise ToolError("edit_file needs non-empty old_text and new_text with at most 20000 characters total.")
    before = read_text(path)
    if before.count(old) != 1:
        raise ToolError("old_text must match exactly once; read the file before editing.")
    after = before.replace(old, new, 1)
    diff_text = "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                              fromfile=rel, tofile=rel))
    def editing(_cancelled):
        if read_text(path) != before:
            raise ToolError("File changed while awaiting approval; no changes made.")
        try:
            path.write_bytes(after.encode("utf-8"))
        except OSError as exc:
            raise ToolError(f"Cannot edit file: {type(exc).__name__}") from None
        return f"Updated {rel}.\n" + shorten(diff_text, 3000)
    return Action(name, f"Edit {rel}", "edit", {"path": rel}, True, editing,
                  {"type": "diff", "path": str(path), "oldText": before, "newText": after})
