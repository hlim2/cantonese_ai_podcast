#!/usr/bin/env python3
"""Validate podcast script quality before TTS; repair from news.json if needed.

Fails (or rewrites) scripts where hosts would speak raw URLs or mostly just
English news titles / meta dumps without Cantonese explanation.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Reuse generators from the sibling module.
from generate_script import (  # noqa: E402
    build_offline_script,
    flatten_news,
    normalize_script,
)

LINE_RE = re.compile(r"^(阿希|阿明)\s*[:：]\s*(.+)$")
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
TITLE_ANNOUNCE_RE = re.compile(r"(標題係|标题是|標題是|标题係)\s*[:：]?", re.IGNORECASE)
VAGUE_RE = re.compile(
    r"(標題已經交代|标题已经交代|標題同來源|根据标题同来源|記住標題同來源)",
    re.IGNORECASE,
)


def log(message: str) -> None:
    print(message, file=sys.stderr)


def _cjk_count(text: str) -> int:
    return len(CJK_RE.findall(text or ""))


def _ascii_letter_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z]", text or ""))


def find_script_issues(
    script_text: str,
    news_titles: list[str] | None = None,
) -> list[dict[str, str]]:
    """Return structured issues for lines that should not go to TTS."""
    issues: list[dict[str, str]] = []
    titles = [t.strip() for t in (news_titles or []) if t and len(t.strip()) >= 18]
    title_lcs = [t.lower() for t in titles]

    for lineno, raw in enumerate(script_text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        match = LINE_RE.match(line)
        if not match:
            continue
        speaker, content = match.group(1), match.group(2).strip()

        if URL_RE.search(content):
            issues.append(
                {
                    "code": "url",
                    "line": str(lineno),
                    "speaker": speaker,
                    "preview": content[:120],
                    "detail": "speaks a raw URL",
                }
            )

        if TITLE_ANNOUNCE_RE.search(content):
            issues.append(
                {
                    "code": "title_announce",
                    "line": str(lineno),
                    "speaker": speaker,
                    "preview": content[:120],
                    "detail": "announces headline with 標題係…",
                }
            )

        if VAGUE_RE.search(content):
            issues.append(
                {
                    "code": "vague",
                    "line": str(lineno),
                    "speaker": speaker,
                    "preview": content[:120],
                    "detail": "vague title-only framing",
                }
            )

        cjk = _cjk_count(content)
        ascii_letters = _ascii_letter_count(content)
        # Long English dumps (titles / meta descriptions) without enough Cantonese.
        if ascii_letters >= 35 and cjk < 10:
            issues.append(
                {
                    "code": "english_dump",
                    "line": str(lineno),
                    "speaker": speaker,
                    "preview": content[:120],
                    "detail": "mostly English title/summary with little Cantonese",
                }
            )

        content_l = content.lower()
        for title, title_l in zip(titles, title_lcs):
            if title_l in content_l and cjk < 12 and len(title_l) >= 18:
                issues.append(
                    {
                        "code": "title_only",
                        "line": str(lineno),
                        "speaker": speaker,
                        "preview": content[:120],
                        "detail": f"reads news title almost verbatim: {title[:60]}",
                    }
                )
                break

    # Structural: 阿希 should have at least a few Cantonese-heavy content lines.
    ahi_content_lines = 0
    for raw in script_text.splitlines():
        match = LINE_RE.match(raw.strip())
        if not match or match.group(1) != "阿希":
            continue
        content = match.group(2)
        if _cjk_count(content) >= 12 and not TITLE_ANNOUNCE_RE.search(content):
            ahi_content_lines += 1
    if ahi_content_lines < 3:
        issues.append(
            {
                "code": "ahi_no_summary",
                "line": "0",
                "speaker": "阿希",
                "preview": "",
                "detail": (
                    f"阿希 only has {ahi_content_lines} Cantonese explanation "
                    "line(s); need summaries before TTS"
                ),
            }
        )

    return issues


def repair_script_from_news(news_path: Path, date_label: str | None = None) -> str:
    payload = json.loads(news_path.read_text(encoding="utf-8"))
    news_items = flatten_news(payload)
    label = date_label or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return normalize_script(build_offline_script(news_items, label))


def ensure_script_ok(
    script_path: Path,
    news_path: Path | None = None,
    *,
    repair: bool = True,
) -> tuple[str, list[dict[str, str]], bool]:
    """Validate script; optionally rewrite from news.json.

    Returns (final_text, issues_before_repair, repaired).
    """
    text = script_path.read_text(encoding="utf-8")
    news_titles: list[str] = []
    if news_path and news_path.exists():
        payload = json.loads(news_path.read_text(encoding="utf-8"))
        news_titles = [
            item.get("title") or ""
            for item in flatten_news(payload)
            if item.get("title")
        ]

    issues = find_script_issues(text, news_titles)
    if not issues:
        return text, [], False

    if not repair:
        return text, issues, False

    if not news_path or not news_path.exists():
        raise RuntimeError(
            "Script failed quality check and news.json is missing for repair: "
            + "; ".join(f"{i['code']}@{i['line']}" for i in issues[:8])
        )

    log(
        "Script quality check failed "
        f"({len(issues)} issue(s)); rewriting Cantonese offline script from "
        f"{news_path}"
    )
    for issue in issues[:12]:
        log(
            f"  - [{issue['code']}] line {issue['line']} {issue['speaker']}: "
            f"{issue['detail']}"
        )

    repaired = repair_script_from_news(news_path)
    repaired_issues = find_script_issues(repaired, news_titles)
    # Offline paraphrase should not reintroduce URL / title_announce / english_dump.
    blocking = [
        i
        for i in repaired_issues
        if i["code"] in {"url", "title_announce", "english_dump", "title_only", "vague"}
    ]
    if blocking:
        raise RuntimeError(
            "Repaired script still has blocking issues: "
            + "; ".join(f"{i['code']}@{i['line']}" for i in blocking[:8])
        )

    script_path.write_text(repaired, encoding="utf-8")
    log(f"Rewrote {script_path} ({len(repaired)} chars)")
    return repaired, issues, True


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check podcast script before TTS; repair if hosts speak URLs/titles only"
    )
    parser.add_argument("--script", default="podcast_script.md")
    parser.add_argument("--news", default="news.json")
    parser.add_argument(
        "--no-repair",
        action="store_true",
        help="Only report issues; do not rewrite the script",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero when issues are found (even if repaired, reports via stderr)",
    )
    args = parser.parse_args()

    script_path = Path(args.script)
    if not script_path.exists():
        raise SystemExit(f"Script not found: {script_path}")

    news_path = Path(args.news)
    try:
        _text, issues, repaired = ensure_script_ok(
            script_path,
            news_path if news_path.exists() else None,
            repair=not args.no_repair,
        )
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc

    if not issues:
        log("Script quality check passed")
        print(json.dumps({"ok": True, "issues": [], "repaired": False}, ensure_ascii=False))
        return

    payload = {
        "ok": False if (args.no_repair or args.strict and not repaired) else True,
        "repaired": repaired,
        "issue_count": len(issues),
        "issues": issues,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))

    if args.no_repair:
        raise SystemExit(f"Script quality check failed with {len(issues)} issue(s)")
    if args.strict and not repaired:
        raise SystemExit(f"Script quality check failed with {len(issues)} issue(s)")
    log(f"Script quality check finished (repaired={repaired})")


if __name__ == "__main__":
    main()
