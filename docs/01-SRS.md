# FishConnect — Software Requirements Specification (SRS)

Version 0.2 (DRAFT) · 2026-12-05 · Status: awaiting approval

---

## 1. Introduction

### 1.1 Purpose
FishConnect is a multi-tenant SaaS marketplace. Customers in Kerala use it to discover, compare and order fresh fish from independent fish stalls, and stall owners use it to run their online catalog, stock, orders and staff.

### 1.2 Scope of the MVP
- One shared marketplace web app, mobile-first and responsive.
- Customer ordering for **pickup** and **delivery**. Each stall handles its own delivery.
- **Weight-based estimated billing**, with the final bill set by the actual weight.
- **Manual payments**: cash on delivery, cash at pickup, and UPI recorded by the stall.
- Self-registration for stall owners, with super-admin approval.
- Owner and employee roles with permissions the owner assigns.
- Malayalam and English UI.
- Pilot of 2–5 stalls, sized for about 50 stalls and 100–200 orders a day in year one.

### 1.3 Definitions

| Term | Meaning |
|---|---|
| **Tenant** | One independent fish business on the platform. It owns its data. |
| **Stall** | A physical selling point (branch) of a tenant. MVP: exactly one per tenant. |
| **Owner** | The user who registered the tenant. Has full control over it. |
| **Employee** | A user the owner creates. Can only do what the owner grants. |
| **Customer** | A platform-level user who orders from any stall. |
| **Super Admin** | A platform operator (FishConnect staff). |
| **Species** | An entry in the platform-wide fish master list (e.g. Mathi / Sardine). Used to compare across stalls. |
| **Product** | A stall's sellable item, linked to a species, with that stall's price. |
| **Preparation option** | A cleaning or cutting style (e.g. whole, cleaned, curry cut), with a configurable charge and expected yield. |
| **Billing basis** | Whether price is applied to **gross** weight (before cleaning) or **net** weight (after cleaning). |
| **Yield %** | Expected net weight ÷ gross weight after cleaning. Used for estimates and display. |
| **Estimated bill** | The amount shown and accepted at order placement. |
| **Approved maximum** | The highest amount the customer agreed to pay: the estimate plus a disclosed tolerance. |
| **Final bill** | The amount calculated from the actual weights the stall records. |
| **Serviceable** | A stall can fulfil to the customer's selected location (pickup, or delivery within its radius). |

### 1.4 References
- `02-business-rules.md` for rule IDs (BR-x), `03-architecture.md`, `04-database-design.md`, `05-open-questions.md` (OQ-x).

---

## 2. Overall description

### 2.1 User classes

| User | Device / context | Key needs |
|---|---|---|
| Customer | Android smartphone, mobile data, Malayalam or English | Quickly find nearby fresh fish, compare prices, order, know the final cost |
| Stall owner | Phone or tablet at the stall, busy and wet environment | Easy stock and price updates, clear order queue, quick weight entry |
| Employee | Shared or personal phone at the stall | Process orders and update stock within the permissions they've been given |
| Super Admin | Desktop | Approve stalls, support users, manage master data, see the audit trail |

### 2.2 Operating environment
- Browsers: latest Chrome for Android (primary), Safari iOS, and Chrome, Edge and Firefox on desktop.
- Must stay usable on low-end Android phones and slow 3G/4G connections.
- Hosting: one Ubuntu VPS (Oracle Cloud Always Free target), using Docker.

### 2.3 Constraints
- C1: No paid payment gateway, SMS or maps API without the owner's written approval.
- C2: Hosting should stay within free tiers during the pilot, and the app must be portable to other clouds.
- C3: Currency is INR only. Times are shown in IST (Asia/Kolkata) and stored in UTC.
- C4: Tax, invoicing and data-protection obligations must be confirmed with a qualified professional before commercial launch (OQ-L1…L3). The design must stay configurable for them.

### 2.4 Assumptions
- Stalls have a smartphone and data connectivity during business hours.
- Stalls weigh items on their own scales and enter the weights in the app.
- UPI payments go directly to the stall's own UPI ID. FishConnect never holds customer money in the MVP.

---

## 3. Functional requirements

Priority: **M** = Must (MVP), **S** = Should (MVP if time allows), **F** = Future.

### 3.1 Authentication and accounts (AUTH)

