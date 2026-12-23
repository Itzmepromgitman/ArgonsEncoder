#!/usr/bin/env python3
"""Autonomous 5-hour repo enhancement workflow (Research -> Plan -> Implement -> Verify).

Designed to run on a GitHub Actions cron schedule (every 5 hours) or manually.
Reuses safety primitives (path protection, exact-match edits, full CI verification
gate, and automatic revert on failure) from ``scripts/auto_fix_review.py``.

Requires either ``OPENAI_API_KEY`` or ``GEMINI_API_KEY`` to plan and apply edits.
Without an API key, it runs in audit-only mode and writes the session report.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scripts import auto_fix_review as afr  # noqa: E402

FOCUS_TRACKS: tuple[dict[str, str], ...] = (
    {
        "id": "bot-ui",
        "title": "Bot UI/UX Polish",
        "brief": (
            "Improve Telegram bot user experience, message readability, button hierarchy, "
            "Bot API 9.4 semantic button styles (via bot/utils/ui.py btn()), error cards, "
            "empty states, and mobile layout. Never break existing callback_data contracts "
            "or golden snapshots without keeping CI green."
        ),
        "paths": (
            "bot/utils/ui.py",
            "bot/utils/progress_card.py",
            "plugins/start.py",
            "plugins/settings.py",
            "plugins/queue.py",
            "plugins/encode.py",
        ),
    },
    {
        "id": "readme-ux",
        "title": "README & Visual Docs Upgrade",
        "brief": (
            "Elevate README.md clarity, scannability, feature showcase, quick-start flow, "
            "architecture summary, screenshot gallery links (docs/screenshots/*.png), "
            "and troubleshooting tips. Keep all claims accurate to the actual code."
        ),
        "paths": (
            "README.md",
            "docs/screenshots",
        ),
    },
    {
        "id": "efficiency",
        "title": "Performance & Efficiency",
        "brief": (
            "Identify one real, measurable performance or memory improvement (avoiding "
            "repeated I/O, O(N^2) loops, unnecessary copies, blocking calls, or suboptimal "
            "FFmpeg flags). Keep changes minimal, safe, and backwards compatible."
        ),
        "paths": (
            "bot/func/encode.py",
            "bot/func/ffmpeg_utils.py",
            "bot/func/media.py",
            "bot/func/queue_manager.py",
            "database.py",
        ),
    },
    {
        "id": "features",
        "title": "Focused New Feature / Quality-of-Life",
        "brief": (
            "Ship one small, high-value, well-scoped enhancement or quality-of-life feature "
            "that fits cleanly into existing architecture (e.g., smarter intake hints, better "
            "estimate formatting, clearer validation feedback, or improved helper tests)."
        ),
        "paths": (
            "bot/utils/estimate.py",
            "bot/utils/format.py",
            "plugins/encode.py",
            "plugins/screenshot.py",
            "plugins/start.py",
        ),
    },
)

MAX_FILE_CHARS = 7000
MAX_EDITS_PER_RUN = 5
MAX_TOTAL_FILES_CHARS = 32000


def select_focus_track(
    explicit: str | None = None,
    *,
    run_number: int | None = None,
    now: datetime | None = None,
) -> dict[str, str]:
    """Select the focus track for this 5-hour session."""
    if explicit:
        lowered = explicit.strip().lower()
        for track in FOCUS_TRACKS:
            if track["id"] == lowered:
                return track
    if run_number is not None and run_number >= 0:
        return FOCUS_TRACKS[run_number % len(FOCUS_TRACKS)]
    current = now or datetime.now(timezone.utc)
    slot = (current.timetuple().tm_yday * 24 + current.hour) // 5
    return FOCUS_TRACKS[slot % len(FOCUS_TRACKS)]


def _git_output(repo_root: Path, args: list[str]) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        text=True,
        capture_output=True,
        check=False,
    )
    return res.stdout.strip()


def _gather_repo_snapshot(repo_root: Path, track: dict[str, str]) -> dict[str, Any]:
    recent_commits = _git_output(repo_root, ["log", "-n", "12", "--oneline"])
    screenshots_dir = repo_root / "docs" / "screenshots"
    screenshots = (
        sorted(p.name for p in screenshots_dir.glob("*.png"))
        if screenshots_dir.is_dir()
        else []
    )
    files: dict[str, str] = {}
    used_chars = 0
    for rel in track["paths"]:
        if used_chars >= MAX_TOTAL_FILES_CHARS:
            break
        target = (repo_root / rel).resolve()
        if not target.is_relative_to(repo_root.resolve()) or not target.is_file():
            continue
        content = target.read_text(encoding="utf-8", errors="replace")
        snippet = content[:MAX_FILE_CHARS]
        if len(content) > MAX_FILE_CHARS:
            snippet += "\n... (truncated) ..."
        files[rel] = snippet
        used_chars += len(snippet)

    return {
        "track": track,
        "recent_commits": recent_commits,
        "screenshots": screenshots,
        "files": files,
    }


def _call_provider(prompt: str, *, system: str) -> tuple[str, str]:
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not openai_key and not gemini_key:
        return "", "none"

    if openai_key:
        model = os.getenv("AUTO_ENHANCE_MODEL", "gpt-4.1-mini").strip()
        payload = {
            "model": model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        }
        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {openai_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return body["choices"][0]["message"]["content"], f"openai:{model}"

    model = os.getenv("AUTO_ENHANCE_MODEL", "gemini-2.5-flash").strip()
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={gemini_key}"
    )
    payload = {
        "contents": [{"parts": [{"text": f"{system}\n\n{prompt}"}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body["candidates"][0]["content"]["parts"][0]["text"], f"gemini:{model}"


def build_research_and_plan_prompt(snapshot: dict[str, Any]) -> str:
    """Build the Research -> Plan -> Implement prompt for a single 5h session."""
    track = snapshot["track"]
    file_blocks = [
        f"=== FILE: {path} ===\n{content}\n"
        for path, content in snapshot["files"].items()
    ]
    screenshots_list = ", ".join(snapshot["screenshots"]) or "none"
    return "\n".join(
        [
            f"Focus track for this session: {track['title']} ({track['id']})",
            f"Objective: {track['brief']}",
            "",
            "Recent commits (do NOT repeat already-landed work):",
            snapshot["recent_commits"] or "(none)",
            "",
            f"Available screenshots in docs/screenshots/: {screenshots_list}",
            "",
            "Workflow (follow strictly in one JSON response):",
            "1. research: 2-4 crisp bullet findings from the provided files.",
            "2. plan: a concise step-by-step plan picking ONE high-impact improvement.",
            "3. edits: at most 5 exact single-occurrence replacements.",
            "4. commit_message: conventional commit message ending with [auto-enhance].",
            "",
            "Return ONLY valid JSON with this schema:",
            "{",
            '  "research": ["finding 1", "finding 2"],',
            '  "plan": ["step 1", "step 2"],',
            '  "goal": "one-line goal",',
            '  "commit_message": "feat(ui): ... [auto-enhance]",',
            '  "edits": [',
            '    {"path": "rel/path", "old_text": "exact existing text", "new_text": "replacement", "summary": "brief note"}',
            "  ]",
            "}",
            "",
            "Hard rules:",
            "- Never modify .github/workflows/, .git/, or .env* files.",
            "- Never invent APIs, fake benchmarks, or unsupported Telegram features.",
            "- Every old_text MUST occur verbatim and EXACTLY ONCE in the target file.",
            "- Keep changes minimal, cohesive, and safe for existing tests/UI snapshots.",
            "",
            *file_blocks,
        ]
    )


def parse_session_plan(raw_text: str) -> tuple[dict[str, Any], list[afr.PlannedEdit]]:
    """Parse and bound the model's research/plan/edit JSON response."""
    data = afr.extract_json_object(raw_text)
    edits: list[afr.PlannedEdit] = []
    for item in (data.get("edits") or [])[:MAX_EDITS_PER_RUN]:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        old_text = str(item.get("old_text") or "")
        new_text = str(item.get("new_text") or "")
        if not path or not old_text or old_text == new_text:
            continue
        edits.append(
            afr.PlannedEdit(
                path=path,
                old_text=old_text,
                new_text=new_text,
                summary=str(item.get("summary") or "").strip(),
            )
        )
    commit_msg = str(data.get("commit_message") or "").strip()
    if not commit_msg:
        commit_msg = "chore: scheduled enhancement [auto-enhance]"
    elif "[auto-enhance]" not in commit_msg:
        commit_msg = f"{commit_msg} [auto-enhance]"
    meta = {
        "goal": str(data.get("goal") or "").strip(),
        "research": [str(x) for x in (data.get("research") or [])][:6],
        "plan": [str(x) for x in (data.get("plan") or [])][:8],
        "commit_message": commit_msg[:120],
    }
    return meta, edits


