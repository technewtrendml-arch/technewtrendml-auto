"""Automated SpaceX Starship Flight 16 coverage: real-time Telegram alerts + 10-minute Highlights.

python starship_coverage.py --mode telegram_alert --slot "12:00 AM Qatar" --dry-run
python starship_coverage.py --mode highlight --phase opening --slot "12:30 AM Qatar" --dry-run
python starship_coverage.py --mode highlight --phase orbital --slot "3:00 AM Qatar" --dry-run
python starship_coverage.py --mode update --slot "Manual Short" --dry-run

Uses ONLY free, official/public-domain & CC media (NASA Image & Video Library, SpaceX CC0 Flickr,
Wikimedia Commons) with smooth Ken Burns motion inside our @technewtrendml studio frame, natural
Malayalam narration via Google Cloud ml-IN-Chirp3-HD-Puck, Gemini/Groq fallback, bilingual
search-first SEO, and clean subtitle-free video layout.
"""
import argparse
import calendar
import hashlib
import json
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import feedparser
import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel

import telegram_notify as telegram
from common import (BULLETIN_FILE, REEL_FILE, ROOT, SCRIPT_FILE, WORK_DIR, PipelineError,
                    setting, write_json)
from fetch_media import (ARTICLE_HEADERS, _photo_to_clip, brand_clip, change_tempo, create_voice,
                         find_wikimedia_images, is_generic_logo, validate_photo)
from fetch_news import (GOOGLE_URL, HEADERS, MAX_TEXT, TRUSTED, plain_url, read_story, same_story,
                        sync_history)
from generate_script import Name, Writer, _clean, _json_object, _section
from render_reel import render_bulletin, render_reel, render_thumbnail, verify_video, video_seconds
from upload_reel import connected as ig_connected, upload_reel
from upload_youtube import (DAILY_UPLOADS, chapters, saved_token, upload_bulletin, upload_short,
                            uploads_today)

STATE_FILE = ROOT / "starship_f16_state.json"
NASA_SEARCH_URL = "https://images-api.nasa.gov/search"
SPACEX_FLICKR_URL = "https://www.flickr.com/services/feeds/photos_public.gne"
SPACEX_FLICKR_ID = "130608600@N05"
TELEGRAM_LINK = "https://t.me/technewtrendml_bot"

SPACE_FEEDS = {
    "Space.com": "https://www.space.com/feeds/all",
    "SpaceNews": "https://spacenews.com/feed/",
    "NASA": "https://www.nasa.gov/feed/",
    "Ars Technica": "https://feeds.arstechnica.com/arstechnica/index",
    "NASASpaceflight": "https://www.nasaspaceflight.com/feed/",
    "Spaceflight Now": "https://spaceflightnow.com/feed/",
    "Everyday Astronaut": "https://everydayastronaut.com/feed/",
}
SPACE_TRUSTED = TRUSTED | set(SPACE_FEEDS) | {
    "SpaceX", "Teslarati", "Space Explored", "CBS News", "ABC News", "NBC News"
}
STARSHIP_MATCH = re.compile(r"\b(?:starship|super\s*heavy|starbase|flight\s*16|ift[- ]?16|mechazilla)\b", re.I)
FORBIDDEN_12H = re.compile(r"12\s*HOUR\s*UPDATE|(?:12|പന്ത്രണ്ട്)\s*മണിക്കൂറ(?:ിനുള്ള|ിനക)", re.I)
MAX_AGE_HOURS = 36

MILESTONE_PATTERNS = [
    ("Launch Window & Countdown", re.compile(r"\b(?:launch window|propellant load|fueling|t-minus|countdown|cryo)\b", re.I)),
    ("Liftoff", re.compile(r"\b(?:liftoff|lift[- ]?off|blasts? off|lifted off|cleared the tower|launched)\b", re.I)),
    ("Max-Q", re.compile(r"\b(?:max[- ]?q|maximum dynamic pressure)\b", re.I)),
    ("Stage Separation & Hot-Staging", re.compile(r"\b(?:stage separation|hot[- ]?stag\w*|meco)\b", re.I)),
    ("Booster Catch / Landing", re.compile(r"\b(?:booster catch|mechazilla|chopsticks|booster (?:caught|landed|splashdown|touchdown))\b", re.I)),
    ("Ship Ascent & Orbit", re.compile(r"\b(?:seco|orbital insertion|orbit(?:al)?|ship (?:reached|enters?) orbit|upper stage burn)\b", re.I)),
    ("Starlink Payload Deploy", re.compile(r"\b(?:starlink deploy\w*|payload deploy\w*|pez dispenser|simulators? deployed)\b", re.I)),
    ("Re-entry & Ship Catch / Landing", re.compile(r"\b(?:re-?entry|heat shield|ship (?:catch|caught|landed|splashdown|touchdown)|starship (?:caught|landed|splashdown))\b", re.I)),
    ("Hold / Scrub / Delay", re.compile(r"\b(?:scrub(?:bed|s)?|launch hold|delayed|postponed|aborted|standing down)\b", re.I)),
]

PHONETICS_RULES = """BROADCAST MALAYALAM STYLE & PRONUNCIATION RULES:
- Energetic, natural, crisp spoken Kerala Malayalam like a charismatic TV/YouTube tech anchor talking directly to viewers in Kerala and the Gulf — NEVER stiff, bookish, or robotic word-for-word translation.
- STRICT NO-FILLER RULE: NEVER repeat filler words like "നന്ദി", "സന്തോഷം", "കൂട്ടുകാരെ", or "സ്വാഗതം" between segments, chapters, or sentences. Keep transitions crisp, natural, and journalistic.
- Use short, punchy sentences with natural breath pauses (..., ! ,) so ml-IN-Chirp3-HD-Puck sounds lively and effortless.
- Strictly NEVER write "12-hour", "12 HOUR UPDATE", "12 മണിക്കൂറിനുള്ളിൽ", or "12 മണിക്കൂറിനകം".
- Only Malayalam letters in narration (plus digits for real technical counts/data like 33, 120, 70).
- Keep English terms, models & acronyms in clean ENGLISH pronunciation written in Malayalam script (never Malayalam counting words for models):
  Starship = സ്റ്റാർഷിപ്പ്, Super Heavy = സൂപ്പർ ഹെവി, Raptor = റാപ്റ്റർ, Starlink = സ്റ്റാർലിങ്ക്,
  Booster Catch = ബൂസ്റ്റർ ക്യാച്ച്, V3 = വി ത്രീ, Flight 16 = ഫ്ലൈറ്റ് സിക്സ്റ്റീൻ,
  Orbital = ഓർബിറ്റൽ, Ship = ഷിപ്പ്, SpaceX = സ്പേസ് എക്സ്, Starbase = സ്റ്റാർബേസ്,
  Mechazilla = മെക്കാസില്ല, Max-Q = മാക്സ് ക്യൂ, SECO = സെക്കോ, OLED = ഓഎൽഇഡി,
  NASA = നാസ, Artemis = ആർട്ടെമിസ്, Liftoff = ലിഫ്റ്റ്ഓഫ്, Hot-Staging = ഹോട്ട് സ്റ്റേജിങ്.
- Every factual claim, milestone, and number MUST come strictly from the verified facts below — NEVER invent liftoff, catch, or failure if not confirmed in the facts.
- If the launch is still in countdown, hold, or scrub, report that exact verified status clearly and transparently.
"""

