#!/usr/bin/env python3
"""Generate a Cantonese podcast script from crawled news via OpenAI-compatible API."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

# Transient gateway / proxy failures that should trigger retry + alternate configs.
_GATEWAY_ERROR_MARKERS = (
    "no healthy upstream",
    "upstream connect error",
    "connection refused",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "503 service",
    "502 bad",
    "504 gateway",
)

SYSTEM_PROMPT = """你係「AI 日報」粵語 Podcast 編劇。
請用香港粵語口語（書面可以夾雜粵語詞），寫一段雙主持對話稿。

語氣要求（好重要）：
- 語氣自然、親切、似真人 Podcast
- 避免太書面、太新聞稿、太機械式
- 多用短句、口語反應（例如：係呀、吓、真係、即係、咁呀）
- 對話要有來有往，像兩個人傾偈，唔好似輪流讀稿

主持角色：
- 阿希：女主持，溫暖親切、帶住輕鬆主持感（唔好太正襟危坐新聞腔），負責帶新聞同用粵語淺白解釋重點（發生咩事、點解重要）
- 阿明：男主持，好奇隨和，扮演 AI 新手，負責發問、插咀、講出聽眾疑慮

硬性要求：
1. 只輸出對話稿本身，不要前言、不要 Markdown 標題、不要 JSON
2. 每一句必須用下面格式其中一種開頭：
   阿希: ...
   阿明: ...
3. 先寫開場，再講 3 至 5 則最重要 AI 新聞，最後結尾
4. 每則新聞必須有 6 至 8 輪對話（阿希/阿明一來一回算一輪），要有足夠深度，唔好草草帶過
5. 每則新聞必須齊全四個內容目標：
   (a) 清楚講發生咗咩事
   (b) 用簡單比喻解釋陌生概念
   (c) 講點解對 AI 發展／日常生活／未來重要
   (d) 用一句易記嘅 takeaway 收結
