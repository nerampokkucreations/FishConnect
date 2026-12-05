"""Tenant permission catalog (SRS §2.2). Seeded into ``permissions`` by migration.

* Owners always hold every tenant permission (resolved from the database, never the client).
* Employees hold only the permissions the owner granted in ``membership_permissions``.
* ``owner_only`` permissions can never be granted to employees (PERMISSION_NOT_GRANTABLE).
"""

from __future__ import annotations

from typing import NamedTuple


class PermissionDef(NamedTuple):
    code: str
    description: str
    owner_only: bool = False
    suggested: bool = False  # pre-ticked on the employee form


TENANT_PERMISSIONS: tuple[PermissionDef, ...] = (
    PermissionDef("stall.profile.manage", "Edit stall profile, photos, hours, open/closed switch"),
    PermissionDef("stall.settings.manage", "Fulfilment, delivery fees, billing and stock policies"),
    PermissionDef("catalog.manage", "Create and edit products, grades, preparation options"),
    PermissionDef("prices.update", "Set or change daily prices, confirm the price board"),
    PermissionDef("arrivals.record", "Record fish arrivals", suggested=True),
    PermissionDef("stock.view", "View stock levels and movements", suggested=True),
    PermissionDef("stock.adjust", "Manual stock adjustments, day-close count"),
    PermissionDef("wastage.record", "Record wastage"),
    PermissionDef("walkin.sell", "Create walk-in sales at the current price", suggested=True),
    PermissionDef("walkin.price_override", "Override the line price or discount on walk-in sales"),
    PermissionDef("sales.void", "Void a walk-in sale (same business day)"),
    PermissionDef("orders.view", "View the online order queue and details", suggested=True),
    PermissionDef("orders.accept_reject", "Accept or reject online orders"),
    PermissionDef(
        "orders.process", "Move orders through preparation and completion", suggested=True
    ),
    PermissionDef("orders.finalize_bill", "Enter actual weights, finalize, record approval"),
    PermissionDef("orders.cancel", "Stall-side cancellation"),
    PermissionDef("orders.deliver", "Deliveries: mark delivered or failed, collect payment"),
    PermissionDef("payments.record", "Record payments received", suggested=True),
    PermissionDef("payments.refund", "Record refunds"),
    PermissionDef("customers.view", "View the stall customer list and history"),
    PermissionDef("customers.manage", "Edit customer notes and tags, block or unblock"),
    PermissionDef("credit.sell", "Sell on credit to an approved credit customer"),
    PermissionDef("credit.manage", "Set credit limits, enable or disable credit, write-offs", True),
    PermissionDef("credit.collect", "Record credit repayments"),
    PermissionDef("suppliers.manage", "Manage suppliers"),
    PermissionDef("purchases.manage", "Record purchase bills and supplier payments"),
    PermissionDef("expenses.manage", "Record and edit expenses"),
    PermissionDef("reports.sales.view", "Sales, stock, wastage and payment reports"),
    PermissionDef("reports.profit.view", "Cost, margin and profit reports"),
    PermissionDef("reviews.reply", "Reply to customer reviews"),
    PermissionDef("employees.manage", "Create and manage employees and permissions", True),
    PermissionDef("subscription.manage", "View plan and invoices, change plan", True),
)

TENANT_PERMISSION_CODES = frozenset(p.code for p in TENANT_PERMISSIONS)
OWNER_ONLY_CODES = frozenset(p.code for p in TENANT_PERMISSIONS if p.owner_only)
GRANTABLE_CODES = TENANT_PERMISSION_CODES - OWNER_ONLY_CODES
SUGGESTED_CODES = frozenset(p.code for p in TENANT_PERMISSIONS if p.suggested)
