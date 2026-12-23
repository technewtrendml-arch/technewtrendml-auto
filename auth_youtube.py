"""Connect the YouTube channel @technewtrendml once, on your own computer.

1. Put the OAuth client file from Google Cloud (type: Desktop app) here as client_secrets.json
2. python auth_youtube.py
3. Sign in and allow access in the browser that opens

It saves youtube_token.json for this computer and prints one line for the GitHub secret
YOUTUBE_TOKEN_JSON. That line is like a password: never share or commit it.
"""
import base64
import hashlib
import json
import secrets
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import upload_youtube as youtube
from common import ROOT, YOUTUBE_TOKEN_FILE, PipelineError, write_json

CLIENT_FILE = ROOT / "client_secrets.json"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPES = ("https://www.googleapis.com/auth/youtube.upload "
          "https://www.googleapis.com/auth/youtube.readonly "
          "https://www.googleapis.com/auth/youtube.force-ssl")


def read_client() -> tuple[str, str]:
    if not CLIENT_FILE.exists():
        raise PipelineError(f"{CLIENT_FILE} is missing. Google Cloud Console > Credentials > "
                            "Create OAuth client ID > Desktop app > Download JSON")
    try:
        client = json.loads(CLIENT_FILE.read_text(encoding="utf-8"))["installed"]
        return client["client_id"], client["client_secret"]
    except (ValueError, KeyError, TypeError):
        raise PipelineError("client_secrets.json is not for a Desktop app. Create an OAuth client "
                            "of the type Desktop app and download it again") from None


def _wait_for_code(server: HTTPServer, state: str) -> str:
    answer = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            query = parse_qs(urlsplit(self.path).query)
            if query.get("state") == [state]:  # anything else did not come from our page
                answer.update({key: value[0] for key, value in query.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"You can close this page and go back to the terminal.")

    server.RequestHandlerClass = Handler
    server.timeout = 5
    end = time.monotonic() + 300
    while not answer and time.monotonic() < end:
        server.handle_request()
    if "code" not in answer:
        raise PipelineError(f"No permission was given ({answer.get('error', 'no answer')})")
    return answer["code"]


def connect() -> dict:
    client_id, client_secret = read_client()
    verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    with HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        link = AUTH_URL + "?" + urlencode({
            "client_id": client_id, "redirect_uri": address, "response_type": "code",
            "scope": SCOPES, "access_type": "offline", "prompt": "select_account consent",
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        print(f"Sign in as {youtube.CHANNEL} in your browser. If it does not open:\n{link}\n")
        webbrowser.open(link)
        code = _wait_for_code(server, state)
    answer = youtube._request("POST", youtube.TOKEN_URL, data={
        "client_id": client_id, "client_secret": client_secret, "code": code,
        "code_verifier": verifier, "grant_type": "authorization_code",
        "redirect_uri": address}).json()
    if not answer.get("refresh_token"):
        raise PipelineError("Google gave no lasting token. Run auth_youtube.py again")
    youtube.check_connection(answer["access_token"])  # refuses any other channel
    return {"client_id": client_id, "client_secret": client_secret,
            "refresh_token": answer["refresh_token"]}


def main() -> int:
    try:
        token = connect()
    except KeyboardInterrupt:
        print("Stopped. Nothing was changed.", file=sys.stderr)
        return 1
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    write_json(YOUTUBE_TOKEN_FILE, token)
    print(f"Saved: {YOUTUBE_TOKEN_FILE}\n\nGitHub > Settings > Secrets and variables > Actions > New "
          f"repository secret\nName:   YOUTUBE_TOKEN_JSON\nSecret: the next line. It is a password, "
          f"never share it.\n\n{json.dumps(token)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
