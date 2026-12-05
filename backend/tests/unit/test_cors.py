ALLOWED = "http://localhost:5173"
PREFLIGHT_HEADERS = {
    "Access-Control-Request-Method": "POST",
    "Access-Control-Request-Headers": "Content-Type",
}


def test_cors_disabled_by_default(client):
    response = client.get("/api/v1/health/live", headers={"Origin": ALLOWED})
    assert "Access-Control-Allow-Origin" not in response.headers


def test_allowed_origin_gets_cors_headers(make_app):
    client = make_app(env={"CORS_ORIGINS": ALLOWED}).test_client()
    response = client.options(
        "/api/v1/health/live", headers={"Origin": ALLOWED, **PREFLIGHT_HEADERS}
    )
    assert response.headers["Access-Control-Allow-Origin"] == ALLOWED
    assert response.headers["Access-Control-Allow-Credentials"] == "true"


def test_other_origin_is_not_allowed(make_app):
    client = make_app(env={"CORS_ORIGINS": ALLOWED}).test_client()
    response = client.get("/api/v1/health/live", headers={"Origin": "https://evil.example"})
    assert "Access-Control-Allow-Origin" not in response.headers
