# cantonese_ai_podcast
End-to-end method (prompt → Telegram)
Triggered daily at **09:00 HKT** (cron: 0 1 * * * UTC) or manually via Run workflow, on GitHub-hosted ubuntu-latest.

News crawl → LLM script (prompt) → TTS MP3 → Telegram

**1. Crawl news**
scripts/crawl_news.py pulls AI-related items from TechCrunch / The Verge / QbitAI into news.json.
Each item includes `title`, `link`, and a short `summary` (page meta / RSS description) so the hosts can discuss the story instead of reading URLs.

**2. Generate script (the “prompt” step)**
scripts/generate_script.py sends:

a fixed system prompt (粵語「AI 日報」, hosts 阿希 / 阿明, dialogue format rules)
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
3. If every LLM call still fails, write a deterministic offline 阿希/阿明 script from `news.json` so TTS + Telegram still run. Set `REQUIRE_LLM=true` to keep fail-hard behavior.

Hosts must discuss each story from **title + summary** in Cantonese. 阿希 must explain what happened, not only announce the English headline. Scripts never read raw `https://…` links aloud (prompt rules + offline Cantonese paraphrase + TTS sanitizer).

Episode structure (enforced before TTS):
- **Stories**: up to 3–5 items; each with **6–8** 阿希/阿明 dialogue rounds
- **Per story**: state the **source**, then what happened → analogy → why it matters → takeaway
- **Avoid repetition**: vary phrasing / analogies / closers across stories (no length padding)

Output: podcast_script.md with lines like 阿希: ... / 阿明: ....

**2b. Pre-TTS quality gate**
`scripts/check_script.py` runs before MP3 synthesis. It rejects / rewrites scripts where hosts would:
- speak a raw `https://…` URL
- announce English headlines with `標題係：…`
- dump long English titles/meta with little Cantonese explanation
- skip source attribution, depth, or content goals

If issues are found, it rebuilds a Cantonese offline script from `news.json` and only then continues to TTS.

**3. Synthesize audio**
scripts/synthesize_podcast.py:

parses each dialogue line
groups consecutive same-speaker lines
speaks them via **OpenRouter** → ElevenLabs (`elevenlabs/eleven-v4-turbo`)
merges chunks with **ffmpeg** into AI_Daily_Podcast_YYYYMMDD.mp3

| Setting | Typical value |
|---------|---------------|
| OPENROUTER_API_KEY | OpenRouter API key (secret) |
| OPENROUTER_TTS_MODEL | `elevenlabs/eleven-v4-turbo` |
| OPENROUTER_VOICE_AH_HEI | `sarah` (OpenRouter voice name) |
| OPENROUTER_VOICE_AH_MING | `george` (OpenRouter voice name) |

Use OpenRouter voice **names** (`sarah`, `george`, `alice`, …), not ElevenLabs
dashboard voice IDs. Optional: `OPENROUTER_BASE_URL`, `OPENROUTER_TTS_FORMAT`.

`OPENROUTER_API_KEY` must be a **user** key from
https://openrouter.ai/settings/keys starting with `sk-or-v1-` (GitHub **Secret**,
no quotes). A `401 User not found` means the key is wrong/deleted/disabled —
create a new key and update the secret. Management keys cannot call TTS.

**4. Deliver to Telegram**
curl sendDocument uploads:

the **MP3**
the **script** (podcast_script.md)
using secrets TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.

TELEGRAM_CHAT_ID = Telegram group/channel ID, check ID with @IDBot
TELEGRAM_BOT_TOKEN = Bot ID, check ID with @BotFather or @IDBot

That’s the full path: **crawled news + 編劇 prompt → LLM script → OpenRouter ElevenLabs TTS → Telegram files.**
