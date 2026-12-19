#!/usr/bin/env python3
"""fetch_trends.py — multi-source trend radar fetcher, deduplicator & ranker.

Reads a ``sources.json`` file, fetches every enabled source in parallel
(RSS / Atom, RSSHub routes, Hacker News Firebase API, GitHub Trending),
normalizes and deduplicates items, scores them by source weight +
cross-source appearance + keyword boost + recency + engagement, and writes
``trends.json`` (machine-readable) and ``trends.md`` (human-readable).

Every source is fetched with its own timeout and full fault tolerance: one
broken feed never stops the rest. Source health is recorded in the output.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html
import json
import logging
import math
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

try:
    import feedparser
    import requests
    from bs4 import BeautifulSoup
except ImportError as exc:  # pragma: no cover
    sys.stderr.write(
        f"[fetch_trends] missing dependency: {exc}\n"
        "Run `bash scripts/install.sh` (creates .venv) and call `.venv/bin/python scripts/fetch_trends.py`.\n"
    )
    raise SystemExit(1)

try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python 3.8 fallback (3.9+ always has zoneinfo)
    ZoneInfo = None  # type: ignore

GENERATOR = "trend-radar-skill/fetch_trends.py"
VERSION = "1.0.0"
USER_AGENT = (
    "Mozilla/5.0 (compatible; trend-radar-skill/1.0; "
    "+https://github.com/liufeng233/trend-radar-skill)"
)
SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
BUNDLED_SOURCES = SKILL_DIR / "examples" / "sources.example.json"
DEFAULT_RSSHUB_BASE = "https://rsshub.app"
HN_API = "https://hacker-news.firebaseio.com/v0"

# --- scoring constants -------------------------------------------------------
BASE_SCORE = 10.0
WEIGHT_SCALE = 10.0          # multiplied by the source weight (max across sources)
CROSS_SOURCE_BONUS = 15.0    # per additional independent source
KEYWORD_TITLE_BOOST = 8.0    # per keyword found in the title
KEYWORD_SUMMARY_BOOST = 3.0  # per keyword found only in the summary
KEYWORD_BOOST_CAP = 30.0
RECENCY_MAX = 25.0
UNDATED_RECENCY_FACTOR = 0.7  # undated live lists (GitHub Trending) count as fresh
ENGAGEMENT_MAX = 10.0
DEFAULT_SINCE_HOURS = 48
DEFAULT_TOP = 30
DEFAULT_MAX_ITEMS_PER_SOURCE = 30
DEFAULT_TIMEOUT = 15

TRACKING_PARAMS = re.compile(
    r"^(utm_.*|ref|ref_src|ref_url|source|fbclid|gclid|mc_cid|mc_eid|igshid|"
    r"share|spm|from)$",
    re.IGNORECASE,
)
WHITESPACE = re.compile(r"\s+")
HAS_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
BOILERPLATE_SUMMARY = re.compile(
    r"^(?:comments on hacker news\s*\|?\s*source|comments on hacker news|source)$",
    re.IGNORECASE,
)


class SourceError(Exception):
    """Raised when a single source cannot be fetched or parsed."""


# --------------------------------------------------------------------------- #
# Generic helpers
# --------------------------------------------------------------------------- #
def eprint(*args, **kwargs):
    print(*args, file=sys.stderr, **kwargs)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_tz(name: str | None):
    if name:
        if ZoneInfo is not None:
            try:
                return ZoneInfo(name), name
            except Exception:
                eprint(f"[fetch_trends] unknown timezone {name!r}; using local time")
        else:
            eprint(f"[fetch_trends] zoneinfo unavailable; ignoring timezone {name!r}")
    local = datetime.now().astimezone().tzinfo
    return local, time.strftime("%Z") or "local"


def clean_text(text: str | None, max_len: int = 280) -> str:
    if not text:
        return ""
    if "<" in text and ">" in text:
        text = BeautifulSoup(text, "html.parser").get_text(" ", strip=True)
    text = html.unescape(text or "")
    text = WHITESPACE.sub(" ", text).strip()
    if max_len and len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def clean_summary(text: str | None, max_len: int = 280) -> str:
    """Clean a feed summary and drop link-only / boilerplate descriptions
    (e.g. RSSHub's 'Comments on Hacker News | Source')."""
    cleaned = clean_text(text, max_len=0)
    if not cleaned:
        return ""
    if BOILERPLATE_SUMMARY.match(cleaned):
        return ""
    has_words = re.sub(r"https?://\S+", "", cleaned)
    has_words = re.sub(r"[\s|,:;·•\-–—()\[\]]+", "", has_words)
    if not has_words:
        return ""
    if max_len and len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def parse_terms(values) -> list[str]:
    """Accept repeated flags / comma-separated flags, keep order, drop duplicates."""
    out: list[str] = []
    seen: set[str] = set()
    for value in values or []:
        for part in re.split(r"[,，\n]", str(value)):
            term = part.strip()
            if term and term.casefold() not in seen:
                seen.add(term.casefold())
                out.append(term)
    return out


def canonical_url(url: str | None) -> str:
    if not url:
        return ""
    url = html.unescape(url.strip())
    try:
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

        parts = urlsplit(url)
        if not parts.scheme or not parts.netloc:
            return ""
        host = parts.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        if host.endswith(":80") or host.endswith(":443"):
            host = host[:-3]
        query_pairs = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not TRACKING_PARAMS.match(k)
        ]
        query = urlencode(sorted(query_pairs))
        path = parts.path.rstrip("/") or "/"
        return urlunsplit((parts.scheme.lower(), host, path, query, ""))
    except Exception:
        return url.strip().rstrip("/").lower()


