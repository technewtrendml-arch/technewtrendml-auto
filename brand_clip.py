"""The name of the channel rolling on the studio screen, for news without footage that really belongs
to it. A wrong car or phone would mislead the viewers."""
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from common import WORK_DIR, run_ffmpeg

HANDLE = "@technewtrendml"
SIGN = ("TECH NEW", "TREND ML")  # the name of the channel
SIZE = (1920, 1080)
BRAND_FILE, BRAND_BACKGROUND = WORK_DIR / "channel_name.mp4", WORK_DIR / "channel_name.png"
ROLL_SECONDS, ROUNDS = 12, 2  # one round ends exactly where it began, so the clip can be repeated


def is_brand(path: Path) -> bool:
    return Path(path).name == BRAND_FILE.name


def _background() -> Image.Image:
    """Dark blue to dark red, as on the banner of the channel."""
    x, y = np.meshgrid(np.linspace(0, 1, SIZE[0]), np.linspace(-1, 1, SIZE[1]))
    picture = np.zeros((SIZE[1], SIZE[0], 3))
    for centre, color in ((0.3, (0, 70, 110)), (0.7, (90, 12, 34))):
        glow = np.exp(-((x - centre) ** 2 / 0.03 + y ** 2 / 0.9))
        picture += glow[..., None] * np.array(color)
    return Image.fromarray((picture + (3, 8, 20)).clip(0, 255).astype(np.uint8))


def brand_clip() -> Path:
    """A clip whose words stay inside the middle, because the studio screen of a reel is narrow."""
    from captions import TextPainter, ink_text  # that module needs fetch_media, which needs this one

    if BRAND_FILE.exists() and BRAND_BACKGROUND.exists():
        return BRAND_FILE  # already drawn; delete it after a change of the design
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    _background().save(BRAND_BACKGROUND)
    painter, middle = TextPainter(), SIZE[0] // 2
    roll = Image.new("RGBA", (SIZE[0], SIZE[1] * 2))
    draw = ImageDraw.Draw(roll)
    for top in (0, SIZE[1]):
        for text, size, y, color in ((SIGN[0], 120, 300, (255, 255, 255)), (SIGN[1], 120, 450, (64, 214, 255)),
                                     (HANDLE, 62, 690, (255, 221, 51))):
            words = Image.new("RGBA", roll.size, color)
            words.putalpha(ink_text(painter, [text], size, (middle, top + y), roll.size))
            roll = Image.alpha_composite(roll, words)
        draw = ImageDraw.Draw(roll)
        draw.rectangle((middle - 300, top + 555, middle + 300, top + 565), fill=(200, 22, 40))
        draw.rectangle((middle - 60, top + 880, middle + 60, top + 886), fill=(64, 214, 255))
    strip = WORK_DIR / "channel_name_roll.png"
    roll.save(strip)
    speed = SIZE[1] / ROLL_SECONDS
    run_ffmpeg("-loop", 1, "-framerate", 30, "-i", BRAND_BACKGROUND, "-loop", 1, "-framerate", 30, "-i", strip,
               "-filter_complex", f"[0][1]overlay=0:'-mod(t*{speed},{SIZE[1]})',format=yuv420p",
               "-t", ROLL_SECONDS * ROUNDS, "-c:v", "libx264", "-preset", "veryfast", "-crf", 18, BRAND_FILE)
    return BRAND_FILE
