"""Dual-mode opaque rolling bottom ticker and verified Amazon India / Flipkart deals cache.

Used by both live_watchalong.py and special_bulletin.py to render a 100% solid opaque dark bottom
ticker positioned cleanly above YouTube player controls and Shorts UI buttons, smoothly scrolling
and alternating between:
  1. Sponsorship & Ads Contact Ticker (Malayalam + English)
  2. Active Deal Alert Ticker (loaded from unexpired verified deals in deals_ticker.json)
"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from common import ROOT, write_json
from generate_script import THIRD_PARTY_CHANNELS_RE

DEALS_FILE = ROOT / "deals_ticker.json"
DEFAULT_DEAL_TTL_HOURS = 12
MAX_CACHED_DEALS = 10  # rotating pool of 6-10 distinct genuinely discounted products
MIN_REAL_DISCOUNT_PCT = 5.0  # require real drop below typical selling price (no fake MRP)
DEFAULT_SPEED_PX = 55.0  # comfortable 50-60 px/sec horizontal scroll pace
DEFAULT_CYCLE_SECONDS = 24.0

SPONSOR_TICKER = (
    "പരസ്യങ്ങൾക്കും പ്രൊമോഷനുകൾക്കും ബന്ധപ്പെടുക — Email: technewtrendml@gmail.com • "
    "Instagram: @technewtrendml | For Ads & Sponsorships: technewtrendml@gmail.com or DM @technewtrendml"
)

ALLOWED_STORES = {
    "amazon india": "Amazon India",
    "amazon.in": "Amazon India",
    "amazon": "Amazon India",
    "flipkart": "Flipkart",
}
ALLOWED_DEAL_CATEGORIES = (
    "smartphone", "phone", "earbuds", "audio", "laptop", "tv", "camera",
    "power bank", "powerbank", "ev", "accessory", "accessories",
    "appliance", "ac", "washing machine", "refrigerator", "wearable", "tablet", "gadget",
)
SPAM_DEAL_RE = re.compile(
    r"\b(?:9[0-9]%\s*off|free\s+gift|spin\s+and\s+win|lottery|mrp\s+scam|knockoff|"
    r"unbranded|telegram\s+channel|cashback\s+hack|loot\s+trick)\b",
    re.I,
)


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def normalize_store(store: str) -> str:
    low = (store or "").strip().lower()
    for key, canonical in ALLOWED_STORES.items():
        if key in low:
            return canonical
    return ""


_SPEC_NOISE_RE = re.compile(
    r"\b(?:\d+\s*(?:gb|tb|mb|mah|inch|in|hz|w|ton|star|mp|mm)|"
    r"5g|4g|lte|wi-?fi|bluetooth|wireless|smart|edition|series|"
    r"black|white|blue|silver|grey|gray|green|gold|midnight|starlight)\b",
    re.I,
)


def normalize_product_key(product: str) -> str:
    """Canonical product/model fingerprint so storage/color/store variants deduplicate cleanly."""
    cleaned = re.sub(r"\([^)]*\)", " ", str(product or "").lower())
    cleaned = _SPEC_NOISE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned).strip()
    return cleaned or re.sub(r"[^a-z0-9]+", " ", str(product or "").lower()).strip()


def order_rotating_deals(deals: list[dict]) -> list[dict]:
    """Spread deals evenly across categories and stores so consecutive items never feel repetitive."""
    if len(deals) <= 1:
        return list(deals)
    remaining = list(deals)
    ordered = [remaining.pop(0)]
    while remaining:
        prev = ordered[-1]
        # Prefer a deal with BOTH a different category and a different store than the previous one.
        best_idx = 0
        best_score = -1
        for idx, cand in enumerate(remaining):
            score = (2 if cand.get("category") != prev.get("category") else 0) + (
                1 if cand.get("store") != prev.get("store") else 0
            )
            if score > best_score:
                best_score = score
                best_idx = idx
                if score == 3:
                    break
        ordered.append(remaining.pop(best_idx))
    return ordered


def normalize_price(price, min_inr: int = 299) -> str:
    raw = re.sub(r"[^\d]", "", str(price or ""))
    if not raw:
        return ""
    value = int(raw)
    if value < min_inr or value > 500_000:  # reject obvious spam / bogus rupee amounts
        return ""
    # Format with Indian comma grouping (e.g. 1,24,999 or 24,999)
    s = str(value)
    if len(s) <= 3:
        return s
    last3, rest = s[-3:], s[:-3]
    groups = []
    while len(rest) > 2:
        groups.append(rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.append(rest)
    return ",".join(reversed(groups)) + "," + last3


def _price_int(price) -> int:
    raw = re.sub(r"[^\d]", "", str(price or ""))
    return int(raw) if raw else 0


def sanitize_deal(deal: dict, now: datetime | None = None) -> dict | None:
    """Validate a genuinely discounted Amazon India / Flipkart deal; reject fake MRP, non-drops, spam, or expired."""
    if not isinstance(deal, dict):
        return None
    ref = now or datetime.now(timezone.utc)
    product = " ".join(str(deal.get("product") or "").split()).strip()[:64]
    store = normalize_store(str(deal.get("store") or ""))
    price = normalize_price(deal.get("price_inr") or deal.get("price"))
    typical_raw = deal.get("typical_price_inr") or deal.get("typical_price") or ""
    typical_formatted = normalize_price(typical_raw) if typical_raw else ""
    category = " ".join(str(deal.get("category") or "gadget").split()).lower()
    url = str(deal.get("url") or "").strip()

    if not product or not store or not price:
        return None
    if SPAM_DEAL_RE.search(f"{product} {deal.get('note', '')}"):
        return None
    if THIRD_PARTY_CHANNELS_RE.search(f"{product} {url}"):
        return None
    if not any(cat in category for cat in ALLOWED_DEAL_CATEGORIES):
        return None

    # Genuine price-drop check: when typical selling price is provided, verify real active drop (>= 5% and <= 70% to avoid fake MRP)
    price_val = _price_int(price)
    typical_val = _price_int(typical_formatted)
    discount_pct = 0.0
    if typical_val:
        if typical_val <= price_val:
            return None  # not actually cheaper than typical selling price!
        discount_pct = round(((typical_val - price_val) / typical_val) * 100.0, 1)
        if discount_pct < MIN_REAL_DISCOUNT_PCT or discount_pct > 70.0:
            return None  # reject negligible or fake inflated-MRP discounts
    elif deal.get("require_real_drop"):
        return None

    expires = _parse_iso(str(deal.get("expires_at") or ""))
    if expires is None:
        expires = ref + timedelta(hours=DEFAULT_DEAL_TTL_HOURS)
    if expires <= ref:
        return None

    result = {
        "product": product,
        "price_inr": price,
        "store": store,
        "category": category,
        "url": url,
        "verified_at": str(deal.get("verified_at") or ref.isoformat()),
        "expires_at": expires.isoformat(),
    }
    if typical_formatted and discount_pct:
        result["typical_price_inr"] = typical_formatted
        result["discount_pct"] = discount_pct
    return result


def load_active_deals(path: Path | None = None, now: datetime | None = None) -> list[dict]:
    """Return up to 8 distinct, unexpired Amazon India / Flipkart deals rotated across categories."""
    target = path or DEALS_FILE
    if not target.is_file():
        return []
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except ValueError:
        return []
    items = payload.get("deals", []) if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return []
    ref = now or datetime.now(timezone.utc)
    active, seen = [], set()
    for raw in items:
        clean = sanitize_deal(raw, now=ref)
        if not clean:
            continue
        key = normalize_product_key(clean["product"])
        if key in seen:
            continue
        seen.add(key)
        active.append(clean)
        if len(active) >= MAX_CACHED_DEALS:
            break
    return order_rotating_deals(active)


def save_deals(deals: list[dict], path: Path | None = None, now: datetime | None = None) -> list[dict]:
    """Filter, deduplicate by normalized product/model, and persist up to 8 distinct unexpired deals."""
    ref = now or datetime.now(timezone.utc)
    valid, seen = [], set()
    for raw in deals:
        clean = sanitize_deal(raw, now=ref)
        if not clean:
            continue
        key = normalize_product_key(clean["product"])
        if key in seen:
            continue
        seen.add(key)
        valid.append(clean)
        if len(valid) >= MAX_CACHED_DEALS:
            break
    rotated = order_rotating_deals(valid)
    payload = {
        "updated_at": ref.isoformat(),
        "stores": ["Amazon India", "Flipkart"],
        "disclaimer": "വിലയ്ക്ക് മാറ്റം വരാം",
        "deals": rotated,
    }
    write_json(path or DEALS_FILE, payload)
    return rotated


def format_deal_ticker(deal: dict) -> str:
    """Format a verified genuinely discounted deal string for the rolling bottom ticker."""
    drop = f" (reg ₹{deal['typical_price_inr']})" if deal.get("typical_price_inr") else ""
    return f"DEAL: {deal['product']} — ₹{deal['price_inr']}{drop} ({deal['store']}) • വിലയ്ക്ക് മാറ്റം വരാം"


def _render_text_strip(painter, text: str, font_size: int, height: int,
                       bg_rgb: tuple[int, int, int], text_rgb: tuple[int, int, int]):
    """Pre-render a seamless horizontal scrolling RGB strip using HarfBuzz Malayalam+Latin shaping."""
    import numpy as np
    from PIL import Image

    gap = 120
    text_w = int(np.ceil(painter.width(text, font_size)))
    unit_w = max(320, text_w + gap)
    mask = Image.new("L", (unit_w, height), 0)
    baseline = int(height * 0.69)
    painter.draw(mask, text, 0, baseline, font_size)
    alpha = np.array(mask, np.uint16)[:, :, None]
    bg = np.full((height, unit_w, 3), bg_rgb, np.uint16)
    fg = np.full((height, unit_w, 3), text_rgb, np.uint16)
    unit = ((bg * (255 - alpha) + fg * alpha) // 255).astype(np.uint8)
    # Tile twice so any horizontal slice [offset : offset + viewport_w] wraps cleanly without branches.
    return np.concatenate([unit, unit, unit], axis=1)


def _build_badge(painter, label: str, width: int, height: int,
                 pill_rgb: tuple[int, int, int], text_rgb: tuple[int, int, int],
                 font_size: int):
    """Solid opaque left-hand ticker mode badge (e.g., ADS & SPONSORS or HOT DEAL)."""
    import numpy as np
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), (6, 12, 26))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((12, 6, width - 10, height - 6), radius=(height - 12) // 2, fill=pill_rgb)
    mask = Image.new("L", (width, height), 0)
    tw = painter.width(label, font_size)
    x0 = max(18, (width - tw) / 2)
    painter.draw(mask, label, x0, int(height * 0.68), font_size)
    arr = np.array(img, np.uint16)
    alpha = np.array(mask, np.uint16)[:, :, None]
    fg = np.full((height, width, 3), text_rgb, np.uint16)
    return ((arr * (255 - alpha) + fg * alpha) // 255).astype(np.uint8)


class RollingTicker:
    """100% solid opaque scrolling bottom ticker alternating Sponsorship & evenly rotated deals."""

    def __init__(self, width: int, bar_height: int = 52, clearance: int = 44,
                 include_deals: bool = True, deals_path: Path | None = None,
                 fps: int = 30, speed_px: float = DEFAULT_SPEED_PX,
                 cycle_seconds: float = DEFAULT_CYCLE_SECONDS):
        import numpy as np
        from captions import TextPainter

        self.width = width
        self.bar_height = bar_height
        self.clearance = clearance
        self.total_height = bar_height + clearance
        self.fps = fps
        self.speed_px = speed_px
        self.cycle_frames = max(fps * 6, int(cycle_seconds * fps))
        self.painter = TextPainter()

        font_size = max(18, int(bar_height * 0.44))
        badge_font = max(15, int(bar_height * 0.31))
        min_badge = int(np.ceil(max(
            self.painter.width("ADS & SPONSORS", badge_font),
            self.painter.width("DEAL ALERT", badge_font),
        ))) + 52
        self.badge_w = max(min_badge, min(260, int(width * 0.18)))
        self.scroll_w = width - self.badge_w - 16

        bg_rgb = (6, 12, 26)
        sponsor_mode = {
            "kind": "sponsor",
            "badge": _build_badge(self.painter, "ADS & SPONSORS", self.badge_w, bar_height - 4,
                                  (14, 116, 144), (240, 249, 255), badge_font),
            "strip": _render_text_strip(self.painter, SPONSOR_TICKER, font_size, bar_height - 4,
                                        bg_rgb, (241, 245, 249)),
            "accent": (56, 189, 248),
        }
        self.modes: list[dict] = [sponsor_mode]
        self.deal_slots: list[dict] = []

        if include_deals:
            deals = load_active_deals(deals_path)
            if deals:
                deal_badge = _build_badge(self.painter, "DEAL ALERT", self.badge_w, bar_height - 4,
                                          (217, 70, 20), (255, 255, 255), badge_font)
                # Group into non-repeating rotating slots (pairs when >= 4 deals, singletons when 1-3)
                step = 2 if len(deals) >= 4 else 1
                for i in range(0, len(deals), step):
                    batch = deals[i:i + step]
                    text = "     |     ".join(format_deal_ticker(d) for d in batch)
                    slot = {
                        "kind": "deal",
                        "badge": deal_badge,
                        "strip": _render_text_strip(self.painter, text, font_size, bar_height - 4,
                                                    bg_rgb, (254, 240, 138)),
                        "accent": (251, 146, 60),
                        "deals": batch,
                    }
                    self.deal_slots.append(slot)
                # Build an even rotation schedule with zero back-to-back repeats of the same product:
                # When fewer than 3 fresh deals exist, lean more on the sponsorship ticker.
                schedule: list[dict] = []
                if len(deals) <= 2:
                    for slot in self.deal_slots:
                        schedule.extend([sponsor_mode, sponsor_mode, slot])
                else:
                    for slot in self.deal_slots:
                        schedule.extend([sponsor_mode, slot])
                self.modes = schedule

        # Solid opaque lower clearance foundation under YouTube player controls / Shorts UI buttons
        self.clearance_band = np.full((clearance, width, 3), (4, 8, 18), np.uint8)

    @property
    def has_deals(self) -> bool:
        return bool(self.deal_slots)

    def current_mode(self, frame_number: int, force_mode: str = "") -> tuple[dict, int]:
        if force_mode:
            if force_mode == "deal" and self.deal_slots:
                slot_idx = (frame_number // self.cycle_frames) % len(self.deal_slots)
                return self.deal_slots[slot_idx], frame_number
            mode = next((m for m in self.modes if m["kind"] == force_mode), self.modes[0])
            return mode, frame_number
        mode_idx = (frame_number // self.cycle_frames) % len(self.modes)
        return self.modes[mode_idx], frame_number % self.cycle_frames

    def render(self, frame_number: int, force_mode: str = ""):
        """Return a 100% solid opaque (total_height, width, 3) RGB strip for the given frame number."""
        import numpy as np

        mode, local_frame = self.current_mode(frame_number, force_mode=force_mode)

        bar = np.full((self.bar_height, self.width, 3), (6, 12, 26), np.uint8)
        # Top accent border (cyan for sponsor, warm orange for deal) + subtle divider above clearance
        bar[:3, :] = mode["accent"]
        bar[-1:, :] = (30, 58, 102)

        inner_h = self.bar_height - 4
        bar[3:3 + inner_h, :self.badge_w] = mode["badge"]

        strip = mode["strip"]
        unit_w = strip.shape[1] // 3
        offset = int((local_frame / self.fps) * self.speed_px) % unit_w
        # Ensure slice never exceeds strip width even on very wide screens
        if offset + self.scroll_w > strip.shape[1]:
            tiled = np.concatenate([strip, strip], axis=1)
            window = tiled[:, offset:offset + self.scroll_w]
        else:
            window = strip[:, offset:offset + self.scroll_w]
        bar[3:3 + inner_h, self.badge_w:self.badge_w + self.scroll_w] = window

        if self.clearance > 0:
            return np.concatenate([bar, self.clearance_band], axis=0)
        return bar
