"""How numbers are spoken: model names and technical data in English ("നയൻ എക്സ്", "വൺ ട്വന്റി
ഹെർട്സ്"), written in Malayalam letters. Prices, dates and ordinary counts stay as they are.

The writer gives technical data in digits, so that they can be compared with the source first:
  text = to_digits(text, facts)    # before the check
  text = to_english(text, facts)   # after the check, for the voice
  text = amounts_in_words(text)    # only in the request to the voice: 74,995 was read as "74, 995"
"""

import re
from functools import lru_cache

ONES = ("സീറോ വൺ ടു ത്രീ ഫോർ ഫൈവ് സിക്സ് സെവൻ എയ്റ്റ് നയൻ ടെൻ ഇലവൻ ട്വൽവ് തേർട്ടീൻ ഫോർട്ടീൻ ഫിഫ്റ്റീൻ "
        "സിക്സ്റ്റീൻ സെവൻറ്റീൻ എയ്റ്റീൻ നയൻറ്റീൻ").split()
TENS = "- - ട്വന്റി തേർട്ടി ഫോർട്ടി ഫിഫ്റ്റി സിക്സ്റ്റി സെവന്റി എയ്റ്റി നയന്റി".split()

LETTER = r"[ഀ-ൿ]"
NUMBER = r"(?<![\d.,])\d[\d,]*(?:\.\d+)?(?![\d%])"
# Beginnings of the units, because Malayalam adds endings: മെഗാപിക്സൽ, മെഗാപിക്സലിന്റെ.
UNIT = (r"(?:മെഗാ\s?പിക്സ|(?:മെഗാ|ഗിഗാ|കിലോ)?\s?ഹെർ?ട്സ|(?:കിലോ)?വാട്ട|(?:ജി|ടി|എം)\.?\s?ബി"
        r"|എം\s?എ\s?എച്ച|എംഎച്ച|ഇഞ്ച(?!ി(?!ന്റെ|ൽ))|നിറ്റ്സ|നാനോ\s?മീറ്റ|മില്ല[ിീ]\s?മീറ്റ|ഗ്രാം|ഗ്രാമിന"
        rf"|ബിറ്റ്(?!കോയ)|എഫ്\s?പി\s?എസ|കെ(?!{LETTER})|കിലോമീറ്റർ (?:പെർ|വേഗ))")
# What follows the number in the name of a model: 9X, 17 Pro, 3a.
SUFFIX = (rf"(?:എക്സ്|പ്രോ|പ്ലസ്|അൾട്രാ?|മാക്സ്|മിനി|എലൈറ്റ്|എലീറ്റ്|എ|ടി|എസ്)(?!{LETTER})"
          rf"|ജി(?!{LETTER}|\s?ബി)")
NOT_A_NAME = set("""the a an in on at by from to of for and or but with since until over under about
    around nearly almost up than more less only top just after before within between as is was are
    were all some its it this that these those first last next january february march april may june
    july august september october november december jan feb mar apr jun jul aug sep sept oct nov dec
    monday tuesday wednesday thursday friday saturday sunday rs inr usd eur""".split())
ENGLISH_UNIT = (r"(?:\s?(?:[kmg]?hz|k?wh?|mp|gb|tb|mb|mah|mm|cm|km|kg|g|nm|nits?|inch(?:es)?|in|bit|fps|mph)\b"
                r"|\s?[%”\"]|[\s-]*(?:million|billion|trillion|percent|hours?|days?|weeks?|months?|years?"
                r"|minutes?|seconds?|people|countries|units)\b)")


