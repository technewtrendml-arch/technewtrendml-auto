"""Draw both videos from the same news: a 9:16 reel and a 16:9 bulletin.

Frames are piped straight into ffmpeg, and only the parts of the picture that move are
redrawn, so this runs on an ordinary processor without a graphics card.
"""
import re
import shutil
import subprocess
import wave
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from brand_clip import BRAND_BACKGROUND, HANDLE, SIGN, is_brand
from captions import TextArea, TextPainter, caption_layer, ink_text
from common import (BULLETIN_FILE, REEL_FILE, ROOT, THUMBNAIL_FILE, WORK_DIR, PipelineError,
                    run_ffmpeg, setting)
from fetch_media import SAMPLE_RATE
from fetch_news import CATEGORIES
from lip_sync import MOUTH_BOX, make_mouth
from soundtrack import INTRO_SECONDS, LOOP_SECONDS, OUTRO_SECONDS, Soundtrack, build_soundtrack, theme_file
from ticker_bar import RollingTicker

FPS = 30
WHITE, YELLOW, CYAN, RED = (255, 255, 255), (255, 221, 51), (64, 214, 255), (200, 22, 40)
OPEN_FILE = ROOT / "assets" / "anchor_base.png"  # mouth open
CLOSED_FILE = ROOT / "assets" / "anchor_closed.png"
BADGE = "BREAKING NEWS"
BULLETIN_BANNER = "TECH BULLETIN"
SHORT_BANNER = "TECH UPDATE"
BREATH_SECONDS = 4.5
MALAYALAM = re.compile(r"[\u0d00-\u0d7f]")
TOPIC_LABELS = {"mobile": "MOBILE", "cars": "CARS & EV", "tech": "AI & TECH",
                "cyber": "CYBER", "science": "SCIENCE"}


def banner_label(name: str, breaking: bool = False) -> str:
    """Lower banner label for each mode: breaking news, widescreen bulletin, or vertical short."""
    if breaking:
        return BADGE
    return BULLETIN_BANNER if name == "bulletin" else SHORT_BANNER


def subtitles_enabled() -> bool:
    """Videos are clean (no subtitles) by default unless SHOW_SUBTITLES=true is explicitly set."""
    return setting("SHOW_SUBTITLES", False).lower() in ("1", "true", "yes")


def english_only(text: str, fallback: str = "") -> str:
    """Only allow English/ASCII on-screen text; never render Malayalam text cards or subtitles."""
    cleaned = " ".join((text or "").split())
    if cleaned and not MALAYALAM.search(cleaned):
        return cleaned
    fallback = " ".join((fallback or "").split())
    return fallback if fallback and not MALAYALAM.search(fallback) else ""


def subtitle_text(text: str) -> str:
    """Subtitle text to render on screen: empty when subtitles are off, English-only when enabled."""
    return english_only(text) if subtitles_enabled() else ""

# ---- 9:16 reel. Positions were measured on anchor_base.png at this size.
REEL = (1080, 1920)
REEL_GAP, REEL_CUT = 0.15, 3.5
# The tilted glass screen: its four corners (clockwise from top left) and visible outline.
SCREEN_CORNERS = [(69, 100), (338, 178), (338, 560), (69, 529)]
SCREEN_OUTLINE = [(70, 115), (82, 104), (327, 175), (338, 190),
                  (338, 548), (329, 559), (82, 530), (70, 517)]
SCREEN_CLIP = (320, 480)
# The part of the sign above its sound wave, where the picture has other words.
SIGN_CORNERS = [(733, 215), (1020, 170), (1020, 300), (733, 326)]
SIGN_FLAT = (1160, 520)
TOP_TAB, BOTTOM_TAB = (307, 1552), (468, 1782)  # centres of the two red tabs
# Text area inside the blue box, clear of the slanted red and cyan lines.
REEL_TEXT = TextArea(840, 144, (540, 1665), 58)
BANNER_TOP, BANNER_BOTTOM = 1570, 1760
REEL_ZOOM = 0.025
REEL_SOURCE = (204, 601)  # centre of the source badge, under the glass screen

# ---- 16:9 bulletin: anchor on the left, big screen on the right, banner along the bottom.
WIDE = (1920, 1080)
WIDE_GAP, WIDE_CUT = 0.5, 5.0
PANEL = (810, 1080)
PANEL_TOP = 40  # the panel shows the studio from this line, at three quarters of its size
MEDIA_BOX = (840, 160, 1880, 744)
STRIP_TOP = 836  # the banner covers everything below
WIDE_TEXT = TextArea(1720, 150, (960, 154), 60)  # inside the strip
WIDE_ZOOM = 0.012
# Full-screen footage between the split-screen parts, like a television report.
CUTAWAY_FIRST, CUTAWAY_EVERY = 9.0, 18.0  # seconds after the story starts, and between cutaways
CUTAWAY_SECONDS = (5.0, 8.0)
CUTAWAY_TEXT = TextArea(1720, 150, (960, 968), 62)
CUTAWAY_TOP, CUTAWAY_LOW = (40, 112), (740, 1080)  # rows that carry text
THUMBNAIL = (1280, 720)
INTRO_HEADLINE = "TOP TECH NEWS"


