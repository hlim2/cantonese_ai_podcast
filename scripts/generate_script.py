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
請用香港粵語口語寫一段雙主持對話稿。對白要係講得出口嘅話，唔好書面語，唔好新聞稿腔。

語氣要求（好重要）：
- 語氣自然、親切、似真人 Podcast。想像兩個香港人喺咪前傾偈，唔係讀新聞稿
- 每句都要係香港人口語。唔好書面語、唔好新聞播報腔、唔好普通話語序、唔好機械式
- 來源點名要口語：TechCrunch有篇文講／TechCrunch講緊／The Verge都有提。唔好寫「TechCrunch話」「The Verge話」呢種新聞稿開頭
- 英文公司／產品名唔好冷不防拋出。先用粵語定位，再夾專有名詞。例如「美國嗰間大保險Allstate」，唔好淨寫「你知唔知Allstate出事咗？」
- 語序用粵語：出貨去中國／運去中國／打入系統。唔好普通話語序「向中國出貨」「對AI進行攻擊」
- 書面詞要改口語再寫入對白，例如：報導→話；研究員發現→有研究員搵到；類型→嗰類；對抗→阻住／專搞／專打；專門針對→專搞／專打；我們→我哋；他們→佢哋；這個→呢個；什麼→咩；怎麼→點；為什麼→點解；的→嘅；了→咗；是→係；不→唔；沒有→冇；和→同；讓／給→畀；進行→做；以及→同；因此→所以；然而→但係；目前→而家；表示／指出→話；認為→覺得；顯示→話；處於→仲係；實際上→其實；課題→問題；潛在→可能；領域→方面；嗎→咩；不能夠→唔可以／唔好；卻→硬係；那→咁；啓動／啟動→一開／開機；越趨→越嚟越；另覓→另外搵；強調→話；反映…矛盾／反映…需要→直接講影響，唔好「反映」收科
- 百分比同銀碼要用口語，對白唔好出現 % 或者 $。例如：300%→百分之三百；70%→七成；$1000→一千蚊
- 百分比同倍數唔好撈埋，亦唔好寫「百分咗」。三成或者百分之三十先係百分之三十；三十倍先係三十倍。標題同摘要冇寫嘅倍數，唔好自己作
- 大額銀碼唔好漏「百」。$935 million 要寫九億三千五百萬，唔好寫九億三千五萬。千同萬之間有百位就要寫出百
- 呢啲書面詞會令 TTS 讀成普通話，要改口語：業務增長→生意多咗；適合大規模應用→啱用喺好大規模；傳統方案→舊方案；降低成本→平啲；運送→運；財務影響→錢上面；大規模技術故障→成個系統大爆機；AI駕駛嘅網絡攻擊→用AI發動嘅網絡攻擊（唔好令人以為係車）
- 同意開場用「係啊」，否定用「唔係啊」。唔好用「係咁」「係咁嘅」「唔係咁」做口頭禪
- 給要寫畀，適合要寫啱。唔好寫「下集見」或者「下集再聽」。收尾用「拜拜」／「拜拜啦」（唔好寫「聽日見」「听日見」「明日見」——呢啲詞 TTS 成日讀錯粵語）。對白唔好寫「聽眾」，改「一般人」／「大家」。唔好把「笑！」當對白，笑聲寫「哈哈」
- 唔好寫「某媒體報導，研究員發現某類型可以對抗……」呢類一句新聞稿
- 阿明唔好每句都「係咪話…」。問題要有變化：點解、吓、即係、咁咪、咁…有冇
- 多用短句、口語反應（例如：係呀、吓、真係、即係、咁呀、差唔多）
- 對話要有來有往，像兩個人傾偈，唔好似輪流讀稿
- 句子要完整：主詞、受詞、一個講完嘅想法。唔好縮到聽唔出喺講咩

