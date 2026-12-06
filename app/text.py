"""Text helpers shared by the extractor and the product matcher. No database, no LLM."""
import re
from difflib import SequenceMatcher

NUMBER_WORDS = {
    # English
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "fifty": 50,
    "hundred": 100,
    # Hindi / Hinglish
    "ek": 1, "do": 2, "teen": 3, "tin": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
    "chhe": 6, "che": 6, "chhah": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10, "gyarah": 11,
    "barah": 12, "baarah": 12, "pandrah": 15, "bees": 20, "pachas": 50, "pachaas": 50, "sau": 100,
    # Telugu / Gujarati words unlikely to be part of a product name (the live call also writes digits)
    "okati": 1, "rendu": 2, "moodu": 3, "naalugu": 4, "nalugu": 4, "aidu": 5, "aaru": 6, "enimidi": 8,
    "tommidi": 9, "tran": 3, "vees": 20,
}

# Unit words the officer may use -> uom_code values in the stock report.
UNIT_SYNONYMS = {
    "bx": ["box", "boxes", "bx", "dabba", "dabbe", "dibba", "peti", "carton", "cartons", "case", "cases"],
    "bag": ["bag", "bags", "bori", "boriya", "thaila", "thaile"],
    "gunny bag": ["gunny", "katta", "katte"],
    "pcs": ["pcs", "pc", "piece", "pieces", "nag", "packet", "packets", "pkt", "pkts"],
    "pk": ["pk", "pack", "packs"],
    "jar": ["jar", "jars"],
    "bucket": ["bucket", "buckets", "balti"],
    "kg": ["kg", "kgs", "kilo", "kilos"],
    "unit": ["unit", "units"],
}
UNIT_WORDS = {w: code for code, words in UNIT_SYNONYMS.items() for w in words}
SIZE_UNITS = {"g", "gm", "gms", "grm", "gram", "grams", "kg", "kgs", "ml", "l", "ltr", "litre", "liter",
              "rs", "rupee", "rupees", "rupaye", "rupay", "rupiya", "wala", "wali", "wale", "waala", "waali"}
PRICE_PREFIX = {"rs", "mrp", "inr"}

FILLER = {
    "i", "me", "my", "we", "us", "need", "needs", "want", "wanted", "please", "pls", "plz", "send",
    "give", "get", "order", "of", "the", "a", "an", "for", "and", "some", "is", "there", "any",
    "do", "you", "have", "has", "can", "stock", "available", "check", "price", "rate", "quote",
    "mujhe", "muje", "mjhe", "hume", "humko", "chahiye", "chaiye", "chahie", "chaahiye", "chahiyein",
    "hai", "hain", "h", "ka", "ki", "ke", "ko", "se", "aur", "bhi", "dena", "de", "dijiye", "do",
    "bhai", "bhaiya", "sir", "ji", "wala", "wali", "wale", "kitna", "kitne", "kya", "milega",
    "mil", "jayega", "bhejo", "bhej", "chahta", "chahti", "hu", "hoon", "please", "send", "wo", "woh",
    "per", "with", "x",
}


def normalize(text):
    """Lowercase, split letters from digits, keep letters/digits/dots as tokens."""
    text = str(text or "").lower()
    text = re.sub(r"(\d)([a-z])", r"\1 \2", text)
    text = re.sub(r"([a-z])(\d)", r"\1 \2", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)     # keep a dot only inside a decimal number
    text = re.sub(r"[^a-z0-9.]+", " ", text)
    return [t.strip(".") for t in text.split() if t.strip(".")]


def similar(a, b):
    if a == b:
        return 1.0
    if len(a) >= 3 and (b.startswith(a) or a.startswith(b)) and min(len(a), len(b)) >= 3:
        return 0.95
    return SequenceMatcher(None, a, b).ratio()


def numbers_in(text):
    """(quantity candidates, size numbers) found in the officer's own words."""
    tokens = normalize(text)
    qty, sizes = set(), set()
    for i, t in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        prev = tokens[i - 1] if i > 0 else ""
        prev2 = tokens[i - 2] if i > 1 else ""
        if prev in PRICE_PREFIX and not _is_number(prev2):
            nxt = "rs"              # "rs 40", "mrp 125": a price label, not a quantity
        value = None
        if re.fullmatch(r"\d+(\.\d+)?", t):
            value = float(t)
        elif t in NUMBER_WORDS:
            value = float(NUMBER_WORDS[t])
        if value is None:
            continue
        (sizes if nxt in SIZE_UNITS else qty).add(value)
        if nxt not in SIZE_UNITS:
            sizes.add(value)        # a bare number can also be a pack size ("box of 90")
    return qty, sizes


def _is_number(t):
    return bool(re.fullmatch(r"\d+(\.\d+)?", t)) or t in NUMBER_WORDS


def quantity_before_unit(text):
    """The one number written directly before a unit word ("teen peti", "200 pcs"), or None."""
    tokens = normalize(text)
    found = set()
    for i, t in enumerate(tokens[:-1]):
        if tokens[i + 1] in UNIT_WORDS and tokens[i + 1] != "kg" and _is_number(t):
            prev = tokens[i - 1] if i > 0 else ""
            prev2 = tokens[i - 2] if i > 1 else ""
            if prev in PRICE_PREFIX and not _is_number(prev2):
                continue
            found.add(float(t) if t[0].isdigit() else float(NUMBER_WORDS[t]))
    if len(found) == 1:
        v = found.pop()
        if v == int(v) and v > 0:
            return int(v)
    return None


def units_in(text):
    return {UNIT_WORDS[t] for t in normalize(text) if t in UNIT_WORDS}
