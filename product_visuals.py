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
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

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
    "gsmarena", "gsm-arena", "gsmarena.com", "shutterstock", "getty", "gettyimages",
    "alamy", "istock", "istockphoto", "dreamstime", "123rf", "depositphotos",
    "vecteezy", "ytimg.com", "youtube.com", "nasaspaceflight", "labpadre",
    "everydayastronaut", "stock.adobe", "watermark", "clipart", "greetingsisland",
    "freepik", "pngtree", "canva.com", "pinterest", "instagram.com", "cdninstagram",
    "facebook.com", "fbcdn.net", "fbsbx.com",
)
# Official manufacturer & clean watermark-free press-render domains prioritized first (NO gsmarena!)
OFFICIAL_RENDER_DOMAINS = (
    "images.samsung.com", "samsung.com", "store.storeimages.cdn-apple.com", "apple.com",
    "store.google.com", "lh3.googleusercontent.com", "oneplus.com", "oasis.opstatics.com",
    "i02.appmifile.com", "mi.com", "xiaomi.com", "nothing.tech", "motorola.com",
    "sony.com", "dell.com", "asus.com", "lenovo.com", "hp.com", "spacex.com",
    "nasa.gov", "upload.wikimedia.org", "commons.wikimedia.org",
)
NON_PRODUCT_ART_RE = re.compile(
    r"\b(?:castle|fantasy|abstract|cartoon|illustration|drawing|sketch|clipart|vector|"
    r"wallpaper|collage|infographic|meme|mockup\s*template|hand\s*drawn|watercolor|"
    r"keyboard|keyboards|webpage|website|browser|popup|pop-up|screenshot|screenshots|"
    r"instagram|facebook|whatsapp\s*ui|login|signup|sign-up|notification|banner|flyer|poster|"
    r"gsmarena|\bgsm\b|watermark|stock\s*photo|"
    r"forest|autumn|woods|trees|mountain|ocean|beach|sunset|sunrise|flower|garden|"
    r"railway|railroad|surreal|conceptual|nature|landscape|wildlife|animal|meadow|waterfall)\b", re.I,
)
# Generic brand names that alone are NEVER sufficient for exact product matching when a specific model exists
GENERIC_BRAND_TOKENS = {
    "samsung", "apple", "google", "xiaomi", "redmi", "oneplus", "nothing", "sony",
    "dell", "asus", "lenovo", "hp", "motorola", "vivo", "oppo", "realme", "poco",
    "iqoo", "tata", "mahindra", "tesla", "byd", "canon", "nikon", "fujifilm", "dji",
    "spacex", "nasa", "amazon", "flipkart", "phone", "smartphone", "mobile", "laptop",
    "tablet", "watch", "earbuds", "headphones", "camera", "tv", "gadget", "pro", "max",
    "plus", "ultra", "air", "mini", "lite", "titanium", "desert", "black", "white",
    "blue", "silver", "gray", "grey", "gold", "green", "official", "product", "render",
    "photo", "image", "studio", "new", "best", "india", "qatar", "price", "review",
}
MIN_PRODUCT_W = 600
MIN_PRODUCT_H = 600
HTTP_TIMEOUT = 10

# Strict device-category classification & negative-keyword guardrails (never show a laptop for a phone segment!)
CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("phone", re.compile(
        r"\b(?:iphone|galaxy\s*s\d+|galaxy\s*z|galaxy\s*a\d+|pixel\s*\d|oneplus|xiaomi|redmi|"
        r"nothing\s+phone|iqoo|vivo|oppo|realme|poco|motorola|smartphone|smartphones|mobile\s*phone|"
        r"cellphone|handset|phone)\b|(?:ഐഫോൺ|സ്മാർട്ട്ഫോൺ|മൊബൈൽ|ഫോൺ)", re.I)),
    ("laptop", re.compile(
        r"\b(?:macbook|laptop|laptops|notebook|notebooks|thinkpad|zenbook|ideapad|vivobook|"
        r"chromebook|ultrabook|dell\s*xps|surface\s*laptop)\b|(?:ലാപ്ടോപ്പ്|മാക്ബുക്ക്)", re.I)),
    ("tablet", re.compile(r"\b(?:ipad|galaxy\s*tab|tablet|tablets)\b|(?:ഐപാഡ്|ടാബ്ലറ്റ്)", re.I)),
    ("audio", re.compile(
        r"\b(?:airpods|earbuds|earphones|headphones|wh-?1000|wf-?1000|tws|neckband|soundbar|speaker)\b|"
        r"(?:ഇയർബഡ്സ്|ഹെഡ്ഫോൺ)", re.I)),
    ("tv", re.compile(r"\b(?:smart\s*tv|oled\s*tv|qled|television|\btv\b)\b|(?:സ്മാർട്ട്\s*ടിവി|ടിവി)", re.I)),
    ("camera", re.compile(
        r"\b(?:mirrorless|dslr|zv-?e\d+|canon\s*eos|nikon|fujifilm|gopro|action\s*cam|drone|dji|camera|lens)\b|"
        r"(?:ക്യാമറ|ഡ്രോൺ)", re.I)),
    ("ev", re.compile(
        r"\b(?:electric\s*(?:car|vehicle|suv|scooter)|tesla|byd|tata\s*ev|mahindra\s*ev|"
        r"tyre\s*inflator|tire\s*inflator|dashcam|\bev\b)\b|(?:ഇവി|ഇലക്ട്രിക്\s*കാർ|ടയർ\s*ഇൻഫ്ലേറ്റർ)", re.I)),
    ("appliance", re.compile(
        r"\b(?:air\s*conditioner|split\s*ac|inverter\s*ac|washing\s*machine|refrigerator|fridge|microwave)\b|"
        r"(?:എസി|വാഷിംഗ്\s*മെഷീൻ|ഫ്രിഡ്ജ്)", re.I)),
    ("space", re.compile(
        r"\b(?:spacex|falcon\s*9|starship|rocket|vega-?c|ariane|nasa|isro|satellite|liftoff)\b|"
        r"(?:റോക്കറ്റ്|വിക്ഷേപണം|സാറ്റലൈറ്റ്|സ്റ്റാർഷിപ്പ്)", re.I)),
)

