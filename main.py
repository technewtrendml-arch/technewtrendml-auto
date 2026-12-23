"""Run the whole factory: news, scripts, voice, footage, videos, uploads.

python main.py --dry-run                  make both videos, upload nothing
python main.py --mode bulletin            16:9 bulletin for YouTube, 3 to 4 stories
python main.py --mode short               9:16 video for YouTube Shorts and Instagram
python main.py --mode breaking_watch      only acts when something very big has happened
Without --dry-run the videos go to every connected account.
"""
import argparse
import sys
import time

import quality_gate as qg
import telegram_notify as telegram
from common import SCRIPT_FILE, PipelineError, setting, write_json
from fetch_media import change_tempo, create_voice, download_backgrounds
from fetch_news import (fetch_news, find_stream, live_events, radar_candidates, remember_event,
                        sync_history)
from generate_script import (SCRIPT_KEYS, Writer, find_breaking, generate_script,
                             write_breaking)
from render_reel import render_bulletin, render_reel, render_thumbnail, verify_video, video_seconds
from upload_reel import DAILY_REELS, connected, reels_today, upload_reel
from upload_youtube import (DAILY_UPLOADS, chapters, saved_token, upload_bulletin, upload_short,
                            uploads_today)

LENGTHS = {"reel": (45, 55), "bulletin": (270, 330), "breaking": (85, 130)}  # seconds (~1:30-2:00 min breaking)
TEMPO_LIMIT = 1.12  # a bigger change in speed starts to sound unnatural
UPLOADS = {"reel": {"Instagram": upload_reel, "YouTube": upload_short},
           "bulletin": {"YouTube": upload_bulletin}}
MODES = {"both": ["reel", "bulletin"], "bulletin": ["bulletin"], "short": ["reel"],
         "breaking_watch": ["reel", "bulletin"]}


def open_platforms() -> list[str]:
    """Connected accounts that can take a video now."""
    result = []
    if connected():
        if reels_today() < DAILY_REELS:
            result.append("Instagram")
        else:
            print(f"Instagram already got {DAILY_REELS} reel today, the limit of this project.")
    if saved_token():
        if uploads_today() < DAILY_UPLOADS:
            result.append("YouTube")
        else:
            print(f"YouTube already got {DAILY_UPLOADS} videos today, the free limit.")
    return result


def voice_for(script: dict, name: str) -> list[dict]:
    """Record one script and bring it to the right length with a small change of speed."""
    parts = create_voice(script[SCRIPT_KEYS[name]]["sections"], name,
                         use_cloud=bool(script.get("breaking")))
    seconds, spoken = video_seconds(parts, name), sum(part["duration"] for part in parts)
    fixed = seconds - spoken  # music and gaps keep their length
    limits = LENGTHS["breaking" if name == "bulletin" and script.get("breaking") else name]
    low, high = limits[0] + 0.5, limits[1] - 0.5
    target = min(high, max(low, seconds))
    if seconds < low and spoken / (low - fixed) < 1 / TEMPO_LIMIT:
        target = seconds  # far too short: a slow voice would not save it
    factor = min(TEMPO_LIMIT, max(1 / TEMPO_LIMIT, spoken / (target - fixed)))
    if abs(factor - 1) > 0.002:
        change_tempo(parts, factor)
        seconds = video_seconds(parts, name)
    print(f"  {name}: {seconds:.1f} seconds")
    if not limits[0] <= seconds <= limits[1]:
        print(f"  WARNING: the {name} is outside {limits[0]}-{limits[1]} seconds")
    return parts


def report_events(articles: list[dict], dry_run: bool) -> None:
    """Tell the owner about big launches that can be covered live."""
    if not dry_run and not telegram.connected():
        return
    for article in live_events(articles)[:3]:
        print(f"LIVE EVENT: {article['title']}")
        if not dry_run and telegram.send(telegram.event_message(article, find_stream(article))):
            remember_event(article)


def breaking_script(articles: list[dict], dry_run: bool) -> dict | None:
    """The script about a very big story, or None. Usually ends before any AI is used."""
    candidates = radar_candidates(articles)
    print(f"Radar: {len(articles)} fresh stories, {len(candidates)} to judge")
    if not candidates:
        return None
    writer = Writer()
    story = find_breaking(writer, candidates, articles, remember=not dry_run)
    if not story:
        print("Nothing big enough.")
        return None
    print(f"BREAKING: {story['title']}")
    return write_breaking(writer, story)


