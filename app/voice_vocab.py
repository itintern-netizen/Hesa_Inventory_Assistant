"""Vocabulary hints for a live call: the most common brand and product words of the products that have stock in
the officer's allowed area (home warehouse plus the area rule of app/stock_area.py), added to the call's system
instruction so the speech model hears "Surf Excel", "Lifebuoy" or "Nihar" right in a noisy place.

Built from the database, cached per home warehouse, and rebuilt when the products or the stock list change
(the cache key is a hash of the in-area product ids and of the product catalog). Words only: no prices, no
floor price, no quantities. Reading failures return no hints; the call never waits on or fails because of this.
"""
import hashlib
import logging
import threading
from collections import Counter

from text import FILLER, NUMBER_WORDS, SIZE_UNITS, UNIT_WORDS, normalize

log = logging.getLogger("voice")
_lock = threading.Lock()
_cache = {}          # home_warehouse_id -> (key, words)
SKIP = FILLER | SIZE_UNITS | set(UNIT_WORDS) | set(NUMBER_WORDS) | {"mrp", "rs", "rupees", "pack", "set", "new", "pcs", "pouch",
                                                                     "sachet", "bottle", "bar", "box"}


def area_words(repo, area, home_id, limit=150):
    """The top `limit` words, most common first (the first word of a name, usually the brand, counts double)."""
    if limit <= 0 or not (area and home_id and area.available(home_id)):
        return []
    index = repo.search_index()
    data = area._load()
    ids = area.area_ids(home_id)
    stocked = sorted(pid for pid, rows in data["by_product"].items()
                     if any(wid in ids and q > 0 for wid, _u, _p, q in rows))
    key = hashlib.sha1(("%d|%d|%s|%s" % (home_id, len(index), stocked, limit)).encode()).hexdigest()
    with _lock:
        hit = _cache.get(home_id)
        if hit and hit[0] == key:
            return hit[1]
    have = set(stocked)
    count = Counter()
    for p in index:
        if p["product_id"] not in have:
            continue
        toks = [t for t in normalize(p["name"]) if len(t) >= 3 and not t.replace(".", "").isdigit() and t not in SKIP]
        for i, t in enumerate(toks):
            count[t] += 2 if i == 0 else 1
    words = [w for w, _ in count.most_common(limit)]
    with _lock:
        _cache[home_id] = (key, words)
    return words
