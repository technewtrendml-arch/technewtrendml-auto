"""Upload the finished reel with Meta's official Instagram API.

python upload_reel.py --setup     connect the account once (saves to .env)
python upload_reel.py --check     test the saved connection, posts nothing
python upload_reel.py --dry-run   show what would be posted
python upload_reel.py             upload the latest reel
"""
import argparse
import getpass
import json
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
from dotenv import set_key

from common import REEL_FILE, ROOT, SCRIPT_FILE, PipelineError, setting
from fetch_news import already_posted, load_posted, record_posted

API_VERSION = "v27.0"
GRAPH_URL = f"https://graph.facebook.com/{API_VERSION}"
UPLOAD_URL = f"https://rupload.facebook.com/ig-api-upload/{API_VERSION}"
# Meta asks for at most one status check a minute, for no more than five minutes.
STATUS_CHECKS, STATUS_WAIT = 5, 60
CAPTION_LIMIT = 2200
DAILY_REELS = 1  # a new account that posts many videos a day can look like spam
INDIA = timezone(timedelta(hours=5, minutes=30))


class ApiError(PipelineError):
    """Meta refused a request, or could not be reached."""


def _call(method: str, url: str, token: str = "", scheme: str = "Bearer", **options) -> dict:
    headers = options.pop("headers", {})
    if token:
        headers["Authorization"] = f"{scheme} {token}"
    try:
        response = requests.request(method, url, headers=headers,
                                    timeout=options.pop("timeout", 60), **options)
    except requests.RequestException as error:
        # The full error can contain the address with secrets in it.
        raise ApiError(f"Could not reach Meta ({type(error).__name__})") from None
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if response.ok and "error" not in data:
        return data
    problem = data.get("error")
    if isinstance(problem, dict):
        message = problem.get("error_user_msg") or problem.get("message") or "unknown problem"
        if problem.get("code") == 190:
            message += " The access token no longer works. Run: python upload_reel.py --setup"
        raise ApiError(f"Meta answered: {message} (code {problem.get('code')})")
    detail = (data.get("debug_info") or {}).get("message", "")
    raise ApiError(f"Meta answered with HTTP {response.status_code}. {detail}".strip())


def reels_today(now: datetime | None = None) -> int:
    today = (now or datetime.now(INDIA)).astimezone(INDIA).date()
    return len({item["posted_at"] for item in load_posted()
                if item.get("platform", "instagram") == "instagram"
                and datetime.fromisoformat(item["posted_at"]).astimezone(INDIA).date() == today})


def check_connection(user_id: str, token: str) -> str:
    account = _call("GET", f"{GRAPH_URL}/{user_id}", token, params={"fields": "username"})
    # This one also proves that the publishing permission is there.
    usage = _call("GET", f"{GRAPH_URL}/{user_id}/content_publishing_limit", token)
    used = (usage.get("data") or [{}])[0].get("quota_usage", 0)
    print(f"Connected to @{account.get('username')}. Posts in the last 24 hours: {used}")
    return account.get("username", "")


def setup() -> None:
    """Turn a short-lived token into a lasting Page token and save it in .env."""
    if sys.stdin is None or not sys.stdin.isatty():
        raise PipelineError("Run --setup yourself in a terminal window")
    print("Paste the three values from your Meta app. The last two stay hidden while you paste.")
    app_id = input("App ID: ").strip()
    secret = getpass.getpass("App secret: ").strip()
    short_token = getpass.getpass("Access token from Graph API Explorer: ").strip()
    user_token = _call("GET", f"{GRAPH_URL}/oauth/access_token", params={
        "grant_type": "fb_exchange_token", "client_id": app_id, "client_secret": secret,
        "fb_exchange_token": short_token}).get("access_token", "")
    pages = _call("GET", f"{GRAPH_URL}/me/accounts", user_token, params={
        "fields": "name,access_token,instagram_business_account{username}", "limit": 100})
    linked = [page for page in pages.get("data", [])
              if page.get("instagram_business_account") and page.get("access_token")]
    if not linked:
        raise PipelineError("No Facebook Page with a linked Instagram professional account was "
                            "found. Link them, then make a new token and select that Page.")
    page = linked[0]
    if len(linked) > 1:
        for number, item in enumerate(linked, 1):
            account = item["instagram_business_account"]
            print(f"{number}. @{account.get('username')} (Page: {item['name']})")
        choice = input("Which number? ").strip()
        if not choice.isdigit() or not 1 <= int(choice) <= len(linked):
            raise PipelineError("That number is not in the list")
        page = linked[int(choice) - 1]
    user_id = page["instagram_business_account"]["id"]
    check_connection(user_id, page["access_token"])
    env_file = ROOT / ".env"
    env_file.touch()
    set_key(env_file, "IG_USER_ID", user_id, encoding="utf-8")
    set_key(env_file, "IG_ACCESS_TOKEN", page["access_token"], encoding="utf-8")
    print("Saved in .env. You do not need to do this again unless Meta cancels the token.")


