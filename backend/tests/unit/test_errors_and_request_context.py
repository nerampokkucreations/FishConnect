def test_unknown_route_returns_json_404(client):
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    error = response.get_json()["error"]
    assert error["code"] == "NOT_FOUND"
    assert error["request_id"] == response.headers["X-Request-ID"]


def test_wrong_method_returns_405_with_allow_header(client):
    response = client.post("/api/v1/health/live")
    assert response.status_code == 405
    assert response.get_json()["error"]["code"] == "METHOD_NOT_ALLOWED"
    assert "GET" in response.headers["Allow"]


def test_unhandled_exception_hides_internal_details(client):
    response = client.get("/api/v1/_test/boom")
    assert response.status_code == 500
    text = response.get_data(as_text=True)
    assert "hunter2" not in text
    assert "secret internal detail" not in text
    assert response.get_json()["error"]["code"] == "INTERNAL_ERROR"


def test_business_rule_error_shape(client):
    response = client.get("/api/v1/_test/rule")
    assert response.status_code == 422
    error = response.get_json()["error"]
    assert error["code"] == "INSUFFICIENT_STOCK"
    assert error["details"] == {"available_g": 800}


def test_valid_incoming_request_id_is_echoed(client):
    response = client.get("/api/v1/health/live", headers={"X-Request-ID": "abc12345-req"})
    assert response.headers["X-Request-ID"] == "abc12345-req"


def test_unsafe_incoming_request_id_is_replaced(client):
    response = client.get(
        "/api/v1/health/live", headers={"X-Request-ID": "<script>alert(1)</script>"}
    )
    request_id = response.headers["X-Request-ID"]
    assert request_id != "<script>alert(1)</script>"
    assert len(request_id) == 32


def test_security_headers_present(client):
    headers = client.get("/api/v1/health/live").headers
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Cache-Control"] == "no-store"


def test_payload_too_large(client):
    response = client.post(
        "/api/v1/_test/echo", data="x" * (2 * 1024 * 1024), content_type="application/json"
    )
    assert response.status_code == 413
    assert response.get_json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