CATEGORY_NEGATIVE_RE: dict[str, re.Pattern] = {
    "phone": re.compile(
        r"\b(?:laptop|laptops|macbook|notebook|notebooks|chromebook|ultrabook|thinkpad|zenbook|"
        r"desktop|imac|monitor|monitors|workstation|keyboard|mousepad|tablet|ipad|television|smart\s*tv|"
        r"automobile|car\b|suv\b)\b", re.I),
    "laptop": re.compile(
        r"\b(?:smartphone|smartphones|iphone|cellphone|mobile\s*phone|handset|android\s*phone|"
        r"galaxy\s*s\d+|pixel\s*\d+|oneplus|tablet|ipad|smartwatch|earbuds|headphones|"
        r"television|smart\s*tv|car\b|automobile)\b", re.I),
    "tablet": re.compile(
        r"\b(?:laptop|macbook|notebook|desktop|monitor|smartphone|iphone|cellphone|car\b|television)\b", re.I),
    "audio": re.compile(
        r"\b(?:laptop|macbook|notebook|desktop|monitor|television|smart\s*tv|car\b|refrigerator)\b", re.I),
    "tv": re.compile(
        r"\b(?:laptop|macbook|notebook|smartphone|iphone|cellphone|earbuds|car\b)\b", re.I),
    "camera": re.compile(
        r"\b(?:laptop|macbook|notebook|desktop|monitor|television|car\b)\b", re.I),
    "ev": re.compile(
        r"\b(?:laptop|macbook|notebook|smartphone|iphone|desktop|monitor|keyboard|earbuds)\b", re.I),
    "appliance": re.compile(
        r"\b(?:laptop|macbook|smartphone|iphone|car\b|rocket)\b", re.I),
    "space": re.compile(
        r"\b(?:laptop|macbook|smartphone|iphone|baby|congrats|balloon|greeting|wedding|car\b)\b", re.I),
}

CATEGORY_POSITIVE_HINTS: dict[str, str] = {
    "phone": "smartphone",
    "laptop": "laptop",
    "tablet": "tablet",
    "audio": "headphones earbuds",
    "tv": "smart tv",
    "camera": "camera",
    "ev": "electric vehicle",
    "appliance": "home appliance",
    "space": "rocket launch",
}


def detect_device_category(text: str, explicit: str = "") -> str:
    """Detect exact device category (phone/laptop/tablet/audio/tv/camera/ev/appliance/space/general)."""
    norm_exp = (explicit or "").strip().lower()
    if norm_exp in ("phone", "smartphone", "mobile"):
        return "phone"
    if norm_exp in ("laptop", "notebook"):
        return "laptop"
    if norm_exp in CATEGORY_NEGATIVE_RE:
        return norm_exp
    blob = str(text or "")
    for cat, pat in CATEGORY_PATTERNS:
        if pat.search(blob):
            return cat
    return "general"


def extract_model_tokens(product_name: str) -> list[str]:
    """Extract specific model identifiers (e.g. 's24', 'iphone 16', 'macbook', 'm3', 'pixel 9')
    so we NEVER accept a generic brand-only match like bare 'Samsung' or 'Apple'.
    """
    raw = (product_name or "").lower()
    raw = re.sub(r"[^a-z0-9\s\-]", " ", raw)
    tokens: list[str] = []
    # Multi-word specific model signatures (e.g. 'iphone 16', 'pixel 9', 'oneplus 13', 'galaxy s24', 'macbook air')
    for m in re.finditer(
        r"\b(iphone\s*\d{1,2}|galaxy\s*[szafm]\d{1,2}|pixel\s*\d{1,2}|oneplus\s*\d{1,2}|"
        r"xiaomi\s*\d{1,2}|redmi\s*note\s*\d{1,2}|macbook\s*(?:air|pro)|ipad\s*(?:air|pro)|"
        r"airpods\s*\d|nothing\s*phone\s*\d|starship\s*flight\s*\d{1,2}|falcon\s*\d)\b", raw,
    ):
        sig = " ".join(m.group(1).split())
        if sig not in tokens:
            tokens.append(sig)
    # Alphanumeric model codes (s24, s25, m3, m4, a55, x200, zv-e10, wh-1000, a18, 16, 17)
    for tok in re.findall(r"[a-z0-9]+", raw):
        if tok in GENERIC_BRAND_TOKENS:
            continue
        if re.search(r"[a-z]", tok) and re.search(r"\d", tok):
            if tok not in tokens:
                tokens.append(tok)
        elif len(tok) >= 3 and tok not in tokens:
            tokens.append(tok)
    return tokens


def candidate_matches_category(url: str, meta_text: str, category: str) -> bool:
    """Reject any candidate image with watermarks, non-product art/UI, or a conflicting device category."""
    combined = f"{url or ''} {meta_text or ''}".replace("_", " ").replace("-", " ")
    low = combined.lower()
    if any(bad in low for bad in BLOCKED_IMAGE_DOMAINS):
        return False
    if NON_PRODUCT_ART_RE.search(combined):
        return False
    neg = CATEGORY_NEGATIVE_RE.get(category)
    if neg and neg.search(combined):
        return False
    return True


def candidate_matches_model(url: str, meta_text: str, product_name: str, category: str) -> bool:
    """Strictly require exact model-level match (never brand-only like bare 'Samsung' or 'Apple')."""
    if not candidate_matches_category(url, meta_text, category):
        return False
    model_tokens = extract_model_tokens(product_name)
    if not model_tokens:
        return True
    hay = re.sub(r"[^a-z0-9]+", " ", f"{url or ''} {meta_text or ''}".lower())
    hay_compact = hay.replace(" ", "")
    for tok in model_tokens:
        tok_norm = re.sub(r"[^a-z0-9]+", " ", tok).strip()
        tok_compact = tok_norm.replace(" ", "")
        if not tok_compact:
            continue
        if tok_compact in hay_compact or (tok_norm and re.search(rf"\b{re.escape(tok_norm)}\b", hay)):
            return True
    return False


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
    # If still wider than max_width at min_size, trim cleanly at a word boundary (never chop a word mid-letter!)
    if max_width and painter.width(clean, size) > max_width:
        words = clean.split()
        while len(words) > 1 and painter.width(" ".join(words) + "...", size) > max_width:
            words.pop()
        cand = " ".join(words)
        if painter.width(cand, size) <= max_width:
            clean = cand
        else:
            while len(cand) > 4 and painter.width(cand + "...", size) > max_width:
                cand = cand[:-1].rstrip()
            clean = cand + "..."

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


def _is_sharp_enough(rgb: Image.Image, min_edge_std: float = 5.5) -> bool:
    """Reject blurry/out-of-focus or heavily upscaled low-detail images via Laplacian edge energy."""
    gray = np.asarray(rgb.convert("L").resize((320, 320), Image.Resampling.BILINEAR), dtype=np.float32)
    lap = (
        gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:]
        - 4.0 * gray[1:-1, 1:-1]
    )
    return float(lap.std()) >= min_edge_std


def _has_meaningful_alpha(im: Image.Image) -> bool:
    """True when an RGBA/LA/P image carries genuine transparent background pixels (>= 2%)."""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        alpha = np.asarray(im.convert("RGBA"))[..., 3]
        trans_ratio = float((alpha < 235).mean())
        opaque_ratio = float((alpha > 20).mean())
        return trans_ratio >= 0.02 and opaque_ratio >= 0.12
    return False


