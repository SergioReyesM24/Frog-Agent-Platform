from fastapi.testclient import TestClient
from app.web.server import create_app

client = TestClient(create_app())

def test_multiply_endpoint():
    response = client.get("/api/multiply?a=2&b=3")
    assert response.status_code == 200
    assert response.json() == {"result": 6}

