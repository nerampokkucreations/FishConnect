"""GET /api/v1/media/<id>: images of customer-visible stalls and species-master images are
public; any other image (including product photos, until products go online with daily prices)
is served only to active members of the owning tenant. Everyone else gets 404 (existence is not
revealed)."""

from __future__ import annotations

from flask import Blueprint, request, send_file
from sqlalchemy import select

from app.core.errors import APIError, NotFound
from app.core.ids import is_ulid
from app.extensions import db
from app.modules.auth.access import current_user
from app.modules.auth.tokens import ACCESS_COOKIE
from app.modules.catalog.master import species_is_public_image
from app.modules.images.models import Media
from app.modules.images.storage import get_storage
from app.modules.stalls.public import media_is_public
from app.modules.tenancy.models import MembershipStatus, TenantMembership

bp = Blueprint("images", __name__, url_prefix="/media")


def _is_member(tenant_id: int | None) -> bool:
    if tenant_id is None or not request.cookies.get(ACCESS_COOKIE):
        return False
    try:
        user = current_user()
    except APIError:
        return False
    return (
        db.session.execute(
            select(TenantMembership.id).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.user_id == user.id,
                TenantMembership.status == MembershipStatus.ACTIVE,
            )
        ).first()
        is not None
    )


@bp.get("/<public_id>")
def get_media(public_id):
    if not is_ulid(public_id):
        raise NotFound()
    media = db.session.execute(
        select(Media).where(Media.public_id == public_id)
    ).scalar_one_or_none()
    if media is None:
        raise NotFound()
    if media.tenant_id is None:
        public = species_is_public_image(media.id)  # platform master-data images
    else:
        public = media_is_public(media.id)
    if not public and not _is_member(media.tenant_id):
        raise NotFound()
    storage = get_storage()
    if not storage.exists(media.storage_key):
        raise NotFound()
    response = send_file(storage.path(media.storage_key), mimetype=media.content_type)
    response.headers["Cache-Control"] = "public, max-age=86400" if public else "private, no-store"
    return response
