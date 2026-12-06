# FishConnect Backend (Flask API)

The REST API for FishConnect, built with Python 3.14, Flask, SQLAlchemy 2, Flask-Migrate and MySQL 8.

Implemented so far:
- **Foundation:** application factory, configuration, database connection, migrations, API versioning, error handling, validation, logging, CORS and health checks.
- **Authentication and authorization:** registration, login, sessions, password reset, RBAC, tenant isolation and employee permissions (section 9).
- **Fish stall management:** stall registration, profile, address and map location, photos, opening hours, pickup and delivery, submission, super-admin review, and the public marketplace listing (section 10).
- **Fish categories and products:** platform categories and a bilingual species master (super admin), and each stall's own products with grades, units, photos, activation and search (section 11).
- **Suppliers and fish purchases:** supplier records and history, multi-line purchases with transport and other expenses, landed cost, and stock batches created in one transaction when a purchase is completed (section 12).
- **Fish inventory:** stock board, batches (lots), the append-only stock ledger, manual adjustments, wastage and damage, online-order reservations, low-stock alerts and daily stock summaries, safe under concurrent use (section 13).

Business modules (catalog, stock, orders, ...) are added in later phases.

Requirements and design are in [`../docs`](../docs) (`SRS.md`, `DATABASE_DESIGN.md`, `03-architecture.md`).

---

## 1. Prerequisites

| Tool | Version | Check |
|---|---|---|
| Python | 3.14 | `py -3.14 --version` (Windows) / `python3.14 --version` |
| Docker Desktop | recent, running | `docker info` |
| Git | any recent | `git --version` |

MySQL runs in Docker, so you don't need a local MySQL installation.

## 2. First-time setup

All commands run from the repository root unless noted. The commands below are for Windows PowerShell; Linux and macOS equivalents are in comments.

```powershell
# 1. Environment files (never commit the real .env files)
Copy-Item .env.example .env                  # docker compose: MySQL root/app passwords
Copy-Item backend\.env.example backend\.env  # Flask: DATABASE_URL, SECRET_KEY, ...
#    Edit both files: choose strong passwords and use the SAME app password in
#    MYSQL_PASSWORD (.env) and in DATABASE_URL / TEST_DATABASE_URL (backend/.env).
#    URL-encode special characters in the password, or use letters and digits only.

# 2. Start MySQL 8.4 (creates the `fishconnect` and `fishconnect_test` databases on first start)
docker compose up -d mysql
docker compose ps        # wait until STATUS shows "healthy"

# 3. Python virtual environment and dependencies
cd backend
py -3.14 -m venv .venv                        # Linux/macOS: python3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1                  # Linux/macOS: source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt

# 4. Create the tables in the development database
flask db upgrade
```

If you change MySQL passwords after the first start, the existing data volume keeps the old ones. Reset it with `docker compose down -v`, which **deletes local data**, then run `docker compose up -d mysql` again.

## 3. Run the API

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
flask run --debug            # http://127.0.0.1:5000  (FLASK_APP comes from .flaskenv)
```

Try it:

```powershell
curl http://127.0.0.1:5000/api/v1/health/live     # {"status":"ok"}
curl http://127.0.0.1:5000/api/v1/health/ready    # {"status":"ok","checks":{"database":{...}}}
curl http://127.0.0.1:5000/api/v1/meta
```

Production runs under Gunicorn on Linux: `gunicorn --workers 3 --bind 0.0.0.0:8000 "wsgi:app"`, with `APP_ENV=production` and the variables from section 6 set in the environment.

## 4. Tests and code quality

```powershell
cd backend
pytest                          # all tests
pytest -m "not db"              # unit tests only (no database needed)
pytest --cov                    # with coverage report
ruff check .                    # lint
ruff format .                   # format
```

- Tests marked `db` use `TEST_DATABASE_URL` (a separate `fishconnect_test` database). If it isn't set, they're **skipped** with a message, never run against the development database.
- Unit tests use an unreachable database URL on purpose, to prove the API degrades safely.

## 5. Database migrations (Flask-Migrate / Alembic)

The first revision creates the identity, session, tenancy, permission, outbox and audit tables. It also seeds the locales, the system roles and the permission catalog, and makes `audit_logs` append-only with triggers. Deliberate deviations from `docs/DATABASE_DESIGN.md` are listed in the revision's docstring.

```powershell
flask db upgrade                        # create/upgrade the development database
```

The audit triggers need `log_bin_trust_function_creators=1` on MySQL. `docker-compose.yml` sets it for local development. On the production server, set it in the MySQL config, or run migrations as an administrative user.

Other commands:

```powershell
flask db migrate -m "describe change"   # autogenerate a revision from models
flask db upgrade                        # apply to DATABASE_URL
flask db downgrade                      # roll back one revision
flask db current                        # show the applied revision
```

Rules:
- Always review generated migrations.
- Never edit a migration once it is merged.
- Constraint names follow the naming convention in `app/extensions.py`.

## 6. Configuration reference

The app picks its environment from `APP_ENV`: `development` (the default), `testing` or `production`. In development, values are loaded from `backend/.env`. In production they come from the real environment.

| Variable | Required | Description |
|---|---|---|
| `APP_ENV` | – | `development` / `testing` / `production` |
| `SECRET_KEY` | **production** (≥ 32 chars) | Signing key. Development generates a temporary one if empty. |
| `DATABASE_URL` | development, production | `mysql+pymysql://user:pass@host:3306/db?charset=utf8mb4` |
| `TEST_DATABASE_URL` | for `db` tests | Separate test database |
| `CORS_ORIGINS` | – | Comma-separated explicit origins. `*` is rejected. Production requires `https://`. Leave empty when the SPA is served from the same origin. |
| `LOG_LEVEL` / `LOG_FORMAT` | – | `INFO` / `json` by default. Development uses `DEBUG` / `text`. |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_RECYCLE_S`, `DB_POOL_TIMEOUT_S`, `DB_CONNECT_TIMEOUT_S` | – | Connection pool tuning |
| `APP_VERSION` | – | Reported by `/api/v1/meta` |
| `FRONTEND_BASE_URL` | production (`https://`) | Base of password-reset and email-verification links |
| `ACCESS_TOKEN_TTL_S`, `REFRESH_TOKEN_TTL_S`, `ADMIN_SESSION_TTL_S` | – | 15 min / 30 days / 8 h by default |
| `TOTP_ENCRYPTION_KEY` | recommended in production | Fernet key for super-admin TOTP secrets. If empty, a key is derived from `SECRET_KEY`. |
| `TRUSTED_PROXY_COUNT` | production: `1` behind Nginx | Number of trusted proxies whose `X-Forwarded-*` headers give the real client IP (used for rate limits and audit) |
| `UPLOAD_DIR` | production | Image storage folder (default `backend/var/uploads`, git-ignored) |
| `RATELIMIT_STORAGE_URI` | – | `memory://` by default. It counts per process, so use Redis when running several Gunicorn workers. |