def canonical_title(title: str) -> str:
    if not title:
        return ""
    text = unicodedata.normalize("NFKC", html.unescape(title)).casefold()
    # Keep letters, digits, CJK; everything else becomes a separator.
    text = re.sub(r"[^\w\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+", " ", text)
    return WHITESPACE.sub(" ", text).strip()


def item_id_for(url_key: str, title_key: str) -> str:
    basis = url_key or title_key
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]


def parse_struct_time(st) -> datetime | None:
    if not st:
        return None
    try:
        return datetime(*st[:6], tzinfo=timezone.utc)
    except Exception:
        return None


def parse_date_string(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        dt = parsedate_to_datetime(value)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
    except Exception:
        pass
    # ISO 8601 fallbacks
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(value, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            continue
    return None


def http_get(url: str, timeout: float) -> requests.Response:
    resp = requests.get(
        url,
        timeout=timeout,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, "
            "text/xml, application/json, text/html;q=0.9, */*;q=0.5",
        },
    )
    if resp.status_code >= 400:
        raise SourceError(f"HTTP {resp.status_code} for {url}")
    return resp


def json_get(url: str, timeout: float):
    resp = http_get(url, timeout)
    try:
        return resp.json()
    except ValueError as exc:
        raise SourceError(f"invalid JSON from {url}: {exc}") from exc


# --------------------------------------------------------------------------- #
# Source configuration
# --------------------------------------------------------------------------- #
def resolve_sources_path(cli_value: str | None) -> tuple[Path, bool]:
    """Return (path, used_bundled_example)."""
    if cli_value:
        path = Path(cli_value).expanduser()
        if not path.exists():
            raise SystemExit(f"[fetch_trends] sources file not found: {path}")
        return path, path.resolve() == BUNDLED_SOURCES.resolve()
    cwd_file = Path.cwd() / "sources.json"
    if cwd_file.exists():
        return cwd_file, False
    if BUNDLED_SOURCES.exists():
        return BUNDLED_SOURCES, True
    raise SystemExit(
        "[fetch_trends] no sources.json found. Copy examples/sources.example.json to "
        "sources.json or pass --sources PATH."
    )


def load_config(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"[fetch_trends] invalid JSON in {path}: {exc}") from exc
    if isinstance(raw, list):
        raw = {"sources": raw}
    if not isinstance(raw, dict) or not isinstance(raw.get("sources"), list):
        raise SystemExit(
            f"[fetch_trends] {path} must be an object with a 'sources' array "
            "(or a bare array of sources)."
        )
    defaults = dict(raw.get("defaults") or {})
    sources: list[dict] = []
    seen_ids: set[str] = set()
    for idx, src in enumerate(raw["sources"]):
        if not isinstance(src, dict):
            raise SystemExit(f"[fetch_trends] sources[{idx}] must be an object")
        src = dict(src)
        src.setdefault("type", "rss")
        src["type"] = str(src["type"]).strip().lower()
        name = src.get("name") or src.get("route") or src.get("url") or f"source-{idx + 1}"
        src["name"] = str(name)
        sid = str(src.get("id") or slugify(src["name"]) or f"source-{idx + 1}")
        base_id, n = sid, 2
        while sid in seen_ids:
            sid = f"{base_id}-{n}"
            n += 1
        seen_ids.add(sid)
        src["id"] = sid
        src.setdefault("enabled", True)
        sources.append(src)
    return {
        "rsshub_base": raw.get("rsshub_base"),
        "timezone": raw.get("timezone"),
        "keywords": raw.get("keywords") or [],
        "exclude": raw.get("exclude") or [],
        "only_keywords": bool(raw.get("only_keywords", False)),
        "defaults": defaults,
        "sources": sources,
    }


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", text)
    return text.strip("-")[:48]


# --------------------------------------------------------------------------- #
# Per-type fetchers — each returns a list of normalized raw items
# --------------------------------------------------------------------------- #
def normalize_item(
    *,
    title: str | None,
    url: str | None,
    source: dict,
    published: datetime | None = None,
    summary: str = "",
    extra: dict | None = None,
    tags: list[str] | None = None,
) -> dict | None:
    title = clean_text(title, max_len=300)
    url = (url or "").strip()
    if not title and not url:
        return None
    tags_out: list[str] = []
    for tag in list(source.get("tags") or []) + list(tags or []):
        tag = str(tag).strip()
        if tag and tag not in tags_out:
            tags_out.append(tag)
    return {
        "title": title or url,
        "url": url,
        "source": source["id"],
        "source_name": source["name"],
        "source_weight": float(source.get("weight", 1.0)),
        "published_at": iso_utc(published) if published else None,
        "summary": clean_summary(summary, max_len=280),
        "tags": tags_out,
        "extra": extra or {},
    }


def fetch_feed_items(source: dict, url: str, limit: int, timeout: float) -> list[dict]:
    try:
        resp = http_get(url, timeout)
    except requests.RequestException as exc:
        raise SourceError(f"request failed: {exc}") from exc
    parsed = feedparser.parse(resp.content)
    entries = list(parsed.entries or [])
    if not entries:
        if getattr(parsed, "bozo", 0) and getattr(parsed, "bozo_exception", None):
            raise SourceError(f"feed parse error: {parsed.bozo_exception}")
        raise SourceError("feed parsed but contained no entries")
    items: list[dict] = []
    for entry in entries[:limit]:
        published = (
            parse_struct_time(entry.get("published_parsed"))
            or parse_struct_time(entry.get("updated_parsed"))
            or parse_struct_time(entry.get("created_parsed"))
            or parse_date_string(entry.get("published") or entry.get("updated"))
        )
        link = entry.get("link") or ""
        if not link:
            links = entry.get("links") or []
            for candidate in links:
                if candidate.get("rel") == "alternate" and candidate.get("href"):
                    link = candidate["href"]
                    break
            if not link and links:
                link = links[0].get("href") or ""
        summary = entry.get("summary") or entry.get("description") or ""
        if not summary:
            content = entry.get("content") or []
            if content and isinstance(content, list):
                summary = content[0].get("value") or ""
        extra: dict = {}
        feed_title = (parsed.feed.get("title") or "").strip() if parsed.feed else ""
        if feed_title:
            extra["feed"] = feed_title
        item = normalize_item(
            title=entry.get("title"),
            url=link,
            source=source,
            published=published,
            summary=summary,
            extra=extra,
        )
        if item:
            items.append(item)
    return items


def resolve_rsshub_url(source: dict, route: str, cli_base: str | None, config: dict) -> str:
    route = (route or "").strip()
    if route.startswith("http://") or route.startswith("https://"):
        return route
    base = (
        cli_base
        or os.environ.get("RSSHUB_URL")
        or source.get("rsshub_base")
        or config.get("rsshub_base")
        or DEFAULT_RSSHUB_BASE
    )
    if not route.startswith("/"):
        route = "/" + route
    return base.rstrip("/") + route


def fetch_hackernews_items(source: dict, limit: int, timeout: float) -> list[dict]:
    list_name = str(source.get("list") or "topstories").strip().lower()
    allowed = {
        "topstories", "newstories", "beststories", "askstories",
        "showstories", "jobstories",
    }
    if list_name not in allowed:
        raise SourceError(f"unknown Hacker News list {list_name!r} (allowed: {sorted(allowed)})")
    ids = json_get(f"{HN_API}/{list_name}.json", timeout)
    if not isinstance(ids, list):
        raise SourceError(f"unexpected HN response for {list_name}")
    ids = [int(i) for i in ids[: max(0, int(limit))]]
    if not ids:
        raise SourceError(f"HN list {list_name} returned no story ids")

    def fetch_one(story_id: int):
        return json_get(f"{HN_API}/item/{story_id}.json", timeout)

    results: list = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(ids))) as pool:
        futures = [pool.submit(fetch_one, sid) for sid in ids]
        for fut in futures:
            try:
                results.append(fut.result())
            except Exception:
                results.append(None)

    items: list[dict] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        if item.get("deleted") or item.get("dead"):
            continue
        if item.get("type") not in (None, "story", "job", "poll", "pollopt"):
            continue
        story_id = item.get("id")
        url = item.get("url") or f"https://news.ycombinator.com/item?id={story_id}"
        published = None
        if isinstance(item.get("time"), (int, float)):
            published = datetime.fromtimestamp(item["time"], tz=timezone.utc)
        title = item.get("title")
        if item.get("type") == "job" and title:
            pass
        text = item.get("text") or ""
        extra = {
            "hn_id": story_id,
            "points": int(item.get("score") or 0),
            "comments": int(item.get("descendants") or 0),
        }
        if item.get("by"):
            extra["author"] = item["by"]
        normalized = normalize_item(
            title=title,
            url=url,
            source=source,
            published=published,
            summary=text,
            extra=extra,
        )
        if normalized:
            items.append(normalized)
    return items


