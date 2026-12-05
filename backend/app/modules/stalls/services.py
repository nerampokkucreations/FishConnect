"""Stall profile management for stall staff (SRS M01/M02).

Isolation: every function takes the server-resolved TenantContext and loads the stall with
``Stall.tenant_id == ctx.tenant_id``. Nothing is looked up by a client-supplied tenant or
stall ID; child rows are created with the context's tenant_id and are additionally guarded by
composite foreign keys to ``stalls(tenant_id, id)`` and ``media(tenant_id, id)``.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from datetime import datetime
from decimal import Decimal

from flask import current_app
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import Conflict, NotFound, ValidationFailed
from app.extensions import db
from app.models_common import GeoPoint
from app.modules.auth.models import User
from app.modules.images.models import Media
from app.modules.images.services import store_tenant_image
from app.modules.images.storage import get_storage
from app.modules.platform.audit import write_audit
from app.modules.stalls.errors import (
    FeeBandsInvalid,
    HoursOverlap,
    InvalidTransition,
    LocationOutOfRegion,
    NoFulfilmentMode,
    PhotoLimitReached,
    ReverificationRequired,
    StallExists,
    StallNotFound,
    ValueExceedsPlatformLimit,
)
from app.modules.stalls.models import (
    DeliveryFeeBand,
    District,
    Stall,
    StallHours,
    StallPhoto,
    StallStatus,
    StallTranslation,
    State,
)
from app.modules.tenancy.access import TenantContext
from app.modules.tenancy.models import Tenant, TenantStatus

# R1 serves Kerala only (SRS M01 validation). The polygon check replaces the box in R2.
KERALA_PIN = re.compile(r"^6[789]\d{4}$")
KERALA_BOUNDS = {"lat": (8.17, 12.80), "lng": (74.85, 77.42)}

# Fields verified by the super admin. Locked while under review or live (BR-M02-6).
VERIFIED_FIELDS = (
    "legal_name",
    "address_line1",
    "address_line2",
    "locality",
    "district_code",
    "pincode",
    "latitude",
    "longitude",
    "fssai_number",
)
LOCKED_TENANT_STATUSES = frozenset({TenantStatus.PENDING_APPROVAL, TenantStatus.ACTIVE})
MAX_SESSIONS_PER_DAY = 4


# ---------------------------------------------------------------- loading


def find_stall(ctx: TenantContext, *, lock: bool = False) -> Stall | None:
    query = select(Stall).where(Stall.tenant_id == ctx.tenant_id)
    if lock:
        query = query.with_for_update()
    return db.session.execute(query).scalars().first()


def get_stall(ctx: TenantContext, *, lock: bool = False) -> Stall:
    stall = find_stall(ctx, lock=lock)
    if stall is None:
        raise StallNotFound("Register your stall first.")
    return stall


def get_tenant(ctx: TenantContext, *, lock: bool = False) -> Tenant:
    query = select(Tenant).where(Tenant.id == ctx.tenant_id)
    if lock:
        query = query.with_for_update()
    return db.session.execute(query).scalar_one()


def resolve_district(code: str) -> District:
    district = db.session.execute(
        select(District)
        .join(State, State.id == District.state_id)
        .where(District.code == code, District.is_enabled.is_(True), State.is_enabled.is_(True))
    ).scalar_one_or_none()
    if district is None:
        raise ValidationFailed(details={"fields": {"district_code": ["Unknown district."]}})
    return district


def _check_region(pincode: str | None, lat: float | None, lng: float | None) -> None:
    problems: dict[str, list[str]] = {}
    if pincode is not None and not KERALA_PIN.match(pincode):
        problems["pincode"] = ["Kerala PIN codes start with 67, 68 or 69."]
    if lat is not None and lng is not None:
        lat_ok = KERALA_BOUNDS["lat"][0] <= lat <= KERALA_BOUNDS["lat"][1]
        lng_ok = KERALA_BOUNDS["lng"][0] <= lng <= KERALA_BOUNDS["lng"][1]
        if not (lat_ok and lng_ok):
            problems["latitude"] = ["The map location is outside Kerala."]
    if problems:
        raise LocationOutOfRegion(details={"fields": problems})


def _ascii_slug(value: str) -> str:
    text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def _unique_slug(name_en: str, locality: str) -> str:
    base = "-".join(p for p in (_ascii_slug(name_en), _ascii_slug(locality)) if p)[:60] or "stall"
    taken = set(db.session.execute(select(Stall.slug).where(Stall.slug.like(f"{base}%"))).scalars())
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def _unique_code(district: District) -> str:
    """Short stall code used in order numbers, e.g. EKM001."""
    prefix = district.code[:3]
    count = db.session.execute(
        select(func.count(Stall.id)).where(Stall.code.like(f"{prefix}%"))
    ).scalar_one()
    n = count + 1
    while db.session.execute(select(Stall.id).where(Stall.code == f"{prefix}{n:03d}")).first():
        n += 1
    return f"{prefix}{n:03d}"


def _set_translation(stall: Stall, locale: str, name: str | None, description: str | None):
    row = db.session.get(StallTranslation, (stall.id, locale))
    if name is None and locale != "en":
        if row is not None:
            db.session.delete(row)
        return
    if row is None:
        row = StallTranslation(stall_id=stall.id, locale=locale, display_name=name)
        db.session.add(row)
    if name is not None:
        row.display_name = name
    row.description = description


def translations(stall_id: int) -> dict[str, StallTranslation]:
    rows = db.session.execute(
        select(StallTranslation).where(StallTranslation.stall_id == stall_id)
    ).scalars()
    return {row.locale: row for row in rows}


def _audit(ctx: TenantContext, actor: User, action: str, stall: Stall, **kwargs) -> None:
    write_audit(
        action,
        entity_type="stall",
        entity_id=stall.id,
        entity_public_id=stall.public_id,
        tenant_id=ctx.tenant_id,
        actor_user_id=actor.id,
        actor_role=ctx.role_code,
        **kwargs,
    )


# ---------------------------------------------------------------- profile


def create_stall(ctx: TenantContext, actor: User, data: dict) -> Stall:
    """Register the tenant's stall (R1: one stall per tenant)."""
    tenant = get_tenant(ctx, lock=True)  # serialises concurrent create requests
    if tenant.status not in (TenantStatus.DRAFT, TenantStatus.CHANGES_REQUESTED):
        raise InvalidTransition("The stall can only be registered while the business is a draft.")
    if find_stall(ctx) is not None:
        raise StallExists()
    district = resolve_district(data["district_code"])
    _check_region(data["pincode"], data["latitude"], data["longitude"])
    tenant.legal_name = data["legal_name"]
    stall = Stall(
        tenant_id=ctx.tenant_id,
        code=_unique_code(district),
        slug=_unique_slug(data["display_name_en"], data["locality"]),
        status=StallStatus.DRAFT,
        contact_phone=data["contact_phone"],
        whatsapp_phone=data.get("whatsapp_phone"),
        address_line1=data["address_line1"],
        address_line2=data.get("address_line2"),
        landmark=data.get("landmark"),
        locality=data["locality"],
        district_id=district.id,
        pincode=data["pincode"],
        location=GeoPoint(round(data["latitude"], 6), round(data["longitude"], 6)),
        fssai_number=data.get("fssai_number"),
        gstin=data.get("gstin"),
    )
    db.session.add(stall)
    try:
        db.session.flush()
    except IntegrityError as exc:  # code/slug race with another registration
        db.session.rollback()
        raise Conflict("Please retry the registration.") from exc
    _set_translation(stall, "en", data["display_name_en"], data.get("description_en"))
    _set_translation(stall, "ml", data.get("display_name_ml"), data.get("description_ml"))
    _audit(ctx, actor, "stall.created", stall, after={"code": stall.code, "slug": stall.slug})
    db.session.commit()
    return stall


