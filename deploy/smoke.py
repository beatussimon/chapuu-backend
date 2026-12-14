"""Public release smoke test. Read-only, never creates production orders."""

import http.client
import ssl
import base64
import hashlib
import os
import re

if not __debug__:
    raise SystemExit("Run checks with assertions enabled")


def check(host, path, expected, method="GET", headers=None):
    h = http.client.HTTPSConnection(
        host, timeout=15, context=ssl.create_default_context()
    )
    h.request(method, path, headers=headers or {})
    r = h.getresponse()
    print(host, path.split("?")[0], method, r.status, flush=True)
    assert r.status in expected, (path, r.status)
    if r.status == 101:
        assert (
            r.getheader("Sec-WebSocket-Accept")
            == base64.b64encode(
                hashlib.sha1(
                    (
                        headers["Sec-WebSocket-Key"]
                        + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
                    ).encode()
                ).digest()
            ).decode()
        )
        h.close()
        return
    policies = r.headers.get_all("Strict-Transport-Security", [])
    assert len(policies) == 1, (host, path.split("?")[0], "Expected exactly one HSTS header")
    directives = sorted(part.strip().lower() for part in policies[0].split(";"))
    assert directives == ["includesubdomains", "max-age=3600", "preload"], (
        host, path.split("?")[0], "Unexpected HSTS policy"
    )
    body = r.read()
    h.close()
    if path.endswith(".png"):
        assert r.headers.get_content_type() == "image/png", (host, path, "Wrong PNG type")
        assert body.startswith(b"\x89PNG\r\n\x1a\n") and body.endswith(b"IEND\xaeB\x60\x82"), (
            host, path, "Invalid or incomplete PNG"
        )
    return body


for host in ("chapuu.com", "www.chapuu.com"):
    check(host, "/api/health/", [200])
    check(host, "/api/", [404])
    check(host, "/api/billing/", [404])
    for asset in ("/logo.png", "/favicon.png"):
        check(host, asset, [200])
    page = check(host, "/", [200])
    script = re.search(rb'<script[^>]+src="(/assets/[^"]+\.js)"', page)
    if script:
        check(host, script[1].decode(), [200], method="HEAD")
check("chapuu.com", "/api/orders/?confirmation=id", [200, 204, 401, 403], "OPTIONS")
check("chapuu.com", "/api/categories/", [200])
check("chapuu.com", "/static/admin/css/base.css", [200], "HEAD")
check("chapuu.com", "/media/receipts/chapuu-release-check.jpg", [404], "HEAD")
check(
    "chapuu.com",
    "/ws/billing/",
    [101],
    headers={
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
        "Origin": "https://chapuu.com",
    },
)