def _parse_int(text: str | None) -> int:
    if not text:
        return 0
    digits = re.sub(r"[^\d]", "", str(text))
    return int(digits) if digits else 0


def fetch_github_trending_items(source: dict, limit: int, timeout: float) -> list[dict]:
    language = str(source.get("language") or "any").strip().lower()
    since = str(source.get("since") or "daily").strip().lower()
    if since not in ("daily", "weekly", "monthly"):
        raise SourceError(f"GitHub Trending 'since' must be daily|weekly|monthly (got {since!r})")
    base = "https://github.com/trending"
    if language and language not in ("any", "all", "*"):
        base += "/" + requests.utils.quote(language, safe="")
    url = f"{base}?since={since}"
    try:
        resp = http_get(url, timeout)
    except requests.RequestException as exc:
        raise SourceError(f"request failed: {exc}") from exc
    soup = BeautifulSoup(resp.text, "html.parser")
    rows = soup.select("article.Box-row")
    if not rows:
        raise SourceError("no repositories found in GitHub Trending page (layout changed or blocked)")

    period_label = {"daily": "today", "weekly": "this week", "monthly": "this month"}[since]
    items: list[dict] = []
    for row in rows[:limit]:
        link = row.select_one("h2 a")
        if not link:
            continue
        href = (link.get("href") or "").strip().strip("/")
        if not href:
            continue
        repo_name = WHITESPACE.sub("", link.get_text(" ", strip=True)) or href
        repo_url = f"https://github.com/{href}"
        desc_el = row.select_one("p.col-9") or row.select_one("p.my-1") or row.find("p")
        description = desc_el.get_text(" ", strip=True) if desc_el else ""
        lang_el = row.select_one('[itemprop="programmingLanguage"]')
        lang = lang_el.get_text(strip=True) if lang_el else ""
        stars = 0
        for anchor in row.select("a"):
            ahref = anchor.get("href") or ""
            if ahref.endswith("/stargazers"):
                stars = _parse_int(anchor.get_text(" ", strip=True))
                break
        forks = 0
        for anchor in row.select("a"):
            ahref = anchor.get("href") or ""
            if ahref.endswith("/forks"):
                forks = _parse_int(anchor.get_text(" ", strip=True))
                break
        stars_period = 0
        for span in row.find_all("span"):
            text = span.get_text(" ", strip=True)
            if re.search(r"stars?\s+(today|this week|this month)", text, re.IGNORECASE):
                stars_period = _parse_int(text)
                break
        extra = {
            "repo": href,
            "stars": stars,
            "forks": forks,
            "language": lang,
            "stars_period": stars_period,
            "stars_period_label": period_label,
            "stars_period_window": since,
        }
        item = normalize_item(
            title=repo_name,
            url=repo_url,
            source=source,
            published=None,
            summary=description,
            tags=[lang] if lang else [],
            extra=extra,
        )
        if item:
            items.append(item)
    return items


