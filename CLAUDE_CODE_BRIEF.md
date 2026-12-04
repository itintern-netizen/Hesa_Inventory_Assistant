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
- LLM: OpenAI-compatible endpoint from `.env` (`LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`); local Ollama `qwen2.5-coder:3b`. The Windows host IP seen from WSL can change after a reboot: `ip route show default | awk '{print $3}'`.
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
- **Model independence:** every chat model is created in `app/models.py` (`make_chat_model`), from `LLM_PROVIDER`, `LLM_MODEL`, `LLM_BASE_URL`, `LLM_API_KEY` in `.env`. The agent imports no provider library and names no model; a test checks this.
  - Gemini later: `pip install langchain-google-genai`, then `LLM_PROVIDER=google_genai`, `LLM_MODEL`, `LLM_API_KEY`. No code change.
  - LangSmith tracing is forced off in `app/config.py`.
- **In the app:** the chat page sends each message to the agent. A resolution is shown on screen (a green "Resolved: ..." line) and passed unchanged to the existing goods-only quote with the home price comparison.
- **Packages:** langgraph, langchain-core, langchain-openai (with openai, tiktoken, httpx as dependencies).
- **Backup before 012:** `backups/inventory_pre012_20261204T182819Z.bak`.
- **Migration runner:** `db/migrate.py` now reads CRLF as LF when hashing. Migrations 007–011 had been converted to CRLF on disk after commit (line endings only). Consider adding a `.gitattributes` with `*.sql text eol=lf`.
- **Tests:**
  - `tests/test_product_resolver.py`: graph rules with a scripted model.
  - `tests/eval_resolver.py`: 36 real conversations, per model.
  - `tests/eval_chat.py`: end-to-end with quotes, rolled back.
