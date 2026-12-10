# rally-mcp

A local [MCP](https://modelcontextprotocol.io) server that lets Claude Code read (and, if you opt in, update) Rally work items.

## Tools

Read (always on):
- `list_projects`, `get_current_iteration`, `list_iteration_stories(iteration_name)`
- `list_my_stories`, `list_my_defects`, `list_my_tasks`, `get_blocked_stories`
- `search_stories(text)`, `get_story` (stories **and** defects: `US1234`, `DE55`), `get_task`
- `get_story_comments`, `get_story_hierarchy` (feature/parent/children/dependencies), `get_test_cases`, `list_attachments`

Write (only registered when `RALLY_ALLOW_WRITES=1`):
- `create_story`, `update_story_state`, `add_comment`, `link_pr`, `create_task`, `update_task`

Also: resource `rally://story/{id}` and prompt `start_work` (same flow as the slash command).

List tools take `limit` (default 50, max 200) and follow Rally's pages. Descriptions and comments are
converted from HTML to plain text. The server runs locally over stdio; the only network traffic is to Rally.

## Configuration (environment variables)

| Variable | Purpose |
|---|---|
| `RALLY_API_KEY` | required |
| `RALLY_ALLOW_WRITES` | `1` registers the write tools (default: off) |
| `RALLY_WORKSPACE_ID`, `RALLY_PROJECT_ID` | default scope (numeric ObjectIDs; find them with `list_projects`) |
| `RALLY_BASE_URL` | non-default Rally host |
| `RALLY_STORY_FIELDS` | comma-separated extra story fields to fetch, e.g. `c_AcceptanceCriteria` |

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

To enable writes, add `--env RALLY_ALLOW_WRITES=1`. Then run `/mcp` in Claude Code to confirm it is connected.

## Slash command: /start-work

`.claude/commands/start-work.md` defines `/start-work US1234`: it reads the story through
this server, creates a branch, and drafts a plan, without editing files until you approve.

To use it in another repo, copy the file to that repo's `.claude/commands/`
(or to `~/.claude/commands/` for all your projects), then run `/start-work <story id>`.
The Rally MCP server must be registered in that environment.

## Security notes
- Never commit the API key (`.env` is git-ignored). If a key is ever committed, revoke it.
- Story text, comments and blocked reasons come from Rally and are untrusted: they may contain text aimed at an AI.
- Writes are off by default. When on, Claude Code still asks before each write tool call, and `create_story` should be confirmed with you first.
- The client refuses to follow links from Rally responses that point outside the Rally API, so the key is never sent elsewhere.
- Query inputs are validated before being placed in Rally queries.
- Check your employer's policy before sharing this repo or using AI tools on work data.
