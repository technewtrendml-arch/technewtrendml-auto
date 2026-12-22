"""Render a clean 9:16 Vertical YouTube Short / Reel promo for SpaceX Starship Flight 16.

Uses ONLY clean, host-free, watermark-free official Starship footage (cropped on outer edges)
framed inside our @technewtrendml branding overlay, with Google Cloud ml-IN-Chirp3-HD-Puck
Malayalam promo voiceover + ducked news_theme.mp3 music bed.

Usage:
  python make_starship_promo.py
"""
import argparse
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

from captions import FONT_DIR, ensure_font
from common import OUTPUT_DIR, ROOT, WORK_DIR, PipelineError, run_ffmpeg
from fetch_media import SAMPLE_RATE, cloud_voice
from soundtrack import theme_file

PROMO_FILE = ROOT / "starship_promo_short.mp4"
PROMO_WORK = WORK_DIR / "starship_promo"
SHORT_SIZE = (1080, 1920)
FPS = 30

# Exact Malayalam promo hook requested by the user (phonetic Malayalam for crisp Chirp 3 HD pronunciation).
PROMO_HOOK_DISPLAY = (
    "SpaceX Starship Flight 16 കുതിച്ചുയരാൻ തയ്യാറെടുക്കുന്നു! "
    "യഥാർത്ഥ വിക്ഷേപണം തത്സമയം മലയാളം കമന്ററിയോടെ കാണാൻ @technewtrendml സബ്സ്ക്രൈബ് ചെയ്യൂ!"
)
PROMO_HOOK_TTS = (
    "സ്പേസ് എക്സ് സ്റ്റാർഷിപ്പ് ഫ്ലൈറ്റ് സിക്സ്റ്റീൻ കുതിച്ചുയരാൻ തയ്യാറെടുക്കുന്നു! "
    "യഥാർത്ഥ വിക്ഷേപണം തത്സമയം മലയാളം കമന്ററിയോടെ കാണാൻ ടെക് ന്യൂ ട്രെൻഡ് എംഎൽ സബ്സ്ക്രൈബ് ചെയ്യൂ!"
)

# Clean, host-free, watermark-free local official Starship clips (path, start_sec, duration_sec)
CLIPS = [
    (ROOT / "work" / "live_video" / "story_0_1.mp4", 0.5, 10.0),      # Starbase Starship liftoff & exhaust plume
    (ROOT / "work" / "starship_media" / "starship_00.mp4", 0.5, 7.0), # Starbase Starfactory nosecones & boosters
    (ROOT / "work" / "starship_media" / "starship_01.mp4", 0.5, 7.0), # Starship upper stage in Earth orbit
]


def _font(size: int) -> ImageFont.FreeTypeFont:
    ensure_font("NotoSans")
    return ImageFont.truetype(str(FONT_DIR / "NotoSans-Bold.ttf"), size)


