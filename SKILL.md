---
name: trend-radar-skill
description: Trend intelligence and topic-monitoring radar ("情报与选题监控"). Fetches multi-source trends from RSS/Atom feeds, RSSHub routes, the Hacker News Firebase API and GitHub Trending, deduplicates and ranks items by source weight, cross-source appearance, keyword boost, recency and engagement, diffs scheduled watches so old items are never repeated, and renders 9:16 or 16:9 PNG summary cards. Use when the user wants a daily trend briefing, topic monitoring, hot-list radar, content/X-post idea pipeline, or incremental watch alerts.
---

# Trend Radar Skill

A four-stage pipeline for turning noisy feeds into a ranked, de-duplicated,
incrementally tracked **trend radar**: **configure → fetch & rank → diff →
render / write**.

Every stage has a script in `scripts/` and a concrete pass/fail check, so an
Agent can run the whole thing unattended (including from a scheduled action)
and hand back a verified briefing, a machine-readable `trends.json`, and a
share-ready PNG card.

Relative paths in every command below are relative to the skill folder (the
folder containing this `SKILL.md`). If you installed with
`bash scripts/install.sh`, run scripts with `.venv/bin/python` (or activate the
venv first).

**Non-negotiable rules:**

- **Never invent numbers or facts.** Every figure in a post or brief must come
  from `trends.json` (its `summary`/`extra`) or from the linked source you
  actually opened. HN points are popularity, not truth.
- **Always attribute and link the original source.** Summaries are truncated
  feed text, not full articles. Do not paste paid or subscriber content (FT,
  LWN SubscriberLink, etc.) — link to it.
- **A source error is not an outage of the whole radar.** `fetch_trends.py`
  is fault-tolerant by design; report source health (`source_health`) honestly
  in the briefing instead of silently dropping failed sources.

---

## 0. Prerequisites and quick check

```bash
bash scripts/install.sh          # creates ./.venv with feedparser, beautifulsoup4, requests, Pillow; checks python3 >= 3.9
source .venv/bin/activate        # optional: or call .venv/bin/python directly
python scripts/fetch_trends.py --help
python scripts/watch_diff.py --help
python scripts/render_card.py --help
```

No system binaries (ffmpeg etc.) are required — only **Python 3.9+** and the
packages in `scripts/requirements.txt` (`feedparser`, `beautifulsoup4`,
`requests`, `Pillow`). `install.sh` supports `--system-pip` and
`--skip-python-deps`.

| File | Role |
|------|------|
| `scripts/fetch_trends.py` | Stage 1–2: read `sources.json`, fetch all sources, dedupe, score, write `trends.json` + `trends.md` |
| `scripts/watch_diff.py` | Stage 3: diff `trends.json` vs `state.json`, write only unseen items to `new_trends.json` + `new_trends.md`, update `state.json` atomically |
| `scripts/render_card.py` | Stage 4: render `trends.json` to a PNG summary card (9:16 / 16:9, dark / light, CJK + Latin font fallback) |
| `examples/sources.example.json` | Working free-source configuration (HN, arXiv, Hugging Face Blog, GitHub Trending, RSSHub routes) |
| `examples/trends.example.md` | Real `trends.md` produced by a live run |
| `examples/x_post.example.md` | Templates and worked examples: ranked trends → X posts / daily topic briefs |

**Zero-config quick start:** if `./sources.json` does not exist, `fetch_trends.py`
falls back to the bundled `examples/sources.example.json` and says so. Copy it to
`sources.json` and edit to taste:

```bash
cp examples/sources.example.json sources.json
```

**RSSHub note:** the default public instance `https://rsshub.app` is frequently
rate-limited (HTTP 403/timeouts). The bundled `examples/sources.example.json`
points `rsshub_base` at a working community mirror
(`https://rsshub.rssforever.com`) so a zero-config run succeeds; swap it for
your own self-hosted instance or another mirror when it gets slow. You can also
override per run with `--rsshub-url` or env `RSSHUB_URL`. A failing RSSHub
source never aborts the run — it is reported in `source_health`.

---

## Stage 1 — Source configuration (`sources.json`)

Top-level structure (a bare JSON array of sources is also accepted):

```json
{
  "rsshub_base": "https://rsshub.app",
  "timezone": "Asia/Shanghai",
  "keywords": ["AI", "agent", "LLM", "开源"],
  "exclude": [],
  "only_keywords": false,
  "defaults": {
    "timeout": 15,
    "max_items_per_source": 30,
    "since_hours": 48
  },
  "sources": [ { "id": "hn-top", "type": "hackernews", "...": "..." } ]
}
```

