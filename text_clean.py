"""Zero-dependency text sanitizers for titles, thumbnail hooks, and Malayalam quality guards.

Kept strictly Python-stdlib only (NO Pillow, numpy, or HarfBuzz imports) so lightweight
workflows like breaking_radar.yml can import it without heavy rendering dependencies.
"""
import re

# Broken/gibberish Malayalam tokens observed from LLM hallucinations (never render on thumbnails/titles!)
BROKEN_ML_WORDS = ("ക്യാട്ട", "ക്യാറ്റ്", "ഗ്ലിച്ച്", "സ്‌പെക്‌", "അപ്ഡേറ്റ്‌:")
MALFORMED_ML_RE = re.compile(
    r"(?:^|\s)[\u0d3e-\u0d4d]|"     # isolated vowel sign or virama at start of a word
    r"\u0d4d\u0d4d|"                 # double virama (invalid cluster)
    r"[\u0d3e-\u0d4c]{2,}",          # stacked Malayalam vowel signs
)
# Redundant filler 'ഫോൺ' immediately after an explicit smartphone model name
MODEL_FILLER_PHONE_RE = re.compile(
    r"(\b(?:iPhone\s*\d{1,2}(?:\s*(?:Pro|Max|Plus|Air|Mini|e))?|"
    r"Galaxy\s*[SZAM]\d{1,2}(?:\s*(?:Ultra|Plus|FE|Pro))?|"
    r"Pixel\s*\d{1,2}(?:\s*(?:Pro|XL|a))?|"
    r"OnePlus\s*\d{1,2}[RT]?|"
    r"Xiaomi\s*\d{1,2}(?:\s*(?:Ultra|Pro))?|"
    r"Redmi\s*Note\s*\d{1,2}(?:\s*(?:Pro|Plus))?|"
    r"S2[3-9](?:\s*(?:Ultra|Plus|FE))?))\s+ഫോൺ(?![\u0d00-\u0d7f])",
    re.IGNORECASE,
)


# Strict Malayalam spell-normalization map (longest forms first) so LLM typos never reach thumbnails/titles
MALAYALAM_TYPO_MAP: tuple[tuple[str, str], ...] = (
    ("ക്വാട്ടറിലെ", "ഖത്തറിലെ"),
    ("ക്വാട്ടറിൽ", "ഖത്തറിൽ"),
    ("ക്വാട്ടർ", "ഖത്തർ"),
    ("ക്വാത്തറിലെ", "ഖത്തറിലെ"),
    ("ക്വാത്തറിൽ", "ഖത്തറിൽ"),
    ("ക്വാത്തർ", "ഖത്തർ"),
    ("ഖാട്ടറിൽ", "ഖത്തറിൽ"),
    ("ഖാട്ടർ", "ഖത്തർ"),
    ("ഖത്തരിലെ", "ഖത്തറിലെ"),
    ("ഖത്തരിൽ", "ഖത്തറിൽ"),
    ("കത്തറിൽ", "ഖത്തറിൽ"),
    ("യു.പി.ഐ", "യുപിഐ"),
    ("ഗാഡ്ജെറ്റ്", "ഗാഡ്ജറ്റ്"),
    ("സ്മാർട്ഫോൺ", "സ്മാർട്ട്ഫോൺ"),
    ("സാംസംഗ്", "സാംസങ്"),
)
_MALAYALAM_TYPO_RE = re.compile("|".join(re.escape(src) for src, _ in MALAYALAM_TYPO_MAP))
_MALAYALAM_TYPO_LOOKUP = dict(MALAYALAM_TYPO_MAP)

# Low-interest niche/legacy topics (0-2 views in 48h analytics) to deprioritize/skip
LOW_INTEREST_NICHE_RE = re.compile(
    r"\b(?:201[0-9]|202[0-1])\s+(?:macbook|imac|ipad|iphone|laptop|mac\s*pro)\b|"
    r"\b(?:star\s+wars\s+app|disney\+?\s+app|theme\s+park\s+app|movie\s+tie-?in\s+app|"
    r"vintage\s+(?:apple|mac|pc)|obsolete\s+list|retro\s+mod)\b",
    re.IGNORECASE,
)


def fix_malayalam_typos(text: str) -> str:
    """Auto-correct common Malayalam spelling typos before rendering thumbnails, titles, or scripts."""
    if not text:
        return text
    out = _MALAYALAM_TYPO_RE.sub(lambda m: _MALAYALAM_TYPO_LOOKUP[m.group(0)], text)
    out = re.sub(r"വാട്സാപ്(?!പ്)", "വാട്സാപ്പ്", out)
    out = re.sub(r"ലാപ്ടോപ്(?!പ്)", "ലാപ്ടോപ്പ്", out)
    return out