BILINGUAL_BASE_TAGS = [
    "SpaceX", "Starship Flight 16", "Starship Flight 16 Malayalam", "SpaceX Malayalam",
    "Starship Launch Malayalam", "Super Heavy Booster Catch", "Starlink", "Space News Malayalam",
    "Malayalam Tech News", "Tech News Malayalam", "സ്റ്റാർഷിപ്പ് ഫ്ലൈറ്റ് 16",
    "സ്പേസ് എക്സ് മലയാളം", "ടെക് വാർത്ത",
]
BILINGUAL_IG_HASHTAGS = (
    "#SpaceX #Starship #StarshipFlight16 #StarshipMalayalam #SpaceXMalayalam "
    "#MalayalamTech #TechNewsMalayalam #സ്റ്റാർഷിപ്പ് #സ്പേസ്എക്സ് #ടെക്വാർത്ത"
)

SHORT_LENGTH = (760, 920)
HIGHLIGHT_TARGET = (550, 625)  # ~9m10s to 10m25s target (~10 minutes)
TEMPO_LIMIT = 1.12

PHASE_CONFIG = {
    "opening": {
        "default_title": "SpaceX Starship Flight 16 Update Malayalam | Liftoff & Booster Catch Highlights",
        "seo_prefix": "SpaceX Starship Flight 16 Malayalam Highlights — Countdown, Liftoff, Stage Separation & Super Heavy Booster Catch.",
        "seo_ml": "സ്പേസ് എക്സ് സ്റ്റാർഷിപ്പ് ഫ്ലൈറ്റ് 16 ലൈവ് ലോഞ്ച് വിശേഷങ്ങൾ, ലിഫ്റ്റ്ഓഫ്, ഹോട്ട് സ്റ്റേജിങ്, സൂപ്പർ ഹെവി ബൂസ്റ്റർ ക്യാച്ച് സമ്പൂർണ മലയാളം റിപ്പോർട്ട്.",
        "chapters": [
            ("Mission Overview & V3 Upgrades", "Starship Flight 16 mission overview, Super Heavy V3 booster upgrades, Raptor improvements, and why tonight is historic"),
            ("Starbase Countdown & Launch Window", "Starbase Texas launch window opening at 12:00 AM Qatar / 2:30 AM IST, propellant load, and final countdown checks"),
            ("Liftoff & All 33 Raptor Engines", "Ignition sequence, all 33 Raptor engines roaring to life, tower clearance, and initial ascent"),
            ("Max-Q & Supersonic Climb", "Passing Max-Q aerodynamic stress, flight telemetry, and climbing toward the edge of space"),
            ("Hot-Staging & Stage Separation", "Hot-staging ring ignition, clean separation of Starship Ship from Super Heavy booster"),
            ("Super Heavy Booster Catch", "Boostback burn, supersonic descent, grid fins guidance, and Mechazilla chopsticks Booster Catch / recovery outcome"),
            ("Ship Upper Stage & Initial Orbit", "Ship Raptor engines firing cleanly toward orbital velocity and live trajectory status from the opening 30 minutes"),
            ("What Happens Next in Orbit", "Preview of the orbital phase, Starlink objectives, our 3:00 AM Qatar Orbital Highlight video, and tomorrow's Ship Landing Live"),
        ],
    },
    "orbital": {
        "default_title": "SpaceX Starship Flight 16 Orbital Update Malayalam | Ship Orbit & Mission Highlights",
        "seo_prefix": "SpaceX Starship Flight 16 Orbital Phase Malayalam Highlights — Ship Orbit, Systems Checks, Starlink & Re-entry Prep.",
        "seo_ml": "സ്പേസ് എക്സ് സ്റ്റാർഷിപ്പ് ഫ്ലൈറ്റ് 16 ഓർബിറ്റൽ ഘട്ടം, ഷിപ്പ് അപ്ഡേറ്റുകൾ, സ്റ്റാർലിങ്ക് ദൗത്യം, നാളത്തെ ലാൻഡിങ് വിശേഷങ്ങൾ മലയാളത്തിൽ.",
        "chapters": [
            ("Orbital Window Recap & Live Status", "Verified developments from 12:30 AM to 3:00 AM Qatar (3:00 AM to 5:30 AM IST) without repeating the opening video"),
            ("Ship Ascent, SECO & Orbital Track", "Main engine cutoff (SECO), stable orbital coast phase, and real-time Ship telemetry checks"),
            ("In-Space Raptor Relight & Avionics", "In-space engine tests, attitude control, cryogenic propellant transfer & thermal systems in orbit"),
            ("Starlink Payload & Satellite Tech", "Starship Starlink payload bay objectives and how V3 scales next-gen satellite internet for Kerala, India & the Gulf"),
            ("Heat Shield & Re-entry Preparation", "Upgraded thermal protection tiles and engineering preparations ahead of atmospheric re-entry"),
            ("Flight 16 Engineering Takeaways", "Key technical breakthroughs and lessons learned from tonight's Flight 16 orbital performance so far"),
            ("NASA Artemis, Moon & Mars Impact", "How Starship Flight 16 accelerates NASA Artemis lunar missions and fully reusable interplanetary transport"),
            ("Ship Landing Live Preview (Dec 21)", "Countdown to tomorrow evening's final Ship Landing phase (~10:32 PM Qatar / 1:02 AM IST) live on @technewtrendml"),
        ],
    },
}


class TelegramAlert(BaseModel):
    headline: str
    bullets: list[str]
    english_summary: str


class ShortUpdate(BaseModel):
    title: str
    headline: str
    hook: str
    body: str
    outro: str
    telegram_bullets: list[str]
    english_summary: str
    caption: str
    hashtags: str
    names: list[Name]


