"""Real high-resolution product image fetcher & broadcast-grade showcase card renderer.

Guarantees:
1. ZERO tofu boxes (□□□): ALL Malayalam, English, digits, and ₹ text are shaped via HarfBuzz
   (captions.TextPainter using NotoSansMalayalam-Bold + NotoSans-Bold) and validated by
   quality_gate.assert_no_missing_glyphs() before drawing.
2. Real high-res product images (Pixabay -> Pexels -> Wikimedia Commons -> Bing Images fallback),
   strictly rejecting watermarks, tiny thumbnails, third-party channel thumbnails, and blank brand_clip.
3. Clean 16:9 / 9:16 safe-area showcase layout with product photo + India vs. Gulf/Qatar price
   comparison cards & spec highlights strictly clear of top header, corner avatar, and raised bottom ticker.
"""
import hashlib
import io
import json
import re
from pathlib import Path
from urllib.parse import quote

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFilter, ImageOps

import quality_gate as qg
from captions import TextPainter
from common import PipelineError, setting

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}
BLOCKED_IMAGE_DOMAINS = (
    "shutterstock", "gettyimages", "alamy", "istockphoto", "dreamstime", "123rf",
    "depositphotos", "vecteezy", "ytimg.com", "youtube.com", "nasaspaceflight",
    "labpadre", "everydayastronaut", "stock.adobe", "watermark", "clipart",
    "greetingsisland", "freepik", "pngtree", "canva.com", "pinterest",
)
HTTP_TIMEOUT = 10


def _sanitize_overlay_text(text: str) -> str:
    """Strip unsupported emojis and normalize math symbols so NotoSans/Malayalam never emit tofu □."""
    clean = " ".join(str(text or "").split()).strip()
    for src, dst in (("≈", "~"), ("→", "->"), ("←", "<-"), ("✓", "+"), ("✔", "+"), ("✗", "-"), ("✘", "-")):
        clean = clean.replace(src, dst)
    # Remove pictograph/emoji ranges so NotoSans never emits tofu □ for decorative emojis
    clean = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf]", "", clean)
    return " ".join(clean.split()).strip()


def draw_shaped_text(
    img: Image.Image,
    painter: TextPainter,
    text: str,
    x: float,
    y_baseline: float,
    font_size: int,
    color: tuple[int, int, int],
    *,
    max_width: int | None = None,
    min_size: int = 16,
    align: str = "left",
    label: str = "overlay text",
) -> float:
    """Draw HarfBuzz-shaped Malayalam+English+₹ text onto an RGB/RGBA Pillow image with zero tofu."""
    clean = _sanitize_overlay_text(text)
    if not clean:
        return 0.0
    qg.assert_no_missing_glyphs(clean, label=label)

    size = font_size
    while max_width and painter.width(clean, size) > max_width and size > min_size:
        size -= 2
    # If still wider than max_width at min_size, trim cleanly with ellipsis
    if max_width and painter.width(clean, size) > max_width:
        while len(clean) > 4 and painter.width(clean + "...", size) > max_width:
            clean = clean[:-1].rstrip()
        clean = clean + "..."

    w_px = painter.width(clean, size)
    if align == "center":
        x0 = x - w_px / 2.0
    elif align == "right":
        x0 = x - w_px
    else:
        x0 = x

    mask = Image.new("L", img.size, 0)
    painter.draw(mask, clean, x0, y_baseline, size)
    ink = Image.new("RGBA", img.size, (*color, 255))
    ink.putalpha(mask)
    if img.mode == "RGBA":
        img.alpha_composite(ink)
    else:
        blended = Image.alpha_composite(img.convert("RGBA"), ink).convert("RGB")
        img.paste(blended)
    return w_px


