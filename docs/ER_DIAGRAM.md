# FishConnect — ER Diagrams

Version 1.0 (for approval) · 2026-12-05 · Companion to [DATABASE_DESIGN.md](DATABASE_DESIGN.md)

The schema has about 75 tables. One diagram with all of them would be unreadable, so this file has:
1. A **domain overview** (entities only).
2. **One diagram per domain**, showing keys and the most important columns. The full column lists are in `DATABASE_DESIGN.md` §5.

Legend:
- **PK** = primary key, **FK** = foreign key, **UK** = unique key.
- Every stall-owned table carries both `tenant_id` and `stall_id`. Composite foreign keys guarantee that a child row belongs to the same stall as its parent (see DATABASE_DESIGN §6.1).
- Weights and stock quantities are **integer grams** (or pieces). Money is `DECIMAL`.

---

## 1. Domain overview

```mermaid
erDiagram
    users ||--o{ tenant_memberships : "works at"
    tenants ||--o{ tenant_memberships : employs
    tenants ||--|{ stalls : owns
    tenants ||--o{ tenant_subscriptions : subscribes
    subscription_plans ||--o{ tenant_subscriptions : "plan of"

    fish_species ||--o{ products : classifies
    stalls ||--o{ products : sells
    products ||--o{ product_prices : "priced by"
    products ||--o{ product_preparations : offers
    products ||--|| stock_levels : "stock summary"
    products ||--o{ inventory_batches : "stocked in"
    inventory_batches ||--o{ stock_movements : "moved by"
    products ||--o{ stock_reservations : "reserved by"

    suppliers ||--o{ purchases : supplies
    purchases ||--|{ purchase_items : contains
    purchase_items ||--|| inventory_batches : creates

    users ||--o{ carts : has
    carts ||--o{ cart_items : contains
    users ||--o{ orders : places
    stalls ||--o{ orders : receives
    orders ||--|{ order_items : contains
    order_items ||--o| stock_reservations : holds
    orders ||--o{ order_status_history : logs

    stalls ||--o{ walkin_sales : records
    walkin_sales ||--|{ walkin_sale_items : contains

    orders ||--o{ payments : "paid by"
    walkin_sales ||--o{ payments : "paid by"
    payments ||--o{ refunds : "refunded by"

    tenants ||--o{ stall_customers : knows
    stall_customers ||--o| credit_accounts : "may have"
    credit_accounts ||--o{ credit_transactions : ledger

    tenants ||--o{ audit_logs : "audited in"
```

---

## 2. Identity, tenancy and access

```mermaid
erDiagram
    users {
        bigint id PK
        char public_id UK
        varchar phone_e164 UK
        varchar email UK
        varchar username UK
        varchar platform_role "CUSTOMER|SUPER_ADMIN|NONE"
        varchar status
    }
    auth_sessions {
        bigint id PK
        bigint user_id FK
        char family_id
        char refresh_token_hash UK
        datetime expires_at
        datetime revoked_at
    }
    user_addresses {
        bigint id PK
        bigint user_id FK
        point location "SRID 4326"
        char pincode
    }
    tenants {
        bigint id PK
        char public_id UK
        varchar status "PENDING_APPROVAL|ACTIVE|..."
        varchar plan_code
    }
    stalls {
        bigint id PK
        bigint tenant_id FK
        varchar slug UK
        point location "SRID 4326, SPATIAL"
        varchar status
        decimal delivery_radius_km
    }
    stall_policies {
        bigint stall_id PK
        decimal tolerance_pct
        smallint accept_timeout_min
    }
    delivery_fee_bands {
        bigint id PK
        bigint stall_id FK
        int from_m
        int to_m
        decimal fee
    }
    tenant_memberships {
        bigint id PK
        bigint tenant_id FK
        bigint user_id FK
        varchar role_code "OWNER|EMPLOYEE"
        varchar status
    }
    permissions {
        smallint id PK
        varchar code UK
    }
    membership_permissions {
        bigint membership_id PK
        smallint permission_id PK
    }
    roles {
        int id PK
        varchar code
        bigint tenant_id "NULL = system role"
    }
    role_permissions {
        int role_id PK
        smallint permission_id PK
    }

    users ||--o{ auth_sessions : has
    users ||--o{ user_addresses : saves
    users ||--o{ tenant_memberships : "member of"
    tenants ||--o{ tenant_memberships : has
    tenants ||--|{ stalls : owns
    stalls ||--|| stall_policies : configures
    stalls ||--o{ delivery_fee_bands : charges
    tenant_memberships ||--o{ membership_permissions : granted
    permissions ||--o{ membership_permissions : in
    roles ||--o{ role_permissions : bundles
    permissions ||--o{ role_permissions : in
```

---

## 3. Catalog and pricing