| ID | Requirement | Pri |
|---|---|---|
| AUTH-01 | A customer can register with an Indian mobile number (+91, 10 digits), name, password and preferred language. Email is optional. | M |
| AUTH-02 | An owner can register with a mobile number and/or email plus a password, together with initial business and stall details. | M |
| AUTH-03 | Users log in with mobile number, email or employee username, plus password. | M |
| AUTH-04 | Sessions use short-lived access tokens and rotating refresh tokens in httpOnly cookies. Logout revokes the session. | M |
| AUTH-05 | An account is temporarily locked after repeated failed logins (BR-A6). | M |
| AUTH-06 | Password reset uses a secure, single-use, expiring token sent to a verified channel (see OQ-A1 for phone-only customers). | M |
| AUTH-07 | Email verification by link, when an email is provided. | M |
| AUTH-08 | Employees must change their temporary password at first login. | M |
| AUTH-09 | Super-admin accounts require TOTP two-factor authentication. They can only be created by a server CLI command. | M |
| AUTH-10 | Users can change their password and preferred language. | M |
| AUTH-11 | Phone verification by OTP. | F |
| AUTH-12 | A user can view and revoke their active sessions. | S |

### 3.2 Stall onboarding (ONB)

| ID | Requirement | Pri |
|---|---|---|
| ONB-01 | Owner registration creates a tenant in **PENDING_APPROVAL** and its stall in **DRAFT**. | M |
| ONB-02 | While pending, the owner can complete the profile, catalog and settings. Nothing is visible to customers. | M |
| ONB-03 | The owner submits the stall for review once the mandatory profile fields are complete (BR-T3). | M |
| ONB-04 | The super admin can approve, reject (with a reason) or request changes. The owner is notified. | M |
| ONB-05 | The super admin can suspend or reactivate a tenant. A suspended tenant's stall is hidden from customers, and its open orders are handled under BR-O12. | M |
| ONB-06 | Upload of verification documents (e.g. FSSAI certificate). Depends on OQ-N1. | S |

### 3.3 Stall profile and settings (STL)

| ID | Requirement | Pri |
|---|---|---|
| STL-01 | Profile: display name (EN/ML), description, photos, contact phone, address, map location pin, FSSAI registration number, UPI ID and optional UPI QR image. | M |
| STL-02 | Weekly opening hours and holiday closures, plus a manual "Open now / Closed now" switch. | M |
| STL-03 | Fulfilment settings: pickup on/off, delivery on/off, delivery radius (km, capped by the platform), delivery fee rules, minimum order amount. | M |
| STL-04 | Billing policy: billing basis default, weight tolerance %, approval timeout, acceptance timeout (BR-W, BR-O). | M |
| STL-05 | Cancellation policy text shown to customers. | M |

### 3.4 Catalog and pricing (CAT)

| ID | Requirement | Pri |
|---|---|---|
| CAT-01 | The super admin maintains the species master list: category, scientific name, and names and aliases in EN/ML. | M |
| CAT-02 | Stall users with permission create products linked to a species. Sale unit is per kg, per piece or per pack. | M |
| CAT-03 | Each product has a published price per unit, minimum quantity, quantity step, an approximate weight per piece (for piece-sold items) and an image. | M |
| CAT-04 | Each product has preparation options (e.g. whole, cleaned, curry cut, fry cut), each with a charge type (per kg, per piece, flat), a charge amount and an expected yield %. | M |
| CAT-05 | Every price change is kept in a history with the user and time. Orders snapshot the price in effect when they're placed. | M |
| CAT-06 | Products can be activated or deactivated without being deleted. | M |

### 3.5 Daily stock (INV)

| ID | Requirement | Pri |
|---|---|---|
| INV-01 | Each business day, stall users set the available quantity per product and an optional "arrived at" time or freshness note. | M |
| INV-02 | A one-tap "Sold out" switch per product. | M |
| INV-03 | Placing an order reserves stock, and cancelling or rejecting it releases the stock (BR-S2). | M |
| INV-04 | Copy yesterday's product list into today's stock as a starting point. | S |

### 3.6 Discovery and comparison (DSC)

