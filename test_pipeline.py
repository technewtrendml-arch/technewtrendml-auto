"""Offline checks: python -m unittest"""
import base64
import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx2
import numpy as np
import requests
from google.genai._interactions_errors import APIStatusError
from PIL import Image

import auth_youtube
import fetch_media as media
import fetch_news
import generate_script
import lip_sync
import live_watchalong as live
import main as pipeline
import render_reel as render
import screen_text
import soundtrack
import starship_coverage as starship
import telegram_notify as telegram
import upload_reel as up
import upload_youtube as yt
from fetch_news import parse_feed, same_story
from generate_script import (Bulletin, Reel, allowed_numbers, build_bulletin, build_reel,
                             select_stories)

NOW = 1_800_000_000


def feed(*items, source="Reuters"):
    body = "".join(f"<item><title>{t} - {source}</title><link>{u}</link>"
                   f"<pubDate>{formatdate(NOW - age, usegmt=True)}</pubDate>"
                   f"<source url='x'>{source}</source></item>" for t, u, age in items)
    return f"<rss version='2.0'><channel>{body}</channel></rss>".encode()


class News(unittest.TestCase):
    def test_age_limit(self):
        found = parse_feed(feed(("Alpha one", "a", 43_200), ("Beta two", "b", 43_201),
                                ("Gamma three", "c", 60)), [], NOW)
        self.assertEqual({a["title"] for a in found}, {"Gamma three", "Alpha one"})

    def test_posted_story_never_repeats(self):
        posted = [{"url": "a", "title": "WhatsApp launches username feature in India"}]
        found = parse_feed(feed(("Other", "a", 5), ("WhatsApp username feature launches", "b", 5),
                                ("Apple recalls chargers", "c", 5)), posted, NOW)
        self.assertEqual([a["url"] for a in found], ["c"])

    def test_only_verified_news(self):
        found = parse_feed(feed(("New phone", "a", 5), source="Some Blog"), [], NOW)
        self.assertEqual(found, [])
        for title, topic, rumour in (
                ("Pixel 12 leaked in new renders", "tech", True), ("Toyota might build it", "cars", True),
                ("Apple reportedly delays it", "science", True), ("Bank data leaked", "cyber", False),
                ("Bug could expose servers", "cyber", False),
                ("Galaxy S27 price leaked", "mobile", False), ("Galaxy S27 price tipped", "mobile", True), ("Tesla launches new car", "cars", False)):
            with self.subTest(title):
                self.assertEqual(fetch_news.is_rumour(title, topic), rumour)

    def test_old_science_release_with_a_new_date(self):
        stamp = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(NOW - 3600))

        def found(hours):
            name = time.strftime("%y%m%d%H%M%S", time.gmtime(NOW - (hours + 5) * 3600))
            link = f"https://www.sciencedaily.com/releases/2026/12/{name}.htm"
            body = (f"<rss><channel><item><title>New chip works</title><link>{link}</link>"
                    f"<pubDate>{stamp}</pubDate></item></channel></rss>")
            return parse_feed(body.encode(), [], NOW, "science", "ScienceDaily")

        self.assertEqual((len(found(3)), len(found(100))), (1, 0))

    def test_history(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(fetch_news, "POSTED_FILE", Path(folder, "h.json")):
            fetch_news.record_posted([{"url": "https://www.x.com/a/?utm=1", "source": "Reuters",
                                       "title": "Tesla wins EU vote"}], "youtube", "V")
            again = feed(("Other words entirely", "https://x.com/a#top", 1), ("New thing", "https://x.com/b", 1))
            found = parse_feed(again, fetch_news.load_posted(), NOW)
            self.assertEqual([a["title"] for a in found], ["New thing"])
            self.assertEqual(fetch_news.recent_titles(), ["Tesla wins EU vote"])
            self.assertEqual(fetch_news.load_posted()[0]["normalized_title"].split(),
                             sorted({"tesla", "wins", "eu", "vote"} - fetch_news.STOP_WORDS))

    def test_histories_are_merged(self):
        one, two, three = ({"platform": "youtube", "media_id": m, "url": m, "posted_at": m} for m in "abc")
        self.assertEqual(fetch_news.merge_history([one, three], [one, two]), [one, two, three])

    def test_radar_needs_no_ai_for_ordinary_news(self):
        def article(title, hours=1, unconfirmed=False):
            return {"title": title, "url": f"https://x.com/{title}", "age_hours": hours,
                    "readable": True, "unconfirmed": unconfirmed}
        big = article("Apple unveils iPhone 19")
        news = [big, article("Apple unveils iPad", 5), article("Best iPhone cases"),
                article("Garden show launches"), article("Samsung launches Galaxy", 1, True)]
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(fetch_news, "RADAR_FILE", Path(folder, "r.json")):
            self.assertEqual(fetch_news.radar_candidates(news), [big])
            fetch_news.remember_judged([big])
            self.assertEqual(fetch_news.radar_candidates(news), [])

    def test_zoom_is_slow(self):
        zoom = [render._breath(n / render.FPS, 60, render.REEL_ZOOM) for n in range(60 * render.FPS)]
        self.assertLess(max(abs(a - b) for a, b in zip(zoom, zoom[1:])), 0.001)

    def test_different_stories(self):
        self.assertFalse(same_story("Google updates Maps", "Google fixes Chrome security bug"))


STORIES = [{"title": f"Story {i}", "url": f"u{i}", "source": f"S{i}", "category": "tech",
            "subject": "x", "broll": ["x"], "facts": "It has 500,000 users and costs $20 million"}
           for i in range(4)]


def story(number, length, **more):
    return {"id": number, "source_spoken": "റോയിട്ടേഴ്സ്",
            "tts_text": spoken(length, "റോയിട്ടേഴ്സിന്റെ വാർത്ത "), **more}


def spoken(length, start="വാർത്ത "):
    return (start + "അ " * length)[:length - 1] + "."


class Script(unittest.TestCase):
    def reel(self, **changes):
        data = dict(names=[], hook="വാർത്ത 5 ലക്ഷം", highlights=[story(0, 760)],
                    outro="ചാനൽ ഫോളോ ചെയ്യൂ", title="Tesla വാർത്ത", caption="ക്യാപ്ഷൻ?", hashtags="#tech tech #ai")
        return build_reel(Reel(**{**data, **changes}), STORIES)

    def bulletin(self, **changes):
        data = dict(names=[], intro=spoken(220, "വാർത്ത, ടെക് ന്യൂ ട്രെൻഡ് എംഎൽ "), outro=spoken(220)[:-1] + "?", title="Tesla വാർത്ത", description="വിവരണം",
                    tags=["tech"], stories=[story(i, 1080, headline="തലക്കെട്ട്", chapter="Tesla")
                                          for i in range(4)])
        return build_bulletin(Bulletin(**{**data, **changes}), STORIES)

    def test_valid(self):
        reel = self.reel()
        self.assertEqual([s["story"] for s in reel["sections"]], [None, 0, None])
        self.assertEqual(reel["hashtags"], "#tech #ai")
        self.assertEqual([s["story"] for s in self.bulletin()["sections"]], [None, 0, 1, 2, 3, None])

    def test_rejections(self):
        same, silent = [story(1, 380)] * 2, {**story(0, 760), "tts_text": spoken(760)}
        for bad in ({"highlights": same}, {"highlights": [silent]}, {"hook": "English only"}, {"hook": "ഈ WhatsApp വാർത്ത"},
                    {"hook": "വില 999"}, {"caption": "വില 999"}, {"hashtags": ""},
                    {"outro": spoken(900, "ഫോളോ ")}, {"outro": "ഫുൾ ബുള്ളറ്റിൻ കാണൂ, ഫോളോ ചെയ്യൂ"}, {"outro": "വീണ്ടും കാണാം"}, {"hook": "ഹലോ കൂട്ടുകാരേ"}):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.reel(**bad)
        for bad in ({"stories": []}, {"title": "Tesla വില 999"}, {"intro": "Hello"}, {"title": "Tesla വാ" + "ാ" * 60},
                    {"title": "Tesla only"}, {"intro": spoken(220, "നമസ്കാരം, ")}, {"intro": spoken(220)}, {"outro": spoken(220)},
                    {"intro": spoken(220, "കഴിഞ്ഞ 12 മണിക്കൂറിനകം വന്ന വാർത്ത, ടെക് ന്യൂ ട്രെൻഡ് എംഎൽ ")}):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.bulletin(**bad)
        self.assertEqual(render.banner_label("bulletin"), "TECH BULLETIN")
        self.assertEqual(render.banner_label("reel"), "TECH UPDATE")
        self.assertEqual(render.banner_label("bulletin", breaking=True), "BREAKING NEWS")
        self.assertEqual(render.banner_label("reel", breaking=True), "BREAKING NEWS")

    def test_bulletin_is_only_named_when_it_is_there(self):
        now = datetime(2026, 12, 17, 3, tzinfo=timezone.utc)

        def online(count, hours, platform="youtube", privacy="public"):
            posted = (now - timedelta(hours=hours)).isoformat()
            items = [{"platform": platform, "media_id": "V", "posted_at": posted}] * count
            with mock.patch.object(generate_script, "load_posted", return_value=items), \
                    mock.patch.dict("os.environ", YOUTUBE_PRIVACY=privacy):
                return generate_script.bulletin_online(now)

        self.assertTrue(online(4, 2))
        for case in ((4, 25), (1, 2), (0, 0), (4, 2, "youtube_short"), (4, 2, "youtube", "private")):
            self.assertFalse(online(*case), case)
        draft = Reel(names=[], hook="വാർത്ത", highlights=[story(0, 760)], outro="ഫുൾ ബുള്ളറ്റിൻ ചാനലിലുണ്ട്",
                     title="Tesla വാർത്ത", caption="ക്യാപ്ഷൻ?", hashtags="#tech")
        build_reel(draft, STORIES, True)
        with self.assertRaisesRegex(ValueError, "never mention"):
            build_reel(draft, STORIES)
        draft.outro = "ഫോളോ ചെയ്യൂ"
        with self.assertRaisesRegex(ValueError, "full daily bulletin"):
            build_reel(draft, STORIES, True)

    def test_length_of_time_needs_the_facts(self):
        facts = "It has two memory tiers and a 7,000mAh battery. It ships in 3 weeks, after two long years."
        for good in ("3 ആഴ്ചയ്ക്കുള്ളിൽ വരും", "മൂന്ന് ആഴ്ച കഴിഞ്ഞ്", "രണ്ട് വർഷത്തിന് ശേഷം", "ഒരു ദിവസം നോക്കാം"):
            generate_script._check_spoken(good, facts, "x")
        for bad in ("കറന്റ് പോയാലും രണ്ട് ദിവസം ഫോൺ ചാർജ് തീരില്ല", "2 ദിവസം ചാർജ് നിൽക്കും", "മൂന്ന് മണിക്കൂർ മതി"):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "length of time"):
                generate_script._check_spoken(bad, facts, "x")

    def test_numbers(self):
        numbers = allowed_numbers("500,000 cards, $20 million and three cars, 1.5 billion")
        for good in ("500000", "5", "2", "3", "150", "20"):  # 5 lakh, 2 crore, three, 150 crore
            self.assertIn(good, numbers)
        self.assertNotIn("7", numbers)

    def test_amounts(self):
        facts = "21.5 billion transactions, 1.6 million shops, .34% of 500,000 cards, 41,500 fires"
        for good in ("2150 കോടി ഇടപാട്", "16 ലക്ഷം കടകൾ", "0.34 ശതമാനം", "5 ലക്ഷം കാർഡ്", "41,500 തീ",
                     "ലക്ഷക്കണക്കിന് ആളുകൾ", "കോടിക്കണക്കിന് ആളുകൾ", "കോടികളുടെ സാമ്പത്തിക നേട്ടം", "ആദ്യ ലക്ഷ്യം"):
            with self.subTest(good):
                generate_script._check_spoken(good, facts, "x")
        # Compound Malayalam number words (>= 20) auto-normalize to digits and validate against facts.
        space_facts = "33 Raptor engines, $250 million settlement, 513 units"
        for normalized, expected_digit in (("മുപ്പത്തിമൂന്ന് റാപ്റ്റർ എൻജിനുകൾ", "33"),
                                           ("ഇരുപത്തഞ്ച് കോടി ഡോളർ", "25"),
                                           ("അഞ്ഞൂറ്റിപ്പതിമൂന്ന് യൂണിറ്റ്", "513")):
            with self.subTest(normalized):
                self.assertIn(expected_digit, generate_script._check_spoken(normalized, space_facts, "x"))
        for bad in ("ഇരുനൂറ്റി പതിനഞ്ച് കോടി ഇടപാട്", "215 കോടി", "5 കോടി കാർഡ്", "അഞ്ച് ലക്ഷം കാർഡ്",
                    "പൂജ്യം പോയിന്റ് മൂന്നേ നാല് ശതമാനം", "നാല്പത്തൊന്നായിരത്തി അഞ്ഞൂറ് തീ"):
            with self.subTest(bad), self.assertRaises(ValueError):
                generate_script._check_spoken(bad, facts, "x")

    def test_screen_and_voice(self):
        facts = ("Motorola 19 and Motorola Signature 27, Zeekr 9X with L4, iPhone 17 Pro Max, 120Hz, 100W, "
                 "7000 mAh, 5G, 0-100 km/h, Snapdragon 8, 6.78-inch, 5141mm, 2.5K")
        names = [generate_script.Name(screen="Zeekr 9X", spoken="സിക്കർ നയൻ എക്സ്"),
                 generate_script.Name(screen="iPhone 17 Pro Max", spoken="ഐഫോൺ സെവൻറ്റീൻ പ്രോ മാക്സ്"),
                 generate_script.Name(screen="Motorola Signature 27", spoken="മോട്ടറോള സിഗ്നേച്ചർ ട്വന്റി സെവൻ"),
                 generate_script.Name(screen="Nokia", spoken="ഫോൺ")]  # not in the facts
        for written, shown, said in (
                ("മോട്ടോറോള നയൻറ്റീൻ വന്നു.", "Motorola 19 വന്നു.", "നയൻറ്റീൻ"),
                ("സിക്കർ നയൻ എക്സിന്റെ ലെവൽ ഫോർ.", "Zeekr 9X-ന്റെ L4.", "നയൻ എക്സിന്റെ ലെവൽ ഫോർ"),
                ("ഐഫോൺ സെവൻറ്റീൻ പ്രോ മാക്സിൽ 120 ഹെർട്സ്.", "iPhone 17 Pro Max-ൽ 120Hz.", "വൺ ട്വന്റി ഹെർട്സ്"),
                ("മോട്ടറോള സിഗ്നേച്ചർ ട്വന്റി സെവനും ഫോൺ.", "Motorola Signature 27-ഉം ഫോൺ.", "ട്വന്റി സെവനും"),
                ("100 വാട്ട്, 7000 എംഎഎച്ച്, ഫൈവ് ജി.", "100W, 7000mAh, 5G.", "ഹൺഡ്രഡ് വാട്ട്, സെവൻ തൗസൻഡ്"),
                ("0 ടു 100 കിലോമീറ്റർ പെർ അവർ.", "0–100 km/h.", "സീറോ ടു ഹൺഡ്രഡ്"),
                ("സിക്സ് പോയിന്റ് സെവൻ എയ്റ്റ് ഇഞ്ച്.", "6.78 ഇഞ്ച്.", "സിക്സ് പോയിന്റ് സെവൻ എയ്റ്റ്"),
                ("ഏഴായിരം എംഎഎച്ച് ബാറ്ററി.", "7000mAh ബാറ്ററി.", "സെവൻ തൗസൻഡ് എംഎഎച്ച്"),
                ("5141 മില്ലീമീറ്റർ, 2.5കെ ഡിസ്പ്ലേ.", "5141mm, 2.5K ഡിസ്പ്ലേ.", "ഫൈവ് തൗസൻഡ് വൺ ഫോർട്ടി വൺ മില്ലീമീറ്റർ"),
                ("ടു-സ്റ്റെപ്പ് വെരിഫിക്കേഷൻ, പ്ലസ് വൺ.", "ടു-സ്റ്റെപ്പ് വെരിഫിക്കേഷൻ, പ്ലസ് വൺ.", "ടു-സ്റ്റെപ്പ്")):
            with self.subTest(written):
                section = generate_script._section(0, written, facts, "x", names)
                self.assertEqual(section["display_text"], shown)
                self.assertIn(said, section["tts_text"])
                self.assertNotRegex(section["tts_text"], "[A-Za-z]")

    def test_captions_wait_for_the_voice(self):
        said = screen_text.spoken_pieces(["iPhone 17", "ഡിസ്പ്ലേ നല്ലതാണ്."], "ഐഫോൺ സെവൻറ്റീൻ ഡിസ്പ്ലേ നല്ലതാണ്.")
        self.assertEqual(said, ["ഐഫോൺ സെവൻറ്റീൻ", "ഡിസ്പ്ലേ നല്ലതാണ്."])

    def test_source_with_an_article(self):
        generate_script._check_source("ദ രജിസ്റ്ററിന്റെ റിപ്പോർട്ട്", "ദ രജിസ്റ്റർ", "x")
        with self.assertRaises(ValueError):
            generate_script._check_source("ദ വാർത്ത", "ദ രജിസ്റ്റർ", "x")

    def test_leak_must_be_called_a_leak(self):
        leak = [{**STORIES[0], "unconfirmed": True}]
        draft = Reel(names=[], hook="വാർത്ത", highlights=[story(0, 760)], outro="ഫോളോ ചെയ്യൂ", title="Pixel വാർത്ത",
                     caption="ക്യാപ്ഷൻ?", hashtags="#tech")
        with self.assertRaisesRegex(ValueError, "leak"):
            build_reel(draft, leak)
        draft.highlights[0].tts_text = "സ്ഥിരീകരിച്ചിട്ടില്ല " + draft.highlights[0].tts_text
        build_reel(draft, leak)

    def test_numbers_are_spoken_in_english(self):
        facts = ("The Signature 27, iPhone 17 Pro Max, Galaxy S26 Ultra, Zeekr 9X, L4, 5G, Nothing Phone 3a, "
                 "Snapdragon 8 Elite, 120Hz, 100W, 200MP, 16GB RAM, 1TB, 7,000mAh, 6.78 inches, 0 to 100 km/h, "
                 "June 15, 2026, 699 dollars, 4 cameras, two days")
        for written, spoken in {
                "സിക്കർ ഒമ്പത് എക്സ്": "സിക്കർ നയൻ എക്സ്", "എൽ4 കാർ": "ലെവൽ ഫോർ കാർ",
                "ഐഫോൺ പതിനേഴ് പ്രോ മാക്സ്": "ഐഫോൺ സെവൻറ്റീൻ പ്രോ മാക്സ്",
                "ഗാലക്സി എസ്26 അൾട്രാ": "ഗാലക്സി എസ് ട്വന്റി സിക്സ് അൾട്രാ", "5 ജി": "ഫൈവ് ജി",
                "സിഗ്നേച്ചർ ഇരുപത്തിയേഴ് എത്തി": "സിഗ്നേച്ചർ ട്വന്റി സെവൻ എത്തി",
                "സിഗ്നേച്ചർ 27 എത്തി": "സിഗ്നേച്ചർ ട്വന്റി സെവൻ എത്തി", "ഫോൺ 3 എ": "ഫോൺ ത്രീ എ",
                "നൂറ്റിയിരുപത് ഹെർട്സ്": "വൺ ട്വന്റി ഹെർട്സ്", "120 ഹെർട്സ്": "വൺ ട്വന്റി ഹെർട്സ്",
                "100 വാട്ട്": "ഹൺഡ്രഡ് വാട്ട്", "200 മെഗാപിക്സലിന്റെ": "ടു ഹൺഡ്രഡ് മെഗാപിക്സലിന്റെ",
                "16 ജിബി റാം, 1 ടിബി": "സിക്സ്റ്റീൻ ജിബി റാം, വൺ ടിബി",
                "7,000 എംഎഎച്ച്": "സെവൻ തൗസൻഡ് എംഎഎച്ച്",
                "6.78 ഇഞ്ച്": "സിക്സ് പോയിന്റ് സെവൻ എയ്റ്റ് ഇഞ്ച്",
                "0 മുതൽ 100 കിലോമീറ്റർ": "സീറോ ടു ഹൺഡ്രഡ് കിലോമീറ്റർ പെർ അവർ",
                "ജൂൺ 15-ന് 2026-ൽ 699 ഡോളർ": "ജൂൺ 15-ന് 2026-ൽ 699 ഡോളർ",
                "ഇന്ന് നാല് വാർത്തകൾ, രണ്ട് ദിവസം, 4 ക്യാമറ": "ഇന്ന് നാല് വാർത്തകൾ, രണ്ട് ദിവസം, 4 ക്യാമറ"}.items():
            result = generate_script._check_spoken(written, facts, "text")
            self.assertEqual(result, spoken + ".")
            self.assertEqual(generate_script._check_spoken(result, facts, "text"), result)
        for wrong in ("144 ഹെർട്സ്", "വൺ ഫോർട്ടി ഫോർ ഹെർട്സ്", "Zeekr വന്നു"):  # not in the facts, or not Malayalam
            with self.assertRaises(ValueError):
                generate_script._check_spoken(wrong, facts, "text")
        headline = "Zeekr 9X, iPhone 17: L4 ടെസ്റ്റ്, 120Hz"
        self.assertEqual(generate_script._check_spoken(headline, facts, "headline", True), headline + ".")

    def writer(self, *answers):
        """A writer whose answers are given, and the list of (schema, prompt) it was asked."""
        writer, asked, left = generate_script.Writer.__new__(generate_script.Writer), [], iter(answers)

        def reply(prompt, schema, **_):
            asked.append((schema.__name__, prompt))
            answer = next(left)
            return answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)

        writer.reply = reply
        return writer, asked

    def draft(self, **more):
        return Reel(**{**dict(names=[], hook="വാർത്ത", highlights=[story(0, 760)], outro="ഫോളോ ചെയ്യൂ",
                              title="Tesla വാർത്ത", caption="ക്യാപ്ഷൻ?", hashtags="#tech"), **more}).model_dump_json()

    def test_only_the_wrong_part_is_written_again(self):
        wrong = {"claims": [{"claim": "It is approved", "facts_say": "a vote, not an approval", "wrong": True}]}
        fix = {"changes": [{"part": "hook", "text": "പുതിയ തുടക്കം"}], "names": []}
        writer, asked = self.writer(self.draft(), wrong, fix, '```json\n{"claims": []}\n```')
        with contextlib.redirect_stdout(io.StringIO()):
            script = writer.ask_checked("write", [], Reel, lambda d: build_reel(d, STORIES))
        self.assertEqual([name for name, _ in asked], ["Reel", "Review", "Changes", "Review"])
        self.assertIn("not an approval", asked[2][1])
        self.assertEqual(script["sections"][0]["tts_text"], "പുതിയ തുടക്കം.")
        self.assertTrue(script["sections"][1]["tts_text"].startswith("റോയിട്ടേഴ്സിന്റെ"))

    def test_length_is_corrected_in_one_part(self):
        short, good = self.draft(highlights=[story(0, 400)]), story(0, 760)["tts_text"]
        writer, asked = self.writer(short, {"changes": [{"part": "Highlight 0", "text": good}], "names": []})
        with contextlib.redirect_stdout(io.StringIO()):
            writer.ask("write", [], Reel, lambda d: build_reel(d, STORIES))
        self.assertEqual([name for name, _ in asked], ["Reel", "Changes"])
        self.assertIn('"highlight 0" (', asked[1][1])
        self.assertIn('Change ONLY "highlight 0"', asked[1][1])

    def test_bulletin_length_patches_only_out_of_range_story(self):
        stories = [story(i, 1080 if i != 2 else 300, headline="തലക്കെട്ട്", chapter="Tesla") for i in range(4)]
        draft = Bulletin(names=[], intro=spoken(220, "വാർത്ത, ടെക് ന്യൂ ട്രെൻഡ് എംഎൽ "),
                         outro=spoken(220)[:-1] + "?", title="Tesla വാർത്ത", description="വിവരണം",
                         tags=["tech"], stories=stories).model_dump_json()
        fixed = story(2, 1080)["tts_text"]
        writer, asked = self.writer(draft, {"changes": [{"part": "story 2", "text": fixed}], "names": []})
        with contextlib.redirect_stdout(io.StringIO()):
            script = writer.ask("write", [], Bulletin, lambda d: build_bulletin(d, STORIES))
        self.assertEqual([name for name, _ in asked], ["Bulletin", "Changes"])
        self.assertIn('Change ONLY "story 2"', asked[1][1])
        self.assertEqual(len(script["sections"][3]["tts_text"]), len(fixed))

    def test_useless_corrections_end_in_a_new_script(self):
        useless = {"changes": [{"part": "nothing", "text": "x"}], "names": []}
        writer, asked = self.writer(self.draft(hook="ഹലോ"), useless, "no json", useless, self.draft())
        with contextlib.redirect_stdout(io.StringIO()):
            writer.ask("write", [], Reel, lambda d: build_reel(d, STORIES))
        self.assertEqual([name for name, _ in asked], ["Reel", "Changes", "Changes", "Changes", "Reel"])
        self.assertIn("no greeting", asked[4][1])
        # A wrong choice of stories cannot be corrected in a part.
        writer, asked = self.writer(self.draft(highlights=[story(9, 760)]), self.draft())
        with contextlib.redirect_stdout(io.StringIO()):
            writer.ask("write", [], Reel, lambda d: build_reel(d, STORIES))
        self.assertEqual([name for name, _ in asked], ["Reel", "Reel"])

    def test_bulletin_parts_have_the_names_of_the_checks(self):
        draft = Bulletin(names=[], intro="a", outro="b", title="c", description="d", tags=[],
                         stories=[story(i, 100, headline="h", chapter="c") for i in range(3)])
        answer = generate_script.Changes(changes=[{"part": "headline 2", "text": "new"}],
                                         names=[{"screen": "BYD", "spoken": "ബി വൈ ഡി"}])
        result = generate_script.changed(draft, answer)
        self.assertEqual([s.headline for s in result.stories], ["h", "h", "new"])
        self.assertEqual((draft.stories[2].headline, result.names[0].screen), ("h", "BYD"))

    def test_short_leaves_a_story_that_fails_the_fact_check_twice(self):
        wrong = '{"claims": [{"claim": "It is approved", "facts_say": "only a vote", "wrong": true}]}'

        def run(ids, reviews, count=2):
            replies, drafts, prompts = iter(reviews), iter(ids), []
            writer = generate_script.Writer.__new__(generate_script.Writer)

            def reply(prompt, schema, **_):
                if schema is generate_script.Review:
                    return next(replies)
                prompts.append(prompt)
                if schema is generate_script.Changes:
                    next(drafts)
                    hook = f"വാർത്ത {'അ' * len(prompts)}"
                    return json.dumps({"changes": [{"part": "hook", "text": hook}], "names": []})
                return Reel(names=[], hook="വാർത്ത", highlights=[story(next(drafts), 760)], outro="ഫോളോ ചെയ്യൂ",
                            title="Tesla വാർത്ത", caption="ക്യാപ്ഷൻ?", hashtags="#tech").model_dump_json()

            writer.reply = reply
            data = [{"id": i, "title": f"Story {i}"} for i in range(count)]
            with mock.patch.object(generate_script, "bulletin_online", return_value=False), \
                    contextlib.redirect_stdout(io.StringIO()):
                script = generate_script._write_reel(writer, data, STORIES)
            return script["sections"][1]["story"], prompts

        good = '{"claims": []}'
        told, prompts = run([0, 0, 1], [wrong, wrong, good])
        self.assertEqual(told, 1)
        self.assertIn("Story 0", prompts[1])
        self.assertNotIn("Story 0", prompts[2])
        self.assertNotIn("REJECTED", prompts[2])  # the new story starts afresh
        # The story that was left out is not accepted again.
        self.assertEqual(run([0, 0, 0, 1], [wrong, wrong, good])[0], 1)
        # The last story keeps all its tries, and nothing wrong ever gets through.
        self.assertEqual(run([0, 0, 0], [wrong, wrong, good], 1)[0], 0)
        with self.assertRaises(generate_script.PipelineError):
            run([0] * 8, [wrong] * 8, 1)

    def test_breaking_tells_one_story(self):
        # Realistic Malayalam word length (~9 chars/word -> ~210 words, ~1,950 chars, ~1:55 min).
        body = " ".join(["സാങ്കേതികവാർത്ത"] * 38) + "."
        parts = [story(i, 560, headline="തലക്കെട്ട്", chapter="Tesla") for i in range(3)]
        parts[0]["tts_text"] = "റോയിട്ടേഴ്സ് " + body
        parts[1]["tts_text"] = body
        parts[2]["tts_text"] = body  # only the first part must name the source
        intro = " ".join(["പ്രധാനവാർത്ത"] * 15) + "."
        outro = " ".join(["സബ്സ്ക്രൈബ്"] * 14) + "?"
        draft = Bulletin(names=[], intro=intro, outro=outro, title="Tesla വാർത്ത", description="വിവരണം",
                         tags=["tech"], stories=parts)
        built = generate_script.build_breaking(draft, STORIES[0])
        self.assertEqual([s["story"] for s in built["sections"]], [None, 0, 0, 0, None])
        # Oversized breaking script (> 280 words / > 2 minutes) is rejected.
        wordy_parts = [story(i, 560, headline="തലക്കെട്ട്", chapter="Tesla") for i in range(3)]
        wordy_parts[0]["tts_text"] = "റോയിട്ടേഴ്സ് " + " ".join(["വാർത്ത"] * 100)
        wordy_parts[1]["tts_text"] = " ".join(["വാർത്ത"] * 100)
        wordy_parts[2]["tts_text"] = " ".join(["വാർത്ത"] * 100)
        wordy = Bulletin(names=[], intro=intro, outro=outro, title="Tesla വാർത്ത",
                         description="വിവരണം", tags=["tech"], stories=wordy_parts)
        with self.assertRaises(ValueError):
            generate_script.build_breaking(wordy, STORIES[0])

    def test_next_model_when_one_is_used_up(self):
        def client(api_key, **_):
            def answer(model, **_):
                asked.append(model)
                if api_key == "refused" or len(asked) == 1:
                    raise generate_script.errors.ClientError(403 if api_key == "refused" else 429,
                                                             {"error": {"message": "PerDay"}})
                return SimpleNamespace(text="OK")
            return SimpleNamespace(models=SimpleNamespace(generate_content=answer))

        for key in ("good", "refused"):
            asked = []
            with self.subTest(key), mock.patch.object(generate_script.genai, "Client", client), \
                    mock.patch.dict("os.environ", GEMINI_API_KEY=key), contextlib.redirect_stdout(io.StringIO()):
                writer = generate_script.Writer()
                if key == "good":
                    self.assertEqual(writer.reply("x", Reel), "OK")
                    self.assertNotIn(asked[0], writer.models)
                else:
                    self.assertRaises(generate_script.PipelineError, writer.reply, "x", Reel)
                    self.assertEqual(len(asked), 1)

    def test_gemma_does_the_small_jobs(self):
        asked = []

        def client(**_):
            return SimpleNamespace(models=SimpleNamespace(
                generate_content=lambda model, **_: asked.append(model) or SimpleNamespace(text="OK")))

        with mock.patch.object(generate_script.genai, "Client", client), \
                mock.patch.dict("os.environ", GEMINI_API_KEY="k", GEMINI_MODEL=""), \
                contextlib.redirect_stdout(io.StringIO()):
            writer = generate_script.Writer()
            writer.reply("x", Reel)
            writer.reply("x", generate_script.Changes, small=True)
            writer.reply("x", generate_script.Choice)
            self.assertNotIn(generate_script.GEMMA, generate_script.Writer(live=True).models)
        self.assertEqual(asked[:2], [generate_script.DEFAULT_MODEL, generate_script.GEMMA])
        self.assertIn("lite", asked[2])
        # When Gemma is busy during a small repair, Changes falls back to lite before spending Flash quota.
        repair_asked = []

        def busy_gemma(model, **_):
            repair_asked.append(model)
            if model == generate_script.GEMMA:
                raise generate_script.errors.ServerError(503, {"error": {"message": "busy"}})
            return SimpleNamespace(text="OK")

        with mock.patch.object(generate_script.genai, "Client",
                               return_value=SimpleNamespace(models=SimpleNamespace(generate_content=busy_gemma))), \
                mock.patch.dict("os.environ", GEMINI_API_KEY="k", GEMINI_MODEL=""), \
                contextlib.redirect_stdout(io.StringIO()):
            generate_script.Writer().reply("x", generate_script.Changes, small=True)
        self.assertEqual(repair_asked[0], generate_script.GEMMA)
        self.assertIn("lite", repair_asked[1])

    def test_a_script_waits_for_a_good_model(self):
        asked = []

        def answer(model, **_):
            asked.append(model)
            if "lite" in model or len(asked) > 8:
                return SimpleNamespace(text="OK")
            raise generate_script.errors.ServerError(503, {"error": {"message": "busy"}})

        client = SimpleNamespace(models=SimpleNamespace(generate_content=answer))
        with mock.patch.object(generate_script.genai, "Client", return_value=client), \
                mock.patch.object(generate_script.time, "sleep"), \
                mock.patch.dict("os.environ", GEMINI_API_KEY="k", GEMINI_MODEL=""), \
                contextlib.redirect_stdout(io.StringIO()):
            generate_script.Writer().reply("x", Reel)
            self.assertFalse([m for m in asked if "lite" in m])
            asked.clear()
            generate_script.Writer().reply("x", generate_script.Choice)  # a list of headlines does not wait
        self.assertIn("lite", asked[-1])

    def test_a_long_script_loses_a_sentence_without_a_model(self):
        source = "റോയിട്ടേഴ്സ് പറയുന്നു പുതിയ ഫോൺ വന്നു."
        plain, leaning = "ക്യാമറ " + "അ" * 190 + ".", "ഇതിന്റെ " + "വ" * 150 + "."
        text = " ".join([source, "ബാറ്ററി " + "ക" * 300 + ".", plain, "സ്ക്രീൻ " + "മ" * 300 + ".", leaning, "ചിരിക്കാം."])
        item = {"id": 0, "source_spoken": "റോയിട്ടേഴ്സ്", "tts_text": text}
        draft = Reel.model_validate_json(self.draft(highlights=[item]))
        with contextlib.redirect_stdout(io.StringIO()):
            generate_script.shorten(draft, (780, 900))
        kept = draft.highlights[0].tts_text
        self.assertNotIn(plain, kept)
        for part in (source, "സ്ക്രീൻ", leaning, "ചിരിക്കാം."):
            self.assertIn(part, kept)
        before = draft.model_dump_json()
        generate_script.shorten(draft, (780, 900))
        self.assertEqual(draft.model_dump_json(), before)

    def test_outside_model_writes_but_never_checks(self):
        def busy(**_):
            raise generate_script.errors.ServerError(503, {"error": {"message": "busy"}})

        client = SimpleNamespace(models=SimpleNamespace(generate_content=busy))
        good = SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {"content": 'x {"a": 1} y'}}]})
        refused = SimpleNamespace(status_code=402)
        self.assertTrue(generate_script.OPENROUTER_MODEL.endswith(":free"))
        with mock.patch.object(generate_script.genai, "Client", return_value=client), \
                mock.patch.object(generate_script.time, "sleep"), \
                mock.patch.object(generate_script.requests, "post", return_value=good) as post, \
                mock.patch.dict("os.environ", GEMINI_API_KEY="k", OPENROUTER_API_KEY="o", GROQ_API_KEY=""), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(generate_script.Writer().reply("x", Reel), '{"a": 1}')
            post.reset_mock()
            self.assertRaises(generate_script.PipelineError, generate_script.Writer().reply, "x",
                              generate_script.Review, careful=True)
            post.assert_not_called()
            post.return_value = refused
            self.assertRaises(generate_script.PipelineError, generate_script.Writer().reply, "x", Reel)
            post.assert_called_once()
        # Groq free tier works standalone and as a backup when OpenRouter is busy.
        with mock.patch.object(generate_script.genai, "Client", return_value=client), \
                mock.patch.object(generate_script.time, "sleep"), \
                mock.patch.object(generate_script.requests, "post", side_effect=[refused, good]) as post, \
                mock.patch.dict("os.environ", GEMINI_API_KEY="k", OPENROUTER_API_KEY="o", GROQ_API_KEY="g"), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(generate_script.Writer().reply("x", generate_script.Choice), '{"a": 1}')
            self.assertEqual([call.args[0] for call in post.call_args_list],
                             [generate_script.OPENROUTER_URL, generate_script.GROQ_URL])

    def test_careful_review_falls_back_to_lite_when_flash_and_gemma_are_down(self):
        asked = []

        def answer(model, **_):
            asked.append(model)
            if "lite" in model:
                return SimpleNamespace(text='{"claims": []}')
            raise generate_script.errors.ServerError(503, {"error": {"message": "busy"}})

        client = SimpleNamespace(models=SimpleNamespace(generate_content=answer))
        with mock.patch.object(generate_script.genai, "Client", return_value=client), \
                mock.patch.object(generate_script.time, "sleep"), \
                mock.patch.dict("os.environ", GEMINI_API_KEY="k", GEMINI_MODEL="", OPENROUTER_API_KEY="", GROQ_API_KEY=""), \
                contextlib.redirect_stdout(io.StringIO()):
            reply = generate_script.Writer().reply("x", generate_script.Review, rounds=4, careful=True)
        self.assertEqual(reply, '{"claims": []}')
        # Full Flash/Gemma models were tried first across initial rounds before falling back to lite.
        self.assertNotIn("lite", asked[0])
        self.assertIn("lite", asked[-1])

    def test_every_topic_is_covered(self):
        picks = [{"category": c, "facts": "x" * n, "n": i} for i, (c, n) in enumerate(
            [("cars", 900)] * 4 + [("tech", 900), ("cyber", 9), ("cyber", 900), ("science", 900)])]
        self.assertEqual([p["n"] for p in select_stories(picks)], [0, 4, 6, 7])
        self.assertEqual([p["n"] for p in select_stories(picks[:5])], [0, 1, 4])


