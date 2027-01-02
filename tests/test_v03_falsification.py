"""Falsification benchmark for domguard v0.3.0: planted bugs (100% catch) and 6 clean UI fixtures (0 FP)."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

import pytest

from domguard import check_page


def _start_server(handler_cls: type[BaseHTTPRequestHandler]):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_rtl_zero_golden_bulma_trap_severity_ltr_island_and_diff_rtl(tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
      * { box-sizing: border-box; }
      body { margin: 0; padding: 24px; background: #fff; color: #111827; font-family: system-ui, sans-serif; }
      .menu-list { list-style: none; margin: 0; padding: 0; width: 280px; }
      .menu-list a {
        display: block;
        color: #111827;
        text-decoration: none;
        text-align: left;
        border-left: 3px solid #2563eb;
        padding: 8px 8px 8px 20px;
      }
      .mirror-bad {
        position: relative;
        width: 300px;
        height: 44px;
        background: #f1f5f9;
      }
      .mirror-bad .pin-left {
        position: absolute;
        left: 16px;
        top: 8px;
        width: 60px;
        height: 24px;
        background: #0f172a;
        color: #fff;
      }
      .clipped-badge {
        position: fixed;
        top: 12px;
        right: -18px;
        width: 100px;
        height: 28px;
        background: #1d4ed8;
        color: #fff;
      }
      .ltr-island {
        direction: ltr;
        text-align: left;
        border-left: 3px solid #0f766e;
        padding: 8px 8px 8px 20px;
        background: #f8fafc;
        color: #0f172a;
        margin-top: 12px;
      }
      .hidden-rtl {
        display: none;
        text-align: left;
        border-left: 4px solid #dc2626;
        padding-left: 24px;
      }
    </style></head><body>
      <ul class="menu-list">
        <li><a class="bulma-link" href="#settings">الإعدادات العامة</a></li>
      </ul>
      <div class="mirror-bad">
        <div class="pin-left">Pin</div>
      </div>
      <div class="clipped-badge">Badge</div>
      <pre class="ltr-island" dir="ltr"><code>domguard check ./dist --diff-rtl</code></pre>
      <p class="hidden-rtl">نص مخفي يجب تجاهله</p>
    </body></html>"""
    p = tmp_path / "rtl_trap.html"
    p.write_text(html, encoding="utf-8")

    rep = check_page(p, viewports=[(1440, 900)], diff_rtl=True)
    by_rule: dict[str, list] = {}
    for f in rep.findings:
        by_rule.setdefault(f.rule, []).append(f)

    assert "RTL_PHYSICAL_TEXT_ALIGN" in by_rule, rep.findings
    assert all(f.severity == "error" for f in by_rule["RTL_PHYSICAL_TEXT_ALIGN"])

    assert "RTL_PHYSICAL_BORDER_ASYMMETRY" in by_rule, rep.findings
    assert all(f.severity == "warn" for f in by_rule["RTL_PHYSICAL_BORDER_ASYMMETRY"]), by_rule["RTL_PHYSICAL_BORDER_ASYMMETRY"]

    assert "RTL_PHYSICAL_PADDING_ASYMMETRY" in by_rule, rep.findings
    assert all(f.severity == "warn" for f in by_rule["RTL_PHYSICAL_PADDING_ASYMMETRY"])

    assert "RTL_VIEWPORT_CLIP" in by_rule, rep.findings
    assert "RTL_DIFF_MIRROR_MISMATCH" in by_rule, rep.findings
    assert any("pin-left" in f.selector for f in by_rule["RTL_DIFF_MIRROR_MISMATCH"]), by_rule["RTL_DIFF_MIRROR_MISMATCH"]

    # LTR island and hidden elements must yield 0 RTL_PHYSICAL_* false positives.
    phys_sels = " | ".join(
        f.selector
        for r in ("RTL_PHYSICAL_TEXT_ALIGN", "RTL_PHYSICAL_BORDER_ASYMMETRY", "RTL_PHYSICAL_PADDING_ASYMMETRY")
        for f in by_rule.get(r, [])
    )
    assert "ltr-island" not in phys_sels, phys_sels
    assert "hidden-rtl" not in phys_sels, phys_sels

    # Verify original dir="rtl" was restored after --diff-rtl.
    dr_meta = rep.metrics[p.name]["viewports"]["1440x900"]["diff_rtl"]
    assert dr_meta["restored"] is True and dr_meta["mismatches"] >= 1