| ID | Requirement | Pri |
|---|---|---|
| DSC-01 | The customer sets a location by device GPS, a map pin, or a saved address. | M |
| DSC-02 | The marketplace lists only **approved, active and serviceable** stalls (BR-V1), with distance, open status, delivery availability and fee, and minimum order. | M |
| DSC-03 | Search and filter by species (in English or Malayalam names and aliases), category, pickup or delivery, and open now. | M |
| DSC-04 | **Compare**: for a chosen species, list serviceable stalls with price per unit, preparation charges, availability today, delivery fee and the estimated total for the chosen quantity. | M |
| DSC-05 | Stall page shows profile, hours, today's available products and policies. | M |
| DSC-06 | Ratings and reviews. | F |

### 3.7 Cart and checkout (ORD-C)

| ID | Requirement | Pri |
|---|---|---|
| ORDC-01 | The cart holds items from **one stall** only. Adding from another stall asks the customer to clear the cart first. | M |
| ORDC-02 | For each item the customer picks a quantity (in the product's step increments) and a preparation option. | M |
| ORDC-03 | The checkout shows a breakdown: item estimates, preparation charges, delivery fee, **estimated total**, expected cleaned weight where relevant, the tolerance % and the **approved maximum** (BR-W5). | M |
| ORDC-04 | The customer picks pickup or delivery (only those the stall offers and that are serviceable), an address for delivery, a payment method (Cash or UPI) and an optional note. | M |
| ORDC-05 | The customer must explicitly accept the estimate, tolerance and cancellation policy before placing the order. | M |
| ORDC-06 | At placement the server re-validates prices, stock, serviceability, opening status and the minimum order. Client-side values are never trusted. | M |
| ORDC-07 | Scheduled delivery or pickup slots. Depends on OQ-O1. | S/F |

### 3.8 Order processing (ORD)

| ID | Requirement | Pri |
|---|---|---|
| ORD-01 | The stall order queue updates automatically (polling), with an audible alert for new orders. | M |
| ORD-02 | The stall accepts or rejects an order (rejection needs a reason) within the acceptance timeout. | M |
| ORD-03 | The stall records actual weights per line (gross and/or net, depending on the billing basis). The system computes the final bill (BR-W). | M |
| ORD-04 | If the final items total is within the approved maximum, the bill is finalized automatically and the customer is notified. | M |
| ORD-05 | If it is above the approved maximum, the stall must either cap the charge at the approved maximum, reduce the quantity, or **request customer approval**. Approval can be given in the app or recorded by staff after a phone call, with an audit trail (BR-W8). | M |
| ORD-06 | The stall can mark a line unavailable or reduced, which lowers the bill. It never increases the bill without approval. | M |
| ORD-07 | Status flow: Placed → Accepted → Preparing → Bill finalized → Ready for pickup / Out for delivery → Completed. Plus Rejected, Cancelled, No-show and Expired (BR-O). | M |
| ORD-08 | Customers see live status, estimated vs final amounts side by side, and the full status timeline. | M |
| ORD-09 | Customer cancellation within the allowed window. Stall cancellation with a reason (BR-O). | M |
| ORD-10 | Customer order history and reorder. | M / S (reorder) |
| ORD-11 | A per-stall, human-readable order number (e.g. `FC-0012-000123`). | M |

### 3.9 Payments (PAY)

| ID | Requirement | Pri |
|---|---|---|
| PAY-01 | Supported methods: Cash on delivery, Cash at pickup, UPI to the stall (shown as UPI ID or QR). | M |
| PAY-02 | The stall records payment received: method, amount, and the UPI transaction reference for UPI. | M |
| PAY-03 | The order shows payment status: Unpaid, Paid, Partially refunded or Refunded. | M |
| PAY-04 | The stall records refunds and adjustments with a reason and reference (BR-P). | M |
| PAY-05 | A digital receipt (order summary with final bill and payment) is viewable and printable. | M |
| PAY-06 | Payment gateway integration (e.g. Razorpay) through a provider interface. Requires owner approval. | F |

### 3.10 Employees and permissions (EMP)

| ID | Requirement | Pri |
|---|---|---|
| EMP-01 | The owner creates employee accounts (name, mobile and/or system-generated username, temporary password). | M |
| EMP-02 | The owner grants and revokes permissions per employee from a defined list (BR-E2). | M |
| EMP-03 | The owner deactivates an employee, which revokes their sessions immediately, and can reset an employee's password. | M |
| EMP-04 | Permission templates or roles such as Manager and Counter Staff. | F |

### 3.11 Notifications (NOT)

| ID | Requirement | Pri |
|---|---|---|
| NOT-01 | In-app notifications for order events, approval requests, onboarding decisions. | M |
| NOT-02 | Email notifications when the user has a verified email (free-tier provider). | M |
| NOT-03 | Notification text in the user's preferred language. | M |
| NOT-04 | SMS, WhatsApp and push notifications. | F |

### 3.12 Reports (RPT)

| ID | Requirement | Pri |
|---|---|---|
| RPT-01 | Stall dashboard: today's orders by status, sales (final amounts), payments collected by method, pending payments. | M |
| RPT-02 | Date-range sales and product report with CSV export. | S |
| RPT-03 | Platform dashboard for the super admin: stalls by status, orders per day, active customers. | M |

### 3.13 Super administration (ADM)

| ID | Requirement | Pri |
|---|---|---|
| ADM-01 | Tenant approval queue and tenant management. | M |
| ADM-02 | User search, suspend or reactivate, assist with password reset (BR-A8). | M |
| ADM-03 | Species master and preparation-style master management. | M |
| ADM-04 | Platform settings: maximum delivery radius, maximum tolerance %, default timeouts, supported languages and states. | M |
| ADM-05 | Audit log viewer with filters. | M |

### 3.14 Localization and regions (L10N)

| ID | Requirement | Pri |
|---|---|---|
| L10N-01 | All UI text available in English and Malayalam. The user can switch language at any time, and the choice is saved. | M |
| L10N-02 | Species, products and stall text can carry per-language values, falling back to English. | M |
| L10N-03 | INR formatting with Indian digit grouping (₹1,00,000.00). Dates shown in IST. | M |
| L10N-04 | States and districts are data, not code. The platform is enabled for Kerala only, and adding a state is a configuration change. | M |
| L10N-05 | Additional languages (e.g. Tamil, Kannada) added with translation files only, without schema changes. | F |

---

## 4. Non-functional requirements

| ID | Category | Requirement |
|---|---|---|
| NFR-01 | Performance | API p95 < 500 ms at 10× the year-one peak (about 20 orders/min). First load < 3 s on 4G with a mid-range Android phone. JS bundle code-split by role. |
| NFR-02 | Scalability | Stateless API, so horizontal scaling needs no code changes. The DB design supports 1,000+ tenants. |
| NFR-03 | Availability | Pilot: best effort on a single VM, target 99%. Health checks and automatic container restart. |
| NFR-04 | Security | OWASP ASVS Level 2 controls where they apply. OWASP Top 10 addressed. TLS everywhere. See `03-architecture.md` §8. |
| NFR-05 | Tenant isolation | No API may return or change another tenant's data. Enforced by automated tests in CI. |
| NFR-06 | Privacy | Collect only the personal data needed. Explicit consent at signup. Users can request account deletion. Design aligned with India's DPDP Act 2023, with legal confirmation before launch (OQ-L3). |
| NFR-07 | Backups | Encrypted nightly full DB backup stored off the server. RPO ≤ 24 h in the pilot (≤ 1 h once binlog shipping is added). RTO ≤ 4 h. Restore tested monthly. |
| NFR-08 | Auditability | Security-relevant and money-relevant actions are audit-logged and immutable through the app. |
| NFR-09 | Accessibility | WCAG 2.1 AA target. Large touch targets for stall use. |
| NFR-10 | Maintainability | Lint, format and tests enforced in CI. Service-layer coverage ≥ 80%. ADRs kept for decisions. |
| NFR-11 | Portability | Everything runs in Docker Compose. No cloud-proprietary services in the MVP. S3-compatible storage abstraction. |
| NFR-12 | Observability | Structured JSON logs with request ID. Error tracking (free tier). Uptime monitoring. |
| NFR-13 | Data integrity | Money in DECIMAL, never float. Orders snapshot all prices and policies. Concurrency-safe stock and numbering. |

---

## 5. Out of scope for the MVP
Online payment gateway, subscription billing, commission, OTP/SMS, WhatsApp, delivery riders and live tracking, multi-branch UI, white-label storefronts and subdomains, ratings and reviews, coupons and loyalty, native mobile apps, tax invoices (pending OQ-L1), real-time WebSockets.
