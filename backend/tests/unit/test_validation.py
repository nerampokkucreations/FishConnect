VALID = {"name": "Ayala", "weight_g": 1060, "price": "240.00"}


def test_valid_body_is_passed_to_view(client):
    response = client.post("/api/v1/_test/echo", json=VALID)
    assert response.status_code == 200
    assert response.get_json() == {"name": "Ayala", "weight_g": 1060, "price": "240.00"}


def test_missing_and_invalid_fields_are_reported(client):
    response = client.post("/api/v1/_test/echo", json={"name": "A", "weight_g": 0})
    assert response.status_code == 400
    error = response.get_json()["error"]
    assert error["code"] == "VALIDATION_FAILED"
    assert set(error["details"]["fields"]) == {"name", "weight_g", "price"}


def test_unknown_fields_are_rejected(client):
    response = client.post("/api/v1/_test/echo", json={**VALID, "is_admin": True})
    assert response.status_code == 400
    assert "is_admin" in response.get_json()["error"]["details"]["fields"]


def test_weight_must_be_integer_grams(client):
    response = client.post("/api/v1/_test/echo", json={**VALID, "weight_g": 1.06})
    assert response.status_code == 400
    assert "weight_g" in response.get_json()["error"]["details"]["fields"]


def test_non_json_content_type_is_rejected(client):
    response = client.post("/api/v1/_test/echo", data="name=Ayala", content_type="text/plain")
    assert response.status_code == 415
    assert response.get_json()["error"]["code"] == "UNSUPPORTED_MEDIA_TYPE"


def test_malformed_json_is_rejected(client):
    response = client.post("/api/v1/_test/echo", data="{not json", content_type="application/json")
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "INVALID_JSON"


def test_query_validation_defaults_and_errors(client):
    assert client.get("/api/v1/_test/page").get_json() == {"limit": 20}
    assert client.get("/api/v1/_test/page?limit=50").get_json() == {"limit": 50}
    bad = client.get("/api/v1/_test/page?limit=500")
    assert bad.status_code == 400
    assert "limit" in bad.get_json()["error"]["details"]["fields"]
