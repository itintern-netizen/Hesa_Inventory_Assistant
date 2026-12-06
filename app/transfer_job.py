"""Background stock-transfer check, inside the backend: plain code calling app.usp_transfer_run (SQL, no
model, no external API). Every transfer_check_minutes (policy setting, read each cycle; default 15)
plus head office "Check now". Two app processes are safe: the procedure takes a database lock.

Off when TRANSFER_JOB=off in the environment (e.g. a second copy of the app started only to check it).
"""
import logging
import os
import threading

log = logging.getLogger("uvicorn.error")
FIRST_DELAY_SECONDS = 60
DEFAULT_MINUTES = 15


class TransferJob:
    def __init__(self, repo):
        self.repo = repo
        self._stop = threading.Event()
        self._thread = None

    @staticmethod
    def enabled():
        return os.environ.get("TRANSFER_JOB", "on").strip().lower() not in ("off", "0", "false", "no")

    def minutes(self):
        try:
            m = int(self.repo.transfer_settings().get("check_minutes") or DEFAULT_MINUTES)
        except Exception:
            m = DEFAULT_MINUTES
        return max(1, m)

    def run_once(self):
        try:
            r = self.repo.transfer_run("timer")
            if r["created_count"] or r["cancelled_count"]:
                log.info("transfer check: %s new suggestion(s), %s cancelled", r["created_count"], r["cancelled_count"])
        except Exception as e:                      # keep the loop alive; the next cycle tries again
            log.warning("transfer check failed: %s", str(e).split("DB-Lib")[0][:200])

    def _loop(self):
        delay = FIRST_DELAY_SECONDS
        while not self._stop.wait(delay):
            self.run_once()
            delay = self.minutes() * 60

    def start(self):
        if self.repo is None:
            return
        if not self.enabled():
            log.info("transfer check: off (TRANSFER_JOB=off)")
            return
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="transfer-check", daemon=True)
            self._thread.start()
            log.info("transfer check: every %s minutes (policy transfer_check_minutes)", self.minutes())

    def stop(self):
        self._stop.set()


class HoldReleaseJob:
    """Every minute: release the stock of orders still waiting for approval past their hold time
    (app.usp_order_expire_due, the same procedure every order screen already runs first). Without it, a
    lapsed hold kept stock reserved until someone opened an order screen, so quotes, splits and transfer
    checks saw less stock than was really free. Off together with TRANSFER_JOB=off."""
    SECONDS = 60

    def __init__(self, repo):
        self.repo = repo
        self._stop = threading.Event()
        self._thread = None

    def _loop(self):
        while not self._stop.wait(self.SECONDS):
            try:
                n = self.repo.order_expire_due()
                if n:
                    log.info("order holds: released the stock of %s order(s) past their hold time", n)
            except Exception as e:
                log.warning("order hold release failed: %s", str(e).split("DB-Lib")[0][:200])

    def start(self):
        if self.repo is None or not TransferJob.enabled() or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="hold-release", daemon=True)
        self._thread.start()
        log.info("order holds: lapsed holds released every %s s", self.SECONDS)

    def stop(self):
        self._stop.set()
