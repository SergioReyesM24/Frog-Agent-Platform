"""Real, restartable bootstrap listener for the opt-in Kubernetes E2E."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import uvicorn

from app.storage.persistence import open_run_store
from app.web.server import create_app

if __name__ == "__main__":
    database_url, port = sys.argv[1:]
    store = open_run_store({"database_url": database_url}, Path.cwd(), recover=False)
    try:
        uvicorn.run(create_app(store=store), host="0.0.0.0", port=int(port), log_level="warning")
    finally:
        store.close()
