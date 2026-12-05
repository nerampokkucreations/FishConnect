# FishConnect — Business Rules

Version 0.2 (DRAFT) · 2026-12-05 · Status: awaiting approval

Rules marked **[DEFAULT → OQ-x]** are proposed defaults that wait on the related open question in `05-open-questions.md`.
Numeric values marked *configurable* are stored as platform settings and/or stall policies, not hard-coded.

---

## A. Accounts and authentication

- **BR-A1** A mobile number is stored in E.164 form (`+91XXXXXXXXXX`). Indian mobile numbers must be 10 digits starting with 6–9.
- **BR-A2** A mobile number and an email can each belong to only one user account. One person may be a customer and also an owner or employee on the same account.
- **BR-A3** Passwords are at least 8 characters, are checked against a list of common or breached passwords, and are hashed with Argon2id. There are no forced composition rules.
- **BR-A4** The MVP doesn't verify mobile numbers (no OTP). Accounts carry a `phone_verified = false` flag, and stalls can see that an order comes from a new or unverified customer.
- **BR-A5** Email is verified by a single-use link that expires in 24 h.
- **BR-A6** 5 consecutive failed logins lock the account for 15 minutes. Auth endpoints are also rate-limited per IP. *(configurable)*
- **BR-A7** Password-reset tokens are single-use, expire in 30 minutes, and revoke all existing sessions when used.
- **BR-A8** If a user has no verified email, password reset uses the assisted flow. **[DEFAULT → OQ-A1]**
- **BR-A9** Employee accounts are created only by an owner. They start with a temporary password that must be changed at first login.
- **BR-A10** Super-admin accounts are created only by a server CLI command and must use TOTP two-factor authentication.

## T. Tenants and stalls

- **BR-T1** Each tenant is one independent business. In the MVP, each owner account owns **one** tenant, and each tenant has **one** stall. The data model already allows many stalls per tenant (branches) for later.
- **BR-T2** Tenant lifecycle: `PENDING_APPROVAL → ACTIVE`. From PENDING_APPROVAL it can also go to `REJECTED` (it can be resubmitted), and from ACTIVE to `SUSPENDED → ACTIVE`.
- **BR-T3** A stall can be submitted for approval only when it has a name, contact phone, map location, address, at least one fulfilment mode, opening hours, and an FSSAI number **[DEFAULT → OQ-N1]**.
- **BR-T4** Every approval, rejection, suspension and reactivation records who did it, when, and why.
- **BR-T5** During the pilot, no fees or commissions apply. Each tenant carries a `plan_code` (`PILOT`) so subscriptions can be added later without schema changes.

## V. Marketplace visibility and serviceability

- **BR-V1** A stall appears in the marketplace only if **all** of these hold: the tenant is ACTIVE, the stall is ACTIVE, and it is serviceable for the customer's selected location.
- **BR-V2** For **pickup**, a stall is serviceable if its distance from the customer's location is within the platform's discovery radius (default 15 km, *configurable*) **[DEFAULT → OQ-D4]**.
- **BR-V3** For **delivery**, a stall is serviceable only if delivery is enabled and the distance is ≤ the stall's delivery radius. The stall radius can't exceed the platform maximum (default 10 km, *configurable*).
- **BR-V4** Distance is the straight-line (great-circle) distance between the stall pin and the customer pin. **[DEFAULT → OQ-D1]**
- **BR-V5** A stall that is closed (outside its hours, on a holiday, or switched to "Closed now") is still listed but marked **Closed**. It can't take orders unless pre-orders are enabled later **[DEFAULT → OQ-O1]**.
- **BR-V6** Products that are inactive, have no stock today, or are marked sold out are shown as unavailable and can't be ordered.

## C. Catalog and pricing

- **BR-C1** Each product belongs to exactly one stall and links to one species from the platform master list. This link is what makes cross-stall comparison possible.
- **BR-C2** Sale units are `KG`, `PIECE` or `PACK`.
  - KG products have a minimum quantity and a step (e.g. min 0.5 kg, step 0.25 kg).
  - PIECE products carry an approximate weight per piece, used for display and estimates.
