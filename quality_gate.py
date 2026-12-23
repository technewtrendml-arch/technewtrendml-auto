"""Strict Pre-Publish Quality Gate & 3x Auto-Retry Guard for @technewtrendml.

Runs before uploading ANY YouTube Short, Bulletin, Special Bulletin, Daily Special, or starting a
Live Watch-Along to ensure zero broken renders, zero blank frames, zero third-party mentions,
zero filler words, pure Malayalam audio + news_theme.mp3, slow readable ticker (50-60 px/sec),
digits formatting, and the mandatory closing sign-off:
  "അവസാന തീരുമാനം നിങ്ങളുടേതാണ്."
"""
import re
import subprocess
import time
from pathlib import Path

import telegram_notify as telegram
from common import PipelineError, setting
from generate_script import BANNED_FILLERS_RE, THIRD_PARTY_CHANNELS_RE

MANDATORY_SIGNOFF = "അവസാന തീരുമാനം നിങ്ങളുടേതാണ്."
TICKER_SPEED_RANGE = (50.0, 60.0)
BANNED_THIRD_PARTY_ML_RE = re.compile(
    r"(?:എൻഎസ്എഫ്|എൻ എസ് എഫ്|നാസ സ്പേസ്ഫ്ലൈറ്റ്|നാസാസ്പേസ്ഫ്ലൈറ്റ്|"
    r"ലാബ് പാഡ്രെ|ലാബ്പാഡ്രെ|എവരിഡേ ആസ്ട്രോനോട്ട്|ടിം ഡോഡ്|"
    r"മാർക്കസ് ഹൗസ്|സ്കോട്ട് മാൻലി|സ്പേസ്ഫ്ലൈറ്റ് നൗ|വാട്ട് എബൗട്ട് ഇറ്റ്)"
)
# Spelled-out Malayalam number words we prefer written as clear digits in new scripts
MALAYALAM_NUM_WORDS_RE = re.compile(
    r"(?:^|[\s,!.?\"'—–\-])(?:ഇരുപത്തി|മുപ്പത്തി|നാൽപ്പത്തി|നാൽപത്തി|അമ്പത്തി|അറുപത്തി|"
    r"എഴുപത്തി|എൺപത്തി|തൊണ്ണൂറ്റി|നൂറ്റി|രണ്ടായിരത്തി|പതിനാല്|പതിനഞ്ച്|പതിനാറ്|"
    r"പതിനേഴ്|പതിനെട്ട്|പത്തൊമ്പത്)(?:[\u0d00-\u0d7f]*)"
)
# Disclaimers must NEVER appear in the opening hook — only at the very end or on the bottom ticker.
OPENING_DISCLAIMER_RE = re.compile(
    r"(?:വിലയ്ക്ക്\s*മാറ്റം\s*വരാം|വിലകളിൽ\s*മാറ്റം|വില\s*മാറാൻ\s*സാധ്യത|"
    r"അവസാന\s*തീരുമാനം|സ്വതന്ത്ര\s*(?:വിശകലന|റിവ്യൂ)|പരസ്യമല്ല|സ്പോൺസേർഡ്\s*അല്ല|"
    r"ഡിസ്‌?ക്ലെയിമർ|മുന്നറിയിപ്പ്\s*:\s*വില)|"
    r"\b(?:disclaimer|prices?\s+may\s+vary|subject\s+to\s+change|independent\s+review|"
    r"not\s+sponsored|not\s+financial\s+advice)\b",
    re.I,
)


def ensure_signoff(text: str) -> str:
    """Guarantee the final spoken segment ends cleanly with the mandatory Malayalam sign-off."""
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return MANDATORY_SIGNOFF
    if clean.endswith(MANDATORY_SIGNOFF) or clean.rstrip(".!?") .endswith(MANDATORY_SIGNOFF.rstrip(".")):
        return clean if clean.endswith(MANDATORY_SIGNOFF) else clean.rstrip(".!? ") + "."
    sep = "" if clean[-1] in ".!?" else "."
    return f"{clean}{sep} {MANDATORY_SIGNOFF}"


