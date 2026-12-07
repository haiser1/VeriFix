from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.tools.git_ops import GitError, GitOps, validate_repo_url


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def source_repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "source"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "uploadpack.allowReachableSHA1InWant", "true")
    _git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    app = repo / "app.py"
    app.write_text("VERSION = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first commit")
    first = _git(repo, "rev-parse", "HEAD").stdout.strip()
    app.write_text("VERSION = 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "second commit")
    second = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return repo, first, second


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(
        workspace_root=str(tmp_path / "workspaces"),
        allow_local_repos=True,
        git_timeout_seconds=30,
        **overrides,
    )


@pytest.mark.asyncio
async def test_clone_checks_out_specific_commit(
    source_repo: tuple[Path, str, str],
    tmp_path: Path,
) -> None:
    repo, first, second = source_repo
    ops = GitOps(_settings(tmp_path))

    info = await ops.clone(repo.as_uri(), "incident-1", base_commit=first)

    assert info.resolved_commit == first
    assert info.base_commit == first
    assert (Path(info.path) / "app.py").read_text(encoding="utf-8") == "VERSION = 1\n"
    head = _git(Path(info.path), "rev-parse", "HEAD").stdout.strip()
    assert head == first
    assert second != first


@pytest.mark.asyncio
async def test_log_and_blame(
    source_repo: tuple[Path, str, str],
    tmp_path: Path,
) -> None:
    repo, _first, second = source_repo
    ops = GitOps(_settings(tmp_path))
    info = await ops.clone(repo.as_uri(), "incident-2", base_commit=second)

    commits = await ops.log(info.path, max_count=5)
    assert commits[0].sha == second
    assert commits[0].author == "Test User"
    assert commits[0].message == "second commit"

    blame = await ops.blame(info.path, "app.py", 1, 1)
    assert len(blame) == 1
    assert blame[0].line_number == 1
    assert blame[0].content == "VERSION = 2"
    assert blame[0].author == "Test User"
    assert blame[0].commit == second


@pytest.mark.asyncio
async def test_branch_commit_and_push(
    source_repo: tuple[Path, str, str],
    tmp_path: Path,
) -> None:
    repo, _first, second = source_repo
    ops = GitOps(_settings(tmp_path))
    info = await ops.clone(repo.as_uri(), "incident-3", base_commit=second)

    branch = await ops.create_branch(info.path, "incident-abc123")
    assert branch == "fix/sre-copilot-incident"
    (Path(info.path) / "fix.py").write_text("FIXED = True\n", encoding="utf-8")
    sha = await ops.commit_all(info.path, "fix: apply remediation")

    await ops.push_branch(info.path, branch)

    remote_sha = _git(repo, "rev-parse", branch).stdout.strip()
    assert remote_sha == sha
    assert (await ops.log(info.path, max_count=1))[0].sha == sha


@pytest.mark.asyncio
async def test_rejects_bad_destination_and_urls(
    source_repo: tuple[Path, str, str],
    tmp_path: Path,
) -> None:
    repo, first, _second = source_repo
    ops = GitOps(_settings(tmp_path))

    with pytest.raises(GitError, match="inside"):
        await ops.clone(repo.as_uri(), tmp_path / "outside", base_commit=first)
    with pytest.raises(GitError, match="not allowed"):
        await ops.clone("https://gitlab.com/owner/repo.git", "incident-x")
    with pytest.raises(GitError, match="Credentials"):
        await ops.clone(
            "https://user:pass@github.com/owner/repo.git",
            "incident-y",
        )
    with pytest.raises(GitError, match="Invalid base"):
        await ops.clone(repo.as_uri(), "incident-z", base_commit="-evil")


@pytest.mark.asyncio
async def test_rejects_unsafe_git_operations(
    source_repo: tuple[Path, str, str],
    tmp_path: Path,
) -> None:
    repo, _first, second = source_repo
    ops = GitOps(_settings(tmp_path))
    info = await ops.clone(repo.as_uri(), "incident-4", base_commit=second)

    with pytest.raises(GitError, match="Refusing to push"):
        await ops.push_branch(info.path, "main")
    with pytest.raises(GitError, match="Refusing to push"):
        await ops.push_branch(info.path, "feature/not-copilot")
    with pytest.raises(GitError, match="unsupported"):
        await ops.create_branch(info.path, "bad id!")
    with pytest.raises(GitError, match="Path is not allowed"):
        await ops.blame(info.path, "../etc/passwd", 1, 1)
    with pytest.raises(GitError, match="Invalid blame"):
        await ops.blame(info.path, "app.py", 0, 1)
    with pytest.raises(GitError, match="inside"):
        await ops.log(tmp_path / "outside")


def test_git_credentials_use_askpass_for_https(tmp_path: Path) -> None:
    ops = GitOps(_settings(tmp_path))

    with ops._git_credentials(
        "git@github.com:owner/repo.git", token="secret-token"
    ) as (url, env):
        assert url == "https://github.com/owner/repo.git"
        askpass = Path(env["GIT_ASKPASS"])
        assert askpass.is_file()
        assert env["VERIFIX_GIT_TOKEN"] == "secret-token"
        assert "secret-token" not in askpass.read_text(encoding="utf-8")
        assert askpass.stat().st_mode & 0o777 == 0o700

    assert not askpass.exists()


def test_git_credentials_without_token_keep_remote_url(tmp_path: Path) -> None:
    ops = GitOps(_settings(tmp_path))

    with ops._git_credentials("git@github.com:owner/repo.git") as (url, env):
        assert url == "git@github.com:owner/repo.git"
        assert "GIT_ASKPASS" not in env
        assert "VERIFIX_GIT_TOKEN" not in env


def test_repo_url_validation(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    validate_repo_url("https://github.com/owner/repo.git", settings)
    validate_repo_url("git@github.com:owner/repo.git", settings)
    validate_repo_url("ssh://git@github.com/owner/repo.git", settings)

    with pytest.raises(GitError, match="host"):
        validate_repo_url("https://evil.example.com/owner/repo.git", settings)
    with pytest.raises(GitError, match="SSH"):
        validate_repo_url("ssh://root@github.com/owner/repo.git", settings)
    with pytest.raises(GitError, match="scheme"):
        validate_repo_url("http://github.com/owner/repo.git", settings)
    with pytest.raises(GitError, match="whitespace"):
        validate_repo_url("https://github.com/owner/repo.git\n", settings)
    with pytest.raises(GitError, match="Local repository"):
        validate_repo_url("file:///tmp/repo", Settings(allow_local_repos=False))
