"""Record the voice, and find copyright-free video that really shows each story."""
import base64
import hashlib
import io
import json
import re
import shutil
import time
import wave
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import google.auth
import imageio_ffmpeg
import numpy as np
import requests
from bs4 import BeautifulSoup
from google import genai
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from google.cloud import texttospeech
from google.genai import types
from google.genai._interactions_errors import APIConnectionError, APIStatusError
from google.oauth2 import service_account
from PIL import Image, ImageOps, UnidentifiedImageError

from common import ROOT, WORK_DIR, PipelineError, run_ffmpeg, setting
from brand_clip import brand_clip, is_brand
from spoken import normalize_tech_pronunciation, prepare_tts_text

VOICE = "Puck"  # the signature voice of the anchor; the same in every video
# Both have a free tier with separate limits of about 10 requests a day.
TTS_MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]
# Google Cloud Text-to-Speech, when the free limits are used up. The first million characters of
# a month are free; the welcome credit pays for more.
CLOUD_VOICES = ["ml-IN-Chirp3-HD-Puck", "ml-IN-Chirp3-HD-Fenrir", "ml-IN-Chirp3-HD-Charon"]
CLOUD_SPEED = 1.06  # as fast and lively as the Puck of Gemini
CLOUD_PROJECT = "technewtrendml-voice"
CLOUD_BYTES, CLOUD_RATE = 4500, 24_000  # one request takes 5,000 bytes; a Malayalam letter is 3
VOICE_TIMEOUT = 180  # seconds; without it one stuck request stops the whole run
STYLE = ("energetic, charismatic and warm, like a popular Malayalam tech news anchor talking to a "
         "friend; natural native Kerala Malayalam, smiling, clear and unhurried, every word easy "
         "to follow, a short pause between topics")
SAMPLE_RATE = 44_100

PIXABAY_URL = "https://pixabay.com/api/videos/"
PEXELS_URL = "https://api.pexels.com/v1/videos/search"
YOUTUBE_URL = "https://www.googleapis.com/youtube/v3"
WIKIMEDIA_URL = "https://commons.wikimedia.org/w/api.php"
ARTICLE_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
WIKIMEDIA_HEADERS = {"User-Agent": "TechNewTrendML/1.0 (https://github.com/technewtrendml-arch/technewtrendml-auto)"}
MIN_PHOTO_W, MIN_PHOTO_H = 600, 340
MAX_PHOTO_BYTES = 15 * 1024 * 1024
KEN_BURNS_SECONDS = 12
LOGO_PATTERNS = re.compile(
    r"(?:^|[/_\-.])(?:logo|logos|favicon|icon|icons|avatar|author|profile|badge|placeholder|"
    r"default|fallback|sprite|newsletter|subscribe|pixel|tracker|1x1|blank|spinner|loading|"
    r"masthead|wordmark|brand[-_]?mark|site[-_]?icon|og[-_]?default|share[-_]?default|"
    r"social[-_]?card|gravatar|generic|header[-_]?logo|footer[-_]?logo|watermark)(?:[/_\-.]|$)",
    re.I,
)
BAD_IMAGE_EXT = (".svg", ".ico", ".gif")
# Another car or phone than the one in the news misleads. Such clips must carry the name of the subject.
PRODUCTS = set("car cars vehicle vehicles automobile auto suv truck bike motorcycle scooter steering dashboard "
               "showroom phone phones smartphone smartphones mobile cellphone iphone android tablet ipad laptop "
               "laptops notebook watch smartwatch headphones earbuds camera drone drones robot robots humanoid "
               "rocket rockets spacecraft shuttle aircraft airplane plane jet".split())