def check_script_quality(
    title: str,
    segments: list[str],
    *,
    require_signoff: bool = True,
    require_digits: bool = False,
    require_subtitles_off: bool = True,
    source_audio_muted: bool = True,
    ticker_speed: float | None = None,
    stories: list[dict] | None = None,
    breaking_single_story: bool = False,
    max_breaking_words: int = 280,
) -> list[str]:
    """Return a list of quality-gate violations (empty list == 100% clean)."""
    issues: list[str] = []
    if not source_audio_muted:
        issues.append("Source English audio must be strictly muted (-an / volume=0)")
    if require_subtitles_off and setting("SHOW_SUBTITLES", False).lower() in ("1", "true", "yes"):
        issues.append("SHOW_SUBTITLES must remain false for clean subtitle-free visuals")
    if ticker_speed is not None and not (TICKER_SPEED_RANGE[0] <= float(ticker_speed) <= TICKER_SPEED_RANGE[1]):
        issues.append(f"Rolling ticker speed {ticker_speed} px/s outside readable range {TICKER_SPEED_RANGE[0]}-{TICKER_SPEED_RANGE[1]} px/s")

    clean_title = " ".join((title or "").split()).strip()
    if not clean_title:
        issues.append("Title is empty")
    if THIRD_PARTY_CHANNELS_RE.search(clean_title) or BANNED_THIRD_PARTY_ML_RE.search(clean_title):
        issues.append("Third-party channel/creator name detected in title")

    spoken_list = [" ".join((s or "").split()).strip() for s in (segments or []) if (s or "").strip()]
    if not spoken_list:
        issues.append("No spoken Malayalam segments found")
        return issues

    full_spoken = " ".join(spoken_list)
    if not re.search(r"[\u0d00-\u0d7f]", full_spoken):
        issues.append("Spoken script must be in Malayalam")
    if THIRD_PARTY_CHANNELS_RE.search(full_spoken) or BANNED_THIRD_PARTY_ML_RE.search(full_spoken):
        issues.append("Third-party channel/creator name detected in spoken script")
    if BANNED_FILLERS_RE.search(full_spoken):
        issues.append("Banned repetitive filler word (കൂട്ടുകാരെ, നന്ദി, സന്തോഷം, സ്വാഗതം) detected")
    if require_digits and MALAYALAM_NUM_WORDS_RE.search(full_spoken):
        issues.append("Use digits instead of spelled-out Malayalam number words in script")
    if len(spoken_list) >= 2 and OPENING_DISCLAIMER_RE.search(spoken_list[0]):
        issues.append(
            "Opening segment must start straight with a high-energy hook — NEVER open with a disclaimer "
            "(move any disclaimer strictly to the very end before sign-off or the bottom ticker)"
        )
    if require_signoff and not spoken_list[-1].endswith(MANDATORY_SIGNOFF):
        issues.append(f"Script must end with mandatory sign-off: '{MANDATORY_SIGNOFF}'")

    if breaking_single_story:
        if stories is not None and len(stories) > 1:
            issues.append(f"Breaking bulletin must cover strictly ONE story (got {len(stories)})")
        words = len(full_spoken.split())
        if words > max_breaking_words:
            issues.append(f"Breaking script is {words} words (max {max_breaking_words} for ~2 min cap)")

    if stories:
        seen_urls, seen_titles = set(), set()
        for st in stories:
            url = str(st.get("url") or "").strip().lower()
            st_title = re.sub(r"[^a-z0-9]+", " ", str(st.get("title") or "").lower()).strip()
            if THIRD_PARTY_CHANNELS_RE.search(f"{url} {st.get('source', '')} {st.get('title', '')}"):
                issues.append(f"Blacklisted third-party source in story: {st.get('source', url)}")
            if url and url in seen_urls:
                issues.append(f"Duplicate story URL detected: {url}")
            if st_title and st_title in seen_titles:
                issues.append(f"Duplicate story title detected: {st.get('title')}")
            if url:
                seen_urls.add(url)
            if st_title:
                seen_titles.add(st_title)
    return issues


