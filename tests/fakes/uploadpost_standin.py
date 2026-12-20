"""A stand-in Upload-Post API on 127.0.0.1, built from their public docs.

Only what Clips Kitty calls: /api/upload (async; a scheduled upload answers
202 {"success", "job_id", "scheduled_date"} with no request_id, as in their
example), /api/uploadposts/status (by request_id or job_id; 404 "not_found"),
/api/uploadposts/schedule (list with limit/offset/total) and
/schedule/{job_id} (404 when it isn't there), /api/uploadposts/users and
/api/uploadposts/posts/retry.

What the docs leave open (what a cancelled job's status says, whether a job
that ran leaves the schedule) is a setting here, so the tests cover both.

Controls stand for what a person does on upload-post.com. Requests are logged.
Never bind it anywhere but 127.0.0.1.
"""

from __future__ import annotations

import email.parser
import email.policy
import itertools
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class UploadPostStandIn:
    def __init__(self, port: int = 0, *, profiles=("clips-kitty",), page_size: int = 100):
        self.lock = threading.RLock()
        self.ids = itertools.count(1)
        self.profiles = list(profiles)
        self.jobs: dict[str, dict] = {}        # job_id or request_id -> upload
        self.cancelled: set[str] = set()
        self.page_size = page_size
        # Whether a job that has run is still listed on the schedule.
        self.ran_jobs_stay_listed = False
        self.log: list[tuple[str, str, str]] = []
        self.uploads: list[dict] = []          # every upload's form fields
        self.server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> UploadPostStandIn:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # ---- "the Upload-Post site" ----------------------------------------------

    def cancel(self, job_id: str) -> None:
        with self.lock:
            self.cancelled.add(job_id)

    def move(self, job_id: str, when: str) -> None:
        with self.lock:
            self.jobs[job_id]["scheduled_date"] = when

    def set_platform(self, key: str, platform: str, status: str, url: str = "") -> None:
        with self.lock:
            job = self.jobs[key]
            job["results"][platform] = {"status": status, "url": url}

    def run(self, key: str, status: str = "completed") -> None:
        with self.lock:
            job = self.jobs[key]
            job["ran"] = True
            for p in job["platforms"]:
                job["results"][p] = {"status": status,
                                     "url": f"https://example.invalid/{p}" if status == "completed" else ""}

    def requests(self, method: str = "", path_prefix: str = "") -> list[tuple[str, str, str]]:
        return [r for r in self.log if (not method or r[0] == method) and r[1].startswith(path_prefix)]

    # ---- the API ---------------------------------------------------------------

    def _status(self, job: dict) -> dict:
        results = [{"platform": p, **job["results"].get(p, {"status": "pending"}),
                    "success": job["results"].get(p, {}).get("status") == "completed"}
                   for p in job["platforms"]]
        for r in results:
            if r["status"] == "pending":
                r.pop("success")
        states = {r["status"] for r in results}
        top = "completed" if states == {"completed"} else (
            "failed" if "failed" in states else "pending")
        return {"status": top, "request_id": job.get("request_id", ""), "results": results}

    def _handler(self):
        standin = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status: int, payload=None):
                data = json.dumps(payload if payload is not None else {}).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _form(self, raw: bytes) -> list[tuple[str, str]]:
                ctype = self.headers.get("Content-Type") or ""
                msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                    f"Content-Type: {ctype}\r\n\r\n".encode() + raw)
                out = []
                for part in msg.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    if part.get_filename():
                        continue
                    out.append((name, part.get_content().strip() if isinstance(part.get_content(), str)
                                else part.get_payload(decode=True).decode()))
                return out

            def _route(self, method: str):
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                q = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                with standin.lock:
                    standin.log.append((method, path, parsed.query))
                    if not (self.headers.get("Authorization") or "").startswith("Apikey "):
                        return self._send(401, {"error": "missing key"})
                    return self._api(method, path, q, raw)

            def _api(self, method, path, q, raw):
                if method == "GET" and path == "/api/uploadposts/me":
                    return self._send(200, {"plan": "free"})
                if method == "GET" and path == "/api/uploadposts/users":
                    return self._send(200, {"profiles": [{"username": p} for p in standin.profiles]})
                if method == "POST" and path == "/api/upload":
                    form = self._form(raw)
                    fields = dict(form)
                    standin.uploads.append({"fields": form, "headers": dict(self.headers)})
                    if fields.get("user") not in standin.profiles:
                        return self._send(400, {"error": "profile not found"})
                    platforms = [v for k, v in form if k == "platform[]"]
                    rid = fields.get("request_id") or f"req{next(standin.ids)}"
                    job = {"request_id": rid, "platforms": platforms, "results": {},
                           "profile": fields["user"], "title": fields.get("title", ""),
                           "external_id": fields.get("external_id", ""), "ran": False}
                    if fields.get("scheduled_date") or fields.get("add_to_queue"):
                        jid = f"job{next(standin.ids)}"
                        job["job_id"] = jid
                        job["scheduled_date"] = fields.get("scheduled_date") or "2026-12-25T09:00:00Z"
                        standin.jobs[jid] = job
                        standin.jobs[rid] = job
                        return self._send(202, {"success": True, "job_id": jid,
                                                "scheduled_date": job["scheduled_date"]})
                    standin.jobs[rid] = job
                    return self._send(200, {"success": True, "request_id": rid})
                if method == "GET" and path == "/api/uploadposts/status":
                    key = q.get("job_id") or q.get("request_id") or ""
                    job = standin.jobs.get(key)
                    if job is None or key in standin.cancelled or job.get("job_id") in standin.cancelled:
                        return self._send(404, {"status": "not_found"})
                    return self._send(200, standin._status(job))
                if method == "GET" and path == "/api/uploadposts/schedule":
                    profile = q.get("profile_username", "")
                    listed = []
                    seen = set()
                    for job in standin.jobs.values():
                        jid = job.get("job_id")
                        if not jid or jid in seen or jid in standin.cancelled:
                            continue
                        seen.add(jid)
                        if job["ran"] and not standin.ran_jobs_stay_listed:
                            continue
                        if profile and job["profile"] != profile:
                            continue
                        listed.append({"job_id": jid, "scheduled_date": job["scheduled_date"],
                                       "platforms": job["platforms"], "profile_username": job["profile"],
                                       "title": job["title"], "external_id": job["external_id"]})
                    limit = min(int(q.get("limit") or 50), standin.page_size)
                    offset = int(q.get("offset") or 0)
                    return self._send(200, {"scheduled_posts": listed[offset:offset + limit],
                                            "total": len(listed)})
                if method == "GET" and path.startswith("/api/uploadposts/schedule/"):
                    jid = path.rsplit("/", 1)[1]
                    job = standin.jobs.get(jid)
                    if job is None or jid in standin.cancelled or (job["ran"] and not standin.ran_jobs_stay_listed):
                        return self._send(404, {"error": "not found"})
                    return self._send(200, {"job_id": jid, "scheduled_date": job["scheduled_date"]})
                if method == "POST" and path == "/api/uploadposts/posts/retry":
                    body = json.loads(raw or b"{}")
                    job = standin.jobs.get(body.get("request_id") or "")
                    if job is None:
                        return self._send(404, {"error": "not found"})
                    for p, r in job["results"].items():
                        if r.get("status") == "failed":
                            job["results"][p] = {"status": "pending"}
                    return self._send(200, {"success": True, "request_id": job["request_id"]})
                return self._send(404, {"error": f"no route {method} {path}"})

            def do_GET(self):
                self._route("GET")

            def do_POST(self):
                self._route("POST")

        return Handler


if __name__ == "__main__":   # desktop rounds: python uploadpost_standin.py 8921 [profile ...]
    import sys

    s = UploadPostStandIn(int(sys.argv[1]) if len(sys.argv) > 1 else 8921,
                          profiles=tuple(sys.argv[2:]) or ("clips-kitty",)).start()
    print(f"Upload-Post stand-in on {s.url}")
    s.thread.join()
