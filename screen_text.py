"""What viewers read while the voice speaks. The voice gets every name and number in Malayalam
letters (tts_text: "സിക്കർ നയൻ എക്സ്"), the screen shows them cleanly (display_text: "Zeekr 9X").

display_text is made from tts_text, so both always say the same.
"""

import re
from difflib import SequenceMatcher

from spoken import LETTER, _patterns, amounts_in_words, decimals, to_digits

# Names that the writer may forget in its list. All of them are sure to mean only this.
KNOWN = {"എഐ": "AI", "ഇവി": "EV", "ഐഫോൺ": "iPhone", "ഐപാഡ്": "iPad", "ആപ്പിൾ": "Apple", "ഗൂഗിൾ": "Google",
         "ജെമിനി": "Gemini", "സാംസങ്": "Samsung", "ഗാലക്സി": "Galaxy", "ആൻഡ്രോയ്ഡ്": "Android",
         "വാട്സാപ്പ്": "WhatsApp", "യൂട്യൂബ്": "YouTube", "ഇൻസ്റ്റഗ്രാം": "Instagram", "ടെസ്‌ല": "Tesla",
         "മോട്ടറോള": "Motorola", "മോട്ടോറോള": "Motorola", "സിക്കർ": "Zeekr", "ഷവോമി": "Xiaomi",
         "മൈക്രോസോഫ്റ്റ്": "Microsoft", "സ്നാപ്ഡ്രാഗൺ": "Snapdragon", "സ്പേസ് എക്സ്": "SpaceX",
         "ചാറ്റ് ജിപിടി": "ChatGPT", "ചാറ്റ്ജിപിടി": "ChatGPT", "ഓപ്പൺ എഐ": "OpenAI", "ഓപ്പൺഎഐ": "OpenAI",
         "എൻവിഡിയ": "Nvidia", "നാസ": "NASA", "വൈഫൈ": "Wi-Fi", "ബിവൈഡി": "BYD", "ബി വൈ ഡി": "BYD"}
UNITS = {"മെഗാ ?ഹെർ?ട്സ്": "MHz", "ഗിഗാ ?ഹെർ?ട്സ്": "GHz", "കിലോ ?ഹെർ?ട്സ്": "kHz", "ഹെർ?ട്സ്": "Hz",
         "കിലോ ?വാട്ട് ?അവർ": "kWh", "കിലോ ?വാട്ട്": "kW", "വാട്ട്": "W", "മെഗാ ?പിക്സൽ": "MP",
         "ജി\\.? ?ബി": "GB", "ടി\\.? ?ബി": "TB", "എം\\.? ?ബി": "MB", "എം ?എ ?എച്ച്": "mAh", "എംഎച്ച്": "mAh",
         "മില്ല[ിീ] ?മീറ്റർ": "mm", "നാനോ ?മീറ്റർ": "nm", "എഫ് ?പി ?എസ്": "fps", "ജി": "G", "കെ": "K",
         "കിലോമീറ്റർ പെർ അവർ": " km/h"}
SUFFIXES = {"എക്സ്": "X", "പ്രോ": " Pro", "പ്ലസ്": " Plus", "അൾട്രാ?": " Ultra", "മാക്സ്": " Max",
            "മിനി": " mini", "എലൈറ്റ്": " Elite", "എലീറ്റ്": " Elite"}
CHILLU = {"ൺ": "ണ", "ൻ": "ന", "ർ": "റ", "ൽ": "ല", "ൾ": "ള", "ം": "മ"}
# The endings that Malayalam adds to a name. Anything else means that it is another word.
ENDING = (r"(?:(?P<plain>്?)|(?P<rest>[യവ]?(?:ി(?:ന്റെ|ൽ|ന്|നെ|നും|നു|നേ|ലെ|ലും|ലേ|ലുള്ള|ലാണ്|നുള്ള|ന്റേ)"
          r"|ു(?:ടെ|ള്ള|മായി|മാ|കൾ)|ും|ാണ്|ാണു|ാ|െ|ോടെ|ോ|്ക്ക്|്ക്കും|്ക്കു)"
          r"[ഀ-ൿ]*|കൾ[ഀ-ൿ]*|ന്റെ|്റ[െേ][ഀ-ൿ]*))")
VOWEL = {"ി": "ഇ", "ു": "ഉ", "ാ": "ആ", "െ": "എ", "ോ": "ഓ"}


def _ending(match: re.Match) -> str:
    """ഗൂഗിളിന്റെ = Google-ന്റെ, മോട്ടറോളയുടെ = Motorola-യുടെ, ഐഫോണും = iPhone-ഉം."""
    rest = match.group("rest") or ""
    if not rest:
        return ""
    if rest[0] in "യവ" and rest[1:2] in ("ു", "ി") and not rest.startswith(("യുടെ", "യുള്ള")):
        rest = rest[1:]
    if rest.startswith(("യും", "വും")) or rest.startswith("ും"):
        return "-ഉം" + rest[rest.index("ം") + 1:]
    if rest.startswith("്റ"):  # ഒലുഫ്സൻ, ഒലുഫ്സന്റെ
        return "-ന" + rest
    if rest[0] == "ി":
        return "-" + rest[1:]
    return "-" + VOWEL.get(rest[0], rest[0]) + rest[1:]


