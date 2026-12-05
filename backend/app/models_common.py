"""Column helpers shared by all models (MySQL 8 types used by docs/DATABASE_DESIGN.md)."""

from __future__ import annotations

from typing import NamedTuple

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


class GeoPoint(NamedTuple):
    lat: float
    lng: float


class Point(sa.types.UserDefinedType):
    """MySQL ``POINT SRID 4326`` (WGS 84). Python values are ``GeoPoint(lat, lng)``.

    WKT is exchanged with an explicit ``axis-order=long-lat`` so latitude and longitude can't
    be swapped (MySQL's default axis order for SRID 4326 is lat-long).
    """

    cache_ok = True

    def get_col_spec(self, **kw) -> str:
        return "POINT SRID 4326"

    def bind_expression(self, bindvalue):
        return sa.func.ST_GeomFromText(bindvalue, 4326, "axis-order=long-lat")

    def column_expression(self, col):
        return sa.func.ST_AsText(col, "axis-order=long-lat", type_=self)

    def bind_processor(self, dialect):
        def process(value: GeoPoint | None):
            if value is None:
                return None
            return f"POINT({float(value.lng)!r} {float(value.lat)!r})"

        return process

    def result_processor(self, dialect, coltype):
        def process(value):
            if value is None:
                return None
            if isinstance(value, bytes):
                value = value.decode("ascii")
            lng, lat = value.strip()[len("POINT(") : -1].split()
            return GeoPoint(lat=float(lat), lng=float(lng))

        return process


def wkt_point(lat: float, lng: float):
    """SQL expression for a WGS 84 point, for distance queries."""
    return sa.func.ST_GeomFromText(
        f"POINT({float(lng)!r} {float(lat)!r})", 4326, "axis-order=long-lat"
    )
