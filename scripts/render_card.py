#!/usr/bin/env python3
"""render_card.py — render a trends.json into a share-ready PNG summary card.

Uses Pillow only. Supports 9:16 (1080×1920, Stories / X vertical) and 16:9
(1920×1080, X landscape) canvases, dark/light themes, configurable title and
item count, and automatic CJK + Latin font fallback so Chinese and English
titles both render crisply without tofu boxes.

Layout is computed in a supersampled (2×) canvas, then downscaled with
LANCZOS for clean text and rounded shapes. Font sizes shrink automatically
until every row fits — text never overlaps.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError as exc:  # pragma: no cover
    sys.stderr.write(
        f"[render_card] missing dependency: {exc}\n"
        "Run `bash scripts/install.sh` (creates .venv) and call `.venv/bin/python scripts/render_card.py`.\n"
    )
    raise SystemExit(1)

GENERATOR = "trend-radar-skill/render_card.py"
VERSION = "1.0.0"
SS = 2  # supersampling factor

SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080)}
DEFAULT_ROWS = {"9:16": 10, "16:9": 8}
MAX_ROWS = {"9:16": 12, "16:9": 9}

THEMES = {
    "dark": {
        "bg_top": (8, 12, 24),
        "bg_bottom": (16, 24, 44),
        "card": (21, 30, 51),
        "card_edge": (38, 52, 82),
        "text": (246, 248, 252),
        "muted": (151, 166, 190),
        "accent": (94, 234, 212),
        "accent_soft": (24, 62, 68),
        "badge_rest": (34, 47, 74),
        "badge_rest_text": (196, 210, 232),
        "badge_top_text": (6, 20, 22),
        "divider": (39, 52, 80),
        "footer": (118, 134, 160),
    },
    "light": {
        "bg_top": (248, 250, 253),
        "bg_bottom": (231, 237, 249),
        "card": (255, 255, 255),
        "card_edge": (222, 229, 242),
        "text": (15, 23, 42),
        "muted": (88, 103, 129),
        "accent": (15, 118, 110),
        "accent_soft": (215, 244, 240),
        "badge_rest": (232, 237, 247),
        "badge_rest_text": (43, 57, 84),
        "badge_top_text": (255, 255, 255),
        "divider": (209, 217, 232),
        "footer": (112, 126, 150),
    },
}

# Fonts that cover both CJK and Latin. First existing + capable one wins.
FONT_CANDIDATES = [
    os.environ.get("TREND_RADAR_FONT"),
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    # Windows
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyh.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/Deng.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    # Linux — Noto Sans CJK / Source Han Sans
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansSC-Regular.otf",
    "/usr/share/fonts/opentype/source-han-sans/SourceHanSansSC-Regular.otf",
    # Linux — WenQuanYi / Droid
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    # Linux — Korean Noto CJK build (covers Han + Hangul + Latin)
    "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSerifCJK-Regular.ttc",
    # Latin-only last resorts (used only if no CJK font is installed)
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/Library/Fonts/Arial.ttf",
]

CJK_SAMPLE = "中文热榜测试"
LATIN_SAMPLE = "TrendRadarAa1"
_MISSING_REF = "\U000F0000"
_GLYPH_CACHE: dict[tuple[str, str], bool] = {}
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}

_CJK_RE = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")


class RenderError(Exception):
    pass


# --------------------------------------------------------------------------- #
# Font handling
# --------------------------------------------------------------------------- #
def _mask_bytes(font, ch: str):
    mask = font.getmask(ch)
    return mask.size, bytes(mask)


def _load_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    key = (path, size)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = ImageFont.truetype(path, size)
    return _FONT_CACHE[key]


def font_has_char(path: str, ch: str) -> bool:
    key = (path, ch)
    cached = _GLYPH_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        ref_font = _load_font(path, 32)
        missing = _mask_bytes(ref_font, _MISSING_REF)
        result = _mask_bytes(ref_font, ch) != missing
    except Exception:
        result = False
    _GLYPH_CACHE[key] = result
    return result


def _supports(font: ImageFont.FreeTypeFont, text: str) -> bool:
    missing = _mask_bytes(font, _MISSING_REF)
    for ch in text:
        if ch.isspace():
            continue
        if _mask_bytes(font, ch) == missing:
            return False
    return True


def collect_font_paths(explicit: str | None) -> list[str]:
    candidates: list[str] = []
    if explicit:
        p = Path(explicit).expanduser()
        if not p.exists():
            raise RenderError(f"font file not found: {p}")
        candidates.append(str(p))
    # Extra user font dirs (first match wins later via capability filter)
    for folder in (
        Path.home() / ".fonts",
        Path.home() / ".local" / "share" / "fonts",
        Path.home() / "Library" / "Fonts",
    ):
        if folder.is_dir():
            for pattern in ("*NotoSans*CJK*", "NotoSansSC*", "SourceHanSans*", "*wqy-zenhei*"):
                for hit in sorted(folder.glob(pattern))[:1]:
                    candidates.append(str(hit))
    for c in FONT_CANDIDATES:
        if c:
            candidates.append(str(Path(c).expanduser()))

    seen: set[str] = set()
    valid: list[str] = []
    for c in candidates:
        if c in seen:
            continue
        seen.add(c)
        if Path(c).is_file():
            valid.append(c)
    return valid


def resolve_font_stack_paths(explicit: str | None, need_cjk_hint: bool = True) -> tuple[list[str], str]:
    """Pick the primary font (CJK+Latin preferred) plus fallbacks."""
    paths = collect_font_paths(explicit)
    if not paths:
        raise RenderError(
            "no usable font found. Install a CJK font (Noto Sans CJK / WenQuanYi / PingFang / "
            "Microsoft YaHei) or pass --font /path/to/font.ttf."
        )
    primary = None
    cjk_ok = False
    latin_ok = False
    for p in paths:
        try:
            f = _load_font(p, 32)
        except Exception:
            continue
        has_cjk = _supports(f, CJK_SAMPLE)
        has_latin = _supports(f, LATIN_SAMPLE)
        if has_cjk and has_latin:
            primary = p
            cjk_ok = latin_ok = True
            break
        if primary is None and (has_latin or has_cjk):
            primary = p
            cjk_ok, latin_ok = has_cjk, has_latin
    if primary is None:
        raise RenderError(f"no listed font could be loaded: {paths}")

    stack = [primary]
    for p in paths:
        if p == primary:
            continue
        try:
            f = _load_font(p, 32)
        except Exception:
            continue
        if _supports(f, CJK_SAMPLE) or _supports(f, LATIN_SAMPLE):
            stack.append(p)
        if len(stack) >= 4:
            break
    if not cjk_ok and need_cjk_hint:
        sys.stderr.write(
            "[render_card] warning: no CJK-capable font was found; Chinese text may be missing. "
            "Install Noto Sans CJK / WenQuanYi Zen Hei or pass --font.\n"
        )
    return stack, primary


class FontStack:
    """Draws text character by character with per-glyph font fallback."""

    def __init__(self, paths: list[str], size: int):
        self.size = int(size)
        self.entries: list[tuple[str, ImageFont.FreeTypeFont, tuple]] = []
        for p in paths:
            try:
                font = ImageFont.truetype(p, self.size)
                missing = _mask_bytes(font, _MISSING_REF)
            except Exception:
                continue
            self.entries.append((p, font, missing))
        if not self.entries:
            raise RenderError("could not load any font for rendering")
        self.primary = self.entries[0][1]
        self._pick: dict[str, ImageFont.FreeTypeFont] = {}
        self._wcache: dict[tuple[int, str], float] = {}

    def font_for(self, ch: str) -> ImageFont.FreeTypeFont:
        cached = self._pick.get(ch)
        if cached is not None:
            return cached
        chosen = self.entries[0][1]
        if not ch.isspace():
            for _p, font, missing in self.entries:
                if _mask_bytes(font, ch) != missing:
                    chosen = font
                    break
        self._pick[ch] = chosen
        return chosen

    def supported(self, ch: str) -> bool:
        if ch.isspace():
            return True
        for _p, font, missing in self.entries:
            if _mask_bytes(font, ch) != missing:
                return True
        return False

    def sanitize(self, text: str) -> str:
        out = []
        for ch in text:
            if ch == "\n" or ch == "\t":
                out.append(" ")
            elif self.supported(ch):
                out.append(ch)
            else:
                # Drop unsupported pictographs/emoji instead of rendering tofu.
                if ch.isalnum():
                    out.append("?")
        return re.sub(r"\s+", " ", "".join(out)).strip()

    def width(self, text: str) -> float:
        total = 0.0
        for ch in text:
            font = self.font_for(ch)
            key = (id(font), ch)
            w = self._wcache.get(key)
            if w is None:
                w = float(font.getlength(ch))
                self._wcache[key] = w
            total += w
        return total

    def metrics(self) -> tuple[int, int]:
        return self.primary.getmetrics()

    def height(self) -> int:
        asc, desc = self.primary.getmetrics()
        return asc + desc


def draw_text(draw: ImageDraw.ImageDraw, x: float, baseline_y: float, text: str, stack: FontStack, fill) -> None:
    cx = x
    for ch in text:
        font = stack.font_for(ch)
        if not ch.isspace():
            draw.text((cx, baseline_y), ch, font=font, fill=fill, anchor="ls")
        cx += font.getlength(ch)


def draw_centered(
    draw: ImageDraw.ImageDraw, center_x: float, baseline_y: float, text: str, stack: FontStack, fill
) -> None:
    w = stack.width(text)
    draw_text(draw, center_x - w / 2.0, baseline_y, text, stack, fill)


# --------------------------------------------------------------------------- #
# Text wrapping
# --------------------------------------------------------------------------- #
def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    buf = ""
    for ch in text:
        if _CJK_RE.match(ch):
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
        elif ch.isspace():
            if buf:
                tokens.append(buf)
                buf = ""
            if tokens and tokens[-1] != " ":
                tokens.append(" ")
        else:
            buf += ch
    if buf:
        tokens.append(buf)
    return tokens


def fit_ellipsis(line: str, stack: FontStack, max_w: float) -> str:
    ell = "…"
    line = line.rstrip()
    if stack.width(line + ell) <= max_w:
        return line + ell
    while line and stack.width(line + ell) > max_w:
        line = line[:-1]
    return line.rstrip() + ell


def wrap_text(text: str, stack: FontStack, max_w: float, max_lines: int) -> list[str]:
    text = stack.sanitize(text)
    if not text:
        return [""]
    tokens = tokenize(text)
    lines: list[str] = []
    cur = ""
    truncated = False
    for tok in tokens:
        if tok == " " and not cur:
            continue
        pieces = [tok]
        if tok != " " and stack.width(tok) > max_w:
            pieces = list(tok)
        for piece in pieces:
            candidate = cur + piece
            if not cur or stack.width(candidate.rstrip()) <= max_w:
                cur = candidate
            else:
                lines.append(cur.rstrip())
                if len(lines) >= max_lines:
                    truncated = True
                    break
                cur = "" if piece == " " else piece
        if truncated:
            break
    if not truncated and cur.strip():
        lines.append(cur.rstrip())
    if truncated and lines:
        lines[-1] = fit_ellipsis(lines[-1], stack, max_w)
    return lines or [""]


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #
def format_age(age_hours) -> str:
    if age_hours is None:
        return "fresh"
    try:
        age_hours = float(age_hours)
    except (TypeError, ValueError):
        return "fresh"
    if age_hours < 1:
        return "<1h ago"
    if age_hours < 48:
        return f"{age_hours:.1f}h ago" if age_hours < 10 else f"{age_hours:.0f}h ago"
    return f"{age_hours / 24.0:.1f}d ago"


def compact_number(value) -> str:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return str(value)
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M".replace(".0M", "M")
    if value >= 1_000:
        return f"{value / 1_000:.1f}k".replace(".0k", "k")
    return f"{int(value)}"


def build_meta(item: dict) -> str:
    parts: list[str] = []
    source_name = item.get("source_name") or item.get("source") or ""
    if source_name:
        if int(item.get("source_count") or 1) > 1:
            source_name = f"{source_name} +{int(item['source_count']) - 1}"
        parts.append(str(source_name))
    parts.append(format_age(item.get("age_hours")))
    extra = item.get("extra") or {}
    if isinstance(extra.get("points"), (int, float)) and extra["points"] > 0:
        parts.append(f"{int(extra['points']):,} pts")
    if isinstance(extra.get("stars_period"), (int, float)) and extra["stars_period"] > 0:
        label = extra.get("stars_period_label") or "today"
        parts.append(f"+{compact_number(extra['stars_period'])} stars {label}")
    elif isinstance(extra.get("stars"), (int, float)) and extra["stars"] > 0:
        parts.append(f"{compact_number(extra['stars'])} stars")
    return " · ".join(parts)


def lerp_color(a, b, t: float):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def make_gradient(width: int, height: int, top, bottom) -> Image.Image:
    grad = Image.new("RGB", (1, height))
    px = grad.load()
    for y in range(height):
        t = y / max(1, height - 1)
        px[0, y] = lerp_color(top, bottom, t)
    return grad.resize((width, height), Image.Resampling.BILINEAR)


# --------------------------------------------------------------------------- #
# Card layout
# --------------------------------------------------------------------------- #
def resolve_timezone(name):
    try:
        from zoneinfo import ZoneInfo

        if name:
            return ZoneInfo(name)
    except Exception:
        pass
    return datetime.now().astimezone().tzinfo


def render_card(payload: dict, args, font_paths: list[str]) -> tuple[Image.Image, dict]:
    aspect = args.aspect
    theme_name = args.theme
    theme = THEMES[theme_name]
    base_w, base_h = SIZES[aspect]
    W, H = base_w * SS, base_h * SS
    margin = int(min(W, H) * 0.055)

    items_all = [it for it in (payload.get("items") or []) if isinstance(it, dict)]
    requested = args.top if args.top and args.top > 0 else DEFAULT_ROWS[aspect]
    rows_limit = MAX_ROWS[aspect]
    items = items_all[: min(requested, rows_limit)]
    if not items:
        raise RenderError("trends.json contains no items to render")
    omitted = max(0, min(requested, len(items_all)) - len(items))

    # --- background ---------------------------------------------------------
    img = make_gradient(W, H, theme["bg_top"], theme["bg_bottom"])
    draw = ImageDraw.Draw(img)

    # --- header fonts -------------------------------------------------------
    kicker_fs = max(20, int(min(W, H) * 0.021))
    kicker_stack = FontStack(font_paths, kicker_fs)
    title_text = args.title or "TREND RADAR"
    title_scale = 0.064 if aspect == "16:9" else 0.078
    title_fs = int(min(W, H) * title_scale)
    max_title_w = W - 2 * margin
    while True:
        title_stack = FontStack(font_paths, title_fs)
        if title_stack.width(title_text) <= max_title_w or title_fs <= 36:
            break
        title_fs -= 4
    subtitle_fs = max(20, int(min(W, H) * 0.025))
    subtitle_stack = FontStack(font_paths, subtitle_fs)

    # Header vertical layout
    k_asc, k_desc = kicker_stack.metrics()
    kicker_h = k_asc + k_desc
    kicker_top = margin
    kicker_baseline = kicker_top + k_asc

    t_asc, t_desc = title_stack.metrics()
    title_h = t_asc + t_desc
    title_top = kicker_top + int(kicker_h * 0.85) + int(margin * 0.28)
    title_baseline = title_top + t_asc

    generated_local = None
    try:
        utc = payload.get("generated_at_utc")
        tz = resolve_timezone(payload.get("timezone"))
        if utc:
            dt = datetime.strptime(utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            generated_local = dt.astimezone(tz)
        elif payload.get("generated_at"):
            generated_local = datetime.fromisoformat(str(payload["generated_at"]))
    except Exception:
        generated_local = None
    if generated_local is None:
        generated_local = datetime.now().astimezone()
    date_label = generated_local.strftime("%Y-%m-%d")
    stats = payload.get("stats") or {}
    sources_total = stats.get("sources_total")
    sources_ok = stats.get("sources_ok")

    s_asc, s_desc = subtitle_stack.metrics()
    subtitle_top = title_top + int(title_h * 0.94) + int(margin * 0.22)
    subtitle_baseline = subtitle_top + s_asc
    header_bottom = subtitle_top + s_asc + s_desc

    divider_y = header_bottom + int(margin * 0.42)
    draw.rectangle([margin, divider_y, W - margin, divider_y + max(2, SS)], fill=theme["divider"])

    # --- footer fonts -------------------------------------------------------
    footer_fs = max(16, int(min(W, H) * 0.018))
    footer_stack = FontStack(font_paths, footer_fs)
    f_asc, f_desc = footer_stack.metrics()
    footer_h = f_asc + f_desc
    footer_top = H - margin - footer_h
    footer_baseline = footer_top + f_asc
    footer_divider_y = footer_top - int(margin * 0.28)
    draw.rectangle(
        [margin, footer_divider_y, W - margin, footer_divider_y + max(2, SS)], fill=theme["divider"]
    )

    # --- list area geometry -------------------------------------------------
    list_top = divider_y + int(margin * 0.46)
    list_bottom = footer_divider_y - int(margin * 0.42)
    list_h = list_bottom - list_top
    row_gap = max(8, int(min(W, H) * 0.010))
    min_row_h = int(min(W, H) * (0.060 if aspect == "16:9" else 0.072))

    n = len(items)
    while n > 1:
        row_h = (list_h - row_gap * (n - 1)) / n
        if row_h >= min_row_h:
            break
        n -= 1
    if n < len(items):
        omitted += len(items) - n
        items = items[:n]
    row_h = (list_h - row_gap * (n - 1)) / n
    row_h_i = int(row_h)

    # Subtitle now reflects the actual number of rows drawn.
    default_subtitle_bits = [date_label, f"{generated_local.strftime('%H:%M')}", f"Top {len(items)}"]
    if sources_total:
        default_subtitle_bits.append(
            f"{sources_ok if sources_ok is not None else '?'}/{sources_total} sources ok"
        )
    subtitle_text = args.subtitle or " · ".join(default_subtitle_bits)

    # Shared row geometry
    card_x0, card_x1 = margin, W - margin
    card_pad_x = max(10, int(row_h_i * 0.16))
    card_pad_y = max(8, int(row_h_i * 0.10))
    badge_size = min(int(row_h_i * 0.56), int(W * 0.085))
    badge_x = card_x0 + card_pad_x
    gap_badge_text = max(8, int(row_h_i * 0.14))
    score_fs = max(18, int(row_h_i * 0.21))
    score_stack = FontStack(font_paths, score_fs)
    score_texts = []
    for idx, item in enumerate(items):
        try:
            s = f"{float(item.get('score')):.1f}"
        except (TypeError, ValueError):
            s = str(item.get("score", "—"))
        score_texts.append(s)
    score_w_max = max(score_stack.width(s) for s in score_texts) if score_texts else 0.0
    pill_pad_x = int(score_fs * 0.55)
    pill_w = int(score_w_max + 2 * pill_pad_x)
    pill_h = int(score_fs * 1.95)
    pill_h = min(pill_h, int(row_h_i * 0.62))
    pill_x1 = card_x1 - card_pad_x
    pill_x0 = pill_x1 - pill_w

    text_x = badge_x + badge_size + gap_badge_text
    text_max_w = max(50, pill_x0 - max(8, int(row_h_i * 0.10)) - text_x)
    available_text_h = row_h_i - 2 * card_pad_y

    # Choose one uniform title/meta font size that fits every row.
    min_title_fs = max(20, int(min(W, H) * 0.017))
    start_title_fs = min(int(row_h_i * 0.34), int(min(W, H) * 0.052))
    title_items = []
    for item in items:
        title_items.append(str(item.get("title") or item.get("url") or "(untitled)"))
    meta_texts = [build_meta(it) for it in items]

    chosen = None
    for fs in range(start_title_fs, min_title_fs - 1, -2):
        t_stack = FontStack(font_paths, fs)
        m_fs = max(16, int(fs * 0.56))
        m_stack = FontStack(font_paths, m_fs)
        line_step = int(fs * 1.20)
        meta_gap = max(4, int(fs * 0.24))
        meta_h = m_stack.height()
        wrapped = [wrap_text(t, t_stack, text_max_w, 2) for t in title_items]
        ok = True
        for lines in wrapped:
            block_h = len(lines) * line_step + meta_gap + meta_h
            if block_h > available_text_h:
                ok = False
                break
        if ok:
            chosen = (fs, t_stack, m_fs, m_stack, line_step, meta_gap, meta_h, wrapped)
            break
    if chosen is None:
        fs = min_title_fs
        t_stack = FontStack(font_paths, fs)
        m_fs = max(14, int(fs * 0.56))
        m_stack = FontStack(font_paths, m_fs)
        line_step = int(fs * 1.20)
        meta_gap = max(4, int(fs * 0.24))
        meta_h = m_stack.height()
        wrapped = [wrap_text(t, t_stack, text_max_w, 1) for t in title_items]
        chosen = (fs, t_stack, m_fs, m_stack, line_step, meta_gap, meta_h, wrapped)

    fs, title_stack, meta_fs, meta_stack, line_step, meta_gap, meta_h, wrapped = chosen
    t_asc, t_desc = title_stack.metrics()
    m_asc, m_desc = meta_stack.metrics()

    rank_fs = max(18, int(badge_size * 0.46))
    rank_stack = FontStack(font_paths, rank_fs)
    r_asc, r_desc = rank_stack.metrics()

    radius = min(int(row_h_i * 0.18), 26 * SS)

    # --- draw rows ----------------------------------------------------------
    for idx, (item, lines, meta_text, score_text) in enumerate(
        zip(items, wrapped, meta_texts, score_texts)
    ):
        row_y0 = int(list_top + idx * (row_h + row_gap))
        row_y1 = int(row_y0 + row_h)
        draw.rounded_rectangle(
            [card_x0, row_y0, card_x1, row_y1],
            radius=radius,
            fill=theme["card"],
            outline=theme["card_edge"],
            width=max(1, SS),
        )

        # rank badge
        bx0 = badge_x
        by0 = row_y0 + (row_h_i - badge_size) // 2
        bx1 = bx0 + badge_size
        by1 = by0 + badge_size
        is_top = idx < 3
        badge_fill = theme["accent"] if is_top else theme["badge_rest"]
        badge_text_fill = theme["badge_top_text"] if is_top else theme["badge_rest_text"]
        draw.rounded_rectangle(
            [bx0, by0, bx1, by1], radius=int(badge_size * 0.30), fill=badge_fill
        )
        rank_label = str(idx + 1)
        rank_w = rank_stack.width(rank_label)
        # getbbox() is relative to the ascender-top line; drawing uses baseline anchor "ls".
        try:
            bbox = rank_stack.primary.getbbox("8")
            glyph_mid = (bbox[1] + bbox[3]) / 2.0
        except Exception:
            glyph_mid = r_asc / 2.0
        draw_text(
            draw,
            (bx0 + bx1) / 2.0 - rank_w / 2.0,
            (by0 + by1) / 2.0 + r_asc - glyph_mid,
            rank_label,
            rank_stack,
            badge_text_fill,
        )

        # score pill
        px1 = pill_x1
        px0 = px1 - pill_w
        py1 = row_y0 + row_h_i // 2 + pill_h // 2
        py0 = py1 - pill_h
        pill_bg = theme["accent_soft"]
        draw.rounded_rectangle([px0, py0, px1, py1], radius=pill_h // 2, fill=pill_bg)
        sw = score_stack.width(score_text)
        s_asc, s_desc = score_stack.metrics()
        try:
            sbbox = score_stack.primary.getbbox("8")
            s_mid = (sbbox[1] + sbbox[3]) / 2.0
        except Exception:
            s_mid = s_asc / 2.0
        draw_text(
            draw,
            (px0 + px1) / 2.0 - sw / 2.0,
            (py0 + py1) / 2.0 + s_asc - s_mid,
            score_text,
            score_stack,
            theme["accent"],
        )

        # text block, vertically centered
        n_lines = len(lines)
        block_h = n_lines * line_step + meta_gap + meta_h
        block_top = row_y0 + max(card_pad_y, (row_h_i - block_h) // 2)
        for li, line in enumerate(lines):
            baseline = block_top + t_asc + li * line_step
            draw_text(draw, text_x, baseline, line, title_stack, theme["text"])
        meta_baseline = block_top + n_lines * line_step + meta_gap + m_asc
        draw_text(draw, text_x, meta_baseline, meta_stack.sanitize(meta_text), meta_stack, theme["muted"])

    # --- draw header texts --------------------------------------------------
    kicker_text = args.kicker if args.kicker is not None else "DAILY TREND BRIEF"
    kicker_clean = kicker_stack.sanitize(kicker_text)
    draw_text(draw, margin, kicker_baseline, kicker_clean, kicker_stack, theme["accent"])
    draw_text(draw, margin, title_baseline, title_stack.sanitize(title_text), title_stack, theme["text"])
    draw_text(draw, margin, subtitle_baseline, subtitle_stack.sanitize(subtitle_text), subtitle_stack, theme["muted"])

    # --- draw footer --------------------------------------------------------
    left_footer = f"Generated by trend-radar-skill · {date_label} {generated_local.strftime('%H:%M')}"
    right_footer = "github.com/liufeng233/trend-radar-skill"
    draw_text(draw, margin, footer_baseline, footer_stack.sanitize(left_footer), footer_stack, theme["footer"])
    rw = footer_stack.width(right_footer)
    lw = footer_stack.width(left_footer)
    if margin + lw + int(margin * 0.4) + rw <= W - margin:
        draw_text(draw, W - margin - rw, footer_baseline, right_footer, footer_stack, theme["footer"])

    # --- downscale ----------------------------------------------------------
    final = img.resize((base_w, base_h), Image.Resampling.LANCZOS)
    info = {
        "width": base_w,
        "height": base_h,
        "theme": theme_name,
        "aspect": aspect,
        "rows": len(items),
        "omitted": omitted,
        "title_font_px": round(fs / SS, 1),
        "meta_font_px": round(meta_fs / SS, 1),
        "font": font_paths[0],
        "font_stack": font_paths,
    }
    return final, info


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="render_card.py",
        description="Render trends.json into a high-contrast PNG summary card (9:16 or 16:9, dark or light).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python scripts/render_card.py out/trends.json -o out/trends_card.png\n"
            "  python scripts/render_card.py out/trends.json --theme light --aspect 16:9 --top 6\n"
            "  python scripts/render_card.py out/trends.json --title \"AI 日报 · 12/20\" --font /path/to/NotoSansCJK.ttc\n"
            "  python scripts/render_card.py --list-fonts\n"
        ),
    )
    p.add_argument("input", nargs="?", default="trends.json", help="Path to trends.json (default: trends.json)")
    p.add_argument("-o", "--output", default=None, help="Output PNG path (default: <input stem>_card.png)")
    p.add_argument("--theme", choices=["dark", "light"], default="dark", help="Color theme (default: dark)")
    p.add_argument("--aspect", choices=["9:16", "16:9"], default="9:16", help="Canvas aspect ratio (default: 9:16)")
    p.add_argument("--top", type=int, default=None, help="Number of items to show (default: 10 for 9:16, 8 for 16:9; max 12/9)")
    p.add_argument("--title", default=None, help="Card title (default: TREND RADAR)")
    p.add_argument("--subtitle", default=None, help="Subtitle override (default: date · time · Top N · sources)")
    p.add_argument("--kicker", default=None, help="Small accent line above the title (default: DAILY TREND BRIEF; '' hides it)")
    p.add_argument("--font", default=None, help="Explicit font file to use first (CJK-capable recommended)")
    p.add_argument("--list-fonts", action="store_true", help="List detected fonts and their CJK/Latin coverage, then exit")
    p.add_argument("--quiet", action="store_true", help="Suppress status output")
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.list_fonts:
        paths = collect_font_paths(args.font)
        if not paths:
            print("no candidate font files found")
            return 1
        for path in paths:
            try:
                f = _load_font(path, 32)
                name = " / ".join(str(x) for x in f.getname())
                cjk = "CJK✓" if _supports(f, CJK_SAMPLE) else "CJK✗"
                latin = "Latin✓" if _supports(f, LATIN_SAMPLE) else "Latin✗"
                print(f"{cjk:6} {latin:8} {name:35} {path}")
            except Exception as exc:
                print(f"unreadable: {path} ({exc})")
        return 0

    input_path = Path(args.input).expanduser()
    if not input_path.exists():
        raise SystemExit(f"[render_card] input not found: {input_path} (run fetch_trends.py first)")
    try:
        payload = json.loads(input_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"[render_card] invalid JSON in {input_path}: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise SystemExit(f"[render_card] {input_path} does not look like a trends.json (missing 'items' array)")

    try:
        font_paths, _primary = resolve_font_stack_paths(args.font)
        img, info = render_card(payload, args, font_paths)
    except RenderError as exc:
        raise SystemExit(f"[render_card] {exc}") from exc

    out_path = (
        Path(args.output).expanduser()
        if args.output
        else input_path.with_name(input_path.stem + "_card.png")
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG", optimize=True)

    if not args.quiet:
        omitted_note = f", {info['omitted']} omitted" if info["omitted"] else ""
        print(
            f"[render_card] wrote {out_path} — {info['width']}x{info['height']}, {info['theme']} theme, "
            f"{info['rows']} rows{omitted_note}, title {info['title_font_px']}px, "
            f"font: {Path(info['font']).name}"
        )
        if info["omitted"]:
            print(
                f"[render_card] note: {info['omitted']} item(s) did not fit on one card — "
                "split into two cards or raise --aspect to 16:9? (16:9 shows fewer rows; use 9:16 or a second card)"
            )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