# ---------------------------------------------------------------- shared helpers

def _perspective(corners: list[tuple], flat: tuple[int, int]):
    """The box around four corners, and the numbers that tilt a flat picture into them."""
    xs, ys = zip(*corners)
    box = (min(xs), min(ys), max(xs), max(ys))
    (width, height), rows, values = flat, [], []
    for (x, y), (u, v) in zip(corners, [(0, 0), (width, 0), (width, height), (0, height)]):
        x, y = x - box[0], y - box[1]
        rows += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]
        values += [u, v]
    return box, np.linalg.solve(np.array(rows, float), np.array(values, float))


def _channel_sign(studio: Image.Image) -> None:
    """Writes the channel name on the glass sign."""
    width, height = SIGN_FLAT
    painter, shade = TextPainter(), np.linspace(0, 1, height)[:, None, None]
    flat = Image.fromarray((np.array([30, 48, 66]) * (1 - shade) + np.array([24, 52, 76]) * shade)
                           .repeat(width, 1).astype(np.uint8))
    glow = Image.new("L", SIGN_FLAT)
    ImageDraw.Draw(glow).rectangle((60, height / 2 - 5, width - 60, height / 2 + 5), fill=255)
    flat.paste((120, 20, 44), mask=glow.filter(ImageFilter.GaussianBlur(60)).point(lambda v: min(255, v * 4)))
    flat.paste((255, 60, 84), mask=glow.filter(ImageFilter.GaussianBlur(3)))
    for line, middle, color in zip(SIGN, (0.25, 0.76), (WHITE, CYAN)):
        size = int(200 * 1040 / painter.width(line, 200))
        _write(flat, painter, line, min(size, 215), (width / 2, height * middle), color)
    soft = Image.new("L", SIGN_FLAT)
    ImageDraw.Draw(soft).rectangle((16, 16, width - 16, height - 24), fill=255)
    soft = soft.filter(ImageFilter.GaussianBlur(8))
    box, matrix = _perspective(SIGN_CORNERS, SIGN_FLAT)
    # Drawn at four times the size, so that the letters stay smooth.
    size = (box[2] - box[0], box[3] - box[1])
    large = matrix * [0.25, 0.25, 1, 0.25, 0.25, 1, 0.25, 0.25]
    picture, mask = (layer.transform((size[0] * 4, size[1] * 4), Image.Transform.PERSPECTIVE, large,
                                     Image.Resampling.BICUBIC).resize(size, Image.Resampling.LANCZOS)
                     for layer in (flat, soft))
    studio.paste(picture, box[:2], mask)


def _anchor(path: Path) -> Image.Image:
    if not path.exists():
        raise PipelineError(f"The studio picture is missing: {path}")
    studio = ImageOps.fit(Image.open(path).convert("RGB"), REEL, Image.Resampling.LANCZOS)
    _channel_sign(studio)
    return studio


def _write(canvas: Image.Image, painter: TextPainter, text: str, size: int, center, color) -> None:
    canvas.paste(color, mask=ink_text(painter, [text], size, center, canvas.size))


