"""/api/v1/auth endpoints."""

from __future__ import annotations

from flask import Blueprint, jsonify, make_response, request

from app.core.rate_limit import limiter
from app.core.validation import validate_json
from app.modules.auth import services
from app.modules.auth.access import (
    csrf_exempt,
    current_identity,
    current_user,
    customer_required,
    login_required,
)
from app.modules.auth.models import PlatformRole, User
from app.modules.auth.schemas import (
    BecomeOwnerSchema,
    ChangePasswordSchema,
    ForgotPasswordSchema,
    LoginSchema,
    RegisterCustomerSchema,
    RegisterOwnerSchema,
    ResetPasswordSchema,
    TokenSchema,
)
from app.modules.auth.services import ClientInfo
from app.modules.auth.tokens import (
    ACCESS_COOKIE,
    CSRF_HEADER,
    REFRESH_COOKIE,
    IssuedSession,
    clear_auth_cookies,
    set_auth_cookies,
)
from app.modules.tenancy.access import memberships_for

bp = Blueprint("auth", __name__, url_prefix="/auth")


def user_payload(user: User) -> dict:
    memberships = [] if user.platform_role == PlatformRole.SUPER_ADMIN else memberships_for(user.id)
    return {
        "id": user.public_id,
        "full_name": user.full_name,
        "phone": user.phone_e164,
        "email": user.email,
        "username": user.username,
        "preferred_locale": user.preferred_locale,
        "platform_role": user.platform_role,
        "email_verified": user.email_verified_at is not None,
        "must_change_password": user.must_change_password,
        "memberships": [m.as_dict() for m in memberships],
    }


def _session_response(user: User, issued: IssuedSession, status: int = 200):
    response = jsonify({"user": user_payload(user), "csrf_token": issued.csrf_token})
    response.status_code = status
    set_auth_cookies(response, issued)
    return response


# ---------------------------------------------------------------- registration


@bp.post("/register/customer")
@csrf_exempt
@limiter.limit("10 per hour")
@validate_json(RegisterCustomerSchema)
def register_customer(body):
    user, issued = services.register_customer(body, ClientInfo.from_request())
    return _session_response(user, issued, 201)


@bp.post("/register/owner")
@csrf_exempt
@limiter.limit("10 per hour")
@validate_json(RegisterOwnerSchema)
def register_owner(body):
    user, issued = services.register_owner(body, ClientInfo.from_request())
    return _session_response(user, issued, 201)


@bp.post("/become-owner")
@customer_required
@limiter.limit("10 per hour")
@validate_json(BecomeOwnerSchema)
def become_owner(body):
    user = current_user()
    services.become_owner(user, body)
    return jsonify({"user": user_payload(user)}), 201


# ---------------------------------------------------------------- sessions


@bp.post("/login")
@csrf_exempt
@limiter.limit("10 per minute;50 per hour")
@validate_json(LoginSchema)
def login(body):
    user, issued = services.login(
        body["identifier"], body["password"], body.get("totp_code"), ClientInfo.from_request()
    )
    return _session_response(user, issued)


@bp.post("/refresh")
@csrf_exempt  # verified inside: the CSRF token must match the refresh token's session
@limiter.limit("60 per minute")
def refresh():
    user, issued = services.refresh(
        request.cookies.get(REFRESH_COOKIE),
        request.headers.get(CSRF_HEADER),
        ClientInfo.from_request(),
    )
    return _session_response(user, issued)


@bp.post("/logout")
@csrf_exempt  # verified inside against the session being revoked
def logout():
    services.logout(
        request.cookies.get(REFRESH_COOKIE),
        request.cookies.get(ACCESS_COOKIE),
        request.headers.get(CSRF_HEADER),
    )
    response = make_response("", 204)
    clear_auth_cookies(response)
    return response


@bp.post("/logout-all")
@login_required(allow_pending_password_change=True)
def logout_all():
    services.logout_all(current_user())
    response = make_response("", 204)
    clear_auth_cookies(response)
    return response


@bp.get("/me")
@login_required(allow_pending_password_change=True)
def me():
    return jsonify({"user": user_payload(current_user())})


# ---------------------------------------------------------------- passwords


@bp.post("/password/forgot")
@csrf_exempt
@limiter.limit("5 per hour")
@validate_json(ForgotPasswordSchema)
def forgot_password(body):
    services.request_password_reset(body["email"])
    return jsonify(
        {"message": "If an account uses this email, a reset link has been sent to it."}
    ), 202


@bp.post("/password/reset")
@csrf_exempt
@limiter.limit("10 per hour")
@validate_json(ResetPasswordSchema)
def reset_password(body):
    services.reset_password(body["token"], body["new_password"])
    return "", 204


@bp.post("/password/change")
@login_required(allow_pending_password_change=True)
@limiter.limit("10 per hour")
@validate_json(ChangePasswordSchema)
def change_password(body):
    identity = current_identity()
    services.change_password(
        identity.user, identity.family_id, body["current_password"], body["new_password"]
    )
    return jsonify({"user": user_payload(identity.user)})


# ---------------------------------------------------------------- email verification


@bp.post("/email/verify")
@csrf_exempt
@limiter.limit("20 per hour")
@validate_json(TokenSchema)
def verify_email(body):
    services.verify_email(body["token"])
    return "", 204


@bp.post("/email/resend")
@login_required
@limiter.limit("3 per hour")
def resend_verification():
    services.resend_email_verification(current_user())
    return jsonify({"message": "If your email is unverified, a new link has been sent."}), 202