class ChapterScript(BaseModel):
    chapter: str
    narration: str
    names: list[Name]


class HighlightPartA(BaseModel):
    title: str
    description: str
    tags: list[str]
    intro: str
    chapters: list[ChapterScript]


class HighlightPartB(BaseModel):
    chapters: list[ChapterScript]
    outro: str
    english_summary: str


# ---------------------------------------------------------------- state & deduplication

def load_state(path: Path | None = None) -> dict:
    target = path or STATE_FILE
    blank = {"event": "SpaceX Starship Flight 16", "seen_urls": [], "seen_headlines": [],
             "milestones": [], "updates": [], "articles": [], "phases": {}}
    if not target.exists():
        return blank
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for key, default in blank.items():
                data.setdefault(key, default if not isinstance(default, (list, dict)) else type(default)())
            return data
    except ValueError:
        pass
    return blank


def save_state(state: dict, path: Path | None = None) -> None:
    write_json(path or STATE_FILE, state)


def detect_milestones(text: str) -> list[str]:
    return [name for name, pattern in MILESTONE_PATTERNS if pattern.search(text or "")]


def _plain(markup: str) -> str:
    return BeautifulSoup(markup or "", "html.parser").get_text(" ", strip=True)


def _parse_starship_feed(content: bytes, source: str, now: float) -> list[dict]:
    feed = feedparser.parse(content)
    items = []
    for entry in feed.entries:
        published = entry.get("published_parsed") or entry.get("updated_parsed")
        if not published or not entry.get("link"):
            continue
        when = calendar.timegm(published)
        age_hours = (now - when) / 3600
        if age_hours > MAX_AGE_HOURS or age_hours < -0.5:
            continue
        publisher = source or (entry.get("source") or {}).get("title", "")
        title = _plain(entry.get("title", ""))
        if publisher and title.endswith(f" - {publisher}"):
            title = title[:-len(publisher) - 3].strip()
        if not title or publisher not in SPACE_TRUSTED:
            continue
        body = _plain((entry.get("content") or [{}])[0].get("value") or entry.get("summary", ""))
        if not STARSHIP_MATCH.search(f"{title} {body[:300]}"):
            continue
        items.append({
            "title": title,
            "url": entry.link,
            "source": publisher,
            "category": "science",
            "subject": "SpaceX Starship",
            "published_ts": when,
            "age_hours": round(max(0.0, age_hours), 2),
            "summary": body[:1200],
            "text": body[:MAX_TEXT],
            "readable": bool(source),
        })
    return items


def fetch_starship_articles() -> list[dict]:
    """Fetch fresh, trusted SpaceX Starship Flight 16 articles and live updates."""
    now = time.time()
    queries = [
        ("GoogleNews-F16", f"{GOOGLE_URL}?q={quote('SpaceX Starship Flight 16')}&hl=en-US&gl=US&ceid=US:en"),
        ("GoogleNews-Launch", f"{GOOGLE_URL}?q={quote('SpaceX Starship launch Starbase')}&hl=en-US&gl=US&ceid=US:en"),
    ]
    sources = [(name, url, name) for name, url in SPACE_FEEDS.items()] + [
        (tag, url, "") for tag, url in queries
    ]

    def grab(item):
        _, url, publisher = item
        try:
            response = requests.get(url, headers=HEADERS, timeout=20)
            response.raise_for_status()
            return _parse_starship_feed(response.content, publisher, now)
        except requests.RequestException:
            return []

    found, seen_urls, seen_titles = [], set(), []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for batch in pool.map(grab, sources):
            for article in batch:
                key = plain_url(article["url"])
                if key in seen_urls or any(same_story(article["title"], t) for t in seen_titles):
                    continue
                seen_urls.add(key)
                seen_titles.append(article["title"])
                found.append(article)
    found.sort(key=lambda a: (0 if re.search(r"flight\s*16|ift[- ]?16", a["title"], re.I) else 1, a["age_hours"]))
    top = found[:8]
    with ThreadPoolExecutor(max_workers=4) as pool:
        texts = list(pool.map(lambda a: read_story(a) if len(a.get("text", "")) < 600 else a["text"], top))
    for article, text in zip(top, texts):
        if text:
            article["text"] = text[:MAX_TEXT]
    return top


def filter_fresh_updates(articles: list[dict], state: dict) -> tuple[list[dict], list[str]]:
    """Return unseen articles and newly detected milestones compared to saved launch-night state."""
    seen_urls = set(state.get("seen_urls", []))
    seen_headlines = list(state.get("seen_headlines", []))
    seen_milestones = set(state.get("milestones", []))
    fresh = [a for a in articles
             if plain_url(a["url"]) not in seen_urls
             and not any(same_story(a["title"], old) for old in seen_headlines)]
    combined_text = " ".join(f"{a['title']} {a.get('text', '')[:1200]}" for a in (fresh or articles[:3]))
    new_milestones = [m for m in detect_milestones(combined_text) if m not in seen_milestones]
    return fresh, new_milestones


def baseline_context() -> dict:
    """Verified baseline mission context used alongside live articles."""
    return {
        "title": "SpaceX Starship Flight 16 Launch & Orbital Mission from Starbase Texas",
        "url": "https://www.youtube.com/watch?v=Bl1tKGZzPvk",
        "source": "SpaceX",
        "category": "science",
        "subject": "SpaceX Starship",
        "age_hours": 0.0,
        "readable": False,
        "text": (
            "SpaceX Starship Flight 16 launch window from Starbase, Texas (starting ~12:00 AM Qatar / "
            "2:30 AM IST on December 21, 2026), with final Ship Landing scheduled ~10:32 PM Qatar / "
            "1:02 AM IST on December 21–22. Starship pairs the Super Heavy V3 booster powered by 33 Raptor "
            "engines with the Starship upper stage Ship. Key milestones include Countdown, Liftoff, Max-Q, "
            "Stage Separation (Hot-Staging), Super Heavy Booster Catch on the Mechazilla chopsticks, "
            "Ship Orbital insertion (SECO), Starlink payload demonstration, hypersonic re-entry heat shield "
            "testing, and Ship Catch / Landing recovery."
        ),
    }


# ---------------------------------------------------------------- bilingual search-first SEO

