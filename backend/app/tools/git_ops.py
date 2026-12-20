"""Bounded, shell-free Git operations for incident remediation.

All commands are executed with ``asyncio.create_subprocess_exec`` (no shell),
validated refs/URLs, a hard timeout, and workspace-root confinement. Pushes are
restricted to ``fix/sre-copilot-*`` branches and never target ``main``/``master``.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig
from app.core.repo import RepoUrlError, repo_clone_url
from app.ingestion.scrubber import scrub_text
from app.sandbox.project_detector import ARTIFACT_DIR as ARTIFACT_DIR_NAME

_BRANCH_PREFIX = "fix/sre-copilot-"
# Sandbox artifacts (isolated reproduction test, JUnit reports) live here. The
# per-run clone under ``workspace_root`` is ephemeral and never pushed, and this
# directory is excluded from every commit and diff, so no cleanup is required.
_ARTIFACT_DIR = f"{ARTIFACT_DIR_NAME}/"
_SAFE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^@{}-]{0,199}$")
_SAFE_INCIDENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_BRANCH = re.compile(r"^(?:fix/sre-copilot-|fix/verifix-)[A-Za-z0-9._-]{1,80}$")
_SAFE_REMOTE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SCP_URL = re.compile(r"^git@(?P<host>[A-Za-z0-9.-]+):(?P<path>[A-Za-z0-9._~/-]+)$")
_BLAME_HEADER = re.compile(r"^[0-9a-f]{40} \d+ \d+")


class GitError(RuntimeError):
    """Raised when a Git operation is rejected or fails."""


@dataclass(frozen=True)
class RepositoryInfo:
    path: str
    repo_url: str
    base_commit: str
    resolved_commit: str


@dataclass(frozen=True)
class GitCommit:
    sha: str
    author: str
    date: datetime | None
    message: str


@dataclass(frozen=True)
class BlameLine:
    commit: str
    author: str
    author_time: datetime | None
    summary: str
    line_number: int
    content: str


def validate_repo_url(repo_url: str, settings: Settings) -> None:
    if not repo_url or len(repo_url) > 500:
        raise GitError("Repository URL is empty or too long")
    if any(character in repo_url for character in "\n\r\t "):
        raise GitError("Repository URL contains whitespace or control characters")

    scp_match = _SCP_URL.fullmatch(repo_url)
    if scp_match is not None:
        host = scp_match.group("host").lower()
        if host not in settings.allowed_git_host_list:
            raise GitError(f"Repository host is not allowed: {host}")
        if scp_match.group("path").startswith("-"):
            raise GitError("Repository path is not allowed")
        return

    parsed = urlsplit(repo_url)
    scheme = parsed.scheme.lower()
    if scheme == "file":
        if not settings.allow_local_repos:
            raise GitError("Local repository URLs are disabled")
        if not parsed.path:
            raise GitError("Local repository URL is missing a path")
        return
    if scheme not in {"https", "ssh"}:
        raise GitError(f"Unsupported repository URL scheme: {scheme or '<none>'}")
    if parsed.password:
        raise GitError("Credentials must not be embedded in repository URLs")
    if scheme == "https" and parsed.username:
        raise GitError("Credentials must not be embedded in repository URLs")
    if scheme == "ssh" and parsed.username not in {None, "git"}:
        raise GitError("SSH repository URLs must use the git user")
    host = parsed.hostname.lower() if parsed.hostname else ""
    if host not in settings.allowed_git_host_list:
        raise GitError(f"Repository host is not allowed: {host or '<none>'}")
    path = unquote(parsed.path).lstrip("/")
    if not path or path.startswith("-"):
        raise GitError("Repository path is not allowed")


def _to_https_url(repo_url: str) -> str:
    if repo_url.startswith("git@"):
        host_and_path = repo_url[4:]
        host, path = host_and_path.split(":", 1)
        return f"https://{host}/{path}"
    parsed = urlsplit(repo_url)
    if parsed.scheme == "ssh" and parsed.hostname:
        return f"https://{parsed.hostname}{parsed.path}"
    return repo_url


def _iso_datetime(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class GitOps:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def clone(
        self,
        repo_url: str | None,
        dest: str | Path,
        base_commit: str | None = None,
        config: ResolvedProjectConfig | None = None,
    ) -> RepositoryInfo:
        source_url = repo_url or (config.repo_url if config is not None else None)
        if not source_url:
            raise GitError("Repository URL is required for clone")
        try:
            clone_url = repo_clone_url(source_url)
        except RepoUrlError as exc:
            raise GitError(str(exc)) from exc
        validate_repo_url(clone_url, self._settings)
        destination, base = await asyncio.to_thread(
            self._prepare_clone_destination, dest, base_commit
        )

        await self._git(["init", "-q", str(destination)])
        await self._git(["-C", str(destination), "remote", "add", "origin", clone_url])
        await self._git(
            ["-C", str(destination), "config", "user.name", self._settings.git_author_name]
        )
        await self._git(
            ["-C", str(destination), "config", "user.email", self._settings.git_author_email]
        )
        await self._git(["-C", str(destination), "config", "advice.detachedHead", "false"])
        token = config.vcs.token if config is not None else None
        with self._git_credentials(clone_url, token) as (fetch_url, environment):
            await self._git(
                ["-C", str(destination), "fetch", "-q", "--depth", "1", fetch_url, base],
                env=environment,
            )
        await self._git(["-C", str(destination), "checkout", "-q", "--detach", "FETCH_HEAD"])
        resolved = (await self._git(["-C", str(destination), "rev-parse", "HEAD"])).strip()

        return RepositoryInfo(
            path=str(destination),
            repo_url=clone_url,
            base_commit=base,
            resolved_commit=resolved,
        )

    async def log(self, repo_dir: str | Path, max_count: int = 20) -> list[GitCommit]:
        repo = self._workspace_repo(repo_dir)
        if not 1 <= max_count <= 200:
            raise GitError("max_count must be between 1 and 200")
        output = await self._git(
            [
                "-C",
                str(repo),
                "log",
                f"--max-count={max_count}",
                "--format=%H%x1f%an%x1f%aI%x1f%s",
            ]
        )
        commits: list[GitCommit] = []
        for line in output.splitlines():
            parts = line.split("\x1f")
            if len(parts) >= 4:
                commits.append(
                    GitCommit(
                        sha=parts[0],
                        author=parts[1],
                        date=_iso_datetime(parts[2]),
                        message="\x1f".join(parts[3:]),
                    )
                )
        return commits

    async def blame(
        self,
        repo_dir: str | Path,
        file_path: str,
        start_line: int,
        end_line: int,
    ) -> list[BlameLine]:
        repo = self._workspace_repo(repo_dir)
        relative = _safe_relative_path(file_path)
        if start_line < 1 or end_line < start_line or end_line - start_line > 200:
            raise GitError("Invalid blame line range")
        output = await self._git(
            [
                "-C",
                str(repo),
                "blame",
                "--line-porcelain",
                "-L",
                f"{start_line},{end_line}",
                "--",
                relative,
            ]
        )
        return _parse_blame(output)

    async def create_branch(
        self,
        repo_dir: str | Path,
        incident_id: str,
        config: ResolvedProjectConfig | None = None,
    ) -> str:
        repo = self._workspace_repo(repo_dir)
        if not _SAFE_INCIDENT_ID.fullmatch(incident_id):
            raise GitError("Incident id contains unsupported characters")
        prefix = (
            config.branch_prefix if config is not None and config.branch_prefix else _BRANCH_PREFIX
        )
        branch = f"{prefix}{incident_id[:8]}"
        if branch in {"main", "master", "fix/main", "fix/master"}:
            raise GitError("Refusing to create a protected branch")
        try:
            await self._git(["-C", str(repo), "checkout", "-q", "-b", branch])
        except GitError:
            await self._git(["-C", str(repo), "checkout", "-q", branch])
        return branch

    async def commit_all(self, repo_dir: str | Path, message: str) -> str:
        repo = self._workspace_repo(repo_dir)
        if not message.strip() or len(message) > 2000:
            raise GitError("Commit message is empty or too long")
        # `.verifix/` holds sandbox artifacts (the isolated reproduction test
        # and JUnit reports); it must never reach a commit or a PR.
        await self._git(["-C", str(repo), "add", "-A", "--", ".", f":(exclude){_ARTIFACT_DIR}"])
        await self._git(
            [
                "-C",
                str(repo),
                "-c",
                f"user.name={self._settings.git_author_name}",
                "-c",
                f"user.email={self._settings.git_author_email}",
                "commit",
                "-q",
                "-m",
                message,
            ]
        )
        return (await self._git(["-C", str(repo), "rev-parse", "HEAD"])).strip()

    async def diff(self, repo_dir: str | Path) -> str:
        repo = self._workspace_repo(repo_dir)
        return await self._git(
            ["-C", str(repo), "diff", "--no-ext-diff", "--", ".", f":(exclude){_ARTIFACT_DIR}"]
        )

    async def reset_tracked(
        self,
        repo_dir: str | Path,
        keep_paths: list[str] | None = None,
    ) -> None:
        """Discard tracked changes and remove untracked patch files.

        Reproduction tests that must survive between patch attempts are passed
        through ``keep_paths``; every path is repository-relative and validated.
        """
        repo = self._workspace_repo(repo_dir)
        normalized_keep = [_safe_relative_path(path) for path in (keep_paths or [])]
        await self._git(["-C", str(repo), "reset", "--hard", "-q", "HEAD"])
        clean_args = ["-C", str(repo), "clean", "-fdq"]
        for path in normalized_keep:
            clean_args.extend(["-e", path])
        await self._git(clean_args)

    async def push_branch(
        self,
        repo_dir: str | Path,
        branch: str,
        remote: str = "origin",
        config: ResolvedProjectConfig | None = None,
    ) -> None:
        repo = self._workspace_repo(repo_dir)
        allowed_prefix = (
            config.branch_prefix if config is not None and config.branch_prefix else None
        )
        is_allowed_custom = (
            allowed_prefix is not None
            and branch.startswith(allowed_prefix)
            and _SAFE_REF.fullmatch(branch) is not None
        )
        if (not _SAFE_BRANCH.fullmatch(branch) and not is_allowed_custom) or branch in {
            "main",
            "master",
        }:
            raise GitError(f"Refusing to push branch: {branch}")
        if not _SAFE_REMOTE.fullmatch(remote):
            raise GitError(f"Invalid remote name: {remote}")

        remote_url = (await self._git(["-C", str(repo), "remote", "get-url", remote])).strip()
        validate_repo_url(remote_url, self._settings)

        token = config.vcs.token if config is not None else None
        with self._git_credentials(remote_url, token) as (push_url, environment):
            await self._git(
                [
                    "-C",
                    str(repo),
                    "push",
                    "-q",
                    push_url,
                    f"HEAD:refs/heads/{branch}",
                ],
                env=environment,
            )

    @contextmanager
    def _git_credentials(
        self,
        remote_url: str,
        token: str | None = None,
    ) -> Iterator[tuple[str, dict[str, str]]]:
        token = token or ""
        target_url = _to_https_url(remote_url) if token else remote_url
        environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        askpass_dir: str | None = None
        if token and target_url.startswith("https://"):
            askpass_dir = tempfile.mkdtemp(prefix="verifix-askpass-")
            askpass = Path(askpass_dir) / "askpass.sh"
            askpass.write_text(
                "#!/bin/sh\n"
                'case "$1" in\n'
                '  Username*) printf "%s\\n" "x-access-token" ;;\n'
                '  Password*) printf "%s\\n" "$VERIFIX_GIT_TOKEN" ;;\n'
                "esac\n",
                encoding="utf-8",
            )
            askpass.chmod(0o700)
            environment["GIT_ASKPASS"] = str(askpass)
            environment["VERIFIX_GIT_TOKEN"] = token
        try:
            yield target_url, environment
        finally:
            if askpass_dir is not None:
                shutil.rmtree(askpass_dir, ignore_errors=True)

    def _prepare_clone_destination(
        self,
        dest: str | Path,
        base_commit: str | None,
    ) -> tuple[Path, str]:
        workspace_root = Path(self._settings.workspace_root).resolve()
        workspace_root.mkdir(parents=True, exist_ok=True)
        destination = Path(dest)
        if not destination.is_absolute():
            destination = workspace_root / destination
        destination = destination.resolve()
        if destination == workspace_root or not destination.is_relative_to(workspace_root):
            raise GitError(f"Clone destination must be inside {workspace_root}")

        base = (base_commit or self._settings.default_base_commit or "HEAD").strip()
        if not _SAFE_REF.fullmatch(base):
            raise GitError(f"Invalid base commit/ref: {base!r}")

        if destination.exists() and any(destination.iterdir()):
            raise GitError(f"Clone destination is not empty: {destination}")
        destination.mkdir(parents=True, exist_ok=True)
        return destination, base

    def _workspace_repo(self, repo_dir: str | Path) -> Path:
        workspace_root = Path(self._settings.workspace_root).resolve()
        repo = Path(repo_dir).resolve()
        if repo == workspace_root or not repo.is_relative_to(workspace_root):
            raise GitError(f"Repository path must be inside {workspace_root}")
        if not (repo / ".git").exists():
            raise GitError(f"Not a git repository: {repo}")
        return repo

    async def _git(
        self,
        args: list[str],
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
    ) -> str:
        environment = (
            env
            if env is not None
            else {
                **os.environ,
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
        try:
            process = await asyncio.create_subprocess_exec(
                "git",
                *args,
                cwd=str(cwd) if cwd is not None else None,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=environment,
            )
        except OSError as exc:
            raise GitError(f"Failed to start git: {exc}") from exc

        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=self._settings.git_timeout_seconds,
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            raise GitError(
                f"git {args[0] if args else 'command'} timed out after "
                f"{self._settings.git_timeout_seconds}s"
            ) from None

        if process.returncode != 0:
            message = scrub_text(stderr.decode("utf-8", errors="replace")).strip()[:2000]
            raise GitError(f"git {args[0] if args else 'command'} failed: {message}")
        return stdout.decode("utf-8", errors="replace")


def _safe_relative_path(value: str) -> str:
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise GitError(f"Path is not allowed: {value!r}")
    return path.as_posix()


def _parse_blame(output: str) -> list[BlameLine]:
    lines: list[BlameLine] = []
    current: dict[str, Any] = {}
    for line in output.splitlines():
        if _BLAME_HEADER.match(line):
            parts = line.split(" ")
            current = {
                "commit": parts[0],
                "line_number": int(parts[2]),
            }
        elif line.startswith("author "):
            current["author"] = line[7:]
        elif line.startswith("author-time "):
            try:
                current["author_time"] = datetime.fromtimestamp(int(line[12:]), tz=UTC)
            except (ValueError, OverflowError, OSError):
                current["author_time"] = None
        elif line.startswith("summary "):
            current["summary"] = line[8:]
        elif line.startswith("\t"):
            lines.append(
                BlameLine(
                    commit=str(current.get("commit", "")),
                    author=str(current.get("author", "")),
                    author_time=current.get("author_time")
                    if isinstance(current.get("author_time"), datetime)
                    else None,
                    summary=str(current.get("summary", "")),
                    line_number=int(current.get("line_number", 0)),
                    content=line[1:],
                )
            )
            current = {}
    return lines