def build_vertical_overlay(path: Path) -> Path:
    """Create a 1080x1920 RGBA @technewtrendml news-frame overlay with transparent center rocket window."""
    w, h = SHORT_SIZE
    top_h, bot_y = 330, 1540
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Top @technewtrendml branding header (covers upper edges completely)
    draw.rectangle((0, 0, w, top_h - 32), fill=(5, 10, 24, 245))
    draw.line([(0, top_h - 32), (w, top_h - 32)], fill=(56, 189, 248, 200), width=4)
    for row in range(top_h - 28, top_h + 44):
        alpha = int(175 * (1.0 - (row - (top_h - 28)) / 72.0))
        draw.line([(0, row), (w, row)], fill=(4, 8, 20, max(0, alpha)))

    # Bottom @technewtrendml branding CTA footer (covers lower edges completely)
    for row in range(bot_y - 48, bot_y):
        alpha = int(185 * ((row - (bot_y - 48)) / 48.0))
        draw.line([(0, row), (w, row)], fill=(4, 8, 20, max(0, alpha)))
    draw.rectangle((0, bot_y, w, h), fill=(5, 10, 24, 248))
    draw.line([(0, bot_y), (w, bot_y)], fill=(56, 189, 248, 200), width=4)

    # Subtle side edge shields (14px) to guarantee zero outer-edge logo leaks
    draw.rectangle((0, top_h - 32, 14, bot_y), fill=(5, 10, 24, 210))
    draw.rectangle((w - 14, top_h - 32, w, bot_y), fill=(5, 10, 24, 210))

    # Top-center red LIVE LAUNCH ALERT pill
    pill_w, pill_h = 410, 58
    px0 = (w - pill_w) // 2
    draw.rounded_rectangle((px0, 56, px0 + pill_w, 56 + pill_h), radius=29, fill=(204, 20, 36, 250))
    draw.ellipse((px0 + 28, 76, px0 + 46, 94), fill=(255, 255, 255, 255))
    f_pill = _font(28)
    draw.text((px0 + 62, 67), "LIVE LAUNCH ALERT", font=f_pill, fill=(255, 255, 255, 255))

    # Hero Title: SPACEX STARSHIP FLIGHT 16
    f_hero = _font(64)
    line1 = "SPACEX STARSHIP"
    b1 = draw.textbbox((0, 0), line1, font=f_hero)
    draw.text(((w - (b1[2] - b1[0])) // 2, 132), line1, font=f_hero, fill=(248, 250, 252, 255))

    f_sub = _font(54)
    line2 = "FLIGHT 16"
    b2 = draw.textbbox((0, 0), line2, font=f_sub)
    draw.text(((w - (b2[2] - b2[0])) // 2, 212), line2, font=f_sub, fill=(56, 189, 248, 255))

    # Bottom branding & CTA
    f_handle = _font(36)
    handle = "@technewtrendml"
    bh = draw.textbbox((0, 0), handle, font=f_handle)
    hw = bh[2] - bh[0]
    hx0 = (w - hw - 64) // 2
    draw.rounded_rectangle((hx0, bot_y + 38, hx0 + hw + 64, bot_y + 104), radius=33,
                           fill=(12, 28, 56, 245), outline=(56, 189, 248, 200), width=3)
    draw.text((hx0 + 32, bot_y + 49), handle, font=f_handle, fill=(224, 242, 254, 255))

    f_cta = _font(34)
    cta1 = "MALAYALAM LIVE COMMENTARY"
    bc1 = draw.textbbox((0, 0), cta1, font=f_cta)
    draw.text(((w - (bc1[2] - bc1[0])) // 2, bot_y + 132), cta1, font=f_cta, fill=(248, 250, 252, 255))

    f_cta2 = _font(28)
    cta2 = "OFFICIAL LAUNCH COVERAGE  •  NO CLUTTER"
    bc2 = draw.textbbox((0, 0), cta2, font=f_cta2)
    draw.text(((w - (bc2[2] - bc2[0])) // 2, bot_y + 186), cta2, font=f_cta2, fill=(148, 197, 253, 240))

    # Red SUBSCRIBE button pill
    sub_w, sub_h = 560, 74
    sx0 = (w - sub_w) // 2
    sy0 = bot_y + 246
    draw.rounded_rectangle((sx0, sy0, sx0 + sub_w, sy0 + sub_h), radius=37, fill=(204, 20, 36, 250))
    f_btn = _font(32)
    btn_txt = "SUBSCRIBE FOR LIVE LAUNCH"
    bb = draw.textbbox((0, 0), btn_txt, font=f_btn)
    draw.text(((w - (bb[2] - bb[0])) // 2, sy0 + 17), btn_txt, font=f_btn, fill=(255, 255, 255, 255))

    img.save(path)
    return path


def synthesize_voice(out_wav: Path, allow_offline: bool = False) -> Path | None:
    """Generate the Malayalam promo hook with Google Cloud ml-IN-Chirp3-HD-Puck."""
    if out_wav.is_file() and out_wav.stat().st_size > 10_000:
        print(f"  Using cached Malayalam promo voice: {out_wav}")
        return out_wav
    try:
        raw = cloud_voice([PROMO_HOOK_TTS], PROMO_WORK)[0]
        run_ffmpeg("-i", raw, "-af", "loudnorm=I=-14:TP=-1.5:LRA=7", "-ar", SAMPLE_RATE, "-ac", "2", out_wav)
        print(f"  Synthesized ml-IN-Chirp3-HD-Puck promo voice: {out_wav}")
        return out_wav
    except PipelineError as error:
        if not allow_offline:
            raise
        print(f"  WARNING: Could not reach Google Cloud TTS ({error}); rendering with music bed only.")
        return None


def render_promo(output_path: Path = PROMO_FILE, allow_offline: bool = False) -> tuple[Path, bool]:
    PROMO_WORK.mkdir(parents=True, exist_ok=True)
    for clip_path, _, _ in CLIPS:
        if not clip_path.is_file():
            raise PipelineError(f"Missing clean Starship clip: {clip_path}")

    overlay_png = build_vertical_overlay(PROMO_WORK / "vertical_overlay.png")
    voice_wav = synthesize_voice(PROMO_WORK / "promo_hook_puck.wav", allow_offline=allow_offline)
    music_path = theme_file()
    if not music_path:
        raise PipelineError("Missing assets/news_theme.mp3")

    # Step 1: Prepare each vertical-cropped, outer-edge-trimmed 9:16 segment (muted source audio)
    # Center rocket window is 1080x1242 (y=298..1540); we scale & crop 88% inner source into 1080x1920 cleanly.
    total_sec = sum(dur for _, _, dur in CLIPS)
    ff = imageio_ffmpeg.get_ffmpeg_exe()

    inputs = []
    v_filters = []
    for idx, (clip_path, start, dur) in enumerate(CLIPS):
        inputs += ["-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(clip_path)]
        # Crop outer 6% per edge (hiding any external corner logos), then fit cleanly into vertical 1080x1920
        # with crisp centered rocket framing inside the 1080x1242 middle viewport.
        v_filters.append(
            f"[{idx}:v]crop=iw*0.88:ih*0.88,"
            f"scale=1080:1280:force_original_aspect_ratio=increase,"
            f"crop=1080:1280,pad=1080:1920:0:290:color=#050A18,fps={FPS},setsar=1[v{idx}]"
        )

    concat_in = "".join(f"[v{i}]" for i in range(len(CLIPS)))
    v_filters.append(f"{concat_in}concat=n={len(CLIPS)}:v=1:a=0[vcat]")

    overlay_idx = len(CLIPS)
    inputs += ["-i", str(overlay_png)]
    v_filters.append(f"[vcat][{overlay_idx}:v]overlay=0:0:format=auto,format=yuv420p[vout]")

    music_idx = overlay_idx + 1
    inputs += ["-stream_loop", "-1", "-i", str(music_path)]

    if voice_wav is not None:
        voice_idx = music_idx + 1
        inputs += ["-i", str(voice_wav)]
        # Play Malayalam promo hook cleanly at t=1.2s, ducking background theme music smoothly.
        a_filter = (
            f"[{voice_idx}:a]aresample={SAMPLE_RATE},adelay=1200|1200,volume=1.15[vsp];"
            f"[{music_idx}:a]aresample={SAMPLE_RATE},atrim=0:{total_sec:.2f},afade=t=in:st=0:d=0.8,"
            f"afade=t=out:st={total_sec - 1.5:.2f}:d=1.5,volume=0.22[mbg];"
            f"[mbg][vsp]amix=inputs=2:duration=first:dropout_transition=2,alimiter=limit=0.95[aout]"
        )
    else:
        a_filter = (
            f"[{music_idx}:a]aresample={SAMPLE_RATE},atrim=0:{total_sec:.2f},afade=t=in:st=0:d=0.8,"
            f"afade=t=out:st={total_sec - 1.5:.2f}:d=1.5,volume=0.55[aout]"
        )

    filter_complex = ";".join(v_filters + [a_filter])
    cmd = [
        ff, "-hide_banner", "-loglevel", "error", "-y",
        *inputs,
        "-filter_complex", filter_complex,
        "-map", "[vout]", "-map", "[aout]",
        "-t", f"{total_sec:.2f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE),
        "-movflags", "+faststart",
        str(output_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise PipelineError(f"ffmpeg promo render failed: {res.stderr[-500:]}")
    # Also mirror a copy into output/starship_promo_short.mp4 for convenience
    OUTPUT_DIR.mkdir(exist_ok=True)
    mirror = OUTPUT_DIR / output_path.name
    if mirror.resolve() != output_path.resolve():
        mirror.write_bytes(output_path.read_bytes())
    print(f"Rendered: {output_path} ({output_path.stat().st_size / 1_048_576:.2f} MB, {total_sec:.0f}s)")
    return output_path, voice_wav is not None


def main() -> int:
    parser = argparse.ArgumentParser(description="Build 9:16 SpaceX Starship Flight 16 promo Short")
    parser.add_argument("--allow-offline", action="store_true", help="allow music-only render if TTS API is unreachable")
    args = parser.parse_args()
    try:
        render_promo(PROMO_FILE, allow_offline=args.allow_offline)
        return 0
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
