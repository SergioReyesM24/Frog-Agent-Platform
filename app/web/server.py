from fastapi import FastAPI, Query

app = FastAPI()

@app.get("/api/multiply")
def multiply(a: int = Query(...), b: int = Query(...)) -> dict[str, int]:
    result = {"result": a * b}
    return result