def _extract_white_studio_cutout(im: Image.Image) -> Image.Image:
    """For official press renders on a pure-white studio backdrop, gently lift border-connected
    pure white (#F5F5F5+) to transparent RGBA with 1px smooth feathering so the hardware floats
    cleanly over our dark-gradient studio card. Leaves non-white lifestyle photos untouched.
    """
    rgba = im.convert("RGBA")
    if _has_meaningful_alpha(rgba):
        return rgba
    arr = np.asarray(rgba, dtype=np.uint8)
    h, w = arr.shape[:2]
    corners = [arr[2, 2, :3], arr[2, w - 3, :3], arr[h - 3, 2, :3], arr[h - 3, w - 3, :3]]
    if not all(int(c.min()) >= 242 and (int(c.max()) - int(c.min())) <= 10 for c in corners):
        return rgba

    # Fast border-connected flood fill over near-white low-chroma pixels
    rgb = arr[..., :3]
    is_white = (rgb.min(axis=2) >= 238) & ((rgb.max(axis=2) - rgb.min(axis=2)) <= 14)
    visited = np.zeros((h, w), dtype=bool)
    stack: list[tuple[int, int]] = []
    for x in range(w):
        if is_white[0, x]:
            visited[0, x] = True
            stack.append((0, x))
        if is_white[h - 1, x] and not visited[h - 1, x]:
            visited[h - 1, x] = True
            stack.append((h - 1, x))
    for y in range(h):
        if is_white[y, 0] and not visited[y, 0]:
            visited[y, 0] = True
            stack.append((y, 0))
        if is_white[y, w - 1] and not visited[y, w - 1]:
            visited[y, w - 1] = True
            stack.append((y, w - 1))

    # Downsample mask to max 600px side for fast flood fill, then upscale alpha mask smoothly
    scale = min(1.0, 480.0 / max(w, h))
    if scale < 1.0:
        sw, sh = max(32, int(w * scale)), max(32, int(h * scale))
        small_rgb = np.asarray(rgba.convert("RGB").resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.uint8)
        small_white = (small_rgb.min(axis=2) >= 238) & ((small_rgb.max(axis=2) - small_rgb.min(axis=2)) <= 14)
        vis = np.zeros((sh, sw), dtype=bool)
        q: list[tuple[int, int]] = []
        for x in range(sw):
            for y in (0, sh - 1):
                if small_white[y, x] and not vis[y, x]:
                    vis[y, x] = True
                    q.append((y, x))
        for y in range(sh):
            for x in (0, sw - 1):
                if small_white[y, x] and not vis[y, x]:
                    vis[y, x] = True
                    q.append((y, x))
        while q:
            cy, cx = q.pop()
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < sh and 0 <= nx < sw and not vis[ny, nx] and small_white[ny, nx]:
                    vis[ny, nx] = True
                    q.append((ny, nx))
        fg_ratio = 1.0 - float(vis.mean())
        if not (0.12 <= fg_ratio <= 0.90):
            return rgba
        mask_small = Image.fromarray((~vis).astype(np.uint8) * 255)
        alpha_img = mask_small.resize((w, h), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(1.2))
        out = rgba.copy()
        out.putalpha(alpha_img)
        return out

    while stack:
        cy, cx = stack.pop()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not visited[ny, nx] and is_white[ny, nx]:
                visited[ny, nx] = True
                stack.append((ny, nx))
    fg_ratio = 1.0 - float(visited.mean())
    if not (0.12 <= fg_ratio <= 0.90):
        return rgba
    alpha_img = Image.fromarray((~visited).astype(np.uint8) * 255).filter(ImageFilter.GaussianBlur(1.0))
    out = rgba.copy()
    out.putalpha(alpha_img)
    return out


def _is_white_webpage_or_ui(rgb: Image.Image) -> bool:
    """Reject white webpage screenshots, popup UIs, and social-media cards masquerading as product photos."""
    small = np.asarray(rgb.resize((240, 160), Image.Resampling.BILINEAR), dtype=np.uint8)
    # Webpage screenshots have huge flat bright-white areas (>72%) AND horizontal header/bar seams at the top
    bright_flat = (small.min(axis=2) >= 236) & ((small.max(axis=2) - small.min(axis=2)) <= 10)
    white_ratio = float(bright_flat.mean())
    if white_ratio < 0.72:
        return False
    # Check if top strip has a dark/gray browser toolbar or flat horizontal divider line across >65% of width
    top_luma = small[:24].mean(axis=2)
    row_diffs = np.abs(np.diff(top_luma, axis=0)).mean(axis=1)
    has_chrome_bar = bool(float(row_diffs.max()) > 18.0 and float((top_luma.std(axis=1) < 22.0).mean()) > 0.5)
    # Also reject if image is >86% blank white with tiny scattered text-line rows (typical webpage/table)
    non_white_rows = float(((~bright_flat).mean(axis=1) > 0.04).mean())
    return has_chrome_bar or (white_ratio > 0.86 and non_white_rows > 0.55)


def _has_corner_watermark(rgb: Image.Image) -> bool:
    """Detect crisp bottom-right news-site / GSMArena-style corner logo stamps over otherwise uniform edges."""
    small = np.asarray(rgb.convert("L").resize((320, 200), Image.Resampling.BILINEAR), dtype=np.float32)
    # Compare bottom-right corner strip (y: 84%-99%, x: 64%-99%) against bottom-left corner strip
    br = small[168:198, 204:316]
    bl = small[168:198, 4:116]
    # Horizontal edge energy captures crisp text/logo letters stamped only in the bottom-right corner
    br_edge = float(np.abs(np.diff(br, axis=1)).mean())
    bl_edge = float(np.abs(np.diff(bl, axis=1)).mean())
    # If bottom-left is clean/quiet studio backdrop (< 2.0 edge energy) while bottom-right has dense high-contrast
    # lettering (> 14.0 edge energy and > 6x sharper than bottom-left), reject as a corner watermark!
    if bl_edge < 2.2 and br_edge > 14.0 and br_edge > bl_edge * 6.5:
        return True
    return False


def _enhance_dark_hardware(rgba: Image.Image) -> Image.Image:
    """Apply a subtle studio brightness/contrast boost on dim dark-hardware photos so matte black /
    titanium devices pop crisply against dark-gradient cards without blowing out highlights.
    """
    arr = np.asarray(rgba, dtype=np.uint8)
    alpha = arr[..., 3]
    fg_mask = alpha > 40
    if not bool(fg_mask.any()):
        return rgba
    rgb = arr[..., :3]
    luma = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    fg_luma = float(luma[fg_mask].mean())
    if fg_luma >= 105.0:
        return rgba
    rgb_img = rgba.convert("RGB")
    boost = 1.18 if fg_luma < 72.0 else 1.11
    rgb_img = ImageEnhance.Brightness(rgb_img).enhance(boost)
    rgb_img = ImageEnhance.Contrast(rgb_img).enhance(1.10)
    rgb_img = ImageEnhance.Sharpness(rgb_img).enhance(1.08)
    out = rgb_img.convert("RGBA")
    out.putalpha(rgba.getchannel("A"))
    return out


