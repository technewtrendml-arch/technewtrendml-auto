"""Special Bulletin Pipeline — Non-Live Avatar + Background B-Roll for @technewtrendml.

Produces a normal YouTube video (1920x1080 wide) or vertical Short (1080x1920 short) — NOT a live
stream — featuring a foreground corner news avatar speaking pure Malayalam (ml-IN-Chirp3-HD-Puck)
over muted, logo-cropped background B-roll inside our 100% opaque @technewtrendml news overlay.

Usage:
  python special_bulletin.py --script scripts/sample_openai_eim1_bulletin.json --dry-run
  python special_bulletin.py --script scripts/sample_openai_eim1_bulletin.json --format short
  python special_bulletin.py --script scripts/sample_openai_eim1_bulletin.json --format wide --upload
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import product_visuals as pv
import quality_gate as qg
import render_reel as studio
import telegram_notify as telegram
import upload_reel as instagram
import upload_youtube as youtube
from captions import FONT_DIR, TextPainter, ensure_font
from common import OUTPUT_DIR, ROOT, WORK_DIR, PipelineError, run_ffmpeg
from fetch_media import SAMPLE_RATE, cloud_voice
from generate_script import (BANNED_FILLERS_RE, GENERIC_TITLE_RE, THIRD_PARTY_CHANNELS_RE,
                             _check_title, _clean)
from lip_sync import LEVELS, MOUTH_BOX, _face_mask, _on_face, mouth_openness, mouth_shapes
from soundtrack import BED_LEVEL, DUCKED_LEVEL, _decode, loop_music, theme_file, trim_theme
from spoken import prepare_tts_text
from ticker_bar import RollingTicker

FPS = studio.FPS
WIDE_SIZE = (1920, 1080)
SHORT_SIZE = (1080, 1920)
LOGO_CROP_RATIO = 0.88  # trims 6% off every outer edge of B-roll to hide external watermarks
SPECIAL_WORK = WORK_DIR / "special_bulletin"
MAX_SPECIAL_WORDS = 280   # strictly ~1:30-2:00 min max (~240-280 crisp Malayalam words, ONE story)
MAX_SPECIAL_CHARS = 2500  # hard ceiling matching ~2:00 min at ml-IN-Chirp3-HD-Puck speed


def _ui_font(size: int) -> ImageFont.FreeTypeFont:
    ensure_font("NotoSans")
    return ImageFont.truetype(str(FONT_DIR / "NotoSans-Bold.ttf"), size)


def validate_special_script(data: dict) -> dict:
    """Strictly validate ONE major story, <= 2 min (~240-280 words), High-CTR title, pure Malayalam, zero third-party."""
    if not isinstance(data, dict):
        raise PipelineError("Special Bulletin script must be a JSON object")

    if isinstance(data.get("stories"), list) and len(data["stories"]) > 1:
        raise PipelineError("Breaking Special Bulletin must cover strictly ONE major story per video")

    title = pv.sanitize_hook_title(_check_title(str(data.get("title") or "")), max_core=65)
    if GENERIC_TITLE_RE.search(title):
        raise PipelineError("Special Bulletin title uses a forbidden generic label or leading date")

    headline = _clean(str(data.get("headline") or "BREAKING TECH SPECIAL"))[:56]
    qg.assert_no_missing_glyphs(headline, label="special bulletin headline")
    source = studio.english_only(str(data.get("source") or ""), "OFFICIAL REPORT")
    description = _clean(str(data.get("description") or ""))
    if THIRD_PARTY_CHANNELS_RE.search(f"{title} {headline} {source} {description}"):
        raise PipelineError("Third-party YouTube channel or creator name detected in metadata")

    segments = data.get("segments") or []
    if not isinstance(segments, list) or not segments:
        raise PipelineError("Special Bulletin requires at least one spoken segment in 'segments'")

    checked_segments = []
    for idx, seg in enumerate(segments):
        text = _clean(str(seg.get("tts_text") if isinstance(seg, dict) else seg))
        if not text:
            raise PipelineError(f"Segment {idx} is empty")
        if not re.search(r"[\u0d00-\u0d7f]", text):
            raise PipelineError(f"Segment {idx} must be in Malayalam script")
        ascii_words = re.findall(r"[A-Za-z][A-Za-z0-9-]*", text)
        if ascii_words:
            raise PipelineError(f"Segment {idx} contains English ASCII words ({ascii_words[:6]}); use pure Malayalam script")
        if THIRD_PARTY_CHANNELS_RE.search(text):
            raise PipelineError(f"Segment {idx} mentions a forbidden third-party channel/creator")
        if BANNED_FILLERS_RE.search(text):
            raise PipelineError(f"Segment {idx} contains banned repetitive filler word (കൂട്ടുകാരെ, നന്ദി, സന്തോഷം, സ്വാഗതം)")
        checked_segments.append({
            "label": studio.english_only(str(seg.get("label") or f"PART {idx + 1}"), f"PART {idx + 1}")
            if isinstance(seg, dict) else f"PART {idx + 1}",
            "tts_text": text,
        })

    # Ensure mandatory closing sign-off on the final spoken segment
    checked_segments[-1]["tts_text"] = qg.ensure_signoff(checked_segments[-1]["tts_text"])

    combined = " ".join(s["tts_text"] for s in checked_segments)
    word_count = len(combined.split())
    if word_count > MAX_SPECIAL_WORDS or len(combined) > MAX_SPECIAL_CHARS:
        raise PipelineError(
            f"Special Bulletin exceeds 2-minute breaking cap ({word_count} words / {len(combined)} chars; "
            f"max {MAX_SPECIAL_WORDS} words / {MAX_SPECIAL_CHARS} chars for ONE crisp story)"
        )
    qg.enforce_script_quality(
        title=title,
        segments=[s["tts_text"] for s in checked_segments],
        require_signoff=True,
        require_subtitles_off=False,  # checked at publish time
    )

    thumb_text = pv.validate_thumb_text(str(data.get("thumbnail_text") or ""), fallback="വലിയ വാർത്ത!")
    thumb_badge = str(data.get("thumbnail_badge") or "BREAKING")[:22]
    qg.assert_no_missing_glyphs(thumb_badge, label="special thumbnail badge")
    return {
        "title": title,
        "headline": headline,
        "thumbnail_text": thumb_text,
        "thumbnail_badge": thumb_badge,
        "source": source,
        "description": description,
        "tags": [str(t).strip() for t in (data.get("tags") or []) if str(t).strip()][:15],
        "broll_queries": [str(q).strip() for q in (data.get("broll_queries") or []) if str(q).strip()],
        "segments": checked_segments,
    }


def _split_rgba(img: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    arr = np.array(img.convert("RGBA"), np.uint8)
    return arr[:, :, :3], arr[:, :, 3:4]


def _blend_region(frame: np.ndarray, x0: int, y0: int, rgb: np.ndarray, alpha: np.ndarray) -> None:
    h, w = rgb.shape[:2]
    region = frame[y0:y0 + h, x0:x0 + w]
    inv = 255 - alpha
    region[:] = ((region.astype(np.uint16) * inv + rgb.astype(np.uint16) * alpha) // 255).astype(np.uint8)


class SpecialStage:
    """Renders foreground corner lip-synced news avatar over product showcase / B-roll inside safe-area @technewtrendml frame."""

    def __init__(self, headline: str, source: str, fmt: str = "wide"):
        self.fmt = fmt
        self.size = WIDE_SIZE if fmt == "wide" else SHORT_SIZE
        w, h = self.size
        # Broadcast safe margins: ticker raised clearly above YouTube player controls (92px) & Shorts UI (180px)
        self.top_h = 96 if fmt == "wide" else 170
        self.bottom_bar_h = 62 if fmt == "wide" else 70
        self.bottom_clear = 92 if fmt == "wide" else 180
        self.bottom_h = self.bottom_bar_h + self.bottom_clear
        self.headline = " ".join((headline or "").split()).strip()
        self.source = " ".join((source or "").split()).strip().upper()
        self.painter = TextPainter()

        self.top_rgb, self.top_alpha = _split_rgba(self._build_top_bar())
        self.bot_rgb, self.bot_alpha = _split_rgba(self._build_bottom_bar())
        self.ticker = RollingTicker(
            w, bar_height=self.bottom_bar_h, clearance=self.bottom_clear,
            include_deals=True, fps=FPS, speed_px=58.0 if fmt == "wide" else 54.0,
        )
        self.avatar_box, self.avatar_cards = self._build_avatar_cards()

    def _build_top_bar(self) -> Image.Image:
        """Fully opaque top bar using HarfBuzz Malayalam+English shaping (ZERO □ tofu glyphs)."""
        w, h = self.size[0], self.top_h
        img = Image.new("RGBA", (w, h), (6, 12, 26, 255))
        draw = ImageDraw.Draw(img)
        draw.line([(0, h - 3), (w, h - 3)], fill=(56, 189, 248, 255), width=3)

        if self.fmt == "wide":
            draw.rounded_rectangle((48, 18, 326, 76), radius=29, fill=(204, 20, 36, 255))
            pv.draw_shaped_text(img, self.painter, "SPECIAL REPORT", 187, 56, 24, (255, 255, 255),
                                max_width=250, align="center", label="top badge")
            handle = "@technewtrendml"
            hw = int(self.painter.width(handle, 26))
            hx0 = w - hw - 102
            draw.rounded_rectangle((hx0, 18, w - 48, 76), radius=29,
                                   fill=(12, 26, 52, 255), outline=(56, 189, 248, 235), width=2)
            pv.draw_shaped_text(img, self.painter, handle, (hx0 + w - 48) / 2, 56, 26, (224, 242, 254),
                                max_width=hw + 20, align="center", label="handle")
            # Headline sits cleanly between SPECIAL REPORT pill and @technewtrendml pill with zero truncation!
            avail_w = max(400, hx0 - 368)
            pv.draw_shaped_text(img, self.painter, self.headline, 348, 58, 32, (248, 250, 252),
                                max_width=avail_w, min_size=18, label="top headline")
        else:
            pill_w = 360
            px0 = (w - pill_w) // 2
            draw.rounded_rectangle((px0, 20, px0 + pill_w, 72), radius=26, fill=(204, 20, 36, 255))
            pv.draw_shaped_text(img, self.painter, "SPECIAL REPORT", w / 2, 55, 26, (255, 255, 255),
                                max_width=320, align="center", label="top badge")
            pv.draw_shaped_text(img, self.painter, self.headline, w / 2, 134, 36, (248, 250, 252),
                                max_width=w - 80, min_size=18, align="center", label="top headline")
        return img

    def _build_bottom_bar(self) -> Image.Image:
        """100% fully opaque lower bar positioned cleanly above YouTube player controls."""
        w, h = self.size[0], self.bottom_h
        img = Image.new("RGBA", (w, h), (4, 8, 18, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, 0, w, self.bottom_bar_h), fill=(6, 12, 26, 255))
        draw.line([(0, 0), (w, 0)], fill=(56, 189, 248, 255), width=3)
        draw.line([(0, self.bottom_bar_h - 1), (w, self.bottom_bar_h - 1)], fill=(30, 58, 102, 255), width=1)
        return img

    def _build_avatar_cards(self) -> tuple[tuple[int, int, int, int], list[tuple[np.ndarray, np.ndarray]]]:
        """Build rounded foreground corner anchor portrait cards strictly inside safe margins above bottom ticker."""
        closed = studio._anchor(studio.CLOSED_FILE)
        opened = studio._anchor(studio.OPEN_FILE)
        mask = _face_mask()
        shapes = mouth_shapes(closed, opened)

        # Crop anchor portrait around head & shoulders from 1080x1920 anchor image
        crop_box = (110, 170, 970, 1230)
        card_size = (320, 390) if self.fmt == "wide" else (300, 344)
        margin_x = 48 if self.fmt == "wide" else 40
        margin_y = 22
        x0 = margin_x
        y0 = self.size[1] - self.bottom_h - card_size[1] - margin_y

        # Precompute rounded-rectangle alpha mask + cyan broadcast border
        radius = 28
        round_mask = Image.new("L", card_size, 0)
        ImageDraw.Draw(round_mask).rounded_rectangle((0, 0, card_size[0] - 1, card_size[1] - 1),
                                                     radius=radius, fill=255)
        border = Image.new("RGBA", card_size, (0, 0, 0, 0))
        ImageDraw.Draw(border).rounded_rectangle((2, 2, card_size[0] - 3, card_size[1] - 3),
                                                 radius=radius, outline=(56, 189, 248, 240), width=5)

        cards = []
        for shape in shapes:
            face = closed.copy()
            face.paste(_on_face(closed, shape, mask), MOUTH_BOX[:2])
            portrait = face.crop(crop_box).resize(card_size, Image.Resampling.LANCZOS).convert("RGBA")
            portrait.putalpha(round_mask)
            portrait = Image.alpha_composite(portrait, border)
            cards.append(_split_rgba(portrait))
        return (x0, y0, card_size[0], card_size[1]), cards

    def draw(self, bg_frame: np.ndarray, mouth_level: int = 0,
             frame_number: int = 0, force_ticker_mode: str = "") -> np.ndarray:
        frame = bg_frame.copy()
        w, h = self.size
        _blend_region(frame, 0, 0, self.top_rgb, self.top_alpha)
        # 100% solid opaque rolling dual-mode ticker (Sponsorship & active Amazon/Flipkart deals)
        frame[h - self.bottom_h:] = self.ticker.render(frame_number, force_mode=force_ticker_mode)
        x0, y0, _, _ = self.avatar_box
        av_rgb, av_alpha = self.avatar_cards[max(0, min(mouth_level, len(self.avatar_cards) - 1))]
        _blend_region(frame, x0, y0, av_rgb, av_alpha)
        return frame


def _select_broll_files(explicit: str = "") -> list[Path]:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise PipelineError(f"B-roll file not found: {path}")
        return [path]
    candidates = sorted(
        list((ROOT / "work" / "starship_media").glob("*.mp4"))
        + list((ROOT / "work" / "live_video").glob("*.mp4"))
    )
    if candidates:
        return candidates[:3]
    from brand_clip import brand_clip
    return [brand_clip()]


def _render_broll_track(clips: list[Path], size: tuple[int, int], frames: int, out_mp4: Path) -> Path:
    """Create a muted (-an), outer-edge logo-cropped continuous B-roll video matching target frames."""
    SPECIAL_WORK.mkdir(parents=True, exist_ok=True)
    w, h = size
    per = max(FPS * 4, frames // len(clips) + FPS)
    parts = []
    for idx, clip in enumerate(clips):
        part = SPECIAL_WORK / f"broll_{idx}.mp4"
        run_ffmpeg(
            "-stream_loop", -1, "-i", clip, "-an",
            "-vf", (f"crop=iw*{LOGO_CROP_RATIO:.2f}:ih*{LOGO_CROP_RATIO:.2f},"
                    f"scale={w}:{h}:force_original_aspect_ratio=increase,"
                    f"crop={w}:{h},setsar=1,fps={FPS},format=yuv420p"),
            "-frames:v", per, "-c:v", "libx264", "-preset", "veryfast", "-crf", 18, part,
        )
        parts.append(part)
    listing = SPECIAL_WORK / "broll_list.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
    run_ffmpeg("-f", "concat", "-safe", 0, "-i", listing, "-c", "copy", out_mp4)
    return out_mp4


def render_special_bulletin(script_path: Path, fmt: str = "wide", broll_path: str = "",
                            dry_run: bool = False, upload: bool = False) -> dict:
    raw = json.loads(script_path.read_text(encoding="utf-8"))
    script = validate_special_script(raw)
    SPECIAL_WORK.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(exist_ok=True)

    stage = SpecialStage(script["headline"], script["source"], fmt=fmt)
    out_name = f"special_bulletin_{fmt}.mp4"
    out_file = OUTPUT_DIR / out_name

    # Fetch verified studio visual for avatar-free 1280x720 thumbnail (falls back cleanly to spec card if None!)
    thumb_file = SPECIAL_WORK / f"special_bulletin_{fmt}_thumbnail.jpg"
    prod_imgs = pv.fetch_product_images(script.get("broll_queries") or [script["title"]], SPECIAL_WORK / "images", max_images=2)
    thumb_src = prod_imgs[0] if prod_imgs else None
    pv.render_ctr_thumbnail(
        thumb_src,
        script["thumbnail_text"],
        script["thumbnail_badge"],
        thumb_file,
        fallback_spec_title=script["headline"],
        painter=stage.painter,
    )

    if dry_run:
        # Render verification preview PNGs for BOTH Sponsorship ticker and active Deal ticker.
        if thumb_src is not None:
            bg_img = pv.compose_studio_product_card(thumb_src, stage.size, pad_ratio=0.11, corner_radius=0).convert("RGB")
        else:
            bg_img = pv.build_showcase_slide(
                None, {"product_name": script["headline"], "badge": script["thumbnail_badge"],
                       "highlights": [script["title"]]},
                stage.size, top_h=stage.top_h, bottom_h=stage.bottom_h, fmt=fmt, painter=stage.painter,
            )
        bg = np.array(bg_img, np.uint8)
        sponsor_png = SPECIAL_WORK / f"special_preview_{fmt}_sponsor.png"
        Image.fromarray(stage.draw(bg, mouth_level=LEVELS // 2, frame_number=25, force_ticker_mode="sponsor")).save(sponsor_png)
        previews = [str(sponsor_png)]
        if stage.ticker.has_deals:
            deal_png = SPECIAL_WORK / f"special_preview_{fmt}_deal.png"
            Image.fromarray(stage.draw(bg, mouth_level=LEVELS // 2, frame_number=25, force_ticker_mode="deal")).save(deal_png)
            previews.append(str(deal_png))
        print(f"DRY-RUN OK: validated '{script['title']}' (thumb='{script['thumbnail_text']}' [{script['thumbnail_badge']}], {len(script['segments'])} pure-Malayalam segments, deals_active={stage.ticker.has_deals})")
        print(f"Thumbnail: {thumb_file}")
        for p in previews:
            print(f"Preview frame: {p}")
        return {"script": script, "thumbnail": str(thumb_file), "previews": previews, "dry_run": True}

    # Synthesize pure Malayalam voice via Google Cloud ml-IN-Chirp3-HD-Puck
    texts = [prepare_tts_text(seg["tts_text"]) for seg in script["segments"]]
    raw_wavs = cloud_voice(texts, SPECIAL_WORK)
    voices = []
    pause = np.zeros(int(SAMPLE_RATE * 0.45), np.float32)
    for idx, wav in enumerate(raw_wavs):
        norm = SPECIAL_WORK / f"norm_{idx}.wav"
        run_ffmpeg("-i", wav, "-af", "loudnorm=I=-14:TP=-1.5:LRA=7", "-ar", SAMPLE_RATE, norm)
        voices.append(_decode(norm, 1)[:, 0])
        voices.append(pause)
    full_voice = np.concatenate(voices)
    total_frames = int(np.ceil(len(full_voice) / SAMPLE_RATE * FPS))
    levels = (mouth_openness(full_voice, SAMPLE_RATE, FPS, total_frames) * (LEVELS - 1)).round().astype(int)

    # Blend voice with subtle news_theme.mp3 bed (source B-roll audio strictly muted)
    theme_path = theme_file()
    if theme_path:
        theme = trim_theme(_decode(theme_path, 2, "-af", "loudnorm=I=-14:TP=-1.5"))
        bed = loop_music(theme, len(full_voice))[:len(full_voice)] * DUCKED_LEVEL
    else:
        bed = np.zeros((len(full_voice), 2), np.float32)
    mix = np.clip(bed + full_voice[:, None], -0.97, 0.97)
    audio_wav = SPECIAL_WORK / "special_mix.wav"
    audio_pcm = SPECIAL_WORK / "special_mix.pcm"
    audio_pcm.write_bytes((mix * 32767).astype("<i2").tobytes())
    run_ffmpeg("-f", "s16le", "-ar", SAMPLE_RATE, "-ac", "2", "-i", audio_pcm, audio_wav)

    broll_mp4 = _render_broll_track(_select_broll_files(broll_path), stage.size, total_frames,
                                    SPECIAL_WORK / "broll_joined.mp4")

    # Encode final Special Bulletin video (explicit -map 0:v -map 1:a)
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    encoder = subprocess.Popen(
        [ff, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{stage.size[0]}x{stage.size[1]}", "-r", str(FPS), "-i", "-",
         "-i", str(audio_wav), "-map", "0:v", "-map", "1:a",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out_file)],
        stdin=subprocess.PIPE,
    )
    reader = studio._frames(broll_mp4, stage.size)
    try:
        for i in range(total_frames):
            encoder.stdin.write(stage.draw(next(reader), int(levels[i]), frame_number=i))
    finally:
        reader.close()
        encoder.stdin.close()
        if encoder.wait() != 0:
            raise PipelineError("Special Bulletin ffmpeg encode failed")

    print(f"Rendered Special Bulletin: {out_file} ({total_frames / FPS:.1f}s)")
    qg.check_video_quality(
        out_file, stage.size, (15.0, 210.0),
        ticker_speed=stage.ticker.speed_px,
        source_audio_muted=True,
    )
    published, failed = {}, {}
    if upload:
        yt_label = "YouTube Short" if fmt == "short" else "YouTube Video"
        try:
            yt_url = qg.retry_with_backoff(
                lambda _: youtube.upload_file(
                    out_file,
                    title=script["title"],
                    description=script["description"],
                    tags=script["tags"],
                    short=(fmt == "short"),
                    thumbnail_path=thumb_file if fmt == "wide" else None,
                ),
                attempts=3, label=yt_label, notify_on_fail=False,
            )
            published[yt_label] = yt_url
            print(f"✅ {yt_label} Published: {yt_url}")
        except PipelineError as error:
            failed[yt_label] = str(error)
            print(f"❌ {yt_label} Upload Failed: {error}", file=sys.stderr)
        if fmt == "short" and instagram.connected():
            try:
                ig_url = qg.retry_with_backoff(
                    lambda _: instagram.upload_file(out_file, script["description"]),
                    attempts=3, label="Instagram Reel", notify_on_fail=False,
                )
                published["Instagram Reel"] = ig_url
                print(f"✅ Instagram Reel Published: {ig_url}")
            except PipelineError as error:
                failed["Instagram Reel"] = str(error)
                print(f"❌ Instagram Reel Upload Failed: {error}", file=sys.stderr)
        if telegram.connected():
            telegram.send(telegram.crosspost_status_message(
                f"special_{fmt}", script["title"], published, failed,
            ))
    return {"script": script, "output": str(out_file), "published": published, "failed": failed, "dry_run": False}


def main() -> int:
    parser = argparse.ArgumentParser(description="Non-Live Special Bulletin renderer (Avatar + B-Roll)")
    parser.add_argument("--script", required=True, help="Path to Special Bulletin JSON script")
    parser.add_argument("--format", choices=("wide", "short"), default="wide", help="16:9 wide video or 9:16 Short")
    parser.add_argument("--broll", default="", help="Optional explicit background B-roll MP4")
    parser.add_argument("--dry-run", action="store_true", help="Validate script & render visual preview PNG only")
    parser.add_argument("--upload", action="store_true", help="Upload rendered video as normal YouTube video/Short")
    args = parser.parse_args()
    try:
        render_special_bulletin(Path(args.script), fmt=args.format, broll_path=args.broll,
                                dry_run=args.dry_run, upload=args.upload)
        return 0
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
