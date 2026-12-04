# Chat app test sheet: home warehouse GJ-Dahod (warehouse 12)

Generated 2026-12-04 by `tests/build_test_sheet.py` from stock snapshot 2026-12-04, read-only.
Expected answers come from the raw stock tables through the independent model in `tests/conftest.py`,
not from the app.
- Sellable = on hand − reserved − hold − expired/damaged.
- Price = cost per unit rounded up to the paisa. `dbo.price` has no rows.
- Distance = straight line between the stored coordinates (haversine, R = 6371 km).
- Difference from home = (warehouse price − home price) per unit, and that times the quantity on the
  goods total.

Rules the replies must follow:
- Comparisons say "goods price only, delivery not included". No delivery charge is shown.
- Another warehouse is never called a saving or the better option.
- No floor price appears anywhere.

Notes:
- Stock changes when a new snapshot is loaded. Re-run this generator before testing on another day.
- Each quote asked for in the live app is saved as a real quote row under your officer. Z2 also
  records an unmet-demand row.
- All distances are approximate. OD-Bhubaneswar-Khordha (43) and OD-Puri (47) share one point, an open
  item (possibly the same site). When they tie, the lower warehouse ID comes first.
- Every product here has a unique name and one pack, so the answer should come straight back. If a
  list appears anyway, pick the SKU shown.

## 1. GJ-Dahod has the full quantity

Expected first line: "Price comparison for ... Goods price only, delivery not included." Home is option 1, then up to two nearest other warehouses with the full quantity, each with its difference from the home price. Last line: "Delivery charge for the other warehouses is not set."

| # | Product | SKU | Pack | Sellable at home | Type this | Expected answer |
|---|---|---|---|---|---|---|
| H1 | Amul Pure Ghee 500 Ml Pouch | 1441 | sold per piece | 20 | `3 pieces Amul Pure Ghee 500 Ml Pouch` | 1. Home GJ-Dahod: Rs 303.00 per piece, goods total Rs 909.00, no delivery needed<br>2. GJ-Vadodara-Sayajinagri, about 120.4 km: Rs 303.00 per piece, goods total Rs 909.00; same price as home<br>3. GJ-Kheda-Nadiad, about 135.1 km: Rs 326.00 per piece, goods total Rs 978.00; Rs 23.00 per piece costlier than home (Rs 69.00 more on the goods total) |
| H2 | Colgate Toothpaste Strong Teeth 18g MRP 10/- | 393 | sold per piece | 2,436 | `3 pieces Colgate Toothpaste Strong Teeth 18g MRP 10/-` | 1. Home GJ-Dahod: Rs 7.65 per piece, goods total Rs 22.95, no delivery needed<br>2. MP-Jhabua-Kishanpuri, about 52.9 km: Rs 7.50 per piece, goods total Rs 22.50; Rs 0.15 per piece cheaper than home (Rs 0.45 less on the goods total)<br>3. GJ-Mahisagar, about 55.8 km: Rs 7.65 per piece, goods total Rs 22.95; same price as home |
| H3 | Dettol Soap 60 Gm * 4 Set | 3377 | sold per piece | 280 | `3 pieces Dettol Soap 60 Gm * 4 Set` | 1. Home GJ-Dahod: Rs 65.60 per piece, goods total Rs 196.80, no delivery needed<br>2. GJ-Kheda-Nadiad, about 135.1 km: Rs 65.60 per piece, goods total Rs 196.80; same price as home<br>3. GJ-Bharuch, about 188.5 km: Rs 65.60 per piece, goods total Rs 196.80; same price as home |
| H4 | Hair & care Oil 20/- | 2226 | sold per piece | 312 | `3 pieces Hair & care Oil 20/-` | 1. Home GJ-Dahod: Rs 15.98 per piece, goods total Rs 47.94, no delivery needed<br>2. GJ-Mahisagar, about 55.8 km: Rs 111.86 per piece, goods total Rs 335.58; Rs 95.88 per piece costlier than home (Rs 287.64 more on the goods total)<br>3. GJ-Panchmahal-Godhra, about 60.1 km: Rs 15.98 per piece, goods total Rs 47.94; same price as home |
| H5 | Dettol Soap Cool 4X100 Gm | 2590 | sold per piece | 45 | `3 pieces Dettol Soap Cool 4X100 Gm` | 1. Home GJ-Dahod: Rs 155.00 per piece, goods total Rs 465.00, no delivery needed<br>No other warehouse has the full quantity to compare with. |

## 2. GJ-Dahod has some, but not the full quantity

Expected: "Your home warehouse GJ-Dahod has only N ..., at Rs X per ... (home price, for reference)." Then the nearest warehouses with the full quantity (goods price only, delivery not included), each with its difference from the home price.

