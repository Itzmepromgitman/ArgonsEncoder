#!/usr/bin/env python3
"""Automatically address PR review comments with safe verification gates.

Supports:
- Deterministic lint fixes via ``ruff check --fix`` (always runs).
- Optional AI patch generation using ``OPENAI_API_KEY`` or ``GEMINI_API_KEY``
  (uses only the Python standard library; no extra runtime dependencies).

All AI-generated edits are validated for path safety, require an exact unique
``old_text`` match, and must pass the repository verification suite before
changes are kept.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_REVIEWERS = (
    "chatgpt-codex-connector[bot]",
    "coderabbitai[bot]",
)
RUFF_SELECT = "E9,F63,F7,F81,F82,F821,F822,F823,F401"
PROTECTED_PREFIXES = (
    ".git/",
    ".github/workflows/",
)
PROTECTED_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
}
VERIFY_ENV = {
    "TG_BOT_TOKEN": "test",
    "APP_ID": "1",
    "API_HASH": "test",
    "DATABASE_URL": "mongodb://localhost:27017",
}
MAX_CONTEXT_LINES = 60
MAX_COMMENTS = 25


@dataclass(frozen=True)
class ReviewComment:
    """Single actionable inline PR review comment."""

    comment_id: int
    author: str
    path: str
    line: int
    body: str
    url: str = ""


@dataclass(frozen=True)
class PlannedEdit:
    """Exact single-occurrence text replacement proposed for a repo file."""

    path: str
    old_text: str
    new_text: str
    summary: str = ""
    comment_ids: tuple[int, ...] = ()


def _parse_reviewers(raw: str | None) -> set[str]:
    if not raw:
        return set(DEFAULT_REVIEWERS)
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _run(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=merged_env,
        text=True,
        capture_output=True,
        check=check,
    )


def _github_request(
    url: str,
    *,
    token: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "argons-encoder-auto-fix-review",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_unresolved_comments(
    repo: str,
    pr_number: int,
    *,
    token: str,
    allowed_authors: set[str],
) -> list[ReviewComment]:
    """Fetch unresolved inline review comments via GraphQL with REST fallback."""
    owner, name = repo.split("/", 1)
    query = """
    query($owner: String!, $name: String!, $number: Int!) {
      repository(owner: $owner, name: $name) {
        pullRequest(number: $number) {
          reviewThreads(first: 100) {
            nodes {
              isResolved
              isOutdated
              comments(first: 20) {
                nodes {
                  databaseId
                  body
                  path
                  line
                  originalLine
                  url
                  author { login }
                }
              }
            }
          }
        }
      }
    }
    """
    raw_items: list[dict[str, Any]] = []
    try:
        resp = _github_request(
            "https://api.github.com/graphql",
            token=token,
            method="POST",
            payload={
                "query": query,
                "variables": {"owner": owner, "name": name, "number": pr_number},
            },
        )
        threads = (
            resp.get("data", {})
            .get("repository", {})
            .get("pullRequest", {})
            .get("reviewThreads", {})
            .get("nodes", [])
        )
        for thread in threads:
            if thread.get("isResolved"):
                continue
            nodes = thread.get("comments", {}).get("nodes", [])
            if not nodes:
                continue
            first = nodes[0]
            raw_items.append(
                {
                    "id": first.get("databaseId"),
                    "author": (first.get("author") or {}).get("login", ""),
                    "path": first.get("path") or "",
                    "line": first.get("line") or first.get("originalLine") or 1,
                    "body": first.get("body") or "",
                    "url": first.get("url") or "",
                }
            )
    except (urllib.error.URLError, KeyError, json.JSONDecodeError):
        # Fall back to REST review comments endpoint.
        items = _github_request(
            f"https://api.github.com/repos/{repo}/pulls/{pr_number}/comments?per_page=100",
            token=token,
        )
        for item in items:
            if item.get("in_reply_to_id"):
                continue
            raw_items.append(
                {
                    "id": item.get("id"),
                    "author": (item.get("user") or {}).get("login", ""),
                    "path": item.get("path") or "",
                    "line": item.get("line") or item.get("original_line") or 1,
                    "body": item.get("body") or "",
                    "url": item.get("html_url") or "",
                }
            )

    return filter_comments(raw_items, allowed_authors=allowed_authors)


def _author_matches(login: str, allowed_authors: set[str]) -> bool:
    normalized = (login or "").strip().lower()
    if not normalized:
        return False
    if "*" in allowed_authors or normalized in allowed_authors:
        return True
    # GraphQL omits the trailing "[bot]" suffix on bot logins.
    return f"{normalized}[bot]" in allowed_authors


def filter_comments(
    raw_items: list[dict[str, Any]],
    *,
    allowed_authors: set[str],
    max_comments: int = MAX_COMMENTS,
) -> list[ReviewComment]:
    """Filter raw review comment dicts to safe, actionable items."""
    comments: list[ReviewComment] = []
    for item in raw_items:
        author = str(item.get("author") or "")
        path = str(item.get("path") or "").strip()
        body = str(item.get("body") or "").strip()
        cid = item.get("id")
        if not path or not body or cid is None:
            continue
        if not _author_matches(author, allowed_authors):
            continue
        if is_protected_path(path):
            continue
        try:
            line = max(1, int(item.get("line") or 1))
        except (TypeError, ValueError):
            line = 1
        comments.append(
            ReviewComment(
                comment_id=int(cid),
                author=author,
                path=path,
                line=line,
                body=body,
                url=str(item.get("url") or ""),
            )
        )
        if len(comments) >= max_comments:
            break
    return comments


def is_protected_path(rel_path: str) -> bool:
    """Return True for paths that automated review fixes must never modify."""
    normalized = rel_path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or normalized.startswith("/") or ".." in Path(normalized).parts:
        return True
    if any(normalized.startswith(prefix) for prefix in PROTECTED_PREFIXES):
        return True
    if Path(normalized).name in PROTECTED_FILENAMES:
        return True
    return False


def _read_snippet(repo_root: Path, rel_path: str, line: int) -> str:
    target = (repo_root / rel_path).resolve()
    if not target.is_relative_to(repo_root.resolve()) or not target.is_file():
        return "(file missing)"
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(0, line - 1 - MAX_CONTEXT_LINES)
    end = min(len(lines), line + MAX_CONTEXT_LINES)
    return "\n".join(f"{idx + 1}: {lines[idx]}" for idx in range(start, end))


def build_prompt(repo_root: Path, comments: list[ReviewComment]) -> str:
    """Build a compact structured prompt containing comments and file snippets."""
    sections: list[str] = [
        "You are an automated code review fixer for a Python Telegram video-encoding bot.",
        "Return ONLY valid JSON with this exact shape:",
        '{',
        '  "edits": [',
        '    {"path": "rel/path.py", "old_text": "exact existing snippet", "new_text": "replacement snippet", "summary": "brief fix", "comment_ids": [123]}',
        "  ],",
        '  "skipped": [',
        '    {"comment_id": 456, "reason": "why skipped (e.g. nitpick, requires redesign, ambiguous)"}',
        "  ]",
        "}",
        "Rules:",
        "- Keep fixes minimal, idiomatic, and strictly focused on real bugs/issues raised in the comments.",
        "- Do NOT edit .github/workflows/ or secrets.",
        "- Each old_text MUST match the file verbatim and occur EXACTLY ONCE (without line-number prefixes).",
        "- Skip low-value style nitpicks or speculative changes you cannot verify safely.",
        "",
        "Review comments:",
    ]
    for comment in comments:
        snippet = _read_snippet(repo_root, comment.path, comment.line)
        sections.extend(
            [
                f"--- Comment #{comment.comment_id} by {comment.author} on {comment.path}:{comment.line} ---",
                comment.body[:3000],
                "",
                f"File context ({comment.path}):",
                snippet,
                "",
            ]
        )
    return "\n".join(sections)


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object from raw model output (handling fenced blocks)."""
    text = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Model output JSON must be an object")
    return data


