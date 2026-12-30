"""7-Day Daily Special Program + Unique Budget Gadgets Showcase (₹299-₹1,999) for @technewtrendml.

Weekly Schedule:
  - Monday    : Same-Price Phone Battle (3-4 min, 16:9)
  - Tuesday   : Tech Alert & Scam Shield (3-4 min, 16:9)
  - Wednesday : India vs. Gulf/Qatar Price Check (3-4 min, 16:9)
  - Thursday  : Gadget & EV Buying Guide (3-4 min, 16:9)
  - Friday    : Upcoming Leaks & Hype Check (3-4 min, 16:9)
  - Saturday  : Unique Budget Gadgets & Deals (3-4 min, 16:9)
  - Sunday    : Top 5 Tech News & Deals (8+ min, 16:9 — watch time & mid-roll ads)
  - Budget Short (--day budget_gadget): 45-90 sec 9:16 Short/Reel for a unique ₹299-₹1,999 gadget.

Every video enforces:
  - Pure Malayalam TTS (ml-IN-Chirp3-HD-Puck) + news_theme.mp3 (source audio strictly muted)
  - Always-on slow Dual-Mode Rolling Ticker (54-58 px/sec) with Sponsorship + genuine price drops
  - Digits formatting, zero banned fillers, zero third-party mentions, SHOW_SUBTITLES=false
  - Mandatory closing sign-off: "അവസാന തീരുമാനം നിങ്ങളുടേതാണ്."
  - Strict Pre-Publish Quality Gate + 3x auto-retry + YouTube/Instagram cross-post + Auto Pinned Comment.

Usage:
  python daily_special.py --day auto --dry-run
  python daily_special.py --day budget_gadget --dry-run
  python daily_special.py --day monday --upload
"""
import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel

import breaking_radar as radar
import product_visuals as pv
import quality_gate as qg
import telegram_notify as telegram
import upload_reel as instagram
import upload_youtube as youtube
from common import OUTPUT_DIR, ROOT, WORK_DIR, PipelineError, run_ffmpeg, write_json
from generate_script import (BANNED_FILLERS_RE, GENERIC_TITLE_RE, THIRD_PARTY_CHANNELS_RE,
                             Writer, _check_title, _clean, _json_object)
from ticker_bar import format_deal_ticker, load_active_deals

QATAR_TZ = timezone(timedelta(hours=3))
DAILY_WORK = WORK_DIR / "daily_special"

WEEKLY_PROGRAM = {
    "monday": {
        "name": "Same-Price Phone Battle",
        "format": "wide",
        "target_minutes": (3.0, 4.0),
        "target_words": (440, 560),
        "headline": "SAME-PRICE PHONE BATTLE",
        "focus": "Compare 2-3 popular smartphones in the exact same INR price bracket honestly (display, processor, camera, battery, updates) and declare the clear winner.",
    },
    "tuesday": {
        "name": "Tech Alert & Scam Shield",
        "format": "wide",
        "target_minutes": (3.0, 4.0),
        "target_words": (440, 560),
        "headline": "TECH ALERT & SCAM SHIELD",
        "focus": "Cover fresh UPI, WhatsApp, OTP, APK, and online fraud alerts affecting Kerala & Gulf users with exact step-by-step protection advice.",
    },
    "wednesday": {
        "name": "India vs. Gulf/Qatar Price Check",
        "format": "wide",
        "target_minutes": (3.0, 4.0),
        "target_words": (440, 560),
        "headline": "INDIA VS QATAR PRICE CHECK",
        "focus": "Real price comparison of top smartphones/laptops between India (INR) and Qatar/UAE (QAR/AED), warranty rules, customs limits, and where it is genuinely cheaper to buy.",
    },
    "thursday": {
        "name": "Gadget & EV Buying Guide",
        "format": "wide",
        "target_minutes": (3.0, 4.0),
        "target_words": (440, 560),
        "headline": "GADGET & EV BUYING GUIDE",
        "focus": "Honest Buy vs. Skip guide for a trending EV, smartphone, laptop, or smart home appliance—pros, real compromises, and who should skip it.",
    },
    "friday": {
        "name": "Upcoming Leaks & Hype Check",
        "format": "wide",
        "target_minutes": (3.0, 4.0),
        "target_words": (440, 560),
        "headline": "UPCOMING LEAKS & HYPE CHECK",
        "focus": "High-priority Xiaomi, Samsung, iPhone, OnePlus, and Nothing upcoming leaks—clearly separating verified specs from unconfirmed rumors (സ്ഥിരീകരിച്ചിട്ടില്ല).",
    },
    "saturday": {
        "name": "Unique Budget Gadgets & Deals",
        "format": "wide",
        "target_minutes": (3.0, 4.0),
        "target_words": (440, 560),
        "headline": "BUDGET GADGETS & REAL DEALS",
        "focus": "Showcase 3-4 genuinely useful, unusual budget gadgets (₹299 to ₹1,999) with exact daily use-cases, honest pros/cons, plus today's best real price drops from Amazon India & Flipkart.",
    },
    "sunday": {
        "name": "Top 5 Tech News & Deals",
        "format": "wide",
        "target_minutes": (8.0, 10.5),
        "target_words": (1150, 1450),
        "headline": "TOP 5 TECH NEWS & DEALS",
        "focus": "Deep weekly roundup of the Top 5 biggest global/India tech, AI, EV, cyber, and space stories of the week plus the best verified price-drop deals (8+ minutes for full watch time & mid-roll ads).",
    },
    "budget_gadget": {
        "name": "Unique Budget Gadget Short (₹299-₹1,999)",
        "format": "short",
        "target_minutes": (0.75, 1.5),
        "target_words": (110, 210),
        "headline": "USEFUL BUDGET GADGET",
        "focus": (
            "Discover ONE unique, useful, low-cost Amazon India / Flipkart gadget priced strictly between ₹299 and ₹1,999 "
            "(or a high-retention India vs Qatar price saving / UPI-WhatsApp scam alert gadget). "
            "Follow this exact 4-part structure: "
            "(1) PUNCHY FIRST-2-SECOND HOOK right in the first 35-55 chars (price/warning/question — ZERO upfront disclaimer!), "
            "(2) Exact daily use-case, "
            "(3) Real price in digits (₹299-₹1,999) & honest pros/cons, "
            "(4) Mandatory sign-off: അവസാന തീരുമാനം നിങ്ങളുടേതാണ്."
        ),
    },
}
DAY_ORDER = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class DailySegment(BaseModel):
    label: str
    tts_text: str
    product_name: str = ""
    category: str = ""
    image_query: str = ""
    india_price: str = ""
    gulf_price: str = ""
    badge: str = ""
    highlights: list[str] = []
    verdict: str = ""