6. 總字數必須大約 3500 至 5500 字（約 15 至 25 分鐘口播長度）；唔好短過 3500
7. 如果新聞不足，可以合併相關新聞，但唔好虛構具體公司數據
8. 絕對唔可以朗讀、複述或逐字講出 URL / 網址 / https 連結；連結只係幕後參考
9. 必須根據每則新聞嘅「標題 + 摘要」用粵語講內容；唔可以淨係報英文標題，亦唔可以照讀英文摘要原文
10. 阿希帶新聞時要先用一兩句粵語講清楚發生咗咩事，之後先解釋；唔好用「標題係：…」開頭
"""


def log(message: str) -> None:
    print(message, file=sys.stderr)


# #region agent log
def _agent_dbg(hypothesis_id: str, location: str, message: str, data: dict[str, Any]) -> None:
    """Safe NDJSON debug to stderr + local file. Never logs secrets."""
    payload = {
        "sessionId": "840db8",
        "runId": os.getenv("GITHUB_RUN_ID", "local"),
        "hypothesisId": hypothesis_id,
        "location": location,
        "message": message,
        "data": data,
        "timestamp": int(time.time() * 1000),
    }
    line = json.dumps(payload, ensure_ascii=False)
    print(f"DEBUG_840db8 {line}", file=sys.stderr)
    try:
        with open("debug-840db8.log", "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _probe_endpoint(api_key: str, base_url: str, model: str) -> dict[str, Any]:
    """Tiny probe to see whether a base URL accepts the model."""
    url = base_url.rstrip("/") + "/chat/completions"
    try:
        response = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "temperature": 0,
                # Required by APIFree for Qwen3; harmless for other chat models.
                "enable_thinking": False,
                "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
            },
            timeout=60,
        )
        try:
            data = response.json()
        except ValueError:
            return {
                "base_url": base_url,
                "http_status": response.status_code,
                "json": False,
                "text_prefix": response.text[:120],
            }
        err = data.get("error") if isinstance(data, dict) else None
        return {
            "base_url": base_url,
            "http_status": response.status_code,
            "json": True,
            "has_choices": isinstance(data, dict) and "choices" in data,
            "body_code": data.get("code") if isinstance(data, dict) else None,
            "error_code": err.get("code") if isinstance(err, dict) else None,
            "error_message": err.get("message") if isinstance(err, dict) else None,
            "served_by": data.get("served_by") if isinstance(data, dict) else None,
        }
    except requests.RequestException as exc:
        return {"base_url": base_url, "exception": type(exc).__name__, "msg": str(exc)[:160]}


def _list_models(api_key: str, base_url: str) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/models"
    try:
        response = requests.get(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30,
        )
        try:
            data = response.json()
        except ValueError:
            return {
                "base_url": base_url,
                "http_status": response.status_code,
                "json": False,
                "text_prefix": response.text[:120],
            }
        ids: list[str] = []
        if isinstance(data, dict):
            for item in data.get("data") or []:
                if isinstance(item, dict) and item.get("id"):
                    ids.append(str(item["id"]))
        skyclaw = [mid for mid in ids if "skyclaw" in mid.lower() or "skywork" in mid.lower()]
        return {
            "base_url": base_url,
            "http_status": response.status_code,
            "json": True,
            "model_count": len(ids),
            "skyclaw_or_skywork_ids": skyclaw[:30],
            "sample_ids": ids[:20],
            "body_code": data.get("code") if isinstance(data, dict) else None,
            "error": data.get("error") if isinstance(data, dict) else None,
        }
    except requests.RequestException as exc:
        return {"base_url": base_url, "exception": type(exc).__name__, "msg": str(exc)[:160]}


# #endregion


def _title_from_url(url: str) -> str:
    """Readable fallback when an article only has a URL."""
    path = (url or "").rstrip("/").split("?")[0]
    slug = path.rsplit("/", 1)[-1]
    words = [w for w in re.split(r"[-_]+", slug) if w]
    if not words:
        return url
    title = " ".join(words)
    return title[:1].upper() + title[1:]


def _normalize_article(source: str, raw: Any) -> dict[str, str] | None:
    """Accept legacy bare-URL TechCrunch entries or {title, link, summary} objects."""
    if isinstance(raw, str):
        link = raw.strip()
        if not link:
            return None
        return {
            "source": source,
            "title": _title_from_url(link),
            "link": link,
            "summary": "",
        }
    if not isinstance(raw, dict):
        return None
    link = str(raw.get("link") or "").strip()
    title = str(raw.get("title") or "").strip()
    summary = str(raw.get("summary") or raw.get("description") or "").strip()
    if not title and link:
        title = _title_from_url(link)
    if not title and not link:
        return None
    # Never keep a bare URL as the spoken title.
    if title.startswith("http://") or title.startswith("https://"):
        title = _title_from_url(title)
    return {
        "source": source,
        "title": title,
        "link": link,
        "summary": summary,
    }


def flatten_news(payload: dict[str, Any]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []

    for raw in payload.get("TechCrunch") or []:
        item = _normalize_article("TechCrunch", raw)
        if item:
            items.append(item)

    for raw in payload.get("TheVerge") or []:
        item = _normalize_article("The Verge", raw)
        if item:
            items.append(item)

    for raw in payload.get("QbitAI") or []:
        item = _normalize_article("QbitAI", raw)
        if item:
            items.append(item)

    # De-duplicate by link/title while preserving order.
    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for item in items:
        key = (item.get("link") or item.get("title") or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _looks_like_gateway_error(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _GATEWAY_ERROR_MARKERS)


def _is_recoverable_apifree_error(data: dict[str, Any]) -> bool:
    """True when retrying another apifree model/base URL may succeed."""
    if not isinstance(data, dict):
        return False
    if data.get("_non_json") or data.get("_transport_error"):
        return True
    if isinstance(data.get("code"), int) and int(data["code"]) >= 400:
        return True
    err = data.get("error")
    if not isinstance(err, dict):
        return False
    code = str(err.get("code") or "").lower()
    msg = str(err.get("message") or "").lower()
    if code in (
        "model_not_found",
        "model_schema_not_found",
        "upstream_error",
        "server_error",
        "timeout",
    ):
        return True
    if "model schema not found" in msg or "model not exist" in msg:
        return True
    if _looks_like_gateway_error(msg):
        return True
    return False


def _is_skyclaw_model(model: str) -> bool:
    lowered = (model or "").lower()
    return "skyclaw" in lowered or "skywork" in lowered


def _general_chat_models() -> list[str]:
    """Models that live on the general APIFree /v1 gateway (not SkyClaw agent)."""
    env_extra = [
        part.strip()
        for part in (os.getenv("OPENAI_FALLBACK_MODELS") or "").split(",")
        if part.strip() and not _is_skyclaw_model(part)
    ]
    defaults = [
        "qwen/qwen3-32b",
        "qwen/qwen3-8b",
        "deepseek-chat",
        "gpt-4o-mini",
    ]
    ordered: list[str] = []
    seen: set[str] = set()
    for mid in [*env_extra, *defaults]:
        if mid in seen:
            continue
        seen.add(mid)
        ordered.append(mid)
    return ordered


def _skyclaw_model_ids(primary_model: str) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for mid in (
        primary_model,
        "skywork-ai/skyclaw-v1-lite",
        "skywork-ai/skyclaw-v1",
        "skyclaw-v1-lite",
        "skyclaw-v1",
    ):
        if not _is_skyclaw_model(mid) or mid in seen:
            continue
        seen.add(mid)
        ordered.append(mid)
    return ordered


def _apifree_fallback_configs(model: str, base_url: str) -> list[tuple[str, str]]:
    """Ordered (base_url, model) pairs after the primary config fails.

    Runtime evidence (GitHub Actions 39400124359):
    - /v1 + skywork-ai/skyclaw-v1-lite → JSON error "model schema not found"
    - /agent/v1 + skywork-ai/skyclaw-v1-lite → non-JSON "no healthy upstream"
    So after SkyClaw fails, prefer general /v1 chat models (Qwen/etc.) before
    burning more SkyClaw aliases on the wrong gateway.
    """
    seen: set[tuple[str, str]] = set()
    ordered: list[tuple[str, str]] = []

    def add(url: str, mid: str) -> None:
        key = (url.rstrip("/"), mid)
        if key in seen:
            return
        seen.add(key)
        ordered.append(key)

    add(base_url, model)
    if "apifree.ai" not in base_url.lower():
        return ordered

    general_v1 = "https://api.apifree.ai/v1"
    agent_v1 = "https://api.apifree.ai/agent/v1"
    general_models = _general_chat_models()
    skyclaw_models = _skyclaw_model_ids(model)

    # 1) General chat models on /v1 (works when SkyClaw schema is missing there).
    for mid in general_models:
        add(general_v1, mid)

    # 2) SkyClaw only on the agent endpoint (where the schema exists when healthy).
    for mid in skyclaw_models:
        add(agent_v1, mid)

    # 3) Also try the configured base with general models (if it wasn't /v1).
    for mid in general_models:
        add(base_url, mid)

    # 4) Last: SkyClaw aliases on /v1 in case APIFree restores that schema.
    for mid in skyclaw_models:
        add(general_v1, mid)

    return ordered


def _money_to_cantonese(raw: str) -> str:
    """Convert $4.5M / $1.5B style amounts into spoken Cantonese."""
    match = re.search(
        r"\$?\s*([\d]+(?:\.\d+)?)\s*([MBK]|million|billion|thousand)?",
        raw,
        flags=re.IGNORECASE,
    )
    if not match:
        return raw.strip()
    amount = match.group(1)
    unit = (match.group(2) or "").lower()
    if unit in ("b", "billion"):
        return f"{amount} 億美元"
    if unit in ("m", "million"):
        return f"{amount} 百萬美元"
    if unit in ("k", "thousand"):
        return f"{amount} 千美元"
    return f"{amount} 美元"


def _guess_entities(title: str, summary: str) -> list[str]:
    company_names = (
        "OpenAI",
        "Anthropic",
        "Claude",
        "ChatGPT",
        "Google",
        "Gemini",
        "Meta",
        "Microsoft",
        "Nvidia",
        "Apple",
        "Amazon",
        "Exa",
        "Valkai",
        "AgentPhone",
        "Messenger",
        "Roblox",
        "Muse",
    )
    investor_names = ("Sequoia", "a16z", "Index", "YC", "Citadel", "Ramp")
    blob = f"{title} {summary}"

    companies: list[str] = []
    investors: list[str] = []
    for name in company_names:
        if re.search(rf"\b{re.escape(name)}\b", blob, flags=re.IGNORECASE):
            if name not in companies:
                companies.append(name)
    for name in investor_names:
        if re.search(rf"\b{re.escape(name)}\b", blob, flags=re.IGNORECASE):
            if name not in investors:
                investors.append(name)

    # Prefer a startup-looking ProperCase token near "startup X" in the title.
    startup = re.search(
        r"\bstartup\s+([A-Z][A-Za-z0-9]+)\b",
        title or "",
        flags=re.IGNORECASE,
    )
    if startup:
        token = startup.group(1)
        canonical = next((n for n in company_names if n.lower() == token.lower()), token)
        if canonical not in companies:
            companies.insert(0, canonical)

    if not companies:
        token = re.search(r"\b([A-Z][A-Za-z0-9]{2,})\b", title or "")
        if token and token.group(1) not in {"AI", "US", "CEO"}:
            companies.append(token.group(1))

    # Company first; keep at most one investor for color.
    ordered = companies[:2]
    if investors and len(ordered) < 3:
        ordered.append(investors[0])
    return ordered[:3]


def _cantonese_story(title: str, summary: str, source: str) -> dict[str, str]:
    """Build spoken Cantonese beats from English title/summary for offline fallback."""
    title = (title or "").strip()
    summary = (summary or "").strip()
    source = (source or "來源").strip()
    blob = f"{title}. {summary}".strip()
    entities = _guess_entities(title, summary)
    who = "、".join(entities) if entities else "有間 AI 公司"

    money_match = re.search(
        r"\$\s*[\d]+(?:\.\d+)?\s*(?:[MBK]|million|billion)?",
        blob,
        flags=re.IGNORECASE,
    )
    money = _money_to_cantonese(money_match.group(0)) if money_match else ""

    lowered = blob.lower()
    if any(k in lowered for k in ("raises", "raised", "series a", "series b", "funding", "valuation")):
        topic = "融資同估值"
        if money:
            what = f"{who} 新近完成一輪融資，金額大概係 {money} 呢個量級。"
        else:
            what = f"{who} 有新嘅融資／估值動態，市場對佢哋嘅 AI 業務好有興趣。"
        why = "呢類新聞反映投資人而家仲肯落重注喺 AI 應用同基礎設施。"
        takeaway = f"記住 {who} 呢單融資／估值消息，睇下資金仲追唔追 AI。"
    elif any(k in lowered for k in ("launch", "launches", "released", "release", "rolls out", "introduces")):
        topic = "產品發布"
        what = f"{who} 推出咗新功能或者新產品，想令更多人用到佢哋嘅 AI 服務。"
        why = "產品一落地，往往會直接影響我哋日常點樣用 AI。"
        takeaway = f"留意 {who} 呢次新功能，之後用唔用得到先係關鍵。"
    elif any(k in lowered for k in ("download", "app store", "iphone app", "most downloaded")):
        topic = "用戶採用"
        what = f"{who} 喺下載榜或者用戶量方面再有新表現，顯示大家仲好積極用 AI 應用。"
        why = "採用率一升，成個 AI 生態嘅競爭格局都會變。"
        takeaway = f"記住 {who} 喺用戶端仍然好強勢。"
    elif any(k in lowered for k in ("warning", "warn", "risk", "crack", "losing steam", "slow")):
        topic = "風險警示"
        what = f"有新分析話 {who if entities else 'AI 行業'} 嘅增長或者投資邏輯開始出現雜音。"
        why = "熱潮唔係永遠直線向上，聽眾亦要識得分開炒作同實質需求。"
        takeaway = "今次 takeaway：樂觀之餘都要睇風險信號。"
    else:
        topic = "行業動態"
        what = f"嚟自 {source} 嘅一則動態，主角係 {who}，重點係行業最新走勢同產品／策略變化。"
        why = "跟住呢啲更新，會比較容易判斷邊啲 AI 趨勢係真係嚟緊。"
        takeaway = f"記住呢則關於 {who} 嘅更新，之後有空再睇細節。"

    # Enrich explanation with a few concrete Cantonese cues extracted from the English text.
    extras: list[str] = []
    if re.search(r"\bphone number", lowered):
        extras.append("重點係畀 AI agent 自己攞電話號碼同通訊能力")
    if re.search(r"\bdrug discovery\b", lowered):
        extras.append("方向係用 AI 做藥物研發")
    if re.search(r"\bsearch\b", lowered) and "exa" in lowered:
        extras.append("Exa 想做畀 AI agent 用嘅搜尋引擎")
    if re.search(r"jevons", lowered):
        extras.append("有人質疑 AI 基建開支嘅「越用越多」邏輯係咪開始失速")
    if re.search(r"\bmuse\b", lowered) or re.search(r"\bmessenger\b", lowered):
        extras.append("Meta 想將 Muse 助手放進即時通訊，降低使用門檻")
    if re.search(r"\bminis?\b", lowered) and "google" in lowered:
        extras.append("Google 亦同步推 AI agent mini 助手")
    if money and "融資" not in what:
        extras.append(f"消息亦提到大約 {money} 呢個量級")

    if extras:
        what = what + " " + "；".join(extras) + "。"

    # Simple spoken analogies by topic (keeps offline scripts deep enough for TTS gate).
    if topic == "融資同估值":
        analogy = (
            f"可以咁理解：好似間舖愈開愈旺，唔單止有人嚟幫襯，仲有人肯預先借更多貨畀你鋪貨；"
            f"{who} 攞到呢筆錢，就係市場覺得佢哋有機會做大。"
        )
    elif topic == "產品發布":
        analogy = (
            f"好似手機突然多咗個實用新掣，以前要自己撳十幾個步驟，而家一掣搞掂；"
            f"{who} 呢次就係想令 AI 用起來冇咁麻煩。"
        )
    elif topic == "用戶採用":
        analogy = (
            "好似餐廳排隊突然長咗一截，唔一定證明餸最好食，但至少證明呢個時段好多人想試；"
            "AI 應用嘅下載同活躍都係同一道理。"
        )
    elif topic == "風險警示":
        analogy = (
            "好似夏天人人搶住買風扇，工廠就狂加產線；但如果天氣轉涼，風扇未必賣得晒。"
            "AI 基建投資都要小心需求係咪真係跟得上。"
        )
    else:
        analogy = (
            f"可以將 {who} 呢則消息想像成交通燈轉色：唔一定即刻塞車或者暢通，"
            "但係畀司機一個要唔要改路線嘅信號。"
        )

    detail = (
        f"再具體啲講，來源係 {source}，核心人物／機構係 {who}。"
        f"我哋唔會讀網址，只抓事件本身、金額／產品動作、同市場點解突然討論佢。"
        f"你當呢則係一個『發生咗咩改變』嘅簡報就得。"
    )
    daily = (
        "對日常嚟講，可能影響你之後用邊個 AI 工具、資料安唔安全、工作流會唔會被取代，"
        "又或者成個行業會唔會再燒錢。聽完可以問自己：我下周會唔會因此改習慣？"
    )
    future = (
        "放到未來一兩年，呢類消息往往預示下一批產品同資本會集中喺邊度；"
        "早啲建立直覺，之後見到相似新聞就唔使從頭學過。"
    )

    intro = f"第{{idx}}則嚟自 {source}，呢則係關於{topic}。"
    return {
        "intro": intro,
        "explain": what,
        "detail": detail,
        "analogy": analogy,
        "follow": why,
        "daily": daily,
        "future": future,
        "takeaway": takeaway,
        "who": who,
        "topic": topic,
    }


# Target spoken length for a 15–25 minute Cantonese episode.
MIN_SCRIPT_CHARS = 3500
MAX_SCRIPT_CHARS = 5500
MIN_ROUNDS_PER_STORY = 6
TARGET_ROUNDS_PER_STORY = 8


def spoken_char_count(script_text: str) -> int:
    """Count spoken characters (dialogue content only, no speaker labels)."""
    total = 0
    line_re = re.compile(r"^(阿希|阿明)\s*[:：]\s*(.+)$")
    for raw in script_text.splitlines():
        match = line_re.match(raw.strip())
        if match:
            total += len(match.group(2).strip())
    return total


def build_offline_script(news_items: list[dict[str, str]], date_label: str) -> str:
    """Deterministic deep 阿希/阿明 script (15–25 min target) when LLM is unreachable."""
    # Prefer 4 stories so 8 rounds each can land near 3500–5500 spoken chars.
    items = news_items[:4] or [
        {
            "source": "AI 日報",
            "title": "今日未能即時取得外部新聞來源",
            "link": "",
            "summary": "暫時未有可用摘要，先做一集簡短開場。",
        }
    ]
    lines: list[str] = [
        "阿希: 各位早晨，歡迎收聽今日嘅 AI 日報。我係阿希。",
        f"阿明: 早晨阿希，今日係 {date_label}，我準備好聽一集大約十五到廿五分鐘嘅 AI 速遞。",
        "阿希: 好，我哋會用粵語口語慢慢傾，每則新聞都會講清楚發生咩事、用比喻解釋、再講點解重要。",
        "阿明: 得，你開波啦，我負責幫聽眾發問。",
    ]
    for idx, item in enumerate(items, start=1):
        title = (item.get("title") or "未命名新聞").strip()
        if title.startswith("http://") or title.startswith("https://"):
            title = _title_from_url(title)
        source = (item.get("source") or "來源不詳").strip()
        summary = (item.get("summary") or "").strip()
        story = _cantonese_story(title, summary, source)
        intro = story["intro"].format(idx=idx)
        # 8 rounds (阿希/阿明 pairs) covering the four content goals.
        lines.extend(
            [
                # Round 1: what happened (intro)
                f"阿希: {intro}",
                "阿明: 吓，咁實際發生咗咩事？用淺白啲講得唔得？",
                # Round 2: what happened (detail)
                f"阿希: {story['explain']}",
                "阿明: 仲有冇再具體少少嘅背景？我怕自己聽漏咗。",
                # Round 3: more detail
                f"阿希: {story['detail']}",
                "阿明: 有啲概念我唔熟，有冇簡單比喻幫我建立畫面？",
                # Round 4: analogy
                f"阿希: {story['analogy']}",
                "阿明: 明白啲喇。咁對 AI 發展嚟講，點解呢則值得停低睇？",
                # Round 5: why it matters (industry)
                f"阿希: {story['follow']}",
                "阿明: 同我哋日常生活又有冇關係？會唔會太遠？",
                # Round 6: daily life
                f"阿希: {story['daily']}",
                "阿明: 如果望遠啲，對未來一两年又預示咗咩？",
                # Round 7: future
                f"阿希: {story['future']}",
                "阿明: 好，幫我收一句 takeaway，我好易唔記得細節。",
                # Round 8: takeaway + bridge
                f"阿希: 記住呢句就得：{story['takeaway']}",
                f"阿明: 收到，第{idx}則我記住係關於 {story['who']} 嘅{story['topic']}。下則繼續。",
            ]
        )
    # If fewer than 3 crawled stories, add general observation segments (no fake company facts).
    next_idx = len(items) + 1
    while next_idx <= 3:
        lines.extend(
            [
                f"阿希: 第{next_idx}則係今日觀察：點樣喺真假難分嘅 AI 熱潮入面保持清醒。",
                "阿明: 吓，咁呢則唔係單一公司新聞？發生咗咩事？",
                "阿希: 發生嘅係資訊過載——融資、產品、榜單一日幾單，聽眾好易只記住標題。",
                "阿明: 仲有冇再具體少少，我點樣先唔會被帶節奏？",
                "阿希: 每次聽到大數字，先問『呢筆錢改變邊個真實工作流程？』冇答案就暫且觀望。",
                "阿明: 有冇簡單比喻幫我記住？",
                "阿希: 好似去超市大減價，唔係見到黃牌就掃貨；要睇自己屋企係咪真係用得着。",
                "阿明: 咁對 AI 發展嚟講點解重要？",
                "阿希: 因為資本同注意力都有限，跟錯風向會浪費時間，亦會令真正有用嘅工具被忽略。",
                "阿明: 同日常生活有冇關係？",
                "阿希: 有——你揀邊個助手寫信、翻譯、整理會議，都關乎效率同私隱。",
                "阿明: 望遠啲又點？",
                "阿希: 未來一兩年，識得分『示範很炫』同『每日都用』嘅人，會走得穩啲。",
                "阿明: 幫我收一句 takeaway。",
                "阿希: 記住呢句就得：追問題、唔好淨係追標題。",
                f"阿明: 收到，第{next_idx}則我記住係關於資訊判讀。下則繼續。",
            ]
        )
        next_idx += 1

    lines.extend(
        [
            "阿希: 今日幾則重點就講到呢度。我哋每則都有講發生咩事、比喻、同點解重要。",
            "阿明: 多謝阿希。各位聽眾，如果覺得有啟發，記住唔好淨係追標題，要追事件同影響。",
            "阿希: 係呀。我哋聽日同樣時間再見，拜拜。",
            "阿明: 拜拜。",
        ]
    )
    script = "\n".join(lines) + "\n"
    # If still short, pad with extra observation segments until length target.
    guard = 0
    themes = [
        (
            "點解我哋堅持每則新聞都講比喻同 takeaway",
            "發生嘅係聽眾回饋——太短嘅稿會變成標題朗讀，冇辦法建立理解。",
            "所以我哋而家每則都用六到八輪對話，逼自己講完事件、比喻、影響、收句。",
            "好似健身唔可以只睇體重計數字，要睇你跑得唔跑得動；新聞都要睇『用唔用得着』。",
            "AI 變化快，冇結構嘅速遞只會令焦慮上升，幫唔到決策。",
            "你聽完如果答到『我下周會試／唔會試邊個工具』，呢集先算有用。",
            "長期嚟講，有結構嘅資訊消化能力，本身就係一種競爭力。",
            "結構先至有記憶，記憶先至有行動。",
            "節目方法",
        ),
        (
            "點樣分辨 AI 示範同真正可落地",
            "發生嘅係示範影片愈來愈靚，但公司內部流程未必跟得上。",
            "一個實用測試：呢個功能可唔可以連續用五個工作天、仲要慳到時間？",
            "好似試駕同養車唔同——試駕好爽，唔代表你日常塞車都舒服。",
            "對 AI 發展重要，因為真正進步係穩定交付，而唔係單次 wow moment。",
            "日常生活上，你可以先用佢處理重複雜務，再決定加唔加月費。",
            "未來會有更多『看起來全能』嘅產品，識得分層嘅人先唔易失望。",
            "先問可重複，再問好唔好睇。",
            "落地判斷",
        ),
        (
            "點樣看待 AI 融資熱同冷靜期",
            "發生嘅係資金有時湧入、有時突然收水，標題落差好大。",
            "聽融資新聞時，記住：估值係預期，收入同留存先係體溫。",
            "好似天氣報溫同體感溫度——報八十度唔代表你著短袖就啱。",
            "對行業重要，因為過熱之後通常係整合：強者更強，弱者被併。",
            "日常生活上，員工同創業者都要預留備案，唔好把現金流賭死喺單一風口。",
            "未來一兩年，能賺錢又控成本嘅團隊會更受重視。",
            "熱唔代表穩，穩先值得跟。",
            "資本週期",
        ),
    ]
    while spoken_char_count(script) < MIN_SCRIPT_CHARS and guard < len(themes) + 2:
        theme = themes[guard % len(themes)]
        guard += 1
        pad_idx = next_idx
        next_idx += 1
        (
            topic_line,
            what_line,
            detail_line,
            analogy_line,
            why_line,
            daily_line,
            future_line,
            takeaway_line,
            label,
        ) = theme
        pad = [
            f"阿希: 第{pad_idx}則補充觀察：{topic_line}。",
            "阿明: 吓，呢則又發生咗咩事？",
            f"阿希: {what_line}",
            "阿明: 再講清楚啲？",
            f"阿希: {detail_line}",
            "阿明: 比喻可以點講？",
            f"阿希: {analogy_line}",
            "阿明: 點解對 AI 重要？",
            f"阿希: {why_line}",
            "阿明: 日常生活呢？",
            f"阿希: {daily_line}",
            "阿明: 未來呢？",
            f"阿希: {future_line}",
            "阿明: takeaway？",
            f"阿希: 記住呢句就得：{takeaway_line}",
            f"阿明: 收到，第{pad_idx}則係關於{label}。",
        ]
        body = script.strip().splitlines()
        script = "\n".join(body[:-4] + pad + body[-4:]) + "\n"
    if spoken_char_count(script) < MIN_SCRIPT_CHARS:
        # Final safety: append a short host recap block counted toward length.
        extra = [
            "阿希: 再總結一次：今日每則都有講發生咩事、用比喻解釋、再講點解重要，最後收 takeaway。",
            "阿明: 係，我而家嘅習慣係聽完會用一句自己嘅說話覆述，唔會只背英文標題。",
            "阿希: 呢個方法會令你喺 AI 資訊爆炸之下仍然保持清晰，亦更接近十五到廿五分鐘真正有內容嘅速遞。",
            "阿明: 好，呢句我當係全集成套 takeaway。",
        ]
        body = script.strip().splitlines()
        script = "\n".join(body[:-4] + extra + body[-4:]) + "\n"
    return script


def _chat_completion(
    api_key: str,
    model: str,
    base_url: str,
    user_prompt: str,
) -> tuple[requests.Response | None, dict[str, Any]]:
    """POST chat/completions. Gateway/non-JSON failures return a synthetic error dict."""
    url = base_url.rstrip("/") + "/chat/completions"
    try:
        response = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "temperature": 0.7,
                # Required by APIFree for Qwen3; harmless for other chat models.
                "enable_thinking": False,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=180,
        )
    except requests.RequestException as exc:
        return None, {
            "_transport_error": True,
            "code": 503,
            "error": {
                "code": "upstream_error",
                "message": f"{type(exc).__name__}: {exc}"[:500],
            },
        }

    try:
        data = response.json()
    except ValueError:
        body = (response.text or "").strip()
        return response, {
            "_non_json": True,
            "code": response.status_code if response.status_code >= 400 else 503,
            "error": {
                "code": "upstream_error",
                "message": body[:500] or f"empty non-JSON body (HTTP {response.status_code})",
            },
            "raw_prefix": body[:120],
        }
    if not isinstance(data, dict):
        return response, {
            "_non_json": True,
            "code": 502,
            "error": {
                "code": "upstream_error",
                "message": f"Unexpected API response type: {type(data).__name__}",
            },
        }
    return response, data


def build_user_prompt(news_items: list[dict[str, str]], date_label: str) -> str:
    if not news_items:
        news_block = "（今日未能抓到足夠新聞，請做一集簡短 AI 日報開場+市場觀察+結尾，仍用阿希/阿明格式。）"
    else:
        lines = []
        for idx, item in enumerate(news_items[:12], start=1):
            title = item.get("title") or ""
            summary = (item.get("summary") or "").strip() or "（未有摘要；請根據標題合理講解發生咩事，唔好讀網址）"
            lines.append(
                f"{idx}. [{item['source']}] 標題：{title}\n"
                f"   摘要：{summary}\n"
                f"   參考連結（唔可以讀出嚟）：{item.get('link') or 'N/A'}"
            )
        news_block = "\n".join(lines)

    return (
        f"日期：{date_label}\n"
        "請根據以下新聞素材撰寫今日粵語 Podcast 對話稿。\n"
        "硬性長度同結構（必須達標，唔達標會被退回重寫）：\n"
        f"- 總字數 {MIN_SCRIPT_CHARS} 至 {MAX_SCRIPT_CHARS} 字（約 15–25 分鐘）\n"
        f"- 選 3 至 5 則最重要新聞；每則 {MIN_ROUNDS_PER_STORY}–{TARGET_ROUNDS_PER_STORY} 輪對話\n"
        "- 每則必須齊：發生咩事、簡單比喻、點解重要、一句 takeaway\n"
        "- 要用粵語講內容，唔好朗讀 URL，唔好淨讀英文標題，唔好照抄英文 summary\n\n"
        f"{news_block}\n"
    )


def normalize_openai_base_url(base_url: str) -> str:
    """Fix common OpenRouter / trailing-slash mistakes."""
    url = (base_url or "").strip().rstrip("/")
    if not url:
        return "https://api.apifree.ai/v1"
    lowered = url.lower()
    # People often set openrouter.ai/v1; the chat API lives under /api/v1.
    if lowered in {
        "https://openrouter.ai",
        "https://openrouter.ai/v1",
        "http://openrouter.ai",
        "http://openrouter.ai/v1",
    }:
        return "https://openrouter.ai/api/v1"
    if lowered.endswith("openrouter.ai/api"):
        return "https://openrouter.ai/api/v1"
    return url


def call_openai(api_key: str, model: str, base_url: str, user_prompt: str) -> str:
    last_error: dict[str, Any] | None = None
    last_status = 0
    tried: list[dict[str, str]] = []
    # Per-config transient retries for gateway/upstream blips before switching config.
    max_transient_retries = 2
    # After repeated gateway failures on a base+model, skip further sleeps on that base.
    gateway_hits_by_base: dict[str, int] = {}

    for attempt_base, attempt_model in _apifree_fallback_configs(model, base_url):
        normalized_base = attempt_base.rstrip("/")
        url = normalized_base + "/chat/completions"
        is_primary = normalized_base == base_url.rstrip("/") and attempt_model == model
        if is_primary:
            log(f"LLM endpoint={attempt_base} model={attempt_model}")
        else:
            log(
                f"Retrying LLM endpoint={attempt_base} model={attempt_model} "
                f"(primary was {base_url} / {model})"
            )
        tried.append({"base_url": attempt_base, "model": attempt_model})

        move_to_next_config = False
        for transient_idx in range(max_transient_retries):
            # #region agent log
            _agent_dbg(
                "A,B",
                "generate_script.py:call_openai:pre",
                "request metadata",
                {
                    "url": url,
                    "base_url": attempt_base,
                    "model": attempt_model,
                    "base_has_agent": "/agent" in attempt_base,
                    "prompt_chars": len(user_prompt),
                    "key_present": bool(api_key),
                    "key_length": len(api_key),
                    "is_primary": is_primary,
                    "transient_attempt": transient_idx + 1,
                },
            )
            # #endregion

            response, data = _chat_completion(
                api_key, attempt_model, attempt_base, user_prompt
            )
            http_status = (
                response.status_code
                if response is not None
                else int(data.get("code") or 503)
            )

            # #region agent log
            err = data.get("error")
            _agent_dbg(
                "A,B,C",
                "generate_script.py:call_openai:post",
                "response metadata",
                {
                    "http_status": http_status,
                    "has_choices": "choices" in data,
                    "body_code": data.get("code"),
                    "error_code": err.get("code") if isinstance(err, dict) else None,
                    "error_message": (
                        err.get("message") if isinstance(err, dict) else None
                    ),
                    "served_by": data.get("served_by"),
                    "top_keys": sorted(data.keys()),
                    "model": attempt_model,
                    "base_url": attempt_base,
                    "non_json": bool(data.get("_non_json")),
                    "transport_error": bool(data.get("_transport_error")),
                    "transient_attempt": transient_idx + 1,
                },
            )
            # #endregion

            if http_status >= 400 or data.get("_non_json") or data.get("_transport_error"):
                last_error = data
                last_status = http_status
                err_msg = ""
                if isinstance(err, dict):
                    err_msg = str(err.get("message") or "")
                is_gateway = bool(
                    data.get("_non_json")
                    or data.get("_transport_error")
                    or _looks_like_gateway_error(err_msg)
                    or http_status in (502, 503, 504)
                )
                if is_gateway:
                    gateway_hits_by_base[normalized_base] = (
                        gateway_hits_by_base.get(normalized_base, 0) + 1
                    )
                # Only sleep/retry the first gateway hit per base; other models may
                # still work on the same gateway (SkyClaw upstream vs general /v1).
                if (
                    is_gateway
                    and transient_idx + 1 < max_transient_retries
                    and gateway_hits_by_base.get(normalized_base, 0) <= 1
                ):
                    sleep_s = 2 ** transient_idx
                    log(
                        f"Transient upstream/gateway error "
                        f"(HTTP {http_status}): "
                        f"{err_msg[:120] or data.get('raw_prefix', '')!r}; "
                        f"sleeping {sleep_s}s then retrying same config"
                    )
                    # #region agent log
                    _agent_dbg(
                        "C",
                        "generate_script.py:call_openai:transient_retry",
                        "sleeping before same-config retry",
                        {
                            "sleep_s": sleep_s,
                            "http_status": http_status,
                            "err_msg": err_msg[:160],
                            "base_url": attempt_base,
                            "model": attempt_model,
                        },
                    )
                    # #endregion
                    time.sleep(sleep_s)
                    continue
                move_to_next_config = True
                break

            if data.get("error") or (
                isinstance(data.get("code"), int) and int(data["code"]) >= 400
            ):
                last_error = data
                last_status = http_status
                if _is_recoverable_apifree_error(data):
                    move_to_next_config = True
                    break
                raise RuntimeError(
                    f"API error (HTTP {last_status}, model={attempt_model}, "
                    f"base_url={attempt_base}): {last_error!r}"
                )

            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                last_error = data
                last_status = http_status
                if _is_recoverable_apifree_error(data):
                    move_to_next_config = True
                    break
                raise RuntimeError(
                    f"Unexpected API response (model={attempt_model}): {data}"
                ) from exc

            if not content or not str(content).strip():
                last_error = {"error": {"message": "empty content"}}
                last_status = http_status
                move_to_next_config = True
                break

            if not is_primary or transient_idx > 0:
                log(
                    f"Recovered using LLM config: {attempt_base} / {attempt_model} "
                    f"(transient_attempt={transient_idx + 1})"
                )
            return str(content).strip()

        if move_to_next_config:
            continue

    # #region agent log
    err_msg = ""
    if isinstance(last_error, dict) and isinstance(last_error.get("error"), dict):
        err_msg = str(last_error["error"].get("message") or "")
    if _is_recoverable_apifree_error(last_error or {}):
        candidates = [
            "https://api.apifree.ai/agent/v1",
            "https://api.apifree.ai/v1",
        ]
        model_alts = [
            model,
            "skywork-ai/skyclaw-v1",
            "skywork-ai/skyclaw-v1-lite",
            "skyclaw-v1-lite",
            "skyclaw-v1",
        ]
        probes = []
        for candidate in candidates:
            probes.append(_list_models(api_key, candidate))
            probes.append(_probe_endpoint(api_key, candidate, model))
        for alt_model in model_alts:
            if alt_model == model:
                continue
            probes.append(_probe_endpoint(api_key, base_url, alt_model))
            probes.append(
                _probe_endpoint(api_key, "https://api.apifree.ai/agent/v1", alt_model)
            )
        _agent_dbg(
            "A,B,D,E",
            "generate_script.py:call_openai:schema_probe",
            "probed alternate endpoints/models after exhausting fallbacks",
            {"probes": probes, "tried": tried, "last_err_msg": err_msg},
        )
    # #endregion

    raise RuntimeError(
        f"API error (HTTP {last_status}, model={model}, base_url={base_url}): "
        f"{last_error!r}. Tried configs: {tried}"
    )


_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def normalize_script(text: str) -> str:
    cleaned = text.replace("\r\n", "\n").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned[: -3]
        cleaned = cleaned.strip()

    # Drop or scrub lines that would make hosts speak raw URLs on air.
    kept: list[str] = []
    for raw in cleaned.splitlines():
        line = raw.rstrip()
        if not line.strip():
            kept.append(line)
            continue
        if _URL_RE.search(line):
            scrubbed = _URL_RE.sub("", line).strip()
            # Drop empty speaker lines or lines that were only a URL announcement.
            if re.match(r"^(阿希|阿明)\s*[:：]\s*$", scrubbed):
                continue
            if re.search(
                r"(原文連結|原文链接|網址|网址|URL|链接|連結)\s*(係|是)?\s*[:：]?\s*$",
                scrubbed,
                re.I,
            ):
                continue
            line = scrubbed
        kept.append(line)
    return "\n".join(kept).strip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Cantonese podcast script")
    parser.add_argument("--news", default="news.json")
    parser.add_argument("--output", default="podcast_script.md")
    parser.add_argument(
        "--model",
        # SkyClaw on /v1 returns "model schema not found"; default to a general /v1 model.
        default=os.getenv("OPENAI_MODEL", "qwen/qwen3-32b"),
    )
    parser.add_argument(
        "--base-url",
        default=normalize_openai_base_url(
            os.getenv("OPENAI_BASE_URL", "https://api.apifree.ai/v1")
        ),
    )
    parser.add_argument(
        "--require-llm",
        action="store_true",
        default=os.getenv("REQUIRE_LLM", "").strip().lower() in ("1", "true", "yes"),
        help="Fail if the LLM is unreachable instead of writing an offline script",
    )
    args = parser.parse_args()

    api_key = (
        os.getenv("OPENAI_API_KEY", "").strip()
        or os.getenv("OPENROUTER_API_KEY", "").strip()
        or os.getenv("OPENROUTER_KEY", "").strip()
    )
    args.base_url = normalize_openai_base_url(args.base_url)
    if not api_key and args.require_llm:
        raise SystemExit(
            "OPENAI_API_KEY (or OPENROUTER_API_KEY) is required when --require-llm is set"
        )

    news_path = Path(args.news)
    if not news_path.exists():
        raise SystemExit(f"News file not found: {news_path}")

    payload = json.loads(news_path.read_text(encoding="utf-8"))
    news_items = flatten_news(payload)
    date_label = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log(
        f"Using {len(news_items)} news items for script generation "
        f"(base_url={args.base_url}, model={args.model})"
    )

    script: str | None = None
    if api_key:
        try:
            script = call_openai(
                api_key=api_key,
                model=args.model,
                base_url=args.base_url,
                user_prompt=build_user_prompt(news_items, date_label),
            )
        except RuntimeError as exc:
            # #region agent log
            _agent_dbg(
                "F",
                "generate_script.py:main:llm_failed",
                "LLM exhausted; considering offline fallback",
                {
                    "require_llm": bool(args.require_llm),
                    "error_prefix": str(exc)[:240],
                },
            )
            # #endregion
            if args.require_llm:
                raise
            log(f"LLM unavailable ({exc}); using offline script fallback")
    elif args.require_llm:
        raise SystemExit("OPENAI_API_KEY is required")
    else:
        log("OPENAI_API_KEY missing; using offline script fallback")

    if script is None:
        script = build_offline_script(news_items, date_label)
        # #region agent log
        _agent_dbg(
            "F",
            "generate_script.py:main:offline_script",
            "wrote deterministic offline dialogue",
            {"chars": len(script), "news_count": len(news_items)},
        )
        # #endregion

    script = normalize_script(script)

    output_path = Path(args.output)
    output_path.write_text(script, encoding="utf-8")
    log(f"Wrote {output_path} ({len(script)} chars)")

    # Pre-TTS gate: reject URL / English-title-only host lines; rewrite if needed.
    try:
        from check_script import ensure_script_ok
    except ImportError:  # pragma: no cover - flat script layout
        from scripts.check_script import ensure_script_ok  # type: ignore

    _final, issues, repaired = ensure_script_ok(
        output_path, news_path, repair=True
    )
    if issues and repaired:
        log(f"Post-check repaired script ({len(issues)} issue(s) cleared)")
    elif issues:
        raise SystemExit(
            "Script quality check failed: "
            + "; ".join(f"{i['code']}@{i['line']}" for i in issues[:8])
        )


if __name__ == "__main__":
    main()
