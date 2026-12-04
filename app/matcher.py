"""Match what the officer typed to products in the catalogue (real product names and SKUs).

Returns either one exact product or a short list for the officer to choose from. A product is
"exact" only when every word typed matches a word in its name; spelling-tolerant matches are
always offered as a list, never picked silently.
"""
from text import FILLER, PRICE_PREFIX, SIZE_UNITS, UNIT_WORDS, normalize, similar

STRONG = 0.8
MAX_CHOICES = 8


def _words(text):
    return [t for t in normalize(text) if t not in FILLER and (t not in UNIT_WORDS or t == "kg")]


def match(query, catalog):
    """Return (kind, products). kind: 'exact' (one product), 'choose' (a list), or 'none'."""
    q = _words(query)
    if not q:
        return "none", []
    # A SKU typed on its own.
    if len(q) == 1 and q[0].isdigit():
        hit = [p for p in catalog if str(p["sku_code"]).strip() == q[0]]
        if hit:
            return "exact", hit
    core = [t for t in q if not t.replace(".", "").isdigit() and t not in SIZE_UNITS and t not in PRICE_PREFIX]
    nums = [t for t in q if t.replace(".", "").isdigit()]
    if not core:
        return "none", []

    scored = []
    for p in catalog:
        name = normalize(p["name"])
        best = [max((similar(t, w) for w in name), default=0) for t in core]
        strong = [b for b in best if b >= STRONG]
        if not strong:
            continue
        num_hits = sum(1 for n in nums if n in name)
        full = len(strong) == len(core)
        exact_words = full and all(b >= 0.95 for b in best) and num_hits == len(nums)
        score = sum(strong) / len(core) + 0.05 * num_hits - 0.01 * max(len(name) - len(q), 0)
        scored.append((exact_words, full, score, p))
    if not scored:
        return "none", []

    exact = [s for s in scored if s[0]]
    if len(exact) == 1:
        return "exact", [exact[0][3]]
    pool = exact or [s for s in scored if s[1]] or scored
    pool.sort(key=lambda s: (-s[2], s[3]["name"]))
    return "choose", [s[3] for s in pool[:MAX_CHOICES]]
