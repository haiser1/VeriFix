from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.models import SearchReplaceEdit
from app.sandbox.search_replace import SearchReplaceError, search_replace_to_diff
from tests.helpers_phase3 import make_repo


def _edit(path: str, search: str, replace: str) -> SearchReplaceEdit:
    return SearchReplaceEdit(path=path, search=search, replace=replace)


def test_search_replace_builds_applicable_unified_diff(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)

    diff = search_replace_to_diff(
        repo,
        [_edit("app/orders.py", 'code = promo["code"]', 'code = promo["code"] if promo else ""')],
    )

    assert diff.startswith("diff --git a/app/orders.py b/app/orders.py\n")
    assert '-    code = promo["code"]' in diff
    assert '+    code = promo["code"] if promo else ""' in diff


def test_search_replace_applies_multiple_edits_to_one_file(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)

    diff = search_replace_to_diff(
        repo,
        [
            _edit("app/orders.py", 'code = promo["code"]', "code = promo or {}"),
            _edit("app/orders.py", 'return {"promo_code": code}', "return {}"),
        ],
    )

    assert diff.count("diff --git a/app/orders.py b/app/orders.py") == 1
    assert "+    code = promo or {}" in diff
    assert "+    return {}" in diff


def test_search_replace_rejects_missing_match(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)

    with pytest.raises(SearchReplaceError, match="does not match"):
        search_replace_to_diff(repo, [_edit("app/orders.py", "nonexistent line", "x")])


def test_search_replace_rejects_ambiguous_match(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "app" / "dup.py").write_text("value = 1\nvalue = 1\n", encoding="utf-8")

    with pytest.raises(SearchReplaceError, match="matches 2 places"):
        search_replace_to_diff(repo, [_edit("app/dup.py", "value = 1", "value = 2")])


def test_search_replace_rejects_unsafe_path(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)

    for path in ("../outside.py", "/etc/passwd", ".git/config"):
        with pytest.raises(SearchReplaceError):
            search_replace_to_diff(repo, [_edit(path, "x", "y")])


def test_search_replace_rejects_noop_edits(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)

    with pytest.raises(SearchReplaceError, match="no changes"):
        search_replace_to_diff(repo, [_edit("app/orders.py", "code = promo", "code = promo")])


def test_patch_plan_requires_diff_or_edits() -> None:
    from pydantic import ValidationError

    from app.agents.models import PatchPlan

    with pytest.raises(ValidationError):
        PatchPlan(summary="x", confidence=0.5)

    plan = PatchPlan(
        edits=[_edit("app/orders.py", "a", "b")], summary="x", confidence=0.5
    )
    assert plan.diff == ""
    assert len(plan.edits) == 1