KINDS = set("ev suv ai gpu cpu vr ar pc tv usb led oled".split())  # capitals, but not names
CLIPS_PER_STORY = 6  # a story stays on screen for about a minute
# Scenery that stock libraries mix into tech searches. Blocked unless a search asks for it.
SCENERY = set("forest tree trees lake river mountain mountains beach sea ocean flower flowers "
              "landscape sunset sunrise waterfall meadow garden grass bird birds animal animals "
              "cat dog cow horse butterfly rain snow autumn leaves field nature wedding "
              "toy toys amusement fairground carousel "
              "dance dancer dancing dancers fashion bikini "
              "wine alcohol beer cocktail cartoon cartoons anime mascot caricature "
              # Generic stock graphics/office filler that never belongs to a specific tech story.
              "risk risks office corporate business concept abstract graphic graphics background "
              "icon symbol text word letter sign diagram chart infographic presentation "
              # Ready-made overlays that other video makers put on their own pictures.
              "subscribe subscribed chroma chromakey greenscreen overlay transition "
              "intro outro template".split())
MAX_CLIP_BYTES = 60 * 1024 * 1024
CC_SECONDS = 20  # how much of a Creative Commons video is kept


def audio_duration(path: Path) -> float:
    """Exact length in seconds, counted from the decoded samples."""
    pcm = run_ffmpeg("-i", path, "-f", "s16le", "-ac", 1, "-ar", SAMPLE_RATE, "-")
    return len(pcm) / 2 / SAMPLE_RATE


# ---------------------------------------------------------------- voice

def _gemini_audio(client: genai.Client, model: str, text: str) -> bytes:
    text = normalize_tech_pronunciation(text)
    reply = client.interactions.create(
        model=model,
        input=[{"type": "user_input", "content": [{
            "type": "text", "text": text,
            # The style is sent apart from the text, so it is never read aloud.
            "annotations": [{"type": "speech_metadata", "style": STYLE}]}]}],
        response_format={"type": "audio"},
        generation_config={"speech_config": [{"voice": VOICE}]},
        timeout=VOICE_TIMEOUT,
    )
    if not reply.output_audio or not reply.output_audio.data:
        raise PipelineError("Gemini returned no audio")
    return base64.b64decode(reply.output_audio.data)


def voice_routes() -> list[tuple[genai.Client, str]]:
    options = types.HttpOptions(api_version="v1beta",
                                # The library would otherwise repeat errors for minutes in silence.
                                retry_options=types.HttpRetryOptions(attempts=1))
    client = genai.Client(api_key=setting("GEMINI_API_KEY"), http_options=options)
    return [(client, model) for model in TTS_MODELS]


def _gemini_voice(texts: list[str], folder: Path) -> list[Path] | None:
    """Record every text with one model. None means the free limits are used up."""
    problem, over_limit = None, False
    for client, model in voice_routes():
        paths = []
        for index, text in enumerate(texts):
            for attempt in range(3):
                try:
                    path = folder / f"raw_{index}.wav"
                    path.write_bytes(_gemini_audio(client, model, text))
                    paths.append(path)
                    break
                except APIStatusError as error:
                    problem = error
                    if error.status_code == 429:
                        # A per-minute limit clears after a wait; a daily one does not.
                        if attempt == 2 or "per day" in str(error):
                            over_limit = True
                            break
                    elif error.status_code == 404:
                        break
                    elif error.status_code < 500:
                        break  # refused; another model may still work
                except (APIConnectionError, PipelineError) as error:
                    problem = error
                if attempt < 2:
                    time.sleep(30)
            if len(paths) <= index:
                break  # never mix two models in one video
        if len(paths) == len(texts):
            print(f"  Voice: {VOICE} ({model})")
            return paths
        print(f"  {model} did not finish, trying the next one")
    if over_limit:
        return None
    raise PipelineError(f"Gemini could not record the voice: {problem}")


def _cloud_client() -> texttospeech.TextToSpeechClient:
    """Google Cloud with a service account (a file or the GitHub secret) or with the sign-in of
    gcloud on this computer."""
    secret = setting("GCP_TTS_SA_JSON", False)
    path = Path(setting("GOOGLE_APPLICATION_CREDENTIALS", False) or ROOT / "gcp_tts_sa.json")
    path = path if path.is_absolute() else ROOT / path
    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
    try:
        if secret:
            login = service_account.Credentials.from_service_account_info(json.loads(secret), scopes=scopes)
        elif path.exists():
            login = service_account.Credentials.from_service_account_file(path, scopes=scopes)
        else:
            login, _ = google.auth.default(scopes=scopes, quota_project_id=setting("GCP_TTS_PROJECT", False)
                                           or CLOUD_PROJECT)
        return texttospeech.TextToSpeechClient(credentials=login, transport="rest")
    except (GoogleAuthError, ValueError) as error:  # the text of the error could hold the secret
        raise PipelineError(f"Google Cloud sign-in for the voice failed ({type(error).__name__}). "
                            "The README says how to connect it") from None