```mermaid
erDiagram
    categories {
        int id PK
        varchar code UK
    }
    fish_species {
        int id PK
        int category_id FK
        varchar scientific_name
    }
    fish_species_translations {
        int species_id PK
        varchar locale PK
        varchar name
    }
    species_search_terms {
        bigint id PK
        int species_id FK
        varchar term_norm "indexed prefix search"
    }
    preparation_styles {
        int id PK
        varchar code UK
        decimal default_yield_pct
    }
    products {
        bigint id PK
        bigint tenant_id FK
        bigint stall_id FK
        int species_id FK
        varchar size_grade
        varchar sale_unit "KG|PIECE_FIXED|PIECE_WEIGHED|PACK"
        varchar billing_basis "GROSS|NET"
        varchar stock_unit "G|PC"
        bigint current_price_id FK
    }
    product_preparations {
        bigint id PK
        bigint product_id FK
        int preparation_style_id FK
        varchar charge_type
        decimal charge_amount
        decimal expected_yield_pct
    }
    product_prices {
        bigint id PK
        bigint product_id FK
        decimal unit_price
        datetime effective_from
        bigint set_by FK
    }
    daily_price_confirmations {
        bigint product_id PK
        date business_date PK
        bigint product_price_id FK
    }

    categories ||--o{ fish_species : groups
    fish_species ||--o{ fish_species_translations : "named in"
    fish_species ||--o{ species_search_terms : "found by"
    fish_species ||--o{ products : classifies
    products ||--o{ product_preparations : offers
    preparation_styles ||--o{ product_preparations : defines
    products ||--o{ product_prices : "price history"
    products ||--o{ daily_price_confirmations : "confirmed daily"
    product_prices ||--o{ daily_price_confirmations : confirms
```

---

## 4. Inventory, purchasing and stock

```mermaid
erDiagram
    suppliers {
        bigint id PK
        bigint tenant_id FK
        varchar name
        decimal balance_cached
    }
    purchases {
        bigint id PK
        bigint stall_id FK
        bigint supplier_id FK "nullable"
        varchar source_type
        datetime arrived_at
        varchar status "POSTED|VOID"
        char client_txn_id UK
    }
    purchase_items {
        bigint id PK
        bigint purchase_id FK
        bigint product_id FK
        int quantity "grams or pieces"
        decimal amount
        decimal landed_unit_cost
    }
    purchase_charges {
        bigint id PK
        bigint purchase_id FK
        varchar charge_type
        decimal amount
    }
    supplier_transactions {
        bigint id PK
        bigint supplier_id FK
        varchar txn_type
        decimal amount "signed"
        varchar posting_key UK
    }
    inventory_batches {
        bigint id PK
        bigint stall_id FK
        bigint product_id FK
        bigint purchase_item_id FK "UK, nullable"
        datetime arrived_at
        int received_qty
        int remaining_qty "CHECK 0..received"
        decimal unit_cost
    }
    stock_levels {
        bigint product_id PK
        bigint stall_id FK
        int on_hand_qty "CHECK >= 0"
        int reserved_qty "CHECK >= 0"
        int online_buffer_qty
        int version
    }
    stock_movements {
        bigint id PK
        bigint stall_id FK
        bigint product_id FK
        bigint batch_id FK
        varchar movement_type
        int qty_delta "signed"
        varchar source_type
        bigint source_id
        varchar posting_key UK
        bigint reversal_of_id FK
    }
    stock_reservations {
        bigint id PK
        bigint stall_id FK
        bigint product_id FK
        bigint order_item_id FK "UK"
        int qty
        varchar status "ACTIVE|CONSUMED|RELEASED"
    }
    stock_adjustments {
        bigint id PK
        bigint product_id FK
        int qty_delta
        varchar reason_code
    }
    wastage_entries {
        bigint id PK
        bigint product_id FK
        int quantity
        varchar reason_code
    }
    day_closes {
        bigint id PK
        bigint stall_id FK
        date business_date "UK with stall"
        varchar status
    }
    day_close_lines {
        bigint id PK
        bigint day_close_id FK
        bigint product_id FK
        int system_qty
        int counted_qty
    }

    suppliers ||--o{ purchases : supplies
    suppliers ||--o{ supplier_transactions : ledger
    purchases ||--|{ purchase_items : contains
    purchases ||--o{ purchase_charges : incurs
    purchase_items ||--o| inventory_batches : creates
    inventory_batches ||--o{ stock_movements : "moved by"
    stock_levels ||--o{ stock_reservations : "sum of active"
    stock_adjustments ||--o{ stock_movements : posts
    wastage_entries ||--o{ stock_movements : posts
    day_closes ||--|{ day_close_lines : counts
```

---

## 5. Customers, carts, orders and walk-in sales