### Top-level fields

| Field | Default | Meaning |
|---|---|---|
| `rsshub_base` | `https://rsshub.app` | Base URL prefixed to every `type: "rsshub"` source's `route`. Overridden by source `rsshub_base`, env `RSSHUB_URL`, and CLI `--rsshub-url` (highest priority). |
| `timezone` | local system TZ | IANA zone (e.g. `Asia/Shanghai`) used for `generated_at` and display timestamps. Unknown names fall back to local time with a warning. |
| `keywords` | `[]` | Default keyword list used when `--keywords` is not passed. Boosts score (see Stage 2). |
| `exclude` | `[]` | Terms dropped when found (substring, case-insensitive) in title or summary. CLI `--exclude` replaces this list. |
| `only_keywords` | `false` | When true (and keywords exist), items matching no keyword are dropped. CLI `--only-keywords` forces this. |
| `defaults.timeout` | `15` | Per-source HTTP timeout in seconds (per request). |
| `defaults.max_items_per_source` | `30` | Item cap per source when the source has no `limit`. |
| `defaults.since_hours` | `48` | Recency window. CLI `--since-hours` overrides. `0` disables the age filter. |

### Common source fields

| Field | Required | Meaning |
|---|---|---|
| `id` | no (auto-slug from `name`) | Stable identifier used in outputs, `sources`, and `state.json`. |
| `name` | no | Display name for Markdown/cards/health. |
| `type` | yes | One of `rss`, `atom`, `rsshub`, `hackernews`, `github_trending`. |
| `enabled` | no (`true`) | Set `false` to keep a source configured but skip it. |
| `weight` | no (`1.0`) | Source authority multiplier; adds `10 × weight` to score. |
| `limit` | no (`30`) | Max items taken from this source (alias: `max_items`). |
| `timeout` | no (`15`) | Per-source override in seconds. |
| `tags` | no (`[]`) | Copied onto each item (merged on dedup). |

### Source types

**`rss` / `atom`** — any feed URL parseable by feedparser.

```json
{ "id": "arxiv-cs-ai", "name": "arXiv cs.AI", "type": "rss",
  "url": "https://rss.arxiv.org/rss/cs.AI", "limit": 20, "weight": 1.0 }
```

| Field | Meaning |
|---|---|
| `url` | Full feed URL (http/https). |

**`rsshub`** — an RSSHub route, resolved against the RSSHub base.

```json
{ "id": "rsshub-36kr", "name": "RSSHub · 36氪快讯", "type": "rsshub",
  "route": "/36kr/newsflashes", "limit": 15, "weight": 1.0 }
```

| Field | Meaning |
|---|---|
| `route` | Route path such as `/hackernews/best` (a leading slash is optional). A full `http(s)://` URL in `route` or `url` is used verbatim. |
| `rsshub_base` | Optional per-source base URL override. |

**`hackernews`** — Hacker News Firebase API (`https://hacker-news.firebaseio.com/v0`).

```json
{ "id": "hn-top", "name": "Hacker News Top", "type": "hackernews",
  "list": "topstories", "limit": 25, "weight": 1.2, "tags": ["tech"] }
```

| Field | Meaning |
|---|---|
| `list` | `topstories` (default), `newstories`, `beststories`, `askstories`, `showstories`, `jobstories`. |
| `limit` | How many story ids to pull from the list (fetched concurrently, 8 at a time). |

Per-item `extra`: `hn_id`, `points`, `comments`, `author`.
Items without an external URL fall back to `https://news.ycombinator.com/item?id=<id>`.

**`github_trending`** — scrapes `https://github.com/trending`.

```json
{ "id": "gh-trending", "name": "GitHub Trending", "type": "github_trending",
  "language": "any", "since": "daily", "limit": 15, "weight": 1.1 }
```

| Field | Meaning |
|---|---|
| `language` | `any` (default) or a language slug such as `python`, `typescript`, `rust`. |
| `since` | `daily` (default), `weekly`, `monthly`. |
| `limit` | Max repositories. |

Per-item `extra`: `repo`, `stars`, `forks`, `language`, `stars_period`,
`stars_period_label` (`today` / `this week` / `this month`), `stars_period_window`.
Items have **no publication date** (`published_at: null`) — they are a live
snapshot and get a fixed freshness score.

### Picking good sources