def cloud_pieces(text: str) -> list[str]:
    """The text in parts that fit one request, cut between sentences."""
    pieces = [""]
    for sentence in re.findall(r"\S.*?(?:[.!?…]+(?=\s|$)|$)", text, re.S):
        joined = f"{pieces[-1]} {sentence}".strip()
        if len(joined.encode()) > CLOUD_BYTES and pieces[-1]:
            pieces.append(sentence)
        else:
            pieces[-1] = joined
    return pieces


def cloud_voice(texts: list[str], folder: Path) -> list[Path]:
    """Record every text with one Google Cloud voice: Chirp 3 HD Puck, else the next one."""
    texts = [normalize_tech_pronunciation(t) for t in texts]
    client, problem = _cloud_client(), None
    for voice in CLOUD_VOICES:
        paths = []
        try:
            for index, text in enumerate(texts):
                sound = []
                for piece in cloud_pieces(text):
                    reply = client.synthesize_speech(
                        input=texttospeech.SynthesisInput(text=piece),
                        voice=texttospeech.VoiceSelectionParams(language_code="ml-IN", name=voice),
                        audio_config=texttospeech.AudioConfig(
                            audio_encoding=texttospeech.AudioEncoding.LINEAR16,
                            sample_rate_hertz=CLOUD_RATE, speaking_rate=CLOUD_SPEED),
                        timeout=60)
                    with wave.open(io.BytesIO(reply.audio_content)) as file:
                        sound.append(file.readframes(file.getnframes()))
                paths.append(folder / f"raw_{index}.wav")
                with wave.open(str(paths[-1]), "wb") as file:
                    file.setnchannels(1)
                    file.setsampwidth(2)
                    file.setframerate(CLOUD_RATE)
                    file.writeframes(b"".join(sound))
        except (GoogleAPIError, GoogleAuthError, requests.RequestException, wave.Error) as error:
            problem = error
            print(f"  {voice} did not finish ({type(error).__name__}), trying the next one")
            continue
        print(f"  Voice: {voice} (Google Cloud, {sum(map(len, texts))} characters)")
        return paths
    raise PipelineError(f"Google Cloud could not record the voice: {str(problem)[:300]}")


def voice_groups(sections: list[dict], name: str) -> list[list[int]]:
    """Which sections are read in one request; the free limit counts requests, not words."""
    last = len(sections) - 1
    if name == "bulletin":  # one request per story, with the intro and outro at its side
        return [[0, 1], *[[i] for i in range(2, last - 1)], [last - 1, last]]
    return [list(range(last + 1))]


def record(texts: list[str], folder: Path, gemini_first: bool) -> list[Path]:
    """Puck of Gemini for the two daily bulletins, Puck of Google Cloud for every other video.
    If one of them fails, the other one reads the whole video."""
    if gemini_first:
        return _gemini_voice(texts, folder) or cloud_voice(texts, folder)
    try:
        return cloud_voice(texts, folder)
    except PipelineError as error:
        print(f"  {error}")
        paths = _gemini_voice(texts, folder)
        if not paths:
            raise
        return paths


