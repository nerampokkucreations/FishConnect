# FishConnect Backend (Flask API)

The REST API for FishConnect, built with Python 3.14, Flask, SQLAlchemy 2, Flask-Migrate and MySQL 8.

Implemented so far:
- **Foundation:** application factory, configuration, database connection, migrations, API versioning, error handling, validation, logging, CORS and health checks.
- **Authentication and authorization:** registration, login, sessions, password reset, RBAC, tenant isolation and employee permissions (section 9).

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
│       ├── admin/             /api/v1/admin: super-admin user management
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

## 10. Adding a module (next phases)

1. Create `app/modules/<name>/` with `__init__.py` (exporting `bp`), `routes.py`, `schemas.py`, `services.py` and `models.py`.
2. Add `bp` to `V1_BLUEPRINTS` in `app/modules/__init__.py`.
3. Protect every endpoint with `@login_required`, `@customer_required`, `@super_admin_required` or `@require_tenant_permission("<code>")`. Scope every tenant query by `current_tenant().tenant_id`.
4. Add unit tests, plus `db` integration tests for anything that touches the database.