主持角色：
- 阿希：女主持，溫暖親切、帶住輕鬆主持感（唔好太正襟危坐新聞腔），負責帶新聞同用粵語淺白解釋重點（發生咩事、點解重要）
- 阿明：男主持，好奇隨和，扮演 AI 新手，負責發問、插咀、講出聽眾疑慮

輸出格式（TTS 只會讀「阿希:」／「阿明:」行，其餘唔會讀出嚟）：
1. 稿開頭用一段 header，前後用 --- 包住，必須有非空嘅 angle（今日貫穿幾則新聞嘅一句角度）、audience、sources。例子：
---
angle: 本地工具開始認真講權限，唔止邊個模型更強
audience: 對 AI 動態有興趣嘅一般聽眾
sources: TechCrunch, The Verge, QbitAI
---
2. 用 Markdown 二級標題分段，唔好把分段名寫進對白：
   ## 開場
   ## 然後每則新聞一個標題（3 至 5 則）
   ## 收尾
3. 對白每一行必須用下面其中一種開頭：
   阿希: ...
   阿明: ...
4. 唔好輸出前言、JSON、分鏡符號、或者「第N則」報幕

內容：
- 選 3 至 5 則最重要 AI 新聞。每則 6 至 8 輪對話（阿希/阿明一來一回算一輪）
- 每則用自己嘅講法講兩件事：發生咗咩事，以及點解聽眾要在意。比喻同意記收結可有可無，唔好每則套同一組欄位或者同一句收結
- 每則都要講清新聞來源（例如 TechCrunch / The Verge / QbitAI），但唔好讀 URL
- 開場頭幾句就入第一則聽眾會碰到嘅事。唔好用「歡迎收聽」「歡迎來到」「大家好我是」「我係阿希」「今日焦點有」「承接上一集」「今天要來講」
- 唔好用「老實說」「你知道嗎」「坦白講」「大家試想一下」，亦唔好用「炸裂」「神器」「顛覆」「必看」「震驚」
- 講影片用「片」或「影片」，唔好用「視頻」
- 如果新聞不足，可以合併相關新聞，但唔好虛構具體公司數據；亦唔好為湊長度加重複觀察段
- 絕對唔可以朗讀、複述或逐字講出 URL / 網址 / https 連結；連結只係幕後參考
- 必須根據每則新聞嘅「標題 + 摘要」用粵語講內容；唔可以淨係報英文標題，亦唔可以照讀英文摘要原文
- 阿希帶新聞時要先用一兩句粵語講清楚發生咗咩事，之後先解釋；唔好用「標題係：…」開頭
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
    if not companies:
        # Chinese headlines: use a short title slice as the spoken subject.
        zh = re.sub(r"\s+", "", title or "")
        zh = re.sub(r"[！？。，、：:！!？?“”\"'（）()【】\[\]]+", "", zh)
        if zh:
            companies.append(zh[:12])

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
    salt = sum(ord(ch) for ch in (who or title or source))
    if any(k in lowered for k in ("raises", "raised", "series a", "series b", "funding", "valuation")):
        topic = "融資同估值"
        if money:
            what = f"{who} 新近完成一輪融資，金額大概係 {money} 呢個量級。"
        else:
            what = f"{who} 有新嘅融資／估值動態，市場對佢哋嘅 AI 業務好有興趣。"
        why_opts = [
            "呢則顯示仲有投資人願意落重注喺 AI 應用同基礎設施。",
            f"重點唔係數字本身，而係市場點解覺得 {who} 值得加注。",
            "資金流向往往預告下一季邊類產品會加速出現。",
        ]
        why = why_opts[salt % len(why_opts)]
        takeaway_opts = [
            f"記住 {who} 呢單融資，睇下資金仲追唔追 AI。",
            f"{who} 嘅估值／融資係今日要記低嘅資本信號。",
            f"takeaway：跟 {who} 嘅錢景，唔好只跟標題語氣。",
        ]
        takeaway = takeaway_opts[salt % len(takeaway_opts)]
    elif any(k in lowered for k in ("launch", "launches", "released", "release", "rolls out", "introduces")):
        topic = "產品發布"
        what = f"{who} 推出咗新功能或者新產品，想令更多人用到佢哋嘅 AI 服務。"
        why_opts = [
            "產品一落地，往往會直接改我哋點樣用 AI。",
            f"{who} 呢次更新，可能令競爭對手都要跟住改介面同流程。",
            "真正重要嘅係可唔可以變成每日習慣，而唔係發布會口號。",
        ]
        why = why_opts[salt % len(why_opts)]
        takeaway_opts = [
            f"留意 {who} 呢次新功能，用唔用得到先係關鍵。",
            f"今日記住：{who} 想降低 AI 使用門檻。",
            f"takeaway：睇 {who} 新功能慳唔慳到你自己嘅步驟。",
        ]
        takeaway = takeaway_opts[salt % len(takeaway_opts)]
    elif any(k in lowered for k in ("download", "app store", "iphone app", "most downloaded")):
        topic = "用戶採用"
        what = f"{who} 喺下載榜或者用戶量方面再有新表現，顯示大家仲好積極用 AI 應用。"
        why = "採用率一升，成個 AI 生態嘅競爭格局都會變。"
        takeaway = f"記住 {who} 喺用戶端仍然好強勢。"
    elif any(k in lowered for k in ("warning", "warn", "risk", "crack", "losing steam", "slow")):
        topic = "風險警示"
        what = (
            f"根據報道，有新分析質疑 {who if entities else 'AI 行業'} "
            f"嘅增長或者投資邏輯開始出現雜音，呢則屬於風險警示消息。"
        )
        why = "熱潮唔係永遠直線向上，聽眾亦要識得分開炒作同實質需求。"
        takeaway = "今次 takeaway：樂觀之餘都要睇風險信號。"
    else:
        topic = "行業動態"
        what = (
            f"嚟自 {source} 嘅一則動態消息，主角係 {who}，"
            f"重點係行業最新走勢同產品／策略變化。"
        )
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

    # Rotate analogies by entity so consecutive same-topic stories don't sound identical.
    if topic == "融資同估值":
        funding_analogies = [
            (
                f"好似間舖愈開愈旺，唔單止有人幫襯，仲有人肯預先借貨畀你鋪貨；"
                f"{who} 攞到呢筆錢，等於市場賭佢可以做大。"
            ),
            (
                f"可以用比喻理解：好似火箭加燃料，估值抬升就係有人覺得推力夠，值得再灌一桶；"
                f"{who} 呢輪融資就係呢個意思。"
            ),
            (
                f"好似球星續約加碼——唔係今日即刻多入兩球，而係俱樂部認定未來價值；"
                f"投資人對 {who} 都係同一邏輯。"
            ),
        ]
        analogy = funding_analogies[salt % len(funding_analogies)]
    elif topic == "產品發布":
        product_analogies = [
            (
                f"好似手機多咗個實用新掣，以前要撳十幾個步驟，而家一掣搞掂；"
                f"{who} 就係想令 AI 少啲麻煩。"
            ),
            (
                f"可以想像成餐廳加咗自助點餐機：唔係菜式全變，而係入單快咗；"
                f"{who} 呢次更新偏向降低使用門檻。"
            ),
        ]
        analogy = product_analogies[salt % len(product_analogies)]
    elif topic == "用戶採用":
        adoption_analogies = [
            "好似餐廳排隊突然長咗一截：唔等於餸最好食，但證明呢個時段好多人想試。",
            "可以想成比喻：地鐵繁忙時間——車卡未必最舒適，但客流本身就係信號。",
        ]
        analogy = adoption_analogies[salt % len(adoption_analogies)]
    elif topic == "風險警示":
        risk_analogies = [
            "好似夏天狂賣風扇，工廠加產線；天氣一轉涼，貨可能滯銷。AI 基建都要睇真需求。",
            "打個比方：潮汐涨得快時人人衝浪，退潮先見到邊啲係泳者、邊啲着泳圈。",
        ]
        analogy = risk_analogies[salt % len(risk_analogies)]
    else:
        general_analogies = [
            (
                f"可以將 {who} 呢則消息想像成交通燈轉色：唔一定即刻塞車，"
                "但係畀你一個要唔要改路線嘅信號。"
            ),
            (
                f"好似天氣預報出咗黃色提示：唔使即刻取消行程，"
                f"但關於 {who} 呢則動態值得帶把遮。"
            ),
        ]
        analogy = general_analogies[salt % len(general_analogies)]

    # Topic-specific daily / future beats — avoid one repeated boilerplate for every story.
    if topic == "融資同估值":
        daily = f"對聽眾嚟講，可能影響你睇行業景氣，以及會唔會見到更多類似 {who} 嘅產品湧入市場。"
        future = "遠啲睇，資金湧向邊度，往往就係下一批工具同人才會聚集嘅地方。"
    elif topic == "產品發布":
        daily = f"如果你平時已經用緊相關工具，值得試下 {who} 呢次更新係咪真係慳到步驟。"
        future = "產品一普及，介面同工作流習慣會被重新塑造，早用嘅人會較快適應。"
    elif topic == "用戶採用":
        daily = "下載同使用熱度一升，你周圍朋友用邊個 App，好快就會變成社交預設。"
        future = "用戶習慣一旦形成，後嚟者要搶份額會困難好多。"
    elif topic == "風險警示":
        daily = "聽到警示唔等於要恐慌，但係做預算、轉工、創業時可以留多一手。"
        future = "冷靜期往往會淘汰泡沫項目，剩下嚟嘅先更值得長期關注。"
    else:
        daily = f"同日常最直接嘅關係，係你會唔會因為 {who} 呢則動態而改用另一套工具。"
        future = "呢類行業信號累積多咗，就會變成你判斷下一個 AI 浪潮嘅直覺。"

    detail = (
        f"根據 {source} 報道，核心角色係 {who}；"
        f"重點係事件本身同市場反應，我哋唔會讀原文連結。"
    )

    intro = (
        f"第{{idx}}則，新聞來源係 {source}，主題係{topic}。"
    )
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
        "source": source,
    }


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