def create_voice(sections: list[dict], name: str, use_cloud: bool = False) -> list[dict]:
    """Record the sections of one video. Every part is an mp3 with its section numbers."""
    folder = WORK_DIR / f"audio_{name}"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    groups = voice_groups(sections, name)
    texts = [prepare_tts_text(" ".join(sections[i]["tts_text"] for i in group)) for group in groups]
    use_cloud = use_cloud or setting("TTS_PROVIDER", False).lower() == "chirp"
    raw_files = record(texts, folder, gemini_first=name == "bulletin" and not use_cloud)
    trim = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence="
    parts = []
    for index, (group, raw) in enumerate(zip(groups, raw_files)):
        path = folder / f"part_{index}.mp3"
        # Cut silence at both ends and bring the voice to the usual social-media loudness.
        run_ffmpeg("-i", raw, "-af", f"{trim}0.05,areverse,{trim}0.2,areverse,"
                   "loudnorm=I=-14:TP=-1.5:LRA=7",
                   "-ar", SAMPLE_RATE, "-b:a", "160k", path)
        raw.unlink()
        duration = audio_duration(path)
        if duration < 0.5:
            raise PipelineError(f"The voice-over for part {index} is empty")
        parts.append({"sections": group, "path": path, "duration": duration})
    return parts


def change_tempo(parts: list[dict], factor: float) -> None:
    """Speed up (above 1) or slow down the voice without changing its pitch."""
    for part in parts:
        temp = part["path"].with_name("tempo_" + part["path"].name)
        run_ffmpeg("-i", part["path"], "-af", f"atempo={factor:.4f}", "-b:a", "160k", temp)
        temp.replace(part["path"])
        part["duration"] = audio_duration(part["path"])


# ---------------------------------------------------------------- video

def relevance(search: str, description: str) -> float:
    """Share of the search words found in a clip's description (word beginnings count)."""
    def stems(text):
        return {word[:5] for word in re.findall(r"[a-z0-9]{2,}", text.lower())}
    wanted = stems(search)
    return len(wanted & stems(description)) / len(wanted) if wanted else 0.0


def shows(search: str, description: str, subject: bool) -> bool:
    """Does the clip really belong to the story? Its description must have every word of the search.
    Clips of the subject need all its names (Kia, EV9); other clips must not show a product at all."""
    described = set(re.findall(r"[a-z0-9]+", description.lower()))
    if not subject:
        main = ",".join(description.split(",")[:6])  # the first tags say what is really in the picture
        return relevance(search, main) == 1 and not described & PRODUCTS
    words = re.findall(r"[A-Za-z0-9]+", search)
    names = {word.lower() for word in words if word != word.lower() or word.isdigit()} - KINDS
    others = " ".join(word for word in words if word.lower() not in names)
    if not names:
        return False  # generic non-brand queries must never pull unrelated stock footage
    return names <= described and (not others or relevance(others, description) > 0)


def off_topic(search: str, description: str) -> bool:
    """True for nature, toy, drink, cartoon and overlay clips that the search did not ask for."""
    def words(text):
        return set(re.findall(r"[a-z]+", text.lower()))
    if re.search(r"\bgreen screen\b", description.lower()):
        return True
    return bool(words(description) & SCENERY - words(search))


def _best_file(files: list[dict]) -> dict | None:
    """Smallest version that is sharp on the big screen, else the biggest one."""
    files = [f for f in files if f.get("url") and f.get("width") and f.get("height")
             and (f.get("size") or 0) <= MAX_CLIP_BYTES]
    sharp = [f for f in files if min(f["width"], f["height"]) >= 1000]
    if sharp:
        return min(sharp, key=lambda f: f["width"] * f["height"])
    return max(files, key=lambda f: f["width"] * f["height"], default=None)


def _stock_get(name: str, url: str, **options) -> dict:
    response = requests.get(url, timeout=30, **options)
    if response.status_code in (400, 401, 403):
        # The request address can hold the key, so it is kept out of the message.
        raise PipelineError(f"{name} rejected the request: {response.text[:200]}")
    response.raise_for_status()
    return response.json()


def _pixabay(search: str) -> list[dict]:
    data = _stock_get("Pixabay", PIXABAY_URL, params={
        "key": setting("PIXABAY_API_KEY"), "q": search[:100], "safesearch": "true",
        "per_page": 30})
    return [{"id": f"pixabay-{hit['id']}", "about": hit.get("tags", ""),
             "duration": hit.get("duration", 0), "credit": "",
             "file": _best_file(list(hit.get("videos", {}).values()))}
            for hit in data.get("hits", [])]


