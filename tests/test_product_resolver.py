"""Agent 1, Product Resolver: graph rules with a scripted chat model and a small fake catalogue.
No LLM, no database."""
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
from agents.product_resolver import ProductResolver, follow_up  # noqa: E402

INDEX = [
    {"product_id": 1, "sku_code": "669", "name": "Santoor Soap 41/", "aliases": None},
    {"product_id": 2, "sku_code": "667", "name": "Santoor Soap 10/-", "aliases": None},
    {"product_id": 3, "sku_code": "1182", "name": "Santoor Soap 43 gm", "aliases": None},
    {"product_id": 4, "sku_code": "1030", "name": "Horlicks 5/-", "aliases": None},
    {"product_id": 5, "sku_code": "2069", "name": "Horlics Standard Reffill 500 Gm", "aliases": None},
    {"product_id": 6, "sku_code": "371", "name": "Chik Shampoo 1/-", "aliases": None},
    {"product_id": 7, "sku_code": "2242", "name": "Parle G Rs.5", "aliases": "parle glucose chhota"},
    {"product_id": 8, "sku_code": "624", "name": "Parle G Biscuits 5/-", "aliases": None},
    {"product_id": 9, "sku_code": "9999", "name": "Harsh Eclairs 50 paise", "aliases": None},
]
PACKS = {
    1: [("bx", 90, 9, 91), ("bx", 168, 0, 75), ("pcs", 0, 0, 5)],
    2: [("bx", 54, 4, 40)], 3: [("bx", 72, 1, 10)], 4: [("bx", 720, 0, 52)], 5: [("pcs", 0, 0, 3)],
    6: [("bx", 960, 50, 300)], 7: [("bx", 144, 655, 900)], 8: [("bx", 72, 0, 20)], 9: [],
}


class FakeRepo:
    def search_index(self):
        return INDEX

    def variants(self, product_id, sku, user_id):
        return [{"product_id": product_id, "uom_code": u, "pcs_per_unit": Decimal(p), "home_sellable_qty": Decimal(h),
                 "total_sellable_qty": Decimal(t)} for u, p, h, t in PACKS[product_id]]


class ScriptedModel(BaseChatModel):
    """Answers each prompt with script(kind, text): kind is 'interpret' or 'rank'."""
    script: object
    calls: list = []

    @property
    def _llm_type(self):
        return "scripted"

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        system = messages[0].content
        kind = "rank" if "Rank the products" in system else "interpret"
        text = messages[-1].content if kind == "interpret" else system
        self.calls.append(kind)
        answer = self.script(kind, text)
        if isinstance(answer, Exception):
            raise answer
        content = answer if isinstance(answer, str) else json.dumps(answer)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content))])


def echo(kind, text):
    """A well-behaved model: product = the message words, rank = listed order, not confident."""
    if kind == "rank":
        return {"ranking": [1, 2, 3, 4, 5, 6], "confident": False}
    m = re.search(r"\b(\d+)\s*(box|dabba|peti|pieces|pcs)\b", text)
    return {"intent": "new_product", "product": text, "quantity": int(m.group(1)) if m else None,
            "unit": m.group(2) if m else None, "pack_size": None}


def agent(script=echo):
    model = ScriptedModel(script=script, calls=[])
    return ProductResolver(FakeRepo(), model), model


def say(r, *msgs, thread="t"):
    out = None
    for m in msgs:
        out = r.turn(thread, m, 29)
    return out


def test_exact_unique_match_resolves_without_ranking():
    r, model = agent()
    out = say(r, "2 box Horlicks 5/-")
    assert out["kind"] == "resolved"
    assert out["resolution"] == {"product_id": 4, "sku_code": "1030", "product": "Horlicks 5/-", "uom_code": "bx",
                                 "pcs_per_unit": Decimal(720), "qty": 2}
    assert model.calls == ["interpret"]


