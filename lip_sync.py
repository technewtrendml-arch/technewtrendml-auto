"""Make the anchor's mouth follow the voice.

First choice: a free public HuggingFace Space (cloud_mouth). If that is busy, slow or
broken, local_mouth does it on this computer from the loudness of the voice.
Both return a function that gives the picture of MOUTH_BOX for a frame number.
"""
import shutil
import time
import wave
from concurrent.futures import TimeoutError as WaitedTooLong
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from common import WORK_DIR, PipelineError, run_ffmpeg, setting

# Positions on the 1080x1920 studio picture. Both poses must be the same picture
# with only the face changed.
MOUTH_BOX = (440, 640, 660, 832)  # every side divisible by 4: the bulletin shows it at 3/4
MOUTH_CENTER, MOUTH_RADIUS = (548, 733), (84, 62)
LIP_LINE, LIP_DROP = 709, 10  # where the lips part, and how far the lower lip drops
LEVELS = 12

# The square sent to the cloud: head and shoulders, at its original size.
HEAD_BOX, HEAD_SIZE, CLOUD_FPS = (292, 344, 804, 856), 512, 25
CLOUD_MAX_VIDEO = 60  # free Spaces refuse longer videos, so they are not even asked
CLOUD_SECONDS = 240  # for all Spaces together; after that the local mouth is used
# Wav2Lip Spaces are left out on purpose: they answered, but smeared this anchor's
# moustache and lips, which looks far worse than the local mouth.
CLOUD_SPACES = [
    ("fffiloni/LatentSync", "/generate_lip_sync_video",
     lambda video, audio: {"input_video_path": video, "input_audio_path": audio}),
    ("awrtonnn/musetalk-1-5", "/generate",
     lambda video, audio: {"video_path": video, "audio_path": audio}),
]


def _face_mask() -> Image.Image:
    """Soft oval over mouth and chin, so glasses and eyebrows never flicker."""
    left, top, right, bottom = MOUTH_BOX
    mask = Image.new("L", (right - left, bottom - top))
    x, y = MOUTH_CENTER[0] - left, MOUTH_CENTER[1] - top
    ImageDraw.Draw(mask).ellipse((x - MOUTH_RADIUS[0], y - MOUTH_RADIUS[1],
                                  x + MOUTH_RADIUS[0], y + MOUTH_RADIUS[1]), fill=255)
    return mask.filter(ImageFilter.GaussianBlur(8))


def _smooth(values, low, high):
    x = np.clip((values - low) / (high - low), 0, 1)
    return x * x * (3 - 2 * x)


def _shift_down(pixels: np.ndarray, shift: np.ndarray) -> np.ndarray:
    """Move every pixel down by its own distance (negative moves up)."""
    height, width = shift.shape
    source = np.clip(np.arange(height)[:, None] - shift, 0, height - 1.001)
    row = source.astype(int)
    part = (source - row)[..., None]
    column = np.arange(width)[None, :]
    return pixels[row, column] * (1 - part) + pixels[row + 1, column] * part


def mouth_shapes(closed: Image.Image, opened: Image.Image) -> list[Image.Image]:
    """Mouth pictures from closed to open.

    The lower lip and chin are moved to the same height in both poses before they are
    mixed, so the in-between shapes are real half-open mouths and not double images.
    """
    left, top, right, bottom = MOUTH_BOX
    a = np.array(closed.crop(MOUTH_BOX), float)
    b = np.array(opened.crop(MOUTH_BOX), float)
    y = np.arange(top, bottom)[:, None]
    x = np.arange(left, right)[None, :]
    across = 1 - _smooth(np.abs(x - MOUTH_CENTER[0]).astype(float), 25, 85)
    down = _smooth(y, LIP_LINE, LIP_LINE + 13) * (1 - _smooth(y, 748, 805))
    drop = LIP_DROP * across * down
    shapes = []
    for amount in np.linspace(0, 1, LEVELS):
        mix = _smooth(amount, 0.05, 0.55)
        picture = (_shift_down(a, drop * amount) * (1 - mix)
                   + _shift_down(b, -drop * (1 - amount)) * mix)
        shapes.append(Image.fromarray(picture.round().clip(0, 255).astype(np.uint8)))
    return shapes


def mouth_openness(voice: np.ndarray, rate: int, fps: int, frames: int) -> np.ndarray:
    """How far the mouth is open in every frame, 0 to 1, from the loudness of the voice."""
    window = int(rate * 0.05)
    padded = np.concatenate([voice, np.zeros(window + rate, voice.dtype)])
    energy = np.concatenate([[0.0], np.cumsum(padded.astype(float) ** 2)])
    begin = np.minimum((np.arange(frames) * rate / fps).astype(int), len(voice))
    loudness = np.sqrt((energy[begin + window] - energy[begin]) / window)
    speaking = loudness[loudness > 0.02]
    if not len(speaking):
        return np.zeros(frames)
    # Differences between loud and soft syllables are what makes the mouth look alive.
    target = np.clip((loudness / np.percentile(speaking, 85) - 0.15) / 0.8, 0, 1)
    result, now = np.empty(frames), 0.0
    for index, value in enumerate(target):
        now += (value - now) * (0.75 if value > now else 0.5)  # opens faster than it closes
        result[index] = now
    return result


