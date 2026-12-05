# FishConnect — Software Requirements Specification

| | |
|---|---|
| Document | `docs/SRS.md` |
| Version | **1.0 — submitted for owner approval** |
| Date | 2026-12-05 |
| Supersedes | `docs/01-SRS.md` (v0.2). Kept for history. |
| Related | `02-business-rules.md`, `03-architecture.md`, `04-database-design.md`, `05-open-questions.md` |
| Status | No implementation may start until this document is approved |

---

## Table of contents
1. [Introduction](#1-introduction)
2. [Users, roles and permissions](#2-users-roles-and-permissions)
3. [Non-functional requirements (summary)](#3-non-functional-requirements-summary)
4. [Core model: weight, cleaning loss, stock, pricing, cancellation and final billing](#4-core-model)
5. [Module specifications](#5-module-specifications) (M01–M22)
6. [Common error catalog](#6-common-error-catalog)
7. [Release scope matrix (MVP vs future)](#7-release-scope-matrix)
8. [Assumed decisions to confirm](#8-assumed-decisions-to-confirm)
9. [Approval](#9-approval)

---

## 1. Introduction

### 1.1 Purpose
This document specifies what FishConnect must do. FishConnect is a multi-tenant SaaS product with two parts:
- **A shared online marketplace** where customers in Kerala discover, compare and order fresh fish from independent stalls, for pickup or delivery.
- **A stall operations system** that each stall uses to run its daily business: fish arrivals, daily prices, stock, walk-in counter sales, online orders, payments, credit customers, expenses, wastage and profit.

The two parts share **one stock and one price list per stall**, so online availability matches what is physically on the counter.

### 1.2 Kerala business context the system must respect

| Reality | Consequence for the system |
|---|---|
| Fish is bought early in the morning at harbours, landing centres, auctions or wholesalers, often per box or lot rather than per kg | Arrivals record lots with total weight and total cost. Cost per kg is derived. |
| Prices change **daily**, sometimes during the day (morning vs evening clearance) | Prices are dated and time-stamped. A daily price confirmation is required before items show online. Orders keep the price at the time of order. |
| The same species is priced by **size** (small, medium or large Ayala; prawns by count per kg) | A product = species + size grade (+ form). Each graded product has its own price and stock. |
| Fish is weighed **whole**, then cleaned or cut on request. Cleaning loss is 20–50% depending on species and cut. | Gross and net weight are both modelled, along with billing basis (gross/net), expected yield and actual yield. |
| Counter (walk-in) sales are the majority of sales, and price bargaining is common | A fast walk-in sale screen with line-level price override (permission-controlled and logged). Walk-in sales deduct the same stock. |
| Regular customers (households, hotels, restaurants) buy on **credit** ("pattu" / account book) and settle weekly or monthly | Stall customer records with a credit limit and a credit ledger (R2). |
| Unsold fish is carried to the next day on ice, or discarded | Stock carries forward with its **arrival date** visible. Wastage is recorded with a reason. |
| Monsoon trawl ban (roughly June–July), and seasonal species (e.g. Mathi, Chakara season) | Products can be quickly hidden or shown. There is no assumption that species are always available. |
| Malayalam and English use, with many local and regional names for one fish (e.g. Mathi = Chaala = Sardine) | Bilingual names plus search aliases, kept in a platform species master list. |
| Payments are mostly cash and UPI (GPay, PhonePe, Paytm) | Cash, UPI (stall's own ID/QR), split payment, and credit (R2). No gateway until approved. |

### 1.3 Release plan used in this document

| Release | Meaning |
|---|---|
| **R1 — MVP (pilot)** | Needed for the 2–5 stall pilot. This is the MVP. |
| **R2 — Post-pilot** | Next release after the pilot proves the core. Designed for now, built after the MVP. |
| **R3 — Future** | Longer-term enhancements. The data model must not block them. |

Within a release, priorities are **M** (must) and **S** (should, if time allows within the release).

### 1.4 Definitions

| Term | Definition |
|---|---|
| Tenant | One independent fish business. In R1, exactly one stall per tenant. |
| Stall | A physical selling point of a tenant. Branches are R3. |
| Species | Platform master entry (e.g. Ayala / Indian mackerel / അയല). |
| Product | A stall's sellable item: species + optional size grade + form, with its own price and stock. |
| Size grade | A size class such as SMALL, MEDIUM, LARGE or JUMBO, or a count band (e.g. prawns 30–40 per kg). |
| Preparation option | Whole, cleaned, curry cut, fry cut, fillet, steak, etc. Each has a charge and an expected yield. |
| Gross weight | Weight of the fish before cleaning or cutting, as weighed on the stall scale. |
| Net weight | Weight after cleaning or cutting (what the customer takes home). |
| Cleaning loss | Gross − net. Belongs to the customer's purchase. It is **not** stall wastage. |
| Yield % | Net ÷ gross × 100. *Expected* yield is configured; *actual* yield is measured. |
| Billing basis | GROSS (price × gross weight) or NET (price × net weight). |
| Estimated bill | Amount computed at online order placement from the requested quantity. |
| Tolerance % | Allowed increase of weight-variable lines over the estimate without re-approval. |
| Approved maximum | Estimated weight-variable lines × (1 + tolerance) + fixed lines + delivery fee. Accepted by the customer. |
| Final bill | Amount computed from actual weights. It can never exceed the approved maximum without explicit customer approval. |
| On-hand stock | Physical quantity the system believes is at the stall (kg or pieces). |
| Reserved stock | Quantity held for accepted or placed online orders not yet weighed. |
| Online available | On-hand − reserved − online buffer. |
| Business day | Calendar day in IST (Asia/Kolkata). Default day boundary is 00:00 IST, and the stall closes the day manually. |
| Stall customer | A customer record owned by a stall (walk-in, credit or online). Visible only to that stall. |
| Platform customer | A registered FishConnect app user who orders online from any stall. |

### 1.5 Scope summary
**In scope:** M01–M22 as specified in §5, delivered per the release plan.
**Out of scope for the whole document:** delivery-partner marketplaces, cold-chain or IoT sensors, accounting-software export (beyond CSV), statutory GST filing, payroll, wholesale B2B auctions.

---

## 2. Users, roles and permissions

### 2.1 User classes

| Role | Scope | Description |
|---|---|---|
| Guest | Public | Browses approved stalls and products without logging in. Must log in to order. |
| Customer | Platform | Registered app user. Orders online, manages addresses, reviews (R2). |
| Stall Owner | One tenant | Full control of their stall. Always has every tenant permission. |
| Employee | One tenant | Has only the permissions the owner grants. R2 adds role templates: Manager, Counter Staff, Delivery Staff. |
| Super Admin | Platform | FishConnect operators. Approve stalls, manage master data, moderation, subscriptions. TOTP 2FA is mandatory. |

### 2.2 Permission catalog (tenant permissions)

| Code | Allows | Default for employee | Release |
|---|---|---|---|
| `stall.profile.manage` | Edit stall profile, photos, hours, open/closed switch | – | R1 |
| `stall.settings.manage` | Fulfilment, delivery fees, billing policy, tolerance, timeouts | Owner only | R1 |
| `catalog.manage` | Create and edit products, grades, preparation options | – | R1 |
| `prices.update` | Set or change daily prices, confirm the price board | – | R1 |
| `arrivals.record` | Record fish arrivals | ✔ suggested | R1 |
| `stock.view` | View stock levels and movements | ✔ suggested | R1 |
| `stock.adjust` | Manual stock adjustments, day-close count | – | R1 |
| `wastage.record` | Record wastage | – | R1 |
| `walkin.sell` | Create walk-in sales at the current price | ✔ suggested | R1 |
| `walkin.price_override` | Override the line price or give a discount on walk-in sales | – | R1 |
| `sales.void` | Void a walk-in sale (same business day) | – | R1 |
| `orders.view` | View the online order queue and details | ✔ suggested | R1 |
| `orders.accept_reject` | Accept or reject online orders | – | R1 |
| `orders.process` | Preparing → ready / out for delivery → completed / no-show | ✔ suggested | R1 |
| `orders.finalize_bill` | Enter actual weights, finalize, cap, record phone approval | – | R1 |
| `orders.cancel` | Stall-side cancellation | – | R1 |
| `orders.deliver` | View assigned deliveries, mark delivered or failed, collect payment | – | R1 |
| `payments.record` | Record payments received | ✔ suggested | R1 |
| `payments.refund` | Record refunds | – | R1 |
| `customers.view` | View the stall customer list and history | – | R1 |
| `customers.manage` | Edit notes and tags, block or unblock customers | – | R1 |
| `credit.sell` | Make a sale on credit to an approved credit customer | – | R2 |
| `credit.manage` | Set credit limits, enable or disable credit, write-offs | Owner only | R2 |
| `credit.collect` | Record credit repayments | – | R2 |
| `suppliers.manage` | Manage suppliers | – | R2 |
| `purchases.manage` | Record purchase bills and supplier payments | – | R2 |
| `expenses.manage` | Record and edit expenses | – | R1 |
| `reports.sales.view` | Sales, stock, wastage and payment reports | – | R1 |
| `reports.profit.view` | Cost, margin and profit reports | Owner only | R2 |
| `reviews.reply` | Reply to customer reviews | – | R2 |
| `employees.manage` | Create and manage employees and permissions | **Owner only (not grantable in R1)** | R1 |
| `subscription.manage` | View plan, invoices, change plan | **Owner only** | R3 |

"✔ suggested" means the employee-creation screen pre-ticks these, and the owner can change them.

### 2.3 Platform permissions
Super Admin only: `admin.tenants.*`, `admin.users.*`, `admin.master_data.*`, `admin.settings.*`, `admin.moderation.*`, `admin.audit.view`, `admin.subscriptions.*`, `admin.reports.view`.

---

## 3. Non-functional requirements (summary)
Details are in `03-architecture.md`.

| ID | Requirement |
|---|---|
| NFR-01 | Mobile-first. Usable one-handed on a 5.5" Android phone. Counter screens work on tablets. Touch targets ≥ 48 px. |
| NFR-02 | API p95 < 500 ms at 10× the year-one peak. First load < 3 s on 4G. Walk-in sale save < 1 s. |
| NFR-03 | Stock, money and order numbering are concurrency-safe. No double deduction and no lost updates. |
| NFR-04 | Money is DECIMAL (₹, 2 dp). Weight is DECIMAL (kg, 3 dp). Never floating point. |
| NFR-05 | Tenant isolation is enforced automatically and verified by CI tests. |
| NFR-06 | Security: OWASP ASVS L2 where applicable, Argon2id, httpOnly cookie sessions, CSRF protection, rate limiting, TOTP for super admins. |
| NFR-07 | Privacy is aligned with the DPDP Act 2023 (subject to legal confirmation). Personal data is minimized, and phone numbers are masked in logs. |
| NFR-08 | Nightly encrypted off-site backups. RPO ≤ 24 h (pilot). RTO ≤ 4 h. Monthly restore test. |
| NFR-09 | Every money, stock, price, permission and approval action is audit-logged and immutable. |
| NFR-10 | English and Malayalam UI. New languages need no schema change. Times shown in IST. INR uses Indian grouping (₹1,00,000). |
| NFR-11 | Low-connectivity tolerance: walk-in screens keep unsent input on network failure and retry. Duplicate submission is prevented with idempotency keys. Full offline mode is R3. |
| NFR-12 | Accessibility: WCAG 2.1 AA target, high-contrast mode suitable for outdoor stall use. |
| NFR-13 | Portable Docker deployment. Runs on a free-tier Ubuntu VPS. No paid service without owner approval. |

---

## 4. Core model

This section is **normative**: every module that touches weight, stock, price, cancellation or billing must follow it.

### 4.1 Units and precision
- **CR-01** Weight is stored in **kg with 3 decimals** (1 g resolution). The UI accepts kg (`1.250`) or grams (`1250 g`) and converts.
- **CR-02** Money is in INR with 2 decimals. Line amounts are rounded **half-up to the paisa**. Bill totals are rounded **to the nearest ₹1**, with the rounding adjustment shown as a separate line.
- **CR-03** Quantities for `PIECE` and `PACK` products are whole numbers.
- **CR-04** Percentages are stored with 2 decimals.

### 4.2 Product structure
- **CR-05** Product = species + optional size grade + form (FRESH, FROZEN, DRIED; R1 supports FRESH and DRIED).
- **CR-06** Each product has a **sale unit**:
  - `KG`: sold by weight. Weight-variable.
  - `PIECE_FIXED`: fixed price per piece (e.g. one crab at ₹150). Not weight-variable.
  - `PIECE_WEIGHED`: customer orders pieces, and the bill uses actual weight × price/kg (e.g. one Karimeen of about 250 g). Weight-variable. Requires an approximate weight per piece.
  - `PACK`: a fixed pack (e.g. 500 g pack of cleaned prawns). Not weight-variable.
- **CR-07** Each product has a **billing basis**: `GROSS` (default) or `NET`. NET is only allowed where a preparation is mandatory (e.g. cleaned prawns, fillets).

### 4.3 Cleaning, cutting and cleaning loss
- **CR-08** A preparation option links a product to a preparation style and defines:
  - **charge type**: `NONE`, `PER_KG_GROSS`, `PER_PIECE` or `FLAT_PER_LINE`
  - **charge amount**
  - **expected yield %** (1–100)
  - **is default**
  - availability for **online**, **walk-in** or both
- **CR-09** For a **GROSS**-basis line:
  - The customer is billed on the **gross weight**.
  - Expected take-home weight = gross × expected yield.
  - The UI must show both, e.g. *"Billed on ~1.000 kg whole · you receive ~0.700 kg cleaned"*.
- **CR-10** For a **NET**-basis line:
  - The customer orders a **net weight**.
  - Gross weight needed = net ÷ expected yield. This is used for stock reservation.
  - The bill = actual net weight × price per net kg.
- **CR-11** On weighing, the stall records **actual gross weight** (always) and **actual net weight** (required when the billing basis is NET; optional but recommended when GROSS). Actual yield = net ÷ gross.
- **CR-12** Cleaning loss is **not stall wastage**. Stock is always deducted by **gross** weight.
- **CR-13** *(R2)* A yield report compares expected and actual yield per product and preparation. It suggests a new expected yield when the 30-day average differs by more than 5 percentage points.
- **CR-14** A preparation option change after order placement is allowed only before PREPARING. It needs the customer's agreement when it increases the estimate.

### 4.4 Stock model
- **CR-15** Stock is kept **per product per stall** as a running balance derived from an **immutable stock-movement ledger**. Movement types:

| Type | Effect on on-hand | Source |
|---|---|---|
| `ARRIVAL` | + | M06 daily arrivals / M07 purchases |
| `SALE_WALKIN` | − gross qty | M11 |
| `SALE_ONLINE` | − actual gross qty (at weighing / finalization) | M12 |
| `WASTAGE` | − | M17 |
| `ADJUSTMENT_PLUS` / `ADJUSTMENT_MINUS` | ± | M08 manual or day-close count |
| `VOID_REVERSAL` | ± | Reversal of a voided sale or cancelled finalized order |
| `TRANSFER_IN` / `TRANSFER_OUT` | ± | R3 branches |

- **CR-16** **Reservation** (online orders) is separate from on-hand:
  - At placement: reserve the **estimated gross** quantity (KG lines: requested qty; NET lines: requested net ÷ yield; PIECE_WEIGHED: pieces × approx weight).
  - At finalization: release the reservation and post `SALE_ONLINE` for the **actual gross**.
  - On reject, cancel or expiry: release the reservation.
- **CR-17** **Online available** = on-hand − reserved − online buffer.
  - The online buffer is set per product as kg or % (default 0). It protects walk-in customers from the stock being sold out online.
  - Online availability below the product's minimum order quantity shows **"Sold out online"**.
- **CR-18** An online order **cannot be placed** if the requested reservation is greater than online available. Checking and reserving happen in one transaction, with row locks on that product.
- **CR-19** A walk-in sale is **never blocked** by system stock. The fish is physically on the counter.
  - If a walk-in sale takes on-hand below zero, or below reserved, the system warns the user, records the sale, and raises a **stock alert**.
  - Online available drops to 0 for that product until corrected.
- **CR-20** When on-hand falls below reserved, the stall is alerted, and the affected orders show a warning. Those orders are resolved by reducing the quantity or marking the line unavailable (CR-37), never by silently overselling.
- **CR-21** **Arrival date and freshness:**
  - Each arrival creates a **lot** with an arrival timestamp.
  - The system tracks quantities FIFO by lot so it can show the **oldest arrival date of remaining stock**.
  - Online listings show "Arrived today, 6:30 AM" or "Arrived yesterday".
  - The arrival date can't be edited after any sale from that lot.
- **CR-22** *(R1-S)* A per-stall policy, `max_online_age_days` (default 1 = today or yesterday), hides older lots from online sale. Those lots can still be sold walk-in or recorded as wastage.
- **CR-23** **Day close:**
  - At the end of the business day, the stall may enter a physical count per product.
  - The difference from the system figure is posted as `ADJUSTMENT` (reason `DAY_CLOSE_VARIANCE`), or as `WASTAGE` if the user classifies it so.
  - Day close is optional in R1 but recommended. Reports show "day not closed".
- **CR-24** Stock quantities use the product's unit: kg for KG / PIECE_WEIGHED (tracked in kg) and NET-basis products (tracked in gross kg), and units for PIECE_FIXED and PACK.

### 4.5 Daily pricing
- **CR-25** A price is a dated, time-stamped record: product, price per unit (₹/kg gross, ₹/kg net, ₹/piece or ₹/pack, per basis), effective-from timestamp, and set-by. The current price is the latest effective record.
- **CR-26** **Daily price board confirmation:**
  - The first time on each business day, the stall must **confirm today's prices** before any product shows online. Options: confirm all unchanged, or edit and confirm.
  - Products without a confirmed price for today are **hidden online**. They can still be sold walk-in at the last price, with a warning.
- **CR-27** Prices may change at any time during the day:
  - New online orders and new walk-in sales use the new price immediately.
  - **Existing orders keep their snapshot price** and never change.
  - A cart holding an outdated price is re-priced at checkout, and the customer must acknowledge the change before placing the order.
- **CR-28** A price change of **more than 50%** from the previous price needs a second confirmation (typo guard).
- **CR-29** Walk-in line price override (bargaining) needs `walkin.price_override`. The original price, new price, user and reason (optional) are logged. Overrides never change the published price.
- **CR-30** *(R2)* Scheduled price changes ("from 5 PM: ₹180/kg", evening clearance) and price history charts.

### 4.6 Order cancellation and changes (online orders)

| Order state | Customer can cancel in app? | Stall can cancel? | Stock effect | Payment effect |
|---|---|---|---|---|
| PLACED | ✔ free | ✔ (= reject, reason required) | Release reservation | None (unpaid) |
| ACCEPTED | ✔ free | ✔ reason required | Release reservation | None |
| PREPARING | ✘ (call the stall) | ✔ reason required. Customer notified. | Release reservation. Fish already cut is recorded as wastage or returned to stock by the stall's choice. | None |
| BILL_PENDING_APPROVAL | ✔ by **rejecting** the bill (the stall then caps, adjusts or cancels) | ✔ | As above | None |
| BILL_FINALIZED / READY / OUT_FOR_DELIVERY | ✘ | ✔ reason required | Reverse SALE_ONLINE (`VOID_REVERSAL`) or wastage, by the stall's choice | Refund if any payment was recorded |
| COMPLETED | ✘ (raise an issue, M16) | ✘ (refund via issue) | – | Refund via issue resolution |

- **CR-31** Cancellation reasons come from fixed lists (customer: changed mind, ordered by mistake, delay, other; stall: out of stock, closing, cannot deliver, customer unreachable, suspected fraud, other) plus free text.
- **CR-32** *No cancellation fees* in R1. *(R3)* Optional stall-configured cancellation fee after PREPARING, only with a prepaid gateway.
- **CR-33** If a stall cancels more than 10% of its accepted orders in a rolling 7 days, the super admin is flagged *(configurable)*.
- **CR-34** **Expiry:** an order not accepted within the acceptance timeout (default 15 min) becomes EXPIRED automatically. The stock is released and the customer is notified.
- **CR-35** **Customer changes after placement:** in R1 the customer can't edit the order; they cancel and re-order (while still allowed). The stall may **reduce** quantities or mark lines unavailable at any point before finalization.

### 4.7 Final billing (online orders)
- **CR-36** **Estimate.** For each line:
  - `item_est = requested_qty × unit_price` (qty in the basis unit)
  - `prep_est = charge(requested_qty)`
  - `line_est = item_est + prep_est`

  For the order: `total_est = round₹(Σ line_est + delivery_fee)`.
- **CR-37 Approved maximum:** `approved_max = round₹(Σ_variable line_est × (1 + tol%) + Σ_fixed line_est + delivery_fee)`. Tolerance defaults to 10%, set per stall, with a platform cap of 15%. The customer must tick an explicit acceptance at checkout ("I agree to pay up to ₹X based on actual weight").
- **CR-38 Finalization.** The stall enters actual weights per line (CR-11):
  - `item_final = actual_basis_qty × snapshot_unit_price`
  - `prep_final = charge(actual qty)`
  - The delivery fee is unchanged.
  - Lines may be reduced or marked unavailable (amount 0).
  - `total_final = round₹(Σ line_final + delivery_fee)`
- **CR-39** If `total_final ≤ approved_max`: **auto-finalize** and notify the customer with *Estimated ₹X → Final ₹Y* and the per-line weights.
- **CR-40** If `total_final > approved_max`, the stall **must** choose one of these:
  - **(a) Cap**: charge exactly `approved_max`; the stall absorbs the excess.
  - **(b) Adjust**: reduce the weight or remove pieces until the total fits.
  - **(c) Request approval**: the customer sees the new total and the reason.
    - If they approve, finalize at that amount.
    - If they reject, or don't reply within 15 min, the stall must apply (a) or (b), or cancel the line or order.
  - **(d) Phone approval**: staff record verbal approval with `orders.finalize_bill`. The customer is notified immediately and can dispute it within the complaint window.

  **The system never charges more than `approved_max` without (c) or (d).**
- **CR-41** A finalized bill is **locked**. Later corrections go only through refunds or adjustments (M16).
- **CR-42** All values used (unit price, preparation charge, yield, basis, tolerance, delivery fee, product names in both languages) are **snapshotted** on the order at placement.
- **CR-43** Walk-in billing has no estimate step: line = actual weight × current price (or override) + preparation charge. The customer agrees at the counter.

**Worked examples (default policy, tolerance 10%, delivery ₹30):**

| # | Case | Calculation | Result |
|---|---|---|---|
| 1 | Ayala (medium), GROSS, ₹240/kg, Curry cut ₹30/kg, yield 65%. Order 1.000 kg. | Line est 240 + 30 = 270. Total est **₹300**. Approved max 270 × 1.1 + 30 = **₹327**. Shows "you receive ~0.650 kg cut". | – |
| 1a | Actual gross 1.060 kg | 254.40 + 31.80 + 30 = 316.20 | **₹316**, auto-final |
| 1b | Actual gross 1.180 kg | 283.20 + 35.40 + 30 = 348.60 > 327 | Stall must cap at ₹327, trim to ≤ 1.100 kg, or request approval |
| 1c | Actual gross 0.940 kg | 225.60 + 28.20 + 30 = 283.80 | **₹284**, auto-final (customer pays less) |
| 2 | Prawns (medium) cleaned, NET basis ₹620/kg net, yield 55%. Order 0.500 kg net. | Reserve 0.500 ÷ 0.55 = **0.909 kg gross**. Est ₹310 (+ delivery). | – |
| 2a | Actual gross 0.950, net 0.515 | Bill 0.515 × 620 = ₹319.30. Stock −0.950 kg. | Within max ₹371, auto-final |
| 3 | Karimeen, PIECE_WEIGHED ₹560/kg, approx 0.250 kg/pc, fry cut ₹10/pc. Order 4 pcs. | Est 4 × 0.25 × 560 = 560 + 40 = ₹600. Reserve 1.000 kg. | Actual 1.120 kg → 627.20 + 40 = 667.20 > 600 × 1.1 = 660 → stall action needed |
| 4 | Crab PIECE_FIXED ₹180/pc. Order 2. | Fixed ₹360, no tolerance | Final = ₹360 unless a line is unavailable |

### 4.8 Online order state machine (normative)
```
PLACED ─accept→ ACCEPTED ─start→ PREPARING ─finalize(≤max)→ BILL_FINALIZED
                                         └─finalize(>max)→ BILL_PENDING_APPROVAL ─approve/cap/adjust→ BILL_FINALIZED
BILL_FINALIZED ─→ READY_FOR_PICKUP ─handover→ COMPLETED      (or ─no-show→ NO_SHOW)
BILL_FINALIZED ─→ OUT_FOR_DELIVERY ─delivered→ COMPLETED     (or ─failed→ NO_SHOW)
PLACED ─reject→ REJECTED · PLACED ─timeout→ EXPIRED · cancellable states ─cancel→ CANCELLED (see §4.6)
```
Only listed transitions are valid. Each records actor, role, reason and time. Concurrent changes are rejected (optimistic locking).

---

## 5. Module specifications

Each module follows the same layout: **Purpose · Features (with release) · User journey · Business rules · Required fields · Validation · Permissions · Error scenarios · Acceptance criteria.**
Acceptance criteria use *Given / When / Then* and are the basis for automated tests.

---

### M01. Stall registration and approval

**Purpose.** Let fish stall owners register themselves. Only legitimate, verified stalls reach customers.

**Features**

| ID | Feature | Release |
|---|---|---|
| M01-F1 | Owner self-registration: owner account + business + stall in one guided flow | R1 M |
| M01-F2 | Save the draft and continue later | R1 M |
| M01-F3 | Profile completeness checklist and "Submit for approval" | R1 M |
| M01-F4 | Super-admin review queue: approve, reject with reason, request changes | R1 M |
| M01-F5 | Owner notified of the decision (in-app + email) | R1 M |
| M01-F6 | Resubmission after rejection or change request | R1 M |
| M01-F7 | Suspend and reactivate a tenant (super admin) | R1 M |
| M01-F8 | Verification document upload (FSSAI certificate, stall photo) | R1 S (stall photo M) |
| M01-F9 | Field verification visit notes and checklist for admins | R2 |
| M01-F10 | Self-service closure of a stall account (data export + deactivation) | R2 |

**User journey (owner)**
1. Opens "Register your stall" and enters the owner name, mobile, email and password, picks a language, and accepts the terms and privacy notice.
2. Enters business details: business name, stall name in EN and ML.
3. Enters the address and drops a **map pin** on the stall location. Picks the district; the state is fixed to Kerala in R1.
4. Enters the FSSAI number and uploads a stall photo.
5. Lands on the stall dashboard in **Pending setup** state, with a checklist: profile ✔, hours ☐, fulfilment ☐, at least 1 product ☐.
6. Completes the checklist and taps **Submit for approval**. The status becomes *Pending approval*.
7. Is notified: **Approved** (the stall can go live), **Changes requested** (fix and resubmit), or **Rejected** (reason shown, may resubmit after 7 days).

**User journey (super admin)**
1. Opens the approval queue, sorted by submission time.
2. Reviews the details, map location, photos and FSSAI number, and calls the owner if needed.
3. Approves, requests changes (with checklist items and a note), or rejects (with a reason code and note).

**Business rules**
- BR-M01-1 One owner account owns one tenant in R1. An existing customer account can become an owner using the same mobile number.
- BR-M01-2 Tenant status: `DRAFT → PENDING_APPROVAL → ACTIVE`. From PENDING_APPROVAL it can go to `CHANGES_REQUESTED → PENDING_APPROVAL`, or to `REJECTED`. From ACTIVE it can go to `SUSPENDED → ACTIVE`.
- BR-M01-3 A stall is visible in the marketplace only when the tenant is ACTIVE, the stall is ACTIVE, and the subscription is in good standing (R3).
- BR-M01-4 While not ACTIVE, the owner may set up the catalog, prices and employees, and record walk-in sales *(R1 S: allows pilot stalls to use operations before going online)*. No online exposure.
- BR-M01-5 Submission needs: owner email verified, stall names (EN, and ML or EN fallback), contact phone, address, map pin, district, FSSAI number, stall photo, opening hours, at least one fulfilment mode, at least one active product.
- BR-M01-6 Every decision stores the reviewer, time, reason code and note, and is audit-logged.
- BR-M01-7 Suspension effects:
  - The stall is hidden immediately and new orders are blocked.
  - Non-terminal orders can still be completed by the stall or cancelled by the admin.
  - Staff keep read access to their data.

**Required fields**

| Field | Type | Req | Notes |
|---|---|---|---|
| Owner full name | text 2–120 | ✔ | |
| Owner mobile | phone | ✔ | +91, unique across users |
| Owner email | email | ✔ | Unique. Verification required before submission. |
| Password | secret | ✔ | ≥ 8 chars, not in the breached/common list |
| Preferred language | enum en/ml | ✔ | |
| Terms + privacy consent | boolean + version | ✔ | Timestamp stored |
| Business (legal) name | text 2–150 | ✔ | |
| Stall display name EN | text 2–80 | ✔ | |
| Stall display name ML | text 2–80 | – | Recommended |
| Stall contact phone | phone | ✔ | May differ from the owner's |
| WhatsApp number | phone | – | |
| Address line 1, locality, landmark | text | ✔ / ✔ / – | |
| District | ref | ✔ | Kerala districts |
| PIN code | 6 digits | ✔ | |
| Map location | lat/lng | ✔ | |
| FSSAI registration/licence number | 14 digits | ✔ at submission | |
| GSTIN | 15 chars | – | |
| Stall photo | image | ✔ at submission | |

**Validation**
- Mobile matches `^[6-9]\d{9}$` after stripping +91, spaces and leading 0. Stored as E.164.
- Email is RFC-valid and lower-cased. The email and mobile must not belong to another user (the message is generic to avoid account enumeration; the owner is directed to log in instead).
- PIN code is 6 digits. For Kerala it starts with **67, 68 or 69**.
- The map pin is inside the Kerala bounding polygon (R1). It warns if it is more than 2 km from the PIN code's area centroid (R1 S).
- FSSAI number is exactly 14 digits.
- GSTIN matches `^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$`, and its state code is 32 (Kerala) — warning only.
- Photos are JPEG, PNG or WebP, ≤ 5 MB, resized on the client, EXIF removed.

**Permissions:** Public (registration). Owner (edit, submit). Super Admin `admin.tenants.review`, `admin.tenants.suspend`.

**Error scenarios**

| Code | Scenario | System behaviour |
|---|---|---|
| ACCOUNT_EXISTS | Mobile or email already registered | Generic message plus "Log in instead". The existing account can be upgraded to owner after login. |
| INVALID_PIN_CODE / LOCATION_OUT_OF_REGION | PIN or pin outside Kerala | Block, with a "We currently serve Kerala only" message |
| SUBMISSION_INCOMPLETE | Checklist items missing | List the missing items with links |
| EMAIL_NOT_VERIFIED | Submit before verifying | Prompt to resend the verification |
| ALREADY_SUBMITTED | Duplicate submission | Idempotent: show the current status |
| RESUBMIT_TOO_SOON | Rejected less than 7 days ago | Show the date resubmission opens |
| UPLOAD_INVALID | Wrong type or too large | Specific message, nothing saved |

**Acceptance criteria**
- AC-M01-1 *Given* a new owner completes registration, *when* they log in, *then* the tenant is DRAFT and the stall isn't visible in any marketplace search.
- AC-M01-2 *Given* a draft with no opening hours, *when* the owner submits, *then* the submission is refused with SUBMISSION_INCOMPLETE listing "Opening hours".
- AC-M01-3 *Given* a pending tenant, *when* the admin approves, *then* the tenant becomes ACTIVE, the owner gets in-app + email notifications, an audit entry exists, and the stall appears in serviceable searches.
- AC-M01-4 *Given* an active tenant with an accepted order, *when* the admin suspends it, *then* the stall disappears from search, new orders fail with STALL_UNAVAILABLE, and the accepted order can still be completed.
- AC-M01-5 *Given* a PIN code `560001` (Bengaluru), *when* registering, *then* validation fails with LOCATION_OUT_OF_REGION.

---

### M02. Stall profile and business settings

**Purpose.** Hold everything customers see about a stall and every operational policy the system applies to it.

**Features**

| ID | Feature | Release |
|---|---|---|
| M02-F1 | Profile: names (EN/ML), description (EN/ML), photos (cover + up to 6), contact, address, map pin, FSSAI, GSTIN | R1 M |
| M02-F2 | Weekly opening hours with multiple sessions per day (e.g. 6:00–12:00, 16:00–20:00) | R1 M |
| M02-F3 | Holiday or closure dates with reason | R1 M |
| M02-F4 | "Open now / Closed now" manual switch (overrides the hours until the next session) | R1 M |
| M02-F5 | Fulfilment: pickup on/off, delivery on/off, delivery radius, distance fee bands, free-delivery threshold, minimum order, delivery hours, last order time | R1 M |
| M02-F6 | Billing policy: tolerance %, approval timeout, acceptance timeout, pickup hold hours, default billing basis | R1 M |
| M02-F7 | Payment settings: accepted methods (cash, UPI), UPI ID, UPI QR image, payee name | R1 M |
| M02-F8 | Stock policy: max online age (days), default online buffer, allow walk-in negative stock warning | R1 M |
| M02-F9 | Policy texts (EN/ML): cancellation, cleaning, delivery, returns | R1 M |
| M02-F10 | Receipt settings: header name, footer note, show GSTIN, show FSSAI | R1 S |
| M02-F11 | Shareable stall link (`/s/{slug}`) and QR poster for the counter | R1 S |
| M02-F12 | Credit policy defaults (default limit, settlement cycle) | R2 |
| M02-F13 | Business-day close time and automatic day-close reminder | R2 |

**User journey (owner)**
1. Opens Settings, which is split into tabs: Profile · Hours · Fulfilment & Delivery · Billing Policy · Payments · Stock · Policies · Receipt.
2. Edits a tab and saves it. The system validates against platform limits. Changes are audited.
3. When ready, uses the "Preview as customer" view.

**Business rules**
- BR-M02-1 Opening status = manual override (if set and unexpired) ELSE hours ∧ ¬closure date. Times are in IST.
- BR-M02-2 Online orders are accepted only while open and before the **last order time** for the chosen fulfilment (default: 30 min before closing).
- BR-M02-3 Delivery radius ≤ the platform maximum (default 10 km). Fee bands must start at 0, be contiguous and non-overlapping, and end at ≥ the radius.
- BR-M02-4 Tolerance % is between 0 and the platform cap (15%). Timeouts are within platform ranges (acceptance 5–60 min, approval 5–60 min).
- BR-M02-5 Policy changes apply only to **new** orders; existing orders keep their snapshot.
- BR-M02-6 Changing the map pin, FSSAI number or legal name of an ACTIVE stall requires super-admin re-verification. The old values stay live until it is approved.
- BR-M02-7 At least one of pickup or delivery must stay enabled while the stall is ACTIVE. Otherwise the stall pauses its online presence.
- BR-M02-8 If UPI is enabled, the UPI ID is required. The QR image is optional (the system can generate a `upi://pay` QR from the ID).

**Required fields:** see M01 for the profile fields, plus:

| Field | Type | Req | Default |
|---|---|---|---|
| Hours (day, open, close) | time ranges | ✔ ≥1 | – |
| pickup_enabled / delivery_enabled | bool | ✔ | true / false |
| delivery_radius_km | decimal(4,1) | if delivery | 3.0 |
| fee bands (from, to, fee) | decimals | if delivery | 0–3 km ₹0 |
| free_delivery_threshold | money | – | none |
| min_order_amount (delivery / pickup) | money | – | 0 |
| last_order_minutes_before_close | int | ✔ | 30 |
| tolerance_pct | decimal | ✔ | 10 |
| acceptance_timeout_min | int | ✔ | 15 |
| approval_timeout_min | int | ✔ | 15 |
| pickup_hold_hours | int | ✔ | 2 |
| max_online_age_days | int | ✔ | 1 |
| upi_id, payee_name | text | if UPI | – |

**Validation**
- Hours: close > open, sessions within a day don't overlap, and overnight sessions are disallowed in R1.
- UPI ID matches `^[a-zA-Z0-9.\-_]{2,256}@[a-zA-Z]{2,64}$`.
- Money ≥ 0 with 2 dp.
- Radius 0.5–max.
- Text fields: description ≤ 1,000 chars, policy text ≤ 2,000 chars, HTML stripped.

**Permissions:** `stall.profile.manage` (profile, hours, open switch); `stall.settings.manage` (fulfilment, billing, payment, stock policies — owner only by default).

**Error scenarios**

| Code | Scenario | Behaviour |
|---|---|---|
| FEE_BANDS_INVALID | Gap or overlap, or doesn't cover the radius | Highlight the offending band |
| VALUE_EXCEEDS_PLATFORM_LIMIT | Radius or tolerance above the cap | Show the cap |
| NO_FULFILMENT_MODE | Both modes disabled while ACTIVE | Block with an explanation, or offer "Pause online orders" |
| REVERIFICATION_REQUIRED | Changing the pin, FSSAI or legal name | Save as a pending change and notify the admin |
| HOURS_OVERLAP | Overlapping sessions | Block |

**Acceptance criteria**
- AC-M02-1 *Given* hours 06:00–12:00 and the current time 12:30 IST with no override, *then* the stall shows "Closed · opens 4:00 PM" (if a second session exists) and checkout is blocked.
- AC-M02-2 *Given* the owner toggles "Closed now" at 09:00, *then* new orders are blocked until the next scheduled session starts, or until the owner reopens.
- AC-M02-3 *Given* tolerance changes from 10% to 5%, *then* existing orders still use 10% and new orders use 5%.
- AC-M02-4 *Given* bands 0–3 ₹20 and 4–6 ₹40, *when* saving, *then* FEE_BANDS_INVALID (gap 3–4).

---

### M03. Employee and role management

**Purpose.** Let owners give staff controlled access, so counter, cutting and delivery work can be recorded by the people doing it.

**Features**

| ID | Feature | Release |
|---|---|---|
| M03-F1 | Owner creates an employee: name, mobile (optional), auto-generated username, temporary password | R1 M |
| M03-F2 | Permission checklist per employee (from §2.2), grouped by area | R1 M |
| M03-F3 | Deactivate and reactivate an employee. Deactivation revokes all sessions immediately. | R1 M |
| M03-F4 | Owner resets an employee's password, forcing a change at next login | R1 M |
| M03-F5 | Employee activity log (actions by employee) | R1 S |
| M03-F6 | Role templates: Manager, Counter Staff, Delivery Staff (pre-set permission bundles) | R2 |
| M03-F7 | Shift / attendance and staff PIN for quick switching on a shared counter device | R3 |
| M03-F8 | Branch-specific assignment | R3 |

**User journey**
1. Owner → Employees → Add employee.
2. Enters the name and optional mobile, and ticks the permissions (suggested ones are pre-ticked).
3. The system shows the **username + temporary password once**, with a "Share via WhatsApp" link (the device share sheet, free).
4. The employee logs in, is forced to set a new password, and sees only the menus their permissions allow.
5. Owner edits permissions at any time; the change applies on the employee's next request.

**Business rules**
- BR-M03-1 Only the owner manages employees in R1 (`employees.manage` is not grantable).
- BR-M03-2 An employee belongs to exactly one tenant per membership. The same user may be an employee of one tenant and a customer at any stall.
- BR-M03-3 An employee can't grant permissions, can't view or edit the owner account, and can't see `reports.profit.view` data unless granted (R2).
- BR-M03-4 Every action an employee performs records their user ID (stock, sales, orders, payments).
- BR-M03-5 A deactivated employee's records remain, attributed to them. The account can't log in.
- BR-M03-6 Plan limits on the number of employees apply from R3 (subscriptions).
- BR-M03-7 Usernames are globally unique, auto-generated as `<stallslug>.<firstname><n>`, and editable once.

**Required fields:** full name (✔), username (auto ✔), mobile (–, unique if given), temporary password (auto ✔, 10 chars), permissions (✔ ≥ 1), status.

**Validation:** name 2–120 chars. Mobile per M01. Username `^[a-z0-9._]{4,64}$`. At least one permission.

**Permissions:** `employees.manage` (owner).

**Error scenarios**

| Code | Scenario | Behaviour |
|---|---|---|
| MOBILE_IN_USE | The mobile belongs to an existing user | Offer "Add existing user as employee" (they must accept an invitation in-app) |
| PERMISSION_NOT_GRANTABLE | Trying to grant owner-only permissions | Block |
| EMPLOYEE_LIMIT_REACHED | Plan limit (R3) | Show the upgrade path |
| SELF_DEACTIVATION | Owner tries to deactivate themselves | Block |

**Acceptance criteria**
- AC-M03-1 *Given* an employee with only `walkin.sell`, *when* they call the order-accept API, *then* the response is 403 FORBIDDEN and nothing changes.
- AC-M03-2 *Given* an active employee session, *when* the owner deactivates them, *then* their next request fails with 401 and the refresh token is revoked.
- AC-M03-3 *Given* a new employee, *when* they log in with the temporary password, *then* they must set a new password before any other action.
- AC-M03-4 *Given* an employee of tenant A, *when* they request tenant B's product by ID, *then* the response is 404.

---

### M04. Fish categories and product management

**Purpose.** Provide a consistent, comparable catalog across stalls (platform species master) while letting each stall define what it actually sells: its grades, units, preparations and photos.

**Features**

| ID | Feature | Release |
|---|---|---|
| M04-F1 | Platform **categories** (super admin): Sea fish (കടൽ മീൻ), Backwater/Freshwater fish (കായൽ / പുഴ മീൻ), Prawns & Shrimp, Crab & Lobster, Squid/Cuttlefish/Octopus, Shellfish (mussels, clams), Dried fish (ഉണക്കമീൻ), Others | R1 M |
| M04-F2 | Platform **species master** (super admin): names EN/ML, local aliases, scientific name, category, default unit, default preparations and yields, photo, seasonality note | R1 M |
| M04-F3 | **Species request**: a stall asks the admin to add a missing species | R1 M |
| M04-F4 | Stall **products**: species + size grade + form, sale unit, billing basis, min qty, step, max per order, approx piece weight, photos, description | R1 M |
| M04-F5 | Size grades: SMALL / MEDIUM / LARGE / JUMBO, or count band (e.g. 20–30/kg) with a display label | R1 M |
| M04-F6 | Activate/deactivate, "show online" and "sell walk-in" flags per product | R1 M |
| M04-F7 | Quick "Add from species" with defaults pre-filled | R1 M |
| M04-F8 | Product sort order and "featured today" | R1 S |
| M04-F9 | Bulk import or copy from a template stall (admin-assisted onboarding) | R2 |
| M04-F10 | Ready-to-cook / marinated products (with tax handling) | R3 |
| M04-F11 | Product combos (e.g. "Fish curry pack") | R3 |

Seed species (illustrative, the admin finalizes the list): Mathi/Chaala (Sardine, മത്തി/ചാള), Ayala (Indian mackerel, അയല), Neymeen (Seer fish, നെയ്മീൻ), Avoli (Pomfret, ആവോലി), Choora (Tuna, ചൂര), Kozhuva (Anchovy, കൊഴുവ), Karimeen (Pearl spot, കരിമീൻ), Kilimeen (Pink perch, കിളിമീൻ), Thirutha (Grey mullet, തിരുത), Chemmeen (Prawns, ചെമ്മീൻ), Njandu (Crab, ഞണ്ട്), Koonthal (Squid, കൂന്തൽ), Kallummakkaya (Mussels, കല്ലുമ്മക്കായ), Kakka (Clams, കക്ക). Names must be verified by a native speaker.

**User journey (stall)**
1. Catalog → Add product → search species ("ayala", "അയല" or "mackerel").
2. Choose a grade (Medium) and the sale unit (KG). Billing basis defaults to GROSS.
3. Default preparation options are suggested (Whole, Cleaned, Curry cut, Fry cut, with typical yields). The stall sets the charges or disables options.
4. Set min qty 0.500, step 0.250, max 5.000. Add a photo (optional; the species photo is used otherwise).
5. Save. The product appears in the daily price board (M09) and stock (M08). It is **not** online until it has today's confirmed price and stock.

**Business rules**
- BR-M04-1 Every product must link to a species, which is what lets the compare feature work. Products can't be created without a species. Missing species go through M04-F3.
- BR-M04-2 Uniqueness: (stall, species, grade, form) must be unique.
- BR-M04-3 Sale unit and billing basis **can't change** once the product has any order or sale. Create a new product and deactivate the old one instead.
- BR-M04-4 Products are never hard-deleted once used. Deactivation hides them.
- BR-M04-5 NET billing basis requires at least one preparation option with yield < 100%. Products with NET basis can't offer the "Whole" option online.
- BR-M04-6 PIECE_WEIGHED requires an approximate weight per piece (0.010–20.000 kg).
- BR-M04-7 The display name defaults to the species name plus grade label (e.g. "Ayala — Medium / അയല — ഇടത്തരം"). Stalls may override it per language.
- BR-M04-8 The species master is managed only by the super admin. Changes to names don't alter historical order snapshots.

**Required fields (product)**

| Field | Type | Req | Notes |
|---|---|---|---|
| species | ref | ✔ | |
| size grade | enum / label | – | |
| form | enum | ✔ | FRESH default |
| sale_unit | enum | ✔ | KG, PIECE_FIXED, PIECE_WEIGHED, PACK |
| billing_basis | enum | ✔ | GROSS default |
| min_qty, qty_step | decimal | ✔ | KG: 0.250 / 0.250 defaults. Pieces: 1 / 1. |
| max_qty_per_order | decimal | – | |
| approx_piece_weight_kg | decimal | if PIECE_WEIGHED | |
| pack_net_weight_kg | decimal | if PACK | Shown to the customer |
| show_online / sell_walkin | bool | ✔ | true / true |
| display name override EN/ML | text | – | |
| description EN/ML | text ≤ 500 | – | |
| photos | images ≤ 4 | – | |
| online_buffer (kg or %) | decimal | – | Default from the stall policy |

**Validation:**
- min_qty > 0. qty_step > 0, and min_qty must be a multiple of the step (to 3 dp).
- max ≥ min.
- Piece units must be integers.
- Grade label ≤ 30 chars.

**Permissions:** `catalog.manage`. Species master and categories: `admin.master_data.manage`.

**Error scenarios**

| Code | Scenario | Behaviour |
|---|---|---|
| PRODUCT_DUPLICATE | Same species + grade + form exists | Link to the existing product |
| PRODUCT_LOCKED_FIELD | Changing unit or basis after use | Explain and offer "Create new version" |
| SPECIES_NOT_FOUND | Search finds nothing | Offer "Request new species" |
| NET_REQUIRES_PREPARATION | NET basis without a preparation that has a yield | Block |
| STEP_MISMATCH | min not a multiple of step | Block with a suggestion |

**Acceptance criteria**
- AC-M04-1 *Given* the species Ayala with alias "അയല", *when* a stall searches "അയല", *then* Ayala is returned.
- AC-M04-2 *Given* a product with sales, *when* the user changes the sale unit, *then* PRODUCT_LOCKED_FIELD is returned and nothing changes.
- AC-M04-3 *Given* a new product without today's price, *then* it isn't visible in the marketplace but is selectable in walk-in sales after an "unconfirmed price" warning.
- AC-M04-4 *Given* two stalls selling "Ayala — Medium", *when* a customer compares Ayala, *then* both appear in the comparison.

---

### M05. Malayalam and English product names

**Purpose.** Let customers and staff use the language and local fish names they know, while keeping one canonical identity per fish for search and comparison.

**Features**

| ID | Feature | Release |
|---|---|---|
| M05-F1 | Full UI in English and Malayalam, switchable at any time, remembered per user and device | R1 M |
| M05-F2 | Species names EN + ML (both mandatory in the master), plus a list of aliases (EN transliterations, ML spellings, regional names) | R1 M |
| M05-F3 | Product display name overrides per language, with fallback order: product override → species name → English | R1 M |
| M05-F4 | Bilingual search: matches names and aliases in both scripts, case- and diacritic-insensitive, prefix match | R1 M |
| M05-F5 | Receipts and notifications in the recipient's language. The walk-in receipt language is chosen at the counter. | R1 M |
| M05-F6 | Bilingual display option ("Ayala / അയല") on product cards | R1 M |
| M05-F7 | Phonetic or fuzzy search for Manglish spellings ("aiyla", "ayila") | R2 |
| M05-F8 | Additional languages (Tamil, Kannada, Hindi) through translation files | R3 |
| M05-F9 | Voice search in Malayalam | R3 |

**User journey:** the customer taps the language toggle (EN | മല). The whole UI, product names, units ("kg" / "കിലോ") and policies switch. Search for "ചെമ്മീൻ" or "chemmeen" or "prawn" returns the same products.

**Business rules**
- BR-M05-1 Canonical identity is the species ID. Names are labels and never used as keys.
- BR-M05-2 A missing translation falls back to English. A missing English value is not allowed for master data.
- BR-M05-3 Order snapshots store the product name in **both** languages at placement, so receipts render correctly later.
- BR-M05-4 Aliases are unique within a species. The same alias on two species is allowed, but search shows both.
- BR-M05-5 Malayalam text is stored in Unicode NFC. Fonts are Noto Sans Malayalam, self-hosted.
- BR-M05-6 Numbers use Western digits in both languages. Currency is ₹ with Indian grouping.

**Required fields:** species name_en ✔, name_ml ✔, aliases (0–20, each ≤ 40 chars). Product overrides are optional. UI translation keys are managed in `locales/en` and `locales/ml` files.

**Validation:**
- ML fields must contain Malayalam script (U+0D00–U+0D7F) plus spaces and punctuation. EN fields must contain Latin script.
- Trim and collapse whitespace.

**Permissions:** master names `admin.master_data.manage`. Product overrides `catalog.manage`.

**Error scenarios:**
- WRONG_SCRIPT (English text in an ML field): warning that can be overridden for brand names.
- Missing ML translation in the UI: shows English and logs it to a translation-gap report.

**Acceptance criteria**
- AC-M05-1 *Given* a user with locale ML, *when* they open any page, *then* no untranslated keys appear (verified by an automated i18n completeness check in CI).
- AC-M05-2 *Given* the alias "chaala" on Mathi, *when* searching "Chaala", *then* Mathi products are returned.
- AC-M05-3 *Given* an order placed in ML, *when* the species ML name is later edited, *then* the old order still shows the original name.

---

### M06. Daily fish arrivals

**Purpose.** Record the fish that arrives at the stall each day (from the harbour, auction, wholesaler or own boat) quickly at the counter, so stock, freshness information and cost are correct from the start of the day.

**Features**

| ID | Feature | Release |
|---|---|---|
| M06-F1 | Record an arrival: time, source type, optional supplier name (free text in R1), and lines of product + quantity + optional cost | R1 M |
| M06-F2 | Quantity entry modes: weight in kg, or number of boxes/baskets × average weight, or pieces | R1 M |
| M06-F3 | Cost entry: total lot cost or cost per kg (either; the other is derived). Optional in R1. | R1 M |
| M06-F4 | Creates stock lots with an arrival timestamp (freshness) and ARRIVAL movements | R1 M |
| M06-F5 | "Quick arrival" from the price board: set today's qty and price in one screen | R1 M |
| M06-F6 | Arrival photo (proof of freshness), visible to customers optionally | R1 S |
| M06-F7 | Edit or void an arrival line within the same business day if no stock from it has been sold | R1 M |
| M06-F8 | Link the arrival to a supplier record and purchase bill (M07) | R2 |
| M06-F9 | "Fresh arrival" notification to customers who follow the stall or species | R3 |

**User journey**
1. Early morning, staff open **Arrivals → New arrival**. Source: Harbour / Auction / Wholesaler / Own boat / Fish farm / Other. Supplier name is optional.
2. Add lines: "Ayala — Medium: 2 boxes × ~22 kg = 44.000 kg, lot cost ₹8,800" → ₹200/kg derived.
3. Save. Stock increases, lots get the timestamp 05:45, and the price board highlights products with new stock and no confirmed price.
4. Continue to the price board (M09) to confirm today's prices. Products go online.

**Business rules**
- BR-M06-1 Each arrival line creates one stock lot (product, qty, arrival time, unit cost if known) and one ARRIVAL movement.
- BR-M06-2 Arrival time can't be in the future, and can't be more than 24 h in the past (for backfilling, use an adjustment with `stock.adjust`).
- BR-M06-3 Cost is optional in R1. If absent, the lot cost is "unknown" and profit reports (R2) exclude or flag it.
- BR-M06-4 Editing or voiding an arrival line is allowed only on the same business day and only if nothing from that lot has been consumed. Otherwise use a stock adjustment.
- BR-M06-5 Arrival of a product that is inactive or hidden online doesn't auto-activate it. The user is prompted.
- BR-M06-6 For NET-basis products, arrival quantity is always **gross kg**.
- BR-M06-7 PIECE products can record pieces and an optional total weight.

**Required fields:** arrival time ✔ (default now), source type ✔, supplier name –, lines ✔ ≥ 1: product ✔, quantity ✔ (kg or pieces), box count & avg weight (optional mode), total cost or unit cost –, note –, photo –.

**Validation:**
- Qty > 0 and ≤ 2,000 kg per line (sanity cap, configurable).
- Cost ≥ 0. Unit cost > ₹5,000/kg warns.
- Boxes × average weight is computed to 3 dp.

**Permissions:** `arrivals.record` (create). Edit or void: `arrivals.record` (same user, same day) or `stock.adjust`.

**Error scenarios**

| Code | Scenario | Behaviour |
|---|---|---|
| ARRIVAL_TIME_INVALID | Future, or > 24 h ago | Block |
| LOT_ALREADY_CONSUMED | Edit after a sale from the lot | Block, and suggest an adjustment |
| QTY_OUT_OF_RANGE | Suspicious quantity | Block above the cap |
| PRODUCT_INACTIVE | Arrival for an inactive product | Prompt to activate |

**Acceptance criteria**
- AC-M06-1 *Given* on-hand 0 for Ayala-M, *when* an arrival of 44.000 kg is saved, *then* on-hand = 44.000, an ARRIVAL movement exists, and the lot shows its arrival time.
- AC-M06-2 *Given* a lot with 2 kg already sold, *when* the user edits its quantity, *then* LOT_ALREADY_CONSUMED is returned.
- AC-M06-3 *Given* 2 boxes × 22 kg at ₹8,800 total, *then* the unit cost is stored as ₹200.00/kg.

---

### M07. Supplier and purchase management

**Purpose.** Track where fish comes from, what was paid, and what is still owed to suppliers. This makes cost-based profit and supplier credit possible.

**Release: R2** (R1 captures supplier name as free text on arrivals; see M06).

**Features**

| ID | Feature | Release |
|---|---|---|
| M07-F1 | Supplier master: name, type (boat owner, auctioneer, wholesaler, agent, farm), phone, location, notes, opening balance | R2 |
| M07-F2 | Purchase bill: supplier, date, bill no. (optional), lines (product, qty, rate, amount), other charges (transport, ice, commission, loading) | R2 |
| M07-F3 | A purchase bill creates or links to arrival lots (M06) | R2 |
| M07-F4 | Landed cost: other charges allocated to lines by weight (default) or value | R2 |
| M07-F5 | Supplier payments (cash, UPI, bank) and supplier balance (payables) | R2 |
| M07-F6 | Supplier statement (bills, payments, balance) with CSV/PDF and a WhatsApp share link | R2 |
| M07-F7 | Returns or rejections to the supplier (bad quality) as negative lines | R2 |
| M07-F8 | Supplier price history per species | R3 |
| M07-F9 | Purchase orders / advance booking with suppliers | R3 |

**User journey**
1. Purchases → New purchase → pick or add the supplier.
2. Add lines: Mathi 60.000 kg @ ₹90; Ayala 44.000 kg @ ₹200. Other charges: ice ₹300, transport ₹500.
3. Choose "Create arrivals now" (default). The landed cost per kg is computed.
4. Enter the amount paid now (e.g. ₹5,000 cash). The rest becomes payable.
5. Later: Suppliers → (supplier) → Record payment.

**Business rules**
- BR-M07-1 Supplier balance = opening balance + Σ purchase bills − Σ returns − Σ payments. A positive value means the stall owes the supplier.
- BR-M07-2 Landed unit cost = (line amount + allocated other charges) ÷ quantity. This feeds the lot cost used in profit (M18).
- BR-M07-3 Purchase bills can be edited only until any lot created from them has a consumption. After that, corrections are made by adjustment entries.
- BR-M07-4 Payments can't be edited or deleted, only voided with a reason (audited).
- BR-M07-5 Supplier data is tenant-private.

**Required fields:** supplier name ✔, type ✔, phone –. Purchase: supplier ✔, date ✔, lines ✔ (product ✔, qty ✔, rate or amount ✔), other charges –, paid now –, payment method if paid.

**Validation:** qty > 0, rate ≥ 0, amount = qty × rate ± ₹1 tolerance (when both are entered), date ≤ today and ≥ today − 30 days.

**Permissions:** `suppliers.manage`, `purchases.manage`. Profit-affecting views need `reports.profit.view`.

**Error scenarios:** SUPPLIER_DUPLICATE (same phone), PURCHASE_LOCKED (consumed lots), PAYMENT_EXCEEDS_BALANCE (warning, allowed as an advance), DATE_OUT_OF_RANGE.

**Acceptance criteria**
- AC-M07-1 *Given* a purchase of 60 kg at ₹90 with ₹600 allocated charges, *then* the landed cost is ₹100.00/kg on the created lot.
- AC-M07-2 *Given* bills ₹12,000 and payments ₹5,000, *then* the supplier balance shows ₹7,000 payable.
- AC-M07-3 *Given* a lot from the bill was partially sold, *when* the user edits the bill line, *then* PURCHASE_LOCKED is returned.

---

### M08. Stock and inventory

**Purpose.** Keep one accurate, real-time stock per product shared by walk-in and online channels. This prevents overselling online and makes losses visible. Follows §4.4.

**Features**

| ID | Feature | Release |
|---|---|---|
| M08-F1 | Live stock board: on-hand, reserved, online available, oldest arrival date, today's price, status (in stock / low / sold out online / negative) | R1 M |
| M08-F2 | Immutable stock movement ledger per product, with filters | R1 M |
| M08-F3 | Reservation on online order placement, conversion at finalization, release on cancel/reject/expire | R1 M |
| M08-F4 | "Sold out" one-tap switch (online), and "Hide online" per product | R1 M |
| M08-F5 | Manual adjustment (+/−) with reason (count correction, found stock, data-entry error, returned by customer) | R1 M |
| M08-F6 | Low-stock threshold per product, with an alert | R1 S |
| M08-F7 | Day close: physical count entry, variance posting, day summary (opening, arrivals, sales, wastage, adjustments, closing) | R1 M |
| M08-F8 | Online buffer (kg or %) per product | R1 M |
| M08-F9 | Stock alerts: negative stock, on-hand < reserved, unconfirmed price with stock | R1 M |
| M08-F10 | Carry-forward view: stock older than N days highlighted | R1 M |
| M08-F11 | FIFO lot tracking and lot-level cost (feeds R2 profit) | R1 M (data) / R2 (reports) |
| M08-F12 | Ice/storage location and temperature notes | R3 |
| M08-F13 | Stock transfer between branches | R3 |

**User journey**
1. Staff open the **Stock board** throughout the day. Rows are coloured: green OK, amber low, red sold out or negative.
2. Selling the last fish at the counter → walk-in sale → on-hand 0 → product auto-shows "Sold out online".
3. End of day: **Close day** → enter the physical count per product (with a "skip, no stock" button) → the system shows the variance → classify each variance as wastage (choose a reason) or adjustment → confirm → day summary.

**Business rules:** CR-15 to CR-24 apply, plus:
- BR-M08-1 On-hand is never edited directly. It changes only through movements.
- BR-M08-2 Adjustments above 5 kg or ₹1,000 (configurable) require `stock.adjust`, and the owner is notified.
- BR-M08-3 Day close is once per business day per stall. It can be reopened by the owner within 24 h, which reverses its variance movements and logs the reopen.
- BR-M08-4 Sold-out switch: sets online available to 0 regardless of on-hand. It doesn't affect walk-in. It resets automatically on the next arrival (R1 S) or manually.
- BR-M08-5 Low-stock alert when online available < max(min order qty × 3, threshold).
- BR-M08-6 Reservations older than their order's terminal state are reconciled nightly by a job. Any orphan is released and logged.

**Required fields (adjustment):** product ✔, direction ✔, quantity ✔, reason code ✔, note (✔ if reason = OTHER).
**Required fields (day close):** per product counted qty ✔ (or "not counted"), and a classification per variance ✔.

**Validation:** qty > 0 with 3 dp. A minus adjustment can't take on-hand below −(today's walk-in sales) (sanity). Day-close counts are ≥ 0.

**Permissions:** `stock.view`, `stock.adjust`, `wastage.record` (variance → wastage).

**Error scenarios**

| Code | Scenario | Behaviour |
|---|---|---|
| INSUFFICIENT_STOCK | Online reservation > online available | Order refused, customer sees available qty |
| STOCK_CONFLICT | Concurrent update collision | Retry automatically (up to 3), then report |
| DAY_ALREADY_CLOSED | Second close | Show the summary; reopen needs the owner |
| NEGATIVE_STOCK_WARNING | Walk-in pushes on-hand < 0 | Allowed, with a warning and an alert |

**Acceptance criteria**
- AC-M08-1 *Given* on-hand 5.000, reserved 0, buffer 1.000, *then* online available = 4.000.
- AC-M08-2 *Given* online available 0.800 and a request of 1.000, *when* placing an order, *then* INSUFFICIENT_STOCK and no reservation is created.
- AC-M08-3 *Given* an order reserving 1.000 kg, *when* it is finalized with actual gross 1.060, *then* reserved −1.000, on-hand −1.060, and the movement SALE_ONLINE = 1.060.
- AC-M08-4 *Given* two simultaneous orders for the last 1 kg, *then* exactly one succeeds.
- AC-M08-5 *Given* a system figure of 3.200 and a count of 2.900, *when* the variance is classified as wastage "spoiled", *then* a WASTAGE movement of 0.300 is posted and the closing stock is 2.900.

---

### M09. Daily fish pricing

**Purpose.** Let stalls publish accurate prices every day, and change them during the day, without ever changing what a customer already agreed to pay. Follows §4.5.

**Features**

| ID | Feature | Release |
|---|---|---|
| M09-F1 | **Daily price board**: all active products with yesterday's price, today's price, stock, and status (confirmed / unconfirmed) | R1 M |
| M09-F2 | "Confirm all unchanged" and per-row edit + confirm | R1 M |
| M09-F3 | Intraday price change, effective immediately for new sales and orders | R1 M |
| M09-F4 | Preparation charges edited alongside prices (they change rarely) | R1 M |
| M09-F5 | Price history per product (who, when, old → new) | R1 M |
| M09-F6 | Typo guard: > 50% change needs re-confirmation | R1 M |
| M09-F7 | Printable/shareable "Today's price list" image or PDF (for WhatsApp status or counter display), EN/ML | R1 S |
| M09-F8 | Scheduled price change (e.g. evening clearance from 17:00) | R2 |
| M09-F9 | Price suggestions from cost + target margin | R3 |
| M09-F10 | Market price insights across stalls (anonymized averages per species/district) | R3 |

**User journey**
1. After arrivals, the owner opens the **Price board**, which shows a banner: "6 products not confirmed for today".
2. Mathi: yesterday ₹180 → types 160 → ✔. Ayala-M: unchanged → ✔. Or "Confirm all unchanged".
3. Confirmed products with stock appear online immediately.
4. At 5 PM the owner lowers Ayala-M to ₹200. New online and walk-in prices update. Orders placed earlier keep ₹240.

**Business rules:** CR-25 to CR-30, plus:
- BR-M09-1 The price confirmation is per product per business day. It resets at the start of the business day (00:00 IST).
- BR-M09-2 The price unit follows the billing basis and sale unit (₹/kg gross, ₹/kg net, ₹/piece, ₹/pack). The UI always labels the unit.
- BR-M09-3 Price must be > 0. A price of 0 is not allowed. To stop selling, use sold-out or hide.
- BR-M09-4 Customers browsing see the current price. Carts re-price at checkout (CR-27).
- BR-M09-5 Every price change is audited, and a price change during an open checkout session triggers the acknowledgement prompt.

**Required fields:** product ✔, price ✔ (₹, 2 dp), effective from (default now; future only in R2), reason (optional; required when the change is > 50%).

**Validation:** 0 < price ≤ ₹10,000 per kg/piece (sanity cap, configurable), 2 dp.

**Permissions:** `prices.update`.

**Error scenarios**

| Code | Scenario | Behaviour |
|---|---|---|
| PRICE_CHANGE_CONFIRM_REQUIRED | > 50% change | Second confirmation dialog |
| PRICE_INVALID | ≤ 0 or above the cap | Block |
| PRICE_CHANGED_DURING_CHECKOUT | Customer side | Show old → new and require acknowledgement |

**Acceptance criteria**
- AC-M09-1 *Given* a product with stock but no confirmation today, *then* it isn't listed online and the board shows it as unconfirmed.
- AC-M09-2 *Given* an order placed at ₹240, *when* the price changes to ₹200, *then* the order's estimate, max and final bill still use ₹240.
- AC-M09-3 *Given* the price changes from ₹200 to ₹2,000, *then* PRICE_CHANGE_CONFIRM_REQUIRED is triggered.
- AC-M09-4 *Given* a customer's cart priced at ₹240 and the current price ₹260, *when* they check out, *then* they must acknowledge the new price before placing the order.

---

### M10. Cleaning and cutting options

**Purpose.** Price and estimate fish preparation transparently, so the customer understands **what they pay for** (gross or net) and **what they take home**. Follows §4.3.

**Features**

| ID | Feature | Release |
|---|---|---|
| M10-F1 | Platform preparation styles (super admin): Whole (no cleaning), Cleaned (scales and gut removed), Curry cut, Fry cut / slices, Fillet, Steak, Head removed, Prawns peeled & deveined, Squid rings, Clams shelled, with EN/ML names, descriptions, icons and typical yield | R1 M |
| M10-F2 | Per product: enabled styles, charge type and amount, expected yield %, default style, availability online / walk-in | R1 M |
| M10-F3 | Customer-facing "you pay / you receive" display (CR-09, CR-10) | R1 M |
| M10-F4 | Actual gross and net weight capture at weighing, with actual yield computed | R1 M |
| M10-F5 | Customer cooking note ("medium pieces", "keep head") — free text, never changes price | R1 M |
| M10-F6 | Preparation queue view for cutting staff (orders in PREPARING with style, qty and notes) | R1 S |
| M10-F7 | Yield analytics: expected vs actual per product/style, with suggested updates (CR-13) | R2 |
| M10-F8 | Separate "cleaning only" service for fish bought elsewhere | R3 |

**User journey**
1. **Customer:** picks Ayala-M 1 kg and selects "Curry cut (+₹30/kg)". The card shows "Billed on ~1.000 kg whole fish · you receive ~0.650 kg curry cut".
2. **Stall:** the order moves to PREPARING. The cutter sees "Ayala-M · 1.000 kg · Curry cut · note: medium pieces".
3. The cutter weighs the whole fish (1.060 kg gross), cuts it, and optionally weighs the net (0.690 kg). The weights are entered, and the bill is finalized per CR-38–40.

**Business rules**
- BR-M10-1 Charge types: NONE; PER_KG_GROSS (× gross weight); PER_PIECE (× pieces); FLAT_PER_LINE.
- BR-M10-2 Expected yield is required for every style except Whole (100%). Range 20–100%.
- BR-M10-3 The yield is used for display (GROSS basis) and for reservation and estimate (NET basis). For GROSS basis, the actual yield never changes the bill.
- BR-M10-4 For NET basis, **both** actual gross and actual net weights are required, and net ≤ gross.
- BR-M10-5 An actual yield outside the expected yield ± 15 percentage points triggers a confirmation prompt ("Check weights: yield 85% vs expected 55%").
- BR-M10-6 Cooking notes are visible to staff, are limited to 200 chars, and are not binding. The stall may call the customer.
- BR-M10-7 Cleaning loss (gross − net) is part of the customer's purchase. Trimmings (head, scales, gut) aren't stock and aren't wastage. Disposal of trimmings isn't tracked in R1.
- BR-M10-8 A preparation option disabled after order placement doesn't affect existing orders (snapshot).

**Required fields:** style ✔, charge type ✔, charge amount ✔ (0 if NONE), expected yield ✔, default flag, channel flags. At weighing: actual gross ✔, actual net (✔ for NET basis).

**Validation:** charge ≥ 0. Yield 20–100. Net ≤ gross. Weights > 0 with 3 dp. Exactly one default style per product.

**Permissions:** style master `admin.master_data.manage`. Product preparation settings `catalog.manage`. Charges are also editable with `prices.update`. Weighing `orders.finalize_bill`.

**Error scenarios**

| Code | Scenario | Behaviour |
|---|---|---|
| NET_EXCEEDS_GROSS | Net > gross | Block |
| YIELD_OUT_OF_EXPECTED_RANGE | Unusual yield | Confirmation prompt, then allowed and logged |
| PREPARATION_UNAVAILABLE | Style disabled since the item went into the cart | Customer must reselect at checkout |
| NET_WEIGHT_REQUIRED | NET basis without a net weight | Block |

**Acceptance criteria**
- AC-M10-1 *Given* a GROSS product ₹240/kg with curry cut ₹30/kg at 65%, *when* the customer selects 1 kg, *then* they see an estimate of ₹270 and "receive ~0.650 kg".
- AC-M10-2 *Given* NET prawns at 55%, *when* 0.500 kg net is ordered, *then* 0.909 kg gross is reserved.
- AC-M10-3 *Given* NET basis and an entered net of 1.2 with a gross of 1.0, *then* NET_EXCEEDS_GROSS.
- AC-M10-4 *Given* GROSS basis, *when* the actual net yield is 58% instead of 65%, *then* the bill doesn't change.

---

### M11. Walk-in sales (counter / POS)

**Purpose.** Let the stall bill counter customers in seconds using the same products, prices and stock as online. This keeps stock correct and gives the owner full daily sales.

**Features**

| ID | Feature | Release |
|---|---|---|
| M11-F1 | Fast sale screen: product tiles (favourites first), weight entry (kg/g keypad), preparation, line total; multiple lines | R1 M |
| M11-F2 | Current price auto-applied. Override or discount with permission (bargaining). | R1 M |
| M11-F3 | Payment: cash (amount tendered → change), UPI (show dynamic UPI QR with amount; staff confirm receipt), split cash + UPI | R1 M |
| M11-F4 | Optional customer: pick or add a stall customer (name + phone) | R1 M |
| M11-F5 | Receipt: on-screen, print (browser print / Bluetooth thermal printer via the OS), share link via WhatsApp share sheet | R1 M (screen/share) / R2 (thermal) |
| M11-F6 | Void a sale (same business day, reason, permission). Reverses stock. | R1 M |
| M11-F7 | Sale on **credit** for approved credit customers (M14) | R2 |
| M11-F8 | Hold/park a sale and resume (customer waiting for cleaning) | R1 S |
| M11-F9 | Daily walk-in summary by payment method and staff | R1 M |
| M11-F10 | Bluetooth weighing-scale integration | R3 |
| M11-F11 | Offline mode with later sync | R3 |

**User journey**
1. A customer asks for 1.5 kg Mathi, cleaned. Staff tap **Mathi** → enter `1.520` on the scale keypad → choose "Cleaned (+₹20/kg)" → line ₹243.20 + ₹30.40.
2. The customer bargains. Staff with override permission set ₹150/kg (from ₹160) → reason "regular customer".
3. Add more lines or tap **Charge** → 1.520 × 150 + 30.40 = ₹258.40 → total ₹258 (rounded) → **UPI** → a QR with ₹258 is displayed → the customer pays → staff tap "Received", with an optional UTR.
4. Receipt shown or shared. Stock deducted. The sale appears in today's summary.

**Business rules**
- BR-M11-1 Walk-in line = actual weight (or pieces) × applicable price + preparation charge (CR-43). There is no tolerance and no estimate.
- BR-M11-2 Walk-in sales use the **current** price even if unconfirmed today (with a warning banner). Products with `sell_walkin = false` aren't shown.
- BR-M11-3 Stock is deducted immediately (SALE_WALKIN, gross qty). It is never blocked by stock (CR-19).
- BR-M11-4 Price override or discount requires `walkin.price_override`. It is logged with the original price. A line discount > 30% (configurable) needs owner permission.
- BR-M11-5 A sale is complete only when payment equals the total (cash + UPI), or the remainder is put on credit (R2). An unpaid walk-in sale can't be saved in R1, except as a "parked" sale.
- BR-M11-6 Voids: same business day only, require `sales.void` and a reason, reverse stock and payments, and are audited. After the day closes, voids aren't possible; use a refund (M16).
- BR-M11-7 Receipt numbers are sequential per stall per financial year (prefix `W`), gapless. Voided receipts keep their number, marked VOID.
- BR-M11-8 Idempotency: each sale has a client-generated key, so double taps or network retries never create duplicate sales.

**Required fields:** lines ✔ (product ✔, qty ✔, preparation ✔ (default), unit price ✔ (auto)), payment(s) ✔ (method ✔, amount ✔, UTR –), customer –, note –.

**Validation:** qty > 0 with 3 dp (KG) or an integer (pieces). Price > 0. Σ payments = total (± ₹0 after rounding). Cash tendered ≥ cash portion. UTR 12 digits if entered.

**Permissions:** `walkin.sell`, `walkin.price_override`, `sales.void`, `credit.sell` (R2).

**Error scenarios**

| Code | Scenario | Behaviour |
|---|---|---|
| PAYMENT_MISMATCH | Payments ≠ total | Block, showing the difference |
| OVERRIDE_NOT_PERMITTED | No override permission | Request owner approval (R2: owner PIN) |
| VOID_WINDOW_CLOSED | Voiding after day close | Suggest a refund |
| NEGATIVE_STOCK_WARNING | Sale exceeds system stock | Warn, allow, alert |
| DUPLICATE_SUBMISSION | Same idempotency key | Return the original sale |
| NETWORK_FAILURE | Offline during save | Keep the input, retry, never lose the sale |

**Acceptance criteria**
- AC-M11-1 *Given* Mathi ₹160/kg and cleaning ₹20/kg, *when* selling 1.520 kg cleaned, *then* line = ₹243.20 + ₹30.40 = ₹273.60, and the total is ₹274 with a rounding line of +₹0.40.
- AC-M11-2 *Given* a completed sale, *then* on-hand reduces by 1.520 kg and a SALE_WALKIN movement exists.
- AC-M11-3 *Given* an employee without override permission, *when* they change the unit price, *then* the field is read-only and the API rejects the change with 403.
- AC-M11-4 *Given* the same sale submitted twice with one idempotency key, *then* only one sale exists.
- AC-M11-5 *Given* a voided sale, *then* stock is restored, payments are reversed, and the receipt shows VOID.

---

### M12. Online orders

**Purpose.** Let customers discover serviceable stalls, compare, and order with a clear estimate, then receive a fair final bill based on actual weight. Follows §4.6–4.8.

**Features**

| ID | Feature | Release |
|---|---|---|
| M12-F1 | Location selection: GPS, map pin, saved address | R1 M |
| M12-F2 | Marketplace: serviceable stalls (approved, active, within radius), distance, open status, delivery fee, minimum order, rating (R2) | R1 M |
| M12-F3 | Species search (EN/ML/aliases), category filter, open now, pickup/delivery | R1 M |
| M12-F4 | **Compare**: for a species and quantity, each serviceable stall's price, preparation charge, delivery fee, estimated total, arrival time, availability | R1 M |
| M12-F5 | Stall page with today's available products (confirmed price + stock + online age) | R1 M |
| M12-F6 | Single-stall cart, quantity steps, preparation selection, cooking note | R1 M |
| M12-F7 | Checkout: fulfilment mode, address, payment method (Cash/UPI at handover), estimate breakdown, approved max, policy acceptance | R1 M |
| M12-F8 | Stall order queue with sound alert, accept/reject, timers | R1 M |
| M12-F9 | Weighing and finalization screen per line (CR-38–40), with cap/adjust/request approval/phone approval | R1 M |
| M12-F10 | Customer order tracking timeline, estimated vs final comparison, approval prompt | R1 M |
| M12-F11 | Cancellation per §4.6 | R1 M |
| M12-F12 | Order history, reorder (re-priced at current prices) | R1 M (history) / R1 S (reorder) |
| M12-F13 | Pickup code (4-digit) to verify handover | R1 M |
| M12-F14 | Scheduled orders / time slots, pre-orders for tomorrow's catch | R2 |
| M12-F15 | Substitution with customer consent | R3 |
| M12-F16 | Prepaid online payment (gateway) | R3 (requires owner approval) |

**User journey (customer)**
1. Opens the app and allows location (or drops a pin). Sees 4 nearby stalls with distance and delivery fee.
2. Searches "Ayala" → Compare → enters 1 kg curry cut → sees 3 stalls with their estimates: ₹300 / ₹318 / ₹290 + delivery.
3. Picks a stall, adds to the cart, and adds Mathi 1 kg cleaned.
4. Checkout → Delivery → address → payment "Cash/UPI on delivery" → sees **Estimated ₹480 · You agree to pay up to ₹525 based on actual weight** → ticks the agreement → Place order.
   - Calculation: Ayala ₹270 + Mathi 1 kg cleaned (₹160 + ₹20) ₹180 + delivery ₹30 = ₹480. Max = 450 × 1.10 + 30 = ₹525.
5. Tracking: Accepted (2 min) → Preparing → **Final bill ₹492** (estimated ₹480) → Out for delivery → Delivered → pays ₹492 by UPI.
   - Alternative: if the final bill would be ₹540 (> ₹525), the customer gets "Approve new total ₹540?" and approves or rejects.

**User journey (stall)**
1. A new order chimes. Staff see the items, distance and customer flag (new / unverified) → **Accept**.
2. Tap **Start preparing**.
3. For each line, enter the actual gross weight (and net if required). The system shows the line final, the total vs approved max, and the action needed if it is exceeded.
4. Finalize → the customer is notified.
5. Pickup: **Ready** → the customer shows the pickup code → **Handed over** + record payment. Delivery: **Out for delivery** (assign a staff member) → **Delivered** + record payment.

**Business rules:** CR-16–CR-20 (stock), CR-26–CR-27 (prices), CR-31–CR-43 (cancellation, billing), plus:
- BR-M12-1 The cart contains products from one stall only.
- BR-M12-2 Placement-time server validation:
  - stall ACTIVE and open, before the last order time
  - fulfilment allowed and serviceable
  - price confirmed today
  - stock (online available) sufficient
  - quantity within min/step/max
  - minimum order met
  - customer not blocked
  - new-customer limits respected (BR-M13-4)
- BR-M12-3 The order number is unique per stall: `{STALLCODE}-{YYMMDD}-{seq}`.
- BR-M12-4 Only one active approval request per order at a time. A new request supersedes the old one.
- BR-M12-5 Payment is collected at handover against the **final** bill (R1). No prepayment.
- BR-M12-6 Pickup orders must show the pickup code at handover. Staff may override with a reason (e.g. a family member collecting).
- BR-M12-7 The customer's phone is visible to the stall while the order is non-terminal and for 24 h after. After that it is masked.
- BR-M12-8 Delivery address and distance are snapshotted. The customer can't change the address after acceptance (they call the stall; the stall may edit with a reason in R2).

**Required fields (checkout):** fulfilment mode ✔, address ✔ (delivery: contact name, phone, line 1, landmark, pin location), payment method ✔, policy acceptance ✔, note –.

**Validation:**
- Quantities per product rules.
- The address pin is within the stall radius.
- Contact phone is valid.
- Note ≤ 200 chars.
- Idempotency key per checkout.

**Permissions:**
- Customer (own orders only).
- Stall: `orders.view`, `orders.accept_reject`, `orders.process`, `orders.finalize_bill`, `orders.cancel`, `orders.deliver`.

**Error scenarios**

| Code | Scenario | Behaviour |
|---|---|---|
| STALL_CLOSED / STALL_UNAVAILABLE | Closed or suspended at checkout | Block, show the next opening |
| NOT_SERVICEABLE | Address outside the radius | Offer pickup or another stall |
| INSUFFICIENT_STOCK | Stock changed | Show the available qty and let the customer adjust |
| PRICE_CHANGED_DURING_CHECKOUT | Price updated | Re-acknowledge |
| MIN_ORDER_NOT_MET | Below the minimum | Show the shortfall |
| ORDER_LIMIT_NEW_CUSTOMER | New-customer limits | Explain the limits |
| CUSTOMER_BLOCKED | Blocked by the stall | Generic "this stall can't accept your order" |
| INVALID_TRANSITION | e.g. finalizing a cancelled order | Refresh the order |
| APPROVAL_REQUIRED | Final > max without action | Block finalization until an action is chosen |
| CONCURRENT_UPDATE | Another staff member changed the order | Reload and retry |

**Acceptance criteria**
- AC-M12-1 *Given* a stall with a 5 km radius and a customer at 6.2 km, *then* delivery isn't offered for that stall and pickup is offered if enabled.
- AC-M12-2 *Given* a placed order not accepted in 15 min, *then* the status is EXPIRED, the reservation is released, and the customer is notified.
- AC-M12-3 *Given* approved max ₹327 and a computed final of ₹348.60, *when* staff tap Finalize, *then* the system requires Cap / Adjust / Request approval / Phone approval.
- AC-M12-4 *Given* a request for approval with no reply in 15 min, *then* the approval is marked EXPIRED and the stall can only cap, adjust or cancel.
- AC-M12-5 *Given* an order in PREPARING, *when* the customer tries to cancel in the app, *then* the action isn't available and "Call the stall" is shown.
- AC-M12-6 *Given* a finalized order, *when* the customer views it, *then* the estimated and final amounts and per-line weights are displayed side by side.
- AC-M12-7 *Given* a compare for "Ayala 1 kg curry cut", *then* only serviceable stalls with a confirmed price and sufficient online stock are listed, sorted by estimated total by default.

---

### M13. Customer management

**Purpose.** Manage platform customer accounts, and give each stall a private customer list (online and walk-in) for service, credit and abuse prevention.

**Features**

| ID | Feature | Release |
|---|---|---|
| M13-F1 | Customer self-registration (mobile + password + name + language; email optional), login, profile, password change | R1 M |
| M13-F2 | Saved addresses with map pins (up to 10) | R1 M |
| M13-F3 | Account deletion request (anonymization, retained financial records) | R1 M |
| M13-F4 | Stall customer list: auto-created from online orders, manually added walk-in customers (name, phone, type: household / hotel / restaurant / caterer / other) | R1 M |
| M13-F5 | Stall customer profile: order and sale history, total spend, last visit, notes, tags | R1 M |
| M13-F6 | Block or unblock a customer from ordering at this stall | R1 M |
| M13-F7 | New-customer safeguards (limits for unverified or first-time customers) | R1 M |
| M13-F8 | Platform-level fraud flags (repeated no-shows across stalls) visible to the super admin | R1 M |
| M13-F9 | Follow stall / favourite species | R2 |
| M13-F10 | Customer segments and broadcast offers | R3 |
| M13-F11 | Phone OTP verification | R3 (cost approval needed) |

**User journey**
- **Customer:** registers, saves a "Home" address with a pin, orders, and views history.
- **Stall:** Customers → search "Rajan" → sees the history, adds the note "prefers medium pieces" and the tag "Hotel".

**Business rules**
- BR-M13-1 A **platform customer** is a global identity. A **stall customer** is a tenant-owned record, optionally linked to a platform customer.
- BR-M13-2 A stall sees only its own stall-customer records and its own orders with a platform customer. It never sees that customer's other stalls or orders.
- BR-M13-3 Walk-in customers added by the stall are stall data. The stall must have the customer's consent (UI reminder). They aren't platform accounts and can't log in.
- BR-M13-4 New-customer limits (configurable):
  - A customer with no completed orders may have ≤ 2 active orders and ≤ ₹2,000 per order.
  - After 3 completed orders, the platform limits are lifted.
- BR-M13-5 A customer with ≥ 3 NO_SHOW orders in 30 days is flagged to the super admin, who can suspend the account.
- BR-M13-6 Account deletion anonymizes name, phone, email and addresses. Orders and payments are retained with anonymized references (subject to legal review).
- BR-M13-7 A stall customer phone is unique within the tenant.

**Required fields:**
- Platform customer: name ✔, mobile ✔, password ✔, language ✔, consent ✔, email –.
- Address: label, contact name ✔, contact phone ✔, line 1 ✔, landmark –, locality ✔, PIN ✔, pin location ✔.
- Stall customer: name ✔, phone –, type ✔, notes –, tags –.

**Validation:** as M01 for phone, PIN and email. Address pin within Kerala (R1). Notes ≤ 500 chars.

**Permissions:** customer (own data). Stall: `customers.view`, `customers.manage`. Super admin: `admin.users.*`.

**Error scenarios:** ACCOUNT_EXISTS, ADDRESS_LIMIT_REACHED, CUSTOMER_DUPLICATE (same phone in the stall list → merge offered), CUSTOMER_HAS_OPEN_ORDERS (deletion blocked until orders are closed), ACCOUNT_SUSPENDED.

**Acceptance criteria**
- AC-M13-1 *Given* stall A and stall B both served customer C, *when* stall A views C, *then* only stall A's orders are visible.
- AC-M13-2 *Given* a new customer with 2 active orders, *when* placing a third, *then* ORDER_LIMIT_NEW_CUSTOMER.
- AC-M13-3 *Given* stall A blocks C, *then* C can still order from stall B.
- AC-M13-4 *Given* an account deletion, *then* the user's personal data is anonymized, past orders remain in stall reports, and the user can't log in.

---

### M14. Customer credit management

**Purpose.** Digitize the traditional credit book ("pattu"): trusted regular customers (households, hotels, restaurants) buy now and settle periodically, within limits, with clear balances and reminders.

**Release: R2.** The data model and walk-in payment design must accommodate it from R1.

**Features**

| ID | Feature | Release |
|---|---|---|
| M14-F1 | Enable credit per stall customer, with a credit limit and settlement cycle (weekly / fortnightly / monthly / none) | R2 |
| M14-F2 | Walk-in sale on credit (full or partial: e.g. ₹200 cash + ₹800 credit) | R2 |
| M14-F3 | Online orders on credit for linked credit customers ("Pay later — stall account") | R2 S |
| M14-F4 | Credit ledger per customer: sales, repayments, adjustments, running balance | R2 |
| M14-F5 | Record repayments (cash, UPI) with a receipt | R2 |
| M14-F6 | Aging report (0–7, 8–30, 31–60, > 60 days) and total receivables | R2 |
| M14-F7 | Statement share via WhatsApp link / PDF; payment reminder message template (EN/ML) | R2 |
| M14-F8 | Owner write-off with reason (bad debt) | R2 |
| M14-F9 | Automated reminders (SMS/WhatsApp) | R3 (cost approval) |
| M14-F10 | Interest or late fees | Not planned |

**User journey**
1. The owner opens a stall customer (Hotel Sagara) → Enable credit → limit ₹20,000, cycle weekly.
2. At the counter: sale ₹3,450 → payment **Credit** → the balance becomes ₹15,200 (limit check passes).
3. On Saturday: Credit → Hotel Sagara → statement → share via WhatsApp.
4. Hotel pays ₹10,000 UPI → Record repayment → the balance becomes ₹5,200.

**Business rules**
- BR-M14-1 Balance = Σ credit sales − Σ repayments − Σ write-offs ± adjustments. It is never edited directly.
- BR-M14-2 A credit sale is allowed only if (balance + sale credit portion) ≤ limit. The owner can override once with a reason (audited).
- BR-M14-3 A customer with an overdue balance (past cycle + 7 days grace, configurable) is blocked from new credit until they pay. Cash/UPI sales remain allowed.
- BR-M14-4 Repayments are allocated to the oldest outstanding sales first (FIFO) for aging.
- BR-M14-5 A voided credit sale reverses its ledger entry. A refund on a credit sale reduces the balance instead of paying out cash.
- BR-M14-6 Only the owner (`credit.manage`) sets limits and writes off. `credit.sell` and `credit.collect` are grantable.
- BR-M14-7 Credit is tenant-private and never visible to other stalls or the customer's platform account (except M14-F3 statements for linked customers, R2 S).

**Required fields:** credit_enabled ✔, credit_limit ✔ (₹), cycle ✔, contact phone ✔ (for credit customers). Repayment: amount ✔, method ✔, date ✔, reference –.

**Validation:** limit 0–₹10,00,000. Repayment > 0 and ≤ balance + ₹10,000 (allows an advance, with a warning).

**Permissions:** `credit.sell`, `credit.collect`, `credit.manage`.

**Error scenarios:** CREDIT_NOT_ENABLED, CREDIT_LIMIT_EXCEEDED (override path), CREDIT_OVERDUE_BLOCKED, CREDIT_CUSTOMER_PHONE_REQUIRED.

**Acceptance criteria**
- AC-M14-1 *Given* limit ₹20,000 and balance ₹18,000, *when* a ₹3,000 credit sale is attempted, *then* CREDIT_LIMIT_EXCEEDED, unless the owner overrides with a reason.
- AC-M14-2 *Given* sales of ₹5,000 (day 1) and ₹3,000 (day 10) and a repayment of ₹6,000, *then* aging shows ₹2,000 from day 10.
- AC-M14-3 *Given* a voided credit sale, *then* the balance decreases by its credit portion.

---

### M15. Pickup and delivery

**Purpose.** Run fulfilment reliably with each stall's own pickup counter and delivery staff, with clear service areas and fair charges.

**Features**

| ID | Feature | Release |
|---|---|---|
| M15-F1 | Serviceability by straight-line distance from the stall pin (radius per stall, platform cap) | R1 M |
| M15-F2 | Distance-band delivery fees, free-delivery threshold, minimum order | R1 M |
| M15-F3 | Delivery hours and last order time (can differ from stall hours) | R1 M |
| M15-F4 | Estimated ready/delivery time shown to the customer (stall-configured prep minutes + delivery minutes per km) | R1 M |
| M15-F5 | Assign delivery to an employee (with `orders.deliver`); delivery list for that employee | R1 M |
| M15-F6 | Delivery employee view: address, map link (opens the phone's map app), call customer, amount to collect, mark delivered / failed | R1 M |
| M15-F7 | Pickup: ready notification, pickup code verification, pickup hold window, no-show | R1 M |
| M15-F8 | Failed delivery reasons and handling | R1 M |
| M15-F9 | Delivery batching (multiple orders per trip) | R2 |
| M15-F10 | Live rider location tracking | R3 |
| M15-F11 | Road-distance pricing (routing engine) | R3 (cost decision) |
| M15-F12 | Third-party delivery partners | R3 |

**User journey (delivery)**
1. The order is finalized. The staff member taps **Out for delivery** and assigns Suresh. The customer is notified, with the amount due.
2. Suresh opens "My deliveries", taps the map link, and calls the customer if needed.
3. At the door the customer pays ₹492 by cash or UPI (the stall QR shows the amount). Suresh taps **Delivered** + payment method + UTR (optional). The order becomes COMPLETED.
4. If the customer is unreachable after 2 calls and 10 min, Suresh taps **Delivery failed** with the reason. The order becomes NO_SHOW and the fish returns to stock or is recorded as wastage (staff choose).

**Business rules**
- BR-M15-1 Distance is the great-circle distance between the stall pin and the address pin, rounded to 0.1 km.
- BR-M15-2 The delivery fee is determined at placement and never changes with the final bill (even if the final subtotal drops below the free-delivery threshold).
- BR-M15-3 Pickup orders have no delivery fee. The minimum order for pickup applies only if the stall sets it.
- BR-M15-4 Pickup hold: if not collected within `pickup_hold_hours` after READY, the stall may mark NO_SHOW. The fish is restocked (if still fit) or recorded as wastage.
- BR-M15-5 On NO_SHOW or failed delivery, the stock decision is mandatory: return to stock (ADJUSTMENT_PLUS with the order reference) or wastage.
- BR-M15-6 Delivery employees see only the orders assigned to them, and the customer phone only while the order is active.
- BR-M15-7 The customer is notified at Out for delivery, Delivered and Failed.
- BR-M15-8 The stall may hand over to a family member if the code is given or overridden with a reason.

**Required fields:** delivery assignment (employee ✔), failure reason ✔ (CUSTOMER_UNREACHABLE, ADDRESS_NOT_FOUND, REFUSED, OTHER) + note, stock decision ✔ on failure/no-show.

**Validation:** assignee must have `orders.deliver` and be active. Pickup code is 4 digits.

**Permissions:** `orders.process`, `orders.deliver`, `stall.settings.manage` (delivery settings).

**Error scenarios:** NOT_SERVICEABLE, DELIVERY_CLOSED (outside delivery hours), INVALID_PICKUP_CODE, ASSIGNEE_NOT_PERMITTED, STOCK_DECISION_REQUIRED.

**Acceptance criteria**
- AC-M15-1 *Given* bands 0–3 ₹20, 3–6 ₹40 and a distance of 3.0 km, *then* the fee is ₹20 (upper bound inclusive in the lower band). At 3.1 km it is ₹40.
- AC-M15-2 *Given* a free-delivery threshold of ₹500, an estimated subtotal of ₹520 (fee waived) and a final subtotal of ₹480, *then* the delivery fee stays ₹0.
- AC-M15-3 *Given* a failed delivery, *when* staff mark it failed without a stock decision, *then* STOCK_DECISION_REQUIRED.
- AC-M15-4 *Given* the wrong pickup code, *then* handover is blocked unless overridden with a reason by staff with `orders.process`.

---

### M16. Payment and refund management

**Purpose.** Record every rupee received and returned, for online orders and walk-in sales, with manual confirmation now and a clean path to a payment gateway later.

**Features**

| ID | Feature | Release |
|---|---|---|
| M16-F1 | Methods: CASH, UPI_DIRECT (stall's own UPI), CREDIT (R2), GATEWAY (R3) | R1 M |
| M16-F2 | Dynamic UPI QR / deep link with payee, amount and order reference (`upi://pay?...`), free, no gateway | R1 M |
| M16-F3 | Record payment: method, amount, UTR (UPI), received by, time; split payments | R1 M |
| M16-F4 | Payment status: UNPAID, PARTIALLY_PAID, PAID, PARTIALLY_REFUNDED, REFUNDED | R1 M |
| M16-F5 | Refunds: amount, method (cash/UPI), reference, reason, linked issue | R1 M |
| M16-F6 | Order issues (complaints) by customers within the complaint window, with photos; stall resolution (refund / replacement / rejected) | R1 M |
| M16-F7 | Cash drawer summary: expected cash by staff/day (sales − refunds − cash expenses) | R1 S |
| M16-F8 | Payment reconciliation report (UPI references for bank statement matching) | R1 S |
| M16-F9 | Payment gateway integration (e.g. Razorpay): prepaid orders, webhooks, automated refunds | R3 (owner approval) |

**User journey (refund via issue)**
1. A customer raises an issue 2 h after delivery: "Fish not fresh" + photo.
2. The stall is notified and reviews it. Resolution: **Partial refund ₹150** via UPI → enters the UTR. The order payment status becomes PARTIALLY_REFUNDED, and the customer is notified.
3. The super admin can see the issue and resolution in dispute monitoring.

**Business rules**
- BR-M16-1 Online orders are paid at handover against the final bill (R1). Recording a payment before BILL_FINALIZED is not allowed.
- BR-M16-2 Σ payments ≤ final total (online) or = total (walk-in). Overpayment must be returned as change, not recorded as payment.
- BR-M16-3 Σ refunds ≤ Σ payments (net of earlier refunds). For credit sales, refunds reduce the credit balance (M14).
- BR-M16-4 Payments and refunds are immutable. Corrections are VOID + new entry, with a reason (audited). Voiding requires `payments.refund`.
- BR-M16-5 The complaint window is 6 h after COMPLETED (configurable). One open issue per order. Up to 3 photos.
- BR-M16-6 The stall must respond to an issue within 24 h. Unresolved issues are escalated to the super admin's view (the admin doesn't adjudicate in R1).
- BR-M16-7 UPI receipt is confirmed manually by staff (they check their UPI app). The system never claims automatic UPI verification in R1.
- BR-M16-8 FishConnect never holds customer funds in R1 (all money goes directly to stalls).

**Required fields:** payment: method ✔, amount ✔, UTR (–; recommended), received_by (auto). Refund: amount ✔, method ✔, reason code ✔ (QUALITY, SHORT_WEIGHT, WRONG_ITEM, ORDER_CANCELLED, OVERCHARGE, OTHER), reference –, note –. Issue: type ✔, description ✔ (≥ 10 chars), photos –.

**Validation:** amount > 0 with 2 dp. UTR `^\d{12}$` if provided. A refund can't exceed the refundable amount.

**Permissions:** `payments.record`, `payments.refund`. Customer: raise an issue on own orders.

**Error scenarios:** PAYMENT_BEFORE_FINAL, PAYMENT_EXCEEDS_DUE, REFUND_EXCEEDS_PAID, ISSUE_WINDOW_CLOSED, ISSUE_ALREADY_OPEN, DUPLICATE_UTR (warning, same UTR already used at this stall).

**Acceptance criteria**
- AC-M16-1 *Given* a final bill of ₹492, *when* recording ₹300 cash + ₹192 UPI, *then* the status is PAID.
- AC-M16-2 *Given* ₹492 paid, *when* refunding ₹600, *then* REFUND_EXCEEDS_PAID.
- AC-M16-3 *Given* an order completed 7 h ago, *when* the customer raises an issue, *then* ISSUE_WINDOW_CLOSED.
- AC-M16-4 *Given* a payment recorded in error, *when* voided with a reason, *then* the original remains visible as VOID and the status recomputes.

---

### M17. Expenses and wastage

**Purpose.** Capture daily running costs and fish losses so that owners see true profitability and can reduce waste.

**Features**

| ID | Feature | Release |
|---|---|---|
| M17-F1 | Expense entry: date, category, amount, payment method, paid to, note, receipt photo | R1 M |
| M17-F2 | Expense categories (platform defaults + stall custom): Ice, Transport/Fuel, Labour/Wages, Rent, Electricity, Water, Market/Panchayat fees, Packaging, Delivery, Equipment/Maintenance, Phone/Internet, Miscellaneous | R1 M |
| M17-F3 | Recurring expense templates (rent monthly) | R2 |
| M17-F4 | Wastage entry: product, qty (kg/pcs), reason, note, photo; deducts stock | R1 M |
| M17-F5 | Wastage reasons: SPOILED, UNSOLD_DISCARDED, DAMAGED_IN_TRANSIT, RETURNED_UNFIT (from no-show/failed delivery), CUSTOMER_RETURN_UNFIT, DAY_CLOSE_VARIANCE, THEFT_MISSING, OTHER | R1 M |
| M17-F6 | Wastage valuation at lot cost (when known) | R1 M (data) / R2 (reports) |
| M17-F7 | Conversion: unsold fresh fish → dried fish product (stock transfer between products) | R3 |
| M17-F8 | Wastage alerts (wastage > X% of arrivals in a week) | R2 |

**User journey**
1. 8 PM: 1.2 kg Kilimeen smells off → Wastage → Kilimeen, 1.200 kg, SPOILED, photo → Save → stock reduced.
2. Expense → Ice ₹300 cash, Transport ₹500 UPI.

**Business rules**
- BR-M17-1 Wastage always posts a WASTAGE stock movement (CR-15). Cleaning loss is never wastage (CR-12).
- BR-M17-2 Wastage of more than 5 kg or ₹1,000 in a single entry notifies the owner.
- BR-M17-3 The wastage cost = qty × FIFO lot cost (unknown if the lot cost is unknown).
- BR-M17-4 Expenses can be edited within 7 days by the creator (or anytime by the owner). All edits are audited. Deletion is a soft-delete with a reason.
- BR-M17-5 Cash expenses reduce the expected cash in the cash summary (M16-F7).
- BR-M17-6 Expenses dated in the future aren't allowed. Backdating is allowed up to 60 days.

**Required fields:** expense: date ✔, category ✔, amount ✔, method ✔, note (✔ if Misc.), photo –. Wastage: product ✔, qty ✔, reason ✔, note (✔ if OTHER/THEFT_MISSING), photo –.

**Validation:** amount > 0 and ≤ ₹5,00,000. Qty > 0 with 3 dp. Wastage qty > on-hand gives a warning (allowed, with an alert).

**Permissions:** `expenses.manage`, `wastage.record`.

**Error scenarios:** EXPENSE_DATE_INVALID, EXPENSE_LOCKED (edit after 7 days by a non-owner), WASTAGE_EXCEEDS_STOCK (warning), REASON_NOTE_REQUIRED.

**Acceptance criteria**
- AC-M17-1 *Given* on-hand 3.000 kg, *when* recording 1.200 kg wastage, *then* on-hand becomes 1.800 and a WASTAGE movement exists with the reason.
- AC-M17-2 *Given* a lot cost of ₹250/kg, *then* the 1.200 kg wastage is valued at ₹300.
- AC-M17-3 *Given* an employee-created expense 8 days old, *when* the employee edits it, *then* EXPENSE_LOCKED.

---

### M18. Sales and profit reports

**Purpose.** Give owners a simple, trustworthy daily picture (sales, collections, stock, wastage), and later true profit, on a phone screen.

**Features**

| ID | Feature | Release |
|---|---|---|
| M18-F1 | **Today dashboard**: sales (online + walk-in), orders by status, collections by method, pending payments, top products, stock alerts, wastage | R1 M |
| M18-F2 | Daily sales report: by channel, product (kg/pcs, amount), payment method, staff | R1 M |
| M18-F3 | Stock movement report: opening, arrivals, walk-in sold, online sold, wastage, adjustments, closing per product per day | R1 M |
| M18-F4 | Wastage report by product, reason and value | R1 M |
| M18-F5 | Expense report by category | R1 M |
| M18-F6 | Online order performance: acceptance time, rejection/cancel/no-show rates, estimate vs final variance | R1 S |
| M18-F7 | Date-range selection, CSV export | R1 S |
| M18-F8 | **Profit report**: revenue, COGS (lot cost), wastage cost, gross margin, expenses, net profit by day/week/month and per product | R2 |
| M18-F9 | Yield report (M10-F7) | R2 |
| M18-F10 | Credit receivables and supplier payables summary | R2 |
| M18-F11 | PDF export, scheduled email of the daily summary | R2 |
| M18-F12 | Comparisons and trends (week over week, seasonal) | R3 |

**Formulas (normative)**
- Fish sales = Σ item amounts (final for online; actual for walk-in) − discounts.
- Preparation income = Σ preparation charges.
- Delivery income = Σ delivery fees on completed orders.
- Revenue = fish sales + preparation income + delivery income − refunds.
- COGS = Σ (gross kg sold × FIFO lot unit cost), from SALE_* movements.
- Wastage cost = Σ (wastage kg × lot cost).
- Gross profit = revenue − COGS − wastage cost.
- Net profit = gross profit − expenses.
- Lines with unknown cost are excluded from COGS and the report shows "X kg sold with unknown cost". Profit is then marked **incomplete**.
- Sales are recognized at **completion** (online) or sale time (walk-in), in IST business days. Cancelled and voided transactions are excluded.

**User journey:** the owner opens **Reports → Today**, sees ₹18,450 sales (walk-in ₹14,200, online ₹4,250), cash ₹9,800 and UPI ₹8,650, wastage 1.2 kg (₹300), then taps any tile to drill into transactions.

**Business rules**
- BR-M18-1 Reports read only immutable records (movements, sales, payments). Numbers for a closed day never change except through explicit later entries (refunds dated when made).
- BR-M18-2 Profit (cost-based) figures require `reports.profit.view` (owner by default).
- BR-M18-3 All amounts are in INR with Indian formatting. Weights in kg with 3 dp. Dates in IST.
- BR-M18-4 Reports are tenant-scoped. The super admin sees platform aggregates only (M21), not stall profit, unless support access is invoked (audited).

**Required inputs:** date or date range ✔, filters (product, channel, staff, payment method) –.

**Validation:** date range ≤ 366 days, start ≤ end.

**Permissions:** `reports.sales.view`, `reports.profit.view`.

**Error scenarios:** RANGE_TOO_LARGE, NO_DATA (empty state, not an error), PROFIT_INCOMPLETE (banner).

**Acceptance criteria**
- AC-M18-1 *Given* walk-in sales of ₹14,200 and completed online orders of ₹4,250 today, *then* today's sales = ₹18,450.
- AC-M18-2 *Given* opening 10 kg, arrivals 40, walk-in 30, online 8, wastage 1.2, adjustment −0.3, *then* closing = 10.5 kg.
- AC-M18-3 *Given* an employee without `reports.profit.view`, *then* the cost and profit fields aren't returned by the API.
- AC-M18-4 *Given* a cancelled order, *then* it doesn't contribute to sales.

---

### M19. Notifications

**Purpose.** Tell the right person about the right event at the right time, in their language, at no recurring cost in R1.

**Channels:** R1: **in-app** (bell + list + polling) and **email** (where verified). Browser push notifications R2 (PWA). SMS/WhatsApp R3 (cost approval).

**Event matrix (R1)**

| Event | Customer | Stall (who) | Super admin | Channel |
|---|---|---|---|---|
| Registration submitted | – | Owner (confirmation) | ✔ queue | in-app, email |
| Stall approved / rejected / changes requested / suspended | – | Owner | – | in-app, email |
| New online order | – | `orders.view` holders (sound + badge) | – | in-app |
| Order accepted / rejected / expired | ✔ | – | – | in-app, email |
| Bill finalized (estimated vs final) | ✔ | – | – | in-app, email |
| Approval requested | ✔ (urgent) | – | – | in-app, email |
| Approval approved / rejected / expired | – | Handling staff | – | in-app |
| Phone approval recorded | ✔ | – | – | in-app, email |
| Ready for pickup / Out for delivery / Delivered / Failed | ✔ | – | – | in-app |
| Cancelled (by either side) | ✔ | ✔ | – | in-app, email |
| Order issue raised / resolved | ✔ (resolved) | Owner + `payments.refund` (raised) | ✔ (unresolved > 24 h) | in-app, email |
| Stock alerts (negative, low, unconfirmed prices at opening) | – | `stock.view` holders | – | in-app |
| Large wastage / large adjustment | – | Owner | – | in-app |
| Price board not confirmed by 8 AM | – | Owner / `prices.update` | – | in-app |
| Password reset / email verification | ✔ | ✔ | ✔ | email |
| Customer fraud flag | – | – | ✔ | in-app |
| Subscription reminders (R3) | – | Owner | – | in-app, email |

**Features**

| ID | Feature | Release |
|---|---|---|
| M19-F1 | In-app notification centre with read/unread state and deep links | R1 M |
| M19-F2 | Email delivery through a provider abstraction, retries, bilingual templates | R1 M |
| M19-F3 | New-order sound alert and tab title badge for the stall queue | R1 M |
| M19-F4 | User preferences: email on/off per category (security emails can't be turned off) | R1 S |
| M19-F5 | Web push (PWA) | R2 |
| M19-F6 | SMS / WhatsApp Business messages | R3 (cost approval) |

**Business rules**
- BR-M19-1 Notifications are created by domain events through an outbox, so a notification failure never blocks the transaction.
- BR-M19-2 Templates exist per locale and fall back to English.
- BR-M19-3 Email is retried up to 5 times with backoff, then marked FAILED and visible in the admin health view.
- BR-M19-4 Notifications contain no passwords or full addresses, and only the last 4 digits of phone numbers.
- BR-M19-5 Notifications are kept for 90 days.

**Required fields (template):** code ✔, locale ✔, subject (email) ✔, body ✔, variables.

**Validation:** all template variables must be resolvable. CI checks that every template exists in EN and ML.

**Permissions:** users see only their own notifications. Template management: `admin.settings.manage`.

**Error scenarios:** EMAIL_BOUNCED (mark the email as unverified and show a banner to the user), TEMPLATE_MISSING (fallback to EN and log).

**Acceptance criteria**
- AC-M19-1 *Given* a new order, *then* staff with `orders.view` see it within 15 s, with a sound.
- AC-M19-2 *Given* a customer with ML preference, *then* the bill-finalized email is in Malayalam with correct amounts.
- AC-M19-3 *Given* the email provider is down, *then* order placement still succeeds and the email is retried.

---

### M20. Customer reviews

**Purpose.** Build trust in the marketplace with genuine feedback from verified buyers, while protecting stalls from abuse.

**Release: R2.**

**Features**

| ID | Feature | Release |
|---|---|---|
| M20-F1 | Rate a completed online order: overall 1–5 stars, optional aspects (freshness, cleaning/cutting, weight accuracy, delivery), optional text and up to 3 photos | R2 |
| M20-F2 | Stall rating shown as an average and count (shown once ≥ 3 reviews) | R2 |
| M20-F3 | Stall reply (one public reply per review, editable for 24 h) | R2 |
| M20-F4 | Report a review (stall or users) → moderation queue | R2 |
| M20-F5 | Super-admin moderation: hide with reason, restore | R2 |
| M20-F6 | Sort/filter reviews (recent, lowest, with photos) | R2 |
| M20-F7 | Product-level ratings | R3 |

**User journey:** after delivery, the customer gets "How was your fish?" → 4★, freshness 5, cleaning 4, "Good, but slightly over weight" → submit. The stall replies, "Thank you! We'll check the cutting."

**Business rules**
- BR-M20-1 Only customers with a COMPLETED online order can review. One review per order. The window is 7 days after completion.
- BR-M20-2 The customer may edit their review within 48 h of posting. After that it is locked.
- BR-M20-3 Display name is the first name + initial. Phone and full name are never shown.
- BR-M20-4 Reviews can't be deleted by stalls. Only the super admin can hide them, for policy violations (abuse, personal data, spam, unrelated content). Hidden reviews are excluded from averages.
- BR-M20-5 Review text is filtered for phone numbers and URLs (masked) and offensive words (flagged for moderation).
- BR-M20-6 The rating average is the mean of visible reviews, shown to 1 decimal.

**Required fields:** rating ✔ (1–5), aspects –, text – (≤ 1,000 chars), photos – (≤ 3).

**Validation:** integer ratings. Text is stripped of HTML.

**Permissions:** customer (own completed orders), `reviews.reply`, `admin.moderation.manage`.

**Error scenarios:** REVIEW_NOT_ELIGIBLE, REVIEW_ALREADY_EXISTS, REVIEW_WINDOW_CLOSED, REVIEW_LOCKED.

**Acceptance criteria**
- AC-M20-1 *Given* a cancelled order, *then* reviewing is not possible.
- AC-M20-2 *Given* a stall with 2 visible reviews, *then* no average is displayed.
- AC-M20-3 *Given* a review hidden by the admin, *then* the average is recalculated without it.

---

### M21. Super-admin dashboard

**Purpose.** Let FishConnect operators run the platform: onboard stalls, keep quality and trust, manage master data and settings, and monitor health. They see across tenants, but every access to tenant data is audited.

**Features**

| ID | Feature | Release |
|---|---|---|
| M21-F1 | KPI overview: stalls by status, active stalls today, orders today/7d/30d, GMV (completed online + walk-in, aggregated), active customers, cancellation/no-show rates | R1 M |
| M21-F2 | Approval queue and tenant management (M01) | R1 M |
| M21-F3 | Tenant detail: profile, status history, staff count, order stats, issues, notes (internal) | R1 M |
| M21-F4 | User management: search by phone/email/name, view, suspend/reactivate, assisted password reset (identity check by call, audited) | R1 M |
| M21-F5 | Master data: categories, species (+ translations, aliases), preparation styles, expense categories, wastage reasons, districts | R1 M |
| M21-F6 | Platform settings: radius caps, tolerance cap, timeouts, new-customer limits, complaint window, enabled states/languages | R1 M |
| M21-F7 | Trust & safety: customer fraud flags, stalls with high cancel/issue rates, unresolved issues > 24 h | R1 M |
| M21-F8 | Audit log viewer with filters and CSV export | R1 M |
| M21-F9 | System health: backup status (last success), email outbox failures, error rate, disk usage | R1 M |
| M21-F10 | Review moderation (M20) | R2 |
| M21-F11 | Subscription management (M22) | R3 |
| M21-F12 | Announcements to stalls (in-app banner) | R2 |
| M21-F13 | Support "view as tenant" (read-only, reason required, time-limited, audited) | R1 S |

**User journey:** the admin logs in (password + TOTP), opens the overview with 2 pending approvals and 1 unresolved issue > 24 h, approves a stall, calls a stall about the issue, and adds an internal note.

**Business rules**
- BR-M21-1 Super-admin accounts are created only via the server CLI. TOTP is mandatory. Sessions last 8 h max. IP and device are logged.
- BR-M21-2 Super admins can't place orders or record sales on a tenant's behalf. Changes to tenant data happen only through explicit admin actions (suspend, master data) and are audited with a reason.
- BR-M21-3 Cross-tenant data access uses explicit unscoped operations, always audit-logged (actor, reason, scope).
- BR-M21-4 Platform settings changes are versioned and audited, and apply to new orders only.
- BR-M21-5 GMV is labelled as stall sales; FishConnect revenue is ₹0 during the pilot.
- BR-M21-6 Master data can't be deleted when referenced; deactivate instead.

**Required fields:** reason ✔ for every suspension, rejection, hide, unscoped view or assisted reset.

**Validation:** settings must be within hard technical limits (e.g. radius ≤ 50 km, tolerance ≤ 25%).

**Permissions:** `admin.*` (super admin only).

**Error scenarios:** TOTP_REQUIRED / TOTP_INVALID, REASON_REQUIRED, MASTER_DATA_IN_USE, SETTING_OUT_OF_RANGE.

**Acceptance criteria**
- AC-M21-1 *Given* an admin without TOTP set up, *then* login requires TOTP enrolment before any admin page.
- AC-M21-2 *Given* the admin opens "view as tenant", *then* an audit entry with the reason exists and all write actions are disabled.
- AC-M21-3 *Given* the last backup succeeded more than 26 h ago, *then* the health panel shows a red alert.

---

### M22. Subscription management

**Purpose.** Prepare FishConnect to charge stalls a monthly subscription after the free pilot, without disrupting stall operations.

**Release: R3** (R1 stores `plan_code = PILOT` on each tenant; no billing).

**Features**

| ID | Feature | Release |
|---|---|---|
| M22-F1 | Plan catalog (super admin): name, monthly/annual price, features (online orders, employees limit, products limit, credit module, profit reports, reviews), trial days | R3 |
| M22-F2 | Tenant subscription: plan, status (TRIAL, ACTIVE, PAST_DUE, GRACE, SUSPENDED, CANCELLED), period start/end | R3 |
| M22-F3 | Pilot and promotional plans with an end date ("Free until …") | R1 data / R3 UI |
| M22-F4 | Subscription invoices (numbered, GST-ready subject to legal confirmation), payment recording (manual UPI/bank initially) | R3 |
| M22-F5 | Upgrade/downgrade with proration rules | R3 |
| M22-F6 | Renewal reminders (7, 3, 1 days), grace period, restricted mode | R3 |
| M22-F7 | Gateway auto-debit (UPI AutoPay / cards) | R3+ (owner approval) |
| M22-F8 | Feature gating by plan across modules | R3 |

**User journey (future):** the pilot ends, so the owner sees "Choose a plan" → selects Basic ₹X/month → gets an invoice → pays by UPI → the admin records the payment → status ACTIVE until the next period → reminders before renewal.

**Business rules**
- BR-M22-1 Pilot tenants (2–5 stalls) are free; there's no billing in R1 and R2. Moving off the pilot requires at least 30 days' notice to the stall (in-app + email).
- BR-M22-2 **Restricted mode** (after the grace period, default 7 days): online listing is hidden and walk-in, stock and reports stay available read-write for 30 days. The stall's data is never deleted for non-payment, and export is always available.
- BR-M22-3 In-progress online orders are never cancelled by subscription changes.
- BR-M22-4 A downgrade that exceeds new limits (e.g. employees) requires the owner to choose what to deactivate. Nothing is deactivated automatically.
- BR-M22-5 Plan prices are snapshotted on invoices. Price changes apply from the next period, with 30 days' notice.
- BR-M22-6 Invoice numbering is gapless per financial year (April–March).

**Required fields:** plan: code ✔, name EN/ML ✔, price ✔, period ✔, features JSON ✔, limits ✔. Subscription: tenant ✔, plan ✔, status ✔, period dates ✔.

**Validation:** price ≥ 0. Limits are integers ≥ 0 or unlimited.

**Permissions:** `admin.subscriptions.*`. Owner `subscription.manage`.

**Error scenarios:** PLAN_LIMIT_EXCEEDED (on create employee/product), SUBSCRIPTION_RESTRICTED (online features blocked), DOWNGRADE_CONFLICT.

**Acceptance criteria**
- AC-M22-1 *Given* a tenant in restricted mode, *then* the stall is hidden from the marketplace but walk-in sales still work.
- AC-M22-2 *Given* a plan limit of 3 employees, *when* creating a 4th, *then* PLAN_LIMIT_EXCEEDED.
- AC-M22-3 *Given* an active online order, *when* the subscription lapses, *then* the order can still be completed.

---

## 6. Common error catalog

All API errors use `{"error": {"code", "message", "details"}}`. The frontend shows translated messages by `code`.

| HTTP | Code | Meaning |
|---|---|---|
| 400 | VALIDATION_FAILED | Field errors in `details.fields` |
| 401 | UNAUTHENTICATED / SESSION_EXPIRED | Log in again |
| 403 | FORBIDDEN | Missing permission |
| 404 | NOT_FOUND | Also returned for other tenants' resources (no enumeration) |
| 409 | CONFLICT / CONCURRENT_UPDATE / INVALID_TRANSITION / DUPLICATE_SUBMISSION | State changed. Reload. |
| 422 | Business rule codes (e.g. INSUFFICIENT_STOCK, APPROVAL_REQUIRED, CREDIT_LIMIT_EXCEEDED) | See module tables |
| 423 | ACCOUNT_LOCKED | Too many attempts |
| 429 | RATE_LIMITED | Retry later |
| 500 | INTERNAL_ERROR | Logged with a request ID shown to the user for support |
| 503 | SERVICE_UNAVAILABLE | Maintenance or dependency down |

---

## 7. Release scope matrix

| # | Module | R1 — MVP (pilot) | R2 — Post-pilot | R3 — Future |
|---|---|---|---|---|
| M01 | Stall registration & approval | Self-registration, checklist, approval workflow, suspension | Field verification notes, self-closure | – |
| M02 | Stall profile & settings | Profile, hours, fulfilment, billing/stock/payment policies | Credit defaults, day-close time | – |
| M03 | Employees & roles | Owner + employee, permission grants, deactivate, reset | Role templates (Manager, Counter, Delivery) | Shifts, staff PIN, branches |
| M04 | Categories & products | Categories, species master, products with grades/units/basis | Bulk import/templates | Ready-to-cook, combos |
| M05 | Malayalam/English names | Full bilingual UI and content, alias search | Fuzzy Manglish search | More languages, voice |
| M06 | Daily arrivals | Arrival lots, box/weight entry, optional cost | Linked to suppliers/purchases | Fresh-arrival alerts |
| M07 | Suppliers & purchases | (supplier name text only) | **Full module** | Price history, POs |
| M08 | Stock & inventory | Ledger, reservations, buffer, alerts, day close, lots | Lot-cost reports | Transfers, storage |
| M09 | Daily pricing | Daily board + confirmation, intraday changes, history | Scheduled prices | Suggestions, market insights |
| M10 | Cleaning & cutting | Styles, charges, yields, gross/net capture | Yield analytics | Cleaning-only service |
| M11 | Walk-in sales | Fast POS, override, cash/UPI/split, void, receipt | Credit sales, thermal printer | Scale integration, offline |
| M12 | Online orders | Discovery, compare, cart, checkout, queue, weighing/final bill, approvals, tracking | Scheduled slots, pre-orders | Substitution, prepaid gateway |
| M13 | Customers | Accounts, addresses, stall customer list, block, limits | Follow stalls/species | Segments, OTP |
| M14 | Customer credit | (model ready) | **Full module** | Automated reminders |
| M15 | Pickup & delivery | Radius, fee bands, assignment, pickup code, failures | Batching | Live tracking, road distance, partners |
| M16 | Payments & refunds | Manual cash/UPI, dynamic UPI QR, refunds, issues | – | Gateway |
| M17 | Expenses & wastage | Expense + wastage entry, reasons, valuation data | Recurring expenses, wastage alerts | Fresh → dried conversion |
| M18 | Reports | Today dashboard, sales, stock, wastage, expenses | **Profit**, yield, receivables/payables, PDF | Trends |
| M19 | Notifications | In-app + email, sound alerts | Web push | SMS/WhatsApp |
| M20 | Reviews | – | **Full module** | Product ratings |
| M21 | Super-admin | KPIs, approvals, users, master data, settings, trust, audit, health | Moderation, announcements | Subscriptions UI |
| M22 | Subscriptions | `plan_code = PILOT` only | – | **Full module** |

---

## 8. Assumed decisions to confirm

The open questions in `05-open-questions.md` haven't been answered yet. This SRS assumes the recommended defaults listed below. Changing any of them changes the referenced rules.

| Ref | Assumption | Rules affected |
|---|---|---|
| OQ-W1 | Default billing basis GROSS; NET allowed for prepared products | CR-07, CR-09–11, M10 |
| OQ-W2 | Tolerance 10% default, 15% platform cap | CR-37, M02 |
| OQ-W3 | Approval timeout 15 min, then the stall must cap/adjust/cancel | CR-40, M12 |
| OQ-W4 | Phone approval allowed with audit + customer notification | CR-40(d) |
| OQ-W5 | Totals rounded to nearest ₹1 | CR-02 |
| OQ-W9 | No substitution in R1 | CR-35, M12 |
| OQ-O1 | ASAP orders only in R1 | M12, M15 |
| OQ-O2 | No in-app customer cancellation from PREPARING | §4.6 |
| OQ-O3/O5 | Pickup hold 2 h; acceptance timeout 15 min | CR-34, M15 |
| OQ-O4 | New-customer limits: 2 active orders, ₹2,000 | BR-M13-4 |
| OQ-D1/D2 | Straight-line distance; delivery fee fixed at placement | M15 |
| OQ-P1 | Payment at handover only (no prepayment) | M16 |
| OQ-R1 | 6-hour complaint window, stall decides | M16 |
| OQ-A1/A2 | Optional customer email + admin-assisted reset in the pilot; owner email mandatory | M01, M13, M21 |
| OQ-N1 | FSSAI number + stall photo for approval; no ID-document uploads | M01 |
| **New-1** | Walk-in sales, daily arrivals, stock ledger, expenses and wastage are **in the MVP**, because online stock can't be accurate without counter sales | M06, M08, M11, M17 |
| **New-2** | Suppliers/purchases, credit, profit reports and reviews are **R2**. Subscriptions are **R3**. | M07, M14, M18, M20, M22 |
| **New-3** | Do pilot stalls need the **credit book** (M14) in the MVP? If yes, it moves to R1 and adds about 1–2 weeks. | M14 |
| **New-4** | Business day = calendar day IST. Day close is manual and optional. | CR-23, M08 |
| **New-5** | Walk-in sales are never blocked by system stock (warning + alert only) | CR-19 |
| **New-6** | Daily price confirmation is required before products appear online | CR-26 |

---

## 9. Approval

| Role | Name | Decision | Date |
|---|---|---|---|
| Product owner | | ☐ Approved ☐ Approved with changes ☐ Rejected | |

After approval:
1. Align `02-business-rules.md` and `04-database-design.md` with this SRS. New tables include stock lots and movements, walk-in sales, stall customers, credit ledger, suppliers, purchases, expenses, wastage, reviews and subscriptions.
2. Update the roadmap in `03-architecture.md`.
3. Write `CLAUDE.md` (shown to the owner first).
4. Begin Phase 0 (project setup) only on explicit instruction.