def test_never_picks_a_product_the_search_did_not_return():
    def liar(kind, text):
        if kind == "rank":
            return {"ranking": [99, 0, -1, "Dove Soap", 2], "confident": True}
        return {"intent": "new_product", "product": "dove soap premium", "quantity": 3, "unit": "box"}
    r, _ = agent(liar)
    out = say(r, "santoor soap ke 3 box")
    assert out["kind"] == "question"
    offered = re.findall(r"\(SKU (\d+)\)", out["text"])
    assert set(offered) <= {"669", "667", "1182"} and "dove" not in out["text"].lower()
    default = re.findall(r"\(SKU (\d+)\)", say(agent()[0], "santoor soap ke 3 box")["text"])
    assert offered[0] == default[1]                              # the one valid rank (2) comes first


def test_misspelling_is_confirmed_not_picked():
    r, _ = agent()
    out = say(r, "horliks 5 rs 2 dabba")
    assert out["kind"] == "question" and "Did you mean Horlicks 5/- (SKU 1030)?" in out["text"]
    out = say(r, "haan")
    assert out["kind"] == "resolved" and out["resolution"]["sku_code"] == "1030" and out["resolution"]["qty"] == 2


def test_rejecting_a_suggestion_asks_again():
    r, _ = agent()
    say(r, "horliks 5 rs 2 dabba")
    out = say(r, "nahi")
    assert out["kind"] == "help" and "type the product name again" in out["text"]


@pytest.mark.parametrize("pick, position", [("the second one", 2), ("doosra", 2), ("2", 2), ("pehla wala", 1),
                                            ("last one", 3), ("option 3", 3), ("teesra wala", 3)])
def test_choosing_from_a_list(pick, position):
    r, _ = agent()
    out = say(r, "santoor soap ke 3 box")
    offered = re.findall(r"\(SKU (\d+)\)", out["text"])
    assert out["kind"] == "question" and len(offered) == 3
    say(r, pick)
    state = r.graph.get_state({"configurable": {"thread_id": "t"}}).values
    assert state["product"]["sku_code"] == offered[position - 1]


def test_out_of_range_choice_asks_again():
    r, _ = agent()
    say(r, "santoor soap ke 3 box")
    out = say(r, "7")
    assert "Please pick a number from 1 to 3" in out["text"]


def test_make_it_10_changes_only_the_quantity():
    r, _ = agent()
    first = say(r, "2 box Horlicks 5/-")
    again = say(r, "make it 10")
    assert again["kind"] == "resolved"
    assert again["resolution"] == dict(first["resolution"], qty=10)
    assert say(r, "15 kar do")["resolution"]["qty"] == 15


def test_several_packs_are_asked_and_a_written_pack_size_narrows():
    r, _ = agent()
    out = say(r, "Santoor Soap 41/ 3 box")
    assert out["kind"] == "question" and "box of 90 pcs" in out["text"] and "box of 168 pcs" in out["text"]
    assert "sold per piece" not in out["text"]                  # unit "box" narrows the list
    out = say(r, "2")
    assert out["resolution"]["pcs_per_unit"] == 168


def test_number_after_the_name_is_not_taken_as_quantity():
    def model(kind, text):
        return {"ranking": [1], "confident": False} if kind == "rank" else \
            {"intent": "new_product", "product": "santoor soap", "quantity": 41}
    r, _ = agent(model)
    out = say(r, "santoor soap 41")
    assert "comes in more than one pack" in out["text"]           # Santoor Soap 41/ picked exactly; no quantity
    out = say(r, "1")
    assert out["kind"] == "question" and "How many boxes" in out["text"]
    assert say(r, "4")["resolution"]["qty"] == 4


def test_alias_is_searched():
    r, _ = agent()
    out = say(r, "parle glucose chhota 5 box")
    assert out["kind"] == "resolved" and out["resolution"]["sku_code"] == "2242"


def test_sku_alone():
    r, _ = agent()
    out = say(r, "1030")
    assert "How many" in out["text"]


