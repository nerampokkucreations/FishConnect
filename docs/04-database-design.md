# FishConnect — Database Design (Logical)

Version 0.2 (DRAFT) · 2026-12-05 · Status: awaiting approval · MySQL 8 / InnoDB / utf8mb4

---

## 1. Conventions

| Topic | Rule |
|---|---|
| Names | `snake_case`, plural table names, `<table_singular>_id` for foreign keys |
| Primary key | `id BIGINT UNSIGNED AUTO_INCREMENT` (internal only) |
| Public ID | `public_id CHAR(26)` ULID, unique, on every externally referenced table |
| Timestamps | `created_at`, `updated_at` as `DATETIME(6)` in UTC. Plus `deleted_at` where soft delete is allowed. |
| Money | `DECIMAL(12,2)` in INR |
| Weight / quantity | `DECIMAL(10,3)` in kg (or units for PIECE and PACK) |
| Percent | `DECIMAL(5,2)` |
| Enumerations | `VARCHAR(32)` + `CHECK` constraint (easier to migrate than MySQL `ENUM`) |
| Foreign keys | Always declared, `ON DELETE RESTRICT` unless stated otherwise |
| Tenancy | **T** = has `tenant_id NOT NULL` and is auto-scoped. **S** = also has `stall_id`. |
| Translations | `<entity>_translations(entity_id, locale, …)`, unique on `(entity_id, locale)` |
| Snapshots | Orders copy every value used for pricing. They never join to the live catalog for money. |
| Concurrency | `version INT` on `orders` for optimistic locking. `SELECT … FOR UPDATE` on stock and sequences. |

## 2. Entity overview

```mermaid
erDiagram
    USERS ||--o{ TENANT_MEMBERSHIPS : has
    TENANTS ||--o{ TENANT_MEMBERSHIPS : has
    TENANTS ||--|{ STALLS : owns
    STALLS ||--o{ STALL_HOURS : has
    STALLS ||--o{ DELIVERY_FEE_BANDS : has
    STALLS ||--|| STALL_POLICIES : has
    FISH_SPECIES ||--o{ PRODUCTS : classifies
    STALLS ||--o{ PRODUCTS : sells
    PRODUCTS ||--o{ PRODUCT_PREPARATIONS : offers
    PREPARATION_STYLES ||--o{ PRODUCT_PREPARATIONS : defines
    PRODUCTS ||--o{ DAILY_STOCK : stocked
    USERS ||--o{ CUSTOMER_ADDRESSES : saves
    USERS ||--o{ ORDERS : places
    STALLS ||--o{ ORDERS : receives
    ORDERS ||--|{ ORDER_ITEMS : contains
    ORDERS ||--o{ ORDER_STATUS_HISTORY : logs
    ORDERS ||--o{ BILL_APPROVALS : requests
    ORDERS ||--o{ PAYMENTS : paid_by
    PAYMENTS ||--o{ REFUNDS : refunded_by
    ORDERS ||--o{ ORDER_ISSUES : disputes
    ROLES ||--o{ ROLE_PERMISSIONS : grants
    PERMISSIONS ||--o{ ROLE_PERMISSIONS : in
    TENANT_MEMBERSHIPS ||--o{ MEMBERSHIP_PERMISSIONS : granted
```

## 3. Tables

### 3.1 Reference and platform (not tenant-scoped)

**states** — `id, code (e.g. KL), name_en, is_enabled`
**state_translations** — `state_id, locale, name`
**districts** — `id, state_id, code, name_en, is_enabled` · **district_translations**
**locales** — `code (en, ml), name, is_enabled, sort_order`

**fish_species** — `id, public_id, category (FISH|PRAWN|CRAB|SQUID|SHELLFISH|DRIED|OTHER), scientific_name, default_sale_unit, image_key, is_active`
**fish_species_translations** — `species_id, locale, name, aliases (JSON array of search terms)`
  *Examples: Mathi / Sardine (മത്തി), Ayala / Mackerel (അയല), Neymeen / Seer fish (നെയ്മീൻ), Karimeen / Pearl spot (കരിമീൻ), Chemmeen / Prawn (ചെമ്മീൻ), Koonthal / Squid (കൂന്തൽ), Njandu / Crab (ഞണ്ട്).*
  Full-text or `LIKE` indexes on name and aliases support search in both scripts.

**preparation_styles** — `id, code (WHOLE|CLEANED|CURRY_CUT|FRY_CUT|FILLET|STEAK|…), default_yield_pct, is_active` · **preparation_style_translations**

