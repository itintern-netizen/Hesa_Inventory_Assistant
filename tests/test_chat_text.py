"""Chat app parsing rules: LLM-output validation and product matching. No LLM, no writes."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from extraction import validate  # noqa: E402
import matcher  # noqa: E402
from text import normalize, quantity_before_unit  # noqa: E402


def v(message, **raw):
    return validate(json.dumps(raw), message)


@pytest.mark.parametrize("message, raw, qty, unit", [
    ("nihar shanti oil 10rs 200 pcs", dict(product="nihar shanti oil 10rs", quantity=200, unit="pcs"), 200, "pcs"),
    ("dant kranti 10 rs 50 nag", dict(product="dant kranti 10 rs", quantity=50, unit="nag"), 50, "pcs"),
    ("comfort blue 4/- teen peti", dict(product="comfort blue 4/-", quantity=13, unit="peti"), 3, "bx"),
    ("mujhe 10 dabba parle g 5 rupee wala chahiye", dict(product="parle g 5 rupee", quantity=10, unit="dabba"), 10, "bx"),
    ("lifebuoy soap rs 40 3 box", dict(product="lifebuoy soap rs 40", quantity=40, unit="box"), 3, "bx"),
])
def test_quantity_comes_only_from_the_officers_words(message, raw, qty, unit):
    out = v(message, **raw)
    assert out["quantity"] == qty and out["unit"] == unit


def test_invented_values_are_dropped():
    out = v("santoor soap", product="santoor soap 43 gm", quantity=7, unit="box", pack_size=90)
    assert {k: out[k] for k in ("product", "quantity", "unit", "pack_size")} == \
        {"product": "santoor soap", "quantity": None, "unit": None, "pack_size": None}


def test_invented_product_words_are_dropped():
    assert v("5 box soap", product="lux rose soap", quantity=5)["product"] == "soap"


@pytest.mark.parametrize("raw", ["not json", "[1, 2]", "null", json.dumps({"quantity": True}),
                                 json.dumps({"quantity": -3, "product": 5}), json.dumps({"quantity": 2.5})])
def test_malformed_output_gives_nothing(raw):
    out = validate(raw, "2 box lux")
    assert out["quantity"] in (None, 2) and out["product"] is None


def test_pack_size_must_be_written():
    assert v("santoor box of 90, 3 dabba", product="santoor", quantity=3, unit="dabba", pack_size=90)["pack_size"] == 90
    assert v("santoor 3 dabba", product="santoor", quantity=3, unit="dabba", pack_size=90)["pack_size"] is None


def test_quantity_before_unit_needs_exactly_one():
    assert quantity_before_unit("teen peti lux") == 3
    assert quantity_before_unit("2 box and 3 bag") is None
    assert quantity_before_unit("rs 40 box") is None


def test_normalize_keeps_decimals_only():
    assert normalize("Parle G Rs.5") == ["parle", "g", "rs", "5"]
    assert normalize("oil 1.5ltr") == ["oil", "1.5", "ltr"]


CATALOG = [
    {"product_id": 1, "sku_code": "2242", "name": "Parle G Rs.5"},
    {"product_id": 2, "sku_code": "624", "name": "Parle G Biscuits 5/-"},
    {"product_id": 3, "sku_code": "1305", "name": "Vim 5rs"},
    {"product_id": 4, "sku_code": "1030", "name": "Horlicks 5/-"},
    {"product_id": 5, "sku_code": "371", "name": "Chik Shampoo 1/-"},
]


def test_one_exact_product_is_picked():
    assert matcher.match("chik shampoo 1", CATALOG) == ("exact", [CATALOG[4]])


def test_sku_alone_is_exact():
    assert matcher.match("1030", CATALOG) == ("exact", [CATALOG[3]])


def test_several_exact_matches_are_a_list():
    kind, products = matcher.match("parle g 5 rupee", CATALOG)
    assert kind == "choose" and {p["sku_code"] for p in products} == {"2242", "624"}


def test_misspelling_is_never_picked_silently():
    kind, products = matcher.match("horliks 5 rs", CATALOG)
    assert kind == "choose" and products[0]["sku_code"] == "1030"


def test_nothing_matches():
    assert matcher.match("xyzqwe tablet", CATALOG) == ("none", [])


def test_message_reading_keeps_words_the_model_dropped():
    from extraction import message_product
    m = "2 pieces Santoor Soap Rs.150 (Free Colgate Toothpaste Worth Rs.10)"
    assert message_product(m, 2) == "santoor soap rs 150 free colgate toothpaste worth rs 10"
    assert message_product("nihar shanti oil 10rs 200 pcs", 200) == "nihar shanti oil 10 rs"
    assert message_product("comfort blue 4/- teen peti", 3) == "comfort blue 4"


# ---- Reply wording for the price comparison -------------------------------------------------
import datetime as _dt  # noqa: E402
from decimal import Decimal as D  # noqa: E402
from service import format_quote, pack_text  # noqa: E402

BANNED = ("saving", "save ", "better", "best", "recommend", "floor", "no pack size")


def _h(**kw):
    h = dict(status="quoted", home_warehouse="GJ-Dahod", product="Lux Rose", sku_code="543", uom_code="pcs",
             pcs_per_unit=D(0), requested_qty=D(5), total_sellable_qty=D(100), short_qty=None,
             home_ref_qty=D(50), home_ref_unit_price=D("31.50"), expires_at=_dt.datetime(2026, 12, 4, 12, 0))
    h.update(kw)
    return h


def _l(n, name, home, price, km_):
    return dict(option_no=n, warehouse=name, district="D", state="S", is_home=home, unit_price=D(price),
                goods_total=D(price) * 5, distance_km=D(km_))


def _clean(text):
    assert not [w for w in BANNED if w in text.lower()], text
    return text


def test_home_full_compares_each_other_warehouse_with_home():
    t = _clean(format_quote(_h(), [_l(1, "GJ-Dahod", True, "31.50", 0), _l(2, "GJ-Godhra", False, "33.10", 60.1),
                                   _l(3, "MP-Kukshi", False, "30.00", 108.4), ]))
    lines = t.splitlines()
    assert "Goods price only, delivery not included." in lines[0]
    assert lines[1].startswith("1. Home, GJ-Dahod: Rs 31.50 per piece, goods total Rs 157.50")
    assert "Rs 1.60 per piece costlier than home (Rs 8.00 more on the goods total" in lines[2]
    assert "Rs 1.50 per piece cheaper than home (Rs 7.50 less on the goods total" in lines[3]
    assert "(piece" not in t and "5 pieces." in lines[0]


def test_same_price_is_said_plainly():
    t = _clean(format_quote(_h(), [_l(1, "GJ-Dahod", True, "31.50", 0), _l(2, "X", False, "31.50", 9)]))
    assert "Same price as home." in t


def test_home_partial_shows_reference_price_and_quantity():
    t = _clean(format_quote(_h(home_ref_qty=D(2), uom_code="bx", pcs_per_unit=D(168)),
                            [_l(1, "TG-Medak", False, "33.00", 698)]))
    assert "has only 2 boxes, at Rs 31.50 per box (home price, for reference)" in t
    assert "(box of 168 pcs)" in t and "goods price only, delivery not included" in t
    assert "Rs 1.50 per box costlier than home" in t


def test_no_home_price_to_compare():
    t = _clean(format_quote(_h(home_ref_qty=None, home_ref_unit_price=None), [_l(1, "X", False, "33.00", 9)]))
    assert "No home price to compare" in t and "than home" not in t


def test_pack_wording():
    assert pack_text("pcs", D(0)) == "sold per piece"
    assert pack_text("bx", D(90)) == "box of 90 pcs"