def seo_title(raw_title: str, default_title: str) -> str:
    """Ensure title is <100 chars and starts with searchable English SpaceX Starship Flight 16 keyword."""
    title = _clean(raw_title or "")
    if not title or not re.match(r"^SpaceX\s+Starship\s+Flight\s+16", title, re.I):
        title = default_title
    return title[:98].rstrip(" |,-:")


def seo_description(prefix_en: str, prefix_ml: str, body: str) -> str:
    """Build bilingual search-first YouTube description with @technewtrendml Telegram alert link."""
    parts = [
        prefix_en.strip(),
        prefix_ml.strip(),
        _clean(body or ""),
        f"🔔 Real-time Malayalam Tech & Space Alerts on Telegram (@technewtrendml): {TELEGRAM_LINK}",
    ]
    return "\n\n".join(p for p in parts if p)


# ---------------------------------------------------------------- public-domain & CC media only

def find_nasa_images(query: str = "SpaceX Starship", limit: int = 8) -> list[dict]:
    """Official NASA Image & Video Library (Public Domain, zero API key)."""
    try:
        response = requests.get(NASA_SEARCH_URL, params={"q": query, "media_type": "image"},
                                headers=ARTICLE_HEADERS, timeout=20)
        response.raise_for_status()
        items = (response.json().get("collection") or {}).get("items") or []
    except (requests.RequestException, ValueError):
        return []
    results = []
    for item in items:
        data = (item.get("data") or [{}])[0]
        title = (data.get("title") or "NASA SpaceX Starship").strip()
        nasa_id = (data.get("nasa_id") or "").strip()
        links = item.get("links") or []
        href = next((l.get("href") for l in links if l.get("render") == "image" or l.get("rel") == "preview"), "")
        if not href or is_generic_logo(href, title):
            continue
        best_url = re.sub(r"~thumb(\.\w+)$", r"~large\1", href)
        results.append({
            "id": f"nasa-{hashlib.sha1((nasa_id or best_url).encode()).hexdigest()[:10]}",
            "url": best_url,
            "fallback_url": href,
            "headers": ARTICLE_HEADERS,
            "credit": f"Image: {title[:60]} – NASA (Public Domain)",
        })
        if len(results) >= limit:
            break
    return results


def find_spacex_flickr_images(limit: int = 8) -> list[dict]:
    """Official SpaceX Flickr stream (CC0 / Public Domain, zero API key)."""
    try:
        response = requests.get(
            SPACEX_FLICKR_URL,
            params={"id": SPACEX_FLICKR_ID, "format": "json", "nojsoncallback": "1"},
            headers=ARTICLE_HEADERS, timeout=20,
        )
        response.raise_for_status()
        items = response.json().get("items") or []
    except (requests.RequestException, ValueError):
        return []
    results = []
    for item in items:
        title = (item.get("title") or "SpaceX Launch").strip()
        small_url = (item.get("media") or {}).get("m") or ""
        if not small_url or is_generic_logo(small_url, title):
            continue
        hd_url = re.sub(r"_m(\.\w+)$", r"_b\1", small_url)
        results.append({
            "id": f"spacex-flickr-{hashlib.sha1(hd_url.encode()).hexdigest()[:10]}",
            "url": hd_url,
            "fallback_url": small_url,
            "headers": ARTICLE_HEADERS,
            "credit": f"Photo: {title[:60]} – SpaceX (CC0 Public Domain)",
        })
        if len(results) >= limit:
            break
    results.sort(key=lambda c: 0 if re.search(r"starship|super heavy|starbase|raptor", c["credit"], re.I) else 1)
    return results


def _download_pd_photo_clip(clip: dict, path: Path, zoom_in: bool = True) -> None:
    headers = clip.get("headers") or ARTICLE_HEADERS
    last_error = None
    for url in dict.fromkeys(u for u in (clip.get("url"), clip.get("fallback_url")) if u):
        try:
            response = requests.get(url, headers=headers, timeout=30)
            response.raise_for_status()
            photo = validate_photo(response.content)
            _photo_to_clip(photo, path, zoom_in=zoom_in)
            return
        except (requests.RequestException, PipelineError) as error:
            last_error = error
    raise PipelineError(f"official photo could not be rendered ({last_error})")


def download_starship_media(story_count: int, clips_needed: int = 6) -> list[list[dict]]:
    """Fetch official Public Domain / CC SpaceX Starship clips (NASA, SpaceX Flickr, Wikimedia Commons).
    Never uses generic Pixabay/Pexels stock footage or copyrighted third-party video restreams.
    """
    folder = WORK_DIR / "starship_media"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    candidates = []
    nasa = find_nasa_images("SpaceX Starship", limit=12)
    try:
        wiki = find_wikimedia_images("SpaceX Starship")[:8]
    except (requests.RequestException, PipelineError):
        wiki = []
    spacex = find_spacex_flickr_images(limit=8)
    for bucket_idx in range(max(len(nasa), len(wiki), len(spacex))):
        for bucket in (nasa, wiki, spacex):
            if bucket_idx < len(bucket):
                candidates.append(bucket[bucket_idx])

    rendered, seen_ids = [], set()
    for candidate in candidates:
        if len(rendered) >= clips_needed:
            break
        if candidate["id"] in seen_ids:
            continue
        seen_ids.add(candidate["id"])
        clip_path = folder / f"starship_{len(rendered):02d}.mp4"
        try:
            _download_pd_photo_clip(candidate, clip_path, zoom_in=(len(rendered) % 2 == 0))
            rendered.append({"path": clip_path, "credit": candidate["credit"]})
        except PipelineError as error:
            print(f"    {candidate['id']} skipped ({str(error)[:90]})")
            clip_path.unlink(missing_ok=True)

    if not rendered:
        rendered = [{"path": brand_clip(), "credit": ""}]
    print(f"  Official Public-Domain/CC Starship clips ready: {len(rendered)}")
    result = []
    for idx in range(story_count):
        if len(rendered) == 1:
            result.append(list(rendered))
        else:
            start = (idx * 2) % len(rendered)
            result.append([rendered[start], rendered[(start + 1) % len(rendered)]])
    return result


# ---------------------------------------------------------------- script writing (Gemini + Groq fallback)

def _clean_text(text: str) -> str:
    cleaned = _clean(text)
    if FORBIDDEN_12H.search(cleaned):
        raise ValueError("contains forbidden 12-hour phrasing")
    return cleaned


