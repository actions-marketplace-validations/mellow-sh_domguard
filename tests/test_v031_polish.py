"""Falsification tests for domguard v0.3.1: visual occlusion stack, width sweep, flex crush, aspect, and dead clicks."""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import struct
import sys
import threading
import zlib

import pytest

from domguard import check_page

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from test_v03_falsification import _CLEAN_FIXTURES  # noqa: E402


def _start_server(handler_cls: type[BaseHTTPRequestHandler]):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _make_png_data_uri(width: int, height: int, rgba: tuple[int, int, int, int] = (37, 99, 235, 255)) -> str:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw_row = b"\x00" + bytes(rgba) * width
    idat = zlib.compress(raw_row * height, level=6)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def test_agent_occlusion_pointer_events_none_popover_and_inset_corners(tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      * { box-sizing: border-box; }
      body { margin: 0; padding: 20px; background: #fff; color: #111; font-family: system-ui, sans-serif; }
      button { position: relative; min-width: 180px; min-height: 48px; padding: 10px 18px; font-size: 14px; }
      .row { position: relative; margin: 0 0 16px 0; height: 56px; }
      #pe-overlay {
        position: fixed;
        top: 16px;
        left: 16px;
        width: 210px;
        height: 56px;
        background: rgba(15, 23, 42, 0.85);
        opacity: 0.8;
        pointer-events: none;
        z-index: 40;
        display: none;
      }
      #pop-overlay {
        position: fixed;
        top: 88px;
        left: 16px;
        width: 210px;
        height: 56px;
        margin: 0;
        padding: 8px;
        border: 0;
        background: rgba(185, 28, 28, 0.85);
        color: #fff;
        pointer-events: none;
      }
      #corner-guard {
        position: fixed;
        top: 160px;
        left: 16px;
        width: 82px;
        height: 56px;
        background: rgba(15, 23, 42, 0.9);
        z-index: 30;
        display: none;
      }
      #transparent-portal {
        position: fixed;
        inset: 0;
        pointer-events: none;
        z-index: 90;
        background: transparent;
      }
      #faint-watermark {
        position: fixed;
        top: 232px;
        left: 16px;
        width: 210px;
        height: 56px;
        background: rgba(15, 23, 42, 0.9);
        opacity: 0.10;
        pointer-events: none;
        z-index: 50;
      }
      #behind-backdrop {
        position: fixed;
        top: 304px;
        left: 16px;
        width: 210px;
        height: 56px;
        background: rgba(30, 64, 175, 0.9);
        pointer-events: none;
        z-index: -1;
      }
    </style></head><body>
      <div id="transparent-portal"></div>
      <div class="row"><button id="cta-pe-none" type="button">Upgrade Now</button></div>
      <div class="row"><button id="cta-popover" type="button">Open Billing</button></div>
      <div class="row"><button id="cta-corner" type="button">Confirm Action</button></div>
      <div class="row"><button id="cta-faint" type="button">Save Draft</button></div>
      <div class="row"><button id="cta-behind" type="button">View Docs</button></div>

      <div id="pe-overlay"></div>
      <div id="pop-overlay" popover="manual">Banner</div>
      <div id="corner-guard"></div>
      <div id="faint-watermark"></div>
      <div id="behind-backdrop"></div>

      <script>
        setTimeout(() => {
          document.getElementById('pe-overlay').style.display = 'block';
          document.getElementById('corner-guard').style.display = 'block';
          const pop = document.getElementById('pop-overlay');
          if (pop && typeof pop.showPopover === 'function') pop.showPopover();
        }, 250);
      </script>
    </body></html>"""
    p = tmp_path / "occlusion_stack.html"
    p.write_text(html, encoding="utf-8")

    rep = check_page(p, viewports=[(1440, 900)], check_agent_stability=True, settle_ms=450)
    occ = [f for f in rep.findings if f.rule == "AGENT_TARGET_OCCLUDED"]
    occ_sels = {f.selector for f in occ}

    assert "#cta-pe-none" in occ_sels, occ
    assert any(f.selector == "#cta-pe-none" and "pointer-events:none" in f.message for f in occ), occ
    assert "#cta-popover" in occ_sels, occ
    assert "#cta-corner" in occ_sels, occ
    assert "#cta-faint" not in occ_sels, occ
    assert "#cta-behind" not in occ_sels, occ


def test_sweep_widths_media_breakpoints_bisection_cross_origin_and_no_reloads() -> None:
    root_hits = [0]

    class MidBreakHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/":
                root_hits[0] += 1
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
                    <link rel="stylesheet" href="https://blocked.example.invalid/x.css">
                    <style>
                      * { box-sizing: border-box; }
                      body { margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; }
                      .mid { width: 100%; padding: 12px; }
                      @media (min-width: 500px) and (max-width: 767px) {
                        .mid { width: 820px; background: #fef3c7; }
                      }
                    </style></head><body>
                      <div class="mid">Breakpoint-only overflow band.</div>
                    </body></html>"""
                )
                return
            self.send_error(404)

    class FixedCardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
                      * { box-sizing: border-box; }
                      body { margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; }
                      .fixed-card { width: 560px; padding: 12px; background: #e2e8f0; }
                    </style></head><body>
                      <div class="fixed-card">Breaks strictly below 560px.</div>
                    </body></html>"""
                )
                return
            self.send_error(404)

    class CleanHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
                  * { box-sizing: border-box; }
                  body { margin: 0; padding: 16px; background: #fff; color: #111; font-family: system-ui, sans-serif; }
                  main { max-width: 960px; margin: 0 auto; }
                </style></head><body><main><h1>Clean responsive page</h1><p>Fits everywhere.</p></main></body></html>"""
            )

    srv_a, url_a = _start_server(MidBreakHandler)
    try:
        # Default 1440x900 and 390x844 miss the [500, 767] overflow band.
        rep_miss = check_page(f"{url_a}/", viewports=[(1440, 900), (390, 844)], allow_external=False)
        assert not any(f.rule == "HORIZONTAL_VIEWPORT_OVERFLOW" for f in rep_miss.findings), rep_miss.findings

        root_hits[0] = 0
        rep_a = check_page(f"{url_a}/", viewports=[(1440, 900)], allow_external=False, sweep_widths=True)
        meta_a = rep_a.metrics[f"{url_a}/"]["viewports"]["1440x900"]["sweep_widths"]
        assert meta_a["reloads"] == 0
        assert root_hits[0] == 1, f"Expected single page load, saw {root_hits[0]} GET / hits"
        assert 500 in meta_a["media_breakpoints"] and 767 in meta_a["media_breakpoints"], meta_a
        assert any(f.rule == "VIEWPORT_BREAKPOINT_OVERFLOW" for f in rep_a.findings), rep_a.findings
        ranges_a = meta_a["breaking_ranges"]
        assert any(r["w_lo"] <= 500 and r["w_hi"] >= 767 for r in ranges_a), ranges_a
    finally:
        srv_a.shutdown()
        srv_a.server_close()

    srv_b, url_b = _start_server(FixedCardHandler)
    try:
        rep_b = check_page(f"{url_b}/", viewports=[(1440, 900)], allow_external=False, sweep_widths=True)
        meta_b = rep_b.metrics[f"{url_b}/"]["viewports"]["1440x900"]["sweep_widths"]
        assert meta_b["reloads"] == 0
        assert meta_b["bisection_steps"] >= 1, meta_b
        assert any(f.rule == "VIEWPORT_BREAKPOINT_OVERFLOW" for f in rep_b.findings), rep_b.findings
        ranges_b = meta_b["breaking_ranges"]
        assert len(ranges_b) >= 1 and 555 <= ranges_b[0]["w_hi"] <= 560, ranges_b
    finally:
        srv_b.shutdown()
        srv_b.server_close()

    srv_c, url_c = _start_server(CleanHandler)
    try:
        rep_c = check_page(f"{url_c}/", viewports=[(1440, 900)], allow_external=False, sweep_widths=True)
        assert not any(f.rule == "VIEWPORT_BREAKPOINT_OVERFLOW" for f in rep_c.findings), rep_c.findings
    finally:
        srv_c.shutdown()
        srv_c.server_close()


