# FishConnect Backend (Flask API)

The REST API for FishConnect, built with Python 3.14, Flask, SQLAlchemy 2, Flask-Migrate and MySQL 8.

This is the **foundation only**: application factory, configuration, database connection, migrations, API versioning, error handling, validation, logging, CORS and health checks. Business modules are added in later phases.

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

The `migrations/` folder is set up, but **no migrations exist yet**. They will be generated from `docs/DATABASE_DESIGN.md` in the next phase.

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

Every database session uses `READ COMMITTED` isolation, the UTC time zone and `utf8mb4`, as specified in `docs/DATABASE_DESIGN.md` §6.4 and §11.

## 7. Project structure

```
backend/
├── app/
│   ├── __init__.py            create_app(): config → logging → extensions → hooks → errors → API
│   ├── config.py              Development / Testing / Production config from environment variables
│   ├── extensions.py          db (SQLAlchemy + naming convention), migrate, cors
│   ├── api/__init__.py        /api/v1 version blueprint; nests module blueprints
│   ├── core/
│   │   ├── errors.py          APIError hierarchy + central JSON error handlers
│   │   ├── validation.py      BaseSchema, @validate_json, @validate_query (marshmallow)
│   │   ├── logging.py         JSON / text structured logging with request_id
│   │   └── request_context.py request ID, access log, security headers
│   └── modules/
│       ├── __init__.py        V1_BLUEPRINTS registry (add business modules here)
│       ├── health/            /api/v1/health/live, /api/v1/health/ready
│       └── meta/              /api/v1/meta
├── migrations/                Alembic environment (no revisions yet)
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

## 9. Adding a module (next phases)

1. Create `app/modules/<name>/` with `__init__.py` (exporting `bp`), `routes.py`, `schemas.py`, `services.py` and `models.py`.
2. Add `bp` to `V1_BLUEPRINTS` in `app/modules/__init__.py`.
3. Add unit tests, plus `db` integration tests for anything that touches the database.