| # | Product | SKU | Pack | Sellable at home | Type this | Expected answer |
|---|---|---|---|---|---|---|
| P1 | Amul Pure Ghee 500 Ml Pouch | 1441 | sold per piece | 20 | `21 pieces Amul Pure Ghee 500 Ml Pouch` | Home has only 20, at Rs 303.00 per piece (reference)<br>1. GJ-Vadodara-Sayajinagri, about 120.4 km: Rs 303.00 per piece, goods total Rs 6,363.00; same price as home<br>2. GJ-Kheda-Nadiad, about 135.1 km: Rs 326.00 per piece, goods total Rs 6,846.00; Rs 23.00 per piece costlier than home (Rs 483.00 more on the goods total) |
| P2 | Godrej No 1 Sandal Mrp 40 | 1993 | box of 54 pcs | 1 | `2 box Godrej No 1 Sandal Mrp 40` | Home has only 1, at Rs 1,744.74 per box (reference)<br>1. GJ-Mahisagar, about 55.8 km: Rs 1,750.14 per box, goods total Rs 3,500.28; Rs 5.40 per box costlier than home (Rs 10.80 more on the goods total)<br>2. GJ-Aravalli, about 101.2 km: Rs 1,750.14 per box, goods total Rs 3,500.28; Rs 5.40 per box costlier than home (Rs 10.80 more on the goods total) |
| P3 | Parle krackjack biscuits 5rs | 1335 | box of 144 pcs | 18 | `19 box Parle krackjack biscuits 5rs` | Home has only 18, at Rs 612.00 per box (reference)<br>1. MP-Dhar-Borali, about 112.3 km: Rs 560.16 per box, goods total Rs 10,643.04; Rs 51.84 per box cheaper than home (Rs 984.96 less on the goods total)<br>2. GJ-Vadodara-Sayajinagri, about 120.4 km: Rs 615.93 per box, goods total Rs 11,702.67; Rs 3.93 per box costlier than home (Rs 74.67 more on the goods total) |

## 3. GJ-Dahod has none

Expected: "No home price to compare", then the two nearest warehouses with the full quantity (goods price only, delivery not included), with no difference from home.

| # | Product | SKU | Pack | Type this | Expected warehouses (nearest first) |
|---|---|---|---|---|---|
| N1 | 1to3 Noodles 10 Mrp | 3077 | box of 120 pcs | `2 box 1to3 Noodles 10 Mrp` | 1. KA-Mysore, about 1,211.9 km: Rs 1,020.00 per box, goods total Rs 2,040.00<br>2. KA-Chamarajanagar, about 1,267.1 km: Rs 1,020.00 per box, goods total Rs 2,040.00 |
| N2 | Bahut Badiya Atta 500 Gm | 1524 | bag of 50 pcs | `2 bag Bahut Badiya Atta 500 Gm` | 1. KA-Davanagere, about 968.2 km: Rs 1,135.00 per bag, goods total Rs 2,270.00<br>2. KA-Hiriyur, about 1,041.9 km: Rs 1,075.00 per bag, goods total Rs 2,150.00 |
| N3 | Divyaratna Cool Cool Hair Oil 90ml | 232 | sold per piece | `2 pieces Divyaratna Cool Cool Hair Oil 90ml` | 1. OD-Bhubaneswar-Khordha, about 1,248.1 km: Rs 36.40 per piece, goods total Rs 72.80<br>2. OD-Puri, about 1,248.1 km: Rs 36.40 per piece, goods total Rs 72.80 |
| N4 | Himalaya Lip balm 5g Jar (1X22N) (20N+2N FREE) | 1423 | sold per piece | `2 pieces Himalaya Lip balm 5g Jar (1X22N) (20N+2N FREE)` | 1. OD-Puri, about 1,248.1 km: Rs 268.00 per piece, goods total Rs 536.00<br>2. OD-Cuttack, about 1,269.1 km: Rs 268.00 per piece, goods total Rs 536.00 |
| N5 | Rin Detergent Powder 10Rs | 2925 | box of 60 pcs | `2 box Rin Detergent Powder 10Rs` | 1. AP-Adoni-Kurnool, about 884.3 km: Rs 503.40 per box, goods total Rs 1,006.80<br>2. KA-Mysore, about 1,211.9 km: Rs 529.80 per box, goods total Rs 1,059.60 |

## 4. No single warehouse has the full quantity

| # | Product | SKU | Pack | Type this | Expected answer |
|---|---|---|---|---|---|
| S1 | Neptune Battery Sprayer CK 14+ | 2745 | sold per piece | `2 pieces Neptune Battery Sprayer CK 14+` | "No single warehouse has" it; 2 sellable in total, largest single holding 1 (< 2). Holders: TG-Husnabad 1, TG-Kothagudem-Palwancha 1 |
| S2 | Parle G Rs.27 250Grams | 1753 | box of 48 pcs | `73 box Parle G Rs.27 250Grams` | "No single warehouse has" it; 120 sellable in total, largest single holding 72 (< 73). Holders: MP-Biaora 72, MP-Mhow-Indore 30, MP-Jhabua-Kishanpuri 18 |

## 5. No stock anywhere

| # | Product | SKU | Type this | Expected answer |
|---|---|---|---|---|
| Z1 | Knorr Instant Soup Hot N Soup Cup 10.5 g | 2377 | `5 box Knorr Instant Soup Hot N Soup Cup 10.5 g` | "Knorr Instant Soup Hot N Soup Cup 10.5 g (SKU 2377) has no stock record in any warehouse." (no stock rows at all) |
| Z2 | Ariel Matic Top Load Liquid Detergent 1 Ltr Bottle 220 Mrp | 3083 | `2 box Ariel Matic Top Load Liquid Detergent 1 Ltr Bottle 220 Mrp` | "Not enough stock": 0 sellable in total, short by 2; recorded as unmet demand. (box of 12 pcs; stock rows exist, nothing sellable) |