def _current_values(stall: Stall, tenant: Tenant, district: District) -> dict:
    return {
        "legal_name": tenant.legal_name,
        "address_line1": stall.address_line1,
        "address_line2": stall.address_line2,
        "locality": stall.locality,
        "district_code": district.code,
        "pincode": stall.pincode,
        "latitude": stall.location.lat,
        "longitude": stall.location.lng,
        "fssai_number": stall.fssai_number,
    }


def update_stall(ctx: TenantContext, actor: User, data: dict) -> Stall:
    tenant = get_tenant(ctx, lock=True)
    stall = get_stall(ctx, lock=True)
    district = db.session.get(District, stall.district_id)
    current = _current_values(stall, tenant, district)
    if "latitude" in data:
        data["latitude"], data["longitude"] = (
            round(data["latitude"], 6),
            round(data["longitude"], 6),
        )
    changed_verified = [f for f in VERIFIED_FIELDS if f in data and data[f] != current[f]]
    if changed_verified and tenant.status in LOCKED_TENANT_STATUSES:
        raise ReverificationRequired(details={"fields": changed_verified})

    if "district_code" in data:
        district = resolve_district(data["district_code"])
        stall.district_id = district.id
    _check_region(data.get("pincode"), data.get("latitude"), data.get("longitude"))
    if "legal_name" in data:
        tenant.legal_name = data["legal_name"]
    simple = (
        "contact_phone",
        "whatsapp_phone",
        "address_line1",
        "address_line2",
        "landmark",
        "locality",
        "pincode",
        "fssai_number",
        "gstin",
    )
    before = {}
    for field in simple:
        if field in data and getattr(stall, field) != data[field]:
            before[field] = getattr(stall, field)
            setattr(stall, field, data[field])
    if "latitude" in data:
        stall.location = GeoPoint(data["latitude"], data["longitude"])

    existing = translations(stall.id)
    for locale in ("en", "ml"):
        name_key, desc_key = f"display_name_{locale}", f"description_{locale}"
        if name_key in data or desc_key in data:
            row = existing.get(locale)
            _set_translation(
                stall,
                locale,
                data.get(name_key, row.display_name if row else None),
                data.get(desc_key, row.description if row else None),
            )
    _audit(
        ctx,
        actor,
        "stall.profile_updated",
        stall,
        before=_jsonable(before),
        after={"fields": sorted(data)},
    )
    db.session.commit()
    return stall