def render_report(
    *,
    track: dict[str, str],
    provider: str,
    meta: dict[str, Any],
    applied: list[afr.PlannedEdit],
    rejected: list[str],
    changed: bool,
    verified: bool,
    failures: list[str],
    dry_run: bool,
) -> str:
    lines = [
        f"## Scheduled Enhancement Session — {track['title']} (`{track['id']}`)",
        f"- Provider: `{provider}`",
        f"- Mode: `{'dry-run' if dry_run else 'live'}`",
    ]
    if meta.get("goal"):
        lines.append(f"- Goal: {meta['goal']}")
    if provider == "none":
        lines.append(
            "\nSet `OPENAI_API_KEY` or `GEMINI_API_KEY` in repository secrets "
            "to enable autonomous planning and code edits every 5 hours."
        )
        return "\n".join(lines) + "\n"
    if meta.get("research"):
        lines.append("\n### Research Findings")
        lines.extend(f"- {item}" for item in meta["research"])
    if meta.get("plan"):
        lines.append("\n### Plan")
        lines.extend(f"{i}. {step}" for i, step in enumerate(meta["plan"], start=1))
    if applied:
        lines.append("\n### Applied Edits")
        for edit in applied:
            lines.append(f"- `{edit.path}`: {edit.summary or 'updated'}")
    if rejected:
        lines.append("\n### Rejected Edits")
        lines.extend(f"- {reason}" for reason in rejected)
    if changed and verified:
        lines.append(
            "\nVerification: **passed** (`compileall`, `ruff`, `ui_audit`, `verify_ffmpeg_cmd`, `pytest`)."
        )
    elif failures:
        lines.append("\nVerification: **failed** — all changes were reverted.")
        for failure in failures:
            lines.append(f"```\n{failure}\n```")
    elif not changed:
        lines.append("\nNo file changes were committed this run.")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one 5h autonomous enhancement session.")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--focus", default=os.getenv("AUTO_ENHANCE_FOCUS", ""))
    parser.add_argument("--report-out", type=Path, default=None)
    parser.add_argument("--commit-msg-out", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-verify", action="store_true")
    args = parser.parse_args(argv)

    run_number_raw = os.getenv("GITHUB_RUN_NUMBER", "").strip()
    run_number = int(run_number_raw) if run_number_raw.isdigit() else None
    track = select_focus_track(args.focus or None, run_number=run_number)
    snapshot = _gather_repo_snapshot(args.repo_root, track)
    prompt = build_research_and_plan_prompt(snapshot)

    try:
        raw, provider = _call_provider(
            prompt,
            system="You are a careful senior engineer improving ArgonsEncoder. Return valid JSON only.",
        )
    except (urllib.error.URLError, KeyError, json.JSONDecodeError) as exc:
        print(f"AI provider error: {exc}", file=sys.stderr)
        return 1

    meta: dict[str, Any] = {}
    applied: list[afr.PlannedEdit] = []
    rejected: list[str] = []
    changed = False
    verified = True
    failures: list[str] = []

    if provider != "none" and raw:
        meta, planned = parse_session_plan(raw)
        if args.dry_run:
            applied = planned
        elif planned:
            applied, rejected = afr.apply_planned_edits(args.repo_root, planned)

        changed = False if args.dry_run else afr.has_git_changes(args.repo_root)
        if changed and not args.skip_verify:
            verified, failures = afr.run_verification(args.repo_root)
            if not verified:
                afr.revert_git_changes(args.repo_root)
                changed = False

    report = render_report(
        track=track,
        provider=provider,
        meta=meta,
        applied=applied,
        rejected=rejected,
        changed=changed,
        verified=verified,
        failures=failures,
        dry_run=args.dry_run,
    )
    print(report)
    if args.report_out:
        args.report_out.write_text(report, encoding="utf-8")
    if args.commit_msg_out and meta.get("commit_message"):
        args.commit_msg_out.write_text(meta["commit_message"] + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
