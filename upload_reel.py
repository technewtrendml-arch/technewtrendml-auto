"""Upload the finished reel with Meta's official Instagram API.

The account is connected in one of two ways: through Composio (only COMPOSIO_API_KEY is needed; it
keeps the Instagram permission and passes our requests on), or with a Facebook Page (--setup).

python upload_reel.py --setup     connect the account once (saves to .env)
python upload_reel.py --check     test the saved connection, posts nothing
python upload_reel.py --dry-run   show what would be posted
python upload_reel.py             upload the latest reel
"""
import argparse
import contextlib
import getpass
import json
import os
import re
import subprocess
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
COMPOSIO_URL = "https://backend.composio.dev/api/v3.1"
INSTAGRAM_URL = f"https://graph.instagram.com/{API_VERSION}"
ACCOUNT = "technewtrendml"  # through Composio no other account is ever posted to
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
    return _checked(response.status_code, data)


def _checked(status: int, data) -> dict:
    """Meta's answer, or ApiError if it is a refusal."""
    if not isinstance(data, dict):
        data = {}
    if status < 400 and "error" not in data:
        return data
    problem = data.get("error")
    if isinstance(problem, dict):
        message = problem.get("error_user_msg") or problem.get("message") or "unknown problem"
        if problem.get("code") == 190:
            message += " The access no longer works. Connect the Instagram account again."
        raise ApiError(f"Meta answered: {message} (code {problem.get('code')})")
    detail = (data.get("debug_info") or {}).get("message", "")
    raise ApiError(f"Meta answered with HTTP {status}. {detail}".strip())


def connected() -> bool:
    return bool(setting("COMPOSIO_API_KEY", False)) or all(
        setting(key, False) for key in ("IG_USER_ID", "IG_ACCESS_TOKEN"))


class FacebookPage:
    """Instagram through the token of a linked Facebook Page."""

    def __init__(self):
        self.user_id, self.token = setting("IG_USER_ID"), setting("IG_ACCESS_TOKEN")

    def call(self, method: str, path: str, **options) -> dict:
        return _call(method, f"{GRAPH_URL}/{path}", self.token, **options)

    @contextlib.contextmanager
    def container(self, details: dict, video_file=None):
        target = video_file or REEL_FILE
        container = _new_container(self, details | {"upload_type": "resumable"})
        print("  Sending the video")
        with target.open("rb") as video:
            _call("POST", f"{UPLOAD_URL}/{container}", self.token, "OAuth", data=video,
                  timeout=600, headers={"offset": "0", "file_size": str(target.stat().st_size)})
        yield container


class Composio:
    """Instagram through Composio, which keeps the permission and renews it."""

    def __init__(self):
        self.key, self.connection, self.user_id = setting("COMPOSIO_API_KEY"), {}, ""
        found = self._ask("GET", "connected_accounts", params={
            "toolkit_slugs": "instagram", "statuses": "ACTIVE", "limit": 50}).get("items") or []
        for item in found:
            self.connection = {"connected_account_id": item["id"]}
            if item.get("user_id"):
                self.connection["user_id"] = item["user_id"]
            try:
                profile = self.call("GET", "me", params={"fields": "user_id,username"})
            except ApiError as error:
                print(f"  An Instagram connection does not answer ({error})")
                continue
            if profile.get("username") == ACCOUNT and profile.get("user_id"):
                self.user_id = str(profile["user_id"])
                return
        raise PipelineError(f"Composio has no working connection to @{ACCOUNT}. Connect it at "
                            "https://platform.composio.dev")

    def _ask(self, method: str, path: str, **options) -> dict:
        try:
            response = requests.request(method, f"{COMPOSIO_URL}/{path}", timeout=120,
                                        headers={"x-api-key": self.key}, **options)
            data = response.json()
        except requests.RequestException as error:
            raise ApiError(f"Could not reach Composio ({type(error).__name__})") from None
        except ValueError:
            data = None
        if response.ok and isinstance(data, dict):
            return data
        problem = data.get("error") if isinstance(data, dict) else None
        message = problem.get("message") if isinstance(problem, dict) else problem
        raise ApiError(f"Composio answered with HTTP {response.status_code}. {message or ''}".strip())

    def call(self, method: str, path: str, params: dict | None = None,
             json: dict | None = None) -> dict:
        request = {**self.connection, "endpoint": f"{INSTAGRAM_URL}/{path}", "method": method}
        if params:
            request["parameters"] = [{"name": name, "value": str(value), "type": "query"}
                                     for name, value in params.items()]
        if json is not None:
            request["body"] = json
        answer = self._ask("POST", "tools/execute/proxy", json=request)
        return _checked(answer.get("status") or 500, answer.get("data"))

    @contextlib.contextmanager
    def container(self, details: dict, video_file=None):
        with public_copy(video_file or REEL_FILE) as address:  # Instagram fetches the video while it processes it
            yield _new_container(self, details | {"video_url": address})


def _git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, encoding="utf-8",
                            errors="replace", env=os.environ | {"GIT_TERMINAL_PROMPT": "0"})
    if result.returncode:
        raise PipelineError(f"git {args[0]} failed: {result.stderr.strip()[-300:]}")
    return result.stdout.strip()


def _wait_for_copy(address: str, size: int) -> None:
    """GitHub needs some seconds before a new file can be fetched."""
    for _ in range(12):
        time.sleep(10)
        try:
            answer = requests.head(address, headers={"Accept-Encoding": "identity"}, timeout=30)
        except requests.RequestException:
            continue
        if answer.ok and int(answer.headers.get("Content-Length") or 0) == size:
            return
    raise PipelineError("GitHub did not make the video available for Instagram")