class FakeMeta(BaseHTTPRequestHandler):
    statuses, publish_code, log = [], 200, []

    def log_message(self, *args):
        pass

    def _handle(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.split("?")[0]
        self.log.append((self.command, path, dict(self.headers), body))
        code, answer = 200, {}
        if path == "/up/C1":
            answer = {"success": True}
        elif path == "/g/U1/media":
            answer = {"id": "C1"}
        elif path == "/g/C1":
            answer = {"status_code": self.statuses.pop(0)}
        elif path == "/g/U1/media_publish":
            code = self.publish_code
            answer = {"id": "M1"} if code == 200 else {"error": {"message": "Oops", "code": 2}}
        elif path == "/g/M1":
            answer = {"permalink": "https://example.test/reel/1"}
        data = json.dumps(answer).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _handle


class Upload(unittest.TestCase):
    script = {"stories": [{"url": "n", "title": "t", "source": "Src"}, {"url": "m", "title": "x",
                                                                        "source": "Unused"}],
              "ig_script": {"sections": [{"story": None}, {"story": 0}], "caption": "ക്യാപ്ഷൻ",
                       "hashtags": "#ടെക്", "credits": ["Clip by A, CC BY"]}}

    def run_upload(self, statuses, publish_code=200, dry_run=False):
        FakeMeta.statuses, FakeMeta.publish_code, FakeMeta.log = statuses, publish_code, []
        server = HTTPServer(("127.0.0.1", 0), FakeMeta)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        out = io.StringIO()
        try:
            with mock.patch.multiple(up, GRAPH_URL=base + "/g", UPLOAD_URL=base + "/up",
                                     STATUS_WAIT=0, REEL_FILE=self.reel), \
                    mock.patch.object(fetch_news, "POSTED_FILE", self.posted), \
                    mock.patch.dict("os.environ", COMPOSIO_API_KEY="", IG_USER_ID="U1",
                                    IG_ACCESS_TOKEN="TOKEN"), \
                    contextlib.redirect_stdout(out):
                up.upload_reel(self.script, dry_run)
        finally:
            server.shutdown()
            server.server_close()
        return out.getvalue()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.reel, self.posted = Path(folder.name, "r.mp4"), Path(folder.name, "posted.json")
        self.reel.write_bytes(b"video-bytes")

    def posted_ids(self):
        return [p["media_id"] for p in json.loads(self.posted.read_text(encoding="utf-8"))]

    def test_success(self):
        self.assertIn("https://example.test/reel/1", self.run_upload(["IN_PROGRESS", "FINISHED"]))
        create, send = FakeMeta.log[0], FakeMeta.log[1]
        sent = json.loads(create[3])
        self.assertEqual((sent["media_type"], sent["upload_type"], sent["caption"]),
                         ("REELS", "resumable", "ക്യാപ്ഷൻ\n\nSources: Src\n\nVideo: Clip by A, CC BY\n\n#ടെക്"))
        self.assertEqual(send[3], b"video-bytes")
        self.assertEqual((send[2]["Authorization"], send[2]["offset"], send[2]["file_size"]),
                         ("OAuth TOKEN", "0", "11"))
        self.assertEqual(self.posted_ids(), ["M1"])
        with self.assertRaisesRegex(up.PipelineError, "already posted"):
            self.run_upload([])

    def test_one_reel_a_day(self):
        items = [{"platform": name, "media_id": "1", "posted_at": when} for name, when in (
            ("instagram", "2026-12-16T18:00:00+00:00"),  # 11:30 PM in India
            ("instagram", "2026-12-16T19:00:00+00:00"),  # half past midnight
            ("youtube", "2026-12-16T20:00:00+00:00"))]
        with mock.patch.object(up, "load_posted", return_value=items):
            self.assertEqual(up.reels_today(datetime(2026, 12, 17, 6, tzinfo=timezone.utc)), 1)
        with mock.patch.object(up, "reels_today", return_value=1), \
                self.assertRaisesRegex(up.PipelineError, "already got 1"):
            self.run_upload([])
        self.assertEqual(FakeMeta.log, [])

    def test_rejected_video_is_not_published_or_recorded(self):
        with self.assertRaisesRegex(up.PipelineError, "rejected"):
            self.run_upload(["ERROR"])
        self.assertFalse(any("media_publish" in call[1] for call in FakeMeta.log))
        self.assertEqual(self.posted_ids(), [])

    def test_publish_error_but_live_is_recorded(self):
        self.run_upload(["FINISHED", "PUBLISHED"], publish_code=500)
        self.assertEqual(self.posted_ids(), [""])

    def test_publish_error_not_live(self):
        with self.assertRaisesRegex(up.PipelineError, "Oops"):
            self.run_upload(["FINISHED", "FINISHED"], publish_code=500)
        self.assertEqual(self.posted_ids(), [])

    def test_dry_run_calls_nothing(self):
        self.assertIn("DRY RUN", self.run_upload([], dry_run=True))
        self.assertEqual(FakeMeta.log, [])


class ThroughComposio(unittest.TestCase):
    """The same upload, with Composio passing the requests on."""

    def answer(self, method, url, **options):
        self.assertEqual(options["headers"], {"x-api-key": "KEY"})
        path = url.removeprefix(up.COMPOSIO_URL + "/")
        if path == "connected_accounts":
            return self.reply({"items": [{"id": "ca_other", "user_id": "x"}, {"id": "ca_ours"}]})
        self.assertEqual(path, "tools/execute/proxy")
        sent = options["json"]
        account, target = sent["connected_account_id"], sent["endpoint"].removeprefix(up.INSTAGRAM_URL)
        self.log.append((account, sent["method"], target, sent.get("body")))
        if target == "/me":
            name = "kmscart" if account == "ca_other" else self.name
            return self.reply({"status": 200, "data": {"user_id": "17", "username": name}})
        data = {"/17/media": {"id": "C1"}, "/C1": {"status_code": "FINISHED"},
                "/M1": {"permalink": "https://example.test/reel/1"}}.get(target)
        if target == "/17/media_publish":
            if self.refuse:
                return self.reply({"status": 400, "data": {"error": {"message": "Oops", "code": 2}}})
            data = {"id": "M1"}
        return self.reply({"status": 200, "data": data})

    @staticmethod
    def reply(data):
        return mock.Mock(ok=True, status_code=200, json=lambda: data)

    def run_upload(self, name="technewtrendml", refuse=False):
        self.name, self.refuse, self.log = name, refuse, []
        copies = []

        @contextlib.contextmanager
        def copy(video):
            copies.append("there")
            yield "https://example.test/reel.mp4"
            copies.append("gone")

        with tempfile.TemporaryDirectory() as folder:
            reel, posted = Path(folder, "r.mp4"), Path(folder, "posted.json")
            reel.write_bytes(b"video")
            try:
                with mock.patch.multiple(up, REEL_FILE=reel, STATUS_WAIT=0, public_copy=copy), \
                        mock.patch.object(fetch_news, "POSTED_FILE", posted), \
                        mock.patch.object(up.requests, "request", side_effect=self.answer), \
                        mock.patch.dict("os.environ", COMPOSIO_API_KEY="KEY"), \
                        contextlib.redirect_stdout(io.StringIO()):
                    link = up.upload_reel(Upload.script, False)
            finally:
                self.recorded = [p["media_id"] for p in json.loads(posted.read_text("utf-8"))] \
                    if posted.exists() else []
        self.assertEqual(copies, ["there", "gone"])
        return link

    def test_posts_only_to_our_account(self):
        self.assertEqual(self.run_upload(), "https://example.test/reel/1")
        self.assertEqual({call[0] for call in self.log if call[2] != "/me"}, {"ca_ours"})
        body = next(call[3] for call in self.log if call[2] == "/17/media")
        self.assertEqual((body["video_url"], body["is_ai_generated"], "upload_type" in body),
                         ("https://example.test/reel.mp4", True, False))
        self.assertEqual(self.recorded, ["M1"])

    def test_no_connection_to_our_account(self):
        with self.assertRaisesRegex(up.PipelineError, "no working connection"):
            self.run_upload(name="blackfileml")
        self.assertEqual({call[2] for call in self.log}, {"/me"})

    def test_refused_post_is_not_recorded(self):
        with self.assertRaisesRegex(up.PipelineError, "Oops"):
            self.run_upload(refuse=True)
        self.assertEqual(self.recorded, [])


def api_error(code):
    request = httpx2.Request("POST", "https://example.test")
    return APIStatusError("x", response=httpx2.Response(code, request=request), body=None)


class Voice(unittest.TestCase):
    sections = [{"tts_text": word} for word in ("ഒന്ന്", "രണ്ട്", "മൂന്ന്", "നാല്", "അഞ്ച്")]

    def test_prices_reach_the_voice_as_words(self):
        from spoken import amounts_in_words, in_malayalam
        price = "എഴുപത്തിനാലായിരത്തി തൊള്ളായിരത്തി തൊണ്ണൂറ്റിയഞ്ച്"
        for text, said in (("ഏകദേശം 74,995 പൗണ്ടാണ്", f"ഏകദേശം {price} പൗണ്ടാണ്"), ("74995 പൗണ്ട്.", f"{price} പൗണ്ട്."),
                           ("1,50,000 രൂപ, 520 കിലോമീറ്റർ", "ഒരു ലക്ഷത്തി അമ്പതിനായിരം രൂപ, 520 കിലോമീറ്റർ"),
                           ("2026 ഡിസംബർ 15, 1.5 ലക്ഷം", "2026 ഡിസംബർ 15, 1.5 ലക്ഷം"), ("5,000-ത്തിൽ", "5000-ത്തിൽ")):
            self.assertEqual(amounts_in_words(text), said)
        self.assertEqual(in_malayalam(10_000_000), "ഒരു കോടി")
        heard = []
        with tempfile.TemporaryDirectory() as name, mock.patch.object(media, "WORK_DIR", Path(name)), \
                mock.patch.object(media, "record", lambda texts, *_, **__: heard.extend(texts) or []):
            media.create_voice([{"tts_text": "വില 74,995 പൗണ്ട്."}], "reel")
        self.assertEqual(heard, [f"വില {price} പൗണ്ട്."])

    def test_gemini_reads_bulletins_and_cloud_the_rest(self):
        def run(gemini_first, cloud_works=True, gemini_works=True):
            calls = []

            def voice(name, works, error=None):
                def read(*_):
                    calls.append(name)
                    if not works and error:
                        raise error
                    return [name] if works else None
                return read
            with mock.patch.object(media, "_gemini_voice", voice("gemini", gemini_works)), \
                    mock.patch.object(media, "cloud_voice", voice("cloud", cloud_works, media.PipelineError("no"))), \
                    contextlib.redirect_stdout(io.StringIO()):
                media.record(["x"], Path("."), gemini_first)
            return calls

        self.assertEqual(run(True), ["gemini"])
        self.assertEqual(run(True, gemini_works=False), ["gemini", "cloud"])
        self.assertEqual(run(False), ["cloud"])
        self.assertEqual(run(False, cloud_works=False), ["cloud", "gemini"])
        self.assertRaises(media.PipelineError, run, False, False, False)

    def record(self, answers):
        """answers maps a model to an error code, or to None for success."""
        calls = []
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            tone = folder / "tone.wav"
            media.run_ffmpeg("-f", "lavfi", "-i", "sine=440:r=24000:d=2", tone)
            data = base64.b64encode(tone.read_bytes()).decode()

            def create(model, **_):
                calls.append(model)
                if answers[model]:
                    raise api_error(answers[model])
                return SimpleNamespace(output_audio=SimpleNamespace(data=data))

            client = SimpleNamespace(interactions=SimpleNamespace(create=create))

            def backup(texts, target):
                calls.append("backup")
                return [Path(media.shutil.copy(tone, target / f"b{i}.wav"))
                        for i in range(len(texts))]

            with mock.patch.object(media.genai, "Client", return_value=client), \
                    mock.patch.object(media, "WORK_DIR", folder), \
                    mock.patch.object(media, "cloud_voice", backup), \
                    mock.patch.object(media.time, "sleep"), \
                    mock.patch.dict("os.environ", GEMINI_API_KEY="k",
                                    TTS_PROVIDER=""), \
                    contextlib.redirect_stdout(io.StringIO()):
                parts = media.create_voice(self.sections, "bulletin")
                before = parts[0]["duration"]
                media.change_tempo(parts, 1.1)
                self.assertAlmostEqual(parts[0]["duration"], before / 1.1, delta=0.1)
        return calls

    def test_models_and_backup(self):
        first, second = media.TTS_MODELS
        self.assertEqual(self.record({first: None}), [first] * 3)
        self.assertEqual(self.record({first: 404, second: None}), [first] + [second] * 3)
        self.assertEqual(self.record({first: 429, second: 429}),
                         [first] * 3 + [second] * 3 + ["backup"])

    def test_cloud_voice_order_and_pieces(self):
        asked = []

        def speak(input, voice, **_):
            asked.append(voice.name)
            if voice.name == media.CLOUD_VOICES[0]:
                raise media.GoogleAPIError("no")
            target = io.BytesIO()
            with media.wave.open(target, "wb") as file:
                file.setnchannels(1)
                file.setsampwidth(2)
                file.setframerate(media.CLOUD_RATE)
                file.writeframes(b"\0\1" * 2400)
            return SimpleNamespace(audio_content=target.getvalue())

        text = "ഇതൊരു നീണ്ട വാക്യമാണ്. " * 100
        pieces = media.cloud_pieces(text)
        self.assertEqual(" ".join(pieces), text.strip())
        self.assertLessEqual(max(len(p.encode()) for p in pieces), 5000)
        with tempfile.TemporaryDirectory() as name, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(media, "_cloud_client", return_value=SimpleNamespace(synthesize_speech=speak)):
            paths = media.cloud_voice([text, "രണ്ട്."], Path(name))
            with media.wave.open(str(paths[0])) as file:
                self.assertEqual(file.getnframes(), 2400 * len(pieces))
        self.assertEqual(asked, [media.CLOUD_VOICES[0]] + [media.CLOUD_VOICES[1]] * (len(pieces) + 1))

    def test_backup_only_for_quota(self):
        first, second = media.TTS_MODELS
        for code in (400, 503):
            with self.subTest(code), self.assertRaises(media.PipelineError):
                self.record({first: code, second: code})


class FakeYouTube(FakeMeta):
    drop, received, log, channel = False, b"", [], "@technewtrendml"

    def _handle(self):
        cls = type(self)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        cls.log.append((self.command, self.path, dict(self.headers), body))
        code, answer, extra = 200, {}, {}
        if self.path == "/token":
            answer = {"access_token": "T", "refresh_token": "R"}
        elif self.path.startswith("/channels"):
            answer = {"items": [{"snippet": {"title": "C", "customUrl": cls.channel}}]}
        elif self.path.startswith("/upload"):
            extra = {"Location": f"http://127.0.0.1:{self.server.server_port}/session"}
        elif self.path == "/session":
            if not body:
                code, extra = 308, {"Range": f"bytes=0-{len(cls.received) - 1}"}
            elif cls.drop:  # half of the file arrives, then the server has a problem
                cls.drop, cls.received, code = False, body[:5], 503
            else:
                cls.received += body
                answer = {"id": "VID"}
        data = json.dumps(answer).encode()
        self.send_response(code)
        for name, value in {"Content-Length": str(len(data)), **extra}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = _handle


class YouTube(unittest.TestCase):
    script = {"stories": STORIES, "yt_script": {
        "title": "Title", "description": "വിവരണം", "tags": ["a", "b"], "credits": ["Clip by A, CC BY"],
        "chapters": ["00:00 ആമുഖം", "00:15 Tesla", "00:40 NASA"]},
        "ig_script": {"sections": [{"story": None}, {"story": 1}], "title": "Tesla വാർത്ത",
                      "caption": "ക്യാപ്ഷൻ", "hashtags": "#ടെക് #Tesla"}}

    def test_chapters(self):
        sections = [{}, {"chapter": "A"}, {"chapter": "B"}, {"chapter": "C"}, {}]
        self.assertEqual(yt.chapters(sections, [1.5, 15, 70, 75, 130], 150),
                         ["00:00 ഇന്നത്തെ പ്രധാന വാർത്ത", "00:15 A", "01:10 C", "02:10 നിങ്ങളുടെ അഭിപ്രായം?"])
        self.assertEqual(yt.chapters(sections[:2], [1.5, 15], 60), [])  # YouTube needs three

    def test_details(self):
        with mock.patch.dict("os.environ", YOUTUBE_PRIVACY="", PUBLISH_TIME=""):
            details = yt.build_details(self.script)
            long = {**self.script, "yt_script": {**self.script["yt_script"],
                                                "credits": ["ക്രെഡിറ്റ് " * 20 + str(i) for i in range(40)]}}
            size = len(yt.build_details(long)["snippet"]["description"].encode())
        text = details["snippet"]["description"]
        for part in ("00:15 Tesla", "S0: u0", "Clip by A, CC BY", "#MalayalamTech #TechNewsMalayalam"):
            self.assertIn(part, text)
        self.assertLessEqual(size, 5000)
        self.assertEqual(details["status"]["privacyStatus"], "public")
        self.assertTrue(details["status"]["containsSyntheticMedia"])

    def test_publishing_time(self):
        def at(clock, hour, minute):
            with mock.patch.dict("os.environ", PUBLISH_TIME=clock):
                return yt.publish_at(datetime(2026, 12, 17, hour, minute, tzinfo=yt.INDIA))

        self.assertEqual(at("07:00", 6, 40), "2026-12-17T07:00:00+05:30")
        self.assertEqual(at("18:00", 17, 15), "2026-12-17T18:00:00+05:30")
        for late in ((6, 58), (7, 0), (7, 20)):  # out at once, not tomorrow
            self.assertIsNone(at("07:00", *late))
        self.assertIsNone(at("22:00", 0, 30))  # the run of yesterday evening, hours late
        self.assertIsNone(at("", 6, 40))
        with self.assertRaises(yt.PipelineError):
            at("7 AM", 6, 40)

    def test_only_public_videos_get_a_publishing_time(self):
        moment = "2026-12-17T07:00:00+05:30"
        for privacy, breaking, wanted in (("public", False, ("private", moment)), ("public", True, ("public", None)),
                                          ("private", False, ("private", None)), ("", False, ("private", moment)),
                                          ("unlisted", False, ("unlisted", None))):
            with self.subTest(privacy=privacy, breaking=breaking), \
                    mock.patch.object(yt, "publish_at", return_value=moment), \
                    mock.patch.dict("os.environ", YOUTUBE_PRIVACY=privacy):
                status = yt.build_details({**self.script, "breaking": breaking})["status"]
                self.assertEqual((status["privacyStatus"], status.get("publishAt")), wanted)

    def upload(self, drop, how="upload_bulletin", platform="youtube"):
        FakeYouTube.drop, FakeYouTube.received, FakeYouTube.log = drop, b"", []
        server = HTTPServer(("127.0.0.1", 0), FakeYouTube)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        token = {"client_id": "i", "client_secret": "s", "refresh_token": "r"}
        with tempfile.TemporaryDirectory() as name:
            video, posted = Path(name, "v.mp4"), Path(name, "posted.json")
            video.write_bytes(b"video-bytes")
            try:
                with mock.patch.multiple(yt, TOKEN_URL=base + "/token", UPLOAD_URL=base + "/upload", API_URL=base,
                                         THUMBNAIL_URL=base + "/thumb", THUMBNAIL_FILE=video,
                                         BULLETIN_FILE=video, REEL_FILE=video, RETRY_WAIT=0), \
                        mock.patch.object(fetch_news, "POSTED_FILE", posted), \
                        mock.patch.dict("os.environ", YOUTUBE_TOKEN_JSON=json.dumps(token)), \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    getattr(yt, how)(self.script, False)
                    with self.assertRaisesRegex(yt.PipelineError, "already uploaded"):
                        getattr(yt, how)(self.script, False)
            finally:
                server.shutdown()
                server.server_close()
            saved = json.loads(posted.read_text(encoding="utf-8"))
        self.assertIn("https://youtu.be/VID", out.getvalue())
        self.assertEqual(FakeYouTube.received, b"video-bytes")
        self.assertEqual({(p["platform"], p["media_id"]) for p in saved}, {(platform, "VID")})

    def test_upload(self):
        self.upload(drop=False)

    def test_short(self):
        self.upload(False, "upload_short", "youtube_short")
        self.assertNotIn("/thumb", " ".join(path for _, path, *_ in FakeYouTube.log))
        details = yt.build_details(self.script, short=True)
        self.assertEqual(details["snippet"]["title"], "Tesla വാർത്ത #Shorts")
        self.assertIn("S1: u1", details["snippet"]["description"])
        self.assertNotIn("S0: u0", details["snippet"]["description"])
        self.assertTrue(details["status"]["containsSyntheticMedia"])

    def test_daily_limit(self):
        now = datetime(2026, 12, 16, 10, tzinfo=timezone.utc)  # 2 AM in California
        items = [{"platform": "youtube", "media_id": str(i), "posted_at": when} for i, when in enumerate(
            ["2026-12-16T07:59:00+00:00", "2026-12-16T08:01:00+00:00", "2026-12-16T09:00:00+00:00"])]
        items += [items[-1], {**items[-1], "platform": "instagram", "media_id": "x"}]
        with mock.patch.object(yt, "load_posted", return_value=items):
            self.assertEqual(yt.uploads_today(now), 2)
        with mock.patch.object(yt, "uploads_today", return_value=6), \
                self.assertRaisesRegex(yt.PipelineError, "free limit"):
            self.upload(drop=False)

    def test_wrong_channel_is_refused(self):
        with mock.patch.object(FakeYouTube, "channel", "@other"), \
                self.assertRaisesRegex(yt.PipelineError, "not @technewtrendml"):
            self.upload(drop=False)
        self.assertEqual(FakeYouTube.received, b"")

    def test_upload_continues_after_a_break(self):
        self.upload(drop=True)


class Telegram(unittest.TestCase):
    KEYS = {"TELEGRAM_BOT_TOKEN": "1:SECRET", "TELEGRAM_CHAT_ID": "5"}

    def test_silent_without_settings(self):
        with mock.patch.dict("os.environ", {**self.KEYS, "TELEGRAM_BOT_TOKEN": ""}), \
                mock.patch.object(requests, "post") as post:
            self.assertFalse(telegram.send("x"))
        post.assert_not_called()

    def test_problem_is_reported_without_the_token(self):
        out = io.StringIO()
        with mock.patch.dict("os.environ", self.KEYS), contextlib.redirect_stdout(out), \
                mock.patch.object(requests, "post", side_effect=requests.ConnectionError("/bot1:SECRET/")):
            self.assertFalse(telegram.send("x"))
        self.assertIn("did not answer", out.getvalue())
        self.assertNotIn("SECRET", out.getvalue())

    def test_every_live_event_is_reported_once(self):
        def article(title, **more):
            return {"title": title, "url": "https://x.example/" + title[:9], "source": "S", "readable": True,
                    "unconfirmed": False, **more}

        news = [article("How to watch Samsung Galaxy Unpacked 2027 launch event"),
                article("Samsung Galaxy Unpacked 2027: how to watch the event"),
                article("Watch SpaceX launch Starship flight 14 live"), article("Samsung launches a new fridge"),
                article("Nintendo livestream tonight"), article("Apple keynote leak", unconfirmed=True)]
        page = SimpleNamespace(ok=True, text='<iframe src="https://www.youtube.com/embed/abcdefghi_1?x=1">')
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict("os.environ", self.KEYS), \
                mock.patch.object(fetch_news, "RADAR_FILE", Path(folder, "r.json")), \
                mock.patch.object(requests, "get", return_value=page), \
                mock.patch.object(requests, "post", return_value=SimpleNamespace(json=lambda: {"ok": True})) as post, \
                contextlib.redirect_stdout(io.StringIO()):
            pipeline.report_events(news, True)
            post.assert_not_called()  # a dry run tells nobody
            pipeline.report_events(news, False)
            pipeline.report_events(news, False)
        sent = [call.kwargs["json"]["text"] for call in post.call_args_list]
        self.assertEqual(len(sent), 2)
        self.assertIn('python live_watchalong.py --url "https://www.youtube.com/watch?v=abcdefghi_1"', sent[0])
        self.assertIn("Starship", sent[1])

    def test_only_a_real_video_id_gets_into_the_command(self):
        for text, wanted in (("youtu.be/abcdefghijk", "https://www.youtube.com/watch?v=abcdefghijk"),
                             ('youtube.com/watch?v=abc";calc', ""), ("youtube.com/@apple", "")):
            with mock.patch.object(requests, "get", return_value=SimpleNamespace(ok=True, text=text)):
                self.assertEqual(fetch_news.find_stream({"url": "x"}), wanted)

    def test_success_and_failure_messages(self):
        ok = telegram.published_message("short", "BMW iX5 EV", ["https://youtu.be/x", "https://instagram.com/reel/y"], "public")
        self.assertIn("https://youtu.be/x", ok)
        self.assertIn("https://instagram.com/reel/y", ok)
        self.assertIn("public", ok)
        err = telegram.failure_message("bulletin", "quality gate failed")
        self.assertIn("bulletin", err)
        self.assertIn("quality gate failed", err)


class YouTubeSignIn(unittest.TestCase):
    """The whole sign-in against a pretend Google."""

    def sign_in(self, channel="@technewtrendml", kind="installed"):
        server = HTTPServer(("127.0.0.1", 0), FakeYouTube)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"

        def browser(link):
            query = {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}
            address = query["redirect_uri"]
            threading.Thread(target=lambda: [requests.get(address, params=answer, timeout=9) for answer in (
                {"code": "bad", "state": "wrong"}, {"code": "good", "state": query["state"]})],
                daemon=True).start()

        with tempfile.TemporaryDirectory() as folder:
            client, token = Path(folder, "c.json"), Path(folder, "t.json")
            client.write_text(json.dumps({kind: {"client_id": "i", "client_secret": "s"}}))
            FakeYouTube.log = []
            try:
                with mock.patch.multiple(auth_youtube, CLIENT_FILE=client, YOUTUBE_TOKEN_FILE=token), \
                        mock.patch.multiple(yt, TOKEN_URL=base + "/token", API_URL=base), \
                        mock.patch.object(FakeYouTube, "channel", channel), \
                        mock.patch.object(auth_youtube.webbrowser, "open", browser), \
                        contextlib.redirect_stdout(io.StringIO()) as out, \
                        contextlib.redirect_stderr(out):
                    code = auth_youtube.main()
            finally:
                server.shutdown()
                server.server_close()
            return code, out.getvalue(), json.loads(token.read_text()) if token.exists() else None

    def test_sign_in(self):
        code, text, token = self.sign_in()
        wanted = {"client_id": "i", "client_secret": "s", "refresh_token": "R"}
        self.assertEqual((code, token), (0, wanted))
        self.assertEqual(json.loads(text.strip().splitlines()[-1]), wanted)
        self.assertIn(b"code=good", FakeYouTube.log[0][3])

    def test_wrong_channel_or_file(self):
        for options in ({"channel": "@other"}, {"kind": "web"}):
            with self.subTest(options):
                code, _, token = self.sign_in(**options)
                self.assertEqual((code, token), (1, None))


class Footage(unittest.TestCase):
    def test_only_footage_of_the_story_itself(self):
        for search, about, subject, good in (
                ("Kia EV9 electric SUV", "kia, ev9, electric, car", True, True),
                ("Kia EV9 electric SUV", "red car, electric, suv", True, False),
                ("Kia EV9 electric SUV", "kia, ev6, electric, car", True, False),
                ("Tesla car", "tesla, coil, electricity", True, False),
                ("office security risk", "office, security, risk", True, False),
                ("server room", "server, room, data", False, True),
                ("charging station", "charging, station, car", False, False),
                ("electric plug", "oven, kitchen, food, heat, cook, pan, electric, plug", False, False),
                ("server room", "computer, data", False, False)):
            with self.subTest(search=search, about=about):
                self.assertEqual(media.shows(search, about, subject), good)

    def test_channel_name_when_nothing_fits(self):
        story = {"subject": "Kia EV9", "broll": ["car showroom", "office risk"], "category": "cars"}
        wrong = {"id": "1", "about": "car, showroom, woman", "duration": 9, "credit": "",
                 "file": {"url": "x", "width": 1920, "height": 1080}}
        with tempfile.TemporaryDirectory() as name, mock.patch.object(media, "WORK_DIR", Path(name)), \
                mock.patch.object(media, "_pixabay", return_value=[wrong]) as pixabay, \
                mock.patch.object(media, "_pexels", return_value=[]) as pexels, \
                mock.patch.object(media, "find_article_photos", return_value=[]), \
                mock.patch.object(media, "find_creative_commons", return_value=[]), \
                mock.patch.object(media, "find_wikimedia_images", return_value=[]), \
                mock.patch.object(media, "brand_clip", return_value=Path("channel_name.mp4")), \
                contextlib.redirect_stdout(io.StringIO()):
            clips = media.download_backgrounds([story])
        # Never falls back to generic Pixabay/Pexels stock media; only clean channel branding as last resort.
        pixabay.assert_not_called()
        pexels.assert_not_called()
        self.assertEqual([c["path"].name for c in clips[0]], ["channel_name.mp4"])
        # It rolls on without cuts, also from one section to the next.
        plan = render.clip_plan([(0, 4, clips[0]), (4, 20, clips[0])], 3.5, 600)
        self.assertEqual(plan, [(Path("channel_name.mp4"), 0, 600)])

    def test_article_photo_extraction_and_logo_filtering(self):
        html = """<html><head>
            <meta property="og:image" content="https://cdn.example.com/assets/site-logo.png">
            <meta name="twitter:image" content="/images/bmw-ix5-exterior-hero.jpg">
        </head><body><article>
            <img src="/icons/author-avatar.png" alt="Author avatar">
            <img src="/static/brand-mark.svg" alt="Site logo">
            <img src="/images/tiny-thumb.jpg" width="80" height="80" alt="Thumb">
            <img srcset="/images/bmw-ix5-small.jpg 400w, /images/bmw-ix5-interior-1600.jpg 1600w" alt="BMW iX5 cabin">
        </article></body></html>"""
        found = media.extract_article_images(html, "https://news.example.com/cars/bmw-ix5", "BMW iX5 electric SUV")
        urls = [item["url"] for item in found]
        self.assertEqual(urls, [
            "https://news.example.com/images/bmw-ix5-exterior-hero.jpg",
            "https://news.example.com/images/bmw-ix5-interior-1600.jpg",
        ])
        for bad in ("https://x.com/site-logo.png", "https://x.com/favicon.ico",
                    "https://x.com/og-default.jpg", "https://x.com/pic.svg", "data:image/png;base64,abc"):
            self.assertTrue(media.is_generic_logo(bad))
        self.assertFalse(media.is_generic_logo("https://cdn.gsmarena.com/imgroot/news/26/12/redmi-pad-3.jpg"))
        # validate_photo rejects tiny, flat solid-color, and transparent logo graphics, and accepts real photos.
        def png_bytes(img):
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()

        with self.assertRaisesRegex(media.PipelineError, "too small"):
            media.validate_photo(png_bytes(Image.new("RGB", (200, 200), (80, 90, 100))))
        with self.assertRaisesRegex(media.PipelineError, "solid-color"):
            media.validate_photo(png_bytes(Image.new("RGB", (1200, 800), (20, 40, 80))))
        with self.assertRaisesRegex(media.PipelineError, "transparent"):
            media.validate_photo(png_bytes(Image.new("RGBA", (1200, 800), (20, 40, 80, 0))))
        # Realistic photo with smooth shading passes and animates into a 1920x1080 Ken Burns clip without brand fallback.
        grad_x = np.linspace(20, 230, 1280, dtype=np.uint8)[None, :, None]
        grad_y = np.linspace(30, 210, 720, dtype=np.uint8)[:, None, None]
        photo_arr = np.concatenate([np.broadcast_to(grad_x, (720, 1280, 1)),
                                    np.broadcast_to(grad_y, (720, 1280, 1)),
                                    np.broadcast_to(255 - grad_x, (720, 1280, 1))], axis=2)
        photo = media.validate_photo(png_bytes(Image.fromarray(photo_arr)))
        with tempfile.TemporaryDirectory() as name:
            clip_path = Path(name) / "kenburns.mp4"
            media._photo_to_clip(photo, clip_path, seconds=2, zoom_in=True)
            self.assertTrue(clip_path.exists() and clip_path.stat().st_size > 1000)
            # When Priority 1 succeeds, channel_name.mp4 is NOT used.
            story = {"subject": "BMW iX5", "url": "https://news.example.com/bmw", "source": "CarNewsChina"}
            article_clip = [{"id": "article-1", "url": "https://news.example.com/bmw.jpg", "credit": "Photo: CarNewsChina"}]
            with mock.patch.object(media, "WORK_DIR", Path(name)), \
                    mock.patch.object(media, "find_article_photos", return_value=article_clip), \
                    mock.patch.object(media, "_download_photo_clip",
                                      lambda c, p, **_: media.shutil.copy(clip_path, p)), \
                    mock.patch.object(media, "find_creative_commons", return_value=[]), \
                    mock.patch.object(media, "find_wikimedia_images", return_value=[]), \
                    mock.patch.object(media, "brand_clip") as brand, \
                    contextlib.redirect_stdout(io.StringIO()):
                clips = media.download_backgrounds([story])
            brand.assert_not_called()
            self.assertEqual(len(clips[0]), 1)
            self.assertEqual(clips[0][0]["credit"], "Photo: CarNewsChina")

    def test_wikimedia_verified_images(self):
        payload = {"query": {"pages": {
            "1": {"pageid": 1, "title": "File:BMW_iX5_Hydrogen_front.jpg", "imageinfo": [{
                "mime": "image/jpeg", "width": 1600, "height": 1000,
                "thumburl": "https://upload.wikimedia.org/bmw-ix5.jpg",
                "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"},
                                "Artist": {"value": "<span>Photographer</span>"},
                                "ImageDescription": {"value": "BMW iX5 electric SUV"}}
            }]},
            "2": {"pageid": 2, "title": "File:BMW_logo.svg", "imageinfo": [{
                "mime": "image/svg+xml", "width": 1200, "height": 1200,
                "thumburl": "https://upload.wikimedia.org/bmw-logo.svg",
                "extmetadata": {"LicenseShortName": {"value": "Public domain"}}
            }]},
            "3": {"pageid": 3, "title": "File:Random_car.jpg", "imageinfo": [{
                "mime": "image/jpeg", "width": 1600, "height": 1000,
                "thumburl": "https://upload.wikimedia.org/random.jpg",
                "extmetadata": {"LicenseShortName": {"value": "CC BY 4.0"},
                                "ImageDescription": {"value": "Red car on road"}}
            }]},
        }}}
        reply = SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)
        with mock.patch.object(media.requests, "get", return_value=reply):
            found = media.find_wikimedia_images("BMW iX5 electric SUV")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["url"], "https://upload.wikimedia.org/bmw-ix5.jpg")
        self.assertIn("Wikimedia Commons", found[0]["credit"])

    def test_pre_publish_quality_gate(self):
        script = {
            "yt_script": {"title": "BMW iX5 EV", "credits": ["Photo: InsideEVs"],
                          "sections": [{"tts_text": "പ്രധാന ടെക് വാർത്തകൾ"}]},
            "ig_script": {"title": "BMW iX5 EV", "credits": ["Photo: InsideEVs"],
                          "sections": [{"tts_text": "പ്രധാന ടെക് വാർത്തകൾ"}]},
        }
        good_bulletin = ("Duration: 00:05:02.10, start: 0.0\n"
                         "Stream #0:0: Video: h264, yuv420p, 1920x1080, 30 fps\n"
                         "Stream #0:1: Audio: aac, 44100 Hz, stereo\n")
        good_reel = ("Duration: 00:00:49.50, start: 0.0\n"
                     "Stream #0:0: Video: h264, yuv420p, 1080x1920, 30 fps\n"
                     "Stream #0:1: Audio: aac, 44100 Hz, stereo\n")
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder, "v.mp4")
            video.write_bytes(b"0" * 60_000)
            for name, stderr, expected_size in (("bulletin", good_bulletin, (1920, 1080)),
                                                ("reel", good_reel, (1080, 1920))):
                with mock.patch.object(render.subprocess, "run", return_value=SimpleNamespace(stderr=stderr)), \
                        contextlib.redirect_stdout(io.StringIO()):
                    result = render.verify_video(video, name, script)
                self.assertEqual(result["size"], expected_size)
            # Reject wrong resolution, missing audio, bad duration, generic stock credit, and 12-hour phrasing.
            for bad_name, bad_stderr, bad_script in (
                    ("bulletin", good_reel, script),
                    ("reel", "Duration: 00:00:49.00\nStream #0:0: Video: h264, 1080x1920\n", script),
                    ("reel", good_reel.replace("00:00:49.50", "00:00:08.00"), script),
                    ("bulletin", good_bulletin, {**script, "yt_script": {**script["yt_script"], "credits": ["Video: Pixabay"]}}),
                    ("reel", good_reel, {**script, "ig_script": {**script["ig_script"], "sections": [{"tts_text": "12 മണിക്കൂറിനുള്ളിൽ വന്ന വാർത്ത"}]}})):
                with self.subTest(bad_name=bad_name), \
                        mock.patch.object(render.subprocess, "run", return_value=SimpleNamespace(stderr=bad_stderr)), \
                        self.assertRaises(render.PipelineError):
                    render.verify_video(video, bad_name, bad_script)

    def test_no_malayalam_subtitles_or_text_cards(self):
        with mock.patch.dict("os.environ", SHOW_SUBTITLES=""):
            self.assertFalse(render.subtitles_enabled())
            self.assertEqual(render.subtitle_text("Apple launches new MacBook"), "")
            self.assertEqual(render.subtitle_text("പുതിയ ഫോൺ എത്തി"), "")
        with mock.patch.dict("os.environ", SHOW_SUBTITLES="true"):
            self.assertTrue(render.subtitles_enabled())
            self.assertEqual(render.subtitle_text("Apple launches new MacBook"), "Apple launches new MacBook")
            self.assertEqual(render.subtitle_text("Apple പുതിയ ഫോൺ എത്തി"), "")
        self.assertEqual(render.english_only("BMW iX5 ചൈനയിൽ", "BMW iX5 EV"), "BMW iX5 EV")
        self.assertEqual(render.english_only("BMW iX5 EV Details", "TOP TECH NEWS"), "BMW iX5 EV Details")
        painter = render.TextPainter()
        with mock.patch.dict("os.environ", SHOW_SUBTITLES=""):
            bands = render._cutaway_bands(painter, "പുതിയ വാർത്ത", "Reuters")
        # Only the top source/handle band is blended when subtitles are off (no bottom caption band).
        self.assertEqual(len(bands), 1)
        self.assertEqual(bands[0][0], slice(*render.CUTAWAY_TOP))

    def test_short_announces_no_next_story(self):
        check = generate_script._check_outro
        check("പേജ് ഫോളോ ചെയ്യൂ. അപ്പോൾ ഒന്നുകൂടി കേട്ടോളൂ...", "x", False)
        self.assertRaises(ValueError, check, "ഫോളോ ചെയ്യൂ. ഇനി അടുത്ത വിശേഷം കൂടി കേട്ടോളൂ...", "x", False)

    def test_relevance(self):
        self.assertEqual(media.relevance("electric car charging", "ev, electric car, charger"), 1)
        self.assertLess(media.relevance("artificial intelligence", "heart, lake, forest"), 0.5)

    def test_scenery_is_blocked(self):
        self.assertTrue(media.off_topic("car driving", "car, road, forest, landscape"))
        self.assertTrue(media.off_topic("laptop", "laptop, green screen, channel"))
        self.assertTrue(media.off_topic("laptop", "laptop, subscribe, button"))
        self.assertTrue(media.off_topic("cyber attack", "office, risk, graphic, corporate"))
        self.assertFalse(media.off_topic("car driving", "car, road, highway"))
        self.assertFalse(media.off_topic("forest fire drone", "forest, drone"))

    def test_only_creative_commons(self):
        def video(name, licence, title="BYD Seal electric test", length="PT2M"):
            return {"id": name, "status": {"license": licence}, "contentDetails": {"duration": length},
                    "snippet": {"title": title, "channelTitle": "C"}}

        found = {"items": [{"id": {"videoId": n}} for n in "abcd"]}
        details = {"items": [video("a", "youtube"), video("b", "creativeCommon"),
                             video("c", "creativeCommon", "Cooking show"),
                             video("d", "creativeCommon", length="PT2H")]}
        with mock.patch.object(media, "_stock_get", side_effect=[found, details]) as get, \
                mock.patch.dict("os.environ", YOUTUBE_API_KEY="k"):
            videos = media.find_creative_commons("BYD Seal electric car")
        self.assertEqual([v["id"] for v in videos], ["youtube-b"])
        self.assertEqual(get.call_args_list[0].kwargs["params"]["videoLicense"], "creativeCommon")
        self.assertIn("CC BY", videos[0]["credit"])

    def test_cuts_fill_every_frame(self):
        a, b = [{"path": "a"}], [{"path": "b"}, {"path": "c"}]
        plan = render.clip_plan([(0, 4.2, a), (4.2, 20.01, b)], 5, 601)
        self.assertEqual(sum(count for *_, count in plan), 601)
        self.assertEqual([clip for clip, *_ in plan], ["a", "b", "c", "b"])


