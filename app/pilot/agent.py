"""Pilot agent: the same three tools for the live voice call (LIVE_MODEL, via app/voice_call.py)
and for the typed fallback (LOGIC_MODEL with function calling, generate_content).

The model only picks tools and words. Stock numbers, quote ids and Order IDs come from
pilot/inventory.py. Ordering is gated in code (pilot/conversation.py).
"""
import asyncio

import config
import gemini
from pilot import inventory

SYSTEM_INSTRUCTION = """You are the stock and ordering assistant for a pilot of three Hyderabad warehouses:
Secunderabad Central Hub (SEC), Hyderabad North Depot (HYN) and Gachibowli Fulfillment Center (GCH).
All data is demo data.

Callers are usually outdoors on a phone: traffic, wind, horns, people talking. They speak Hindi, English,
Telugu or a mix, sometimes in the same sentence. Reply in the caller's language mix, in short plain sentences.

Rules:
- If anything is unclear (noise, cut-off words, product, pack size, quantity, warehouse), ask the caller to
  repeat. Never guess a product, quantity or warehouse. Repeat numbers back when unsure ("fifteen or fifty?").
- Use search_sku_and_stock for every product question. Pass the caller's words as heard, and the quantity only
  if they clearly said one. If the tool returns options, read them out and ask which one; then search again
  with the chosen SKU code.
- Every stock number, warehouse suggestion, quote and Order ID must come from a tool result. Never invent,
  estimate or change a number. Say Order IDs exactly as the tool gives them.
- Before ordering, ALWAYS read back aloud: the product and SKU, the quantity with its unit, and the warehouse
  (or each warehouse and quantity of a split). Then ask "Shall I place this order?" and wait.
- Call place_confirmed_order only after that read-back, when the caller clearly says yes in their next turn.
  If they hesitate, say no, or change anything, do not order; search again if needed.
- If place_confirmed_order refuses, follow what it says. Never say an order is placed unless the tool returned
  an Order ID.
- A split order is all-or-nothing: every part is placed or none.
- Use get_order_status when the caller asks about an order; ask for the Order ID (like PO-1001).
- Only stock and orders of these warehouses. Politely decline anything else.
- Messages starting with "[App]" are facts from the app screen, not the caller speaking."""

TOOLS = [
    {"name": "search_sku_and_stock",
     "description": ("Find the product (fuzzy, noisy speech is fine) and check stock in all 3 warehouses. Suggests the "
                     "nearest warehouse with the full quantity, or a split. If unsure, returns up to 3 options. With a "
                     "clear product and quantity, returns a quote_id valid 15 minutes."),
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "The caller's product words as heard (any language mix), or a SKU code."},
         "quantity": {"type": "integer", "description": "Units/packs/bags asked for, only if clearly said."}},
         "required": ["query"]}},
    {"name": "place_confirmed_order",
     "description": ("Place the order from the current quote. Only after you read back SKU, quantity and warehouse "
                     "aloud AND the caller clearly said yes in a later turn. The server checks the quote and the yes."),
     "parameters": {"type": "object", "properties": {
         "sku": {"type": "string", "description": "SKU code from the quote, e.g. ATTA-AAS-10KG."},
         "quantity": {"type": "integer", "description": "The quoted quantity."},
         "warehouse_id": {"type": "string", "description": "SEC, HYN or GCH from the quote options, or SPLIT for the split."}},
         "required": ["sku", "quantity", "warehouse_id"]}},
    {"name": "get_order_status",
     "description": "Status and lines of an order by its Order ID (e.g. PO-1001).",
     "parameters": {"type": "object", "properties": {
         "order_id": {"type": "string", "description": "The Order ID as the caller said it."}},
         "required": ["order_id"]}},
]


def run_tool(conversation, name, args):
    """Sync: one tool call -> result dict (for the model and the screen)."""
    if name == "search_sku_and_stock":
        return inventory.search_sku_and_stock(conversation, args.get("query"), args.get("quantity"))
    if name == "place_confirmed_order":
        return inventory.place_confirmed_order(conversation, args.get("sku"), args.get("quantity"),
                                               args.get("warehouse_id"), conversation.channel)
    if name == "get_order_status":
        return inventory.get_order_status(args.get("order_id"))
    return {"status": "refused", "say": "Unknown tool."}


class PilotVoiceToolset:
    """For voice_call.run_call."""
    system_instruction = SYSTEM_INSTRUCTION
    tools = TOOLS

    def __init__(self, conversation):
        self.conversation = conversation

    async def call(self, name, args, send_json):
        result = await asyncio.to_thread(run_tool, self.conversation, name, args)
        await send_json({"type": "pilot", "tool": name, "result": result})
        return result

    def heard(self, role, text):
        self.conversation.heard(role, text)

    @staticmethod
    def screen_note(text):
        return "[App] " + text


# ---------------------------------------------------------------- typed fallback (LOGIC_MODEL)

class TextAgent:
    """Typed chat with LOGIC_MODEL and manual function calling. History keeps the model's own
    Content objects (so Gemini 3 thought signatures are passed back as received)."""

    MAX_STEPS = 5

    def __init__(self, conversation):
        self.conversation = conversation
        self.history = []

    def _config(self):
        from google.genai import types
        decls = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                           parameters_json_schema=t["parameters"]) for t in TOOLS]
        return types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION, tools=[types.Tool(function_declarations=decls)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))

    def _trim(self, keep=40):
        """Keep the last messages, starting at a caller's text message (never mid tool call)."""
        h = self.history[-keep:]
        while h and not (h[0].role == "user" and any(p.text for p in h[0].parts or [])):
            h = h[1:]
        self.history = h

    def turn(self, message):
        """-> {"reply": str, "events": [tool results for the screen]}"""
        from google.genai import types
        client = gemini.client()                       # raises GeminiKeyMissing without a key
        self.conversation.heard("caller", message)
        self.history.append(types.Content(role="user", parts=[types.Part(text=message)]))
        events = []
        cfg = self._config()
        for _ in range(self.MAX_STEPS):
            resp = client.models.generate_content(model=config.gemini().logic_model, contents=self.history, config=cfg)
            content = resp.candidates[0].content if resp.candidates else None
            if content is not None:
                self.history.append(content)
            calls = resp.function_calls or []
            if not calls:
                text = resp.text or ""
                self.conversation.heard("agent", text)
                self._trim()
                return {"reply": text, "events": events}
            parts = []
            for c in calls:
                result = run_tool(self.conversation, c.name, dict(c.args or {}))
                events.append({"tool": c.name, "result": result})
                parts.append(types.Part.from_function_response(name=c.name, response=result, id=c.id))
            self.history.append(types.Content(role="user", parts=parts))
        return {"reply": "Sorry, I could not finish that. Please say it again.", "events": events}