- **BR-C3** Prices are in INR, are greater than 0, and have at most 2 decimal places. A price change takes effect immediately for new orders and **never affects orders already placed**.
- **BR-C4** Preparation options (whole, cleaned, curry cut, fry cut, etc.) come from a platform master list. The stall decides which apply per product and sets:
  - charge type: `NONE`, `PER_KG`, `PER_PIECE` or `FLAT_PER_LINE`
  - charge amount
  - expected yield % (net ÷ gross weight after this preparation, 1–100)
- **BR-C5** Each product has a **billing basis** of `GROSS` (price applied to the weight before cleaning) or `NET` (price applied to the weight after cleaning). Default: `GROSS` **[DEFAULT → OQ-W1]**.
- **BR-C6** The customer is always shown both the quantity they'll be **billed for** and the **expected cleaned weight** they'll receive. For example, "Billed on ~1.00 kg whole fish · you receive ~0.70 kg cleaned".

## S. Stock

- **BR-S1** Stock is set per product per business date (IST). A product with no stock entry for today is unavailable.
- **BR-S2** Placing an order reserves the requested quantity. Rejection, cancellation or expiry releases it. Completion consumes it. Checking and reserving happen in one database transaction.
- **BR-S3** An order fails at placement if the requested quantity is more than the available quantity minus the reserved quantity.
- **BR-S4** The stall can change stock at any time. Lowering stock below what is already reserved doesn't cancel existing orders. Those orders are resolved through BR-W10 (reduce or mark unavailable).

## W. Weight-based billing, estimate and final amount

- **BR-W1 Estimate per line:**
  - `item_estimate = requested_qty × unit_price`, where requested_qty is in the product's billing basis unit.
  - `prep_estimate` depends on the charge type: PER_KG uses requested_qty × charge, PER_PIECE uses pieces × charge, and FLAT_PER_LINE uses the charge.
  - `line_estimate = item_estimate + prep_estimate`.
- **BR-W2 Order estimate:** `estimated_total = Σ line_estimate + delivery_fee`.
- **BR-W3** Lines are calculated to the paisa using half-up rounding. The order total is rounded to the nearest ₹1, and the rounding adjustment is shown separately **[DEFAULT → OQ-W5]**.
- **BR-W4 Tolerance.**
  - Each stall sets a weight tolerance % (default **10%**). It can't exceed the platform cap (default **15%**) **[DEFAULT → OQ-W2]**.
  - Tolerance applies only to weight-variable lines (KG products, and PIECE products billed by weight).
- **BR-W5 Approved maximum:** `approved_max = Σ(weight-variable line_estimate × (1 + tolerance%)) + Σ(fixed line_estimate) + delivery_fee`. The customer accepts it explicitly at checkout, and it is stored on the order.
- **BR-W6 Final calculation.**
  - For each line the stall enters the actual weight (gross or net, matching the billing basis). The gross weight is always recorded when cleaning applies.
  - `item_final = actual_billed_weight × snapshot_unit_price`.
  - `prep_final` is recalculated the same way from the actual weight, using the snapshot charge.
  - Delivery fee does **not** change after placement (BR-D4).
- **BR-W7** If `final_total ≤ approved_max`, the bill is **finalized automatically** and the customer is notified with the estimate and final amounts side by side.
- **BR-W8 If `final_total > approved_max`, the system never charges the difference silently.** The stall must choose one of these:
  1. **Cap.** Charge `approved_max` (the stall absorbs the excess), or
  2. **Adjust.** Reduce the weight or quantity so the total fits, or
  3. **Request approval.** The customer gets an in-app request showing the new total.
     - If the customer approves, the bill is finalized at that amount.
     - If they reject, the stall must cap, adjust, or cancel the line or the order.
     - If they don't reply within the approval timeout (default 15 min, *configurable*), the stall must cap, adjust, or cancel. **[DEFAULT → OQ-W3]**