def _blend_ready(layer: Image.Image):
    """Precompute both halves of the alpha blend so each frame is one multiply and one add."""
    pixels = np.array(layer).astype(np.uint16)
    alpha = pixels[..., 3:]
    return (pixels[..., :3] * alpha // 255).astype(np.uint16), 255 - alpha


def _breath(t: float, total: float, amount: float) -> float:  # times in seconds
    """Zoom that swells and sinks a whole number of times, so a loop has no jump."""
    breaths = max(1, round(total / BREATH_SECONDS))
    return 1 / (1 + amount * (1 - np.cos(2 * np.pi * breaths * t / total)) / 2)


def _zoom(picture: Image.Image, scale: float, center, quality) -> Image.Image:
    x, y = center
    return picture.transform(picture.size, Image.Transform.AFFINE,
                             (scale, 0, x * (1 - scale), 0, scale, y * (1 - scale)), quality)


def _clip_seconds(path: Path) -> float:
    reader = imageio_ffmpeg.read_frames(str(path))
    try:
        return next(reader)["duration"]
    finally:
        reader.close()


def clip_plan(spans: list[tuple[float, float, list]], cut: float, frames: int) -> list[tuple]:
    """(clip, use number, frame count) for every cut. A span has its own clips."""
    plan, uses, begin = [], {}, 0
    for number, (start, end, clips) in enumerate(spans):
        # Cuts are counted in frames, so rounding errors cannot add up.
        finish = frames if number == len(spans) - 1 else round(end * FPS)
        count = max(1, round((finish - begin) / FPS / cut))
        edges = [begin + round((finish - begin) * i / count) for i in range(count + 1)]
        for index, (first, last) in enumerate(zip(edges, edges[1:])):
            clip = clips[index % len(clips)]["path"]
            if plan and is_brand(clip) and plan[-1][0] == clip:
                plan[-1] = (clip, plan[-1][1], plan[-1][2] + last - first)  # it rolls on without a cut
                continue
            uses[clip] = uses.get(clip, -1) + 1
            plan.append((clip, uses[clip], last - first))
        begin = finish
    return plan


def studio_frame_product(img_or_path: Image.Image | Path, size: tuple[int, int],
                         pad_ratio: float = 0.11) -> Image.Image:
    """Frame any product photo inside a dark-gradient studio card with aspect-preserving `contain`
    padding (10-12% breathing room), subtle ambient glow, and drop shadow — never cropping the device.
    """
    import product_visuals as pv
    return pv.compose_studio_product_card(
        img_or_path, size, pad_ratio=pad_ratio, corner_radius=0,
    ).convert("RGB")


def _clip_dimensions(path: Path) -> tuple[int, int]:
    """Read (width, height) of a video or image file for aspect-ratio-safe framing."""
    if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
        with Image.open(path) as im:
            return im.size
    reader = imageio_ffmpeg.read_frames(str(path))
    try:
        meta = next(reader)
        sz = meta.get("size") or (0, 0)
        return int(sz[0]), int(sz[1])
    finally:
        reader.close()


def _screen_video(plan: list[tuple], size: tuple[int, int], cut: float, name: str) -> Path:
    """Cut and join the clips that play on the studio screen (never cropping product photos)."""
    folder = WORK_DIR / f"cuts_{name}"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    img_exts = {".png", ".jpg", ".jpeg", ".webp"}
    lengths = {clip: (999.0 if clip.suffix.lower() in img_exts else _clip_seconds(clip))
               for clip, *_ in plan}
    dims = {clip: _clip_dimensions(clip) for clip, *_ in plan}
    names = []
    target_ar = size[0] / max(1, size[1])
    for index, (clip, use, count) in enumerate(plan):
        path = folder / f"cut_{index:03}.mp4"
        if clip.suffix.lower() in img_exts:
            # Product still image: render onto dark-gradient studio card with 11% contain padding + drop shadow
            card_png = folder / f"studio_{index:03}.png"
            studio_frame_product(clip, size, pad_ratio=0.11).save(card_png)
            run_ffmpeg(
                "-loop", "1", "-i", card_png, "-an",
                "-vf", f"setsar=1,fps={FPS},format=yuv420p",
                "-frames:v", count, "-c:v", "libx264", "-preset", "veryfast", "-crf", 16, path)
            names.append(path.name)
            continue

        # A clip used again shows another moment, when it is long enough.
        spare = max(0.0, lengths[clip] - count / FPS - 0.2)
        start = (use * cut) % spare if spare > 0.5 else 0.0
        cw, ch = dims[clip]
        clip_ar = (cw / ch) if (cw > 0 and ch > 0) else target_ar
        # If source aspect ratio differs strongly from screen box (e.g. vertical/square device clip),
        # use aspect-preserving `contain` inside a dark-navy studio frame with 10% padding (never crop device!)
        if not is_brand(clip) and (clip_ar / target_ar > 1.35 or target_ar / clip_ar > 1.35):
            pad_w, pad_h = int(size[0] * 0.80), int(size[1] * 0.80)
            vf = (
                f"scale={pad_w}:{pad_h}:force_original_aspect_ratio=decrease,"
                f"pad={size[0]}:{size[1]}:(ow-iw)/2:(oh-ih)/2:color=#081022,"
                f"setsar=1,fps={FPS},format=yuv420p"
            )
        else:
            vf = (
                f"scale={size[0]}:{size[1]}:force_original_aspect_ratio=increase,"
                f"crop={size[0]}:{size[1]},setsar=1,fps={FPS},format=yuv420p"
            )
        run_ffmpeg(
            "-stream_loop", -1, "-ss", f"{start:.3f}", "-i", clip, "-an",
            "-vf", vf,
            "-frames:v", count, "-c:v", "libx264", "-preset", "veryfast", "-crf", 16, path)
        names.append(path.name)
    listing = folder / "list.txt"
    listing.write_text("".join(f"file '{name}'\n" for name in names), encoding="utf-8")
    joined = folder / "screen.mp4"
    run_ffmpeg("-f", "concat", "-safe", 0, "-i", listing, "-c", "copy", joined)
    return joined


def _frames(path: Path, size: tuple[int, int]):
    """Decode a video one frame at a time; the last frame repeats if it ends early."""
    reader = imageio_ffmpeg.read_frames(str(path), pix_fmt="rgb24")
    next(reader)  # information about the file
    frame = None
    try:
        for data in reader:
            frame = np.frombuffer(data, np.uint8).reshape(size[1], size[0], 3)
            yield frame
    finally:
        reader.close()
    if frame is None:
        raise PipelineError(f"{path.name} has no pictures")
    while True:
        yield frame


def _encode(target: Path, size: tuple[int, int], frames, count: int,
            track: Soundtrack) -> Path:
    target.parent.mkdir(exist_ok=True)
    sound = WORK_DIR / f"{target.stem}.wav"
    with wave.open(str(sound), "wb") as file:
        file.setnchannels(2)
        file.setsampwidth(2)
        file.setframerate(SAMPLE_RATE)
        file.writeframes((np.clip(track.mix, -1, 1) * 32767).astype("<i2").tobytes())
    temp, log = target.with_name(f"rendering_{target.name}"), WORK_DIR / f"{target.stem}.log"
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}",
               "-r", str(FPS), "-i", "-", "-i", str(sound), "-map", "0:v", "-map", "1:a",
               "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
               "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
               "-c:v", "libx264", "-preset", "veryfast", "-threads", "0", "-crf", "23", "-g", str(FPS * 2),
               "-c:a", "aac", "-b:a", "160k", "-t", f"{count / FPS:.4f}",
               "-movflags", "+faststart", "-use_editlist", "0", str(temp)]
    with log.open("wb") as errors:
        encoder = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors)
        try:
            for frame in frames:
                encoder.stdin.write(frame)
            encoder.stdin.close()
        except OSError:
            pass  # ffmpeg stopped; its own message below says why
        except BaseException:
            encoder.kill()
            raise
        finally:
            encoder.wait()
    if encoder.returncode:
        raise PipelineError("ffmpeg failed: " + log.read_text("utf-8", "replace")[-800:])
    temp.replace(target)
    return target


