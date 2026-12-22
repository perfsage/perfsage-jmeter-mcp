"""Runs a generated locustfile with Locust headless against a local shop.

The shop issues fresh CSRF tokens, JWT-shaped tokens, sessions, cookies and cart
ids on every login and rejects anything it did not issue, so a run without
failures proves the correlation works. Needs the ``locust`` executable on PATH
(or ``PERFSAGE_LOCUST_BIN``); skipped otherwise.
"""

from __future__ import annotations

import csv
import http.server
import json
import os
import secrets
import shutil
import subprocess
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.generator.locust import write_locustfile
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder import har

pytestmark = pytest.mark.e2e

HAR = Path(__file__).parent / "recorder" / "fixtures" / "login_flow.har"
LOCUST = os.environ.get("PERFSAGE_LOCUST_BIN") or shutil.which("locust")


class _Shop:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.csrf: set[str] = set()
        self.sessions: dict[str, dict[str, str]] = {}
        self.carts: dict[str, str] = {}
        self.rejected: list[str] = []
        self.orders = 0


class _Handler(http.server.BaseHTTPRequestHandler):
    shop: _Shop

    def log_message(self, format: str, *args: Any) -> None:
        return None

    def _send(self, status: int, body: str, content_type: str, **headers: str) -> None:
        payload = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(payload)

    def _reject(self, reason: str) -> None:
        with self.shop.lock:
            self.shop.rejected.append(f"{self.command} {self.path}: {reason}")
        self._send(403, reason, "text/plain")

    def _session(self) -> dict[str, str] | None:
        auth = self.headers.get("Authorization", "")
        cookie = self.headers.get("Cookie", "")
        with self.shop.lock:
            for session_id, session in self.shop.sessions.items():
                bearer_ok = auth == f"Bearer {session['token']}"
                if bearer_ok and f"SESSION={session['cookie']}" in cookie:
                    return {"id": session_id, **session}
        return None

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        if parts.path == "/login":
            csrf = secrets.token_hex(16)
            with self.shop.lock:
                self.shop.csrf.add(csrf)
            html = (
                '<html><body><form><input type="hidden" name="csrf_token" '
                f'value="{csrf}"></form></body></html>'
            )
            self._send(200, html, "text/html")
            return
        if parts.path == "/api/cart":
            session = self._session()
            session_id = parse_qs(parts.query).get("session_id", [""])[0]
            if session is None or session["id"] != session_id:
                self._reject("unknown session, token or cookie")
                return
            cart_id = f"c-{secrets.randbelow(9000) + 1000}"
            with self.shop.lock:
                self.shop.carts[cart_id] = session_id
            self._send(200, json.dumps({"cart_id": cart_id, "items": []}), "application/json")
            return
        self._reject("unknown path")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        parts = urlsplit(self.path)
        if parts.path == "/api/auth/login":
            with self.shop.lock:
                known = body.get("csrf_token") in self.shop.csrf
            if not known or body.get("user") != "demo" or body.get("pass") != "demo":
                self._reject("bad csrf token or credentials")
                return
            session_id = str(uuid.uuid4())
            token = f"eyJ{secrets.token_urlsafe(8)}.{secrets.token_urlsafe(8)}.sig"
            cookie = secrets.token_hex(8)
            with self.shop.lock:
                self.shop.sessions[session_id] = {"token": token, "cookie": cookie}
            self._send(
                200,
                json.dumps({"token": token, "session_id": session_id}),
                "application/json",
                Set_Cookie=f"SESSION={cookie}; Path=/",
            )
            return
        segments = parts.path.strip("/").split("/")
        if segments[:2] == ["api", "cart"] and segments[3:] == ["checkout"]:
            cart_id = segments[2]
            session = self._session()
            with self.shop.lock:
                owner = self.shop.carts.get(cart_id)
            if session is None or owner != session["id"] or body.get("cart_id") != cart_id:
                self._reject("cart does not belong to this session")
                return
            with self.shop.lock:
                self.shop.orders += 1
            self._send(201, json.dumps({"order_id": f"o-{cart_id}"}), "application/json")
            return
        self._reject("unknown path")


@pytest.fixture()
def shop() -> Iterator[tuple[_Shop, str]]:
    state = _Shop()
    handler = type("Handler", (_Handler,), {"shop": state})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(LOCUST is None, reason="locust executable not found")
def test_generated_locustfile_runs_headless_without_failures(
    shop: tuple[_Shop, str], tmp_path: Path
) -> None:
    state, host = shop
    flow = har.load_har(HAR)
    report = engine.correlate(flow)
    locustfile = tmp_path / "locustfile.py"
    script = write_locustfile(
        engine.apply(flow, report),
        report,
        WorkloadProfile.ramp(threads=4, ramp_up_seconds=2, duration_seconds=6),
        path=locustfile,
    )
    assert [item.name for item in script.required_env] == ["PERFSAGE_SECRET_PASS"]
    assert '"pass":"demo"' not in script.source

    proc = subprocess.run(
        [
            str(LOCUST),
            "-f",
            str(locustfile),
            "--headless",
            "--host",
            host,
            "--csv",
            str(tmp_path / "run"),
            "--only-summary",
        ],
        env={**os.environ, "PERFSAGE_SECRET_PASS": "demo"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr[-2000:]
    with (tmp_path / "run_stats.csv").open(encoding="utf-8") as handle:
        rows = {row["Name"]: row for row in csv.DictReader(handle)}
    for name in (
        "GET /login",
        "POST /api/auth/login",
        "GET /api/cart",
        "POST /api/cart/${cart_id}/checkout",
    ):
        assert int(rows[name]["Request Count"]) > 0, name
        assert int(rows[name]["Failure Count"]) == 0, name
    assert state.rejected == []
    assert state.orders > 0
