#!/usr/bin/env bash
# Read-only smoke checks against the deployed service. Creates no order. You run it; it prints PASS/FAIL/SKIP.
#
#   export PROJECT_ID=my-project REGION=asia-south1        (or: export URL=https://...run.app)
#   export SMOKE_PHONE=...  SMOKE_PASSWORD=...             (optional: a field officer; enables the search check)
#   ./deploy/smoke_checks.sh
#
# The search check signs in as that officer (one normal sign-in, counted by the PIN lockout), sends one
# product question to /api/chat (a quote only: nothing is ordered) and compares the officer's order list
# before and after. Credentials are read from the environment and never printed.
# NOTE: /api/chat uses Gemini for routing if GEMINI_API_KEY is set, so this one check makes a model call.
set -uo pipefail
set +x
URL="${URL:-}"
if [ -z "$URL" ]; then
  : "${PROJECT_ID:?set PROJECT_ID and REGION, or URL}"; : "${REGION:?set REGION}"
  URL="$(gcloud run services describe "${SERVICE:-warehouse-app}" --project "$PROJECT_ID" --region "$REGION" --format='value(status.url)')"
fi
URL="${URL%/}"
QUERY="${SMOKE_QUERY:-rice 25 kg price}"
jar="$(mktemp)"; body="$(mktemp)"; trap 'rm -f "$jar" "$body"' EXIT
fail=0
ok()   { echo "PASS  $1"; }
bad()  { echo "FAIL  $1"; fail=1; }
skip() { echo "SKIP  $1"; }
code() { curl -sS -o "$body" -w '%{http_code}' --max-time 60 "$@" 2>/dev/null || echo 000; }

echo "Checking $URL"
c=$(code "$URL/_ingress_ok");               [ "$c" = 200 ] && ok "ingress is up" || bad "ingress /_ingress_ok -> HTTP $c"
c=$(code "$URL/api/me");                    { [ "$c" = 200 ] && grep -q '"signed_in"' "$body"; } && ok "backend + API answer (/api/me)" || bad "/api/me -> HTTP $c"
c=$(code "$URL/");                          { [ "$c" = 200 ] && grep -qi '<html' "$body"; } && ok "sign-in page loads (/)" || bad "/ -> HTTP $c"
c=$(code "$URL/manager");                   [ "$c" = 200 ] && ok "manager page loads (/manager)" || bad "/manager -> HTTP $c"
c=$(code "$URL/head-office");               [ "$c" = 200 ] && ok "head office page loads (/head-office)" || bad "/head-office -> HTTP $c"

# Must NOT be reachable from outside
for p in /docs /openapi.json /redoc /app.js /manager.js /planning.js; do
  c=$(code "$URL$p")
  if [ "$c" = 200 ]; then bad "$p is exposed (HTTP 200)"; else ok "$p is not served (HTTP $c)"; fi
done
c=$(code -X POST "$URL/_ops/backup");       [ "$c" = 403 ] || [ "$c" = 404 ] && ok "backup endpoint refuses a call without the token (HTTP $c)" || bad "/_ops/backup without token -> HTTP $c"
c=$(code "$URL/api/orders");                [ "$c" = 401 ] && ok "orders need a sign-in (401)" || bad "/api/orders without sign-in -> HTTP $c"

# Read-only product search as an officer
if [ -z "${SMOKE_PHONE:-}" ] || [ -z "${SMOKE_PASSWORD:-}" ]; then
  skip "product search (set SMOKE_PHONE and SMOKE_PASSWORD of a field officer to run it)"
else
  payload="$(printf '{"phone":"%s","password":"%s"}' "$SMOKE_PHONE" "$SMOKE_PASSWORD")"
  c=$(code -c "$jar" -X POST -H 'Content-Type: application/json' -d "$payload" "$URL/api/login")
  if [ "$c" != 200 ]; then bad "officer sign-in -> HTTP $c (not retrying: failed attempts count towards the lockout)"
  else
    ok "officer sign-in"
    c=$(code -b "$jar" "$URL/api/orders"); before="$(grep -o '"order_id"' "$body" | wc -l)"
    c=$(code -b "$jar" -X POST -H 'Content-Type: application/json' -d "$(printf '{"message":"%s"}' "$QUERY")" "$URL/api/chat")
    if [ "$c" = 200 ] && grep -q '"reply"' "$body"; then ok "product search answered (/api/chat)"; else bad "/api/chat -> HTTP $c"; fi
    grep -q -i 'floor' "$body" && bad "the reply mentions the floor price" || ok "no floor price in the reply"
    c=$(code -b "$jar" "$URL/api/orders"); after="$(grep -o '"order_id"' "$body" | wc -l)"
    [ "$before" = "$after" ] && ok "no order was created ($before orders before and after)" || bad "order count changed: $before -> $after"
    curl -sS -o /dev/null -b "$jar" -X POST "$URL/api/logout" 2>/dev/null
  fi
fi

echo
[ "$fail" = 0 ] && echo "All checks passed. Test the voice call by hand." || { echo "Some checks FAILED."; exit 1; }