def _caption_index(track: Soundtrack, count: int) -> np.ndarray:
    """Number of the caption for every frame. The first one also covers the opening music."""
    starts = [start for start, *_ in track.captions]
    times = np.arange(count) / FPS
    return np.maximum(0, np.searchsorted(starts, times + 1e-6, side="right") - 1)


def _spans(sections: list[dict], clips: list[list[dict]], track: Soundtrack) -> list[tuple]:
    """Time and clips of every section. Intro and outro show a clip of each story told."""
    shown = list(dict.fromkeys(s["story"] for s in sections if s["story"] is not None))
    mixed = [clips[n][0] for n in shown] if len(shown) > 1 else clips[shown[0]]
    edges = [0.0, *track.section_starts[1:], track.seconds]
    return [(start, end, mixed if section["story"] is None else clips[section["story"]])
            for section, start, end in zip(sections, edges, edges[1:])]


class _Screen:
    """Places a flat picture on the tilted glass screen of the studio."""

    def __init__(self):
        self.box, self.matrix = _perspective(SCREEN_CORNERS, SCREEN_CLIP)
        self.size = (self.box[2] - self.box[0], self.box[3] - self.box[1])
        big = Image.new("L", (self.size[0] * 4, self.size[1] * 4))
        ImageDraw.Draw(big).polygon([((x - self.box[0]) * 4, (y - self.box[1]) * 4)
                                     for x, y in SCREEN_OUTLINE], fill=240)
        self.mask = big.resize(self.size, Image.Resampling.LANCZOS)  # a little see-through
        self.glass = Image.new("RGB", self.size, (40, 170, 220))

    def put(self, studio: Image.Image, content: Image.Image) -> None:
        picture = content.transform(self.size, Image.Transform.PERSPECTIVE, self.matrix,
                                    Image.Resampling.BICUBIC)
        studio.paste(Image.blend(picture, self.glass, 0.08), self.box[:2], self.mask)


# ---------------------------------------------------------------- 9:16 reel

def _source_badge(studio: Image.Image, painter: TextPainter, source: str) -> None:
    """A small dark pill with the name of the publisher."""
    text, size = f"Source: {source}", 26
    while painter.width(text, size) > 270 and size > 16:
        size -= 1
    half, (x, y) = painter.width(text, size) / 2 + 18, REEL_SOURCE
    shape = Image.new("L", studio.size)
    ImageDraw.Draw(shape).rounded_rectangle((x - half, y - 23, x + half, y + 23), 23, fill=205)
    studio.paste((8, 20, 40), mask=shape)
    _write(studio, painter, text, size, REEL_SOURCE, (205, 228, 245))


