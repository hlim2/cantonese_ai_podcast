#!/usr/bin/env python3
"""Validate a podcast script before TTS.

Blocking issues fail the job. Yellow notes are logged and do not stop the
episode. Repair from news.json is off unless --repair is passed; the daily
workflow does not use it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from generate_script import (  # noqa: E402
    MIN_ROUNDS_PER_STORY,
    build_offline_script,
    flatten_news,
    normalize_script,
    spoken_char_count,
)

LINE_RE = re.compile(r"^(阿希|阿明)\s*[:：]\s*(.+)$")
HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
TITLE_ANNOUNCE_RE = re.compile(r"(標題係|标题是|標題是|标题係)\s*[:：]?", re.IGNORECASE)
VAGUE_RE = re.compile(
    r"(標題已經交代|标题已经交代|標題同來源|根据标题同来源|記住標題同來源)",
    re.IGNORECASE,
)
WHAT_RE = re.compile(
    r"(發生|推出|融資|發布|發佈|宣布|完成|消息|動態|估值|分析|報道|質疑|雜音|失速|新近|更新|公開|上架|發現|生成)"
)
WHY_RE = re.compile(r"(重要|點解|影響|關乎|意義|值得|預示|加注|信號|在意|關係|點樣)")
SOURCE_RE = re.compile(
    r"(TechCrunch|The\s*Verge|QbitAI|量子位|來源係|新聞來源|嚟自\s*(TechCrunch|The\s*Verge|QbitAI))",
    re.IGNORECASE,
)
WELCOME_RE = re.compile(
    r"(歡迎收聽|歡迎來到|大家好我是|我係阿希|今日焦點有|承接上一集|今天要來講)"
)
FILLER_RE = re.compile(r"(老實說|你知道嗎|坦白講|大家試想一下|你想想看|可是啊|意思就是說)")
HYPE_RE = re.compile(r"(炸裂|神器|顛覆|必看|震驚)")
# News-register and Mandarin function words. Spoken Cantonese rewrites these.
WRITTEN_RE = re.compile(
    r"(報導|报道|類型|类型|對抗|对抗|研究員發現|專門針對|"
    r"我們|你們|他們|她們|它們|這個|那個|這些|那些|"
    r"什麼|怎麼|為什麼|如何|並且|以及|因此|然而|於是|此外|"
    r"通過|進行|據悉|據報|指出|表示|認為|處於|信息|"
    r"顯示|實際上|課題|潛在|領域|嗎|"
    r"業務增長|適合大規模應用|傳統方案|降低成本|運送|"
    r"不能夠|越趨|另覓|啓動|財務影響|大規模技術故障|"
    r"向中國出貨|向.{0,6}出貨|"
    r"(?:TechCrunch|The\s*Verge|QbitAI|量子位)話|"
    r"唔係咁|係咁嘅|係咁|"
    r"百分咗|百分[^，。！？]{0,8}倍|"
    r"億[^，。！？]{0,6}千[一二三四五六七八九]萬|"
    r"給|適合|下集再聽|下集見|听日見|聽日見|明日見|聽眾|笑！|"
    r"%|\$)",
    re.IGNORECASE,
)
VIDEO_RE = re.compile(r"視頻")
SKIP_HEADINGS = frozenset({"開場", "收尾"})

BLOCKING_CODES = frozenset(
    {
        "url",
        "title_announce",
        "english_dump",
        "title_only",
        "vague",
        "shallow_story",
        "missing_goals",
        "missing_source",
        "story_count",
        "ahi_no_summary",
        "missing_angle",
        "welcome_opener",
        "filler",
        "hype",
        "written",
    }
)


def log(message: str) -> None:
    print(message, file=sys.stderr)


def _cjk_count(text: str) -> int:
    return len(CJK_RE.findall(text or ""))


def _ascii_letter_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z]", text or ""))


def _issue(
    code: str,
    *,
    line: str = "0",
    speaker: str = "",
    preview: str = "",
    detail: str,
    why: str,
    suggest: str,
    level: str = "red",
) -> dict[str, str]:
    return {
        "code": code,
        "level": level,
        "line": line,
        "speaker": speaker,
        "preview": preview[:120],
        "detail": detail,
        "why": why,
        "suggest": suggest,
    }


def parse_frontmatter(script_text: str) -> dict[str, str]:
    """Read the --- header. TTS never speaks these lines."""
    stripped = script_text.lstrip()
    if not stripped.startswith("---"):
        return {}
    parts = stripped.split("---", 2)
    if len(parts) < 3:
        return {}
    meta: dict[str, str] = {}
    current_key: str | None = None
    for raw in parts[1].splitlines():
        if not raw.strip():
            continue
        match = re.match(r"^([A-Za-z_]+)\s*:\s*(.*)$", raw)
        if match:
            current_key = match.group(1)
            meta[current_key] = match.group(2).strip()
            continue
        if current_key and raw.lstrip().startswith("-"):
            extra = raw.strip().lstrip("-").strip()
            if extra:
                prior = meta.get(current_key, "")
                meta[current_key] = f"{prior} {extra}".strip()
    return meta


def _sections(
    script_text: str,
) -> list[tuple[str, list[tuple[int, str, str]]]]:
    """Split on ## headings. Dialogue before the first heading has an empty title."""
    sections: list[tuple[str, list[tuple[int, str, str]]]] = []
    title = ""
    rows: list[tuple[int, str, str]] = []
    seen_heading = False
    for lineno, raw in enumerate(script_text.splitlines(), start=1):
        heading = HEADING_RE.match(raw.strip())
        if heading:
            if seen_heading or rows:
                sections.append((title, rows))
            title = heading.group(1).strip()
            rows = []
            seen_heading = True
            continue
        match = LINE_RE.match(raw.strip())
        if match:
            rows.append((lineno, match.group(1), match.group(2).strip()))
    if seen_heading or rows:
        sections.append((title, rows))
    return sections