def _call_openai(prompt: str, api_key: str, model: str) -> str:
    payload = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": "Return strictly valid JSON implementing minimal verified code fixes.",
            },
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body["choices"][0]["message"]["content"]


def _call_gemini(prompt: str, api_key: str, model: str) -> str:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0,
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
    return body["candidates"][0]["content"]["parts"][0]["text"]


def plan_ai_edits(
    repo_root: Path,
    comments: list[ReviewComment],
) -> tuple[list[PlannedEdit], list[dict[str, Any]], str]:
    """Generate planned edits using whichever AI API key is configured."""
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not openai_key and not gemini_key:
        return [], [], "none"

    prompt = build_prompt(repo_root, comments)
    if openai_key:
        provider = "openai"
        model = os.getenv("AUTO_FIX_MODEL", "gpt-4.1-mini").strip()
        raw = _call_openai(prompt, openai_key, model)
    else:
        provider = "gemini"
        model = os.getenv("AUTO_FIX_MODEL", "gemini-2.5-flash").strip()
        raw = _call_gemini(prompt, gemini_key, model)

    parsed = extract_json_object(raw)
    edits: list[PlannedEdit] = []
    for item in parsed.get("edits") or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        old_text = str(item.get("old_text") or "")
        new_text = str(item.get("new_text") or "")
        if not path or not old_text or old_text == new_text:
            continue
        cids = tuple(int(c) for c in (item.get("comment_ids") or []) if str(c).isdigit())
        edits.append(
            PlannedEdit(
                path=path,
                old_text=old_text,
                new_text=new_text,
                summary=str(item.get("summary") or "").strip(),
                comment_ids=cids,
            )
        )
    skipped = [s for s in (parsed.get("skipped") or []) if isinstance(s, dict)]
    return edits, skipped, f"{provider}:{model}"


