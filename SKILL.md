---
name: podcast-producer
description: Automates the production of a daily AI news podcast, including news crawling, script generation, and speech synthesis. Use this skill to create daily AI news podcast episodes in Cantonese.
---

# Podcast Producer Skill

This skill automates the end-to-end production of a daily AI news podcast, specifically tailored for the "AI 日報" program. It handles news gathering from specified sources, generates a bilingual Cantonese script with two distinct speaker roles, and synthesizes the script into an MP3 audio file.

## Workflow

The skill follows these steps:

1.  **News Collection**: Automatically crawls TechCrunch for AI-related news and parses RSS feeds from The Verge and QbitAI to identify relevant articles within a defined time window.
2.  **News Filtering and Selection**: Filters and selects top AI news stories based on predefined criteria. If insufficient news is found, it can supplement with keyword-based web searches.
3.  **Script Generation**: Generates a Cantonese podcast script with two hosts, "阿希" (Ah Hei) and "阿明" (Ah Ming). The file starts with a header (`angle`, `audience`, `sources`) and `##` sections (`開場`, 3–5 stories, `收尾`). Spoken lines stay `阿希:` / `阿明:`. The opening enters the lead story; it does not welcome the listener or list a menu of headlines.
4.  **Lint and rewrite**: `scripts/check_script.py` blocks URLs, English headline dumps, missing sources, thin stories, welcome openers, filler, hype, and written Chinese or news-script wording. Yellow notes (such as 視頻) do not stop the episode. The generator may rewrite from the lint report up to 3 times. If blocking issues remain, the job stops before TTS and Telegram.
5.  **Speech Synthesis**: Synthesizes the script into an MP3. A pronunciation table is applied only to the text sent to TTS; `podcast_script.md` keeps the original characters.

## Usage

To use this skill, follow these phases:

### Phase 1: News Crawling

Use the `scripts/crawl_news.py` script to gather news from TechCrunch, The Verge, and QbitAI. This script automatically determines the current date and the search window.

```bash
python3 /home/ubuntu/skills/podcast-producer/scripts/crawl_news.py
```

The script will output a JSON object containing the crawled news articles. This output should be saved and reviewed for the next phase.

### Phase 2: News Filtering and Script Generation

Based on the output from Phase 1, select the most important AI news stories (new model releases, major company decisions, significant product upgrades, industry breakthroughs, impact on users). If fewer than 5 articles are found, search with keywords like `"new AI model release [yesterday's date]"` to supplement the list.

Generate the script with `scripts/generate_script.py`. Shape:

-   **Header** (not spoken): `angle` (one sentence for the day's through-line), `audience`, `sources`.
-   **Sections**: `## 開場`, then `##` plus each story (3–5), then `## 收尾`.
-   **Dialogue**: `阿希:` / `阿明:`. Each story is 6–8 rounds. Name the source. Say what happened and why a listener should care, in that story's own wording. Do not stamp every story with the same analogy and takeaway.
-   **Opening**: the first lines enter the lead story. Do not open with 歡迎收聽, 大家好我是, 我係阿希, or 今日焦點有.
-   **Hosts**: 阿希 leads and explains. 阿明 asks and voices the listener's doubts.

Then lint, and rewrite from the lint report at most 3 times:

```bash
python3 scripts/generate_script.py --news news.json --output podcast_script.md
python3 scripts/check_script.py --script podcast_script.md --news news.json --lint-out script-lint.json
python3 scripts/generate_script.py --news news.json --output podcast_script.md --revise --lint script-lint.json
```

If the last check still reports blocking issues, stop. Do not synthesize and do not send the episode. `SCRIPT_ON_FAIL=offline` is a later switch that writes the old template; it is not set on the daily run, and that template still fails the welcome-opener rule.

### Phase 3: Speech Synthesis

Synthesize the script via OpenRouter ElevenLabs TTS (`scripts/synthesize_podcast.py`):

```bash
export OPENROUTER_API_KEY=...
# Optional OpenRouter voice names (defaults: sarah / george)
export OPENROUTER_VOICE_AH_HEI=sarah
export OPENROUTER_VOICE_AH_MING=george
export OPENROUTER_TTS_MODEL=elevenlabs/eleven-v4-turbo

python3 scripts/synthesize_podcast.py \
  --script podcast_script.md \
  --output AI_Daily_Podcast_YYYYMMDD.mp3
```

-   **阿希 (Ah Hei)**: `OPENROUTER_VOICE_AH_HEI` (default `sarah`)
-   **阿明 (Ah Ming)**: `OPENROUTER_VOICE_AH_MING` (default `george`)
-   **Model**: `elevenlabs/eleven-v4-turbo` via OpenRouter `/api/v1/audio/speech`
-   **Language**: `yue` on every request (`OPENROUTER_TTS_LANGUAGE`), for both 阿希 and 阿明

The script groups consecutive same-speaker lines and concatenates MP3 parts with `ffmpeg`.

Before each request, `scripts/pronunciation.json` rewrites a few words (for example 雲端, GB, 郁) on the TTS string only. The markdown script is not modified. A script that still has blocking lint issues is not synthesized.

### Phase 4: Deliver Results

Deliver the MP3 and the Markdown script only after the lint passes. If it does not, deliver the lint report instead of an episode.

## Bundled Resources

-   `scripts/crawl_news.py`: Python script for crawling news from TechCrunch, The Verge, and QbitAI.
-   `scripts/check_script.py`: Lint for the header, story sections, and spoken-language rules. Exits non-zero on blocking issues.
-   `scripts/pronunciation.json`: TTS-only replacements. The script file keeps the original characters.
-   `scripts/split_script.py`: Python script for splitting a long podcast script into smaller segments suitable for TTS.
