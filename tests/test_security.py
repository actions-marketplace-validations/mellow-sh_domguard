"""Security containment, SSRF/redirect blocking, Service Worker, and license tests."""

from __future__ import annotations

import functools
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.metadata as md
import os
from pathlib import Path
import re
import threading
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from domguard.physics import (
    _QuietHandler,
    _ephemeral_http_server,
    _is_allowed_file_url,
    _is_private_or_local_url,
    _is_same_origin,
    _resolve_contained_site_entry,
    check_page,
    check_site,
)

_FORBIDDEN_LICENSE_RE = re.compile(r"\b(?:agpl|gpl|lgpl|sspl|cc-by-nc|cc-by-sa|proprietary)\b", re.IGNORECASE)


def _start_handler(handler_cls: type[BaseHTTPRequestHandler]):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, f"http://127.0.0.1:{port}"


def test_same_origin_blocks_userinfo_port_and_host_spoofs() -> None:
    origin = "http://127.0.0.1:41234"
    assert _is_same_origin("http://127.0.0.1:41234/app.js", origin)
    assert not _is_same_origin("http://127.0.0.1:41235/app.js", origin)
    assert not _is_same_origin("https://127.0.0.1:41234/app.js", origin)
    assert not _is_same_origin("http://127.0.0.1@evil.example/app.js", origin)
    assert not _is_same_origin("http://user:pass@127.0.0.1:41234/app.js", origin)
    assert not _is_same_origin("http://127.0.0.1.evil.example:41234/app.js", origin)
    assert _is_same_origin("http://example.com:80/a", "http://example.com/b")
    assert _is_same_origin("https://example.com:443/a", "https://example.com/b")


def test_private_or_local_url_blocks_loopback_rfc1918_metadata_and_ipv6() -> None:
    for blocked in (
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://172.16.0.10/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://localhost:8080/",
        "http://sub.localhost/",
        "http://printer.local/",
    ):
        assert _is_private_or_local_url(blocked), f"Expected blocked: {blocked}"
    assert not _is_private_or_local_url("https://93.184.216.34/")


