# Experimental local workspace agent for T3 Code

This optional ACP adapter lets T3 use the model selected in the dedicated Gemini Web browser. Start the bridge and make sure its selected browser profile is connected. Add a local ACP provider in T3, with the Python executable from this project's virtual environment as the command and the absolute path of `integration/t3_acp.py` as its argument. Select that provider in a T3 project. Ordinary prompts remain text chat. Send `/agent your task` to opt this conversation into the experimental workspace mode; send `/chat` to return to text chat. The adapter uses the session's working directory as the workspace.

The model can list directories, search and read text files, propose exact text edits or new files, and run shell commands. File edits and commands are surfaced through ACP permission requests; the client controls the approval mode and may automatically approve them in a full-access mode. Tools execute locally without exposing a local shell through an Internet tunnel.

## Boundaries and limitations

- Prompts, relevant file excerpts and command output are sent to the selected Google account. Conversation history for this provider is stored in `integration/sessions/`, which must remain private. Other providers' chats are not imported automatically.
- Built-in file tools stay within the workspace and exclude common credential names, but this is a best-effort filter, not a complete secret detector. Approved shell commands run as the local user and are **not sandboxed**; review them carefully.
- The adapter opens a separate web chat for every model step to avoid mixing T3 sessions. Multi-step tasks use multiple web requests and can consume significant web quota. The adapter bounds retained conversation and tool-result context; older context can be omitted.
- This is an experimental text-based tool protocol. Web UI changes and models that do not follow its JSON format can prevent tool use. Images, interactive terminals, parallel agents and full feature parity with established coding agents are not supported.
- Account changes require a new T3 session. A failed new-chat operation stops before sending the next prompt. Each profile should use its own dedicated browser profile.

Run the isolated protocol and workspace tests with `python -m pytest tests/test_t3_agent.py tests/test_local_integration.py`. They use a fake local bridge and temporary projects, not a Google account.