@contextlib.contextmanager
def public_copy(video):
    """Put the video on a branch of its own in the public repository, only while it is needed."""
    repository = re.search(r"github\.com[/:]([^/]+/[^/]+?)(?:\.git)?/?$",
                           _git("remote", "get-url", "origin"))
    if not repository:
        raise PipelineError("The project has no GitHub repository to hand the video over")
    blob = _git("hash-object", "-w", "--no-filters", str(video))
    # As bytes: on Windows, text would put a line-end mark into the file name.
    listing = subprocess.run(["git", "mktree"], cwd=ROOT, capture_output=True, check=True,
                             input=f"100644 blob {blob}\treel.mp4\n".encode()).stdout.decode().strip()
    commit = _git("-c", "user.name=technewtrendml", "-c", "user.email=noreply@github.com",
                  "commit-tree", listing, "-m", "Temporary copy of a reel for Instagram")
    branch = f"refs/heads/reel-temp-{commit[:10]}"
    _git("push", "--quiet", "origin", f"{commit}:{branch}")
    address = f"https://raw.githubusercontent.com/{repository[1]}/{commit}/reel.mp4"
    try:
        _wait_for_copy(address, video.stat().st_size)
        yield address
    finally:
        try:
            _git("push", "--quiet", "origin", "--delete", branch)
        except PipelineError as error:
            print(f"  The temporary branch is still there ({error})")


def connect():
    return Composio() if setting("COMPOSIO_API_KEY", False) else FacebookPage()


def _new_container(account, details: dict) -> str:
    container = account.call("POST", f"{account.user_id}/media", json=details).get("id")
    if not container:
        raise PipelineError("Meta did not start the upload")
    return container


def reels_today(now: datetime | None = None) -> int:
    today = (now or datetime.now(INDIA)).astimezone(INDIA).date()
    return len({item["posted_at"] for item in load_posted()
                if item.get("platform", "instagram") == "instagram"
                and datetime.fromisoformat(item["posted_at"]).astimezone(INDIA).date() == today})


def check_connection(account) -> str:
    user_id = account.user_id
    profile = account.call("GET", user_id, params={"fields": "username"})
    # This one also proves that the publishing permission is there.
    usage = account.call("GET", f"{user_id}/content_publishing_limit")
    used = (usage.get("data") or [{}])[0].get("quota_usage", 0)
    print(f"Connected to @{profile.get('username')}. Posts in the last 24 hours: {used}")
    return profile.get("username", "")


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
    os.environ.update(IG_USER_ID=user_id, IG_ACCESS_TOKEN=page["access_token"])
    check_connection(FacebookPage())
    env_file = ROOT / ".env"
    env_file.touch()
    set_key(env_file, "IG_USER_ID", user_id, encoding="utf-8")
    set_key(env_file, "IG_ACCESS_TOKEN", page["access_token"], encoding="utf-8")
    print("Saved in .env. You do not need to do this again unless Meta cancels the token.")


def _container_status(account, container: str) -> dict:
    return account.call("GET", container, params={"fields": "status_code,status"})


def _wait_until_ready(account, container: str) -> None:
    for _ in range(STATUS_CHECKS):
        time.sleep(STATUS_WAIT)
        try:
            state = _container_status(account, container)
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


def _publish(account, container: str) -> str:
    """Publish and return the media id, or '' if it is live but its id is unknown."""
    try:
        return account.call("POST", f"{account.user_id}/media_publish",
                            json={"creation_id": container}).get("id", "")
    except ApiError as error:
        # The reel can be live even though the answer was an error, so ask before giving up.
        try:
            live = _container_status(account, container).get("status_code") == "PUBLISHED"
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
    if not script.get("allow_repeat") and already_posted(used, "instagram"):
        raise PipelineError("These stories were already posted")
    limit = 3 if script.get("allow_repeat") else DAILY_REELS
    if reels_today() >= limit:
        raise PipelineError(f"Instagram already got {limit} reel today, the limit of this project")
    account = connect()
    with account.container({
        "media_type": "REELS", "caption": caption, "share_to_feed": True,
        "is_ai_generated": True,  # the script and the voice are made by AI
    }) as container:
        _wait_until_ready(account, container)
    media_id = _publish(account, container)
    record_posted(used, "instagram", media_id)
    link = ""
    if media_id:
        try:
            link = account.call("GET", media_id, params={"fields": "permalink"}).get("permalink", "")
        except ApiError:
            pass  # the reel is live; only its link is missing
    print(f"Posted: {link or 'see your Instagram profile'}")
    return link or None


def upload_file(video_path, caption: str, dry_run: bool = False) -> str:
    """Upload a standalone 9:16 MP4 (e.g. Special Bulletin Short) as an Instagram Reel."""
    from pathlib import Path
    video_file = Path(video_path)
    if not video_file.is_file():
        raise PipelineError(f"{video_file} does not exist")
    text = (caption or "").strip()[:CAPTION_LIMIT]
    if not text:
        raise PipelineError("Instagram caption is required")
    if dry_run:
        print(f"DRY RUN: nothing was uploaded to Instagram.\nVideo: {video_file}\nCaption:\n{text}")
        return ""
    if reels_today() >= DAILY_REELS:
        raise PipelineError(f"Instagram already got {DAILY_REELS} reel today, the limit of this project")
    account = connect()
    with account.container({
        "media_type": "REELS", "caption": text, "share_to_feed": True,
        "is_ai_generated": True,
    }, video_file=video_file) as container:
        _wait_until_ready(account, container)
    media_id = _publish(account, container)
    link = ""
    if media_id:
        try:
            link = account.call("GET", media_id, params={"fields": "permalink"}).get("permalink", "")
        except ApiError:
            pass
    print(f"Posted: {link or 'see your Instagram profile'}")
    return link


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
            check_connection(connect())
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