def allow_offline_script() -> bool:
    """Later switch: SCRIPT_ON_FAIL=offline writes the template and may still be sent.

    Default is stop. The daily workflow does not set this. The current template
    still opens with a welcome line, so it would fail the spoken-language lint
    until that template is rewritten.
    """
    return os.getenv("SCRIPT_ON_FAIL", "stop").strip().lower() == "offline"


def build_offline_script(news_items: list[dict[str, str]], date_label: str) -> str:
    """Deterministic 阿希/阿明 script when SCRIPT_ON_FAIL=offline (no length padding).

    Not used by the daily workflow. The welcome opener fails the current lint.
    """
    items = news_items[:5] or [
        {
            "source": "AI 日報",
            "title": "今日未能即時取得外部新聞來源",
            "link": "",
            "summary": "暫時未有可用摘要，先做一集簡短開場。",
        }
    ]
    # Vary host prompts so consecutive stories do not sound copy-pasted.
    ming_prompts = [
        (
            "吓，來源講咗咩重點？用淺白啲講得唔得？",
            "背景再補一句？我怕自己聽漏咗關鍵角色。",
            "有冇一個唔重複嘅比喻幫我記住？",
            "咁對 AI 圈嚟講，點解值得停低？",
            "落到我哋日常，會唔會有感覺？",
            "如果睇遠半年一年，你會點解讀？",
            "收一句 takeaway 啦，最好同上一則唔同口吻。",
        ),
        (
            "哦，呢則來源可靠咩？發生咗咩事？",
            "可唔可以講下邊個係主角、做咗咩動作？",
            "用生活化例子解釋下，唔好同上則同一個比喻。",
            "行業層面嘅意義係咩？",
            "普通人聽完要唔要即刻做啲咩？",
            "長線你最睇重邊點？",
            "畀我一句易記收結。",
        ),
        (
            "呢則我想知重點事件先。",
            "仲有冇資料補完個畫面？",
            "概念有啲抽象，打個新啲嘅比方得唔得？",
            "點解呢則唔係炒作標題咁簡單？",
            "對用家習慣有冇影響？",
            "放喺未來競爭格局又點睇？",
            "takeaway 請短而唔重複。",
        ),
    ]
    ming_closers = [
        "明白，來源同重點我記低咗，下一則。",
        "好，呢則嘅來源同 takeaway 清楚喇。",
        "收到，我記住來源同事件主線。",
        "OK，換下一則，避免講嚟講去同一套。",
        "得，繼續，我會留意每則來源。",
    ]

    lines: list[str] = [
        "阿希: 各位早晨，歡迎收聽今日嘅 AI 日報。我係阿希。",
        f"阿明: 早晨阿希，今日係 {date_label}，我準備好聽下最新 AI 動態。",
        "阿希: 好，每則我會講清來源、發生咩事、比喻同點解重要，盡量唔重複同一套講法。",
        "阿明: 得，你開波啦。",
    ]
    for idx, item in enumerate(items, start=1):
        title = (item.get("title") or "未命名新聞").strip()
        if title.startswith("http://") or title.startswith("https://"):
            title = _title_from_url(title)
        source = (item.get("source") or "來源不詳").strip()
        summary = (item.get("summary") or "").strip()
        story = _cantonese_story(title, summary, source)
        intro = story["intro"].format(idx=idx)
        prompts = ming_prompts[(idx - 1) % len(ming_prompts)]
        closer = ming_closers[(idx - 1) % len(ming_closers)]
        lines.extend(
            [
                f"阿希: {intro}",
                f"阿明: {prompts[0]}",
                f"阿希: {story['explain']}",
                f"阿明: {prompts[1]}",
                f"阿希: {story['detail']}",
                f"阿明: {prompts[2]}",
                f"阿希: {story['analogy']}",
                f"阿明: {prompts[3]}",
                f"阿希: {story['follow']}",
                f"阿明: {prompts[4]}",
                f"阿希: {story['daily']}",
                f"阿明: {prompts[5]}",
                f"阿希: {story['future']}",
                f"阿明: {prompts[6]}",
                f"阿希: {story['takeaway']}（來源：{story['source']}）",
                f"阿明: {closer}",
            ]
        )

    lines.extend(
        [
            "阿希: 今日就講到呢度。每則都有交代來源，亦盡量用唔同角度去講。",
            "阿明: 多謝阿希。大家，拜拜。",
            "阿希: 拜拜。",
            "阿明: 拜拜。",
        ]
    )
    return "\n".join(lines) + "\n"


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