```mermaid
erDiagram
    users ||--o{ carts : owns
    carts {
        bigint id PK
        bigint customer_id FK
        bigint stall_id FK
        varchar status "ACTIVE|CONVERTED|ABANDONED"
        bigint active_customer_key UK "generated"
    }
    cart_items {
        bigint id PK
        bigint cart_id FK
        bigint product_id FK
        bigint product_preparation_id FK
        int requested_qty
        bigint seen_price_id FK
    }
    stall_customers {
        bigint id PK
        bigint tenant_id FK
        bigint user_id FK "nullable link to platform user"
        varchar phone_e164 "UK with tenant"
        tinyint is_blocked
    }
    orders {
        bigint id PK
        char public_id UK
        varchar order_number "UK with stall"
        bigint stall_id FK
        bigint customer_id FK
        bigint stall_customer_id FK
        varchar status
        decimal total_estimated
        decimal approved_max_amount
        decimal total_final
        varchar finalize_mode
        int version
    }
    order_items {
        bigint id PK
        bigint order_id FK
        bigint product_id FK
        bigint product_price_id FK
        decimal unit_price "snapshot"
        int requested_qty
        int reserved_qty
        int actual_gross_g
        int actual_net_g
        decimal line_final
    }
    order_status_history {
        bigint id PK
        bigint order_id FK
        varchar from_status
        varchar to_status
        bigint actor_user_id FK
    }
    bill_approvals {
        bigint id PK
        bigint order_id FK
        decimal proposed_total
        varchar decision
        varchar channel "APP|PHONE"
    }
    order_issues {
        bigint id PK
        bigint order_id FK
        varchar issue_type
        varchar status
    }
    walkin_sales {
        bigint id PK
        varchar receipt_number "UK with stall + FY"
        bigint stall_id FK
        bigint stall_customer_id FK "nullable"
        varchar status "COMPLETED|VOIDED|PARKED"
        decimal total_amount
        char client_txn_id "UK with stall"
    }
    walkin_sale_items {
        bigint id PK
        bigint walkin_sale_id FK
        bigint product_id FK
        int quantity
        decimal list_unit_price
        decimal unit_price
        decimal line_amount
    }

    carts ||--o{ cart_items : contains
    users ||--o{ orders : places
    stall_customers ||--o{ orders : "stall view of"
    orders ||--|{ order_items : contains
    orders ||--o{ order_status_history : logs
    orders ||--o{ bill_approvals : requests
    orders ||--o{ order_issues : disputes
    stall_customers ||--o{ walkin_sales : buys
    walkin_sales ||--|{ walkin_sale_items : contains
```

---

## 6. Payments, refunds and credit

```mermaid
erDiagram
    payments {
        bigint id PK
        char public_id UK
        bigint stall_id FK
        bigint order_id FK "exactly one of"
        bigint walkin_sale_id FK "exactly one of"
        bigint credit_account_id FK "exactly one of"
        varchar method "CASH|UPI_DIRECT|GATEWAY"
        decimal amount
        varchar status "RECORDED|VOIDED"
        char client_txn_id "UK with stall"
    }
    refunds {
        bigint id PK
        bigint payment_id FK
        bigint order_issue_id FK
        decimal amount
        varchar status
        char client_txn_id "UK with stall"
    }
    credit_accounts {
        bigint id PK
        bigint tenant_id FK
        bigint stall_customer_id FK "UK"
        decimal credit_limit
        decimal balance
        int version
    }
    credit_transactions {
        bigint id PK
        bigint credit_account_id FK
        varchar txn_type "SALE|REPAYMENT|REFUND|WRITE_OFF|ADJUSTMENT|REVERSAL"
        decimal amount "signed"
        decimal balance_after
        bigint walkin_sale_id FK
        bigint payment_id FK
        varchar posting_key UK
    }

    payments ||--o{ refunds : "refunded by"
    credit_accounts ||--o{ credit_transactions : ledger
    credit_accounts ||--o{ payments : "repaid by"
    payments ||--o| credit_transactions : "repayment entry"
```

---

## 7. Subscriptions, reviews and cross-cutting

```mermaid
erDiagram
    subscription_plans {
        int id PK
        varchar code UK
        decimal price
        varchar billing_period
        json features
    }
    tenant_subscriptions {
        bigint id PK
        bigint tenant_id FK
        int plan_id FK
        varchar status
        date period_start
        date period_end
        bigint current_tenant_key UK "generated"
    }
    subscription_invoices {
        bigint id PK
        varchar invoice_number UK
        bigint tenant_subscription_id FK
        decimal total_amount
        varchar status
    }
    subscription_payments {
        bigint id PK
        bigint subscription_invoice_id FK
        decimal amount
        varchar reference
    }
    reviews {
        bigint id PK
        bigint order_id FK "UK"
        bigint stall_id FK
        tinyint rating
        varchar status
    }
    review_replies {
        bigint review_id PK
        text body
    }
    audit_logs {
        bigint id PK
        bigint tenant_id "nullable"
        bigint actor_user_id
        varchar action
        varchar entity_type
        char entity_public_id
        json before_data
        json after_data
    }
    idempotency_keys {
        bigint id PK
        bigint user_id
        varchar idem_key "UK with user"
        char request_hash
        json response_body
    }
    document_sequences {
        bigint stall_id PK
        varchar doc_type PK
        varchar period_key PK
        int last_no
    }

    subscription_plans ||--o{ tenant_subscriptions : "plan of"
    tenant_subscriptions ||--o{ subscription_invoices : bills
    subscription_invoices ||--o{ subscription_payments : "paid by"
    reviews ||--o| review_replies : "answered by"
```
