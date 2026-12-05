"""Submission, super-admin review, visibility and stall states (M01 F3-F7, BR-M01-2/3)."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.time import utcnow
from app.extensions import db
from app.modules.platform.models import AuditLog, OutboxMessage
from app.modules.tenancy.models import TenantStatusHistory
from tests.helpers import code, employee_session, register_owner
from tests.stall_helpers import (
    admin_client,
    build_ready_stall,
    image_bytes,
    profile_payload,
    submit_and_approve,
    upload,
    verified_owner,
)

pytestmark = pytest.mark.db

PROFILE = "/api/v1/stall/profile"
SUBMIT = "/api/v1/stall/submit"


@pytest.fixture
def owner(api, db_app):
    verified_owner(api, db_app)
    return api


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


def _admin_url(owner, action=""):
    return f"/api/v1/admin/tenants/{owner.tenant_id}{'/' + action if action else ''}"


def _public_slugs(client) -> list[str]:
    return [s["slug"] for s in client.get("/api/v1/stalls").get_json()["stalls"]]


# ---------------------------------------------------------------- submission


def test_submission_requires_verified_email(api, db_app):
    register_owner(api)  # email not verified
    build_ready_stall(api)
    response = api.post(SUBMIT)
    assert response.status_code == 422 and code(response) == "EMAIL_NOT_VERIFIED"


def test_submission_lists_missing_items(owner):
    owner.post(PROFILE, profile_payload(fssai_number=None))
    response = owner.post(SUBMIT)  # AC-M01-2
    assert response.status_code == 422 and code(response) == "SUBMISSION_INCOMPLETE"
    missing = {m["key"] for m in response.get_json()["error"]["details"]["missing"]}
    assert missing == {"opening_hours", "cover_photo", "fssai_number", "active_product"}
    no_stall = owner.request("PATCH", PROFILE, json={"fssai_number": "11223344556677"})
    assert no_stall.status_code == 200


def test_submission_needs_an_active_product(owner):
    """BR-M01-5: at least one active product; a deactivated one doesn't count."""
    build_ready_stall(owner)
    product = owner.get("/api/v1/stall/products").get_json()["products"][0]
    owner.post(f"/api/v1/stall/products/{product['id']}/deactivate")
    response = owner.post(SUBMIT)
    assert code(response) == "SUBMISSION_INCOMPLETE"
    missing = [m["key"] for m in response.get_json()["error"]["details"]["missing"]]
    assert missing == ["active_product"]
    owner.post(f"/api/v1/stall/products/{product['id']}/activate")
    assert owner.post(SUBMIT).get_json()["tenant"]["status"] == "PENDING_APPROVAL"


def test_submission_without_a_stall(owner):
    response = owner.post(SUBMIT)
    missing = {m["key"] for m in response.get_json()["error"]["details"]["missing"]}
    assert "stall_profile" in missing


def test_submit_is_idempotent_and_locks_verified_fields(owner, make_api):
    build_ready_stall(owner)
    first = owner.post(SUBMIT)
    assert first.status_code == 200
    assert first.get_json()["tenant"]["status"] == "PENDING_APPROVAL"
    again = owner.post(SUBMIT)  # ALREADY_SUBMITTED: show the current status
    assert again.status_code == 200 and again.get_json()["tenant"]["status"] == "PENDING_APPROVAL"

    locked = owner.request("PATCH", PROFILE, json={"fssai_number": "99887766554433"})
    assert locked.status_code == 422 and code(locked) == "REVERIFICATION_REQUIRED"
    assert locked.get_json()["error"]["details"]["fields"] == ["fssai_number"]
    moved = owner.request("PATCH", PROFILE, json={"latitude": 10.0, "longitude": 76.3})
    assert code(moved) == "REVERIFICATION_REQUIRED"
    same_value = owner.request("PATCH", PROFILE, json={"fssai_number": "11223344556677"})
    assert same_value.status_code == 200  # unchanged verified values are fine
    cosmetic = owner.request("PATCH", PROFILE, json={"description_en": "Now with prawns"})
    assert cosmetic.status_code == 200
    assert _public_slugs(make_api()) == []  # still hidden while pending


# ---------------------------------------------------------------- admin review