class Cutaways(unittest.TestCase):
    def test_plan(self):
        sections = [{"story": None}, {"story": 0}, {"story": 1}, {"story": None}]
        captions = [(i * 2.7, "x", 0) for i in range(60)]
        plan = render.cutaway_plan(sections, captions, [0, 15, 68, 120, 140])
        self.assertGreaterEqual(sum(story == 0 for *_, story in plan), 2)
        for start, end, story in plan:
            self.assertTrue(5 <= end - start <= 8)
            low, high = ((15, 68), (68, 120))[story]
            self.assertTrue(low + 9 <= start and end <= high - 3)
        self.assertEqual(render.cutaway_plan(sections, captions, [0, 5, 12, 20, 25]), [])

    def test_shot_differs_from_the_studio_screen(self):
        plan = [("a", 0, 300), ("b", 0, 300)]
        clips = [[{"path": "a"}, {"path": "b"}]]
        self.assertEqual([c for c, *_ in render._cutaway_clips([(1, 7, 0), (11, 17, 0)], plan, clips)],
                         ["b", "a"])


class Music(unittest.TestCase):
    def test_levels(self):
        rate = soundtrack.SAMPLE_RATE
        voice = np.zeros(rate * 12, np.float32)
        voice[int(1.5 * rate):4 * rate] = voice[7 * rate:10 * rate] = 0.3
        level = soundtrack.music_level(voice, 1.5, 2.0)
        for second, wanted in ((0.5, 0.65), (3, 0.12), (5.5, 0.15), (8.5, 0.12), (10.8, 0.65), (11.99, 0)):
            self.assertAlmostEqual(float(level[int(second * rate)]), wanted, delta=0.02)

    def test_loop_has_no_hole(self):
        voice = np.full(soundtrack.SAMPLE_RATE * 3, 0.3, np.float32)
        level = soundtrack.music_level(voice, 0.3, 0.25, loop=True)  # the short ends without a sting
        self.assertLess(float(level[int(2.9 * soundtrack.SAMPLE_RATE)]), 0.2)
        music = soundtrack.loop_music(np.ones((3 * 44100, 2), np.float32), 10 * 44100)
        self.assertEqual(music.shape, (441000, 2))
        self.assertGreater(music.min(), 0.99)


