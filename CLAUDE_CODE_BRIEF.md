# Warehouse voice ordering agent: build brief

## How to work
- Start by inspecting the repo and database, then give a plan. Wait for approval before writing code.
- Say what you will do before each step.
- Never invent data. Test values must be labelled TEST in the database and in every reply that uses them.
- Never drop the `inventory` database or delete data files without asking.
- Never commit `.env`, Excel or CSV files.

## What we are building
A voice-first inventory agent for Hesaathi field officers. An officer asks for stock in everyday language, gets final prices on the spot, and places an order. Managers approve large orders.

## Current state
Folder: `C:\Projects\Wearhouse_Ass` (WSL: `/mnt/c/Projects/Wearhouse_Ass`).

| Item | Detail |
|---|---|
| Database | SQL Server 2022 in Docker, container `warehouse-sqlserver`, `localhost:1436`, database `inventory` |
| Other containers | Ports 1433, 1434 and 1435 belong to other projects. Do not touch them |
| Files | `docker-compose.yml`, `.env`, `requirements.txt`, `db/schema.sql`, `db/load.py`, `data/` |
| Loaded and verified | 59 warehouses (all with addresses), 1,820 products, 5,063 stock rows, 2,281 stock lots |
| Snapshot date used | 2026-12-04 (confirm this is the report's real date) |

Check first:
- `data/` may not hold both inputs (`inventory_with_address.xlsx`, `Warehouse (1).xlsx`). The folder was reorganised by hand.
- `db/load.py` default paths may still point to the old locations.
- `schema.sql` is for a new database only. Make further changes as separate migration scripts.

### Data facts
- Stock is held per warehouse, product, unit and pack size. `pcs_per_unit = 0` means no pack size given.
- Loose pieces are stored separately from full units.
- 45 rows have negative figures. They are kept in history only.
- `Issued - Outward = Available` held on about 99.7% of packed rows, so "Issued" appears to mean stock received. Unconfirmed.
- Excluded from the load: `TG-Hyd-WH-Test`, `GJ-HO Stock Reconciliation`, `MP-HO Stock Reconciliation`.

## Call flow
1. Identify the officer by phone number plus PIN. This gives the home warehouse.
2. Confirm product, unit, pack size and quantity. Ask if more than one matches.
3. If the home warehouse has the full quantity, quote it only, with no delivery charge.
4. Otherwise find warehouses by distance from the home warehouse, ignoring state borders.
5. Take the two nearest that hold the full quantity.
6. For each, give product price, delivery charge and final total. Say the cheaper one first.
7. Compare with the mandi rate (rules below).
8. If no single warehouse has the full quantity, say so first, then offer a split order from the nearest warehouses. Show each delivery charge and one combined total.
9. On confirmation, recheck stock and price, then reserve all parts in one transaction or none.
10. Large orders wait for manager approval.
11. If stock cannot be found, say so and record it in `unmet_demand`.

## Price rules
- The report value **includes GST and margin**.
- Floor price per unit = `available_value / (available_qty + available_loose_pcs / pcs_per_unit)`, from the latest snapshot, for the same warehouse, product, unit and pack.
- Never sell below the floor. Enforce this in SQL, not in the prompt.
- Selling price is the floor unless a higher warehouse price exists in `dbo.price`.
- Add no further GST or margin to the product price.
- No usable value or quantity (zero, negative, or loose pieces with no pack size): do not quote. Flag for manual pricing.
- Delivery is added on top and never covers a product price shortfall.
- A quote is valid for 15 minutes.

## Delivery charge (TEST values)
- `base + per_km * distance_km`: TEST base Rs 500, TEST Rs 15 per km.
- Distance: straight line between coordinates times a TEST road factor of 1.3.
- Coordinates are not in the database. Estimate from pincode and mark them as approximate.
- One charge per source warehouse. Keep rates in a table so they can change without code.

## Mandi rates
- Government sources only: data.gov.in (Agmarknet data), with agmarknet.gov.in for manual checking. No Serper or open web results.
- API access is untested. Confirm which dataset offers an API before building on it.
- A daily job stores rate, unit, market, district, state, date and source. No live fetch during a call.
- Use the modal price from the market nearest the home warehouse.
- Claim a saving only if the rate is from the same day, the product matches, the unit has been converted correctly (for example per quintal to a 50 kg bag), and our final total is lower.
- Otherwise say nothing about mandi. Branded FMCG goods get no comparison.
- A mandi rate never lowers our price below the floor.

## Database additions needed
- `app_user`: unique phone, `home_warehouse_id`, PIN stored as a hash.
- `delivery_rate` table.
- `quote` and quote line tables with expiry.
- `mandi_rate`: add unit, district, state, source and fetched time.
- Coordinate source flag on `warehouse`.
- Stored procedures: search and quote, reserve, cancel, approve. The app writes only through procedures.

## Architecture (from the design diagram)
Gemini Live for voice, FastAPI with one `ask_inventory` tool, LangGraph agents, Qdrant for product and policy search, Redis for sessions, LangSmith traces, Key Vault, Azure Container Apps, Azure SQL, and an A2A manager agent for Gemini Enterprise. Background jobs: mandi rates, aged-stock rebalancing, demand planning.

Recommendation: write stock search, split and reservation as plain functions and SQL, not LLM agents.

### Models (decided)
- Use a local open-source LLM for the agent steps.
- The LLM and the embeddings model each sit behind an OpenAI-compatible interface (base URL, model name, API key), read from config or environment.
- No model names in code. Swapping a model is a config change only.

Azure SQL note: `schema.sql` uses `CREATE DATABASE` and `USE`, which need adjusting for deployment.

## Build order
| Step | Build | Done when |
|---|---|---|
| 1 | Migrations, test officers, coordinates, TEST delivery rates | An officer phone resolves to a home warehouse |
| 2 | Search and quote procedure | Tests pass: home stock, two nearest, floor price, unpriced row |
| 3 | Split, reserve, cancel, approve | Two simultaneous orders cannot reserve the same stock |
| 4 | FastAPI, text only | A full order works with no AI |
| 5 | Product resolver with Qdrant | A list of spoken-style names finds the right SKUs |
| 6 | LangGraph supervisor, text chat | A typed request becomes an order |
| 7 | Mandi daily job | No savings claim without a matching same-day rate |
| 8 | Gemini Live voice | The same order works by voice |
| 9 | Manager approval, then A2A | Large orders wait for approval |
| 10 | Azure deployment | Runs outside the laptop |
| 11 | Aged-stock and demand jobs | Only after received dates and order history exist |

## Decisions
- Floor price: when `pcs_per_unit = 0`, use `available_value / available_qty` (ignore loose pieces).
- Lots holding only loose pieces are left out of quotes for now.
- Snapshot date 2026-12-04 is unconfirmed. Do not change loaded data without asking.
- The app connects with a restricted SQL login that can only execute procedures. Its password is in `.env`. The app never uses `sa`.
- Sellable stock = lot on hand - reserved - hold - expired/damaged, in whole units, never below 0. Hold and expired/damaged are in pieces: with a pack size they become full units rounded up; with pack size 0 they are subtracted as units. Cautious temporary rule.
- Quotes use only the latest snapshot date. Selling price per unit is the floor rounded up to the paisa, or a higher current `dbo.price`. Delivery is rounded up to the whole rupee.
- An unpriced warehouse (home included) is skipped and the next priced one is used. `needs_manual_price` only when no warehouse with the full quantity can be priced. One qualifying warehouse gives one option.
- `unmet_demand` is recorded only when total sellable stock across all warehouses is short, with the quantity short.
- Warehouse coordinates are approximate and unverified: 55 from a manual map search (`map_search_approx`, `data/Warehouse_lat_long_pincode.xlsx`) and 4 from the India Post pincode directory (`pincode_approx`). Loaded by `db/load_warehouse_coords.py`; each row's `coord_note` says where it came from.

## Assumptions to confirm
- Delivery goes to the officer's home warehouse.
- Orders are in full units only, no loose pieces.
- Confirmed orders can be cancelled until dispatch.
- Text chat is built before voice.

## Open items
- Real delivery rates. The real rate must account for load size or weight; the TEST rate charges per km only.
- Officer names, phones and home warehouses.
- Approval threshold.
- Verify all 59 warehouse coordinates before go-live. `db/import_verified_coords.py` imports checked values as `geocoded`.
- The map search file says some points are town-centre estimates "from general knowledge" but does not mark which. Identify them.
- TG-Wanaparthy (55): the map search point is 90 km from pincode 509120's India Post point. Confirm the location or the pincode.
- OD-Bhubaneswar-Khordha (43) and OD-Puri (47) share one point and plot number 747/1170 Paragon. Confirm whether they are the same site.
- MP-Dewas (34): the map search point (22.67, 76.74) was 78 km from pincode 455001, so the India Post estimate is used. Confirm the real location.
- Hyderabad ECOM (22), KA-Gulbarga (27) and OD-Nayagarh (46) are missing from the map search file. 22 uses the India Post ECIL S.O. point; 27 and 46 use pincode estimates (27 spreads 19.7 km; 46 rests on one post office).
- The India Post directory has placeholder coordinates (for example latitude 15.5934 across Vadodara district). `db/geo_pincodes.py` flags them; do not load its estimates unreviewed.
- Languages: Telugu, Hindi, English, others.
- Phone call or app. Caller ID needs a telephony call.
- Whether inter-state supply is allowed (accounts team).
- When unapproved reservations are released.
- Product aliases officers actually say.
- Received dates for aged stock.
- Hold and expired/damaged stock: is the report's Available already net of them? Check on 2026-12-04: of 285 rows with hold or expired/damaged above 0, Available value = Issued - Outward on all 285 and Available qty = Issued - Outward on 231 (81%); only 21 fit "Available already excludes hold and expired". So Available looks gross of them, and quotes subtract them (cautious temporary rule, see Decisions). Under that rule 27 rows have nothing sellable. Confirm with the report owner.
- Quoting assumes one lot per warehouse, product, unit and pack (true today). Step 3 must revisit this before lots are split, for example by received date.

## Chat app (built on step 2; step 3 not started)

- `app/` — FastAPI, one page, bound to 127.0.0.1 (`HOST` in `app/config.py`). Connects only as `wh_app`. No Qdrant, Redis or voice.
- LLM: Gemini only (google-genai SDK, Google AI Studio key `GEMINI_API_KEY`): `LOGIC_MODEL` for the agents, `LIVE_MODEL` for voice calls, `EMBED_MODEL` for the pilot SKU search. No local models.
- The LLM only extracts product words, quantity, unit and pack size. `app/llm.py:validate` keeps a value only if it appears in the officer's own words; otherwise the app asks. The LLM never sees stock, prices, distances or warehouse names, and its text is never shown.
- Product matching is in Python over `app.usp_product_catalog`. One product is picked only when every typed word matches its name; misspellings or several matches always give a numbered list. Packs come from `app.usp_product_variants`; several packs also give a list.
- Migration 010: goods-only quotes (`app.usp_quote_goods`, `delivery_mode = 'not_set'`) for real officers only (THROW 50612 for TEST officers). No floor price and no delivery columns are returned. The reply says "Delivery charge not set" and sorts warehouses by straight-line distance. (Extended by migration 011: see the price comparison decision below.) `app.usp_quote` (TEST rate) is unchanged for the step 2 tests.
- Real officers: `db/add_officer.py` (preview, then `--apply`); PIN set by the officer with `db/set_officer_pin.py` (hidden prompt, hash only).
- Tests: `tests/test_chat_quote_db.py` (010 procedures, rolled back), `tests/test_chat_text.py` (parsing/matching), `tests/eval_chat.py` (26 worded requests through the real LLM and real stock in one rolled-back transaction).
- Open: real delivery rate; road distance; verify approximate coordinates before go-live; split orders across warehouses (step 3+).
- FastAPI's built-in OpenTelemetry hook fails with the installed `opentelemetry-api`, so `app/main.py` turns telemetry off. The app exports nothing anyway.
- First real officer: user 29 (Anand, home GJ-Dahod). Backup taken before creation: `backups/inventory_preofficer_20261204T173745Z.bak`. Test sheet: `docs/test_sheet_gj_dahod.md`.

### Decision 2026-12-04: price comparison with the home warehouse (replaces "home only when it has the full quantity")

Applies to goods-only chat quotes (`app.usp_quote_goods`, migration 011). TEST-rate quotes (`app.usp_quote`) are unchanged.
- **Home has the full quantity:** home first, then up to two nearest other warehouses that also have the full quantity.
- **Every option** shows price per unit, goods total, straight-line distance, and the difference from the home price in rupees, per unit and on the goods total ("costlier" / "cheaper" / "same price as home").
- **While no delivery charge is set:** say "goods price only, delivery not included". Never call another warehouse a saving or the better option.
- **Home has some but not the full quantity:** show the home price as a reference, with the quantity home has, then the two nearest warehouses with the full quantity, compared with that price.
- **Home has none, or its stock can't be priced:** say "no home price to compare"; show no difference.
- **Floor price:** still never shown. The reference is home's selling price, stored on the quote as `home_ref_unit_price` / `home_ref_qty`.
- **Pack wording:** a stock row with no pack size reads "sold per piece" / "per piece", not "(no pack size given)".
- **Backup before 011:** `backups/inventory_pre011_20261204T175713Z.bak`.
- **Test sheet:** generated by `tests/build_test_sheet.py`, from raw tables through the independent model.

## Agents (built one at a time; step 3, orders, still postponed)

### Agent 1: Product Resolver (built 2026-12-05)
- **What it is:** a LangGraph agent, `app/agents/product_resolver.py`. Input: one officer message. Output: an exact product (SKU), unit, pack and quantity, or a question to the officer.
- **Search first:** it searches SKU, name and alias through `app.usp_product_search_index` (migration 012; the alias table is empty today). The model only reads the message (product words, quantity, unit, pack) and ranks the candidates the search returned. Any number or name the model gives that isn't among those candidates is ignored.
- **When it picks a product itself:** only when every typed word and number matches exactly one product. A spelling-tolerant match that is the only one matching every word and number gets a yes/no "Did you mean ...?". Anything else gets a numbered list. It never guesses.
- **Follow-ups:** handled from state kept per chat session by the LangGraph checkpointer.
  - Choices: "2", "the second one", "doosra wala", "option 2", "last one".
  - Yes/no: "haan", "nahi".
  - Quantity changes: "make it 10", "10 kar do".
  - A number with a want-word ("2 chahiye") is a quantity, never a list choice.
  - A bare number before any product is chosen is a SKU lookup.
  - A number written after the product words without a unit ("santoor soap 41") is part of the name; the agent asks how many.
- **Model independence:** every chat model is created in `app/models.py` (`make_chat_model`, Gemini `LOGIC_MODEL`), and the Gemini client only in `app/gemini.py`, from `GEMINI_API_KEY` in `.env`. The agent imports no provider library and names no model; a test checks this.
  - LangSmith tracing is forced off in `app/config.py`.
- **In the app:** the chat page sends each message to the agent. A resolution is shown on screen (a green "Resolved: ..." line) and passed unchanged to the existing goods-only quote with the home price comparison.
- **Packages:** langgraph, langchain-core, google-genai.
- **Backup before 012:** `backups/inventory_pre012_20261204T182819Z.bak`.
- **Migration runner:** `db/migrate.py` now reads CRLF as LF when hashing. Migrations 007–011 had been converted to CRLF on disk after commit (line endings only). Consider adding a `.gitattributes` with `*.sql text eol=lf`.
- **Tests:**
  - `tests/test_product_resolver.py`: graph rules with a scripted model.
  - `tests/eval_resolver.py`: 36 real conversations, per model.
  - `tests/eval_chat.py`: end-to-end with quotes, rolled back.

### Agents 2-4: Procurement, Supervisor, Policy (built 2026-12-05; ordering still not built)
- **Flow:** chat page → `ChatService` → **Supervisor** (`app/agents/supervisor.py`, LangGraph) → Product Resolver → **Procurement** and **Policy** in parallel → Policy review → one reply. The page shows which agents ran and how long each took ("Agents: Supervisor 0.13s → Product Resolver 0.69s → Procurement 0.01s ∥ Policy 0.00s").
- **Supervisor:** fixed rules first (follow-ups to an open question go to the Resolver; order wording like "place/confirm the order", "order kar do", "book it" is refused; greetings get help). Otherwise the model picks a route only (product / order / greeting / other). "other" is refused only if the product search also finds nothing. Model failure → Resolver. The model never writes reply text. Officer id and home state come from the session. Context (last product, quote status) is kept per chat by the checkpointer.
- **Procurement** (`app/agents/procurement.py`, no model): `app.usp_quote_goods` (now applies the area limits) and, when no single warehouse in the area has the full quantity, `app.usp_split_goods` (nearest first, home first, nothing saved or reserved). Delivery "not set". Floor never returned or shown; split prices also checked against the floor in SQL. Quote text formatting moved here from `service.py` (re-exported there).
- **Policy** (`app/agents/policy.py`, no model): reads `app.usp_policy_get` on every request. Unset settings are listed as "not configured" and never block. Approval is reported only when `approval_limit_rs` is set. `min_order_qty` and `allow_interstate_transfer = false` are flagged, not enforced (nothing is ordered yet).
- **Settings (migration 013):** `dbo.policy_rule` is now one row per setting; history in `dbo.policy_rule_history` (also for direct UPDATEs, by trigger); deletes blocked; validation in `dbo.usp_policy_set`; `wh_app` can read only. State codes in `dbo.state_code` (AP, GJ, KA, MP, OD, TG, TN). Admin: `db/policy.py list | set KEY VALUE [--reason ..] | set KEY --unset | history [KEY]`.
  - Set: `max_delivery_km = 300` (straight line), `enabled_states = GJ,MP`, `quote_valid_minutes = 15` (required; also used by TEST-rate quotes).
  - Unset: `min_order_qty`, `approval_limit_rs`, `delivery_time_days`, `allow_interstate_transfer`.
  - New quote status `outside_policy`: only warehouses outside the area hold the full quantity. Area limits apply to goods-only quotes; TEST-rate quotes ignore them.
  - The old `dbo.policy_rule` (per product, empty, unused) was dropped. Backup before 013: `backups/inventory_pre013_20261205T162756Z.bak`.
- **Tests:** `tests/test_policy_db.py` (settings, permissions, area limits, split; rolled back), `tests/test_agents.py` (routing, parallel run, refusals, identity, policy rules; scripted model). `tests/eval_chat.py` now builds the Supervisor, but its reference model doesn't apply the area limits yet. Not run since 013.

### Stock dates, orders, aged stock, demand planning (built 2026-12-05; replaces earlier notes on these)
- **Backups (verified with RESTORE VERIFYONLY, `db/backup.py LABEL`):** `backups/inventory_pre014_20261205T165429Z.bak`, `..._pre015_20261205T165713Z.bak`, `..._pre016_20261205T170146Z.bak`, `..._pre017_20261205T170428Z.bak`.
- **014 stock dates:** `stock_lot.received_date_source` ('TEST' generated; 'report'/'manual' reserved for real dates). `db/generate_received_dates.py [--apply] [--seed 20261204]` regenerates only NULL or 'TEST' dates: 2,178 lots within 90 days of the snapshot, 103 lots 91-180 days. Quantities and values untouched.
- **015/016 orders:** extends `sales_order`, `order_item` (one line per supplying warehouse), `order_allocation`, `approval` (one per supplying warehouse), `stock_movement.order_id`. Statuses pending_approval → ready_for_delivery → dispatched → delivered; closed: cancelled, rejected, expired.
  - `app.usp_order_place` re-checks quote expiry, price (≥ floor; split prices must equal current prices) and sellable stock under UPDLOCK/HOLDLOCK. It reserves every part or none. `request_key` makes a repeated yes return the same order; one order per quote.
  - Reject / officer cancel (before dispatch) / no decision within `order_hold_hours` (24) release the stock. Expiry runs before every order action; also `db/orders_release_due.py`.
  - Dispatch lowers on_hand and reserved together.
  - TEST manager logins: one per warehouse ("TEST Manager <incharge_name> (<warehouse>)", phone +9150000NNNNN, NNNNN = warehouse id), linked by `warehouse.incharge_user_id`. PINs: `db/set_manager_pin.py --warehouse N` (hidden prompt). Officer sign-in now refuses non-officers.
  - Order agent `app/agents/order.py` (LangGraph, no model): "book option N" / "book home" / "book split" → summary → yes. Also "my orders", "order N status", "cancel order N" → yes.
  - Pages: `/manager` (approve / reject / dispatch / delivered), `/invoice/{id}` ("PROFORMA - NOT A TAX INVOICE", no GSTIN/HSN/tax, delivery charge not set; the officer or a supplying warehouse's manager only).
  - Note: real officers' orders are approved by TEST manager logins until real managers exist.
- **017 aged stock / demand:** settings `aged_stock_days` = 90, `demand_horizon_days` = 7. `dbo.fn_priced_all` now holds the selling-price rule (`fn_priced_lots` reads it).
  - `app.usp_aged_stock`: value at selling price, highest first.
  - `dbo.demand_history` (source 'generated'): `db/generate_demand.py [--apply] [--seed 20261205]`, 98,460 daily rows for 1,094 GJ/MP lots, 2026-09-06 to 2026-12-04.
  - Planning agents `app/agents/planning.py` (LangGraph, no model):
    - expected demand = average daily demand × horizon;
    - sources: same pack, enabled states, ≤ max_delivery_km, aged first then nearest;
    - a source gives only sellable (net of open-order reservations) minus its own expected demand;
    - split across sources; transfer cost not set; nothing saved or moved.
  - Page `/planning` (sign-in as officer or manager), chat "aged stock" / "shortages", command `.venv/bin/python app/run_planning.py [--warehouse N]`. Footer "Based on generated demand and stock dates".
- **Tests:** `tests/test_orders_db.py`, `tests/test_orders_concurrency.py` (committed rows, deleted after), `tests/test_planning.py`, plus order and planning cases in `tests/test_agents.py`.

### Web app, step 1: setup + field officer app (built 2026-12-05)
- **Stack:** `web/` = Next.js 16.5 (App Router, Turbopack), React 19.3, TypeScript, Tailwind 4, Inter via next/font.
  - FastAPI, the agents and SQL Server are unchanged as the backend.
  - `web/next.config.ts` rewrites `/api/*`, `/invoice/:id` and `/app.css` to FastAPI (`BACKEND_URL`, default http://127.0.0.1:8000), so the httpOnly `wh_session` cookie stays same-origin.
  - Next.js never touches the database or the model. Telemetry is off in the npm scripts.
- **Run:** FastAPI `.venv/bin/python app/main.py` (:8000); web `cd web && npm run dev` (:3000). Next 16 allows only one dev server per folder. The old pages on :8000 (/, /manager, /planning) still work.
- **Structured JSON (additive; no quote/price/policy/order logic changed):**
  - `app/cards.py` builds a whitelisted `card` for every chat reply from the agents' own results:
    - `question`: ask = product / pack / confirm / qty;
    - `quote`: match, home, nearby, split, expires_at, `delivery_charge_status` "not set";
    - `confirm`: action = book / cancel;
    - `order`: booked / already_booked / status;
    - `error`: code; plus cancelled, dropped, orders_link.
  - Buttons carry `actions: [{label, message}]`, the same words an officer could type.
  - `to_json` refuses floor_price and other internal columns. Decimals go out as strings, times as UTC ISO with Z.
  - Agents gained only extra fields: Resolver `options`; Procurement `home_ref_*`, `total_sellable_qty`, `short_qty`, `district`; Order `card` and `Order.order_card()`.
- **New endpoints:**
  - `GET /api/orders` and `GET /api/orders/{id}`: this officer's orders only.
  - `POST /api/orders/{id}/cancel`: `app.usp_order_cancel`, which decides.
  - `/api/me` adds `home_state`; `/api/chat` adds `kind` and `card`.
- **Migration 018** (backup `backups/inventory_pre018_20261205T172746Z.bak`): `app.usp_order_history @user_id, @top=50`, read-only, with `can_cancel` matching usp_order_cancel's rule.
- **Tests:** `tests/test_web_api.py`.
  - In a rolled-back test, a refused order call (THROW with XACT_ABORT) ends the whole transaction, so put refusals last.

### Web app, step 2: voice (built 2026-12-05; frontend only)
- **Engine:** browser Web Speech API. `web/lib/voice/` holds the interfaces (`types.ts`: SpeechInput, SpeechOutput), the state machine (`state.ts`) and the Web Speech implementation (`webSpeech.ts`). `index.ts` is the one place to swap in another engine (for example Gemini Live).
  - Chrome's recognition sends audio to Google's speech service and needs internet.
- **Spoken replies:** `web/lib/spoken.ts` builds an English sentence per card from card fields only, never from reply text. It is spoken with the chosen language's voice, falling back to English with a notice on screen.
- **Safety:** a voice transcript only fills the text box. A voice message containing a yes-word (any of the 4 languages) is never sent: bookings, cancels and "Did you mean" answers need a tap on the card's button. Typed messages work as before.
- **Language:** en-IN (default), hi-IN, gu-IN, te-IN. Stored in localStorage, as is the speaker on/off setting.
- **Tests:** `cd web && npm test` (Node's built-in runner, no extra packages): `tests/spoken.test.ts`, `tests/voice.test.ts`.
- **Yes/no answers only the newest question (fixed):** any message the Supervisor does not route to the Order agent drops a booking or cancel waiting for yes (`Order.drop_pending`); the reply starts with a note and carries `notice {code: book_dropped|cancel_dropped, text}`, shown above the card and spoken from fixed sentences. A short yes that also names something ("haan horliks 5 rs") is a new request, not a yes. When the Order agent asks for yes, an open "Did you mean?" is cleared (`ProductResolver.drop_yes_no_question`). Tests: `tests/test_agents.py` (the last six). Voice still never sends yes-words.

## Web app, step 3: warehouse manager app (/manager in web/)

- `web/app/manager/page.tsx`, `web/components/ManagerApp.tsx`, `web/lib/manager.ts`, `web/tests/manager.test.ts`.
- Uses the existing FastAPI endpoints only (`/api/manager/login|me|logout|orders|decide|dispatch|deliver`, `/invoice/{id}`);
  manager and warehouse come from the `wh_manager` session cookie. No backend or database change.
- Tabs by this warehouse's part: Pending approval, Ready for delivery, Dispatched, Delivered (last 30 days).
  Buttons only where the server's `can_decide/can_dispatch/can_deliver` allow; each needs a confirm tap; Dispatch warns
  that stock on hand is lowered for good.
- `Shell` skips the officer frame on /manager; `SignIn` takes the endpoint and hint as props.
- The old FastAPI page at :8000/manager is unchanged. Tests: `tests/test_web_api.py` (manager endpoints, rolled back).

## Web app, step 4: head office app (/head-office in web/)

- Migration 019 (backup `backups/inventory_pre019_20261205T192235Z.bak`): role CHECK now named `ck_app_user_role`
  and allows `head_office`; `app.usp_head_office_orders @user_id, @warehouse_id` (read only, refuses non head office: 50801).
- Login: `db/set_head_office_pin.py --phone 9XXXXXXXXX --name "Full name"` (creates the login, then PIN), `--list`.
- FastAPI: `/api/head-office/login|me|logout|overview|orders`, cookie `wh_head_office`; all need that session.
  `ChatService.head_office_overview` reshapes `Planning.run()` (unchanged) for GJ and MP warehouses only; `to_json`
  refuses forbidden keys. No model involved.
- Web: `app/head-office/page.tsx`, `components/HeadOfficeApp.tsx`, `lib/headOffice.ts`, `tests/headOffice.test.ts`.
  Sidebar: Shortages, Old stock, Orders (read only). Header text is plain "Hesa Stock" in all three web apps.
- `/api/planning` and `/planning` (old page) by session role (`planning_viewer` in app/main.py): head office all
  warehouses, manager only `home_warehouse_id` from the session, field officer 403, nobody 401.
  Not changed: officers' chat planning answers (their home warehouse) still link to /planning, which now refuses them.

## One application, real data; call language; product embeddings (2026-12-06)
- `/pilot` and `/pilot/dashboard` are no longer mounted in `app/main.py` (and removed from `web/next.config.ts`
  rewrites). The SQLite pilot is unused; its files under `app/pilot/` are kept, not deleted.
- Live call on the officer screen: language selector beside Start call (Auto, English, Hindi, Telugu, Gujarati),
  saved in localStorage (`wh_call_lang`), sent as `/api/voice/ws?lang=`. `voice_tools.system_instruction(lang)`:
  Auto follows the officer, one language per reply; a chosen language is used for the whole call including the
  read-back. Product, SKU and warehouse names stay as in the catalog. Missing values -> "not available".
  If `LIVE_LANGUAGE_CODE` is set in .env, the chosen language's code (en-IN/hi-IN/te-IN/gu-IN) replaces it per call.
- Voice quote facts now lead with the home warehouse: `home_warehouse`, `home_has_full_quantity`, `home_has`
  (home sellable qty from `home_ref_qty`), `home_price_per_unit`, `total_sellable_everywhere`. From the card only.
- Embeddings: `app/product_vectors.py` + `app/build_product_embeddings.py` (run by hand; `--dry-run` sends nothing).
  GJ+MP products (385 on 2026-12-06), name/SKU/aliases only, cache `data/cache/product_vectors.json`. Used by the
  Product Resolver only when no exact word match and the cache is complete; such matches are always confirmed.
  `EMBED_MIN_SCORE` (default 0.6) is uncalibrated.
- `/manager` (web and old page) re-reads orders every 10 s while visible; the web page shows "N new orders arrived".

## Voice booking, own delivery rate, responsive web (2026-12-06)
- **Delivery (migration 020, backup `backups/inventory_pre020_20261205T210040Z.bak`):** real officers' quotes use
  delivery mode `own_rate`. Charge per supplying warehouse = straight-line km (2 decimals) x `delivery_rate_per_km`,
  at least `delivery_min_charge_rs`, rounded up to the rupee (`dbo.fn_delivery_charge`); home 0. Both settings are
  PLACEHOLDERS (5, 100): `db/policy.py set delivery_rate_per_km 6 --reason ...`. Nearby options are chosen and numbered
  by delivered price (goods + delivery), then distance. Split selection is unchanged (nearest first); each part adds its
  charge. New columns: `quote.delivery_per_km/delivery_min_rs`, `quote_line.delivery_rs`, `order_item.delivery_rs`,
  `sales_order.delivery_total` (NULL on older rows = "not set"). Goods prices and floor checks unchanged.
- **Voice booking:** `confirm_booking` tool + `app/voice_confirm.py` gate (server code): clear yes (pilot word lists +
  Gujarati) in a new turn after an uninterrupted read-back, quote valid, same quote still pending; then the Order
  agent's usual "yes" (same SQL re-checks, request key). Interrupted read-back -> must be read again. The model gets
  one delivered price per warehouse, no breakdown. During a call the booking card has no Yes/No buttons.
- **Web:** lg (1024px+) full width; officer screen two columns (left call/chat/input, right current quote + recent
  orders); nav in header on lg, bottom bar below lg. Manager full width on lg; head office already had a side menu.

## Live call speaks everything (2026-12-06)
- `voice_tools.speech(card)` builds the words for every quote / question / booking card from card fields
  (up to 3 items, then "N more are on the screen"; one delivered price per warehouse; never floor or breakdown).
  Tool results carry it as `say`; the instruction makes the model say all of it. `/api/chat` also returns `say`,
  used for screen taps during a call and for read-aloud.
- Short everywhere ("unavailable"): Procurement now also runs `usp_split_goods`, so the quote lists where the
  stock is within policy (qty, distance, delivered price) and offers "Quote the N available" (a new quote; no auto-book).
  Such quotes show no validity time and no "Nothing is booked until you confirm".
- Units: "10 pieces" keeps its unit (follow-ups and extraction fallback); no per-piece pack -> the app asks for the
  pack instead of reading 10 as 10 boxes. Box/bag quotes and read-backs give total pieces (10 x 576 = 5,760).

## Stock transfers (2026-12-06, migration 021, backup `backups/inventory_pre021_20261205T214527Z.bak`)
- **Real demand only.** `dbo.usp_quote_build` now calls `dbo.usp_unmet_demand_record` whenever the officer's HOME
  warehouse can't fill the whole request (short = asked - home sellable). One row per officer, warehouse, pack and
  IST day (unique index): asking again that day (chat or live call) raises `times_asked`/`last_seen_at` and keeps
  the larger ask. Rows before 021 keep their old meaning (short across all warehouses). `dbo.demand_history`
  (generated) is not used. TEST officers and TEST requests are left out.
- **Check** `app.usp_transfer_run` (applock, one transaction): destination = warehouse+pack with unmet demand in
  `transfer_demand_days` (30) whose short units exceed sellable there + approved/dispatched transfers to it.
  Sources: same pack, enabled states, within `max_delivery_km`, `allow_interstate_transfer` respected, priced,
  nearest first, then oldest received (no expiry dates exist in the data; one lot per pack per warehouse).
  `dbo.fn_transfer_spare`: spare = sellable (already net of reserved, hold, expired) - own unmet demand -
  CEILING(sellable x `transfer_keep_percent` (20) %) - other open suggestions from that lot. Several sources if
  needed. No duplicate while one is open (suggested/approved/dispatched) for product+pack+destination. Stale
  suggestions are cancelled (no longer needed / source can't spare / out of policy). No transport cost.
  Real orders: their holds are never offered; "ordered elsewhere" is shown in the reason.
- **Timer** `app/transfer_job.py`: thread started by FastAPI lifespan; first run 60 s after start, then every
  `transfer_check_minutes` (15, read each cycle). `TRANSFER_JOB=off` disables it. Head office "Check now".
- **Flow** `dbo.stock_transfer` (+ `dbo.transfer_run`): suggested -> approved (`app.usp_transfer_decide`, head
  office, qty may be lowered; re-checks spare; reserves at source) -> dispatched (`app.usp_transfer_dispatch`,
  source manager; on hand and reserved down, source floor carried) -> received (`app.usp_transfer_receive`,
  destination manager, qty 0..approved; into the destination's one lot, created with source 'transfer' if
  missing). Reject (suggested) / cancel (approved) release holds. `stock_movement.transfer_id`, types
  reserve/release/transfer_out/transfer_in. A repeated action returns "unchanged" and moves nothing.
- `dbo.fn_sellable_lots`: a lot with `transfer_floor_price` but no snapshot row sells on hand - reserved; floor =
  the higher of report floor and carried floor. Floor never returned (repo `FORBIDDEN_COLUMNS` updated).
- **API/Web:** `/api/head-office/transfers` (+ `/{id}/decide`, `/check`), `/api/manager/transfers`
  (+ `/{id}/dispatch`, `/{id}/receive`). Head office sidebar "Transfers"; manager tabs "Outgoing transfers" /
  "Incoming transfers" (own warehouse only, approved onward). Both refresh every 10 s. `components/Transfers.tsx`,
  `lib/transfers.ts`. Officers: nothing. The old `dbo.transfer_suggestion` table (empty, unused) is left as is.

## Live call: speed and outdoor noise (2026-12-06)
- Settings (app/config.py `VoiceSettings`, all optional in .env, listed in .env.example): VOICE_VAD_START_SENSITIVITY=low,
  VOICE_VAD_END_SENSITIVITY=low, VOICE_VAD_PREFIX_MS=300, VOICE_VAD_SILENCE_MS=600, LIVE_THINKING_LEVEL=minimal
  (retries without it if the model refuses), VOICE_CAPTURE_MS=20, VOICE_TOOL_WAIT_MS=1000, VOICE_RESUME_SECONDS=300.
- Timing log per turn (server console "voice turn: ..." and browser console): speech end -> tool call, tool done,
  first audio sent, first audio played. Times only. `voice mic applied: {...}` logs what the browser applied.
- Speed: pooled DB connections (repo.py `_app_connection`, 8 max, 5 min idle); find_product_and_quote skips the
  routing model (`route_hint="product"`, after all rule checks); embeddings only when there is no exact or
  spelling-tolerant match, and repeated query words are cached; mic chunks are 20 ms; playback lead is 10 ms.
- "Checking…" is shown on screen (not spoken) when a tool takes over 1 s: tools stay BLOCKING, so a spoken filler
  would need NON_BLOCKING tools and could break the read-back/booking order.
- Reply order: `_quote_speech` says warehouse + quantity + delivered price first, then the product/pack, then
  the other options and the question.
- Noise: low start sensitivity + 300 ms prefix (short noises neither start a turn nor cut off a reply);
  `voice_confirm.answer()` treats silence, "hmm", a lone "ha"/"ji", a question or a long sentence as unclear.
  Two product misses in a row -> the 3 closest catalog names are read out (local string match). Screen: mic
  meter, "Too noisy, move the mic closer".
- Reconnect: the browser retries twice with `?resume=1`; the server resumes the live session from a handle kept
  per sign-in session. The booking gate starts fresh, so a booking needs a new read-back and yes; the request
  key stops a repeated yes from making a second order.

## Multi-warehouse pilot readiness (2026-12-06, migration 022, backup `backups/inventory_pre022_20261205T220920Z.bak`)
- Routing: chat and live call share one path (ChatService.handle -> Supervisor -> Resolver -> Procurement/Policy).
  The voice `route_hint` only skips the routing model. Home first; else other allowed warehouses; split
  (`usp_split_goods`, home then nearest) only when no single allowed warehouse has it all; `usp_order_place`
  reserves every part or none.
- Split approval rules (unchanged, now shown on every screen): each supplying warehouse approves its own part;
  ready for delivery only when all approve; one rejection closes the whole order and releases every part's stock;
  no decision before `order_hold_hours` -> expired, all released; dispatch only after all approve; officer cancel
  refused once any part is dispatched.
- Fixed: lapsed holds were released only when an order screen ran `usp_order_expire_due_internal`, so quotes,
  splits and transfer checks could see stock as held. `transfer_job.HoldReleaseJob` runs `app.usp_order_expire_due`
  every 60 s (off with TRANSFER_JOB=off).
- Screens: officer order parts and manager part show one delivered total per warehouse (goods + that warehouse's
  delivery); manager sees only its part plus the split rules; reject on a split warns it cancels all parts;
  head office Orders has "Split: N parts" (`app.usp_head_office_order_parts`).
- 022 tables: `voice_call` (officer, home warehouse, language, start/end, end_reason, reconnects, review_result,
  review_noise), `voice_call_turn` (reply_ms = end of speech -> first audio played; sent_ms; tool_ms; basis),
  `voice_call_product` (from the quote card's SKU), `voice_call_order` (booked by spoken yes). No audio or transcript.
  Writes via `app.usp_voice_call_*` from `app/voice_record.py` (errors never affect the call); a reconnect
  continues the same call row.
- Head office "Pilot" (`components/Pilot.tsx`, `/api/head-office/pilot`, `/pilot.csv`, `/calls/{id}/review`):
  `app.usp_pilot_report` over IST dates, real officers and orders only (`is_test = 0`); NULL -> "no data".
  Accuracy = "X of Y reviewed calls", quiet and noisy, only from head office reviews.
- Split test products for GJ-Dahod (checked read-only 2026-12-06 with usp_split_goods; stock changes):
  Head & Shoulder 2/- box of 960 x 12 (Dahod 6 + Mahisagar 6); Chik Shampoo 1/- box of 960 x 100 (Dahod 50 +
  Mahisagar 50); Patanjali kesh kanti box of 960 x 17 (Dahod 7 + Panchmahal-Godhra 10).

## Home-first plan, short speech (2026-12-06, migration 023, backup `backups/inventory_pre023_20261206T050501Z.bak`)
- **One plan per quote** (`agents/procurement.py`): home covers it -> home only (no comparison options); home has some or
  none -> all of home's sellable stock, then the nearest allowed warehouse(s) (`app.usp_split_goods`, unchanged), even if
  one other warehouse could fill everything. Status `split_plan`; booked all parts or none (`book split`, or just `book`).
  Short in the allowed area -> where the stock is + "Quote the N available". Quote/delivery rules and rates unchanged.
- **023** only widens `app.usp_order_place`: a split can be booked from a `quoted` quote; one supplying warehouse is stored
  as `order_type 'single'`. Everything else is the 020 text (expiry, price, floor, lot locks, request_key, one order per quote).
- **Live call speech** (`voice_tools.speech`): who supplies it, ONE total, ONE yes/no question; no distances, per-warehouse
  prices, option lists or delivery math (those are in `facts` for when the officer asks, and on screen). The read-back says
  product, pack, quantity, total once. `prepare_booking` needs no arguments for the plan.
- **Screens:** quote card shows home first, each part with quantity, price, distance, total, and the note that one rejection
  cancels the whole order. Manager page polls every 5 s; officer My Orders now polls every 10 s.
- Old tests in `tests/test_agents.py` / `tests/test_chat_text.py` that assume "home plus another option" (6 in test_agents)
  encode the replaced rule and fail now; not rewritten (asked not to write tests).

## Live call: language, vocabulary, stock-aware product choices (2026-12-06; no database change)
- **Language:** auto = the language of the officer's LAST sentence (en/hi/te/gu, Hinglish = Hindi), switching when they
  switch; brand and product names stay Latin. In auto, `main.py` sends no single `language_code` even if
  `LIVE_LANGUAGE_CODE` is set (google-genai 3.7.0: `SpeechConfig.language_code` forces one output language;
  `AudioTranscriptionConfig.language_codes` left unset = automatic detection). A chosen language still uses its code.
- **Prompt** (`voice_tools.SYSTEM_INSTRUCTION`): unit words (box/peti/dabba, bag/bori/thaila, piece/pcs/nag/packet),
  numbers in Hindi/Telugu/Gujarati (passed as digits), "rupaye wala", brand-only searches, ONE short question, no numbered
  lists, always a next step. `text.NUMBER_WORDS` gained a few Telugu/Gujarati words.
- **Stock in the allowed area** (`app/stock_area.py`, read-only `usp_planning_inputs`, cached 30 s, same area rule as
  `usp_split_goods`: home + enabled states within max_delivery_km): the Product Resolver offers only products with sellable
  stock there, in stock first, each with a stock label on screen. A matched product with none: one line (finished in all
  warehouses, or only outside the area with the state/region, never a price) + up to 3 similar in-stock products (same
  brand or type, same pack). Packs shown are those in the area, with the area's quantity. If the data can't be read the
  filter is skipped (fail open); quotes and bookings still re-check stock in SQL.
- **"Where is it / how much":** voice tool `stock_info` (code answer: area limits in one sentence, region, quantity).