def sanitize_overlay_text(text: str) -> str:
    """Strip unsupported emojis, fix Malayalam typos, and normalize math symbols so NotoSans never emits tofu □."""
    clean = fix_malayalam_typos(" ".join(str(text or "").split()).strip())
    for src, dst in (("≈", "~"), ("→", "->"), ("←", "<-"), ("✓", "+"), ("✔", "+"), ("✗", "-"), ("✘", "-")):
        clean = clean.replace(src, dst)
    clean = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf]", "", clean)
    return " ".join(clean.split()).strip()


def has_broken_malayalam(text: str) -> bool:
    """Detect nonsensical/hallucinated or Unicode-malformed Malayalam words before rendering."""
    if not text:
        return False
    if any(bad in text for bad in BROKEN_ML_WORDS):
        return True
    if MALFORMED_ML_RE.search(text):
        return True
    return False


# Boring filler endings strictly banned from YouTube titles
BANNED_TITLE_FILLER_RE = re.compile(
    r"(?:അറിയേണ്ട\s+പ്രധാന\s+ടെക്\s+വാർത്തകൾ|പ്രധാന\s+ടെക്\s+വാർത്തകൾ|"
    r"പുതിയ\s+സർപ്രൈസ്|പുതിയ\s+ഫോൺ|വിശദാംശങ്ങൾ\s+അറിയാം|"
    r"സമ്പൂർണ്ണ\s+വിവരങ്ങൾ|അറിയേണ്ടതെല്ലാം|ഇവിടെ\s+അറിയാം)[!?.:\s]*$",
    re.IGNORECASE,
)


def sanitize_hook_title(title: str, *, max_core: int = 55, suffix: str = "") -> str:
    """Enforce a clean, single-topic, curiosity-driven hook-first title (max 55 chars before @technewtrendml):
    - Strips trailing colons (:), extra punctuation, boring filler endings, and redundant 'ഫോൺ' after model names
    - Rejects/trims two unrelated stories crammed into one title via ' | ' or ' ; '
      (while preserving genuine 'A vs B' comparisons like 'India vs Qatar')
    - Keeps concise mobile-friendly length (<= max_core).
    """
    clean = sanitize_overlay_text(title)
    clean = MODEL_FILLER_PHONE_RE.sub(r"\1", clean)
    clean = re.sub(r"\s*\|\s*@technewtrendml\s*$", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"\s*#Shorts\s*$", "", clean, flags=re.IGNORECASE).strip()

    if " | " in clean:
        parts = [p.strip() for p in clean.split(" | ") if p.strip()]
        if len(parts) >= 2 and not re.search(
            r"\b(?:live|malayalam|india\s+vs|qatar|watch\s+along|comparison)\b", parts[1], re.I
        ):
            clean = parts[0]
    if " ; " in clean:
        clean = clean.split(" ; ", 1)[0].strip()

    # Strip banned boring filler endings cleanly
    stripped = BANNED_TITLE_FILLER_RE.sub("", clean).strip(" :-|,")
    if len(stripped) >= 12:
        clean = stripped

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


def clean_thumb_text(text: str, fallback: str = "വലിയ മാറ്റം!") -> str:
    """Enforce 1-4 (ideally 2-3) crisp high-impact bold words for mobile thumbnails (pure-stdlib).
    Allows explosive 1-word hooks like 'വാങ്ങരുത്!' (>= 5 chars with ! or ?) and 2-3 word hooks like
    '₹15,000 ലാഭം!' or 'പുതിയ തട്ടിപ്പ്!' while rejecting trailing colons and broken Malayalam.
    """
    clean = sanitize_overlay_text(text)
    clean = MODEL_FILLER_PHONE_RE.sub(r"\1", clean)
    # Preserve thousands commas inside numbers like ₹15,000 while stripping stray punctuation
    clean = re.sub(r"[:;|()\[\]\"'–—]|(?<!\d),|,(?!\d)", " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    clean = re.sub(r"([!?])\1{2,}", r"\1", clean)

    if has_broken_malayalam(clean):
        clean = fallback

    words = [w.strip(":;,-") for w in clean.split() if w.strip(":;,-")]
    if len(words) > 4:
        words = words[:4]
    if len(words) == 1 and len(words[0]) >= 5 and words[0][-1] in ("!", "?"):
        clean = words[0]
    elif len(words) >= 2:
        clean = " ".join(words)
    else:
        clean = fallback
    clean = re.sub(r"\s*[:;,\-–—]+\s*$", "", clean).strip()
    if has_broken_malayalam(clean) or (len(clean.split()) < 2 and not (len(clean) >= 5 and clean[-1] in ("!", "?"))):
        clean = fallback
    return clean