def fetch_source(source: dict, config: dict, args, defaults: dict) -> tuple[list[dict], dict]:
    started = time.monotonic()
    sid = source["id"]
    health = {
        "id": sid,
        "name": source["name"],
        "type": source["type"],
        "status": "ok",
        "fetched": 0,
        "error": None,
        "elapsed_seconds": 0.0,
    }
    timeout = float(source.get("timeout", args.timeout or defaults.get("timeout", DEFAULT_TIMEOUT)))
    limit = int(
        source.get(
            "limit",
            source.get("max_items", defaults.get("max_items_per_source", DEFAULT_MAX_ITEMS_PER_SOURCE)),
        )
    )
    limit = max(1, limit)
    stype = source["type"]
    try:
        if stype in ("rss", "atom"):
            url = source.get("url")
            if not url:
                raise SourceError("missing 'url' for feed source")
            items = fetch_feed_items(source, url, limit, timeout)
        elif stype == "rsshub":
            route = source.get("route") or source.get("url")
            if not route:
                raise SourceError("missing 'route' for rsshub source")
            full_url = resolve_rsshub_url(source, route, args.rsshub_url, config)
            items = fetch_feed_items(source, full_url, limit, timeout)
        elif stype in ("hackernews", "hn"):
            items = fetch_hackernews_items(source, limit, timeout)
        elif stype in ("github_trending", "github-trending", "github"):
            items = fetch_github_trending_items(source, limit, timeout)
        else:
            raise SourceError(
                f"unknown source type {stype!r} (supported: rss, atom, rsshub, hackernews, github_trending)"
            )
        health["fetched"] = len(items)
        return items, health
    except Exception as exc:  # noqa: BLE001 — one bad source must never kill the run
        health["status"] = "error"
        health["error"] = str(exc)[:300]
        return [], health
    finally:
        health["elapsed_seconds"] = round(time.monotonic() - started, 2)