def _format_facts(articles: list[dict], timeline: list[dict]) -> str:
    blocks = []
    if timeline:
        blocks.append("EARLIER VERIFIED TIMELINE TONIGHT:\n" + "\n".join(
            f"- [{u.get('slot', '')}] ({', '.join(u.get('milestones', [])) or 'Update'}): {u.get('english_summary', '')}"
            for u in timeline[-8:]
        ))
    for i, a in enumerate(articles[:6], 1):
        blocks.append(f"SOURCE {i} ({a['source']}, {a.get('age_hours', 0)}h ago): {a['title']}\n{a.get('text', '')[:1600]}")
    return "\n\n".join(blocks)


def generate_telegram_alert(writer: Writer, articles: list[dict], new_milestones: list[str],
                            state: dict, slot: str) -> tuple[str, str]:
    """Generate a crisp Malayalam milestone alert for @technewtrendml_bot (uses zero YouTube quota)."""
    sources = articles[:3] or [baseline_context()]
    already = " | ".join(u.get("english_summary", "") for u in state.get("updates", [])[-5:]) or "none yet"
    facts_text = baseline_context()["text"] + "\n\n" + _format_facts(sources, state.get("updates", []))
    prompt = f"""You are the Malayalam space & tech anchor of "@technewtrendml".
Write a crisp real-time Telegram Milestone Update for SpaceX Starship Flight 16 (slot: {slot}).

{PHONETICS_RULES}

ALREADY SENT TO TELEGRAM (DO NOT REPEAT):
{already}

NEW MILESTONES DETECTED: {", ".join(new_milestones) or "Mission Status Update"}

VERIFIED FACTS:
{facts_text}

Return JSON with:
- headline: short bilingual headline (English event + crisp Malayalam hook, <= 85 chars)
- bullets: 3 to 4 crisp, lively Malayalam bullet points covering ONLY the newest verified milestones/status
- english_summary: 1 to 2 concise English sentences summarizing what was reported (for deduplication)
"""
    again, last_error = "", None
    for attempt in range(3):
        raw = writer.reply(prompt + again, TelegramAlert, rounds=1 if attempt < 2 else 2)
        try:
            parsed = TelegramAlert.model_validate_json(_json_object(raw))
            bullets = "\n".join(f"• {_clean_text(b)}" for b in parsed.bullets[:4])
            milestone_line = f"🚀 Milestones: {', '.join(new_milestones)}\n" if new_milestones else ""
            msg = (
                f"🔴 SPACEX STARSHIP FLIGHT 16 — {slot}\n"
                f"{_clean_text(parsed.headline)}\n"
                f"{milestone_line}\n{bullets}\n\n"
                f"📰 Source: {sources[0]['source']} ({sources[0]['url']})\n"
                f"📺 Watch 10-Min Highlights on @technewtrendml"
            )
            return msg, parsed.english_summary.strip()
        except ValueError as error:
            last_error = error
            again = f"\nFix validation issue: {error}"
    raise PipelineError(f"Could not write Starship Telegram alert: {last_error}")


def generate_update_script(writer: Writer, articles: list[dict], new_milestones: list[str],
                           state: dict, slot: str) -> tuple[dict, str, str]:
    """Generate a 45-55s Malayalam Breaking Update Short + Telegram alert from verified new facts."""
    sources = articles[:3] or [baseline_context()]
    already = " | ".join(u.get("english_summary", "") for u in state.get("updates", [])[-5:]) or "none yet"
    facts_text = baseline_context()["text"] + "\n\n" + _format_facts(sources, state.get("updates", []))
    prompt = f"""You are the lead Malayalam tech & space anchor of "@technewtrendml".
Write a crisp BREAKING UPDATE Short for SpaceX Starship Flight 16 (slot: {slot}).

{PHONETICS_RULES}

ALREADY COVERED IN EARLIER UPDATES (DO NOT REPEAT THESE POINTS):
{already}

NEW MILESTONES DETECTED: {", ".join(new_milestones) or "Live Window Status / Technical Update"}

VERIFIED FACTS:
{facts_text}

Return JSON with:
- title: bilingual search-first title (<85 chars) starting with "SpaceX Starship Flight 16" + English keyword + concise Malayalam hook
- headline: short English banner text (<= 36 chars, e.g. "SPACEX STARSHIP FLIGHT 16")
- hook: 120 to 190 Malayalam characters exciting breaking opening
- body: 500 to 620 Malayalam characters covering ONLY the newest verified developments & milestones
- outro: 90 to 150 Malayalam characters punchy closing inviting viewers to subscribe to @technewtrendml
- telegram_bullets: 3 to 4 short, crisp Malayalam bullet points summarizing the newest verified events
- english_summary: 1 to 2 concise English sentences summarizing what this update covered (for deduplication)
- caption: bilingual English + Malayalam search-friendly description (2-3 sentences)
- hashtags: "#SpaceX #Starship #StarshipFlight16 #MalayalamTech #TechNewsMalayalam"
- names: list of {{screen, spoken}} pairs for brand/model names used in narration
"""
    again, last_error = "", None
    for attempt in range(4):
        raw = writer.reply(prompt + again, ShortUpdate, rounds=1 if attempt < 2 else 2)
        try:
            parsed = ShortUpdate.model_validate_json(_json_object(raw))
            hook, body, outro = _clean_text(parsed.hook), _clean_text(parsed.body), _clean_text(parsed.outro)
            total = len(hook) + len(body) + len(outro)
            if not SHORT_LENGTH[0] * 0.8 <= total <= SHORT_LENGTH[1] * 1.25:
                raise ValueError(f"total spoken length {total} chars is outside {SHORT_LENGTH[0]}-{SHORT_LENGTH[1]}")
            sections = [
                _section(0, hook, facts_text, "hook", parsed.names),
                _section(0, body, facts_text, "body", parsed.names),
                _section(None, outro, facts_text, "outro", parsed.names),
            ]
            stories = [{
                "title": sources[0]["title"],
                "url": sources[0]["url"],
                "source": sources[0]["source"],
                "category": "science",
                "subject": "SpaceX Starship",
                "more_sources": [{"source": s["source"], "url": s["url"]} for s in sources[1:]],
            }]
            caption = seo_description(
                "SpaceX Starship Flight 16 Breaking Update Malayalam.",
                "സ്പേസ് എക്സ് സ്റ്റാർഷിപ്പ് ഫ്ലൈറ്റ് 16 ഏറ്റവും പുതിയ അപ്ഡേറ്റ് മലയാളത്തിൽ.",
                parsed.caption,
            )
            hashtags = " ".join(dict.fromkeys([*(parsed.hashtags or "").split(), *BILINGUAL_IG_HASHTAGS.split()]))
            script = {
                "breaking": True,
                "allow_repeat": True,
                "stories": stories,
                "ig_script": {
                    "title": seo_title(parsed.title, "SpaceX Starship Flight 16 Update Malayalam | Breaking Highlights")[:85],
                    "headline": parsed.headline[:40],
                    "caption": caption,
                    "hashtags": hashtags,
                    "sections": sections,
                },
            }
            milestone_line = f"🚀 Milestones: {', '.join(new_milestones)}\n" if new_milestones else ""
            bullets = "\n".join(f"• {_clean_text(b)}" for b in parsed.telegram_bullets[:4])
            tg_msg = (
                f"🔴 SPACEX STARSHIP FLIGHT 16 — {slot} UPDATE\n"
                f"{milestone_line}\n{bullets}\n\n"
                f"📰 Source: {sources[0]['source']} ({sources[0]['url']})"
            )
            return script, tg_msg, parsed.english_summary.strip()
        except ValueError as error:
            last_error = error
            again = f"\nYour previous JSON failed validation: {error}. Fix ONLY what failed."
    raise PipelineError(f"Could not write Starship update script: {last_error}")


