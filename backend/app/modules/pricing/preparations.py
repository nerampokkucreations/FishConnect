"""A stall's cleaning / cutting options per product (SRS CR-08, M10-F2).

Rules:
* Exactly one default option when a product has any (BR-M10 validation); MySQL also
  refuses a second active default (unique ``default_key``).
* Expected yield 20-100%; Whole fish is always 100% (BR-M10-2).
* Charge types must fit the product: a per-kg charge needs a weighed product, a per-piece
  charge needs pieces (BR-M10-1).
* A NET-basis product needs an option with yield below 100% (BR-M04-5).
* Options are never deleted, only switched off, so existing orders keep their snapshot
  (BR-M10-8). Every change is audited.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.models import BillingBasis, Product, SaleUnit
from app.modules.catalog.products import get_product
from app.modules.inventory.common import audit
from app.modules.pricing.billing import PreparationTerms
from app.modules.pricing.errors import PreparationInvalid, PreparationUnavailable
from app.modules.pricing.models import ChargeType, PreparationStyle, ProductPreparation
from app.modules.pricing.styles import style_brief, style_texts
from app.modules.tenancy.access import TenantContext

HUNDRED = Decimal(100)


def _invalid(message: str, **details) -> PreparationInvalid:
    return PreparationInvalid(message, details=details or None)


def check_charge_fits(product: Product, charge_type: str) -> None:
    if charge_type == ChargeType.PER_KG_GROSS and product.sale_unit in (
        SaleUnit.PIECE_FIXED,
        SaleUnit.PACK,
    ):
        raise _invalid(
            "A per-kg charge needs a weighed product. Use per piece or per line.",
            charge_type=charge_type,
        )
    if charge_type == ChargeType.PER_PIECE and product.sale_unit == SaleUnit.KG:
        raise _invalid(
            "A per-piece charge needs a product sold by the piece. Use per kg or per line.",
            charge_type=charge_type,
        )


def options_for(product_ids, *, active_only: bool = True) -> dict[int, list]:
    """(option, style) pairs per product, default first."""
    ids = list(set(product_ids))
    out: dict[int, list] = {pid: [] for pid in ids}
    if not ids:
        return out
    stmt = (
        select(ProductPreparation, PreparationStyle)
        .join(PreparationStyle, PreparationStyle.id == ProductPreparation.preparation_style_id)
        .where(ProductPreparation.product_id.in_(ids))
        .order_by(
            ProductPreparation.product_id,
            ProductPreparation.is_default.desc(),
            PreparationStyle.sort_order,
            PreparationStyle.code,
        )
    )
    if active_only:
        stmt = stmt.where(ProductPreparation.is_active.is_(True))
    for option, style in db.session.execute(stmt).all():
        out[option.product_id].append((option, style))
    return out


def option_payload(option: ProductPreparation, style: PreparationStyle, texts: dict) -> dict:
    return {
        "style": style_brief(style, texts),
        "charge_type": option.charge_type,
        "charge_amount": f"{option.charge_amount:.2f}",
        "expected_yield_pct": f"{option.expected_yield_pct:.2f}",
        "is_default": option.is_default,
        "available_online": option.available_online,
        "available_walkin": option.available_walkin,
        "is_active": option.is_active,
    }


def options_payload(pairs: list) -> list[dict]:
    texts = style_texts(style.id for _, style in pairs)
    return [option_payload(option, style, texts) for option, style in pairs]


def list_options(ctx: TenantContext, product_public_id: str) -> dict:
    _, product = get_product(ctx, product_public_id)
    return {
        "product": product.public_id,
        "billing_basis": product.billing_basis,
        "options": options_payload(options_for([product.id])[product.id]),
    }


def _styles(codes: list[str]) -> dict[str, PreparationStyle]:
    if not codes:
        return {}
    return {
        s.code: s
        for s in db.session.execute(
            select(PreparationStyle).where(PreparationStyle.code.in_(codes))
        ).scalars()
    }


def _yield_for(style: PreparationStyle, given: Decimal | None) -> Decimal:
    if style.is_whole:
        if given is not None and given != HUNDRED:
            raise _invalid("Whole fish keeps 100% of its weight.", style=style.code)
        return HUNDRED
    return style.default_yield_pct if given is None else given


def replace_options(ctx: TenantContext, actor: User, product_public_id: str, data: dict) -> dict:
    """PUT the full option list in one transaction."""
    _, product = get_product(ctx, product_public_id, lock=True)
    wanted = data["options"]
    styles = _styles([o["style"] for o in wanted])
    existing = {
        option.preparation_style_id: option
        for option in db.session.execute(
            select(ProductPreparation).where(ProductPreparation.product_id == product.id)
        ).scalars()
    }
    resolved = []
    for item in wanted:
        style = styles.get(item["style"])
        if style is None:
            raise _invalid("Unknown preparation style.", style=item["style"])
        current = existing.get(style.id)
        if not style.is_active and not (current and current.is_active):
            raise _invalid("This preparation style is no longer offered.", style=style.code)
        check_charge_fits(product, item["charge_type"])
        resolved.append((style, item, _yield_for(style, item["expected_yield_pct"])))
    if product.billing_basis == BillingBasis.NET and not any(y < HUNDRED for _, _, y in resolved):
        raise _invalid(
            "This product is billed on the cleaned weight: offer at least one option that "
            "removes weight (yield below 100%)."
        )

    before = options_payload(options_for([product.id])[product.id])
    try:
        # Clear defaults first so the unique default key never sees two at once.
        for option in existing.values():
            option.is_default = False
        db.session.flush()
        keep = set()
        by_style: dict[int, ProductPreparation] = {}
        for style, item, yield_pct in resolved:
            option = existing.get(style.id)
            if option is None:
                option = ProductPreparation(
                    tenant_id=ctx.tenant_id,
                    stall_id=product.stall_id,
                    product_id=product.id,
                    preparation_style_id=style.id,
                )
                db.session.add(option)
            option.charge_type = item["charge_type"]
            option.charge_amount = item["charge_amount"]
            option.expected_yield_pct = yield_pct
            option.available_online = item["available_online"]
            option.available_walkin = item["available_walkin"]
            option.is_active = True
            keep.add(style.id)
            by_style[style.id] = option
        for style_id, option in existing.items():
            if style_id not in keep:
                option.is_active = False
        db.session.flush()
        for style, item, _ in resolved:
            if item["is_default"]:
                by_style[style.id].is_default = True
        db.session.flush()
        after = options_payload(options_for([product.id])[product.id])
        audit(
            ctx,
            actor,
            "product.preparations_updated",
            "product",
            product,
            before={"options": before},
            after={"options": after},
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return {"product": product.public_id, "billing_basis": product.billing_basis, "options": after}


def update_charge(
    ctx: TenantContext, actor: User, product_public_id: str, style_code: str, data: dict
) -> dict:
    """Change only the charge of one option (allowed with prices.update)."""
    _, product = get_product(ctx, product_public_id, lock=True)
    pairs = [(o, s) for o, s in options_for([product.id])[product.id] if s.code == style_code]
    if not pairs:
        raise PreparationUnavailable(details={"style": style_code})
    option, style = pairs[0]
    check_charge_fits(product, data["charge_type"])
    before = {"charge_type": option.charge_type, "charge_amount": f"{option.charge_amount:.2f}"}
    option.charge_type = data["charge_type"]
    option.charge_amount = data["charge_amount"]
    db.session.flush()
    after = {"charge_type": option.charge_type, "charge_amount": f"{option.charge_amount:.2f}"}
    audit(
        ctx,
        actor,
        "product.preparation_charge_changed",
        "product",
        product,
        before={"style": style.code, **before},
        after={"style": style.code, **after},
    )
    db.session.commit()
    return option_payload(option, style, style_texts([style.id]))


def resolve_terms(
    product: Product, style_code: str | None, *, channel: str
) -> tuple[PreparationTerms, ProductPreparation | None, PreparationStyle | None]:
    """The preparation terms for a line: the chosen style, or the product's default.
    ``channel`` is ONLINE or WALKIN; an option not offered there is refused."""
    pairs = options_for([product.id])[product.id]
    if not pairs:
        if style_code is not None:
            raise PreparationUnavailable(details={"style": style_code})
        return PreparationTerms(), None, None
    if style_code is None:
        # The default (sorted first), or the first option offered on this channel.
        offered_here = [
            (o, s)
            for o, s in pairs
            if (o.available_online if channel == "ONLINE" else o.available_walkin)
        ]
        if not offered_here:
            raise PreparationUnavailable(details={"channel": channel})
        option, style = offered_here[0]
    else:
        found = [(o, s) for o, s in pairs if s.code == style_code]
        if not found:
            raise PreparationUnavailable(details={"style": style_code})
        option, style = found[0]
    offered = option.available_online if channel == "ONLINE" else option.available_walkin
    if not offered:
        raise PreparationUnavailable(details={"style": style.code, "channel": channel})
    terms = PreparationTerms(
        style_code=style.code,
        charge_type=option.charge_type,
        charge_amount=option.charge_amount,
        expected_yield_pct=option.expected_yield_pct,
        is_whole=style.is_whole,
        preparation_id=option.id,
    )
    return terms, option, style
