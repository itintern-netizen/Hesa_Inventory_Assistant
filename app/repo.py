"""Database access for the chat app. Runs only the procedures in schema `app`, as wh_app.

Nothing here returns a floor price: app.usp_quote_goods and app.usp_get_quote_goods do not
select it, and quote() also checks the column names it hands on.
"""
import time
from contextlib import contextmanager

from config import ROOT  # noqa: F401  (puts db/ on sys.path)
from common import connect

FORBIDDEN_COLUMNS = {"floor_price", "delivery_charge", "road_km", "option_total"}


class Repo:
    def __init__(self, connection_factory=None):
        """connection_factory: a context manager yielding a pymssql connection.
        By default each call opens a new connection as the restricted app login."""
        self._factory = connection_factory or self._app_connection
        self._catalog, self._catalog_at = None, 0.0
        self._index, self._index_at = None, 0.0

    @staticmethod
    @contextmanager
    def _app_connection():
        conn = connect("app", autocommit=True)
        try:
            yield conn
        finally:
            conn.close()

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

    def variants(self, product_id, sku, user_id):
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

    # ---- aged stock and demand planning (migration 017). Read only; no floor price.

    def aged_stock(self, warehouse_id=None):
        return self._clean(self._sets("EXEC app.usp_aged_stock %s", (warehouse_id,)))[0]

    def planning_inputs(self):
        rows, warehouses, settings = self._clean(self._sets("EXEC app.usp_planning_inputs"))
        return rows, warehouses, settings