# --------------------------------------------------------------------------- #
# Dedup + scoring
# --------------------------------------------------------------------------- #
def dedupe_items(raw_items: list[dict]) -> list[dict]:
    merged_by_key: dict[str, dict] = {}
    id_to_key: dict[int, str] = {}

    for raw in raw_items:
        url_key = canonical_url(raw.get("url"))
        title_key = canonical_title(raw.get("title"))
        # Very short titles ("Show HN", "AI") are too ambiguous to merge on title alone.
        title_ok = len(title_key) >= 12 or bool(HAS_CJK.search(title_key) and len(title_key) >= 6)
        key = None
        if url_key and url_key in merged_by_key:
            key = url_key
        elif title_ok and title_key in merged_by_key:
            key = title_key
        if key is None:
            key = url_key or title_key or hashlib.sha1(raw["title"].encode("utf-8")).hexdigest()
            merged_by_key[key] = {
                "title": raw["title"],
                "url": raw["url"],
                "sources": [raw["source"]],
                "source_names": [raw["source_name"]],
                "source_primary": raw["source"],
                "source_primary_name": raw["source_name"],
                "weight": float(raw["source_weight"]),
                "published_at": raw.get("published_at"),
                "summary": raw.get("summary") or "",
                "tags": list(raw.get("tags") or []),
                "extra": dict(raw.get("extra") or {}),
                "source_extras": {raw["source"]: dict(raw.get("extra") or {})},
            }
            id_to_key[id(merged_by_key[key])] = key
            continue

        target = merged_by_key[key]
        if raw["source"] not in target["sources"]:
            target["sources"].append(raw["source"])
            target["source_names"].append(raw["source_name"])
        target["weight"] = max(target["weight"], float(raw["source_weight"]))
        # Keep the earliest known publication time as the story's original time.
        if raw.get("published_at"):
            if not target["published_at"] or raw["published_at"] < target["published_at"]:
                target["published_at"] = raw["published_at"]
        # Prefer the longer summary / title (usually richer than a short cross-post).
        if raw.get("summary") and len(raw["summary"]) > len(target["summary"]):
            target["summary"] = raw["summary"]
        if raw.get("title") and len(raw["title"]) > len(target["title"]):
            target["title"] = raw["title"]
        if raw.get("url") and not target["url"]:
            target["url"] = raw["url"]
        for tag in raw.get("tags") or []:
            if tag not in target["tags"]:
                target["tags"].append(tag)
        for k, v in (raw.get("extra") or {}).items():
            if k not in target["extra"] or not target["extra"][k]:
                target["extra"][k] = v
        target["source_extras"].setdefault(raw["source"], dict(raw.get("extra") or {}))

    result = list(merged_by_key.values())
    for item in result:
        url_key = canonical_url(item.get("url"))
        title_key = canonical_title(item.get("title"))
        item["id"] = item_id_for(url_key, title_key)
        item["source"] = item.pop("source_primary")
        item["source_name"] = item.pop("source_primary_name")
        item["source_count"] = len(item["sources"])
    return result


def keyword_pattern(keyword: str) -> re.Pattern:
    """ASCII keywords match on word boundaries (AI must not match 'claims');
    CJK / other keywords match as plain substrings."""
    folded = keyword.casefold()
    if re.fullmatch(r"[a-z0-9][a-z0-9 +._-]*", folded):
        return re.compile(r"(?<![a-z0-9])" + re.escape(folded) + r"(?![a-z0-9])")
    return re.compile(re.escape(folded))