- Aim for **5–15 sources** across languages and types. Two sources covering the
  same story is what makes the cross-source bonus meaningful.
- Keep `limit` modest (15–30). The radar ranks; it is not an archive.
- Chinese coverage: RSSHub routes like `/36kr/newsflashes`, `/hackernews/best`
  work without API keys; exchange-rate/weather/other routes are fine too as
  long as the instance supports them.
- Respect each site's terms and rate limits. Prefer official feeds/RSSHub
  self-hosting over scraping.

---

## Stage 2 — Fetch, normalize, dedupe, rank (`fetch_trends.py`)

```bash
# Zero-config run (uses ./sources.json if present, else bundled example)
python scripts/fetch_trends.py -o out/trends.json

# Explicit config, 24h window, top 20, working RSSHub mirror
python scripts/fetch_trends.py --sources sources.json \
  --since-hours 24 --top 20 --rsshub-url https://rsshub.rssforever.com \
  -o out/trends.json

# Keyword-focused run: boost matching items, drop everything else
python scripts/fetch_trends.py --keywords "AI,agent,开源" --only-keywords

# Exclude noise terms
python scripts/fetch_trends.py --exclude "crypto,空投,抽奖"

# All items (no --top cap)
python scripts/fetch_trends.py --top 0
```

### CLI reference

| Flag | Default | Meaning |
|---|---|---|
| `--sources PATH` | `./sources.json`, else `examples/sources.example.json` | Source configuration file. |
| `-o, --output PATH` | `trends.json` | Output JSON path. |
| `--md PATH` | output path with `.md` suffix | Output Markdown path. |
| `--since-hours N` | config `defaults.since_hours` or `48` | Drop dated items older than N hours; `0` = no age filter. |
| `--keywords "a,b,c"` | config `keywords` | Comma-separated, repeatable. Boosts score; replaces config keywords when given. |
| `--only-keywords` | config `only_keywords` | Keep only items matching at least one keyword. |
| `--exclude "a,b"` | config `exclude` | Drop items whose title/summary contains any term (substring). Replaces config exclude when given. |
| `--top N` | `30` | Keep the top N ranked items; `0` = all. |
| `--rsshub-url URL` | env `RSSHUB_URL` → config → `https://rsshub.app` | RSSHub base override for all rsshub sources. |
| `--timeout SECONDS` | config or `15` | Per-source HTTP timeout override. |
| `--workers N` | `6` | Concurrent source fetchers. |
| `--quiet` | off | Suppress progress on stderr (errors are still recorded in output). |

### Normalization

Every fetched raw item becomes:

```json
{ "title": "...", "url": "https://...", "source": "hn-top", "source_name": "Hacker News Top",
  "source_weight": 1.2, "published_at": "2026-12-19T08:04:59Z", "summary": "...",
  "tags": ["tech"], "extra": { "points": 769, "comments": 232 } }
```