def test_file_url_containment_blocks_escape(tmp_path: Path) -> None:
    root = tmp_path / "report_dir"
    root.mkdir()
    inside = root / "report.html"
    inside.write_text("<h1>ok</h1>", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    assert _is_allowed_file_url(inside.as_uri(), root)
    assert not _is_allowed_file_url(outside.as_uri(), root)
    assert not _is_allowed_file_url("file://evil.example/c$/secret.txt", root)
    assert not _is_allowed_file_url("http://127.0.0.1:8080/admin", root)


def test_check_site_rejects_entry_path_traversal_unc_and_nul(tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (tmp_path / "outside.html").write_text("<h1>secret</h1>", encoding="utf-8")
    for bad in ("../outside.html", r"\\server\share\x.html", "//host/x.html", "index\x00.html", "C:\\Windows\\win.ini", "C:index.html", "."):
        assert _resolve_contained_site_entry(site, bad) is None, bad
        with pytest.raises(ValueError, match="escapes site root"):
            check_site(site, entry_paths=[bad])


def test_quiet_handler_disables_directory_listings_and_symlink_escape(tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (site / "plain.html").write_text("<h1>ok</h1>", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET", encoding="utf-8")

    symlink_created = False
    link_path = site / "escape.txt"
    try:
        os.symlink(outside, link_path)
        symlink_created = True
    except OSError:
        symlink_created = False

    with _ephemeral_http_server(site) as base_url:
        # Directory without index.html must return 403.
        with pytest.raises(HTTPError) as exc_dir:
            urlopen(f"{base_url}/", timeout=5)
        assert exc_dir.value.code == 403

        # Regular sibling inside root remains readable.
        with urlopen(f"{base_url}/plain.html", timeout=5) as resp:
            assert resp.status == 200
            assert b"<h1>ok</h1>" in resp.read()

        # Escaping symlink (when OS supports creating symlinks) must return 403.
        if symlink_created:
            with pytest.raises(HTTPError) as exc_sym:
                urlopen(f"{base_url}/escape.txt", timeout=5)
            assert exc_sym.value.code == 403


def test_redirect_guard_blocks_cross_origin_and_file_scheme_and_allows_same_origin(tmp_path: Path) -> None:
    secret_file = tmp_path / "secret.html"
    secret_file.write_text("<h1>SECRET_LOCAL</h1>", encoding="utf-8")
    b_hits: list[str] = []

    class HandlerB(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            b_hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h1>server B</h1>")

    srv_b, url_b = _start_handler(HandlerB)

    class HandlerA(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/to-b":
                self.send_response(302)
                self.send_header("Location", f"{url_b}/pwn")
                self.end_headers()
                return
            if self.path == "/to-file":
                self.send_response(302)
                self.send_header("Location", secret_file.as_uri())
                self.end_headers()
                return
            if self.path == "/old":
                self.send_response(302)
                self.send_header("Location", "/new.html")
                self.end_headers()
                return
            if self.path == "/new.html":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<!DOCTYPE html><html><body><h1>Redirect target ok</h1></body></html>")
                return
            self.send_error(404)

    srv_a, url_a = _start_handler(HandlerA)
    try:
        rep_b = check_page(f"{url_a}/to-b", allow_external=False, viewports=[(1440, 900)])
        assert not rep_b.ok()
        assert any(f.rule == "BLOCKED_REDIRECT" for f in rep_b.findings), rep_b.findings
        assert b_hits == [], f"Cross-origin redirect leaked request to server B: {b_hits}"

        rep_file = check_page(f"{url_a}/to-file", allow_external=False, viewports=[(1440, 900)])
        assert not rep_file.ok()
        assert any(f.rule == "BLOCKED_REDIRECT" for f in rep_file.findings), rep_file.findings

        rep_same = check_page(
            f"{url_a}/old",
            allow_external=False,
            viewports=[(1440, 900)],
            required_literals=["Redirect target ok"],
        )
        assert rep_same.ok(), f"Expected same-origin redirect to pass, got: {rep_same.findings}"
    finally:
        srv_a.shutdown()
        srv_a.server_close()
        srv_b.shutdown()
        srv_b.server_close()


def test_service_worker_is_blocked() -> None:
    sw_fetched: list[str] = []

    class SwHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/sw.js":
                sw_fetched.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.end_headers()
                self.wfile.write(b"self.addEventListener('fetch', () => {});")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"""<!DOCTYPE html><html><body>
                <p id="status">pending</p>
                <script>
                  if (navigator.serviceWorker) {
                    navigator.serviceWorker.register('/sw.js')
                      .then(() => { document.getElementById('status').textContent = 'SW_REGISTERED'; })
                      .catch(() => { document.getElementById('status').textContent = 'SW_BLOCKED'; });
                  } else {
                    document.getElementById('status').textContent = 'SW_UNAVAILABLE';
                  }
                </script></body></html>"""
            )

    srv, base_url = _start_handler(SwHandler)
    try:
        rep = check_page(f"{base_url}/", allow_external=False, viewports=[(1440, 900)])
        assert sw_fetched == [], f"Service Worker script should not be fetched when blocked: {sw_fetched}"
        assert not any("SW_REGISTERED" in (f.snippet or "") for f in rep.findings)
    finally:
        srv.shutdown()
        srv.server_close()


def test_runtime_dependencies_are_permissive() -> None:
    seen: set[str] = set()
    queue = ["domguard"]
    while queue:
        pkg = queue.pop(0)
        norm = re.sub(r"[-_.]+", "-", pkg).lower()
        if norm in seen:
            continue
        seen.add(norm)
        meta = md.metadata(pkg)
        lic = " ".join(
            [
                meta.get("License-Expression") or "",
                meta.get("License") or "",
                " ".join(meta.get_all("Classifier") or []),
            ]
        )
        assert not _FORBIDDEN_LICENSE_RE.search(lic), f"Disallowed license on {pkg}: {lic[:200]}"
        for req in md.requires(pkg) or []:
            if "extra ==" in req:
                continue
            dep_name = re.split(r"[\s\[<>=!~;@]", req, maxsplit=1)[0].strip()
            if dep_name:
                queue.append(dep_name)
    assert {"domguard", "playwright", "coloraide", "selectolax", "markdown-it-py"} <= seen


def test_backslash_shorthand_ipv4_dns_fail_closed_and_windows_unc(tmp_path: Path) -> None:
    from unittest.mock import patch

    from domguard.physics import _is_valid_http_redirect

    for bad_url in (
        r"http://169.254.169.254\latest/meta-data/",
        r"http://127.0.0.1\admin",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://127.1/",
    ):
        assert not _is_valid_http_redirect(
            bad_url,
            allow_external=True,
            allowed_origin=None,
            block_private_dest=True,
        ), f"Expected SSRF blocked: {bad_url}"

    # DNS failure must fail closed on redirects when block_private_dest=True.
    with patch("domguard.physics.socket.getaddrinfo", side_effect=OSError("DNS fail")):
        assert not _is_valid_http_redirect(
            "https://unresolvable.example.invalid/x",
            allow_external=True,
            allowed_origin=None,
            block_private_dest=True,
        )

    # Windows UNC file:// URLs must be rejected before Win32 Path.resolve().
    root = tmp_path / "offline_root"
    root.mkdir()
    for unc_url in (
        "file://localhost//127.0.0.1/domguard-test/x.png",
        "file:////127.0.0.1/domguard-test/x.png",
        r"file:///\\127.0.0.1\domguard-test\x.png",
    ):
        assert not _is_allowed_file_url(unc_url, root), f"Expected UNC blocked: {unc_url}"


def test_cross_directory_redirect_preserves_base_url_assets_and_cookies() -> None:
    import base64

    hits: list[str] = []
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )

    class SubRedirectHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            hits.append(self.path)
            if self.path == "/old":
                self.send_response(302)
                self.send_header("Location", "/sub/page.html")
                self.send_header("Set-Cookie", "dg_sess=ok; Path=/")
                self.end_headers()
                return
            if self.path == "/sub/page.html":
                ck = self.headers.get("Cookie", "")
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    f'<!DOCTYPE html><html><head><link rel="stylesheet" href="style.css"></head>'
                    f'<body><p id="ck">{ck}</p><img src="pixel.png" width="40" height="40" alt="px"></body></html>'.encode("utf-8")
                )
                return
            if self.path == "/sub/style.css":
                self.send_response(200)
                self.send_header("Content-Type", "text/css")
                self.end_headers()
                self.wfile.write(b"body{background:#fff;color:#111;margin:0;padding:16px}")
                return
            if self.path == "/sub/pixel.png":
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.end_headers()
                self.wfile.write(png)
                return
            self.send_error(404)

    srv, base_url = _start_handler(SubRedirectHandler)
    try:
        rep = check_page(
            f"{base_url}/old",
            allow_external=False,
            viewports=[(1440, 900)],
            required_literals=["dg_sess=ok"],
        )
        assert rep.ok(), f"Expected redirected subpage to pass, got: {rep.findings}"
        assert "/sub/style.css" in hits
        assert "/sub/pixel.png" in hits
    finally:
        srv.shutdown()
        srv.server_close()


def test_two_hop_redirect_blocks_cross_origin_and_dual_index_symlink(tmp_path: Path) -> None:
    b_hits: list[str] = []

    class HandlerB(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            b_hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"secret")

    srv_b, url_b = _start_handler(HandlerB)

    class HandlerA(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/hop1":
                self.send_response(302)
                self.send_header("Location", "/hop2")
                self.end_headers()
                return
            if self.path == "/hop2":
                self.send_response(302)
                self.send_header("Location", f"{url_b}/pwn")
                self.end_headers()
                return
            self.send_error(404)

    srv_a, url_a = _start_handler(HandlerA)
    try:
        rep = check_page(f"{url_a}/hop1", allow_external=False, viewports=[(1440, 900)])
        assert not rep.ok()
        assert any(f.rule == "BLOCKED_REDIRECT" for f in rep.findings)
        assert b_hits == []
    finally:
        srv_a.shutdown()
        srv_a.server_close()
        srv_b.shutdown()
        srv_b.server_close()

    # Dual-index symlink escape: escaping index.html + benign index.htm must return 403.
    site = tmp_path / "dual_idx"
    sub = site / "sub"
    sub.mkdir(parents=True)
    outside = tmp_path / "outside_secret.html"
    outside.write_text("<h1>LEAKED</h1>", encoding="utf-8")
    (sub / "index.htm").write_text("<h1>BENIGN</h1>", encoding="utf-8")
    try:
        os.symlink(outside, sub / "index.html")
        symlink_ok = True
    except OSError:
        symlink_ok = False
    if symlink_ok:
        with _ephemeral_http_server(site) as base_url:
            with pytest.raises(HTTPError) as exc:
                urlopen(f"{base_url}/sub/", timeout=5)
            assert exc.value.code == 403


def test_websocket_and_popup_blocked_offline(tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html><body>
      <h1>WS Offline Test</h1>
      <button id="pop" type="button" onclick="window.open('https://evil.example.invalid/pop')">Open</button>
      <script>
        try { new WebSocket('wss://evil.example.invalid/exfil'); } catch (_e) {}
      </script>
    </body></html>"""
    p = tmp_path / "ws_offline.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, offline=True, interactive=True, viewports=[(1440, 900)])
    assert any(f.rule == "OFFLINE_ASSET_LEAK" and "wss://" in f.snippet for f in rep.findings), rep.findings
