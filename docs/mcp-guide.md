# MCP (Model Context Protocol) Engineering Guide

## 1. What is MCP?

**MCP (Model Context Protocol)** is an open standard built on **JSON-RPC 2.0** that standardizes how AI applications connect to external tools and data sources.

Before MCP, connecting $M$ AI applications to $N$ tools (GitHub, Jira, Postgres, Slack) required $M \times N$ custom integrations. MCP replaces that with one shared protocol.

### The 3 Core Components
1. **MCP Host:** The user-facing AI app or IDE (e.g., Antigravity, Claude Desktop, Cursor).
2. **MCP Client:** The protocol connector inside the Host that maintains a 1:1 session with a server.
3. **MCP Server:** A lightweight process (like `server.py`) that exposes capabilities to the Host.

### The 3 Primitives an MCP Server Can Expose
- **Tools:** Executable actions the model can invoke (e.g., `read_repo_file`).
- **Resources:** Read-only data endpoints identified by URI.
- **Prompts:** Reusable prompt templates.

---

## 2. Why JSON-RPC 2.0?

A common misconception is comparing JSON-RPC 2.0 to HTTP or SSE:
- **JSON-RPC 2.0** is the **message format** (what the JSON envelope looks like).
- **Stdio / Streamable HTTP** are **transports** (how the bytes travel).

MCP chose **JSON-RPC 2.0** over REST because:
1. **Transport-agnostic:** A local MCP server runs as a child process over `stdin`/`stdout` pipes without opening any network port or running an HTTP server. JSON-RPC 2.0 is one JSON line per message, so it works identically over `stdin`/`stdout` and over HTTP.
2. **Two-way communication:** Servers can send notifications back to the client (e.g., tool list updates or progress), not just passive request/response.
3. **Why not SSE alone?** Server-Sent Events (SSE) are one-way (server → client) only; the client cannot send requests back over SSE.
4. **Proven in IDEs:** Microsoft's Language Server Protocol (LSP) proved JSON-RPC 2.0 over Stdio works reliably across editors.

---

## 3. Local Stdio (`stdin`, `stdout`, `stderr`)

`stdin`, `stdout`, and `stderr` are OS-level streams (not C/C++ libraries):
- **`stdin`:** Antigravity writes JSON-RPC requests into the server's input stream.
- **`stdout`:** The server writes JSON-RPC responses back to Antigravity.
- **`stderr`:** Reserved for diagnostics and logs.

> **Critical rule:** Never `print()` debug messages to `stdout` in a Stdio MCP server—doing so corrupts the JSON-RPC stream. Always log to `stderr` and/or a log file (`RotatingFileHandler`).

---

## 4. Production Rules Applied in `github-mcp`

1. **Least privilege:** Only read-only tools are exposed (`GET` requests only; no push/delete).
2. **Input validation (`_validate_slug`):** Rejects malformed `owner`/`repo` strings (e.g., `../admin`) before building GitHub API URLs.
3. **Context window protection:** Caps `read_repo_file` at `100,000` bytes and provides `get_repo_tree` so the AI inspects structure before reading files.
4. **Explicit timeouts:** Uses `httpx.AsyncClient(timeout=15.0)` so hung network calls do not stall the server.
5. **No hardcoded secrets:** Optional `GITHUB_TOKEN` is read from environment variables.
6. **Observability:** Uses `RotatingFileHandler` (`logs/github-mcp.log`, 1 MB × 3 backups) + `stderr`.

---

## 5. Adapting This Pattern for Another Service (e.g., Jira)

To build a Jira MCP server with both read and write tools:
1. Update `_build_headers()` to target `https://<org>.atlassian.net/rest/api/3` using `JIRA_EMAIL` and `JIRA_API_TOKEN` from `os.environ`.
2. Add a `_jira_request(method, path, json_body)` helper supporting `GET`, `POST`, and `PUT`.
3. Expose scoped tools:
   - Read: `search_issues(jql)`, `get_issue(issue_key)`
   - Write: `create_issue(...)`, `add_comment(issue_key, body)`
4. For write tools, enforce strict input validation, audit logging, and avoid exposing destructive endpoints like `delete_project`.