def check_video_quality(
    video_path: Path,
    expected_size: tuple[int, int],
    duration_range: tuple[float, float],
    *,
    ticker_speed: float | None = None,
    source_audio_muted: bool = True,
    min_bytes: int = 40_000,
    check_frame: bool = True,
) -> dict:
    """Verify rendered MP4 file has valid A/V streams, resolution, duration, non-blank frame, and visible bottom ticker."""
    import imageio_ffmpeg
    import numpy as np

    path = Path(video_path)
    if not source_audio_muted:
        raise PipelineError("Pre-publish quality gate failed: source audio must be muted")
    if ticker_speed is not None and not (TICKER_SPEED_RANGE[0] <= float(ticker_speed) <= TICKER_SPEED_RANGE[1]):
        raise PipelineError(
            f"Pre-publish quality gate failed: ticker speed {ticker_speed} px/s outside {TICKER_SPEED_RANGE[0]}-{TICKER_SPEED_RANGE[1]} px/s"
        )
    if not path.is_file() or path.stat().st_size < min_bytes:
        raise PipelineError(f"Pre-publish quality gate failed: {path.name} is missing or too small")

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    probe = subprocess.run([ff, "-hide_banner", "-i", str(path)],
                           capture_output=True, encoding="utf-8", errors="replace")
    info = probe.stderr or ""
    video = re.search(r"Stream #\d+:\d+[^\n]*Video:[^\n]*?\b(\d{3,4})x(\d{3,4})\b", info)
    audio = re.search(r"Stream #\d+:\d+[^\n]*Audio:", info)
    dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", info)
    if not video or not audio or not dur:
        raise PipelineError(f"Pre-publish quality gate failed: {path.name} is missing valid audio/video streams")

    size = (int(video.group(1)), int(video.group(2)))
    if size != expected_size:
        raise PipelineError(
            f"Pre-publish quality gate failed: {path.name} is {size[0]}x{size[1]}, expected {expected_size[0]}x{expected_size[1]}"
        )
    seconds = int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))
    if not (duration_range[0] <= seconds <= duration_range[1]):
        raise PipelineError(
            f"Pre-publish quality gate failed: {path.name} is {seconds:.1f}s (expected {duration_range[0]}-{duration_range[1]}s)"
        )

    if check_frame and getattr(probe, "returncode", None) is not None:
        mid = max(0.5, min(seconds * 0.5, seconds - 0.2))
        frame_bytes = size[0] * size[1] * 3
        grab = subprocess.run(
            [ff, "-hide_banner", "-loglevel", "error", "-ss", f"{mid:.2f}", "-i", str(path),
             "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
            capture_output=True,
        )
        stdout = getattr(grab, "stdout", None)
        if getattr(grab, "returncode", 1) != 0 or not isinstance(stdout, (bytes, bytearray)) or len(stdout) != frame_bytes:
            raise PipelineError(f"Pre-publish quality gate failed: could not decode preview frame from {path.name}")
        frame = np.frombuffer(stdout, np.uint8).reshape((size[1], size[0], 3))
        if float(frame[::16, ::16].mean()) < 4.0 or int(frame[::16, ::16].max()) < 18:
            raise PipelineError(f"Pre-publish quality gate failed: {path.name} rendered a blank/black frame")
        # Confirm bottom rolling ticker strip region has visible contrast (not blank black)
        bottom = frame[int(size[1] * 0.78):]
        if int(bottom.max()) < 40:
            raise PipelineError(f"Pre-publish quality gate failed: bottom rolling ticker appears missing/blank in {path.name}")

    return {"size": size, "seconds": seconds, "bytes": path.stat().st_size}


def find_missing_glyphs(text: str) -> list[str]:
    """Check every visible char against NotoSansMalayalam-Bold + NotoSans-Bold; return chars that would render as tofu □."""
    import freetype
    from captions import FONT_DIR, ensure_font

    ensure_font("NotoSansMalayalam")
    ensure_font("NotoSans")
    ml_face = freetype.Face(str(FONT_DIR / "NotoSansMalayalam-Bold.ttf"))
    lat_face = freetype.Face(str(FONT_DIR / "NotoSans-Bold.ttf"))
    missing: list[str] = []
    seen: set[str] = set()
    for ch in str(text or ""):
        if ch.isspace() or ch in ("\u200c", "\u200d", "\ufe0f", "\u00ad"):
            continue
        if ch in seen:
            continue
        seen.add(ch)
        is_ml = "\u0d00" <= ch <= "\u0d7f"
        primary, fallback = (ml_face, lat_face) if is_ml else (lat_face, ml_face)
        if primary.get_char_index(ord(ch)) == 0 and fallback.get_char_index(ord(ch)) == 0:
            missing.append(ch)
    return missing


def assert_no_missing_glyphs(text: str, label: str = "overlay text") -> None:
    """Abort render in Quality Gate if any character would render as a blank tofu square (□)."""
    missing = find_missing_glyphs(text)
    if missing:
        chars = ", ".join(f"{c!r} (U+{ord(c):04X})" for c in missing[:8])
        raise PipelineError(
            f"Pre-publish quality gate failed: missing font glyphs (tofu □) in {label}: {chars}"
        )


def assert_real_product_visuals(image_paths: list[Path]) -> None:
    """Abort Daily Special render if real high-res product images are missing or blank/brand_clip fallback."""
    from PIL import Image
    import numpy as np

    valid = []
    for raw in image_paths or []:
        p = Path(raw)
        if not p.is_file() or "channel_name" in p.name.lower() or "brand_" in p.name.lower():
            continue
        try:
            with Image.open(p) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                if w < 400 or h < 280:
                    continue
                arr = np.array(rgb.resize((64, 64)), np.uint8)
                if float(arr.std()) < 8.0:  # reject solid blank/flat images
                    continue
                valid.append(p)
        except Exception:
            continue
    if not valid:
        raise PipelineError(
            "Pre-publish quality gate failed: Daily Special requires real high-resolution product images "
            "(blank brand_clip fallback is forbidden)"
        )


def enforce_script_quality(**kwargs) -> None:
    """Raise PipelineError with every failing gate item if any editorial/quality check fails."""
    issues = check_script_quality(**kwargs)
    if issues:
        raise PipelineError("Pre-publish quality gate failed: " + "; ".join(issues))


def retry_with_backoff(fn, *, attempts: int = 3, base_delay: float = 3.0,
                       label: str = "pipeline", notify_on_fail: bool = True):
    """Auto-diagnose & auto-retry transient API/network/FFmpeg/gate failures up to 3x before Telegram alert."""
    last_error: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return fn(attempt)
        except (PipelineError, OSError, ValueError) as error:
            last_error = error
            print(f"  [{label}] Attempt {attempt}/{attempts} failed: {error}")
            if attempt < attempts:
                wait_s = base_delay * attempt
                print(f"  [{label}] Auto-retrying in {wait_s:.0f}s...")
                time.sleep(wait_s)
    if notify_on_fail and telegram.connected():
        telegram.send(telegram.failure_message(label, f"Failed after {attempts} attempts: {last_error}"))
    assert last_error is not None
    raise PipelineError(f"{label} failed after {attempts} attempts: {last_error}") from last_error
