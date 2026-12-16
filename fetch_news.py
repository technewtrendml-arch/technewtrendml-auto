"""Collect the last 12 hours of verified world news in five topics, with the text of each story.

Only publishers named in this file are used, so every story has a known source.

python fetch_news.py          list the fresh stories
python fetch_news.py --sync   merge posted_history.json with the copy on GitHub (GitHub Actions)
"""
import calendar
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlsplit

import feedparser
import requests
from bs4 import BeautifulSoup

from common import POSTED_FILE, RADAR_FILE, ROOT, PipelineError, write_json

# Publisher feeds come first because the story itself can be read there.
# Google News only gives headlines, so it is used when a topic is nearly empty.
CATEGORIES = {
    "mobile": {
        "label": "മൊബൈൽ & ഗാഡ്ജറ്റ്",
        "feeds": {
            "GSMArena": "https://www.gsmarena.com/rss-news-reviews.php3",
            "Android Authority": "https://www.androidauthority.com/feed/",
            "9to5Mac": "https://9to5mac.com/feed/",
            "9to5Google": "https://9to5google.com/feed/",
            "SamMobile": "https://www.sammobile.com/feed/",
        },
        "query": "(smartphone OR iPhone OR Galaxy OR Pixel OR Xiaomi OR Android)",
    },
    "cars": {
        "label": "കാർ & ഇവി",
        "feeds": {
            "CnEVPost": "https://cnevpost.com/feed/",
            "CarNewsChina": "https://carnewschina.com/feed/",
            "Electrek": "https://electrek.co/feed/",
            "Carscoops": "https://www.carscoops.com/feed/",
            "Motor1": "https://www.motor1.com/rss/articles/all/",
            "InsideEVs": "https://insideevs.com/rss/articles/all/",
            "CleanTechnica": "https://cleantechnica.com/feed/",
            "Autocar": "https://www.autocar.co.uk/rss",
        },
        "query": '("electric car" OR EV OR "self-driving" OR "new car" OR Tesla OR BYD)',
    },
    "tech": {
        "label": "ടെക് & എഐ",
        "feeds": {
            "TechCrunch": "https://techcrunch.com/feed/",
            "The Verge": "https://www.theverge.com/rss/index.xml",
            "Ars Technica": "https://feeds.arstechnica.com/arstechnica/index",
            "Engadget": "https://www.engadget.com/rss.xml",
        },
        "query": "(AI OR robot OR Nvidia OR Google OR Microsoft OR OpenAI)",
    },
    "cyber": {
        "label": "സൈബർ സുരക്ഷ",
        "feeds": {
            "BleepingComputer": "https://www.bleepingcomputer.com/feed/",
            "The Hacker News": "https://feeds.feedburner.com/TheHackersNews",
            "The Register": "https://www.theregister.com/security/headlines.atom",
            "Help Net Security": "https://www.helpnetsecurity.com/feed/",
            "SecurityWeek": "https://www.securityweek.com/feed/",
            "The Record": "https://therecord.media/feed",
            "Krebs on Security": "https://krebsonsecurity.com/feed/",
        },
        "query": '("data breach" OR hackers OR malware OR ransomware OR "security flaw")',
    },
    "science": {
        "label": "ശാസ്ത്രം & ബഹിരാകാശം",
        "feeds": {
            "Space.com": "https://www.space.com/feeds/all",
            "NASA": "https://www.nasa.gov/feed/",
            "SpaceNews": "https://spacenews.com/feed/",
            "ScienceDaily": "https://www.sciencedaily.com/rss/all.xml",
            "ScienceAlert": "https://www.sciencealert.com/feed",
            "Phys.org": "https://phys.org/rss-feed/",
        },
        "query": "(NASA OR SpaceX OR ISRO OR asteroid OR scientists OR telescope)",
    },
}
GOOGLE_URL = "https://news.google.com/rss/search"
# Publishers accepted from Google News, and as a second source for a story.
TRUSTED = {"Reuters", "AP News", "Associated Press", "Bloomberg", "Bloomberg.com", "BBC", "CNBC",
           "CNN", "The Guardian", "Financial Times", "The New York Times", "The Washington Post",
           "The Wall Street Journal", "WSJ", "Al Jazeera", "Deutsche Welle", "DW", "AFP", "Wired",
           "WIRED", "Nature", "New Scientist", "Scientific American", "ESA", "ISRO", "CNET",
           "ZDNET", "Forbes", "The Hindu", "The Indian Express", "Car and Driver", "MotorTrend",
           "Top Gear", "Autoblog", "Live Science", "IEEE Spectrum", "MIT Technology Review",
           *(name for topic in CATEGORIES.values() for name in topic["feeds"])}
