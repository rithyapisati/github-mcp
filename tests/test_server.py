"""Unit tests for the GitHub MCP server.

Note: These tests mock `_github_get` (our HTTP call to api.github.com) so they
run offline in <1 second without hitting GitHub's rate limit.
"""

import base64
from unittest.mock import AsyncMock, patch

import pytest

import server


@pytest.mark.asyncio
async def test_read_repo_file_decodes_base64():
    """Verify read_repo_file decodes GitHub's Base64 file payload back into plain text."""
    sample_text = "public class TokenBucket {}"
    # GitHub's Contents API always returns file contents Base64-encoded.
    encoded = base64.b64encode(sample_text.encode("utf-8")).decode("ascii")

    mock_payload = {
        "type": "file",
        "size": len(sample_text),
        "content": encoded,
    }

    # Replace the real network call with a fake response for this test.
    with patch("server._github_get", new=AsyncMock(return_value=mock_payload)):
        result = await server.read_repo_file("octocat", "demo", "TokenBucket.java")

    assert result == sample_text


@pytest.mark.asyncio
async def test_read_repo_file_rejects_oversized_file():
    """Verify files larger than 100 KB are blocked to protect the AI context window."""
    mock_payload = {
        "type": "file",
        "size": 500_000,
        "content": "",
    }

    with patch("server._github_get", new=AsyncMock(return_value=mock_payload)):
        result = await server.read_repo_file("octocat", "demo", "huge.bin")

    assert "exceeding the" in result


@pytest.mark.asyncio
async def test_get_repo_tree_formats_entries():
    """Verify get_repo_tree fetches the default branch first, then formats [DIR]/[FILE] lines."""
    # side_effect returns 2 fake API responses in order:
    # 1st call -> /repos/{owner}/{repo} (to discover default_branch)
    # 2nd call -> /repos/{owner}/{repo}/git/trees/{branch}?recursive=1
    with patch(
        "server._github_get",
        new=AsyncMock(
            side_effect=[
                {"default_branch": "main"},
                {
                    "truncated": False,
                    "tree": [
                        {"type": "tree", "path": "src"},
                        {"type": "blob", "path": "src/App.java"},
                    ],
                },
            ]
        ),
    ):
        result = await server.get_repo_tree("octocat", "demo")

    assert "[DIR]  src" in result
    assert "[FILE] src/App.java" in result


@pytest.mark.asyncio
async def test_invalid_owner_slug_is_rejected():
    """Verify path-traversal characters like '../' in owner/repo are blocked before any API call."""
    result = await server.get_repo_info("octocat/../admin", "demo")
    assert "Invalid owner" in result


@pytest.mark.asyncio
async def test_list_commits_formats_commit_lines():
    """Verify list_commits formats short SHA, date, author, and first line of commit message."""
    mock_commits = [
        {
            "sha": "abcdef1234567890",
            "commit": {
                "author": {"name": "Rithya", "date": "2026-12-01T10:00:00Z"},
                "message": "Initial commit\n\nExtra details",
            },
        }
    ]
    with patch("server._github_get", new=AsyncMock(return_value=mock_commits)):
        result = await server.list_commits("octocat", "demo")

    assert "abcdef1 | 2026-12-01T10:00:00Z | Rithya | Initial commit" == result


@pytest.mark.asyncio
async def test_get_rate_limit_formats_quota():
    """Verify get_rate_limit formats remaining/limit and UTC reset time."""
    mock_rate = {
        "resources": {
            "core": {"limit": 60, "remaining": 55, "reset": 1700000000}
        }
    }
    with patch("server._github_get", new=AsyncMock(return_value=mock_rate)):
        result = await server.get_rate_limit()

    assert "55/60 remaining" in result
    assert "UTC" in result