Every database session uses `READ COMMITTED` isolation, the UTC time zone and `utf8mb4`, as specified in `docs/DATABASE_DESIGN.md` §6.4 and §11.

## 7. Project structure

```
backend/
├── app/
│   ├── __init__.py            create_app(): config → logging → extensions → hooks → errors → API
│   ├── config.py              Development / Testing / Production config from environment variables
│   ├── extensions.py          db (SQLAlchemy + naming convention), migrate, cors
│   ├── api/__init__.py        /api/v1 version blueprint; nests module blueprints
│   ├── models.py              imports every model (for Alembic)
│   ├── models_common.py       shared MySQL column helpers
│   ├── core/
│   │   ├── errors.py          APIError hierarchy + central JSON error handlers
│   │   ├── validation.py      BaseSchema, @validate_json, @validate_query (marshmallow)
│   │   ├── logging.py         JSON / text structured logging with request_id
│   │   ├── request_context.py request ID, access log, security headers
│   │   ├── security.py        Argon2id, password policy, opaque tokens, key derivation
│   │   ├── totp.py            RFC 6238 TOTP + encrypted secrets (super admins)
│   │   ├── rate_limit.py      Flask-Limiter instance
│   │   ├── ids.py, time.py    ULID public IDs, naive-UTC timestamps
│   └── modules/
│       ├── __init__.py        V1_BLUEPRINTS registry (add business modules here)
│       ├── health/            /api/v1/health/live, /api/v1/health/ready
│       ├── meta/              /api/v1/meta
│       ├── auth/              /api/v1/auth: models, tokens/cookies, access middleware, CLI
│       ├── tenancy/           /api/v1/stall: tenant context, permissions, employees
│       ├── admin/             /api/v1/admin: super-admin users and stall review
│       ├── stalls/            /api/v1/stall (staff) and /api/v1/stalls (public)
│       ├── images/            image validation, storage, /api/v1/media
│       ├── catalog/           /api/v1/admin/catalog, /api/v1/stall/products, /api/v1/catalog
│       ├── purchasing/        /api/v1/stall/suppliers, /api/v1/stall/purchases
│       ├── inventory/         /api/v1/stall/stock: batches, levels, ledger, adjustments, wastage, reservations
│       ├── customers/         /api/v1/stall/customers, /api/v1/stall/credit: customers and credit
│       ├── sales/             /api/v1/stall/sales: walk-in sales, payments, receipts, daily summary
│       └── platform/          audit log + notification outbox
├── migrations/                Alembic environment + revisions
├── tests/
│   ├── unit/                  no database needed
│   ├── integration/           real MySQL (marker: db)
│   ├── support.py             test-only routes for error/validation tests
│   └── conftest.py
├── wsgi.py                    entry point (Flask CLI, Gunicorn)
├── requirements.txt           pinned runtime dependencies
├── requirements-dev.txt       pinned dev/test dependencies
├── pyproject.toml             pytest, coverage, ruff configuration
├── .env.example  .flaskenv  .gitignore
```

## 8. API conventions

- Every endpoint lives under `/api/v1`.
- Errors always use one JSON shape:
  ```json
  {"error": {"code": "VALIDATION_FAILED", "message": "One or more fields are invalid.",
             "details": {"fields": {"weight_g": ["Not a valid integer."]}}, "request_id": "9f2c..."}}
  ```
- Unknown fields in a request body are rejected. Weights are integer grams. Money is sent as decimal strings.
- Each response includes an `X-Request-ID` header. Send your own (8–64 safe characters) to correlate logs.
- Internal errors never expose exception text. Look them up by request ID in the logs.

## 9. Authentication and authorization

### Who can log in, and how

| User | Created by | Logs in with | Second factor |
|---|---|---|---|
| Customer | `POST /auth/register/customer` | phone or email + password | – |
| Stall owner | `POST /auth/register/owner` (creates a DRAFT stall), or a customer calls `POST /auth/become-owner` | phone or email + password | – |
| Employee | the owner, via `POST /stall/employees` | username + temporary password, which must be changed first | – |
| Super admin | `flask auth create-superadmin --email ... --name ...` only (never the API) | email + password | TOTP (mandatory) |

### Endpoints (`/api/v1`)

| Endpoint | Access |
|---|---|
| `POST /auth/register/customer`, `/auth/register/owner` | public, 10/hour per IP |
| `POST /auth/login` (`identifier`, `password`, `totp_code` for admins) | public, 10/min and 50/hour per IP |
| `POST /auth/refresh`, `/auth/logout` | refresh cookie + CSRF |
| `POST /auth/logout-all`, `GET /auth/me`, `POST /auth/password/change` | logged in |
| `POST /auth/password/forgot`, `/auth/password/reset` | public (email link, 30 min, single use) |
| `POST /auth/email/verify`, `/auth/email/resend` | public / logged in |
| `GET /stall/context` | any member of the stall |
| `GET /stall/permissions`, `GET`/`POST /stall/employees`, `PUT /stall/employees/{id}/permissions`, `POST .../deactivate`, `.../activate`, `.../reset-password` | `employees.manage` (owner only) |
| `GET /admin/users?q=`, `POST /admin/users/{id}/suspend`, `.../reactivate` | super admin |

### Sessions and tokens

- **Access token:** a JWT (HS256, 15 minutes) in the httpOnly cookie `fc_access` (path `/api`). It holds only the user ID and session ID, never roles or stalls.
- **Refresh token:** an opaque 256-bit value in the httpOnly cookie `fc_refresh` (path `/api/v1/auth`). The database stores only its SHA-256 hash.
  - It rotates on every refresh.
  - Reusing an old one revokes the whole session, after a 10-second grace for parallel tabs. The response is `409 REFRESH_IN_PROGRESS` inside the grace window.
  - A session never outlives its absolute expiry: 30 days, or 8 hours for super admins.
- **CSRF protection:** the SPA reads the cookie `fc_csrf` (also returned as `csrf_token`) and sends it back in `X-CSRF-Token` on every POST, PUT, PATCH or DELETE. The token is an HMAC bound to the session, so a planted cookie doesn't work.
- **Account and access changes take effect on the next request.** Every request re-loads the user, the session and the memberships from the database. This covers suspension, employee deactivation, logout, password change or reset, and permission edits.
- **Cookie flags:** all cookies are `SameSite=Lax`. They are `Secure` in production.

**Frontend flow:**
1. Call `POST /auth/login`.
2. Send the `X-CSRF-Token` header on unsafe requests.
3. On `401 TOKEN_EXPIRED`, call `POST /auth/refresh` once, then retry the request.
4. On any other 401, go to the login page.