def draw_wrapped_text(
    img: Image.Image,
    painter: TextPainter,
    text: str,
    x: float,
    y_top: float,
    max_width: int,
    font_size: int,
    color: tuple[int, int, int],
    *,
    max_lines: int = 3,
    line_gap: int = 10,
    label: str = "card text",
) -> float:
    """Word-wrap and render HarfBuzz Malayalam+English text cleanly within max_width."""
    clean = _sanitize_overlay_text(text)
    if not clean:
        return y_top
    qg.assert_no_missing_glyphs(clean, label=label)
    words = clean.split()
    lines: list[str] = []
    cur = ""
    for word in words:
        cand = f"{cur} {word}".strip()
        if painter.width(cand, font_size) <= max_width or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = word
            if len(lines) >= max_lines - 1:
                break
    if cur:
        lines.append(cur)
    lines = lines[:max_lines]
    y = y_top
    step = int(font_size * 1.28) + line_gap
    for line in lines:
        draw_shaped_text(img, painter, line, x, y + font_size, font_size, color,
                         max_width=max_width, min_size=max(14, font_size - 6), label=label)
        y += step
    return y


def _download_valid_image(url: str, dest: Path, min_w: int = 500, min_h: int = 320) -> Path | None:
    if not url or any(bad in url.lower() for bad in BLOCKED_IMAGE_DOMAINS):
        return None
    try:
        resp = requests.get(url, headers=HEADERS, timeout=HTTP_TIMEOUT)
        if not resp.ok or len(resp.content) < 12_000:
            return None
        with Image.open(io.BytesIO(resp.content)) as im:
            rgb = im.convert("RGBA").convert("RGB") if im.mode in ("P", "LA", "RGBA") else im.convert("RGB")
            w, h = rgb.size
            if w < min_w or h < min_h:
                return None
            # Reject flat/solid-color error placeholders
            if float(np.array(rgb.resize((64, 64)), np.uint8).std()) < 10.0:
                return None
            dest.parent.mkdir(parents=True, exist_ok=True)
            rgb.save(dest, "JPEG", quality=92)
            return dest
    except Exception:
        return None


def _search_pixabay(query: str) -> list[str]:
    key = setting("PIXABAY_API_KEY", False)
    if not key:
        return []
    try:
        resp = requests.get(
            "https://pixabay.com/api/",
            params={"key": key, "q": query[:90], "image_type": "photo",
                    "orientation": "horizontal", "safesearch": "true", "per_page": 6},
            timeout=HTTP_TIMEOUT,
        )
        if not resp.ok:
            return []
        return [h.get("largeImageURL", "") for h in resp.json().get("hits", []) if h.get("largeImageURL")]
    except Exception:
        return []


def _search_pexels(query: str) -> list[str]:
    key = setting("PEXELS_API_KEY", False)
    if not key:
        return []
    try:
        resp = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": key},
            params={"query": query[:90], "orientation": "landscape", "per_page": 6},
            timeout=HTTP_TIMEOUT,
        )
        if not resp.ok:
            return []
        return [
            (p.get("src") or {}).get("large2x") or (p.get("src") or {}).get("large", "")
            for p in resp.json().get("photos", [])
        ]
    except Exception:
        return []


def _search_wikimedia(query: str) -> list[str]:
    try:
        resp = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            headers={"User-Agent": "TechNewTrendML-Newsroom/2.0 (technewtrendml@gmail.com)"},
            params={
                "action": "query", "generator": "search", "gsrnamespace": 6,
                "gsrsearch": f"{query[:80]} filetype:bitmap", "gsrlimit": 6,
                "prop": "imageinfo", "iiprop": "url|size|mime", "iiurlwidth": 1280, "format": "json",
            },
            timeout=HTTP_TIMEOUT,
        )
        if not resp.ok:
            return []
        pages = (resp.json().get("query") or {}).get("pages") or {}
        urls = []
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            mime = str(info.get("mime") or "")
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                continue
            url = info.get("thumburl") or info.get("url") or ""
            if url:
                urls.append(url)
        return urls
    except Exception:
        return []