def _pexels(search: str) -> list[dict]:
    key = setting("PEXELS_API_KEY", False)
    if not key:
        return []
    data = _stock_get("Pexels", PEXELS_URL, headers={"Authorization": key},
                      params={"query": search, "orientation": "landscape", "per_page": 30})
    return [{"id": f"pexels-{hit['id']}", "about": hit.get("url", "").replace("-", " "),
             "duration": hit.get("duration", 0), "credit": "",
             "file": _best_file([{**f, "url": f.get("link")} for f in hit.get("video_files", [])])}
            for hit in data.get("videos", [])]


def _stock_clips(search: str, subject: bool) -> list[dict]:
    """Clips from both libraries whose description really matches, best match first."""
    found = []
    for library in (_pexels, _pixabay):
        try:
            found += library(search)
        except (requests.RequestException, PipelineError) as error:
            reason = error if isinstance(error, PipelineError) else type(error).__name__
            print(f"  {library.__name__[1:].title()} search '{search}' failed ({reason})")
    good = [clip for clip in found if clip["file"] and clip["duration"] >= 4
            and shows(search, clip["about"], subject)
            and not off_topic(search, clip["about"])]
    # The big screen is wide, so wide clips win between equal matches.
    return sorted(good, key=lambda clip: (-relevance(search, clip["about"]),
                                          clip["file"]["width"] < clip["file"]["height"]))


def _seconds(iso: str) -> int:
    match = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not match:
        return 0
    return sum(int(n or 0) * size for n, size in zip(match.groups(), (86400, 3600, 60, 1)))


def find_creative_commons(subject: str) -> list[dict]:
    """YouTube videos that show the subject and carry the Creative Commons licence."""
    key = setting("YOUTUBE_API_KEY", False)
    if not key:
        return []
    headers = {"X-Goog-Api-Key": key}
    found = _stock_get("YouTube", f"{YOUTUBE_URL}/search", headers=headers, params={
        "part": "id", "q": subject, "type": "video", "videoLicense": "creativeCommon",
        "videoDefinition": "high", "safeSearch": "strict", "maxResults": 15})
    ids = [item["id"]["videoId"] for item in found.get("items", []) if item["id"].get("videoId")]
    if not ids:
        return []
    details = _stock_get("YouTube", f"{YOUTUBE_URL}/videos", headers=headers, params={
        "part": "snippet,status,contentDetails", "id": ",".join(ids)})
    videos = []
    for item in details.get("items", []):
        # The licence is checked again on the video itself.
        if item.get("status", {}).get("license") != "creativeCommon":
            continue
        snippet, length = item["snippet"], _seconds(item["contentDetails"].get("duration"))
        if not 20 <= length <= 1800 or not shows(subject, snippet["title"], True):
            continue
        link = f"https://youtu.be/{item['id']}"
        videos.append({"id": f"youtube-{item['id']}", "link": link, "duration": length,
                       "credit": f"\"{snippet['title']}\" – {snippet['channelTitle']} "
                                 f"({link}), CC BY, trimmed"})
    return videos


def _download_youtube(clip: dict, path: Path) -> None:
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import YoutubeDLError

    options = {
        "format": "/".join(
            f"bv*[height<={height}][filesize<60M]" for height in (1080, 720, 480)) + "/18",
        "outtmpl": str(path.with_suffix("")) + ".%(ext)s", "quiet": True, "no_warnings": True, "noprogress": True,
        "noplaylist": True, "socket_timeout": 30, "retries": 2,
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
    }
    raw = None
    try:
        with YoutubeDL(options) as downloader:
            info = downloader.extract_info(clip["link"], download=False)
            if "creative commons" not in (info.get("license") or "").lower():
                raise PipelineError("its page does not show a Creative Commons licence")
            info = downloader.process_ie_result(info, download=True)
            raw = Path(info["requested_downloads"][0]["filepath"])
        # The sound is dropped: it may hold music that is not free.
        start = clip["duration"] * 0.2  # after titles and greetings
        run_ffmpeg("-ss", start, "-i", raw, "-t", CC_SECONDS, "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", 18,
                   "-pix_fmt", "yuv420p", path.with_suffix(".tmp.mp4"))
        path.with_suffix(".tmp.mp4").replace(path)
    except (YoutubeDLError, KeyError, IndexError, OSError) as error:
        raise PipelineError(" ".join(str(error).split())[:120]) from error
    finally:
        for left in path.parent.glob(path.stem + ".*"):
            if left != path:
                left.unlink(missing_ok=True)


