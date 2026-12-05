"""Public marketplace endpoints (no login): approved, active stalls only."""

from __future__ import annotations

from flask import Blueprint, jsonify
from marshmallow import ValidationError, fields, validate, validates_schema

from app.core.validation import BaseSchema, validate_query
from app.modules.stalls import public

bp = Blueprint("public_stalls", __name__)


class StallSearchSchema(BaseSchema):
    district = fields.String(validate=validate.Regexp(r"^[A-Z]{2,10}$"))
    q = fields.String(validate=validate.Length(min=2, max=80))
    latitude = fields.Float(validate=validate.Range(min=-90, max=90))
    longitude = fields.Float(validate=validate.Range(min=-180, max=180))
    radius_km = fields.Float(load_default=15.0, validate=validate.Range(min=0.5, max=50))
    limit = fields.Integer(load_default=20, validate=validate.Range(min=1, max=50))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=10_000))

    @validates_schema
    def _pair(self, data, **_):
        if ("latitude" in data) != ("longitude" in data):
            raise ValidationError("Send latitude and longitude together.", "latitude")


@bp.get("/districts")
def districts():
    return jsonify({"districts": public.list_districts()})


@bp.get("/stalls")
@validate_query(StallSearchSchema)
def list_stalls(query):
    return jsonify(public.list_stalls(query))


@bp.get("/stalls/<slug>")
def stall_detail(slug):
    return jsonify({"stall": public.get_visible_stall(slug)})