def generate_highlight_script(writer: Writer, articles: list[dict], state: dict,
                              phase: str = "opening") -> tuple[dict, str]:
    """Generate a full ~10-minute (550-625s) 8-chapter Malayalam Highlight script with Bilingual SEO."""
    cfg = PHASE_CONFIG.get(phase, PHASE_CONFIG["opening"])
    sources = articles[:6] or [baseline_context()]
    facts_text = baseline_context()["text"] + "\n\n" + _format_facts(sources, state.get("updates", []))
    prev_phases = "\n".join(
        f"- Previous video ({k}): {v.get('english_summary', '')}"
        for k, v in (state.get("phases") or {}).items() if k != phase and v.get("english_summary")
    ) or "none yet"
    part_a_chapters = cfg["chapters"][:4]
    part_b_chapters = cfg["chapters"][4:]

    prompt_a = f"""You are the lead Malayalam tech & space anchor of "@technewtrendml".
Write PART 1 (Intro + Chapters 1 to 4) of a full 10-minute Malayalam Highlight Special covering
SpaceX Starship Flight 16 — PHASE: {phase.upper()}.

{PHONETICS_RULES}

ALREADY COVERED IN EARLIER HIGHLIGHT VIDEO (DO NOT REPEAT):
{prev_phases}

VERIFIED FACTS & TONIGHT'S TIMELINE:
{facts_text}

BILINGUAL SEARCH-FIRST SEO:
- title: MUST be under 95 chars and start with "SpaceX Starship Flight 16" + exact English search keyword + concise Malayalam hook
  (e.g. "{cfg['default_title']}").
- description: 3 to 4 crisp sentences blending English + Malayalam search keywords summarizing this {phase} phase.
- tags: 6 to 10 bilingual English, Manglish & Malayalam tags.

CHAPTERS TO WRITE IN PART 1 (in exact order):
{chr(10).join(f'{i}. {title}: {desc}' for i, (title, desc) in enumerate(part_a_chapters, 1))}

LENGTH TARGET (CRITICAL for 10-minute total runtime):
- intro: 300 to 420 Malayalam characters (crisp, energetic journalistic opening to Starship Flight 16 {phase} highlights — no repetitive greetings or filler words).
- EACH of the 4 chapters: 1050 to 1250 Malayalam characters of lively, punchy spoken Malayalam.
- chapter titles MUST stay crisp English (<= 42 chars).

Return JSON matching HighlightPartA schema.
"""
    part_a, sections_a, again = None, [], ""
    for attempt in range(4):
        raw = writer.reply(prompt_a + again, HighlightPartA, rounds=1 if attempt < 2 else 2)
        try:
            candidate = HighlightPartA.model_validate_json(_json_object(raw))
            if len(candidate.chapters) != 4:
                raise ValueError(f"expected 4 chapters in Part 1, got {len(candidate.chapters)}")
            intro_sec = _section(None, _clean_text(candidate.intro), facts_text, "intro", [])
            built_a = [intro_sec]
            for idx, ch in enumerate(candidate.chapters):
                text = _clean_text(ch.narration)
                if not 750 <= len(text) <= 1600:
                    raise ValueError(f"chapter {idx + 1} length {len(text)} outside 750-1600")
                sec = _section(idx, text, facts_text, f"chapter_{idx + 1}", ch.names)
                sec["chapter"] = ch.chapter[:45]
                sec["headline"] = "STARSHIP FLIGHT 16"
                built_a.append(sec)
            part_a, sections_a = candidate, built_a
            break
        except ValueError as error:
            again = f"\nFix validation issue (keep all spoken text in Malayalam letters with digits for counts/specs): {error}"
    if not part_a:
        raise PipelineError(f"Could not generate Part 1 of Starship Flight 16 ({phase}) Highlight")

    recap_a = "; ".join(f"{c.chapter}: {c.narration[:140]}" for c in part_a.chapters)
    prompt_b = f"""You are the lead Malayalam tech & space anchor of "@technewtrendml".
Continue seamlessly with PART 2 (Chapters 5 to 8 + Outro) of the 10-minute SpaceX Starship Flight 16 ({phase.upper()}) Highlight.

{PHONETICS_RULES}

ALREADY TOLD IN PART 1 (do not repeat):
{recap_a}

VERIFIED FACTS & TONIGHT'S TIMELINE:
{facts_text}

CHAPTERS TO WRITE IN PART 2 (in exact order):
{chr(10).join(f'{i}. {title}: {desc}' for i, (title, desc) in enumerate(part_b_chapters, 5))}

LENGTH TARGET (CRITICAL for 10-minute total runtime):
- EACH of the 4 chapters: 1050 to 1250 Malayalam characters of lively, punchy spoken Malayalam.
- outro: 300 to 420 Malayalam characters inviting viewers to comment, join our @technewtrendml Telegram alerts, and subscribe.
- english_summary: 2 concise English sentences summarizing what this {phase} highlight covered (for deduplication).
- chapter titles MUST stay crisp English (<= 42 chars).

Return JSON matching HighlightPartB schema.
"""
    part_b, sections_b, again = None, [], ""
    for attempt in range(4):
        raw = writer.reply(prompt_b + again, HighlightPartB, rounds=1 if attempt < 2 else 2)
        try:
            candidate = HighlightPartB.model_validate_json(_json_object(raw))
            if len(candidate.chapters) != 4:
                raise ValueError(f"expected 4 chapters in Part 2, got {len(candidate.chapters)}")
            built_b = []
            for idx, ch in enumerate(candidate.chapters):
                text = _clean_text(ch.narration)
                if not 750 <= len(text) <= 1600:
                    raise ValueError(f"chapter {idx + 5} length {len(text)} outside 750-1600")
                sec = _section(idx + 4, text, facts_text, f"chapter_{idx + 5}", ch.names)
                sec["chapter"] = ch.chapter[:45]
                sec["headline"] = "STARSHIP FLIGHT 16"
                built_b.append(sec)
            outro_sec = _section(None, _clean_text(candidate.outro), facts_text, "outro", [])
            outro_sec["chapter"] = "Subscribe & Final Thoughts"
            built_b.append(outro_sec)
            part_b, sections_b = candidate, built_b
            break
        except ValueError as error:
            again = f"\nFix validation issue (keep all spoken text in Malayalam letters with digits for counts/specs): {error}"
    if not part_b:
        raise PipelineError(f"Could not generate Part 2 of Starship Flight 16 ({phase}) Highlight")

    all_chapters = [*part_a.chapters, *part_b.chapters]
    stories = []
    for idx, _ in enumerate(all_chapters):
        src = sources[idx % len(sources)]
        stories.append({
            "title": src["title"],
            "url": src["url"],
            "source": src["source"],
            "category": "science",
            "subject": "SpaceX Starship",
            "more_sources": [{"source": s["source"], "url": s["url"]} for s in sources if s["url"] != src["url"]][:3] if idx == 0 else [],
        })
    sections = [*sections_a, *sections_b]

    script = {
        "breaking": False,
        "highlight": True,
        "allow_repeat": True,
        "stories": stories,
        "yt_script": {
            "title": seo_title(part_a.title, cfg["default_title"]),
            "description": seo_description(cfg["seo_prefix"], cfg["seo_ml"], part_a.description),
            "tags": list(dict.fromkeys([*(part_a.tags or []), *BILINGUAL_BASE_TAGS])),
            "sections": sections,
        },
    }
    return script, part_b.english_summary.strip()


