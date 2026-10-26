"""Controlled H3 demo. Run this file from a clean, detached Git worktree."""

import argparse
import json
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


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
            if self.path != "/deployment":
                self.send_error(404)
                return
            # Reject workspace mutation as well as a changed checkout after startup.
            clean = not git("status", "--porcelain", "--untracked-files=all") and git("rev-parse", "HEAD") == sha
            payload = json.dumps({
                "commit_sha": sha if clean else None,
                "ready": clean and time.monotonic() - started >= args.ready_after,
            }).encode()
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