- Titles are HTML-decoded and whitespace-collapsed; summaries strip HTML tags,
  decode entities, truncate to 280 chars and drop link-only or boilerplate
  descriptions (e.g. RSSHub's `Comments on Hacker News | Source`).
- Feed dates come from `published_parsed`/`updated_parsed`/`created_parsed`
  (UTC), with RFC-2822 and ISO-8601 string fallbacks. Missing dates stay `null`.
- Source fetchers run concurrently; each has its own timeout and try/except.
  An error is recorded as `status: "error"` + `error` string in `source_health`
  and the run continues with exit code 0.
- An empty feed (e.g. arXiv cs.AI on a weekend) is reported as an error
  `feed parsed but contained no entries` rather than a silent zero.

### Deduplication

Items merge when they share either:

- a **canonical URL**: lowercased scheme/host, `www.` stripped, default
  ports stripped, tracking params (`utm_*`, `ref`, `source`, `fbclid`, `gclid`,
  `mc_*`, `igshid`, `share`, `spm`) removed, remaining query params sorted,
  trailing slash and fragment removed; **or**
- a **canonical title** (lowercase, NFKC, punctuation collapsed) — only for
  titles of ≥12 chars (or ≥6 chars containing CJK) to avoid merging generic
  short titles.

On merge: `sources`/`source_names` accumulate (unique), `weight` = max,
`published_at` = earliest known time, summary = longest cleaned summary,
`extra` merges non-empty keys, tags union. Result:

- `id`: 12-hex SHA-1 of canonical URL (else canonical title) — stable across runs
  and used by `watch_diff.py`.
- `source`: primary source id; `source_name`: its display name;
  `sources`: all source ids; `source_names`: aligned display names;
  `source_count`: number of independent sources.

### Scoring

```
score = base 10
      + 10 × max(source weight)                  # authority
      + 15 × (source_count − 1)                  # cross-source confirmation
      + keyword boost (title hit +8, summary-only +3, capped at +30)
      + recency (max 25, linear decay over since_hours)
      + engagement (max 10)
```

- **Keyword matching** is case-insensitive. ASCII keywords match on word
  boundaries (`AI` matches "AI safety" and "AI芯片" but NOT "claims" or
  "OpenAI"); CJK keywords match as substrings. Each keyword counts once, at
  its best location.
- **Recency**: `25 × (1 − age_hours / since_hours)` clamped to `[0, 25]`.
  Undated items (GitHub Trending) get `25 × 0.7 = 17.5`. If
  `--since-hours 0`, recency decays over 7 days instead.
- **Engagement**: `max(3·log10(1+points), 2.5·log10(1+stars_period))`, capped
  at 10.
- Items are then filtered by `--exclude`, `--since-hours`, and `--only-keywords`
  (counts land in `stats.items_dropped`), sorted deterministically
  (**score desc → source_count desc → published_at desc → title asc**), ranked
  1..N, and sliced to `--top`.
- Each item exposes `score_breakdown`: `base`, `weight`, `cross_source`,
  `keyword`, `recency`, `engagement` — use it when explaining "why is this #1".

### Outputs

**`trends.json`** top-level keys:

```text
generator, version, generated_at, generated_at_utc, timezone, sources_file,
options{since_hours, top, keywords, exclude, only_keywords, rsshub_url},
stats{sources_total, sources_ok, sources_failed, items_raw, items_deduped,
      items_dropped{excluded, too_old, no_keyword}, items_returned, elapsed_seconds},
source_health[{id, name, type, status, fetched, error, elapsed_seconds}],
items[{rank, id, title, url, source, source_name, sources[], source_names[],
       source_count, weight, published_at, age_hours, summary, tags[], extra{},
       keywords_matched[], score, score_breakdown{...}}]
```

**`trends.md`** — a reviewable Markdown report: title with local timestamp,
one-line stats, ranking table (`# | Score | Title | Source(s) | Age`), a
`## Summaries` section for items with summaries, and a `## Source health`
table that surfaces every failed source and its error.

### Pass/fail check for Stage 2

- [ ] Process exits 0 even if one or more sources fail.
- [ ] `stats.sources_ok ≥ 1`; if 0, report that every source failed (network or
      RSSHub base) and retry with a working `--rsshub-url`.
- [ ] `items` is non-empty, sorted by descending score, ranks are contiguous
      from 1, and every item has `id`, `url`, `source`, `score`.
- [ ] Multi-source stories show `source_count > 1` and their `sources` list.
- [ ] `trends.md` exists alongside `trends.json` and its Source health table
      matches `source_health`.
- [ ] Sanity-check the top 3 titles against their `url` — if they are stale or
      off-topic, adjust `--since-hours`, keywords, or weights and re-run.

---

## Stage 3 — Incremental diffing for scheduled watches (`watch_diff.py`)

A radar that repeats yesterday's headlines every morning is noise. `watch_diff.py`
keeps a `state.json` of every item id already reported and emits **only unseen
items**.

```bash
# First run: everything in trends.json is new; state.json is created
python scripts/watch_diff.py --current out/trends.json

# Later runs (cron / scheduled action): usually 0 new items
python scripts/watch_diff.py --current out/trends.json

# Preview without touching state.json
python scripts/watch_diff.py --current out/trends.json --dry-run

# Rebuild state from scratch (all current items treated as new)
python scripts/watch_diff.py --current out/trends.json --reset
```

### CLI reference

| Flag | Default | Meaning |
|---|---|---|
| `-i, --current PATH` | `trends.json` | Fresh `trends.json` to diff. |
| `-s, --state PATH` | `state.json` next to `--current` | Seen-items database. |
| `--new-json PATH` | `new_trends.json` next to `--current` | Unseen-items JSON output. |
| `--new-md PATH` | `--new-json` with `.md` suffix | Unseen-items Markdown output. |
| `--dry-run` | off | Write diff outputs but do not modify `state.json`. |
| `--reset` | off | Ignore existing state (treat all current items as new) and rebuild it. |
| `--max-age-days N` | `30` | Prune state entries not seen for N days; `0` = never prune. |
| `--quiet` | off | Suppress the stdout summary. |
| `--exit-nonempty` | off | Exit 3 when there are no new items (useful in cron wrappers). |

### Behaviour

- Loads state (missing file → first run; malformed JSON → exits with a clear
  message telling you to use `--reset`).
- Items whose `id` is not in `state.seen` are marked `is_new: true`, get
  `new_rank` 1..k, and are written to `new_trends.json` / `new_trends.md`.
  Items without an `id` fall back to a SHA-1 of lowercased url/title.
- For every current item already in state, `last_seen` is refreshed and
  `times_seen` increments.
- State entries unseen for `--max-age-days` are pruned (keeps `state.json` small
  on long-running watches).
- `state.json` is written **atomically** (sibling `.tmp` file → `fsync` →
  `os.replace`), unless `--dry-run`. Interrupted runs never leave a half-written
  state file.
- Exit codes: `0` success, `3` with `--exit-nonempty` and zero new items.

### Output formats

**`state.json`**:

```json
{
  "version": 1,
  "generator": "trend-radar-skill/watch_diff.py",
  "updated_at": "2026-12-20T01:40:00+08:00",
  "updated_at_utc": "2026-12-19T17:40:00Z",
  "total_seen": 95,
  "seen": {
    "1dfcfc69a695": {
      "title": "Wix refunded my com domain transfer…",
      "url": "https://news.ycombinator.com/item?id=50962809",
      "source": "hn-top",
      "first_seen": "2026-12-19T17:32:18Z",
      "last_seen": "2026-12-19T17:40:00Z",
      "times_seen": 2
    }
  }
}
```

**`new_trends.json`**: `generator`, `version`, `generated_at`,
`generated_at_utc`, `timezone`, `current_file`, `state_file`, `dry_run`,
`is_first_run`, `total_items`, `seen_before`, `new_count`, `items[]` (same item
shape as `trends.json` plus `is_new` and `new_rank`), `options`,
`source_health`.

**`new_trends.md`**: heading with new count, `checked / already seen / new`
line, table (`New # | Overall # | Score | Title | Source(s) | Age`), summaries,
or `_No new items since the last check._` when empty.

### Scheduled watch recipe

```bash
# Every morning at 08:00 local time — keep state next to the outputs
0 8 * * * cd /path/to/skill && \
  .venv/bin/python scripts/fetch_trends.py --sources sources.json -o out/trends.json --quiet && \
  .venv/bin/python scripts/watch_diff.py --current out/trends.json --quiet
# then check out/new_trends.json → new_count > 0 means there is something to brief
```

- Keep `out/state.json` persistent between runs (do not delete it, or the next
  run repeats everything).
- On an Agent platform with scheduled actions, treat `new_trends.json`
  `new_count` as the gate: `0` → reply briefly or stay silent; `> 0` → write the
  brief from `items` and optionally render a card.
- Use `--exit-nonempty` if your scheduler supports exit-code gating (3 = nothing
  new).

### Pass/fail check for Stage 3

- [ ] Run 1 with no state: `new_count == total_items`, `is_first_run == true`.
- [ ] Run 2 with the same `trends.json`: `new_count == 0`, `is_first_run == false`,
      `new_trends.md` contains `_No new items since the last check._`.
- [ ] Adding one new item to `trends.json`: only that item appears in
      `new_trends.json`; `new_count == 1`.
- [ ] `--dry-run` leaves `state.json` byte-identical.
- [ ] No leftover `state.json.tmp` after a run.

---

## Stage 4 — Visual summary card (`render_card.py`)

Renders `trends.json` into a clean, high-contrast PNG for X / Stories / daily
briefings. Pure Pillow: no browser, no external fonts download.

```bash
# Default: dark theme, 9:16 (1080×1920), top 10
python scripts/render_card.py out/trends.json -o out/trends_card.png

# Light theme, landscape 16:9 (1920×1080), top 8
python scripts/render_card.py out/trends.json -o out/trends_card_16x9.png \
  --theme light --aspect 16:9 --top 8

# Custom title / subtitle / kicker
python scripts/render_card.py out/trends.json -o out/ai_daily.png \
  --title "AI 日报 · 12/20" --subtitle "Top 10 · 6/7 sources ok" --kicker "DAILY AI BRIEF"

# Inspect which fonts are detected and whether they cover CJK/Latin
python scripts/render_card.py --list-fonts

# Force a specific font file first
python scripts/render_card.py out/trends.json --font /path/to/NotoSansCJK-Regular.ttc
```

### CLI reference

| Flag | Default | Meaning |
|---|---|---|
| `input` | `trends.json` | Path to `trends.json` (or `new_trends.json`). |
| `-o, --output PATH` | `<input stem>_card.png` | Output PNG. |
| `--theme dark\|light` | `dark` | Color theme (dark navy + mint accent; light white + teal accent). |
| `--aspect 9:16\|16:9` | `9:16` | Canvas: 1080×1920 vertical or 1920×1080 landscape. |
| `--top N` | `10` (9:16) / `8` (16:9) | Rows to show. Hard caps: 12 (9:16), 9 (16:9). Overflow shrinks to fit and is reported. |
| `--title TEXT` | `TREND RADAR` | Header title (auto-shrinks to fit width). |
| `--subtitle TEXT` | `date · time · Top N · x/y sources ok` | Subtitle override. |
| `--kicker TEXT` | `DAILY TREND BRIEF` | Small accent line above the title; `""` hides it. |
| `--font PATH` | auto | Font file to try first. |
| `--list-fonts` | — | Print detected fonts with CJK✓/Latin✓ coverage and exit. |
| `--quiet` | off | Suppress status line. |

### Layout and font behaviour

- Everything is drawn on a **2× supersampled canvas** and downscaled with
  LANCZOS, so text and rounded shapes stay crisp.
- **Font auto-detection** checks (~20 candidates) for PingFang / Hiragino /
  STHeiti (macOS), Microsoft YaHei / SimHei / Deng (Windows), Noto Sans CJK /
  Source Han Sans / WenQuanYi Zen Hei / Droid Sans Fallback (Linux), then Latin
  fallbacks. It tests glyph coverage, not just file existence. `TREND_RADAR_FONT`
  env var is honored; `--font` wins.
- **Per-character font fallback**: a `FontStack` picks the first font in the
  stack that actually has a glyph for each character, so Chinese, Japanese,
  Korean, Latin and accented characters (`é ą ł ż`) all render without tofu.
  Unsupported pictographs/emoji in feed titles are dropped cleanly instead of
  rendered as boxes.
- **Uniform row typography that never overlaps**: one title font size and one
  meta size are chosen for all rows — the largest size at which every row's
  wrapped title (max 2 lines, ellipsis when truncated) plus meta line fits the
  row height. Rows shrink (and report omitted items) if `--top` exceeds what
  fits. Score pill width is measured from the widest score string; title text
  is wrapped inside the space left of the pill.
- Row content: rank badge (top 3 in accent color), wrapped title, meta line
  (`source [+N] · age · HN points / GitHub +stars today`), right-aligned score
  pill.
- Header: kicker, title, subtitle, divider. Footer: generation timestamp +
  repo URL.

### Pass/fail check for Stage 4

- [ ] `--list-fonts` shows at least one `CJK✓ Latin✓` font (otherwise install a
      CJK font or pass `--font`; the script warns).
- [ ] Open the PNG and inspect it (do not trust "wrote …"):
      - [ ] every glyph renders — no `□` tofu boxes for Chinese/English;
      - [ ] no text overlaps badges, pills, row edges, or other lines;
      - [ ] right-aligned score numbers are vertically centered in their pills;
      - [ ] header/subtitle/footer are inside margins;
      - [ ] rank numbers 1..N are all visible.
- [ ] Verify pixel dimensions: 1080×1920 for 9:16, 1920×1080 for 16:9.
- [ ] Test both themes if the card is for delivery (`--theme light` and `dark`),
      and at least one CJK-heavy title to prove glyph fallback.
- [ ] If the script reports omitted items, either render a second card for the
      next slice or keep the top slice only and say so.

---

## Stage 5 — From ranked trends to X posts / daily topic brief

`examples/x_post.example.md` is the full playbook with templates and worked
examples; the Agent procedure is:

1. **Read `trends.json` (or `new_trends.json`)** — not just `trends.md`. Use
   `score`, `source_count`, `age_hours`, `summary`, `extra`, `source_health`.
2. **Bucket the items**:
   - *Flash* — `age_hours < 6` and high score → short posts today.
   - *Deep dive* — `source_count ≥ 2` or high `points` → explainers/threads.
   - *Tool/repo* — `github_trending` with `stars_period` → recommendation posts.
   - *Local/Chinese* — Chinese-language sources → localized posts.
   - *Blind spots* — `source_health` errors → note missing coverage in the brief.
3. **Pick 3–5 topics.** Rank by `score × relevance × verifiability`, not score
   alone. For each, write the angle in one sentence and list what must be
   checked before publishing.
4. **Open the original URL for the top picks** (or at least read the full
   summary/extra) before writing any number into a post. HN points and
   comment counts are citable from `extra`; feed summary numbers are
   second-hand (e.g. 36氪 citing 新浪财经) and must be attributed.
5. **Write the brief** using the template in `examples/x_post.example.md`:
   header stats, today's main thread, candidate table, drafts, verification
   to-dos, source blind spots.
6. **Write X posts** with the templates:
   - Flash single post: hook → key number/impact → why it matters → source link.
   - English posts: ≤280 characters per tweet.
   - Thread: numbered `1/ … N/`, one idea per tweet, source link in the last.
   - Tool post: repo name, one-line what it does, 2 concrete highlights, link,
     star delta from `extra.stars_period`.
   - Use 0–2 hashtags; always include the original link.
7. **Attach the card** from Stage 4 if the delivery is visual (use the same
   `trends.json`; mention the data timestamp).
8. **Self-check before handing over**: every number traceable to `trends.json`
   or an opened source; no paid-wall text copied; opinions labelled as
   opinions; timestamps in the reader's timezone.

### Daily delivery report template

```markdown
# 📡 Trend Radar — YYYY-MM-DD HH:MM (TZ)

- Window: 48h · Items: 30 returned (95 deduped / 104 raw) · Sources: 6/7 ok
- Files: out/trends.json, out/trends.md, out/trends_card.png, out/new_trends.json
- Blind spots: <failed sources and why>

## Top 5
| # | Score | Title | Sources | Why it matters |
|---|---|---|---|---|
| 1 | 64.7 | ... | HN Top + HN Best (×2) | ... |

## New since last check (from new_trends.json)
- ... (or "none")

## Draft posts
### 1. <title>
<post text + link>
Verification: <what was checked / what remains second-hand>

## Sources checked
<URLs opened / numbers verified>
```

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `missing dependency: feedparser` / `No module named 'PIL'` | Not using the venv | Run `bash scripts/install.sh`, then `.venv/bin/python scripts/fetch_trends.py …` (or `source .venv/bin/activate`) |
| `bash: python3-venv` / `ensurepip is not available` | Debian/Ubuntu venv package missing | `sudo apt-get install -y python3-venv` (or `bash scripts/install.sh --system-pip`) |
| `no sources.json found` | No config and bundled example missing | `cp examples/sources.example.json sources.json` or pass `--sources PATH` |
| `invalid JSON in sources.json` | Trailing comma / bad syntax | Validate with `python -m json.tool sources.json` |
| One source shows `HTTP 403` / `HTTP 429` | Blocked / rate-limited (typical for `rsshub.app`) | Pass `--rsshub-url https://<working-mirror>` or self-host RSSHub; set `rsshub_base` in config; or disable the source |
| RSSHub source times out once, works later | Public mirrors are flaky | Re-run; raise the source `timeout` (e.g. 25); use your own instance |
| `Error> request failed: … NameResolutionError` | No network / bad hostname | Check connectivity and the URL; other sources still succeed |
| `arXiv cs.AI` says `feed parsed but contained no entries` | arXiv announces only Sun–Thu evenings; weekend feed is empty | Expected on weekends — it is reported as an error by design; ignore or disable it |
| GitHub Trending source `no repositories found … layout changed or blocked` | HTML changed or GitHub returned a bot page | Update the selectors in `fetch_github_trending_items` or temporarily disable; HN/RSS sources still work |
| A story shows up twice | Different URLs/titles that don't canonicalize identically (e.g. `t.co`, AMP) | Dedup uses bare URLs and titles; extend `fetch_trends.py`'s canonicalization if a site is habitual (or add `exclude` terms) |
| Keyword `AI` matches inside words | Fixed in v1.0: ASCII keywords use word boundaries | If you need substring behaviour for non-ASCII, add the exact term; CJK keywords already match as substrings |
| Zero items returned | Too narrow window/keywords/exclude, or all sources failed | Check `stats.items_dropped` and `source_health`; widen `--since-hours`, loosen `--only-keywords`/`--exclude` |
| Score seems too flat / keyword dominates | Many items share keywords or weight | Tune `weight`, `keywords`, or use `--only-keywords`; inspect `score_breakdown` per item |
| `watch_diff` says everything is NEW again | `state.json` deleted or path changed | Keep `state.json` at a stable path (`--state`); do not `--reset` casually; IDs are stable for the same URLs/titles |
| `watch_diff` `state file is not valid JSON` | Truncated/corrupt state | Re-run with `--reset` to rebuild from the current `trends.json` |
| `watch_diff` never reports new items | All items still in top N and already seen | Fresh items only appear when `fetch_trends.py` surfaces new URLs/titles; increase `--top` (e.g. 50) or source limits so new stories enter the list |
| `render_card` misses Chinese glyphs / boxes | No CJK font installed, or Latin-only font forced | Run `render_card.py --list-fonts`; install `fonts-noto-cjk` / `fonts-wqy-zenhei` (Linux), use macOS PingFang or Windows YaHei, or pass `--font /path/to/font.ttc`; set `TREND_RADAR_FONT` |
| Card text overlaps or is clipped | Old version or custom edit | The v1.0 layout auto-shrinks to fit; check the omitted-items note. If you modified the layout, re-run the visual check in Stage 4 |
| `trends.json does not look like a trends.json` | Wrong input file (e.g. `state.json` or `new_trends.json` with wrong shape) | Pass the `fetch_trends.py` output; `new_trends.json` also works via `render_card.py` |
| Scheduled watch repeats old items | `dry-run` used in production, or state stored in a temp dir | Run without `--dry-run` and pin `--state` to a persistent path |
| `new_trends.json` says `new_count: 0` but `--exit-nonempty` exit 3 | Intended behaviour | Drop `--exit-nonempty`, or treat exit 3 as "nothing new, stay silent" |

---

## End-to-end command recipe

```bash
# 0. install (once)
bash scripts/install.sh && source .venv/bin/activate

# 1. configure sources (edit freely)
cp examples/sources.example.json sources.json

# 2. fetch & rank → out/trends.json, out/trends.md
python scripts/fetch_trends.py --sources sources.json \
  --rsshub-url https://rsshub.rssforever.com -o out/trends.json

# 3. incremental diff → out/new_trends.json, out/new_trends.md, out/state.json
python scripts/watch_diff.py --current out/trends.json

# 4. visual card → out/trends_card.png (and a 16:9 variant)
python scripts/render_card.py out/trends.json -o out/trends_card.png --theme dark --aspect 9:16 --top 10
python scripts/render_card.py out/trends.json -o out/trends_card_16x9.png --theme light --aspect 16:9 --top 8

# 5. inspect outputs: trends.md, new_trends.md, both PNGs (read_file), then
#    write the daily brief / X drafts from new_trends.json + trends.json
```

## File formats at a glance

**`sources.json`**: see Stage 1 (`rsshub_base`, `timezone`, `keywords`,
`exclude`, `only_keywords`, `defaults{timeout, max_items_per_source,
since_hours}`, `sources[{id, name, type, enabled, weight, limit, timeout, tags,
...type-specific}]`).

**`trends.json`**: `generator`, `version`, `generated_at`, `generated_at_utc`,
`timezone`, `sources_file`, `options{...}`, `stats{...}`,
`source_health[{id, name, type, status, fetched, error, elapsed_seconds}]`,
`items[{rank, id, title, url, source, source_name, sources[], source_names[],
source_count, weight, published_at, age_hours, summary, tags[],
keywords_matched[], score, score_breakdown{base, weight, cross_source, keyword,
recency, engagement}, extra{}}]`.

**`trends.md`**: Markdown report — title + stats line, ranking table,
`## Summaries`, `## Source health`.

**`state.json`**: `version`, `generator`, `updated_at`, `updated_at_utc`,
`total_seen`, `seen{<id>: {title, url, source, first_seen, last_seen, times_seen}}`.

**`new_trends.json`**: `generator`, `version`, `generated_at`,
`generated_at_utc`, `timezone`, `current_file`, `state_file`, `dry_run`,
`is_first_run`, `total_items`, `seen_before`, `new_count`, `items[]`
(`+ is_new, new_rank`), `options`, `source_health`.

**`new_trends.md`**: heading + stats line, table (`New # | Overall # | Score |
Title | Source(s) | Age`), summaries, or `_No new items since the last check._`.

## Related skills

- **`anchor-drift-check`** — identity lock & drift gate for AI-generated
  stills/clips: <https://github.com/liufeng233/anchor-drift-check>.
- **`video-remix-pipeline`** — five-stage reference-video deconstruction and
  remix assembly with voiceover, ducked BGM and captions:
  <https://github.com/liufeng233/video-remix-pipeline>. Use it when a trend
  picked here becomes a short video.
