"""Preparation styles: platform master data (SRS M10-F1). Only super admins change them;
anyone may read active styles. Nothing is seeded in code: Whole, Cleaned, Descaled, Head
removed, Curry cut, Fry cut ... are entered through the admin API.

A style can't be deleted. Deactivating it stops new products from offering it; options
that already use it keep working until the stall changes them (BR-M10-8)."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.errors import ValidationFailed
from app.extensions import db
from app.modules.auth.models import PlatformRole, User
from app.modules.platform.audit import write_audit
from app.modules.pricing.errors import StyleExists, StyleNotFound
from app.modules.pricing.models import PreparationStyle, PreparationStyleTranslation

LOCALES = ("en", "ml")


def _audit(actor: User, action: str, style: PreparationStyle, **kwargs) -> None:
    write_audit(
        action,
        entity_type="preparation_style",
        entity_id=style.id,
        entity_public_id=style.code,
        actor_user_id=actor.id,
        actor_role=PlatformRole.SUPER_ADMIN,
        **kwargs,
    )


def style_texts(ids) -> dict[int, dict[str, PreparationStyleTranslation]]:
    ids = list(set(ids))
    out: dict[int, dict[str, PreparationStyleTranslation]] = {}
    if not ids:
        return out
    for row in db.session.execute(
        select(PreparationStyleTranslation).where(PreparationStyleTranslation.style_id.in_(ids))
    ).scalars():
        out.setdefault(row.style_id, {})[row.locale] = row
    return out


def style_brief(style: PreparationStyle, texts: dict) -> dict:
    tr = texts.get(style.id, {})
    return {
        "code": style.code,
        "name": {loc: getattr(tr.get(loc), "name", None) for loc in LOCALES},
        "description": {loc: getattr(tr.get(loc), "description", None) for loc in LOCALES},
        "is_whole": style.is_whole,
    }


def style_payload(style: PreparationStyle, texts: dict | None = None) -> dict:
    texts = texts if texts is not None else style_texts([style.id])
    return {
        **style_brief(style, texts),
        "default_yield_pct": f"{style.default_yield_pct:.2f}",
        "sort_order": style.sort_order,
        "is_active": style.is_active,
    }


def get_style(code: str, *, lock: bool = False) -> PreparationStyle:
    query = select(PreparationStyle).where(PreparationStyle.code == code)
    if lock:
        query = query.with_for_update()
    style = db.session.execute(query).scalar_one_or_none()
    if style is None:
        raise StyleNotFound()
    return style


def list_styles(*, include_inactive: bool = False) -> list[dict]:
    query = select(PreparationStyle).order_by(PreparationStyle.sort_order, PreparationStyle.code)
    if not include_inactive:
        query = query.where(PreparationStyle.is_active.is_(True))
    rows = list(db.session.execute(query).scalars())
    texts = style_texts([s.id for s in rows])
    return [style_payload(s, texts) for s in rows]


def _set_texts(style: PreparationStyle, data: dict) -> None:
    for loc in LOCALES:
        name = data.get(f"name_{loc}")
        has_description = f"description_{loc}" in data
        if name is None and not has_description:
            continue
        row = db.session.get(PreparationStyleTranslation, (style.id, loc))
        if row is None:
            row = PreparationStyleTranslation(style_id=style.id, locale=loc, name=name)
            db.session.add(row)
        elif name is not None:
            row.name = name
        if has_description:
            row.description = data[f"description_{loc}"]


def create_style(actor: User, data: dict) -> dict:
    if db.session.execute(
        select(PreparationStyle.id).where(PreparationStyle.code == data["code"])
    ).first():
        raise StyleExists()
    style = PreparationStyle(
        code=data["code"],
        is_whole=data["is_whole"],
        default_yield_pct=Decimal(100) if data["is_whole"] else data["default_yield_pct"],
        sort_order=data["sort_order"],
    )
    db.session.add(style)
    try:
        db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        raise StyleExists() from exc
    _set_texts(style, data)
    db.session.flush()
    payload = style_payload(style)
    _audit(actor, "catalog.preparation_style_created", style, after=payload)
    db.session.commit()
    return payload


def update_style(actor: User, code: str, data: dict) -> dict:
    style = get_style(code, lock=True)
    before = style_payload(style)
    if "default_yield_pct" in data:
        if style.is_whole and data["default_yield_pct"] != 100:
            raise ValidationFailed(
                details={"fields": {"default_yield_pct": ["Whole fish keeps 100%."]}}
            )
        style.default_yield_pct = data["default_yield_pct"]
    if "sort_order" in data:
        style.sort_order = data["sort_order"]
    _set_texts(style, data)
    db.session.flush()
    after = style_payload(style)
    _audit(actor, "catalog.preparation_style_updated", style, before=before, after=after)
    db.session.commit()
    return after


def set_style_active(actor: User, code: str, active: bool) -> dict:
    style = get_style(code, lock=True)
    if style.is_active != active:
        style.is_active = active
        _audit(
            actor,
            "catalog.preparation_style_" + ("activated" if active else "deactivated"),
            style,
        )
        db.session.commit()
    return style_payload(style)