# Headlines that are guesses, not news. "Leak" and "could" are normal words in the other topics.
RUMOUR = re.compile(r"\b(rumou?r(s|ed)?|reportedly|allegedly|speculat\w+|tipped|tipster|"
                    r"unconfirmed|teas(es|ed|er))\b", re.I)
PRODUCT_RUMOUR = re.compile(r"\b(leak(s|ed)?|could|might|may be|expected to|spied|spotted|"
                            r"renders?|we expect|possible)\b", re.I)
# The breaking radar first looks for a big name AND an event in the headline, without any AI.
BIG_NAMES = re.compile(r"\b(iphone|ipad|macbook|ios|apple|galaxy|samsung|pixel|android|google|gemini|"
                       r"xiaomi|redmi|oneplus|nothing|huawei|byd|tesla|xpeng|nio|openai|chatgpt|"
                       r"anthropic|claude|nvidia|microsoft|windows|whatsapp|meta|isro|spacex|"
                       r"starship|nasa)\b", re.I)
BIG_EVENTS = re.compile(r"\b(launch(es|ed)?|unveil(s|ed)?|announc(es|ed)|introduc(es|ed)|"
                        r"releas(es|ed)|reveals?|debuts?|official|recalls?|hack(s|ed|ers)?|"
                        r"breach(es|ed)?|zero-day|cyber\w*|ransomware|outage|bans?|banned|"
                        r"acquires?|explo(des|ded|sion)|lands?|landed|crash(es|ed)?)\b", re.I)
# Launches that are shown live, for a message on Telegram.
EVENT_MAKERS = re.compile(r"\b(apple|iphone|wwdc|samsung|galaxy|byd|xiaomi|google|pixel|spacex|starship|"
                          r"isro)\b", re.I)
EVENT_WORDS = re.compile(r"\b(how to watch|where to watch|watch .{0,60}\blive|live ?stream(s|ed|ing)?|"
                         r"live ?blog|keynote|unpacked|launch event)\b", re.I)
YOUTUBE_LINK = re.compile(r"(?:youtube(?:-nocookie)?\.com/(?:watch\?v=|live/|embed/)|youtu\.be/)"
                          r"([\w-]{11})(?![\w-])", re.A)
RADAR_HOURS = 3  # older stories belong to the normal bulletins
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
MAX_AGE_SECONDS = 43_200
FEW_STORIES = 3
MAX_TEXT = 5000  # characters of each story given to the script writer
SAME_STORY_SIMILARITY = 0.6
STOP_WORDS = set("a an the to of in on for and or is are its it with from by at as new now how "
                 "your you this that will has have be".split())


def load_posted() -> list[dict]:
    if not POSTED_FILE.exists():
        write_json(POSTED_FILE, [])
        return []
    try:
        data = json.loads(POSTED_FILE.read_text(encoding="utf-8"))
    except ValueError as error:
        # Starting over silently would repost old stories.
        raise PipelineError(f"{POSTED_FILE.name} is damaged: {error}") from error
    if not isinstance(data, list):
        raise PipelineError(f"{POSTED_FILE.name} must contain a JSON list")
    return data


def plain_url(url: str) -> str:
    """The address without tracking parts, so one page always counts as one story."""
    parts = urlsplit(url)
    return f"{parts.netloc.lower().removeprefix('www.')}{parts.path.rstrip('/')}" or url


def recent_titles(count: int = 40) -> list[str]:
    """Titles of the stories posted last, for the editor to avoid."""
    return list(dict.fromkeys(item.get("title", "") for item in reversed(load_posted())))[:count]


def already_posted(stories: list[dict], platform: str) -> bool:
    """True when any of these stories went out on this platform before."""
    old = [item for item in load_posted() if item.get("platform", "instagram") == platform]
    return any(plain_url(story["url"]) == item.get("url")
               or same_story(story["title"], item.get("title", ""))
               for story in stories for item in old)


def sync_history() -> None:
    """On GitHub Actions, add what another run has posted meanwhile. Elsewhere nothing happens."""
    branch = os.getenv("GITHUB_REF_NAME")
    if os.getenv("GITHUB_ACTIONS") != "true" or not branch:
        return
    try:
        subprocess.run(["git", "fetch", "--quiet", "origin", branch], cwd=ROOT, check=True,
                       capture_output=True, timeout=60)
        text = subprocess.run(["git", "show", f"FETCH_HEAD:{POSTED_FILE.name}"], cwd=ROOT,
                              check=True, capture_output=True, timeout=60).stdout
        write_json(POSTED_FILE, merge_history(json.loads(text), load_posted()))
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        raise PipelineError(f"The history on GitHub could not be read ({type(error).__name__}), "
                            "so a story might be repeated") from error


