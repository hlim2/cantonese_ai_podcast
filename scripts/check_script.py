#!/usr/bin/env python3
"""Validate podcast script quality before TTS; repair from news.json if needed.

Checks that hosts do not speak raw URLs / English titles only, and that the
script meets length + per-story depth requirements (15–25 min / 3500–5500
chars, 6–8 dialogue rounds, content goals).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from generate_script import (  # noqa: E402
    MAX_SCRIPT_CHARS,
    MIN_ROUNDS_PER_STORY,
    MIN_SCRIPT_CHARS,
    build_offline_script,
    flatten_news,
    normalize_script,
    spoken_char_count,
)

LINE_RE = re.compile(r"^(阿希|阿明)\s*[:：]\s*(.+)$")
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
TITLE_ANNOUNCE_RE = re.compile(r"(標題係|标题是|標題是|标题係)\s*[:：]?", re.IGNORECASE)
VAGUE_RE = re.compile(
    r"(標題已經交代|标题已经交代|標題同來源|根据标题同来源|記住標題同來源)",
    re.IGNORECASE,
)
# Only count real story openings (not「收到，第1則我記住…」closers).
STORY_START_RE = re.compile(
    r"^第\s*([0-9一二三四五六七八九十]+)\s*則(?:嚟自|係|補充)"
)

WHAT_RE = re.compile(r"(發生|推出|融資|發布|發佈|宣布|完成|消息|動態|估值)")
ANALOGY_RE = re.compile(r"(好似|比喻|即係好似|可以咁理解|想像成)")
WHY_RE = re.compile(r"(重要|點解|影響|關乎|意義|值得|預示)")
TAKEAWAY_RE = re.compile(r"(takeaway|記住|收一句|今日記住|重點係)", re.IGNORECASE)

BLOCKING_CODES = frozenset(
    {
        "url",
        "title_announce",
        "english_dump",
        "title_only",
        "vague",
        "too_short",
        "shallow_story",
        "missing_goals",
        "too_few_stories",
        "ahi_no_summary",
    }
)


def log(message: str) -> None:
    print(message, file=sys.stderr)


def _cjk_count(text: str) -> int:
    return len(CJK_RE.findall(text or ""))


def _ascii_letter_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z]", text or ""))


def _dialogue_lines(script_text: str) -> list[tuple[int, str, str]]:
    rows: list[tuple[int, str, str]] = []
    for lineno, raw in enumerate(script_text.splitlines(), start=1):
        match = LINE_RE.match(raw.strip())
        if not match:
            continue
        rows.append((lineno, match.group(1), match.group(2).strip()))
    return rows


def _split_story_segments(
    rows: list[tuple[int, str, str]],
) -> list[list[tuple[int, str, str]]]:
    """Split dialogue into story segments starting at『第N則…』host openings."""
    starts: list[int] = []
    for idx, (_lineno, speaker, content) in enumerate(rows):
        if speaker == "阿希" and STORY_START_RE.search(content):
            starts.append(idx)
    if not starts:
        return []

    segments: list[list[tuple[int, str, str]]] = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(rows)
        segments.append(rows[start:end])
    return segments


def _round_count(segment: list[tuple[int, str, str]]) -> int:
    """Count 阿希/阿明 pairs (one back-and-forth = one round)."""
    if not segment:
        return 0
    # Prefer min of each speaker's lines; also count alternating pairs.
    ahi = sum(1 for _i, sp, _c in segment if sp == "阿希")
    ming = sum(1 for _i, sp, _c in segment if sp == "阿明")
    return min(ahi, ming)


def _segment_has_goals(segment: list[tuple[int, str, str]]) -> dict[str, bool]:
    blob = "\n".join(content for _i, _sp, content in segment)
    return {
        "what": bool(WHAT_RE.search(blob)),
        "analogy": bool(ANALOGY_RE.search(blob)),
        "why": bool(WHY_RE.search(blob)),
        "takeaway": bool(TAKEAWAY_RE.search(blob)),
    }


def find_script_issues(
    script_text: str,
    news_titles: list[str] | None = None,
) -> list[dict[str, str]]:
    """Return structured issues for lines/structure that should not go to TTS."""
    issues: list[dict[str, str]] = []
    titles = [t.strip() for t in (news_titles or []) if t and len(t.strip()) >= 18]
    title_lcs = [t.lower() for t in titles]
    rows = _dialogue_lines(script_text)

    for lineno, speaker, content in rows:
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

    ahi_content_lines = 0
    for _lineno, speaker, content in rows:
        if speaker != "阿希":
            continue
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

    spoken = spoken_char_count(script_text)
    if spoken < MIN_SCRIPT_CHARS:
        issues.append(
            {
                "code": "too_short",
                "line": "0",
                "speaker": "",
                "preview": "",
                "detail": (
                    f"spoken length {spoken} < {MIN_SCRIPT_CHARS} "
                    f"(need ~15–25 min / {MIN_SCRIPT_CHARS}–{MAX_SCRIPT_CHARS} chars)"
                ),
            }
        )
    elif spoken > MAX_SCRIPT_CHARS + 1500:
        # Soft upper bound: only flag extreme overruns (LLM runaway).
        issues.append(
            {
                "code": "too_long",
                "line": "0",
                "speaker": "",
                "preview": "",
                "detail": f"spoken length {spoken} is far above {MAX_SCRIPT_CHARS}",
            }
        )

    segments = _split_story_segments(rows)
    if len(segments) < 3:
        issues.append(
            {
                "code": "too_few_stories",
                "line": "0",
                "speaker": "",
                "preview": "",
                "detail": f"found {len(segments)} story segment(s); need 3–5",
            }
        )

    for seg_idx, segment in enumerate(segments, start=1):
        rounds = _round_count(segment)
        if rounds < MIN_ROUNDS_PER_STORY:
            first_line = str(segment[0][0]) if segment else "0"
            issues.append(
                {
                    "code": "shallow_story",
                    "line": first_line,
                    "speaker": "",
                    "preview": segment[0][2][:120] if segment else "",
                    "detail": (
                        f"story {seg_idx} has only {rounds} dialogue round(s); "
                        f"need {MIN_ROUNDS_PER_STORY}–8"
                    ),
                }
            )
        goals = _segment_has_goals(segment)
        missing = [name for name, ok in goals.items() if not ok]
        if missing:
            first_line = str(segment[0][0]) if segment else "0"
            issues.append(
                {
                    "code": "missing_goals",
                    "line": first_line,
                    "speaker": "",
                    "preview": segment[0][2][:120] if segment else "",
                    "detail": (
                        f"story {seg_idx} missing content goals: {', '.join(missing)}"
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
            f"  - [{issue['code']}] line {issue['line']} {issue.get('speaker')}: "
            f"{issue['detail']}"
        )

    repaired = repair_script_from_news(news_path)
    repaired_issues = find_script_issues(repaired, news_titles)
    blocking = [i for i in repaired_issues if i["code"] in BLOCKING_CODES]
    if blocking:
        raise RuntimeError(
            "Repaired script still has blocking issues: "
            + "; ".join(f"{i['code']}@{i['line']}: {i['detail']}" for i in blocking[:8])
        )

    script_path.write_text(repaired, encoding="utf-8")
    log(
        f"Rewrote {script_path} ({len(repaired)} chars, "
        f"spoken={spoken_char_count(repaired)})"
    )
    return repaired, issues, True


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Check podcast script before TTS; enforce length/depth and "
            "repair URL/title-only scripts"
        )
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
        text, issues, repaired = ensure_script_ok(
            script_path,
            news_path if news_path.exists() else None,
            repair=not args.no_repair,
        )
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc

    summary = {
        "ok": not issues or repaired,
        "repaired": repaired,
        "spoken_chars": spoken_char_count(text),
        "min_chars": MIN_SCRIPT_CHARS,
        "max_chars": MAX_SCRIPT_CHARS,
        "issue_count": len(issues),
        "issues": issues,
    }

    if not issues:
        log(
            f"Script quality check passed "
            f"(spoken_chars={summary['spoken_chars']})"
        )
        print(json.dumps({**summary, "ok": True}, ensure_ascii=False, indent=2))
        return

    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if args.no_repair:
        raise SystemExit(f"Script quality check failed with {len(issues)} issue(s)")
    if args.strict and not repaired:
        raise SystemExit(f"Script quality check failed with {len(issues)} issue(s)")
    log(f"Script quality check finished (repaired={repaired})")


if __name__ == "__main__":
    main()