def _jsonable(values: dict) -> dict:
    return {k: (str(v) if isinstance(v, Decimal | datetime) else v) for k, v in values.items()}


# ---------------------------------------------------------------- hours


def replace_hours(ctx: TenantContext, actor: User, sessions: list[dict]) -> list[StallHours]:
    by_day: dict[int, list[dict]] = {}
    for session in sessions:
        by_day.setdefault(session["day_of_week"], []).append(session)
    for day, items in by_day.items():
        if len(items) > MAX_SESSIONS_PER_DAY:
            raise HoursOverlap(
                f"At most {MAX_SESSIONS_PER_DAY} sessions per day.", details={"day_of_week": day}
            )
        items.sort(key=lambda s: s["opens_at"])
        for earlier, later in itertools.pairwise(items):
            if later["opens_at"] < earlier["closes_at"]:
                raise HoursOverlap(details={"day_of_week": day})

    stall = get_stall(ctx, lock=True)
    db.session.execute(
        delete(StallHours).where(
            StallHours.tenant_id == ctx.tenant_id, StallHours.stall_id == stall.id
        )
    )
    rows = [
        StallHours(
            tenant_id=ctx.tenant_id,
            stall_id=stall.id,
            day_of_week=s["day_of_week"],
            opens_at=s["opens_at"],
            closes_at=s["closes_at"],
        )
        for day in sorted(by_day)
        for s in by_day[day]
    ]
    db.session.add_all(rows)
    _audit(ctx, actor, "stall.hours_updated", stall, after={"sessions": len(rows)})
    db.session.commit()
    return rows


# ---------------------------------------------------------------- fulfilment


def _validate_bands(bands: list[dict], radius_m: int) -> None:
    if not bands:
        raise FeeBandsInvalid("Add at least one delivery fee band.", details={"index": 0})
    ordered = sorted(bands, key=lambda b: b["from_m"])
    expected_from = 0
    for index, band in enumerate(ordered):
        if band["to_m"] <= band["from_m"]:
            raise FeeBandsInvalid(details={"index": index, "problem": "EMPTY_BAND"})
        if band["from_m"] != expected_from:
            problem = "GAP" if band["from_m"] > expected_from else "OVERLAP"
            raise FeeBandsInvalid(details={"index": index, "problem": problem})
        expected_from = band["to_m"]
    if expected_from < radius_m:
        raise FeeBandsInvalid(
            details={"index": len(ordered) - 1, "problem": "DOES_NOT_COVER_RADIUS"}
        )


def set_fulfilment(ctx: TenantContext, actor: User, data: dict) -> Stall:
    limit = current_app.config["MAX_DELIVERY_RADIUS_M"]
    if data["delivery_radius_m"] > limit:
        raise ValueExceedsPlatformLimit(details={"field": "delivery_radius_m", "max": limit})
    bands = data["fee_bands"]
    if data["delivery_enabled"]:
        _validate_bands(bands, data["delivery_radius_m"])
    stall = get_stall(ctx, lock=True)
    if (
        stall.status == StallStatus.ACTIVE
        and not data["pickup_enabled"]
        and not data["delivery_enabled"]
    ):
        raise NoFulfilmentMode()

    before = {
        "pickup_enabled": stall.pickup_enabled,
        "delivery_enabled": stall.delivery_enabled,
        "delivery_radius_m": stall.delivery_radius_m,
    }
    stall.pickup_enabled = data["pickup_enabled"]
    stall.delivery_enabled = data["delivery_enabled"]
    stall.delivery_radius_m = data["delivery_radius_m"]
    stall.min_order_pickup = data["min_order_pickup"]
    stall.min_order_delivery = data["min_order_delivery"]
    stall.free_delivery_threshold = data["free_delivery_threshold"]
    db.session.execute(
        delete(DeliveryFeeBand).where(
            DeliveryFeeBand.tenant_id == ctx.tenant_id, DeliveryFeeBand.stall_id == stall.id
        )
    )
    for band in sorted(bands, key=lambda b: b["from_m"]):
        db.session.add(
            DeliveryFeeBand(
                tenant_id=ctx.tenant_id,
                stall_id=stall.id,
                from_m=band["from_m"],
                to_m=band["to_m"],
                fee=band["fee"],
            )
        )
    _audit(
        ctx,
        actor,
        "stall.fulfilment_updated",
        stall,
        before=before,
        after={
            "pickup_enabled": stall.pickup_enabled,
            "delivery_enabled": stall.delivery_enabled,
            "delivery_radius_m": stall.delivery_radius_m,
            "fee_bands": len(bands),
        },
    )
    db.session.commit()
    return stall


