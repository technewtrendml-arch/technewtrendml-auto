"""Malayalam text: shaping, drawing, splitting into captions and timing them."""
import re
from dataclasses import dataclass
from pathlib import Path

import freetype
import numpy as np
import requests
import uharfbuzz as hb
from PIL import Image, ImageFilter

from common import FONT_DIR, PipelineError
from fetch_media import SAMPLE_RATE

FONT_URL = ("https://raw.githubusercontent.com/notofonts/notofonts.github.io/main/fonts/"
            "{family}/hinted/ttf/{family}-Bold.ttf")


def ensure_font(family: str) -> Path:
    path = FONT_DIR / f"{family}-Bold.ttf"
    if not path.exists():
        print(f"  Downloading {path.name}")
        FONT_DIR.mkdir(exist_ok=True)
        try:
            response = requests.get(FONT_URL.format(family=family), timeout=60)
            response.raise_for_status()
        except requests.RequestException as error:
            raise PipelineError(f"Could not download {path.name}: {error}") from error
        if not response.content.startswith(b"\x00\x01\x00\x00"):
            raise PipelineError(f"The download of {path.name} is not a font")
        path.write_bytes(response.content)
    return path


class TextPainter:
    """Draws Malayalam shaped by HarfBuzz, with a second font for Latin letters.

    Pillow's Windows build has no complex-script shaping, so its own text drawing
    would break conjuncts and vowel signs.
    """

    def __init__(self):
        self.faces, self.hb_fonts = [], []
        for family in ("NotoSansMalayalam", "NotoSans"):  # the first has no Latin letters
            data = ensure_font(family).read_bytes()
            self.faces.append(freetype.Face(str(FONT_DIR / f"{family}-Bold.ttf")))
            self.hb_fonts.append(hb.Font(hb.Face(data)))

    def _runs(self, text: str):
        runs = []
        for char in text:
            if char in "‌‍" or (char == " " and runs):
                index = runs[-1][0] if runs else 0  # joiners stay with the letters around them
            else:
                index = next((i for i, f in enumerate(self.faces) if f.get_char_index(char)), None)
                if index is None:
                    continue  # no glyph in either font, such as an emoji
            if runs and runs[-1][0] == index:
                runs[-1][1] += char
            else:
                runs.append([index, char])
        return runs

    def _glyphs(self, text: str, size: int):
        glyphs, pen = [], 0.0
        for index, run in self._runs(text):
            font = self.hb_fonts[index]
            buffer = hb.Buffer()
            buffer.add_str(run)
            buffer.guess_segment_properties()
            hb.shape(font, buffer)
            scale = size / self.faces[index].units_per_EM
            for info, pos in zip(buffer.glyph_infos, buffer.glyph_positions):
                glyphs.append((index, info.codepoint, pen + pos.x_offset * scale,
                               pos.y_offset * scale))
                pen += pos.x_advance * scale
        return glyphs, pen

    def width(self, text: str, size: int) -> float:
        return self._glyphs(text, size)[1]

    def draw(self, mask: Image.Image, text: str, x: float, baseline: float, size: int) -> None:
        """Paint the text into an 'L' mask."""
        for face in self.faces:
            face.set_pixel_sizes(0, size)
        for index, glyph_id, dx, dy in self._glyphs(text, size)[0]:
            face = self.faces[index]
            face.load_glyph(glyph_id, freetype.FT_LOAD_RENDER | freetype.FT_LOAD_NO_HINTING)
            bitmap = face.glyph.bitmap
            if not bitmap.width or not bitmap.rows:
                continue
            pixels = np.array(bitmap.buffer, np.uint8).reshape(bitmap.rows, bitmap.pitch)
            glyph = Image.fromarray(pixels[:, :bitmap.width].copy())
            left = round(x + dx) + face.glyph.bitmap_left
            top = round(baseline - dy) - face.glyph.bitmap_top
            mask.paste(255, (left, top), glyph)

    def wrap(self, text: str, size: int, limit: float) -> list[str]:
        lines = []
        for word in text.split():
            if lines and self.width(f"{lines[-1]} {word}", size) <= limit:
                lines[-1] += f" {word}"
            else:
                lines.append(word)
        return lines


@dataclass(frozen=True)
class TextArea:
    """Where captions go: the size and centre of the box, the letter size and line count."""
    width: int
    height: int
    center: tuple[int, int]
    size: int
    lines: int = 2