- **BR-W9** Staff may record **verbal approval by phone** instead of in-app approval. This needs the `orders.finalize_bill` permission and is logged with staff ID, time and channel = `PHONE`. The customer is notified of the recorded approval so they can dispute it. **[DEFAULT → OQ-W4]**
- **BR-W10** Lowering an amount needs no customer approval: reduced weight, a line marked unavailable, or a removed preparation charge. The customer is notified of the change.
- **BR-W11** Once finalized, a bill is locked. Later corrections go only through refund or adjustment records (BR-P5), never by editing the bill.
- **BR-W12** Orders store a snapshot of everything used in the calculation: unit price, preparation charge, yield %, tolerance %, billing basis, delivery fee and product names. Later catalog edits never change past orders.

**Worked example (defaults):**
- Mathi (sardine), billing basis GROSS, ₹200/kg, "Cleaned" at ₹30/kg with 70% yield, tolerance 10%, delivery ₹30.

| | Calculation | Amount |
|---|---|---|
| Customer orders | 1.00 kg, cleaned | |
| Line estimate | 1.00 × 200 + 1.00 × 30 | ₹230.00 |
| Estimated total | 230 + 30 delivery | **₹260** |
| Approved maximum | 230 × 1.10 + 30 | **₹283** |
| Display | "Billed on ~1.00 kg whole fish, you receive ~0.70 kg cleaned" | |
| Case 1: actual gross 1.08 kg | 1.08 × 200 + 1.08 × 30 = 248.40, + 30 = 278.40 → rounded | **₹278**, auto-finalized |
| Case 2: actual gross 1.20 kg | 240 + 36 + 30 = 306 > 283 | Stall must cap at ₹283, trim to ≤ 1.10 kg, or request approval |
| Case 3: actual gross 0.92 kg | 184 + 27.60 + 30 = 241.60 → rounded | **₹242**, auto-finalized (lower) |

## D. Delivery charges

- **BR-D1** Each stall defines its own delivery fee rules as distance bands, for example 0–3 km ₹20, 3–6 km ₹40, 6–10 km ₹60.
  - Bands must not overlap and must cover the whole range from 0 up to the stall's delivery radius.
- **BR-D2** Optional: delivery is free when the **estimated item subtotal** reaches a threshold the stall sets.
- **BR-D3** Optional: a stall-level minimum order amount (on the estimated item subtotal). It applies to delivery, and optionally to pickup too.
- **BR-D4** The delivery fee is fixed when the order is placed. It does not change if the final weight is higher or lower, including when the final subtotal falls below the free-delivery threshold. **[DEFAULT → OQ-D2]**
- **BR-D5** Pickup orders never carry a delivery fee.

## O. Order lifecycle and cancellation

**States:**
`PLACED → ACCEPTED → PREPARING → BILL_PENDING_APPROVAL (only when needed) → BILL_FINALIZED → READY_FOR_PICKUP | OUT_FOR_DELIVERY → COMPLETED`

**Terminal states:** `COMPLETED`, `REJECTED`, `CANCELLED`, `EXPIRED`, `NO_SHOW`.

- **BR-O1** An order can only be placed while the stall is open (BR-V5) and the stock, serviceability and minimum-order checks pass.
- **BR-O2** The stall must accept or reject within the acceptance timeout (default 15 min, *configurable*). Otherwise the order becomes `EXPIRED`, the stock is released, and the customer is notified.
- **BR-O3** Rejecting an order needs a reason chosen from a list, with optional free text.
- **BR-O4** **Customer cancellation:**
  - Free in `PLACED`.
  - Allowed in `ACCEPTED` until the stall moves the order to `PREPARING`.
  - **Not allowed in the app from `PREPARING` onward.** The fish has been cut, so the customer must contact the stall. **[DEFAULT → OQ-O2]**
- **BR-O5** The stall may cancel at any non-terminal state with a reason. If a payment was already recorded, a refund record is required (BR-P4).
- **BR-O6** **Pickup no-show:** if the customer doesn't collect within the pickup window (default 2 h after READY, *configurable*), the stall may mark `NO_SHOW` **[DEFAULT → OQ-O3]**.
- **BR-O7** **Failed delivery** (customer unreachable, or refuses at the door): the stall marks `NO_SHOW` with reason "delivery failed" or "refused".
- **BR-O8** **Abuse protection:**
  - A customer with no completed orders can't have more than 2 active orders, and their order total can't exceed ₹2,000 *(configurable)*.
  - A stall can block a customer from ordering at that stall.
  - Repeated no-shows are flagged to the super admin. **[DEFAULT → OQ-O4]**