def _on_face(closed: Image.Image, mouth: Image.Image, mask: Image.Image) -> Image.Image:
    face = closed.crop(MOUTH_BOX)
    face.paste(mouth, mask=mask)
    return face


def local_mouth(closed: Image.Image, opened: Image.Image, voice, rate, fps, frames):
    mask = _face_mask()
    shapes = [_on_face(closed, shape, mask) for shape in mouth_shapes(closed, opened)]
    levels = (mouth_openness(voice, rate, fps, frames) * (LEVELS - 1)).round().astype(int)

    return lambda frame: shapes[levels[min(frame, frames - 1)]]


def _ask_space(space: str, endpoint: str, inputs: dict, seconds: float, target: Path) -> None:
    from gradio_client import Client  # slow to load, so only when it is needed

    client = Client(space, token=setting("HF_TOKEN", False) or None, verbose=False)
    job = client.submit(api_name=endpoint, **inputs)
    try:
        answer = job.result(timeout=seconds)
    except WaitedTooLong:
        job.cancel()
        raise PipelineError("it took too long") from None
    if isinstance(answer, (tuple, list)):
        answer = answer[0]
    if isinstance(answer, dict):
        answer = answer.get("video") or answer.get("path")
    if not answer:
        raise PipelineError("it returned no video")
    shutil.copy(answer, target)


def _read_head_video(path: Path, closed_head: np.ndarray, seconds: float) -> np.ndarray:
    """Frames of the returned video, after checking that they can be used."""
    raw = run_ffmpeg("-i", path, "-vf", f"fps={CLOUD_FPS},scale={HEAD_SIZE}:{HEAD_SIZE}",
                     "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
    video = np.frombuffer(raw, np.uint8).reshape(-1, HEAD_SIZE, HEAD_SIZE, 3)
    if len(video) < (seconds - 1) * CLOUD_FPS:
        raise PipelineError("the video is too short")
    # The head must not have moved, or the new mouth would sit in the wrong place.
    forehead = slice(0, 200)
    change = np.abs(video[::10, forehead].astype(int) - closed_head[forehead].astype(int)).mean()
    if change > 12:
        raise PipelineError("the head moved away from its place")
    return video


def cloud_mouth(closed: Image.Image, voice, rate, fps, frames):
    """Lip-sync by a public HuggingFace Space, or None if none of them can do it now."""
    from gradio_client import handle_file

    folder = WORK_DIR / "lips"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    seconds = frames / fps
    head = closed.crop(HEAD_BOX)
    head.save(folder / "head.png")
    with wave.open(str(folder / "voice.wav"), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes((np.clip(voice, -1, 1) * 32767).astype("<i2").tobytes())
    run_ffmpeg("-loop", 1, "-framerate", CLOUD_FPS, "-i", folder / "head.png", "-t", seconds,
               "-c:v", "libx264", "-crf", 12, "-pix_fmt", "yuv420p", folder / "head.mp4")
    deadline = time.monotonic() + CLOUD_SECONDS
    for space, endpoint, build in CLOUD_SPACES:
        left = deadline - time.monotonic()
        if left < 20:
            break
        try:
            _ask_space(space, endpoint, build(handle_file(str(folder / "head.mp4")),
                                              handle_file(str(folder / "voice.wav"))),
                       left, folder / "result.mp4")
            video = _read_head_video(folder / "result.mp4", np.array(head), seconds)
        except Exception as error:  # a stranger's server can fail in any way
            reason = " ".join(str(error).split())[:110]
            print(f"  Lip-sync: {space} cannot do it now ({reason or type(error).__name__})")
            continue
        print(f"  Lip-sync: {space}")
        mask = _face_mask()
        box = (MOUTH_BOX[0] - HEAD_BOX[0], MOUTH_BOX[1] - HEAD_BOX[1],
               MOUTH_BOX[2] - HEAD_BOX[0], MOUTH_BOX[3] - HEAD_BOX[1])

        def mouth(frame: int) -> Image.Image:
            index = min(len(video) - 1, round(frame / fps * CLOUD_FPS))
            return _on_face(closed, Image.fromarray(video[index]).crop(box), mask)

        return mouth
    return None


def make_mouth(closed: Image.Image, opened: Image.Image, voice, rate, fps, frames):
    """Cloud first, this computer otherwise. LIP_SYNC=local in .env skips the cloud."""
    mouth = None
    if setting("LIP_SYNC", False).lower() != "local" and frames / fps <= CLOUD_MAX_VIDEO:
        mouth = cloud_mouth(closed, voice, rate, fps, frames)
    if mouth is None:
        print("  Lip-sync: made on this computer from the voice")
        mouth = local_mouth(closed, opened, voice, rate, fps, frames)
    return mouth