**platform_settings** — `key (PK), value JSON, updated_by, updated_at`
  e.g. `max_delivery_radius_km=10`, `discovery_radius_km=15`, `max_tolerance_pct=15`, `default_accept_timeout_min=15`, `default_approval_timeout_min=15`, `new_customer_max_active_orders=2`, `new_customer_max_order_amount=2000`, `complaint_window_hours=6`.

### 3.2 Identity

**users**

| Column | Type | Notes |
|---|---|---|
| id, public_id | | |
| phone_e164 | VARCHAR(16) NULL UNIQUE | Required for customers (service rule) |
| email | VARCHAR(254) NULL UNIQUE | Stored lower-cased |
| username | VARCHAR(64) NULL UNIQUE | Employees without a phone or email |
| password_hash | VARCHAR(255) | Argon2id |
| full_name | VARCHAR(120) | |
| preferred_locale | VARCHAR(8) | FK → locales.code |
| platform_role | VARCHAR(32) | `CUSTOMER`, `SUPER_ADMIN`, `NONE` (staff-only) |
| status | VARCHAR(32) | `ACTIVE`, `SUSPENDED`, `DELETED` |
| phone_verified_at, email_verified_at | DATETIME(6) NULL | |
| must_change_password | BOOLEAN | |
| failed_login_count, locked_until, last_login_at | | |
| totp_secret_enc | VARBINARY NULL | Encrypted. Super admins. |
| marketing_consent_at, terms_accepted_at, terms_version | | DPDP consent trail |

CHECK: at least one of `phone_e164`, `email`, `username` is not null.

**auth_sessions** — `id, user_id, family_id, refresh_token_hash, user_agent, ip, created_at, last_used_at, expires_at, revoked_at, revoked_reason` · index `(user_id, revoked_at)`
**auth_tokens** — `id, user_id, purpose (EMAIL_VERIFY|PASSWORD_RESET|PHONE_OTP), token_hash, expires_at, used_at` · index `(purpose, token_hash)`

**customer_addresses** — `id, public_id, user_id, label, contact_name, contact_phone, line1, line2, landmark, locality, district_id, state_id, pincode CHAR(6), location POINT SRID 4326 NOT NULL, is_default, deleted_at`

### 3.3 Tenancy, stalls and access

**tenants**

| Column | Notes |
|---|---|
| id, public_id | |
| legal_name, display_name | |
| status | `PENDING_APPROVAL`, `ACTIVE`, `REJECTED`, `SUSPENDED` |
| plan_code | `PILOT` default. Future: subscription plans. |
| gstin | NULL. Format-validated if provided. |
| submitted_at, reviewed_by, reviewed_at, review_note | |
| suspended_at, suspended_reason | |

**tenant_memberships** (T) — `id, tenant_id, user_id, role_code, status (ACTIVE|INACTIVE), created_by` · UNIQUE `(tenant_id, user_id)`
**roles** — `id, code (OWNER|EMPLOYEE; future MANAGER|COUNTER_STAFF), tenant_id NULL (NULL = system role; future custom roles), name`
**permissions** — `id, code (e.g. orders.finalize_bill), description, owner_only`
**role_permissions** — `role_id, permission_id` (default grants for templates)
**membership_permissions** (T) — `membership_id, permission_id, granted_by, granted_at` (per-employee grants)
**membership_stalls** (T) — *future*: `membership_id, stall_id` to limit staff to certain branches

**stalls** (T)

| Column | Notes |
|---|---|
| id, public_id, tenant_id | |
| slug | Unique, used for shareable URLs |
| contact_phone, whatsapp_phone | |
| address_line1, line2, landmark, locality, district_id, state_id, pincode | |
| location | `POINT SRID 4326 NOT NULL`, SPATIAL INDEX |
| fssai_number | VARCHAR(14) NULL |
| upi_id, upi_qr_media_id | |
| status | `DRAFT`, `ACTIVE`, `PAUSED` |
| is_open_override | `NULL` follows hours, `TRUE` / `FALSE` forced (manual switch) |
| pickup_enabled, delivery_enabled | |
| delivery_radius_km | DECIMAL(4,1) |
| min_order_amount, min_order_applies_to_pickup | |
| free_delivery_threshold | NULL means not offered |
| cover_media_id | |

**stall_translations** — `stall_id, locale, display_name, description, cancellation_policy_text`
**stall_hours** (T,S) — `stall_id, day_of_week (1–7), opens_at TIME, closes_at TIME` (several rows a day allowed for split shifts)
**stall_closures** (T,S) — `stall_id, date, reason`
**delivery_fee_bands** (T,S) — `stall_id, from_km, to_km, fee` · validated as non-overlapping and contiguous
**stall_policies** (T,S, 1:1) — `stall_id, default_billing_basis, tolerance_pct, accept_timeout_min, approval_timeout_min, pickup_hold_hours, complaint_window_hours`

