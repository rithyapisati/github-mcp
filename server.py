"""Read-only GitHub MCP Server built with FastMCP and httpx.

Communicates over Stdio using JSON-RPC 2.0.
All logs go to stderr so stdout remains a clean JSON-RPC stream.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

# IMPORTANT: In a Stdio MCP server, stdout is reserved for JSON-RPC 2.0 messages.
# Always log to stderr and/or a log file!
# Ensure the log directory exists before configuring RotatingFileHandler.
LOG_DIR = Path(__file__).resolve().parent / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

# Configure dual logging: stderr (for the MCP host) and a rotating file (for debugging).
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stderr),
        RotatingFileHandler(
            LOG_DIR / "github-mcp.log",
            maxBytes=1_000_000,  # 1 MB per file
            backupCount=3,
            encoding="utf-8",
        ),
    ],
)
logger = logging.getLogger("github-mcp")

GITHUB_API_BASE = "https://api.github.com"
MAX_FILE_BYTES = 100_000  # 100 KB cap to protect the AI context window
# Allowlist regex for GitHub owner/repo names to prevent path traversal or query injection.
VALID_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+$")

# Register the MCP server instance; FastMCP auto-generates JSON schemas from type hints & docstrings.
mcp = MCPServer("github-mcp")


def _validate_slug(value: str, field_name: str) -> str:
    """Ensure owner/repo names are valid GitHub slugs and cannot alter the API path."""
    cleaned = value.strip()
    if not cleaned or cleaned in {".", ".."} or not VALID_SLUG_RE.match(cleaned):
        raise ValueError(f"Invalid {field_name}: '{value}'. Only letters, numbers, '.', '_', '-' are allowed.")
    return cleaned


def _build_headers() -> dict[str, str]:
    """Build GitHub REST API headers, adding Bearer auth if GITHUB_TOKEN is set."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "github-mcp-server/0.1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    # Optional PAT raises unauthenticated rate limit from 60 req/hr to 5,000 req/hr.
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _format_github_error(response: httpx.Response, context: str) -> str:
    """Turn GitHub HTTP errors into clear, actionable messages."""
    status = response.status_code
    remaining = response.headers.get("X-RateLimit-Remaining")
    reset_epoch = response.headers.get("X-RateLimit-Reset")

    if status == 404:
        return f"Not found ({context}). Check that the owner, repo, branch, and path exist and are public."
    if status == 403 and remaining == "0":
        return (
            f"GitHub API rate limit exceeded (reset epoch: {reset_epoch}). "
            "Set GITHUB_TOKEN in mcp_config.json env for 5,000 requests/hour."
        )
    if status == 401:
        return "GitHub API returned 401 Unauthorized. Check your GITHUB_TOKEN."

    try:
        detail = response.json().get("message", response.text)
    except Exception:
        detail = response.text
    return f"GitHub API error {status} ({context}): {detail}"


async def _github_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | list[Any]:
    """Perform an async GET request against the GitHub REST API."""
    url = f"{GITHUB_API_BASE}{path}"
    # 15s timeout prevents hung network calls from stalling the MCP stdio event loop.
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.get(url, headers=_build_headers(), params=params)
        if response.status_code >= 400:
            raise RuntimeError(_format_github_error(response, path))
        return response.json()


@mcp.tool()
async def get_repo_info(owner: str, repo: str) -> str:
    """Get basic metadata for a GitHub repository (default branch, language, description)."""
    logger.info("MCP tool called: get_repo_info(owner=%s, repo=%s)", owner, repo)
    try:
        owner = _validate_slug(owner, "owner")
        repo = _validate_slug(repo, "repo")
        data = await _github_get(f"/repos/{owner}/{repo}")
        assert isinstance(data, dict)
        return (
            f"Repository: {data.get('full_name')}\n"
            f"Description: {data.get('description') or 'None'}\n"
            f"Default branch: {data.get('default_branch')}\n"
            f"Primary language: {data.get('language') or 'Unknown'}\n"
            f"Visibility: {data.get('visibility')}\n"
            f"Stars: {data.get('stargazers_count')}"
        )
    except Exception as exc:
        logger.warning("get_repo_info failed for %s/%s: %s", owner, repo, exc)
        return f"Error: {exc}"