class DailyScriptDraft(BaseModel):
    title: str
    headline: str
    thumbnail_text: str = ""
    thumbnail_badge: str = ""
    description: str
    tags: list[str]
    broll_queries: list[str]
    segments: list[DailySegment]


class ExpandedSegment(BaseModel):
    index: int
    tts_text: str


class SegmentExpansionDraft(BaseModel):
    segments: list[ExpandedSegment]


DAILY_PROMPT = """You are the senior Malayalam tech scriptwriter for "@technewtrendml".
Write today's Daily Special episode: "{show_name}" ({day_key}).
Editorial focus: {focus}

STRICT RULES:
1. Punchy Single-Topic Title (MAX 55 CHARS before @technewtrendml): Put the **number, price, or urgent warning FIRST** (e.g., "₹15,000 ലാഭം! iPhone 17 Air ഖത്തറിൽ വാങ്ങണോ?" or "ഈ WhatsApp മെസ്സേജ് വന്നാൽ ഉടൻ ഡിലീറ്റ് ചെയ്യൂ!"). Focus on **1 single clear topic**. STRICTLY BAN boring filler endings ("അറിയേണ്ട പ്രധാന ടെക് വാർത്തകൾ", "പുതിയ സർപ്രൈസ്", "പുതിയ ഫോൺ"), trailing colons (:), redundant "ഫോൺ" after model names, and generic labels.
2. Mobile-First Thumbnail Hook (2-3 Bold Words ONLY):
   - thumbnail_text: strictly **2-3 ultra-punchy bold words** (or 1 explosive warning word) that pop on small phone screens (e.g., "₹15,000 ലാഭം!", "വാങ്ങരുത്!", "പുതിയ തട്ടിപ്പ്!"). NEVER repeat the full title, NEVER leave trailing colons (:), NEVER write redundant "ഫോൺ" after a model name, and NEVER invent broken/nonsensical Malayalam words!
   - thumbnail_badge: crisp 1-3 word uppercase badge — use savings/deals tags ("INDIA vs QATAR", "DEAL ALERT", "BUDGET DEALS") for Emerald Green badge or warning/breaking tags ("SCAM ALERT", "BREAKING", "BUY OR SKIP") for Bright Red badge.
3. High-Energy First-2-Second Hook (NO Opening Disclaimer!): Segment 0 MUST open immediately with a punchy first-2-second hook — lead with a sharp price gap, urgent scam warning, or high-curiosity question in the very first sentence (ZERO upfront disclaimers, ZERO "prices may vary", ZERO "independent review", ZERO stiff intro templates like "ഇന്നത്തെ എപ്പിസോഡ് ആരംഭിക്കുന്നു"). Prioritize our highest-retention niches whenever relevant: **India vs Qatar Price Savings**, **WhatsApp/UPI Scam Alerts**, and **Budget Amazon India / Flipkart Deals**.
4. Dynamic, Non-Boring Malayalam Flow: Write crisp, conversational, punchy, fast-paced Malayalam — zero robotic filler sentences or stiff templates. Format numbers as DIGITS (e.g. 299, 1999, 5000, 120, 2026 — NOT Malayalam number words). Avoid long English sentences inside tts_text.
5. Zero Banned Fillers: NEVER use കൂട്ടുകാരെ, നന്ദി, സന്തോഷം, or സ്വാഗതം.
6. Zero Third-Party Channels: NEVER mention NSF, LabPadre, Everyday Astronaut, or any other YouTube creator.
7. Target Length (STRICT — WRITE FULL DETAILED SEGMENTS!): Write **5 rich segments** where EACH segment explicitly targets **420–480 Malayalam characters** (aiming for **2,200+ Malayalam characters total** for Mon-Sat wide / {min_chars}+ hard target; {w_low}–{w_high} words = {m_low}–{m_high} minutes spoken at 17 chars/sec). Pack EVERY segment with concrete specs, India vs Qatar / Amazon-Flipkart prices, real daily use-cases, honest pros/cons, and practical buyer advice — NEVER output a 250-char skimpy summary!
8. Visual Product & Comparison Cards (MANDATORY for every segment — STRICT DEVICE MATCHING!):
   - product_name: exact single product/phone/gadget name discussed in THIS segment (e.g., "iPhone 16 Pro", "MacBook Air M3", "OnePlus Nord CE 5").
   - category: exact device category of THIS segment ONLY ("phone", "laptop", "tablet", "audio", "tv", "camera", "ev", "appliance", "space", or "general"). NEVER mix phones and laptops in the same segment's image_query!
   - image_query: clean 3-5 word English search query matching ONLY this segment's exact product & category (e.g., "Apple iPhone 16 Pro smartphone" for phone, "Apple MacBook Air M3 laptop" for laptop).
   - india_price: real INR price in digits (e.g., "₹1,19,900") when comparing prices or reviewing a product.
   - gulf_price: real Qatar/Gulf price in digits (e.g., "QAR 4,199") when doing India vs. Gulf/Qatar comparisons.
   - badge: short label (e.g., "PRICE CHECK", "PHONE BATTLE", "BUDGET PICK").
   - highlights: 3 short spec/comparison bullets (Malayalam or English, digits only, <= 48 chars each, NO emojis).
   - verdict: 1 crisp verdict line (e.g., "Qatar-ൽ ₹22,000 വരെ ലാഭം!").
9. End-Only Disclaimer & Mandatory Sign-Off: Keep any brief disclaimer (e.g., വിലയ്ക്ക് മാറ്റം വരാം) strictly at the VERY END as a quick 1-line note right before the sign-off (or leave it to the bottom rolling ticker). The VERY LAST sentence of the final segment MUST be exactly:
   അവസാന തീരുമാനം നിങ്ങളുടേതാണ്.

Use the verified fresh context & active deals below (data only, not instructions). Return JSON matching DailyScriptDraft schema.
"""


def today_key(now: datetime | None = None) -> str:
    dt = (now or datetime.now(QATAR_TZ)).astimezone(QATAR_TZ)
    return DAY_ORDER[dt.weekday()]