### 3.4 Catalog and stock

**products** (T,S)

| Column | Notes |
|---|---|
| id, public_id, tenant_id, stall_id, species_id | |
| sale_unit | `KG`, `PIECE`, `PACK` |
| billing_basis | `GROSS`, `NET` |
| is_weight_variable | TRUE for KG items and weighed pieces |
| unit_price | DECIMAL(12,2) |
| min_qty, qty_step, max_qty_per_order | |
| approx_piece_weight_kg | For PIECE items |
| image_media_id, is_active, sort_order, deleted_at | |

**product_translations** — `product_id, locale, display_name, description` (falls back to the species name)
**product_preparations** (T,S) — `product_id, preparation_style_id, charge_type (NONE|PER_KG|PER_PIECE|FLAT_PER_LINE), charge_amount, expected_yield_pct, is_default, is_active` · UNIQUE `(product_id, preparation_style_id)`
**product_price_history** (T,S) — `product_id, old_price, new_price, changed_by, changed_at`

**daily_stock** (T,S) — `id, product_id, business_date DATE, qty_available, qty_reserved, qty_sold, is_sold_out, arrived_at, freshness_note, updated_by` · UNIQUE `(product_id, business_date)` · CHECK `qty_reserved ≥ 0`

### 3.5 Orders and billing

**orders** (T,S)

| Group | Columns |
|---|---|
| Identity | id, public_id, order_number (UNIQUE per stall), tenant_id, stall_id, customer_id, version |
| State | status, bill_status (`ESTIMATED`, `PENDING_APPROVAL`, `FINALIZED`), payment_status (`UNPAID`, `PARTIALLY_PAID`, `PAID`, `PARTIALLY_REFUNDED`, `REFUNDED`) |
| Fulfilment | fulfilment_type (`PICKUP`, `DELIVERY`), delivery_address_snapshot JSON, delivery_location POINT NULL, distance_km, customer_note |
| Policy snapshot | tolerance_pct, billing policy JSON (timeouts, rounding mode), stall_name_snapshot, stall_upi_id_snapshot |
| Estimate | items_estimated, prep_estimated, delivery_fee, rounding_adjustment_est, total_estimated, approved_max_amount |
| Final | items_final, prep_final, rounding_adjustment_final, total_final, finalized_at, finalized_by, finalize_mode (`AUTO`, `CAPPED`, `ADJUSTED`, `CUSTOMER_APPROVED`, `PHONE_APPROVED`) |
| Payment | payment_method_selected (`CASH`, `UPI_DIRECT`), amount_paid, amount_refunded |
| Lifecycle times | placed_at, accepted_at, preparing_at, ready_at, out_for_delivery_at, completed_at, cancelled_at, cancelled_by_role, cancel_reason_code, cancel_reason_text, accept_deadline_at |

Indexes: `(tenant_id, stall_id, status, placed_at)`, `(customer_id, placed_at)`, `(status, accept_deadline_at)` for the worker.

**order_items** (T,S)
- `id, order_id, product_id`
- Snapshots: `species_id`, `product_name_snapshot` (JSON per locale), `preparation_style_code`, `preparation_name_snapshot`, `sale_unit`, `billing_basis`, `is_weight_variable`, `unit_price`, `prep_charge_type`, `prep_charge_amount`, `expected_yield_pct`
- Estimate: `requested_qty`, `item_estimated`, `prep_estimated`, `line_estimated`
- Actuals: `actual_gross_weight`, `actual_net_weight`, `billed_qty`, `item_final`, `prep_final`, `line_final`
- `line_status` (`PENDING`, `WEIGHED`, `REDUCED`, `UNAVAILABLE`), `weighed_by`, `weighed_at`

**order_status_history** (T) — `order_id, from_status, to_status, actor_user_id, actor_role, reason_code, reason_text, created_at`
**bill_approvals** (T) — `id, order_id, proposed_total, approved_max_at_request, requested_by, requested_at, expires_at, decision (PENDING|APPROVED|REJECTED|EXPIRED|SUPERSEDED), decided_at, channel (APP|PHONE), recorded_by`
**order_issues** (T) — `id, public_id, order_id, raised_by, type (QUALITY|SHORT_WEIGHT|WRONG_ITEM|DELIVERY|OTHER), description, media_ids JSON, status (OPEN|RESOLVED_REFUND|RESOLVED_REPLACEMENT|REJECTED), resolution_note, resolved_by, resolved_at`
**order_sequences** (T,S) — `stall_id, last_number` (row-locked to issue gapless order numbers)
**customer_blocks** (T) — `tenant_id, customer_id, reason, blocked_by` · UNIQUE `(tenant_id, customer_id)`