# ---------------------------------------------------------------- voice, render & publish

def record_voice(script: dict, name: str, limits: tuple[int, int]) -> list[dict]:
    key = "ig_script" if name == "reel" else "yt_script"
    parts = create_voice(script[key]["sections"], name, use_cloud=True)
    seconds = video_seconds(parts, name)
    spoken = sum(part["duration"] for part in parts)
    fixed = seconds - spoken
    low, high = limits[0] + 0.5, limits[1] - 0.5
    target = min(high, max(low, seconds))
    if seconds < low and spoken / max(1.0, low - fixed) < 1 / TEMPO_LIMIT:
        target = seconds
    factor = min(TEMPO_LIMIT, max(1 / TEMPO_LIMIT, spoken / max(1.0, target - fixed)))
    if abs(factor - 1) > 0.002:
        change_tempo(parts, factor)
        seconds = video_seconds(parts, name)
    print(f"  Voice duration ({name}): {seconds:.1f}s")
    return parts


def _record_state(state: dict, articles: list[dict], milestones: list[str],
                  slot: str, summary: str, url: str = "") -> None:
    for a in articles:
        u = plain_url(a["url"])
        if u not in state["seen_urls"]:
            state["seen_urls"].append(u)
        if a["title"] not in state["seen_headlines"]:
            state["seen_headlines"].append(a["title"])
        if not any(plain_url(x.get("url", "")) == u for x in state["articles"]):
            state["articles"].append({"title": a["title"], "url": a["url"], "source": a["source"],
                                      "text": a.get("text", "")[:1800]})
    for m in milestones:
        if m not in state["milestones"]:
            state["milestones"].append(m)
    state["updates"].append({
        "slot": slot,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "milestones": milestones,
        "english_summary": summary,
        "youtube_url": url,
    })
    save_state(state)


def run_telegram_alert(slot: str, dry_run: bool) -> int:
    """Real-time Malayalam milestone alert to @technewtrendml_bot (zero YouTube quota used)."""
    print(f"=== SpaceX Starship Flight 16 — Telegram Milestone Alert ({slot}) ===")
    state = load_state()
    articles = fetch_starship_articles()
    fresh, new_milestones = filter_fresh_updates(articles, state)
    print(f"  Articles found: {len(articles)} total, {len(fresh)} new | New milestones: {new_milestones}")
    if state.get("updates") and not fresh and not new_milestones:
        print("  No brand-new developments since previous alert; skipping duplicate Telegram message.")
        return 0
    setting("GEMINI_API_KEY")
    writer = Writer()
    active_articles = fresh or articles[:3] or [baseline_context()]
    tg_msg, summary = generate_telegram_alert(writer, active_articles, new_milestones, state, slot)
    if dry_run:
        print(f"DRY RUN Telegram alert:\n{tg_msg}")
        return 0
    if telegram.connected():
        telegram.send(tg_msg)
    _record_state(state, active_articles, new_milestones, slot, summary)
    return 0


def run_update(slot: str, dry_run: bool) -> int:
    print(f"=== SpaceX Starship Flight 16 — Short Update ({slot}) ===")
    state = load_state()
    articles = fetch_starship_articles()
    fresh, new_milestones = filter_fresh_updates(articles, state)
    print(f"  Articles found: {len(articles)} total, {len(fresh)} new | New milestones: {new_milestones}")
    if state.get("updates") and not fresh and not new_milestones:
        print("  No brand-new developments since previous update; skipping duplicate Short.")
        return 0

    setting("GEMINI_API_KEY")
    writer = Writer()
    active_articles = fresh or articles[:3] or [baseline_context()]
    script, tg_msg, summary = generate_update_script(writer, active_articles, new_milestones, state, slot)

    print("  Recording Malayalam voice (ml-IN-Chirp3-HD-Puck)...")
    parts = record_voice(script, "reel", (45, 55))
    print("  Fetching official Public-Domain / CC SpaceX Starship media...")
    clips = download_starship_media(len(script["stories"]), clips_needed=4)
    script["ig_script"]["credits"] = list(dict.fromkeys(
        c["credit"] for group in clips for c in group if c.get("credit")
    ))
    print("  Rendering 9:16 YouTube Short (clean frame, no subtitles)...")
    path = render_reel(script, parts, clips)
    verify_video(path, "reel", script)
    write_json(SCRIPT_FILE, script)

    yt_url, ig_url = None, None
    if not dry_run:
        sync_history()
        if saved_token() and uploads_today() < DAILY_UPLOADS - 1:
            yt_url = upload_short(script, dry_run=False)
        elif saved_token():
            print(f"  Reserving YouTube quota ({uploads_today()}/{DAILY_UPLOADS}) for scheduled 10-min Highlights.")
        if ig_connected():
            try:
                ig_url = upload_reel(script, dry_run=False)
            except PipelineError as error:
                print(f"  Instagram Reel cross-post skipped: {error}")
        if telegram.connected():
            links = []
            if yt_url:
                links.append(f"▶️ YouTube Short: {yt_url}")
            if ig_url:
                links.append(f"📸 Instagram Reel: {ig_url}")
            footer = "\n\n" + "\n".join(links) if links else "\n\n🎬 10-minute Highlights publishing on @technewtrendml!"
            telegram.send(tg_msg + footer)
        _record_state(state, active_articles, new_milestones, slot, summary, yt_url or ig_url or "")
    else:
        upload_short(script, dry_run=True)
        upload_reel(script, dry_run=True)
        print(f"DRY RUN Telegram message:\n{tg_msg}")
    return 0