def _container_status(container: str, token: str) -> dict:
    return _call("GET", f"{GRAPH_URL}/{container}", token, params={"fields": "status_code,status"})


def _wait_until_ready(container: str, token: str) -> None:
    for _ in range(STATUS_CHECKS):
        time.sleep(STATUS_WAIT)
        try:
            state = _container_status(container, token)
        except ApiError as error:
            print(f"  Status check failed, trying again ({error})")
            continue
        code = state.get("status_code")
        print(f"  Instagram is processing the video: {code}")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise PipelineError(f"Instagram rejected the video: {state.get('status', code)}")
    raise PipelineError("Instagram is still processing the video. Nothing was posted. "
                        "Try again later: python upload_reel.py")


def _publish(user_id: str, container: str, token: str) -> str:
    """Publish and return the media id, or '' if it is live but its id is unknown."""
    try:
        return _call("POST", f"{GRAPH_URL}/{user_id}/media_publish", token,
                     json={"creation_id": container}).get("id", "")
    except ApiError as error:
        # The reel can be live even though the answer was an error, so ask before giving up.
        try:
            live = _container_status(container, token).get("status_code") == "PUBLISHED"
        except ApiError:
            raise PipelineError(f"{error}. Check your profile before trying again, the reel may "
                                "be there already.") from error
        if not live:
            raise
        return ""


def build_caption(script: dict) -> str:
    reel = script["ig_script"]
    used = [script["stories"][s["story"]] for s in reel["sections"] if s["story"] is not None]
    sources = "Sources: " + ", ".join(dict.fromkeys(story["source"] for story in used))
    blocks = [reel["caption"], sources, reel["hashtags"]]
    credits = "Video: " + "; ".join(dict.fromkeys(reel.get("credits", [])))
    # Creative Commons footage must be credited, so this is never cut off silently.
    if reel.get("credits"):
        blocks.insert(2, credits)
    caption = "\n\n".join(blocks)
    if len(caption) > CAPTION_LIMIT:
        raise PipelineError("The caption with its credits is longer than Instagram allows")
    return caption


def upload_reel(script: dict, dry_run: bool) -> str | None:
    if "ig_script" not in script or not REEL_FILE.exists():
        raise PipelineError(f"{REEL_FILE} does not exist. Run: python main.py --dry-run")
    caption = build_caption(script)
    if dry_run:
        print(f"DRY RUN: nothing was uploaded to Instagram.\nVideo: {REEL_FILE}\nCaption:\n{caption}")
        return None
    used = [script["stories"][s["story"]] for s in script["ig_script"]["sections"]
            if s["story"] is not None]
    if already_posted(used, "instagram"):
        raise PipelineError("These stories were already posted")
    if reels_today() >= DAILY_REELS:
        raise PipelineError(f"Instagram already got {DAILY_REELS} reel today, the limit of this project")
    user_id, token = setting("IG_USER_ID"), setting("IG_ACCESS_TOKEN")
    container = _call("POST", f"{GRAPH_URL}/{user_id}/media", token, json={
        "media_type": "REELS", "upload_type": "resumable", "caption": caption,
        "share_to_feed": True,
        "is_ai_generated": True,  # the script and the voice are made by AI
    }).get("id")
    if not container:
        raise PipelineError("Meta did not start the upload")
    print("  Sending the video")
    with REEL_FILE.open("rb") as video:
        _call("POST", f"{UPLOAD_URL}/{container}", token, "OAuth", data=video, timeout=600,
              headers={"offset": "0", "file_size": str(REEL_FILE.stat().st_size)})
    _wait_until_ready(container, token)
    media_id = _publish(user_id, container, token)
    record_posted(used, "instagram", media_id)
    link = ""
    if media_id:
        try:
            link = _call("GET", f"{GRAPH_URL}/{media_id}", token,
                         params={"fields": "permalink"}).get("permalink", "")
        except ApiError:
            pass  # the reel is live; only its link is missing
    print(f"Posted: {link or 'see your Instagram profile'}")
    return link or None


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload the latest reel")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--setup", action="store_true", help="connect the Instagram account")
    group.add_argument("--check", action="store_true", help="test the connection only")
    group.add_argument("--dry-run", action="store_true", help="do not upload")
    options = parser.parse_args()
    try:
        if options.setup:
            setup()
        elif options.check:
            check_connection(setting("IG_USER_ID"), setting("IG_ACCESS_TOKEN"))
        elif not SCRIPT_FILE.exists():
            raise PipelineError("There is no reel yet. Run: python main.py --dry-run")
        else:
            upload_reel(json.loads(SCRIPT_FILE.read_text(encoding="utf-8")), options.dry_run)
        return 0
    except (EOFError, KeyboardInterrupt):
        print("Stopped. Nothing was changed.", file=sys.stderr)
        return 1
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
