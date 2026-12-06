"""Import every model so SQLAlchemy metadata (and Alembic autogenerate) sees all tables."""

from app.modules.auth.models import AuthSession, AuthToken, Locale, User
from app.modules.catalog.models import (
    Category,
    CategoryTranslation,
    FishSpecies,
    FishSpeciesTranslation,
    Product,
    ProductPhoto,
    ProductTranslation,
    SpeciesSearchTerm,
)
from app.modules.customers.models import CreditAccount, CreditTransaction, StallCustomer
from app.modules.images.models import Media
from app.modules.inventory.models import (
    InventoryBatch,
    StockAdjustment,
    StockLevel,
    StockMovement,
    StockReservation,
    WastageEntry,
)
from app.modules.platform.models import AuditLog, OutboxMessage
from app.modules.pricing.models import (
    DailyPriceConfirmation,
    PreparationStyle,
    PreparationStyleTranslation,
    ProductPreparation,
    ProductPrice,
)
from app.modules.purchasing.models import Purchase, PurchaseCharge, PurchaseItem, Supplier
from app.modules.sales.models import DocumentSequence, Payment, WalkinSale, WalkinSaleItem
from app.modules.stalls.models import (
    DeliveryFeeBand,
    District,
    Stall,
    StallHours,
    StallPhoto,
    StallTranslation,
    State,
)
from app.modules.tenancy.models import (
    MembershipPermission,
    Permission,
    Role,
    Tenant,
    TenantMembership,
    TenantStatusHistory,
    role_permissions,
)

__all__ = [
    "AuditLog",
    "AuthSession",
    "AuthToken",
    "Category",
    "CategoryTranslation",
    "CreditAccount",
    "CreditTransaction",
    "DailyPriceConfirmation",
    "DeliveryFeeBand",
    "District",
    "DocumentSequence",
    "FishSpecies",
    "FishSpeciesTranslation",
    "InventoryBatch",
    "Locale",
    "Media",
    "MembershipPermission",
    "OutboxMessage",
    "Payment",
    "Permission",
    "PreparationStyle",
    "PreparationStyleTranslation",
    "Product",
    "ProductPhoto",
    "ProductPreparation",
    "ProductPrice",
    "ProductTranslation",
    "Purchase",
    "PurchaseCharge",
    "PurchaseItem",
    "Role",
    "SpeciesSearchTerm",
    "Stall",
    "StallCustomer",
    "StallHours",
    "StallPhoto",
    "StallTranslation",
    "State",
    "StockAdjustment",
    "StockLevel",
    "StockMovement",
    "StockReservation",
    "Supplier",
    "Tenant",
    "TenantMembership",
    "TenantStatusHistory",
    "User",
    "WalkinSale",
    "WalkinSaleItem",
    "WastageEntry",
    "role_permissions",
]
