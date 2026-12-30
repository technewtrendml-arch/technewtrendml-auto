"""Upload the finished bulletin or short with the official YouTube Data API v3.

python auth_youtube.py               connect the channel once
python upload_youtube.py --check     test the saved connection, uploads nothing
python upload_youtube.py --dry-run   show what would be uploaded
python upload_youtube.py             upload the latest bulletin
python upload_youtube.py --short     the same for the short (also with --dry-run)
"""
import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from common import (BULLETIN_FILE, REEL_FILE, SCRIPT_FILE, THUMBNAIL_FILE, YOUTUBE_TOKEN_FILE,
                    PipelineError, setting)
from fetch_news import already_posted, load_posted, record_posted

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMBNAIL_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
CHANNEL = "@technewtrendml"  # uploads to any other channel are refused
BASE_TAGS = ["Malayalam Tech News", "Tech News Malayalam", "ടെക് വാർത്ത", "Car News Malayalam",
             "AI News Malayalam", "Cyber Security Malayalam"]
HASHTAGS = "#MalayalamTech #TechNewsMalayalam #KeralaTech #TechNewTrendML"
SEO_CONTACT_LINE = (
    "പരസ്യങ്ങൾക്കും പ്രൊമോഷനുകൾക്കും (Ads & Sponsorships): "
    "technewtrendml@gmail.com | Instagram: @technewtrendml"
)
SCIENCE_AND_TECHNOLOGY = "28"
MAX_DESCRIPTION_BYTES, MAX_TAG_CHARACTERS = 4900, 450
RETRIES, RETRY_WAIT = 6, 10
# An upload is counted as 1,600 of the 10,000 free units a day, so six fit.
DAILY_UPLOADS = 6
INDIA = ZoneInfo("Asia/Kolkata")
# A start that is hours late must not wait for the same time tomorrow: the news would be old.
MAX_WAIT, MIN_WAIT = timedelta(hours=2), timedelta(minutes=3)
QUOTA_ZONE = ZoneInfo("America/Los_Angeles")  # Google starts a new quota day at midnight there


def uploads_today(now: datetime | None = None) -> int:
    today = (now or datetime.now(QUOTA_ZONE)).astimezone(QUOTA_ZONE).date()
    return len({item["media_id"] for item in load_posted()
                if item.get("platform", "").startswith("youtube")
                and datetime.fromisoformat(item["posted_at"]).astimezone(QUOTA_ZONE).date() == today})


def publish_at(now: datetime | None = None) -> str | None:
    """The moment for YouTube to publish, from PUBLISH_TIME (07:00, Indian time).
    None: there is no fixed time, or it is already over, so the video goes out at once."""
    clock = setting("PUBLISH_TIME", False)
    if not clock:
        return None
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", clock):
        raise PipelineError("PUBLISH_TIME must look like 07:00")
    now = (now or datetime.now(INDIA)).astimezone(INDIA)
    target = now.replace(hour=int(clock[:2]), minute=int(clock[3:]), second=0, microsecond=0)
    return target.isoformat() if MIN_WAIT <= target - now <= MAX_WAIT else None


def chapters(sections: list[dict], starts: list[float], total: float) -> list[str]:
    """Chapter lines in the form YouTube needs: from 00:00, each at least 10 seconds long."""
    marks = [[0.0, "ഇന്നത്തെ പ്രധാന വാർത്ത"]]
    for section, start in zip(sections[1:], starts[1:]):
        title = section.get("chapter", "നിങ്ങളുടെ അഭിപ്രായം?")
        if start - marks[-1][0] < 10:
            marks[-1][1] = title
        elif total - start >= 10:
            marks.append([start, title])
    if len(marks) < 3:
        return []
    return [f"{int(t) // 60:02}:{int(t) % 60:02} {title}" for t, title in marks]


def _shorten(text: str, limit: int) -> str:
    """Cut at the end of a line so that the text fits a limit in bytes."""
    lines = text.split("\n")
    while lines and len("\n".join(lines).encode()) > limit:
        lines.pop()
    return "\n".join(lines)


