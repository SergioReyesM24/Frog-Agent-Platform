from fastapi import FastAPI
from fastapi.testclient import TestClient

app = FastAPI()

@app.get("/api/sum")
def sum_numbers(a: int, b: int) -> dict[str, int]:
    return {"sum": a + b}


def test_sum_numbers():
    client = TestClient(app)
    response = client.get("/api/sum?a=5&b=3")
    assert response.status_code == 200
    assert response.json() == {"sum": 8}