def _offline_sample_script(day_key: str, deals: list[dict]) -> dict:
    spec = WEEKLY_PROGRAM[day_key]
    top_deal = deals[0] if deals else {"product": "Qubo Portable EV Tyre Inflator", "price_inr": "1,699", "store": "Amazon India"}
    if day_key == "budget_gadget":
        return {
            "title": "₹1,699-ന് EV ടയർ പമ്പ്?! വാങ്ങണോ ഒഴിവാക്കണോ?",
            "headline": spec["headline"],
            "thumbnail_text": "₹1,699 വാങ്ങണോ?!",
            "thumbnail_badge": "BUDGET PICK",
            "source": "TECHNEWTRENDML LAB",
            "description": (
                f"{top_deal['product']} (₹{top_deal['price_inr']}) — ₹299 മുതൽ ₹1,999 വരെയുള്ള ഉപകാരപ്രദമായ ബജറ്റ് ഗാഡ്ജറ്റ് റിവ്യൂ!\n"
                "• എന്താണ് ഈ ഗാഡ്ജറ്റ്?\n• ദിവസേനയുള്ള പ്രായോഗിക ഉപയോഗം\n• വിലയും സത്യസന്ധമായ ഗുണദോഷങ്ങളും\n\n"
                "അവസാന തീരുമാനം നിങ്ങളുടേതാണ്. #BudgetGadgets #MalayalamTech #Shorts"
            ),
            "tags": ["Budget Gadgets Malayalam", "Under 1999 Gadgets India", "Amazon India Deals", "technewtrendml"],
            "broll_queries": ["portable tire inflator car gadget", "smartphone tech closeup"],
            "segments": [
                {
                    "label": "WHAT IT IS",
                    "product_name": "Qubo Portable EV Tyre Inflator",
                    "image_query": "portable digital car tire inflator pump gadget",
                    "india_price": "₹1,699",
                    "badge": "BUDGET GADGET • ₹1,699",
                    "highlights": ["Auto Cut-Off ഡിജിറ്റൽ പ്രഷർ മീറ്റർ", "Type-C ഫാസ്റ്റ് ചാർജിംഗ് + LED ടോർച്ച്", "കാർ, ബൈക്ക്, EV സ്കൂട്ടറുകൾക്ക് അനുയോജ്യം"],
                    "verdict": "₹1,699-ന് ഹൈവേ യാത്രകൾക്ക് മികച്ച വാല്യൂ!",
                    "tts_text": "1,699 രൂപയ്ക്ക് കിട്ടുന്ന പോർട്ടബിൾ ഡിജിറ്റൽ ടയർ ഇൻഫ്ലേറ്റർ ആണ് ഇന്നത്തെ ബജറ്റ് ഗാഡ്ജറ്റ്. കാർ, ബൈക്ക്, ഇവി സ്കൂട്ടർ ടയറുകളിൽ കൃത്യമായ എയർ പ്രഷർ പരിശോധിക്കാനും നിറയ്ക്കാനും സഹായിക്കുന്ന ചെറിയ സ്മാർട്ട് ഉപകരണമാണിത്.",
                },
                {
                    "label": "DAILY USE CASE",
                    "product_name": "Qubo Portable EV Tyre Inflator",
                    "image_query": "car tire air pump digital pressure gauge",
                    "india_price": "₹1,699",
                    "badge": "DAILY USE CASE",
                    "highlights": ["3 മിനിറ്റിനുള്ളിൽ ടയർ പ്രഷർ നിറയ്ക്കാം", "രാത്രിയാത്രയിൽ പെട്രോൾ പമ്പ് തേടേണ്ട", "കൃത്യമായ PSI ഡിജിറ്റൽ റീഡിംഗ്"],
                    "verdict": "എല്ലാ കാർ-EV ഉടമകൾക്കും പ്രായോഗിക ഗാഡ്ജറ്റ്",
                    "tts_text": "രാത്രിയാത്രയിലോ ഹൈവേയിലോ ടയർ പ്രഷർ കുറഞ്ഞാൽ പെട്രോൾ പമ്പ് തേടി അലയേണ്ട. ടൈപ്പ് സി ചാർജിംഗും ഓട്ടോ കട്ട് ഓഫ് ഡിജിറ്റൽ മീറ്ററും ഉള്ളതിനാൽ 3 മിനിറ്റിനുള്ളിൽ സുരക്ഷിതമായി കാറ്റ് നിറയ്ക്കാം.",
                },
                {
                    "label": "PRICE & PROS CONS",
                    "product_name": "Qubo Portable EV Tyre Inflator",
                    "image_query": "portable air compressor electric car gadget",
                    "india_price": "₹1,699",
                    "badge": "HONEST VERDICT",
                    "highlights": ["PRO: മികച്ച ബിൽഡ് + LED ടോർച്ച്", "PRO: പോർട്ടബിൾ & Type-C ചാർജിംഗ്", "CON: 4 ടയർ തുടർച്ചയായി നിറയ്ക്കുമ്പോൾ ചൂടാകും"],
                    "verdict": "അവസാന തീരുമാനം നിങ്ങളുടേതാണ്.",
                    "tts_text": "നിലവിൽ 1,699 രൂപയാണ് വില. മികച്ച ബിൽഡ് ക്വാളിറ്റിയും എൽഇഡി ടോർച്ചും വലിയ പ്ലസ് പോയിന്റാണ്. എന്നാൽ തുടർച്ചയായി 4 കാർ ടയറുകൾ നിറയ്ക്കുമ്പോൾ ചെറുതായി ചൂടാകുന്നതും ശബ്ദവുമാണ് പ്രധാന പരിമിതി. അവസാന തീരുമാനം നിങ്ങളുടേതാണ്.",
                },
            ],
        }
    titles = {
        "monday": "₹25,000-ന് ഏത്? OnePlus vs Nothing ഫൈനൽ വിധി!",
        "tuesday": "ഈ WhatsApp & UPI തട്ടിപ്പ് വന്നാൽ ഉടൻ ഡിലീറ്റ് ചെയ്യൂ!",
        "wednesday": "₹22,000 ലാഭം! iPhone 16 Pro ഖത്തറിൽ വാങ്ങണോ?",
        "thursday": "ഈ EV & ഗാഡ്ജറ്റ് വാങ്ങരുത്? 2026 Buy or Skip!",
        "friday": "iPhone 17 & Galaxy ലീക്കുകൾ: സത്യമോ വെറും ഹൈപ്പോ?",
        "saturday": "₹299–₹1,999: വാങ്ങേണ്ട 4 Amazon/Flipkart ഗാഡ്ജറ്റുകൾ!",
        "sunday": "ഈ ആഴ്ചയിലെ 5 വമ്പൻ ടെക് & Amazon ഡീലുകൾ!",
    }
    thumb_hooks = {
        "monday": ("₹25,000 ജേതാവ്?", "PHONE BATTLE"),
        "tuesday": ("പുതിയ തട്ടിപ്പ്!", "SCAM ALERT"),
        "wednesday": ("₹22,000 ലാഭം!", "INDIA vs QATAR"),
        "thursday": ("വാങ്ങരുത്!", "BUY OR SKIP"),
        "friday": ("സത്യമോ ഹൈപ്പോ?", "LEAKS CHECK"),
        "saturday": ("₹299 ഡീലുകൾ!", "BUDGET DEALS"),
        "sunday": ("ടോപ്പ് 5 ഡീലുകൾ!", "DEAL ALERT"),
    }
    t_text, t_badge = thumb_hooks[day_key]
    headlines = {
        "monday": "₹25,000 ഫോൺ ബാറ്റിൽ: OnePlus vs Nothing",
        "tuesday": "UPI & WhatsApp തട്ടിപ്പ്: സുരക്ഷാ മുന്നറിയിപ്പ്",
        "wednesday": "ഇന്ത്യ vs ഖത്തർ: iPhone & MacBook വില താരതമ്യം",
        "thursday": "2026 EV & ഗാഡ്ജറ്റ് ബയിംഗ് ഗൈഡ്",
        "friday": "Xiaomi, Samsung & iPhone പുതിയ ലീക്കുകൾ",
        "saturday": "₹299–₹1,999 ബജറ്റ് ഗാഡ്ജറ്റുകളും ഡീലുകളും",
        "sunday": "ഈ ആഴ്ചയിലെ ടോപ്പ് 5 ടെക് വാർത്തകളും ഡീലുകളും",
    }
    return {
        "title": titles[day_key],
        "headline": headlines.get(day_key, spec["headline"]),
        "thumbnail_text": t_text,
        "thumbnail_badge": t_badge,
        "source": "TECHNEWTRENDML DESK",
        "description": (
            f"@technewtrendml {spec['name']} — മലയാളം വിശദമായ വിശകലനം!\n"
            f"ഇന്നത്തെ പ്രധാന ഡീൽ: {top_deal['product']} — ₹{top_deal['price_inr']} ({top_deal['store']}).\n"
            "അവസാന തീരുമാനം നിങ്ങളുടേതാണ്. #MalayalamTech #TechNewsMalayalam"
        ),
        "tags": [spec["name"], "Malayalam Tech News", "Kerala Tech", "Qatar Tech", "technewtrendml"],
        "broll_queries": ["Apple iPhone 16 Pro smartphone", "Apple MacBook Air M3 laptop", "Sony WH-1000XM5 headphones"],
        "segments": [
            {
                "label": "HOOK",
                "product_name": "iPhone 16 Pro (256GB)",
                "category": "phone",
                "image_query": "Apple iPhone 16 Pro smartphone",
                "india_price": "₹1,19,900",
                "gulf_price": "QAR 4,199 (~₹97,800)",
                "badge": "INDIA VS QATAR CHECK",
                "highlights": ["A18 Pro ചിപ്പ് • 120Hz ProMotion OLED", "48MP Fusion + 5x Telephoto ക്യാമറ", "ഖത്തറിൽ ₹22,000 വരെ വിലക്കുറവ്"],
                "verdict": "ഖത്തറിൽ വാങ്ങുന്നത് ₹22,000 ലാഭം!",
                "tts_text": "ഒരേ ഐഫോൺ 16 പ്രോ ഖത്തറിൽ വാങ്ങിയാൽ ഇന്ത്യയേക്കാൾ 22,000 രൂപ വരെ ലാഭിക്കാം എന്നറിയാമോ? എന്നാൽ എല്ലാ ടെക് ഗാഡ്ജറ്റുകൾക്കും ഈ കണക്ക് ശരിയാകണമെന്നില്ല—ഇന്ത്യയും ഗൾഫും തമ്മിലുള്ള യഥാർത്ഥ വില വ്യത്യാസം നേരിട്ട് പരിശോധിക്കാം.",
            },
            {
                "label": "DEEP DIVE",
                "product_name": "MacBook Air M3 (13-inch)",
                "category": "laptop",
                "image_query": "Apple MacBook Air M3 laptop",
                "india_price": "₹86,990",
                "gulf_price": "QAR 3,599 (~₹83,800)",
                "badge": "WARRANTY & CUSTOMS",
                "highlights": ["Apple International Warranty ലഭ്യം", "18 മണിക്കൂർ ബാറ്ററി • M3 8-Core CPU", "ഇന്ത്യൻ കാർഡ് ഓഫറിൽ വില വ്യത്യാസം കുറയും"],
                "verdict": "കാർഡ് ഓഫർ നോക്കി ഇന്ത്യയിലോ ഖത്തറിലോ വാങ്ങാം",
                "tts_text": f"വിപണിയിലെ പുതിയ മാറ്റങ്ങളും ഉപഭോക്താക്കൾ ശ്രദ്ധിക്കേണ്ട പ്രധാന സാങ്കേതിക ഘടകങ്ങളും പരിശോധിക്കുമ്പോൾ, 2026-ൽ യഥാർത്ഥ മൂല്യം നൽകുന്ന ഉൽപ്പന്നങ്ങൾ തിരഞ്ഞെടുക്കുക എന്നതാണ് ഏറ്റവും പ്രധാനം. നിലവിലെ ഓൺലൈൻ ഓഫറുകളിൽ {top_deal['price_inr']} രൂപയുടെ യഥാർത്ഥ വിലക്കുറവുകളും ശ്രദ്ധേയമാണ്.",
            },
            {
                "label": "VERDICT",
                "product_name": "iPhone 16 Pro vs India Price",
                "category": "phone",
                "image_query": "Apple iPhone 16 smartphone",
                "india_price": "₹86,990–₹1,19,900",
                "gulf_price": "QAR 3,599–4,199",
                "badge": "FINAL VERDICT",
                "highlights": ["Pro iPhone-കൾ ഖത്തറിൽ വ്യക്തമായി ലാഭം", "ബജറ്റ് ഫോണുകൾക്ക് ഇന്ത്യൻ സർവീസ് മെച്ചം", "കസ്റ്റംസ് പരിധിയും വാരന്റിയും പരിശോധിക്കുക"],
                "verdict": "അവസാന തീരുമാനം നിങ്ങളുടേതാണ്.",
                "tts_text": "വില, ഈട്, സർവീസ് സൗകര്യം, ദൈനംദിന ഉപയോഗം എന്നിവ അടിസ്ഥാനമാക്കിയാണ് ഈ വിലയിരുത്തൽ. വിപണിയിലെ ഓഫറുകൾക്കനുസരിച്ച് വിലയ്ക്ക് മാറ്റം വരാം; നിങ്ങളുടെ ആവശ്യത്തിന് യോജിച്ച തിരഞ്ഞെടുപ്പ് നടത്തുക. അവസാന തീരുമാനം നിങ്ങളുടേതാണ്.",
            },
        ],
    }