def news_script(names: list[str]) -> dict | None:
    print("1/5 Fetching news")
    articles = fetch_news()
    print(f"  {len(articles)} fresh stories")
    if not articles:
        print("Nothing new found, so there is no video this time.")
        return None
    print("2/5 Choosing stories and writing the scripts")
    return generate_script(articles, "reel" in names, "bulletin" in names)


def make_videos(script: dict, names: list[str]) -> None:
    print("3/5 Recording the voice")
    parts = {name: voice_for(script, name) for name in names}
    print("4/5 Finding copyright-free footage")
    clips = download_backgrounds(script["stories"])
    print("5/5 Rendering (this takes a while)")
    for name in names:
        begin = time.monotonic()
        own = script[SCRIPT_KEYS[name]]
        shown = {s["story"] for s in own["sections"] if s["story"] is not None}
        own["credits"] = [clip["credit"] for number in sorted(shown) for clip in clips[number]
                          if clip["credit"]]
        if name == "reel":
            path = render_reel(script, parts[name], clips)
        else:
            path, starts = render_bulletin(script, parts[name], clips)
            print(f"  {render_thumbnail(script, clips)}")
            own["chapters"] = chapters(own["sections"], starts, video_seconds(parts[name], name))
        verify_video(path, name, script)
        print(f"  {path} ({time.monotonic() - begin:.0f} seconds of work)")
    write_json(SCRIPT_FILE, script)


def main() -> int:
    parser = argparse.ArgumentParser(description="Make and post the Malayalam tech news videos")
    parser.add_argument("--dry-run", action="store_true", help="make the videos, do not upload")
    parser.add_argument("--mode", choices=list(MODES), default="both", help="what to make")
    options = parser.parse_args()
    names = MODES[options.mode]
    watching = options.mode == "breaking_watch"
    try:
        if watching:  # before the checks below: a message is useful even when no video can go out
            articles = fetch_news()
            report_events(articles, options.dry_run)
        # Fail before the slow work if a key is missing.
        setting("GEMINI_API_KEY")
        platforms = ["Instagram", "YouTube"] if options.dry_run else open_platforms()
        names = [name for name in names if set(UPLOADS[name]) & set(platforms)]
        if not names:
            if reels_today() >= DAILY_REELS or saved_token() and uploads_today() >= DAILY_UPLOADS:
                print("No account can take this video today, so it is not made.")
                return 0
            raise PipelineError("No account for this video is connected. Run auth_youtube.py or "
                                "upload_reel.py --setup, or add --dry-run")
        script = breaking_script(articles, options.dry_run) if watching else news_script(names)
        if not script:
            return 0
        names = [name for name in names if SCRIPT_KEYS[name] in script]
        make_videos(script, names)
        if not options.dry_run:
            sync_history()  # another run may have posted the same story meanwhile
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        if not options.dry_run and telegram.connected():
            telegram.send(telegram.failure_message(options.mode, str(error)))
        return 1
    failed, posted, links, upload_errors = False, False, [], []
    published_map, failed_map = {}, {}
    for name in names:
        for platform, upload in UPLOADS[name].items():
            label = ("YouTube Short" if (platform == "YouTube" and name == "reel")
                     else "YouTube Bulletin" if platform == "YouTube"
                     else "Instagram Reel")
            if platform not in platforms:
                print(f"The {name} is not uploaded to {platform}: not connected or over its limit.")
                continue
            try:  # a problem with one platform must not stop the other; auto-retry transient errors up to 3x
                link = qg.retry_with_backoff(
                    lambda _: upload(script, options.dry_run),
                    attempts=1 if options.dry_run else 3,
                    label=label,
                    notify_on_fail=False,
                )
                posted = True
                links += [link] if link else []
                published_map[label] = link or ""
                print(f"✅ {label} Published" + (f": {link}" if link else ""))
            except PipelineError as error:
                print(f"❌ {label} Upload Failed: {error}", file=sys.stderr)
                upload_errors.append(f"{platform} ({name}): {error}")
                failed_map[label] = str(error)
                failed = True
    if not options.dry_run and telegram.connected():
        if watching and posted:
            story = script["stories"][0]
            telegram.send(telegram.breaking_message(story, links, find_stream(story)))
            if failed_map:
                telegram.send(telegram.crosspost_status_message(options.mode, story["title"], published_map, failed_map))
        elif published_map or failed_map:
            title = next((script[SCRIPT_KEYS[n]].get("title", "") for n in names if SCRIPT_KEYS[n] in script),
                         script["stories"][0]["title"])
            privacy = setting("YOUTUBE_PRIVACY", False) or "public"
            telegram.send(telegram.crosspost_status_message(
                options.mode, title, published_map, failed_map, privacy,
            ))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
