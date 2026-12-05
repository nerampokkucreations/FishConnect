"""Rate limiting (Flask-Limiter), keyed by client IP.

Limits are declared on views with ``@limiter.limit("10 per minute")``. Breaches return
``429 RATE_LIMITED`` through the central error handler. The client IP is taken from
``request.remote_addr``, which ProxyFix sets correctly when TRUSTED_PROXY_COUNT > 0.
"""

from __future__ import annotations

from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

limiter = Limiter(key_func=get_remote_address, default_limits=[])