def _word(pattern: str) -> str:
    """The same word with every ending: ഗൂഗിൾ finds ഗൂഗിളിന്റെ too."""
    last = pattern[-1]
    if last in CHILLU:
        pattern = f"{pattern[:-1]}(?:{last}|{CHILLU[last]}(?=[ിുാെോ്]))"
    elif last == "്":
        # സാംസങ് becomes സാംസങ്ങിന്റെ
        pattern = f"{pattern[:-1]}(?:്{pattern[-2]}(?=[ിുാെോ]))?"
    return pattern + ENDING + rf"(?!{LETTER})"


def _short_numbers(text: str, facts: str, numbers: set[str]) -> str:
    """ട്വന്റി സെവൻ = 27, but only for numbers of the source, and not the word ടു of "ടു-സ്റ്റെപ്പ്"."""
    back = _patterns()[2]
    tokens = "|".join(sorted({w for word in back for w in word.split()}, key=len, reverse=True))

    def digits(match):
        words, result = match.group().split(), []
        while words:
            for count in range(len(words), 0, -1):  # the longest number of the source
                number = back.get(" ".join(words[:count]))
                if number in numbers and (int(number) > 2 or count > 1):
                    result.append(number)
                    break
            else:
                count = 1
                result.append(words[0])
            words = words[count:]
        return " ".join(result)

    text = re.sub(r"(?<![\d.,])0 ടു (?=\d)", "0–", decimals(to_digits(text, facts)))
    for word in sorted((w for w in back if back[w] in numbers and int(back[w]) > 2),
                       key=len, reverse=True):  # സെവനും, സെവന്റെ
        text = re.sub(rf"(?<!{LETTER}){_word(word)}",
                      lambda m, word=word: back[word] + _ending(m) if m.group("rest") else m.group(), text)
    return re.sub(rf"(?<!{LETTER})(?:{tokens})(?:\s(?:{tokens}))*(?!{LETTER})", digits, text)


def to_screen(text: str, facts: str = "", names: list[tuple[str, str]] = ()) -> str:
    """names: pairs of (English spelling, the same name in Malayalam letters)."""
    numbers = {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", facts)}
    source = facts.casefold()
    text = _short_numbers(text, facts, numbers)
    pairs = dict(KNOWN)
    for screen, said in names:
        screen, said = " ".join(screen.split()), _short_numbers(" ".join(said.split()), facts, numbers)
        latin = re.findall(r"[a-z]+", screen.casefold())
        # A wrong pair would show another name than the voice says, so the source must know it.
        if latin and all(word in source for word in latin) and len(said) > 1 \
                and re.fullmatch(r"[ഀ-ൿ‌‍\d .,+-]+", said) and re.search(LETTER, said) \
                and not re.search(LETTER, screen) \
                and set(re.findall(r"\d+", said)) <= set(re.findall(r"\d+", screen)):
            pairs[said] = screen
    for said, screen in sorted(pairs.items(), key=lambda pair: -len(pair[0])):
        text = re.sub(rf"(?<!{LETTER})(?<![\d-]){_word(re.escape(said))}",
                      lambda m, screen=screen: screen + _ending(m), text)
    number = r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)[ -]?"
    for unit, short in UNITS.items():
        text = re.sub(number + _word(unit), lambda m, short=short: m.group(1) + short + _ending(m), text)
    for word, short in SUFFIXES.items():
        text = re.sub(rf"(?<=\d) ?{_word(word)}",
                      lambda m, short=short: short + _ending(m), text)
        text = re.sub(rf"(?<=\d (?:Pro|Max)) {_word(word)}",
                      lambda m, short=short: " " + short.strip() + _ending(m), text)
    if re.search(r"\bL\d\b", facts):
        text = re.sub(r"(?:ലെവൽ|എൽ)[ -]?([2-5])(?!\d)", r"L\1", text)
    return text


def spoken_pieces(captions: list[str], tts_text: str) -> list[str]:
    """The part of the spoken text that belongs to each caption, so that "120Hz" stays on the
    screen as long as the voice needs for "വൺ ട്വന്റി ഹെർട്സ്"."""
    shown = " ".join(captions)
    blocks = SequenceMatcher(None, shown, tts_text, autojunk=False).get_opcodes()

    def place(index):
        for _, a, b, c, d in blocks:
            if a <= index < b:
                return c + round((index - a) / (b - a) * (d - c))
        return len(tts_text)

    edges, position = [0], 0
    for caption in captions[:-1]:
        position += len(caption) + 1
        edges.append(max(edges[-1], place(position)))
    edges.append(len(tts_text))
    return [amounts_in_words(tts_text[a:b].strip()) for a, b in zip(edges, edges[1:])]