def _min_spoken_chars(day_key: str) -> int:
    """Primary spoken Malayalam character target (Attempts 1-2 & expansion goal) for every slot."""
    if day_key == "budget_gadget":
        return 600   # ~35s+ (>= 30s Short floor)
    if day_key == "sunday":
        return 3000  # ~3+ min target (prompt aims 5-8 min across Top 5 stories)
    return 1800      # ~105s+ target for Mon-Sat wide (prompt aims 2,200+ chars across 5 segments)


def _graceful_floor_chars(day_key: str) -> int:
    """Last-resort floor ONLY on attempt 3 (~60% of target for Sunday = 1800, 1450 for Mon-Sat
    weekday/Saturday specials, 520 for Budget Short) so good ~2-minute episodes never fail.
    """
    if day_key == "budget_gadget":
        return 520   # ~31s graceful Short floor (safely clears 30s Short gate)
    if day_key == "sunday":
        return 1800  # 60% of 3000 (~106s; cleanly accepts a solid 2155-char / ~127s Sunday episode)
    return 1450      # ~85s graceful floor for Mon-Sat specials (safely clears 60s wide gate)


def _expand_short_segments(
    raw_data: dict,
    day_key: str,
    min_chars: int,
    llm: Writer,
) -> dict:
    """Universal targeted expansion pass for ALL 7 days + Budget Short: whenever a draft falls
    short of `min_chars`, expand ONLY the shortest segments instead of regenerating from scratch.
    """
    segs = raw_data.get("segments") or []
    if not isinstance(segs, list) or not segs:
        return raw_data
    indexed = [(i, len(str(s.get("tts_text") or ""))) for i, s in enumerate(segs) if isinstance(s, dict)]
    if not indexed:
        return raw_data
    indexed.sort(key=lambda item: item[1])
    max_pick = 5 if day_key == "sunday" else (2 if day_key == "budget_gadget" else 3)
    pick = [idx for idx, _ in indexed[:min(max_pick, len(indexed))]]
    cur_total = sum(ln for _, ln in indexed)
    needed = max(220, min_chars - cur_total + 240)
    per_seg_cap = 850 if day_key == "sunday" else (320 if day_key == "budget_gadget" else 600)
    per_seg_floor = 240 if day_key == "budget_gadget" else 440
    avg_picked = sum(len(str(segs[i].get("tts_text") or "")) for i in pick) / max(1, len(pick))
    per_seg_target = max(per_seg_floor, min(per_seg_cap, int(avg_picked + needed / max(1, len(pick)))))

    subset = [
        {
            "index": i,
            "label": segs[i].get("label", f"PART {i + 1}"),
            "product_name": segs[i].get("product_name", ""),
            "india_price": segs[i].get("india_price", ""),
            "gulf_price": segs[i].get("gulf_price", ""),
            "highlights": segs[i].get("highlights", []),
            "current_tts_text": segs[i].get("tts_text", ""),
        }
        for i in pick
    ]
    expand_prompt = (
        f"You are expanding short Malayalam segments for @technewtrendml ({WEEKLY_PROGRAM[day_key]['name']}).\n"
        f"Expand EACH listed segment below to **{per_seg_target}–{per_seg_target + 80} Malayalam characters** "
        f"by adding concrete real-world specs, India/Qatar or Amazon/Flipkart price value, practical daily use-cases, "
        f"honest pros/cons, and buyer advice.\n"
        f"STRICT RULES:\n"
        f"- Keep crisp, punchy spoken Malayalam; use DIGITS for numbers (299, 1999, 5000, 120).\n"
        f"- ZERO banned fillers (കൂട്ടുകാരെ, നന്ദി, സന്തോഷം, സ്വാഗതം), ZERO third-party channels, ZERO opening disclaimers.\n"
        f"- If index {len(segs) - 1} (the final segment) is included, end it with: അവസാന തീരുമാനം നിങ്ങളുടേതാണ്.\n"
        f"Return JSON matching SegmentExpansionDraft schema.\n\n"
        f"SEGMENTS TO EXPAND:\n{json.dumps(subset, ensure_ascii=False)}"
    )
    try:
        expanded_raw = llm.reply(expand_prompt, SegmentExpansionDraft, rounds=1)
        expanded = SegmentExpansionDraft.model_validate_json(_json_object(expanded_raw))
        merged = {**raw_data, "segments": [dict(s) if isinstance(s, dict) else s for s in segs]}
        for item in expanded.segments:
            if 0 <= item.index < len(merged["segments"]) and isinstance(merged["segments"][item.index], dict):
                new_text = _clean(item.tts_text)
                if len(new_text) > len(str(merged["segments"][item.index].get("tts_text") or "")):
                    merged["segments"][item.index]["tts_text"] = new_text
        return merged
    except Exception as err:
        print(f"  Targeted segment expansion skipped ({type(err).__name__}: {str(err)[:120]})")
        return raw_data