def shown_stories(script: dict, key: str) -> list[dict]:
    """The stories that one of the two scripts really tells."""
    numbers = dict.fromkeys(section["story"] for section in script[key]["sections"])
    return [script["stories"][number] for number in numbers if number is not None]


def _clean_upload_title(title: str, short: bool = False) -> str:
    """Apply final single-topic hook sanitization before YouTube upload (no trailing :, <= 65 core chars)."""
    import text_clean as tc

    raw = re.sub(r"[<>]", "", str(title or "")).strip()
    core = tc.sanitize_hook_title(raw, max_core=65)
    if short:
        return f"{core} #Shorts"[:100].strip()
    return core[:100].strip()


def _format_seo_hashtags(extra_tags: list[str] | None = None, short: bool = False) -> str:
    """Return 3-5 clean, deduplicated SEO hashtags (#Shorts first on vertical Shorts)."""
    base = ["#MalayalamTech", "#TechNewsMalayalam", "#KeralaTech", "#TechNewTrendML"]
    raw = (["#Shorts"] if short else []) + [
        (t if t.startswith("#") else f"#{t}") for t in (extra_tags or []) if str(t).strip()
    ] + base
    deduped = list(dict.fromkeys(tag.strip() for tag in raw if tag.strip()))
    return " ".join(deduped[:5])


def build_details(script: dict, short: bool = False) -> dict:
    """Title, description, tags and settings of the video."""
    if short:
        reel, stories = script["ig_script"], shown_stories(script, "ig_script")
        bulletin = {"title": _clean_upload_title(reel["title"], short=True), "description": reel["caption"],
                    "tags": [tag.lstrip("#") for tag in reel["hashtags"].split()],
                    "credits": reel.get("credits", [])}
        hashtags = _format_seo_hashtags(reel["hashtags"].split(), short=True)
    else:
        bulletin, stories, hashtags = script["yt_script"], script["stories"], _format_seo_hashtags(short=False)
        bulletin = {**bulletin, "title": _clean_upload_title(bulletin["title"], short=False)}
    sources = [source for story in stories for source in (story, *story.get("more_sources", []))]
    credits = list(dict.fromkeys(bulletin.get("credits", [])))
    contact_block = "" if "technewtrendml@gmail.com" in str(bulletin.get("description") or "").lower() else SEO_CONTACT_LINE
    blocks = [bulletin["description"],
              "\n".join(bulletin.get("chapters", [])),
              "വാർത്താ ഉറവിടങ്ങൾ:\n" + "\n".join(
                  f"• {s['source']}: {s['url']}" for s in sources),
              "\n".join(credits),
              contact_block,
              "The script, voice and presenter are made with AI."]
    text = re.sub(r"[<>]", "", "\n\n".join(block for block in blocks if block))
    room = MAX_DESCRIPTION_BYTES - len(hashtags.encode()) - 2
    tags, used = [], 0
    for tag in dict.fromkeys([*bulletin["tags"], *BASE_TAGS]):
        tag = re.sub(r"[<>,\"]", "", tag)
        used += len(tag) + 3  # YouTube also counts commas and quotes
        if used <= MAX_TAG_CHARACTERS:
            tags.append(tag)
    privacy = setting("YOUTUBE_PRIVACY", False) or "public"
    if privacy not in ("private", "unlisted", "public"):
        raise PipelineError("YOUTUBE_PRIVACY must be private, unlisted or public")
    # YouTube only accepts a time for a private video, and makes it public itself at that moment.
    # With YOUTUBE_PRIVACY=private or unlisted nothing is ever made public.
    moment = publish_at() if privacy == "public" and not script.get("breaking") else None
    timing = {"privacyStatus": "private", "publishAt": moment} if moment else {"privacyStatus": privacy}
    return {
        "snippet": {"title": bulletin["title"][:100],
                    "description": f"{_shorten(text, room)}\n\n{hashtags}",
                    "tags": tags, "categoryId": SCIENCE_AND_TECHNOLOGY,
                    "defaultLanguage": "ml", "defaultAudioLanguage": "ml"},
        "status": {**timing, "selfDeclaredMadeForKids": False,
                   "containsSyntheticMedia": True},  # script, voice and presenter are AI
    }