- **BR-O9** Every status change records the old state, new state, actor, role, reason and time. The customer sees the timeline.
- **BR-O10** Only valid transitions are allowed. A central state machine enforces them, and concurrent updates are rejected through optimistic locking.
- **BR-O11** A pickup order is `COMPLETED` when the stall marks it handed over. A delivery order is `COMPLETED` when the stall marks it delivered.
- **BR-O12** If a tenant is suspended, new orders are blocked. Existing non-terminal orders can still be completed or cancelled by the stall, or cancelled by the super admin.

## P. Payments and refunds

- **BR-P1** MVP methods are `CASH` and `UPI_DIRECT`. UPI goes to the stall's own UPI ID or QR. FishConnect doesn't hold or route money.
- **BR-P2** Payment is collected **at handover** (pickup or delivery) against the **final bill**. UPI prepayment before the bill is final is **not offered** in the MVP **[DEFAULT → OQ-P1]**. This keeps refunds rare and payment simple.
- **BR-P3** Stall staff with `payments.record` record payment received: method, amount, and the UPI reference (12-digit UTR, optional but recommended). Payment status: `UNPAID → PAID`. Partial payments are allowed and tracked.
- **BR-P4** Refunds are recorded with amount, reason, method (cash or UPI), reference, and the staff member who recorded them. Total refunds can't exceed total payments. Payment status becomes `PARTIALLY_REFUNDED` or `REFUNDED`.
- **BR-P5** **Post-delivery complaints** (quality, wrong item, short weight):
  - The customer can raise an issue within a complaint window (default 6 h after completion, *configurable*) **[DEFAULT → OQ-R1]**.
  - The stall resolves it with a refund, a replacement or a rejection, plus a note.
  - The super admin can see all disputes. The platform does not issue refunds itself.
- **BR-P6** Payment and refund records can't be edited or deleted. Corrections are made with reversing entries.
- **BR-P7** A future gateway (e.g. Razorpay) plugs in as an additional method behind the payment provider interface. Enabling it needs explicit owner approval (constraint C1).

## E. Employees and permissions

- **BR-E1** Roles: **OWNER** has every tenant permission, always. **EMPLOYEE** has only the permissions granted to them. The model supports more roles (Manager, Counter Staff) as permission templates later.
- **BR-E2** Permission catalog for the MVP:

| Code | Allows | Owner-only? |
|---|---|---|
| `stall.profile.manage` | Edit profile, hours, open/closed switch | |
| `stall.settings.manage` | Fulfilment, delivery fees, billing policy | ✔ by default |
| `catalog.manage` | Create and edit products and preparation options | |
| `catalog.price.update` | Change prices | |
| `inventory.update` | Daily stock, sold-out | |
| `orders.view` | See the order queue and details | |
| `orders.accept_reject` | Accept or reject orders | |
| `orders.process` | Preparing / ready / out for delivery / completed / no-show | |
| `orders.finalize_bill` | Enter weights, finalize, cap, record phone approval | |
| `orders.cancel` | Stall-side cancellation | |
| `payments.record` | Record payments received | |
| `payments.refund` | Record refunds and adjustments | |
| `reports.view` | Sales and payment reports | |
| `employees.manage` | Create, deactivate and manage employees | ✔ always (MVP) |

- **BR-E3** An employee can't grant permissions, can't change the owner's account, and can't see other tenants. Deactivating an employee revokes their sessions immediately.
- **BR-E4** All permission changes are audit-logged.

## X. Data, audit and general

- **BR-X1** Audit-logged actions include: login success and failure, password reset, permission changes, tenant approvals, price changes, stock changes, every order status change, bill finalization and approvals, payments and refunds, and super-admin actions.
- **BR-X2** Super-admin access to tenant data is read-only by default. Any change made on a tenant's behalf is logged with a reason.
- **BR-X3** Account deletion anonymizes personal data. Order and payment records stay for the legally required period **[DEFAULT → OQ-L3]**.
- **BR-X4** Business date and all user-facing times use IST. Storage is UTC.
