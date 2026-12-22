"""Short messages to the owner on Telegram. Does nothing until both settings are there.

1. Telegram > @BotFather > /newbot, and put the token in TELEGRAM_BOT_TOKEN
2. Send the new bot any message, then: python telegram_notify.py --chat-id
3. Put the number in TELEGRAM_CHAT_ID, then: python telegram_notify.py --test
"""
import argparse
import sys

import requests

from common import PipelineError, setting

API_URL = "https://api.telegram.org"


def connected() -> bool:
    return bool(setting("TELEGRAM_BOT_TOKEN", False) and setting("TELEGRAM_CHAT_ID", False))


def _call(method: str, **data) -> dict:
    try:
        # The address holds the token, so it must never be in a message or a log.
        reply = requests.post(f"{API_URL}/bot{setting('TELEGRAM_BOT_TOKEN')}/{method}", json=data,
                              timeout=20)
        answer = reply.json()
    except (requests.RequestException, ValueError) as error:
        raise PipelineError(f"Telegram did not answer ({type(error).__name__})") from None
    if not answer.get("ok"):
        raise PipelineError(f"Telegram refused: {answer.get('description', reply.status_code)}")
    return answer


def send(text: str) -> bool:
    """True when the message has arrived. A problem is only reported: it must not stop a video."""
    if not connected():
        return False
    try:
        _call("sendMessage", chat_id=setting("TELEGRAM_CHAT_ID"), text=text[:4000],
              link_preview_options={"is_disabled": True})
        return True
    except PipelineError as error:
        print(f"  {error}")
        return False


def _command(stream: str) -> str:
    if not stream:
        return "ലൈവ് വീഡിയോയുടെ ലിങ്ക് വാർത്തയിൽ കണ്ടില്ല. ലിങ്ക് കിട്ടിയാൽ: python live_watchalong.py --url \"ലിങ്ക്\""
    return f"ലിങ്ക് ശരിയാണോ എന്ന് നോക്കിയ ശേഷം:\npython live_watchalong.py --url \"{stream}\""


def event_message(article: dict, stream: str) -> str:
    return (f"🔴 ലൈവ് ഇവന്റ്\n{article['title']}\n{article['source']}: {article['url']}\n\n"
            + _command(stream))


def breaking_message(story: dict, links: list[str], stream: str) -> str:
    video = "\n".join(links) or "വീഡിയോ പോസ്റ്റ് ചെയ്തു"
    return (f"🚨 ബ്രേക്കിംഗ് വീഡിയോ\n{story['title']}\n{video}\n{story['source']}: {story['url']}\n\n"
            + _command(stream))


def published_message(mode: str, title: str, links: list[str], privacy: str = "public") -> str:
    where = "\n".join(links) or "അപ്‌ലോഡ് പൂർത്തിയായി"
    return f"✅ @technewtrendml published ({mode}, {privacy})\n{title}\n{where}"


def crosspost_status_message(mode: str, title: str, published: dict[str, str],
                             failed: dict[str, str] | None = None,
                             privacy: str = "public") -> str:
    """Explicit per-platform YouTube Short / Instagram Reel confirmation & failure alert."""
    lines = [f"📢 @technewtrendml Cross-Post Status ({mode}, {privacy})", title]
    for label, url in (published or {}).items():
        suffix = f": {url}" if url else ""
        lines.append(f"✅ {label} Published{suffix}")
    for label, reason in (failed or {}).items():
        lines.append(f"❌ {label} Upload Failed: {str(reason)[:300]}")
    return "\n".join(lines)


def failure_message(mode: str, reason: str) -> str:
    return f"❌ @technewtrendml failed ({mode})\n{str(reason)[:500]}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Telegram messages of the news factory")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--chat-id", action="store_true", help="show who has written to the bot")
    group.add_argument("--test", action="store_true", help="send one test message")
    options = parser.parse_args()
    try:
        if options.chat_id:
            chats = {u["message"]["chat"]["id"] for u in _call("getUpdates")["result"] if "message" in u}
            print("\n".join(f"TELEGRAM_CHAT_ID={chat}" for chat in chats)
                  or "Send the bot a message in Telegram first, then try again.")
            return 0
        if not connected():
            raise PipelineError("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is missing")
        _call("sendMessage", chat_id=setting("TELEGRAM_CHAT_ID"), text="✅ @technewtrendml കണക്ട് ആയി")
        print("Sent.")
        return 0
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