@mcp.tool()
async def get_repo_tree(owner: str, repo: str, branch: str | None = None) -> str:
    """List the full recursive file tree of a repository in a single API call."""
    logger.info("MCP tool called: get_repo_tree(owner=%s, repo=%s, branch=%s)", owner, repo, branch)
    try:
        owner = _validate_slug(owner, "owner")
        repo = _validate_slug(repo, "repo")
        # Fetch the repository's default branch if the caller didn't specify one.
        target_branch = branch
        if not target_branch:
            repo_data = await _github_get(f"/repos/{owner}/{repo}")
            assert isinstance(repo_data, dict)
            target_branch = str(repo_data.get("default_branch", "main"))

        tree_data = await _github_get(
            f"/repos/{owner}/{repo}/git/trees/{target_branch}",
            params={"recursive": "1"},
        )
        assert isinstance(tree_data, dict)
        entries = tree_data.get("tree", [])
        lines = [
            f"{'[DIR] ' if item.get('type') == 'tree' else '[FILE]'} {item.get('path')}"
            for item in entries
        ]
        truncated_note = "\n(Note: tree truncated by GitHub API due to repo size.)" if tree_data.get("truncated") else ""
        return f"Tree for {owner}/{repo}@{target_branch} ({len(lines)} items):\n" + "\n".join(lines) + truncated_note
    except Exception as exc:
        logger.warning("get_repo_tree failed for %s/%s: %s", owner, repo, exc)
        return f"Error: {exc}"


@mcp.tool()
async def list_repo_files(owner: str, repo: str, path: str = "", ref: str | None = None) -> str:
    """List files and subdirectories inside a specific repository path."""
    logger.info("MCP tool called: list_repo_files(owner=%s, repo=%s, path=%s, ref=%s)", owner, repo, path, ref)
    try:
        owner = _validate_slug(owner, "owner")
        repo = _validate_slug(repo, "repo")
        clean_path = path.strip("/")
        api_path = f"/repos/{owner}/{repo}/contents/{clean_path}" if clean_path else f"/repos/{owner}/{repo}/contents"
        params = {"ref": ref} if ref else None
        data = await _github_get(api_path, params=params)

        # GitHub's /contents endpoint returns a dict for a single file, or a list for a directory.
        if isinstance(data, dict):
            return f"'{clean_path}' is a file ({data.get('size')} bytes). Use read_repo_file to view it."

        lines = []
        for item in data:
            kind = "[DIR] " if item.get("type") == "dir" else "[FILE]"
            size = f" ({item.get('size')} bytes)" if item.get("type") == "file" else ""
            lines.append(f"{kind} {item.get('path')}{size}")
        return "\n".join(lines) if lines else "(Empty directory)"
    except Exception as exc:
        logger.warning("list_repo_files failed for %s/%s/%s: %s", owner, repo, path, exc)
        return f"Error: {exc}"


@mcp.tool()
async def read_repo_file(owner: str, repo: str, path: str, ref: str | None = None) -> str:
    """Read the text content of a single file in a GitHub repository."""
    logger.info("MCP tool called: read_repo_file(owner=%s, repo=%s, path=%s, ref=%s)", owner, repo, path, ref)
    try:
        owner = _validate_slug(owner, "owner")
        repo = _validate_slug(repo, "repo")
        clean_path = path.strip("/")
        params = {"ref": ref} if ref else None
        data = await _github_get(f"/repos/{owner}/{repo}/contents/{clean_path}", params=params)
        assert isinstance(data, dict)

        if data.get("type") != "file":
            return f"Error: '{clean_path}' is not a file (type={data.get('type')})."

        # Guard against reading huge/binary files that would overflow the LLM's context window.
        size = int(data.get("size", 0))
        if size > MAX_FILE_BYTES:
            return f"Error: '{clean_path}' is {size} bytes, exceeding the {MAX_FILE_BYTES}-byte safety limit."

        # GitHub returns file contents base64-encoded; decode safely as UTF-8.
        encoded = data.get("content", "")
        raw_bytes = base64.b64decode(encoded)
        return raw_bytes.decode("utf-8", errors="replace")
    except Exception as exc:
        logger.warning("read_repo_file failed for %s/%s/%s: %s", owner, repo, path, exc)
        return f"Error: {exc}"