def render_reel(script: dict, parts: list[dict], clips: list[list[dict]]) -> Path:
    painter, sections = TextPainter(), script["ig_script"]["sections"]
    track = build_soundtrack(painter, sections, parts, REEL_TEXT, REEL_GAP, loop=True)
    count = int(track.seconds * FPS)
    closed, opened = _anchor(CLOSED_FILE), _anchor(OPEN_FILE)
    studio, screen = closed.copy(), _Screen()
    _write(studio, painter, BADGE, 42, TOP_TAB, WHITE)
    _write(studio, painter, banner_label("reel", bool(script.get("breaking"))), 36, BOTTOM_TAB, WHITE)
    # The source badge follows the story that is being told.
    studios = []
    for section in sections:
        studios.append(studio.copy())
        if section["story"] is not None:
            _source_badge(studios[-1], painter, script["stories"][section["story"]]["source"])
    mouth = make_mouth(closed, opened, track.voice, SAMPLE_RATE, FPS, count)
    strip = (0, BANNER_TOP, REEL[0], BANNER_BOTTOM)
    layers = [_blend_ready(caption_layer(painter, caption, YELLOW if section == 0 else WHITE,
                                         REEL_TEXT, REEL).crop(strip)) if (caption := subtitle_text(text))
              else None for _, text, section in track.captions]
    plan = clip_plan(_spans(sections, clips, track), REEL_CUT, count)
    video = _frames(_screen_video(plan, SCREEN_CLIP, REEL_CUT, "reel"), SCREEN_CLIP)
    shown = _caption_index(track, count)
    # Always-on slow readable Dual-Mode Rolling Ticker (54 px/sec, raised clear of Shorts/Reels UI)
    ticker = RollingTicker(REEL[0], bar_height=68, clearance=112, include_deals=True, fps=FPS, speed_px=54.0)

    def pictures():
        for number in range(count):
            picture = studios[track.captions[shown[number]][2]].copy()
            screen.put(picture, Image.fromarray(next(video)))
            picture.paste(mouth(number), MOUTH_BOX[:2])
            # The zoom is centred on the banner, so the banner stays still under its text.
            scale = _breath(number / FPS, count / FPS, REEL_ZOOM)
            frame = np.array(_zoom(picture, scale, REEL_TEXT.center, Image.Resampling.BICUBIC))
            overlay = layers[shown[number]]
            if overlay is not None:
                color, keep = overlay
                banner = frame[BANNER_TOP:BANNER_BOTTOM].astype(np.uint16)
                frame[BANNER_TOP:BANNER_BOTTOM] = banner * keep // 255 + color
            frame[REEL[1] - ticker.total_height:] = ticker.render(number)
            yield frame

    try:
        return _encode(REEL_FILE, REEL, pictures(), count, track)
    finally:
        video.close()


# ---------------------------------------------------------------- 16:9 bulletin

def _topic_tile(painter: TextPainter, number: int, category: str) -> Image.Image:
    """What the small glass screen beside the anchor shows: number and topic of the story."""
    width, height = SCREEN_CLIP
    shade = np.linspace(0, 1, height)[:, None, None]
    tile = Image.fromarray((np.array([10, 40, 78]) * (1 - shade) + np.array([4, 12, 30]) * shade)
                           .repeat(width, 1).astype(np.uint8))
    heading, size = (str(number), 190) if number else ("TECH", 96)
    _write(tile, painter, heading, size, (width / 2, 170), CYAN)
    label = TOPIC_LABELS.get(category, "TOP NEWS") if category else "TOP NEWS"
    lines = label.split(" & ")
    for row, line in enumerate(lines):
        size = min(48, int(48 * 280 / max(1, painter.width(line, 48))))
        _write(tile, painter, line, size, (width / 2, 350 + (row - (len(lines) - 1) / 2) * 66),
               WHITE)
    return tile


def _wide_background(closed: Image.Image) -> Image.Image:
    """A dark, out of focus version of the studio behind everything."""
    back = ImageOps.fit(closed, WIDE, Image.Resampling.BICUBIC, centering=(0.5, 0.3))
    back = back.filter(ImageFilter.GaussianBlur(70))
    return Image.blend(back, Image.new("RGB", WIDE, (5, 14, 34)), 0.72)


def _wide_base(painter, background, closed, tile, badge: str = BADGE) -> Image.Image:
    """Everything that stays still while one story is told."""
    studio = closed.copy()
    _Screen().put(studio, tile)
    bottom = PANEL_TOP + PANEL[1] * 4 // 3
    panel = studio.crop((0, PANEL_TOP, REEL[0], bottom)).resize(PANEL, Image.Resampling.LANCZOS)
    fade = np.full(PANEL[0], 255.0)
    fade[-110:] = np.linspace(255, 0, 110)
    mask = Image.fromarray(np.tile(fade.astype(np.uint8), (PANEL[1], 1)))
    base = background.copy()
    base.paste(panel, (0, 0), mask)
    # Glowing frame of the big screen.
    left, top, right, low = MEDIA_BOX
    glow = Image.new("L", WIDE)
    ImageDraw.Draw(glow).rectangle((left - 5, top - 5, right + 4, low + 4), outline=255, width=7)
    base.paste(CYAN, mask=glow.filter(ImageFilter.GaussianBlur(9)))
    ImageDraw.Draw(base).rectangle((left - 3, top - 3, right + 2, low + 2), outline=CYAN, width=3)
    # Red tab and channel name above.
    draw = ImageDraw.Draw(base)
    draw.polygon([(left, 62), (left + 372, 62), (left + 348, 122), (left, 122)], fill=RED)
    _write(base, painter, badge, 36, (left + 178, 92), WHITE)
    handle = painter.width(HANDLE, 34)
    _write(base, painter, HANDLE, 34, (right - handle / 2, 92), WHITE)
    return base