def _download(url: str, path: Path) -> None:
    with requests.get(url, stream=True, timeout=60) as response:
        response.raise_for_status()
        with path.open("wb") as file:
            for chunk in response.iter_content(1 << 20):
                file.write(chunk)
    run_ffmpeg("-i", path, "-t", 1, "-f", "null", "-")  # is it playable?


def is_generic_logo(url: str, alt: str = "") -> bool:
    """True when an image URL or alt text looks like a site logo, avatar, icon or placeholder."""
    if not url or url.startswith("data:"):
        return True
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        return True
    path = parsed.path.lower()
    if any(path.endswith(ext) for ext in BAD_IMAGE_EXT):
        return True
    return bool(LOGO_PATTERNS.search(path) or LOGO_PATTERNS.search(alt or ""))


def _largest_srcset(srcset: str) -> str:
    best_url, best_w = "", -1
    for part in (srcset or "").split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        width = int(tokens[1][:-1]) if len(tokens) > 1 and tokens[1].endswith("w") and tokens[1][:-1].isdigit() else 0
        if width >= best_w:
            best_url, best_w = tokens[0], width
    return best_url


def extract_article_images(html: bytes | str, page_url: str, subject: str = "") -> list[dict]:
    """Extract real hero/product photo URLs from an article page, filtering out logos and icons."""
    page = BeautifulSoup(html, "html.parser")
    found, seen, seen_stems = [], set(), set()

    def _stem(url: str) -> str:
        name = Path(urlsplit(url).path).stem.lower()
        name = re.sub(r"^(?:l|m|s|xl|thumb)-", "", name)
        return re.sub(r"-\d{2,4}x\d{2,4}$", "", name)

    def add(raw_url: str, alt: str = "", priority: int = 1) -> None:
        raw_url = (raw_url or "").strip()
        if not raw_url:
            return
        full = urljoin(page_url, raw_url)
        stem = _stem(full)
        if full in seen or (stem and stem in seen_stems) or is_generic_logo(full, alt):
            return
        seen.add(full)
        if stem:
            seen_stems.add(stem)
        score = relevance(subject, f"{alt} {urlsplit(full).path.replace('-', ' ').replace('_', ' ')}") if subject else 0.0
        found.append({"url": full, "alt": (alt or "").strip(), "priority": priority, "score": score})

    for attr, names in (("property", ("og:image:secure_url", "og:image")),
                        ("name", ("twitter:image", "twitter:image:src"))):
        for name in names:
            for tag in page.find_all("meta", attrs={attr: name}):
                add(tag.get("content", ""), priority=0)

    container = page.find("article") or page.find("main") or page
    for img in container.find_all("img"):
        # Skip tiny explicit icon/avatar dimensions declared in markup.
        try:
            w, h = int(str(img.get("width", "0")).rstrip("px")), int(str(img.get("height", "0")).rstrip("px"))
            if (w and w < 300) or (h and h < 200):
                continue
        except ValueError:
            pass
        candidate = (img.get("data-src") or img.get("data-lazy-src")
                     or _largest_srcset(img.get("srcset", "")) or img.get("src") or "")
        add(candidate, img.get("alt", ""), priority=1)

    found.sort(key=lambda item: (item["priority"], -item["score"]))
    return [{"url": item["url"], "alt": item["alt"]} for item in found[:5]]


