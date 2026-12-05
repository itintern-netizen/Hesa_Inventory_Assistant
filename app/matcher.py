"""Search the product index (SKU, name and aliases, from app.usp_product_search_index).

Spelling-tolerant word matching. A product is "exact" only when every typed word matches a word
of its name or of one alias, including any numbers typed. Callers never pick a non-exact match
silently: they show it and ask.
"""
from dataclasses import dataclass

from text import FILLER, PRICE_PREFIX, SIZE_UNITS, UNIT_WORDS, normalize, similar

STRONG = 0.8
MAX_CHOICES = 8


@dataclass
class Hit:
    product: dict
    exact: bool         # every word (and number) typed matches the name or an alias
    full: bool          # every word typed matches strongly (spelling-tolerant); numbers may differ
    score: float
    near: bool          # full, and every number typed is in the name or alias
    via: str            # "sku", "name" or "alias"


def _words(text):
    return [t for t in normalize(text) if t not in FILLER and (t not in UNIT_WORDS or t == "kg")]


def _texts(p):
    yield "name", p["name"]
    for alias in (p.get("aliases") or "").split(" | "):
        if alias.strip():
            yield "alias", alias


def search(query, index, limit=MAX_CHOICES):
    """Products matching what was typed, best first. Empty list if nothing matches."""
    q = _words(query)
    if not q:
        return []
    if len(q) == 1 and q[0].isdigit():
        hit = [Hit(p, True, True, 2.0, True, "sku") for p in index if str(p["sku_code"]).strip() == q[0]]
        if hit:
            return hit
    # A size unit is a size only after a number ("43 g", "5 rupee"); on its own it is a word ("Parle G").
    core = [t for i, t in enumerate(q) if not t.replace(".", "").isdigit() and t not in PRICE_PREFIX
            and not (t in SIZE_UNITS and i > 0 and q[i - 1].replace(".", "").isdigit())]
    nums = [t for t in q if t.replace(".", "").isdigit()]
    if not core:
        return []
    hits = []
    for p in index:
        best = None
        for via, text in _texts(p):
            words = normalize(text)
            scores = [max((similar(t, w) for w in words), default=0) for t in core]
            strong = [b for b in scores if b >= STRONG]
            if not strong:
                continue
            num_hits = sum(1 for x in nums if x in words)
            full = len(strong) == len(core)
            exact = full and all(b >= 0.95 for b in scores) and num_hits == len(nums)
            score = sum(strong) / len(core) + 0.05 * num_hits - 0.01 * max(len(words) - len(q), 0)
            cand = Hit(p, exact, full, score, full and num_hits == len(nums), via)
            if best is None or (cand.exact, cand.full, cand.score) > (best.exact, best.full, best.score):
                best = cand
        if best:
            hits.append(best)
    hits.sort(key=lambda h: (not h.exact, not h.full, -h.score, h.product["name"]))
    exact = [h for h in hits if h.exact]
    if exact:
        return exact[:limit]
    full = [h for h in hits if h.full]
    return (full or hits)[:limit]


def match(query, catalog):
    """(kind, products): 'exact' (one product), 'choose' (a list) or 'none'."""
    hits = search(query, catalog)
    if not hits:
        return "none", []
    if len(hits) == 1 and hits[0].exact:
        return "exact", [hits[0].product]
    return "choose", [h.product for h in hits]
