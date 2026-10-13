from fastapi.testclient import TestClient

from app.web.composition import create_composed_app


def test_multiply_endpoint_returns_product_of_integers():
    with TestClient(create_composed_app(None)) as client:
        response = client.post("/api/multiply", json={"a": 6, "b": 7})

    assert response.status_code == 200
    assert response.json() == {"result": 42}


def test_multiply_endpoint_accepts_negative_and_zero_factors():
    with TestClient(create_composed_app(None)) as client:
        negative = client.post("/api/multiply", json={"a": -3, "b": 4})
        zero = client.post("/api/multiply", json={"a": 0, "b": 9})

    assert negative.json() == {"result": -12}
    assert zero.json() == {"result": 0}


def test_multiply_endpoint_rejects_non_integer_factors():
    with TestClient(create_composed_app(None)) as client:
        for payload in (
            {"a": 1.5, "b": 2},
            {"a": "3", "b": 2},
            {"a": True, "b": 2},
        ):
            response = client.post("/api/multiply", json=payload)
            assert response.status_code == 422