def validate_photo(raw: bytes) -> Image.Image:
    """Open and verify a downloaded image is a real high-res photo, not a tiny icon or flat logo."""
    if not raw or len(raw) > MAX_PHOTO_BYTES:
        raise PipelineError("image empty or too large")
    try:
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise PipelineError(f"not a readable image ({type(error).__name__})") from error
    width, height = image.size
    if width < MIN_PHOTO_W or height < MIN_PHOTO_H:
        raise PipelineError(f"image too small ({width}x{height})")
    ratio = width / height
    if not 0.5 <= ratio <= 3.0:
        raise PipelineError(f"unusual image aspect ratio ({ratio:.2f})")
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        alpha = np.array(image.convert("RGBA"))[..., 3]
        if float((alpha < 200).mean()) > 0.30:
            raise PipelineError("transparent graphic/logo rejected")
    rgb = image.convert("RGB")
    if float(np.array(rgb.resize((160, 90)), dtype=np.float32).std(axis=(0, 1)).mean()) < 12.0:
        raise PipelineError("flat solid-color graphic/logo rejected")
    return rgb


def _photo_to_clip(photo: Image.Image, path: Path, seconds: int = KEN_BURNS_SECONDS,
                   zoom_in: bool = True) -> None:
    """Animate a real photo with a subtle, broadcast-grade Ken Burns zoom and pan (1920x1080, 30fps)."""
    frames = seconds * 30
    still = path.with_suffix(".still.png")
    temp = path.with_suffix(".tmp.mp4")
    # Oversample to 2400x1350 first so sub-pixel zoompan motion stays sharp and jitter-free.
    fitted = ImageOps.fit(photo, (2400, 1350), Image.Resampling.LANCZOS)
    fitted.save(still)
    if zoom_in:
        zoom = f"1+0.08*on/{frames}"
        pan_x = f"iw/2-(iw/zoom/2)+(on/{frames})*40-20"
    else:
        zoom = f"1.08-0.08*on/{frames}"
        pan_x = f"iw/2-(iw/zoom/2)-(on/{frames})*40+20"
    vf = f"zoompan=z='{zoom}':x='{pan_x}':y='ih/2-(ih/zoom/2)':d={frames}:s=1920x1080:fps=30,format=yuv420p"
    try:
        run_ffmpeg("-i", still, "-vf", vf, "-t", seconds, "-an",
                   "-c:v", "libx264", "-preset", "veryfast", "-crf", 18, temp)
        temp.replace(path)
    finally:
        still.unlink(missing_ok=True)
        temp.unlink(missing_ok=True)


def _download_photo_clip(clip: dict, path: Path, zoom_in: bool = True) -> None:
    headers = clip.get("headers") or ARTICLE_HEADERS
    response = requests.get(clip["url"], headers=headers, timeout=30)
    response.raise_for_status()
    content_type = (response.headers.get("Content-Type") or "").lower()
    if content_type and not content_type.startswith("image/") and "octet-stream" not in content_type:
        raise PipelineError(f"not an image ({content_type[:40]})")
    photo = validate_photo(response.content)
    _photo_to_clip(photo, path, zoom_in=zoom_in)


def find_article_photos(story: dict) -> list[dict]:
    """Priority 1: extract real hero/product photos directly from the source news article."""
    url = (story.get("url") or "").strip()
    if not url:
        return []
    try:
        response = requests.get(url, headers=ARTICLE_HEADERS, timeout=25)
        response.raise_for_status()
    except requests.RequestException as error:
        print(f"  Article page fetch skipped ({type(error).__name__})")
        return []
    candidates = extract_article_images(response.content, response.url or url, story.get("subject", ""))
    source = story.get("source", "")
    credit = f"Photo: {source}" if source else ""
    return [{"id": f"article-{hashlib.sha1(item['url'].encode()).hexdigest()[:12]}",
             "url": item["url"], "credit": credit, "headers": ARTICLE_HEADERS}
            for item in candidates]


