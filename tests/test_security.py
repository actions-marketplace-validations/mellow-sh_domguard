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
    for bad in ("../outside.html", r"\\server\share\x.html", "//host/x.html", "index\x00.html", "C:\\Windows\\win.ini", "."):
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
