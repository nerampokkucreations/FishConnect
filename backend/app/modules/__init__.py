"""Feature modules.

Each module is a package with the same layout::

    app/modules/<module>/
        __init__.py   exports `bp` (a Blueprint with the module's url_prefix)
        routes.py     HTTP only: validate input, call a service, serialize output
        schemas.py    marshmallow request/response schemas
        services.py   business logic and transactions
        models.py     SQLAlchemy models

Business modules (auth, tenants, stalls, catalog, inventory, orders, payments, ...)
are added in later phases. Register each new blueprint in V1_BLUEPRINTS.
"""

from app.modules.admin import bp as admin_bp
from app.modules.auth import bp as auth_bp
from app.modules.catalog.routes import admin_bp as catalog_admin_bp
from app.modules.catalog.routes import public_bp as catalog_public_bp
from app.modules.catalog.routes import stall_bp as catalog_stall_bp
from app.modules.customers.routes import credit_bp, customers_bp
from app.modules.health import bp as health_bp
from app.modules.images.routes import bp as images_bp
from app.modules.inventory.routes import bp as stock_bp
from app.modules.meta import bp as meta_bp
from app.modules.pricing.routes import admin_bp as preparation_styles_admin_bp
from app.modules.pricing.routes import options_bp as product_preparations_bp
from app.modules.pricing.routes import prices_bp
from app.modules.pricing.routes import public_bp as public_prices_bp
from app.modules.pricing.routes import public_styles_bp as preparation_styles_public_bp
from app.modules.purchasing.routes import purchases_bp, suppliers_bp
from app.modules.sales.routes import sales_bp
from app.modules.stalls.public_routes import bp as public_stalls_bp
from app.modules.stalls.routes import bp as stall_profile_bp
from app.modules.tenancy import bp as stall_bp

V1_BLUEPRINTS = [
    health_bp,
    meta_bp,
    auth_bp,
    stall_bp,
    stall_profile_bp,
    public_stalls_bp,
    images_bp,
    catalog_stall_bp,
    catalog_public_bp,
    suppliers_bp,
    purchases_bp,
    stock_bp,
    product_preparations_bp,
    prices_bp,
    customers_bp,
    credit_bp,
    sales_bp,
    public_prices_bp,
    preparation_styles_public_bp,
    admin_bp,
    catalog_admin_bp,
    preparation_styles_admin_bp,
]
