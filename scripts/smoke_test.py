"""Walk one whole exam through a running server, using HTTP and a WebSocket only.

    python scripts/smoke_test.py http://127.0.0.1:5000
    python scripts/smoke_test.py https://your-app.onrender.com --exam-code CS-101

It checks in as "Smoke test", reports one event with a snapshot and submits. Set
SMOKE_ADMIN_EMAIL and SMOKE_ADMIN_PASSWORD to also check the live dashboard update, the
evidence image and the PDF; the test session is then deleted again. Without them the
session stays in the list for you to delete.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
import uuid

import requests
import simple_websocket
from PIL import Image

TIMEOUT = 90  # a sleeping free instance needs about a minute to start


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'}  {label}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        raise SystemExit(1)


class LiveSocket(simple_websocket.Client):
    def handshake(self):
        if self.port not in (80, 443):  # the library leaves the port out of Host
            self.host = f"{self.host}:{self.port}"
        super().handshake()


def sign_in(base: str, email: str, password: str) -> requests.Session:
    http = requests.Session()
    http.headers["Referer"] = base + "/"
    page = http.get(f"{base}/admin/login", timeout=TIMEOUT).text
    allow_plain_http(base, http)
    token = re.search(r'name="csrf_token" type="hidden" value="([^"]+)"', page).group(1)
    resp = http.post(f"{base}/admin/login", timeout=TIMEOUT, allow_redirects=False,
                     data={"email": email, "password": password, "csrf_token": token})
    check("admin can sign in", resp.status_code == 302, resp.status_code)
    allow_plain_http(base, http)
    page = http.get(f"{base}/admin/sessions", timeout=TIMEOUT).text
    http.headers["X-CSRFToken"] = re.search(
        r'<meta name="csrf-token" content="([^"]+)"', page).group(1)
    return http


def allow_plain_http(base: str, http: requests.Session) -> None:
    """Production cookies are HTTPS-only; when testing those settings locally, send them."""
    if base.startswith("http://"):
        for cookie in http.cookies:
            cookie.secure = False


def open_live_socket(base: str, http: requests.Session | None,
                     origin: str | None = None) -> LiveSocket:
    """Speak just enough Socket.IO to join the admin namespace."""
    cookies = "; ".join(f"{c.name}={c.value}" for c in http.cookies) if http else ""
    url = base.replace("http", "ws", 1) + "/socket.io/?EIO=4&transport=websocket"
    # An admin session only works with the user agent that signed in.
    ws = LiveSocket(url, headers={"Cookie": cookies, "Origin": origin or base,
                                  "User-Agent": requests.utils.default_user_agent()})
    check("WebSocket opens", (ws.receive(timeout=20) or "").startswith("0"))
    ws.send("40/admin,")
    return ws


def next_message(ws: LiveSocket, seconds: float = 20) -> str:
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        message = ws.receive(timeout=left)
        if message == "2":  # ping
            ws.send("3")
        elif message:
            return message
    return ""


def live_event(ws: LiveSocket, session_id: str) -> dict | None:
    while message := next_message(ws):
        if message.startswith("42/admin,"):
            _, payload = json.loads(message.removeprefix("42/admin,"))
            if payload["session"]["id"] == session_id and payload.get("event"):
                return payload["event"]
    return None


def snapshot_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (320, 240), (70, 90, 110)).save(buffer, "JPEG")
    return buffer.getvalue()


def run(base: str, exam_code: str, email: str, password: str) -> None:
    resp = requests.get(f"{base}/healthz", timeout=TIMEOUT)
    check("server and database answer", resp.ok and resp.json()["ok"], resp.status_code)
    page = requests.get(f"{base}/", timeout=TIMEOUT)
    check("candidate page loads", page.ok, page.status_code)
    check("security policy is set", "default-src 'self'" in page.headers["Content-Security-Policy"])
    model = requests.head(f"{base}/static/models/face_landmarker.task", timeout=TIMEOUT)
    check("models are cached for a year",
          model.ok and "immutable" in model.headers.get("Cache-Control", ""), model.headers)
    closed = requests.get(f"{base}/admin/api/sessions", timeout=TIMEOUT)
    check("admin data needs a sign-in", closed.status_code == 401, closed.status_code)
    try:
        open_live_socket(base, None, origin="https://elsewhere.example").close()
        refused = False
    except simple_websocket.ConnectionError:
        refused = True
    check("other websites can't open a socket", refused)
    ws = open_live_socket(base, None)
    check("live updates need a sign-in", next_message(ws).startswith("44/admin"))
    ws.close()

    admin = ws = None
    if email and password:
        admin = sign_in(base, email, password)
        ws = open_live_socket(base, admin)
        check("admin socket connects", next_message(ws).startswith("40/admin"))

    resp = requests.post(f"{base}/api/sessions", timeout=TIMEOUT, json={
        "candidate_name": "Smoke test", "exam_code": exam_code, "consent": True,
        # A new ID each run: an ID may only take the exam as often as the drive allows.
        "candidate_id": f"SMOKE-{uuid.uuid4().hex[:8].upper()}",
        # A reserved test domain: the server never hands these to a real email provider.
        "email": "smoke-test@example.invalid", "email_confirm": "smoke-test@example.invalid"})
    check("candidate can check in", resp.status_code == 201, resp.text[:200])
    session_id = resp.json()["session_id"]
    api = f"{base}/api/sessions/{session_id}"
    auth = {"Authorization": f"Bearer {resp.json()['token']}"}
    try:
        resp = requests.post(f"{api}/start", headers=auth, timeout=TIMEOUT,
                             json={"calibration": {"yaw": 0.5, "pitch": -1.0, "samples": 30}})
        check("exam starts", resp.ok, resp.text[:200])

        time.sleep(2.5)
        event_id, now = str(uuid.uuid4()), int(time.time() * 1000)
        resp = requests.post(f"{api}/events", headers=auth, timeout=TIMEOUT, json={
            "id": event_id, "type": "no_face", "started_at": now - 2000, "client_now": now,
            "duration_ms": 2000, "ongoing": False})
        check("event is accepted", resp.status_code == 201, resp.text[:200])
        if ws:
            event = live_event(ws, session_id)
            check("dashboard receives it live", bool(event) and event["id"] == event_id)
        resp = requests.post(f"{api}/events/{event_id}/snapshot", timeout=TIMEOUT,
                             headers={**auth, "Content-Type": "image/jpeg"}, data=snapshot_bytes())
        check("snapshot is stored", resp.status_code == 201, resp.text[:200])
        blocked = requests.get(f"{base}/admin/snapshots/{event_id}", timeout=TIMEOUT)
        check("snapshot is private", blocked.status_code == 401, blocked.status_code)
        resp = requests.get(f"{api}/paper", headers=auth, timeout=TIMEOUT)
        paper = resp.json() if resp.ok else {}
        check("questions load", bool(paper.get("questions")), resp.text[:200])
        check("answer key stays on the server", '"correct' not in resp.text)
        first = paper["questions"][0]
        check("the paper is only an outline", "text" not in first, first)
        resp = requests.post(f"{api}/questions/{first['id']}/open", headers=auth, timeout=TIMEOUT)
        check("a question opens", resp.ok and bool(resp.json()["question"]["text"]),
              resp.text[:200])
        check("its answer key stays on the server", '"correct' not in resp.text)
        resp = requests.put(f"{api}/answers/{first['id']}", headers=auth, timeout=TIMEOUT,
                            json={"option": first["options"][0]["id"]})
        check("answer is saved", resp.ok, resp.text[:200])
        resp = requests.post(f"{api}/finish", headers=auth, json={}, timeout=TIMEOUT)
        check("exam can be submitted", resp.ok, resp.text[:200])

        if admin:
            image = admin.get(f"{base}/admin/snapshots/{event_id}", timeout=TIMEOUT)
            check("admin can open the snapshot", image.content[:2] == b"\xff\xd8",
                  image.status_code)
            report = admin.get(f"{base}/admin/sessions/{session_id}/report.pdf", timeout=TIMEOUT)
            check("PDF report downloads", report.content[:5] == b"%PDF-", report.status_code)
            detail = admin.get(f"{base}/admin/api/sessions/{session_id}", timeout=TIMEOUT).json()
            check("answers are marked", detail["session"]["result"].get("graded") is True,
                  detail["session"].get("result"))
    finally:
        if ws:
            ws.close()
        if admin:
            gone = admin.delete(f"{base}/admin/api/sessions/{session_id}", timeout=TIMEOUT)
            check("test session is deleted", gone.ok, gone.text[:200])
    print("\nAll checks passed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", help="address of the running server")
    parser.add_argument("--exam-code", default="DEMO-101")
    args = parser.parse_args()
    run(args.url.rstrip("/"), args.exam_code, os.environ.get("SMOKE_ADMIN_EMAIL", ""),
        os.environ.get("SMOKE_ADMIN_PASSWORD", ""))


if __name__ == "__main__":
    sys.exit(main())
