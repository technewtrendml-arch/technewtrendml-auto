"""Make both videos from a fixed script and plain test colours, to judge layout and captions.

python make_sample.py                 with the Gemini voice (uses some of its daily free limit)
python make_sample.py --cloud-voice   with the Google Cloud voice, saves the free Gemini limit
The result is output/sample_reel.mp4 and output/sample_bulletin.mp4. This is not news.
"""
import argparse
import sys

import render_reel
from common import OUTPUT_DIR, WORK_DIR, PipelineError, run_ffmpeg
from fetch_media import create_voice
from generate_script import SCRIPT_KEYS

TIP = ("വാട്സാപ്പ് സുരക്ഷിതമാക്കാൻ എളുപ്പവഴിയാണ് ടു-സ്റ്റെപ്പ് വെരിഫിക്കേഷൻ. ഇത് നിങ്ങളുടെ "
       "അക്കൗണ്ടിന് ഒരു അധിക പൂട്ട് പോലെയാണ്, എല്ലാവരും ഓണാക്കണം.")
CAR = ("ഇലക്ട്രിക് കാർ എന്നും ഫുൾ ചാർജ് ചെയ്യേണ്ട കാര്യമില്ല. ദിവസേനയുള്ള ഓട്ടത്തിന് അൽപ്പം കുറച്ച് "
       "ചാർജ് ചെയ്താൽ ബാറ്ററിക്കും അതാണ് ഇഷ്ടം, സദ്യക്ക് ശേഷം നമുക്കുള്ള അതേ അവസ്ഥ.")
HOOK = "നിങ്ങളുടെ ഫോണിലെ ഈ സെറ്റിങ് ഇപ്പോൾ തന്നെ നോക്കൂ!"
END = "കൂടുതൽ അറിയാൻ ഫോളോ ചെയ്തോളൂ, അടുത്ത അപ്ഡേറ്റിൽ കാണാം!"
SCRIPT = {
    "stories": [{"title": "Tip 1", "source": "Sample", "category": "cyber"},
                {"title": "Tip 2", "source": "Sample", "category": "cars"}],
    "ig_script": {"sections": [{"story": None, "tts_text": HOOK, "display_text": HOOK}, {"story": 0, "tts_text": TIP, "display_text": TIP},
                          {"story": 1, "tts_text": CAR, "display_text": CAR}, {"story": None, "tts_text": END, "display_text": END}]},
    "yt_script": {"sections": [
        {"story": None, "tts_text": HOOK, "display_text": HOOK},
        {"story": 0, "headline": "വാട്സാപ്പിന് ഒരു അധിക പൂട്ട്", "tts_text": TIP, "display_text": TIP},
        {"story": 1, "headline": "ഇവി ബാറ്ററി കൂടുതൽ കാലം നിൽക്കാൻ", "tts_text": CAR, "display_text": CAR},
        {"story": None, "tts_text": END, "display_text": END}]},
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Make a sample reel and bulletin")
    parser.add_argument("--cloud-voice", action="store_true", help="Chirp 3 HD of Google Cloud")
    options = parser.parse_args()
    try:
        clips = []
        WORK_DIR.mkdir(exist_ok=True)
        for number, colors in enumerate(("c0=0x1060c0:c1=0x40e0d0", "c0=0xc04010:c1=0xffd040")):
            path = WORK_DIR / f"sample_{number}.mp4"
            run_ffmpeg("-f", "lavfi", "-i", f"gradients=s=1280x720:r=30:d=8:{colors}:n=2:speed=0.05",
                       "-pix_fmt", "yuv420p", path)
            clips.append([{"path": path, "credit": ""}])
        render_reel.REEL_FILE = OUTPUT_DIR / "sample_reel.mp4"
        render_reel.BULLETIN_FILE = OUTPUT_DIR / "sample_bulletin.mp4"
        for name, render in (("reel", render_reel.render_reel),
                             ("bulletin", render_reel.render_bulletin)):
            parts = create_voice(SCRIPT[SCRIPT_KEYS[name]]["sections"], name, options.cloud_voice)
            print(render(SCRIPT, parts, clips))
        return 0
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
