"""Record the voice, and find copyright-free video that really shows each story."""
import base64
import io
import json
import re
import shutil
import time
import wave
from pathlib import Path

import google.auth
import imageio_ffmpeg
import requests
from google import genai
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from google.cloud import texttospeech
from google.genai import types
from google.genai._interactions_errors import APIConnectionError, APIStatusError
from google.oauth2 import service_account

from common import ROOT, WORK_DIR, PipelineError, run_ffmpeg, setting
from brand_clip import brand_clip, is_brand
from spoken import amounts_in_words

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
    texts = [amounts_in_words(" ".join(sections[i]["tts_text"] for i in group)) for group in groups]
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

    # Only genuinely verified media matching the exact product/brand/event is allowed.
    # Never fall back to generic Pixabay/Pexels stock B-roll (e.g. office clips or "RISK" graphics).
    try:
        for clip in find_creative_commons(story["subject"])[:2]:
            if take(clip, _download_youtube):
                break
    except (requests.RequestException, PipelineError) as error:
        print(f"  YouTube search failed ({error if isinstance(error, PipelineError) else type(error).__name__})")
    if len(clips) < 3:  # no verified media, or too little: clean studio/channel branding only
        clips.append({"path": brand_clip(), "credit": ""})
    return clips


def download_backgrounds(stories: list[dict]) -> list[list[dict]]:
    """For every story a list of {"path", "credit"}. Only verified story media or clean channel branding."""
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