def keyword_score(item: dict, keywords: list[str], patterns: list[re.Pattern] | None = None) -> tuple[float, list[str]]:
    if not keywords:
        return 0.0, []
    if patterns is None:
        patterns = [keyword_pattern(k) for k in keywords]
    title = (item.get("title") or "").casefold()
    summary = (item.get("summary") or "").casefold()
    score = 0.0
    hits: list[str] = []
    for kw, pattern in zip(keywords, patterns):
        if pattern.search(title):
            score += KEYWORD_TITLE_BOOST
            hits.append(kw)
        elif pattern.search(summary):
            score += KEYWORD_SUMMARY_BOOST
            hits.append(kw)
    return min(score, KEYWORD_BOOST_CAP), hits


def engagement_bonus(extra: dict) -> float:
    best = 0.0
    points = extra.get("points")
    if isinstance(points, (int, float)) and points > 0:
        best = max(best, 3.0 * math.log10(1.0 + float(points)))
    stars_period = extra.get("stars_period")
    if isinstance(stars_period, (int, float)) and stars_period > 0:
        best = max(best, 2.5 * math.log10(1.0 + float(stars_period)))
    return round(min(best, ENGAGEMENT_MAX), 2)


def recency_score(age_hours: float | None, since_hours: float) -> float:
    if age_hours is None:
        return round(RECENCY_MAX * UNDATED_RECENCY_FACTOR, 2)
    if since_hours > 0:
        ratio = 1.0 - (age_hours / since_hours)
    else:
        ratio = 1.0 - (age_hours / (24.0 * 7.0))
    return round(RECENCY_MAX * max(0.0, min(1.0, ratio)), 2)