@mcp.tool()
async def search_repo_code(owner: str, repo: str, query: str) -> str:
    """Search for code matching a query inside a repository (requires GITHUB_TOKEN on GitHub API)."""
    logger.info("MCP tool called: search_repo_code(owner=%s, repo=%s, query=%s)", owner, repo, query)
    try:
        owner = _validate_slug(owner, "owner")
        repo = _validate_slug(repo, "repo")
        data = await _github_get(
            "/search/code",
            params={"q": f"{query} repo:{owner}/{repo}", "per_page": 20},
        )
        assert isinstance(data, dict)
        items = data.get("items", [])
        if not items:
            return f"No matches for '{query}' in {owner}/{repo}."
        return "\n".join(f"- {item.get('path')}" for item in items)
    except Exception as exc:
        logger.warning("search_repo_code failed for %s/%s: %s", owner, repo, exc)
        return (
            f"Error: {exc}\n"
            "Tip: GitHub's /search/code endpoint requires authentication. "
            "If you don't have GITHUB_TOKEN set, use get_repo_tree + read_repo_file instead."
        )


@mcp.tool()
async def list_commits(owner: str, repo: str, branch: str | None = None, limit: int = 20) -> str:
    """List recent commits for a repository (clamped to 1..50 commits)."""
    logger.info("MCP tool called: list_commits(owner=%s, repo=%s, branch=%s, limit=%s)", owner, repo, branch, limit)
    try:
        owner = _validate_slug(owner, "owner")
        repo = _validate_slug(repo, "repo")
        # Clamp limit to [1, 50] to keep responses concise and within GitHub's pagination bounds.
        safe_limit = max(1, min(limit, 50))
        params: dict[str, Any] = {"per_page": safe_limit}
        if branch:
            params["sha"] = branch

        data = await _github_get(f"/repos/{owner}/{repo}/commits", params=params)
        assert isinstance(data, list)
        if not data:
            return f"No commits found for {owner}/{repo}."

        lines = []
        for item in data:
            sha = str(item.get("sha", ""))[:7]
            commit = item.get("commit", {})
            author_info = commit.get("author", {})
            author_name = author_info.get("name", "Unknown")
            date = author_info.get("date", "")
            message = str(commit.get("message", "")).splitlines()[0] if commit.get("message") else ""
            lines.append(f"{sha} | {date} | {author_name} | {message}")
        return "\n".join(lines)
    except Exception as exc:
        logger.warning("list_commits failed for %s/%s: %s", owner, repo, exc)
        return f"Error: {exc}"


@mcp.tool()
async def get_rate_limit() -> str:
    """Check your current GitHub REST API rate-limit quota (does not consume quota)."""
    logger.info("MCP tool called: get_rate_limit()")
    try:
        data = await _github_get("/rate_limit")
        assert isinstance(data, dict)
        core = data.get("resources", {}).get("core", {})
        limit = core.get("limit", "?")
        remaining = core.get("remaining", "?")
        reset_epoch = core.get("reset")
        reset_str = (
            datetime.fromtimestamp(int(reset_epoch), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            if reset_epoch
            else "Unknown"
        )
        return f"GitHub Core API Quota: {remaining}/{limit} remaining (resets at {reset_str})"
    except Exception as exc:
        logger.warning("get_rate_limit failed: %s", exc)
        return f"Error: {exc}"


def main() -> None:
    logger.info("Starting github-mcp server over stdio...")
    # Stdio transport: Antigravity/IDE spawns this script and exchanges JSON-RPC over stdin/stdout.
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