def english(number: str) -> str:
    """120 = വൺ ട്വന്റി, 6.78 = സിക്സ് പോയിന്റ് സെവൻ എയ്റ്റ്."""
    whole, _, part = number.replace(",", "").partition(".")
    value = int(whole)
    if value >= 100_000:
        return number
    if part:
        return f"{english(whole)} പോയിന്റ് " + " ".join(ONES[int(digit)] for digit in part)
    if value < 20:
        return ONES[value]
    if value < 100:
        return TENS[value // 10] + (f" {ONES[value % 10]}" if value % 10 else "")
    if value < 1000:
        head, rest = ONES[value // 100], value % 100
        if rest < 10:
            full = "ഹൺഡ്രഡ്" if value == 100 else f"{head} ഹൺഡ്രഡ്"
            return full + (f" {ONES[rest]}" if rest else "")
        return f"{head} {english(str(rest))}"
    head, rest = value // 1000, value % 1000
    full = "തൗസൻഡ്" if value == 1000 else f"{english(str(head))} തൗസൻഡ്"
    return full + (f" {english(str(rest))}" if rest else "")


def in_malayalam(value: int) -> str:
    """74995 = എഴുപത്തിനാലായിരത്തി തൊള്ളായിരത്തി തൊണ്ണൂറ്റിയഞ്ച്."""
    ones = "ഒന്ന് രണ്ട് മൂന്ന് നാല് അഞ്ച് ആറ് ഏഴ് എട്ട് ഒമ്പത്".split()
    joined = "യൊന്ന് രണ്ട് മൂന്ന് നാല് യഞ്ച് യാറ് യേഴ് യെട്ട് യൊമ്പത്".split()
    teens = ("പത്ത് പതിനൊന്ന് പന്ത്രണ്ട് പതിമൂന്ന് പതിനാല് പതിനഞ്ച് പതിനാറ് പതിനേഴ് പതിനെട്ട് "
             "പത്തൊമ്പത്").split()
    tens = "ഇരുപത് മുപ്പത് നാൽപത് അമ്പത് അറുപത് എഴുപത് എൺപത് തൊണ്ണൂറ്".split()
    hundreds = "നൂറ് ഇരുനൂറ് മുന്നൂറ് നാനൂറ് അഞ്ഞൂറ് അറുനൂറ് എഴുനൂറ് എണ്ണൂറ് തൊള്ളായിരം".split()
    thousands = ("ആയിരം രണ്ടായിരം മൂവായിരം നാലായിരം അയ്യായിരം ആറായിരം ഏഴായിരം എട്ടായിരം ഒമ്പതിനായിരം "
                 "പതിനായിരം").split()
    if value < 10:
        return ones[value - 1]
    if value < 20:
        return teens[value - 10]
    if value < 100:
        full, rest = tens[value // 10 - 2], value % 10
        if not rest:
            return full
        return (full + "റി" if full.endswith("റ്") else full + "തി") + joined[rest - 1]
    for size, name in ((10_000_000, "കോടി"), (100_000, "ലക്ഷം")):
        if value >= size:
            head, rest = value // size, value % size
            full = f"{'ഒരു' if head == 1 else in_malayalam(head)} {name}"
            break
    else:
        size = 1000 if value >= 1000 else 100
        head, rest = value // size, value % size
        if size == 100:
            full = hundreds[head - 1]
        elif head <= 10:
            full = thousands[head - 1]
        else:
            word = in_malayalam(head)  # നാല് = നാലായിരം, ഇരുപത് = ഇരുപതിനായിരം
            full = word[:-1] + ("ിനായിരം" if word.endswith("ത്") else "ായിരം")
    if not rest:
        return full
    start = full[:-1] + "ത്തി" if full.endswith("ം") else full + "റി" if full.endswith("റ്") else full
    return f"{start} {in_malayalam(rest)}"


def amounts_in_words(text: str) -> str:
    """Amounts from 1000 as Malayalam words. Years stay digits, the voice reads them well."""
    def say(match):
        number, after = match.group(), match.string[match.end():]
        plain = number.replace(",", "")
        if "." in plain or int(plain) < 1000 or plain[0] == "0" or ("," not in number and len(plain) == 4
                                                                    and plain[:2] in ("19", "20")):
            return plain
        if re.match(rf"-?{LETTER}", after):  # 5,000-ത്തിൽ: the ending belongs to the digits
            return plain
        return in_malayalam(int(plain))

    return re.sub(r"(?<![\d.,])\d[\d,]*(?:\.\d+)?(?<!,)(?!\d)", say, text)


def _malayalam_words() -> dict[str, str]:
    """ഒന്ന് = 1 ... തൊള്ളായിരത്തി... Only the usual spellings, up to 999, and whole thousands."""
    ones = "ഒന്ന് രണ്ട് മൂന്ന് നാല് അഞ്ച് ആറ് ഏഴ് എട്ട് ഒമ്പത്".split()
    joined = "യൊന്ന് രണ്ട് മൂന്ന് നാല് യഞ്ച് യാറ് യേഴ് യെട്ട് യൊമ്പത്".split()
    teens = ("പത്ത് പതിനൊന്ന് പന്ത്രണ്ട് പതിമൂന്ന് പതിനാല് പതിനഞ്ച് പതിനാറ് പതിനേഴ് പതിനെട്ട് "
             "പത്തൊമ്പത്").split()
    tens = [["ഇരുപ"], ["മുപ്പ"], ["നാൽപ", "നാല്പ"], ["അമ്പ", "അൻപ"], ["അറുപ"], ["എഴുപ"], ["എൺപ"]]
    words = {word: i for i, word in enumerate(ones, 1)}
    words |= {"ഒരു": 1, "ഒൻപത്": 9, "പത്തൊൻപത്": 19}
    words |= {word: i for i, word in enumerate(teens, 10)}
    stems = [(f"{stem}ത്", f"{stem}ത്തി", 10 * i) for i, names in enumerate(tens, 2) for stem in names]
    stems.append(("തൊണ്ണൂറ്", "തൊണ്ണൂറ്റി", 90))
    for full, start, value in stems:
        words[full] = value
        # Elided stem without trailing ി for vowel-initial ones: ഇരുപത്തൊന്ന് (21), ഇരുപത്തഞ്ച് (25), ഇരുപത്താറ് (26)...
        elided = start[:-1] if start.endswith("ി") else ""
        for i in range(9):
            words[start + joined[i]] = words[f"{start} {ones[i]}"] = words[start + ones[i]] = value + i + 1
            if elided and ones[i][0] in "ഒഅആഏഎ":
                vowel_sign = {"ഒ": "ൊ", "അ": "", "ആ": "ാ", "ഏ": "േ", "എ": "െ"}[ones[i][0]]
                words[elided + vowel_sign + ones[i][1:]] = value + i + 1
    small = dict(words)
    # നൂറ്റി + ഇരുപത് = നൂറ്റിയിരുപത്, നൂറ്റി + അമ്പത് = നൂറ്റമ്പത്, നൂറ്റി + പതിമൂന്ന് = നൂറ്റിപ്പതിമൂന്ന്
    for first, sign in (("ഇ", "യി"), ("അ", "യ"), ("എ", "യെ"), ("ഒ", "യൊ"), ("ആ", "യാ"), ("ഏ", "യേ")):
        small |= {sign + word[1:]: value for word, value in words.items() if word[0] == first}
    for first in ("പ", "മ", "ന", "ത"):
        small |= {first + "്" + first + word[1:]: value for word, value in words.items() if word[0] == first}
    hundreds = ["നൂറ്", "ഇരുനൂറ്", "മുന്നൂറ്", "നാനൂറ്", "അഞ്ഞൂറ്", "അറുനൂറ്", "എഴുനൂറ്", "എണ്ണൂറ്"]
    for i, word in enumerate(hundreds, 1):
        words[word] = 100 * i
        for rest, value in small.items():
            words[f"{word}റി {rest}"] = words[f"{word}റി{rest}"] = 100 * i + value
            if rest[0] in "അആഏഎഒ":
                vowel_sign = {"ഒ": "ൊ", "അ": "", "ആ": "ാ", "ഏ": "േ", "എ": "െ"}[rest[0]]
                words[f"{word}റ{vowel_sign}{rest[1:]}"] = 100 * i + value
    thousands = ("ആയിരം രണ്ടായിരം മൂവായിരം നാലായിരം അയ്യായിരം ആറായിരം ഏഴായിരം എട്ടായിരം ഒമ്പതിനായിരം "
                 "പതിനായിരം പതിനൊന്നായിരം പന്ത്രണ്ടായിരം").split()
    words |= {word: 1000 * i for i, word in enumerate(thousands, 1)} | {"ഒൻപതിനായിരം": 9000}
    return {word: str(value) for word, value in words.items()}


@lru_cache(1)
def _patterns():
    malayalam = _malayalam_words()
    back = {english(str(n)): str(n) for n in [*range(20_001), *range(21_000, 100_000, 1000)]}
    tokens = "|".join(sorted({w for word in back for w in word.split()}, key=len, reverse=True))
    words = "|".join(sorted(map(re.escape, malayalam), key=len, reverse=True))
    return (malayalam, re.compile(rf"(?<!{LETTER})({words})(?!{LETTER})"), back,
            re.compile(rf"(?<!{LETTER})((?:{tokens})(?:\s(?:{tokens}))*)(?=[\s-]?{UNIT})"))


def name_numbers(facts: str) -> set[str]:
    """Numbers that appear in the source only as a part of a name: Signature 27, iPhone 17."""
    names, others = set(), set()
    for match in re.finditer(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)", facts):
        number = match.group(1).rstrip(",")
        before = re.search(r"([A-Za-z][\w&+]*)[ -]?$", facts[max(0, match.start() - 30):match.start()])
        word = before.group(1) if before else ""
        named = (word != word.lower() and word.lower() not in NOT_A_NAME
                 and not re.fullmatch(r"(?:19|20)\d\d", number) and len(number) < 4
                 and not re.match(ENGLISH_UNIT, facts[match.end(1):], re.I))
        (names if named else others).add(number)
    return names - others


def decimals(text: str, after: str = "") -> str:
    """സിക്സ് പോയിന്റ് സെവൻ എയ്റ്റ് = 6.78."""
    back, one = _patterns()[2], "|".join(sorted(ONES[:10], key=len, reverse=True))
    tokens = "|".join(sorted({w for word in back for w in word.split()}, key=len, reverse=True))

    def join(match):
        whole = back.get(match.group(1), match.group(1))
        part = "".join(str(ONES.index(word)) for word in match.group(2).split())
        return f"{whole}.{part}" if whole.isdigit() else match.group()

    return re.sub(rf"(?<!{LETTER})((?:{tokens})(?:\s(?:{tokens}))*|\d+) പോയിന്റ് "
                  rf"((?:{one})(?:\s(?:{one}))*)(?!{LETTER}){after}", join, text)


def to_digits(text: str, facts: str = "") -> str:
    """Technical numbers that were written as words become digits, so that they can be checked."""
    malayalam, words, back, spoken = _patterns()
    text = text.replace("ൻ്റ", "ന്റ")  # two ways to type ന്റ
    text = decimals(text, rf"(?=[\s-]?{UNIT})")
    names = {n for n in name_numbers(facts) if n.isdigit() and int(n) > 9}

    def digits(match):
        word, number, rest = match.group(1), malayalam[match.group(1)], match.string[match.end():]
        if word == "ഒരു":  # "one 5G phone" is not a number
            return match.group()
        # Auto-normalize compound Malayalam number words (>= 20, e.g. മുപ്പത്തിമൂന്ന് -> 33, ഇരുപത്തഞ്ച് -> 25)
        # so they are verified mathematically against facts instead of crashing with SPELLED.
        if int(number) >= 20 or number in names or re.match(rf"[\s-]?(?:{UNIT}|{SUFFIX})", rest):
            return number
        return match.group()

    text = re.sub(rf"(?<!{LETTER})സീറോ ടു (?={LETTER})", "0 ടു ", words.sub(digits, text))

    def spec(match):
        said = match.group(1)
        # "0 ടു ഹൺഡ്രഡ്" is a range, not zero and two hundred.
        start = "ടു " if said.startswith("ടു ") and text[:match.start()].endswith("0 ") else ""
        return start + back.get(said[len(start):], said[len(start):])

    return spoken.sub(spec, text)


def to_english(text: str, facts: str = "") -> str:
    """Digits of model names and technical data become English words in Malayalam letters."""
    def say(match):
        return english(match.group(1))

    text = re.sub(rf"(?<!{LETTER})എൽ[\s-]?([2-5])(?!\d)", lambda m: f"ലെവൽ {english(m.group(1))}", text)
    text = re.sub(r"(?<![\d.,])0\s?(?:മുതൽ|ടു|-|–)\s?(\d+)\s?(?:വരെ\s)?കിലോമീറ്റർ(?: പെർ അവർ)?(?! വേഗ)",
                  lambda m: f"സീറോ ടു {english(m.group(1))} കിലോമീറ്റർ പെർ അവർ", text)
    text = re.sub(r"(?<![\d.,])0\s?(?:മുതൽ|ടു|-|–)\s?(\d+)(?=\s?(?:വരെ\s)?കിലോമീറ്റ)",
                  lambda m: f"സീറോ ടു {english(m.group(1))}", text)
    text = re.sub(rf"(?<=മണിക്കൂറിൽ )({NUMBER})(?=\s?കിലോമീറ്റ)", say, text)
    text = re.sub(rf"(?<={LETTER})-?(\d{{1,3}})(?![\d.,]*\d|%)", lambda m: " " + say(m), text)
    text = re.sub(rf"({NUMBER})[\s-]?(?={UNIT}|{SUFFIX})", lambda m: say(m) + " ", text)
    names = name_numbers(facts)
    return re.sub(rf"({NUMBER})(?!\s?(?:ലക്ഷ|കോടി|ശതമാന|രൂപ|ഡോള|-ന്))",
                  lambda m: say(m) if m.group(1) in names else m.group(), text)


# ---------------------------------------------------------------- TTS tech model pronunciation normalizer

_LETTER_TO_ML = {
    "A": "എ", "B": "ബി", "C": "സി", "D": "ഡി", "E": "ഇ", "F": "എഫ്", "G": "ജി",
    "H": "എച്ച്", "I": "ഐ", "J": "ജെ", "K": "കെ", "L": "എൽ", "M": "എം", "N": "എൻ",
    "O": "ഓ", "P": "പി", "Q": "ക്യു", "R": "ആർ", "S": "എസ്", "T": "ടി", "U": "യു",
    "V": "വി", "W": "ഡബ്ല്യു", "X": "എക്സ്", "Y": "വൈ", "Z": "സെഡ്",
}

_BRAND_NUM_MAP = {
    "iphone": "ഐഫോൺ", "ഐഫോൺ": "ഐഫോൺ",
    "pixel": "പിക്സൽ", "പിക്സൽ": "പിക്സൽ",
    "oneplus": "വൺപ്ലസ്", "വൺപ്ലസ്": "വൺപ്ലസ്",
    "xiaomi": "ഷവോമി", "ഷവോമി": "ഷവോമി",
    "redmi note": "റെഡ്മി നോട്ട്", "റെഡ്മി നോട്ട്": "റെഡ്മി നോട്ട്",
    "redmi": "റെഡ്മി", "റെഡ്മി": "റെഡ്മി",
    "nothing phone": "നത്തിംഗ് ഫോൺ", "നത്തിംഗ് ഫോൺ": "നത്തിംഗ് ഫോൺ",
    "iqoo": "ഐക്യൂ", "ഐക്യൂ": "ഐക്യൂ",
    "galaxy z fold": "ഗാലക്സി സെഡ് ഫോൾഡ്", "ഗാലക്സി സെഡ് ഫോൾഡ്": "ഗാലക്സി സെഡ് ഫോൾഡ്",
    "galaxy z flip": "ഗാലക്സി സെഡ് ഫ്ലിപ്പ്", "ഗാലക്സി സെഡ് ഫ്ലിപ്പ്": "ഗാലക്സി സെഡ് ഫ്ലിപ്പ്",
    "fold": "ഫോൾഡ്", "ഫോൾഡ്": "ഫോൾഡ്",
    "flip": "ഫ്ലിപ്പ്", "ഫ്ലിപ്പ്": "ഫ്ലിപ്പ്",
    "watch ultra": "വാച്ച് അൾട്രാ", "വാച്ച് അൾട്രാ": "വാച്ച് അൾട്രാ",
    "watch series": "വാച്ച് സീരീസ്", "വാച്ച് സീരീസ്": "വാച്ച് സീരീസ്",
    "watch": "വാച്ച്", "വാച്ച്": "വാച്ച്",
    "airpods pro": "എയർപോഡ്സ് പ്രോ", "എയർപോഡ്സ് പ്രോ": "എയർപോഡ്സ് പ്രോ",
    "airpods": "എയർപോഡ്സ്", "എയർപോഡ്സ്": "എയർപോഡ്സ്",
    "ipad air": "ഐപാഡ് എയർ", "ഐപാഡ് എയർ": "ഐപാഡ് എയർ",
    "ipad pro": "ഐപാഡ് പ്രോ", "ഐപാഡ് പ്രോ": "ഐപാഡ് പ്രോ",
    "ipad": "ഐപാഡ്", "ഐപാഡ്": "ഐപാഡ്",
    "android": "ആൻഡ്രോയിഡ്", "ആൻഡ്രോയിഡ്": "ആൻഡ്രോയിഡ്",
    "ios": "ഐഒഎസ്", "ഐഒഎസ്": "ഐഒഎസ്",
    "windows": "വിൻഡോസ്", "വിൻഡോസ്": "വിൻഡോസ്",
    "gemini": "ജെമിനി", "ജെമിനി": "ജെമിനി",
    "claude": "ക്ലോഡ്", "ക്ലോഡ്": "ക്ലോഡ്",
    "llama": "ലാമ", "ലാമ": "ലാമ",
    "playstation": "പ്ലേസ്റ്റേഷൻ", "പ്ലേസ്റ്റേഷൻ": "പ്ലേസ്റ്റേഷൻ",
    "switch": "സ്വിച്ച്", "സ്വിച്ച്": "സ്വിച്ച്",
    "falcon": "ഫാൽക്കൺ", "ഫാൽക്കൺ": "ഫാൽക്കൺ",
    "flight": "ഫ്ലൈറ്റ്", "ഫ്ലൈറ്റ്": "ഫ്ലൈറ്റ്",
    "edge": "എഡ്ജ്", "എഡ്ജ്": "എഡ്ജ്",
    "nord": "നോർഡ്", "നോർഡ്": "നോർഡ്",
    "find": "ഫൈൻഡ്", "ഫൈൻഡ്": "ഫൈൻഡ്",
    "gt": "ജിടി", "ജിടി": "ജിടി",
    "poco": "പോക്കോ", "പോക്കോ": "പോക്കോ",
    "vivo": "വിവോ", "വിവോ": "വിവോ",
    "oppo": "ഓപ്പോ", "ഓപ്പോ": "ഓപ്പോ",
    "realme": "റിയൽമി", "റിയൽമി": "റിയൽമി",
    "moto": "മോട്ടോ", "മോട്ടോ": "മോട്ടോ",
    "pad": "പാഡ്", "പാഡ്": "പാഡ്",
    "buds": "ബഡ്സ്", "ബഡ്സ്": "ബഡ്സ്",
}

_CHIP_PREFIX_MAP = {
    "dimensity": "ഡിമെൻസിറ്റി", "ഡിമെൻസിറ്റി": "ഡിമെൻസിറ്റി",
    "exynos": "എക്സിനോസ്", "എക്സിനോസ്": "എക്സിനോസ്",
    "rtx": "ആർടിഎക്സ്", "gtx": "ജിടിഎക്സ്", "rx": "ആർഎക്സ്",
    "ryzen": "റൈസൺ", "റൈസൺ": "റൈസൺ",
}

_TECH_WORD_MAP = {
    "samsung": "സാംസങ്",
    "galaxy": "ഗാലക്സി",
    "apple": "ആപ്പിൾ",
    "iphone": "ഐഫോൺ",
    "macbook": "മാക്ബുക്ക്",
    "ipad": "ഐപാഡ്",
    "pixel": "പിക്സൽ",
    "google": "ഗൂഗിൾ",
    "oneplus": "വൺപ്ലസ്",
    "xiaomi": "ഷവോമി",
    "redmi": "റെഡ്മി",
    "nothing": "നത്തിംഗ്",
    "snapdragon": "സ്നാപ്ഡ്രാഗൺ",
    "mediatek": "മീഡിയടെക്",
    "spacex": "സ്പേസ് എക്സ്",
    "starship": "സ്റ്റാർഷിപ്പ്",
    "starlink": "സ്റ്റാർലിങ്ക്",
    "ultra": "അൾട്രാ",
    "pro": "പ്രോ",
    "max": "മാക്സ്",
    "plus": "പ്ലസ്",
    "air": "എയർ",
    "mini": "മിനി",
    "lite": "ലൈറ്റ്",
    "elite": "എലൈറ്റ്",
    "note": "നോട്ട്",
    "phone": "ഫോൺ",
}

_ML_CHARS = r"\u0d00-\u0d7f"

_BRAND_NUM_RE = re.compile(
    rf"(?<![A-Za-z{_ML_CHARS}])("
    + "|".join(re.escape(k) for k in sorted(_BRAND_NUM_MAP, key=len, reverse=True))
    + r")\s+(\d{1,3}(?:\.\d)?)(a|e|i|r|s|t|x|A|E|I|R|S|T|X)?(?![\dA-Za-z])",
    re.IGNORECASE,
)

_CHIP_PREFIX_RE = re.compile(
    rf"(?<![A-Za-z{_ML_CHARS}])("
    + "|".join(re.escape(k) for k in sorted(_CHIP_PREFIX_MAP, key=len, reverse=True))
    + r")\s*-?\s*(\d{1,4})(\+)?(?![\dA-Za-z])",
    re.IGNORECASE,
)

_TECH_WORD_RE = re.compile(
    r"(?<![A-Za-z])("
    + "|".join(re.escape(k) for k in sorted(_TECH_WORD_MAP, key=len, reverse=True))
    + r")(?![A-Za-z])",
    re.IGNORECASE,
)


def _english_compact(number: str) -> str:
    """Compact English-phonetic Malayalam reading for tech model numbers & specs.

    Examples: 24 -> ട്വന്റിഫോർ, 16 -> സിക്സ്റ്റീൻ, 200 -> ടു ഹൺഡ്രഡ്, 5000 -> ഫൈവ് തൗസൻഡ്,
    2400 -> ട്വന്റിഫോർ ഹൺഡ്രഡ്, 6.8 -> സിക്സ് പോയിന്റ് എയ്റ്റ്.
    """
    raw = number.replace(",", "")
    whole_s, _, part = raw.partition(".")
    if not whole_s.isdigit():
        return number
    value = int(whole_s)
    if value >= 100_000:
        return number
    if part:
        return f"{_english_compact(whole_s)} പോയിന്റ് " + " ".join(ONES[int(d)] for d in part if d.isdigit())
    if value < 20:
        return ONES[value]
    if value < 100:
        return TENS[value // 10] + (ONES[value % 10] if value % 10 else "")
    if value < 1000:
        head, rest = ONES[value // 100], value % 100
        if rest == 0:
            return f"{head} ഹൺഡ്രഡ്"
        if rest < 10:
            return f"{head} ഹൺഡ്രഡ് {ONES[rest]}"
        return f"{head} {_english_compact(str(rest))}"
    if value % 1000 == 0:
        return f"{_english_compact(str(value // 1000))} തൗസൻഡ്"
    if value % 100 == 0 and value < 10_000:
        return f"{_english_compact(str(value // 100))} ഹൺഡ്രഡ്"
    if value < 10_000:
        hi, lo = value // 100, value % 100
        return f"{_english_compact(str(hi))} {_english_compact(str(lo))}"
    return english(raw)


def normalize_tech_pronunciation(text: str) -> str:
    """Convert tech model numbers and specs to natural English-phonetic Malayalam right before TTS.

    Ensures ml-IN-Chirp3-HD-Puck reads 'S24' as 'എസ് ട്വന്റിഫോർ' (never 'എസ് ഇരുപത്തിനാല്'),
    'iPhone 16' as 'ഐഫോൺ സിക്സ്റ്റീൻ', '5G' as 'ഫൈവ് ജി', '200 MP' as 'ടു ഹൺഡ്രഡ് എംപി',
    '4K' as 'ഫോർ കെ', and '8 Gen 3' as 'എയ്റ്റ് ജെൻ ത്രീ', while leaving prices, years, and
    on-screen card/subtitle text completely untouched. Idempotent.
    """
    if not text:
        return text
    out = text

    # 1. Chipset / Generation / Connectivity multi-part patterns
    def _gen_sub(m: re.Match) -> str:
        n1, mid, n2 = m.group(1), (m.group(2) or ""), m.group(3)
        extra = " പ്ലസ്" if mid == "+" else (f" {_LETTER_TO_ML[mid.upper()]}" if mid else "")
        return f"{_english_compact(n1)}{extra} ജെൻ {_english_compact(n2)}"

    out = re.sub(
        rf"(?<![\d.,])(\d{{1,2}})\s*([sS]|\+)?\s*(?:Gen|ജെൻ)\s*(\d{{1,2}})(?![\dA-Za-z])",
        _gen_sub, out,
    )
    out = re.sub(
        r"(?<![A-Za-z])(Snapdragon|സ്നാപ്ഡ്രാഗൺ)\s+(\d{1,3})\s*(Elite|എലൈറ്റ്|എലീറ്റ്)(?![A-Za-z])",
        lambda m: f"സ്നാപ്ഡ്രാഗൺ {_english_compact(m.group(2))} എലൈറ്റ്",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        r"(?<![A-Za-z])Core\s+i(\d)(?![\dA-Za-z])",
        lambda m: f"കോർ ഐ {_english_compact(m.group(1))}",
        out, flags=re.IGNORECASE,
    )
    out = _CHIP_PREFIX_RE.sub(
        lambda m: (
            f"{_CHIP_PREFIX_MAP[m.group(1).lower()]} {_english_compact(m.group(2))}"
            + (" പ്ലസ്" if m.group(3) else "")
        ),
        out,
    )
    out = re.sub(
        r"(?<![A-Za-z\d])IP\s?-?(\d{2})(?![A-Za-z\d])",
        lambda m: f"ഐപി {_english_compact(m.group(1))}",
        out,
    )
    out = re.sub(
        r"(?<![A-Za-z\d])PS\s?-?(\d)(?![A-Za-z\d])",
        lambda m: f"പിഎസ് {_english_compact(m.group(1))}",
        out,
    )
    out = re.sub(
        r"(?<![A-Za-z])Wi-?Fi\s*(\d(?:\.\d)?)(?![\d])",
        lambda m: f"വൈഫൈ {_english_compact(m.group(1))}",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        r"(?<![A-Za-z])USB\s*-?\s*(\d(?:\.\d)?)(?![\d])",
        lambda m: f"യുഎസ്ബി {_english_compact(m.group(1))}",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        r"(?<![A-Za-z])Bluetooth\s*(\d(?:\.\d)?)(?![\d])",
        lambda m: f"ബ്ലൂടൂത്ത് {_english_compact(m.group(1))}",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        r"(?<![A-Za-z])GPT\s*-?\s*(\d(?:\.\d)?)(o)?(?![A-Za-z\d])",
        lambda m: f"ജിപിടി {_english_compact(m.group(1))}" + (" ഓ" if m.group(2) else ""),
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        r"(?<![A-Za-z])One\s*UI\s*(\d(?:\.\d)?)(?![\d])",
        lambda m: f"വൺ യുഐ {_english_compact(m.group(1))}",
        out, flags=re.IGNORECASE,
    )

    # 2. Technical specs & units (5G, 4K, 200 MP, 120Hz, 100W, 5000mAh, 16GB, 1TB, 60fps, 3nm, 6.8-inch)
    out = re.sub(
        rf"(?<![\d.,])([2-6])\s?(?:G|ജി)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} ജി",
        out,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d{{1,2}}(?:\.\d)?)\s?(?:K|കെ)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} കെ" if float(m.group(1)) <= 16 else m.group(0),
        out,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d{{1,4}}(?:\.\d)?)\s?(?:MP|എം\.?\s?പി)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} എംപി",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d{{1,4}}(?:\.\d)?)\s?(മെഗാ\s?പിക്സ{LETTER}*)",
        lambda m: f"{_english_compact(m.group(1))} {m.group(2)}",
        out,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d{{1,4}}(?:\.\d)?)\s?(?:Hz|ഹെർട്സ്?)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} ഹെർട്സ്",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d{{1,3}}(?:\.\d)?)\s?(?:W|വാട്ട്?)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} വാട്ട്",
        out,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d[\d,]*)\s?(?:mAh|എം\.?\s?എ\.?\s?എച്ച്?)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} എംഎഎച്ച്",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d{{1,4}}(?:\.\d)?)\s?(?:GB|ജി\.?\s?ബി)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} ജിബി",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d{{1,3}}(?:\.\d)?)\s?(?:TB|ടി\.?\s?ബി)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} ടിബി",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d{{1,3}})\s?(?:fps|എഫ്\.?\s?പി\.?\s?എസ്)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} എഫ്പിഎസ്",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d{{1,2}}(?:\.\d)?)\s?nm(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} നാനോമീറ്റർ",
        out, flags=re.IGNORECASE,
    )
    out = re.sub(
        rf"(?<![\d.,])(\d+\.\d+)\s?-?\s?(?:inch(?:es)?|ഇഞ്ച്?)(?![A-Za-z{_ML_CHARS}\d])",
        lambda m: f"{_english_compact(m.group(1))} ഇഞ്ച്",
        out, flags=re.IGNORECASE,
    )

    # 3. Named tech products + model number (iPhone 16, Pixel 9, OnePlus 13R, Nothing Phone 3a, etc.)
    def _brand_num_sub(m: re.Match) -> str:
        brand = _BRAND_NUM_MAP[m.group(1).lower()]
        num = _english_compact(m.group(2))
        suffix = f" {_LETTER_TO_ML[m.group(3).upper()]}" if m.group(3) else ""
        return f"{brand} {num}{suffix}"

    out = _BRAND_NUM_RE.sub(_brand_num_sub, out)

    # 4. Single-letter + digit model codes (English: S24, S25, S23, M4, M3, A55, X200, V3, Z6, S24 FE)
    def _en_code_sub(m: re.Match) -> str:
        letter = _LETTER_TO_ML[m.group(1)]
        num = _english_compact(m.group(2))
        tail = (m.group(3) or "").upper()
        if tail == "FE":
            extra = " എഫ്ഇ"
        elif tail == "SE":
            extra = " എസ്ഇ"
        elif tail:
            extra = f" {_LETTER_TO_ML[tail]}"
        else:
            extra = ""
        return f"{letter} {num}{extra}"

    out = re.sub(
        r"(?<![A-Za-z\d])([A-Z])-?(\d{1,3})(FE|SE|[aAeEiIrRsStTxX])?(?![A-Za-z\d])",
        _en_code_sub, out,
    )
    out = re.sub(
        r"(?<![A-Za-z\d])([SMXZVGFTKN])\s+(\d{1,2})(?![\d.,]*\d|%)",
        lambda m: f"{_LETTER_TO_ML[m.group(1)]} {_english_compact(m.group(2))}",
        out,
    )
    # Malayalam letter + digit model codes (എസ് 24, എസ്24, എം 4, എം4, എക്സ് 200, വി 3, എ 55, എ18)
    out = re.sub(
        rf"(?<![{_ML_CHARS}A-Za-z])(എസ്|എം|എക്സ്|വി|സെഡ്|എഫ്|ടി|കെ|ജി|എൻ)[\s-]?(\d{{1,3}})(?![\d.,]*\d|%)",
        lambda m: f"{m.group(1)} {_english_compact(m.group(2))}",
        out,
    )
    out = re.sub(
        rf"(?<![{_ML_CHARS}A-Za-z])എ[\s-]?(\d{{2,3}})(?![\d.,]*\d|%)",
        lambda m: f"എ {_english_compact(m.group(1))}",
        out,
    )

    # 5. Common English tech brand & model modifier words (Samsung Galaxy ... Ultra / Pro / Max / Air)
    out = _TECH_WORD_RE.sub(lambda m: _TECH_WORD_MAP[m.group(1).lower()], out)
    out = re.sub(r"(?<![A-Za-z])FE(?![A-Za-z])", "എഫ്ഇ", out)
    out = re.sub(r"(?<![A-Za-z])SE(?![A-Za-z])", "എസ്ഇ", out)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def prepare_tts_text(text: str) -> str:
    """Full pre-TTS normalization: English-phonetic tech models/specs first, then Malayalam amounts."""
    return amounts_in_words(normalize_tech_pronunciation(text))