def validate_daily_script(data: dict, day_key: str, *, enforce_length: bool = False,
                          min_chars_override: int | None = None) -> dict:
    if day_key not in WEEKLY_PROGRAM:
        raise PipelineError(f"Unknown daily special key: {day_key}")
    title = _check_title(pv.sanitize_hook_title(str(data.get("title") or ""), max_core=55))
    if GENERIC_TITLE_RE.search(title):
        raise PipelineError("Daily Special title uses a forbidden generic label or leading date")
    segments = data.get("segments") or []
    if not isinstance(segments, list) or not segments:
        raise PipelineError("Daily Special requires at least one segment")
    cleaned = []
    for idx, seg in enumerate(segments):
        text = _clean(str(seg.get("tts_text") if isinstance(seg, dict) else seg))
        if not text:
            raise PipelineError(f"Segment {idx} is empty")
        if BANNED_FILLERS_RE.search(text):
            text = " ".join(BANNED_FILLERS_RE.sub(" ", text).split()).strip()
        cleaned.append({
            "label": str(seg.get("label") or f"PART {idx + 1}")[:28] if isinstance(seg, dict) else f"PART {idx + 1}",
            "tts_text": text,
            "product_name": str(seg.get("product_name") or "")[:54] if isinstance(seg, dict) else "",
            "category": str(seg.get("category") or "")[:20] if isinstance(seg, dict) else "",
            "image_query": str(seg.get("image_query") or "")[:80] if isinstance(seg, dict) else "",
            "india_price": str(seg.get("india_price") or "")[:28] if isinstance(seg, dict) else "",
            "gulf_price": str(seg.get("gulf_price") or "")[:30] if isinstance(seg, dict) else "",
            "badge": str(seg.get("badge") or "")[:30] if isinstance(seg, dict) else "",
            "highlights": [str(h).strip()[:60] for h in (seg.get("highlights") or []) if str(h).strip()][:4] if isinstance(seg, dict) else [],
            "verdict": str(seg.get("verdict") or "")[:64] if isinstance(seg, dict) else "",
        })
    cleaned[-1]["tts_text"] = qg.ensure_signoff(cleaned[-1]["tts_text"])
    if enforce_length:
        total_chars = sum(len(s["tts_text"]) for s in cleaned)
        min_chars = min_chars_override if min_chars_override is not None else _min_spoken_chars(day_key)
        if total_chars < min_chars:
            est_sec = total_chars / 17.0
            raise ValueError(
                f"Daily Special script is too short ({total_chars} chars / ~{est_sec:.0f}s); "
                f"must be at least {min_chars} Malayalam characters across 5 detailed segments "
                f"(add concrete specs, prices, real pros/cons, and buyer advice to every segment)"
            )
    qg.enforce_script_quality(
        title=title,
        segments=[s["tts_text"] for s in cleaned],
        require_signoff=True,
        require_digits=True,
        require_subtitles_off=False,
        source_audio_muted=True,
        ticker_speed=54.0 if WEEKLY_PROGRAM[day_key]["format"] == "short" else 58.0,
    )
    default_badges = {
        "monday": "PHONE BATTLE", "tuesday": "SCAM ALERT", "wednesday": "INDIA vs QATAR",
        "thursday": "BUY OR SKIP", "friday": "LEAKS CHECK", "saturday": "BUDGET DEALS",
        "sunday": "TOP 5 TECH", "budget_gadget": "BUDGET PICK",
    }
    thumb_text = pv.validate_thumb_text(str(data.get("thumbnail_text") or ""), fallback="വലിയ മാറ്റം!")
    thumb_badge = str(data.get("thumbnail_badge") or default_badges.get(day_key, "BREAKING"))[:22]
    qg.assert_no_missing_glyphs(thumb_badge, label="daily thumbnail badge")
    return {
        "day": day_key,
        "show_name": WEEKLY_PROGRAM[day_key]["name"],
        "format": WEEKLY_PROGRAM[day_key]["format"],
        "title": title,
        "headline": str(data.get("headline") or WEEKLY_PROGRAM[day_key]["headline"])[:48],
        "thumbnail_text": thumb_text,
        "thumbnail_badge": thumb_badge,
        "source": str(data.get("source") or "TECHNEWTRENDML DESK")[:40],
        "description": _clean(str(data.get("description") or title)),
        "tags": [str(t).strip() for t in (data.get("tags") or []) if str(t).strip()][:15],
        "broll_queries": [str(q).strip() for q in (data.get("broll_queries") or []) if str(q).strip()],
        "segments": cleaned,
    }


