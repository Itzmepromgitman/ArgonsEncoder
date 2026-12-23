from __future__ import annotations

from datetime import datetime, timezone

from scripts import scheduled_enhance as se


def test_select_focus_track_explicit_and_rotation():
    assert se.select_focus_track("readme-ux")["id"] == "readme-ux"
    assert se.select_focus_track("BOT-UI")["id"] == "bot-ui"

    rotated = [se.select_focus_track(run_number=i)["id"] for i in range(4)]
    assert rotated == ["bot-ui", "readme-ux", "efficiency", "features"]
    assert se.select_focus_track(run_number=4)["id"] == "bot-ui"

    t0 = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)
    t5 = datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc)
    assert se.select_focus_track(now=t0)["id"] != se.select_focus_track(now=t5)["id"]


def test_parse_session_plan_bounds_edits_and_marks_commit():
    raw = """```json
    {
      "goal": "Tighten README quick start",
      "research": ["Missing screenshot link"],
      "plan": ["Link docs/screenshots/ui_overview.png"],
      "commit_message": "docs: add UI screenshot preview",
      "edits": [
        {"path": "README.md", "old_text": "a", "new_text": "b", "summary": "edit 1"},
        {"path": "README.md", "old_text": "c", "new_text": "d", "summary": "edit 2"},
        {"path": "README.md", "old_text": "e", "new_text": "f", "summary": "edit 3"},
        {"path": "README.md", "old_text": "g", "new_text": "h", "summary": "edit 4"},
        {"path": "README.md", "old_text": "i", "new_text": "j", "summary": "edit 5"},
        {"path": "README.md", "old_text": "k", "new_text": "l", "summary": "edit 6"}
      ]
    }
    ```"""
    meta, edits = se.parse_session_plan(raw)
    assert meta["goal"] == "Tighten README quick start"
    assert meta["commit_message"].endswith("[auto-enhance]")
    assert len(edits) == se.MAX_EDITS_PER_RUN
    assert edits[0].path == "README.md"


def test_render_report_without_provider_explains_secrets():
    track = se.select_focus_track("bot-ui")
    out = se.render_report(
        track=track,
        provider="none",
        meta={},
        applied=[],
        rejected=[],
        changed=False,
        verified=True,
        failures=[],
        dry_run=True,
    )
    assert "OPENAI_API_KEY" in out
    assert "GEMINI_API_KEY" in out