### Passwords and lockout

- **Hashing:** Argon2id (t=3, m=64 MiB, p=1). A hash is upgraded automatically at login when these parameters change.
- **Policy:** 8–128 characters, not a common password, and not your phone, email or username. Super admins need at least 12 characters.
- **Lockout:** 5 failed attempts lock the account for 15 minutes (`423 ACCOUNT_LOCKED`). Per-IP rate limits apply on top.
- **No account enumeration:**
  - Unknown users get the same `401 INVALID_CREDENTIALS` as a wrong password, after the same hashing time.
  - "Forgot password" always answers `202`.
  - Account status is only revealed after a correct password.
- **Who can reset passwords:**
  - Self-service reset is by email. Phone OTP comes later.
  - The owner resets employee passwords.
  - Reset links put the token in the URL fragment (`#token=`), so it never reaches server logs.

### Authorization model (never trust the client)

- **Platform role** (`CUSTOMER`, `SUPER_ADMIN`, `NONE` for staff-only accounts) is read from the database. Decorators: `@login_required`, `@customer_required`, `@super_admin_required`.
- **Tenant access** (`@tenant_member_required`, `@require_tenant_permission("orders.view")`) is resolved only from the caller's own active memberships.
  - `X-Tenant-ID` only *selects* between the caller's own stalls. Any other value returns `403 NO_TENANT_ACCESS`.
  - Owners hold every tenant permission. Employees hold only the permissions granted to them.
  - Owner-only permissions (`employees.manage`, `subscription.manage`, `credit.manage`) can't be granted.
- **Super admins** have no tenant access through stall APIs. Tenant users can never reach `/admin`.
- **Stall status:**
  - A `SUSPENDED` stall is read-only (`403 TENANT_SUSPENDED` on writes).
  - `CLOSED` and `REJECTED` stalls are blocked.
- **Defense in depth:** request schemas reject unknown fields such as `platform_role` or `tenant_id`. Records of another stall return `404`. In the database, a composite foreign key prevents permission grants from pointing at another tenant's membership.

Auth, permission, employee and admin actions are written to `audit_logs` in the same transaction. That table is append-only. Emails (verification, reset) go to `outbox_messages`, and the sender worker arrives with notifications (M17). In development, read the links from that table.

### Tests

```powershell
pytest tests/integration -m db     # auth, RBAC and tenant-isolation tests against MySQL
```

The `db` fixtures reset **only** a database whose name ends in `_test`. They run the real migrations (upgrade → downgrade → upgrade) once per session.

## 10. Fish stall management

### Lifecycle

```
Owner: register (/auth/register/owner) → create stall (DRAFT) → photos, hours, fulfilment → submit
Admin: PENDING_APPROVAL → approve (ACTIVE) | request changes (CHANGES_REQUESTED) | reject (REJECTED, resubmit after 7 days)
Live:  ACTIVE ⇄ SUSPENDED (admin)     stall ACTIVE ⇄ INACTIVE (owner takes it offline)
```

Customers see a stall only when **the business is ACTIVE and the stall is ACTIVE**. Draft, pending, rejected, suspended and owner-paused stalls are hidden from search. Their detail pages and images return 404.

### Endpoints (`/api/v1`)

| Endpoint | Access |
|---|---|
| `GET /stall/profile` (profile, status, checklist, last decision) | any staff member |
| `POST /stall/profile` (register the stall) | owner |
| `PATCH /stall/profile`, `PUT /stall/hours`, `POST /stall/photos` (multipart `file`, `kind=cover\|gallery`), `DELETE /stall/photos/{id}` | `stall.profile.manage` |
| `PUT /stall/fulfilment` (pickup, delivery, radius, minimum orders, fee bands), `POST /stall/status` (`ACTIVE`/`INACTIVE`) | `stall.settings.manage` |
| `POST /stall/submit` | owner |
| `GET /admin/tenants?status=PENDING_APPROVAL`, `GET /admin/tenants/{id}` | super admin |
| `POST /admin/tenants/{id}/approve`, `/request-changes`, `/reject`, `/suspend`, `/reactivate` | super admin |
| `GET /stalls?district=&q=&latitude=&longitude=&radius_km=&limit=&offset=`, `GET /stalls/{slug}`, `GET /districts` | public |
| `GET /media/{id}` | public for visible stalls, otherwise only the stall's own staff |

### Rules enforced

**Region (Kerala only in R1):**
- PIN codes must start with 67, 68 or 69, and the map pin must be inside Kerala's bounding box. Otherwise the API returns `LOCATION_OUT_OF_REGION`.
- Locations are stored as `POINT SRID 4326` with a spatial index.

**Submission:**
- These must be done first: email verified, stall profile, FSSAI number, cover photo, opening hours, pickup or delivery, and at least one active product. Otherwise the API returns `SUBMISSION_INCOMPLETE` with the missing items.
- Submitting again while pending is idempotent.
- The admin's approval re-checks the list.

**Verified fields:**
- Legal name, address, district, PIN code, map location and FSSAI number are locked while the stall is under review or live (`REVERIFICATION_REQUIRED`).
- They can be edited in DRAFT, CHANGES_REQUESTED and REJECTED.

**Hours:**
- Up to 4 sessions per day.
- Closing time must be after opening time, so overnight sessions aren't allowed.
- Sessions can't overlap (`HOURS_OVERLAP`).
- "Open now" is computed in IST.

**Delivery:**
- The radius is 500 m up to the platform cap of 10 km (`VALUE_EXCEEDS_PLATFORM_LIMIT`).
- Fee bands must start at 0, have no gaps or overlaps, and cover the radius (`FEE_BANDS_INVALID`).
- An active stall must keep pickup or delivery enabled (`NO_FULFILMENT_MODE`).

**Photos:**
- One cover and up to 6 gallery images.
- JPEG, PNG or WebP, at most 5 MB.
- Every upload is decoded, size-checked against decompression bombs, resized to 1600 px and re-encoded as WebP, which removes EXIF and GPS data.

**Every decision** is stored in `tenant_status_history` with the reviewer, reason code and note. It is also audit-logged, and the owner is emailed through the outbox.

### Tenant isolation

- **API:** every `/stall/*` query is scoped to the tenant resolved on the server from the caller's membership. URLs carry no stall or tenant IDs. Another tenant's photo IDs return 404, and `X-Tenant-ID` for a foreign stall returns 403.
- **Database:** `stall_hours`, `delivery_fee_bands` and `stall_photos` reference `stalls(tenant_id, id)`. `stalls.cover_media_id` and `stall_photos.media_id` reference `media(tenant_id, id)`. Rows that mix tenants are rejected by MySQL itself.
- **Tests:** `tests/integration/test_stall_isolation.py`.