def _wide_strip(painter: TextPainter, headline: str, source: str, label: str = BULLETIN_BANNER,
                bar=(14, 22, 40)) -> Image.Image:
    """The banner without its caption: headline bar above, dark blue field below."""
    width, height = WIDE[0], WIDE[1] - STRIP_TOP
    shade = np.linspace(0, 1, height)[:, None, None]
    field = np.array([9, 34, 78]) * (1 - shade) + np.array([4, 12, 32]) * shade
    strip = Image.fromarray(field.repeat(width, 1).astype(np.uint8))
    draw = ImageDraw.Draw(strip)
    draw.rectangle((0, 0, width, 62), fill=bar)
    draw.rectangle((0, 62, width, 65), fill=CYAN)
    draw.rectangle((0, 0, width, 2), fill=RED)
    draw.polygon([(0, 2), (330, 2), (300, 62), (0, 62)], fill=RED)
    label_size = 30
    while painter.width(label, label_size) > 280 and label_size > 20:
        label_size -= 2
    _write(strip, painter, label, label_size, (152, 32), WHITE)
    room = 1540
    if source:
        text = f"Source: {source}"
        room -= painter.width(text, 28) + 60
        _write(strip, painter, text, 28, (1880 - painter.width(text, 28) / 2, 33), (190, 215, 235))
    size = 40
    while painter.width(headline, size) > room and size > 26:
        size -= 2
    _write(strip, painter, headline, size, (350 + painter.width(headline, size) / 2, 33), YELLOW)
    return strip


def cutaway_plan(sections: list[dict], captions: list[tuple], edges: list[float]) -> list[tuple]:
    """(start, end, story) in seconds of every full-screen part. They change with the captions."""
    plan = []
    starts = [start for start, *_ in captions]
    for section, begin, end in zip(sections, edges, edges[1:]):
        if section["story"] is None:
            continue
        wanted = begin + CUTAWAY_FIRST
        while True:
            start = next((s for s in starts if s >= wanted), None)
            # The anchor comes back before the story ends.
            if start is None or start + CUTAWAY_SECONDS[0] > end - 3:
                break
            low, high = start + CUTAWAY_SECONDS[0], min(start + CUTAWAY_SECONDS[1], end - 3)
            finish = max((s for s in starts if low <= s <= high), default=min(start + 6.5, high))
            plan.append((start, finish, section["story"]))
            wanted = finish + CUTAWAY_EVERY - CUTAWAY_SECONDS[0]
    return plan


def _cutaway_clips(cutaways: list[tuple], plan: list[tuple], clips: list[list[dict]]) -> list[tuple]:
    """A shot for every cutaway: the least used clip that is not on the studio screen just then."""
    uses = {}
    for clip, *_ in plan:
        uses[clip] = uses.get(clip, 0) + 1
    on_screen = np.repeat(np.arange(len(plan)), [frames for *_, frames in plan])
    result = []
    for start, end, story in cutaways:
        first, last = round(start * FPS), round(end * FPS)
        busy = {plan[i][0] for i in on_screen[first:last]}
        paths = [clip["path"] for clip in clips[story] if not is_brand(clip["path"])]
        path = min([p for p in paths if p not in busy] or paths, key=lambda p: uses.get(p, 0))
        uses[path] = uses.get(path, 0) + 1
        result.append((path, uses[path] - 1, last - first))
    return result


def _cutaway_bands(painter: TextPainter, text: str, source: str) -> list[tuple]:
    """Source and channel name over full-screen footage (and English subtitle only if enabled)."""
    layer = Image.new("RGBA", WIDE)
    caption = subtitle_text(text)
    if caption:
        shade = np.zeros((WIDE[1], WIDE[0]), np.uint8)
        top, low = CUTAWAY_LOW
        shade[top:low] = (np.linspace(0, 1, low - top) ** 0.6 * 215).astype(np.uint8)[:, None]
        layer.paste((4, 12, 32), mask=Image.fromarray(shade))
        layer.putalpha(Image.fromarray(shade))
    middle = sum(CUTAWAY_TOP) // 2
    for label, left_side, color in ((f"Source: {source}", True, (8, 20, 40, 215)),
                                    (HANDLE, False, (*RED, 235))):
        half = painter.width(label, 30) / 2 + 22
        x = 48 + half if left_side else WIDE[0] - 48 - half
        ImageDraw.Draw(layer).rounded_rectangle((x - half, middle - 27, x + half, middle + 27), 12,
                                                fill=color)
        words = Image.new("RGBA", WIDE, WHITE)
        words.putalpha(ink_text(painter, [label], 30, (x, middle), WIDE))
        layer = Image.alpha_composite(layer, words)
    rows_to_blend = [CUTAWAY_TOP]
    if caption:
        layer = Image.alpha_composite(layer, caption_layer(painter, caption, WHITE, CUTAWAY_TEXT, WIDE))
        rows_to_blend.append(CUTAWAY_LOW)
    return [(slice(*rows), *_blend_ready(layer.crop((0, rows[0], WIDE[0], rows[1]))))
            for rows in rows_to_blend]


