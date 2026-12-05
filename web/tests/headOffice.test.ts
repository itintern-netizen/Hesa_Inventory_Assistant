// Head office app: display helpers and the summary cards (numbers come from the server as-is).
import { test } from "node:test";
import assert from "node:assert/strict";
import { ageText, daysText, horizonText, kmText, SECTIONS, summaryCards, type HoOverview } from "../lib/headOffice.ts";

const ov = {
  settings: { demand_horizon_days: "7", aged_stock_days: "90", as_of: "2026-12-04", history_days: "90" },
  warehouses: [], warehouse_id: null, summary: { shortages: 156, aged: 98, orders_waiting: 2 }, shortages: [], aged: [], footer: "",
} as HoOverview;

test("summary cards use the policy settings and the server's counts", () => {
  assert.deepEqual(summaryCards(ov), [
    { section: "shortages", label: "Likely shortages, next 7 days", value: 156 },
    { section: "aged", label: "Stock older than 90 days", value: 98 },
    { section: "orders", label: "Orders waiting for approval", value: 2 },
  ]);
});

test("horizon and day texts say 'not set' instead of guessing", () => {
  assert.equal(horizonText(ov.settings), "Next 7 days");
  assert.equal(horizonText({ ...ov.settings, demand_horizon_days: null }), "Demand horizon not set");
  assert.equal(daysText(null), "not set");
  assert.equal(daysText("1"), "1 day");
});

test("age and km texts", () => {
  assert.equal(ageText(99, true), "99 days (old)");
  assert.equal(ageText(1), "1 day");
  assert.equal(ageText(null), "age not known");
  assert.equal(kmText(54.4), "54.4 km");
  assert.equal(kmText(126), "126.0 km");
});

test("the menu lists only the three working sections", () => {
  assert.deepEqual(SECTIONS.map((s) => s.label), ["Shortages", "Old stock", "Orders"]);
});