def score_and_rank(
    items: list[dict],
    *,
    now: datetime,
    since_hours: float,
    keywords: list[str],
    exclude: list[str],
    only_keywords: bool,
) -> tuple[list[dict], dict]:
    excluded_lower = [t.casefold() for t in exclude]
    kw_patterns = [keyword_pattern(k) for k in keywords]
    kept: list[dict] = []
    dropped = {"excluded": 0, "too_old": 0, "no_keyword": 0}

    for item in items:
        haystack = f"{item.get('title', '')} {item.get('summary', '')}".casefold()
        if excluded_lower and any(term in haystack for term in excluded_lower):
            dropped["excluded"] += 1
            continue
        age_hours = None
        if item.get("published_at"):
            try:
                published = datetime.strptime(item["published_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc
                )
                age_hours = max(0.0, (now - published).total_seconds() / 3600.0)
            except Exception:
                age_hours = None
        if since_hours > 0 and age_hours is not None and age_hours > since_hours:
            dropped["too_old"] += 1
            continue
        kw_score, kw_hits = keyword_score(item, keywords, kw_patterns)
        if only_keywords and keywords and not kw_hits:
            dropped["no_keyword"] += 1
            continue

        weight_part = round(WEIGHT_SCALE * float(item.get("weight", 1.0)), 2)
        cross_part = round(CROSS_SOURCE_BONUS * (int(item.get("source_count", 1)) - 1), 2)
        recency_part = recency_score(age_hours, since_hours)
        engagement_part = engagement_bonus(item.get("extra") or {})
        total = round(
            BASE_SCORE + weight_part + cross_part + kw_score + recency_part + engagement_part, 1
        )
        item = dict(item)
        item.pop("source_extras", None)
        item["age_hours"] = round(age_hours, 1) if age_hours is not None else None
        item["keywords_matched"] = kw_hits
        item["score"] = total
        item["score_breakdown"] = {
            "base": BASE_SCORE,
            "weight": weight_part,
            "cross_source": cross_part,
            "keyword": kw_score,
            "recency": recency_part,
            "engagement": engagement_part,
        }
        kept.append(item)

    # Deterministic order: score desc, source_count desc, published_at desc, title asc.
    kept.sort(key=lambda it: (it.get("title") or ""))
    kept.sort(key=lambda it: it.get("published_at") or "", reverse=True)
    kept.sort(key=lambda it: (-it["score"], -it["source_count"]))

    for rank, item in enumerate(kept, start=1):
        item["rank"] = rank
    return kept, dropped


# --------------------------------------------------------------------------- #
# Output writers
# --------------------------------------------------------------------------- #
def format_age(age_hours: float | None) -> str:
    if age_hours is None:
        return "fresh"
    if age_hours < 1:
        return "<1h ago"
    if age_hours < 48:
        return f"{age_hours:.1f}h ago" if age_hours < 10 else f"{age_hours:.0f}h ago"
    return f"{age_hours / 24.0:.1f}d ago"


def md_escape(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").replace("\r", " ").strip()


def render_markdown(payload: dict, tz_name: str | None, tz_label: str) -> str:
    tz, _ = resolve_tz(tz_name)
    generated = datetime.strptime(payload["generated_at_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    local_time = generated.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    stats = payload["stats"]
    options = payload["options"]
    lines: list[str] = []
    lines.append(f"# 📡 Trend Radar — {local_time}")
    lines.append("")
    summary_bits = [
        f"**{stats['items_returned']}** items",
        f"sources **{stats['sources_ok']}/{stats['sources_total']}** ok",
        f"window **{options['since_hours']:g}h**" if options["since_hours"] else "window **all time**",
    ]
    if options.get("keywords"):
        summary_bits.append("keywords: " + ", ".join(f"`{k}`" for k in options["keywords"]))
    lines.append(" · ".join(summary_bits))
    lines.append("")
    lines.append("| # | Score | Title | Source(s) | Age |")
    lines.append("|---:|---:|---|---|---|")
    for item in payload["items"]:
        title = md_escape(item.get("title") or "")
        url = item.get("url") or ""
        link = f"[{title}]({url})" if url else title
        sources = ", ".join(item.get("source_names") or [item.get("source_name", "")])
        if item.get("source_count", 1) > 1:
            sources += f" ×{item['source_count']}"
        lines.append(
            f"| {item.get('rank', '')} | {item.get('score', 0):.1f} | {link} | "
            f"{md_escape(sources)} | {format_age(item.get('age_hours'))} |"
        )
    if not payload["items"]:
        lines.append("| — | — | _No items matched the current filters._ | — | — |")
    lines.append("")

    with_summary = [it for it in payload["items"] if it.get("summary")]
    if with_summary:
        lines.append("## Summaries")
        lines.append("")
        for item in with_summary:
            lines.append(f"**{item.get('rank')}. {item.get('title')}** — {item.get('summary')}")
            lines.append("")

    lines.append("## Source health")
    lines.append("")
    lines.append("| Source | Type | Status | Fetched | Time | Error |")
    lines.append("|---|---|---|---:|---:|---|")
    for h in payload["source_health"]:
        status = "ok" if h["status"] == "ok" else "**error**"
        lines.append(
            f"| {md_escape(h['name'])} | {h['type']} | {status} | {h['fetched']} | "
            f"{h['elapsed_seconds']:.1f}s | {md_escape(h.get('error') or '')} |"
        )
    lines.append("")
    lines.append(f"_Generated by `{GENERATOR}` v{VERSION}._")
    lines.append("")
    return "\n".join(lines)


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="fetch_trends.py",
        description=(
            "Fetch, deduplicate and rank trends from RSS/Atom, RSSHub, Hacker News and "
            "GitHub Trending into trends.json + trends.md."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python scripts/fetch_trends.py -o out/trends.json\n"
            "  python scripts/fetch_trends.py --sources sources.json --since-hours 24 --top 20\n"
            "  python scripts/fetch_trends.py --keywords \"ai,agent,开源\" --only-keywords\n"
            "  python scripts/fetch_trends.py --exclude \"crypto,空投\" --rsshub-url https://rsshub.rssforever.com\n"
        ),
    )
    p.add_argument("--sources", default=None, help="Path to sources.json (default: ./sources.json, else bundled examples/sources.example.json)")
    p.add_argument("-o", "--output", default="trends.json", help="Output JSON path (default: trends.json)")
    p.add_argument("--md", default=None, help="Output Markdown path (default: same path with .md suffix)")
    p.add_argument("--since-hours", type=float, default=None, help="Recency window in hours (default: config defaults.since_hours or 48; 0 = no age filter)")
    p.add_argument("--keywords", action="append", default=None, metavar="TERMS", help="Comma-separated keywords to boost (repeatable)")
    p.add_argument("--only-keywords", action="store_true", help="Drop items that match none of --keywords / config keywords")
    p.add_argument("--exclude", action="append", default=None, metavar="TERMS", help="Comma-separated exclude terms (substring match on title+summary; repeatable)")
    p.add_argument("--top", type=int, default=DEFAULT_TOP, help=f"Keep only the top N items, 0 = all (default: {DEFAULT_TOP})")
    p.add_argument("--rsshub-url", default=None, help="Override the RSSHub base URL for all rsshub sources (env: RSSHUB_URL)")
    p.add_argument("--timeout", type=float, default=None, help="Per-source HTTP timeout in seconds (default: config defaults.timeout or 15)")
    p.add_argument("--workers", type=int, default=6, help="Concurrent source fetchers (default: 6)")
    p.add_argument("--quiet", action="store_true", help="Only print errors")
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.getLogger("urllib3").setLevel(logging.ERROR)
    logging.getLogger("requests").setLevel(logging.ERROR)

    started = time.monotonic()
    now = utcnow()
    sources_path, used_bundled = resolve_sources_path(args.sources)
    config = load_config(sources_path)
    defaults = config["defaults"]

    if args.since_hours is not None:
        since_hours = max(0.0, float(args.since_hours))
    else:
        since_hours = float(defaults.get("since_hours", DEFAULT_SINCE_HOURS))
        since_hours = max(0.0, since_hours)

    cli_keywords = parse_terms(args.keywords)
    keywords = cli_keywords if cli_keywords else parse_terms(config.get("keywords"))
    exclude = parse_terms(args.exclude) if args.exclude else parse_terms(config.get("exclude"))
    only_keywords = bool(args.only_keywords or (config.get("only_keywords") and not args.keywords and bool(keywords)))

    enabled_sources = [s for s in config["sources"] if s.get("enabled", True)]
    if not enabled_sources:
        raise SystemExit("[fetch_trends] no enabled sources in config")

    if not args.quiet:
        eprint(
            f"[fetch_trends] {sources_path}"
            + (" (bundled example)" if used_bundled else "")
            + f" — {len(enabled_sources)} source(s), since_hours={since_hours:g}, top={args.top}"
        )

    raw_items: list[dict] = []
    health: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        future_map = {
            pool.submit(fetch_source, src, config, args, defaults): src for src in enabled_sources
        }
        results_by_id: dict[str, tuple[list[dict], dict]] = {}
        for fut in concurrent.futures.as_completed(future_map):
            src = future_map[fut]
            try:
                results_by_id[src["id"]] = fut.result()
            except Exception as exc:  # noqa: BLE001
                results_by_id[src["id"]] = (
                    [],
                    {
                        "id": src["id"],
                        "name": src.get("name", src["id"]),
                        "type": src.get("type", "?"),
                        "status": "error",
                        "fetched": 0,
                        "error": str(exc)[:300],
                        "elapsed_seconds": 0.0,
                    },
                )
    for src in enabled_sources:
        items, h = results_by_id[src["id"]]
        raw_items.extend(items)
        health.append(h)
        if not args.quiet:
            if h["status"] == "ok":
                eprint(f"[fetch_trends]   ✓ {h['name']}: {h['fetched']} items ({h['elapsed_seconds']:.1f}s)")
            else:
                eprint(f"[fetch_trends]   ✗ {h['name']}: {h['error']}")

    deduped = dedupe_items(raw_items)
    ranked, dropped = score_and_rank(
        deduped,
        now=now,
        since_hours=since_hours,
        keywords=keywords,
        exclude=exclude,
        only_keywords=only_keywords,
    )
    if args.top and args.top > 0:
        ranked = ranked[: args.top]

    tz_name = config.get("timezone")
    tz, tz_label = resolve_tz(tz_name)
    sources_ok = sum(1 for h in health if h["status"] == "ok")
    sources_failed = len(health) - sources_ok

    payload = {
        "generator": GENERATOR,
        "version": VERSION,
        "generated_at": now.astimezone(tz).isoformat(timespec="seconds"),
        "generated_at_utc": iso_utc(now),
        "timezone": tz_name or tz_label,
        "sources_file": str(sources_path),
        "options": {
            "since_hours": since_hours,
            "top": args.top,
            "keywords": keywords,
            "exclude": exclude,
            "only_keywords": only_keywords,
            "rsshub_url": args.rsshub_url or os.environ.get("RSSHUB_URL") or config.get("rsshub_base") or DEFAULT_RSSHUB_BASE,
        },
        "stats": {
            "sources_total": len(health),
            "sources_ok": sources_ok,
            "sources_failed": sources_failed,
            "items_raw": len(raw_items),
            "items_deduped": len(deduped),
            "items_dropped": dropped,
            "items_returned": len(ranked),
            "elapsed_seconds": round(time.monotonic() - started, 2),
        },
        "source_health": health,
        "items": ranked,
    }

    out_json = Path(args.output).expanduser()
    out_md = Path(args.md).expanduser() if args.md else out_json.with_suffix(".md")
    write_text_atomic(out_json, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    md_text = render_markdown(payload, tz_name, tz_label)
    write_text_atomic(out_md, md_text)

    if not args.quiet:
        eprint(
            f"[fetch_trends] wrote {out_json} and {out_md} "
            f"({len(ranked)} items; raw={len(raw_items)}, deduped={len(deduped)}, "
            f"sources_ok={sources_ok}/{len(health)}, {payload['stats']['elapsed_seconds']}s)"
        )
        if sources_ok == 0:
            eprint("[fetch_trends] WARNING: every source failed — check your network / RSSHub base URL.")
        for item in ranked[:5]:
            eprint(f"[fetch_trends]   #{item['rank']} {item['score']:.1f}  {item['title'][:70]}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
