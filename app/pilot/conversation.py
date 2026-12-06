"""One caller conversation (a voice call or a typed chat) and the order gate.

place_confirmed_order is accepted only when, for the quote being ordered:
  1. the agent has spoken (the read-back) after the quote was made, and
  2. the caller has spoken in a LATER turn than that read-back started, and
  3. the caller's latest turn contains a clear yes and no "no" words.
The words are checked in code from the call transcription (or the typed message), not from the
model's say-so. This cannot prove the read-back was complete; the system instruction requires it.
"""
import re
import secrets

YES = re.compile(r"\b(yes|yeah|yep|haan|haa|han|ha|haanji|ji|theek|thik|ok|okay|okk|confirm|confirmed|correct|"
                 r"sahi|bilkul|pakka|done|sure|avunu|avnu|sare|sari|kar\s*do|kardo|karo|place\s+it|go\s+ahead|"
                 r"cheyyandi|cheyandi|chey)\b|हाँ|हां|हा\b|जी|ठीक|करो|कर\s*दो|अवुनु|అవును|సరే|ఓకే|చేయండి|ఔను",
                 re.I)
NO = re.compile(r"\b(no|nahi|nahin|nai|nope|mat|ruko|wait|cancel|wrong|galat|vaddu|ledu|kaadu|kadu|stop)\b|"
                r"नहीं|नही|मत|रुको|గలత్|వద్దు|లేదు|కాదు", re.I)


class Conversation:
    def __init__(self, home, channel):
        self.id = "C-" + secrets.token_hex(6)
        self.home = home
        self.channel = channel             # "voice" | "text"
        self.caller_turn = 0
        self.caller_text = ""
        self._last_role = None
        self._quotes = {}                  # quote_id -> {"turn": caller turn when made, "read_back": turn or None}

    def heard(self, role, text):
        if not text:
            return
        if role == "caller":
            if self._last_role != "caller":
                self.caller_turn += 1
                self.caller_text = ""
            self.caller_text += text
        else:
            for q in self._quotes.values():
                if q["read_back"] is None:
                    q["read_back"] = self.caller_turn
        self._last_role = role

    def quote_made(self, quote_id):
        self._quotes[quote_id] = {"turn": self.caller_turn, "read_back": None}
        # The agent's speech after this point is the read-back; text already said doesn't count.
        self._last_role = "tool"

    def order_placed(self, quote_id):
        self._quotes.pop(quote_id, None)

    def gate(self, quote_id):
        """None if the order may be placed, else what the agent must do first."""
        q = self._quotes.get(quote_id)
        if q is None:
            return "This quote was not made in this call. Search again, read it back and get a yes."
        if q["read_back"] is None:
            return ("Read back the SKU/product, quantity and warehouse to the caller first, then wait for their "
                    "clear yes in their next turn.")
        if self.caller_turn <= q["read_back"]:
            return "Wait for the caller to answer the read-back with a clear yes."
        said = self.caller_text
        if NO.search(said) or not YES.search(said):
            return ("The caller has not clearly said yes. Ask again: read back SKU, quantity and warehouse and ask "
                    "for yes or no. Do not place the order.")
        return None
