---
name: gemini-web-assistant
description: Delegate advisory queries, Google web research, second-opinion code reviews, log analysis, or image inspection to a locally running Gemini Web Bridge CLI instance (127.0.0.1:18765) at zero API cost. Use when the user asks to consult Gemini Web, get a second opinion, run a quick Google Search via Gemini Web, or offload a long-context read-only analysis. Do not use if the local bridge is offline unless the user asks to start it.
---

# Gemini Web Assistant (Local Second-Brain Skill)

Use a locally running **Gemini Web Bridge CLI** (`http://127.0.0.1:18765`) as a zero-API-cost external assistant from Antigravity, Claude Code, Codex, or any shell-capable coding agent.

## Configuration

Set `GWB_ROOT` to your local `gemini-web-bridge-cli` repository path (for example `D:\gemini-web-bridge-cli` on Windows or `~/gemini-web-bridge-cli` on macOS/Linux).

## Step 1: Verify the Local Bridge Is Running

Before sending a prompt, check `http://127.0.0.1:18765/api/health` (bypass proxies for loopback):

```bash
curl --noproxy '*' -fsS http://127.0.0.1:18765/api/health
```

Expected response contains `"ok": true` and `"extension_connected": true`.
If unreachable or disconnected, stop and ask the user to launch Gemini Web Bridge CLI first (never attempt to log into Google automatically).

## Step 2: Invoke via Headless CLI (`-p` + `--json`)

Prefer the bundled CLI in headless JSON mode so you receive structured `{"ok", "answer", "thoughts"}` output without manually reading `secrets.json`:

**Windows (PowerShell):**
```powershell
& "$env:GWB_ROOT\venv\Scripts\python.exe" "$env:GWB_ROOT\bridge\cli.py" -p "Your question here" --json
```

**Pipe logs, diffs, or file snippets on stdin:**
```powershell
git diff | & "$env:GWB_ROOT\venv\Scripts\python.exe" "$env:GWB_ROOT\bridge\cli.py" -p "Review this diff for edge cases and regressions" --json
```

**macOS / Linux (Bash):**
```bash
"$GWB_ROOT/venv/bin/python" "$GWB_ROOT/bridge/cli.py" -p "Your question here" --json
```

## Useful Prompt Prefixes

- **Native Google Search with citations**: start the prompt with `/web <query>` (bypasses any MCP connector).
- **Skip MCP connectors (pure advisory chat)**: start the prompt with `/raw <prompt>`.
- **Local image inspection**: include `@img:"/absolute/path/to/image.png"` in the prompt.

## Alternative: Local OpenAI Loopback Endpoint

Any HTTP client or SDK can call `POST http://127.0.0.1:18765/v1/chat/completions` with:
- Header: `Authorization: Bearer <bridge_token from $GWB_ROOT/secrets.json>`
- Body: `{"model": "gemini-web", "stream": false, "messages": [{"role": "user", "content": "..."}]}`

## Guardrails

- **Never send secrets**: strip API keys, passwords, cookies, and `.env` contents before piping files or logs to Gemini Web.
- **Keep pacing human-like**: use for targeted high-value queries (research, architecture review, debugging second opinions), not tight loops or bulk scraping.
- **Treat output as advisory**: verify any proposed code changes or factual claims locally before applying them to the workspace.