def test_review_queue_and_detail_are_super_admin_only(owner, admin, make_api, db_app):
    build_ready_stall(owner)
    owner.post(SUBMIT)
    other = make_api()
    verified_owner(other, db_app, 2)  # a draft business: not in the queue

    queue = admin.get("/api/v1/admin/tenants").get_json()["tenants"]
    assert [t["id"] for t in queue] == [owner.tenant_id]
    assert queue[0]["owner"]["email_verified"] is True
    detail = admin.get(_admin_url(owner)).get_json()["tenant"]
    assert detail["stall"]["fssai_number"] == "11223344556677"
    assert detail["stall"]["photos"]["cover"] is not None
    assert all(item["done"] for item in detail["checklist"])
    assert [h["to_status"] for h in detail["history"]] == ["PENDING_APPROVAL"]
    drafts = admin.get("/api/v1/admin/tenants?status=DRAFT").get_json()["tenants"]
    assert [t["id"] for t in drafts] == [other.tenant_id]

    for client in (owner, other):
        assert client.get("/api/v1/admin/tenants").status_code == 403
        assert client.post(_admin_url(owner, "approve"), {}).status_code == 403
    assert admin.get("/api/v1/admin/tenants/01JABCDEFGHJKMNPQRSTVWXYZ0").status_code == 404


def test_approval_makes_the_stall_public(owner, admin, make_api, db_app):
    build_ready_stall(owner)
    result = submit_and_approve(owner, admin)  # AC-M01-3
    assert result["tenant"]["status"] == "ACTIVE"
    assert result["tenant"]["stall"]["status"] == "ACTIVE"

    overview = owner.get(PROFILE).get_json()
    assert overview["is_public"] is True and overview["tenant"]["approved_at"]
    anonymous = make_api()
    slug = overview["stall"]["slug"]
    assert _public_slugs(anonymous) == [slug]
    detail = anonymous.get(f"/api/v1/stalls/{slug}")
    assert detail.status_code == 200
    stall = detail.get_json()["stall"]
    assert "code" not in stall and "gstin" not in stall and "status" not in stall
    assert stall["is_open_now"] is True
    cover = anonymous.get(stall["photos"]["cover"]["url"])
    assert cover.status_code == 200 and cover.headers["Cache-Control"].startswith("public")
    cover.close()

    with db_app.app_context():
        email = db.session.execute(
            select(OutboxMessage).where(OutboxMessage.template_code == "tenant.active")
        ).scalar_one()
        assert email.recipient == "owner1@example.com"
        history = db.session.execute(select(TenantStatusHistory)).scalars().all()
        assert [(h.from_status, h.to_status) for h in history] == [
            ("DRAFT", "PENDING_APPROVAL"),
            ("PENDING_APPROVAL", "ACTIVE"),
        ]
        assert history[1].note == "Visited"
        actions = db.session.execute(select(AuditLog.action)).scalars().all()
        assert actions.count("tenant.status_changed") == 2


def test_rejection_and_resubmission_cooldown(owner, admin, db_app):
    build_ready_stall(owner)
    owner.post(SUBMIT)
    bad = admin.post(_admin_url(owner, "reject"), {"reason_code": "BECAUSE", "note": "x" * 5})
    assert bad.status_code == 400
    no_note = admin.post(_admin_url(owner, "reject"), {"reason_code": "INVALID_FSSAI"})
    assert no_note.status_code == 400
    response = admin.post(
        _admin_url(owner, "reject"),
        {"reason_code": "INVALID_FSSAI", "note": "The FSSAI number does not match the licence."},
    )
    assert response.status_code == 200

    overview = owner.get(PROFILE).get_json()
    assert overview["tenant"]["status"] == "REJECTED"
    assert overview["tenant"]["last_decision"]["reason_code"] == "INVALID_FSSAI"
    assert overview["tenant"]["resubmit_available_at"]
    # a rejected owner can still fix the profile, including verified fields
    fixed = owner.request("PATCH", PROFILE, json={"fssai_number": "22334455667788"})
    assert fixed.status_code == 200
    too_soon = owner.post(SUBMIT)
    assert too_soon.status_code == 422 and code(too_soon) == "RESUBMIT_TOO_SOON"

    with db_app.app_context():
        db.session.query(TenantStatusHistory).filter_by(to_status="REJECTED").update(
            {"created_at": utcnow() - timedelta(days=8)}, synchronize_session=False
        )
        db.session.commit()
    assert owner.post(SUBMIT).get_json()["tenant"]["status"] == "PENDING_APPROVAL"


def test_changes_requested_flow(owner, admin):
    build_ready_stall(owner)
    owner.post(SUBMIT)
    response = admin.post(
        _admin_url(owner, "request-changes"), {"note": "Move the map pin to the market gate."}
    )
    assert response.get_json()["tenant"]["status"] == "CHANGES_REQUESTED"
    overview = owner.get(PROFILE).get_json()
    assert overview["tenant"]["last_decision"]["note"] == "Move the map pin to the market gate."
    moved = owner.request("PATCH", PROFILE, json={"latitude": 9.9820, "longitude": 76.3001})
    assert moved.status_code == 200
    assert owner.post(SUBMIT).get_json()["tenant"]["status"] == "PENDING_APPROVAL"
    assert admin.post(_admin_url(owner, "approve"), {}).status_code == 200