def _search_bing_images(query: str) -> list[str]:
    try:
        url = f"https://www.bing.com/images/search?q={quote(query[:90] + ' official product photo')}&qft=+filterui:imagesize-large&form=IRFLTR"
        resp = requests.get(url, headers=HEADERS, timeout=HTTP_TIMEOUT)
        if not resp.ok:
            return []
        # Extract murl JSON entries embedded in Bing image tiles
        raw_urls = re.findall(r'"murl"\s*:\s*"(https?://[^"]+)"', resp.text.replace("&quot;", '"'))
        return raw_urls[:10]
    except Exception:
        return []


def fetch_product_images(queries: list[str], out_dir: Path, max_images: int = 4) -> list[Path]:
    """Fetch real high-resolution product images via Pixabay -> Pexels -> Wikimedia -> Bing waterfall."""
    out_dir.mkdir(parents=True, exist_ok=True)
    found: list[Path] = []
    seen_urls: set[str] = set()
    clean_queries = [q.strip() for q in (queries or []) if str(q).strip()] or [
        "iPhone 16 Pro smartphone product",
        "Apple MacBook Air laptop product",
        "modern flagship smartphone closeup",
    ]

    for q_idx, query in enumerate(clean_queries):
        if len(found) >= max_images:
            break
        digest = hashlib.sha1(query.lower().encode("utf-8")).hexdigest()[:10]
        cached = out_dir / f"prod_{q_idx}_{digest}.jpg"
        if cached.is_file() and cached.stat().st_size > 12_000:
            found.append(cached)
            continue

        # Prefer verified Wikimedia Commons + Pexels/Pixabay photos first; Bing as last fallback
        candidate_urls = (
            _search_wikimedia(query)
            + _search_pexels(query)
            + _search_pixabay(query)
            + _search_bing_images(query)
        )
        for url in candidate_urls:
            if url in seen_urls:
                continue
            seen_urls.add(url)
            saved = _download_valid_image(url, cached)
            if saved:
                print(f"  Product photo fetched for '{query[:45]}': {saved.name}")
                found.append(saved)
                break
    return found


