"""Pilot records of one live voice call (migration 022): officer, start/end, reply time per turn, products
quoted, orders booked by voice, how it ended. No audio, no transcript, no keys, no prices.

Recording never affects the call: every write runs off the event loop and any error is logged and ignored."""
import asyncio
import logging

log = logging.getLogger("voice")


class CallRecord:
    def __init__(self, repo, user_id, language):
        self.repo, self.user_id, self.language = repo, user_id, language
        self.call_id = None
        self._skus = set()

    async def _run(self, fn, *args):
        try:
            return await asyncio.to_thread(fn, *args)
        except Exception as e:
            log.warning("call record skipped: %s", type(e).__name__)
            return None

    async def start(self, resume_call_id=None):
        """A new call, or the dropped call continued (same row) when the browser reconnected."""
        if resume_call_id and await self._run(self.repo.voice_call_resume, self.user_id, resume_call_id):
            self.call_id = resume_call_id
        else:
            self.call_id = await self._run(self.repo.voice_call_start, self.user_id, self.language)
        return self.call_id

    async def turn(self, t):
        """t: voice_call.TurnTimer.report() (ms after the end of the officer's speech)."""
        if self.call_id:
            tool = t.get("tool_ms")
            await self._run(self.repo.voice_call_turn, self.user_id, self.call_id, t.get("first_audio_played"),
                            t.get("first_audio_sent"), tool, t.get("from"))

    async def product(self, sku):
        if self.call_id and sku:
            await self._run(self.repo.voice_call_product, self.user_id, self.call_id, str(sku)[:50])

    async def order(self, order_id):
        if self.call_id and order_id:
            await self._run(self.repo.voice_call_order, self.user_id, self.call_id, int(order_id))

    async def end(self, reason, stats=None):
        """stats: mic levels (dB), background noise (dB), noisy mode, times asked again, interruptions. Numbers only."""
        if self.call_id:
            await self._run(self.repo.voice_call_end, self.user_id, self.call_id, reason, stats or {})