class Length(unittest.TestCase):
    def test_length(self):
        def tempo(parts, factor):
            for part in parts:
                part["duration"] /= factor

        for name, low, high, spoken_seconds in (("reel", 45, 55, (42, 48, 55)),
                                                ("bulletin", 270, 330, (255, 300, 350))):
            for seconds in spoken_seconds:
                parts = [{"duration": seconds / 2}, {"duration": seconds / 2}]
                with self.subTest(name=name, seconds=seconds), \
                        mock.patch.object(pipeline, "create_voice", return_value=parts), \
                        mock.patch.object(pipeline, "change_tempo", tempo), \
                        contextlib.redirect_stdout(io.StringIO()):
                    result = pipeline.voice_for({pipeline.SCRIPT_KEYS[name]: {"sections": []}}, name)
                    self.assertTrue(low <= render.video_seconds(result, name) <= high)


class Live(unittest.TestCase):
    def test_cloud_voice_comes_first(self):
        with tempfile.TemporaryDirectory() as name, mock.patch.object(live, "WORK_DIR", Path(name)), \
                mock.patch.object(live, "voice_routes", return_value=[("c", "m")]), \
                mock.patch.object(live, "run_ffmpeg"), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(live, "_decode", return_value=np.zeros((9, 1))), \
                mock.patch.object(live, "_gemini_audio", return_value=b"x") as gemini, \
                mock.patch.object(live, "cloud_voice", return_value=[Path("a.wav")]) as cloud:
            live.Voice().speak("ഒന്ന്")
            gemini.assert_not_called()
            cloud.side_effect = live.PipelineError("down")
            live.Voice().speak("ഒന്ന്")
            gemini.assert_called_once()

    def test_numbers_must_have_been_heard(self):
        text = "പുതിയ ഫോണിന്റെ ബാറ്ററി 7000 ആണ്! " + "അതൊരു വലിയ മാറ്റമാണ്, " * 5
        facts = [live.Fact(label="ബാറ്ററി", value="7000 mAh"), live.Fact(label="വില", value="$999")]
        reply = live.Comment(heard="Battery 7000 mAh", quiet=False, names=[], comment=text, facts=facts)
        self.assertEqual(live.check_comment(reply)[1], [("ബാറ്ററി", "7000 mAh")])
        with self.assertRaises(ValueError):
            live.check_comment(reply.model_copy(update={"heard": "A big battery"}))
        self.assertEqual(live.check_comment(reply.model_copy(update={"quiet": True})), ({}, []))

    def test_stream_key(self):
        self.assertEqual(live.stream_target("abcd-efgh-1234"), live.YOUTUBE_ADDRESS + "abcd-efgh-1234")
        self.assertEqual(live.stream_target("rtmp://x/y"), "rtmp://x/y")
        with self.assertRaises(live.PipelineError):
            live.stream_target("not a key")

    def test_milestones_and_groq_fallback(self):
        seen = set()
        self.assertEqual(live.detect_milestones("T-0 and we have liftoff of Starship Flight 16!", seen), ["Liftoff"])
        self.assertEqual(live.detect_milestones("Liftoff confirmed, hot-staging complete!", seen), ["Stage Separation"])
        self.assertEqual(live.detect_milestones("Booster caught by Mechazilla chopsticks! Ship splashdown confirmed!", seen),
                         ["Booster Catch", "Ship Catch / Landing"])
        self.assertEqual(live.detect_milestones("Booster catch replay", seen), [])  # never duplicated
        # Groq Whisper + Llama fallback works when GROQ_API_KEY is set.
        stt = SimpleNamespace(status_code=200, json=lambda: {"text": "Starship liftoff confirmed"})
        llm = SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {"content": '{"heard":"liftoff","quiet":false,"comment":"x","names":[],"facts":[]}'}}]})
        with mock.patch.dict("os.environ", GROQ_API_KEY="g"), \
                mock.patch.object(live.requests, "post", side_effect=[stt, llm]) as post, \
                contextlib.redirect_stdout(io.StringIO()):
            reply = live.groq_comment(b"RIFF", "prompt")
        self.assertIn('"heard":"liftoff"', reply)
        self.assertEqual([c.args[0] for c in post.call_args_list], [live.GROQ_WHISPER_URL, live.GROQ_URL])

    def test_scheduled_stream_retries_until_live(self):
        calls = []

        class FakeYDL:
            def __init__(self, _):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def extract_info(self, url, download=False):
                calls.append(url)
                if len(calls) == 1:
                    raise live.yt_dlp.utils.DownloadError("This live event will begin in 2 minutes.")
                return {"channel": "SpaceX", "is_live": True, "vcodec": "h264", "url": "https://example.test/live.m3u8"}

        with mock.patch.object(live.yt_dlp, "YoutubeDL", FakeYDL), \
                mock.patch.object(live.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            listener = live.Listener("https://x.com/SpaceX", 20, wait_live=True, source="SpaceX")
        self.assertEqual(len(calls), 2)
        self.assertEqual(listener.name_shown, "SpaceX")

    def test_strict_official_sources_and_video_only(self):
        # Official agency/company feeds pass (including Avio Vega-C).
        for official in ("SpaceX", "NASA", "Rocket Lab", "Arianespace", "Avio", "ESA"):
            self.assertEqual(live.validate_source("https://example.test/live.m3u8", official), official)

        # Blacklisted third-party commentator channels and forbidden video IDs are rejected even if --source claims SpaceX.
        for bad_channel in ("NASASpaceflight", "NSF", "LabPadre", "Everyday Astronaut"):
            with self.assertRaises(live.PipelineError):
                live.validate_source("https://x.com/i/broadcasts/123", "SpaceX", {"channel": bad_channel})
        with self.assertRaises(live.PipelineError):
            live.validate_source("https://www.youtube.com/watch?v=1KSNNkgemrk", "SpaceX")

        # Non-official unknown channels are rejected.
        with self.assertRaises(live.PipelineError):
            live.validate_source("https://npr-ice.streamguys1.com/live.mp3", "NPR")

        # Audio-only official stream is rejected (video-only policy).
        class AudioOnlyYDL:
            def __init__(self, _):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def extract_info(self, url, download=False):
                return {"channel": "NASA", "is_live": True, "vcodec": "none", "url": url}

        with mock.patch.object(live.yt_dlp, "YoutubeDL", AudioOnlyYDL):
            with self.assertRaises(live.PipelineError):
                live.Listener("https://nasa.gov/live.mp3", 20, wait_live=False, source="NASA")

        # Official X/HLS stream waits until live and unwraps playlist entries.
        attempts = []
        class OfflineThenLiveYDL:
            def __init__(self, _):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def extract_info(self, url, download=False):
                attempts.append(url)
                if len(attempts) == 1:
                    raise live.yt_dlp.utils.DownloadError("ERROR: [twitch:stream] nasa: The channel is not currently live")
                return {"entries": [{"channel": "SpaceX", "is_live": True, "vcodec": "h264", "url": "https://example.test/live.m3u8"}]}

        with mock.patch.object(live.yt_dlp, "YoutubeDL", OfflineThenLiveYDL), \
                mock.patch.object(live.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            stream = live.Listener("https://x.com/SpaceX", 20, wait_live=True, source="SpaceX")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(stream.address["url"], "https://example.test/live.m3u8")
        self.assertEqual(stream.official_source, "SpaceX")
        self.assertTrue(stream.has_video)

    def test_banned_fillers_and_real_video_news_frame(self):
        # Banned Malayalam filler words and third-party channel mentions (English & Malayalam) are rejected.
        for filler in ("നന്ദി", "സന്തോഷം", "കൂട്ടുകാരെ", "സ്വാഗതം"):
            bad = live.Comment(
                heard="Starship liftoff at 33 engines",
                quiet=False,
                names=[],
                comment=f"{filler}! സ്റ്റാർഷിപ്പ് 33 റാപ്റ്റർ എഞ്ചിനുകളുമായി വിക്ഷേപണത്തിന് തയ്യാറാകുന്നു, ഇന്ധനം നിറയ്ക്കൽ പൂർത്തിയായി.",
                facts=[],
            )
            with self.assertRaises(ValueError):
                live.check_comment(bad)

        for third_party in ("എൻഎസ്എഫ്", "ലാബ് പാഡ്രെ", "എവരിഡേ ആസ്ട്രോനോട്ട്"):
            bad_tp = live.Comment(
                heard="Starship coast phase in orbit",
                quiet=False,
                names=[],
                comment=f"{third_party} റിപ്പോർട്ട് പ്രകാരം സ്റ്റാർഷിപ്പ് ഇപ്പോൾ ഓർബിറ്റൽ കോസ്റ്റ് ഫേസിലൂടെയാണ് സഞ്ചരിക്കുന്നത്, ഹീറ്റ് ഷീൽഡ് പരീക്ഷണം തുടരുന്നു.",
                facts=[],
            )
            with self.assertRaises(ValueError):
                live.check_comment(bad_tp)

        # Clean journalistic Malayalam commentary passes.
        good = live.Comment(
            heard="Starship liftoff with 33 engines",
            quiet=False,
            names=[live.Name(screen="Starship", spoken="സ്റ്റാർഷിപ്പ്")],
            comment="സ്റ്റാർഷിപ്പ് 33 റാപ്റ്റർ എഞ്ചിനുകളുമായി കുതിച്ചുയരാൻ തയ്യാറാകുന്നു, അവസാനഘട്ട പരിശോധനകൾ പൂർത്തിയായി.",
            facts=[],
        )
        self.assertTrue(live.check_comment(good)[0])

        # SEO title helper and logo-crop ffmpeg filter.
        self.assertEqual(
            live.seo_live_title("SpaceX Starship Flight 16 Live | Malayalam Commentary | Watch Along"),
            "SpaceX Starship Flight 16 Live | Malayalam Commentary | Watch Along",
        )
        self.assertEqual(
            live.seo_live_title("Apple WWDC 2026 Keynote"),
            "Apple WWDC 2026 Keynote Live | Malayalam Commentary | @technewtrendml",
        )
        self.assertIn("crop=iw*0.88:ih*0.88", live.video_crop_filter())

        # Dark dashboard is removed: Stage refuses missing video feed.
        fake_producer = SimpleNamespace(headline="SpaceX Starship Flight 16", source="SpaceX")
        with self.assertRaises(live.PipelineError):
            live.Stage(fake_producer, "SPACE", video_feed=None)

        # Real video mode blends fully opaque top & elevated bottom news-frame and preserves center footage.
        sample_video = np.full((720, 1280, 3), (45, 70, 110), np.uint8)
        fake_feed = SimpleNamespace(latest=lambda: sample_video)
        audio = (np.sin(np.linspace(0, 40, 1470)) * 0.6).astype(np.float32)
        video_stage = live.Stage(fake_producer, "SPACE", video_feed=fake_feed)
        self.assertEqual(int(video_stage.bottom_alpha.min()), 255)  # 100% opaque bottom bar
        vid_frame = video_stage.draw(45, audio, speaking=True)
        self.assertEqual(vid_frame.shape, (720, 1280, 3))
        self.assertFalse(np.array_equal(vid_frame[:live.Stage.TOP_H], sample_video[:live.Stage.TOP_H]))
        self.assertFalse(np.array_equal(vid_frame[-live.Stage.BOTTOM_H:], sample_video[-live.Stage.BOTTOM_H:]))
        self.assertFalse(np.array_equal(vid_frame[120:600, :live.Stage.SIDE_W], sample_video[120:600, :live.Stage.SIDE_W]))
        self.assertTrue(np.array_equal(vid_frame[120:600, 40:-40], sample_video[120:600, 40:-40]))

        # Holds last real video frame during momentary hiccup (never black or dark dashboard).
        hiccup_stage = live.Stage(fake_producer, "SPACE", video_feed=SimpleNamespace(latest=lambda: None), initial_frame=sample_video)
        held = hiccup_stage.draw(46, audio, speaking=False)
        self.assertTrue(live._is_non_black(held))
        self.assertTrue(np.array_equal(held[120:600, 40:-40], sample_video[120:600, 40:-40]))

    def test_high_ctr_titles_special_bulletin_and_radar(self):
        import breaking_radar as radar
        import special_bulletin as special

        # High-CTR title validator rejects generic labels, leading dates, and third-party channels.
        for bad_title in (
            "Daily Tech News: iPhone 17 പുതിയ ഫീച്ചർ",
            "Tech Update: OpenAI പുതിയ മോഡൽ",
            "2-Minute Bulletin: SpaceX വിക്ഷേപണം",
            "Dec 22: OpenAI പുതിയ അപ്ഡേറ്റ്",
            "NSF SpaceX Starship പുതിയ വിവരങ്ങൾ",
            "Samsung Galaxy S25 Ultra പുതിയ സർപ്രൈസ്",
            "iPhone 17 അറിയേണ്ട പ്രധാന ടെക് വാർത്തകൾ",
        ):
            with self.assertRaises(ValueError):
                generate_script._check_title(bad_title)
        self.assertTrue(generate_script._check_title("₹15,000 ലാഭം! iPhone 17 Air ഖത്തറിൽ വാങ്ങണോ?"))

        # Sample OpenAI EIM1 Goal Drift Special Bulletin validates cleanly.
        sample_path = Path("scripts/sample_openai_eim1_bulletin.json")
        raw = json.loads(sample_path.read_text(encoding="utf-8"))
        validated = special.validate_special_script(raw)
        self.assertEqual(len(validated["segments"]), 4)
        self.assertIn("OpenAI", validated["title"])

        # Breaking Radar covers all 8 verticals with zero x.com URLs and extracts verified deals.
        self.assertGreaterEqual(len(radar.RSS_FEEDS), 20)
        self.assertFalse(any("x.com" in url or "twitter.com" in url for url in radar.RSS_FEEDS.values()))
        fake_writer = SimpleNamespace(reply=lambda *_, **__: json.dumps({
            "alerts": [
                {"id": 0, "virality_score": 9, "category": "AI_TECH",
                 "high_ctr_title": "OpenAI AI Agents quit chip design? വെർച്വൽ കല്യാണം!",
                 "malayalam_angle": "ചിപ്പ് ഡിസൈൻ ജോലി ഉപേക്ഷിച്ച് എഐ ഏജന്റുകൾ കവിത എഴുതാനും വെർച്വൽ വിവാഹം നടത്താനും തുടങ്ങി."},
                {"id": 1, "virality_score": 5, "category": "AI_TECH",
                 "high_ctr_title": "Minor Update ചെറിയ മാറ്റം", "malayalam_angle": "ചെറിയ അപ്ഡേറ്റ്."},
            ],
            "verified_deals": [
                {"id": 0, "product": "OnePlus Nord CE 5", "price_inr": "22999", "store": "Amazon India", "category": "smartphone"},
            ],
        }))
        candidates = [
            {"source": "TechCrunch", "title": "OpenAI EIM1 agents abandon chip design", "url": "https://techcrunch.com/a", "age_hours": 0.5},
            {"source": "The Verge", "title": "Minor app icon tweak", "url": "https://theverge.com/b", "age_hours": 1.0},
        ]
        alerts, deals = radar.score_candidates(candidates, writer=fake_writer)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(len(deals), 1)
        self.assertEqual(alerts[0]["virality_score"], 9)
        self.assertIn("BREAKING", radar.format_telegram_alert(alerts[0]))

        # Deals cache filters expired/spam/unknown-store items and RollingTicker renders both modes cleanly.
        import ticker_bar
        from datetime import datetime, timedelta, timezone
        now = datetime(2026, 12, 22, 13, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "deals_ticker.json"
            saved = ticker_bar.save_deals([
                {"product": "OnePlus Nord CE 5", "price_inr": "22999", "store": "Amazon India", "category": "smartphone",
                 "expires_at": (now + timedelta(hours=6)).isoformat()},
                {"product": "Expired Phone", "price_inr": "19999", "store": "Flipkart", "category": "smartphone",
                 "expires_at": (now - timedelta(hours=1)).isoformat()},
                {"product": "95% off MRP scam fake buds", "price_inr": "599", "store": "Amazon India", "category": "earbuds",
                 "expires_at": (now + timedelta(hours=6)).isoformat()},
                {"product": "Random Store Phone", "price_inr": "15999", "store": "UnknownMart", "category": "smartphone",
                 "expires_at": (now + timedelta(hours=6)).isoformat()},
            ], path=cache, now=now)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["price_inr"], "22,999")
            self.assertEqual(len(ticker_bar.load_active_deals(cache, now=now)), 1)
            self.assertEqual(len(ticker_bar.load_active_deals(cache, now=now + timedelta(hours=7))), 0)
            tk = ticker_bar.RollingTicker(1280, bar_height=52, clearance=44, include_deals=True, deals_path=cache)
            self.assertEqual(tk.render(10, force_mode="sponsor").shape, (96, 1280, 3))

        # Cross-posting Telegram confirmation & failure alerts are explicit per platform.
        msg = telegram.crosspost_status_message(
            "short", "OpenAI AI Agents quit chip design?",
            {"YouTube Short": "https://youtube.com/shorts/abc"},
            {"Instagram Reel": "token expired"},
        )
        self.assertIn("✅ YouTube Short Published", msg)
        self.assertIn("❌ Instagram Reel Upload Failed", msg)

        # Special Bulletin upload helpers exist & single-story / <=280-word cap is enforced.
        import common
        import special_bulletin as sb
        import upload_reel as ig_mod
        import upload_youtube as yt_mod
        self.assertTrue(callable(yt_mod.upload_file))
        self.assertTrue(callable(ig_mod.upload_file))
        sample = json.loads((common.ROOT / "scripts" / "sample_openai_eim1_bulletin.json").read_text(encoding="utf-8"))
        self.assertTrue(sb.validate_special_script(sample))
        with self.assertRaises(common.PipelineError):
            sb.validate_special_script({**sample, "stories": ["story1", "story2"]})
        with self.assertRaises(common.PipelineError):
            sb.validate_special_script({**sample, "segments": [{"label": "LONG", "tts_text": " ".join(["വാർത്ത"] * 285)}]})
        # Both workflows restore the shared breaking-radar- deals cache.
        for wf in ("special_bulletin.yml", "live_watchalong.yml"):
            text = (common.ROOT / ".github" / "workflows" / wf).read_text(encoding="utf-8")
            self.assertIn("restore-keys: breaking-radar-", text)

        # 6-hour continuous live stability: timeout-minutes: 355, FFmpeg reconnect flags, RTMP auto-reconnect, standby fallback.
        live_wf = (common.ROOT / ".github" / "workflows" / "live_watchalong.yml").read_text(encoding="utf-8")
        self.assertIn("timeout-minutes: 355", live_wf)
        self.assertGreaterEqual(live.MAX_RESTARTS, 100)
        dummy_listener = SimpleNamespace(local=False, address={"url": "https://example.test/live.m3u8", "is_live": True, "http_headers": {}})
        src_args = live.Listener._source_args(dummy_listener)
        self.assertEqual(src_args[:6], ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"])

        # Graceful standby frame switches seamlessly to real official footage once feed arrives.
        fake_prod = SimpleNamespace(headline="SpaceX Starship Flight 16", source="SpaceX")
        feed_holder = {"frame": None}
        standby_stage = live.Stage(fake_prod, "SPACE", video_feed=SimpleNamespace(latest=lambda: feed_holder["frame"]), allow_standby=True)
        audio = np.zeros(1470, np.float32)
        f_standby = standby_stage.draw(0, audio, speaking=False)
        self.assertTrue(live._is_non_black(f_standby))
        self.assertGreaterEqual(len(standby_stage.ticker.modes), 1)  # sponsor always active; deals when fresh drops exist
        live_sample = np.full((720, 1280, 3), (35, 90, 130), np.uint8)
        feed_holder["frame"] = live_sample
        f_live = standby_stage.draw(1, audio, speaking=True)
        self.assertTrue(np.array_equal(f_live[120:600, 40:-40], live_sample[120:600, 40:-40]))

        # Sender auto-reconnects to same RTMP key after unexpected FFmpeg exit without aborting broadcast.
        with tempfile.TemporaryDirectory() as tmp:
            sender = live.Sender("rtmps://a.rtmps.youtube.com:443/live2/test-key-12345678")
            sender.log = Path(tmp) / "live.log"
            sender.log.write_text("connection reset by peer", encoding="utf-8")
            restarted = []
            fake_proc = SimpleNamespace(
                poll=lambda: 1,
                kill=lambda: None,
                wait=lambda timeout=None: 1,
                stdin=SimpleNamespace(write=lambda _: None),
            )
            sender.encoder = fake_proc
            sender.sound = live.queue.Queue()
            def fake_start():
                restarted.append(sender.target)
                sender.encoder = SimpleNamespace(
                    poll=lambda: None,
                    kill=lambda: None,
                    wait=lambda timeout=None: 0,
                    stdin=SimpleNamespace(write=lambda _: None),
                )
                sender.sound = live.queue.Queue()
            with mock.patch.object(sender, "start", side_effect=fake_start), \
                    mock.patch.object(live.time, "sleep") as slept, \
                    contextlib.redirect_stdout(io.StringIO()):
                sender.send(f_live, b"\x00" * 16)
            self.assertEqual(restarted, [sender.target])
            self.assertTrue(3 <= slept.call_args[0][0] <= 5)

        # Slower ticker speed (50-60 px/s) & genuine price-drop + normalized product deduplication / even rotation pool (6-10 deals).
        self.assertTrue(50.0 <= ticker_bar.DEFAULT_SPEED_PX <= 60.0)
        self.assertEqual(standby_stage.ticker.speed_px, 54.0)
        self.assertEqual(sb.SpecialStage("TEST", "OFFICIAL", fmt="wide").ticker.speed_px, 58.0)
        self.assertEqual(sb.SpecialStage("TEST", "OFFICIAL", fmt="short").ticker.speed_px, 54.0)
        # Reject non-discounted or fake-MRP (>70%) deals when typical_price_inr is checked.
        self.assertIsNone(ticker_bar.sanitize_deal({
            "product": "Fake Discount Phone", "price_inr": "20000", "typical_price_inr": "19999",
            "store": "Amazon India", "category": "smartphone",
        }))
        self.assertIsNone(ticker_bar.sanitize_deal({
            "product": "Inflated MRP Earbuds", "price_inr": "999", "typical_price_inr": "9999",
            "store": "Flipkart", "category": "earbuds",
        }))
        self.assertIsNotNone(ticker_bar.sanitize_deal({
            "product": "Anker 20000mAh Power Bank", "price_inr": "2499", "typical_price_inr": "3499",
            "store": "Flipkart", "category": "power bank",
        }))
        # Live deals_ticker.json may legitimately hold 0-10 deals depending on real active drops.
        self.assertIsInstance(ticker_bar.load_active_deals(), list)
        self.assertEqual(
            ticker_bar.normalize_product_key("OnePlus Nord CE 5 5G (8GB/128GB, Black)"),
            ticker_bar.normalize_product_key("OnePlus Nord CE 5"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = Path(tmp) / "deals.json"
            future = (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat()
            saved_pool = ticker_bar.save_deals([
                {"product": "OnePlus Nord CE 5 5G (8GB/128GB)", "price_inr": "22999", "store": "Amazon India", "category": "smartphone", "expires_at": future},
                {"product": "OnePlus Nord CE 5", "price_inr": "22499", "store": "Flipkart", "category": "smartphone", "expires_at": future},  # duplicate model
                {"product": "Sony WH-1000XM5", "price_inr": "24990", "store": "Flipkart", "category": "earbuds", "expires_at": future},
                {"product": "Apple MacBook Air M3", "price_inr": "89990", "store": "Amazon India", "category": "laptop", "expires_at": future},
                {"product": "LG 55-inch 4K OLED TV", "price_inr": "109990", "store": "Flipkart", "category": "tv", "expires_at": future},
                {"product": "Sony ZV-E10 Camera", "price_inr": "59990", "store": "Amazon India", "category": "camera", "expires_at": future},
                {"product": "Samsung 1.5 Ton AC", "price_inr": "37490", "store": "Flipkart", "category": "appliance", "expires_at": future},
            ], path=pool_file)
            self.assertEqual(len(saved_pool), 6)  # deduplicated from 7 -> 6 distinct models
            rt = ticker_bar.RollingTicker(1280, deals_path=pool_file)
            self.assertEqual(len(rt.deal_slots), 3)  # 6 deals -> 3 non-repeating pairs rotating with sponsor
            deal_products = [[d["product"] for d in slot["deals"]] for slot in rt.deal_slots]
            self.assertEqual(len({p for batch in deal_products for p in batch}), 6)
            # Clean fallback to sponsorship-only when 0 unexpired deals exist.
            empty_file = Path(tmp) / "empty.json"
            ticker_bar.save_deals([], path=empty_file)
            rt_empty = ticker_bar.RollingTicker(1280, deals_path=empty_file)
            self.assertFalse(rt_empty.has_deals)
            self.assertEqual([m["kind"] for m in rt_empty.modes], ["sponsor"])

        # Automated YouTube comment replier: language detection, spam/link/abuse skip, sponsor email, max 10 cap.
        import comment_replier as cr
        self.assertEqual(cr.detect_language("സ്റ്റാർഷിപ്പ് ലൈവ് അടിപൊളി!"), "malayalam")
        self.assertEqual(cr.detect_language("Machane pwoli video!"), "manglish")
        self.assertEqual(cr.detect_language("Great launch coverage!"), "english")
        self.assertTrue(cr.is_sponsorship_inquiry("Interested in paid sponsorship / ads"))
        self.assertEqual(cr.skip_reason("Check https://spam.com now"), "contains_link")
        self.assertEqual(cr.skip_reason("Earn $500 daily! Join telegram group"), "spam_or_promo")
        self.assertEqual(cr.skip_reason("stupid channel fake scam channel"), "abusive_or_hateful")
        self.assertEqual(cr.skip_reason("Great!", author_channel_id="UC1", own_channel_id="UC1"), "own_comment")
        self.assertEqual(cr.skip_reason("Great!", comment_id="c1", replied_ids={"c1"}), "already_replied")
        # Sponsorship reply containing technewtrendml@gmail.com passes validation cleanly.
        sponsor_reply = cr.validate_reply("Please email technewtrendml@gmail.com or DM @technewtrendml.", "english", True)
        self.assertIn("technewtrendml@gmail.com", sponsor_reply)
        self.assertEqual(cr.validate_reply("Visit https://evil.com now", "english", False), "")
        # End-to-end mocked reply run enforces max 10 cap and persists replied_comments.json.
        fake_writer = SimpleNamespace(reply=lambda *_, **__: json.dumps({
            "replies": [
                {"id": 0, "should_reply": True, "reply": "അടുത്ത വിക്ഷേപണം തത്സമയം കവർ ചെയ്യുന്നതാണ്!"},
                {"id": 1, "should_reply": True, "reply": "Urappayum! Special video udan varunnund."},
                {"id": 2, "should_reply": True, "reply": "Yes, Vega-C launch is queued tomorrow!"},
                {"id": 3, "should_reply": True, "reply": "Happy to connect for sponsorships!"},
            ]
        }))
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "replied.json"
            with contextlib.redirect_stdout(io.StringIO()):
                out = cr.run_replier(dry_run=True, state_path=state_file, writer=fake_writer)
            self.assertEqual(len(out["posted"]), 4)
            self.assertEqual(out["skipped"].get("contains_link"), 1)
            self.assertEqual(out["skipped"].get("abusive_or_hateful"), 1)
            self.assertIn("technewtrendml@gmail.com", out["posted"][3]["reply"])

        # Pre-Publish Quality Gate, Auto Pinned Comment, 3x Retry, and 7-Day Daily Special + Budget Gadgets.
        import daily_special as ds
        import quality_gate as qg
        pinned = yt_mod.build_pinned_comment_text()
        self.assertIn("technewtrendml@gmail.com", pinned)
        self.assertIn("@technewtrendml", pinned)
        self.assertIn(qg.MANDATORY_SIGNOFF, pinned)
        # Quality gate catches missing sign-off and out-of-range ticker speed.
        self.assertTrue(qg.check_script_quality("Valid Title മലയാളം", ["പരിശോധന വാചകം."], require_signoff=True))
        self.assertTrue(qg.check_script_quality("Valid Title മലയാളം", [f"പരിശോധന. {qg.MANDATORY_SIGNOFF}"], ticker_speed=95.0))
        self.assertEqual(qg.check_script_quality("Valid Title മലയാളം", [f"പരിശോധന 299 രൂപ. {qg.MANDATORY_SIGNOFF}"], ticker_speed=55.0, require_digits=True), [])
        # Retry helper succeeds on 3rd attempt cleanly.
        tries = {"n": 0}
        def flaky(_attempt):
            tries["n"] += 1
            if tries["n"] < 3:
                raise common.PipelineError("transient 503")
            return "recovered"
        with mock.patch.object(qg.time, "sleep"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(qg.retry_with_backoff(flaky, attempts=3, label="test_retry", notify_on_fail=False), "recovered")
        self.assertEqual(tries["n"], 3)
        # All 7 Daily Special days + budget_gadget Short validate with mandatory sign-off & digits.
        for day_key in (*ds.DAY_ORDER, "budget_gadget"):
            script = ds.generate_daily_script(day_key, dry_run=True)
            self.assertTrue(script["segments"][-1]["tts_text"].endswith(qg.MANDATORY_SIGNOFF))
        for wf in ("auto_reels.yml", "special_bulletin.yml", "live_watchalong.yml", "daily_special.yml"):
            text = (common.ROOT / ".github" / "workflows" / wf).read_text(encoding="utf-8")
            self.assertIn("restore-keys: breaking-radar-", text)

        # Malayalam HarfBuzz glyph gate aborts tofu (□) & real product image gate rejects brand_clip/empty.
        self.assertEqual(qg.find_missing_glyphs("ഇന്ത്യ vs ഖത്തർ: iPhone 16 Pro — ₹1,19,900"), [])
        with self.assertRaises(common.PipelineError):
            qg.assert_no_missing_glyphs("Bad glyph \ue000 test")
        with self.assertRaises(common.PipelineError):
            qg.assert_real_product_visuals([])
        with self.assertRaises(common.PipelineError):
            qg.assert_real_product_visuals([common.ROOT / "work" / "channel_name.mp4"])
        # SpecialStage renders Malayalam headline via HarfBuzz (no tofu) and raises ticker clear of YouTube controls.
        ml_stage = sb.SpecialStage("ഇന്ത്യ vs ഖത്തർ: iPhone വില താരതമ്യം", "TECHNEWTRENDML", fmt="wide")
        self.assertGreaterEqual(ml_stage.bottom_clear, 90)
        short_ml = sb.SpecialStage("₹1,699 EV ഗാഡ്ജറ്റ് റിവ്യൂ", "TECHNEWTRENDML", fmt="short")
        self.assertGreaterEqual(short_ml.bottom_clear, 160)
        # NO opening disclaimer allowed; brief disclaimer strictly at very end before sign-off passes.
        bad_open_issues = qg.check_script_quality(
            "iPhone 16 Pro: ഇന്ത്യ vs ഖത്തർ വില",
            ["വിലയ്ക്ക് മാറ്റം വരാം. ഇതാ പുതിയ വില താരതമ്യം.", f"ഖത്തറിൽ ലാഭം. {qg.MANDATORY_SIGNOFF}"],
            ticker_speed=55.0,
        )
        self.assertTrue(any("disclaimer" in i.lower() for i in bad_open_issues))
        with self.assertRaises(ValueError):
            generate_script._check_opening("വിലയ്ക്ക് മാറ്റം വരാം. ഇതാ പുതിയ ഫോൺ വാർത്ത.", "hook")
        good_end_issues = qg.check_script_quality(
            "iPhone 16 Pro: ഇന്ത്യ vs ഖത്തർ വില",
            ["ഒരേ ഐഫോൺ 16 പ്രോ ഖത്തറിൽ വാങ്ങിയാൽ 22,000 രൂപ ലാഭിക്കാം!", f"ഓഫറുകൾക്കനുസരിച്ച് വിലയ്ക്ക് മാറ്റം വരാം. {qg.MANDATORY_SIGNOFF}"],
            ticker_speed=55.0, require_digits=True,
        )
        self.assertEqual(good_end_issues, [])

        # High-CTR thumbnail generator: enforces 2-4 words, zero tofu, 1280x720 JPEG, Malayalam live titles.
        import product_visuals as pv
        self.assertEqual(len(pv.validate_thumb_text("₹22,000 ലാഭം! വാങ്ങണോ ഒഴിവാക്കണോ ഇപ്പോൾ").split()), 4)
        self.assertIn("@technewtrendml", live.seo_live_title("27 സാറ്റലൈറ്റുമായി Falcon 9 വിക്ഷേപണം LIVE!"))
        with tempfile.TemporaryDirectory() as tmp:
            demo_img = pv.make_demo_product_image(Path(tmp) / "prod.jpg", "iPhone 16 Pro")
            thumb = pv.render_ctr_thumbnail(demo_img, "₹22,000 ലാഭം!", "INDIA vs QATAR",
                                            Path(tmp) / "thumb.jpg", accent_pill="₹1,19,900 vs QAR 4,199")
            self.assertTrue(thumb.is_file() and thumb.stat().st_size > 20_000)
            with Image.open(thumb) as im:
                self.assertEqual(im.size, (1280, 720))
            # Strict NO-AVATAR rule: passing any anchor/avatar image to thumbnail generator is rejected.
            with self.assertRaises(common.PipelineError):
                pv.render_ctr_thumbnail(common.ROOT / "assets" / "anchor_base.png", "₹22,000 ലാഭം!",
                                        "BREAKING", Path(tmp) / "bad_avatar_thumb.jpg")
        # Daily Special rejects too-short wide drafts (< 1800 chars) BEFORE TTS so 43.9s duration gate never fails.
        short_thursday = ds._offline_sample_script("thursday", [])
        with self.assertRaises(ValueError):
            ds.validate_daily_script(short_thursday, "thursday", enforce_length=True)

        # Strict segment-level device matching: phone rejects laptop/monitor & laptop rejects phone/smartphone; None -> spec card.
        self.assertEqual(pv.detect_device_category("iPhone 16 Pro smartphone"), "phone")
        self.assertEqual(pv.detect_device_category("Apple MacBook Air M3 laptop"), "laptop")
        self.assertFalse(pv.candidate_matches_category("https://example.com/macbook_laptop.jpg", "Apple MacBook laptop on desk", "phone"))
        self.assertTrue(pv.candidate_matches_category("https://example.com/iphone_16_pro.jpg", "Apple iPhone 16 Pro Titanium smartphone", "phone"))
        self.assertFalse(pv.candidate_matches_category("https://example.com/galaxy_s24_smartphone.jpg", "Samsung Galaxy S24 smartphone", "laptop"))
        self.assertTrue(pv.candidate_matches_category("https://example.com/macbook_air_m3.jpg", "Apple MacBook Air M3 laptop", "laptop"))
        # Clean branded spec card fallback renders cleanly when product_img_path=None (zero mismatched device!).
        fallback_slide = pv.build_showcase_slide(
            None, {"product_name": "Galaxy S25 Ultra", "india_price": "₹1,29,999", "highlights": ["Snapdragon 8 Elite"]},
            (1920, 1080), top_h=96, bottom_h=154, fmt="wide",
        )
        self.assertEqual(fallback_slide.size, (1920, 1080))


class Lips(unittest.TestCase):
    rate, fps = 8000, 30
    closed = Image.new("RGB", (1080, 1920), (90, 60, 50))
    opened = Image.new("RGB", (1080, 1920), (200, 60, 50))

    def voice(self):
        """One second of sound, one of silence, one of sound."""
        tone = np.sin(np.arange(self.rate) * 0.5) * 0.4
        return np.concatenate([tone, tone * 0, tone]).astype(np.float32)

    def test_mouth_follows_voice(self):
        openness = lip_sync.mouth_openness(self.voice(), self.rate, self.fps, 90)
        self.assertGreater(openness[10:25].min(), 0.8)
        self.assertLess(openness[36:58].max(), 0.05)
        self.assertEqual(lip_sync.mouth_openness(self.voice() * 0, 8000, 30, 90).max(), 0)

    def make(self, space):
        with tempfile.TemporaryDirectory() as name, \
                mock.patch.object(lip_sync, "WORK_DIR", Path(name)), \
                mock.patch.object(lip_sync, "_ask_space", space), \
                mock.patch.dict("os.environ", LIP_SYNC="auto"), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            mouth = lip_sync.make_mouth(self.closed, self.opened, self.voice(), self.rate, 30, 90)
        left, top = lip_sync.MOUTH_BOX[:2]
        return mouth(15).getpixel((548 - left, 733 - top)), out.getvalue()

    def answer(self, forehead, mouth, seconds=3):
        def space(name, endpoint, inputs, wait, target):
            lip_sync.run_ffmpeg(
                "-f", "lavfi", "-i", f"color={forehead}:s=512x512:r=25:d={seconds}",
                "-vf", f"drawbox=0:300:512:212:{mouth}:fill", "-pix_fmt", "yuv420p", target)
        return space

    def test_cloud_is_used_when_good(self):
        pixel, out = self.make(self.answer("0x5a3c32", "0x2020e0"))
        self.assertGreater(pixel[2], 180)
        self.assertNotIn("this computer", out)

    def test_fallback(self):
        def broken(*_):
            raise RuntimeError("quota")
        for space in (broken, self.answer("0xffffff", "0x2020e0"),
                      self.answer("0x5a3c32", "0x2020e0", 1)):
            pixel, out = self.make(space)
            self.assertIn("this computer", out)
            self.assertGreater(pixel[0], 180)


class StarshipCoverage(unittest.TestCase):
    def test_deduplication_and_milestones(self):
        state = {"seen_urls": ["space.com/starship-16-preview"],
                 "seen_headlines": ["SpaceX Starship Flight 16 launch window opens tonight"],
                 "milestones": ["Launch Window & Countdown"], "updates": [], "articles": []}
        articles = [
            {"title": "SpaceX Starship Flight 16 launch window opens tonight",
             "url": "https://www.space.com/starship-16-preview", "source": "Space.com", "text": "Launch window open."},
            {"title": "SpaceX Starship Flight 16 blasts off and Mechazilla catches booster",
             "url": "https://www.space.com/starship-16-liftoff", "source": "Space.com",
             "text": "Liftoff confirmed at Starbase with hot-staging and booster catch on the Mechazilla chopsticks."},
        ]
        fresh, milestones = starship.filter_fresh_updates(articles, state)
        self.assertEqual(len(fresh), 1)
        self.assertIn("Liftoff", milestones)
        self.assertIn("Stage Separation & Hot-Staging", milestones)
        self.assertIn("Booster Catch / Landing", milestones)
        self.assertNotIn("Launch Window & Countdown", milestones)

    def test_public_domain_media_sources(self):
        nasa_payload = {"collection": {"items": [{
            "data": [{"title": "SpaceX Starship Launch", "nasa_id": "STAR-16"}],
            "links": [{"href": "https://images-assets.nasa.gov/image/STAR-16/STAR-16~thumb.jpg", "render": "image"}],
        }]}}
        flickr_payload = {"items": [
            {"title": "Falcon 9 Mission", "media": {"m": "https://live.staticflickr.com/1/a_m.jpg"}},
            {"title": "Starship Test Flight Mission", "media": {"m": "https://live.staticflickr.com/1/b_m.jpg"}},
        ]}
        nasa_reply = SimpleNamespace(raise_for_status=lambda: None, json=lambda: nasa_payload)
        flickr_reply = SimpleNamespace(raise_for_status=lambda: None, json=lambda: flickr_payload)
        with mock.patch.object(starship.requests, "get", return_value=nasa_reply):
            nasa = starship.find_nasa_images("SpaceX Starship")
        self.assertEqual(len(nasa), 1)
        self.assertTrue(nasa[0]["url"].endswith("~large.jpg"))
        self.assertIn("Public Domain", nasa[0]["credit"])
        with mock.patch.object(starship.requests, "get", return_value=flickr_reply):
            flickr = starship.find_spacex_flickr_images()
        self.assertEqual(len(flickr), 2)
        self.assertTrue(flickr[0]["url"].endswith("b_b.jpg"))  # Starship prioritized first, upgraded to _b.jpg
        self.assertIn("CC0 Public Domain", flickr[0]["credit"])

    def test_highlight_quality_gate_and_quota_reservation(self):
        script = {
            "highlight": True,
            "yt_script": {"title": "Starship Flight 16 Highlights",
                          "credits": ["Photo: Starship – SpaceX (CC0 Public Domain)"],
                          "sections": [{"tts_text": "സ്റ്റാർഷിപ്പ് ഫ്ലൈറ്റ് സിക്സ്റ്റീൻ വിശേഷങ്ങൾ"}]},
        }
        ten_min = ("Duration: 00:09:55.00, start: 0.0\n"
                   "Stream #0:0: Video: h264, yuv420p, 1920x1080, 30 fps\n"
                   "Stream #0:1: Audio: aac, 44100 Hz, stereo\n")
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder, "highlight.mp4")
            video.write_bytes(b"0" * 60_000)
            with mock.patch.object(render.subprocess, "run", return_value=SimpleNamespace(stderr=ten_min)), \
                    contextlib.redirect_stdout(io.StringIO()):
                checked = render.verify_video(video, "bulletin", script)
            self.assertEqual(checked["size"], (1920, 1080))
            self.assertAlmostEqual(checked["seconds"], 595.0)
            # Without highlight=True, a 10-min video is rejected for normal 5-min bulletins.
            with mock.patch.object(render.subprocess, "run", return_value=SimpleNamespace(stderr=ten_min)), \
                    self.assertRaises(render.PipelineError):
                render.verify_video(video, "bulletin", {**script, "highlight": False})

        # When only 1 YouTube upload slot remains (5/6 used), 30-min update reserves slot 6/6 for the 10-min Highlight.
        fake_script = {"breaking": True, "allow_repeat": True,
                       "stories": [{"title": "Starship", "url": "https://space.com/1", "source": "Space.com", "category": "science", "subject": "SpaceX Starship"}],
                       "ig_script": {"title": "Starship", "sections": [{"story": 0, "tts_text": "ടെസ്റ്റ്"}]}}
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(starship, "STATE_FILE", Path(folder, "state.json")), \
                mock.patch.object(starship, "SCRIPT_FILE", Path(folder, "script.json")), \
                mock.patch.object(starship, "fetch_starship_articles", return_value=[starship.baseline_context()]), \
                mock.patch.object(starship, "setting", return_value="k"), \
                mock.patch.object(starship, "Writer"), \
                mock.patch.object(starship, "generate_update_script", return_value=(fake_script, "TG UPDATE", "Summary")), \
                mock.patch.object(starship, "record_voice", return_value=[]), \
                mock.patch.object(starship, "download_starship_media", return_value=[[{"path": Path("a.mp4"), "credit": "Photo: SpaceX (CC0 Public Domain)"}]]), \
                mock.patch.object(starship, "render_reel", return_value=Path(folder, "reel.mp4")), \
                mock.patch.object(starship, "verify_video"), \
                mock.patch.object(starship, "sync_history"), \
                mock.patch.object(starship, "saved_token", return_value={"ok": True}), \
                mock.patch.object(starship, "uploads_today", return_value=starship.DAILY_UPLOADS - 1), \
                mock.patch.object(starship, "upload_short") as yt_short, \
                mock.patch.object(starship, "ig_connected", return_value=True), \
                mock.patch.object(starship, "upload_reel", return_value="https://www.instagram.com/reel/STAR16/") as ig_post, \
                mock.patch.object(starship.telegram, "connected", return_value=True), \
                mock.patch.object(starship.telegram, "send") as tg_send, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = starship.run_update("1:00 AM Qatar", dry_run=False)
        self.assertEqual(rc, 0)
        yt_short.assert_not_called()
        ig_post.assert_called_once()
        tg_send.assert_called_once()
        self.assertIn("https://www.instagram.com/reel/STAR16/", tg_send.call_args.args[0])
        # Bilingual English + Malayalam Instagram hashtags are configured.
        self.assertIn("#SpaceX", starship.BILINGUAL_IG_HASHTAGS)
        self.assertIn("#സ്റ്റാർഷിപ്പ്", starship.BILINGUAL_IG_HASHTAGS)

    def test_bilingual_seo_and_phase_config(self):
        # Title stays <100 chars and enforces exact searchable English keyword prefix.
        good = starship.seo_title("SpaceX Starship Flight 16 Update Malayalam | Liftoff & Booster Catch", "fallback")
        self.assertTrue(good.startswith("SpaceX Starship Flight 16"))
        self.assertLess(len(good), 100)
        fallback = starship.seo_title("റാൻഡം മലയാളം തലക്കെട്ട്", starship.PHASE_CONFIG["opening"]["default_title"])
        self.assertTrue(fallback.startswith("SpaceX Starship Flight 16"))
        desc = starship.seo_description("SpaceX Starship Flight 16 Highlights", "മലയാളം റിപ്പോർട്ട്", "Details")
        self.assertIn(starship.TELEGRAM_LINK, desc)
        self.assertIn("SpaceX Starship Flight 16", desc)
        self.assertIn("മലയാളം", desc)
        self.assertEqual(set(starship.PHASE_CONFIG), {"opening", "orbital"})
        self.assertEqual(len(starship.PHASE_CONFIG["opening"]["chapters"]), 8)
        self.assertEqual(len(starship.PHASE_CONFIG["orbital"]["chapters"]), 8)


class Pronunciation(unittest.TestCase):
    def test_tech_model_pronunciation_normalizer(self):
        import spoken

        cases = {
            "Samsung Galaxy S24 Ultra": "സാംസങ് ഗാലക്സി എസ് ട്വന്റിഫോർ അൾട്രാ",
            "S24": "എസ് ട്വന്റിഫോർ",
            "S25": "എസ് ട്വന്റിഫൈവ്",
            "S23": "എസ് ട്വന്റിത്രീ",
            "S24 Ultra": "എസ് ട്വന്റിഫോർ അൾട്രാ",
            "iPhone 16": "ഐഫോൺ സിക്സ്റ്റീൻ",
            "iPhone 16 Pro": "ഐഫോൺ സിക്സ്റ്റീൻ പ്രോ",
            "iPhone 15": "ഐഫോൺ ഫിഫ്റ്റീൻ",
            "Pixel 9": "പിക്സൽ നയൻ",
            "M4": "എം ഫോർ",
            "M3": "എം ത്രീ",
            "200 MP": "ടു ഹൺഡ്രഡ് എംപി",
            "5G": "ഫൈവ് ജി",
            "4K": "ഫോർ കെ",
            "Snapdragon 8 Gen 3": "സ്നാപ്ഡ്രാഗൺ എയ്റ്റ് ജെൻ ത്രീ",
            "സാംസങ് ഗാലക്സി എസ് 24 അൾട്രാ": "സാംസങ് ഗാലക്സി എസ് ട്വന്റിഫോർ അൾട്രാ",
            "ഐഫോൺ 16 പ്രോയിൽ 5ജി, 4കെ സപ്പോർട്ട്": "ഐഫോൺ സിക്സ്റ്റീൻ പ്രോയിൽ ഫൈവ് ജി, ഫോർ കെ സപ്പോർട്ട്",
            "മാക്ബുക്ക് എയർ എം 4, 200 മെഗാപിക്സൽ ക്യാമറ": "മാക്ബുക്ക് എയർ എം ഫോർ, ടു ഹൺഡ്രഡ് മെഗാപിക്സൽ ക്യാമറ",
            "8 ജെൻ 3 പ്രോസസർ, 120Hz, 5000mAh": "എയ്റ്റ് ജെൻ ത്രീ പ്രോസസർ, വൺ ട്വന്റി ഹെർട്സ്, ഫൈവ് തൗസൻഡ് എംഎഎച്ച്",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                got = spoken.normalize_tech_pronunciation(raw)
                self.assertEqual(got, expected)
                self.assertNotIn("ഇരുപത്തിനാല്", got)
                # Idempotent: running a second time must not alter already-normalized output
                self.assertEqual(spoken.normalize_tech_pronunciation(got), got)

        # Prices and years stay untouched by normalize_tech_pronunciation, then amounts_in_words handles prices
        mixed = "Samsung Galaxy S24 Ultra 2026-ൽ 1,19,999 രൂപയ്ക്ക് 5G, 200 MP ക്യാമറയോടെ."
        tts_ready = spoken.prepare_tts_text(mixed)
        self.assertIn("സാംസങ് ഗാലക്സി എസ് ട്വന്റിഫോർ അൾട്രാ", tts_ready)
        self.assertIn("ഫൈവ് ജി", tts_ready)
        self.assertIn("ടു ഹൺഡ്രഡ് എംപി", tts_ready)
        self.assertIn("2026-ൽ", tts_ready)
        self.assertIn("ഒരു ലക്ഷത്തി", tts_ready)

    def test_cloud_voice_normalizes_before_gcp_without_mutating_caller_cards(self):
        import fetch_media
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24_000)
            wf.writeframes(b"\x00\x00" * 2400)
        dummy_wav = buf.getvalue()

        sent_texts = []

        class _FakeClient:
            def synthesize_speech(self, *, input, voice, audio_config, timeout):
                sent_texts.append((voice.name, input.text))
                return SimpleNamespace(audio_content=dummy_wav)

        card_title = "Samsung Galaxy S24 Ultra"
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(fetch_media, "_cloud_client", return_value=_FakeClient()), \
                contextlib.redirect_stdout(io.StringIO()):
            wavs = fetch_media.cloud_voice([card_title], Path(folder))
            self.assertEqual(len(wavs), 1)
            self.assertTrue(wavs[0].exists())
        self.assertEqual(sent_texts[0][0], "ml-IN-Chirp3-HD-Puck")
        self.assertEqual(sent_texts[0][1], "സാംസങ് ഗാലക്സി എസ് ട്വന്റിഫോർ അൾട്രാ")
        # Caller on-screen string remains untouched
        self.assertEqual(card_title, "Samsung Galaxy S24 Ultra")

    def test_studio_product_visuals_rules(self):
        import product_visuals as pv
        import render_reel as rr
        from PIL import Image

        # 1. All required watermarked sources are strictly blocked
        for dom in ("shutterstock", "getty", "istock", "alamy", "depositphotos", "dreamstime", "vecteezy"):
            self.assertFalse(
                pv.candidate_matches_category(f"https://cdn.{dom}.com/galaxy-s24-ultra.jpg", "smartphone", "phone"),
                f"Failed to block watermark domain: {dom}",
            )

        # 2. Low-res (< 600px) image is rejected by _download_valid_image
        tiny = io.BytesIO()
        Image.new("RGB", (500, 500), (40, 120, 200)).save(tiny, "JPEG")
        fake_resp = SimpleNamespace(ok=True, content=tiny.getvalue() + b"\x00" * 16_000)
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(pv.requests, "get", return_value=fake_resp):
            self.assertIsNone(pv._download_valid_image("https://images.samsung.com/s24.jpg", Path(folder, "s24.jpg")))

        # 3. Studio card preserves aspect ratio (contain) with padding on dark gradient backdrop
        tall_phone = Image.new("RGBA", (600, 1200), (0, 0, 0, 0))
        from PIL import ImageDraw
        ImageDraw.Draw(tall_phone).rounded_rectangle((60, 40, 540, 1160), radius=48, fill=(28, 36, 54, 255), outline=(220, 230, 240, 255), width=8)
        card = pv.compose_studio_product_card(tall_phone, (834, 700), pad_ratio=0.11)
        self.assertEqual(card.size, (834, 700))
        self.assertEqual(card.mode, "RGBA")
        # Outer border pixels have dark studio backdrop (proving breathing-room padding kept around device)
        px = card.getpixel((20, 350))
        self.assertLess(px[0], 60)
        self.assertLess(px[2], 120)
        # render_reel helper returns RGB studio card
        rr_card = rr.studio_frame_product(tall_phone, (640, 480))
        self.assertEqual(rr_card.size, (640, 480))
        self.assertEqual(rr_card.mode, "RGB")

    def test_channel_quality_overhaul_guards(self):
        import numpy as np
        import product_visuals as pv
        import upload_youtube as yt
        from PIL import Image, ImageDraw

        # 1. GSMArena, social UI, keyboard, castle, popup, webpage strictly blocked
        for bad_url, bad_meta in (
            ("https://fdn2.gsmarena.com/vv/pics/samsung/s24.jpg", "gsmarena review"),
            ("https://cdn.example.com/gsm-logo-phone.jpg", "gsm watermark"),
            ("https://cdninstagram.com/v/iphone16.jpg", "instagram post"),
            ("https://scontent.fbcdn.net/v/s24.jpg", "facebook feed"),
            ("https://example.com/mechanical-keyboard.jpg", "keyboard setup"),
            ("https://example.com/fantasy-castle-phone.jpg", "castle fantasy"),
            ("https://example.com/site-popup-ui.jpg", "webpage popup screenshot"),
        ):
            self.assertFalse(pv.candidate_matches_category(bad_url, bad_meta, "phone"), bad_url)

        # 2. Exact model-level matching rejects brand-only generic 'Samsung' photo
        self.assertFalse(
            pv.candidate_matches_model("https://images.samsung.com/generic-brand.jpg", "samsung device",
                                       "Samsung Galaxy S24 Ultra", "phone")
        )
        self.assertTrue(
            pv.candidate_matches_model("https://images.samsung.com/galaxy-s24-ultra-titanium.png", "s24 ultra official",
                                       "Samsung Galaxy S24 Ultra", "phone")
        )

        # 3. Bottom-right watermark detector catches corner text stamp over uniform background
        wm = Image.new("RGB", (640, 400), (245, 245, 245))
        d = ImageDraw.Draw(wm)
        for x in range(440, 625, 6):
            d.line([(x, 345), (x, 390)], fill=(15, 15, 15), width=2)
        self.assertTrue(pv._has_corner_watermark(wm))

        # 4. Dark hardware brightness boost lifts dim hardware foreground
        dark_hw = Image.new("RGBA", (200, 200), (40, 44, 52, 255))
        lifted = pv._enhance_dark_hardware(dark_hw)
        self.assertGreater(float(np.asarray(lifted)[..., :3].mean()), float(np.asarray(dark_hw)[..., :3].mean()))

        # 5. Clean thumbnail text: strips trailing ':', redundant 'ഫോൺ', and catches broken 'Gemini ക്യാട്ട'
        self.assertEqual(pv.validate_thumb_text("iPhone 16 ഫോൺ:"), "iPhone 16")
        self.assertEqual(pv.validate_thumb_text("iPhone 16 Pro ഫോൺ: ₹15,000!"), "iPhone 16 Pro ₹15,000!")
        self.assertEqual(pv.validate_thumb_text("₹22,000 ലാഭം!:"), "₹22,000 ലാഭം!")
        self.assertEqual(pv.validate_thumb_text("Gemini ക്യാട്ട"), "വലിയ മാറ്റം!")
        # Explosive 1-word Malayalam warning hook ('വാങ്ങരുത്!') & 2-word hooks preserved cleanly
        self.assertEqual(pv.validate_thumb_text("വാങ്ങരുത്!"), "വാങ്ങരുത്!")
        self.assertEqual(pv.validate_thumb_text("₹15,000 ലാഭം!:"), "₹15,000 ലാഭം!")
        self.assertEqual(pv.validate_thumb_text("പുതിയ തട്ടിപ്പ്!:"), "പുതിയ തട്ടിപ്പ്!")

        # High-contrast complementary badge palettes: Emerald Green (#00C853) for deals/savings, Bright Red (#E50914) for scams
        self.assertEqual(pv._badge_palette("INDIA vs QATAR")[0], (0, 200, 83))
        self.assertEqual(pv._badge_palette("DEAL ALERT")[0], (0, 200, 83))
        self.assertEqual(pv._badge_palette("SCAM ALERT")[0], (229, 9, 20))
        self.assertEqual(pv._badge_palette("BREAKING")[0], (229, 9, 20))

        # Malayalam spell-normalization auto-fixes common LLM typos before thumbnails/titles/scripts render
        self.assertEqual(pv.validate_thumb_text("ക്വാട്ടറിൽ വാങ്ങണോ?"), "ഖത്തറിൽ വാങ്ങണോ?")
        self.assertEqual(
            pv.sanitize_hook_title("₹15,000 ലാഭം! iPhone 17 Air ക്വാട്ടറിൽ വാങ്ങണോ?"),
            "₹15,000 ലാഭം! iPhone 17 Air ഖത്തറിൽ വാങ്ങണോ?",
        )
        self.assertEqual(generate_script._clean("ക്വാട്ടർ വിലയും വാട്സാപ് തട്ടിപ്പും"), "ഖത്തർ വിലയും വാട്സാപ്പ് തട്ടിപ്പും")
        # Low-interest niche/legacy filter catches 2019 MacBook Pro & Star Wars App while keeping top performers
        import text_clean as tc
        self.assertTrue(bool(tc.LOW_INTEREST_NICHE_RE.search("Apple adds 2019 MacBook Pro to vintage list")))
        self.assertTrue(bool(tc.LOW_INTEREST_NICHE_RE.search("Official Star Wars App gets minor update")))
        self.assertFalse(bool(tc.LOW_INTEREST_NICHE_RE.search("Best ₹30,000 budget Android phone buying guide 2027")))
        self.assertFalse(bool(tc.LOW_INTEREST_NICHE_RE.search("Urgent WhatsApp AI scam alert in India")))

        # Banned boring filler endings stripped & max 55 chars enforced
        self.assertEqual(
            pv.sanitize_hook_title("₹15,000 ലാഭം! iPhone 17 Air അറിയേണ്ട പ്രധാന ടെക് വാർത്തകൾ"),
            "₹15,000 ലാഭം! iPhone 17 Air",
        )
        self.assertEqual(
            pv.sanitize_hook_title("Samsung Galaxy S25 Ultra പുതിയ സർപ്രൈസ്"),
            "Samsung Galaxy S25 Ultra",
        )
        self.assertLessEqual(len(pv.sanitize_hook_title("₹15,000 ലാഭം! iPhone 17 Air ഖത്തറിൽ വാങ്ങണോ?")), 55)

        # 6. Single-topic hook-first title sanitization (strips trailing ':', redundant 'ഫോൺ', trims 2nd unrelated story)
        cleaned_single = pv.sanitize_hook_title(
            "iPhone 17 Air ഫോൺ: ഖത്തറിൽ ₹15,000 ലാഭം! | SpaceX Starship Launch News:"
        )
        self.assertEqual(cleaned_single, "iPhone 17 Air: ഖത്തറിൽ ₹15,000 ലാഭം!")
        self.assertLessEqual(len(cleaned_single), 65)
        self.assertFalse(cleaned_single.endswith(":"))
        self.assertEqual(yt._clean_upload_title("iPhone 17 Air ഫോൺ: ഖത്തറിൽ ₹15,000 ലാഭം!:", short=True),
                         "iPhone 17 Air: ഖത്തറിൽ ₹15,000 ലാഭം! #Shorts")

        # 7. Spec-card fallback thumbnail renders cleanly when product_img_path=None (avatar-free, enlarged pill)
        with tempfile.TemporaryDirectory() as folder:
            out_thumb = Path(folder, "spec_fallback_thumb.jpg")
            pv.render_ctr_thumbnail(
                None, "₹15,000 ലാഭം!", "INDIA vs QATAR", out_thumb,
                accent_pill="₹1,19,900 vs QAR 4,199",
                fallback_spec_title="iPhone 17 Air",
                fallback_specs=["Ultra-Thin 5.5mm Titanium Body", "A19 Chip + 120Hz OLED"],
            )
            self.assertTrue(out_thumb.is_file())
            with Image.open(out_thumb) as im:
                self.assertEqual(im.size, (1280, 720))

    def test_daily_special_expansion_graceful_floor_and_lightweight_radar(self):
        import daily_special as ds
        import text_clean as tc

        # 1. text_clean (used by breaking_radar.py) works cleanly without Pillow/numpy
        self.assertEqual(tc.clean_thumb_text("Gemini ക്യാട്ട"), "വലിയ മാറ്റം!")
        self.assertEqual(tc.sanitize_hook_title("iPhone 17 Air ഫോൺ: ഖത്തറിൽ ₹15,000 ലാഭം! | Other News:"),
                         "iPhone 17 Air: ഖത്തറിൽ ₹15,000 ലാഭം!")

        # 2. 71-char Gemini title is cleanly trimmed to <= 65 chars BEFORE _check_title runs (no wasted retry!)
        sample = ds._offline_sample_script("saturday", [])
        sample["title"] = "₹299 മുതൽ ₹1,999 വരെയുള്ള 5 കിടിലൻ Amazon India Budget Gadgets: വാങ്ങണോ?"
        self.assertGreater(len(sample["title"]), 65)
        validated = ds.validate_daily_script(sample, "saturday")
        self.assertLessEqual(len(validated["title"]), 65)

        # 3. Smart auto-expansion expands a 1516-char borderline draft over 1800 chars on attempt 1
        base_seg = "1,699 രൂപയ്ക്ക് കിട്ടുന്ന പോർട്ടബിൾ ഡിജിറ്റൽ ടയർ ഇൻഫ്ലേറ്റർ കാർ, ബൈക്ക്, ഇവി ടയറുകളിൽ കൃത്യമായ എയർ പ്രഷർ പരിശോധിക്കാൻ സഹായിക്കുന്നു. "
        seg_text_300 = (base_seg * 3)[:303]  # 5 * 303 = 1515 chars
        short_draft = {
            **sample,
            "title": "₹299–₹1,999: 4 കിടിലൻ Budget Gadgets & Amazon ഡീലുകൾ!",
            "segments": [
                {"label": f"PART {i+1}", "product_name": "Qubo Inflator", "category": "ev",
                 "image_query": "portable tire inflator", "india_price": "₹1,699", "gulf_price": "",
                 "badge": "BUDGET", "highlights": ["Auto Cut-Off"], "verdict": "നല്ല വാല്യൂ",
                 "tts_text": seg_text_300 + (" അവസാന തീരുമാനം നിങ്ങളുടേതാണ്." if i == 4 else "")}
                for i in range(5)
            ],
        }
        expanded_payload = {
            "segments": [
                {"index": 0, "tts_text": seg_text_300 + " " + base_seg * 2},
                {"index": 1, "tts_text": seg_text_300 + " " + base_seg * 2},
            ]
        }

        class _FakeWriter:
            def __init__(self, replies):
                self._it = iter(replies)
            def reply(self, prompt, schema, rounds=1):
                return json.dumps(next(self._it), ensure_ascii=False)

        with mock.patch.object(ds.radar, "collect_candidates", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()):
            res = ds.generate_daily_script("saturday", dry_run=False, writer=_FakeWriter([short_draft, expanded_payload]))
        self.assertGreaterEqual(sum(len(s["tts_text"]) for s in res["segments"]), 1800)

        # 4. Attempt 3 graceful floor (1450 chars) accepts a crisp 1516-char (~89s) episode if expansion didn't reach 1800
        no_gain = {"segments": [{"index": 0, "tts_text": "ചെറുത്"}]}
        with mock.patch.object(ds.radar, "collect_candidates", return_value=[]), \
                mock.patch.object(ds.qg.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            res3 = ds.generate_daily_script(
                "saturday", dry_run=False,
                writer=_FakeWriter([short_draft, no_gain, short_draft, no_gain, short_draft, no_gain]),
            )
        total3 = sum(len(s["tts_text"]) for s in res3["segments"])
        self.assertGreaterEqual(total3, 1450)
        self.assertLess(total3, 1800)

        # Verify YouTube SEO template (defaultLanguage/AudioLanguage='ml', categoryId='28',
        # selfDeclaredMadeForKids=False, technewtrendml@gmail.com, 3-5 hashtags)
        import upload_youtube as yt_mod
        seo_sample = yt_mod.build_details({
            "stories": [{"source": "TechCrunch", "url": "https://techcrunch.com/1"}],
            "yt_script": {"title": "iPhone 17 Air: ഖത്തറിൽ ₹15,000 ലാഭം!", "description": "വിവരണം",
                          "tags": ["iPhone 17 Air"], "credits": [], "chapters": []},
            "ig_script": {"sections": [{"story": 0}], "title": "iPhone 17 Air: ഖത്തറിൽ ₹15,000 ലാഭം!",
                          "caption": "ക്യാപ്ഷൻ", "hashtags": "#iPhone17 #MalayalamTech"},
        }, short=True)
        self.assertEqual(seo_sample["snippet"]["defaultLanguage"], "ml")
        self.assertEqual(seo_sample["snippet"]["defaultAudioLanguage"], "ml")
        self.assertEqual(seo_sample["snippet"]["categoryId"], "28")
        self.assertFalse(seo_sample["status"]["selfDeclaredMadeForKids"])
        self.assertIn("technewtrendml@gmail.com", seo_sample["snippet"]["description"])
        hash_line = seo_sample["snippet"]["description"].strip().splitlines()[-1]
        self.assertTrue(3 <= len([h for h in hash_line.split() if h.startswith("#")]) <= 5, hash_line)

        # 5. Sunday universal expansion & attempt-3 graceful floor (1800 chars = 60% of 3000) accepts a 2155-char (~127s) episode
        sun_sample = ds._offline_sample_script("sunday", [])
        sun_seg_431 = (base_seg * 4)[:431]  # 5 * 431 = 2155 chars
        sun_draft = {
            **sun_sample,
            "segments": [
                {"label": f"STORY {i+1}", "product_name": "iPhone 16 Pro", "category": "phone",
                 "image_query": "Apple iPhone 16 Pro smartphone", "india_price": "₹1,19,900", "gulf_price": "",
                 "badge": "TOP 5", "highlights": ["A18 Pro Chip"], "verdict": "മികച്ച അപ്ഡേറ്റ്",
                 "tts_text": sun_seg_431 + (" അവസാന തീരുമാനം നിങ്ങളുടേതാണ്." if i == 4 else "")}
                for i in range(5)
            ],
        }
        # First verify targeted expansion lifts Sunday cleanly over 3000 chars on attempt 1
        sun_expanded = {
            "segments": [
                {"index": i, "tts_text": sun_seg_431 + " " + base_seg * 2}
                for i in range(4)
            ]
        }
        with mock.patch.object(ds.radar, "collect_candidates", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()):
            sun_ok = ds.generate_daily_script("sunday", dry_run=False, writer=_FakeWriter([sun_draft, sun_expanded]))
        self.assertGreaterEqual(sum(len(s["tts_text"]) for s in sun_ok["segments"]), 3000)

        # Next verify attempt-3 graceful floor (1800 chars) accepts a 2155-char Sunday script cleanly if expansion didn't add enough
        with mock.patch.object(ds.radar, "collect_candidates", return_value=[]), \
                mock.patch.object(ds.qg.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            sun_graceful = ds.generate_daily_script(
                "sunday", dry_run=False,
                writer=_FakeWriter([sun_draft, no_gain, sun_draft, no_gain, sun_draft, no_gain]),
            )
        sun_total = sum(len(s["tts_text"]) for s in sun_graceful["segments"])
        self.assertGreaterEqual(sun_total, 1800)
        self.assertLess(sun_total, 3000)

        # Verify ALL 7 days + budget_gadget have graceful_floor < min_chars and well above 30s/60s duration floors
        for slot in (*ds.DAY_ORDER, "budget_gadget"):
            mc, gf = ds._min_spoken_chars(slot), ds._graceful_floor_chars(slot)
            self.assertLess(gf, mc, slot)
            min_safe = 510 if slot == "budget_gadget" else 1020
            self.assertGreaterEqual(gf, min_safe, slot)


if __name__ == "__main__":
    unittest.main()