def render_thumbnail(script: dict, clips: list[list[dict]]) -> Path:
    """Avatar-free 1280x720 high-CTR thumbnail: exact model/story visual (or clean spec card) + 2-4 bold words."""
    import product_visuals as pv

    painter = TextPainter()
    section = next(s for s in script["yt_script"]["sections"] if s["story"] is not None)
    story = script["stories"][section["story"]]
    clip = clips[section["story"]][0]["path"]
    shot: Path | None = WORK_DIR / "thumbnail_shot.png"
    if is_brand(clip):
        topic_text = f"{story.get('subject', '')} {story.get('title', '')} {story.get('category', '')}"
        cat = pv.detect_device_category(topic_text)
        fetched = pv.fetch_product_images(
            [story.get("subject") or story.get("title") or "modern technology gadget"],
            WORK_DIR / "thumb_images", max_images=1, category=cat,
        )
        # Never show a wrong/generic fallback photo: fall back cleanly to branded spec card (None)
        shot = fetched[0] if fetched else None
    else:
        run_ffmpeg("-ss", f"{_clip_seconds(clip) / 2:.2f}", "-i", clip, "-frames:v", 1, shot)
    raw_hook = str(section.get("headline") or story.get("title") or "വലിയ വാർത്ത!")
    # Keep 2-3 punchy words for mobile-first readability (strip trailing ':' and filler words)
    short_hook = " ".join(raw_hook.split()[:3])
    thumb_words = pv.validate_thumb_text(short_hook, fallback="വലിയ വാർത്ത!")
    topic_blob = f"{story.get('category', '')} {story.get('title', '')} {raw_hook}".lower()
    if any(k in topic_blob for k in ("scam", "fraud", "upi", "whatsapp", "hack", "breach", "തട്ടിപ്പ്", "cyber")):
        badge = "SCAM ALERT"
    elif any(k in topic_blob for k in ("deal", "offer", "price drop", "qatar", "saving", "amazon", "flipkart", "ലാഭം")):
        badge = "DEAL ALERT"
    elif script.get("breaking"):
        badge = "BREAKING"
    else:
        badge = "TECH ALERT"
    return pv.render_ctr_thumbnail(
        shot, thumb_words, badge, THUMBNAIL_FILE,
        fallback_spec_title=str(story.get("subject") or story.get("title") or "TECH ALERT")[:32],
        painter=painter,
    )


