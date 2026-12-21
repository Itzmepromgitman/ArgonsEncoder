from __future__ import annotations

from pathlib import Path

from scripts import auto_fix_review as afr


def test_filter_comments_supports_graphql_and_rest_bot_logins():
    allowed = afr._parse_reviewers(None)
    items = [
        {
            "id": 1,
            "author": "chatgpt-codex-connector",  # GraphQL strips [bot]
            "path": "bot/func/media.py",
            "line": 68,
            "body": "Apply EXIF orientation before resizing.",
        },
        {
            "id": 2,
            "author": "coderabbitai[bot]",  # REST keeps [bot]
            "path": "plugins/queue.py",
            "line": 247,
            "body": "Prime CPU sampling.",
        },
        {
            "id": 3,
            "author": "random-user",
            "path": "plugins/queue.py",
            "line": 10,
            "body": "Should be ignored.",
        },
        {
            "id": 4,
            "author": "coderabbitai[bot]",
            "path": ".github/workflows/lint.yml",
            "line": 1,
            "body": "Protected path should be ignored.",
        },
    ]
    filtered = afr.filter_comments(items, allowed_authors=allowed)
    assert [c.comment_id for c in filtered] == [1, 2]


def test_is_protected_path_blocks_traversal_and_workflows():
    assert afr.is_protected_path(".github/workflows/lint.yml") is True
    assert afr.is_protected_path("../outside.py") is True
    assert afr.is_protected_path("/etc/passwd") is True
    assert afr.is_protected_path(".env") is True
    assert afr.is_protected_path("bot/func/media.py") is False


def test_extract_json_object_handles_fenced_json():
    raw = 'Here is the patch:\n```json\n{"edits": [], "skipped": []}\n```'
    assert afr.extract_json_object(raw) == {"edits": [], "skipped": []}


def test_apply_planned_edits_enforces_exact_unique_match(tmp_path: Path):
    target = tmp_path / "sample.py"
    target.write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")

    applied, rejected = afr.apply_planned_edits(
        tmp_path,
        [
            afr.PlannedEdit(
                path="sample.py",
                old_text="alpha = 1",
                new_text="alpha = 42",
                summary="update alpha",
                comment_ids=(10,),
            ),
            afr.PlannedEdit(
                path="sample.py",
                old_text="missing = 9",
                new_text="missing = 0",
            ),
            afr.PlannedEdit(
                path=".github/workflows/auto-fix-review.yml",
                old_text="a",
                new_text="b",
            ),
        ],
    )

    assert len(applied) == 1
    assert target.read_text(encoding="utf-8") == "alpha = 42\nbeta = 2\n"
    assert len(rejected) == 2


def test_apply_planned_edits_rejects_ambiguous_match(tmp_path: Path):
    target = tmp_path / "dup.py"
    target.write_text("x = 1\nx = 1\n", encoding="utf-8")

    applied, rejected = afr.apply_planned_edits(
        tmp_path,
        [afr.PlannedEdit(path="dup.py", old_text="x = 1", new_text="x = 2")],
    )
    assert applied == []
    assert len(rejected) == 1
    assert "found 2" in rejected[0]