def ink_text(painter: TextPainter, lines: list[str], size: int, center, canvas) -> Image.Image:
    """A mask as big as the canvas, with the lines centred on a point by their visible ink."""
    pitch = round(size * 1.27)
    mask = Image.new("L", (canvas[0], pitch * len(lines) + size * 2))
    for row, line in enumerate(lines):
        painter.draw(mask, line, (canvas[0] - painter.width(line, size)) / 2,
                     size * 1.3 + row * pitch, size)
    ink = mask.crop(mask.getbbox())
    result = Image.new("L", canvas)
    result.paste(ink, (round(center[0] - ink.width / 2), round(center[1] - ink.height / 2)))
    return result


def _caption_lines(painter: TextPainter, text: str, size: int, limit: int) -> list[str]:
    """Wrap a caption; two lines are made about equally long."""
    lines, words = painter.wrap(text, size, limit), text.split()
    if len(lines) != 2:
        return lines
    options = [[" ".join(words[:i]), " ".join(words[i:])] for i in range(1, len(words))]
    return min(options, key=lambda pair: max(painter.width(line, size) for line in pair))


def caption_layer(painter: TextPainter, text: str, color, area: TextArea, canvas) -> Image.Image:
    """One caption with a soft shadow on a transparent canvas."""
    for size in range(area.size, 27, -2):
        lines = _caption_lines(painter, text, size, area.width)
        mask = ink_text(painter, lines, size, area.center, canvas)
        left, top, right, bottom = mask.getbbox()
        if len(lines) <= area.lines and right - left <= area.width and bottom - top <= area.height:
            break
    else:
        raise PipelineError(f"This text is too long for the banner: {text[:60]}")
    shadow = mask.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(3))
    layer = Image.new("RGBA", mask.size)
    layer.putalpha(shadow)
    words = Image.new("RGBA", mask.size, color)
    words.putalpha(mask)
    return Image.alpha_composite(layer, words)


def split_captions(painter: TextPainter, text: str, area: "TextArea") -> list[str]:
    """Split a text into captions that fit the banner, preferably at punctuation."""
    def fits(words):
        return len(painter.wrap(" ".join(words), area.size, area.width)) <= area.lines

    captions = []
    for phrase in re.split(r"(?<=[.,;:?!…])\s+", text.strip()):
        words = phrase.split()
        if captions and fits(captions[-1] + words) and captions[-1][-1][-1] in ",;:":
            captions[-1] = captions[-1] + words
            continue
        for count in range(1, len(words) + 1):
            # Pieces of similar length, so no caption is left with a single short word.
            target = len(phrase) / count
            pieces, used = [[] for _ in range(count)], 0
            for word in words:
                pieces[min(count - 1, int((used + len(word) / 2) / target))].append(word)
                used += len(word) + 1
            pieces = [piece for piece in pieces if piece]
            if all(fits(piece) for piece in pieces):
                break
        captions += pieces
    return [" ".join(words) for words in captions]


def _pauses(voice: np.ndarray) -> list[float]:
    """Middle of every silence of 0.12 seconds or more, in seconds."""
    step = SAMPLE_RATE // 100
    blocks = voice[: len(voice) // step * step].reshape(-1, step)
    quiet = np.sqrt((blocks ** 2).mean(axis=1)) < 0.012
    edges = np.flatnonzero(np.diff(np.concatenate([[0], quiet.astype(int), [0]])))
    return [(a + b) / 200 for a, b in zip(edges[::2], edges[1::2])
            if b - a >= 12 and a > 0 and b < len(quiet)]


def caption_times(captions: list[str], voice: np.ndarray, said: list[str] | None = None) -> list[float]:
    """Start of each caption, estimated from its length and moved to a real pause nearby.
    said: what the voice says during each caption, when that is longer than what is shown."""
    weights = [max(1, len(s)) + (6 if c[-1] in ".?!…" else 3 if c[-1] in ",;:" else 0)
               for c, s in zip(captions, said or captions)]
    length = len(voice) / SAMPLE_RATE
    pauses = _pauses(voice)
    # First fix the captions that follow punctuation, where the voice really pauses. Each
    # guess starts from the last fixed one, so errors do not add up over a long recording.
    fixed = {0: 0.0, len(captions): length}
    last, previous = 0, 0.0
    for index in range(1, len(captions)):
        share = sum(weights[last:index]) / sum(weights[last:])
        guess = previous + (length - previous) * share
        if captions[index - 1][-1] in ".,;:?!…":
            near = [p for p in pauses if abs(p - guess) <= 1.2 and p > previous + 0.6]
            if near:
                last, previous = index, min(near, key=lambda p: abs(p - guess))
                fixed[index] = previous
    # Then spread the others between them by length.
    starts, known = [], sorted(fixed)
    for first, last in zip(known, known[1:]):
        share = (fixed[last] - fixed[first]) / sum(weights[first:last])
        starts += [fixed[first] + share * sum(weights[first:index]) for index in range(first, last)]
    return starts