def _download_valid_image(
    url: str,
    dest: Path,
    min_w: int = MIN_PRODUCT_W,
    min_h: int = MIN_PRODUCT_H,
) -> Path | None:
    """Download and validate a studio-grade product image (>= 600x600, sharp, watermark-free,
    not a white webpage/UI screenshot, and no bottom-right logo stamp).
    Preserves PNG alpha transparency whenever the source image is a transparent render.
    """
    if not url or any(bad in url.lower() for bad in BLOCKED_IMAGE_DOMAINS):
        return None
    try:
        req_headers = (
            {"User-Agent": "TechNewTrendML-Newsroom/2.0 (technewtrendml@gmail.com)"}
            if "wikimedia.org" in url.lower() else HEADERS
        )
        resp = requests.get(url, headers=req_headers, timeout=HTTP_TIMEOUT)
        if not resp.ok or len(resp.content) < 15_000:
            return None
        with Image.open(io.BytesIO(resp.content)) as raw:
            im = ImageOps.exif_transpose(raw)
            w, h = im.size
            if w < min_w or h < min_h:
                return None
            # Reject extreme banner strips
            ratio = w / max(1, h)
            if not (0.35 <= ratio <= 2.85):
                return None
            has_alpha = _has_meaningful_alpha(im)
            if has_alpha:
                rgba = im.convert("RGBA")
                chk = Image.new("RGBA", rgba.size, (12, 22, 42, 255))
                chk_rgb = Image.alpha_composite(chk, rgba).convert("RGB")
                if float(np.array(chk_rgb.resize((64, 64)), np.uint8).std()) < 10.0:
                    return None
                if not _is_sharp_enough(chk_rgb, min_edge_std=4.5):
                    return None
                png_dest = dest.with_suffix(".png")
                png_dest.parent.mkdir(parents=True, exist_ok=True)
                rgba.save(png_dest, "PNG", optimize=True)
                return png_dest
            rgb = im.convert("RGB")
            if float(np.array(rgb.resize((64, 64)), np.uint8).std()) < 10.0:
                return None
            if not _is_sharp_enough(rgb):
                return None
            if _is_white_webpage_or_ui(rgb) or _has_corner_watermark(rgb):
                return None
            dest.parent.mkdir(parents=True, exist_ok=True)
            rgb.save(dest, "JPEG", quality=93)
            return dest
    except Exception:
        return None


def _search_pixabay(query: str) -> list[tuple[str, str]]:
    key = setting("PIXABAY_API_KEY", False)
    if not key:
        return []
    try:
        resp = requests.get(
            "https://pixabay.com/api/",
            params={"key": key, "q": query[:90], "image_type": "photo",
                    "orientation": "horizontal", "safesearch": "true", "per_page": 8},
            timeout=HTTP_TIMEOUT,
        )
        if not resp.ok:
            return []
        return [
            (h.get("largeImageURL", ""), str(h.get("tags") or ""))
            for h in resp.json().get("hits", []) if h.get("largeImageURL")
        ]
    except Exception:
        return []


def _search_pexels(query: str) -> list[tuple[str, str]]:
    key = setting("PEXELS_API_KEY", False)
    if not key:
        return []
    try:
        resp = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": key},
            params={"query": query[:90], "orientation": "landscape", "per_page": 8},
            timeout=HTTP_TIMEOUT,
        )
        if not resp.ok:
            return []
        out = []
        for p in resp.json().get("photos", []):
            url = (p.get("src") or {}).get("large2x") or (p.get("src") or {}).get("large", "")
            if url:
                out.append((url, f"{p.get('alt') or ''} {p.get('url') or ''}"))
        return out
    except Exception:
        return []


def _search_wikimedia(query: str) -> list[tuple[str, str]]:
    try:
        resp = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            headers={"User-Agent": "TechNewTrendML-Newsroom/2.0 (technewtrendml@gmail.com)"},
            params={
                "action": "query", "generator": "search", "gsrnamespace": 6,
                "gsrsearch": f"{query[:80]} filetype:bitmap", "gsrlimit": 8,
                "prop": "imageinfo", "iiprop": "url|size|mime", "iiurlwidth": 1280, "format": "json",
            },
            timeout=HTTP_TIMEOUT,
        )
        if not resp.ok:
            return []
        pages = (resp.json().get("query") or {}).get("pages") or {}
        out = []
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            mime = str(info.get("mime") or "")
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                continue
            url = info.get("thumburl") or info.get("url") or ""
            if url:
                out.append((url, str(page.get("title") or "")))
        return out
    except Exception:
        return []


def _search_bing_images(query: str, suffix: str = "official render") -> list[tuple[str, str]]:
    try:
        q = f"{query[:70]} {suffix}".strip()
        url = (
            f"https://www.bing.com/images/search?q={quote(q)}"
            "&qft=+filterui:imagesize-large&form=IRFLTR"
        )
        resp = requests.get(url, headers=HEADERS, timeout=HTTP_TIMEOUT)
        if not resp.ok:
            return []
        text = resp.text.replace("&quot;", '"')
        # Pair murl + title ("t") from each Bing image tile JSON so negative category filters inspect alt/title too
        pairs = re.findall(r'"murl"\s*:\s*"(https?://[^"]+)"[^\}]{0,400}"t"\s*:\s*"([^"]*)"', text)
        if not pairs:
            pairs = [(u, t) for t, u in re.findall(r'"t"\s*:\s*"([^"]*)"[^\}]{0,400}"murl"\s*:\s*"(https?://[^"]+)"', text)]
        if pairs:
            return pairs[:14]
        raw_urls = re.findall(r'"murl"\s*:\s*"(https?://[^"]+)"', text)
        return [(u, "") for u in raw_urls[:12]]
    except Exception:
        return []


def _score_candidate(url: str, meta: str, query: str) -> int:
    """Rank official high-res product renders & transparent PNGs above generic lifestyle stock photos."""
    low_u = (url or "").lower()
    low_m = f"{low_u} {(meta or '').lower()}"
    score = 0
    if any(dom in low_u for dom in OFFICIAL_RENDER_DOMAINS):
        score += 60
    if low_u.split("?", 1)[0].endswith(".png"):
        score += 30
    if re.search(r"\b(?:official|render|studio|transparent|press|product|front|back|titanium|color)\b", low_m):
        score += 20
    q_tokens = [t for t in re.findall(r"[a-z0-9]{2,}", (query or "").lower())
                if t not in ("smartphone", "laptop", "product", "official", "render", "studio", "photo")]
    if q_tokens:
        hits = sum(1 for tok in q_tokens if tok in low_m)
        score += hits * 14
    return score