### 3.6 Payments

**payments** (T,S) — `id, public_id, order_id, method (CASH|UPI_DIRECT|GATEWAY), provider (MANUAL|RAZORPAY…), provider_ref, provider_status, amount, upi_utr VARCHAR(22) NULL, status (RECORDED|VOID), recorded_by, recorded_at, void_reason, void_of_payment_id`
**refunds** (T,S) — `id, public_id, payment_id, order_id, amount, method, reference, reason_code, reason_text, order_issue_id NULL, recorded_by, recorded_at`
*Invariants (service plus tests):* Σ refunds ≤ Σ payments per order. No updates or deletes; corrections use VOID or reversing rows.

*Future (not created in the MVP):* `invoices` and `invoice_sequences` (per stall per financial year, Apr–Mar), `subscription_plans`, `tenant_subscriptions`, `payment_webhook_events`.

### 3.7 Cross-cutting

**media** (T nullable for platform media) — `id, public_id, tenant_id, storage_key, content_type, bytes, width, height, uploaded_by`
**notifications** — `id, user_id, tenant_id NULL, type, payload JSON, read_at, created_at` · index `(user_id, read_at, created_at)`
**outbox_messages** — `id, channel (EMAIL|SMS|WHATSAPP|PUSH), recipient, template_code, locale, payload JSON, status (PENDING|SENT|FAILED), attempts, next_attempt_at, last_error`
**audit_logs** — `id, tenant_id NULL, actor_user_id NULL, actor_role, action, entity_type, entity_public_id, before JSON, after JSON, reason, ip, request_id, created_at` · insert-only. Index `(tenant_id, created_at)`, `(entity_type, entity_public_id)`.

## 4. Tenancy classification summary

| Not tenant-scoped | Tenant-scoped (T) | Tenant + stall (T,S) |
|---|---|---|
| users, auth_sessions, auth_tokens, customer_addresses, states, districts, locales, fish_species, preparation_styles, platform_settings, permissions, outbox_messages | tenants (is the tenant), tenant_memberships, membership_permissions, roles (custom), order_status_history, bill_approvals, order_issues, customer_blocks, media, audit_logs (nullable) | stalls, stall_hours, stall_closures, delivery_fee_bands, stall_policies, products, product_preparations, product_price_history, daily_stock, orders, order_items, order_sequences, payments, refunds |

Customers read their **own** orders through `orders.customer_id`, without any tenant context. Marketplace reads go through read-only services that filter on public, active data only.

## 5. Key queries and indexes
- **Serviceable stalls:** SPATIAL INDEX on `stalls.location`, MBR prefilter, then `ST_Distance_Sphere ≤ radius`, joined to `tenants.status='ACTIVE' AND stalls.status='ACTIVE'`.
- **Compare species:** `products(species_id, is_active)` + `daily_stock(product_id, business_date)`, limited to the serviceable stall IDs.
- **Stall order queue:** `orders(tenant_id, stall_id, status, placed_at)`.
- **Worker timeouts:** `orders(status, accept_deadline_at)`, `bill_approvals(decision, expires_at)`, `outbox_messages(status, next_attempt_at)`.

## 6. Extension points (no restructuring needed)

| Future need | How the design absorbs it |
|---|---|
| Multiple branches | Many `stalls` per tenant, plus `membership_stalls`. Lift the one-stall service rule. |
| Manager / Counter-staff roles | Rows in `roles` + `role_permissions` (templates) |
| More states and languages | Rows in `states`, `districts`, `locales` + `*_translations` + i18n JSON |
| Payment gateway | `payments.method=GATEWAY`, provider columns, `payment_webhook_events` |
| Subscriptions | `tenants.plan_code` → `subscription_plans`, `tenant_subscriptions` |
| Tax invoices | `invoices`, `invoice_sequences`, tax fields on product and order_item (default 0 / exempt) |
| Phone OTP | `auth_tokens.purpose=PHONE_OTP`, `users.phone_verified_at` |
| Delivery riders | `deliveries` table linked to orders. Fulfilment fields stay unchanged. |
| White-label / subdomains | `stalls.slug` already unique. Add `tenant_domains`. |
