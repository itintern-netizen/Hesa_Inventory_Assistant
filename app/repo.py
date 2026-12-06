"""Database access for the chat app. Runs only the procedures in schema `app`, as wh_app.

Nothing here returns a floor price: app.usp_quote_goods and app.usp_get_quote_goods do not
select it, and quote() also checks the column names it hands on.
"""
import queue
import time
from contextlib import contextmanager

import pymssql

from config import ROOT  # noqa: F401  (puts db/ on sys.path)
from common import connect

FORBIDDEN_COLUMNS = {"floor_price", "delivery_charge", "road_km", "option_total",
                     "carried_floor_price", "transfer_floor_price"}


def _close(conn):
    try:
        conn.close()
    except Exception:
        pass


def _reset(conn):
    """After a procedure error: roll back anything left open. False if the connection is unusable."""
    try:
        cur = conn.cursor()
        cur.execute("IF @@TRANCOUNT > 0 ROLLBACK")
        return True
    except Exception:
        return False


class Repo:
    def __init__(self, connection_factory=None):
        """connection_factory: a context manager yielding a pymssql connection.
        By default each call opens a new connection as the restricted app login."""
        self._factory = connection_factory or self._app_connection
        self._catalog, self._catalog_at = None, 0.0
        self._index, self._index_at = None, 0.0

    # Reused connections (the app login, autocommit): a new login per call cost a round trip or more on
    # every procedure, several times per chat turn. Idle connections older than POOL_MAX_IDLE are dropped;
    # a connection that failed is closed, not reused; any open transaction is rolled back before reuse.
    POOL_SIZE = 8
    POOL_MAX_IDLE = 300
    _pool = queue.LifoQueue(maxsize=POOL_SIZE)

    @classmethod
    @contextmanager
    def _app_connection(cls):
        conn = None
        while conn is None:
            try:
                c, at = cls._pool.get_nowait()
            except queue.Empty:
                conn = connect("app", autocommit=True)
                break
            if time.time() - at > cls.POOL_MAX_IDLE:
                _close(c)
            else:
                conn = c
        healthy = True
        try:
            yield conn
        except pymssql.Error:
            healthy = _reset(conn)          # a procedure error: keep the connection if it is clean
            raise
        except BaseException:
            healthy = False
            raise
        finally:
            if healthy:
                try:
                    cls._pool.put_nowait((conn, time.time()))
                except queue.Full:
                    _close(conn)
            else:
                _close(conn)

    def _sets(self, sql, params=()):
        with self._factory() as conn:
            cur = conn.cursor(as_dict=True)
            cur.execute(sql, params)
            sets = []
            while True:
                try:
                    sets.append(cur.fetchall())
                except Exception:
                    sets.append([])
                if not cur.nextset():
                    break
            return sets

    def resolve_officer(self, phone):
        rows = self._sets("EXEC app.usp_resolve_officer %s", (phone,))[0]
        return rows[0] if rows else None

    def record_pin_attempt(self, user_id, success):
        rows = self._sets("EXEC app.usp_record_pin_attempt %s, %s", (user_id, 1 if success else 0))[0]
        return bool(rows and rows[0]["allowed"])

    def catalog(self):
        """Product id, SKU and name for every product, cached for 10 minutes."""
        if self._catalog is None or time.time() - self._catalog_at > 600:
            self._catalog = self._sets("EXEC app.usp_product_catalog")[0]
            self._catalog_at = time.time()
        return self._catalog

    def search_index(self):
        """SKU, name and aliases of every product, cached for 10 minutes."""
        if getattr(self, "_index", None) is None or time.time() - self._index_at > 600:
            self._index = self._sets("EXEC app.usp_product_search_index")[0]
            self._index_at = time.time()
        return self._index

    def variants(self, product_id, sku, user_id):  # stock per pack: not cached (it changes with every order)
        rows = self._sets("EXEC app.usp_product_variants %s, %s", (sku, user_id))[0]
        return [r for r in rows if r["product_id"] == product_id]

    def quote(self, user_id, product_id, uom_code, pcs_per_unit, qty):
        header, lines = self._sets("EXEC app.usp_quote_goods %s, %s, %s, %s, %s",
                                   (user_id, product_id, uom_code, pcs_per_unit, qty))
        for row in header + lines:
            bad = FORBIDDEN_COLUMNS & set(row)
            if bad:
                raise RuntimeError(f"quote returned forbidden columns {bad}")
        return header[0], lines

    def policy(self):
        """Every policy setting, read fresh (settings change without a restart)."""
        return self._sets("EXEC app.usp_policy_get")[0]

    def split(self, user_id, product_id, uom_code, pcs_per_unit, qty):
        """Split suggestion across the nearest warehouses within the policy limits. Saves and
        reserves nothing."""
        header, lines = self._sets("EXEC app.usp_split_goods %s, %s, %s, %s, %s",
                                   (user_id, product_id, uom_code, pcs_per_unit, qty))
        for row in header + lines:
            bad = FORBIDDEN_COLUMNS & set(row)
            if bad:
                raise RuntimeError(f"split returned forbidden columns {bad}")
        return header[0], lines

    # ---- orders (migration 015). No procedure here returns a floor price; checked again below.

    def _clean(self, sets):
        for rows in sets:
            for row in rows:
                bad = FORBIDDEN_COLUMNS & set(row)
                if bad:
                    raise RuntimeError(f"order procedure returned forbidden columns {bad}")
        return sets

    def order_place(self, user_id, request_key, quote_id, option_no=None, parts_json=None):
        """-> {"order_id", "already_booked"}. Raises pymssql.Error with the procedure's code."""
        return self._sets("EXEC app.usp_order_place %s, %s, %s, %s, %s",
                          (user_id, request_key, quote_id, option_no, parts_json))[0][0]

    def order_get(self, order_id, user_id):
        header, parts = self._clean(self._sets("EXEC app.usp_order_get %s, %s", (order_id, user_id)))
        return (header[0] if header else None), parts

    def order_list(self, user_id):
        return self._clean(self._sets("EXEC app.usp_order_list %s", (user_id,)))[0]

    def order_history(self, user_id, top=50):
        return self._clean(self._sets("EXEC app.usp_order_history %s, %s", (user_id, top)))[0]

    def order_cancel(self, user_id, order_id):
        return self._sets("EXEC app.usp_order_cancel %s, %s", (user_id, order_id))[0][0]

    def manager_orders(self, manager_id):
        return self._clean(self._sets("EXEC app.usp_manager_orders %s", (manager_id,)))[0]

    def order_decide(self, manager_id, order_id, decision, reason=None):
        return self._sets("EXEC app.usp_order_decide %s, %s, %s, %s", (manager_id, order_id, decision, reason))[0][0]

    def order_dispatch(self, manager_id, order_id):
        return self._sets("EXEC app.usp_order_dispatch %s, %s", (manager_id, order_id))[0][0]

    def order_deliver(self, manager_id, order_id):
        return self._sets("EXEC app.usp_order_deliver %s, %s", (manager_id, order_id))[0][0]

    def head_office_orders(self, user_id, warehouse_id=None):
        """Migration 019: every warehouse's orders, read only; the procedure checks the head office role."""
        return self._clean(self._sets("EXEC app.usp_head_office_orders %s, %s", (user_id, warehouse_id)))[0]

    # ---- pilot: voice call records and report (migration 022). No audio, no transcript, no floor price.

    def order_expire_due(self):
        """Release stock of orders past their approval hold (app.usp_order_expire_due). -> how many."""
        rows = self._sets("EXEC app.usp_order_expire_due")[0]
        return rows[0]["expired_orders"] if rows else 0

    def voice_call_start(self, user_id, language):
        return self._sets("EXEC app.usp_voice_call_start %s, %s", (user_id, language))[0][0]["call_id"]

    def voice_call_resume(self, user_id, call_id):
        return bool(self._sets("EXEC app.usp_voice_call_resume %s, %s", (user_id, call_id))[0][0]["resumed"])

    def voice_call_turn(self, user_id, call_id, reply_ms, sent_ms, tool_ms, basis):
        self._sets("EXEC app.usp_voice_call_turn %s, %s, %s, %s, %s, %s",
                   (user_id, call_id, reply_ms, sent_ms, tool_ms, basis))

    def voice_call_product(self, user_id, call_id, sku):
        self._sets("EXEC app.usp_voice_call_product %s, %s, %s", (user_id, call_id, sku))

    def voice_call_order(self, user_id, call_id, order_id):
        self._sets("EXEC app.usp_voice_call_order %s, %s, %s", (user_id, call_id, order_id))

    def voice_call_end(self, user_id, call_id, reason, stats=None):
        s = stats or {}
        self._sets("EXEC app.usp_voice_call_end %s, %s, %s, %s, %s, %s, %s, %s, %s",
                   (user_id, call_id, reason, s.get("avg_level_db"), s.get("min_level_db"), s.get("noise_db"),
                    None if s.get("noisy_mode") is None else int(bool(s["noisy_mode"])),
                    s.get("asked_again"), s.get("interruptions")))

    def voice_call_review(self, user_id, call_id, result, noise):
        return self._sets("EXEC app.usp_voice_call_review %s, %s, %s, %s", (user_id, call_id, result, noise))[0][0]

    def pilot_report(self, user_id, date_from, date_to):
        summary, calls = self._clean(self._sets("EXEC app.usp_pilot_report %s, %s, %s", (user_id, date_from, date_to)))
        return summary[0], calls

    def head_office_order_parts(self, user_id, order_id):
        return self._clean(self._sets("EXEC app.usp_head_office_order_parts %s, %s", (user_id, order_id)))[0]

    # ---- stock transfers (migration 021). The procedures check role and warehouse; no floor price.

    def transfer_run(self, trigger, user_id=None):
        return self._sets("EXEC app.usp_transfer_run %s, %s", (trigger, user_id))[0][0]

    def transfer_settings(self):
        rows = self._sets("EXEC app.usp_transfer_settings")[0]
        return rows[0] if rows else {}

    def transfer_list_head_office(self, user_id, warehouse_id=None):
        rows, last, settings = self._clean(self._sets("EXEC app.usp_transfer_list_head_office %s, %s",
                                                      (user_id, warehouse_id)))
        return rows, (last[0] if last else None), (settings[0] if settings else {})

    def transfer_list_manager(self, manager_id):
        return self._clean(self._sets("EXEC app.usp_transfer_list_manager %s", (manager_id,)))[0]

    def transfer_decide(self, user_id, transfer_id, action, qty=None, reason=None):
        return self._sets("EXEC app.usp_transfer_decide %s, %s, %s, %s, %s",
                          (user_id, transfer_id, action, qty, reason))[0][0]

    def transfer_dispatch(self, manager_id, transfer_id):
        return self._sets("EXEC app.usp_transfer_dispatch %s, %s", (manager_id, transfer_id))[0][0]

    def transfer_receive(self, manager_id, transfer_id, qty):
        return self._sets("EXEC app.usp_transfer_receive %s, %s, %s", (manager_id, transfer_id, qty))[0][0]

    # ---- aged stock and demand planning (migration 017). Read only; no floor price.

    def aged_stock(self, warehouse_id=None):
        return self._clean(self._sets("EXEC app.usp_aged_stock %s", (warehouse_id,)))[0]

    def planning_inputs(self):
        rows, warehouses, settings = self._clean(self._sets("EXEC app.usp_planning_inputs"))
        return rows, warehouses, settings
