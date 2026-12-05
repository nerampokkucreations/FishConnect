"""JSON shapes for stalls. Internal integer IDs and tenant IDs are never exposed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy import select

from app.extensions import db
from app.modules.images.models import Media
from app.modules.images.services import media_url
from app.modules.stalls.models import DeliveryFeeBand, District, Stall, StallHours
from app.modules.stalls.services import gallery, translations

IST = timezone(timedelta(hours=5, minutes=30), "IST")  # India has no DST


def iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def district_payload(district: District) -> dict:
    return {"code": district.code, "name_en": district.name_en, "name_ml": district.name_ml}


def hours_rows(stall_id: int) -> list[StallHours]:
    return list(
        db.session.execute(
            select(StallHours)
            .where(StallHours.stall_id == stall_id)
            .order_by(StallHours.day_of_week, StallHours.opens_at)
        ).scalars()
    )


def hours_payload(rows: list[StallHours]) -> list[dict]:
    return [
        {
            "day_of_week": r.day_of_week,
            "opens_at": r.opens_at.strftime("%H:%M"),
            "closes_at": r.closes_at.strftime("%H:%M"),
        }
        for r in rows
    ]


def is_open_now(rows: list[StallHours], now_utc: datetime | None = None) -> bool:
    """BR-M02-1 (hours only; manual override and closure dates arrive with ordering)."""
    now = (now_utc or datetime.now(UTC)).astimezone(IST)
    day, clock = now.isoweekday(), now.time().replace(tzinfo=None)
    return any(r.day_of_week == day and r.opens_at <= clock < r.closes_at for r in rows)


def fulfilment_payload(stall: Stall) -> dict:
    bands = db.session.execute(
        select(DeliveryFeeBand)
        .where(DeliveryFeeBand.stall_id == stall.id)
        .order_by(DeliveryFeeBand.from_m)
    ).scalars()
    return {
        "pickup_enabled": stall.pickup_enabled,
        "delivery_enabled": stall.delivery_enabled,
        "delivery_radius_m": stall.delivery_radius_m,
        "min_order_pickup": str(stall.min_order_pickup),
        "min_order_delivery": str(stall.min_order_delivery),
        "free_delivery_threshold": (
            str(stall.free_delivery_threshold)
            if stall.free_delivery_threshold is not None
            else None
        ),
        "fee_bands": [{"from_m": b.from_m, "to_m": b.to_m, "fee": str(b.fee)} for b in bands],
    }


def photos_payload(stall: Stall) -> dict:
    cover = db.session.get(Media, stall.cover_media_id) if stall.cover_media_id else None
    return {
        "cover": _photo(cover) if cover else None,
        "gallery": [_photo(media) for _, media in gallery(stall.id)],
    }


def _photo(media: Media) -> dict:
    return {
        "id": media.public_id,
        "url": media_url(media.public_id),
        "width": media.width,
        "height": media.height,
    }


def names_payload(stall: Stall) -> dict:
    tr = translations(stall.id)
    return {
        "display_name": {loc: tr[loc].display_name for loc in ("en", "ml") if loc in tr},
        "description": {
            loc: tr[loc].description for loc in ("en", "ml") if loc in tr and tr[loc].description
        },
    }


def stall_payload(stall: Stall, *, include_private: bool) -> dict:
    district = db.session.get(District, stall.district_id)
    rows = hours_rows(stall.id)
    payload = {
        "id": stall.public_id,
        "slug": stall.slug,
        **names_payload(stall),
        "contact_phone": stall.contact_phone,
        "whatsapp_phone": stall.whatsapp_phone,
        "address": {
            "line1": stall.address_line1,
            "line2": stall.address_line2,
            "landmark": stall.landmark,
            "locality": stall.locality,
            "district": district_payload(district),
            "pincode": stall.pincode,
        },
        "location": {"latitude": stall.location.lat, "longitude": stall.location.lng},
        "fssai_number": stall.fssai_number,
        "photos": photos_payload(stall),
        "hours": hours_payload(rows),
        "is_open_now": is_open_now(rows),
        "fulfilment": fulfilment_payload(stall),
    }
    if include_private:
        payload.update(
            {
                "code": stall.code,
                "status": stall.status,
                "gstin": stall.gstin,
                "created_at": iso(stall.created_at),
                "updated_at": iso(stall.updated_at),
            }
        )
    return payload
