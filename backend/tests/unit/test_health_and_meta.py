def test_liveness_does_not_need_database(unreachable_db_app):
    response = unreachable_db_app.test_client().get("/api/v1/health/live")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_readiness_reports_unavailable_database(unreachable_db_app):
    response = unreachable_db_app.test_client().get("/api/v1/health/ready")
    assert response.status_code == 503
    body = response.get_json()
    assert body["status"] == "unavailable"
    assert body["checks"]["database"]["status"] == "error"
    # no connection string, host or driver error text leaks
    assert "nobody" not in response.get_data(as_text=True)
    assert "127.0.0.1" not in response.get_data(as_text=True)


def test_meta_exposes_versions_only(client):
    response = client.get("/api/v1/meta")
    assert response.status_code == 200
    body = response.get_json()
    assert body["api_version"] == "v1"
    assert set(body) == {"name", "api_version", "app_version"}


def test_routes_are_versioned(app):
    rules = {rule.rule for rule in app.url_map.iter_rules() if rule.endpoint != "static"}
    assert "/api/v1/health/live" in rules
    assert "/api/v1/health/ready" in rules
    assert all(r.startswith("/api/v1/") for r in rules), rules