def build_user_prompt(
    news_items: list[dict[str, str]],
    date_label: str,
    *,
    previous_script: str | None = None,
    lint_issues: list[dict[str, Any]] | None = None,
) -> str:
    if not news_items:
        news_block = (
            "（今日未能抓到足夠新聞。仍然要寫 header、## 開場、至少討論得成一則嘅"
            "市場觀察、## 收尾，用阿希/阿明格式，唔好歡迎收聽。）"
        )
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

    revise_block = ""
    if previous_script and lint_issues is not None:
        notes: list[str] = []
        for issue in lint_issues:
            if issue.get("level") == "yellow":
                continue
            notes.append(
                f"- [{issue.get('code')}] line {issue.get('line')}: "
                f"{issue.get('detail') or issue.get('why') or ''} "
                f"改法：{issue.get('suggest') or '重寫呢句，直接講內容。'}"
            )
        if not notes:
            notes.append("- （沒有列出紅燈；請仍輸出完整新稿，唔好只回覆已修好。）")
        revise_block = (
            "上一版未過檢查。請重寫成完整稿（header、## 分段、阿希/阿明 對白），"
            "唔好只回覆差異。保留已經講得清楚、有來源嘅事實；"
            "唔好再加歡迎收聽、標題係、URL、誇張詞、書面語、普通話語序或新聞稿腔，或者每則同一個收結。"
            "來源用「TechCrunch有篇文講／講緊」，唔好「TechCrunch話」。英文專名先用粵語定位再夾名。"
            "出貨去中國，唔好「向中國出貨」。專門針對→專搞／專打；啓動→一開；不能夠→唔可以；越趨→越嚟越。"
            "百分比同銀碼用口語，唔好寫 % 或 $，亦唔好寫業務增長、適合大規模應用、傳統方案、降低成本、運送。"
            "同意用「係啊」，否定用「唔係啊」，唔好寫「係咁」「係咁嘅」「唔係咁」。阿明唔好每句「係咪話」。"
            "百分比同倍數唔好撈埋，唔好寫「百分咗」，標題同摘要冇嘅倍數唔好自己作。"
            "大額銀碼唔好漏百：$935 million 寫九億三千五百萬，唔好寫九億三千五萬。"
            "給寫畀，適合寫啱，收尾用拜拜／拜拜啦（唔好寫聽日見、听日見、明日見），對白唔好寫聽眾（改一般人／大家），唔好寫下集見或者下集再聽，亦唔好把「笑！」當對白。\n"
            "要改嘅違規：\n"
            + "\n".join(notes[:24])
            + "\n\n上一版講稿：\n"
            + previous_script.strip()
            + "\n\n"
        )

    return (
        f"日期：{date_label}\n"
        f"{revise_block}"
        "請根據以下新聞素材撰寫今日粵語 Podcast 對話稿。\n"
        "硬性結構（必須達標，唔達標會被退回重寫）：\n"
        "- 開頭 header 要有非空 angle、audience、sources\n"
        "- 用 ## 開場、每則一個 ## 標題、## 收尾。對白先入第一則聽眾會碰到嘅事\n"
        f"- 選 3 至 5 則最重要新聞；每則 {MIN_ROUNDS_PER_STORY}–{TARGET_ROUNDS_PER_STORY} 輪對話\n"
        "- 每則講清發生咩事、點解聽眾要在意、新聞來源；比喻同收結唔好套同一模板\n"
        "- 每則都要講清新聞來源（TechCrunch / The Verge / QbitAI 等），但唔好讀 URL\n"
        "- 要用香港粵語口語講內容，唔好書面語、唔好新聞稿腔、唔好普通話語序，唔好淨讀英文標題，唔好照抄英文 summary\n"
        "- 來源寫「TechCrunch有篇文講／講緊」，唔好「TechCrunch話／The Verge話」；英文專名先粵語定位再夾名\n"
        "- 語序：出貨去中國／運去中國；唔好「向中國出貨」。專門針對→專搞；啓動→一開；不能夠→唔可以；越趨→越嚟越\n"
        "- 百分比同銀碼用口語（百分之三百、七成、一千蚊），對白唔好寫 % 或 $\n"
        "- 唔好寫業務增長、適合大規模應用、傳統方案、降低成本、運送；改做生意多咗、啱用喺好大規模、舊方案、平啲、運\n"
        "- 同意用「係啊」，否定用「唔係啊」；唔好寫「係咁」「係咁嘅」「唔係咁」；阿明唔好每句「係咪話」\n"
        "- 百分比同倍數分開寫：三成或者百分之三十，同三十倍。唔好寫「百分咗」或者「百分…倍」。標題同摘要冇嘅倍數唔好自己作\n"
        "- 大額銀碼唔好漏百：$935 million 寫九億三千五百萬，唔好寫九億三千五萬\n"
        "- 給寫畀，適合寫啱。收尾用「拜拜」／「拜拜啦」（唔好「聽日見」「听日見」「明日見」）；對白唔好寫「聽眾」，改「一般人」／「大家」\n"
        "- 唔好寫「下集見」或者「下集再聽」，亦唔好把「笑！」當對白\n"
        "- 唔好為湊時長加填料／重複觀察段\n\n"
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
        help="Fail if the LLM is unreachable (also the default unless SCRIPT_ON_FAIL=offline)",
    )
    parser.add_argument(
        "--revise",
        action="store_true",
        help="Rewrite --output using the lint report at --lint",
    )
    parser.add_argument(
        "--lint",
        default="script-lint.json",
        help="Lint JSON from check_script.py (used with --revise)",
    )
    args = parser.parse_args()

    args.base_url = normalize_openai_base_url(args.base_url)
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    openrouter_key = (
        os.getenv("OPENROUTER_API_KEY", "").strip()
        or os.getenv("OPENROUTER_KEY", "").strip()
    )
    # When targeting OpenRouter, prefer the OpenRouter key (starts with sk-or-).
    if "openrouter.ai" in args.base_url.lower():
        api_key = openrouter_key or openai_key
        if openai_key and not openrouter_key and not openai_key.startswith("sk-or-"):
            log(
                "OPENAI_BASE_URL is OpenRouter but OPENAI_API_KEY does not look like "
                "an OpenRouter key (sk-or-…). Set OPENROUTER_API_KEY or use a sk-or- key."
            )
    else:
        api_key = openai_key or openrouter_key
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

    output_path = Path(args.output)
    previous_script: str | None = None
    lint_issues: list[dict[str, Any]] | None = None
    if args.revise:
        if not output_path.exists():
            raise SystemExit(f"Cannot revise; script not found: {output_path}")
        lint_path = Path(args.lint)
        if not lint_path.exists():
            raise SystemExit(f"Cannot revise; lint report not found: {lint_path}")
        previous_script = output_path.read_text(encoding="utf-8")
        lint_payload = json.loads(lint_path.read_text(encoding="utf-8"))
        raw_issues = lint_payload.get("issues") if isinstance(lint_payload, dict) else None
        lint_issues = [item for item in raw_issues or [] if isinstance(item, dict)]
        log(f"Revising {output_path} from {len(lint_issues)} lint issue(s)")

    user_prompt = build_user_prompt(
        news_items,
        date_label,
        previous_script=previous_script,
        lint_issues=lint_issues,
    )

    script: str | None = None
    if api_key:
        try:
            script = call_openai(
                api_key=api_key,
                model=args.model,
                base_url=args.base_url,
                user_prompt=user_prompt,
            )
        except RuntimeError as exc:
            # #region agent log
            _agent_dbg(
                "F",
                "generate_script.py:main:llm_failed",
                "LLM exhausted; considering offline fallback",
                {
                    "require_llm": bool(args.require_llm),
                    "allow_offline": allow_offline_script(),
                    "revise": bool(args.revise),
                    "error_prefix": str(exc)[:240],
                },
            )
            # #endregion
            log(f"LLM unavailable ({exc})")
    elif not api_key:
        log("OPENAI_API_KEY missing")

    use_offline = (
        script is None
        and allow_offline_script()
        and not args.revise
        and not args.require_llm
    )
    if script is None and not use_offline:
        raise SystemExit(
            "LLM unavailable and SCRIPT_ON_FAIL is stop; not writing an offline script"
        )

    if script is None:
        script = build_offline_script(news_items, date_label)
        log("SCRIPT_ON_FAIL=offline; wrote deterministic offline dialogue")
        # #region agent log
        _agent_dbg(
            "F",
            "generate_script.py:main:offline_script",
            "wrote deterministic offline dialogue",
            {"chars": len(script), "news_count": len(news_items)},
        )
        # #endregion

    script = normalize_script(script)
    output_path.write_text(script, encoding="utf-8")
    log(f"Wrote {output_path} ({len(script)} chars)")


if __name__ == "__main__":
    main()
