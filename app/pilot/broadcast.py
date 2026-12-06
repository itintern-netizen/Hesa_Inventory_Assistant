"""In-process live updates for the warehouse dashboard (server-sent events).
One app process; on Cloud Run keep max instances at 1 for the demo so every screen sees every order."""
import asyncio
import threading


class Hub:
    def __init__(self):
        self._subs = set()
        self._lock = threading.Lock()

    def subscribe(self):
        q = asyncio.Queue(maxsize=100)
        loop = asyncio.get_running_loop()
        with self._lock:
            self._subs.add((loop, q))
        return (loop, q)

    def unsubscribe(self, sub):
        with self._lock:
            self._subs.discard(sub)

    def publish(self, event):
        """Safe from any thread (orders are placed in worker threads)."""
        with self._lock:
            subs = list(self._subs)
        for loop, q in subs:
            def put(q=q):
                if q.full():
                    q.get_nowait()
                q.put_nowait(event)
            try:
                loop.call_soon_threadsafe(put)
            except RuntimeError:
                self.unsubscribe((loop, q))


hub = Hub()
