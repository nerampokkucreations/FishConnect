"""``flask auth create-superadmin``."""

import re

import pytest

from app.core import totp
from tests.helpers import Api, user_by

pytestmark = pytest.mark.db

ARGS = ["auth", "create-superadmin", "--email", "Ops2@Example.com", "--name", "Ops Two"]
GOOD = "Long#Secure#Pass1"


def test_create_superadmin_and_log_in_with_totp(db_app):
    result = db_app.test_cli_runner().invoke(args=ARGS, input=f"{GOOD}\n{GOOD}\n")
    assert result.exit_code == 0, result.output
    secret = re.search(r"secret: (\S+)", result.output).group(1)
    assert GOOD not in result.output
    user = user_by(db_app, email="ops2@example.com")
    assert user.platform_role == "SUPER_ADMIN"
    assert secret.encode() not in bytes(user.totp_secret_enc)  # stored encrypted

    client = Api(db_app.test_client())
    assert client.login("ops2@example.com", GOOD, totp_code=totp.totp(secret)).status_code == 200

    again = db_app.test_cli_runner().invoke(args=ARGS, input=f"{GOOD}\n{GOOD}\n")
    assert again.exit_code != 0 and "already exists" in again.output


@pytest.mark.parametrize("password", ["password123", "Short#Pas1"])
def test_create_superadmin_rejects_weak_passwords(db_app, password):
    result = db_app.test_cli_runner().invoke(args=ARGS, input=f"{password}\n{password}\n")
    assert result.exit_code != 0
