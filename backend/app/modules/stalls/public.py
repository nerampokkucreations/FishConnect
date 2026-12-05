"""Customer-facing stall queries. A stall is visible only when the tenant is ACTIVE
(approved, not suspended) and the stall is ACTIVE (not paused by the owner) - BR-M01-3."""

from __future__ import annotations

from sqlalchemy import and_, exists, func, or_, select

from app.extensions import db
from app.models_common import wkt_point
from app.modules.stalls.errors import StallNotFound
from app.modules.stalls.models import (
    District,
    Stall,
    StallPhoto,
    StallStatus,
    StallTranslation,
    State,
)
from app.modules.stalls.serializers import (
    district_payload,
    hours_rows,
    is_open_now,
    names_payload,
    photos_payload,
    stall_payload,
)
from app.modules.tenancy.models import Tenant, TenantStatus


def visible_condition():
    return and_(Stall.status == StallStatus.ACTIVE, Tenant.status == TenantStatus.ACTIVE)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_districts() -> list[dict]:
    rows = db.session.execute(
        select(District)
        .join(State, State.id == District.state_id)
        .where(District.is_enabled.is_(True), State.is_enabled.is_(True))
        .order_by(District.id)
    ).scalars()
    return [district_payload(d) for d in rows]


def list_stalls(query: dict) -> dict:
    lat, lng = query.get("latitude"), query.get("longitude")
    stmt = (
        select(Stall)
        .join(Tenant, Tenant.id == Stall.tenant_id)
        .join(District, District.id == Stall.district_id)
        .where(visible_condition())
    )
    if query.get("district"):
        stmt = stmt.where(District.code == query["district"])
    if query.get("q"):
        pattern = f"%{_escape_like(query['q'])}%"
        stmt = stmt.where(
            or_(
                Stall.locality.like(pattern),
                exists().where(
                    StallTranslation.stall_id == Stall.id,
                    StallTranslation.display_name.like(pattern),
                ),
            )
        )
    distance = None
    if lat is not None and lng is not None:
        distance = func.ST_Distance_Sphere(Stall.location, wkt_point(lat, lng))
        stmt = stmt.add_columns(distance.label("distance_m"))
        stmt = stmt.where(distance <= query["radius_km"] * 1000).order_by(distance, Stall.id)
    else:
        stmt = stmt.order_by(Stall.id)
    rows = db.session.execute(stmt.limit(query["limit"] + 1).offset(query["offset"])).all()
    has_more = len(rows) > query["limit"]
    items = []
    for row in rows[: query["limit"]]:
        stall = row[0]
        card = {
            "id": stall.public_id,
            "slug": stall.slug,
            "display_name": names_payload(stall)["display_name"],
            "locality": stall.locality,
            "district": district_payload(db.session.get(District, stall.district_id)),
            "cover_url": (photos_payload(stall)["cover"] or {}).get("url"),
            "pickup_enabled": stall.pickup_enabled,
            "delivery_enabled": stall.delivery_enabled,
            "is_open_now": is_open_now(hours_rows(stall.id)),
        }
        if distance is not None:
            meters = round(float(row[1]))
            card["distance_m"] = meters
            card["delivers_to_you"] = stall.delivery_enabled and meters <= stall.delivery_radius_m
        items.append(card)
    return {"stalls": items, "has_more": has_more}


def get_visible_stall(slug: str) -> dict:
    stall = db.session.execute(
        select(Stall)
        .join(Tenant, Tenant.id == Stall.tenant_id)
        .where(Stall.slug == slug, visible_condition())
    ).scalar_one_or_none()
    if stall is None:
        raise StallNotFound()
    return stall_payload(stall, include_private=False)


def media_is_public(media_id: int) -> bool:
    """True if the image belongs to a stall customers can see (cover or gallery)."""
    cover = (
        select(Stall.id)
        .join(Tenant, Tenant.id == Stall.tenant_id)
        .where(Stall.cover_media_id == media_id, visible_condition())
    )
    in_gallery = (
        select(Stall.id)
        .join(Tenant, Tenant.id == Stall.tenant_id)
        .join(StallPhoto, StallPhoto.stall_id == Stall.id)
        .where(StallPhoto.media_id == media_id, visible_condition())
    )
    return db.session.execute(cover.union(in_gallery).limit(1)).first() is not None