def apply_planned_edits(
    repo_root: Path,
    edits: list[PlannedEdit],
) -> tuple[list[PlannedEdit], list[str]]:
    """Apply exact single-occurrence edits safely inside ``repo_root``."""
    applied: list[PlannedEdit] = []
    rejected: list[str] = []
    root = repo_root.resolve()

    for edit in edits:
        if is_protected_path(edit.path):
            rejected.append(f"{edit.path}: protected path refused")
            continue
        target = (root / edit.path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            rejected.append(f"{edit.path}: file not found inside repo")
            continue
        content = target.read_text(encoding="utf-8")
        occurrences = content.count(edit.old_text)
        if occurrences != 1:
            rejected.append(
                f"{edit.path}: expected 1 exact match for old_text, found {occurrences}"
            )
            continue
        target.write_text(content.replace(edit.old_text, edit.new_text, 1), encoding="utf-8")
        applied.append(edit)

    return applied, rejected


def run_ruff_autofix(repo_root: Path) -> bool:
    """Run safe deterministic ruff auto-fixes. Return True if ruff ran."""
    res = _run(
        ["ruff", "check", "--fix", "--select", RUFF_SELECT, "."],
        cwd=repo_root,
    )
    return res.returncode in (0, 1)


def run_verification(repo_root: Path) -> tuple[bool, list[str]]:
    """Run the same verification checks enforced by .github/workflows/lint.yml."""
    checks: list[tuple[str, list[str]]] = [
        (
            "compileall",
            [
                sys.executable,
                "-m",
                "compileall",
                "-q",
                "bot",
                "plugins",
                "database.py",
                "update.py",
                "verify_ffmpeg_cmd.py",
            ],
        ),
        ("ruff", ["ruff", "check", ".", "--select", RUFF_SELECT]),
        ("ui_audit", [sys.executable, "scripts/ui_audit.py"]),
        ("verify_ffmpeg_cmd", [sys.executable, "verify_ffmpeg_cmd.py"]),
        ("pytest", [sys.executable, "-m", "pytest", "tests/", "-q"]),
    ]
    failures: list[str] = []
    for name, cmd in checks:
        try:
            res = _run(cmd, cwd=repo_root, env=VERIFY_ENV)
        except FileNotFoundError as exc:
            failures.append(f"{name}: missing tool ({exc})")
            continue
        if res.returncode != 0:
            tail = (res.stdout + "\n" + res.stderr).strip()[-1000:]
            failures.append(f"{name} failed (exit {res.returncode}):\n{tail}")
    return not failures, failures


def has_git_changes(repo_root: Path) -> bool:
    res = _run(["git", "status", "--porcelain"], cwd=repo_root)
    return bool(res.stdout.strip())


def revert_git_changes(repo_root: Path) -> None:
    _run(["git", "checkout", "--", "."], cwd=repo_root)


def render_summary(
    *,
    pr_number: int,
    comments: list[ReviewComment],
    provider: str,
    applied: list[PlannedEdit],
    rejected: list[str],
    skipped: list[dict[str, Any]],
    changed: bool,
    verified: bool,
    failures: list[str],
    dry_run: bool,
) -> str:
    lines = [f"### Auto-Fix Review Summary (PR #{pr_number})"]
    lines.append(f"- Unresolved actionable comments found: **{len(comments)}**")
    lines.append(f"- AI provider: `{provider}`")
    if dry_run:
        lines.append("- Mode: `dry-run` (no files changed)")
    if provider == "none" and comments:
        lines.append(
            "- Note: Set `OPENAI_API_KEY` or `GEMINI_API_KEY` in repository secrets "
            "to enable AI code patching beyond deterministic `ruff` fixes."
        )
    if applied:
        lines.append("\n**Applied edits:**")
        for edit in applied:
            label = f" ({', '.join(f'#{c}' for c in edit.comment_ids)})" if edit.comment_ids else ""
            lines.append(f"- `{edit.path}`{label}: {edit.summary or 'updated'}")
    if rejected:
        lines.append("\n**Rejected edits (safety check):**")
        for reason in rejected:
            lines.append(f"- {reason}")
    if skipped:
        lines.append("\n**Skipped comments:**")
        for item in skipped:
            lines.append(f"- Comment #{item.get('comment_id')}: {item.get('reason', 'skipped')}")
    if changed and verified:
        lines.append("\nVerification: **passed** (`compileall`, `ruff`, `ui_audit`, `verify_ffmpeg_cmd`, `pytest`).")
    elif failures:
        lines.append("\nVerification: **failed** — edits were reverted so broken code is not pushed.")
        for failure in failures:
            lines.append(f"```\n{failure}\n```")
    elif not changed:
        lines.append("\nNo file changes were needed or applied.")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Auto-fix PR review comments.")
    parser.add_argument("--repo", default=os.getenv("GITHUB_REPOSITORY", ""))
    parser.add_argument("--pr", type=int, required=True, help="Pull request number")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--reviewers", default=os.getenv("REVIEW_AUTOFIX_AUTHORS", ""))
    parser.add_argument("--summary-out", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-ruff", action="store_true")
    parser.add_argument("--skip-verify", action="store_true")
    args = parser.parse_args(argv)

    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or ""
    if not args.repo or "/" not in args.repo:
        print("Error: --repo (owner/name) or GITHUB_REPOSITORY is required.", file=sys.stderr)
        return 2
    if not token:
        print("Error: GITHUB_TOKEN or GH_TOKEN is required.", file=sys.stderr)
        return 2

    allowed = _parse_reviewers(args.reviewers)
    comments = fetch_unresolved_comments(
        args.repo,
        args.pr,
        token=token,
        allowed_authors=allowed,
    )

    applied: list[PlannedEdit] = []
    rejected: list[str] = []
    skipped: list[dict[str, Any]] = []
    provider = "none"

    if not args.dry_run and not args.skip_ruff:
        try:
            run_ruff_autofix(args.repo_root)
        except FileNotFoundError:
            pass

    if comments:
        planned, skipped, provider = plan_ai_edits(args.repo_root, comments)
        if args.dry_run:
            applied = planned
        elif planned:
            applied, rejected = apply_planned_edits(args.repo_root, planned)

    changed = False if args.dry_run else has_git_changes(args.repo_root)
    verified = True
    failures: list[str] = []
    if changed and not args.skip_verify:
        verified, failures = run_verification(args.repo_root)
        if not verified:
            revert_git_changes(args.repo_root)
            changed = False

    summary = render_summary(
        pr_number=args.pr,
        comments=comments,
        provider=provider,
        applied=applied,
        rejected=rejected,
        skipped=skipped,
        changed=changed,
        verified=verified,
        failures=failures,
        dry_run=args.dry_run,
    )
    print(summary)
    if args.summary_out:
        args.summary_out.write_text(summary, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
