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
