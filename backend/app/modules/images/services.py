"""Store tenant images. Files are written before the DB row; on failure the file is removed."""

from __future__ import annotations

from flask import current_app
from werkzeug.datastructures import FileStorage

from app.core.ids import new_ulid
from app.extensions import db
from app.modules.auth.models import User
from app.modules.images.models import Media
from app.modules.images.processing import OUTPUT_CONTENT_TYPE, UploadInvalid, normalize_image
from app.modules.images.storage import get_storage
from app.modules.tenancy.access import TenantContext


def media_url(public_id: str | None) -> str | None:
    if not public_id:
        return None
    return f"{current_app.config['API_V1_PREFIX']}/media/{public_id}"


def read_upload(file: FileStorage | None) -> bytes:
    if file is None:
        raise UploadInvalid("Attach the image as the 'file' form field.")
    limit = current_app.config["MAX_IMAGE_BYTES"]
    data = file.stream.read(limit + 1)
    if len(data) > limit:
        raise UploadInvalid(
            f"The image is larger than {limit // (1024 * 1024)} MB.",
            details={"max_bytes": limit},
        )
    return data


def store_tenant_image(ctx: TenantContext, actor: User, data: bytes, *, folder: str) -> Media:
    """Normalise and store an image owned by the tenant. The caller commits."""
    return _store(
        actor, data, tenant_id=ctx.tenant_id, prefix=f"tenants/{ctx.tenant_public_id}/{folder}"
    )


def store_platform_image(actor: User, data: bytes, *, folder: str) -> Media:
    """Normalise and store a platform image (master data, ``tenant_id`` NULL). The caller
    commits."""
    return _store(actor, data, tenant_id=None, prefix=f"platform/{folder}")


def _store(actor: User, data: bytes, *, tenant_id: int | None, prefix: str) -> Media:
    webp, width, height = normalize_image(data, max_side=current_app.config["MAX_IMAGE_SIDE_PX"])
    public_id = new_ulid()
    key = f"{prefix}/{public_id}.webp"
    storage = get_storage()
    storage.save(key, webp)
    try:
        media = Media(
            public_id=public_id,
            tenant_id=tenant_id,
            storage_key=key,
            content_type=OUTPUT_CONTENT_TYPE,
            size_bytes=len(webp),
            width=width,
            height=height,
            uploaded_by=actor.id,
        )
        db.session.add(media)
        db.session.flush()
    except Exception:
        storage.delete(key)
        raise
    return media
