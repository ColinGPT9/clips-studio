"""A stand-in WoopSocial API on 127.0.0.1, built from their public OpenAPI file.

Only what Clips Kitty calls: projects, social accounts, the media library
(upload, list, delete), posts (create, read, delete while nothing of it has
started) and the per-account post list
with its postId / socialAccountId / deliveryStatus filters and cursor paging.
Errors use their documented shape: {"code": "...", "message": "..."}.

What their real service does that this cannot know: the exact answer when the
media storage is full is undocumented, so `full_answer` is configurable and the
tests try several plausible shapes.

"The WoopSocial site" (what a person does on woopsocial.com) is the control
methods below, usable from Python in-process and over POST /_control for the
desktop rounds. Every API request is logged as (method, path, query).

Never bind it anywhere but 127.0.0.1.
"""

from __future__ import annotations

import itertools
import json
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LINKS = {"YOUTUBE": "https://www.youtube.com/shorts/{:0>11}", "TIKTOK": "https://www.tiktok.com/@tiktoker/video/73{:0>17}",
         "INSTAGRAM": "https://www.instagram.com/reel/{}"}


class WoopSocialStandIn:
    def __init__(self, port: int = 0, *, youtube_accounts: int = 1, page_size: int = 100):
        self.lock = threading.RLock()
        self.ids = itertools.count(1)
        self.projects = [{"id": "proj1", "name": "Clips Kitty"}]
        self.accounts: list[dict] = []
        for i in range(youtube_accounts):
            self.add_account("YOUTUBE", f"channel{i + 1}")
        self.add_account("TIKTOK", "tiktoker")
        self.media: dict[str, dict] = {}       # id -> {bytes, projectId, createdAt}
        self.posts: dict[str, dict] = {}       # id -> post with children
        self.capacity: int | None = None       # bytes; None = unlimited
        self.full_answer = (413, {"code": "STORAGE_LIMIT_EXCEEDED",
                                  "message": "Media storage limit exceeded (1 GB)"})
        self.full_on_post = False              # answer "full" to POST /posts instead
        self.page_size = page_size
        self.log: list[tuple[str, str, str]] = []
        # A post goes out this many seconds after its time, with a public link.
        # None: only when a test says so (set_status).
        self.publish_after: float | None = None
        self.clock = time.time
        self.fail_next: list[tuple[int, dict]] = []   # forced answers, oldest first
        self.server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    # ---- lifecycle ---------------------------------------------------------

    def start(self) -> WoopSocialStandIn:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # ---- "the WoopSocial site" ----------------------------------------------

    def add_account(self, platform: str, username: str, status: str = "CONNECTED") -> dict:
        acct = {"id": f"acct{len(self.accounts) + 1}", "projectId": "proj1",
                "externalAccountId": f"ext{len(self.accounts) + 1}", "platform": platform,
                "username": username, "imageUrl": "", "status": status}
        self.accounts.append(acct)
        return acct

    def upload_by_hand(self, size: int = 1000) -> str:
        with self.lock:
            mid = f"med{next(self.ids)}"
            self.media[mid] = {"bytes": size, "projectId": "proj1", "createdAt": "2026-12-01T00:00:00Z"}
            return mid

    def make_post_by_hand(self, media_id: str, account_id: str, status: str = "NOT_STARTED") -> str:
        with self.lock:
            acct = next(a for a in self.accounts if a["id"] == account_id)
            return self._create({"content": [{"text": "mine", "media": [{"type": "MEDIA_LIBRARY", "mediaId": media_id}]}],
                                 "schedule": {"type": "SCHEDULE_FOR_LATER", "scheduledFor": "2026-12-30T10:00:00Z"},
                                 "socialAccounts": [{"platform": acct["platform"], "socialAccountId": account_id}]},
                                status=status)["id"]

    def delete_post(self, post_id: str) -> None:
        with self.lock:
            self.posts.pop(post_id, None)

    def delete_child(self, post_id: str, account_id: str) -> None:
        with self.lock:
            post = self.posts[post_id]
            post["socialAccountPosts"] = [c for c in post["socialAccountPosts"]
                                          if c["socialAccountId"] != account_id]

    def move(self, post_id: str, when: str, *, account_id: str = "") -> None:
        with self.lock:
            post = self.posts[post_id]
            new = {"type": "SCHEDULE_FOR_LATER", "scheduledFor": when}
            if not account_id:
                post["schedule"] = new
            for c in post["socialAccountPosts"]:
                if account_id and c["socialAccountId"] != account_id:
                    continue
                c["schedule"] = dict(new)

    def set_status(self, post_id: str, status: str, *, account_id: str = "", error: str = "",
                   url: str = "", completed_at: str = "2026-12-10T12:00:00Z") -> None:
        with self.lock:
            for c in self.posts[post_id]["socialAccountPosts"]:
                if account_id and c["socialAccountId"] != account_id:
                    continue
                c["deliveryStatus"] = status
                if status == "PUBLISHED":
                    c["externalPostUrl"] = url or f"https://example.invalid/{c['socialAccountPostId']}"
                    c["externalPostId"] = f"ext-{c['socialAccountPostId']}"
                    c["deliveryCompletedAt"] = completed_at
                if status == "FAILED":
                    c["errorMessage"] = error or "failed to send post to platform"

    def asked_about(self, post_id: str) -> int:
        """How often a post was asked about, by itself or in a list."""
        return sum(1 for method, path, query in self.log if method == "GET"
                   and (path == f"/posts/{post_id}" or post_id in urllib.parse.parse_qs(query).get("postId", [""])[0].split(",")))

    def _deliver(self) -> None:
        """Send out what is due."""
        if self.publish_after is None:
            return
        for post in self.posts.values():
            when = post["schedule"].get("scheduledFor")
            due = datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp() if when else post["madeAt"]
            if self.clock() < due + self.publish_after:
                continue
            for c in post["socialAccountPosts"]:
                if c["deliveryStatus"] == "NOT_STARTED":
                    number = "".join(ch for ch in c["socialAccountPostId"] if ch.isdigit())
                    done = datetime.fromtimestamp(due + self.publish_after, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    self.set_status(post["id"], "PUBLISHED", account_id=c["socialAccountId"], completed_at=done,
                                    url=LINKS.get(c["platform"], "https://example.invalid/{}").format(number))

    def fill(self, capacity: int) -> None:
        """Set the library's capacity in bytes; uploads past it answer 'full'."""
        with self.lock:
            self.capacity = capacity

    def used(self) -> int:
        with self.lock:
            return sum(m["bytes"] for m in self.media.values())

    def requests(self, method: str = "", path_prefix: str = "") -> list[tuple[str, str, str]]:
        return [r for r in self.log if (not method or r[0] == method) and r[1].startswith(path_prefix)]

    # ---- the API -------------------------------------------------------------

    def _child(self, post_id: str, spec: dict, schedule: dict, content: list, status: str) -> dict:
        cid = f"sap{next(self.ids)}"
        return {"socialAccountPostId": cid, "postId": post_id,
                "socialAccountId": spec["socialAccountId"], "platform": spec["platform"],
                "deliveryStatus": status, "content": content, "schedule": dict(schedule),
                "deliveryCompletedAt": None, "externalPostUrl": None, "externalPostId": None,
                "errorMessage": None}

    def _create(self, body: dict, status: str = "NOT_STARTED") -> dict:
        pid = f"post{next(self.ids)}"
        schedule = body.get("schedule") or {"type": "PUBLISH_NOW"}
        content = body.get("content") or []
        post = {"id": pid, "projectId": "proj1", "content": content, "schedule": schedule, "madeAt": self.clock(),
                "socialAccountPosts": [self._child(pid, s, schedule, content, status)
                                       for s in body.get("socialAccounts") or []]}
        self.posts[pid] = post
        return post

    def _handler(self):
        standin = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):   # quiet
                pass

            def _send(self, status: int, payload=None):
                data = b"" if payload is None else json.dumps(payload).encode("utf-8")
                self.send_response(status)
                if data:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if data:
                    self.wfile.write(data)

            def _body(self) -> bytes:
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _route(self, method: str):
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)
                raw = self._body()
                if path == "/_control":
                    return self._control(json.loads(raw or b"{}"))
                with standin.lock:
                    standin.log.append((method, path.removeprefix("/v1"), parsed.query))
                    if not (self.headers.get("Authorization") or "").startswith("Bearer "):
                        return self._send(401, {"code": "UNAUTHORIZED", "message": "missing key"})
                    if standin.fail_next:
                        status, payload = standin.fail_next.pop(0)
                        return self._send(status, payload)
                    return self._api(method, path.removeprefix("/v1"), query, raw)

            def _api(self, method, path, query, raw):
                standin._deliver()
                q = {k: v[0] for k, v in query.items()}
                if method == "GET" and path == "/projects":
                    return self._send(200, standin.projects)
                if method == "GET" and path == "/social-accounts":
                    return self._send(200, standin.accounts)
                if method == "POST" and path == "/media":
                    size = len(raw)
                    if standin.capacity is not None and standin.used() + size > standin.capacity:
                        return self._send(*standin.full_answer)
                    mid = f"med{next(standin.ids)}"
                    standin.media[mid] = {"bytes": size, "projectId": q.get("projectId", ""),
                                          "createdAt": "2026-12-18T00:00:00Z"}
                    return self._send(200, {"id": mid, "projectId": q.get("projectId", ""),
                                            "mediaType": "VIDEO"})
                if method == "GET" and path == "/media":
                    items = [{"id": k, "projectId": v["projectId"], "mediaType": "VIDEO",
                              "url": "", "createdAt": v["createdAt"]} for k, v in standin.media.items()]
                    return self._send(200, {"media": items, "nextCursor": None})
                if method == "DELETE" and path.startswith("/media/"):
                    mid = path.split("/", 2)[2]
                    if mid not in standin.media:
                        return self._send(404, {"code": "MEDIA_NOT_FOUND", "message": "media not found"})
                    del standin.media[mid]
                    return self._send(204)
                if method == "POST" and path == "/posts":
                    body = json.loads(raw or b"{}")
                    if standin.full_on_post:
                        standin.full_on_post = False
                        return self._send(*standin.full_answer)
                    for item in body.get("content") or []:
                        for m in item.get("media") or []:
                            if m.get("mediaId") not in standin.media:
                                return self._send(400, {"code": "VALIDATION_FAILED",
                                                        "message": "media not found"})
                    return self._send(200, standin._create(body))
                if method == "GET" and path.startswith("/posts/"):
                    pid = path.split("/", 2)[2]
                    post = standin.posts.get(pid)
                    if post is None:
                        return self._send(404, {"code": "POST_NOT_FOUND", "message": "post not found"})
                    return self._send(200, post)
                if method == "DELETE" and path.startswith("/posts/"):
                    pid = path.split("/", 2)[2]
                    if pid not in standin.posts:
                        return self._send(404, {"code": "POST_NOT_FOUND", "message": "post not found"})
                    if any(c["deliveryStatus"] != "NOT_STARTED" for c in standin.posts[pid]["socialAccountPosts"]):
                        return self._send(409, {"code": "POST_NOT_DELETABLE", "message": "post has started"})
                    del standin.posts[pid]
                    return self._send(204)
                if method == "GET" and path == "/social-account-posts":
                    items = [c for p in standin.posts.values() for c in p["socialAccountPosts"]]
                    if q.get("postId"):
                        wanted = set(q["postId"].split(","))
                        items = [c for c in items if c["postId"] in wanted]
                    if q.get("socialAccountId"):
                        wanted = set(q["socialAccountId"].split(","))
                        items = [c for c in items if c["socialAccountId"] in wanted]
                    if q.get("deliveryStatus"):
                        wanted = set(q["deliveryStatus"].split(","))
                        items = [c for c in items if c["deliveryStatus"] in wanted]
                    limit = min(int(q.get("limit") or 50), standin.page_size)
                    start = int(q.get("cursor") or 0)
                    page = items[start:start + limit]
                    more = start + limit < len(items)
                    return self._send(200, {"socialAccountPosts": page,
                                            "nextCursor": str(start + limit) if more else None})
                return self._send(404, {"code": "NOT_FOUND", "message": f"no route {method} {path}"})

            def _control(self, op: dict):
                name = op.pop("op", "")
                fn = {"delete_post": standin.delete_post, "delete_child": standin.delete_child,
                      "move": standin.move, "set_status": standin.set_status, "fill": standin.fill,
                      "add_account": standin.add_account, "upload_by_hand": standin.upload_by_hand,
                      "make_post_by_hand": standin.make_post_by_hand}.get(name)
                if name == "state":
                    with standin.lock:
                        return self._send(200, {"posts": standin.posts, "media": standin.media,
                                                "accounts": standin.accounts, "log": standin.log})
                if fn is None:
                    return self._send(400, {"error": "unknown op"})
                return self._send(200, {"result": fn(**op)})

            def do_GET(self):
                self._route("GET")

            def do_POST(self):
                self._route("POST")

            def do_DELETE(self):
                self._route("DELETE")

            def do_PATCH(self):
                self._route("PATCH")

        return Handler


if __name__ == "__main__":   # desktop rounds: python woopsocial_standin.py 8920 [youtube_accounts]
    import sys

    s = WoopSocialStandIn(int(sys.argv[1]) if len(sys.argv) > 1 else 8920,
                          youtube_accounts=int(sys.argv[2]) if len(sys.argv) > 2 else 1).start()
    print(f"WoopSocial stand-in on {s.url}")
    s.thread.join()