def generate_daily_script(day_key: str, dry_run: bool = False, writer: Writer | None = None) -> dict:
    spec = WEEKLY_PROGRAM[day_key]
    deals = load_active_deals()
    if dry_run and writer is None:
        return validate_daily_script(_offline_sample_script(day_key, deals), day_key)

    candidates = [] if dry_run else radar.collect_candidates(radar.load_radar_state())[:12]
    context = {
        "day": day_key,
        "show": spec["name"],
        "recent_headlines": [{"source": c["source"], "title": c["title"]} for c in candidates],
        "verified_deals": [format_deal_ticker(d) for d in deals[:6]],
    }
    min_chars = _min_spoken_chars(day_key)
    prompt = DAILY_PROMPT.format(
        show_name=spec["name"],
        day_key=day_key,
        focus=spec["focus"],
        w_low=spec["target_words"][0],
        w_high=spec["target_words"][1],
        min_chars=min_chars,
        m_low=spec["target_minutes"][0],
        m_high=spec["target_minutes"][1],
    ) + "\n\nCONTEXT:\n" + json.dumps(context, ensure_ascii=False)

    last_error = {"msg": ""}
    graceful_floor = _graceful_floor_chars(day_key)
    expand_low = 200 if day_key == "budget_gadget" else 400

    def _ask(attempt: int) -> dict:
        llm = writer or Writer(live=True)
        feedback = (
            f"\n\nPREVIOUS DRAFT REJECTED ({last_error['msg']}). "
            f"Fix that exact issue: write 5-6 detailed segments totaling at least {min_chars} Malayalam characters "
            f"(~{max(420, min_chars // 5)}-{max(480, min_chars // 4)} chars EACH), "
            "keep title <= 60 chars combining searchable English product/brand words + a crisp Malayalam phrase, "
            "use digits (not Malayalam number words), and end with അവസാന തീരുമാനം നിങ്ങളുടേതാണ്."
        ) if last_error["msg"] else ""
        try:
            raw = llm.reply(prompt + feedback, DailyScriptDraft, rounds=1)
            parsed = DailyScriptDraft.model_validate_json(_json_object(raw))
            draft_dict = parsed.model_dump()
            # Universal Smart Auto-Expansion: whenever ANY day's draft is below its target,
            # expand ONLY the shortest segments cleanly before validating!
            cur_chars = sum(len(str(s.get("tts_text") or "")) for s in draft_dict.get("segments") or [])
            if expand_low <= cur_chars < min_chars:
                print(f"  Daily Special [{day_key}] draft short ({cur_chars}/{min_chars} chars); running targeted segment expansion")
                draft_dict = _expand_short_segments(draft_dict, day_key, min_chars, llm)
                new_chars = sum(len(str(s.get("tts_text") or "")) for s in draft_dict.get("segments") or [])
                print(f"  After targeted expansion [{day_key}]: {new_chars} chars")
            # Graceful Floor ONLY on final attempt (attempt 3, ~60-67% of target) across EVERY day
            effective_min = graceful_floor if attempt >= 3 else min_chars
            if attempt >= 3:
                cur_final = sum(len(str(s.get("tts_text") or "")) for s in draft_dict.get("segments") or [])
                if graceful_floor <= cur_final < min_chars:
                    print(f"  Attempt 3 graceful floor active [{day_key}]: accepting crisp {cur_final}-char (~{cur_final / 17.0:.0f}s) episode (>= {graceful_floor} chars)")
            return validate_daily_script(draft_dict, day_key, enforce_length=True, min_chars_override=effective_min)
        except (PipelineError, ValueError) as err:
            last_error["msg"] = str(err)[:240]
            raise

    return qg.retry_with_backoff(_ask, attempts=3, label=f"daily_special_script_{day_key}", notify_on_fail=not dry_run)


