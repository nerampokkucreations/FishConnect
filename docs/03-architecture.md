# FishConnect — Architecture

Version 0.2 (DRAFT) · 2026-12-05 · Status: awaiting approval

---

## 1. Architectural style
- **Modular monolith.** One Flask API and one React SPA in a single Git monorepo.
  - Feature modules have explicit boundaries, so any of them could be split out later if load ever requires it. At the year-one target (~200 orders/day) that won't be needed.
- **Multi-tenancy:** one shared MySQL database and schema, with `tenant_id` scoping enforced automatically in the ORM (§5).
- **Mobile-first** responsive web app. A PWA (installable, push notifications) is a future step.
- **Free-tier and portable:** everything runs in Docker Compose on a single Ubuntu VM, with no cloud-proprietary services.

## 2. Technology stack

| Layer | Choice | Notes |
|---|---|---|
| Frontend | React + Vite + JavaScript, Material UI | Code-split routes per role area |
| Frontend libs | React Router, TanStack Query, React Hook Form + Zod, axios, react-i18next, Leaflet (maps) | |
| Fonts | Noto Sans + Noto Sans Malayalam | Self-hosted, subset |
| Backend | Python 3.14, Flask (app factory + blueprints), Gunicorn | |
| Backend libs | SQLAlchemy 2.x, Flask-Migrate (Alembic), Marshmallow, Flask-JWT-Extended, argon2-cffi, Flask-Limiter, `phonenumbers`, pyotp, python-ulid, boto3 (S3-compatible) | Final list confirmed at scaffold time |
| Database | MySQL 8 (InnoDB, `utf8mb4_0900_ai_ci`), PyMySQL driver | Spatial types for stall location |
| Cache / limits | Redis | Rate limiting, token denylist, short-lived caches |
| Background work | DB outbox table + a small worker container (Flask CLI loop) | No Celery in the MVP. Can upgrade to RQ or Celery later. |
| Object storage | S3-compatible API. Local MinIO in development, OCI Object Storage (S3-compat) in production. | Product, stall and QR images |
| Web server | Nginx (TLS via Let's Encrypt / certbot) | Serves the SPA and proxies `/api` |
| Email | Transactional email provider on its free tier, behind an `EmailSender` interface | Provider chosen at Phase 4 (OQ-A1) |
| Maps | Leaflet + OpenStreetMap tiles. Browser geolocation for "use my location". | No paid geocoding in the MVP. Tile provider reviewed before public launch (OSM tile policy). |
| CI | GitHub Actions | lint → test (MySQL service) → build |
| Monitoring | Sentry (free tier), UptimeRobot-style uptime check, Docker health checks | |

## 3. System context and deployment

```
                    Customers / Stall staff / Super admin (browsers)
                                      │ HTTPS 443
                    ┌─────────────────▼───────────────────────────────┐
                    │ Oracle Cloud Always Free — Ubuntu VM (ARM64)    │
                    │  Docker Compose                                 │
                    │  ┌───────────┐   ┌───────────────────────────┐  │
                    │  │  nginx    │──▶│ api (gunicorn + Flask)    │  │
                    │  │ SPA + TLS │   └──────┬──────────┬─────────┘  │
                    │  └───────────┘          │          │            │
                    │        ┌────────────────▼──┐  ┌────▼─────┐      │
                    │        │ mysql:8 (volume)  │  │ redis    │      │
                    │        └────────▲──────────┘  └──────────┘      │
                    │  ┌──────────────┴───┐  ┌──────────────────────┐ │
                    │  │ worker (outbox,  │  │ backup (cron:        │ │
                    │  │ timeouts, email) │  │ dump→encrypt→upload) │ │
                    │  └──────────────────┘  └──────────┬───────────┘ │
                    └───────────────────────────────────┼─────────────┘
                                                        ▼
                      OCI Object Storage (images + encrypted backups)
                      + second off-site copy of backups (another provider or owner's storage)
```

Hosting notes:
- The OCI Always Free Ampere A1 VMs are **ARM64**. Every image (Python, MySQL 8, Redis, Nginx) has to be available for ARM64; all of those do. We build our own images on the VM or as multi-arch images in CI.
- Oracle can **reclaim idle Always Free instances**, and free-tier limits change. Before provisioning, check the current terms, and consider upgrading the account to Pay-As-You-Go (still $0 if usage stays within Always Free) to avoid reclamation. **(OQ-H1)**
- Portability: moving to AWS, Azure, GCP or another VPS means copying the compose file, env file and backups. The S3 endpoint is configurable.

Environments:
- **local:** Docker Compose for MySQL, Redis and MinIO. Flask and Vite run natively for hot reload.
- **ci:** GitHub Actions with a MySQL service.
- **production:** the OCI VM.
- **staging:** a second compose project on the same VM with a separate DB and subdomain, if resources allow **(OQ-H2)**.

## 4. Request flow and API conventions
- The SPA calls `/api/v1/...` with JSON over HTTPS. Dev uses the Vite proxy, and production is same-origin through Nginx, so there's no CORS in production.
- **Authentication:**
  - Login sets an access JWT (15 min) and a refresh token (30 days, rotating, reuse detection) in `httpOnly; Secure; SameSite=Lax` cookies.
  - CSRF uses double-submit, with an `X-CSRF-Token` header on mutating requests.
- **Request pipeline:** request ID → authentication → load the user and memberships → set the **tenant context** → permission check → Marshmallow validation → service → serialized response.
- **Errors:** `{"error": {"code": "ORDER_NOT_CANCELLABLE", "message": "...", "details": {...}}}`. The frontend translates `code` with i18n, so the backend stays language-neutral for validation errors.
- **Endpoint areas:**
  - `/api/v1/auth/*`
  - `/api/v1/me/*` (customer self-service)
  - `/api/v1/marketplace/*` (public and customer browsing)
  - `/api/v1/stall/*` (tenant staff; tenant from context)
  - `/api/v1/admin/*` (super admin)
- **IDs:** public ULIDs in URLs and payloads. Integer primary keys stay internal.
- **Money** is sent as decimal strings (`"248.40"`) to avoid float errors. Weights are decimal strings in kg (`"1.080"`).
- **Pagination:** `?limit=&cursor=`. Lists are always bounded.
- **Live updates:** the stall order queue polls every 10–15 s via TanStack Query, and customers poll order status. SSE or WebSockets are a future upgrade.

## 5. Multi-tenancy design

| Concern | Design |
|---|---|
| Tenant unit | `tenants` (business) → `stalls` (branch). MVP has one stall per tenant, enforced in a service rule, not the schema. |
| Ownership columns | Every tenant-owned table has `tenant_id NOT NULL`. Stall-specific tables also carry `stall_id`. |
| Context resolution | Staff tokens carry `user_id` only. Each request loads the user's active memberships. The active tenant is the single membership in the MVP, or a validated `X-Tenant` header later. |
| Automatic scoping | A SQLAlchemy `do_orm_execute` hook applies `with_loader_criteria(TenantScopedMixin, tenant_id == ctx)` to every SELECT, UPDATE and DELETE. A `before_flush` hook sets or validates `tenant_id` on inserts. |
| Fail-closed | Querying a tenant-scoped model with no tenant context raises an error, unless inside `unscoped(reason=...)`. |
| Customer access | Customer endpoints filter by `customer_id = current_user` and go through explicit marketplace read services. They never run inside a tenant context. |
| Super admin | Explicit `unscoped()` blocks, audit-logged with a reason. |
| Other stores | Storage keys `tenants/{tenant_ulid}/...`. Cache keys prefixed `t:{tenant_ulid}:`. |
| Verification | `tests/tenancy/` runs every stall endpoint as tenant A against tenant B's resources and expects 404. A required CI check. |
| Branches (future) | Add `membership_stalls` to limit staff to specific stalls, and lift the one-stall service rule. No table restructuring needed. |

## 6. Key domain designs

### 6.1 Order state machine
```
PLACED ──accept──▶ ACCEPTED ──start──▶ PREPARING ──weigh──▶ [within max] ─▶ BILL_FINALIZED
  │ │                 │                    │                [over max]  ─▶ BILL_PENDING_APPROVAL
  │ └─expire─▶ EXPIRED│                    │                                 │ approve/cap/adjust
  ├─reject─▶ REJECTED │                    │                                 ▼
  └─cancel─▶ CANCELLED◀──cancel(stall)─────┴──────────────────────────── BILL_FINALIZED
                                                          │
                                   ┌──────────────────────┴───────────────────┐
                              READY_FOR_PICKUP                         OUT_FOR_DELIVERY
                                   │ handed over / no-show                    │ delivered / failed
                                   ▼                                          ▼
                              COMPLETED | NO_SHOW                       COMPLETED | NO_SHOW
```
- Transitions are implemented in one `OrderStateMachine` service, with the allowed transitions, required permission and side effects declared as data.
- Optimistic locking uses an `orders.version` column.
- Timeouts (acceptance, approval) are applied by the worker, which scans every 60 s.

### 6.2 Billing engine
- A pure, unit-tested `billing` module: `estimate(lines, policy)`, `approved_max(...)` and `finalize(lines, actual_weights, policy)`.
- Uses Python `Decimal` only, with an explicit rounding mode (ROUND_HALF_UP), following BR-W.
- All inputs come from **order snapshots**, never from the live catalog.

### 6.3 Settings layering
`platform_settings` (defaults and caps) → `stall_policies` (per-stall values, validated against the caps) → snapshot on the order at placement.

### 6.4 Payments abstraction
- `PaymentProvider` interface with `record_manual_payment`, `create_intent` and `handle_webhook`.
- The MVP has only `ManualProvider` (cash, UPI_DIRECT). A future `RazorpayProvider` plugs in without changing order logic.
- The `payments` table already has `provider`, `provider_ref` and `provider_status` columns.

### 6.5 Notifications
- Domain events (e.g. `order.accepted`) write `notifications` rows for in-app display and `outbox_messages` rows for email.
- The worker delivers outbox messages with retries.
- Templates are stored per locale (en, ml). Channels are pluggable (Email now, SMS/WhatsApp/Push later).

### 6.6 Geo and serviceability
- `stalls.location` is a `POINT SRID 4326` with a spatial index. Customer locations come from GPS or a map pin.
- Query: a bounding-box prefilter on the platform maximum radius, then `ST_Distance_Sphere(stall.location, :point) <= LEAST(stall.delivery_radius_m, platform_max)`.
- MySQL SRID 4326 uses **latitude-longitude axis order**. All point construction goes through one helper with tests.
- Road-distance pricing would need a routing engine (self-hosted OSRM or a paid API). That decision is deferred (OQ-D1).

### 6.7 Localization
- UI: react-i18next with `locales/en/*.json` and `locales/ml/*.json`. Language detection order: user preference, then browser, then English.
- Content: `*_translations` tables (`entity_id, locale, field values`), with English fallback. Adding a language is data plus a JSON file.
- Formatting uses `Intl.NumberFormat('en-IN', {style:'currency', currency:'INR'})`, and times use IST.
- Regions: `states` and `districts` tables with an `is_enabled` flag. Kerala is enabled first.

### 6.8 Images
- The client resizes images before upload (max ~1600 px). The server validates type and size (≤ 5 MB) and strips EXIF data.
- Images are stored under the tenant prefix and served through Nginx or a signed or public-read path.

## 7. Repository structure

```
FishConnect/
├── backend/
│   ├── app/
│   │   ├── __init__.py            create_app()
│   │   ├── config.py  extensions.py
│   │   ├── core/                  tenancy, security, permissions, errors, audit,
│   │   │                          pagination, money, geo, i18n, storage, models_base
│   │   └── modules/
│   │       ├── auth/  users/  tenants/  stalls/  catalog/  inventory/
│   │       ├── marketplace/  orders/  billing/  payments/
│   │       ├── employees/  notifications/  reports/  admin/  reference/ (species, states)
│   │       └── <module>/ routes.py · schemas.py · services.py · models.py · (policies.py)
│   ├── migrations/
│   ├── worker.py                  outbox + timeout scheduler
│   ├── tests/  unit/ integration/ tenancy/ factories.py conftest.py
│   ├── wsgi.py  pyproject.toml  Dockerfile
├── frontend/
│   ├── src/
│   │   ├── app/ (App, router, providers, theme)   api/   i18n/ + locales/{en,ml}/
│   │   ├── features/ auth/ marketplace/ compare/ cart/ checkout/ orders/
│   │   │            stall-dashboard/ stall-catalog/ stall-orders/ employees/ admin/
│   │   ├── components/  layouts/ (Customer, Stall, Admin)  routes/  hooks/  utils/
│   ├── tests/e2e/  vite.config.js  Dockerfile
├── infra/  nginx/  docker/  backup/  compose.prod.yml
├── docs/   01-SRS … 05-open-questions, adr/
├── .github/workflows/ci.yml
├── docker-compose.yml   .env.example   .gitignore   CLAUDE.md   README.md
```

## 8. Security design
- **Transport:** HTTPS only, with HSTS. TLS from Let's Encrypt with automatic renewal.
- **Headers:** CSP (strict, self-hosted assets), X-Content-Type-Options, Referrer-Policy, frame-ancestors none.
- **AuthN:**
  - Argon2id hashing, lockout, and per-IP and per-account rate limits.
  - Refresh-token rotation with reuse detection (a reused token revokes the whole token family).
  - Super admins require TOTP.
- **AuthZ:**
  - Every staff endpoint declares `@require_permission(...)`.
  - Tenant scoping is automatic (§5).
  - Object access is checked through scoped queries (a miss returns 404, never 403, so resources can't be enumerated).
- **Input:** Marshmallow validation on every endpoint, ORM-only queries, upload validation, and output encoding in React (no `dangerouslySetInnerHTML`).
- **Secrets:** env vars only. `.env.example` is committed and real `.env` files are git-ignored. Production secrets live only on the server (file mode 600).
- **Database:**
  - The app user has DML rights only. A separate migration user has DDL rights.
  - MySQL isn't exposed publicly; it's bound to the Docker network only.
  - SSH uses keys only, with fail2ban and a host firewall allowing only 22, 80 and 443.
- **Logging:** no passwords, tokens or full personal data in logs. Phone numbers are masked in logs.
- **Dependencies:** Dependabot or pip-audit and npm audit run in CI.

## 9. Backups and recovery
- **Nightly:**
  - `mysqldump --single-transaction` (or MySQL Shell dump), compressed and encrypted with `age` using a public key. The private key is kept offline by the owner.
  - Uploaded to OCI Object Storage, with a second off-site copy.
- **Retention:** 7 daily, 4 weekly, 6 monthly.
- **Later:** binlog shipping for an RPO of 1 h or better.
- **Images:** object storage with versioning, or periodic sync.
- **Monthly restore drill** into a scratch container, with a row-count check. Documented in `infra/backup/RESTORE.md`.

## 10. Quality, testing and workflow
- **Python:** ruff lint and format, type hints on public functions, pytest + factory_boy + pytest-cov against **MySQL 8** (not SQLite).
- **JS:** ESLint + Prettier, Vitest + React Testing Library + MSW, Playwright for E2E (register → order → weigh → finalize → pay).
- **Required tests:**
  - The billing engine is table-driven, covering every BR-W case.
  - The state machine covers every transition, allowed and denied.
  - Each endpoint has tests for success, unauthenticated, forbidden and cross-tenant access.
- **Git:**
  - Branch `main` is protected. Work happens on `feat/*`, `fix/*` and `docs/*` branches, using Conventional Commits.
  - PRs need green CI.
  - No secrets in the repo; a pre-commit secret scan is recommended (gitleaks).
- **Decisions:** an ADR in `docs/adr/` for each significant decision. Initial ADRs: modular monolith, shared-schema tenancy, cookie-based JWT, GROSS billing default, manual payments first, OCI hosting.

## 11. Capacity check (year one)
- 200 orders/day ≈ under 1 order/minute on average, with peaks of perhaps 10–20/min in the morning.
- Polling: about 50 stalls × 1 request every 10 s ≈ 5 req/s, plus customers.
- A single 2–4 OCPU ARM VM with 2–4 Gunicorn workers handles this with a wide margin.
- DB size in year one: well under 1 GB, excluding images.