def _story_segments(
    sections: list[tuple[str, list[tuple[int, str, str]]]],
) -> list[list[tuple[int, str, str]]]:
    stories: list[list[tuple[int, str, str]]] = []
    for title, rows in sections:
        if not title or title in SKIP_HEADINGS:
            continue
        stories.append(rows)
    return stories


def _opening_lines(
    sections: list[tuple[str, list[tuple[int, str, str]]]],
) -> list[tuple[int, str, str]]:
    for title, rows in sections:
        if title == "開場" and rows:
            return rows
    for title, rows in sections:
        if not title:
            return rows[:4]
        break
    if sections and sections[0][1]:
        return sections[0][1][:4]
    return []


def _round_count(segment: list[tuple[int, str, str]]) -> int:
    """Count 阿希/阿明 pairs (one back-and-forth = one round)."""
    if not segment:
        return 0
    ahi = sum(1 for _i, sp, _c in segment if sp == "阿希")
    ming = sum(1 for _i, sp, _c in segment if sp == "阿明")
    return min(ahi, ming)


def find_script_issues(
    script_text: str,
    news_titles: list[str] | None = None,
) -> list[dict[str, str]]:
    """Return structured issues. level=yellow does not block TTS."""
    issues: list[dict[str, str]] = []
    titles = [t.strip() for t in (news_titles or []) if t and len(t.strip()) >= 18]
    title_lcs = [t.lower() for t in titles]
    sections = _sections(script_text)
    rows = [row for _title, segment in sections for row in segment]

    meta = parse_frontmatter(script_text)
    angle = (meta.get("angle") or "").strip()
    if not angle:
        issues.append(
            _issue(
                "missing_angle",
                detail="header has no angle",
                why="聽眾要知今日貫穿幾則新聞嘅角度，唔係另一份目錄",
                suggest="在 --- header 寫一行非空的 angle: ，用一句話講今日主線",
            )
        )

    for lineno, speaker, content in _opening_lines(sections):
        if WELCOME_RE.search(content):
            issues.append(
                _issue(
                    "welcome_opener",
                    line=str(lineno),
                    speaker=speaker,
                    preview=content,
                    detail="opens like a show intro instead of the lead story",
                    why="開場報幕會拖慢入題",
                    suggest="刪掉歡迎收聽／自我介紹／今日焦點有，第一句就講聽眾會碰到嘅事",
                )
            )

    for lineno, speaker, content in rows:
        if URL_RE.search(content):
            issues.append(
                _issue(
                    "url",
                    line=str(lineno),
                    speaker=speaker,
                    preview=content,
                    detail="speaks a raw URL",
                    why="網址唔好讀出嚟",
                    suggest="刪掉 URL，改用來源名同粵語講發生咩事",
                )
            )

        if TITLE_ANNOUNCE_RE.search(content):
            issues.append(
                _issue(
                    "title_announce",
                    line=str(lineno),
                    speaker=speaker,
                    preview=content,
                    detail="announces headline with 標題係…",
                    why="報英文標題唔係解釋",
                    suggest="用一兩句粵語直接講發生咗咩事",
                )
            )

        if VAGUE_RE.search(content):
            issues.append(
                _issue(
                    "vague",
                    line=str(lineno),
                    speaker=speaker,
                    preview=content,
                    detail="vague title-only framing",
                    why="聽眾聽完仲係唔知事件",
                    suggest="用標題同摘要入面嘅事實講清楚",
                )
            )

        if FILLER_RE.search(content):
            issues.append(
                _issue(
                    "filler",
                    line=str(lineno),
                    speaker=speaker,
                    preview=content,
                    detail="uses a read-aloud filler phrase",
                    why="呢啲係讀稿腔，唔係內容",
                    suggest="刪掉老實說／你知道嗎／坦白講／大家試想一下，直接講內容",
                )
            )

        if WRITTEN_RE.search(content):
            issues.append(
                _issue(
                    "written",
                    line=str(lineno),
                    speaker=speaker,
                    preview=content,
                    detail="uses written Chinese or news-script wording",
                    why="書面語同新聞稿腔聽落唔係兩個主持傾偈",
                    suggest=(
                        "改成講出口嘅粵語。例如報導→話，類型→嗰類，對抗／專門針對→專搞／專打，"
                        "我們→我哋，什麼→咩，顯示→話，處於→仲係，"
                        "實際上→其實，課題→問題，潛在→可能，領域→方面，嗎→咩；"
                        "TechCrunch話→TechCrunch有篇文講／講緊；向中國出貨→出貨去中國；"
                        "啓動→一開／開機，不能夠→唔可以，越趨→越嚟越，另覓→另外搵；"
                        "業務增長→生意多咗，適合大規模應用→啱用喺好大規模，"
                        "傳統方案→舊方案，降低成本→平啲，運送→運；"
                        "係咁／係咁嘅→係啊，唔係咁→唔係啊；"
                        "300%→百分之三百，70%→七成，$1000→一千蚊。對白唔好留 % 或 $；"
                        "百分咗三十倍係錯嘅，三成或者百分之三十先係百分比，三十倍先係倍數，"
                        "標題同摘要冇寫嘅倍數唔好自己作；"
                        "九億三千五萬會少一個百位，$935 million 要寫九億三千五百萬；"
                        "給→畀，適合→啱，下集見／下集再聽／听日見／聽日見／明日見→拜拜，"
                        "聽眾→一般人／大家，笑！→哈哈"
                    ),
                )
            )

        if HYPE_RE.search(content):
            issues.append(
                _issue(
                    "hype",
                    line=str(lineno),
                    speaker=speaker,
                    preview=content,
                    detail="uses an empty hype word",
                    why="誇張詞冇講到具體發生咩",
                    suggest="改成具體事件同對聽眾嘅影響",
                )
            )

        if VIDEO_RE.search(content):
            issues.append(
                _issue(
                    "video_word",
                    line=str(lineno),
                    speaker=speaker,
                    preview=content,
                    detail="uses 視頻",
                    why="本節目用片或影片",
                    suggest="改成「片」或「影片」",
                    level="yellow",
                )
            )

        cjk = _cjk_count(content)
        ascii_letters = _ascii_letter_count(content)
        if ascii_letters >= 35 and cjk < 10:
            issues.append(
                _issue(
                    "english_dump",
                    line=str(lineno),
                    speaker=speaker,
                    preview=content,
                    detail="mostly English title/summary with little Cantonese",
                    why="聽眾要粵語解釋，唔係英文標題",
                    suggest="用粵語重講標題同摘要入面發生嘅事",
                )
            )

        content_l = content.lower()
        for title, title_l in zip(titles, title_lcs):
            if title_l in content_l and cjk < 12 and len(title_l) >= 18:
                issues.append(
                    _issue(
                        "title_only",
                        line=str(lineno),
                        speaker=speaker,
                        preview=content,
                        detail=f"reads news title almost verbatim: {title[:60]}",
                        why="照讀英文標題聽唔明",
                        suggest="保留專有名詞，其餘改寫成粵語",
                    )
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
            _issue(
                "ahi_no_summary",
                speaker="阿希",
                detail=(
                    f"阿希 only has {ahi_content_lines} Cantonese explanation "
                    "line(s); need summaries before TTS"
                ),
                why="阿希要解釋新聞，唔可以只報標題",
                suggest="每則由阿希用粵語講發生咩事同點解重要",
            )
        )

    segments = _story_segments(sections)
    if not 3 <= len(segments) <= 5:
        issues.append(
            _issue(
                "story_count",
                detail=f"found {len(segments)} story section(s); need 3–5",
                why="每日摘要係 3 至 5 則，開場同收尾唔算",
                suggest="用 ## 標題分開 3 至 5 則新聞；## 開場同 ## 收尾保留",
            )
        )

    for seg_idx, segment in enumerate(segments, start=1):
        first_line = str(segment[0][0]) if segment else "0"
        preview = segment[0][2] if segment else ""
        rounds = _round_count(segment)
        if rounds < MIN_ROUNDS_PER_STORY:
            issues.append(
                _issue(
                    "shallow_story",
                    line=first_line,
                    preview=preview,
                    detail=(
                        f"story {seg_idx} has only {rounds} dialogue round(s); "
                        f"need {MIN_ROUNDS_PER_STORY}–8"
                    ),
                    why="一則新聞要有來回，唔好一句報完",
                    suggest=f"呢則補到至少 {MIN_ROUNDS_PER_STORY} 輪阿希/阿明對答，講事件同影響",
                )
            )
        blob = "\n".join(content for _i, _sp, content in segment)
        missing: list[str] = []
        if not WHAT_RE.search(blob):
            missing.append("what")
        if not WHY_RE.search(blob):
            missing.append("why")
        if missing:
            issues.append(
                _issue(
                    "missing_goals",
                    line=first_line,
                    preview=preview,
                    detail=(
                        f"story {seg_idx} missing content goals: {', '.join(missing)}"
                    ),
                    why="每則要講發生咩事，同埋點解聽眾要在意",
                    suggest="用呢則自己嘅講法補上事件同影響，唔好套固定比喻或「記住」收結",
                )
            )
        if not SOURCE_RE.search(blob):
            issues.append(
                _issue(
                    "missing_source",
                    line=first_line,
                    preview=preview,
                    detail=f"story {seg_idx} does not state a news source",
                    why="聽眾要知消息邊度嚟",
                    suggest="喺對白講一次來源名（TechCrunch / The Verge / QbitAI），唔好讀 URL",
                )
            )

    return issues