# ---------------------------------------------------------------- photos


def gallery(stall_id: int) -> list[tuple[StallPhoto, Media]]:
    return list(
        db.session.execute(
            select(StallPhoto, Media)
            .join(Media, Media.id == StallPhoto.media_id)
            .where(StallPhoto.stall_id == stall_id)
            .order_by(StallPhoto.sort_order, StallPhoto.id)
        ).all()
    )


def add_photo(ctx: TenantContext, actor: User, data: bytes, kind: str) -> Media:
    stall = get_stall(ctx, lock=True)
    old_cover_key = None
    if kind == "gallery":
        photos = gallery(stall.id)
        if len(photos) >= current_app.config["MAX_GALLERY_PHOTOS"]:
            raise PhotoLimitReached(details={"max": current_app.config["MAX_GALLERY_PHOTOS"]})
    media = store_tenant_image(ctx, actor, data, folder="stalls")
    try:
        if kind == "cover":
            old_cover = (
                db.session.get(Media, stall.cover_media_id) if stall.cover_media_id else None
            )
            stall.cover_media_id = media.id
            if old_cover is not None:
                old_cover_key = old_cover.storage_key
                db.session.flush()
                db.session.delete(old_cover)
        else:
            next_order = (max((p.sort_order for p, _ in gallery(stall.id)), default=0)) + 1
            db.session.add(
                StallPhoto(
                    tenant_id=ctx.tenant_id,
                    stall_id=stall.id,
                    media_id=media.id,
                    sort_order=next_order,
                )
            )
        _audit(
            ctx,
            actor,
            "stall.photo_added",
            stall,
            after={"kind": kind, "media": media.public_id},
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        get_storage().delete(media.storage_key)
        raise
    if old_cover_key:
        get_storage().delete(old_cover_key)
    return media


def delete_photo(ctx: TenantContext, actor: User, media_public_id: str) -> None:
    stall = get_stall(ctx, lock=True)
    media = db.session.execute(
        select(Media).where(Media.public_id == media_public_id, Media.tenant_id == ctx.tenant_id)
    ).scalar_one_or_none()
    in_gallery = db.session.execute(
        select(StallPhoto.id).where(
            StallPhoto.stall_id == stall.id, StallPhoto.media_id == (media.id if media else None)
        )
    ).first()
    if media is None or (stall.cover_media_id != media.id and in_gallery is None):
        raise NotFound("Photo not found.")
    if stall.cover_media_id == media.id:
        stall.cover_media_id = None
    db.session.execute(
        delete(StallPhoto).where(
            StallPhoto.tenant_id == ctx.tenant_id, StallPhoto.media_id == media.id
        )
    )
    db.session.flush()
    key = media.storage_key
    db.session.delete(media)
    _audit(ctx, actor, "stall.photo_removed", stall, before={"media": media_public_id})
    db.session.commit()
    get_storage().delete(key)


# ---------------------------------------------------------------- owner status switch


def set_stall_status(ctx: TenantContext, actor: User, status: str) -> Stall:
    """Owner takes an approved stall offline (INACTIVE) or back online (ACTIVE)."""
    tenant = get_tenant(ctx, lock=True)
    stall = get_stall(ctx, lock=True)
    if tenant.status != TenantStatus.ACTIVE or stall.status not in (
        StallStatus.ACTIVE,
        StallStatus.INACTIVE,
    ):
        raise InvalidTransition("The stall can be switched on or off only after approval.")
    if status == StallStatus.ACTIVE and not (stall.pickup_enabled or stall.delivery_enabled):
        raise NoFulfilmentMode()
    before = stall.status
    stall.status = status
    _audit(
        ctx,
        actor,
        "stall.status_changed",
        stall,
        before={"status": before},
        after={"status": status},
    )
    db.session.commit()
    return stall
