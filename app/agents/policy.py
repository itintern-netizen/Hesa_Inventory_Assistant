"""Agent 4: Policy. Plain code, no model.

Reads dbo.policy_rule fresh on every request (app.usp_policy_get), so a change made with
db/policy.py applies to the next message without a restart.

  check()  runs in parallel with Procurement: the settings, and the checks that need only the
           request (minimum order quantity, delivery time, quote validity).
  review() runs after both: the checks that need Procurement's options (approval limit,
           interstate transfer).

A setting with no value is reported as "not configured" and never blocks anything. No value is
ever assumed for it. Approval is reported only when approval_limit_rs is set.
"""
import time
from decimal import Decimal

LABELS = {"max_delivery_km": "distance limit", "enabled_states": "enabled states",
          "quote_valid_minutes": "quote validity", "min_order_qty": "minimum order quantity",
          "approval_limit_rs": "approval limit", "delivery_time_days": "delivery time",
          "allow_interstate_transfer": "interstate transfer"}
ORDER = ["max_delivery_km", "enabled_states", "quote_valid_minutes", "min_order_qty", "approval_limit_rs",
         "delivery_time_days", "allow_interstate_transfer"]


def _num(x):
    d = Decimal(x)
    return f"{d:,.0f}" if d == d.to_integral() else f"{d:,}"


def _rs(x):
    return f"Rs {Decimal(x):,.2f}"


class Policy:
    name = "Policy"

    def __init__(self, repo):
        self.repo = repo

    def check(self, resolution):
        """Settings and request-level checks. Never blocks for an unset setting."""
        t0 = time.perf_counter()
        rows = self.repo.policy()
        settings = {r["rule_key"]: r["rule_value"] for r in rows}
        applied, flags, not_configured = [], [], []
        for key in ORDER + sorted(set(settings) - set(ORDER)):
            if key in settings and settings[key] is None:
                not_configured.append(key)
        if settings.get("max_delivery_km"):
            applied.append(f"other warehouses within {_num(settings['max_delivery_km'])} km (straight line)")
        if settings.get("enabled_states"):
            applied.append(f"states {settings['enabled_states'].replace(',', ', ')}")
        if settings.get("quote_valid_minutes"):
            applied.append(f"quote valid {settings['quote_valid_minutes']} minutes")
        if settings.get("min_order_qty"):
            minimum = Decimal(settings["min_order_qty"])
            if Decimal(resolution["qty"]) < minimum:
                flags.append(f"Below the minimum order quantity of {_num(minimum)} units of this pack.")
            else:
                applied.append(f"minimum order {_num(minimum)} units met")
        if settings.get("delivery_time_days"):
            applied.append(f"delivery time {settings['delivery_time_days']} days")
        return {"settings": settings, "applied": applied, "flags": flags, "not_configured": not_configured,
                "seconds": round(time.perf_counter() - t0, 3)}

    def review(self, check, procurement, home_state):
        """Checks that need Procurement's options. Returns the same dict with review results."""
        t0 = time.perf_counter()
        s = check["settings"]
        flags, applied = list(check["flags"]), list(check["applied"])
        rows = [(f"option {o['option_no']}", o) for o in procurement.get("options") or []]
        rows += [(f"split part {p['part_no']}", p) for p in procurement.get("split_parts") or []]

        interstate = s.get("allow_interstate_transfer")
        if interstate == "false" and home_state:
            other = [f"{label} ({o['warehouse']})" for label, o in rows if not o["is_home"] and o["state"] != home_state]
            if other:
                flags.append("Interstate transfer is not allowed by policy: " + ", ".join(other)
                             + " " + ("is" if len(other) == 1 else "are") + " in another state.")
            else:
                applied.append("no interstate transfer needed")
        elif interstate == "true":
            applied.append("interstate transfer allowed")

        approval = None
        limit = s.get("approval_limit_rs")
        if limit is not None and procurement.get("status") not in (None, "error"):
            limit = Decimal(limit)
            totals = [(f"option {o['option_no']}", Decimal(o["goods_total"])) for o in procurement.get("options") or []]
            if procurement.get("split_parts"):
                totals.append(("the split", sum(Decimal(p["goods_total"]) for p in procurement["split_parts"])))
            over = [f"{label} ({_rs(t)})" for label, t in totals if t > limit]
            approval = {"limit": limit, "needed_for": over}
            if over:
                flags.append(f"Manager approval needed above {_rs(limit)}: " + ", ".join(over) + ".")
            elif totals:
                applied.append(f"no approval needed (all at or below {_rs(limit)})")
        out = dict(check, flags=flags, applied=applied, approval=approval)
        out["seconds"] = round(check["seconds"] + time.perf_counter() - t0, 3)
        return out

    @staticmethod
    def text(result):
        """One short policy line (two if something is flagged)."""
        parts = []
        if result["applied"]:
            parts.append("Policy: " + "; ".join(result["applied"]) + ".")
        if result["not_configured"]:
            parts.append("Not configured: " + ", ".join(LABELS.get(k, k) for k in result["not_configured"]) + ".")
        lines = [" ".join(parts)] if parts else []
        lines += result["flags"]
        return "\n".join(lines)