def merge_history(first: list[dict], second: list[dict]) -> list[dict]:
    """Both lists without doubles, oldest first."""
    merged = {(item.get("platform"), item.get("media_id"), item.get("url")): item
              for item in [*first, *second]}
    return sorted(merged.values(), key=lambda item: item.get("posted_at", ""))


def record_posted(stories: list[dict], platform: str, media_id: str) -> None:
    posted = load_posted()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    posted += [{"url": plain_url(story["url"]), "title": story["title"],
                "normalized_title": " ".join(sorted(_words(story["title"]))),
                "source": story.get("source", ""), "platform": platform,
                "media_id": media_id, "posted_at": now} for story in stories]
    write_json(POSTED_FILE, posted)


def _words(title: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", title.lower())) - STOP_WORDS


def same_story(first: str, second: str) -> bool:
    a, b = _words(first), _words(second)
    if not a or not b:
        return False
    return len(a & b) / min(len(a), len(b)) >= SAME_STORY_SIMILARITY and len(a & b) >= 3


def _plain(markup: str) -> str:
    return BeautifulSoup(markup or "", "html.parser").get_text(" ", strip=True)


def is_rumour(title: str, category: str) -> bool:
    return bool(RUMOUR.search(title)
                or category in ("cars", "tech") and PRODUCT_RUMOUR.search(title))


def is_unconfirmed(title: str, category: str) -> bool:
    """A phone leak. It may be told, but only with the words that it is not official."""
    return category == "mobile" and bool(PRODUCT_RUMOUR.search(title))


def parse_feed(content: bytes, posted: list[dict], now: float, category: str = "tech",
               source: str = "") -> list[dict]:
    """Fresh, verified, not yet posted stories of one feed. An empty source means Google News."""
    feed = feedparser.parse(content)
    if feed.bozo and not feed.entries:
        raise PipelineError(f"The news feed could not be read: {feed.bozo_exception}")
    posted_urls = {item.get("url") for item in posted}
    posted_titles = [item.get("title", "") for item in posted]
    articles, seen = [], set()
    for entry in feed.entries:
        # feedparser normalises times to UTC
        published = entry.get("published_parsed") or entry.get("updated_parsed")
        if not published or not entry.get("link"):
            continue
        when = calendar.timegm(published)
        # ScienceDaily repeats old releases with a new date; the address has the real one (US Eastern).
        release = re.search(r"sciencedaily\.com/releases/\d{4}/\d\d/(\d{12})", entry.link)
        if release:
            when = min(when, calendar.timegm(time.strptime(release[1], "%y%m%d%H%M%S")) + 5 * 3600)
        age = now - when
        # A few minutes of clock difference is fine; a date far in the future is not.
        if age > MAX_AGE_SECONDS or age < -600:
            continue
        publisher = source or entry.get("source", {}).get("title", "")
        title = _plain(entry.get("title", ""))
        if publisher and title.endswith(f" - {publisher}"):
            title = title[: -len(publisher) - 3].strip()
        if not title or title.lower() in seen or plain_url(entry.link) in posted_urls:
            continue
        if publisher not in TRUSTED or is_rumour(title, category):
            continue
        if any(same_story(title, old) for old in posted_titles):
            continue
        seen.add(title.lower())
        body = (entry.get("content") or [{}])[0].get("value") or entry.get("summary", "")
        articles.append({
            "title": title,
            "url": entry.link,
            "source": publisher,
            "category": category,
            # Google's summary only repeats the headline as a link.
            "summary": _plain(body)[:MAX_TEXT] if source else "",
            "readable": bool(source),
            "unconfirmed": is_unconfirmed(title, category),
            "age_hours": round(max(age, 0) / 3600, 1),
        })
    return articles


def _read_feed(job: tuple) -> list[dict]:
    category, source, url, params, posted = job
    for attempt in range(2):
        try:
            response = requests.get(url, params=params, timeout=25, headers=HEADERS)
            response.raise_for_status()
            return parse_feed(response.content, posted, time.time(), category, source)
        except (requests.RequestException, PipelineError):
            time.sleep(2)
    print(f"  No answer from {source or 'Google News'}")
    return []


def fetch_news() -> list[dict]:
    """Fresh stories of all topics, newest first."""
    posted = load_posted()
    jobs = [(name, source, url, None, posted) for name, topic in CATEGORIES.items()
            for source, url in topic["feeds"].items()]
    with ThreadPoolExecutor(8) as pool:
        articles = [a for found in pool.map(_read_feed, jobs) for a in found]
    for name, topic in CATEGORIES.items():
        if sum(a["category"] == name for a in articles) < FEW_STORIES:
            articles += _read_feed((name, "", GOOGLE_URL, {
                "q": f"{topic['query']} when:12h", "hl": "en-US", "gl": "US", "ceid": "US:en"},
                posted))
    unique = {article["url"]: article for article in reversed(articles)}
    return sorted(unique.values(), key=lambda item: item["age_hours"])


def _radar_state() -> list[dict]:
    try:
        data = json.loads(RADAR_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []  # only a memory aid: without it a headline is judged twice
    return [item for item in data if time.time() - item["time"] < 86_400]


def remember_judged(articles: list[dict]) -> None:
    write_json(RADAR_FILE, _radar_state() + [{"url": plain_url(a["url"]), "time": time.time()}
                                            for a in articles])


def radar_candidates(articles: list[dict]) -> list[dict]:
    """Very fresh headlines with a big name and an event that the radar has not judged yet."""
    seen = {item["url"] for item in _radar_state() if "event" not in item}
    return [a for a in articles if a["age_hours"] <= RADAR_HOURS and a["readable"]
            and not a["unconfirmed"] and plain_url(a["url"]) not in seen
            and BIG_NAMES.search(a["title"]) and BIG_EVENTS.search(a["title"])]


def live_events(articles: list[dict]) -> list[dict]:
    """Launches with a live stream that were not reported yet, every event once."""
    known, found = [item["event"] for item in _radar_state() if "event" in item], []
    for article in articles:
        title = article["title"]
        if (article["readable"] and not article["unconfirmed"] and EVENT_MAKERS.search(title)
                and EVENT_WORDS.search(title) and not any(same_story(title, old) for old in known)):
            known.append(title)
            found.append(article)
    return found


def remember_event(article: dict) -> None:
    write_json(RADAR_FILE, _radar_state() + [{"url": plain_url(article["url"]), "time": time.time(),
                                             "event": article["title"]}])


def find_stream(article: dict) -> str:
    """The first YouTube video on the page of a story, or "". Only its id is taken over, because
    the address ends up in a command."""
    try:
        page = requests.get(article["url"], timeout=25, headers=HEADERS)
    except requests.RequestException:
        return ""
    match = YOUTUBE_LINK.search(page.text) if page.ok else None
    return f"https://www.youtube.com/watch?v={match[1]}" if match else ""


def other_sources(article: dict) -> list[str]:
    """Other trusted publishers with the same story; more of them means bigger news."""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", article["title"])
             if w.lower() not in STOP_WORDS][:6]
    found = _read_feed((article["category"], "", GOOGLE_URL, {
        "q": " ".join(words) + " when:2d", "hl": "en-US", "gl": "US", "ceid": "US:en"}, []))
    return sorted({a["source"] for a in found if a["source"] != article["source"]
                   and same_story(a["title"], article["title"])})


def _page_text(content: bytes) -> str:
    page = BeautifulSoup(content, "html.parser")
    for tag in page(["script", "style", "nav", "footer", "aside", "form", "figure"]):
        tag.decompose()
    # The element that directly holds the most paragraph text is the story.
    best = ""
    for parent in {id(p.parent): p.parent for p in page.find_all("p")}.values():
        text = " ".join(p.get_text(" ", strip=True) for p in parent.find_all("p", recursive=False))
        best = max(best, text, key=len)
    return best


def read_story(article: dict) -> str:
    """The facts of a story: the page if it can be read, else the text in the feed."""
    text = article["summary"]
    if article["readable"] and len(text) < 2500:
        try:
            response = requests.get(article["url"], timeout=25, headers=HEADERS)
            if response.ok:
                text = max(text, _page_text(response.content), key=len)
        except requests.RequestException:
            pass  # the feed text is still there
    return re.sub(r"\s+", " ", text)[:MAX_TEXT]


if __name__ == "__main__":
    if "--sync" in sys.argv:
        sync_history()
        sys.exit()
    news = fetch_news()
    for key in CATEGORIES:
        group = [item for item in news if item["category"] == key]
        print(f"\n{key}: {len(group)} fresh stories")
        for item in group[:6]:
            print(f"{item['age_hours']:>5}h  {item['title']}  [{item['source']}]")
