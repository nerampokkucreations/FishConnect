"""Column helpers shared by all models (MySQL 8 types used by docs/DATABASE_DESIGN.md)."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from app.core.ids import new_ulid
from app.core.time import utcnow

BigId = mysql.BIGINT(unsigned=True)
IntId = mysql.INTEGER(unsigned=True)
SmallId = mysql.SMALLINT(unsigned=True)
DateTime6 = mysql.DATETIME(fsp=6)
CURRENT_TS6 = sa.text("CURRENT_TIMESTAMP(6)")


def ascii_char(length: int) -> mysql.CHAR:
    return mysql.CHAR(length, charset="ascii", collation="ascii_bin")


def pk_column() -> sa.Column:
    return sa.Column("id", BigId, primary_key=True, autoincrement=True)


def public_id_column() -> sa.Column:
    return sa.Column("public_id", ascii_char(26), nullable=False, unique=True, default=new_ulid)


def created_at_column() -> sa.Column:
    return sa.Column(
        "created_at", DateTime6, nullable=False, default=utcnow, server_default=CURRENT_TS6
    )


def updated_at_column() -> sa.Column:
    return sa.Column(
        "updated_at",
        DateTime6,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=sa.text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
    )
