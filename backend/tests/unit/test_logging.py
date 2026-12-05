import json
import logging

from app.core.logging import JsonFormatter, RequestIdFilter


def _record(msg="hello", **extra):
    record = logging.LogRecord("fishconnect.test", logging.INFO, __file__, 1, msg, (), None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_emits_structured_line():
    record = _record(event="order.placed", order_id="01JXYZ")
    RequestIdFilter().filter(record)
    entry = json.loads(JsonFormatter().format(record))
    assert entry["level"] == "INFO"
    assert entry["logger"] == "fishconnect.test"
    assert entry["message"] == "hello"
    assert entry["request_id"] == "-"
    assert entry["event"] == "order.placed"
    assert entry["order_id"] == "01JXYZ"
    assert entry["ts"].endswith("+00:00")


def test_json_formatter_keeps_malayalam_readable():
    entry = json.loads(JsonFormatter().format(_record("അയല വില മാറ്റി")))
    assert entry["message"] == "അയല വില മാറ്റി"


def test_request_id_is_attached_inside_request(app):
    with app.test_request_context("/api/v1/health/live"):
        from flask import g

        g.request_id = "req-12345678"
        record = _record()
        RequestIdFilter().filter(record)
        assert record.request_id == "req-12345678"
