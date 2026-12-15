# cantonese_ai_podcast
End-to-end method (prompt → Telegram)
Triggered daily at **09:00 HKT** (cron: 0 1 * * * UTC) or manually via Run workflow, on GitHub-hosted ubuntu-latest.

News crawl → LLM script (prompt) → lint, up to 3 rewrites → TTS MP3 → Telegram

**1. Crawl news**
scripts/crawl_news.py pulls AI-related items from TechCrunch / The Verge / QbitAI into news.json.
Each item includes `title`, `link`, and a short `summary` (page meta / RSS description) so the hosts can discuss the story instead of reading URLs.

**2. Generate script (the “prompt” step)**
scripts/generate_script.py sends:

a fixed system prompt (粵語「AI 日報」, hosts 阿希 / 阿明, header + `##` sections, spoken-language rules)
a user prompt built from news.json
to APIFree SkyClaw:

| Setting         | Typical value                     |
|-----------------|-----------------------------------|
| OPENAI_BASE_URL | https://api.apifree.ai/v1 (or `https://openrouter.ai/api/v1`) |
| OPENAI_MODEL    | qwen/qwen3-32b (recommended)      |
| OPENAI_API_KEY  | APIFree or OpenRouter key (also accepts `OPENROUTER_API_KEY`) |

If you point script generation at OpenRouter, use **`https://openrouter.ai/api/v1`** (not `/v1`). The script auto-corrects the common `/v1` typo.

**Important (from CI run 39400124359):**
- `https://api.apifree.ai/v1` + `skywork-ai/skyclaw-v1-lite` → `model schema not found`
- `https://api.apifree.ai/agent/v1` + SkyClaw → `no healthy upstream` when that upstream is down

So do **not** point Variables at `/v1` + SkyClaw. Either use `/v1` + `qwen/qwen3-32b`, or `/agent/v1` + SkyClaw when the agent upstream is healthy.

`generate_script.py` recovers in layers:

1. Retry once on gateway text like HTTP 200 `no healthy upstream`
2. Prefer general `/v1` models (`qwen/qwen3-32b`, …), then SkyClaw on `/agent/v1`. Override extras with `OPENAI_FALLBACK_MODELS`
3. If every LLM call still fails, the job stops. It does not write a script, and it does not send audio. `SCRIPT_ON_FAIL=offline` is the later switch that writes the old template; the daily workflow does not set it. `REQUIRE_LLM=true` also forces a stop.

Hosts must discuss each story from **title + summary** in Cantonese. 阿希 must explain what happened, not only announce the English headline. Scripts never read raw `https://…` links aloud (prompt rules + TTS sanitizer).

Episode structure (enforced before TTS):
- **Header** (not spoken): `angle`, `audience`, `sources`
- **Sections**: `## 開場`, 3–5 story headings, `## 收尾`
- **Stories**: each with **6–8** 阿希/阿明 dialogue rounds
- **Per story**: state the **source**, what happened, and why a listener should care. Analogy and a stock takeaway are not required, and should not repeat as a template
- **Opening**: enter the lead story. No 歡迎收聽 / 大家好我是 / 今日焦點有

Output: podcast_script.md with a header plus lines like 阿希: ... / 阿明: ....

**2b. Lint, then stop**
`scripts/check_script.py` runs before MP3 synthesis. Blocking issues:
- a raw `https://…` URL, `標題係：…`, or an English title dump
- missing `angle`, source, depth, or what-happened / why-it-matters
- welcome-show openers, read-aloud fillers, hype words (炸裂 / 神器 / 顛覆), and written Chinese or news-script wording (報導 / 類型 / 對抗 / 我們 / 什麼 / 嗎)

`視頻` is yellow only: it is logged and does not stop the episode.

The workflow checks the draft and, while blocking issues remain, calls `generate_script.py --revise` with the lint JSON. That rewrite runs at most 3 times. If the last check still fails, the job exits before TTS and Telegram. The script and `script-lint.json` are uploaded as artifacts. The checker does not replace the draft with the offline template.

**3. Synthesize audio**
scripts/synthesize_podcast.py:

parses each dialogue line
groups consecutive same-speaker lines
applies `scripts/pronunciation.json` to the spoken string only (the markdown file stays unchanged)
speaks them via **OpenRouter** → ElevenLabs (`elevenlabs/eleven-v4-turbo`) with `language_code=yue`, so both hosts read Cantonese
merges chunks with **ffmpeg** into AI_Daily_Podcast_YYYYMMDD.mp3

| Setting | Typical value |
|---------|---------------|
| OPENROUTER_API_KEY | OpenRouter API key (secret) |
| OPENROUTER_TTS_MODEL | `elevenlabs/eleven-v4-turbo` |
| OPENROUTER_VOICE_AH_HEI | `sarah` (OpenRouter voice name) |
| OPENROUTER_VOICE_AH_MING | `george` (OpenRouter voice name) |
| OPENROUTER_TTS_LANGUAGE | `yue` (Cantonese for both hosts) |

Use OpenRouter voice **names** (`sarah`, `george`, `alice`, …), not ElevenLabs
dashboard voice IDs. Optional: `OPENROUTER_BASE_URL`, `OPENROUTER_TTS_FORMAT`.

**4. Deliver to Telegram**
curl sendDocument uploads:

the **MP3**
the **script** (podcast_script.md)
using secrets TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.

TELEGRAM_CHAT_ID = Telegram group/channel ID, check ID with @IDBot
TELEGRAM_BOT_TOKEN = Bot ID, check ID with @BotFather or @IDBot

That’s the full path: **crawled news + 編劇 prompt → LLM script → lint / up to 3 rewrites → stop if still blocking → pronunciation on the TTS text only → OpenRouter ElevenLabs TTS → Telegram files.**
