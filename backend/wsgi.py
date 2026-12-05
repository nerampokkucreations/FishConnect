"""WSGI entry point.

Development:  flask --app wsgi run        (loads backend/.env automatically)
Production:   gunicorn "wsgi:app"          (environment provided by the container)
"""

from dotenv import load_dotenv

load_dotenv()  # no-op when .env is absent (production)

from app import create_app  # noqa: E402  (must run after load_dotenv)

app = create_app()