def render_bulletin(script: dict, parts: list[dict], clips: list[list[dict]]) -> tuple[Path, list[float]]:
    """Make the bulletin. Also returns when every section starts, for the chapters."""
    painter, sections = TextPainter(), script["yt_script"]["sections"]
    stories = script["stories"]
    track = build_soundtrack(painter, sections, parts, WIDE_TEXT, WIDE_GAP)
    count = int(track.seconds * FPS)
    closed, opened = _anchor(CLOSED_FILE), _anchor(OPEN_FILE)
    mouth = make_mouth(closed, opened, track.voice, SAMPLE_RATE, FPS, count)
    background = _wide_background(closed)
    # A breaking bulletin has a red headline bar.
    look = ({"label": banner_label("bulletin", True), "bar": (150, 10, 26)} if script.get("breaking")
            else {"label": banner_label("bulletin", False)})
    opening = english_only(sections[1].get("chapter", ""), INTRO_HEADLINE) if script.get("breaking") else INTRO_HEADLINE
    bases, strips = [], []
    for section in sections:
        story = None if section["story"] is None else stories[section["story"]]
        tile = _topic_tile(painter, 0 if story is None else section["story"] + 1,
                           story and story["category"])
        bases.append(np.array(_wide_base(painter, background, closed, tile)))
        bar_text = english_only(section.get("chapter", ""),
                                story.get("subject", "") if story else opening) or opening
        strips.append(_wide_strip(painter, bar_text,
                                  story["source"] if story else "", **look))
    panels = [Image.fromarray(base[:, :PANEL[0]]) for base in bases]
    spot = (MOUTH_BOX[0] * 3 // 4, (MOUTH_BOX[1] - PANEL_TOP) * 3 // 4)
    left, top, right, low = MEDIA_BOX
    size = (right - left, low - top)
    plan = clip_plan(_spans(sections, clips, track), WIDE_CUT, count)
    video = _frames(_screen_video(plan, size, WIDE_CUT, "bulletin"), size)
    edges = [0.0, *track.section_starts[1:], track.seconds]
    # A story without footage of its own stays in the studio.
    cutaways = [cutaway for cutaway in cutaway_plan(sections, track.captions, edges)
                if not is_brand(clips[cutaway[2]][0]["path"])]
    full = _frames(_screen_video(_cutaway_clips(cutaways, plan, clips), WIDE, WIDE_CUT, "cutaway"),
                   WIDE) if cutaways else None
    story_at = np.full(count, -1)  # the story whose footage fills the screen, or -1
    for start, end, story in cutaways:
        story_at[round(start * FPS):round(end * FPS)] = story
    shown = _caption_index(track, count)
    small = {}  # mouth pictures at three quarters of their size

    def small_mouth(number):
        picture = mouth(number)
        if id(picture) not in small:
            if len(small) > 50:  # cloud pictures are all different
                small.clear()
            box = (picture.width * 3 // 4, picture.height * 3 // 4)
            small[id(picture)] = (picture, picture.resize(box, Image.Resampling.LANCZOS))
        return small[id(picture)][1]

    # Always-on slow readable Dual-Mode Rolling Ticker (58 px/sec, raised clear of YouTube controls)
    ticker = RollingTicker(WIDE[0], bar_height=58, clearance=52, include_deals=True, fps=FPS, speed_px=58.0)

    def pictures():
        current, frame, strip, bands = None, None, None, None
        for number in range(count):
            _, text, section = track.captions[shown[number]]
            screen = next(video)  # keeps running behind a cutaway
            changed, current = current != (shown[number], story_at[number]), (
                shown[number], story_at[number])
            if story_at[number] >= 0:
                if changed:
                    bands = _cutaway_bands(painter, text, stories[story_at[number]]["source"])
                frame = next(full).copy()
                for rows, color, keep in bands:
                    frame[rows] = frame[rows].astype(np.uint16) * keep // 255 + color
                frame[WIDE[1] - ticker.total_height:] = ticker.render(number)
                yield frame
                continue
            if changed:
                frame = bases[section].copy()
                caption = subtitle_text(text)
                if caption:
                    layer = caption_layer(painter, caption, WHITE, WIDE_TEXT, strips[section].size)
                    strip = np.array(Image.alpha_composite(strips[section].convert("RGBA"), layer)
                                     .convert("RGB"))
                else:
                    strip = np.array(strips[section])
            panel = panels[section].copy()
            panel.paste(small_mouth(number), spot)
            # Zooming around the bottom right corner keeps the seam to the background still.
            frame[:, :PANEL[0]] = np.asarray(_zoom(
                panel, _breath(number / FPS, count / FPS, WIDE_ZOOM), PANEL, Image.Resampling.BILINEAR))
            frame[top:low, left:right] = screen
            frame[STRIP_TOP:] = strip
            frame[WIDE[1] - ticker.total_height:] = ticker.render(number)
            yield frame

    try:
        return _encode(BULLETIN_FILE, WIDE, pictures(), count, track), \
            track.section_starts
    finally:
        video.close()
        if full:
            full.close()


def video_seconds(parts: list[dict], name: str) -> float:
    """Length of the finished video for these recordings."""
    gap = REEL_GAP if name == "reel" else WIDE_GAP
    music = INTRO_SECONDS if theme_file() else 0.0
    music += LOOP_SECONDS if name == "reel" else OUTRO_SECONDS if theme_file() else 0.3
    return sum(part["duration"] for part in parts) + gap * (len(parts) - 1) + music


def verify_video(path: Path, name: str, script: dict, min_bytes: int = 50_000) -> dict:
    """Pre-publish quality gate: verify streams, resolution, duration, non-blank frame, ticker & editorial rules."""
    import quality_gate as qg

    expected = REEL if name == "reel" else WIDE
    if name == "reel":
        low, high = (25, 95)
    elif script.get("highlight"):
        low, high = (420, 750)
    elif script.get("breaking"):
        low, high = (75, 165)
    else:
        low, high = (120, 420)
    info = qg.check_video_quality(
        path, expected, (low, high),
        ticker_speed=54.0 if name == "reel" else 58.0,
        source_audio_muted=True, min_bytes=min_bytes,
    )
    key = "ig_script" if name == "reel" else "yt_script"
    own = script.get(key) or {}
    for credit in own.get("credits") or []:
        if re.search(r"\b(?:pixabay|pexels)\b", credit, re.I):
            raise PipelineError(f"Pre-publish quality gate failed: generic stock credit '{credit}' is not allowed")
    spoken = " ".join([own.get("title", ""), *(s.get("tts_text", "") for s in own.get("sections", []))])
    if re.search(r"12\s*HOUR\s*UPDATE|(?:12|പന്ത്രണ്ട്)\s*മണിക്കൂറ(?:ിനുള്ള|ിനക)", spoken, re.I):
        raise PipelineError("Pre-publish quality gate failed: forbidden '12-hour' phrasing found in script")
    qg.enforce_script_quality(
        title=own.get("title", ""),
        segments=[s.get("tts_text", "") for s in own.get("sections", [])],
        require_signoff=False,
        stories=script.get("stories") or [],
        breaking_single_story=bool(script.get("breaking") and name != "reel"),
    )
    print(f"  Quality gate passed: {path.name} ({info['size'][0]}x{info['size'][1]}, {info['seconds']:.1f}s, audio+ticker OK)")
    return {"size": info["size"], "seconds": info["seconds"]}
