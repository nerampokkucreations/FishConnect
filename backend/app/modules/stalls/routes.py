"""/api/v1/stall/... endpoints for the stall's own staff. The stall is always the one of the
server-resolved tenant (see tenancy.access); no stall or tenant ID is taken from the client."""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify, make_response, request

from app.core.validation import validate_json
from app.modules.auth.access import current_user
from app.modules.images.services import media_url, read_upload
from app.modules.stalls import onboarding, services
from app.modules.stalls.schemas import (
    FulfilmentSchema,
    HoursSchema,
    PhotoKindSchema,
    StallProfileSchema,
    StallStatusSchema,
)
from app.modules.stalls.serializers import iso, stall_payload
from app.modules.tenancy.access import (
    current_tenant,
    require_tenant_owner,
    require_tenant_permission,
    tenant_member_required,
)

bp = Blueprint("stall_profile", __name__, url_prefix="/stall")

PROFILE = "stall.profile.manage"
SETTINGS = "stall.settings.manage"


def _is_public(tenant, stall) -> bool:
    return bool(stall and tenant.status == "ACTIVE" and stall.status == "ACTIVE")


def _overview():
    ctx = current_tenant()
    tenant = services.get_tenant(ctx)
    stall = services.find_stall(ctx)
    decision = onboarding.last_decision(tenant.id)
    return {
        "tenant": {
            "id": tenant.public_id,
            "legal_name": tenant.legal_name,
            "status": tenant.status,
            "submitted_at": iso(tenant.submitted_at),
            "approved_at": iso(tenant.approved_at),
            "resubmit_available_at": iso(onboarding.resubmit_available_at(tenant)),
            "last_decision": (
                {
                    "status": decision.to_status,
                    "reason_code": decision.reason_code,
                    "note": decision.note,
                    "at": iso(decision.created_at),
                }
                if decision
                else None
            ),
        },
        "stall": stall_payload(stall, include_private=True) if stall else None,
        "checklist": onboarding.checklist(tenant),
        "is_public": _is_public(tenant, stall),
    }


@bp.get("/profile")
@tenant_member_required
def get_profile():
    return jsonify(_overview())


@bp.post("/profile")
@require_tenant_owner
@validate_json(StallProfileSchema)
def create_profile(body):
    services.create_stall(current_tenant(), current_user(), body)
    return jsonify(_overview()), 201


@bp.patch("/profile")
@require_tenant_permission(PROFILE)
@validate_json(StallProfileSchema, partial=True)
def update_profile(body):
    services.update_stall(current_tenant(), current_user(), body)
    return jsonify(_overview())


@bp.put("/hours")
@require_tenant_permission(PROFILE)
@validate_json(HoursSchema)
def put_hours(body):
    services.replace_hours(current_tenant(), current_user(), body["sessions"])
    return jsonify(_overview())


@bp.put("/fulfilment")
@require_tenant_permission(SETTINGS)
@validate_json(FulfilmentSchema)
def put_fulfilment(body):
    services.set_fulfilment(current_tenant(), current_user(), body)
    return jsonify(_overview())


@bp.post("/photos")
@require_tenant_permission(PROFILE)
def upload_photo():
    # Allow image-sized bodies on this endpoint only (the API default is 1 MiB).
    request.max_content_length = current_app.config["MAX_IMAGE_BYTES"] + 64 * 1024
    options = PhotoKindSchema().load(request.form.to_dict())
    data = read_upload(request.files.get("file"))
    media = services.add_photo(current_tenant(), current_user(), data, options["kind"])
    return jsonify(
        {
            "photo": {
                "id": media.public_id,
                "url": media_url(media.public_id),
                "kind": options["kind"],
                "width": media.width,
                "height": media.height,
            }
        }
    ), 201


@bp.delete("/photos/<media_id>")
@require_tenant_permission(PROFILE)
def delete_photo(media_id):
    services.delete_photo(current_tenant(), current_user(), media_id)
    return make_response("", 204)


@bp.post("/status")
@require_tenant_permission(SETTINGS)
@validate_json(StallStatusSchema)
def set_status(body):
    services.set_stall_status(current_tenant(), current_user(), body["status"])
    return jsonify(_overview())


@bp.post("/submit")
@require_tenant_owner
def submit():
    onboarding.submit_for_approval(current_tenant(), current_user())
    return jsonify(_overview())