def test_agent_stability_drift_occluded_detached_and_animation_exclusion(tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      body { margin: 0; padding: 24px; background: #fff; color: #111; font-family: system-ui, sans-serif; }
      .row { margin: 16px 0; }
      button { min-width: 140px; min-height: 40px; padding: 8px 16px; font-size: 14px; }
      #btn-occluded { position: fixed; bottom: 24px; left: 24px; z-index: 10; }
      #overlay { position: fixed; bottom: 0; left: 0; right: 0; height: 90px; background: rgba(15, 23, 42, 0.96); color: #fff; z-index: 100; display: none; }
      #promo { display: none; height: 140px; background: #fef3c7; }
      @keyframes pulse { from { opacity: 1; } to { opacity: 0.7; } }
      #btn-animated { animation: pulse 0.8s linear infinite alternate; }
    </style></head><body>
      <div id="promo">Late promo banner</div>
      <div class="row"><button id="btn-drift" type="button">Continue</button></div>
      <div class="row"><button id="btn-detach" type="button">Temporary Action</button></div>
      <div class="row"><button id="btn-animated" type="button">Loading Spinner</button></div>
      <button id="btn-occluded" type="button">Accept Plan</button>
      <div id="overlay">Cookie Consent Overlay</div>
      <script>
        setTimeout(() => {
          document.getElementById('promo').style.display = 'block';
          document.getElementById('overlay').style.display = 'block';
          const d = document.getElementById('btn-detach');
          if (d) d.remove();
        }, 850);
      </script>
    </body></html>"""
    p = tmp_path / "stability.html"
    p.write_text(html, encoding="utf-8")

    rep = check_page(p, viewports=[(1440, 900)], check_agent_stability=True, settle_ms=800)
    by_rule: dict[str, list] = {}
    for f in rep.findings:
        by_rule.setdefault(f.rule, []).append(f)

    assert any("btn-drift" in f.selector for f in by_rule.get("AGENT_TARGET_DRIFT", [])), rep.findings
    assert any("btn-occluded" in f.selector and "overlay" in f.message for f in by_rule.get("AGENT_TARGET_OCCLUDED", [])), rep.findings
    assert any("btn-detach" in f.selector for f in by_rule.get("AGENT_TARGET_DETACHED", [])), rep.findings
    assert not any("btn-animated" in f.selector for f in rep.findings if f.rule.startswith("AGENT_TARGET_")), rep.findings


def test_runtime_breakage_stuck_opacity_broken_img_http_404_and_pageerror() -> None:
    post_hits: list[str] = []

    class BreakHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
                    <link rel="stylesheet" href="/missing.css">
                    <style>
                      body { margin: 0; padding: 20px; background: #fff; color: #111; font-family: system-ui, sans-serif; }
                      .stuck { opacity: 0; height: 120px; width: 400px; padding: 16px; }
                    </style></head><body>
                      <h1>Runtime Checks</h1>
                      <section class="stuck"><p>This section failed its reveal transition and stayed invisible.</p></section>
                      <img id="bad-img" src="/missing.png" width="80" height="80" alt="missing">
                      <script>setTimeout(() => { throw new Error('uncaught-runtime-boom'); }, 10);</script>
                    </body></html>"""
                )
                return
            self.send_error(404)

        def do_POST(self) -> None:
            post_hits.append(self.path)
            self.send_response(200)
            self.end_headers()

    srv, base_url = _start_server(BreakHandler)
    try:
        rep = check_page(f"{base_url}/", viewports=[(1440, 900)], allow_external=False)
        rules = {f.rule for f in rep.findings}
        assert "STUCK_OPACITY_ZERO" in rules, rep.findings
        assert "BROKEN_IMAGE" in rules, rep.findings
        assert "BROKEN_ASSET_REQUEST" in rules, rep.findings
        assert "PAGE_RUNTIME_ERROR" in rules, rep.findings
        assert post_hits == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_safe_interactions_a11y_tab_contrast_dialog_escape_and_safety_wall() -> None:
    post_hits: list[str] = []

    class SafeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
                      body { margin: 0; padding: 24px; background: #fff; color: #111; font-family: system-ui, sans-serif; }
                      button:not(.tiny-ctl), summary { min-height: 32px; padding: 6px 12px; }
                      .panel[hidden] { display: none; }
                      .low-contrast { background: #ffffff; color: #d4d4d8; padding: 8px; }
                      .scroll-box { height: 70px; width: 280px; overflow-y: auto; border: 1px solid #cbd5e1; padding: 8px; }
                      .tight-wrap { display: flex; gap: 2px; margin-top: 8px; }
                      .tiny-ctl { width: 16px; height: 16px; padding: 0; font-size: 9px; }
                      .fake-modal { display: none; position: fixed; top: 80px; left: 80px; width: 300px; height: 140px; background: #fff; border: 1px solid #111; padding: 16px; z-index: 50; }
                    </style></head><body>
                      <button id="bad-label" type="button" aria-label="Open preferences">Settings</button>
                      <button id="danger-btn" type="button" aria-expanded="false">Delete Account</button>

                      <div role="tablist">
                        <button id="tab-a" role="tab" aria-selected="true" aria-controls="panel-a">Overview</button>
                        <button id="tab-b" role="tab" aria-selected="false" aria-controls="panel-b">Billing</button>
                      </div>
                      <div id="panel-a" role="tabpanel" class="panel"><p>Clean overview text.</p></div>
                      <div id="panel-b" role="tabpanel" class="panel" hidden>
                        <p class="low-contrast">Hidden tab low contrast failure text.</p>
                      </div>

                      <details>
                        <summary>Logs</summary>
                        <div class="scroll-box" id="unfocusable-log">
                          <p>Line 1</p><p>Line 2</p><p>Line 3</p><p>Line 4</p><p>Line 5</p><p>Line 6</p>
                        </div>
                      </details>

                      <button id="exp-btn" type="button" aria-expanded="false" aria-controls="exp-panel">More tools</button>
                      <div id="exp-panel" hidden>
                        <div class="tight-wrap">
                          <button id="t1" class="tight tiny-ctl" type="button">A</button>
                          <button id="t2" class="tight tiny-ctl" type="button">B</button>
                        </div>
                      </div>

                      <button id="open-trap" type="button" aria-haspopup="dialog" aria-controls="trap-dlg">Open Trap</button>
                      <div id="trap-dlg" class="fake-modal" role="dialog"><p>Escape cannot close me.</p></div>

                      <script>
                        document.getElementById('danger-btn').onclick = () => {
                          document.body.dataset.danger = 'CLICKED';
                          fetch('/danger-post', { method: 'POST', body: 'boom' }).catch(() => {});
                        };
                        document.getElementById('tab-b').onclick = () => {
                          document.getElementById('panel-a').hidden = true;
                          document.getElementById('panel-b').hidden = false;
                          document.getElementById('tab-a').setAttribute('aria-selected', 'false');
                          document.getElementById('tab-b').setAttribute('aria-selected', 'true');
                          fetch('/telemetry-post', { method: 'POST', body: 'ping' }).catch(() => {});
                        };
                        document.getElementById('exp-btn').onclick = () => {
                          document.getElementById('exp-panel').hidden = false;
                          document.getElementById('exp-btn').setAttribute('aria-expanded', 'true');
                        };
                        document.getElementById('open-trap').onclick = () => {
                          document.getElementById('trap-dlg').style.display = 'block';
                        };
                      </script>
                    </body></html>"""
                )
                return
            self.send_error(404)

        def do_POST(self) -> None:
            post_hits.append(self.path)
            self.send_response(200)
            self.end_headers()

    srv, base_url = _start_server(SafeHandler)
    try:
        rep = check_page(f"{base_url}/", viewports=[(1440, 900)], check_interactions=True, allow_external=False)
        rules = {f.rule for f in rep.findings}
        assert "LABEL_IN_NAME" in rules, rep.findings
        assert "WCAG_CONTRAST_FAIL" in rules, rep.findings
        assert "SCROLL_REGION_NO_TABINDEX" in rules, rep.findings
        assert any(f.rule == "SCROLL_REGION_NO_TABINDEX" and "@safe:" in f.viewport for f in rep.findings), rep.findings
        assert "TARGET_SIZE_SMALL" in rules, rep.findings
        assert any(f.rule == "TARGET_SIZE_SMALL" and f.selector in {"#t1", "#t2"} for f in rep.findings), rep.findings
        assert "INTERACTIVE_DIALOG_ESCAPE_TRAP" in rules, rep.findings
        # Non-GET requests must be aborted and destructive button must never trigger.
        assert post_hits == [], f"Safety wall leaked POST requests: {post_hits}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_dark_mode_and_mobile_390_check(tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      :root { color-scheme: light dark; --bg: #ffffff; --fg: #111827; }
      body { margin: 0; padding: 16px; background: var(--bg); color: var(--fg); font-family: system-ui, sans-serif; }
      .card { max-width: 100%; }
      @media (prefers-color-scheme: dark) {
        :root { --bg: #0f172a; --fg: #f8fafc; }
        .dark-bad-contrast { color: #1e293b; background: #0f172a; }
      }
      @media (prefers-color-scheme: dark) and (max-width: 480px) {
        .dark-mobile-wide { width: 520px; background: #1e293b; padding: 12px; }
      }
    </style></head><body>
      <div class="card">
        <h1>Responsive Theme Check</h1>
        <p class="dark-bad-contrast">Becomes unreadable in dark mode.</p>
        <div class="dark-mobile-wide">Overflows only in dark mode on 390px mobile.</div>
      </div>
    </body></html>"""
    p = tmp_path / "dark_mobile.html"
    p.write_text(html, encoding="utf-8")

    rep = check_page(p, viewports=[(1440, 900)], check_dark=True, check_mobile=True)
    assert "390x844" in rep.viewports
    light_errors = [f for f in rep.findings if f.viewport in {"1440x900", "390x844"} and f.severity == "error"]
    assert light_errors == [], f"Expected 0 light-mode errors, got: {light_errors}"

    dark_mob = [f for f in rep.findings if f.viewport == "390x844@dark"]
    dark_mob_rules = {f.rule for f in dark_mob}
    assert "HORIZONTAL_VIEWPORT_OVERFLOW" in dark_mob_rules, rep.findings
    assert "WCAG_CONTRAST_FAIL" in dark_mob_rules, rep.findings


_CLEAN_FIXTURES: dict[str, str] = {
    "01_en_saas_landing.html": """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      :root { color-scheme: light dark; --bg: #ffffff; --surface: #f8fafc; --fg: #0f172a; --muted: #334155; --accent: #0f766e; --line: #cbd5e1; }
      @media (prefers-color-scheme: dark) {
        :root { --bg: #0b1120; --surface: #111827; --fg: #f8fafc; --muted: #cbd5e1; --accent: #14b8a6; --line: #334155; }
      }
      * { box-sizing: border-box; }
      body { margin: 0; font-family: system-ui, sans-serif; background: var(--bg); color: var(--fg); line-height: 1.5; }
      header, main { max-width: 960px; margin-inline: auto; padding: 20px; }
      header { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--line); }
      .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; margin-block: 20px; }
      .card { background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 16px; }
      .tabs { display: flex; gap: 8px; margin-block: 12px; }
      button, summary { min-height: 40px; min-width: 44px; padding: 8px 14px; font-size: 14px; border: 1px solid var(--line); background: var(--surface); color: var(--fg); border-radius: 6px; cursor: pointer; }
      [hidden] { display: none; }
      a { color: var(--accent); padding: 6px 8px; display: inline-block; }
    </style></head><body>
      <header><strong>LedgerSync</strong><a href="#pricing">Pricing</a></header>
      <main>
        <h1>Automated reconciliation for small teams</h1>
        <div class="grid">
          <article class="card"><h2>Fast imports</h2><p style="color:var(--muted)">Upload bank CSV files in seconds.</p></article>
          <article class="card"><h2>Audit trail</h2><p style="color:var(--muted)">Every adjustment stays traceable.</p></article>
        </div>
        <div class="tabs" role="tablist">
          <button id="t1" role="tab" aria-selected="true" aria-controls="p1">Monthly</button>
          <button id="t2" role="tab" aria-selected="false" aria-controls="p2">Annual</button>
        </div>
        <div id="p1" role="tabpanel" class="card"><p>Starter plan: $29/mo billed monthly.</p></div>
        <div id="p2" role="tabpanel" class="card" hidden><p>Starter plan: $24/mo billed annually.</p></div>
        <details><summary>Security notes</summary><p>All exports stay encrypted at rest.</p></details>
      </main>
      <script>
        document.getElementById('t1').onclick = () => {
          document.getElementById('p1').hidden = false;
          document.getElementById('p2').hidden = true;
          document.getElementById('t1').setAttribute('aria-selected', 'true');
          document.getElementById('t2').setAttribute('aria-selected', 'false');
        };
        document.getElementById('t2').onclick = () => {
          document.getElementById('p1').hidden = true;
          document.getElementById('p2').hidden = false;
          document.getElementById('t1').setAttribute('aria-selected', 'false');
          document.getElementById('t2').setAttribute('aria-selected', 'true');
        };
      </script>
    </body></html>""",
    "02_ar_rtl_dashboard.html": """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
      :root { color-scheme: light dark; --bg: #f8fafc; --surface: #ffffff; --fg: #0f172a; --muted: #334155; --line: #cbd5e1; --brand: #047857; }
      @media (prefers-color-scheme: dark) {
        :root { --bg: #0f172a; --surface: #1e293b; --fg: #f8fafc; --muted: #cbd5e1; --line: #334155; --brand: #34d399; }
      }
      * { box-sizing: border-box; }
      body { margin: 0; font-family: system-ui, sans-serif; background: var(--bg); color: var(--fg); line-height: 1.65; }
      main { max-width: 960px; margin-inline: auto; padding: 20px; }
      .callout { background: var(--surface); border-inline-start: 4px solid var(--brand); padding-block: 12px; padding-inline-start: 16px; padding-inline-end: 12px; margin-block: 16px; }
      .table-wrap { max-width: 100%; overflow-x: auto; background: var(--surface); border: 1px solid var(--line); border-radius: 8px; }
      table { width: 100%; border-collapse: collapse; min-width: 460px; }
      th, td { padding: 10px 14px; text-align: start; border-bottom: 1px solid var(--line); }
      .nav-btn { min-height: 40px; padding: 8px 16px; background: var(--surface); color: var(--fg); border: 1px solid var(--line); border-radius: 6px; }
    </style></head><body>
      <main>
        <h1>لوحة متابعة الطلبات</h1>
        <p class="callout">للدعم الفني تواصل عبر <bdi dir="ltr">+20 100 555 0144</bdi> أو راجع الفاتورة <bdi dir="ltr">#ORD-2026-00412</bdi>.</p>
        <div class="table-wrap">
          <table>
            <thead><tr><th>الباقة</th><th>السعر</th><th>الحالة</th></tr></thead>
            <tbody>
              <tr><td>الأساسية</td><td><bdi dir="ltr">250 EGP</bdi></td><td>نشط</td></tr>
              <tr><td>الشركات</td><td><bdi dir="ltr">1,250 EGP</bdi></td><td>نشط</td></tr>
            </tbody>
          </table>
        </div>
        <p style="margin-block-start:16px"><button class="nav-btn" type="button" aria-label="تحديث البيانات">تحديث</button></p>
      </main>
    </body></html>""",
    "03_docs_tabs_dialog_scroll.html": """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      :root { color-scheme: light dark; --bg: #ffffff; --surface: #f1f5f9; --fg: #0f172a; --line: #cbd5e1; }
      @media (prefers-color-scheme: dark) {
        :root { --bg: #0f172a; --surface: #1e293b; --fg: #f8fafc; --line: #475569; }
      }
      * { box-sizing: border-box; }
      body { margin: 0; padding: 20px; background: var(--bg); color: var(--fg); font-family: system-ui, sans-serif; line-height: 1.5; }
      main { max-width: 820px; margin-inline: auto; }
      button { min-height: 36px; min-width: 36px; padding: 6px 14px; background: var(--surface); color: var(--fg); border: 1px solid var(--line); border-radius: 6px; cursor: pointer; }
      .log-box { height: 90px; overflow-y: auto; border: 1px solid var(--line); padding: 10px; background: var(--surface); margin-block: 16px; }
      dialog { background: var(--surface); color: var(--fg); border: 1px solid var(--line); border-radius: 8px; padding: 20px; max-width: 340px; }
    </style></head><body>
      <main>
        <h1>API Reference</h1>
        <p>
          <button type="button" aria-label="Save draft settings">Save draft</button>
          <button type="button" aria-label="Close notice">X</button>
          <button id="open-help" type="button" aria-haspopup="dialog" aria-controls="help-dlg">Help</button>
        </p>
        <div class="log-box" tabindex="0" aria-label="Release notes log">
          <p>Release 1.0 added initial parser support.</p>
          <p>Release 1.1 added JSON output formatting.</p>
          <p>Release 1.2 improved timeout handling.</p>
          <p>Release 1.3 added offline verification mode.</p>
        </div>
        <dialog id="help-dlg">
          <h2>Keyboard shortcuts</h2>
          <p>Press Escape to close this dialog.</p>
          <button id="close-help" type="button">Close</button>
        </dialog>
      </main>
      <script>
        const dlg = document.getElementById('help-dlg');
        document.getElementById('open-help').onclick = () => dlg.showModal();
        document.getElementById('close-help').onclick = () => dlg.close();
      </script>
    </body></html>""",
    "04_pricing_matrix_spaced_target.html": """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      :root { color-scheme: light dark; --bg: #fafaf9; --surface: #ffffff; --fg: #1c1917; --line: #d6d3d1; }
      @media (prefers-color-scheme: dark) {
        :root { --bg: #1c1917; --surface: #292524; --fg: #fafaf9; --line: #57534e; }
      }
      * { box-sizing: border-box; }
      body { margin: 0; padding: 20px; background: var(--bg); color: var(--fg); font-family: system-ui, sans-serif; }
      main { max-width: 880px; margin-inline: auto; }
      .table-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); }
      table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
      th, td { padding: 12px 14px; text-align: start; border-bottom: 1px solid var(--line); }
      .iso-info { display: inline-flex; align-items: center; justify-content: center; width: 24px; height: 24px; margin-block-start: 40px; border: 1px solid var(--line); background: var(--surface); color: var(--fg); font-size: 12px; padding: 0; border-radius: 50%; }
    </style></head><body>
      <main>
        <h1>Hosting Matrix</h1>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Tier</th><th>Memory</th><th>Monthly</th></tr></thead>
            <tbody>
              <tr><td>Starter</td><td>4 GB</td><td>$19/mo</td></tr>
              <tr><td>Growth</td><td>16 GB</td><td>$49/mo</td></tr>
            </tbody>
          </table>
        </div>
        <button class="iso-info" type="button" aria-label="More pricing info">?</button>
      </main>
    </body></html>""",
    "05_settings_accordion_animation.html": """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      :root { color-scheme: light dark; --bg: #ffffff; --surface: #f8fafc; --fg: #0f172a; --line: #cbd5e1; }
      @media (prefers-color-scheme: dark) {
        :root { --bg: #0f172a; --surface: #1e293b; --fg: #f8fafc; --line: #334155; }
      }
      * { box-sizing: border-box; }
      body { margin: 0; padding: 20px; background: var(--bg); color: var(--fg); font-family: system-ui, sans-serif; }
      main { max-width: 720px; margin-inline: auto; }
      label { display: inline-flex; align-items: center; gap: 8px; min-height: 40px; padding: 6px 10px; }
      button, summary { min-height: 40px; padding: 8px 14px; background: var(--surface); color: var(--fg); border: 1px solid var(--line); border-radius: 6px; cursor: pointer; }
      @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
      .spinner-btn { animation: spin 4s linear infinite; }
      [hidden] { display: none; }
      .panel { padding: 12px; border: 1px solid var(--line); background: var(--surface); margin-block: 8px; }
    </style></head><body>
      <main>
        <h1>Workspace Settings</h1>
        <form onsubmit="return false;">
          <p><label><input type="checkbox" checked> Enable email digests</label></p>
          <p><button type="submit">Save Changes</button></p>
        </form>
        <p><button id="faq-btn" type="button" aria-expanded="false" aria-controls="faq-panel">Show FAQ</button></p>
        <div id="faq-panel" class="panel" hidden><p>Exports run every midnight UTC.</p></div>
        <details><summary>Retention policy</summary><p>Logs remain available for 90 days.</p></details>
        <p style="margin-block-start:20px"><button class="spinner-btn" type="button" aria-label="Syncing status">Sync</button></p>
      </main>
      <script>
        document.getElementById('faq-btn').onclick = () => {
          const btn = document.getElementById('faq-btn');
          const panel = document.getElementById('faq-panel');
          const open = btn.getAttribute('aria-expanded') === 'true';
          btn.setAttribute('aria-expanded', String(!open));
          panel.hidden = open;
        };
      </script>
    </body></html>""",
    "06_he_rtl_editorial.html": """<!DOCTYPE html><html lang="he" dir="rtl"><head><meta charset="utf-8"><style>
      :root { color-scheme: light dark; --bg: #fafaf9; --surface: #f5f5f4; --fg: #1c1917; --line: #d6d3d1; --accent: #0f766e; }
      @media (prefers-color-scheme: dark) {
        :root { --bg: #1c1917; --surface: #292524; --fg: #fafaf9; --line: #57534e; --accent: #2dd4bf; }
      }
      * { box-sizing: border-box; }
      body { margin: 0; padding: 20px; background: var(--bg); color: var(--fg); font-family: system-ui, sans-serif; line-height: 1.7; }
      article { max-width: 720px; margin-inline: auto; }
      blockquote { margin-inline: 0; border-inline-start: 4px solid var(--accent); padding-block: 8px; padding-inline-start: 16px; padding-inline-end: 8px; background: var(--surface); }
      pre[dir="ltr"] { direction: ltr; text-align: left; border-left: 3px solid var(--accent); padding: 12px 12px 12px 18px; background: var(--surface); overflow-x: auto; }
    </style></head><body>
      <article>
        <h1>מדריך עיצוב דו-כיווני</h1>
        <p>עבודה נכונה עם מאפיינים לוגיים מאפשרת פריסה סימטרית בין עברית לאנגלית.</p>
        <blockquote>ציטוט מדויק המשתמש בגבול לוגי בתחילת השורה.</blockquote>
        <pre dir="ltr"><code>domguard check ./site --diff-rtl --check-dark</code></pre>
      </article>
    </body></html>""",
}


@pytest.mark.parametrize(("name", "html"), sorted(_CLEAN_FIXTURES.items()))
def test_clean_fixtures_zero_false_positives_all_v03_flags(tmp_path: Path, name: str, html: str) -> None:
    p = tmp_path / name
    p.write_text(html, encoding="utf-8")
    rep = check_page(
        p,
        viewports=[(1440, 900)],
        diff_rtl=True,
        check_agent_stability=True,
        settle_ms=300,
        check_interactions=True,
        check_dark=True,
        check_mobile=True,
    )
    assert rep.error_count == 0, f"{name} produced errors: {rep.findings}"
    assert rep.warn_count == 0, f"{name} produced warnings: {rep.findings}"


def test_wcag_258_isolated_small_target_clearance_exempt(tmp_path: Path) -> None:
    p = tmp_path / "spaced_18px.html"
    p.write_text(
        """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
          body { margin: 0; padding: 40px; background: #fff; color: #111; font-family: system-ui, sans-serif; }
          .iso-info { width: 18px; height: 18px; padding: 0; font-size: 11px; border: 1px solid #94a3b8; border-radius: 50%; background: #fff; color: #111; }
          .far-btn { margin-top: 48px; min-height: 36px; padding: 6px 14px; }
        </style></head><body>
          <button class="iso-info" type="button" aria-label="More pricing info">?</button>
          <div><button class="far-btn" type="button">Continue</button></div>
        </body></html>""",
        encoding="utf-8",
    )
    rep = check_page(p, viewports=[(1440, 900)], check_interactions=True)
    assert not any(f.rule == "TARGET_SIZE_SMALL" for f in rep.findings), rep.findings