def test_no_stock_and_not_found():
    r, _ = agent()
    assert say(r, "5 box Harsh Eclairs 50 paise")["kind"] == "no_stock"
    assert say(r, "xyzqwe tablet 5 box", thread="u")["kind"] == "not_found"


def test_not_found_keeps_the_open_list():
    r, _ = agent()
    say(r, "santoor soap ke 3 box")
    out = say(r, "xyzqwe")
    assert "couldn't find" in out["text"] and "Santoor Soap 41/" in out["text"]
    first = re.findall(r"\(SKU (\d+)\)", out["text"])[0]
    say(r, "1")
    assert r.graph.get_state({"configurable": {"thread_id": "t"}}).values["product"]["sku_code"] == first


def test_model_failure_falls_back_to_the_officers_words_and_never_guesses():
    r, _ = agent(lambda kind, text: ConnectionError("model down"))
    out = say(r, "horliks 5 rs 2 dabba")
    assert out["kind"] == "question" and "Did you mean Horlicks 5/-" in out["text"]
    assert any(t.get("ok") is False for t in out["trace"])


def test_garbage_model_output_is_ignored():
    r, _ = agent(lambda kind, text: "not json at all")
    out = say(r, "chik shampoo 1/- 5 box")
    assert out["kind"] == "resolved" and out["resolution"]["sku_code"] == "371" and out["resolution"]["qty"] == 5


def test_reset():
    r, _ = agent()
    say(r, "santoor soap ke 3 box")
    assert say(r, "cancel")["kind"] == "help"
    assert r.graph.get_state({"configurable": {"thread_id": "t"}}).values["candidates"] == []


def test_threads_are_separate():
    r, _ = agent()
    say(r, "santoor soap ke 3 box", thread="a")
    out = say(r, "2", thread="b")                               # in a fresh chat "2" is a SKU lookup
    assert out["kind"] == "not_found"
    assert not r.graph.get_state({"configurable": {"thread_id": "b"}}).values.get("product")
    assert len(r.graph.get_state({"configurable": {"thread_id": "a"}}).values["candidates"]) == 3


@pytest.mark.parametrize("msg, stage, offered, expect", [
    ("the second one", "choose_product", 3, ("choose", 2)),
    ("dusra wala", "choose_pack", 3, ("choose", 2)),
    ("haan ji", "confirm_product", 1, ("confirm", None)),
    ("nahi", "confirm_product", 1, ("reject", None)),
    ("make it 10", "resolved", 0, ("set_quantity", 10)),
    ("10 kar do", "resolved", 0, ("set_quantity", 10)),
    ("bees box", "need_qty", 0, ("set_quantity", 20)),
    ("santoor soap", "resolved", 0, (None, None)),
    ("mujhe 2 chahiye", "choose_product", 3, ("set_quantity", 2)),
    ("no 2", "choose_product", 3, ("choose", 2)),
])
def test_follow_up_parser(msg, stage, offered, expect):
    assert follow_up(msg, stage, offered) == expect


def test_agent_names_no_provider_and_no_model():
    src = (ROOT / "app" / "agents" / "product_resolver.py").read_text().lower()
    for word in ("langchain_openai", "chatopenai", "ollama", "google", "gemini", "qwen", "gemma", "openai"):
        assert word not in src, word


def test_factory_reads_provider_from_config():
    import config
    from models import make_chat_model
    s = config.Settings(llm_provider="openai_compatible", llm_model="m", llm_base_url="http://127.0.0.1:9/v1",
                        llm_api_key=None, llm_timeout=1, llm_temperature=0, port=0)
    assert isinstance(make_chat_model(s), BaseChatModel)
    with pytest.raises(SystemExit):
        make_chat_model(config.Settings(**{**s.__dict__, "llm_provider": "nope"}))
    with pytest.raises(ModuleNotFoundError) as e:                # Gemini package not installed (by design)
        make_chat_model(config.Settings(**{**s.__dict__, "llm_provider": "google_genai"}))
    assert "langchain_google_genai" in str(e.value)
