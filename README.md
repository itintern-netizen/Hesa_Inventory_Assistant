# Hesa Inventory AI Assistant

**To get the credentials to log in and explore the prototype, use this README:**


https://github.com/itintern-netizen/Hesa_Inventory_Assistant/blob/module/deploy/login-flow.md

---

A voice assistant that lets field officers find stock across warehouses and place an order by talking, in their own languages.

## Problem

When a field officer's home warehouse runs out of an item, there is no quick way to find another warehouse that can supply it. They wait on staff for minutes, and the sale is often lost.

## What it does

- The officer speaks; the assistant identifies the product and checks the home warehouse first.
- Any shortfall is split across the nearest allowed warehouses, all or nothing.
- The officer hears one short line: distance, delivered price and delivery time. The full breakdown appears on screen.
- The order is placed only after a spoken yes.
- It works in noisy places: noisy-place mode, barge-in handling and a reconnect that never double-orders.

## Three surfaces

| Surface | Purpose |
|---|---|
| Field officer | Voice ordering and the on-screen quote |
| Warehouse manager | Approve or reject orders, dispatch and receive stock transfers |
| Head office | All orders, call records (Pilot page, CSV export), transfer approvals |

## How an order flows

1. The officer asks for a product by voice.
2. The home warehouse is checked first; the rest comes from the nearest allowed warehouses.
3. The officer confirms with a spoken yes.
4. The warehouse manager approves or rejects. If any part is rejected, or a 24-hour hold lapses, the whole order is cancelled.
5. When demand cannot be met, the system records it and suggests a stock transfer. Head office approves, the source warehouse dispatches and the destination receives.

## Trust and safety

- Every price, stock figure and distance comes from the database, never from an AI guess.
- Floor prices are enforced on the server and are never sent to the browser or the AI model.
- No booking happens without a spoken yes, enforced by the server.
- Every call and action is logged.

## Tech stack

Gemini Live (voice), MS SQL Server, FastAPI, Next.js (PWA), Docker. Deployment files for Google Cloud Run are in `deploy/`.

## Status

Working prototype with all three surfaces. Tested with friends acting as officers, including a call recorded with background noise. Delivery rates, coordinates and stock dates are sample data. A live pilot with real officers across several warehouses is the next step.

## Login and portal access

Use this README to get the credentials to log in and explore the prototype:
https://github.com/itintern-netizen/Hesa_Inventory_Assistant/blob/module/deploy/login-flow.md
