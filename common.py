"""Paths, settings and small helpers shared by every step."""
import json
import os
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
WORK_DIR = ROOT / "work"
OUTPUT_DIR = ROOT / "output"
FONT_DIR = ROOT / "fonts"
POSTED_FILE = ROOT / "posted_history.json"
RADAR_FILE = ROOT / "radar_state.json"  # headlines the breaking radar has judged
YOUTUBE_TOKEN_FILE = ROOT / "youtube_token.json"
SCRIPT_FILE = OUTPUT_DIR / "latest_script.json"
REEL_FILE = OUTPUT_DIR / "reel_ig.mp4"
BULLETIN_FILE = OUTPUT_DIR / "bulletin_yt.mp4"
THUMBNAIL_FILE = OUTPUT_DIR / "thumbnail_yt.jpg"

load_dotenv(ROOT / ".env")

# Malayalam text must print on any Windows console, including Task Scheduler logs.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


class PipelineError(RuntimeError):
    """A problem with a clear message for the user."""


def setting(name: str, required: bool = True) -> str:
    value = os.getenv(name, "").strip()
    if value.startswith("your_"):
        value = ""
    if required and not value:
        raise PipelineError(f"{name} is missing. Add it to {ROOT / '.env'}")
    return value


def gemini_keys() -> list[str]:
    """The main key and, when it is set, the backup key."""
    backup = setting("GEMINI_API_KEY_BACKUP", False)
    return list(dict.fromkeys([setting("GEMINI_API_KEY"), *([backup] if backup else [])]))


def write_json(path: Path, data) -> None:
    """Write through a temporary file so a crash cannot leave half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def run_ffmpeg(*args) -> bytes:
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
               "-nostdin", "-y", *map(str, args)]
    result = subprocess.run(command, capture_output=True)
    if result.returncode:
        raise PipelineError("ffmpeg failed: " + result.stderr.decode("utf-8", "replace")[-800:])
    return result.stdout
