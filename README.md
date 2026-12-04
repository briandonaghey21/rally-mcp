# rally-mcp

A local, read-only [MCP](https://modelcontextprotocol.io) server that lets Claude Code read Rally user stories.

Tools:
- `list_my_stories(owner_email, state="")`
- `get_story(formatted_id)` — description, notes, tasks

It runs locally over stdio (no hosting). The only network traffic is to Rally.

## Setup (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
pytest
```

## Try it without Claude

```powershell
$env:RALLY_API_KEY = "<your key>"
mcp dev server.py
```

## Register with Claude Code

```powershell
claude mcp add rally --env RALLY_API_KEY=<your key> -- "$PWD\.venv\Scripts\python.exe" "$PWD\server.py"
```

Then run `/mcp` in Claude Code to confirm it is connected.

## Security notes
- Never commit the API key (`.env` is git-ignored). If a key is ever committed, revoke it.
- Story text comes from Rally and is untrusted: it may contain text aimed at an AI. Keep tools read-only unless you add confirmation for writes.
- Query inputs are validated before being placed in Rally queries.
- Check your employer's policy before sharing this repo or using AI tools on work data.
