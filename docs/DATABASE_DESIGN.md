# FishConnect — Database Design (MySQL 8)

| | |
|---|---|
| Version | **1.0 — submitted for owner approval** |
| Date | 2026-12-05 |
| Based on | `docs/SRS.md` v1.0 |
| Diagrams | [`docs/ER_DIAGRAM.md`](ER_DIAGRAM.md) |
| Supersedes | `docs/04-database-design.md` (v0.2) |
| Status | Design only. **No migrations or application files** until approved. |

## Contents
1. [Conventions](#1-conventions)
2. [Design decisions and changes to the SRS](#2-design-decisions-and-changes-to-the-srs)
3. [Entity catalog](#3-entity-catalog)
4. [Relationships](#4-relationships)
5. [Table definitions (DDL)](#5-table-definitions-ddl)
6. [Integrity guarantees](#6-integrity-guarantees)
7. [Stock lifecycle, cancellation and restoration rules](#7-stock-lifecycle-cancellation-and-restoration-rules)
8. [Important queries](#8-important-queries)
9. [Indexing strategy](#9-indexing-strategy)
10. [Sample records](#10-sample-records)
11. [Retention, archiving and operations](#11-retention-archiving-and-operations)
12. [Items to confirm](#12-items-to-confirm)

---

## 1. Conventions

| Topic | Rule |
|---|---|
| Engine / charset | InnoDB, `utf8mb4`, collation `utf8mb4_0900_ai_ci` (case- and accent-insensitive). Malayalam is fully supported. |
| Table names | `snake_case`, plural. Join tables are named `<a>_<b>`. |
| Primary keys | `id BIGINT UNSIGNED AUTO_INCREMENT` (small lookup tables use `INT` / `SMALLINT`). Internal only. |
| Public IDs | `public_id CHAR(26) CHARACTER SET ascii` holding a ULID, on every entity that appears in URLs or the API. Unique. |
| Foreign keys | Always declared. `ON DELETE RESTRICT ON UPDATE RESTRICT` unless stated otherwise. **There are no cascading deletes on business data.** |
| Tenancy columns | `tenant_id` on every tenant-owned row. `stall_id` on every stall-owned row. Composite FKs enforce consistency (§6.1). |
| **Weights** | **Integer grams.** `INT` for line and stock values (max ≈ 2,147 tonnes), `BIGINT` in aggregates. Column suffix `_g` when the value is always a weight. |
| Stock quantities | Integer **in the product's `stock_unit`**: `G` (grams) for weighed products, `PC` (pieces/packs) for counted products. Columns named `*_qty`. |
| **Money** | `DECIMAL(12,2)` in INR. Unit costs use `DECIMAL(12,4)` for precision. **Never FLOAT/DOUBLE.** |
| Price units | Weighed products are priced **per kg** (`DECIMAL(12,2)`). Line amount = `ROUND(grams × price_per_kg / 1000, 2)`, rounded half-up in the application with Python `Decimal`. |
| Percentages | `DECIMAL(5,2)` (e.g. 10.00 = 10%). |
| Enumerations | `VARCHAR(n)` + `CHECK (col IN (...))`. Easier to evolve than MySQL `ENUM`. |
| Booleans | `TINYINT(1) NOT NULL DEFAULT 0`. |
| Timestamps | `DATETIME(6)` in **UTC**: `created_at`, `updated_at`. **`business_date DATE`** = IST calendar date, computed by the application. |
| Soft delete | Only for master/config data (`deleted_at` or `is_active`). **Financial, stock and history rows are never deleted.** |
| Optimistic locking | `version INT UNSIGNED NOT NULL DEFAULT 0` on rows edited by several users (orders, stock_levels, credit_accounts, carts). |
| Geo | `POINT NOT NULL SRID 4326` + `SPATIAL INDEX`. Note that MySQL uses **latitude-longitude** axis order for SRID 4326. |
| JSON | Only for snapshots, flexible settings and audit payloads. Never for data that is queried relationally. |

Standard columns, written in full in the DDL:
```sql
created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)
```

---

## 2. Design decisions and changes to the SRS

| # | Decision | Reason | SRS impact |
|---|---|---|---|
| D1 | **Weights are integer grams** in storage. The UI still shows and accepts kg (`1.060 kg`) and grams. | You asked for it. Integer arithmetic is exact, and grams are the scale resolution. | CR-01 storage changes from kg DECIMAL(10,3) to INT grams. The behaviour is unchanged. |
| D2 | **Stock can never go negative.** `CHECK (on_hand_qty >= 0)` on `stock_levels` and `CHECK (remaining_qty >= 0)` on batches, plus conditional updates. | You asked for it. It guarantees data integrity. | **CR-19 changes:** a walk-in sale larger than system stock is no longer recorded with negative stock. The counter screen offers **"Add missing stock"**: one tap posts an `UNRECORDED_ARRIVAL` batch, flagged for owner review (needs `stock.adjust`, or an automatic alert if the stall allows it). The fish can still always be sold, and the stock still never goes negative. **Please confirm.** |
| D3 | **Arrivals are purchases.** A daily arrival (M06) is a `purchases` row with optional supplier and cost. The full supplier module (M07, R2) adds payments and ledger entries to the same tables. | One model, no migration in R2 | None |
| D4 | **Inventory is batch-based with an immutable movement ledger.** `stock_levels` is a cached summary, kept in the same transaction and verified by reconciliation. | FIFO cost, freshness (arrival date), audit, fast reads | Matches CR-15/21 |
| D5 | **Reservations are per order line, not per batch.** Batches are allocated FIFO only at finalization. | Weight isn't known until weighing, and walk-in sales consume batches meanwhile. | Matches CR-16 |
| D6 | **Server-side carts** (one active cart per customer, one stall per cart) | Cross-device, price-change detection | Replaces the client-only cart in the architecture v0.2 |
| D7 | **Payments are a single table** targeting exactly one of: order, walk-in sale, or credit account (repayment). Refunds reference a payment. | Unified cash and UPI reporting, simple reconciliation | None |
| D8 | **Financial and history tables are append-only**, enforced by triggers and database privileges. Corrections are reversal rows. | Preserves the financial records | Matches NFR-09 |
| D9 | **Composite FKs carry `stall_id`/`tenant_id`**, so the database itself rejects a row linking two stalls' data. | Cross-stall protection that doesn't depend only on application code | Matches NFR-05 |
| D10 | Subscription and review tables are created in R1 migrations but **unused** until R2/R3 | Avoids risky schema changes later | None |

---

## 3. Entity catalog

Scope: **P** = platform (no tenant), **T** = tenant-owned, **S** = stall-owned (has `tenant_id` + `stall_id`). Release = first release that writes to the table.

| Domain | Table | Scope | Rel | Description |
|---|---|---|---|---|
| Reference | `locales` | P | R1 | Supported languages (en, ml) |
| | `states`, `districts` | P | R1 | Regions. Kerala is enabled first. |
| | `platform_settings` | P | R1 | Key/value platform policies and caps |
| | `categories`, `category_translations` | P | R1 | Fish categories |
| | `fish_species`, `fish_species_translations` | P | R1 | Species master with EN/ML names |
| | `species_search_terms` | P | R1 | Normalized names and aliases for bilingual prefix search |
| | `preparation_styles`, `preparation_style_translations` | P | R1 | Whole, cleaned, curry cut… |
| Identity | `users` | P | R1 | All people: customers, staff, admins |
| | `auth_sessions` | P | R1 | Refresh-token sessions (rotation, revocation) |
| | `auth_tokens` | P | R1 | Email verification, password reset, (R3) OTP |
| | `user_addresses` | P | R1 | Customer saved addresses with geo point |
| Tenancy | `tenants` | T(root) | R1 | Fish business |
| | `tenant_status_history` | T | R1 | Approval and suspension trail |
| | `stalls` | S(root) | R1 | Stall/branch: profile, geo, fulfilment |
| | `stall_translations` | S | R1 | Name, description, policies per language |
| | `stall_hours`, `stall_closures` | S | R1 | Opening sessions and holiday dates |
| | `delivery_fee_bands` | S | R1 | Distance → fee |
| | `stall_policies` | S | R1 | Tolerance, timeouts, stock policy (1:1 with stall) |
| | `media` | T/P | R1 | Uploaded images metadata |
| Access | `permissions` | P | R1 | Permission catalog |
| | `roles`, `role_permissions` | P/T | R1 | System roles (OWNER, EMPLOYEE) and R2 templates |
| | `tenant_memberships` | T | R1 | User ↔ tenant with role |
| | `membership_permissions` | T | R1 | Per-employee grants |
| Catalog | `products`, `product_translations` | S | R1 | Stall product = species + grade + form |
| | `product_preparations` | S | R1 | Preparation options with charge and yield |
| | `product_prices` | S | R1 | Immutable price history |
| | `daily_price_confirmations` | S | R1 | Daily price board confirmation |
| Inventory | `stock_levels` | S | R1 | Per-product summary: on-hand, reserved, buffer |
| | `inventory_batches` | S | R1 | Lots with arrival time, remaining qty and cost |
| | `stock_movements` | S | R1 | Immutable ledger of every stock change per batch |
| | `stock_reservations` | S | R1 | Holds for online order lines |
| | `stock_adjustments` | S | R1 | Manual corrections (header for movements) |
| | `wastage_entries` | S | R1 | Wastage records (header for movements) |
| | `day_closes`, `day_close_lines` | S | R1 | End-of-day physical count |
| Purchasing | `suppliers` | T | R1 (light) / R2 | Supplier master |
| | `purchases` | S | R1 | Arrival / purchase bill header |
| | `purchase_items` | S | R1 | Lines → one batch each |
| | `purchase_charges` | S | R2 | Ice, transport, commission… |
| | `supplier_transactions` | T | R2 | Supplier ledger (payables) |
| Customers | `stall_customers` | T | R1 | Stall's own customer list (walk-in, credit, online link) |
| | `credit_accounts` | T | R2 | Credit settings and cached balance |
| | `credit_transactions` | S | R2 | Immutable credit ledger |
| Online sales | `carts`, `cart_items` | S | R1 | Server-side single-stall cart |
| | `orders` | S | R1 | Online order with estimate and final bill |
| | `order_items` | S | R1 | Lines with price/prep snapshots and actual weights |
| | `order_status_history` | S | R1 | Every state change |
| | `bill_approvals` | S | R1 | Over-maximum approval requests |
| | `order_issues` | S | R1 | Complaints after completion |
| Walk-in | `walkin_sales`, `walkin_sale_items` | S | R1 | Counter sales |
| Money | `payments` | S | R1 | Money received (order, walk-in, credit repayment) |
| | `refunds` | S | R1 | Money returned against a payment |
| | `expense_categories` | P/T | R1 | Platform defaults + stall custom |
| | `expenses` | S | R1 | Running costs |
| Reviews | `reviews`, `review_replies`, `review_reports` | S | R2 | Verified-buyer reviews |
| Subscriptions | `subscription_plans` | P | R3 | Plan catalog |
| | `tenant_subscriptions` | T | R1 (PILOT row) / R3 | Tenant plan periods |
| | `subscription_invoices`, `subscription_payments` | T | R3 | Platform billing |
| Cross-cutting | `document_sequences` | S | R1 | Gapless order/receipt/invoice numbers |
| | `idempotency_keys` | P | R1 | Duplicate-request protection |
| | `notifications` | P | R1 | In-app notifications |
| | `outbox_messages` | P | R1 | Email (later SMS/push) delivery queue |
| | `audit_logs` | T/P | R1 | Immutable audit trail |

---

## 4. Relationships

| Parent | Child | Cardinality | Notes |
|---|---|---|---|
| tenants | stalls | 1 : 1..n | R1 enforces exactly 1 in the service layer. The schema allows branches. |
| tenants | tenant_memberships | 1 : n | Unique (tenant, user) |
| users | tenant_memberships | 1 : n | A user can work at several tenants (R3) and also be a customer |
| tenant_memberships | membership_permissions | 1 : n | |
| stalls | stall_policies | 1 : 1 | PK = stall_id |
| fish_species | products | 1 : n | Every product links to a species (comparison) |
| products | product_prices | 1 : n | Immutable history. `products.current_price_id` points at the latest. |
| products | stock_levels | 1 : 1 | PK = product_id |
| products | inventory_batches | 1 : n | |
| purchases | purchase_items | 1 : 1..n | |
| purchase_items | inventory_batches | 1 : 0..1 | Each posted line creates exactly one batch |
| inventory_batches | stock_movements | 1 : n | Every movement belongs to one batch |
| orders | order_items | 1 : 1..n | |
| order_items | stock_reservations | 1 : 0..1 | Unique per order item |
| orders | order_status_history, bill_approvals, order_issues | 1 : n | |
| orders / walkin_sales / credit_accounts | payments | 1 : n | Exactly one parent per payment |
| payments | refunds | 1 : n | Σ refunds ≤ payment amount |
| tenants | stall_customers | 1 : n | Unique (tenant, phone) |
| users | stall_customers | 1 : n | Optional link (one per tenant) |
| stall_customers | credit_accounts | 1 : 0..1 | |
| credit_accounts | credit_transactions | 1 : n | |
| users | carts | 1 : n | Only one ACTIVE cart per customer |
| subscription_plans | tenant_subscriptions | 1 : n | One CURRENT subscription per tenant |
| tenant_subscriptions | subscription_invoices | 1 : n | |
| orders | reviews | 1 : 0..1 | |

---

## 5. Table definitions (DDL)

> This DDL is the **design specification**. The Alembic migrations are generated from it only after approval.
> Only some `CHECK` constraints are listed. Every enumeration column has one.

### 5.1 Reference data (platform)

```sql
CREATE TABLE locales (
  code        VARCHAR(8)  NOT NULL PRIMARY KEY,          -- 'en','ml'
  name        VARCHAR(50) NOT NULL,
  is_enabled  TINYINT(1)  NOT NULL DEFAULT 1,
  sort_order  SMALLINT    NOT NULL DEFAULT 0
);

CREATE TABLE states (
  id          SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  code        CHAR(2)      NOT NULL UNIQUE,              -- 'KL'
  gst_code    CHAR(2)      NULL,                         -- '32'
  name_en     VARCHAR(60)  NOT NULL,
  name_ml     VARCHAR(60)  NULL,
  is_enabled  TINYINT(1)   NOT NULL DEFAULT 0
);

CREATE TABLE districts (
  id          SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  state_id    SMALLINT UNSIGNED NOT NULL,
  code        VARCHAR(10)  NOT NULL,
  name_en     VARCHAR(60)  NOT NULL,
  name_ml     VARCHAR(60)  NULL,
  is_enabled  TINYINT(1)   NOT NULL DEFAULT 1,
  UNIQUE KEY uk_districts_state_code (state_id, code),
  CONSTRAINT fk_districts_state FOREIGN KEY (state_id) REFERENCES states(id)
);

CREATE TABLE platform_settings (
  setting_key  VARCHAR(80) NOT NULL PRIMARY KEY,         -- 'max_tolerance_pct'
  value_json   JSON        NOT NULL,
  updated_by   BIGINT UNSIGNED NULL,
  updated_at   DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)
);

CREATE TABLE categories (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  code        VARCHAR(40)  NOT NULL UNIQUE,              -- 'SEA_FISH','PRAWNS'
  sort_order  SMALLINT     NOT NULL DEFAULT 0,
  is_active   TINYINT(1)   NOT NULL DEFAULT 1
);

CREATE TABLE category_translations (
  category_id INT UNSIGNED NOT NULL,
  locale      VARCHAR(8)   NOT NULL,
  name        VARCHAR(80)  NOT NULL,
  PRIMARY KEY (category_id, locale),
  CONSTRAINT fk_cat_tr_cat    FOREIGN KEY (category_id) REFERENCES categories(id),
  CONSTRAINT fk_cat_tr_locale FOREIGN KEY (locale)      REFERENCES locales(code)
);

CREATE TABLE fish_species (
  id                 INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id          CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  category_id        INT UNSIGNED NOT NULL,
  scientific_name    VARCHAR(120) NULL,
  default_sale_unit  VARCHAR(16)  NOT NULL DEFAULT 'KG',
  image_media_id     BIGINT UNSIGNED NULL,
  seasonality_note   VARCHAR(255) NULL,
  is_active          TINYINT(1)   NOT NULL DEFAULT 1,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_species_category FOREIGN KEY (category_id) REFERENCES categories(id),
  CONSTRAINT ck_species_unit CHECK (default_sale_unit IN ('KG','PIECE_FIXED','PIECE_WEIGHED','PACK'))
);

CREATE TABLE fish_species_translations (
  species_id  INT UNSIGNED NOT NULL,
  locale      VARCHAR(8)   NOT NULL,
  name        VARCHAR(80)  NOT NULL,                     -- 'Ayala' / 'അയല'
  description VARCHAR(500) NULL,
  PRIMARY KEY (species_id, locale),
  CONSTRAINT fk_sp_tr_species FOREIGN KEY (species_id) REFERENCES fish_species(id),
  CONSTRAINT fk_sp_tr_locale  FOREIGN KEY (locale)     REFERENCES locales(code)
);

-- Names + aliases, normalized (lower-case, NFC, no punctuation) for prefix search in both scripts
CREATE TABLE species_search_terms (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  species_id  INT UNSIGNED NOT NULL,
  locale      VARCHAR(8)   NOT NULL,
  term        VARCHAR(80)  NOT NULL,                     -- as displayed: 'Chaala'
  term_norm   VARCHAR(80)  NOT NULL,                     -- 'chaala'
  is_primary  TINYINT(1)   NOT NULL DEFAULT 0,
  UNIQUE KEY uk_sst_species_term (species_id, term_norm),
  KEY ix_sst_term (term_norm),                           -- prefix LIKE 'cha%'
  CONSTRAINT fk_sst_species FOREIGN KEY (species_id) REFERENCES fish_species(id)
);

CREATE TABLE preparation_styles (
  id                 INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  code               VARCHAR(40)  NOT NULL UNIQUE,       -- 'WHOLE','CLEANED','CURRY_CUT'
  default_yield_pct  DECIMAL(5,2) NOT NULL DEFAULT 100.00,
  is_active          TINYINT(1)   NOT NULL DEFAULT 1,
  CONSTRAINT ck_ps_yield CHECK (default_yield_pct > 0 AND default_yield_pct <= 100)
);

CREATE TABLE preparation_style_translations (
  preparation_style_id INT UNSIGNED NOT NULL,
  locale       VARCHAR(8)   NOT NULL,
  name         VARCHAR(80)  NOT NULL,
  description  VARCHAR(300) NULL,
  PRIMARY KEY (preparation_style_id, locale),
  CONSTRAINT fk_ps_tr_ps     FOREIGN KEY (preparation_style_id) REFERENCES preparation_styles(id),
  CONSTRAINT fk_ps_tr_locale FOREIGN KEY (locale) REFERENCES locales(code)
);
```

### 5.2 Identity

```sql
CREATE TABLE users (
  id                    BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id             CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  phone_e164            VARCHAR(16)  NULL UNIQUE,         -- '+919876543210'
  email                 VARCHAR(254) NULL UNIQUE,         -- stored lower-case
  username              VARCHAR(64)  NULL UNIQUE,         -- employees
  password_hash         VARCHAR(255) NOT NULL,            -- argon2id
  full_name             VARCHAR(120) NOT NULL,
  preferred_locale      VARCHAR(8)   NOT NULL DEFAULT 'en',
  platform_role         VARCHAR(16)  NOT NULL DEFAULT 'CUSTOMER',
  status                VARCHAR(16)  NOT NULL DEFAULT 'ACTIVE',
  phone_verified_at     DATETIME(6)  NULL,
  email_verified_at     DATETIME(6)  NULL,
  must_change_password  TINYINT(1)   NOT NULL DEFAULT 0,
  failed_login_count    SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  locked_until          DATETIME(6)  NULL,
  last_login_at         DATETIME(6)  NULL,
  totp_secret_enc       VARBINARY(255) NULL,              -- encrypted, super admins
  terms_version         VARCHAR(20)  NULL,
  terms_accepted_at     DATETIME(6)  NULL,
  no_show_count_30d     SMALLINT UNSIGNED NOT NULL DEFAULT 0,  -- maintained by job
  completed_orders_count INT UNSIGNED NOT NULL DEFAULT 0,      -- new-customer limits
  anonymized_at         DATETIME(6)  NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_users_locale FOREIGN KEY (preferred_locale) REFERENCES locales(code),
  CONSTRAINT ck_users_role   CHECK (platform_role IN ('CUSTOMER','SUPER_ADMIN','NONE')),
  CONSTRAINT ck_users_status CHECK (status IN ('ACTIVE','SUSPENDED','DELETED')),
  CONSTRAINT ck_users_login_id CHECK (phone_e164 IS NOT NULL OR email IS NOT NULL OR username IS NOT NULL)
);

CREATE TABLE auth_sessions (
  id                  BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id             BIGINT UNSIGNED NOT NULL,
  family_id           CHAR(26) CHARACTER SET ascii NOT NULL,   -- rotation family
  refresh_token_hash  CHAR(64) CHARACTER SET ascii NOT NULL UNIQUE, -- SHA-256 hex
  user_agent          VARCHAR(255) NULL,
  ip_address          VARBINARY(16) NULL,
  created_at          DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  last_used_at        DATETIME(6) NULL,
  expires_at          DATETIME(6) NOT NULL,
  revoked_at          DATETIME(6) NULL,
  revoked_reason      VARCHAR(40) NULL,
  KEY ix_sessions_user (user_id, revoked_at),
  KEY ix_sessions_family (family_id),
  CONSTRAINT fk_sessions_user FOREIGN KEY (user_id) REFERENCES users(id)
);

CREATE TABLE auth_tokens (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id     BIGINT UNSIGNED NOT NULL,
  purpose     VARCHAR(20) NOT NULL,
  token_hash  CHAR(64) CHARACTER SET ascii NOT NULL,
  expires_at  DATETIME(6) NOT NULL,
  used_at     DATETIME(6) NULL,
  created_at  DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_tokens_hash (purpose, token_hash),
  KEY ix_tokens_user (user_id, purpose),
  CONSTRAINT fk_tokens_user FOREIGN KEY (user_id) REFERENCES users(id),
  CONSTRAINT ck_tokens_purpose CHECK (purpose IN ('EMAIL_VERIFY','PASSWORD_RESET','PHONE_OTP','INVITE'))
);

CREATE TABLE user_addresses (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id      CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  user_id        BIGINT UNSIGNED NOT NULL,
  label          VARCHAR(30)  NOT NULL,                 -- 'Home'
  contact_name   VARCHAR(120) NOT NULL,
  contact_phone  VARCHAR(16)  NOT NULL,
  line1          VARCHAR(200) NOT NULL,
  line2          VARCHAR(200) NULL,
  landmark       VARCHAR(120) NULL,
  locality       VARCHAR(120) NOT NULL,
  district_id    SMALLINT UNSIGNED NOT NULL,
  pincode        CHAR(6)      NOT NULL,
  location       POINT NOT NULL SRID 4326,
  is_default     TINYINT(1)   NOT NULL DEFAULT 0,
  deleted_at     DATETIME(6)  NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  KEY ix_addr_user (user_id, deleted_at),
  CONSTRAINT fk_addr_user     FOREIGN KEY (user_id)     REFERENCES users(id),
  CONSTRAINT fk_addr_district FOREIGN KEY (district_id) REFERENCES districts(id),
  CONSTRAINT ck_addr_pincode  CHECK (pincode REGEXP '^[1-9][0-9]{5}$')
);
```

### 5.3 Tenancy, stalls and access

```sql
CREATE TABLE tenants (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id        CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  legal_name       VARCHAR(150) NOT NULL,
  status           VARCHAR(20)  NOT NULL DEFAULT 'DRAFT',
  plan_code        VARCHAR(30)  NOT NULL DEFAULT 'PILOT',     -- denormalized from current subscription
  gstin            CHAR(15)     NULL,
  submitted_at     DATETIME(6)  NULL,
  approved_at      DATETIME(6)  NULL,
  suspended_at     DATETIME(6)  NULL,
  created_by       BIGINT UNSIGNED NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  KEY ix_tenants_status (status),
  CONSTRAINT fk_tenants_creator FOREIGN KEY (created_by) REFERENCES users(id),
  CONSTRAINT ck_tenants_status CHECK (status IN
    ('DRAFT','PENDING_APPROVAL','CHANGES_REQUESTED','ACTIVE','REJECTED','SUSPENDED','CLOSED'))
);

CREATE TABLE tenant_status_history (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id     BIGINT UNSIGNED NOT NULL,
  from_status   VARCHAR(20) NULL,
  to_status     VARCHAR(20) NOT NULL,
  reason_code   VARCHAR(40) NULL,
  note          VARCHAR(1000) NULL,
  actor_user_id BIGINT UNSIGNED NOT NULL,
  created_at    DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  KEY ix_tsh_tenant (tenant_id, created_at),
  CONSTRAINT fk_tsh_tenant FOREIGN KEY (tenant_id) REFERENCES tenants(id),
  CONSTRAINT fk_tsh_actor  FOREIGN KEY (actor_user_id) REFERENCES users(id)
);

CREATE TABLE stalls (
  id                       BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id                CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id                BIGINT UNSIGNED NOT NULL,
  code                     VARCHAR(12)  NOT NULL UNIQUE,   -- short code for order numbers 'KVY01'
  slug                     VARCHAR(80)  NOT NULL UNIQUE,
  status                   VARCHAR(16)  NOT NULL DEFAULT 'DRAFT',
  contact_phone            VARCHAR(16)  NOT NULL,
  whatsapp_phone           VARCHAR(16)  NULL,
  address_line1            VARCHAR(200) NOT NULL,
  address_line2            VARCHAR(200) NULL,
  landmark                 VARCHAR(120) NULL,
  locality                 VARCHAR(120) NOT NULL,
  district_id              SMALLINT UNSIGNED NOT NULL,
  pincode                  CHAR(6)      NOT NULL,
  location                 POINT NOT NULL SRID 4326,
  fssai_number             CHAR(14)     NULL,
  upi_id                   VARCHAR(100) NULL,
  upi_payee_name           VARCHAR(100) NULL,
  upi_qr_media_id          BIGINT UNSIGNED NULL,
  cover_media_id           BIGINT UNSIGNED NULL,
  is_open_override         TINYINT(1)   NULL,              -- NULL = follow hours
  open_override_until      DATETIME(6)  NULL,
  pickup_enabled           TINYINT(1)   NOT NULL DEFAULT 1,
  delivery_enabled         TINYINT(1)   NOT NULL DEFAULT 0,
  delivery_radius_m        INT UNSIGNED NOT NULL DEFAULT 3000,
  min_order_delivery       DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  min_order_pickup         DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  free_delivery_threshold  DECIMAL(12,2) NULL,
  accepts_cash             TINYINT(1)   NOT NULL DEFAULT 1,
  accepts_upi              TINYINT(1)   NOT NULL DEFAULT 1,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_stalls_tenant_id (tenant_id, id),           -- target of composite FKs
  SPATIAL INDEX sx_stalls_location (location),
  KEY ix_stalls_status (status, tenant_id),
  CONSTRAINT fk_stalls_tenant   FOREIGN KEY (tenant_id)   REFERENCES tenants(id),
  CONSTRAINT fk_stalls_district FOREIGN KEY (district_id) REFERENCES districts(id),
  CONSTRAINT ck_stalls_status   CHECK (status IN ('DRAFT','ACTIVE','PAUSED','CLOSED')),
  CONSTRAINT ck_stalls_fssai    CHECK (fssai_number IS NULL OR fssai_number REGEXP '^[0-9]{14}$'),
  CONSTRAINT ck_stalls_money    CHECK (min_order_delivery >= 0 AND min_order_pickup >= 0)
);

CREATE TABLE stall_translations (
  stall_id                  BIGINT UNSIGNED NOT NULL,
  locale                    VARCHAR(8)    NOT NULL,
  display_name              VARCHAR(80)   NOT NULL,
  description               VARCHAR(1000) NULL,
  cancellation_policy       VARCHAR(2000) NULL,
  cleaning_policy           VARCHAR(2000) NULL,
  delivery_policy           VARCHAR(2000) NULL,
  PRIMARY KEY (stall_id, locale),
  CONSTRAINT fk_st_tr_stall  FOREIGN KEY (stall_id) REFERENCES stalls(id),
  CONSTRAINT fk_st_tr_locale FOREIGN KEY (locale)   REFERENCES locales(code)
);

CREATE TABLE stall_hours (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id    BIGINT UNSIGNED NOT NULL,
  stall_id     BIGINT UNSIGNED NOT NULL,
  day_of_week  TINYINT UNSIGNED NOT NULL,                  -- 1=Mon … 7=Sun
  opens_at     TIME NOT NULL,
  closes_at    TIME NOT NULL,
  KEY ix_hours_stall (stall_id, day_of_week),
  CONSTRAINT fk_hours_stall FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_hours CHECK (day_of_week BETWEEN 1 AND 7 AND closes_at > opens_at)
);

CREATE TABLE stall_closures (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id    BIGINT UNSIGNED NOT NULL,
  stall_id     BIGINT UNSIGNED NOT NULL,
  closure_date DATE NOT NULL,
  reason       VARCHAR(200) NULL,
  UNIQUE KEY uk_closure (stall_id, closure_date),
  CONSTRAINT fk_closure_stall FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id)
);

CREATE TABLE delivery_fee_bands (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id  BIGINT UNSIGNED NOT NULL,
  stall_id   BIGINT UNSIGNED NOT NULL,
  from_m     INT UNSIGNED NOT NULL,                         -- exclusive lower bound (0 = inclusive)
  to_m       INT UNSIGNED NOT NULL,                         -- inclusive upper bound
  fee        DECIMAL(12,2) NOT NULL,
  UNIQUE KEY uk_band (stall_id, from_m),
  CONSTRAINT fk_band_stall FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_band CHECK (to_m > from_m AND fee >= 0)
  -- contiguity / non-overlap validated in the service layer (cross-row rule)
);

CREATE TABLE stall_policies (
  stall_id                     BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  tenant_id                    BIGINT UNSIGNED NOT NULL,
  default_billing_basis        VARCHAR(8)   NOT NULL DEFAULT 'GROSS',
  tolerance_pct                DECIMAL(5,2) NOT NULL DEFAULT 10.00,
  accept_timeout_min           SMALLINT UNSIGNED NOT NULL DEFAULT 15,
  approval_timeout_min         SMALLINT UNSIGNED NOT NULL DEFAULT 15,
  pickup_hold_min              SMALLINT UNSIGNED NOT NULL DEFAULT 120,
  last_order_min_before_close  SMALLINT UNSIGNED NOT NULL DEFAULT 30,
  prep_minutes                 SMALLINT UNSIGNED NOT NULL DEFAULT 20,
  delivery_minutes_per_km      SMALLINT UNSIGNED NOT NULL DEFAULT 5,
  max_online_age_days          TINYINT UNSIGNED  NOT NULL DEFAULT 1,
  default_online_buffer_pct    DECIMAL(5,2) NOT NULL DEFAULT 0.00,
  allow_unrecorded_stock_add   TINYINT(1)   NOT NULL DEFAULT 1,    -- D2
  complaint_window_min         SMALLINT UNSIGNED NOT NULL DEFAULT 360,
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_policy_stall FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_policy CHECK (tolerance_pct BETWEEN 0 AND 25
                              AND default_billing_basis IN ('GROSS','NET'))
);

CREATE TABLE media (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id     CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id     BIGINT UNSIGNED NULL,                       -- NULL = platform media
  storage_key   VARCHAR(255) NOT NULL UNIQUE,               -- 'tenants/{ulid}/products/{ulid}.webp'
  content_type  VARCHAR(50)  NOT NULL,
  bytes         INT UNSIGNED NOT NULL,
  width         SMALLINT UNSIGNED NULL,
  height        SMALLINT UNSIGNED NULL,
  uploaded_by   BIGINT UNSIGNED NOT NULL,
  created_at    DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  KEY ix_media_tenant (tenant_id),
  CONSTRAINT fk_media_tenant FOREIGN KEY (tenant_id) REFERENCES tenants(id),
  CONSTRAINT fk_media_user   FOREIGN KEY (uploaded_by) REFERENCES users(id)
);

CREATE TABLE permissions (
  id           SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  code         VARCHAR(60)  NOT NULL UNIQUE,                -- 'orders.finalize_bill'
  scope        VARCHAR(10)  NOT NULL,                       -- 'TENANT' | 'PLATFORM'
  owner_only   TINYINT(1)   NOT NULL DEFAULT 0,
  description  VARCHAR(200) NOT NULL
);

CREATE TABLE roles (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id  BIGINT UNSIGNED NULL,                          -- NULL = system role/template
  code       VARCHAR(40) NOT NULL,                          -- OWNER, EMPLOYEE, (R2) MANAGER…
  name       VARCHAR(80) NOT NULL,
  tenant_key BIGINT UNSIGNED AS (IFNULL(tenant_id, 0)) STORED,
  UNIQUE KEY uk_roles_code (tenant_key, code),
  CONSTRAINT fk_roles_tenant FOREIGN KEY (tenant_id) REFERENCES tenants(id)
);

CREATE TABLE role_permissions (
  role_id        INT UNSIGNED NOT NULL,
  permission_id  SMALLINT UNSIGNED NOT NULL,
  PRIMARY KEY (role_id, permission_id),
  CONSTRAINT fk_rp_role FOREIGN KEY (role_id) REFERENCES roles(id),
  CONSTRAINT fk_rp_perm FOREIGN KEY (permission_id) REFERENCES permissions(id)
);

CREATE TABLE tenant_memberships (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id   CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id   BIGINT UNSIGNED NOT NULL,
  user_id     BIGINT UNSIGNED NOT NULL,
  role_id     INT UNSIGNED NOT NULL,
  status      VARCHAR(12) NOT NULL DEFAULT 'ACTIVE',
  created_by  BIGINT UNSIGNED NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_membership (tenant_id, user_id),
  UNIQUE KEY uk_membership_tenant_id (tenant_id, id),
  KEY ix_membership_user (user_id, status),
  CONSTRAINT fk_tm_tenant FOREIGN KEY (tenant_id) REFERENCES tenants(id),
  CONSTRAINT fk_tm_user   FOREIGN KEY (user_id)   REFERENCES users(id),
  CONSTRAINT fk_tm_role   FOREIGN KEY (role_id)   REFERENCES roles(id),
  CONSTRAINT ck_tm_status CHECK (status IN ('ACTIVE','INACTIVE','INVITED'))
);

CREATE TABLE membership_permissions (
  tenant_id      BIGINT UNSIGNED NOT NULL,
  membership_id  BIGINT UNSIGNED NOT NULL,
  permission_id  SMALLINT UNSIGNED NOT NULL,
  granted_by     BIGINT UNSIGNED NOT NULL,
  granted_at     DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (membership_id, permission_id),
  CONSTRAINT fk_mp_membership FOREIGN KEY (tenant_id, membership_id) REFERENCES tenant_memberships(tenant_id, id),
  CONSTRAINT fk_mp_perm       FOREIGN KEY (permission_id) REFERENCES permissions(id),
  CONSTRAINT fk_mp_granter    FOREIGN KEY (granted_by)    REFERENCES users(id)
);
```

### 5.4 Catalog and pricing

```sql
CREATE TABLE products (
  id                      BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id               CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id               BIGINT UNSIGNED NOT NULL,
  stall_id                BIGINT UNSIGNED NOT NULL,
  species_id              INT UNSIGNED NOT NULL,
  size_grade              VARCHAR(30)  NOT NULL DEFAULT '', -- 'MEDIUM' or '20-30/kg'; '' = ungraded
  form                    VARCHAR(10)  NOT NULL DEFAULT 'FRESH',
  sale_unit               VARCHAR(16)  NOT NULL,
  billing_basis           VARCHAR(8)   NOT NULL DEFAULT 'GROSS',
  stock_unit              VARCHAR(2)   NOT NULL,           -- 'G' | 'PC'
  min_qty                 INT UNSIGNED NOT NULL,           -- grams or pieces
  qty_step                INT UNSIGNED NOT NULL,
  max_qty_per_order       INT UNSIGNED NULL,
  approx_piece_weight_g   INT UNSIGNED NULL,               -- PIECE_WEIGHED
  pack_net_weight_g       INT UNSIGNED NULL,               -- PACK
  show_online             TINYINT(1)   NOT NULL DEFAULT 1,
  sell_walkin             TINYINT(1)   NOT NULL DEFAULT 1,
  is_active               TINYINT(1)   NOT NULL DEFAULT 1,
  is_locked               TINYINT(1)   NOT NULL DEFAULT 0, -- set on first sale; unit/basis immutable
  current_price_id        BIGINT UNSIGNED NULL,            -- latest product_prices row
  current_unit_price      DECIMAL(12,2) NULL,              -- denormalized for fast listing
  low_stock_threshold_qty INT UNSIGNED NULL,
  image_media_id          BIGINT UNSIGNED NULL,
  sort_order              SMALLINT NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_products_stall_id (stall_id, id),           -- target of composite FKs
  UNIQUE KEY uk_products_identity (stall_id, species_id, size_grade, form),
  KEY ix_products_species (species_id, is_active, show_online),
  CONSTRAINT fk_products_stall   FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_products_species FOREIGN KEY (species_id) REFERENCES fish_species(id),
  CONSTRAINT ck_products_unit  CHECK (sale_unit IN ('KG','PIECE_FIXED','PIECE_WEIGHED','PACK')),
  CONSTRAINT ck_products_basis CHECK (billing_basis IN ('GROSS','NET')),
  CONSTRAINT ck_products_stock_unit CHECK (
       (sale_unit IN ('KG','PIECE_WEIGHED') AND stock_unit = 'G')
    OR (sale_unit IN ('PIECE_FIXED','PACK') AND stock_unit = 'PC')),
  CONSTRAINT ck_products_qty CHECK (min_qty > 0 AND qty_step > 0 AND MOD(min_qty, qty_step) = 0),
  CONSTRAINT ck_products_piece CHECK (sale_unit <> 'PIECE_WEIGHED' OR approx_piece_weight_g BETWEEN 10 AND 20000)
);

CREATE TABLE product_translations (
  product_id    BIGINT UNSIGNED NOT NULL,
  locale        VARCHAR(8)   NOT NULL,
  display_name  VARCHAR(100) NULL,                          -- NULL → species name + grade
  description   VARCHAR(500) NULL,
  PRIMARY KEY (product_id, locale),
  CONSTRAINT fk_pr_tr_product FOREIGN KEY (product_id) REFERENCES products(id),
  CONSTRAINT fk_pr_tr_locale  FOREIGN KEY (locale)     REFERENCES locales(code)
);

CREATE TABLE product_preparations (
  id                    BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id             BIGINT UNSIGNED NOT NULL,
  stall_id              BIGINT UNSIGNED NOT NULL,
  product_id            BIGINT UNSIGNED NOT NULL,
  preparation_style_id  INT UNSIGNED NOT NULL,
  charge_type           VARCHAR(16)   NOT NULL DEFAULT 'NONE',
  charge_amount         DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  expected_yield_pct    DECIMAL(5,2)  NOT NULL DEFAULT 100.00,
  is_default            TINYINT(1)    NOT NULL DEFAULT 0,
  available_online      TINYINT(1)    NOT NULL DEFAULT 1,
  available_walkin      TINYINT(1)    NOT NULL DEFAULT 1,
  is_active             TINYINT(1)    NOT NULL DEFAULT 1,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_pp (product_id, preparation_style_id),
  UNIQUE KEY uk_pp_stall_id (stall_id, id),
  CONSTRAINT fk_pp_product FOREIGN KEY (stall_id, product_id) REFERENCES products(stall_id, id),
  CONSTRAINT fk_pp_stall   FOREIGN KEY (tenant_id, stall_id)  REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_pp_style   FOREIGN KEY (preparation_style_id) REFERENCES preparation_styles(id),
  CONSTRAINT ck_pp_charge  CHECK (charge_type IN ('NONE','PER_KG_GROSS','PER_PIECE','FLAT_PER_LINE')
                                  AND charge_amount >= 0
                                  AND expected_yield_pct BETWEEN 20 AND 100)
);

-- Immutable price history (no UPDATE/DELETE – see triggers §6.6)
CREATE TABLE product_prices (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id       BIGINT UNSIGNED NOT NULL,
  stall_id        BIGINT UNSIGNED NOT NULL,
  product_id      BIGINT UNSIGNED NOT NULL,
  unit_price      DECIMAL(12,2) NOT NULL,                   -- per kg (G products) or per piece/pack
  effective_from  DATETIME(6)   NOT NULL,
  business_date   DATE          NOT NULL,
  previous_price  DECIMAL(12,2) NULL,
  reason          VARCHAR(200)  NULL,
  set_by          BIGINT UNSIGNED NOT NULL,
  created_at      DATETIME(6)   NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_prices_stall_id (stall_id, id),
  KEY ix_prices_product_time (product_id, effective_from),
  CONSTRAINT fk_prices_product FOREIGN KEY (stall_id, product_id) REFERENCES products(stall_id, id),
  CONSTRAINT fk_prices_stall   FOREIGN KEY (tenant_id, stall_id)  REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_prices_user    FOREIGN KEY (set_by) REFERENCES users(id),
  CONSTRAINT ck_prices_value   CHECK (unit_price > 0 AND unit_price <= 100000)
);

ALTER TABLE products
  ADD CONSTRAINT fk_products_current_price FOREIGN KEY (stall_id, current_price_id)
      REFERENCES product_prices(stall_id, id);

CREATE TABLE daily_price_confirmations (
  tenant_id         BIGINT UNSIGNED NOT NULL,
  stall_id          BIGINT UNSIGNED NOT NULL,
  product_id        BIGINT UNSIGNED NOT NULL,
  business_date     DATE NOT NULL,
  product_price_id  BIGINT UNSIGNED NOT NULL,               -- price confirmed
  confirmed_by      BIGINT UNSIGNED NOT NULL,
  confirmed_at      DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (product_id, business_date),
  KEY ix_dpc_stall_date (stall_id, business_date),
  CONSTRAINT fk_dpc_product FOREIGN KEY (stall_id, product_id)       REFERENCES products(stall_id, id),
  CONSTRAINT fk_dpc_price   FOREIGN KEY (stall_id, product_price_id) REFERENCES product_prices(stall_id, id),
  CONSTRAINT fk_dpc_stall   FOREIGN KEY (tenant_id, stall_id)        REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_dpc_user    FOREIGN KEY (confirmed_by) REFERENCES users(id)
);
```

### 5.5 Purchasing (arrivals) and inventory

```sql
CREATE TABLE suppliers (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id        CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id        BIGINT UNSIGNED NOT NULL,
  name             VARCHAR(120) NOT NULL,
  supplier_type    VARCHAR(20)  NOT NULL DEFAULT 'OTHER',
  phone_e164       VARCHAR(16)  NULL,
  location_text    VARCHAR(200) NULL,
  opening_balance  DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  balance_cached   DECIMAL(12,2) NOT NULL DEFAULT 0.00,      -- + = stall owes supplier
  is_active        TINYINT(1)   NOT NULL DEFAULT 1,
  version          INT UNSIGNED NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_suppliers_tenant_id (tenant_id, id),
  UNIQUE KEY uk_suppliers_phone (tenant_id, phone_e164),
  CONSTRAINT fk_suppliers_tenant FOREIGN KEY (tenant_id) REFERENCES tenants(id),
  CONSTRAINT ck_suppliers_type CHECK (supplier_type IN
    ('BOAT_OWNER','AUCTIONEER','WHOLESALER','AGENT','FARM','OTHER'))
);

CREATE TABLE purchases (
  id                  BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id           CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id           BIGINT UNSIGNED NOT NULL,
  stall_id            BIGINT UNSIGNED NOT NULL,
  supplier_id         BIGINT UNSIGNED NULL,
  supplier_name_text  VARCHAR(120) NULL,                    -- R1 free text
  source_type         VARCHAR(16)  NOT NULL,
  arrived_at          DATETIME(6)  NOT NULL,
  business_date       DATE         NOT NULL,
  supplier_bill_no    VARCHAR(40)  NULL,
  items_amount        DECIMAL(12,2) NULL,                   -- NULL when cost unknown
  charges_amount      DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  total_amount        DECIMAL(12,2) NULL,
  paid_amount         DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  status              VARCHAR(10)  NOT NULL DEFAULT 'POSTED',
  void_reason         VARCHAR(200) NULL,
  client_txn_id       CHAR(36) CHARACTER SET ascii NOT NULL,  -- idempotency
  note                VARCHAR(500) NULL,
  created_by          BIGINT UNSIGNED NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_purchases_stall_id (stall_id, id),
  UNIQUE KEY uk_purchases_txn (stall_id, client_txn_id),
  KEY ix_purchases_date (stall_id, business_date),
  KEY ix_purchases_supplier (supplier_id, business_date),
  CONSTRAINT fk_purchases_stall    FOREIGN KEY (tenant_id, stall_id)    REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_purchases_supplier FOREIGN KEY (tenant_id, supplier_id) REFERENCES suppliers(tenant_id, id),
  CONSTRAINT fk_purchases_user     FOREIGN KEY (created_by) REFERENCES users(id),
  CONSTRAINT ck_purchases_source CHECK (source_type IN
    ('HARBOUR','AUCTION','WHOLESALER','OWN_BOAT','FARM','UNRECORDED','OTHER')),
  CONSTRAINT ck_purchases_status CHECK (status IN ('POSTED','VOID'))
);

CREATE TABLE purchase_items (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id         BIGINT UNSIGNED NOT NULL,
  stall_id          BIGINT UNSIGNED NOT NULL,
  purchase_id       BIGINT UNSIGNED NOT NULL,
  product_id        BIGINT UNSIGNED NOT NULL,
  quantity          INT UNSIGNED NOT NULL,                  -- grams or pieces (product.stock_unit)
  box_count         SMALLINT UNSIGNED NULL,
  rate              DECIMAL(12,2) NULL,                     -- per kg / per piece
  amount            DECIMAL(12,2) NULL,
  allocated_charges DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  landed_unit_cost  DECIMAL(12,4) NULL,                     -- per kg / per piece incl. charges
  quality_note      VARCHAR(200) NULL,
  UNIQUE KEY uk_pi_stall_id (stall_id, id),
  KEY ix_pi_purchase (purchase_id),
  CONSTRAINT fk_pi_purchase FOREIGN KEY (stall_id, purchase_id) REFERENCES purchases(stall_id, id),
  CONSTRAINT fk_pi_product  FOREIGN KEY (stall_id, product_id)  REFERENCES products(stall_id, id),
  CONSTRAINT fk_pi_stall    FOREIGN KEY (tenant_id, stall_id)   REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_pi CHECK (quantity > 0 AND quantity <= 2000000
                          AND (amount IS NULL OR amount >= 0) AND (rate IS NULL OR rate >= 0))
);

CREATE TABLE purchase_charges (                               -- R2
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id    BIGINT UNSIGNED NOT NULL,
  stall_id     BIGINT UNSIGNED NOT NULL,
  purchase_id  BIGINT UNSIGNED NOT NULL,
  charge_type  VARCHAR(16) NOT NULL,                        -- ICE, TRANSPORT, COMMISSION, LOADING, OTHER
  amount       DECIMAL(12,2) NOT NULL,
  CONSTRAINT fk_pc_purchase FOREIGN KEY (stall_id, purchase_id) REFERENCES purchases(stall_id, id),
  CONSTRAINT fk_pc_stall    FOREIGN KEY (tenant_id, stall_id)   REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_pc CHECK (amount >= 0)
);

-- Summary row per product: the single row locked for stock decisions
CREATE TABLE stock_levels (
  product_id         BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  tenant_id          BIGINT UNSIGNED NOT NULL,
  stall_id           BIGINT UNSIGNED NOT NULL,
  on_hand_qty        INT NOT NULL DEFAULT 0,                -- Σ batches.remaining_qty
  reserved_qty       INT NOT NULL DEFAULT 0,                -- Σ ACTIVE reservations
  online_buffer_qty  INT NOT NULL DEFAULT 0,
  is_sold_out_online TINYINT(1) NOT NULL DEFAULT 0,
  oldest_batch_arrived_at DATETIME(6) NULL,                 -- freshness display
  version            INT UNSIGNED NOT NULL DEFAULT 0,
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  KEY ix_sl_stall (stall_id),
  CONSTRAINT fk_sl_product FOREIGN KEY (stall_id, product_id) REFERENCES products(stall_id, id),
  CONSTRAINT fk_sl_stall   FOREIGN KEY (tenant_id, stall_id)  REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_sl_nonneg  CHECK (on_hand_qty >= 0 AND reserved_qty >= 0 AND online_buffer_qty >= 0)
);

CREATE TABLE inventory_batches (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id         CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id         BIGINT UNSIGNED NOT NULL,
  stall_id          BIGINT UNSIGNED NOT NULL,
  product_id        BIGINT UNSIGNED NOT NULL,
  purchase_item_id  BIGINT UNSIGNED NULL UNIQUE,            -- NULL for adjustment/unrecorded batches
  origin            VARCHAR(16)  NOT NULL,                  -- PURCHASE, ADJUSTMENT, UNRECORDED, RETURN
  arrived_at        DATETIME(6)  NOT NULL,
  business_date     DATE         NOT NULL,
  received_qty      INT UNSIGNED NOT NULL,
  remaining_qty     INT NOT NULL,
  unit_cost         DECIMAL(12,4) NULL,                     -- per kg / per piece; NULL = unknown
  status            VARCHAR(10)  NOT NULL DEFAULT 'OPEN',
  version           INT UNSIGNED NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_batches_stall_id (stall_id, id),
  KEY ix_batches_fifo (product_id, status, arrived_at, id),  -- FIFO allocation
  CONSTRAINT fk_batches_product FOREIGN KEY (stall_id, product_id)       REFERENCES products(stall_id, id),
  CONSTRAINT fk_batches_pi      FOREIGN KEY (stall_id, purchase_item_id) REFERENCES purchase_items(stall_id, id),
  CONSTRAINT fk_batches_stall   FOREIGN KEY (tenant_id, stall_id)        REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_batches_qty     CHECK (received_qty > 0 AND remaining_qty >= 0 AND remaining_qty <= received_qty),
  CONSTRAINT ck_batches_status  CHECK (status IN ('OPEN','DEPLETED','VOID')),
  CONSTRAINT ck_batches_origin  CHECK (origin IN ('PURCHASE','ADJUSTMENT','UNRECORDED','RETURN'))
);

-- Immutable ledger: one row per (batch, change). Never updated or deleted.
CREATE TABLE stock_movements (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id        BIGINT UNSIGNED NOT NULL,
  stall_id         BIGINT UNSIGNED NOT NULL,
  product_id       BIGINT UNSIGNED NOT NULL,
  batch_id         BIGINT UNSIGNED NOT NULL,
  movement_type    VARCHAR(20) NOT NULL,
  qty_delta        INT NOT NULL,                            -- + into stock, − out of stock
  unit_cost        DECIMAL(12,4) NULL,                      -- batch cost snapshot (COGS)
  source_type      VARCHAR(20) NOT NULL,                    -- PURCHASE_ITEM, ORDER_ITEM, WALKIN_ITEM, WASTAGE, ADJUSTMENT, DAY_CLOSE
  source_id        BIGINT UNSIGNED NOT NULL,
  reversal_of_id   BIGINT UNSIGNED NULL UNIQUE,             -- a movement can be reversed once
  posting_key      VARCHAR(120) CHARACTER SET ascii NOT NULL,
  business_date    DATE NOT NULL,
  created_by       BIGINT UNSIGNED NOT NULL,
  created_at       DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_sm_posting (stall_id, posting_key),         -- idempotent posting
  KEY ix_sm_product_date (product_id, business_date),
  KEY ix_sm_stall_date_type (stall_id, business_date, movement_type),
  KEY ix_sm_source (source_type, source_id),
  KEY ix_sm_batch (batch_id),
  CONSTRAINT fk_sm_batch    FOREIGN KEY (stall_id, batch_id)   REFERENCES inventory_batches(stall_id, id),
  CONSTRAINT fk_sm_product  FOREIGN KEY (stall_id, product_id) REFERENCES products(stall_id, id),
  CONSTRAINT fk_sm_stall    FOREIGN KEY (tenant_id, stall_id)  REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_sm_reversal FOREIGN KEY (reversal_of_id) REFERENCES stock_movements(id),
  CONSTRAINT fk_sm_user     FOREIGN KEY (created_by) REFERENCES users(id),
  CONSTRAINT ck_sm_delta    CHECK (qty_delta <> 0),
  CONSTRAINT ck_sm_type     CHECK (movement_type IN
    ('ARRIVAL','SALE_WALKIN','SALE_ONLINE','WASTAGE','ADJUSTMENT_PLUS','ADJUSTMENT_MINUS',
     'UNRECORDED_ARRIVAL','RETURN_TO_STOCK','VOID_REVERSAL','PURCHASE_VOID','TRANSFER_IN','TRANSFER_OUT'))
);

CREATE TABLE stock_reservations (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id      BIGINT UNSIGNED NOT NULL,
  stall_id       BIGINT UNSIGNED NOT NULL,
  product_id     BIGINT UNSIGNED NOT NULL,
  order_id       BIGINT UNSIGNED NOT NULL,
  order_item_id  BIGINT UNSIGNED NOT NULL UNIQUE,           -- one reservation per line
  qty            INT UNSIGNED NOT NULL,                     -- estimated gross grams or pieces
  status         VARCHAR(10) NOT NULL DEFAULT 'ACTIVE',
  expires_at     DATETIME(6) NULL,                          -- safety net for orphan cleanup
  closed_at      DATETIME(6) NULL,
  close_reason   VARCHAR(20) NULL,                          -- FINALIZED, CANCELLED, REJECTED, EXPIRED, REDUCED
  created_at     DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  KEY ix_res_product_status (product_id, status),
  KEY ix_res_order (order_id),
  KEY ix_res_expiry (status, expires_at),
  CONSTRAINT fk_res_product FOREIGN KEY (stall_id, product_id) REFERENCES products(stall_id, id),
  CONSTRAINT fk_res_stall   FOREIGN KEY (tenant_id, stall_id)  REFERENCES stalls(tenant_id, id),
  -- fk to orders / order_items added after those tables (§5.7)
  CONSTRAINT ck_res CHECK (qty > 0 AND status IN ('ACTIVE','CONSUMED','RELEASED'))
);

CREATE TABLE stock_adjustments (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id     CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id     BIGINT UNSIGNED NOT NULL,
  stall_id      BIGINT UNSIGNED NOT NULL,
  product_id    BIGINT UNSIGNED NOT NULL,
  qty_delta     INT NOT NULL,
  reason_code   VARCHAR(30) NOT NULL,     -- COUNT_CORRECTION, FOUND_STOCK, DATA_ENTRY_ERROR, CUSTOMER_RETURN, UNRECORDED_ARRIVAL, DAY_CLOSE_VARIANCE, OTHER
  note          VARCHAR(300) NULL,
  business_date DATE NOT NULL,
  client_txn_id CHAR(36) CHARACTER SET ascii NOT NULL,
  created_by    BIGINT UNSIGNED NOT NULL,
  approved_by   BIGINT UNSIGNED NULL,     -- owner review of UNRECORDED_ARRIVAL
  created_at    DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_adj_txn (stall_id, client_txn_id),
  KEY ix_adj_stall_date (stall_id, business_date),
  CONSTRAINT fk_adj_product FOREIGN KEY (stall_id, product_id) REFERENCES products(stall_id, id),
  CONSTRAINT fk_adj_stall   FOREIGN KEY (tenant_id, stall_id)  REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_adj_user    FOREIGN KEY (created_by) REFERENCES users(id),
  CONSTRAINT ck_adj CHECK (qty_delta <> 0)
);

CREATE TABLE wastage_entries (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id     CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id     BIGINT UNSIGNED NOT NULL,
  stall_id      BIGINT UNSIGNED NOT NULL,
  product_id    BIGINT UNSIGNED NOT NULL,
  quantity      INT UNSIGNED NOT NULL,
  reason_code   VARCHAR(30) NOT NULL,
  cost_value    DECIMAL(12,2) NULL,                         -- Σ qty × batch cost; NULL if unknown
  source_type   VARCHAR(20) NULL,                           -- ORDER (no-show/cancel), DAY_CLOSE, MANUAL
  source_id     BIGINT UNSIGNED NULL,
  note          VARCHAR(300) NULL,
  photo_media_id BIGINT UNSIGNED NULL,
  business_date DATE NOT NULL,
  client_txn_id CHAR(36) CHARACTER SET ascii NOT NULL,
  created_by    BIGINT UNSIGNED NOT NULL,
  created_at    DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_waste_txn (stall_id, client_txn_id),
  KEY ix_waste_stall_date (stall_id, business_date),
  CONSTRAINT fk_waste_product FOREIGN KEY (stall_id, product_id) REFERENCES products(stall_id, id),
  CONSTRAINT fk_waste_stall   FOREIGN KEY (tenant_id, stall_id)  REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_waste_user    FOREIGN KEY (created_by) REFERENCES users(id),
  CONSTRAINT ck_waste CHECK (quantity > 0 AND reason_code IN
    ('SPOILED','UNSOLD_DISCARDED','DAMAGED_IN_TRANSIT','RETURNED_UNFIT','CUSTOMER_RETURN_UNFIT',
     'CUT_NOT_COLLECTED','DAY_CLOSE_VARIANCE','THEFT_MISSING','OTHER'))
);

CREATE TABLE day_closes (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id      BIGINT UNSIGNED NOT NULL,
  stall_id       BIGINT UNSIGNED NOT NULL,
  business_date  DATE NOT NULL,
  status         VARCHAR(10) NOT NULL DEFAULT 'CLOSED',     -- CLOSED, REOPENED
  closed_by      BIGINT UNSIGNED NOT NULL,
  closed_at      DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  reopened_by    BIGINT UNSIGNED NULL,
  reopened_at    DATETIME(6) NULL,
  UNIQUE KEY uk_day_close (stall_id, business_date),
  UNIQUE KEY uk_day_close_stall_id (stall_id, id),
  CONSTRAINT fk_dc_stall FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_dc_user  FOREIGN KEY (closed_by) REFERENCES users(id)
);

CREATE TABLE day_close_lines (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id       BIGINT UNSIGNED NOT NULL,
  stall_id        BIGINT UNSIGNED NOT NULL,
  day_close_id    BIGINT UNSIGNED NOT NULL,
  product_id      BIGINT UNSIGNED NOT NULL,
  system_qty      INT NOT NULL,
  counted_qty     INT NULL,                                 -- NULL = not counted
  variance_qty    INT AS (IFNULL(counted_qty, system_qty) - system_qty) STORED,
  classification  VARCHAR(12) NULL,                         -- WASTAGE | ADJUSTMENT
  UNIQUE KEY uk_dcl (day_close_id, product_id),
  CONSTRAINT fk_dcl_dc      FOREIGN KEY (stall_id, day_close_id) REFERENCES day_closes(stall_id, id),
  CONSTRAINT fk_dcl_product FOREIGN KEY (stall_id, product_id)   REFERENCES products(stall_id, id),
  CONSTRAINT fk_dcl_stall   FOREIGN KEY (tenant_id, stall_id)    REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_dcl CHECK (counted_qty IS NULL OR counted_qty >= 0)
);

CREATE TABLE supplier_transactions (                          -- R2 payables ledger
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id       BIGINT UNSIGNED NOT NULL,
  supplier_id     BIGINT UNSIGNED NOT NULL,
  stall_id        BIGINT UNSIGNED NULL,
  txn_type        VARCHAR(12) NOT NULL,                     -- PURCHASE, PAYMENT, RETURN, ADJUSTMENT, REVERSAL
  amount          DECIMAL(12,2) NOT NULL,                   -- + increases payable, − decreases
  balance_after   DECIMAL(12,2) NOT NULL,
  purchase_id     BIGINT UNSIGNED NULL,
  payment_method  VARCHAR(12) NULL,
  reference       VARCHAR(60) NULL,
  reversal_of_id  BIGINT UNSIGNED NULL UNIQUE,
  posting_key     VARCHAR(120) CHARACTER SET ascii NOT NULL,
  business_date   DATE NOT NULL,
  created_by      BIGINT UNSIGNED NOT NULL,
  created_at      DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_st_posting (tenant_id, posting_key),
  KEY ix_st_supplier (supplier_id, created_at),
  CONSTRAINT fk_st_supplier FOREIGN KEY (tenant_id, supplier_id) REFERENCES suppliers(tenant_id, id),
  CONSTRAINT fk_st_reversal FOREIGN KEY (reversal_of_id) REFERENCES supplier_transactions(id),
  CONSTRAINT ck_st CHECK (amount <> 0 AND txn_type IN ('PURCHASE','PAYMENT','RETURN','ADJUSTMENT','REVERSAL'))
);
```

### 5.6 Customers and credit

```sql
-- The stall's own view of a customer (walk-in, credit, or linked online customer)
CREATE TABLE stall_customers (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id       CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id       BIGINT UNSIGNED NOT NULL,
  user_id         BIGINT UNSIGNED NULL,                     -- link to platform customer
  name            VARCHAR(120) NOT NULL,
  phone_e164      VARCHAR(16)  NULL,
  customer_type   VARCHAR(12)  NOT NULL DEFAULT 'HOUSEHOLD',
  notes           VARCHAR(500) NULL,
  tags            JSON NULL,
  is_blocked      TINYINT(1)   NOT NULL DEFAULT 0,
  blocked_reason  VARCHAR(200) NULL,
  blocked_by      BIGINT UNSIGNED NULL,
  source          VARCHAR(10)  NOT NULL,                    -- ONLINE, WALKIN, MANUAL
  created_by      BIGINT UNSIGNED NULL,
  anonymized_at   DATETIME(6)  NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_sc_tenant_id (tenant_id, id),
  UNIQUE KEY uk_sc_phone (tenant_id, phone_e164),
  UNIQUE KEY uk_sc_user  (tenant_id, user_id),
  KEY ix_sc_name (tenant_id, name),
  CONSTRAINT fk_sc_tenant FOREIGN KEY (tenant_id) REFERENCES tenants(id),
  CONSTRAINT fk_sc_user   FOREIGN KEY (user_id)   REFERENCES users(id),
  CONSTRAINT ck_sc_type   CHECK (customer_type IN ('HOUSEHOLD','HOTEL','RESTAURANT','CATERER','RETAILER','OTHER'))
);

CREATE TABLE credit_accounts (                               -- R2
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id          CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id          BIGINT UNSIGNED NOT NULL,
  stall_customer_id  BIGINT UNSIGNED NOT NULL UNIQUE,
  credit_limit       DECIMAL(12,2) NOT NULL,
  settlement_cycle   VARCHAR(12)   NOT NULL DEFAULT 'MONTHLY',
  grace_days         TINYINT UNSIGNED NOT NULL DEFAULT 7,
  status             VARCHAR(10)   NOT NULL DEFAULT 'ACTIVE',  -- ACTIVE, SUSPENDED, CLOSED
  balance            DECIMAL(12,2) NOT NULL DEFAULT 0.00,      -- + customer owes stall; cached = Σ ledger
  oldest_unpaid_at   DATETIME(6)   NULL,
  version            INT UNSIGNED  NOT NULL DEFAULT 0,
  created_by         BIGINT UNSIGNED NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_ca_tenant_id (tenant_id, id),
  CONSTRAINT fk_ca_customer FOREIGN KEY (tenant_id, stall_customer_id) REFERENCES stall_customers(tenant_id, id),
  CONSTRAINT ck_ca CHECK (credit_limit >= 0 AND credit_limit <= 1000000
    AND settlement_cycle IN ('WEEKLY','FORTNIGHTLY','MONTHLY','NONE')
    AND status IN ('ACTIVE','SUSPENDED','CLOSED'))
);
-- credit_transactions is defined after payments (§5.9) because it references them.
```

### 5.7 Carts and online orders

```sql
CREATE TABLE carts (
  id                   BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id            CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  customer_id          BIGINT UNSIGNED NOT NULL,
  tenant_id            BIGINT UNSIGNED NOT NULL,
  stall_id             BIGINT UNSIGNED NOT NULL,             -- single-stall cart
  status               VARCHAR(10) NOT NULL DEFAULT 'ACTIVE',
  fulfilment_type      VARCHAR(10) NULL,
  converted_order_id   BIGINT UNSIGNED NULL,
  active_customer_key  BIGINT UNSIGNED AS (IF(status = 'ACTIVE', customer_id, NULL)) STORED,
  version              INT UNSIGNED NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_carts_active (active_customer_key),         -- max one ACTIVE cart per customer
  UNIQUE KEY uk_carts_stall_id (stall_id, id),
  KEY ix_carts_customer (customer_id, status),
  CONSTRAINT fk_carts_customer FOREIGN KEY (customer_id) REFERENCES users(id),
  CONSTRAINT fk_carts_stall    FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_carts_status   CHECK (status IN ('ACTIVE','CONVERTED','ABANDONED'))
);

CREATE TABLE cart_items (
  id                      BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id               BIGINT UNSIGNED NOT NULL,
  stall_id                BIGINT UNSIGNED NOT NULL,
  cart_id                 BIGINT UNSIGNED NOT NULL,
  product_id              BIGINT UNSIGNED NOT NULL,
  product_preparation_id  BIGINT UNSIGNED NOT NULL,
  requested_qty           INT UNSIGNED NOT NULL,            -- grams (basis unit) or pieces
  seen_price_id           BIGINT UNSIGNED NOT NULL,         -- detects price change at checkout
  seen_unit_price         DECIMAL(12,2) NOT NULL,
  cooking_note            VARCHAR(200) NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_cart_line (cart_id, product_id, product_preparation_id),
  -- (stall_id, cart_id) FK guarantees every item is from the cart's stall
  CONSTRAINT fk_ci_cart    FOREIGN KEY (stall_id, cart_id)    REFERENCES carts(stall_id, id),
  CONSTRAINT fk_ci_product FOREIGN KEY (stall_id, product_id) REFERENCES products(stall_id, id),
  CONSTRAINT fk_ci_prep    FOREIGN KEY (stall_id, product_preparation_id) REFERENCES product_preparations(stall_id, id),
  CONSTRAINT fk_ci_price   FOREIGN KEY (stall_id, seen_price_id) REFERENCES product_prices(stall_id, id),
  CONSTRAINT fk_ci_stall   FOREIGN KEY (tenant_id, stall_id)  REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_ci_qty     CHECK (requested_qty > 0)
);

CREATE TABLE orders (
  id                        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id                 CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id                 BIGINT UNSIGNED NOT NULL,
  stall_id                  BIGINT UNSIGNED NOT NULL,
  order_number              VARCHAR(30)  NOT NULL,          -- 'KVY01-261205-0042'
  customer_id               BIGINT UNSIGNED NOT NULL,       -- platform user
  stall_customer_id         BIGINT UNSIGNED NOT NULL,       -- stall's record of the same person
  cart_id                   BIGINT UNSIGNED NULL,
  client_request_id         CHAR(36) CHARACTER SET ascii NOT NULL,  -- idempotent checkout
  status                    VARCHAR(24) NOT NULL DEFAULT 'PLACED',
  bill_status               VARCHAR(16) NOT NULL DEFAULT 'ESTIMATED',
  payment_status            VARCHAR(20) NOT NULL DEFAULT 'UNPAID',
  fulfilment_type           VARCHAR(10) NOT NULL,
  payment_method_selected   VARCHAR(12) NOT NULL,
  -- delivery snapshot
  delivery_address_snapshot JSON NULL,
  delivery_location         POINT SRID 4326 NULL,
  distance_m                INT UNSIGNED NULL,
  pickup_code               CHAR(4) CHARACTER SET ascii NULL,
  customer_note             VARCHAR(200) NULL,
  -- policy and display snapshots
  tolerance_pct             DECIMAL(5,2) NOT NULL,
  policy_snapshot           JSON NOT NULL,                  -- timeouts, rounding mode, cancellation policy version
  stall_name_snapshot       JSON NOT NULL,                  -- {"en": "...", "ml": "..."}
  upi_id_snapshot           VARCHAR(100) NULL,
  -- estimate (immutable after placement)
  items_estimated           DECIMAL(12,2) NOT NULL,
  prep_estimated            DECIMAL(12,2) NOT NULL,
  delivery_fee              DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  rounding_estimated        DECIMAL(4,2)  NOT NULL DEFAULT 0.00,
  total_estimated           DECIMAL(12,2) NOT NULL,
  approved_max_amount       DECIMAL(12,2) NOT NULL,
  -- final (immutable after BILL_FINALIZED)
  items_final               DECIMAL(12,2) NULL,
  prep_final                DECIMAL(12,2) NULL,
  rounding_final            DECIMAL(4,2)  NULL,
  total_final               DECIMAL(12,2) NULL,
  finalize_mode             VARCHAR(20)   NULL,
  finalized_at              DATETIME(6)   NULL,
  finalized_by              BIGINT UNSIGNED NULL,
  -- money received (cached; source of truth = payments/refunds)
  amount_paid               DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  amount_refunded           DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  -- fulfilment
  assigned_to_user_id       BIGINT UNSIGNED NULL,
  stock_disposition         VARCHAR(12) NULL,               -- RESTOCKED | WASTED (after cancel/no-show)
  -- lifecycle
  business_date             DATE NOT NULL,                  -- placement date (IST)
  completed_business_date   DATE NULL,                      -- revenue recognition date
  placed_at                 DATETIME(6) NOT NULL,
  accept_deadline_at        DATETIME(6) NOT NULL,
  accepted_at               DATETIME(6) NULL,
  preparing_at              DATETIME(6) NULL,
  ready_at                  DATETIME(6) NULL,
  out_for_delivery_at       DATETIME(6) NULL,
  completed_at              DATETIME(6) NULL,
  cancelled_at              DATETIME(6) NULL,
  cancelled_by_role         VARCHAR(10) NULL,               -- CUSTOMER, STALL, ADMIN, SYSTEM
  cancel_reason_code        VARCHAR(30) NULL,
  cancel_reason_text        VARCHAR(300) NULL,
  version                   INT UNSIGNED NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_orders_stall_id (stall_id, id),
  UNIQUE KEY uk_orders_number (stall_id, order_number),
  UNIQUE KEY uk_orders_request (customer_id, client_request_id),
  KEY ix_orders_queue (stall_id, status, placed_at),
  KEY ix_orders_customer (customer_id, placed_at),
  KEY ix_orders_deadline (status, accept_deadline_at),
  KEY ix_orders_completed (stall_id, completed_business_date),
  KEY ix_orders_assignee (assigned_to_user_id, status),
  CONSTRAINT fk_orders_stall     FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_orders_customer  FOREIGN KEY (customer_id) REFERENCES users(id),
  CONSTRAINT fk_orders_sc        FOREIGN KEY (tenant_id, stall_customer_id) REFERENCES stall_customers(tenant_id, id),
  CONSTRAINT fk_orders_cart      FOREIGN KEY (stall_id, cart_id) REFERENCES carts(stall_id, id),
  CONSTRAINT ck_orders_status CHECK (status IN ('PLACED','ACCEPTED','PREPARING','BILL_PENDING_APPROVAL',
     'BILL_FINALIZED','READY_FOR_PICKUP','OUT_FOR_DELIVERY','COMPLETED','REJECTED','CANCELLED','EXPIRED','NO_SHOW')),
  CONSTRAINT ck_orders_fulfil CHECK (fulfilment_type IN ('PICKUP','DELIVERY')),
  CONSTRAINT ck_orders_delivery CHECK (fulfilment_type = 'PICKUP'
     OR (delivery_address_snapshot IS NOT NULL AND distance_m IS NOT NULL)),
  CONSTRAINT ck_orders_estimate CHECK (total_estimated >= 0 AND approved_max_amount >= total_estimated),
  -- *** never charge above approved maximum without explicit approval (CR-40) ***
  CONSTRAINT ck_orders_max_guard CHECK (total_final IS NULL OR total_final <= approved_max_amount
     OR finalize_mode IN ('CUSTOMER_APPROVED','PHONE_APPROVED')),
  CONSTRAINT ck_orders_final_mode CHECK (finalize_mode IS NULL OR finalize_mode IN
     ('AUTO','CAPPED','ADJUSTED','CUSTOMER_APPROVED','PHONE_APPROVED')),
  CONSTRAINT ck_orders_paid CHECK (amount_paid >= 0 AND amount_refunded >= 0
     AND amount_refunded <= amount_paid
     AND (amount_paid = 0 OR (total_final IS NOT NULL AND amount_paid <= total_final)))
);

CREATE TABLE order_items (
  id                         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id                  BIGINT UNSIGNED NOT NULL,
  stall_id                   BIGINT UNSIGNED NOT NULL,
  order_id                   BIGINT UNSIGNED NOT NULL,
  line_no                    SMALLINT UNSIGNED NOT NULL,
  product_id                 BIGINT UNSIGNED NOT NULL,
  product_preparation_id     BIGINT UNSIGNED NULL,
  product_price_id           BIGINT UNSIGNED NOT NULL,       -- exact price record used
  -- snapshots (never read from live catalog for money)
  species_id                 INT UNSIGNED NOT NULL,
  product_name_snapshot      JSON NOT NULL,                  -- {"en":"Ayala — Medium","ml":"അയല — ഇടത്തരം"}
  preparation_code           VARCHAR(40) NOT NULL,
  preparation_name_snapshot  JSON NOT NULL,
  sale_unit                  VARCHAR(16) NOT NULL,
  billing_basis              VARCHAR(8)  NOT NULL,
  stock_unit                 VARCHAR(2)  NOT NULL,
  is_weight_variable         TINYINT(1)  NOT NULL,
  unit_price                 DECIMAL(12,2) NOT NULL,          -- ₹/kg or ₹/piece at placement
  prep_charge_type           VARCHAR(16) NOT NULL,
  prep_charge_amount         DECIMAL(12,2) NOT NULL,
  expected_yield_pct         DECIMAL(5,2) NOT NULL,
  approx_piece_weight_g      INT UNSIGNED NULL,
  cooking_note               VARCHAR(200) NULL,
  -- requested / reserved
  requested_qty              INT UNSIGNED NOT NULL,           -- grams in billing basis, or pieces
  reserved_qty               INT UNSIGNED NOT NULL,           -- stock unit (gross g or pieces)
  est_item_amount            DECIMAL(12,2) NOT NULL,
  est_prep_amount            DECIMAL(12,2) NOT NULL,
  est_line_amount            DECIMAL(12,2) NOT NULL,
  -- actuals at weighing
  actual_gross_g             INT UNSIGNED NULL,
  actual_net_g               INT UNSIGNED NULL,
  actual_pieces              SMALLINT UNSIGNED NULL,
  billed_qty                 INT UNSIGNED NULL,               -- grams or pieces billed
  final_item_amount          DECIMAL(12,2) NULL,
  final_prep_amount          DECIMAL(12,2) NULL,
  final_line_amount          DECIMAL(12,2) NULL,
  line_status                VARCHAR(12) NOT NULL DEFAULT 'PENDING',
  weighed_by                 BIGINT UNSIGNED NULL,
  weighed_at                 DATETIME(6) NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_oi_stall_id (stall_id, id),
  UNIQUE KEY uk_oi_line (order_id, line_no),
  KEY ix_oi_product (product_id),
  CONSTRAINT fk_oi_order   FOREIGN KEY (stall_id, order_id)   REFERENCES orders(stall_id, id),
  CONSTRAINT fk_oi_product FOREIGN KEY (stall_id, product_id) REFERENCES products(stall_id, id),
  CONSTRAINT fk_oi_prep    FOREIGN KEY (stall_id, product_preparation_id) REFERENCES product_preparations(stall_id, id),
  CONSTRAINT fk_oi_price   FOREIGN KEY (stall_id, product_price_id) REFERENCES product_prices(stall_id, id),
  CONSTRAINT fk_oi_stall   FOREIGN KEY (tenant_id, stall_id)  REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_oi_qty     CHECK (requested_qty > 0 AND reserved_qty > 0 AND unit_price > 0),
  CONSTRAINT ck_oi_weights CHECK (actual_net_g IS NULL OR actual_gross_g IS NULL OR actual_net_g <= actual_gross_g),
  CONSTRAINT ck_oi_net_basis CHECK (billing_basis <> 'NET' OR line_status IN ('PENDING','UNAVAILABLE')
                                    OR (actual_gross_g IS NOT NULL AND actual_net_g IS NOT NULL)),
  CONSTRAINT ck_oi_status  CHECK (line_status IN ('PENDING','WEIGHED','REDUCED','UNAVAILABLE'))
);

ALTER TABLE stock_reservations
  ADD CONSTRAINT fk_res_order FOREIGN KEY (stall_id, order_id)      REFERENCES orders(stall_id, id),
  ADD CONSTRAINT fk_res_item  FOREIGN KEY (stall_id, order_item_id) REFERENCES order_items(stall_id, id);

CREATE TABLE order_status_history (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id      BIGINT UNSIGNED NOT NULL,
  stall_id       BIGINT UNSIGNED NOT NULL,
  order_id       BIGINT UNSIGNED NOT NULL,
  from_status    VARCHAR(24) NULL,
  to_status      VARCHAR(24) NOT NULL,
  actor_user_id  BIGINT UNSIGNED NULL,                        -- NULL = SYSTEM (timeouts)
  actor_role     VARCHAR(12) NOT NULL,                        -- CUSTOMER, OWNER, EMPLOYEE, ADMIN, SYSTEM
  reason_code    VARCHAR(30) NULL,
  reason_text    VARCHAR(300) NULL,
  created_at     DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  KEY ix_osh_order (order_id, created_at),
  CONSTRAINT fk_osh_order FOREIGN KEY (stall_id, order_id) REFERENCES orders(stall_id, id),
  CONSTRAINT fk_osh_stall FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id)
);

CREATE TABLE bill_approvals (
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id          CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id          BIGINT UNSIGNED NOT NULL,
  stall_id           BIGINT UNSIGNED NOT NULL,
  order_id           BIGINT UNSIGNED NOT NULL,
  proposed_total     DECIMAL(12,2) NOT NULL,
  approved_max_at_request DECIMAL(12,2) NOT NULL,
  lines_snapshot     JSON NOT NULL,                           -- proposed per-line weights/amounts
  requested_by       BIGINT UNSIGNED NOT NULL,
  requested_at       DATETIME(6) NOT NULL,
  expires_at         DATETIME(6) NOT NULL,
  decision           VARCHAR(12) NOT NULL DEFAULT 'PENDING',
  channel            VARCHAR(6)  NULL,                        -- APP, PHONE
  decided_at         DATETIME(6) NULL,
  recorded_by        BIGINT UNSIGNED NULL,                    -- staff for PHONE
  pending_order_key  BIGINT UNSIGNED AS (IF(decision = 'PENDING', order_id, NULL)) STORED,
  UNIQUE KEY uk_ba_one_pending (pending_order_key),           -- one open request per order
  KEY ix_ba_expiry (decision, expires_at),
  CONSTRAINT fk_ba_order FOREIGN KEY (stall_id, order_id) REFERENCES orders(stall_id, id),
  CONSTRAINT fk_ba_stall FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_ba CHECK (proposed_total > approved_max_at_request
     AND decision IN ('PENDING','APPROVED','REJECTED','EXPIRED','SUPERSEDED')
     AND (channel IS NULL OR channel IN ('APP','PHONE')))
);

CREATE TABLE order_issues (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id        CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id        BIGINT UNSIGNED NOT NULL,
  stall_id         BIGINT UNSIGNED NOT NULL,
  order_id         BIGINT UNSIGNED NOT NULL,
  raised_by        BIGINT UNSIGNED NOT NULL,
  issue_type       VARCHAR(16) NOT NULL,
  description      VARCHAR(1000) NOT NULL,
  media_ids        JSON NULL,
  status           VARCHAR(24) NOT NULL DEFAULT 'OPEN',
  resolution_note  VARCHAR(1000) NULL,
  resolved_by      BIGINT UNSIGNED NULL,
  resolved_at      DATETIME(6) NULL,
  open_order_key   BIGINT UNSIGNED AS (IF(status = 'OPEN', order_id, NULL)) STORED,
  created_at       DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_issue_stall_id (stall_id, id),
  UNIQUE KEY uk_issue_one_open (open_order_key),
  KEY ix_issue_stall_status (stall_id, status, created_at),
  CONSTRAINT fk_issue_order FOREIGN KEY (stall_id, order_id) REFERENCES orders(stall_id, id),
  CONSTRAINT fk_issue_stall FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_issue CHECK (issue_type IN ('QUALITY','SHORT_WEIGHT','WRONG_ITEM','DELIVERY','OVERCHARGE','OTHER')
     AND status IN ('OPEN','RESOLVED_REFUND','RESOLVED_REPLACEMENT','REJECTED','ESCALATED'))
);
```

### 5.8 Walk-in sales

```sql
CREATE TABLE walkin_sales (
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id          CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id          BIGINT UNSIGNED NOT NULL,
  stall_id           BIGINT UNSIGNED NOT NULL,
  receipt_number     VARCHAR(30) NULL,                        -- assigned on COMPLETED: 'W/2026-27/001234'
  stall_customer_id  BIGINT UNSIGNED NULL,
  status             VARCHAR(10) NOT NULL DEFAULT 'COMPLETED',
  items_amount       DECIMAL(12,2) NOT NULL,
  prep_amount        DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  discount_amount    DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  rounding_amount    DECIMAL(4,2)  NOT NULL DEFAULT 0.00,
  total_amount       DECIMAL(12,2) NOT NULL,
  paid_amount        DECIMAL(12,2) NOT NULL DEFAULT 0.00,     -- cash + UPI
  credit_amount      DECIMAL(12,2) NOT NULL DEFAULT 0.00,     -- R2
  refunded_amount    DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  receipt_locale     VARCHAR(8)  NOT NULL DEFAULT 'ml',
  business_date      DATE NOT NULL,
  client_txn_id      CHAR(36) CHARACTER SET ascii NOT NULL,
  created_by         BIGINT UNSIGNED NOT NULL,
  voided_by          BIGINT UNSIGNED NULL,
  voided_at          DATETIME(6) NULL,
  void_reason        VARCHAR(200) NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_ws_stall_id (stall_id, id),
  UNIQUE KEY uk_ws_receipt (stall_id, receipt_number),
  UNIQUE KEY uk_ws_txn (stall_id, client_txn_id),
  KEY ix_ws_date (stall_id, business_date, status),
  KEY ix_ws_customer (stall_customer_id, business_date),
  CONSTRAINT fk_ws_stall    FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_ws_customer FOREIGN KEY (tenant_id, stall_customer_id) REFERENCES stall_customers(tenant_id, id),
  CONSTRAINT fk_ws_user     FOREIGN KEY (created_by) REFERENCES users(id),
  CONSTRAINT ck_ws_status   CHECK (status IN ('PARKED','COMPLETED','VOIDED')),
  CONSTRAINT ck_ws_amounts  CHECK (total_amount >= 0 AND discount_amount >= 0
     AND refunded_amount <= paid_amount
     AND (status <> 'COMPLETED' OR (paid_amount + credit_amount = total_amount AND receipt_number IS NOT NULL))),
  CONSTRAINT ck_ws_credit_customer CHECK (credit_amount = 0 OR stall_customer_id IS NOT NULL)
);

CREATE TABLE walkin_sale_items (
  id                      BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id               BIGINT UNSIGNED NOT NULL,
  stall_id                BIGINT UNSIGNED NOT NULL,
  walkin_sale_id          BIGINT UNSIGNED NOT NULL,
  line_no                 SMALLINT UNSIGNED NOT NULL,
  product_id              BIGINT UNSIGNED NOT NULL,
  product_preparation_id  BIGINT UNSIGNED NULL,
  product_price_id        BIGINT UNSIGNED NOT NULL,           -- published price at sale time
  product_name_snapshot   JSON NOT NULL,
  preparation_code        VARCHAR(40) NOT NULL,
  sale_unit               VARCHAR(16) NOT NULL,
  billing_basis           VARCHAR(8)  NOT NULL,
  quantity                INT UNSIGNED NOT NULL,              -- gross grams or pieces (stock deduction)
  billed_qty              INT UNSIGNED NOT NULL,              -- grams (gross/net per basis) or pieces
  actual_net_g            INT UNSIGNED NULL,
  list_unit_price         DECIMAL(12,2) NOT NULL,             -- published price
  unit_price              DECIMAL(12,2) NOT NULL,             -- applied (after bargaining)
  price_override_by       BIGINT UNSIGNED NULL,
  price_override_reason   VARCHAR(120) NULL,
  prep_charge_type        VARCHAR(16) NOT NULL,
  prep_charge_amount      DECIMAL(12,2) NOT NULL,
  item_amount             DECIMAL(12,2) NOT NULL,
  prep_amount             DECIMAL(12,2) NOT NULL,
  line_amount             DECIMAL(12,2) NOT NULL,
  UNIQUE KEY uk_wsi_stall_id (stall_id, id),
  UNIQUE KEY uk_wsi_line (walkin_sale_id, line_no),
  KEY ix_wsi_product (product_id),
  CONSTRAINT fk_wsi_sale    FOREIGN KEY (stall_id, walkin_sale_id) REFERENCES walkin_sales(stall_id, id),
  CONSTRAINT fk_wsi_product FOREIGN KEY (stall_id, product_id)     REFERENCES products(stall_id, id),
  CONSTRAINT fk_wsi_prep    FOREIGN KEY (stall_id, product_preparation_id) REFERENCES product_preparations(stall_id, id),
  CONSTRAINT fk_wsi_price   FOREIGN KEY (stall_id, product_price_id) REFERENCES product_prices(stall_id, id),
  CONSTRAINT fk_wsi_stall   FOREIGN KEY (tenant_id, stall_id)      REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_wsi CHECK (quantity > 0 AND billed_qty > 0 AND unit_price > 0 AND list_unit_price > 0
     AND (unit_price = list_unit_price OR price_override_by IS NOT NULL)
     AND (actual_net_g IS NULL OR actual_net_g <= quantity))
);
```

### 5.9 Payments, refunds and the credit ledger

```sql
CREATE TABLE payments (
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id          CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id          BIGINT UNSIGNED NOT NULL,
  stall_id           BIGINT UNSIGNED NOT NULL,
  order_id           BIGINT UNSIGNED NULL,
  walkin_sale_id     BIGINT UNSIGNED NULL,
  credit_account_id  BIGINT UNSIGNED NULL,                    -- credit repayment (R2)
  method             VARCHAR(12) NOT NULL,
  amount             DECIMAL(12,2) NOT NULL,
  refunded_amount    DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  upi_utr            VARCHAR(22) CHARACTER SET ascii NULL,
  provider           VARCHAR(16) NOT NULL DEFAULT 'MANUAL',   -- MANUAL | RAZORPAY (R3)
  provider_ref       VARCHAR(80) NULL,
  provider_status    VARCHAR(30) NULL,
  status             VARCHAR(10) NOT NULL DEFAULT 'RECORDED',
  received_by        BIGINT UNSIGNED NULL,                    -- staff; NULL for gateway
  received_at        DATETIME(6) NOT NULL,
  business_date      DATE NOT NULL,
  client_txn_id      CHAR(36) CHARACTER SET ascii NOT NULL,
  voided_by          BIGINT UNSIGNED NULL,
  voided_at          DATETIME(6) NULL,
  void_reason        VARCHAR(200) NULL,
  created_at         DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_pay_stall_id (stall_id, id),
  UNIQUE KEY uk_pay_txn (stall_id, client_txn_id),
  UNIQUE KEY uk_pay_provider (provider, provider_ref),        -- gateway webhook dedupe (NULLs allowed)
  KEY ix_pay_order  (order_id),
  KEY ix_pay_walkin (walkin_sale_id),
  KEY ix_pay_credit (credit_account_id),
  KEY ix_pay_daily  (stall_id, business_date, method, status),
  KEY ix_pay_utr    (stall_id, upi_utr),
  CONSTRAINT fk_pay_order  FOREIGN KEY (stall_id, order_id)        REFERENCES orders(stall_id, id),
  CONSTRAINT fk_pay_walkin FOREIGN KEY (stall_id, walkin_sale_id)  REFERENCES walkin_sales(stall_id, id),
  CONSTRAINT fk_pay_credit FOREIGN KEY (tenant_id, credit_account_id) REFERENCES credit_accounts(tenant_id, id),
  CONSTRAINT fk_pay_stall  FOREIGN KEY (tenant_id, stall_id)       REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_pay_target CHECK ((order_id IS NOT NULL) + (walkin_sale_id IS NOT NULL)
                                  + (credit_account_id IS NOT NULL) = 1),
  CONSTRAINT ck_pay_amount CHECK (amount > 0 AND refunded_amount >= 0 AND refunded_amount <= amount),
  CONSTRAINT ck_pay_method CHECK (method IN ('CASH','UPI_DIRECT','BANK','GATEWAY')),
  CONSTRAINT ck_pay_status CHECK (status IN ('RECORDED','VOIDED')),
  CONSTRAINT ck_pay_utr    CHECK (upi_utr IS NULL OR upi_utr REGEXP '^[0-9]{12}$')
);

CREATE TABLE refunds (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id        CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id        BIGINT UNSIGNED NOT NULL,
  stall_id         BIGINT UNSIGNED NOT NULL,
  payment_id       BIGINT UNSIGNED NOT NULL,
  order_issue_id   BIGINT UNSIGNED NULL,
  amount           DECIMAL(12,2) NOT NULL,
  method           VARCHAR(12) NOT NULL,                      -- CASH, UPI_DIRECT, BANK, GATEWAY
  reference        VARCHAR(60) NULL,                          -- UTR of refund transfer
  reason_code      VARCHAR(20) NOT NULL,
  reason_text      VARCHAR(300) NULL,
  status           VARCHAR(10) NOT NULL DEFAULT 'RECORDED',
  recorded_by      BIGINT UNSIGNED NOT NULL,
  business_date    DATE NOT NULL,
  client_txn_id    CHAR(36) CHARACTER SET ascii NOT NULL,
  voided_by        BIGINT UNSIGNED NULL,
  voided_at        DATETIME(6) NULL,
  void_reason      VARCHAR(200) NULL,
  created_at       DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_ref_txn (stall_id, client_txn_id),
  KEY ix_ref_payment (payment_id),
  KEY ix_ref_daily (stall_id, business_date),
  CONSTRAINT fk_ref_payment FOREIGN KEY (stall_id, payment_id)     REFERENCES payments(stall_id, id),
  CONSTRAINT fk_ref_issue   FOREIGN KEY (stall_id, order_issue_id) REFERENCES order_issues(stall_id, id),
  CONSTRAINT fk_ref_stall   FOREIGN KEY (tenant_id, stall_id)      REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_ref CHECK (amount > 0
     AND method IN ('CASH','UPI_DIRECT','BANK','GATEWAY')
     AND reason_code IN ('QUALITY','SHORT_WEIGHT','WRONG_ITEM','ORDER_CANCELLED','OVERCHARGE','SALE_VOIDED','OTHER')
     AND status IN ('RECORDED','VOIDED'))
);

CREATE TABLE credit_transactions (                            -- R2, immutable ledger
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id         BIGINT UNSIGNED NOT NULL,
  stall_id          BIGINT UNSIGNED NOT NULL,                 -- where it happened
  credit_account_id BIGINT UNSIGNED NOT NULL,
  txn_type          VARCHAR(12) NOT NULL,
  amount            DECIMAL(12,2) NOT NULL,                   -- + increases what customer owes
  balance_after     DECIMAL(12,2) NOT NULL,
  walkin_sale_id    BIGINT UNSIGNED NULL,
  order_id          BIGINT UNSIGNED NULL,
  payment_id        BIGINT UNSIGNED NULL,                     -- for REPAYMENT
  reversal_of_id    BIGINT UNSIGNED NULL UNIQUE,
  limit_override_reason VARCHAR(200) NULL,
  note              VARCHAR(300) NULL,
  posting_key       VARCHAR(120) CHARACTER SET ascii NOT NULL,
  business_date     DATE NOT NULL,
  created_by        BIGINT UNSIGNED NOT NULL,
  created_at        DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_ct_posting (tenant_id, posting_key),
  KEY ix_ct_account (credit_account_id, created_at),
  CONSTRAINT fk_ct_account  FOREIGN KEY (tenant_id, credit_account_id) REFERENCES credit_accounts(tenant_id, id),
  CONSTRAINT fk_ct_sale     FOREIGN KEY (stall_id, walkin_sale_id) REFERENCES walkin_sales(stall_id, id),
  CONSTRAINT fk_ct_order    FOREIGN KEY (stall_id, order_id)       REFERENCES orders(stall_id, id),
  CONSTRAINT fk_ct_payment  FOREIGN KEY (stall_id, payment_id)     REFERENCES payments(stall_id, id),
  CONSTRAINT fk_ct_reversal FOREIGN KEY (reversal_of_id) REFERENCES credit_transactions(id),
  CONSTRAINT fk_ct_stall    FOREIGN KEY (tenant_id, stall_id)      REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_ct_type CHECK (txn_type IN ('SALE','REPAYMENT','REFUND','WRITE_OFF','ADJUSTMENT','REVERSAL')),
  CONSTRAINT ck_ct_sign CHECK (amount <> 0
     AND (txn_type <> 'SALE'      OR amount > 0)
     AND (txn_type NOT IN ('REPAYMENT','REFUND','WRITE_OFF') OR amount < 0)
     AND (txn_type <> 'REPAYMENT' OR payment_id IS NOT NULL)
     AND (txn_type <> 'SALE' OR walkin_sale_id IS NOT NULL OR order_id IS NOT NULL))
);
```

### 5.10 Expenses

```sql
CREATE TABLE expense_categories (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id   BIGINT UNSIGNED NULL,                           -- NULL = platform default (name via i18n code)
  code        VARCHAR(40) NOT NULL,                           -- ICE, TRANSPORT, LABOUR, RENT, ...
  custom_name VARCHAR(80) NULL,                               -- stall-defined categories
  is_active   TINYINT(1) NOT NULL DEFAULT 1,
  tenant_key  BIGINT UNSIGNED AS (IFNULL(tenant_id, 0)) STORED,
  UNIQUE KEY uk_ec (tenant_key, code),
  CONSTRAINT fk_ec_tenant FOREIGN KEY (tenant_id) REFERENCES tenants(id)
);

CREATE TABLE expenses (
  id                   BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id            CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id            BIGINT UNSIGNED NOT NULL,
  stall_id             BIGINT UNSIGNED NOT NULL,
  expense_category_id  INT UNSIGNED NOT NULL,
  amount               DECIMAL(12,2) NOT NULL,
  payment_method       VARCHAR(12) NOT NULL,
  paid_to              VARCHAR(120) NULL,
  note                 VARCHAR(300) NULL,
  receipt_media_id     BIGINT UNSIGNED NULL,
  business_date        DATE NOT NULL,
  status               VARCHAR(10) NOT NULL DEFAULT 'ACTIVE', -- ACTIVE | DELETED (soft, audited)
  deleted_reason       VARCHAR(200) NULL,
  client_txn_id        CHAR(36) CHARACTER SET ascii NOT NULL,
  created_by           BIGINT UNSIGNED NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_exp_txn (stall_id, client_txn_id),
  KEY ix_exp_date (stall_id, business_date, status),
  CONSTRAINT fk_exp_cat   FOREIGN KEY (expense_category_id) REFERENCES expense_categories(id),
  CONSTRAINT fk_exp_stall FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT fk_exp_user  FOREIGN KEY (created_by) REFERENCES users(id),
  CONSTRAINT ck_exp CHECK (amount > 0 AND amount <= 500000
     AND payment_method IN ('CASH','UPI_DIRECT','BANK','CREDIT')
     AND status IN ('ACTIVE','DELETED'))
);
```

### 5.11 Reviews (R2)

```sql
CREATE TABLE reviews (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id      CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id      BIGINT UNSIGNED NOT NULL,
  stall_id       BIGINT UNSIGNED NOT NULL,
  order_id       BIGINT UNSIGNED NOT NULL UNIQUE,             -- one review per order
  customer_id    BIGINT UNSIGNED NOT NULL,
  rating         TINYINT UNSIGNED NOT NULL,
  rating_freshness TINYINT UNSIGNED NULL,
  rating_cleaning  TINYINT UNSIGNED NULL,
  rating_weight    TINYINT UNSIGNED NULL,
  rating_delivery  TINYINT UNSIGNED NULL,
  body           VARCHAR(1000) NULL,
  media_ids      JSON NULL,
  status         VARCHAR(10) NOT NULL DEFAULT 'VISIBLE',
  hidden_reason  VARCHAR(200) NULL,
  hidden_by      BIGINT UNSIGNED NULL,
  editable_until DATETIME(6) NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_rev_stall_id (stall_id, id),
  KEY ix_rev_stall (stall_id, status, created_at),
  CONSTRAINT fk_rev_order    FOREIGN KEY (stall_id, order_id) REFERENCES orders(stall_id, id),
  CONSTRAINT fk_rev_customer FOREIGN KEY (customer_id) REFERENCES users(id),
  CONSTRAINT fk_rev_stall    FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id),
  CONSTRAINT ck_rev CHECK (rating BETWEEN 1 AND 5 AND status IN ('VISIBLE','HIDDEN','PENDING'))
);

CREATE TABLE review_replies (
  review_id       BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  tenant_id       BIGINT UNSIGNED NOT NULL,
  stall_id        BIGINT UNSIGNED NOT NULL,
  body            VARCHAR(1000) NOT NULL,
  replied_by      BIGINT UNSIGNED NOT NULL,
  editable_until  DATETIME(6) NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_rr_review FOREIGN KEY (stall_id, review_id) REFERENCES reviews(stall_id, id),
  CONSTRAINT fk_rr_stall  FOREIGN KEY (tenant_id, stall_id) REFERENCES stalls(tenant_id, id)
);

CREATE TABLE review_reports (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  review_id    BIGINT UNSIGNED NOT NULL,
  reported_by  BIGINT UNSIGNED NOT NULL,
  reason       VARCHAR(20) NOT NULL,
  note         VARCHAR(300) NULL,
  status       VARCHAR(10) NOT NULL DEFAULT 'OPEN',
  created_at   DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_rrep (review_id, reported_by),
  KEY ix_rrep_status (status, created_at),
  CONSTRAINT fk_rrep_review FOREIGN KEY (review_id)   REFERENCES reviews(id),
  CONSTRAINT fk_rrep_user   FOREIGN KEY (reported_by) REFERENCES users(id)
);
```

### 5.12 Subscriptions

```sql
CREATE TABLE subscription_plans (
  id              INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  code            VARCHAR(30) NOT NULL UNIQUE,                -- PILOT, BASIC, PRO
  name_en         VARCHAR(60) NOT NULL,
  name_ml         VARCHAR(60) NULL,
  billing_period  VARCHAR(8)  NOT NULL,                       -- NONE, MONTHLY, YEARLY
  price           DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  currency        CHAR(3) NOT NULL DEFAULT 'INR',
  trial_days      SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  max_employees   SMALLINT UNSIGNED NULL,                     -- NULL = unlimited
  max_products    SMALLINT UNSIGNED NULL,
  features        JSON NOT NULL,                              -- {"online_orders":true,"credit":false,...}
  is_public       TINYINT(1) NOT NULL DEFAULT 1,
  is_active       TINYINT(1) NOT NULL DEFAULT 1,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT ck_plan CHECK (price >= 0 AND billing_period IN ('NONE','MONTHLY','YEARLY'))
);

CREATE TABLE tenant_subscriptions (
  id                  BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id           CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id           BIGINT UNSIGNED NOT NULL,
  plan_id             INT UNSIGNED NOT NULL,
  status              VARCHAR(12) NOT NULL,
  price_snapshot      DECIMAL(12,2) NOT NULL,
  period_start        DATE NOT NULL,
  period_end          DATE NULL,                              -- NULL = open-ended (PILOT)
  trial_ends_on       DATE NULL,
  grace_ends_on       DATE NULL,
  cancel_at_period_end TINYINT(1) NOT NULL DEFAULT 0,
  current_tenant_key  BIGINT UNSIGNED AS
      (IF(status IN ('TRIAL','ACTIVE','PAST_DUE','GRACE','RESTRICTED'), tenant_id, NULL)) STORED,
  created_by          BIGINT UNSIGNED NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_ts_current (current_tenant_key),              -- one live subscription per tenant
  UNIQUE KEY uk_ts_tenant_id (tenant_id, id),
  KEY ix_ts_status_end (status, period_end),
  CONSTRAINT fk_ts_tenant FOREIGN KEY (tenant_id) REFERENCES tenants(id),
  CONSTRAINT fk_ts_plan   FOREIGN KEY (plan_id)   REFERENCES subscription_plans(id),
  CONSTRAINT ck_ts CHECK (status IN ('TRIAL','ACTIVE','PAST_DUE','GRACE','RESTRICTED','CANCELLED','EXPIRED')
     AND (period_end IS NULL OR period_end >= period_start))
);

CREATE TABLE subscription_invoices (
  id                      BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id               CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id               BIGINT UNSIGNED NOT NULL,
  tenant_subscription_id  BIGINT UNSIGNED NOT NULL,
  invoice_number          VARCHAR(30) NOT NULL UNIQUE,        -- 'FC/2027-28/000123'
  fiscal_year             CHAR(7) NOT NULL,                   -- '2027-28'
  period_start            DATE NOT NULL,
  period_end              DATE NOT NULL,
  subtotal                DECIMAL(12,2) NOT NULL,
  tax_amount              DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  tax_breakdown           JSON NULL,                          -- CGST/SGST/IGST when confirmed
  total_amount            DECIMAL(12,2) NOT NULL,
  paid_amount             DECIMAL(12,2) NOT NULL DEFAULT 0.00,
  status                  VARCHAR(16) NOT NULL DEFAULT 'ISSUED',
  issued_at               DATETIME(6) NOT NULL,
  due_on                  DATE NOT NULL,
  void_reason             VARCHAR(200) NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_si_tenant_id (tenant_id, id),
  UNIQUE KEY uk_si_period (tenant_subscription_id, period_start),   -- no double billing
  KEY ix_si_status_due (status, due_on),
  CONSTRAINT fk_si_sub FOREIGN KEY (tenant_id, tenant_subscription_id) REFERENCES tenant_subscriptions(tenant_id, id),
  CONSTRAINT ck_si CHECK (total_amount = subtotal + tax_amount AND paid_amount <= total_amount
     AND status IN ('ISSUED','PARTIALLY_PAID','PAID','VOID'))
);

CREATE TABLE subscription_payments (
  id                       BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id                CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  tenant_id                BIGINT UNSIGNED NOT NULL,
  subscription_invoice_id  BIGINT UNSIGNED NOT NULL,
  amount                   DECIMAL(12,2) NOT NULL,
  method                   VARCHAR(12) NOT NULL,
  reference                VARCHAR(80) NULL,
  status                   VARCHAR(10) NOT NULL DEFAULT 'RECORDED',
  received_at              DATETIME(6) NOT NULL,
  recorded_by              BIGINT UNSIGNED NOT NULL,
  client_txn_id            CHAR(36) CHARACTER SET ascii NOT NULL UNIQUE,
  created_at               DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  KEY ix_sp_invoice (subscription_invoice_id),
  CONSTRAINT fk_sp_invoice FOREIGN KEY (tenant_id, subscription_invoice_id) REFERENCES subscription_invoices(tenant_id, id),
  CONSTRAINT ck_sp CHECK (amount > 0 AND status IN ('RECORDED','VOIDED'))
);
```

### 5.13 Cross-cutting

```sql
-- Gapless numbering for orders, walk-in receipts, refunds, subscription invoices
CREATE TABLE document_sequences (
  scope_type  VARCHAR(8)  NOT NULL,                           -- 'STALL' | 'PLATFORM'
  scope_id    BIGINT UNSIGNED NOT NULL,                       -- stall_id or 0
  doc_type    VARCHAR(16) NOT NULL,                           -- ORDER, WALKIN, REFUND, SUB_INVOICE
  period_key  VARCHAR(10) NOT NULL,                           -- '261205' (daily) or '2026-27' (FY)
  last_no     INT UNSIGNED NOT NULL DEFAULT 0,
  updated_at  DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (scope_type, scope_id, doc_type, period_key)
);

-- API-level idempotency (Idempotency-Key header on every POST that creates money/stock/orders)
CREATE TABLE idempotency_keys (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id         BIGINT UNSIGNED NOT NULL,
  idem_key        VARCHAR(64) CHARACTER SET ascii NOT NULL,
  endpoint        VARCHAR(120) NOT NULL,                      -- 'POST /api/v1/stall/walkin-sales'
  request_hash    CHAR(64) CHARACTER SET ascii NOT NULL,      -- SHA-256 of canonical body
  state           VARCHAR(12) NOT NULL DEFAULT 'IN_PROGRESS', -- IN_PROGRESS | COMPLETED
  response_code   SMALLINT UNSIGNED NULL,
  response_body   JSON NULL,
  resource_type   VARCHAR(30) NULL,
  resource_id     BIGINT UNSIGNED NULL,
  created_at      DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  expires_at      DATETIME(6) NOT NULL,                       -- 24 h
  UNIQUE KEY uk_idem (user_id, idem_key),
  KEY ix_idem_expiry (expires_at),
  CONSTRAINT fk_idem_user FOREIGN KEY (user_id) REFERENCES users(id)
);

CREATE TABLE notifications (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  public_id   CHAR(26) CHARACTER SET ascii NOT NULL UNIQUE,
  user_id     BIGINT UNSIGNED NOT NULL,
  tenant_id   BIGINT UNSIGNED NULL,
  type        VARCHAR(40) NOT NULL,                           -- 'order.accepted'
  payload     JSON NOT NULL,
  dedupe_key  VARCHAR(120) CHARACTER SET ascii NULL,
  read_at     DATETIME(6) NULL,
  created_at  DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uk_notif_dedupe (user_id, dedupe_key),
  KEY ix_notif_user (user_id, read_at, created_at),
  CONSTRAINT fk_notif_user FOREIGN KEY (user_id) REFERENCES users(id)
);

CREATE TABLE outbox_messages (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  channel          VARCHAR(10) NOT NULL,                      -- EMAIL, SMS, WHATSAPP, PUSH
  recipient        VARCHAR(254) NOT NULL,
  template_code    VARCHAR(60) NOT NULL,
  locale           VARCHAR(8) NOT NULL,
  payload          JSON NOT NULL,
  dedupe_key       VARCHAR(120) CHARACTER SET ascii NOT NULL UNIQUE,
  status           VARCHAR(10) NOT NULL DEFAULT 'PENDING',
  attempts         TINYINT UNSIGNED NOT NULL DEFAULT 0,
  next_attempt_at  DATETIME(6) NOT NULL,
  last_error       VARCHAR(500) NULL,
  sent_at          DATETIME(6) NULL,
  created_at       DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  KEY ix_outbox_due (status, next_attempt_at),
  CONSTRAINT ck_outbox CHECK (status IN ('PENDING','SENDING','SENT','FAILED'))
);

-- Immutable audit trail. No FKs on purpose: an audit write must never fail on reference
-- problems, and the table can be archived independently.
CREATE TABLE audit_logs (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tenant_id         BIGINT UNSIGNED NULL,
  stall_id          BIGINT UNSIGNED NULL,
  actor_user_id     BIGINT UNSIGNED NULL,                     -- NULL = SYSTEM
  actor_role        VARCHAR(12) NOT NULL,
  action            VARCHAR(60) NOT NULL,                     -- 'price.changed','payment.voided','admin.unscoped_view'
  entity_type       VARCHAR(40) NOT NULL,
  entity_public_id  CHAR(26) CHARACTER SET ascii NULL,
  entity_id         BIGINT UNSIGNED NULL,
  before_data       JSON NULL,
  after_data        JSON NULL,
  reason            VARCHAR(300) NULL,
  ip_address        VARBINARY(16) NULL,
  request_id        CHAR(26) CHARACTER SET ascii NULL,
  prev_hash         CHAR(64) CHARACTER SET ascii NULL,        -- optional tamper-evidence chain (R2)
  row_hash          CHAR(64) CHARACTER SET ascii NULL,
  created_at        DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  KEY ix_audit_tenant (tenant_id, created_at),
  KEY ix_audit_entity (entity_type, entity_id, created_at),
  KEY ix_audit_actor  (actor_user_id, created_at),
  KEY ix_audit_action (action, created_at)
);
```

---

## 6. Integrity guarantees

### 6.1 Preventing cross-stall data access (defense in depth)

| Layer | Mechanism |
|---|---|
| **1. Schema (composite FKs)** | Every stall-owned table has `(tenant_id, stall_id)` → `stalls(tenant_id, id)`. Every child references its parent by `(stall_id, parent_id)` → `parent(stall_id, id)`. **The database rejects any row that links data from two stalls.** For example, an `order_items` row can't point at another stall's product, and a `payments` row can't reference another stall's order. |
| **2. ORM auto-scoping** | A SQLAlchemy `do_orm_execute` hook adds `WHERE stall_id = :ctx_stall` (and tenant) to every query on stall-scoped models. Inserts are stamped from the context. A query with no context fails closed (see `03-architecture.md` §5). |
| **3. API** | Resources are addressed only by `public_id`, looked up inside the scoped query. A miss returns **404**, never 403, so resources can't be enumerated. |
| **4. Database privileges** | The app user has no DDL rights and only limited DELETE rights (§6.6). Reporting uses a read-only user. |
| **5. Tests** | `tests/tenancy/` runs every stall endpoint as stall A against stall B's IDs, and a schema test inserts cross-stall rows and expects FK errors. |

Example (rejected by the database):
```sql
-- product 900 belongs to stall 11; order 700 belongs to stall 10
INSERT INTO order_items (tenant_id, stall_id, order_id, product_id, ...) VALUES (1, 10, 700, 900, ...);
-- ERROR 1452: Cannot add or update a child row: a foreign key constraint fails (fk_oi_product)
```

Platform customers aren't tenant-scoped. They reach their own data via `orders.customer_id = :me` and `user_addresses.user_id = :me`, through dedicated customer services.

### 6.2 Preventing negative stock

1. `CHECK (on_hand_qty >= 0 AND reserved_qty >= 0)` on `stock_levels`.
2. `CHECK (remaining_qty >= 0 AND remaining_qty <= received_qty)` on `inventory_batches`. This also stops a restoration from exceeding what arrived.
3. **Conditional updates.** Every decrement includes its own guard (`WHERE on_hand_qty >= :qty`). If 0 rows are affected, the transaction is rolled back with `INSUFFICIENT_STOCK`.
4. **Online availability guard:** `on_hand − reserved − buffer >= :qty` in the reservation update (§8.3).
5. **Walk-in beyond system stock (D2):** the service offers "Add missing stock". It posts an `UNRECORDED_ARRIVAL` batch and movement for the shortfall, in the same transaction, before the sale, and flags it for owner review. The stock never goes negative, and the discrepancy stays visible.

### 6.3 Preventing duplicate transactions

| Mechanism | Where |
|---|---|
| `Idempotency-Key` header → `idempotency_keys (user_id, idem_key)` unique. The same key with the same body replays the stored response, and the same key with a different body returns 422. | All POSTs creating orders, sales, payments, refunds, arrivals, adjustments, wastage, expenses |
| Natural unique keys: `orders (customer_id, client_request_id)`, `walkin_sales / payments / refunds / purchases / stock_adjustments / wastage_entries / expenses (stall_id, client_txn_id)` | Database-level backstop even if the API layer fails |
| `posting_key` unique on ledgers: `stock_movements (stall_id, posting_key)`, `credit_transactions (tenant_id, posting_key)`, `supplier_transactions (tenant_id, posting_key)`. The format is deterministic, e.g. `OI:{order_item_id}:SALE:{batch_id}` | A ledger entry can't be posted twice by retries or concurrent workers |
| `reversal_of_id` unique | A movement or credit entry can be reversed **at most once** |
| `stock_reservations.order_item_id` unique; `bill_approvals` one PENDING per order; `order_issues` one OPEN per order; `reviews.order_id` unique; `subscription_invoices (subscription, period_start)` unique | Business-level duplicates |
| `payments (provider, provider_ref)` unique | Gateway webhook replays (R3) |
| UPI UTR: indexed, **not** unique (the same UTR may legitimately appear after a void). The service warns on reuse within a stall (`DUPLICATE_UTR`). | |

### 6.4 Concurrency control

| Concern | Technique |
|---|---|
| Two customers buying the last kg | Atomic conditional `UPDATE stock_levels … WHERE available >= qty`. InnoDB row lock: exactly one succeeds (AC-M08-4). |
| Walk-in and online finalization on the same product | Both lock `stock_levels` (product row) **first**, then the FIFO batches. The same lock order everywhere prevents deadlocks. |
| Multi-product orders | Lines are processed in **ascending `product_id`** order, so locks are always taken in the same sequence. |
| Two staff updating one order | Optimistic locking: `UPDATE orders SET …, version = version + 1 WHERE id = :id AND version = :v`. 0 rows → `CONCURRENT_UPDATE` (409). |
| Credit limit races | `SELECT … FOR UPDATE` on `credit_accounts`, then a conditional balance update |
| Order and receipt numbers | `document_sequences` row locked `FOR UPDATE`, **taken last** in the transaction to keep the lock short |
| Background jobs (expiry, approval timeout, outbox) | `SELECT … FOR UPDATE SKIP LOCKED`, so several workers never process the same row |
| Deadlocks (error 1213) / lock wait timeout (1205) | The service layer retries the whole transaction up to 3 times with jitter |
| Isolation | `READ COMMITTED` for the app sessions (fewer gap locks). All decisions rely on explicit row locks and conditional updates, not on snapshot reads. |
| Transaction scope | Short. **No network calls (email, storage) inside transactions.** Use the outbox instead. |

### 6.5 Preserving historical prices

- `product_prices` is an **immutable** history. Every price change inserts a row, and `products.current_price_id` / `current_unit_price` point at the latest.
- `order_items` and `walkin_sale_items` store **both** `product_price_id` (the exact record) **and** snapshot values: `unit_price`, preparation charge type and amount, yield, billing basis, sale unit, and product and preparation names in EN and ML.
- `orders` snapshots tolerance %, policy JSON, stall name, UPI ID, delivery address, distance and fee.
- Walk-in lines keep `list_unit_price` (published) and `unit_price` (applied after bargaining). The CHECK requires `price_override_by` whenever they differ.
- Reports and receipts **only** read snapshots, never the live catalog.

### 6.6 Preserving financial records

| Table | UPDATE allowed | DELETE |
|---|---|---|
| `stock_movements`, `credit_transactions`, `supplier_transactions`, `product_prices`, `order_status_history`, `tenant_status_history`, `audit_logs` | ✘ none | ✘ |
| `payments`, `refunds` | Only `status` RECORDED → VOIDED, `void_*` columns, and `payments.refunded_amount` | ✘ |
| `orders` | Estimate and snapshot columns are frozen after insert. Final columns are frozen once `bill_status = 'FINALIZED'`. | ✘ |
| `walkin_sales`, `walkin_sale_items` | Amounts are frozen once COMPLETED. Only void fields and `refunded_amount` can change. | ✘ |
| `purchases`, `purchase_items` | Editable only until any batch from them has a consumption. Then a VOID + reversal movements. | ✘ |
| `expenses` | Edits audited. "Delete" = `status='DELETED'` with a reason. | ✘ |

Enforcement:
1. **Triggers** (examples below) reject forbidden changes with `SQLSTATE 45000`.
2. **Privileges:** the application DB user has **no DELETE** on these tables.
3. **Corrections** are always new rows (reversals or voids) linked to the original, so history is complete.
4. **Cached totals** (`orders.amount_paid`, `credit_accounts.balance`, `suppliers.balance_cached`, `stock_levels`) are updated in the same transaction as the ledger row, and verified nightly by reconciliation queries (§8.10). Any mismatch raises an alert.

```sql
-- Append-only tables (one pair per table)
CREATE TRIGGER trg_sm_no_update BEFORE UPDATE ON stock_movements FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock_movements is append-only';
CREATE TRIGGER trg_sm_no_delete BEFORE DELETE ON stock_movements FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock_movements is append-only';

DELIMITER //
CREATE TRIGGER trg_payments_guard BEFORE UPDATE ON payments FOR EACH ROW
BEGIN
  IF OLD.status = 'VOIDED' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'voided payment is final';
  END IF;
  IF NEW.amount <> OLD.amount OR NEW.method <> OLD.method
     OR NOT (NEW.order_id <=> OLD.order_id) OR NOT (NEW.walkin_sale_id <=> OLD.walkin_sale_id)
     OR NOT (NEW.credit_account_id <=> OLD.credit_account_id)
     OR NOT (NEW.upi_utr <=> OLD.upi_utr) OR NEW.received_at <> OLD.received_at
     OR NEW.business_date <> OLD.business_date OR NEW.client_txn_id <> OLD.client_txn_id THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'payment financial fields are immutable';
  END IF;
END//

CREATE TRIGGER trg_orders_guard BEFORE UPDATE ON orders FOR EACH ROW
BEGIN
  IF NEW.total_estimated <> OLD.total_estimated OR NEW.approved_max_amount <> OLD.approved_max_amount
     OR NEW.delivery_fee <> OLD.delivery_fee OR NEW.tolerance_pct <> OLD.tolerance_pct
     OR NEW.customer_id <> OLD.customer_id OR NEW.stall_id <> OLD.stall_id THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'order estimate/snapshot is immutable';
  END IF;
  IF OLD.bill_status = 'FINALIZED' AND (NOT (NEW.total_final <=> OLD.total_final)
     OR NOT (NEW.items_final <=> OLD.items_final) OR NOT (NEW.finalize_mode <=> OLD.finalize_mode)) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'finalized bill is locked';
  END IF;
END//
DELIMITER ;
```

### 6.7 Database-level business guards (summary)

| Rule | Constraint |
|---|---|
| Never charge above the approved maximum without approval (CR-40) | `ck_orders_max_guard` |
| No payment before the final bill. Payments ≤ final. Refunds ≤ payments. | `ck_orders_paid`, `ck_pay_amount`, `ck_ws_amounts` |
| A completed walk-in sale is fully settled | `ck_ws_amounts` |
| A bargained price is attributable | `ck_wsi` (override user required) |
| Net ≤ gross. NET basis needs both weights. | `ck_oi_weights`, `ck_oi_net_basis` |
| A payment belongs to exactly one thing | `ck_pay_target` |
| Credit entry signs are coherent | `ck_ct_sign` |
| One active cart, one pending approval, one open issue, one live subscription | Generated-column unique keys |

---

## 7. Stock lifecycle, cancellation and restoration rules

### 7.1 Effects of each event

| Event | stock_levels | inventory_batches | stock_movements | stock_reservations |
|---|---|---|---|---|
| Arrival / purchase posted | on_hand += qty | New batch (received = remaining = qty) | `ARRIVAL +qty` | – |
| Unrecorded stock added (D2) | on_hand += qty | New batch, origin UNRECORDED, cost NULL | `UNRECORDED_ARRIVAL +qty` | – |
| Walk-in sale | on_hand −= qty (guarded) | FIFO: remaining −= take per batch | `SALE_WALKIN −take` per batch | – |
| Walk-in void (same business day) | on_hand += qty | Each consumed batch remaining += take (status OPEN) | `VOID_REVERSAL +take`, `reversal_of_id` = original | – |
| Online order placed | reserved += est qty (guarded by availability) | – | – | ACTIVE row per line |
| Line reduced before weighing | reserved −= diff | – | – | qty reduced (`close_reason` remains ACTIVE) |
| Line marked unavailable | reserved −= qty | – | – | RELEASED (`UNAVAILABLE`) |
| Bill finalized (weighed) | reserved −= reserved_qty; on_hand −= actual gross (guarded) | FIFO consume actual gross | `SALE_ONLINE −take` per batch | CONSUMED (`FINALIZED`) |
| Rejected / expired / cancelled **before** finalization | reserved −= qty | – | – | RELEASED (`REJECTED`/`EXPIRED`/`CANCELLED`) |
| Cancelled / no-show / failed delivery **after** finalization, fish **fit and uncut** (preparation WHOLE), same business day | on_hand += qty | Original batches remaining += take | `RETURN_TO_STOCK +take`, `reversal_of_id` = original | – |
| Same, but fish **cut/cleaned**, unfit, or a later day | none (already deducted) | none | none; a `wastage_entries` row (`CUT_NOT_COLLECTED` / `RETURNED_UNFIT`) is recorded for reporting with `source_type='ORDER'` and value from the original movements' cost | – |
| Wastage (manual) | on_hand −= qty (guarded) | FIFO consume | `WASTAGE −take` | – |
| Adjustment + | on_hand += qty | New batch, origin ADJUSTMENT | `ADJUSTMENT_PLUS` | – |
| Adjustment − / day-close variance | on_hand −= qty (guarded) | FIFO consume | `ADJUSTMENT_MINUS` / `WASTAGE` | – |
| Purchase void (no consumption yet) | on_hand −= remaining | batch → VOID, remaining 0 | `PURCHASE_VOID −qty` | – |

Notes:
- For the "cut fish after finalization" case there's no stock movement, because the stock already left at finalization. The wastage entry records the loss for reports. The wastage report must count `source_type='ORDER'` entries as **value lost**, not as an additional stock reduction.
- A **reservation safety net**: `expires_at` = order acceptance deadline + 24 h. A nightly job releases ACTIVE reservations whose order is terminal and logs it as an anomaly.

### 7.2 Restoration rules
1. Restoration always goes **back into the original batch(es)** recorded on the consumed movements, so freshness and cost stay correct. `remaining_qty ≤ received_qty` guarantees nothing is over-restored.
2. A depleted batch is set back to `OPEN` when restored.
3. Restoration is allowed only for:
   - (a) a walk-in void on the **same business day**, or
   - (b) an online order whose lines are preparation **WHOLE** (uncut), when staff confirm the fish is fit, on the **same business day**.
4. Everything else becomes wastage.
5. Each original movement can be reversed **once** (`reversal_of_id` unique).
6. Partial restoration (e.g. 2 of 4 Karimeen) creates reversal rows for the restored quantity only. The remainder becomes wastage.

### 7.3 Money on cancellation

| Situation | Money action |
|---|---|
| Cancelled before finalization | None (R1 has no prepayment, and `ck_orders_paid` forbids payment before the final bill) |
| Cancelled after payment was recorded | A refund is mandatory before the order can move to CANCELLED (service rule). Then `orders.amount_refunded = amount_paid`. |
| Walk-in void | Payments VOIDED (if same day and not yet reconciled) or refunds recorded. A credit portion is reversed with a `REVERSAL` credit transaction. |
| Complaint resolution | `refunds` row linked to `order_issues`. The order stays COMPLETED. |

---

## 8. Important queries

Placeholders like `:stall` are bound parameters. Every query on stall data includes `stall_id` (added automatically by the ORM, shown explicitly here).

### 8.1 Serviceable stalls near a customer
```sql
SET @cust = ST_GeomFromText('POINT(76.2673 9.9312)', 4326, 'axis-order=long-lat');  -- Kochi
SELECT s.public_id, st.display_name,
       ROUND(ST_Distance_Sphere(s.location, @cust)) AS distance_m,
       s.delivery_enabled, s.pickup_enabled, s.min_order_delivery,
       (SELECT b.fee FROM delivery_fee_bands b
         WHERE b.stall_id = s.id AND ROUND(ST_Distance_Sphere(s.location, @cust)) BETWEEN b.from_m AND b.to_m
         ORDER BY b.from_m LIMIT 1) AS delivery_fee
FROM stalls s
JOIN tenants t            ON t.id = s.tenant_id AND t.status = 'ACTIVE'
JOIN stall_translations st ON st.stall_id = s.id AND st.locale = :locale
WHERE s.status = 'ACTIVE'
  -- spatial-index prefilter: bounding box of the platform max radius, built by the app
  AND MBRContains(ST_GeomFromText(:bbox_wkt, 4326, 'axis-order=long-lat'), s.location)
  AND ( (s.delivery_enabled = 1 AND ST_Distance_Sphere(s.location, @cust) <= s.delivery_radius_m)
     OR (s.pickup_enabled  = 1 AND ST_Distance_Sphere(s.location, @cust) <= :discovery_radius_m) )
ORDER BY distance_m;
```

### 8.2 Compare a species across serviceable stalls
```sql
SELECT p.public_id, p.stall_id, p.size_grade, p.sale_unit, p.billing_basis,
       p.current_unit_price,
       pp.charge_type, pp.charge_amount, pp.expected_yield_pct,
       (sl.on_hand_qty - sl.reserved_qty - sl.online_buffer_qty) AS online_available,
       sl.oldest_batch_arrived_at
FROM products p
JOIN stock_levels sl              ON sl.product_id = p.id
JOIN daily_price_confirmations c  ON c.product_id = p.id AND c.business_date = :today
JOIN product_preparations pp      ON pp.product_id = p.id AND pp.preparation_style_id = :style
                                 AND pp.is_active = 1 AND pp.available_online = 1
WHERE p.species_id = :species
  AND p.stall_id IN (:serviceable_stall_ids)         -- from 8.1
  AND p.is_active = 1 AND p.show_online = 1
  AND sl.is_sold_out_online = 0
  AND (sl.on_hand_qty - sl.reserved_qty - sl.online_buffer_qty) >= :reserve_qty;
-- estimated totals are computed in the service with the billing engine (Decimal), then sorted
```

### 8.3 Reserve stock atomically (order placement)
```sql
-- for each line, ascending product_id
UPDATE stock_levels
   SET reserved_qty = reserved_qty + :qty, version = version + 1
 WHERE product_id = :product AND stall_id = :stall
   AND is_sold_out_online = 0
   AND on_hand_qty - reserved_qty - online_buffer_qty >= :qty;
-- ROW_COUNT() = 0  →  ROLLBACK, return INSUFFICIENT_STOCK with current availability

INSERT INTO stock_reservations (tenant_id, stall_id, product_id, order_id, order_item_id, qty, status, expires_at)
VALUES (:tenant, :stall, :product, :order, :item, :qty, 'ACTIVE', :expires);
```

### 8.4 Place-order transaction (outline)
```sql
START TRANSACTION;
  INSERT INTO idempotency_keys (... state='IN_PROGRESS') ;       -- duplicate → replay / 409
  SELECT ... FROM stalls WHERE id = :stall FOR SHARE;              -- status/open checks
  -- validate prices: cart_items.seen_price_id = products.current_price_id, else PRICE_CHANGED
  INSERT INTO orders (...);                                         -- uk_orders_request guards duplicates
  INSERT INTO order_items (...);                                    -- snapshots
  -- 8.3 for each line (ascending product_id)
  INSERT INTO order_status_history (order_id, from_status, to_status, actor_role) VALUES (:o, NULL, 'PLACED', 'CUSTOMER');
  UPDATE carts SET status = 'CONVERTED', converted_order_id = :o WHERE id = :cart AND status = 'ACTIVE';
  -- order number (8.9) taken last
  UPDATE orders SET order_number = :no WHERE id = :o;
  INSERT INTO outbox_messages (...); INSERT INTO notifications (...);
  UPDATE idempotency_keys SET state='COMPLETED', response_code=201, response_body=:json WHERE id = :k;
COMMIT;
```
(`order_number` is NOT NULL. In practice the number is taken before the order INSERT, as the last *lock* acquired; shown here as a separate step for readability.)

### 8.5 Finalize a line: FIFO consumption
```sql
-- 1. lock summary row first (global lock order)
SELECT on_hand_qty, reserved_qty FROM stock_levels WHERE product_id = :product AND stall_id = :stall FOR UPDATE;

-- 2. lock open batches FIFO
SELECT id, remaining_qty, unit_cost FROM inventory_batches
 WHERE product_id = :product AND stall_id = :stall AND status = 'OPEN' AND remaining_qty > 0
 ORDER BY arrived_at, id
 FOR UPDATE;

-- 3. per allocated batch (service splits :actual_gross_g across batches)
UPDATE inventory_batches
   SET remaining_qty = remaining_qty - :take,
       status = IF(remaining_qty = 0, 'DEPLETED', 'OPEN'),   -- MySQL evaluates SET left-to-right: sees new remaining
       version = version + 1
 WHERE id = :batch AND remaining_qty >= :take;
INSERT INTO stock_movements (tenant_id, stall_id, product_id, batch_id, movement_type, qty_delta, unit_cost,
                             source_type, source_id, posting_key, business_date, created_by)
VALUES (:tenant, :stall, :product, :batch, 'SALE_ONLINE', -:take, :cost,
        'ORDER_ITEM', :item, CONCAT('OI:', :item, ':SALE:', :batch), :today, :user);

-- 4. summary + reservation
UPDATE stock_levels
   SET on_hand_qty = on_hand_qty - :actual_gross_g,
       reserved_qty = reserved_qty - :reserved_qty, version = version + 1
 WHERE product_id = :product AND on_hand_qty >= :actual_gross_g AND reserved_qty >= :reserved_qty;
UPDATE stock_reservations SET status = 'CONSUMED', closed_at = UTC_TIMESTAMP(6), close_reason = 'FINALIZED'
 WHERE order_item_id = :item AND status = 'ACTIVE';
```

### 8.6 Release a reservation (reject, cancel, expire)
```sql
UPDATE stock_reservations SET status = 'RELEASED', closed_at = UTC_TIMESTAMP(6), close_reason = :reason
 WHERE order_id = :order AND status = 'ACTIVE';
-- then for each released row (ascending product_id):
UPDATE stock_levels SET reserved_qty = reserved_qty - :qty, version = version + 1
 WHERE product_id = :product AND reserved_qty >= :qty;
```

### 8.7 Walk-in sale stock deduction
Same as 8.5 steps 1–3 with `movement_type='SALE_WALKIN'`, `source_type='WALKIN_ITEM'`, then:
```sql
UPDATE stock_levels SET on_hand_qty = on_hand_qty - :qty, version = version + 1
 WHERE product_id = :product AND on_hand_qty >= :qty;    -- 0 rows → offer "Add missing stock" (D2)
```

### 8.8 Restore stock on void / return
```sql
INSERT INTO stock_movements (..., batch_id, movement_type, qty_delta, reversal_of_id, posting_key, ...)
SELECT tenant_id, stall_id, product_id, batch_id, 'VOID_REVERSAL', -qty_delta, unit_cost,
       source_type, source_id, id, CONCAT('REV:', id), :today, :user
  FROM stock_movements WHERE source_type = 'WALKIN_ITEM' AND source_id = :item AND qty_delta < 0;
-- uk on reversal_of_id prevents double restoration
UPDATE inventory_batches b JOIN stock_movements m ON m.batch_id = b.id AND m.reversal_of_id IS NOT NULL
   SET b.remaining_qty = b.remaining_qty + m.qty_delta, b.status = 'OPEN'
 WHERE m.posting_key IN (:new_posting_keys);
UPDATE stock_levels SET on_hand_qty = on_hand_qty + :qty WHERE product_id = :product;
```

### 8.9 Next document number (gapless)
```sql
INSERT IGNORE INTO document_sequences (scope_type, scope_id, doc_type, period_key, last_no)
VALUES ('STALL', :stall, 'WALKIN', '2026-27', 0);
SELECT last_no FROM document_sequences
 WHERE scope_type='STALL' AND scope_id=:stall AND doc_type='WALKIN' AND period_key='2026-27' FOR UPDATE;
UPDATE document_sequences SET last_no = last_no + 1
 WHERE scope_type='STALL' AND scope_id=:stall AND doc_type='WALKIN' AND period_key='2026-27';
-- number = last_no + 1; rolled back with the transaction if the sale fails → gapless
```

### 8.10 Nightly reconciliation (must return zero rows)
```sql
SELECT sl.product_id, sl.on_hand_qty, b.remaining, m.net, sl.reserved_qty, r.active_res
FROM stock_levels sl
LEFT JOIN (SELECT product_id, SUM(remaining_qty) remaining FROM inventory_batches GROUP BY product_id) b
       ON b.product_id = sl.product_id
LEFT JOIN (SELECT product_id, SUM(qty_delta) net FROM stock_movements GROUP BY product_id) m
       ON m.product_id = sl.product_id
LEFT JOIN (SELECT product_id, SUM(qty) active_res FROM stock_reservations WHERE status='ACTIVE' GROUP BY product_id) r
       ON r.product_id = sl.product_id
WHERE sl.on_hand_qty <> IFNULL(b.remaining, 0)
   OR sl.on_hand_qty <> IFNULL(m.net, 0)
   OR sl.reserved_qty <> IFNULL(r.active_res, 0);

-- money: cached vs ledger
SELECT o.id FROM orders o
LEFT JOIN (SELECT order_id, SUM(amount) paid FROM payments WHERE status='RECORDED' AND order_id IS NOT NULL GROUP BY order_id) p
       ON p.order_id = o.id
WHERE o.amount_paid <> IFNULL(p.paid, 0);

SELECT ca.id FROM credit_accounts ca
JOIN (SELECT credit_account_id, SUM(amount) bal FROM credit_transactions GROUP BY credit_account_id) t
  ON t.credit_account_id = ca.id
WHERE ca.balance <> t.bal;
```

### 8.11 Expire unaccepted orders (worker)
```sql
SELECT id, version FROM orders
 WHERE status = 'PLACED' AND accept_deadline_at < UTC_TIMESTAMP(6)
 ORDER BY accept_deadline_at
 LIMIT 50
 FOR UPDATE SKIP LOCKED;
-- per order: status → EXPIRED (version check), 8.6 release, history row, notification
```

### 8.12 Daily stock report (opening → closing)
```sql
SELECT m.product_id,
  SUM(CASE WHEN m.business_date <  :d THEN m.qty_delta ELSE 0 END)                                  AS opening,
  SUM(CASE WHEN m.business_date = :d AND m.movement_type IN ('ARRIVAL','UNRECORDED_ARRIVAL') THEN m.qty_delta ELSE 0 END) AS arrivals,
  -SUM(CASE WHEN m.business_date = :d AND m.movement_type = 'SALE_WALKIN' THEN m.qty_delta ELSE 0 END) AS walkin_sold,
  -SUM(CASE WHEN m.business_date = :d AND m.movement_type = 'SALE_ONLINE' THEN m.qty_delta ELSE 0 END) AS online_sold,
  -SUM(CASE WHEN m.business_date = :d AND m.movement_type = 'WASTAGE'     THEN m.qty_delta ELSE 0 END) AS wasted,
  SUM(CASE WHEN m.business_date = :d AND m.movement_type IN
      ('ADJUSTMENT_PLUS','ADJUSTMENT_MINUS','VOID_REVERSAL','RETURN_TO_STOCK','PURCHASE_VOID') THEN m.qty_delta ELSE 0 END) AS adjustments,
  SUM(CASE WHEN m.business_date <= :d THEN m.qty_delta ELSE 0 END)                                  AS closing
FROM stock_movements m
WHERE m.stall_id = :stall AND m.business_date <= :d
GROUP BY m.product_id;
-- If history grows large: R2 adds a nightly stock_daily_snapshots table so "opening" reads one row.
```

### 8.13 Daily sales and collections
```sql
SELECT 'WALKIN' channel, COUNT(*) cnt, SUM(total_amount) sales
  FROM walkin_sales WHERE stall_id = :stall AND business_date = :d AND status = 'COMPLETED'
UNION ALL
SELECT 'ONLINE', COUNT(*), SUM(total_final)
  FROM orders WHERE stall_id = :stall AND completed_business_date = :d AND status = 'COMPLETED';

SELECT p.method, SUM(p.amount) received,
       IFNULL((SELECT SUM(r.amount) FROM refunds r
                WHERE r.stall_id = :stall AND r.business_date = :d AND r.status = 'RECORDED' AND r.method = p.method), 0) refunded
  FROM payments p
 WHERE p.stall_id = :stall AND p.business_date = :d AND p.status = 'RECORDED'
 GROUP BY p.method;
```

### 8.14 Cost of goods sold (R2 profit)
```sql
SELECT
  SUM(-m.qty_delta * m.unit_cost / IF(p.stock_unit = 'G', 1000, 1))             AS cogs,
  SUM(CASE WHEN m.unit_cost IS NULL THEN -m.qty_delta ELSE 0 END)               AS qty_unknown_cost
FROM stock_movements m
JOIN products p ON p.id = m.product_id
LEFT JOIN stock_movements o ON o.id = m.reversal_of_id
WHERE m.stall_id = :stall AND m.business_date BETWEEN :from AND :to
  AND COALESCE(o.movement_type, m.movement_type) IN ('SALE_WALKIN','SALE_ONLINE');
-- reversals of sales (positive deltas) reduce COGS automatically
```

### 8.15 Credit: limit check and FIFO aging
```sql
SELECT balance, credit_limit, status FROM credit_accounts WHERE id = :acct AND tenant_id = :tenant FOR UPDATE;
-- service: balance + :amount <= credit_limit OR owner override

-- aging: repayments settle oldest sales first
WITH s AS (
  SELECT id, created_at, amount,
         SUM(amount) OVER (ORDER BY created_at, id) AS cum
  FROM credit_transactions WHERE credit_account_id = :acct AND amount > 0
), paid AS (
  SELECT -IFNULL(SUM(amount), 0) AS total FROM credit_transactions WHERE credit_account_id = :acct AND amount < 0
)
SELECT CASE WHEN DATEDIFF(UTC_DATE(), DATE(s.created_at)) <= 7  THEN '0-7'
            WHEN DATEDIFF(UTC_DATE(), DATE(s.created_at)) <= 30 THEN '8-30'
            WHEN DATEDIFF(UTC_DATE(), DATE(s.created_at)) <= 60 THEN '31-60' ELSE '60+' END AS bucket,
       SUM(LEAST(s.amount, GREATEST(0, s.cum - paid.total))) AS outstanding
FROM s CROSS JOIN paid
GROUP BY bucket;
```

### 8.16 Customer order history (no tenant context)
```sql
SELECT o.public_id, o.order_number, o.status, o.total_estimated, o.total_final, o.placed_at,
       JSON_UNQUOTE(JSON_EXTRACT(o.stall_name_snapshot, CONCAT('$.', :locale))) AS stall_name
  FROM orders o
 WHERE o.customer_id = :me
 ORDER BY o.placed_at DESC
 LIMIT 20;
```

### 8.17 Audit trail of an entity
```sql
SELECT created_at, actor_user_id, actor_role, action, before_data, after_data, reason
  FROM audit_logs WHERE entity_type = 'order' AND entity_id = :id ORDER BY created_at;
```

---

## 9. Indexing strategy

**Principles**
1. Every FK has an index (InnoDB requires it). Composite FKs are served by the `(stall_id, id)` unique keys.
2. **Stall-first composite indexes** for every stall-scoped list: `(stall_id, <filter>, <sort>)`. Scoped queries never scan other stalls' rows.
3. Index for the **access path**, not per column. Each hot screen or job has exactly one supporting index (below).
4. Ledgers are write-heavy. They get only the indexes needed for reconciliation, reports and source lookup.
5. Uniqueness is enforced in the database (business keys, idempotency, posting keys), not only in code.
6. Generated columns + unique indexes implement "only one active X" (MySQL has no partial indexes).
7. Review with `EXPLAIN ANALYZE` and the slow query log (> 200 ms) before each release.

**Hot paths**

| Access path | Index |
|---|---|
| Nearby stalls | `SPATIAL sx_stalls_location` + `ix_stalls_status` |
| Species search (EN/ML prefix) | `species_search_terms.ix_sst_term (term_norm)` with `LIKE 'term%'` |
| Compare species | `products.ix_products_species (species_id, is_active, show_online)` → `stock_levels` PK → `daily_price_confirmations` PK |
| Stall catalog / stock board | `products.uk_products_stall_id`, `stock_levels.ix_sl_stall` |
| Order placement guard | `stock_levels` PK (row lock) |
| FIFO allocation | `inventory_batches.ix_batches_fifo (product_id, status, arrived_at, id)` |
| Stall order queue | `orders.ix_orders_queue (stall_id, status, placed_at)` |
| Customer order history | `orders.ix_orders_customer (customer_id, placed_at)` |
| Acceptance-timeout job | `orders.ix_orders_deadline (status, accept_deadline_at)` |
| Approval-timeout job | `bill_approvals.ix_ba_expiry (decision, expires_at)` |
| Delivery staff list | `orders.ix_orders_assignee (assigned_to_user_id, status)` |
| Daily sales | `walkin_sales.ix_ws_date`, `orders.ix_orders_completed` |
| Collections | `payments.ix_pay_daily (stall_id, business_date, method, status)` |
| Stock report | `stock_movements.ix_sm_stall_date_type (stall_id, business_date, movement_type)` |
| Product history | `stock_movements.ix_sm_product_date` |
| Reverse lookups (void/restore) | `stock_movements.ix_sm_source (source_type, source_id)` |
| Credit statement | `credit_transactions.ix_ct_account (credit_account_id, created_at)` |
| Outbox worker | `outbox_messages.ix_outbox_due (status, next_attempt_at)` |
| Notifications bell | `notifications.ix_notif_user (user_id, read_at, created_at)` |
| Audit search | `audit_logs` (tenant, entity, actor, action) + created_at |

**Volume estimate (year one, 50 stalls)**

| Table | Rows/year | Note |
|---|---|---|
| orders / order_items | ~70k / ~200k | 200 orders/day |
| walkin_sales / items | ~2.7M / ~4M | about 150 counter sales per stall per day |
| stock_movements | ~7M | ~1.2 per sale line + arrivals |
| payments | ~3M | |
| audit_logs | ~10M | Largest table. Archived yearly. |

This fits comfortably on a single MySQL 8 instance with these indexes (a few GB). Partitioning isn't used, because InnoDB doesn't support foreign keys on partitioned tables. Archiving (§11) handles growth instead.

---

## 10. Sample records

Scenario: stall **"Kadappuram Fresh Fish", Vypin**, on business date **2026-12-05**. Times are in UTC (IST − 5:30).

**tenants / stalls / policies**

| tenants.id | legal_name | status | plan_code |
|---|---|---|---|
| 1 | Kadappuram Fresh Fish | ACTIVE | PILOT |

| stalls.id | tenant_id | code | slug | location (lat, lng) | delivery_radius_m | status |
|---|---|---|---|---|---|---|
| 10 | 1 | KVY01 | kadappuram-vypin | 10.0063, 76.2240 | 5000 | ACTIVE |

| stall_policies.stall_id | tolerance_pct | accept_timeout_min | approval_timeout_min |
|---|---|---|---|
| 10 | 10.00 | 15 | 15 |

| delivery_fee_bands | stall_id | from_m | to_m | fee |
|---|---|---|---|---|
| 31 | 10 | 0 | 3000 | 20.00 |
| 32 | 10 | 3000 | 5000 | 40.00 |

**Catalog**

| products.id | stall_id | species | size_grade | sale_unit | billing_basis | stock_unit | min_qty | qty_step | current_unit_price |
|---|---|---|---|---|---|---|---|---|---|
| 100 | 10 | Ayala (mackerel) | MEDIUM | KG | GROSS | G | 500 | 250 | 240.00 |
| 101 | 10 | Chemmeen (prawns) | MEDIUM | KG | NET | G | 250 | 250 | 620.00 |

| product_preparations.id | product_id | style | charge_type | charge_amount | expected_yield_pct |
|---|---|---|---|---|---|
| 200 | 100 | WHOLE | NONE | 0.00 | 100.00 |
| 201 | 100 | CURRY_CUT | PER_KG_GROSS | 30.00 | 65.00 |
| 202 | 101 | PEELED_DEVEINED | NONE | 0.00 | 55.00 |

| product_prices.id | product_id | unit_price | previous_price | effective_from (UTC) | business_date |
|---|---|---|---|---|---|
| 300 | 100 | 250.00 | – | 2026-12-04 00:30 | 2026-12-04 |
| 301 | 100 | 240.00 | 250.00 | 2026-12-05 00:20 | 2026-12-05 |

| daily_price_confirmations | product_id | business_date | product_price_id |
|---|---|---|---|
| | 100 | 2026-12-05 | 301 |

**Arrival → batch → stock**

| purchases.id | stall_id | source_type | supplier_name_text | arrived_at (UTC) | total_amount |
|---|---|---|---|---|---|
| 400 | 10 | AUCTION | Munambam harbour auction | 2026-12-05 00:15 | 8800.00 |

| purchase_items.id | purchase_id | product_id | quantity (g) | box_count | amount | landed_unit_cost (₹/kg) |
|---|---|---|---|---|---|---|
| 401 | 400 | 100 | 44000 | 2 | 8800.00 | 200.0000 |

| inventory_batches.id | product_id | purchase_item_id | arrived_at | received_qty | remaining_qty | unit_cost |
|---|---|---|---|---|---|---|
| 500 | 100 | 401 | 2026-12-05 00:15 | 44000 | 44000 → **40940** | 200.0000 |

**Walk-in sale (2 kg Ayala, whole)**

| walkin_sales.id | receipt_number | total_amount | paid_amount | status |
|---|---|---|---|---|
| 600 | W/2026-27/000871 | 480.00 | 480.00 | COMPLETED |

| walkin_sale_items.id | product_id | quantity (g) | list_unit_price | unit_price | line_amount |
|---|---|---|---|---|---|
| 601 | 100 | 2000 | 240.00 | 240.00 | 480.00 |

**Online order (1 kg Ayala, curry cut, delivery 2.4 km)**

| orders.id | order_number | status | items_estimated | prep_estimated | delivery_fee | total_estimated | approved_max_amount | items_final | prep_final | rounding_final | total_final | finalize_mode |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 700 | KVY01-261205-0042 | COMPLETED | 240.00 | 30.00 | 20.00 | 290.00 | 317.00 | 254.40 | 31.80 | −0.20 | 306.00 | AUTO |

| order_items.id | order_id | product_price_id | unit_price | requested_qty | reserved_qty | est_line_amount | actual_gross_g | actual_net_g | billed_qty | final_line_amount |
|---|---|---|---|---|---|---|---|---|---|---|
| 701 | 700 | 301 | 240.00 | 1000 | 1000 | 270.00 | 1060 | 690 | 1060 | 286.20 |

| stock_reservations.id | order_item_id | qty | status | close_reason |
|---|---|---|---|---|
| 800 | 701 | 1000 | CONSUMED | FINALIZED |

**Movements**

| stock_movements.id | batch_id | movement_type | qty_delta | unit_cost | source | posting_key |
|---|---|---|---|---|---|---|
| 900 | 500 | ARRIVAL | +44000 | 200.0000 | PURCHASE_ITEM 401 | PI:401:ARRIVAL:500 |
| 901 | 500 | SALE_WALKIN | −2000 | 200.0000 | WALKIN_ITEM 601 | WI:601:SALE:500 |
| 902 | 500 | SALE_ONLINE | −1060 | 200.0000 | ORDER_ITEM 701 | OI:701:SALE:500 |

**stock_levels after:** product 100 has on_hand_qty **40,940** g, reserved_qty 0. Reconciliation: Σ movements = 44000 − 2000 − 1060 = 40940 = batch remaining ✔.

**Payments**

| payments.id | target | method | amount | upi_utr | status |
|---|---|---|---|---|---|
| 1000 | walkin_sale 600 | CASH | 480.00 | – | RECORDED |
| 1001 | order 700 | UPI_DIRECT | 306.00 | 634512987001 | RECORDED |

**Credit (R2 example)**

| credit_transactions.id | account | txn_type | amount | balance_after | posting_key |
|---|---|---|---|---|---|
| 1100 | 50 (Hotel Sagara) | SALE | +3450.00 | 15200.00 | WS:612:CREDIT |
| 1101 | 50 | REPAYMENT | −10000.00 | 5200.00 | PAY:1010:REPAY |

**COGS check (R2):** (2000 + 1060) g × ₹200/kg = **₹612.00**. Revenue ₹480 + ₹306 = ₹786. Gross margin ₹174 (before expenses).

---

## 11. Retention, archiving and operations

| Data | Retention (subject to legal confirmation, OQ-L3) | Approach |
|---|---|---|
| Orders, sales, payments, refunds, credit, stock movements | ≥ 8 years (Indian books-of-account practice; confirm with a CA) | Kept in the primary DB. Archive to a read-only schema after 3 years. |
| Audit logs | 3 years online, then archive | Yearly export to encrypted object storage |
| Notifications | 90 days | Nightly delete (allowed: not financial) |
| Idempotency keys | 24 h | Hourly delete of expired rows |
| Auth sessions / tokens | 30 days after expiry | Nightly delete |
| Carts | ABANDONED > 30 days | Nightly delete |
| Personal data on deletion request | Anonymize (`users.anonymized_at`, `stall_customers.anonymized_at`). Keep financial rows with anonymized references. | Service-level job |

**Database users**

| User | Privileges |
|---|---|
| `fc_app` | SELECT, INSERT, UPDATE on all tables. DELETE **only** on `carts`, `cart_items`, `idempotency_keys`, `notifications`, `auth_sessions`, `auth_tokens`, `outbox_messages`, `stall_hours`, `stall_closures`, `delivery_fee_bands`, `membership_permissions`, `role_permissions`. |
| `fc_migrate` | DDL (used only by migrations in CI/CD) |
| `fc_report` | SELECT only (reports, BI) |
| `fc_backup` | SELECT, LOCK TABLES, SHOW VIEW, TRIGGER, EVENT, PROCESS (for dumps) |

**MySQL settings (pilot VM):** `default-time-zone = '+00:00'`, `transaction-isolation = READ-COMMITTED` (app sessions), `sql_mode = STRICT_ALL_TABLES,NO_ZERO_DATE,NO_ZERO_IN_DATE,ERROR_FOR_DIVISION_BY_ZERO,ONLY_FULL_GROUP_BY`, `innodb_buffer_pool_size` ≈ 50–60% of the RAM given to MySQL, binary logging ON (for point-in-time recovery, R2), `slow_query_log = ON` (200 ms).

**Backups:** nightly consistent dump including routines and triggers, encrypted, off-site (see `03-architecture.md` §9). The restore test includes running §8.10 reconciliation on the restored copy.

---

## 12. Items to confirm

| # | Item | Proposal |
|---|---|---|
| 1 | **D2: no negative stock.** A walk-in sale beyond system stock requires "Add missing stock" (UNRECORDED_ARRIVAL), flagged for owner review. This replaces SRS CR-19. | Approve |
| 2 | **D1: integer grams** in storage, kg in the UI. SRS CR-01 is updated accordingly. | Approve |
| 3 | **Restoration only for uncut fish on the same business day.** Cut fish from cancelled or no-show orders becomes wastage. | Approve |
| 4 | **Server-side carts** replace client-only carts | Approve |
| 5 | Order number format `{STALLCODE}-{YYMMDD}-{seq}`. Walk-in receipt `W/{FY}/{seq}`. | Approve or change |
| 6 | Create R2/R3 tables (credit, suppliers ledger, reviews, subscriptions) in the **first** migration but leave them unused | Approve (lower risk later) |
| 7 | Retention of financial data ≥ 8 years | Confirm with a CA |

After approval:
1. Update `SRS.md` (CR-01, CR-19), `02-business-rules.md` and `03-architecture.md` (carts, isolation level, DB users) to match.
2. Generate Flask-Migrate migrations from this design. That happens only on your instruction.
