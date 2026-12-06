"""Booking by voice on the officer's live call: the gate, enforced here in server code.

A booking is sent to the Order agent (the same "yes" as typing, so the same SQL re-checks of quote
expiry, price and stock, and the same request key against duplicates) only when ALL hold:
  1. prepare_booking put a booking confirmation on screen (the Order agent waits for yes), and the
     agent then spoke (the read-back) and finished that turn WITHOUT being interrupted;
  2. the officer then spoke in a NEW turn after that read-back finished;
  3. the officer's words in that turn (from the live transcription, not the model's say-so) hold a
     clear yes and no "no / stop / wait" word (app/pilot/conversation.py word lists, plus Gujarati);
  4. the quote is still valid, and the confirmation waiting is for the same quote.
If the officer interrupts the read-back, it must be read again (prepare_booking) before a yes counts.
"No", "stop", "wait" or anything unclear books nothing.

Outdoor noise: answer() treats silence, "hmm", a lone "ha"/"ji", a question or a long sentence as unclear.

This cannot prove the read-back was complete or correct; the system instruction requires it, and the
confirmation card on screen shows the same product, pack, quantity, warehouses and price.
"""
import datetime as dt
import re
import threading

from pilot.conversation import NO as NO_BASE, YES as YES_BASE

# Gujarati (script and Latin) added to the pilot's Hindi, English and Telugu words.
# Gujarati-script words must stand alone (\b does not work after Gujarati vowel signs), so "હા" does not
# match inside a longer word.
_GU = "\u0A80-\u0AFF"


def _gu_words(*words):
    return r"(?<![" + _GU + r"])(?:" + "|".join(words) + r")(?![" + _GU + r"])"


YES_GU = re.compile(r"\b(barabar|haji|hauji)\b|" + _gu_words("હા", "હાં", "હાજી", "બરાબર", "ઠીક", "કરો", r"કરી\s*દો"), re.I)
NO_GU = re.compile(r"\b(na|nathi|nai|thobho|ubho\s*raho)\b|"
                   + _gu_words("ના", "નહીં", "નહિ", "નથી", "થોભો", "રોકો", r"ઊભા\s*રહો"), re.I)


# Outdoor noise: a laugh, a cough or traffic can be transcribed as a short sound like "ha", "ji" or "hmm".
# Those alone are not a yes; with another yes word ("ha ji", "haan ji", "ha kar do") they are.
WEAK_YES = {"ha", "han", "ji", "हा", "जी", "haji"}
FILLER_SOUNDS = re.compile(r"^(h+m+|m+|u+h+|u+m+|a+h+|o+h+|e+h+|hmm+|uh-?huh)$", re.I)
# A yes inside a question is not an answer ("haan, price kya hai?").
QUESTION = re.compile(r"\?|\b(kya|kitna|kitne|kaun|kaunsa|kab|kahan|kyun|what|which|how|when|where|why|price|rate|"
                      r"enti|entha|ela|ketla|ketlu|shu|kem)\b|क्या|कितना|कितने|ఎంత|ఏమి|કેટલા|શું", re.I)


def _tokens(t):
    return [w.lower() for w in re.findall(r"[\w\u0900-\u0DFF]+", t)]


def answer(text):
    """'yes', 'no' or 'unclear' for the officer's words (live transcription). Any no-word wins.
    Silence, filler sounds ("hmm"), a lone short sound ("ha", "ji"), a question, or a long sentence
    with a yes somewhere in it are all 'unclear': the agent asks again and nothing is booked."""
    t = " ".join((text or "").split())
    if not t:
        return "unclear"
    if NO_BASE.search(t) or NO_GU.search(t):
        return "no"
    words = _tokens(t)
    if not words or all(FILLER_SOUNDS.match(w) for w in words):
        return "unclear"
    if QUESTION.search(t) or len(words) > 6:
        return "unclear"
    if not (YES_BASE.search(t) or YES_GU.search(t)):
        return "unclear"
    strong = [w for w in words if w not in WEAK_YES and not FILLER_SOUNDS.match(w)]
    if not strong and len(words) < 2:
        return "unclear"                       # one short sound alone ("ha", "ji")
    return "yes"


class BookingGate:
    """Per call. States: idle -> reading (read-back being spoken) -> answer (waiting for the officer's
    new turn) -> idle. reading + interruption -> reread (prepare_booking must run again)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.state = "idle"
        self.quote_id = None
        self.expires_at = None
        self._agent_spoke = False
        self._interrupted = False
        self.caller_text = ""          # the officer's words since the read-back (or last re-ask) finished

    def readback_started(self, quote_id, expires_at):
        with self._lock:
            self.state, self.quote_id, self.expires_at = "reading", quote_id, expires_at
            self._agent_spoke = self._interrupted = False
            self.caller_text = ""

    def clear(self):
        with self._lock:
            self.state, self.quote_id, self.expires_at = "idle", None, None
            self.caller_text = ""

    def heard(self, role, text):
        if not text:
            return
        with self._lock:
            if role == "agent":
                if self.state == "reading":
                    self._agent_spoke = True
            elif self.state == "answer":
                self.caller_text += text

    def event(self, kind):
        """Live events: "interrupted" (the officer spoke over the agent) and "turn_complete"."""
        with self._lock:
            if kind == "interrupted" and self.state == "reading":
                self._interrupted = True
            elif kind == "turn_complete":
                if self.state == "reading" and self._agent_spoke:
                    # The read-back turn ended. Interrupted: it must be read again first.
                    self.state = "reread" if self._interrupted else "answer"
                    self.caller_text = ""
                elif self.state == "answer":
                    # The agent spoke again (e.g. asked "yes or no?"): only the next turn counts.
                    self.caller_text = ""

    def expired(self):
        e = self.expires_at
        return e is not None and e <= dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)

    def decide(self):
        """-> ("book", None) | ("no", why) | ("wait", why). Does not change state."""
        with self._lock:
            state, said = self.state, self.caller_text
        if state == "idle":
            return "wait", ("Nothing is waiting for confirmation. When the officer wants to book, call prepare_booking "
                            "and read it back.")
        if state == "reread":
            return "wait", ("The officer interrupted the read-back. Call prepare_booking again and read back product, "
                            "pack, quantity, warehouse(s) and the final delivered price in full, then ask yes or no.")
        if state == "reading":
            return "wait", "Finish the read-back first, then ask yes or no and wait for the officer's answer."
        if self.expired():
            return "no", "The quote has expired. Nothing was booked. Ask for the product again for a fresh quote."
        a = answer(said)
        if a == "yes":
            return "book", None
        if a == "no":
            return "no", "The officer said no, stop or wait. Nothing was booked."
        return "wait", ("The officer's answer was not a clear yes. Nothing was booked. Ask again: yes or no? "
                        "Book only on a clear yes.")
