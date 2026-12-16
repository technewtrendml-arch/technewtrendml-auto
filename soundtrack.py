"""Join the voice recordings, time the captions, and mix in the signature theme music."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from captions import TextArea, TextPainter, caption_times, split_captions
from common import ROOT, run_ffmpeg
from screen_text import spoken_pieces
from fetch_media import SAMPLE_RATE

THEME_FILES = [ROOT / "assets" / f"news_theme.{kind}" for kind in ("mp3", "wav", "m4a")]
INTRO_SECONDS, OUTRO_SECONDS = 0.3, 2.0  # viewers decide in the first seconds, so the voice starts at once
LOOP_SECONDS = 0.25  # the short ends here and flows into its own beginning
HIT_SECONDS = 1.5  # length of the strong opening that is looked for in the theme
STING_LEVEL = 0.65
BED_LEVEL, DUCKED_LEVEL = 0.15, 0.12  # in the pauses, and while the anchor speaks
LOOP_FADE = 1.0  # seconds of crossfade where the theme repeats


@dataclass
class Soundtrack:
    mix: np.ndarray  # stereo, for the video
    voice: np.ndarray  # mono voice alone with the same timing, for the lip-sync
    captions: list[tuple[float, str, int]]  # start, text, section number
    section_starts: list[float]  # when every section begins to be spoken
    seconds: float


def theme_file() -> Path | None:
    return next((path for path in THEME_FILES if path.exists()), None)


def _decode(path: Path, channels: int, *filters) -> np.ndarray:
    raw = run_ffmpeg("-i", path, *filters, "-f", "s16le", "-ac", channels, "-ar", SAMPLE_RATE, "-")
    return np.frombuffer(raw, np.int16).reshape(-1, channels).astype(np.float32) / 32768


def trim_theme(theme: np.ndarray) -> np.ndarray:
    """Start on the first strong hit, so the stings have punch, and drop the fade-out at the end,
    so the loop has no hole."""
    step = SAMPLE_RATE // 20
    power = (theme[: len(theme) // step * step].reshape(-1, step * theme.shape[1]) ** 2).mean(axis=1)
    window = round(HIT_SECONDS * 20)
    if len(power) < 20 * 12:  # a short jingle is used as it is
        return theme
    start = int(np.argmax(np.convolve(power[: 20 * 8], np.ones(window), "valid")))
    second = np.convolve(power, np.ones(20) / 20, "same")
    loud = np.flatnonzero(second > np.median(second) * 0.3)  # 5 dB under the usual level
    trimmed = theme[start * step:(loud[-1] + 1) * step].copy()
    soft = SAMPLE_RATE // 100
    trimmed[:soft] *= np.linspace(0, 1, soft, dtype=np.float32)[:, None]
    return trimmed


def loop_music(theme: np.ndarray, length: int) -> np.ndarray:
    """Repeat the theme with crossfades until it is long enough."""
    fade = min(int(LOOP_FADE * SAMPLE_RATE), len(theme) // 4)
    step = len(theme) - fade
    ramp = np.sin(np.linspace(0, np.pi / 2, fade, dtype=np.float32))[:, None]
    result = np.zeros((length + len(theme), 2), np.float32)
    for position in range(0, length, step):
        piece = theme.copy()
        if position:
            piece[:fade] *= ramp
        piece[-fade:] *= ramp[::-1]
        result[position:position + len(piece)] += piece
    return result[:length]


def music_level(voice: np.ndarray, intro: float, outro: float, loop: bool = False) -> np.ndarray:
    """Volume of the theme for every sample: sting, quiet bed that ducks under speech, sting.
    loop=True ends on the quiet bed, for a video that starts again at once."""
    step = SAMPLE_RATE // 100
    blocks = voice[: len(voice) // step * step].reshape(-1, step)
    speaking = np.sqrt((blocks ** 2).mean(axis=1)) > 0.02
    # Stay ducked through the short gaps between words.
    hold = np.convolve(speaking, np.ones(61), "same") > 0
    level = np.where(hold, DUCKED_LEVEL, BED_LEVEL)
    total = len(level)
    level[: round(intro * 100)] = STING_LEVEL
    if not loop:
        level[total - round(outro * 100):] = STING_LEVEL
    soft = np.convolve(np.pad(level, 15, "edge"), np.ones(31) / 31, "valid")
    fade = min(total, 5 if loop else 80)
    soft[-fade:] *= np.linspace(1, 0, fade)
    return np.interp(np.arange(len(voice)) / step, np.arange(total), soft).astype(np.float32)


def _closing_sting(music: np.ndarray, theme: np.ndarray, outro: float) -> None:
    """Starts the theme again from its strong opening for the last seconds."""
    ending, cross = int(outro * SAMPLE_RATE), int(0.1 * SAMPLE_RATE)
    sting = loop_music(theme, ending + cross)
    ramp = np.linspace(0, 1, cross, dtype=np.float32)[:, None]
    sting[:cross] *= ramp
    music[-ending - cross:-ending] *= 1 - ramp
    music[-ending:] = 0
    music[-ending - cross:] += sting


def build_soundtrack(painter: TextPainter, sections: list[dict], parts: list[dict],
                     area: TextArea, gap: float, loop: bool = False) -> Soundtrack:
    theme_path = theme_file()
    intro, outro = (INTRO_SECONDS, OUTRO_SECONDS) if theme_path else (0.0, 0.3)
    outro = LOOP_SECONDS if loop else outro
    pieces = [np.zeros(int(intro * SAMPLE_RATE), np.float32)]
    samples = len(pieces[0])
    captions, starts = [], []
    silence = np.zeros(int(gap * SAMPLE_RATE), np.float32)
    for number, part in enumerate(parts):
        voice = _decode(part["path"], 1)[:, 0]
        texts, said = [], []
        for i in part["sections"]:
            shown = split_captions(painter, sections[i]["display_text"], area)
            texts += [(text, i) for text in shown]
            said += spoken_pieces(shown, sections[i]["tts_text"])
        times = caption_times([text for text, _ in texts], voice, said)
        for (text, section), time in zip(texts, times):
            start = samples / SAMPLE_RATE + time
            if section == len(starts):
                starts.append(start)
            captions.append((start, text, section))
        pieces.append(voice)
        samples += len(voice)
        if number < len(parts) - 1:
            pieces.append(silence)
            samples += len(silence)
    pieces.append(np.zeros(int(outro * SAMPLE_RATE), np.float32))
    voice = np.concatenate(pieces)
    mix = np.column_stack([voice, voice])
    if theme_path:
        print(f"  Theme music: {theme_path.name}")
        theme = trim_theme(_decode(theme_path, 2, "-af", "loudnorm=I=-14:TP=-1.5"))
        music = loop_music(theme, len(voice))
        if not loop:
            _closing_sting(music, theme, outro)
        mix += music * music_level(voice, intro, outro, loop)[:, None]
    else:
        print("  No theme music: put news_theme.mp3, .wav or .m4a in the assets folder")
    peak = np.abs(mix).max()
    if peak > 0.97:
        mix *= 0.97 / peak
    return Soundtrack(mix, voice, captions, starts, len(voice) / SAMPLE_RATE)