def _fetch_single_query(
    query: str,
    dest: Path,
    category: str,
    seen_urls: set[str],
    *,
    product_name: str = "",
) -> Path | None:
    """Fetch ONE studio-grade image strictly matching `category` AND exact `product_name` model tokens
    (never accepting brand-only generic photos, stock UI/webpages, or watermarked sites).
    """
    hint = CATEGORY_POSITIVE_HINTS.get(category, "")
    clean_base = query.strip()
    search_q = clean_base if (not hint or hint.split()[0] in clean_base.lower()) else f"{clean_base} {hint}"
    model_target = (product_name or clean_base).strip()
    has_specific_model = bool(extract_model_tokens(model_target))

    # Priority 1: Official product renders / transparent PNGs + Wikimedia Commons
    primary = (
        _search_bing_images(clean_base, "official render png")
        + _search_bing_images(clean_base, "official product photo")
        + _search_wikimedia(search_q)
    )
    ranked_primary = sorted(primary, key=lambda item: _score_candidate(item[0], item[1], model_target), reverse=True)
    for url, meta in ranked_primary:
        if url in seen_urls:
            continue
        if not candidate_matches_model(url, meta, model_target, category):
            continue
        seen_urls.add(url)
        saved = _download_valid_image(url, dest)
        if saved:
            return saved

    # Priority 2: Stock photography fallback ONLY when no specific hardware model is required
    # (never let generic Pixabay/Pexels photos impersonate a specific model like S24 Ultra or iPhone 16 Pro!)
    if not has_specific_model:
        fallback = _search_pexels(search_q) + _search_pixabay(search_q)
        for url, meta in fallback:
            if url in seen_urls:
                continue
            if not candidate_matches_model(url, meta, model_target, category):
                continue
            seen_urls.add(url)
            saved = _download_valid_image(url, dest)
            if saved:
                return saved
    return None