def test_flex_min_width_crush_and_clean_flex_zero_fp(tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      * { box-sizing: border-box; }
      body { margin: 0; padding: 16px; background: #fff; color: #111; font-family: system-ui, sans-serif; line-height: 1.4; }
      .row { display: flex; flex-direction: row; width: 410px; gap: 12px; margin-bottom: 20px; border: 1px solid #cbd5e1; padding: 8px; }
      .wide-sib { flex: 0 0 365px; background: #f1f5f9; padding: 8px; }
      #crushed { min-width: 0; font-size: 14px; line-height: 1.25; }
      #crushed-anywhere { min-width: 0; overflow-wrap: anywhere; font-size: 14px; line-height: 1.25; }
      .clean-nav { display: flex; gap: 16px; width: 420px; margin-bottom: 20px; }
      .clean-item { max-width: 110px; font-size: 14px; line-height: 1.4; }
      .stretch-row { display: flex; align-items: stretch; gap: 16px; width: 420px; margin-bottom: 20px; }
      #stretch-item { font-size: 14px; line-height: 1.4; background: #f8fafc; padding: 8px; }
      .tall-sib { height: 140px; width: 120px; background: #e2e8f0; }
      .card-row { display: flex; gap: 16px; width: 420px; margin-bottom: 20px; }
      #multi-card { width: 180px; background: #f8fafc; padding: 10px; }
      #vert-tag { writing-mode: vertical-rl; font-size: 14px; line-height: 1.2; height: 120px; }
    </style></head><body>
      <div class="row">
        <div class="wide-sib">Primary content column</div>
        <div id="crushed">Billing Plan Status Pro</div>
      </div>
      <div class="row">
        <div class="wide-sib">Primary content column</div>
        <div id="crushed-anywhere">BillingStatus</div>
      </div>
      <div class="clean-nav">
        <div class="clean-item">Account Overview</div>
        <div class="clean-item">Team Settings</div>
      </div>
      <div class="stretch-row">
        <div id="stretch-item">Active</div>
        <div class="tall-sib">Tall sibling</div>
      </div>
      <div class="card-row">
        <div id="multi-card"><h3>Starter</h3><p>$29/mo</p></div>
        <div id="vert-tag">Beta Label</div>
      </div>
    </body></html>"""
    p = tmp_path / "flex_crush.html"
    p.write_text(html, encoding="utf-8")

    rep = check_page(p, viewports=[(1440, 900)])
    crush = [f for f in rep.findings if f.rule == "FLEX_MIN_WIDTH_CRUSH"]
    crush_sels = {f.selector for f in crush}
    assert "#crushed" in crush_sels, rep.findings
    assert "#crushed-anywhere" in crush_sels, rep.findings
    assert "#stretch-item" not in crush_sels, crush
    assert "#multi-card" not in crush_sels, crush
    assert "#vert-tag" not in crush_sels, crush
    assert not any("clean-item" in s for s in crush_sels), crush


def test_image_aspect_distortion_threshold_and_object_fit_exemptions(tmp_path: Path) -> None:
    uri = _make_png_data_uri(200, 100)
    html = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      body {{ margin: 0; padding: 16px; background: #fff; color: #111; }}
      img {{ display: block; margin-bottom: 12px; }}
      #img-distorted {{ width: 240px; height: 100px; object-fit: fill; }}
      #img-cover {{ width: 240px; height: 100px; object-fit: cover; }}
      #img-contain {{ width: 240px; height: 100px; object-fit: contain; }}
      #img-none {{ width: 240px; height: 100px; object-fit: none; }}
      #img-natural {{ width: 200px; height: 100px; }}
    </style></head><body>
      <img id="img-distorted" src="{uri}" alt="distorted">
      <img id="img-cover" src="{uri}" alt="cover">
      <img id="img-contain" src="{uri}" alt="contain">
      <img id="img-none" src="{uri}" alt="none">
      <img id="img-natural" src="{uri}" alt="natural">
    </body></html>"""
    p = tmp_path / "img_aspect.html"
    p.write_text(html, encoding="utf-8")

    rep = check_page(p, viewports=[(1440, 900)])
    aspect = [f for f in rep.findings if f.rule == "IMAGE_ASPECT_DISTORTION"]
    aspect_sels = {f.selector for f in aspect}
    assert aspect_sels == {"#img-distorted"}, aspect


def test_silent_dead_interaction_detection_and_live_controls_zero_fp() -> None:
    class DeadCtrlHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/ping":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
                  body { margin: 0; padding: 20px; background: #fff; color: #111; font-family: system-ui, sans-serif; }
                  button { min-height: 36px; min-width: 80px; padding: 6px 12px; margin: 4px; }
                  [hidden] { display: none; }
                </style></head><body>
                  <div role="tablist">
                    <button id="dead-tab" role="tab" aria-selected="false">Dead Tab</button>
                    <button id="live-tab" role="tab" aria-selected="false" aria-controls="live-panel">Live Tab</button>
                  </div>
                  <div id="live-panel" role="tabpanel" hidden><p>Updated content.</p></div>

                  <button id="dead-acc" type="button" aria-expanded="false">Dead Accordion</button>
                  <button id="dead-dlg" type="button" aria-haspopup="dialog">Dead Dialog</button>

                  <button id="hash-btn" type="button" aria-expanded="false">Jump Hash</button>
                  <button id="pop-btn" type="button" popovertarget="live-pop">Show Tip</button>
                  <div id="live-pop" popover>Tooltip content</div>

                  <button id="get-btn" type="button" aria-controls="get-panel">Fetch Info</button>
                  <div id="get-panel" hidden><p>Info target</p></div>

                  <section id="sec" style="margin-top:40px;"><p>Anchor section</p></section>

                  <script>
                    document.getElementById('live-tab').onclick = () => {
                      document.getElementById('live-tab').setAttribute('aria-selected', 'true');
                      document.getElementById('live-panel').hidden = false;
                    };
                    document.getElementById('hash-btn').onclick = () => {
                      location.hash = '#sec';
                    };
                    document.getElementById('get-btn').onclick = () => {
                      fetch('/ping').catch(() => {});
                    };
                  </script>
                </body></html>"""
            )

    srv, base_url = _start_server(DeadCtrlHandler)
    try:
        rep = check_page(f"{base_url}/", viewports=[(1440, 900)], check_interactions=True, allow_external=False)
        dead = [f for f in rep.findings if f.rule == "SILENT_DEAD_INTERACTION"]
        dead_sels = {f.selector for f in dead}
        assert {"#dead-tab", "#dead-acc", "#dead-dlg"}.issubset(dead_sels), dead
        for live_sel in ("#live-tab", "#hash-btn", "#pop-btn", "#get-btn"):
            assert live_sel not in dead_sels, f"False positive on {live_sel}: {dead}"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize(("name", "html"), sorted(_CLEAN_FIXTURES.items()))
def test_clean_fixtures_zero_fp_with_all_v031_flags(tmp_path: Path, name: str, html: str) -> None:
    p = tmp_path / name
    p.write_text(html, encoding="utf-8")
    rep = check_page(
        p,
        viewports=[(1440, 900)],
        diff_rtl=True,
        check_agent_stability=True,
        settle_ms=200,
        check_interactions=True,
        check_dark=True,
        check_mobile=True,
        sweep_widths=True,
    )
    assert rep.error_count == 0, f"{name} produced errors: {rep.findings}"
    assert rep.warn_count == 0, f"{name} produced warnings: {rep.findings}"