def _problem(response: requests.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        data = {}
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        return error.get("message", "unknown problem")
    detail = data.get("error_description", "") if isinstance(data, dict) else ""
    return f"{error or 'HTTP'} {response.status_code} {detail}".strip()


def _request(method: str, url: str, **options) -> requests.Response:
    try:
        response = requests.request(method, url, timeout=60, **options)
    except requests.RequestException as error:
        raise PipelineError(f"Could not reach Google ({type(error).__name__})") from None
    if not response.ok:
        raise PipelineError(f"Google answered: {_problem(response)}")
    return response


def saved_token() -> dict | None:
    """The connection from the GitHub secret YOUTUBE_TOKEN_JSON, or from youtube_token.json."""
    text = setting("YOUTUBE_TOKEN_JSON", False)
    if not text and YOUTUBE_TOKEN_FILE.exists():
        text = YOUTUBE_TOKEN_FILE.read_text(encoding="utf-8")
    if not text:
        return None
    try:
        data = json.loads(text)
        return {key: data[key] for key in ("client_id", "client_secret", "refresh_token")}
    except (ValueError, KeyError, TypeError):
        raise PipelineError("The saved YouTube token is damaged. Run: python auth_youtube.py") from None


def access_token() -> str:
    saved = saved_token()
    if not saved:
        raise PipelineError("YouTube is not connected. Run: python auth_youtube.py")
    try:
        return _request("POST", TOKEN_URL, data={
            **saved, "grant_type": "refresh_token"}).json()["access_token"]
    except PipelineError as error:
        if "invalid_grant" in str(error):
            raise PipelineError("The YouTube connection has expired. Run: python auth_youtube.py "
                                "(and set the Google app to 'In production')") from error
        raise


def check_connection(token: str) -> str:
    items = _request("GET", f"{API_URL}/channels", params={"part": "snippet", "mine": "true"},
                     headers={"Authorization": f"Bearer {token}"}).json().get("items", [])
    if not items:
        raise PipelineError("This Google account has no YouTube channel")
    snippet = items[0]["snippet"]
    handle = snippet.get("customUrl", "")
    if handle.lower() != CHANNEL:
        raise PipelineError(f"This is the channel {snippet['title']} {handle}, not {CHANNEL}. "
                            "Run auth_youtube.py again and choose the right account")
    print(f"Connected to the channel: {snippet['title']} {handle}")
    return snippet["title"]


def _send(address: str, token: str, file: Path) -> str:
    """Send the file, continuing where it stopped after a broken connection."""
    size, offset = file.stat().st_size, 0
    headers = {"Authorization": f"Bearer {token}"}
    problem = ""
    for attempt in range(RETRIES):
        try:
            if attempt:
                time.sleep(RETRY_WAIT * attempt)
                # Ask how much has arrived; the whole video may be there already.
                response = requests.put(address, timeout=60, headers={
                    **headers, "Content-Range": f"bytes */{size}"})
                if response.status_code == 308:
                    received = response.headers.get("Range", "")
                    offset = int(received.rsplit("-", 1)[1]) + 1 if received else 0
            if not attempt or response.status_code == 308:
                with file.open("rb") as video:
                    video.seek(offset)
                    response = requests.put(address, data=video, timeout=900, headers={
                        **headers, "Content-Length": str(size - offset),
                        "Content-Range": f"bytes {offset}-{size - 1}/{size}"})
        except requests.RequestException as error:
            problem = type(error).__name__
            continue
        if response.status_code in (200, 201):
            return response.json()["id"]
        problem = _problem(response)
        if response.status_code < 500 and response.status_code not in (308, 429):
            break
    raise PipelineError(f"The upload did not finish ({problem}). Look in YouTube Studio before "
                        "trying again, the video may be there already.")


def build_pinned_comment_text() -> str:
    """Short first/pinned comment with sponsorship contact + pointer to latest active deals."""
    from ticker_bar import load_active_deals
    deals = load_active_deals()
    deal_line = ""
    if deals:
        top = deals[0]
        deal_line = f"\n🔥 Latest Verified Deal: {top['product']} — ₹{top['price_inr']} ({top['store']}) • വിലയ്ക്ക് മാറ്റം വരാം"
    return (
        "📢 പരസ്യങ്ങൾക്കും സ്പോൺസർഷിപ്പിനും / For Ads & Sponsorships:\n"
        "Email: technewtrendml@gmail.com  •  Instagram: @technewtrendml"
        f"{deal_line}\n"
        "👇 നിങ്ങളുടെ അഭിപ്രായം കമന്റിൽ പങ്കുവയ്ക്കൂ — അവസാന തീരുമാനം നിങ്ങളുടേതാണ്."
    )


def post_pinned_comment(video_id: str, token: str) -> str:
    """Post a short first/pinned comment on every uploaded video; warns safely if scope is missing."""
    try:
        resp = _request(
            "POST", f"{API_URL}/commentThreads",
            params={"part": "snippet"},
            json={
                "snippet": {
                    "videoId": video_id,
                    "topLevelComment": {"snippet": {"textOriginal": build_pinned_comment_text()}},
                }
            },
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        cid = str(resp.get("id") or "")
        print(f"  Posted first/pinned comment on https://youtu.be/{video_id}")
        return cid
    except PipelineError as error:
        print(f"  First/pinned comment skipped ({error})")
        return ""


def _set_thumbnail(video_id: str, token: str, thumb_file: Path | None = None) -> None:
    """Add the thumbnail. The video is up already, so a problem here is only reported."""
    target = Path(thumb_file) if thumb_file else THUMBNAIL_FILE
    if not target.exists():
        return
    try:
        _request("POST", THUMBNAIL_URL, params={"videoId": video_id}, data=target.read_bytes(),
                 headers={"Authorization": f"Bearer {token}", "Content-Type": "image/jpeg"})
        print(f"  Thumbnail uploaded: {target.name}")
    except PipelineError as error:
        print(f"  The thumbnail was not set ({error}). Verify your phone at youtube.com/verify, "
              f"or add {target.name} in YouTube Studio")


def upload_bulletin(script: dict, dry_run: bool) -> str | None:
    return _upload(script, dry_run, False)


def upload_short(script: dict, dry_run: bool) -> str | None:
    return _upload(script, dry_run, True)


def upload_file(video_path: Path, title: str, description: str,
                tags: list[str] | None = None, short: bool = False,
                thumbnail_path: Path | None = None) -> str:
    """Upload a standalone rendered video/Short (e.g. Special Bulletin) to @technewtrendml."""
    file = Path(video_path)
    if not file.is_file():
        raise PipelineError(f"Video file does not exist: {file}")
    if uploads_today() >= DAILY_UPLOADS:
        raise PipelineError(f"YouTube already got {DAILY_UPLOADS} videos today, the free limit")
    privacy = setting("YOUTUBE_PRIVACY", False) or "public"
    if privacy not in ("private", "unlisted", "public"):
        raise PipelineError("YOUTUBE_PRIVACY must be private, unlisted or public")
    clean_title = _clean_upload_title(str(title or ""), short=short)
    hashtags = _format_seo_hashtags(short=short)
    body = re.sub(r"[<>]", "", str(description or "")).strip()
    if "technewtrendml@gmail.com" not in body.lower():
        body = f"{body}\n\n{SEO_CONTACT_LINE}".strip()
    if "made with AI" not in body:
        body = f"{body}\n\nThe script, voice and presenter are made with AI.".strip()
    room = MAX_DESCRIPTION_BYTES - len(hashtags.encode()) - 2
    final_desc = f"{_shorten(body, room)}\n\n{hashtags}" if "#MalayalamTech" not in body else _shorten(body, MAX_DESCRIPTION_BYTES)
    clean_tags, used = [], 0
    for tag in dict.fromkeys([*(tags or []), *BASE_TAGS]):
        tag = re.sub(r"[<>,\"]", "", str(tag)).strip()
        if not tag:
            continue
        used += len(tag) + 3
        if used <= MAX_TAG_CHARACTERS:
            clean_tags.append(tag)
    details = {
        "snippet": {
            "title": clean_title[:100],
            "description": final_desc,
            "tags": clean_tags,
            "categoryId": SCIENCE_AND_TECHNOLOGY,
            "defaultLanguage": "ml",
            "defaultAudioLanguage": "ml",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
    }
    token = access_token()
    check_connection(token)
    print(f"  Sending {file.name} to YouTube")
    start = _request("POST", UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status"},
                     json=details,
                     headers={"Authorization": f"Bearer {token}",
                              "X-Upload-Content-Type": "video/mp4",
                              "X-Upload-Content-Length": str(file.stat().st_size)})
    if not start.headers.get("Location"):
        raise PipelineError("YouTube did not start the upload")
    video_id = _send(start.headers["Location"], token, file)
    if thumbnail_path and not short:
        _set_thumbnail(video_id, token, thumbnail_path)
    post_pinned_comment(video_id, token)
    print(f"Uploaded: https://youtu.be/{video_id} ({privacy})")
    return f"https://youtu.be/{video_id}"


def _upload(script: dict, dry_run: bool, short: bool) -> str | None:
    """Upload one video and give its address."""
    key, file, platform = (("ig_script", REEL_FILE, "youtube_short") if short
                           else ("yt_script", BULLETIN_FILE, "youtube"))
    if key not in script or not file.exists():
        raise PipelineError("There is no video yet. Run: python main.py --dry-run")
    details = build_details(script, short)
    status = details["status"]
    shown = f"public at {status['publishAt']}" if "publishAt" in status else status["privacyStatus"]
    stories = shown_stories(script, key) if short else script["stories"]
    if dry_run:
        snippet = details["snippet"]
        print(f"DRY RUN: nothing was uploaded to YouTube.\nVideo: {file}\n"
              f"Title: {snippet['title']}\nPrivacy: {shown}\n"
              f"Tags: {', '.join(snippet['tags'])}\nDescription:\n{snippet['description']}")
        return None
    if not script.get("allow_repeat") and already_posted(stories, platform):
        raise PipelineError("These stories were already uploaded to YouTube")
    if uploads_today() >= DAILY_UPLOADS:
        raise PipelineError(f"YouTube already got {DAILY_UPLOADS} videos today, the free limit")
    token = access_token()
    check_connection(token)  # never post on another channel of the same person
    print(f"  Sending {file.name} to YouTube")
    start = _request("POST", UPLOAD_URL, params={"uploadType": "resumable",
                                                 "part": "snippet,status"}, json=details,
                     headers={"Authorization": f"Bearer {token}",
                              "X-Upload-Content-Type": "video/mp4",
                              "X-Upload-Content-Length": str(file.stat().st_size)})
    if not start.headers.get("Location"):
        raise PipelineError("YouTube did not start the upload")
    video_id = _send(start.headers["Location"], token, file)
    record_posted(stories, platform, video_id)
    if not short:
        _set_thumbnail(video_id, token)
    post_pinned_comment(video_id, token)
    print(f"Uploaded: https://youtu.be/{video_id} ({shown})")
    return f"https://youtu.be/{video_id}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload the latest bulletin to YouTube")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="test the connection only")
    group.add_argument("--dry-run", action="store_true", help="do not upload")
    parser.add_argument("--short", action="store_true", help="the 9:16 short, not the bulletin")
    options = parser.parse_args()
    try:
        if options.check:
            check_connection(access_token())
        elif not SCRIPT_FILE.exists():
            raise PipelineError("There is no video yet. Run: python main.py --dry-run")
        else:
            _upload(json.loads(SCRIPT_FILE.read_text(encoding="utf-8")), options.dry_run,
                    options.short)
        return 0
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
