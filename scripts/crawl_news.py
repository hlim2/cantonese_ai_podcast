#!/usr/bin/env python3
"""Crawl AI news sources into news.json with titles and short summaries."""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/91.0.4472.124 Safari/537.36"
    )
}

AI_LINK_KEYWORDS = (
    "ai",
    "intelligence",
    "model",
    "llm",
    "openai",
    "anthropic",
    "nvidia",
    "google",
    "microsoft",
    "meta",
    "claude",
    "gpt",
    "robot",
    "cyber",
    "agent",
)

TITLE_FILTER_KEYWORDS = (
    "ai",
    "artificial intelligence",
    "model",
    "llm",
    "gpt",
)

TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")


def log(message: str) -> None:
    print(message, file=sys.stderr)


def clean_text(value: str | None, limit: int = 400) -> str:
    if not value:
        return ""
    text = html.unescape(TAG_RE.sub(" ", value))
    text = SPACE_RE.sub(" ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def title_from_url(url: str) -> str:
    """Fallback readable title from a news URL slug."""
    path = unquote((url or "").rstrip("/").split("?")[0])
    slug = path.rsplit("/", 1)[-1]
    if not slug or slug.endswith(".html"):
        slug = slug[: -5] if slug.endswith(".html") else slug
    words = [w for w in re.split(r"[-_]+", slug) if w]
    if not words:
        return url
    title = " ".join(words)
    return title[:1].upper() + title[1:]


def fetch_article_meta(url: str) -> tuple[str, str]:
    """Return (title, summary) from Open Graph / meta tags when available."""
    try:
        response = requests.get(url, headers=HEADERS, timeout=12)
        if response.status_code != 200:
            return "", ""
        page = response.text
    except Exception as exc:
        log(f"Meta fetch failed for {url}: {exc}")
        return "", ""

    def meta(pattern: str) -> str:
        match = re.search(pattern, page, flags=re.IGNORECASE)
        return clean_text(match.group(1) if match else "")

    title = (
        meta(r'property=["\']og:title["\']\s+content=["\']([^"\']+)["\']')
        or meta(r'content=["\']([^"\']+)["\']\s+property=["\']og:title["\']')
        or meta(r"<title>([^<]+)</title>")
    )
    # Drop site suffix like " | TechCrunch"
    title = re.sub(r"\s+[|\-–—]\s+TechCrunch\s*$", "", title, flags=re.IGNORECASE).strip()

    summary = (
        meta(r'property=["\']og:description["\']\s+content=["\']([^"\']+)["\']')
        or meta(r'content=["\']([^"\']+)["\']\s+property=["\']og:description["\']')
        or meta(r'name=["\']description["\']\s+content=["\']([^"\']+)["\']')
        or meta(r'content=["\']([^"\']+)["\']\s+name=["\']description["\']')
    )
    return title, summary


def get_techcrunch_news(date_str: str) -> list[dict[str, str]]:
    url = f"https://techcrunch.com/{date_str}/"
    log(f"Crawling TechCrunch: {url}")
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        if response.status_code != 200:
            log(f"TechCrunch failed with status {response.status_code}")
            return []

        pattern = rf'href="(https://techcrunch\.com/{date_str}/[^"]+)"'
        links = sorted(set(re.findall(pattern, response.text)))
        links = [
            link
            for link in links
            if any(keyword in link.lower() for keyword in AI_LINK_KEYWORDS)
        ]

        articles: list[dict[str, str]] = []
        for link in links:
            title, summary = fetch_article_meta(link)
            if not title:
                title = title_from_url(link)
            articles.append(
                {
                    "title": title,
                    "link": link,
                    "summary": summary,
                }
            )
            log(f"TechCrunch article: {title[:80]}")
        return articles
    except Exception as exc:
        log(f"Error TechCrunch: {exc}")
        return []


def parse_rss(url: str, window_start, window_end, ai_filter: bool = False) -> list[dict]:
    log(f"Parsing RSS: {url}")
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        if response.status_code != 200:
            log(f"RSS failed with status {response.status_code}")
            return []

        root = ET.fromstring(response.content)
        articles: list[dict] = []

        if (
            "http://www.w3.org/2005/Atom" in root.tag
            or root.find("{http://www.w3.org/2005/Atom}entry") is not None
        ):
            for entry in root.findall(".//{http://www.w3.org/2005/Atom}entry"):
                title_el = entry.find("{http://www.w3.org/2005/Atom}title")
                link_el = entry.find("{http://www.w3.org/2005/Atom}link")
                pub_el = entry.find("{http://www.w3.org/2005/Atom}published")
                summary_el = entry.find("{http://www.w3.org/2005/Atom}summary")
                content_el = entry.find("{http://www.w3.org/2005/Atom}content")

                title = clean_text(title_el.text if title_el is not None else "")
                link = ""
                if link_el is not None:
                    link = link_el.attrib.get("href") or (link_el.text or "")
                if pub_el is None or not pub_el.text:
                    continue
                pub_date = datetime.fromisoformat(pub_el.text.replace("Z", "+00:00"))
                summary = clean_text(
                    (summary_el.text if summary_el is not None else None)
                    or (content_el.text if content_el is not None else None)
                )

                if window_start <= pub_date <= window_end:
                    if not ai_filter or any(k in title.lower() for k in TITLE_FILTER_KEYWORDS):
                        articles.append(
                            {
                                "title": title,
                                "link": link,
                                "summary": summary,
                                "date": pub_date.isoformat(),
                            }
                        )
        else:
            for item in root.findall(".//item"):
                title = clean_text(item.findtext("title"))
                link = (item.findtext("link") or "").strip()
                pub_date_str = item.findtext("pubDate")
                summary = clean_text(
                    item.findtext("description")
                    or item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
                )

                formats = [
                    "%a, %d %b %Y %H:%M:%S %z",
                    "%a, %d %b %Y %H:%M:%S GMT",
                ]
                pub_date = None
                for fmt in formats:
                    try:
                        pub_date = datetime.strptime(pub_date_str or "", fmt)
                        if pub_date.tzinfo is None:
                            pub_date = pub_date.replace(tzinfo=timezone.utc)
                        break
                    except ValueError:
                        continue

                if pub_date and window_start <= pub_date <= window_end:
                    if not ai_filter or any(k in title.lower() for k in TITLE_FILTER_KEYWORDS):
                        articles.append(
                            {
                                "title": title,
                                "link": link,
                                "summary": summary,
                                "date": pub_date.isoformat(),
                            }
                        )

        return articles
    except Exception as exc:
        log(f"Error RSS {url}: {exc}")
        return []


def main() -> None:
    parser = argparse.ArgumentParser(description="Crawl AI news sources")
    parser.add_argument(
        "--output",
        default="news.json",
        help="Path to write crawled news JSON",
    )
    args = parser.parse_args()

    today = datetime.now(timezone.utc).date()
    yesterday = today - timedelta(days=1)

    # HKT: [前一日] 06:00 → [今日] 05:59
    # Approximate UTC window used by the original skill.
    window_start = datetime(
        yesterday.year, yesterday.month, yesterday.day, 22, 0, 0, tzinfo=timezone.utc
    )
    window_end = datetime(
        today.year, today.month, today.day, 5, 59, 59, tzinfo=timezone.utc
    )

    tc_date_str = yesterday.strftime("%Y/%m/%d")
    results = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "TechCrunch": get_techcrunch_news(tc_date_str),
        "TheVerge": parse_rss(
            "https://www.theverge.com/rss/index.xml",
            window_start,
            window_end,
            ai_filter=True,
        ),
        "QbitAI": parse_rss(
            "https://www.qbitai.com/feed",
            window_start,
            window_end,
        ),
    }

    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(results, handle, indent=2, ensure_ascii=False)

    log(f"Wrote {args.output}")

    # Windows self-hosted runners may use a non-UTF-8 console code page.
    output_json = json.dumps(results, indent=2, ensure_ascii=False)
    try:
        print(output_json)
    except UnicodeEncodeError:
        print(json.dumps(results, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
