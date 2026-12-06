"""Catalog models (docs/DATABASE_DESIGN.md §5.1 and §5.4).

* Platform master data (super admin): ``categories``, ``fish_species`` with EN/ML
  translations and normalised ``species_search_terms``. Nothing is seeded: the catalogue is
  data, entered through the admin API.
* Stall data: ``products`` (species + size grade + form), ``product_translations`` and
  ``product_photos``. Products carry ``tenant_id`` and reference ``stalls(tenant_id, id)``
  with a composite foreign key; photos reference ``products(stall_id, id)`` and
  ``media(tenant_id, id)``, so the database rejects rows that mix stalls or tenants.

Deviations from the design document (see the migration docstring):
* ``product_photos`` (up to 4) replaces ``products.image_media_id`` (SRS M04: photos ≤ 4).
* ``current_price_id`` / ``current_unit_price`` point at the latest ``product_prices`` row
  (app.modules.pricing); preparation options are in ``product_preparations``.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models_common import (
    BigId,
    IntId,
    created_at_column,
    pk_column,
    public_id_column,
    updated_at_column,
)


class SaleUnit:
    KG = "KG"  # weighed, priced per kg
    PIECE_FIXED = "PIECE_FIXED"  # counted, priced per piece
    PIECE_WEIGHED = "PIECE_WEIGHED"  # ordered by the piece, billed by weight
    PACK = "PACK"  # counted packs with a declared net weight

    ALL = (KG, PIECE_FIXED, PIECE_WEIGHED, PACK)
    WEIGHED = frozenset({KG, PIECE_WEIGHED})  # stock in grams


class StockUnit:
    GRAMS = "G"
    PIECES = "PC"


class Form:
    FRESH = "FRESH"
    FROZEN = "FROZEN"
    DRIED = "DRIED"

    ALL = (FRESH, FROZEN, DRIED)
    R1 = (FRESH, DRIED)  # CR-05: R1 supports FRESH and DRIED


class BillingBasis:
    GROSS = "GROSS"
    NET = "NET"


def stock_unit_for(sale_unit: str) -> str:
    return StockUnit.GRAMS if sale_unit in SaleUnit.WEIGHED else StockUnit.PIECES


_SALE_UNIT_SQL = "('KG','PIECE_FIXED','PIECE_WEIGHED','PACK')"


class Category(db.Model):
    __tablename__ = "categories"

    id = sa.Column(IntId, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(sa.String(40), nullable=False, unique=True)
    sort_order = sa.Column(sa.SmallInteger, nullable=False, default=0, server_default="0")
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    created_at = created_at_column()
    updated_at = updated_at_column()


class CategoryTranslation(db.Model):
    __tablename__ = "category_translations"

    category_id = sa.Column(IntId, sa.ForeignKey("categories.id"), primary_key=True)
    locale = sa.Column(sa.String(8), sa.ForeignKey("locales.code"), primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(80), nullable=False)


class FishSpecies(db.Model):
    __tablename__ = "fish_species"
    __table_args__ = (
        sa.Index("ix_fish_species_category_id_is_active", "category_id", "is_active"),
        sa.CheckConstraint(f"default_sale_unit IN {_SALE_UNIT_SQL}", name="unit"),
    )

    id = sa.Column(IntId, primary_key=True, autoincrement=True)
    public_id = public_id_column()
    category_id = sa.Column(IntId, sa.ForeignKey("categories.id"), nullable=False)
    scientific_name: Mapped[str | None] = mapped_column(sa.String(120))
    default_sale_unit: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=SaleUnit.KG, server_default=SaleUnit.KG
    )
    image_media_id = sa.Column(BigId, sa.ForeignKey("media.id"))  # platform media
    seasonality_note: Mapped[str | None] = mapped_column(sa.String(255))
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    created_at = created_at_column()
    updated_at = updated_at_column()


class FishSpeciesTranslation(db.Model):
    __tablename__ = "fish_species_translations"

    species_id = sa.Column(IntId, sa.ForeignKey("fish_species.id"), primary_key=True)
    locale = sa.Column(sa.String(8), sa.ForeignKey("locales.code"), primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.String(500))


class SpeciesSearchTerm(db.Model):
    """Names and aliases, normalised (see catalog.text.normalize_term) for prefix search in
    both scripts. ``term_norm`` uses a binary collation: normalisation is done in Python, and
    MySQL's accent-insensitive collations must not fold Malayalam vowel signs."""

    __tablename__ = "species_search_terms"
    __table_args__ = (
        sa.UniqueConstraint("species_id", "term_norm"),
        sa.Index("ix_species_search_terms_term_norm", "term_norm"),
    )

    id = pk_column()
    species_id = sa.Column(IntId, sa.ForeignKey("fish_species.id"), nullable=False)
    locale = sa.Column(sa.String(8), sa.ForeignKey("locales.code"), nullable=False)
    term: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    term_norm = sa.Column(
        mysql.VARCHAR(80, charset="utf8mb4", collation="utf8mb4_bin"), nullable=False
    )
    is_primary: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.text("0")
    )