### Not yet included

These arrive with later modules:
- Closure dates and the manual open/closed override (ordering).
- Billing and stock policies (orders).
- UPI settings (payments).
- In-app notifications.
- A re-verification workflow for changing verified fields on a live stall. For now these changes go through support.

## 11. Fish categories and products

### Who manages what

- **Super admin** manages the platform master data (BR-M04-8): **categories** (e.g. Sea fish / കടൽ മീൻ) and the **species master** (e.g. Ayala / അയല, with aliases such as "Indian mackerel"). Nothing is seeded in code. The catalogue is entered through the admin API.
- **Stall staff** manage their stall's **products**. A product is a species plus size grade plus form, with its own unit, quantities, names, description and photos. Viewing needs any membership; changes need `catalog.manage` (owners always have it, employees only when granted).
- Products can be set up before the stall is approved (BR-M01-4). Submission needs at least one active product.

### Endpoints (`/api/v1`)

| Endpoint | Access |
|---|---|
| `GET /admin/catalog/categories`, `POST /admin/catalog/categories`, `PATCH /admin/catalog/categories/{code}`, `POST .../{code}/deactivate`, `POST .../{code}/activate` | super admin |
| `GET /admin/catalog/species?q=&category=&include_inactive=`, `POST /admin/catalog/species`, `GET` / `PATCH /admin/catalog/species/{id}`, `POST .../{id}/deactivate`, `POST .../{id}/activate`, `PUT .../{id}/image` (multipart `file`) | super admin |
| `GET /catalog/categories`, `GET /catalog/species?q=&category=&limit=&offset=` (active entries only) | public |
| `GET /stall/products?q=&category=&species=&status=active\|inactive\|all&show_online=&sell_walkin=&sale_unit=&form=&size_grade=&limit=&offset=`, `GET /stall/products/{id}` | any staff member |
| `POST /stall/products`, `PATCH /stall/products/{id}`, `POST .../{id}/deactivate`, `POST .../{id}/activate`, `POST .../{id}/photos` (multipart `file`), `DELETE .../{id}/photos/{photo_id}` | `catalog.manage` |

### Rules enforced

**Names (M05):**
- Species and category names are required in English and Malayalam. English fields must use Latin letters. Malayalam master names must use Malayalam script only.
- Text is stored in Unicode NFC, with old-style chillu letters converted to the atomic ones.
- A product's display name defaults to species name plus grade, e.g. "Ayala — Medium" / "അയല — ഇടത്തരം". Stalls can override it per language; Malayalam overrides must contain Malayalam (brand words in Latin are allowed).

**Search:**
- Species names and aliases are normalised (case, Latin accents, joiners, punctuation) and matched by word prefix in both scripts. "ayala", "അയല" and "mackerel" find the same species; "chaala" finds Mathi.
- Product search also matches the stall's own name overrides.