def test_invalid_admin_transitions(owner, admin):
    owner.post(PROFILE, profile_payload())
    draft_approve = admin.post(_admin_url(owner, "approve"), {})
    assert draft_approve.status_code == 409 and code(draft_approve) == "INVALID_TRANSITION"
    suspend_draft = admin.post(
        _admin_url(owner, "suspend"), {"reason_code": "FRAUD_SUSPECTED", "note": "Reports"}
    )
    assert code(suspend_draft) == "INVALID_TRANSITION"


def test_approval_rechecks_completeness(owner, admin):
    build_ready_stall(owner)
    owner.post(SUBMIT)
    cover = owner.get(PROFILE).get_json()["stall"]["photos"]["cover"]["id"]
    assert owner.request("DELETE", f"/api/v1/stall/photos/{cover}").status_code == 204
    response = admin.post(_admin_url(owner, "approve"), {})
    assert response.status_code == 422 and code(response) == "SUBMISSION_INCOMPLETE"


# ---------------------------------------------------------------- states after approval


def test_suspension_hides_stall_and_makes_it_read_only(owner, admin, make_api):
    build_ready_stall(owner)
    submit_and_approve(owner, admin)
    stall = owner.get(PROFILE).get_json()["stall"]
    cover_url = stall["photos"]["cover"]["url"]
    response = admin.post(
        _admin_url(owner, "suspend"),
        {"reason_code": "FOOD_SAFETY", "note": "Inspection pending."},
    )
    assert response.get_json()["tenant"]["status"] == "SUSPENDED"

    anonymous = make_api()
    assert _public_slugs(anonymous) == []
    assert anonymous.get(f"/api/v1/stalls/{stall['slug']}").status_code == 404
    assert anonymous.get(cover_url).status_code == 404
    # BR-M01-7: staff keep read access, but can't change anything
    assert owner.get(PROFILE).status_code == 200
    blocked = owner.request("PATCH", PROFILE, json={"description_en": "x"})
    assert blocked.status_code == 403 and code(blocked) == "TENANT_SUSPENDED"
    assert code(owner.post(SUBMIT)) == "TENANT_SUSPENDED"

    admin.post(_admin_url(owner, "reactivate"), {"note": "Inspection passed."})
    assert _public_slugs(anonymous) == [stall["slug"]]


def test_owner_can_take_the_stall_offline(owner, admin, make_api):
    build_ready_stall(owner)
    before_approval = owner.post("/api/v1/stall/status", {"status": "INACTIVE"})
    assert before_approval.status_code == 409 and code(before_approval) == "INVALID_TRANSITION"
    submit_and_approve(owner, admin)
    anonymous = make_api()

    off = owner.post("/api/v1/stall/status", {"status": "INACTIVE"})
    assert off.get_json()["stall"]["status"] == "INACTIVE" and off.get_json()["is_public"] is False
    assert _public_slugs(anonymous) == []
    on = owner.post("/api/v1/stall/status", {"status": "ACTIVE"})
    assert on.get_json()["is_public"] is True
    assert len(_public_slugs(anonymous)) == 1
    assert owner.post("/api/v1/stall/status", {"status": "SUSPENDED"}).status_code == 400

    staff, _ = employee_session(make_api, owner, ["stall.profile.manage"])
    assert staff.post("/api/v1/stall/status", {"status": "INACTIVE"}).status_code == 403


def test_active_stall_must_keep_a_fulfilment_mode(owner, admin):
    build_ready_stall(owner)
    submit_and_approve(owner, admin)
    response = owner.put(
        "/api/v1/stall/fulfilment",
        {"pickup_enabled": False, "delivery_enabled": False, "delivery_radius_m": 3000},
    )
    assert response.status_code == 422 and code(response) == "NO_FULFILMENT_MODE"


def test_active_stall_verified_fields_need_reverification(owner, admin):
    build_ready_stall(owner)
    submit_and_approve(owner, admin)
    response = owner.request("PATCH", PROFILE, json={"legal_name": "Another Business"})
    assert code(response) == "REVERIFICATION_REQUIRED"
    photo = upload(owner, image_bytes())
    assert photo.status_code == 201  # photos, hours, contact remain editable