class Product(db.Model):
    __tablename__ = "products"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),  # target of composite FKs
        sa.UniqueConstraint(
            "stall_id", "species_id", "size_grade", "form", name="uk_products_identity"
        ),
        sa.Index(
            "ix_products_species_id_is_active_show_online", "species_id", "is_active", "show_online"
        ),
        sa.Index("ix_products_stall_id_sort_order", "stall_id", "sort_order"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        # The current price must be one of this stall's price rows (products <-> prices is
        # circular, so this key is added after both tables exist).
        sa.ForeignKeyConstraint(
            ["stall_id", "current_price_id"],
            ["product_prices.stall_id", "product_prices.id"],
            name="fk_products_current_price",
            use_alter=True,
        ),
        sa.CheckConstraint(f"sale_unit IN {_SALE_UNIT_SQL}", name="unit"),
        sa.CheckConstraint("billing_basis IN ('GROSS','NET')", name="basis"),
        sa.CheckConstraint("form IN ('FRESH','FROZEN','DRIED')", name="form"),
        sa.CheckConstraint(
            "(sale_unit IN ('KG','PIECE_WEIGHED') AND stock_unit = 'G') "
            "OR (sale_unit IN ('PIECE_FIXED','PACK') AND stock_unit = 'PC')",
            name="stock_unit",
        ),
        sa.CheckConstraint(
            "min_qty > 0 AND qty_step > 0 AND MOD(min_qty, qty_step) = 0 "
            "AND (max_qty_per_order IS NULL OR max_qty_per_order >= min_qty)",
            name="qty",
        ),
        sa.CheckConstraint(
            "sale_unit <> 'PIECE_WEIGHED' OR (approx_piece_weight_g IS NOT NULL "
            "AND approx_piece_weight_g BETWEEN 10 AND 20000)",
            name="piece",
        ),
        sa.CheckConstraint(
            "sale_unit <> 'PACK' OR (pack_net_weight_g IS NOT NULL "
            "AND pack_net_weight_g BETWEEN 10 AND 50000)",
            name="pack",
        ),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    species_id = sa.Column(IntId, sa.ForeignKey("fish_species.id"), nullable=False)
    size_grade: Mapped[str] = mapped_column(
        sa.String(30), nullable=False, default="", server_default=""
    )  # 'MEDIUM' or a label such as '20-30/kg'; '' = ungraded
    form: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default=Form.FRESH, server_default=Form.FRESH
    )
    sale_unit: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    billing_basis: Mapped[str] = mapped_column(
        sa.String(8), nullable=False, default=BillingBasis.GROSS, server_default="GROSS"
    )
    stock_unit: Mapped[str] = mapped_column(sa.String(2), nullable=False)
    min_qty = sa.Column(IntId, nullable=False)  # grams or pieces (stock_unit)
    qty_step = sa.Column(IntId, nullable=False)
    max_qty_per_order = sa.Column(IntId)
    approx_piece_weight_g = sa.Column(IntId)  # PIECE_WEIGHED
    pack_net_weight_g = sa.Column(IntId)  # PACK
    show_online: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    sell_walkin: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    # Set on the first order or sale: sale unit and billing basis then become immutable.
    is_locked: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.text("0")
    )
    low_stock_threshold_qty = sa.Column(IntId)
    current_price_id = sa.Column(BigId)  # latest product_prices row (M09)
    current_unit_price = sa.Column(sa.Numeric(12, 2))  # denormalised for fast listing
    sort_order = sa.Column(sa.SmallInteger, nullable=False, default=0, server_default="0")
    created_at = created_at_column()
    updated_at = updated_at_column()


class ProductTranslation(db.Model):
    """Per-language display name override and description (BR-M04-7)."""

    __tablename__ = "product_translations"

    product_id = sa.Column(BigId, sa.ForeignKey("products.id"), primary_key=True)
    locale = sa.Column(sa.String(8), sa.ForeignKey("locales.code"), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(sa.String(100))  # NULL -> species + grade
    description: Mapped[str | None] = mapped_column(sa.String(500))


class ProductPhoto(db.Model):
    __tablename__ = "product_photos"
    __table_args__ = (
        sa.UniqueConstraint("media_id"),
        sa.Index("ix_product_photos_product_id_sort_order", "product_id", "sort_order"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "media_id"], ["media.tenant_id", "media.id"]),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    media_id = sa.Column(BigId, nullable=False)
    sort_order = sa.Column(
        mysql.SMALLINT(unsigned=True), nullable=False, default=0, server_default="0"
    )
    created_at = created_at_column()


__all__ = [
    "BillingBasis",
    "Category",
    "CategoryTranslation",
    "FishSpecies",
    "FishSpeciesTranslation",
    "Form",
    "Product",
    "ProductPhoto",
    "ProductTranslation",
    "SaleUnit",
    "SpeciesSearchTerm",
    "StockUnit",
    "stock_unit_for",
]