**Products (M04):**
- Every product links to an active species in an active category (`SPECIES_NOT_FOUND`, `SPECIES_INACTIVE`, `CATEGORY_INACTIVE`). The species can't be changed later.
- (stall, species, grade, form) is unique (`PRODUCT_DUPLICATE`, with the existing product's ID). Grades are SMALL, MEDIUM, LARGE, JUMBO or a free label of up to 30 characters such as "30-40/kg". Forms in R1: FRESH and DRIED.
- Units: `KG` and `PIECE_WEIGHED` are stocked in grams, with quantities sent in kg (up to 3 decimals). `PIECE_FIXED` and `PACK` are stocked in whole pieces. The sale unit defaults to the species default. Quantity defaults: 0.250/0.250 kg or 1/1 piece.
- The minimum must be a multiple of the step (`STEP_MISMATCH`, with a suggestion), and the maximum per order at least the minimum (cap 500 kg or 1000 pieces). `PIECE_WEIGHED` needs an approximate piece weight (0.010–20 kg); `PACK` needs a net weight (0.010–50 kg).
- Changing a product to a different stock unit resets the quantities to that unit's defaults unless new ones are sent.
- `NET` billing is rejected (`NET_REQUIRES_PREPARATION`) until preparation options exist.
- Once a product has been sold (`is_locked`, set by sales and orders later), its sale unit and billing basis can't change (`PRODUCT_LOCKED_FIELD`).
- Products are never deleted (BR-M04-4): they are deactivated. Deactivating a species or category hides it from search and blocks new products, but leaves existing products alone.
- Up to 4 photos per product, processed like stall photos. Product photos are private to the stall's staff until products go online. The species photo is shown when a product has none.

### Tenant isolation

- **API:** every `/stall/products` query is scoped to the server-resolved tenant and its stall. Another stall's product returns 404, `X-Tenant-ID` for a foreign stall returns 403, and `tenant_id` / `stall_id` in a request body are rejected.
- **Database:** `products` references `stalls(tenant_id, id)`. `product_photos` references `stalls(tenant_id, id)`, `products(stall_id, id)` and `media(tenant_id, id)`. CHECK constraints enforce the unit rules.
- **Tests:** `tests/integration/test_product_isolation.py`.

### Not yet included

- Daily prices and the price board (M09), stock (M08), and preparation options with yields (M10). Products appear on the marketplace only once those exist.
- Species requests from stalls (M04-F3), "featured today" (M04-F8), and the WRONG_SCRIPT override for brand names in master data.

## 12. Suppliers and purchases

### Purchase lifecycle

```
DRAFT ─complete→ COMPLETED ─void (only if no stock was used)→ VOID
  └─cancel→ CANCELLED
```

- A **draft** can be edited freely (`PUT` replaces it) and never affects stock.
- **Completing** a purchase runs in **one database transaction**. For every line it creates a stock batch (lot) with the arrival time and landed cost, writes an `ARRIVAL` movement and updates `stock_levels`, then marks the purchase COMPLETED. If anything fails, everything is rolled back: the purchase stays a draft and stock is unchanged.
- `POST /stall/purchases` with `"complete": true` creates and completes in the same transaction. If it fails, nothing is saved at all.
- Every create carries a `client_txn_id` (UUID). Retrying with the same ID returns the first purchase instead of creating a second one. Completing twice adds stock once.
- A completed purchase can't be edited. If none of its stock has been used it can be **voided** with a reason: `PURCHASE_VOID` movements reverse the stock, again in one transaction. Otherwise the API returns `PURCHASE_LOCKED` (BR-M07-3).

### Endpoints (`/api/v1`)

Stock endpoints are in section 13.

| Endpoint | Access |
|---|---|
| `GET /stall/suppliers?q=&supplier_type=&status=`, `GET /stall/suppliers/{id}`, `GET /stall/suppliers/{id}/history` (purchases, totals, quantities per product) | `suppliers.manage` or `purchases.manage` |
| `POST /stall/suppliers`, `PATCH /stall/suppliers/{id}`, `POST .../{id}/deactivate`, `POST .../{id}/activate` | `suppliers.manage` |
| `GET /stall/purchases?status=&supplier=&product=&date_from=&date_to=`, `GET /stall/purchases/{id}`, `POST /stall/purchases`, `PUT /stall/purchases/{id}` (draft), `POST .../{id}/complete`, `POST .../{id}/cancel` (draft), `POST .../{id}/void` (`reason`) | `purchases.manage` |

### Rules enforced

**Suppliers:** name and type are required. A phone number can be used by only one supplier per business (`SUPPLIER_DUPLICATE`). Suppliers are private to the business (BR-M07-5). Deactivated suppliers can't be used for new purchases (`SUPPLIER_INACTIVE`).

**Purchase lines:**
- 1–50 lines, each for a product of the caller's stall. Several lines of the same product are allowed.
- `quantity` is an integer in the product's stock unit: **grams** for weighed products, whole pieces for counted ones. The cap is 2,000 kg (2,000,000 g) per line.
- Price: `rate` (per kg or per piece), `amount`, or both. The missing one is derived. If both are sent they must agree within ₹1 (`AMOUNT_MISMATCH`).
- A supplier record or a typed supplier name is required. The source type (harbour, auction, wholesaler, own boat, farm, other) is required.
- Inactive products can be received but aren't reactivated; the response carries a `PRODUCT_INACTIVE` warning (BR-M06-5).

**Charges and cost:**
- Transport, ice, commission, loading and other expenses (other needs a description).
- Charges are spread over the lines to the paisa, by weight when every line is weighed and otherwise by value (`allocation_basis` can be set).
- Landed unit cost = (line amount + allocated charges) ÷ quantity, per kg or per piece (BR-M07-2). It becomes the batch cost.
- Totals (items, charges, total) are always computed by the server. Client totals are rejected.

**Dates:** the purchase date is today or up to 30 days back (IST, `DATE_OUT_OF_RANGE`). The arrival time can't be in the future and must fall on the purchase date (`ARRIVAL_TIME_INVALID`).

**Stock integrity:**
- On-hand changes only through movements (BR-M08-1). `stock_movements` is append-only: MySQL triggers reject UPDATE and DELETE.
- Each posting has a unique key per stall, so the same line can't be received twice.
- CHECK constraints keep on-hand ≥ 0 and 0 ≤ batch remaining ≤ received.
- A product's sale unit can't switch between grams and pieces once it has stock (`PRODUCT_LOCKED_FIELD`).

### Tenant isolation

- **API:** suppliers, purchases and stock are scoped to the server-resolved tenant and stall. Another stall's purchase, supplier or product returns 404, and `X-Tenant-ID` for a foreign stall returns 403.
- **Database:** purchases, lines, charges, batches, stock levels and movements all reference `stalls(tenant_id, id)`. Lines, batches and movements reference `products(stall_id, id)`. Purchases reference `suppliers(tenant_id, id)`.
- **Tests:** `tests/integration/test_purchase_integrity.py` (failure injection, ledger rules and isolation).

### Not yet included

- Supplier payments, balances and statements (M07-F5/F6), returns to suppliers (M07-F7).
- Editing a completed purchase line before its stock is used. Today: void and re-enter.

## 13. Fish inventory

All quantities are **integers in the product's stock unit**: grams for weighed products (`1500` = 1.500 kg) and whole pieces for counted ones. Every response also carries a `*_display` string (`"1.500"`, `"12"`).

### How stock is kept

- **Batches (lots):** every arrival or stock-in creates a batch with its arrival time and unit cost. Stock goes out **FIFO** (oldest batch first), so freshness and cost stay right (M08-F11).
- **Stock levels:** one row per product with on-hand, reserved, the online buffer and the "sold out online" switch. Online available = on-hand − reserved − buffer, never below 0 (CR-17, AC-M08-1).
- **Ledger:** every change is a `stock_movements` row: `ARRIVAL`, `SALE_WALKIN`, `SALE_ONLINE`, `WASTAGE`, `DAMAGE`, `ADJUSTMENT_PLUS/MINUS`, `PURCHASE_VOID`, `VOID_REVERSAL`, `RETURN_TO_STOCK`. Rows are never updated or deleted (MySQL triggers). Corrections are new rows; a reversal points to its original, and each movement can be reversed once.
- **Reservations:** an online order line holds stock when placed, releases it on reject / cancel / expiry, and on finalization releases the hold and sells the actual weighed quantity (CR-16, AC-M08-3). The orders module will call `app.modules.inventory.reservations`; staff can list holds today.

### Endpoints (`/api/v1/stall/stock`)

| Endpoint | Access |
|---|---|
| `GET ?status=IN_STOCK\|LOW_STOCK\|OUT_OF_STOCK\|OVER_RESERVED&in_stock=` stock board; `GET /{product_id}` one product with open batches and latest movements | `stock.view` |
| `GET /alerts` over-reserved, out-of-stock and low-stock products (active ones) | `stock.view` |
| `GET /movements?product=&batch=&movement_type=&date_from=&date_to=` the ledger, newest first, with the source document (purchase, adjustment, wastage) and who posted it | `stock.view` |
| `GET /batches?product=&status=open\|depleted\|void\|all`, `GET /batches/{id}` (with its movements) | `stock.view` |
| `GET /daily-summary?date=&product=` opening → purchased, sold (walk-in / online), returned, wastage, damaged, adjusted in / out → closing, per product, with totals per unit | `stock.view` |
| `GET /reservations?product=&status=` | `stock.view` |
| `POST /adjustments` (`direction` IN/OUT, `quantity`, `reason_code`, `note`, `unit_cost` for IN), `GET /adjustments`, `GET /adjustments/{id}` | post: `stock.adjust`; read: `stock.view` or `stock.adjust` |
| `POST /wastage` (`loss_type` WASTAGE/DAMAGE, `quantity`, `reason_code`, `note`), `GET /wastage?loss_type=`, `GET /wastage/{id}` | post: `wastage.record`; read: `stock.view` or `wastage.record` |
| `PATCH /{product_id}/settings` (`online_buffer_qty`, `is_sold_out_online`) | `stock.adjust` |

The low-stock threshold is a product field (`PATCH /stall/products/{id}`, `low_stock_threshold_qty`). A product is low when online available < max(minimum order × 3, threshold) (BR-M08-5).

### Rules enforced

- **Never negative.** Stock out (adjustment, wastage, sale, finalization) is refused with `INSUFFICIENT_STOCK` (422, with the available quantity) rather than taking on-hand below zero. CHECK constraints in MySQL back this up for on-hand, reserved and every batch.
- **Reasons.** Adjustments in: found stock, count correction, data-entry error, customer return, other. Out: count correction, data-entry error, other. Spoiled or damaged fish is recorded as wastage, not as an adjustment. Wastage reasons: spoiled, unsold discarded, returned unfit, customer return unfit, cut not collected, theft/missing, other. Damage reasons: damaged in transit, in storage, in handling, other. `OTHER` needs a note.
- **Value.** Each adjustment and wastage entry stores the cost of the stock moved, from the batches it came from (`null` if a batch cost is unknown).
- **Atomic.** Each request is one transaction: the document, batches, movements, stock level and audit entry are saved together or not at all.
- **No duplicates.** `client_txn_id` (UUID) is unique per stall. A repeat returns the first result with 200 and posts nothing; reusing it for a different request returns `IDEMPOTENCY_KEY_REUSED`. Every movement also has a unique posting key.
- **Concurrency.** Every stock decision first locks the product's `stock_levels` row, then its batches or reservations; multi-product orders lock in ascending product id. Simultaneous requests therefore queue rather than oversell or deadlock: two orders for the last kilo → exactly one succeeds (AC-M08-4). A MySQL deadlock or lock timeout retries the whole transaction up to 3 times, then returns `STOCK_CONFLICT` (409).
- **Walk-in vs online.** A walk-in sale can take reserved stock (the fish is on the counter, CR-19) but never more than on-hand. The product then shows `OVER_RESERVED` and the order's finalization is refused until stock is corrected.
- **Sold out online** sets online availability to 0 without touching walk-in stock; the next purchase arrival clears it (BR-M08-4).

### Tenant isolation

Everything is scoped to the server-resolved tenant and stall; another stall's product, batch, adjustment or wastage entry returns 404. In MySQL, `stock_reservations`, `stock_adjustments` and `wastage_entries` reference `stalls(tenant_id, id)` and `products(stall_id, id)`.

### Tests

- `tests/unit/test_inventory_units.py`: validation, costing, status rules, deadlock retry.
- `tests/integration/test_inventory.py`: the API, permissions and isolation.
- `tests/integration/test_inventory_ledger.py`: reservations, restoration, database constraints, rollback on failure.
- `tests/integration/test_inventory_concurrency.py`: simultaneous reservations, wastage, duplicate submissions, finalize vs cancel, walk-in vs online, and first stock of a new product.

### Not yet included

- Day close with physical count and variance posting (M08-F7, BR-M08-3), carry-forward highlighting (M08-F10), the "add missing stock" flow for walk-in sales (design D2).
- Owner approval and notification for large adjustments (BR-M08-2).
- Walk-in sales and online orders themselves (M11, M12). The ledger functions they will call (`ledger.issue`, `ledger.restore`, `reservations.*`) are in place and tested.
- A scheduled job for `reservations.expire_due` (the function exists).

## 14. Daily prices and cleaning options

Prices are rupees with at most 2 decimals. Quantities are integers: grams in the product's billing basis, or whole pieces.

### Daily prices (`/api/v1/stall/prices`)

- **One price per product.** Each grade is its own product (`Ayala MEDIUM`, `Ayala LARGE`), so each grade has its own price. The price is per kg for weighed products (per kg of cleaned weight when the billing basis is NET), per piece or per pack otherwise. Every response says which, as `price_unit`: `PER_KG`, `PER_KG_NET`, `PER_PIECE` or `PER_PACK`.
- **History.** Every change adds a `product_prices` row with the old and new price, the reason, who set it and when. MySQL triggers refuse UPDATE and DELETE on that table, and `products.current_price_id` points to the latest row. Setting the same price again adds nothing.
- **Validation (backend).**
  - A price must be above 0 and at most `PRICE_MAX` (₹10,000 by default); otherwise `PRICE_INVALID`.
  - More than 2 decimals is refused with `VALIDATION_FAILED`.
  - A change of more than `PRICE_CHANGE_CONFIRM_PCT` (50%) up or down returns `PRICE_CHANGE_CONFIRM_REQUIRED` (409, with old, new and %). Resend it with `confirm_large_change: true` and a `reason`.
  - A batch is all-or-nothing.
- **Publishing.** A price is published for today when today's confirmation exists, has not been withdrawn, and names the current price.
  - `POST` with `publish: true` (the default) sets and publishes.
  - `POST /publish` takes `products: [...]`, or `all_unchanged: true` for "confirm all unchanged".
  - `POST /unpublish` takes it off line.
  - Changing a price with `publish: false` takes the product off line until it is confirmed.
  - Customers only see products published today. Walk-in staff can still sell at the current price, with the warning `PRICE_NOT_CONFIRMED_TODAY`.
- **Order prices.**
  - A change takes effect immediately for new estimates.
  - Every estimate line returns a `snapshot`: the price row's id and every price and preparation term. The orders and walk-in modules will store it on the line, so existing orders keep their price; `prices.price_at()` finds the price at any moment.
  - A checkout that sends `seen_unit_price` or `seen_charge_amount` gets `PRICE_CHANGED_DURING_CHECKOUT` (409, old → new) until the customer resends it with `acknowledge_price_change: true`.

| Endpoint | Access |
|---|---|
| `GET` the price board: each product with yesterday's price, current price, status (`PUBLISHED`/`UNPUBLISHED`/`NO_PRICE`), on-hand, plus counts | `prices.update` or `catalog.manage` |
| `POST` `{items: [{product, unit_price, reason, confirm_large_change}], publish}` | `prices.update` |
| `POST /publish`, `POST /unpublish` | `prices.update` |
| `GET /history?product=&date_from=&date_to=&limit=&offset=` | `prices.update` or `catalog.manage` |
| `POST /estimate`, the counter estimate (channel WALKIN) | `prices.update` or `walkin.sell` |

Public: `GET /api/v1/stalls/{slug}/prices` (published products with their online options) and `POST /api/v1/stalls/{slug}/estimate` (channel ONLINE). Both only work for live stalls.

### Cleaning and cutting options

- **Styles.** Whole fish, Cleaned, Descaled, Head removed, Curry cut, Fry cut and so on are master data. The super admin manages them (`/api/v1/admin/catalog/preparation-styles`); nothing is seeded in code. `GET /api/v1/catalog/preparation-styles` lists the active ones.
  - Each style has a typical yield of 20–100%.
  - Whole fish (`is_whole`) is always 100%.
- **Per product** (`/api/v1/stall/products/{id}/preparations`):
  - `PUT` replaces the option list (`catalog.manage`). Each option has:
    - `style`
    - `charge_type`: `NONE`, `PER_KG_GROSS`, `PER_PIECE` or `FLAT_PER_LINE`
    - `charge_amount`
    - `expected_yield_pct`, which defaults to the style's yield
    - `is_default`
    - `available_online` and `available_walkin`
  - `PATCH /{style}` changes only the charge (`catalog.manage` or `prices.update`).
  - Rules:
    - Exactly one default; MySQL also refuses a second one.
    - A per-kg charge needs a weighed product, and a per-piece charge needs pieces.
    - Options are never deleted, only switched off.
    - A retired style stays usable only by the options that already have it.
    - Every change is audited.
- **NET products.** A product can switch to the NET billing basis only once it has an active option with yield below 100%. That option can't be removed while the product is NET (`NET_REQUIRES_PREPARATION` / `PREPARATION_INVALID`).
- **Custom instructions.** Each estimate line takes a `note` of up to 200 characters ("medium pieces, keep the head"). It is shown to staff and never changes the price.

### How cleaning loss affects weight and price

These rules live in `app/modules/pricing/billing.py`, as pure functions.

- **Definitions.**
  - Gross = the fish before cleaning.
  - Net = what the customer takes home.
  - Yield = net ÷ gross.
  - Cleaning loss = gross − net.
- **GROSS basis (default).** The customer pays for gross weight.
  - "You receive" is an estimate: gross × expected yield.
  - The actual yield never changes the bill (AC-M10-4).
- **NET basis.** The customer pays for net weight.
  - The stall reserves net ÷ expected yield of whole fish, so 0.5 kg at 55% reserves 0.909 kg (AC-M10-2).
  - At weighing, both weights are required (`NET_WEIGHT_REQUIRED`), and net may not exceed gross (`NET_EXCEEDS_GROSS`).
- **Charges and stock.**
  - A per-kg cleaning charge is always on gross weight.
  - Stock always goes down by gross weight.
  - Cleaning loss is part of the customer's purchase, not stall wastage.
- **Yield check.** An actual yield more than `YIELD_WARNING_POINTS` (15) points from the expected one must be confirmed, and is then kept as a warning.
- **Estimated vs final.** These are separate values.
  - An estimate gives the expected gross, net and amount.
  - The final values come only from the weights entered at weighing.

### No silent increase

- **The estimate** returns `total_estimate` and `approved_max`:
  - `approved_max` = round₹(weighed lines × (1 + tolerance) + fixed-price lines + delivery).
  - The tolerance is `BILL_TOLERANCE_PCT` (10%), capped at `BILL_TOLERANCE_MAX_PCT` (15%).
  - Fixed-price lines get no tolerance.
- **The final bill** (`billing.settle`) is charged automatically only up to `approved_max`. Above it, the chargeable amount stays at `approved_max` until the stall chooses one of:
  - `CAP`
  - `ADJUST`
  - `REQUEST_APPROVAL`
  - `PHONE_APPROVAL`, the customer's recorded approval.

Example: ₹240/kg with curry cut at ₹30/kg and a 65% yield, 1 kg ordered, ₹30 delivery. The estimate is ₹300, with a maximum of ₹327.

| Actual weight | Total | Result |
|---|---|---|
| 1.060 kg | ₹316 | final |
| 1.180 kg | ₹349 | needs a decision; ₹327 until the customer approves |

### Tests

- `tests/unit/test_pricing_units.py`: the SRS worked examples 1–4, AC-M10-1 to AC-M10-4, rounding, settlement and schemas.
- `tests/integration/test_pricing.py`: styles, options, prices, publishing, history immutability, public prices and estimates, price-change acknowledgement, snapshots, permissions and tenant isolation.

### Not yet included

- Online orders (M12). They will store the estimate `snapshot` on each line and call `billing.finalize_line` / `billing.settle` at weighing. Walk-in sales are in section 15.
- The customer-approval flow for over-maximum bills.
- Delivery fees in the estimate (`delivery_fee` is `null` until orders compute it from the address).
- Per-stall price caps, and price alerts to customers.

## 15. Customers, walk-in sales and credit

Every row in these modules carries `tenant_id` and `stall_id`, and composite foreign keys tie customers, sales, items, payments and credit entries to the same stall. The stall always comes from the server-side tenant context, never from the request. Another stall's customer or sale is answered with `CUSTOMER_NOT_FOUND` / `SALE_NOT_FOUND` (404).

### Customers (`/api/v1/stall/customers`)

- **Profile.** Each customer has:
  - `name`
  - `phone`, normalised to E.164 and unique within the stall (`CUSTOMER_DUPLICATE`, 409, with the existing customer)
  - `customer_type`: `HOUSEHOLD`, `HOTEL`, `RESTAURANT`, `CATERER`, `RETAILER` or `OTHER`
  - an address: `address_line`, `landmark`, `locality`, `pincode`
  - `notes` (up to 500 characters) and `tags`
  - The phone is optional, but credit needs one.
- **Status.** `ACTIVE`, `BLOCKED` (a reason is required) or `INACTIVE` (archived).
  - `POST /{id}/block`, `/unblock`, `/deactivate`, `/activate` (a JSON body, `{}` or with a `reason`). Any other change gives `CUSTOMER_STATUS_INVALID`.
  - An archived customer can't be put on a sale (`CUSTOMER_INACTIVE`).
  - A blocked customer can still buy for cash or UPI, but not on credit (`CUSTOMER_BLOCKED`).
- **Purchase history.** `GET /{id}/history` lists the customer's sales with their items, newest first, and the stats (`sales_count`, `total_spend`, `credit_sales_total`, `last_visit_at`). Voided sales are left out of the stats, and shown only with `include_voided=true`.
- **Search.** `GET ?q=` matches the name or at least 3 digits of the phone. Filters: `status`, `customer_type`, `has_credit`, `limit`, `offset`.
- Every create, update and status change is audited.

### Walk-in sales (`/api/v1/stall/sales`)

- **A sale** has 1–50 lines and 1–4 payments, one per method: `CASH` (with an optional `tendered` amount for change), `UPI_DIRECT` (optional 12-digit `upi_utr`), `BANK`, or `CREDIT` (needs a customer).
- **Lines.** `quantity` is grams for weighed products or pieces for counted ones; `net_weight_g` is required for NET-basis products, and `pieces` for per-piece charges on weighed fish. The price comes from the server: the current price and the cleaning option's charge (`preparation`, default option otherwise). Line = quantity × price + cleaning charge; the bill is rounded to the rupee and the rounding is stored.
- **Prices not confirmed today** can still be sold, with the warning `PRICE_NOT_CONFIRMED_TODAY`. A product not sold at the counter gives `PRODUCT_NOT_AVAILABLE`.
- **Discounts (BR-M11-4).**
  - A lower `unit_price` on a line or a `discount_amount` on the bill needs `walkin.price_override` and a reason.
  - A discount above `WALKIN_DISCOUNT_OWNER_PCT` (30%) is owner-only (`OVERRIDE_NOT_PERMITTED`, 403).
  - A price above the list price is refused. Every discount is audited (`sale.discount_given`).
- **Payments** must add up to the rounded total, otherwise `PAYMENT_MISMATCH` (with total, paid and difference).
- **Stock.** The sale takes stock out of the ledger (FIFO batches) in the same transaction. When stock is short the sale is refused with `INSUFFICIENT_STOCK` and the `shortfalls`. Resending with `add_missing_stock: true` first records the missing quantity as unrecorded stock (`UNRECORDED_ARRIVAL`, audited as `stock.unrecorded_added`). That is allowed for the owner, for `stock.adjust`, or when the stall setting `allow_unrecorded_stock_add` is on (the default); otherwise `UNRECORDED_STOCK_NOT_PERMITTED`.
- **Duplicate submissions (BR-M11-8).** Each sale carries a `client_txn_id` (UUID). Sending it again returns the first sale with `duplicate: true` (200), even when the repeats arrive at the same moment. The same id with a different body gives `IDEMPOTENCY_KEY_REUSED`.
- **Receipt numbers** are `W/{financial year}/{000001}` per stall, gapless: the number is taken last in the transaction, from a row-locked counter.
- **Void (BR-M11-6).** `POST /{id}/void` with a reason, same business day only (`VOID_WINDOW_CLOSED`), `sales.void` permission. It puts the stock back, voids the payments and reverses any credit.
- **Daily sales.** `GET /daily-summary?date=` gives the sale count, totals, discounts, rounding, credit sales, voids, payments by method, credit collected by method, cash in hand, and totals per staff member and per product.

| Endpoint | Access |
|---|---|
| `POST` a sale | `walkin.sell` (`credit.sell` or owner for credit) |
| `GET` (`date_from`, `date_to`, `status`, `customer`, `receipt_number`, `limit`, `offset`), `GET /{id}` | `walkin.sell`, `sales.void` or `reports.sales.view` |
| `POST /{id}/void` | `sales.void` |
| `GET /daily-summary` | `walkin.sell` or `reports.sales.view` |
| `GET /settings` / `PUT /settings` | `stall.settings.manage` or `walkin.sell` / `stall.settings.manage` |

### Customer credit

- **Optional, per customer.** `POST /customers/{id}/credit` with `credit_limit` (up to `CREDIT_LIMIT_MAX`), `settlement_cycle` (`WEEKLY`, `FORTNIGHTLY`, `MONTHLY` or `NONE`) and `grace_days` (default 7). `PATCH` changes them or the status: `SUSPENDED`, `ACTIVE`, or `CLOSED` (only at a zero balance, `CREDIT_BALANCE_NOT_ZERO`).
- **Ledger.** `credit_transactions` is append-only: MySQL triggers refuse UPDATE and DELETE. Each entry is a `SALE`, `REPAYMENT`, `WRITE_OFF` or `REVERSAL` with the balance after it. The account's cached balance always equals the sum of its entries.
- **Credit sales.** The `CREDIT` part of a sale is charged to the account. A sale can be part cash, part credit.
  - Over the limit: `CREDIT_LIMIT_EXCEEDED` (limit, balance, available, requested). The owner, or `credit.manage`, can override with `credit_override_reason`; others get `CREDIT_OVERRIDE_NOT_PERMITTED`. Overrides are audited.
  - Overdue (oldest unpaid sale + cycle + grace days before today): `CREDIT_OVERDUE_BLOCKED` until it is paid.
  - Suspended or closed accounts: `CREDIT_SUSPENDED`.
- **Repayments.** `POST /customers/{id}/credit/repayments` (`credit.collect`) with `client_txn_id`, `amount`, `method`, optional UTR, reference and `payment_date` (up to `CREDIT_REPAYMENT_BACKDATE_DAYS`, 30, back). Repeats are idempotent. Up to `CREDIT_ADVANCE_MAX` (₹10,000) more than the balance is kept as an advance (`ADVANCE_RECORDED` warning); more gives `REPAYMENT_EXCEEDS_BALANCE`.
- **Write-offs** (`credit.manage`) up to the balance, with a reason.
- **Outstanding and aging.** Repayments settle the oldest sales first (FIFO). The account summary gives the balance, available credit, advance, oldest unpaid date, due date, overdue flag and aging buckets 0-7, 8-30, 31-60 and 60+ days.
- **Statements.** `GET /customers/{id}/credit/statement?date_from=&date_to=` gives the stall and customer details, the opening balance, each entry with a running balance, totals by type and the closing balance.
- **Receivables.** `GET /api/v1/stall/credit/accounts` lists every credit account with totals (balance, overdue, advances) and stall-wide aging.

| Endpoint (under `/api/v1/stall/customers/{id}/credit`) | Access |
|---|---|
| `POST`, `PATCH`, `POST /write-offs` | `credit.manage` (owner-only permission) |
| `POST /repayments` | `credit.collect` |
| `GET /transactions` | `customers.view`, `credit.manage`, `credit.collect` or `credit.sell` |
| `GET /statement` | `customers.view`, `credit.manage` or `credit.collect` |

### Tests

- `tests/unit/test_sales_units.py`: AC-M11-1, line pricing and rounding, discounts, receipt numbers, AC-M14-2 FIFO aging, overdue rules and schemas.
- `tests/integration/test_customers.py`: profiles, duplicates, notes and address, status, search, purchase history, permissions and stall isolation.
- `tests/integration/test_walkin_sales.py`: AC-M11-1 to AC-M11-5, split payments, discounts and permissions, missing stock, receipts, voids, daily summary and stall isolation.
- `tests/integration/test_credit.py`: AC-M14-1 and AC-M14-3, overdue blocking, repayments and advances, ledger, statement, receivables, write-offs, the immutable ledger and isolation.
- `tests/integration/test_sales_concurrency.py`: simultaneous duplicate submissions, last-stock sales, receipt numbering and credit-limit races.

### Not yet included

- Online orders (M12): `payments` has no order link yet, and online customers are not linked to stall customers.
- Printed or PDF receipts and statements, and SMS/WhatsApp statement delivery.
- A paid payment gateway (not integrated without approval).

## 16. Adding a module (next phases)

1. Create `app/modules/<name>/` with `__init__.py` (exporting `bp`), `routes.py`, `schemas.py`, `services.py` and `models.py`.
2. Add `bp` to `V1_BLUEPRINTS` in `app/modules/__init__.py`.
3. Protect every endpoint with `@login_required`, `@customer_required`, `@super_admin_required` or `@require_tenant_permission("<code>")`. Scope every tenant query by `current_tenant().tenant_id`.
4. Add unit tests, plus `db` integration tests for anything that touches the database.
