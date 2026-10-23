"""Local GitHub contract fixture backed by the integration test's bare remote."""

import json
import subprocess
from http.server import BaseHTTPRequestHandler
from typing import Any, ClassVar
from urllib.parse import urlsplit


class GitHubHandler(BaseHTTPRequestHandler):
    pulls: ClassVar[list[dict[str, Any]]] = []
    comments: ClassVar[list[dict[str, Any]]] = []
    remote = None

    def git(self, *args):
        return subprocess.check_output(["git", "--git-dir", str(self.remote), *args], text=True).strip()

    def reply(self, value, code=200):
        data = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/user":
            self.reply({"login": "frog"})
        elif path.endswith("/pulls"):
            self.reply(self.pulls)
        elif path.endswith("/issues/1/comments"):
            self.reply(self.comments)
        elif path.endswith("/comments"):
            self.reply([])
        elif path.endswith("/commits"):
            self.reply([{"sha": self.pulls[0]["head"]["sha"], "commit": {"message": "Change", "author": {"name": "Frog"}}}])
        elif path.endswith("/files"):
            self.reply([{"filename": "container-only.txt"}])
        elif path.endswith("/pulls/1"):
            if self.headers.get("Accept") == "application/vnd.github.diff":
                data = self.git("diff", self.pulls[0]["base"]["sha"], self.pulls[0]["head"]["sha"]).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.reply(self.pulls[0])
        else:
            self.reply({"error": path}, 404)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        path = urlsplit(self.path).path
        if path.endswith("/pulls"):
            pull = {"number": 1, "html_url": f"http://127.0.0.1:{self.server.server_port}/pull/1",
                    "state": "open", "title": payload["title"], "body": payload["body"], "draft": payload["draft"],
                    "user": {"login": "frog"}, "requested_reviewers": [],
                    "head": {"ref": payload["head"], "sha": self.git("rev-parse", "refs/heads/" + payload["head"]),
                             "repo": {"full_name": "owner/repo"}},
                    "base": {"ref": payload["base"], "sha": self.git("rev-parse", "refs/heads/" + payload["base"])}}
            self.pulls.append(pull)
            self.reply(pull, 201)
        elif path.endswith("/issues/1/comments"):
            comment = {"id": len(self.comments) + 1, "body": payload["body"], "user": {"login": "frog"},
                       "created_at": "2026-10-17T00:00:00Z"}
            self.comments.append(comment)
            self.reply(comment, 201)
        else:
            self.reply({"error": path}, 404)

    def log_message(self, *_args):
        pass
