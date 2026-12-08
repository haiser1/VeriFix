"""Repository URL helpers shared by integrations, GitOps, and the PR client."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class RepoUrlError(ValueError):
    """Raised when a repository URL or slug is not a GitHub owner/repo pair."""


def normalize_repo_slug(value: str) -> str:
    """Return ``owner/repo`` for a GitHub slug, HTTPS, SSH, or scp-style URL."""
    candidate = value.strip()
    if not candidate:
        raise RepoUrlError("Repository URL is empty")

    bare = candidate.removesuffix(".git")
    if _SLUG_RE.fullmatch(bare):
        return bare

    if candidate.startswith("git@"):
        host_and_path = candidate[4:]
        if ":" not in host_and_path:
            raise RepoUrlError(f"Invalid repository URL: {value}")
        host, path = host_and_path.split(":", 1)
    else:
        parsed = urlsplit(candidate)
        if parsed.scheme not in {"https", "ssh"} or not parsed.hostname:
            raise RepoUrlError(f"Unsupported repository URL: {value}")
        host = parsed.hostname
        path = parsed.path

    if host.lower() != "github.com":
        raise RepoUrlError(f"Not a GitHub repository: {value}")
    slug = path.strip("/").removesuffix(".git")
    if not _SLUG_RE.fullmatch(slug):
        raise RepoUrlError(f"Invalid GitHub repository slug: {slug}")
    return slug


def repo_clone_url(value: str) -> str:
    """Return a cloneable URL, expanding a bare ``owner/repo`` slug."""
    candidate = value.strip()
    if candidate.startswith("git@") or "://" in candidate:
        return candidate
    return f"https://github.com/{normalize_repo_slug(candidate)}.git"