def make_demo_product_image(out_path: Path, product_name: str = "iPhone 16 Pro & MacBook Air M3") -> Path:
    """Create a realistic crisp hardware product showcase render ONLY for offline sandbox --dry-run tests."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 1280, 820
    img = Image.new("RGB", (w, h), (14, 24, 48))
    draw = ImageDraw.Draw(img)
    # Studio radial backdrop lighting
    yy, xx = np.mgrid[0:h, 0:w]
    glow1 = np.exp(-(((xx - w * 0.35) / 360.0) ** 2 + ((yy - h * 0.45) / 280.0) ** 2))
    glow2 = np.exp(-(((xx - w * 0.72) / 380.0) ** 2 + ((yy - h * 0.55) / 300.0) ** 2))
    arr = np.zeros((h, w, 3), np.float32)
    arr[:, :, 0] = 12 + 34 * glow1 + 22 * glow2
    arr[:, :, 1] = 22 + 78 * glow1 + 44 * glow2
    arr[:, :, 2] = 44 + 128 * glow1 + 92 * glow2
    img = Image.fromarray(arr.clip(0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(img)

    # Stylized studio MacBook silhouette (right)
    draw.rounded_rectangle((490, 150, 1140, 585), radius=24, fill=(22, 30, 48), outline=(148, 163, 184), width=5)
    draw.rounded_rectangle((514, 174, 1116, 560), radius=14, fill=(10, 44, 86))
    for i in range(6):
        draw.rectangle((544, 220 + i * 52, 1086 - i * 35, 250 + i * 52), fill=(30 + i * 12, 95 + i * 16, 170 + i * 12))
    draw.rounded_rectangle((430, 585, 1200, 622), radius=14, fill=(180, 192, 210), outline=(226, 232, 240), width=2)

    # Stylized studio flagship Smartphone silhouette (left foreground)
    draw.rounded_rectangle((170, 175, 455, 675), radius=46, fill=(18, 24, 38), outline=(203, 213, 225), width=6)
    draw.rounded_rectangle((188, 194, 437, 656), radius=34, fill=(8, 60, 112))
    draw.rounded_rectangle((268, 208, 358, 230), radius=11, fill=(12, 18, 30))
    draw.ellipse((228, 310, 398, 480), fill=(32, 140, 215), outline=(125, 211, 252), width=4)
    draw.ellipse((268, 350, 358, 440), fill=(14, 78, 148))

    img.save(out_path, "JPEG", quality=92)
    return out_path


def build_showcase_slide(
    product_img_path: Path,
    card: dict,
    size: tuple[int, int],
    *,
    top_h: int,
    bottom_h: int,
    fmt: str = "wide",
    painter: TextPainter | None = None,
) -> Image.Image:
    """Build a broadcast-grade product showcase + India vs. Gulf/Qatar price/spec card strictly inside safe margins."""
    tp = painter or TextPainter()
    w, h = size
    # Clean deep-navy studio canvas (NO 'TECH NEW TREND ML' backdrop text that clips behind ticker!)
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    bg = np.zeros((h, w, 3), np.uint8)
    bg[:, :, 0] = (8 + 10 * (1.0 - yy)).astype(np.uint8)
    bg[:, :, 1] = (16 + 22 * (1.0 - yy)).astype(np.uint8)
    bg[:, :, 2] = (34 + 38 * (1.0 - yy)).astype(np.uint8)
    canvas = Image.fromarray(bg, "RGB")
    draw = ImageDraw.Draw(canvas)

    with Image.open(product_img_path) as raw_im:
        prod_rgb = raw_im.convert("RGB")

    product_title = _sanitize_overlay_text(card.get("product_name") or card.get("label") or "FEATURED TECH")
    badge = _sanitize_overlay_text(card.get("badge") or "VERIFIED REVIEW")
    india_price = _sanitize_overlay_text(card.get("india_price") or "")
    gulf_price = _sanitize_overlay_text(card.get("gulf_price") or "")
    verdict = _sanitize_overlay_text(card.get("verdict") or "")
    highlights = [_sanitize_overlay_text(x) for x in (card.get("highlights") or []) if _sanitize_overlay_text(x)][:4]

    safe_top = top_h + 18
    safe_bot = h - bottom_h - 18

    if fmt == "wide":
        # Safe area: left column x=48..372 reserved for lip-synced corner avatar + show badge;
        # Center-left x=396..1230: High-res Real Product Photo Card;
        # Right x=1254..1872: Crisp Price Comparison & Spec Highlights Card.
        p_box = (396, safe_top, 1230, safe_bot)
        c_box = (1254, safe_top, w - 48, safe_bot)

        # 1. Real Product Image Card (object-cover cleanly inside rounded border)
        pw, ph = p_box[2] - p_box[0], p_box[3] - p_box[1]
        fitted = ImageOps.fit(prod_rgb, (pw, ph), Image.Resampling.LANCZOS)
        # Subtle dark top & bottom gradient on photo for crisp caption readability
        f_arr = np.array(fitted, np.float32)
        top_grad = np.linspace(0.55, 1.0, 96, dtype=np.float32)[:, None, None]
        bot_grad = np.linspace(1.0, 0.35, 110, dtype=np.float32)[:, None, None]
        f_arr[:96] *= top_grad
        f_arr[-110:] *= bot_grad
        fitted = Image.fromarray(f_arr.clip(0, 255).astype(np.uint8))

        mask = Image.new("L", (pw, ph), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=24, fill=255)
        canvas.paste(fitted, (p_box[0], p_box[1]), mask)
        draw.rounded_rectangle(p_box, radius=24, outline=(56, 189, 248), width=3)

        # Product badge pill at top-left of photo + product name at bottom of photo
        badge_w = min(pw - 48, int(tp.width(badge, 22)) + 44)
        draw.rounded_rectangle((p_box[0] + 20, p_box[1] + 20, p_box[0] + 20 + badge_w, p_box[1] + 62),
                               radius=20, fill=(14, 116, 144))
        draw_shaped_text(canvas, tp, badge, p_box[0] + 42, p_box[1] + 49, 22, (255, 255, 255),
                         max_width=badge_w - 32, label="photo badge")
        draw_shaped_text(canvas, tp, product_title, p_box[0] + 24, p_box[3] - 28, 30, (248, 250, 252),
                         max_width=pw - 48, label="product title")

        # 2. Right-Hand Spec & India vs. Qatar Price Comparison Card
        draw.rounded_rectangle(c_box, radius=24, fill=(11, 22, 46), outline=(56, 189, 248), width=3)
        cx, cw = c_box[0] + 28, (c_box[2] - c_box[0]) - 56
        cy = c_box[1] + 26
        draw_shaped_text(canvas, tp, product_title, cx, cy + 32, 30, (254, 240, 138),
                         max_width=cw, label="card title")
        cy += 52
        draw.line([(cx, cy), (c_box[2] - 28, cy)], fill=(30, 58, 102), width=2)
        cy += 22

        # Dual Price Comparison Boxes (India ₹ vs Qatar/Gulf QAR)
        if india_price or gulf_price:
            if india_price and gulf_price:
                half = (cw - 16) // 2
                # India Price Box
                draw.rounded_rectangle((cx, cy, cx + half, cy + 114), radius=16,
                                       fill=(18, 38, 76), outline=(56, 189, 248), width=2)
                draw_shaped_text(canvas, tp, "INDIA PRICE", cx + 18, cy + 36, 19, (125, 211, 252),
                                 max_width=half - 30, label="india label")
                draw_shaped_text(canvas, tp, india_price, cx + 18, cy + 88, 30, (255, 255, 255),
                                 max_width=half - 30, label="india price")
                # Gulf / Qatar Price Box
                gx = cx + half + 16
                draw.rounded_rectangle((gx, cy, gx + half, cy + 114), radius=16,
                                       fill=(22, 54, 62), outline=(52, 211, 153), width=2)
                draw_shaped_text(canvas, tp, "QATAR / GULF", gx + 18, cy + 36, 19, (110, 231, 183),
                                 max_width=half - 30, label="gulf label")
                draw_shaped_text(canvas, tp, gulf_price, gx + 18, cy + 88, 30, (255, 255, 255),
                                 max_width=half - 30, label="gulf price")
            else:
                single = india_price or gulf_price
                lbl = "INDIA PRICE" if india_price else "QATAR / GULF PRICE"
                draw.rounded_rectangle((cx, cy, cx + cw, cy + 104), radius=16,
                                       fill=(18, 38, 76), outline=(56, 189, 248), width=2)
                draw_shaped_text(canvas, tp, lbl, cx + 22, cy + 34, 20, (125, 211, 252), max_width=cw - 40)
                draw_shaped_text(canvas, tp, single, cx + 22, cy + 84, 34, (254, 240, 138), max_width=cw - 40)
            cy += 136

        # Spec Highlights / Key Points
        draw_shaped_text(canvas, tp, "KEY HIGHLIGHTS", cx, cy + 22, 20, (125, 211, 252), max_width=cw)
        cy += 38
        for item in highlights:
            if cy > c_box[3] - 115:
                break
            draw.ellipse((cx + 2, cy + 10, cx + 14, cy + 22), fill=(56, 189, 248))
            cy = int(draw_wrapped_text(canvas, tp, item, cx + 26, cy, cw - 28, 22,
                                       (241, 245, 249), max_lines=2, line_gap=6, label="highlight")) + 10

        # Bottom Verdict Pill inside Card
        if verdict:
            vy0 = c_box[3] - 86
            draw.rounded_rectangle((cx, vy0, cx + cw, c_box[3] - 20), radius=16,
                                   fill=(14, 116, 144), outline=(125, 211, 252), width=2)
            draw_shaped_text(canvas, tp, verdict, cx + cw / 2, vy0 + 44, 23, (255, 255, 255),
                             max_width=cw - 28, align="center", label="verdict")
    else:
        # 9:16 Vertical Short Layout (strictly inside safe margins above y=1670 ticker!)
        p_box = (40, safe_top, w - 40, safe_top + 610)
        pw, ph = p_box[2] - p_box[0], p_box[3] - p_box[1]
        fitted = ImageOps.fit(prod_rgb, (pw, ph), Image.Resampling.LANCZOS)
        mask = Image.new("L", (pw, ph), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=26, fill=255)
        canvas.paste(fitted, (p_box[0], p_box[1]), mask)
        draw.rounded_rectangle(p_box, radius=26, outline=(56, 189, 248), width=4)

        # Middle Price & Highlights Card (y = safe_top + 632 .. safe_bot - 395, clear of corner avatar)
        c_box = (40, p_box[3] + 22, w - 40, safe_bot - 392)
        draw.rounded_rectangle(c_box, radius=24, fill=(11, 22, 46), outline=(56, 189, 248), width=3)
        cx, cw = c_box[0] + 28, (c_box[2] - c_box[0]) - 56
        cy = c_box[1] + 24
        draw_shaped_text(canvas, tp, product_title, cx, cy + 34, 32, (254, 240, 138), max_width=cw)
        cy += 52
        price_line = "  |  ".join(x for x in (
            f"India: {india_price}" if india_price else "",
            f"Qatar: {gulf_price}" if gulf_price else "",
        ) if x)
        if price_line:
            draw.rounded_rectangle((cx, cy, cx + cw, cy + 62), radius=14, fill=(18, 44, 82))
            draw_shaped_text(canvas, tp, price_line, cx + cw / 2, cy + 43, 28, (110, 231, 183),
                             max_width=cw - 24, align="center", label="short price")
            cy += 78
        for item in highlights[:3]:
            if cy > c_box[3] - 46:
                break
            draw.ellipse((cx + 2, cy + 10, cx + 14, cy + 22), fill=(56, 189, 248))
            cy = int(draw_wrapped_text(canvas, tp, item, cx + 28, cy, cw - 30, 24,
                                       (241, 245, 249), max_lines=2, line_gap=4, label="short highlight")) + 8

        # Verdict box right next to bottom-left corner avatar (x = 368 .. w - 40)
        if verdict:
            v_box = (368, safe_bot - 365, w - 40, safe_bot - 22)
            draw.rounded_rectangle(v_box, radius=24, fill=(12, 28, 56), outline=(56, 189, 248), width=3)
            draw_shaped_text(canvas, tp, badge, v_box[0] + 28, v_box[1] + 54, 24, (125, 211, 252),
                             max_width=(v_box[2] - v_box[0]) - 56)
            draw_wrapped_text(canvas, tp, verdict, v_box[0] + 28, v_box[1] + 92,
                              (v_box[2] - v_box[0]) - 56, 28, (255, 255, 255), max_lines=4, line_gap=10)

    return canvas


def validate_thumb_text(text: str, fallback: str = "വലിയ മാറ്റം!") -> str:
    """Enforce 2-4 high-impact bold words for YouTube thumbnails (never repeat full title; zero tofu)."""
    clean = _sanitize_overlay_text(text)
    words = clean.split()
    if len(words) > 4:
        clean = " ".join(words[:4])
    elif len(words) < 2:
        clean = fallback
    qg.assert_no_missing_glyphs(clean, label="thumbnail overlay text")
    return clean


def draw_stroked_text(
    img: Image.Image,
    painter: TextPainter,
    text: str,
    x: float,
    y_baseline: float,
    font_size: int,
    fill_rgb: tuple[int, int, int],
    *,
    stroke_px: int = 7,
    shadow_offset: tuple[int, int] = (5, 7),
    max_width: int | None = None,
    min_size: int = 38,
    label: str = "thumbnail text",
) -> tuple[int, float]:
    """Draw bold HarfBuzz Malayalam+English text with heavy dark stroke & drop shadow for max mobile CTR."""
    clean = _sanitize_overlay_text(text)
    if not clean:
        return font_size, 0.0
    qg.assert_no_missing_glyphs(clean, label=label)

    size = font_size
    while max_width and painter.width(clean, size) > max_width and size > min_size:
        size -= 3
    mask = Image.new("L", img.size, 0)
    painter.draw(mask, clean, x, y_baseline, size)

    # Heavy black outline stroke via MaxFilter dilation + soft drop shadow
    k = max(3, (stroke_px * 2) | 1)
    stroke_mask = mask.filter(ImageFilter.MaxFilter(k))
    shadow_mask = Image.new("L", img.size, 0)
    shadow_mask.paste(stroke_mask, shadow_offset)
    shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(4))

    base = img.convert("RGBA")
    shadow_layer = Image.new("RGBA", img.size, (0, 0, 0, 220))
    shadow_layer.putalpha(shadow_mask)
    base = Image.alpha_composite(base, shadow_layer)

    stroke_layer = Image.new("RGBA", img.size, (4, 8, 18, 255))
    stroke_layer.putalpha(stroke_mask)
    base = Image.alpha_composite(base, stroke_layer)

    fill_layer = Image.new("RGBA", img.size, (*fill_rgb, 255))
    fill_layer.putalpha(mask)
    base = Image.alpha_composite(base, fill_layer)

    if img.mode == "RGBA":
        img.paste(base)
    else:
        img.paste(base.convert("RGB"))
    return size, painter.width(clean, size)


def render_ctr_thumbnail(
    product_img_path: Path,
    thumb_text: str,
    badge: str,
    out_path: Path,
    *,
    accent_pill: str = "",
    painter: TextPainter | None = None,
) -> Path:
    """Render a 1280x720 avatar-free high-CTR YouTube thumbnail:
    - Strictly NO AI avatar / presenter cutout anywhere on the thumbnail
    - High-contrast dark studio backdrop + LARGE real news-relevant visual/product photo
    - Crisp red top-left badge (BREAKING / INDIA vs QATAR / LIVE)
    - 2-4 bold HarfBuzz Malayalam/English words (bright yellow #FFD700 + white, heavy dark stroke/shadow)
    - Bottom-right corner kept 100% clear for YouTube duration timestamp
    - Zero tofu/missing glyphs enforced via Quality Gate.
    """
    src_path = Path(product_img_path)
    if any(tok in src_path.name.lower() for tok in ("anchor_", "avatar", "presenter", "head.png")):
        raise PipelineError(
            f"Pre-publish quality gate failed: AI avatar/presenter image '{src_path.name}' is strictly forbidden on thumbnails"
        )
    tp = painter or TextPainter()
    w, h = 1280, 720
    clean_text = validate_thumb_text(thumb_text)
    clean_badge = _sanitize_overlay_text(badge or "BREAKING").upper()[:22]
    qg.assert_no_missing_glyphs(clean_badge, label="thumbnail badge")
    clean_accent = _sanitize_overlay_text(accent_pill)[:24] if accent_pill else ""
    if clean_accent:
        qg.assert_no_missing_glyphs(clean_accent, label="thumbnail accent")

    # 1. High-contrast dark radial backdrop
    yy, xx = np.mgrid[0:h, 0:w]
    glow_r = np.exp(-(((xx - w * 0.74) / 420.0) ** 2 + ((yy - h * 0.48) / 340.0) ** 2))
    glow_l = np.exp(-(((xx - w * 0.16) / 340.0) ** 2 + ((yy - h * 0.22) / 260.0) ** 2))
    arr = np.zeros((h, w, 3), np.float32)
    arr[:, :, 0] = 5 + 32 * glow_l + 18 * glow_r
    arr[:, :, 1] = 10 + 18 * glow_l + 68 * glow_r
    arr[:, :, 2] = 24 + 48 * glow_l + 128 * glow_r
    canvas = Image.fromarray(arr.clip(0, 255).astype(np.uint8))

    # 2. Large real product photo seamlessly blended into right/center (leaving bottom-right timestamp area clean dark!)
    with Image.open(product_img_path) as raw_im:
        prod = ImageOps.fit(raw_im.convert("RGB"), (820, 620), Image.Resampling.LANCZOS)
    # Feather left edge into dark backdrop and subtly darken bottom-right timestamp corner (x>1010, y>585)
    alpha = np.full((620, 820), 255.0, np.float32)
    alpha[:, :210] = np.linspace(0.0, 255.0, 210)[None, :]
    alpha[-125:, -290:] *= np.linspace(1.0, 0.25, 125)[:, None]
    alpha_mask = Image.fromarray(alpha.clip(0, 255).astype(np.uint8))
    canvas.paste(prod, (w - 820, 40), alpha_mask)

    # Extra subtle left-side dark scrim so bold yellow/white text has maximum contrast on mobile feeds
    scrim_arr = np.zeros((h, w, 4), np.uint8)
    fade_x = np.clip(1.0 - np.linspace(0.0, 1.0, 740), 0.0, 1.0) ** 1.3
    scrim_arr[:, :740, 0] = 4
    scrim_arr[:, :740, 1] = 9
    scrim_arr[:, :740, 2] = 22
    scrim_arr[:, :740, 3] = (fade_x * 225).astype(np.uint8)[None, :]
    canvas = Image.alpha_composite(canvas.convert("RGBA"), Image.fromarray(scrim_arr)).convert("RGB")
    draw = ImageDraw.Draw(canvas)

    # Top thin broadcast accent line
    draw.rectangle((0, 0, w, 6), fill=(220, 24, 42))

    # 3. Crisp Red Badge (top-left)
    badge_w = max(210, min(480, int(tp.width(clean_badge, 32)) + 64))
    draw.rounded_rectangle((46, 38, 46 + badge_w, 102), radius=14, fill=(214, 20, 38))
    draw_shaped_text(canvas, tp, clean_badge, 46 + badge_w / 2, 82, 32, (255, 255, 255),
                     max_width=badge_w - 32, align="center", label="thumbnail badge")

    # 4. Split 2-4 high-impact bold words into 2 balanced punchy lines (Line 1 Bright Yellow, Line 2 Crisp White)
    words = clean_text.split()
    if len(words) <= 2:
        lines = [words[0], words[1]] if len(words) == 2 else [clean_text]
    elif len(words) == 3:
        lines = [" ".join(words[:2]), words[2]] if len(words[0]) <= 4 else [words[0], " ".join(words[1:])]
    else:
        lines = [" ".join(words[:2]), " ".join(words[2:])]

    max_text_w = 640
    y_cursor = 260 if len(lines) == 2 else 340
    colors = [(255, 215, 0), (255, 255, 255)]  # Bright Yellow (#FFD700) + Crisp White
    for idx, line in enumerate(lines):
        used_sz, _ = draw_stroked_text(
            canvas, tp, line, 48, y_cursor, 104 if idx == 0 else 92,
            colors[idx % len(colors)], stroke_px=8, max_width=max_text_w, min_size=52,
            label=f"thumbnail line {idx + 1}",
        )
        y_cursor += int(used_sz * 1.24) + 18

    # Optional crisp sub-accent pill below bold text (kept strictly on left half, well clear of bottom-right!)
    if clean_accent:
        pill_y = min(538, y_cursor - 20)
        aw = min(560, int(tp.width(clean_accent, 28)) + 48)
        draw.rounded_rectangle((48, pill_y, 48 + aw, pill_y + 52), radius=12,
                               fill=(14, 116, 144), outline=(125, 211, 252), width=2)
        draw_shaped_text(canvas, tp, clean_accent, 48 + aw / 2, pill_y + 36, 28, (255, 255, 255),
                         max_width=aw - 24, align="center", label="thumbnail accent")

    # 5. @technewtrendml brand mark strictly at bottom-left (bottom-right corner 100% CLEAR for YouTube timestamp!)
    draw.rounded_rectangle((48, h - 78, 314, h - 28), radius=25,
                           fill=(8, 18, 38), outline=(56, 189, 248), width=2)
    draw_shaped_text(canvas, tp, "@technewtrendml", 181, h - 44, 24, (224, 242, 254),
                     max_width=240, align="center", label="thumbnail handle")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "JPEG", quality=92, optimize=True)
    return out_path