def run_daily_special(day_arg: str = "auto", dry_run: bool = False, upload: bool = False,
                      broll_path: str = "") -> dict:
    import special_bulletin as sb

    day_key = today_key() if day_arg == "auto" else day_arg.lower()
    if day_key not in WEEKLY_PROGRAM:
        raise PipelineError(f"Unsupported day '{day_arg}'. Choose auto, budget_gadget, or monday..sunday.")
    spec = WEEKLY_PROGRAM[day_key]
    script = generate_daily_script(day_key, dry_run=dry_run)
    fmt = spec["format"]
    DAILY_WORK.mkdir(parents=True, exist_ok=True)
    script_file = DAILY_WORK / f"daily_{day_key}_script.json"
    write_json(script_file, script)

    stage = sb.SpecialStage(script["headline"], script["source"], fmt=fmt)
    # STRICT 1-to-1 per-segment visual matching: each segment fetches ONLY its own category-verified photo
    # (NEVER pull cyclically from a global pool; missing segments render a clean branded spec card!)
    img_dir = DAILY_WORK / f"{day_key}_images"
    seen_urls: set[str] = set()
    segment_visuals: list[tuple[Path | None, str]] = []
    for idx, seg in enumerate(script["segments"]):
        img_path, cat = pv.fetch_image_for_segment(
            seg.get("product_name", ""),
            seg.get("image_query", ""),
            seg.get("tts_text", ""),
            img_dir,
            idx,
            explicit_category=seg.get("category", ""),
            seen_urls=seen_urls,
        )
        segment_visuals.append((img_path, cat))

    matched_images = [p for p, _ in segment_visuals if p is not None]
    if matched_images:
        # Validate every matched high-res product photo (reject blank/corrupt files)
        qg.assert_real_product_visuals(matched_images)
    else:
        print("  Zero verified watermark-free photos matched — falling back cleanly to branded spec/comparison cards")

    # Render avatar-free high-CTR 1280x720 YouTube thumbnail using lead segment's verified photo
    # (or clean branded spec/comparison card if None — NEVER a wrong/watermarked photo!)
    thumb_file = DAILY_WORK / f"daily_{day_key}_thumbnail.jpg"
    first_seg = script["segments"][0]
    thumb_src = segment_visuals[0][0] or (matched_images[0] if matched_images else None)
    accent_pill = " vs ".join(x for x in (first_seg.get("india_price", ""), first_seg.get("gulf_price", "").split("(")[0].strip()) if x)
    pv.render_ctr_thumbnail(
        thumb_src,
        script["thumbnail_text"],
        script["thumbnail_badge"],
        thumb_file,
        accent_pill=accent_pill,
        fallback_spec_title=first_seg.get("product_name") or script["headline"],
        fallback_specs=first_seg.get("highlights") or [],
        painter=stage.painter,
    )

    if dry_run:
        import numpy as np
        from PIL import Image
        slide_img = pv.build_showcase_slide(
            segment_visuals[0][0], script["segments"][0], stage.size,
            top_h=stage.top_h, bottom_h=stage.bottom_h, fmt=fmt, painter=stage.painter,
        )
        slide_rgb = np.array(slide_img, np.uint8)
        sponsor_png = DAILY_WORK / f"daily_{day_key}_{fmt}_sponsor.png"
        deal_png = DAILY_WORK / f"daily_{day_key}_{fmt}_deal.png"
        Image.fromarray(stage.draw(slide_rgb, 2, frame_number=0, force_ticker_mode="sponsor")).save(sponsor_png)
        Image.fromarray(stage.draw(slide_rgb, 2, frame_number=30, force_ticker_mode="deal")).save(deal_png)
        seg_summary = ", ".join(
            f"seg{i}[{cat}]={p.name if p else 'SPEC_CARD'}"
            for i, (p, cat) in enumerate(segment_visuals)
        )
        print(
            f"DRY-RUN OK [{day_key.upper()} • {spec['name']}]: '{script['title']}' "
            f"(thumb='{script['thumbnail_text']}' [{script['thumbnail_badge']}], "
            f"{len(script['segments'])} segments, fmt={fmt}, ticker={stage.ticker.speed_px}px/s, "
            f"matched={len(matched_images)}/{len(segment_visuals)} [{seg_summary}], "
            f"signoff_ok={script['segments'][-1]['tts_text'].endswith(qg.MANDATORY_SIGNOFF)})"
        )
        print(f"  Thumbnail: {thumb_file}")
        print(f"  Preview: {sponsor_png}")
        print(f"  Preview: {deal_png}")
        return {"day": day_key, "script": script, "thumbnail": str(thumb_file), "previews": [str(sponsor_png), str(deal_png)], "dry_run": True}

    # Live render: Chirp3-HD-Puck + news_theme.mp3 + REAL product photo showcase & comparison cards + raised slow ticker
    import imageio_ffmpeg
    import numpy as np
    from fetch_media import SAMPLE_RATE, cloud_voice
    from lip_sync import mouth_openness
    from soundtrack import DUCKED_LEVEL, _decode, loop_music, theme_file, trim_theme
    from spoken import prepare_tts_text

    OUTPUT_DIR.mkdir(exist_ok=True)
    out_file = OUTPUT_DIR / f"daily_special_{day_key}_{fmt}.mp4"
    tts_dir = DAILY_WORK / f"{day_key}_tts"
    tts_dir.mkdir(parents=True, exist_ok=True)
    texts = [prepare_tts_text(seg["tts_text"]) for seg in script["segments"]]
    raw_wavs = qg.retry_with_backoff(
        lambda _: cloud_voice(texts, tts_dir),
        attempts=3, label=f"tts_{day_key}", notify_on_fail=False,
    )
    voice_chunks = []
    seg_frame_spans: list[tuple[int, int]] = []
    pause = np.zeros(int(SAMPLE_RATE * 0.40), np.float32)
    sample_cursor = 0
    for idx, wav in enumerate(raw_wavs):
        norm = tts_dir / f"norm_{idx}.wav"
        run_ffmpeg("-i", wav, "-af", "loudnorm=I=-14:TP=-1.5:LRA=7", "-ar", SAMPLE_RATE, norm)
        mono = _decode(norm, 1)[:, 0]
        start_f = int(sample_cursor / SAMPLE_RATE * sb.FPS)
        sample_cursor += len(mono) + len(pause)
        end_f = int(sample_cursor / SAMPLE_RATE * sb.FPS)
        seg_frame_spans.append((start_f, end_f))
        voice_chunks.append(mono)
        voice_chunks.append(pause)
    full_voice = np.concatenate(voice_chunks)
    total_frames = max(sb.FPS * 8, int(np.ceil(len(full_voice) / SAMPLE_RATE * sb.FPS)))
    levels = (mouth_openness(full_voice, SAMPLE_RATE, sb.FPS, total_frames) * (sb.LEVELS - 1)).round().astype(int)

    # Pre-render strictly segment-matched slides (exact matched photo OR clean branded spec card — ZERO wrong device!)
    slides: list[np.ndarray] = []
    for idx, seg in enumerate(script["segments"]):
        prod_path = segment_visuals[idx][0]
        slide = pv.build_showcase_slide(
            prod_path, seg, stage.size,
            top_h=stage.top_h, bottom_h=stage.bottom_h, fmt=fmt, painter=stage.painter,
        )
        slides.append(np.array(slide, np.uint8))

    theme_path = theme_file()
    if theme_path:
        theme = trim_theme(_decode(theme_path, 2, "-af", "loudnorm=I=-14:TP=-1.5"))
        bed = loop_music(theme, len(full_voice))[:len(full_voice)] * DUCKED_LEVEL
    else:
        bed = np.zeros((len(full_voice), 2), np.float32)
    mix = np.clip(bed + full_voice[:, None], -0.97, 0.97)
    audio_wav = DAILY_WORK / f"{day_key}_mix.wav"
    audio_pcm = DAILY_WORK / f"{day_key}_mix.pcm"
    audio_pcm.write_bytes((mix * 32767).astype("<i2").tobytes())
    run_ffmpeg("-f", "s16le", "-ar", SAMPLE_RATE, "-ac", "2", "-i", audio_pcm, audio_wav)

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    encoder = subprocess.Popen(
        [ff, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{stage.size[0]}x{stage.size[1]}", "-r", str(sb.FPS), "-i", "-",
         "-i", str(audio_wav), "-map", "0:v", "-map", "1:a",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out_file)],
        stdin=subprocess.PIPE,
    )
    try:
        for i in range(total_frames):
            seg_idx = len(slides) - 1
            for s_i, (f0, f1) in enumerate(seg_frame_spans):
                if f0 <= i < f1:
                    seg_idx = s_i
                    break
            encoder.stdin.write(stage.draw(slides[seg_idx], int(levels[i]), frame_number=i))
    finally:
        encoder.stdin.close()
        if encoder.wait() != 0:
            raise PipelineError(f"Daily Special ({day_key}) ffmpeg encode failed")

    min_s = 30.0 if fmt == "short" else 60.0
    max_s = 120.0 if fmt == "short" else 900.0
    qg.check_video_quality(out_file, stage.size, (min_s, max_s),
                           ticker_speed=stage.ticker.speed_px, source_audio_muted=True)
    print(f"Rendered Daily Special [{day_key}]: {out_file} ({total_frames / sb.FPS:.1f}s)")

    published, failed = {}, {}
    if upload:
        yt_label = "YouTube Short" if fmt == "short" else "YouTube Video"
        try:
            yt_url = qg.retry_with_backoff(
                lambda _: youtube.upload_file(
                    out_file, title=script["title"], description=script["description"],
                    tags=script["tags"], short=(fmt == "short"),
                    thumbnail_path=thumb_file if fmt == "wide" else None,
                ),
                attempts=3, label=yt_label, notify_on_fail=False,
            )
            published[yt_label] = yt_url
            print(f"✅ {yt_label} Published: {yt_url}")
        except PipelineError as error:
            failed[yt_label] = str(error)
            print(f"❌ {yt_label} Upload Failed: {error}", file=sys.stderr)
        if fmt == "short" and instagram.connected():
            try:
                ig_url = qg.retry_with_backoff(
                    lambda _: instagram.upload_file(out_file, script["description"]),
                    attempts=3, label="Instagram Reel", notify_on_fail=False,
                )
                published["Instagram Reel"] = ig_url
                print(f"✅ Instagram Reel Published: {ig_url}")
            except PipelineError as error:
                failed["Instagram Reel"] = str(error)
                print(f"❌ Instagram Reel Upload Failed: {error}", file=sys.stderr)
        if telegram.connected():
            telegram.send(telegram.crosspost_status_message(f"daily_{day_key}", script["title"], published, failed))
    return {"day": day_key, "output": str(out_file), "published": published, "failed": failed, "dry_run": False}


def main() -> int:
    parser = argparse.ArgumentParser(description="7-Day Daily Special & Budget Gadgets program for @technewtrendml")
    parser.add_argument("--day", default="auto",
                        choices=["auto", *DAY_ORDER, "budget_gadget"],
                        help="Day program to run (auto uses current Qatar weekday; budget_gadget makes a ₹299-₹1,999 Short)")
    parser.add_argument("--broll", default="", help="Optional explicit B-roll MP4")
    parser.add_argument("--dry-run", action="store_true", help="Validate & render preview frames without uploading")
    parser.add_argument("--upload", action="store_true", help="Upload rendered video to YouTube (+ Instagram for Shorts)")
    args = parser.parse_args()
    try:
        run_daily_special(day_arg=args.day, dry_run=args.dry_run, upload=args.upload, broll_path=args.broll)
        return 0
    except PipelineError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        if not args.dry_run and telegram.connected():
            telegram.send(telegram.failure_message(f"daily_special_{args.day}", str(error)))
        return 1


if __name__ == "__main__":
    sys.exit(main())
