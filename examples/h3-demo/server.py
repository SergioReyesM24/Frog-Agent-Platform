"""Controlled H3 demo. Run this file from a clean, detached Git worktree."""

import argparse
import json
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--ready-after", type=float, default=0)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]

    def git(*arguments):
        return subprocess.check_output(["git", "-C", str(root), *arguments], text=True).strip()

    sha = git("rev-parse", "HEAD")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise SystemExit("demo requires a clean checkout")
    if subprocess.run(["git", "-C", str(root), "symbolic-ref", "-q", "HEAD"], check=False, capture_output=True).returncode == 0:
        raise SystemExit("demo requires detached HEAD")
    started = time.monotonic()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = urlsplit(self.path)
            if route.path not in {"/deployment", "/sum"}:
                self.send_error(404)
                return
            # Reject workspace mutation as well as a changed checkout after startup.
            clean = not git("status", "--porcelain", "--untracked-files=all") and git("rev-parse", "HEAD") == sha
            data = {
                "commit_sha": sha if clean else None,
                "ready": clean and time.monotonic() - started >= args.ready_after,
            }
            if route.path == "/sum":
                try:
                    query = parse_qs(route.query, strict_parsing=True)
                    if set(query) != {"left", "right"} or any(len(v) != 1 for v in query.values()):
                        raise ValueError("invalid operands")
                    left, right = (int(query[key][0]) for key in ("left", "right"))
                    if not all(-1000000 <= n <= 1000000 for n in (left, right)):
                        raise ValueError("out of range")
                    data["total"] = left + right
                except ValueError:
                    self.send_error(400)
                    return
            payload = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
