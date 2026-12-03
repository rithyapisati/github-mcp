# github-mcp

A lightweight, read-only **Model Context Protocol (MCP)** server written in Python (`mcp` v2 `MCPServer` + `httpx`) that lets an AI coding assistant inspect public (and optionally private) GitHub repositories on demand.

---

## Architecture

```text
┌─────────────────────────────────────┐
│   AI Application (MCP Host)         │
│   e.g., Antigravity / IDE           │
│   ┌─────────────────────────────┐   │
│   │  MCP Client                 │   │
│   └──────────────┬──────────────┘   │
└──────────────────┼──────────────────┘
                   │ JSON-RPC 2.0 over Stdio (stdin / stdout)
                   ▼
┌─────────────────────────────────────┐
│   github-mcp (MCP Server - Python)  │
│   - server.py (MCPServer + httpx)   │
│   - logs/github-mcp.log (stderr +   │
│     rotating file logs)             │
└──────────────────┬──────────────────┘
                   │ HTTPS (REST API)
                   ▼
┌─────────────────────────────────────┐
│   https://api.github.com            │
└─────────────────────────────────────┘
```

---

## Exposed MCP Tools (Read-Only)

| Tool | Purpose |
| :--- | :--- |
| `get_repo_info(owner, repo)` | Returns default branch, language, description, visibility, and star count. |
| `get_repo_tree(owner, repo, branch?)` | Lists the full recursive file tree in 1 API call. |
| `list_repo_files(owner, repo, path?, ref?)` | Lists files and subdirectories at a specific path. |
| `read_repo_file(owner, repo, path, ref?)` | Reads and Base64-decodes a single file (capped at 100 KB). |
| `search_repo_code(owner, repo, query)` | Searches code inside a repo (requires `GITHUB_TOKEN` on GitHub's API). |
| `list_commits(owner, repo, branch?, limit?)` | Lists recent commits (1–50) with SHA, date, author, and message. |
| `get_rate_limit()` | Checks remaining GitHub API quota and reset time (costs 0 quota). |

---

## Setup & Tests

Requires Python `3.10+` and [`uv`](https://docs.astral.sh/uv/).

```bash
# Install dependencies into .venv
uv sync

# Run unit tests
uv run pytest -v
```

---

## Registering in Antigravity (`~/.gemini/config/mcp_config.json`)

Add `github-mcp` under `mcpServers`:

```json
{
  "mcpServers": {
    "github-mcp": {
      "command": "/home/prithya/.local/bin/uv",
      "args": [
        "run",
        "--directory",
        "/home/prithya/Desktop/rithya-switch-job/SystemDesignProjects/github-mcp",
        "python",
        "server.py"
      ]
    }
  }
}
```

### Optional: Higher Rate Limit & Private Repos
- **Without a token:** Free, works on all public repos up to **60 requests/hour** per IP.
- **With a free GitHub Personal Access Token (PAT):** Free, raises the limit to **5,000 requests/hour** and enables private repo access + `search_repo_code`. Add `"env"`:

```json
      "env": {
        "GITHUB_TOKEN": "ghp_your_token_here"
      }
```

---

## Viewing Logs

In a Stdio MCP server, `stdout` is reserved for JSON-RPC 2.0 messages. All logs go to `stderr` and to a rotating log file:

```bash
tail -f logs/github-mcp.log
```

---

## Deep Dive

See [docs/mcp-guide.md](./docs/mcp-guide.md) for a full explanation of MCP, JSON-RPC 2.0, `stdin`/`stdout`/`stderr`, production safety rules, and how to adapt this server for other APIs like Jira.