def find_wikimedia_images(subject: str) -> list[dict]:
    """Priority 2: verified Creative Commons / Public Domain photos from Wikimedia Commons."""
    if not subject or not shows(subject, subject, True):
        return []
    response = requests.get(WIKIMEDIA_URL, headers=WIKIMEDIA_HEADERS, timeout=25, params={
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
        "gsrsearch": f"{subject} filetype:bitmap", "gsrlimit": 12,
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1920,
    })
    response.raise_for_status()
    pages = (response.json().get("query") or {}).get("pages") or {}
    results = []
    for page in pages.values():
        title = (page.get("title") or "").removeprefix("File:")
        info = (page.get("imageinfo") or [{}])[0]
        mime = (info.get("mime") or "").lower()
        width, height = info.get("width") or 0, info.get("height") or 0
        url = info.get("thumburl") or info.get("url") or ""
        if mime not in ("image/jpeg", "image/png", "image/webp") or width < 800 or height < 450:
            continue
        if not 0.6 <= width / height <= 2.5 or is_generic_logo(url, title):
            continue
        meta = info.get("extmetadata") or {}
        licence = (meta.get("LicenseShortName") or {}).get("value", "")
        if not re.search(r"\b(?:cc|public domain|pd|cc0)\b", licence, re.I):
            continue
        desc = re.sub(r"<[^>]+>", " ", (meta.get("ImageDescription") or {}).get("value", ""))
        about = f"{title.replace('_', ' ')} {desc}"
        if not shows(subject, about, True) or off_topic(subject, about):
            continue
        artist = re.sub(r"<[^>]+>", "", (meta.get("Artist") or {}).get("value", "")).strip()[:60]
        clean_title = title.rsplit(".", 1)[0].replace("_", " ")[:60]
        by = f" – {artist}" if artist else ""
        results.append({"id": f"wikimedia-{page.get('pageid', hashlib.sha1(url.encode()).hexdigest()[:10])}",
                        "url": url, "headers": WIKIMEDIA_HEADERS,
                        "credit": f"\"{clean_title}\"{by}, {licence}, Wikimedia Commons"})
    return results


def _story_clips(story: dict, number: int, folder: Path, used: set[str]) -> list[dict]:
    clips = []

    def take(clip: dict, fetch) -> bool:
        if clip["id"] in used or len(clips) == CLIPS_PER_STORY:
            return False
        used.add(clip["id"])
        path = folder / f"story_{number}_{len(clips)}.mp4"
        try:
            fetch(clip, path)
        except (requests.RequestException, PipelineError) as error:
            print(f"    {clip['id']} could not be used ({str(error)[:100]})")
            path.unlink(missing_ok=True)
            return False
        clips.append({"path": path, "credit": clip["credit"]})
        return True

    # Priority 1: Real hero / product photos directly from the source news article (Ken Burns animated).
    for clip in find_article_photos(story):
        if len(clips) >= 2:
            break
        take(clip, lambda c, p, zin=(len(clips) % 2 == 0): _download_photo_clip(c, p, zoom_in=zin))

    # Priority 2: Verified Creative Commons video (YouTube CC) and Wikimedia Commons photos matching the exact subject.
    if len(clips) < 2:
        try:
            for clip in find_creative_commons(story["subject"])[:2]:
                if take(clip, _download_youtube):
                    break
        except (requests.RequestException, PipelineError) as error:
            print(f"  YouTube search failed ({error if isinstance(error, PipelineError) else type(error).__name__})")
    if len(clips) < 2:
        try:
            for clip in find_wikimedia_images(story["subject"]):
                if len(clips) >= 2:
                    break
                take(clip, lambda c, p, zin=(len(clips) % 2 == 0): _download_photo_clip(c, p, zoom_in=zin))
        except (requests.RequestException, PipelineError) as error:
            print(f"  Wikimedia search failed ({type(error).__name__})")

    # Priority 3 (Last resort ONLY): Clean studio/channel branding when zero real verified media exists.
    if not clips:
        clips.append({"path": brand_clip(), "credit": ""})
    return clips


def download_backgrounds(stories: list[dict]) -> list[list[dict]]:
    """For every story a list of {"path", "credit"}. Real verified story media first; channel branding only as last resort."""
    folder = WORK_DIR / "video"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    used, result = set(), []
    for number, story in enumerate(stories):
        clips = _story_clips(story, number, folder, used)
        print(f"  Story {number + 1}: {sum(not is_brand(c['path']) for c in clips)} clips for '{story['subject']}'"
              + (", with the name of the channel" if is_brand(clips[-1]["path"]) else ""))
        result.append(clips)
    return result
