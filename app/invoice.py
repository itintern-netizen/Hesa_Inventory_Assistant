"""Proforma invoice page for a booked order. Every value comes from app.usp_order_get and is
HTML-escaped. Not a tax invoice: no GSTIN, HSN or tax figures. Delivery charge per supplying warehouse
(migration 020; home 0), or "not set" on older orders. No floor price."""
from decimal import Decimal
from html import escape

from agents.order import STATUS_TEXT
from agents.procurement import IST, UNIT_NAMES, money, pack_text, qty_text

TITLE = "PROFORMA - NOT A TAX INVOICE"


def render(h, parts):
    unit = UNIT_NAMES.get(h["uom_code"], h["uom_code"])
    pack = pack_text(h["uom_code"], h["pcs_per_unit"])
    rows = []
    for p in parts:
        decision = {"pending": "waiting", "approved": "approved", "rejected": "rejected"}.get(p["decision"], p["decision"])
        dl = p.get("delivery_rs")
        rows.append(
            f"<tr><td>{p['part_no']}</td><td>{escape(p['warehouse'])}<br><small>{escape(p['district'] or '')}, "
            f"{escape(p['state'] or '')}</small></td><td>{escape(h['product'])}<br><small>SKU {escape(h['sku_code'])}, "
            f"{escape(pack)}</small></td><td class=num>{escape(qty_text(p['qty']))} {escape(unit)}</td>"
            f"<td class=num>{escape(money(p['unit_price']))}</td><td class=num>{escape(money(p['line_total']))}</td>"
            f"<td class=num>{escape(money(dl) if dl is not None else 'not set')}</td>"
            f"<td>{escape(decision)}; {escape(p['part_status'])}<br><small>{escape(p['incharge_name'] or '')}</small></td></tr>")
    total = sum(Decimal(p["line_total"]) for p in parts)
    dtotal = h.get("delivery_total")
    if dtotal is not None:
        delivery_rows = (f"<tr><td colspan=5>Delivery to {escape(h['home_warehouse'])}</td><td></td>"
                         f"<td class=num>{escape(money(dtotal))}</td><td></td></tr>"
                         f"<tr><td colspan=5><b>Delivered total</b></td><td></td>"
                         f"<td class=num><b>{escape(money(Decimal(total) + Decimal(dtotal)))}</b></td><td></td></tr>")
    else:
        delivery_rows = "<tr><td colspan=5>Delivery charge</td><td></td><td class=num>not set</td><td></td></tr>"
    reason = f"<p>{escape(h['closed_reason'])}</p>" if h.get("closed_reason") else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{escape(h['invoice_no'])} {TITLE}</title>
<link rel="stylesheet" href="/app.css"></head>
<body class="invoice"><main>
<h1>{TITLE}</h1>
<p><b>Proforma no:</b> {escape(h['invoice_no'])} &nbsp; <b>Order:</b> #{h['order_id']} &nbsp;
<b>Date:</b> {(h['created_at'] + IST):%d %b %Y %H:%M} IST &nbsp; <b>Status:</b> {escape(STATUS_TEXT[h['status']])}</p>
{reason}
<p><b>Ordered by:</b> {escape(h['officer'])}<br><b>Deliver to:</b> {escape(h['home_warehouse'])},
{escape(h['home_district'] or '')}, {escape(h['home_state'] or '')}</p>
<table><thead><tr><th>#</th><th>Supplying warehouse</th><th>Product</th><th>Qty</th><th>Price per {escape(unit)}</th>
<th>Amount</th><th>Delivery</th><th>Approval; part</th></tr></thead><tbody>
{''.join(rows)}
</tbody><tfoot>
<tr><td colspan=5>Goods total</td><td class=num>{escape(money(total))}</td><td></td><td></td></tr>
{delivery_rows}
</tfoot></table>
<p class="note">{TITLE}. Prices are the quoted selling prices. Delivery is charged per supplying
warehouse other than home (straight-line km x rate, with a minimum; placeholder rates). This document is for approval only and is not a
demand for payment.</p>
</main></body></html>"""
