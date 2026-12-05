"""Platform administration (/api/v1/admin). Super admins only."""

from app.modules.admin.routes import bp

__all__ = ["bp"]