def _cross_post_instagram_reel(writer: Writer, articles: list[dict], milestones: list[str],
                               state: dict, slot: str, clips: list[list[dict]], dry_run: bool) -> str | None:
    """Render & cross-post a 9:16 vertical Starship Flight 16 Reel (1080x1920, no subtitles) to Instagram."""
    if not dry_run and not ig_connected():
        return None
    try:
        reel_script, _, _ = generate_update_script(writer, articles[:3], milestones, state, slot)
        reel_parts = record_voice(reel_script, "reel", (45, 55))
        reel_clips = [clips[0]] if clips else download_starship_media(1, clips_needed=4)
        reel_script["ig_script"]["credits"] = list(dict.fromkeys(
            c["credit"] for c in reel_clips[0] if c.get("credit")
        ))
        reel_path = render_reel(reel_script, reel_parts, reel_clips)
        verify_video(reel_path, "reel", reel_script)
        return upload_reel(reel_script, dry_run=dry_run)
    except PipelineError as error:
        print(f"  Instagram Reel cross-post skipped: {error}")
        return None


def run_highlight(slot: str, phase: str, dry_run: bool) -> int:
    print(f"=== SpaceX Starship Flight 16 — 10-Minute Highlight [{phase.upper()}] ({slot}) ===")
    state = load_state()
    live_articles = fetch_starship_articles()
    fresh, new_milestones = filter_fresh_updates(live_articles, state)
    combined, seen = [], set()
    for a in [*live_articles, *state.get("articles", [])]:
        key = plain_url(a.get("url", ""))
        if key and key not in seen:
            seen.add(key)
            combined.append(a)
    if not combined:
        combined = [baseline_context()]

    setting("GEMINI_API_KEY")
    writer = Writer()
    script, summary = generate_highlight_script(writer, combined, state, phase=phase)

    print("  Recording 10-minute Malayalam voice (ml-IN-Chirp3-HD-Puck)...")
    parts = record_voice(script, "bulletin", HIGHLIGHT_TARGET)
    print("  Fetching official Public-Domain / CC SpaceX Starship media library...")
    clips = download_starship_media(len(script["stories"]), clips_needed=12)
    script["yt_script"]["credits"] = list(dict.fromkeys(
        c["credit"] for group in clips for c in group if c.get("credit")
    ))
    print("  Rendering 16:9 1920x1080 Widescreen Highlight Video (clean frame, no subtitles)...")
    path, starts = render_bulletin(script, parts, clips)
    print(f"  Thumbnail: {render_thumbnail(script, clips)}")
    script["yt_script"]["chapters"] = chapters(
        script["yt_script"]["sections"], starts, video_seconds(parts, "bulletin")
    )
    verify_video(path, "bulletin", script)
    write_json(SCRIPT_FILE, script)

    if not dry_run:
        sync_history()
        if saved_token() and uploads_today() < DAILY_UPLOADS:
            yt_url = upload_bulletin(script, dry_run=False)
        else:
            raise PipelineError(f"YouTube quota exhausted ({uploads_today()}/{DAILY_UPLOADS}); highlight saved as artifact")
        ig_url = _cross_post_instagram_reel(writer, combined, new_milestones, state, slot, clips, dry_run=False)
        if telegram.connected():
            label = "OPENING PHASE (Liftoff & Booster Catch)" if phase == "opening" else "ORBITAL PHASE"
            milestones = ", ".join(dict.fromkeys([*state.get("milestones", []), *new_milestones])) or "Full Flight 16 Coverage"
            ig_line = f"\n📸 Instagram Reel: {ig_url}" if ig_url else ""
            telegram.send(
                f"🎬 SPACEX STARSHIP FLIGHT 16 — 10-MIN {label} HIGHLIGHT LIVE!\n"
                f"📌 {script['yt_script']['title']}\n"
                f"🚀 Milestones: {milestones}\n"
                f"▶️ Watch on YouTube: {yt_url}{ig_line}\n"
                f"📺 Channel: @technewtrendml"
            )
        state.setdefault("phases", {})[phase] = {
            "slot": slot,
            "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "youtube_url": yt_url or "",
            "instagram_url": ig_url or "",
            "english_summary": summary,
        }
        _record_state(state, fresh or live_articles[:3], new_milestones, slot, summary, yt_url or "")
    else:
        upload_bulletin(script, dry_run=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="SpaceX Starship Flight 16 automated highlights & Telegram alerts")
    parser.add_argument("--mode", choices=["telegram_alert", "update", "highlight"], required=True)
    parser.add_argument("--phase", choices=["opening", "orbital"], default="opening",
                        help="Which 10-minute highlight phase to generate")
    parser.add_argument("--slot", default="", help="Human-readable time label, e.g. '12:30 AM Qatar'")
    parser.add_argument("--dry-run", action="store_true", help="Render and verify without uploading or sending Telegram")
    options = parser.parse_args()
    slot = options.slot or datetime.now(timezone.utc).strftime("%H:%M UTC")
    try:
        if options.mode == "telegram_alert":
            return run_telegram_alert(slot, options.dry_run)
        if options.mode == "update":
            return run_update(slot, options.dry_run)
        return run_highlight(slot, options.phase, options.dry_run)
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        if not options.dry_run and telegram.connected():
            telegram.send(telegram.failure_message(f"starship_{options.mode}_{options.phase}", str(error)))
        return 1


if __name__ == "__main__":
    sys.exit(main())
