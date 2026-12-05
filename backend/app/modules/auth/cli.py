"""``flask auth ...`` commands. Super admins are never created through the API."""

from __future__ import annotations

import click
from flask.cli import AppGroup
from sqlalchemy import select

from app.core import totp
from app.core.security import PasswordPolicyError, check_password_policy, hash_password
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import PlatformRole, User, UserStatus
from app.modules.platform.audit import write_audit

auth_cli = AppGroup("auth", help="Account administration.")


@auth_cli.command("create-superadmin")
@click.option("--email", required=True, help="Login email of the operator.")
@click.option("--name", "full_name", required=True, help="Full name.")
@click.password_option(help="Password (prompted, never echoed).")
def create_superadmin(email: str, full_name: str, password: str) -> None:
    """Create a super admin and print the TOTP enrolment secret once."""
    email = email.strip().lower()
    try:
        check_password_policy(password, personal=(email,))
    except PasswordPolicyError as exc:
        raise click.ClickException(str(exc)) from exc
    if len(password) < 12:
        raise click.ClickException("Super admin passwords need at least 12 characters.")
    if db.session.execute(select(User.id).where(User.email == email)).first():
        raise click.ClickException("An account with this email already exists.")
    secret = totp.generate_secret()
    user = User(
        email=email,
        full_name=full_name.strip(),
        password_hash=hash_password(password),
        platform_role=PlatformRole.SUPER_ADMIN,
        status=UserStatus.ACTIVE,
        email_verified_at=utcnow(),
        totp_secret_enc=totp.encrypt_secret(secret),
    )
    db.session.add(user)
    db.session.flush()
    write_audit(
        "admin.superadmin_created",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
        actor_role="SYSTEM",
    )
    db.session.commit()
    click.echo(f"Super admin created: {email}")
    click.echo("Add this to an authenticator app now. It is shown only once:")
    click.echo(f"  secret: {secret}")
    click.echo(f"  uri:    {totp.provisioning_uri(secret, email)}")