def fetch_image_for_segment(
    product_name: str,
    image_query: str,
    tts_text: str,
    out_dir: Path,
    seg_idx: int,
    *,
    explicit_category: str = "",
    seen_urls: set[str] | None = None,
) -> tuple[Path | None, str]:
    """Strictly bind ONE category-verified photo to ONE spoken segment (returns (None, cat) if no exact match)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    # Prioritize product_name + image_query for category detection before broader tts_text
    primary_text = f"{product_name or ''} {image_query or ''}".strip()
    category = detect_device_category(primary_text, explicit=explicit_category)
    if category == "general":
        category = detect_device_category(tts_text, explicit=explicit_category)

    used_urls = seen_urls if seen_urls is not None else set()
    # Try exact product query first, then product_name alone (never borrow another segment's product!)
    attempts = [q.strip() for q in (image_query, product_name) if str(q or "").strip()]
    # Strip conflicting device words from the query itself (e.g. if a phone segment accidentally says "desk laptop")
    neg = CATEGORY_NEGATIVE_RE.get(category)
    clean_attempts: list[str] = []
    for q in attempts:
        cleaned_q = neg.sub(" ", q) if neg else q
        cleaned_q = " ".join(cleaned_q.split()).strip()
        if cleaned_q and cleaned_q not in clean_attempts:
            clean_attempts.append(cleaned_q)

    for q in clean_attempts:
        digest = hashlib.sha1(f"v4:{category}:{product_name.lower()}:{q.lower()}".encode("utf-8")).hexdigest()[:10]
        for ext in (".png", ".jpg"):
            cached = out_dir / f"seg_{seg_idx}_{category}_{digest}{ext}"
            if cached.is_file() and cached.stat().st_size > 15_000:
                return cached, category
        target = out_dir / f"seg_{seg_idx}_{category}_{digest}.jpg"
        saved = _fetch_single_query(q, target, category, used_urls, product_name=product_name or q)
        if saved:
            print(f"  Segment {seg_idx} [{category}] studio render matched for '{q[:45]}': {saved.name}")
            return saved, category
    print(f"  Segment {seg_idx} [{category}] no exact verified photo — using clean branded spec card (zero mismatch)")
    return None, category


def fetch_product_images(queries: list[str], out_dir: Path, max_images: int = 4,
                         category: str = "") -> list[Path]:
    """Fetch studio-grade high-resolution product images with strict model, category & watermark filtering."""
    out_dir.mkdir(parents=True, exist_ok=True)
    found: list[Path] = []
    seen_urls: set[str] = set()
    clean_queries = [q.strip() for q in (queries or []) if str(q).strip()] or [
        "iPhone 16 Pro smartphone product",
        "Apple MacBook Air M3 laptop product",
        "Samsung Galaxy S24 Ultra smartphone product",
    ]

    for q_idx, query in enumerate(clean_queries):
        if len(found) >= max_images:
            break
        cat = detect_device_category(query, explicit=category)
        digest = hashlib.sha1(f"v4:{cat}:{query.lower()}".encode("utf-8")).hexdigest()[:10]
        hit = None
        for ext in (".png", ".jpg"):
            cand = out_dir / f"prod_{q_idx}_{cat}_{digest}{ext}"
            if cand.is_file() and cand.stat().st_size > 15_000:
                hit = cand
                break
        if hit is not None:
            found.append(hit)
            continue
        target = out_dir / f"prod_{q_idx}_{cat}_{digest}.jpg"
        saved = _fetch_single_query(query, target, cat, seen_urls, product_name=query)
        if saved:
            print(f"  Product studio render [{cat}] fetched for '{query[:45]}': {saved.name}")
            found.append(saved)
    return found


def compose_studio_product_card(
    product_img: Image.Image | Path,
    card_size: tuple[int, int],
    *,
    pad_ratio: float = 0.11,
    top_reserve: int = 0,
    bottom_reserve: int = 0,
    corner_radius: int = 24,
    accent_rgb: tuple[int, int, int] = (56, 189, 248),
    transparent_bg: bool = False,
) -> Image.Image:
    """Place a product image on a studio-grade dark-gradient card with NEVER-cropped `contain`
    framing (10-12% breathing-room padding), soft ambient radial glow, and realistic drop shadow.
    Set `transparent_bg=True` to float the device + shadow + ambient halo directly on another backdrop.
    """
    cw, ch = card_size
    if isinstance(product_img, (str, Path)):
        with Image.open(product_img) as raw:
            src = ImageOps.exif_transpose(raw).convert("RGBA")
    else:
        src = product_img.convert("RGBA")

    # Lift pure-white official studio press backgrounds into clean transparent cutouts
    cutout = _extract_white_studio_cutout(src)
    is_cutout = _has_meaningful_alpha(cutout)
    if is_cutout:
        # Trim empty transparent margin around the hardware before applying exact 11% breathing room
        bbox = cutout.getchannel("A").point(lambda v: 255 if v > 16 else 0).getbbox()
        if bbox:
            cutout = cutout.crop(bbox)
    # Gentle studio brightness/contrast lift for dark matte/titanium hardware
    cutout = _enhance_dark_hardware(cutout)

    # 1. Dark-gradient studio backdrop + centered soft ambient spotlight glow + floor sheen
    if transparent_bg:
        card = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    else:
        yy, xx = np.mgrid[0:ch, 0:cw].astype(np.float32)
        yn = yy / max(1.0, float(ch - 1))
        cy_focus = (top_reserve + (ch - top_reserve - bottom_reserve) * 0.48)
        rad_glow = np.exp(-(((xx - cw * 0.50) / (cw * 0.38)) ** 2 + ((yy - cy_focus) / (ch * 0.36)) ** 2))
        floor_glow = np.exp(-(((xx - cw * 0.50) / (cw * 0.42)) ** 2 + ((yy - (ch - bottom_reserve - ch * 0.10)) / (ch * 0.08)) ** 2))

        bg = np.zeros((ch, cw, 3), dtype=np.float32)
        bg[:, :, 0] = 6.0 + 10.0 * (1.0 - yn) + accent_rgb[0] * (0.20 * rad_glow + 0.09 * floor_glow)
        bg[:, :, 1] = 11.0 + 16.0 * (1.0 - yn) + accent_rgb[1] * (0.22 * rad_glow + 0.10 * floor_glow)
        bg[:, :, 2] = 24.0 + 28.0 * (1.0 - yn) + accent_rgb[2] * (0.28 * rad_glow + 0.12 * floor_glow)
        card = Image.fromarray(bg.clip(0, 255).astype(np.uint8)).convert("RGBA")

    # 2. Aspect-ratio-preserving `contain` framing with 10-12% breathing-room padding (ZERO cropping!)
    pad_x = max(18, int(round(cw * pad_ratio)))
    avail_h = max(60, ch - top_reserve - bottom_reserve)
    pad_y = max(18, int(round(avail_h * pad_ratio)))
    inner_w = max(40, cw - 2 * pad_x)
    inner_h = max(40, avail_h - 2 * pad_y)

    fitted = ImageOps.contain(cutout, (inner_w, inner_h), Image.Resampling.LANCZOS)
    fw, fh = fitted.size
    ox = (cw - fw) // 2
    oy = top_reserve + pad_y + (inner_h - fh) // 2

    # 3. Soft ambient back-glow + realistic drop shadow beneath the device
    if is_cutout:
        alpha_chan = fitted.getchannel("A")
        # Soft ambient halo behind device
        halo = Image.new("L", (cw, ch), 0)
        halo.paste(alpha_chan, (ox, oy))
        halo = halo.filter(ImageFilter.GaussianBlur(34)).point(lambda v: int(v * 0.38))
        halo_layer = Image.new("RGBA", (cw, ch), (*accent_rgb, 255))
        halo_layer.putalpha(halo)
        card = Image.alpha_composite(card, halo_layer)

        # Grounded drop shadow
        shadow = Image.new("L", (cw, ch), 0)
        shadow.paste(alpha_chan, (ox, oy + max(10, int(fh * 0.035))))
        shadow = shadow.filter(ImageFilter.GaussianBlur(22)).point(lambda v: int(v * 0.72))
        shadow_layer = Image.new("RGBA", (cw, ch), (2, 5, 14, 255))
        shadow_layer.putalpha(shadow)
        card = Image.alpha_composite(card, shadow_layer)

        card.alpha_composite(fitted, (ox, oy))
    else:
        # Opaque studio photograph: float inside a crisp rounded frame with drop shadow & subtle rim
        r = min(20, max(10, min(fw, fh) // 22))
        photo_mask = Image.new("L", (fw, fh), 0)
        ImageDraw.Draw(photo_mask).rounded_rectangle((0, 0, fw - 1, fh - 1), radius=r, fill=255)

        halo = Image.new("L", (cw, ch), 0)
        halo.paste(photo_mask, (ox, oy))
        halo = halo.filter(ImageFilter.GaussianBlur(30)).point(lambda v: int(v * 0.30))
        halo_layer = Image.new("RGBA", (cw, ch), (*accent_rgb, 255))
        halo_layer.putalpha(halo)
        card = Image.alpha_composite(card, halo_layer)

        shadow = Image.new("L", (cw, ch), 0)
        shadow.paste(photo_mask, (ox, oy + 14))
        shadow = shadow.filter(ImageFilter.GaussianBlur(20)).point(lambda v: int(v * 0.75))
        shadow_layer = Image.new("RGBA", (cw, ch), (2, 5, 14, 255))
        shadow_layer.putalpha(shadow)
        card = Image.alpha_composite(card, shadow_layer)

        framed = fitted.copy()
        framed.putalpha(photo_mask)
        card.alpha_composite(framed, (ox, oy))
        # Subtle specular hairline border around floating studio photo
        rim = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        ImageDraw.Draw(rim).rounded_rectangle((ox, oy, ox + fw - 1, oy + fh - 1), radius=r,
                                              outline=(226, 232, 240, 72), width=2)
        card = Image.alpha_composite(card, rim)

    if corner_radius > 0 and not transparent_bg:
        card_mask = Image.new("L", (cw, ch), 0)
        ImageDraw.Draw(card_mask).rounded_rectangle((0, 0, cw - 1, ch - 1), radius=corner_radius, fill=255)
        card.putalpha(card_mask)
    return card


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
    product_img_path: Path | None,
    card: dict,
    size: tuple[int, int],
    *,
    top_h: int,
    bottom_h: int,
    fmt: str = "wide",
    painter: TextPainter | None = None,
) -> Image.Image:
    """Build a broadcast-grade product showcase + India vs. Gulf/Qatar price/spec card strictly inside safe margins.
    If `product_img_path` is None (no exact category-verified photo found), renders a clean branded spec card
    instead of ever displaying a mismatched device photo!
    """
    tp = painter or TextPainter()
    w, h = size
    # Clean deep-navy studio canvas (NO 'TECH NEW TREND ML' backdrop text that clips behind ticker!)
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    bg = np.zeros((h, w, 3), np.uint8)
    bg[:, :, 0] = (8 + 10 * (1.0 - yy)).astype(np.uint8)
    bg[:, :, 1] = (16 + 22 * (1.0 - yy)).astype(np.uint8)
    bg[:, :, 2] = (34 + 38 * (1.0 - yy)).astype(np.uint8)
    canvas = Image.fromarray(bg)
    draw = ImageDraw.Draw(canvas)

    prod_src: Image.Image | None = None
    if product_img_path and Path(product_img_path).is_file():
        with Image.open(product_img_path) as raw_im:
            prod_src = ImageOps.exif_transpose(raw_im).convert("RGBA")

    product_title = _sanitize_overlay_text(card.get("product_name") or card.get("label") or "FEATURED TECH")
    badge = _sanitize_overlay_text(card.get("badge") or "VERIFIED REVIEW")
    india_price = _sanitize_overlay_text(card.get("india_price") or "")
    gulf_price = _sanitize_overlay_text(card.get("gulf_price") or "")
    verdict = _sanitize_overlay_text(card.get("verdict") or "")
    highlights = [_sanitize_overlay_text(x) for x in (card.get("highlights") or []) if _sanitize_overlay_text(x)][:4]

    safe_top = top_h + 18
    safe_bot = h - bottom_h - 18

    if fmt == "wide":
        # If an exact category-verified photo exists: split-screen Studio Product Card + Spec Card.
        # Otherwise: clean full-width Branded Spec & Comparison Card (NEVER a mismatched device photo!).
        if prod_src is not None:
            p_box = (396, safe_top, 1230, safe_bot)
            c_box = (1254, safe_top, w - 48, safe_bot)

            pw, ph = p_box[2] - p_box[0], p_box[3] - p_box[1]
            studio_card = compose_studio_product_card(
                prod_src, (pw, ph),
                pad_ratio=0.11, top_reserve=74, bottom_reserve=64, corner_radius=24,
            )
            canvas_rgba = canvas.convert("RGBA")
            canvas_rgba.alpha_composite(studio_card, (p_box[0], p_box[1]))
            canvas = canvas_rgba.convert("RGB")
            draw = ImageDraw.Draw(canvas)
            draw.rounded_rectangle(p_box, radius=24, outline=(56, 189, 248), width=3)

            badge_w = min(pw - 48, int(tp.width(badge, 22)) + 44)
            draw.rounded_rectangle((p_box[0] + 20, p_box[1] + 20, p_box[0] + 20 + badge_w, p_box[1] + 62),
                                   radius=20, fill=(14, 116, 144))
            draw_shaped_text(canvas, tp, badge, p_box[0] + 42, p_box[1] + 49, 22, (255, 255, 255),
                             max_width=badge_w - 32, label="photo badge")
            draw_shaped_text(canvas, tp, product_title, p_box[0] + pw / 2, p_box[3] - 24, 30, (248, 250, 252),
                             max_width=pw - 48, align="center", label="product title")
        else:
            c_box = (396, safe_top, w - 48, safe_bot)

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
        if prod_src is not None:
            p_box = (40, safe_top, w - 40, safe_top + 610)
            pw, ph = p_box[2] - p_box[0], p_box[3] - p_box[1]
            studio_card = compose_studio_product_card(
                prod_src, (pw, ph),
                pad_ratio=0.11, corner_radius=26,
            )
            canvas_rgba = canvas.convert("RGBA")
            canvas_rgba.alpha_composite(studio_card, (p_box[0], p_box[1]))
            canvas = canvas_rgba.convert("RGB")
            draw = ImageDraw.Draw(canvas)
            draw.rounded_rectangle(p_box, radius=26, outline=(56, 189, 248), width=4)
            c_box = (40, p_box[3] + 22, w - 40, safe_bot - 392)
        else:
            # Clean full-height branded spec card fallback (never a mismatched device photo!)
            c_box = (40, safe_top, w - 40, safe_bot - 392)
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


# Broken/gibberish Malayalam tokens observed from LLM hallucinations (never render on thumbnails/titles!)
_BROKEN_ML_WORDS = ("ക്യാട്ട", "ക്യാറ്റ്", "ഗ്ലിച്ച്", "സ്‌പെക്‌", "അപ്ഡേറ്റ്‌:")
_MALFORMED_ML_RE = re.compile(
    r"(?:^|\s)[\u0d3e-\u0d4d]|"     # isolated vowel sign or virama at start of a word
    r"\u0d4d\u0d4d|"                 # double virama (invalid cluster)
    r"[\u0d3e-\u0d4c]{2,}",          # stacked Malayalam vowel signs
)
# Redundant filler 'ഫോൺ' immediately after an explicit smartphone model name
_MODEL_FILLER_PHONE_RE = re.compile(
    r"(\b(?:iPhone\s*\d{1,2}(?:\s*(?:Pro|Max|Plus|Air|Mini|e))?|"
    r"Galaxy\s*[SZAM]\d{1,2}(?:\s*(?:Ultra|Plus|FE|Pro))?|"
    r"Pixel\s*\d{1,2}(?:\s*(?:Pro|XL|a))?|"
    r"OnePlus\s*\d{1,2}[RT]?|"
    r"Xiaomi\s*\d{1,2}(?:\s*(?:Ultra|Pro))?|"
    r"Redmi\s*Note\s*\d{1,2}(?:\s*(?:Pro|Plus))?|"
    r"S2[3-9](?:\s*(?:Ultra|Plus|FE))?))\s+ഫോൺ(?![\u0d00-\u0d7f])",
    re.IGNORECASE,
)


def _has_broken_malayalam(text: str) -> bool:
    """Detect nonsensical/hallucinated or Unicode-malformed Malayalam words before rendering."""
    if not text:
        return False
    if any(bad in text for bad in _BROKEN_ML_WORDS):
        return True
    if _MALFORMED_ML_RE.search(text):
        return True
    return False


def sanitize_hook_title(title: str, *, max_core: int = 65, suffix: str = "") -> str:
    """Enforce a clean, single-topic, hook-first title (55-65 chars before @technewtrendml):
    - Strips trailing colons (:), extra punctuation, and redundant 'ഫോൺ' after model names
    - Rejects/trims two unrelated stories crammed into one title via ' | ', ' ; ', or ' + '
      (while preserving genuine 'A vs B' comparisons like 'India vs Qatar')
    - Keeps concise mobile-friendly length.
    """
    clean = _sanitize_overlay_text(title)
    clean = _MODEL_FILLER_PHONE_RE.sub(r"\1", clean)
    # Remove channel suffix temporarily so we clean the core hook cleanly
    clean = re.sub(r"\s*\|\s*@technewtrendml\s*$", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"\s*#Shorts\s*$", "", clean, flags=re.IGNORECASE).strip()

    # Single-topic guard: if 2+ pipe/semicolon-separated clauses exist and the 2nd isn't a subtitle/comparison
    if " | " in clean:
        parts = [p.strip() for p in clean.split(" | ") if p.strip()]
        if len(parts) >= 2 and not re.search(r"\b(?:live|malayalam|india\s+vs|qatar|watch\s+along|comparison)\b", parts[1], re.I):
            clean = parts[0]
    if " ; " in clean:
        clean = clean.split(" ; ", 1)[0].strip()

    # Strip trailing colons, hyphens, commas, pipes, and duplicate punctuation
    clean = re.sub(r"\s*[:;|,\-–—]+\s*$", "", clean).strip()
    clean = re.sub(r"([!?])\1{2,}", r"\1", clean)
    clean = re.sub(r"\s{2,}", " ", clean).strip()

    if len(clean) > max_core:
        words = clean.split()
        while len(words) > 2 and len(" ".join(words)) > max_core:
            words.pop()
        clean = re.sub(r"\s*[:;|,\-–—]+\s*$", "", " ".join(words)).strip()

    if suffix:
        full = f"{clean}{suffix}"
        return full[:100].rstrip(" :-|")
    return clean


def validate_thumb_text(text: str, fallback: str = "വലിയ മാറ്റം!") -> str:
    """Enforce 2-4 crisp high-impact bold words for YouTube thumbnails:
    - Strips trailing colons (:), extra punctuation, and redundant 'ഫോൺ' after model names
    - Rejects broken/nonsensical Malayalam hallucinations (e.g. 'Gemini ക്യാട്ട')
    - Enforces zero tofu/missing glyphs via Quality Gate.
    """
    clean = _sanitize_overlay_text(text)
    clean = _MODEL_FILLER_PHONE_RE.sub(r"\1", clean)
    # Strip colons, pipes, dashes, quotes, brackets & stray commas (preserve thousands commas in ₹15,000!)
    clean = re.sub(r"[:;|()\[\]\"'–—]|(?<!\d),|,(?!\d)", " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    clean = re.sub(r"([!?])\1{2,}", r"\1", clean)

    if _has_broken_malayalam(clean):
        clean = fallback

    words = [w.strip(":;,-") for w in clean.split() if w.strip(":;,-")]
    if len(words) > 4:
        words = words[:4]
    if len(words) < 2:
        clean = fallback
    else:
        clean = " ".join(words)
    clean = re.sub(r"\s*[:;,\-–—]+\s*$", "", clean).strip()
    if _has_broken_malayalam(clean) or len(clean.split()) < 2:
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
    product_img_path: Path | None,
    thumb_text: str,
    badge: str,
    out_path: Path,
    *,
    accent_pill: str = "",
    fallback_spec_title: str = "",
    fallback_specs: list[str] | None = None,
    painter: TextPainter | None = None,
) -> Path:
    """Render a 1280x720 avatar-free high-CTR YouTube thumbnail:
    - Strictly NO AI avatar / presenter cutout anywhere on the thumbnail
    - High-contrast dark studio backdrop + LARGE studio-framed real visual (or clean branded spec card if None)
    - Crisp red top-left badge (BREAKING / INDIA vs QATAR / LIVE)
    - 2-4 bold HarfBuzz Malayalam/English words (bright yellow #FFD700 + white, heavy dark stroke/shadow)
    - Enlarged mobile-readable accent pill (e.g. India vs Qatar price comparison)
    - Bottom-right corner kept 100% clear for YouTube duration timestamp
    - Zero tofu/missing glyphs enforced via Quality Gate.
    """
    src_path: Path | None = None
    if product_img_path is not None:
        cand = Path(product_img_path)
        if any(tok in cand.name.lower() for tok in ("anchor_", "avatar", "presenter", "head.png")):
            raise PipelineError(
                f"Pre-publish quality gate failed: AI avatar/presenter image '{cand.name}' is strictly forbidden on thumbnails"
            )
        if cand.is_file():
            src_path = cand

    tp = painter or TextPainter()
    w, h = 1280, 720
    clean_text = validate_thumb_text(thumb_text)
    clean_badge = _sanitize_overlay_text(badge or "BREAKING").upper()[:22]
    qg.assert_no_missing_glyphs(clean_badge, label="thumbnail badge")
    clean_accent = _sanitize_overlay_text(accent_pill)[:34] if accent_pill else ""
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

    # 2. Right half: studio-framed real product visual (NEVER cropped) OR clean branded spec card fallback!
    #    Keep bottom-right corner (x > 980, y > 580) 100% clear dark for YouTube timestamp!
    if src_path is not None:
        prod_zone = (610, 530)
        studio_prod = compose_studio_product_card(
            src_path, prod_zone,
            pad_ratio=0.10, corner_radius=0, accent_rgb=(56, 189, 248), transparent_bg=True,
        )
        canvas = canvas.convert("RGBA")
        canvas.alpha_composite(studio_prod, (w - prod_zone[0] - 26, 36))
        canvas = canvas.convert("RGB")
    else:
        # Clean branded spec/comparison card fallback (NEVER a wrong or watermarked photo!)
        card_box = (660, 54, w - 42, 548)
        draw_fb = ImageDraw.Draw(canvas)
        draw_fb.rounded_rectangle(card_box, radius=26, fill=(11, 24, 52), outline=(56, 189, 248), width=4)
        spec_heading = _sanitize_overlay_text(fallback_spec_title or clean_badge)[:32]
        draw_shaped_text(canvas, tp, spec_heading, card_box[0] + 32, card_box[1] + 74, 34, (254, 240, 138),
                         max_width=(card_box[2] - card_box[0]) - 64, label="fallback spec title")
        draw_fb.line([(card_box[0] + 32, card_box[1] + 98), (card_box[2] - 32, card_box[1] + 98)],
                     fill=(30, 58, 102), width=2)
        bullets = [_sanitize_overlay_text(b) for b in (fallback_specs or []) if _sanitize_overlay_text(b)][:3]
        if not bullets:
            bullets = [clean_accent or "VERIFIED TECH ANALYSIS", "OFFICIAL SPECS & PRICE CHECK", "MALAYALAM NEWSROOM"]
        by = card_box[1] + 132
        for b in bullets:
            draw_fb.ellipse((card_box[0] + 34, by + 10, card_box[0] + 48, by + 24), fill=(56, 189, 248))
            by = int(draw_wrapped_text(canvas, tp, b, card_box[0] + 64, by, (card_box[2] - card_box[0]) - 96,
                                       28, (241, 245, 249), max_lines=2, line_gap=8, label="fallback spec")) + 16

    # Extra subtle left-side dark scrim so bold yellow/white text has maximum contrast on mobile feeds
    scrim_arr = np.zeros((h, w, 4), np.uint8)
    fade_x = np.clip(1.0 - np.linspace(0.0, 1.0, 700), 0.0, 1.0) ** 1.35
    scrim_arr[:, :700, 0] = 4
    scrim_arr[:, :700, 1] = 9
    scrim_arr[:, :700, 2] = 22
    scrim_arr[:, :700, 3] = (fade_x * 225).astype(np.uint8)[None, :]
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

    max_text_w = 620
    y_cursor = 250 if len(lines) == 2 else 325
    colors = [(255, 215, 0), (255, 255, 255)]  # Bright Yellow (#FFD700) + Crisp White
    for idx, line in enumerate(lines):
        used_sz, _ = draw_stroked_text(
            canvas, tp, line, 48, y_cursor, 104 if idx == 0 else 92,
            colors[idx % len(colors)], stroke_px=8, max_width=max_text_w, min_size=52,
            label=f"thumbnail line {idx + 1}",
        )
        y_cursor += int(used_sz * 1.24) + 16

    # Enlarged mobile-readable accent pill (e.g. India vs Qatar price comparison) strictly on left half
    if clean_accent:
        pill_h = 68
        pill_y = min(h - 166, max(y_cursor - 12, 498))
        aw = max(360, min(620, int(tp.width(clean_accent, 36)) + 56))
        draw.rounded_rectangle((48, pill_y, 48 + aw, pill_y + pill_h), radius=16,
                               fill=(11, 78, 114), outline=(125, 211, 252), width=3)
        draw_shaped_text(canvas, tp, clean_accent, 48 + aw / 2, pill_y + 47, 36, (254, 240, 138),
                         max_width=aw - 28, min_size=24, align="center", label="thumbnail accent")

    # 5. @technewtrendml brand mark strictly at bottom-left (bottom-right corner 100% CLEAR for YouTube timestamp!)
    draw.rounded_rectangle((48, h - 78, 314, h - 28), radius=25,
                           fill=(8, 18, 38), outline=(56, 189, 248), width=2)
    draw_shaped_text(canvas, tp, "@technewtrendml", 181, h - 44, 24, (224, 242, 254),
                     max_width=240, align="center", label="thumbnail handle")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "JPEG", quality=92, optimize=True)
    return out_path