def blocking_issues(issues: list[dict[str, str]]) -> list[dict[str, str]]:
    return [issue for issue in issues if issue.get("code") in BLOCKING_CODES]


def repair_script_from_news(news_path: Path, date_label: str | None = None) -> str:
    payload = json.loads(news_path.read_text(encoding="utf-8"))
    news_items = flatten_news(payload)
    label = date_label or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return normalize_script(build_offline_script(news_items, label))


def ensure_script_ok(
    script_path: Path,
    news_path: Path | None = None,
    *,
    repair: bool = False,
) -> tuple[str, list[dict[str, str]], bool]:
    """Validate script. Repair is off by default and is not the daily path.

    Returns (final_text, issues, repaired). Yellow issues may be present when
    repaired is False and there is nothing blocking.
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
    blocking = blocking_issues(issues)
    if not blocking:
        return text, issues, False

    if not repair:
        return text, issues, False

    if not news_path or not news_path.exists():
        raise RuntimeError(
            "Script failed quality check and news.json is missing for repair: "
            + "; ".join(f"{i['code']}@{i['line']}" for i in blocking[:8])
        )

    log(
        "Script quality check failed "
        f"({len(blocking)} blocking issue(s)); rewriting Cantonese offline script from "
        f"{news_path}"
    )
    for issue in blocking[:12]:
        log(
            f"  - [{issue['code']}] line {issue['line']} {issue.get('speaker')}: "
            f"{issue['detail']}"
        )

    repaired = repair_script_from_news(news_path)
    repaired_issues = find_script_issues(repaired, news_titles)
    still_blocking = blocking_issues(repaired_issues)
    if still_blocking:
        raise RuntimeError(
            "Repaired script still has blocking issues: "
            + "; ".join(
                f"{i['code']}@{i['line']}: {i['detail']}" for i in still_blocking[:8]
            )
        )

    script_path.write_text(repaired, encoding="utf-8")
    log(
        f"Rewrote {script_path} ({len(repaired)} chars, "
        f"spoken={spoken_char_count(repaired)})"
    )
    return repaired, issues, True


def _summary(
    text: str,
    issues: list[dict[str, str]],
    repaired: bool,
) -> dict[str, object]:
    blocking = blocking_issues(issues)
    yellow = [issue for issue in issues if issue.get("level") == "yellow"]
    return {
        "ok": not blocking,
        "repaired": repaired,
        "spoken_chars": spoken_char_count(text),
        "issue_count": len(issues),
        "blocking_count": len(blocking),
        "yellow_count": len(yellow),
        "issues": issues,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Check podcast script before TTS. Exits non-zero when blocking "
            "issues remain. Yellow notes do not fail the run."
        )
    )
    parser.add_argument("--script", default="podcast_script.md")
    parser.add_argument("--news", default="news.json")
    parser.add_argument(
        "--lint-out",
        default="",
        help="Write the JSON report to this path as well as stdout",
    )
    parser.add_argument(
        "--repair",
        action="store_true",
        help="Rewrite from news.json if blocking issues remain (not used by the daily workflow)",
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
            repair=args.repair,
        )
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc

    summary = _summary(text, issues, repaired)
    payload = json.dumps(summary, ensure_ascii=False, indent=2)
    print(payload)
    if args.lint_out:
        Path(args.lint_out).write_text(payload + "\n", encoding="utf-8")

    blocking = blocking_issues(issues)
    yellow = [issue for issue in issues if issue.get("level") == "yellow"]
    for issue in yellow:
        log(
            f"  yellow [{issue['code']}] line {issue['line']}: {issue['detail']}"
        )

    if not blocking:
        log(
            f"Script quality check passed "
            f"(spoken_chars={summary['spoken_chars']}, yellow={len(yellow)})"
        )
        return

    for issue in blocking[:12]:
        log(
            f"  - [{issue['code']}] line {issue['line']} {issue.get('speaker')}: "
            f"{issue['detail']}"
        )
    raise SystemExit(
        f"Script quality check failed with {len(blocking)} blocking issue(s)"
    )


if __name__ == "__main__":
    main()
