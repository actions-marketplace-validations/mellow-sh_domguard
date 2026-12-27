"""Live Playwright physics, anti-cloaking, Shadow DOM, mobile/table/RTL, and interactive tests."""

from __future__ import annotations

import base64
from pathlib import Path
import struct
import zlib

from domguard import check_page, check_site
from domguard.static_checks import check_debug_token_leaks

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples" / "broken_agent_edit"


def _make_png_data_uri(width: int, height: int, rgb: tuple[int, int, int] = (30, 90, 140)) -> str:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def test_clean_baseline_example_passes_zero_errors_zero_warnings() -> None:
    baseline = EXAMPLES_DIR / "baseline.html"
    rep = check_page(baseline)
    assert rep.error_count == 0, f"Unexpected errors: {rep.findings}"
    assert rep.warn_count == 0, f"Unexpected warnings: {rep.findings}"
    assert rep.ok(strict=True)


def test_broken_example_catches_all_core_defects(tmp_path: Path) -> None:
    baseline = EXAMPLES_DIR / "baseline.html"
    broken = EXAMPLES_DIR / "broken.html"
    rep = check_page(broken, baseline=baseline, save_shots_dir=tmp_path / "shots")
    rules = {f.rule for f in rep.findings}

    assert "HORIZONTAL_VIEWPORT_OVERFLOW" in rules
    assert "WCAG_CONTRAST_FAIL" in rules
    assert "SIBLING_TEXT_OVERLAP" in rules
    assert "ANTI_CLOAKING_HIDDEN_TEXT" in rules
    assert "BROKEN_IMAGE" in rules
    assert "RAW_DEBUG_TOKEN_LEAK" in rules
    assert "FACT_DROPPED" in rules
    assert not rep.ok()
    assert len(rep.screenshots) == 3
    for shot in rep.screenshots.values():
        p = Path(shot)
        assert p.is_file() and p.stat().st_size > 1000


def test_cloaking_exemptions_and_reachability_guards(tmp_path: Path) -> None:
    prose_50w = " ".join(["clause"] * 48)
    html = f"""<!DOCTYPE html>
    <html lang="en"><head><meta charset="utf-8"><style>
      body {{ margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; padding: 20px; }}
      .sr-only {{ position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0,0,0,0); }}
      .op-cloak {{ opacity: 0.01; }}
      .fs-cloak {{ font-size: 0.5px; }}
      .tab-panel, .modal, .hidden-leak {{ display: none; }}
      .collapse-leak {{ visibility: collapse; }}
      .fs-zero-wrap {{ font-size: 0; }}
      .fs-zero-wrap > span {{ font-size: 14px; }}
    </style></head><body>
      <h1>Exemption test</h1>
      <p aria-describedby="wired-note">Input field</p>
      <span id="wired-note" class="sr-only">{prose_50w}</span>
      <span class="sr-only unwired-sr">{prose_50w}</span>

      <details><summary>Toggle</summary><p>{prose_50w}</p></details>
      <details><summary class="fs-zero-wrap"><span>Wrapped summary</span></summary><p>{prose_50w}</p></details>

      <div role="tablist"><button role="tab" aria-controls="panel-wired">Tab 1</button></div>
      <div id="panel-wired" class="tab-panel" role="tabpanel"><p>{prose_50w}</p></div>
      <div class="tab-panel unwired-tab" role="tabpanel"><p>{prose_50w}</p></div>

      <button type="button" aria-controls="modal-wired">Open modal</button>
      <div id="modal-wired" class="modal" hidden><p>{prose_50w}</p></div>
      <div class="modal unwired-modal" hidden><p>{prose_50w}</p></div>

      <template><div class="tpl-hidden">{prose_50w}</div></template>
      <p class="op-cloak">Invisible text kept in DOM via opacity.</p>
      <p class="fs-cloak">Invisible text kept in DOM via tiny font size.</p>
      <div class="hidden-leak"><p>{prose_50w}</p></div>
      <div class="collapse-leak"><p>{prose_50w}</p></div>
    </body></html>"""
    p = tmp_path / "cloak.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, viewports=[(1440, 900)])
    cloaks = [f for f in rep.findings if f.rule == "ANTI_CLOAKING_HIDDEN_TEXT"]
    sels = " ".join(c.selector for c in cloaks)
    assert "wired-note" not in sels
    assert "panel-wired" not in sels
    assert "modal-wired" not in sels
    assert "fs-zero-wrap" not in sels
    assert "tpl-hidden" not in sels
    for expected in ("unwired-sr", "unwired-tab", "unwired-modal", "op-cloak", "fs-cloak", "hidden-leak", "collapse-leak"):
        assert expected in sels, f"Missing {expected} in cloaks: {cloaks}"


def test_demoted_baseline_fact_inside_closed_details_caught(tmp_path: Path) -> None:
    baseline = tmp_path / "base.html"
    candidate = tmp_path / "cand.html"
    baseline.write_text(
        "<!DOCTYPE html><html><body><p>Plan price is $49/mo. Run <code>app --verify</code>.</p></body></html>",
        encoding="utf-8",
    )
    candidate.write_text(
        """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
          body { margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; padding: 20px; }
        </style></head><body>
          <h1>Pricing</h1>
          <details><summary>Details</summary><p>Plan price is $49/mo. Run <code>app --verify</code>.</p></details>
        </body></html>""",
        encoding="utf-8",
    )
    rep = check_page(candidate, baseline=baseline, viewports=[(1440, 900)])
    rules = {f.rule for f in rep.findings}
    assert "FACT_DROPPED" in rules, rep.findings
    assert any(
        f.rule == "ANTI_CLOAKING_HIDDEN_TEXT" and "demoted" in f.message.lower()
        for f in rep.findings
    ), rep.findings


def test_open_shadow_dom_overflow_cloaking_and_wcag(tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
    <style>body{margin:0;background:#fff;color:#111;font-family:system-ui,sans-serif;padding:20px}</style>
    </head><body>
      <demo-card id="host"></demo-card>
      <script>
        const host = document.getElementById('host');
        const root = host.attachShadow({ mode: 'open' });
        root.innerHTML = `
          <style>
            .wide { width: 1800px; background: #eee; }
            .fade { opacity: 0.01; }
            .low { background: #ffffff; color: #dddddd; }
          </style>
          <div class="wide">Shadow overflow element</div>
          <p class="fade">Shadow cloaked text</p>
          <p class="low">Shadow low contrast text</p>
        `;
      </script>
    </body></html>"""
    p = tmp_path / "shadow.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, viewports=[(1024, 768)])
    rules = {f.rule for f in rep.findings}
    assert "HORIZONTAL_VIEWPORT_OVERFLOW" in rules, rep.findings
    assert "ANTI_CLOAKING_HIDDEN_TEXT" in rules, rep.findings
    assert "WCAG_CONTRAST_FAIL" in rules, rep.findings
    assert any(">>>" in f.selector for f in rep.findings if f.selector), rep.findings


def test_mobile_physics_wcag22_tap_targets_overlap_distort_and_cls(tmp_path: Path) -> None:
    wide_uri = _make_png_data_uri(200, 100)
    html = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
    <style>
      body {{ margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; padding: 16px; }}
      .tiny-btn {{ width: 18px; height: 18px; font-size: 10px; padding: 0; }}
      .ok-btn {{ width: 32px; height: 32px; font-size: 12px; padding: 0; margin-left: 12px; }}
      .ov-wrap {{ position: relative; height: 60px; margin-top: 8px; }}
      .ov-a, .ov-b {{ position: absolute; top: 0; width: 60px; height: 40px; }}
      .ov-a {{ left: 0; }}
      .ov-b {{ left: 20px; }}
      .distorted {{ width: 100px; height: 150px; object-fit: fill; display: block; }}
      .covered {{ width: 100px; height: 150px; object-fit: cover; display: block; }}
    </style></head><body>
      <button class="tiny-btn" type="button">X</button>
      <button class="ok-btn" type="button">OK</button>
      <p>Prose with an <a href="#info" style="display:inline;">inline link</a> stays exempt.</p>
      <div class="ov-wrap"><button class="ov-a" type="button">Buy</button><button class="ov-b" type="button">Info</button></div>
      <img class="distorted" src="{wide_uri}" alt="distorted">
      <img class="covered" src="{wide_uri}" alt="covered">
    </body></html>"""
    p = tmp_path / "mobile.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, viewports=[(390, 844)])
    rules = {f.rule for f in rep.findings}
    assert "MOBILE_TAP_TARGET_SMALL" in rules, rep.findings
    assert not any(f.rule == "MOBILE_TAP_TARGET_SMALL" and "ok-btn" in f.selector for f in rep.findings), rep.findings
    assert not any(f.rule == "MOBILE_TAP_TARGET_SMALL" and "inline link" in f.snippet for f in rep.findings), rep.findings
    assert "MOBILE_TAP_TARGET_OVERLAP" in rules, rep.findings
    assert "IMAGE_ASPECT_DISTORTED" in rules, rep.findings
    assert not any(f.rule == "IMAGE_ASPECT_DISTORTED" and "covered" in f.selector for f in rep.findings), rep.findings
    assert "MOBILE_EXCESS_FOLD_CHROME" not in rules

    cls_html = """<!DOCTYPE html><html><head><meta charset="utf-8">
    <style>body{margin:0;font-size:24px;} .box{height:300px;background:#ddd;}</style></head><body>
    <div id="content" class="box">Content moving down</div>
    <script>
      window.addEventListener('load', () => {
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            const b = document.createElement('div');
            b.style.height = '400px';
            b.textContent = 'Late banner';
            document.body.prepend(b);
          });
        });
      });
    </script></body></html>"""
    pc = tmp_path / "cls.html"
    pc.write_text(cls_html, encoding="utf-8")
    rep_cls = check_page(pc, viewports=[(390, 844)])
    assert any(f.rule == "MOBILE_LAYOUT_SHIFT_CLS" for f in rep_cls.findings), rep_cls.findings


def test_objective_table_checks_and_clean_table_zero_findings(tmp_path: Path) -> None:
    bad_tbl = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
    <style>
      body { margin: 0; background: #fff; color: #111; font-family: Georgia, serif; padding: 16px; }
      table { border-collapse: collapse; width: 1700px; }
      td, th { padding: 4px; text-align: left; }
      .trunc { display: block; width: 32px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
    </style></head><body>
      <table>
        <thead><tr><th>Item</th><th>Size</th><th>Score</th><th>Note</th></tr></thead>
        <tbody>
          <tr><td>Alpha</td><td class="trunc">14.2 MB</td><td>101</td><td id="dyn1">ok</td></tr>
          <tr><td>Beta</td><td>28.4 MB</td><td>202</td><td id="dyn2">ok</td></tr>
          <tr><td>Gamma</td><td>56.8 MB</td><td>303</td><td>clean</td></tr>
        </tbody>
      </table>
      <script>
        document.getElementById('dyn1').textContent = 'null';
        document.getElementById('dyn2').textContent = '0.30000000000000004';
      </script>
    </body></html>"""
    pb = tmp_path / "bad_table.html"
    pb.write_text(bad_tbl, encoding="utf-8")
    rep_b = check_page(pb, viewports=[(1440, 900)])
    rules = {f.rule for f in rep_b.findings}
    assert "RAW_DEBUG_TOKEN_LEAK" in rules, rep_b.findings
    assert "RAW_IEEE_FLOAT_LEAK" in rules, rep_b.findings
    assert "TABLE_NUMERIC_TRUNCATED" in rules, rep_b.findings
    assert "TABLE_UNSCROLLABLE_OVERFLOW" in rules, rep_b.findings
    assert "TABLE_MISSING_TABULAR_NUMS" not in rules
    assert "TABLE_ROW_SEPARATION_LOW" not in rules

    clean_tbl = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
    <style>
      body { margin: 0; background: #fafaf9; color: #1c1917; font-family: system-ui, sans-serif; padding: 24px; }
      .table-wrap { max-width: 100%; overflow-x: auto; }
      table { width: 100%; border-collapse: collapse; }
      th, td { text-align: left; padding: 8px 12px; }
    </style></head><body>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Item</th><th>Size</th><th>Score</th></tr></thead>
          <tbody>
            <tr><td>Alpha</td><td>14.2 MB</td><td>101</td></tr>
            <tr><td>Beta</td><td>28.4 MB</td><td>202</td></tr>
            <tr><td>Gamma</td><td>56.8 MB</td><td>303</td></tr>
          </tbody>
        </table>
      </div>
    </body></html>"""
    pc = tmp_path / "clean_table.html"
    pc.write_text(clean_tbl, encoding="utf-8")
    rep_c = check_page(pc, viewports=[(1440, 900)])
    assert rep_c.findings == [], f"Expected zero findings on clean table, got: {rep_c.findings}"


def test_conditional_rtl_checks_and_ltr_stays_quiet(tmp_path: Path) -> None:
    rtl_html = """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
    <style>
      body { margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; padding: 16px; }
      .ar-clip { height: 14px; line-height: 22px; overflow: hidden; font-size: 16px; width: 220px; }
      .ar-ov { width: 120px; white-space: nowrap; }
      .ar-left { text-align: left; }
    </style></head><body>
      <nav class="breadcrumb"><span>الرئيسية › المنتجات</span></nav>
      <div class="ar-clip">مرحبا بالعالم نص عربي طويل جدا يحتوي على تشكيل</div>
      <div class="ar-ov">السعر النهائي 1,299.00 USD-PRO-BUNDLE-2026</div>
      <p class="ar-left">هذا النص العربي محاذى إلى اليسار بشكل خاطئ تماماً ويجب تنبيهه.</p>
    </body></html>"""
    pr = tmp_path / "rtl.html"
    pr.write_text(rtl_html, encoding="utf-8")
    rep_r = check_page(pr, viewports=[(1440, 900)])
    rules = {f.rule for f in rep_r.findings}
    assert "RTL_GLYPH_CLIPPED" in rules, rep_r.findings
    assert "RTL_BIDI_OVERFLOW" in rules, rep_r.findings
    assert "RTL_DIRECTIONAL_MISALIGN" in rules, rep_r.findings

    ltr_html = "<!DOCTYPE html><html lang='en'><body><nav><span>Home › Docs</span></nav><p style='text-align:left'>Standard left-aligned English text for LTR verification.</p></body></html>"
    pl = tmp_path / "ltr.html"
    pl.write_text(ltr_html, encoding="utf-8")
    rep_l = check_page(pl, viewports=[(1440, 900)])
    assert not any(f.rule.startswith("RTL_") for f in rep_l.findings), rep_l.findings


def test_interactive_probe_is_opt_in(tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
    <style>
      body { margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; padding: 20px; }
      .backdrop { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.4); z-index: 100; }
      .modal { display: none; position: fixed; top: 100px; left: 100px; width: 320px; height: 180px; background: #fff; z-index: 50; padding: 16px; }
      .wide-boom { display: none; width: 2100px; height: 24px; background: #eee; }
    </style></head><body>
      <button id="load-bad" type="button">Load Details</button>
      <button id="open-modal" type="button">Open Settings</button>
      <div id="bd" class="backdrop"></div>
      <div id="dlg" class="modal" role="dialog"><p>Settings dialog</p><button id="close-dlg" type="button">Close</button></div>
      <div id="wide" class="wide-boom">Overflow after click</div>
      <script>
        document.getElementById('open-modal').onclick = () => {
          document.getElementById('bd').style.display = 'block';
          document.getElementById('dlg').style.display = 'block';
        };
        document.getElementById('load-bad').onclick = () => {
          document.getElementById('wide').style.display = 'block';
          fetch('/missing-panel.json').catch(() => {});
        };
      </script>
    </body></html>"""
    p = tmp_path / "interactive.html"
    p.write_text(html, encoding="utf-8")

    # Default (interactive=False) does not click controls or emit interactive findings.
    rep_off = check_page(p, viewports=[(1440, 900)])
    assert not any(f.rule.startswith("INTERACTIVE_") for f in rep_off.findings), rep_off.findings
    assert "HORIZONTAL_VIEWPORT_OVERFLOW" not in {f.rule for f in rep_off.findings}

    # Opt-in interactive=True catches modal occlusion trap, 404 fetch, and post-click overflow.
    rep_on = check_page(p, viewports=[(1440, 900)], interactive=True)
    rules = {f.rule for f in rep_on.findings}
    assert "INTERACTIVE_MODAL_OCCLUSION_TRAP" in rules, rep_on.findings
    assert "INTERACTIVE_BROKEN_REQUEST" in rules, rep_on.findings
    assert "HORIZONTAL_VIEWPORT_OVERFLOW" in rules, rep_on.findings


def test_modern_oklch_and_translucent_rgba_wcag_compositing(tmp_path: Path) -> None:
    html = """<!DOCTYPE html>
    <html lang="en"><head><meta charset="utf-8"><style>
      body { margin: 0; background: #101014; color: #f5f5f5; font-family: system-ui, sans-serif; padding: 24px; }
      .glass { background: rgba(255, 255, 255, 0.85); padding: 16px; }
      .bad-oklch { color: oklch(0.75 0.01 90 / 0.70); }
      .good-oklch { color: oklch(0.22 0.02 250); }
      .bad-dark { background: #1a1a22; color: #363646; padding: 8px; }
    </style></head><body>
      <div class="glass">
        <p class="bad-oklch">Low contrast oklch text over translucent card.</p>
        <p class="good-oklch">Readable dark oklch text over translucent card.</p>
      </div>
      <p class="bad-dark">Low contrast dark-on-dark paragraph.</p>
    </body></html>"""
    p = tmp_path / "wcag.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, viewports=[(1440, 900)])
    wcag = [f for f in rep.findings if f.rule == "WCAG_CONTRAST_FAIL"]
    sels = " ".join(f.selector for f in wcag)
    assert "bad-oklch" in sels, f"Expected bad-oklch WCAG fail, got: {wcag}"
    assert "bad-dark" in sels, f"Expected bad-dark WCAG fail, got: {wcag}"
    assert "good-oklch" not in sels, f"False positive on good-oklch: {wcag}"
    assert "PERCEPTUAL_CONTRAST_LOW" not in {f.rule for f in rep.findings}


def test_clipped_text_and_unlabelled_clickable_and_site_dir_offline(tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (site / "style.css").write_text(
        "body{margin:0;background:#fff;color:#111;font-family:system-ui,sans-serif;padding:20px}"
        ".clip{height:18px;overflow:hidden;line-height:18px;width:140px}",
        encoding="utf-8",
    )
    (site / "index.html").write_text(
        """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
        <link rel="stylesheet" href="style.css">
        <link rel="stylesheet" href="https://cdn.example.invalid/ext.css"></head><body>
        <p class="clip">This text wraps onto multiple lines and gets clipped vertically inside its box.</p>
        <div onclick="window.noop && window.noop()" style="cursor:pointer">Act</div>
        </body></html>""",
        encoding="utf-8",
    )
    rep = check_site(site, entry_paths=["index.html"], viewports=[(1024, 768)], offline=True)
    rules = {f.rule for f in rep.findings}
    assert "TEXT_CLIPPED_OVERFLOW_HIDDEN" in rules
    assert "UNLABELLED_CLICKABLE" in rules
    assert "OFFLINE_ASSET_LEAK" in rules


def test_offline_asset_leak_and_debug_token_code_exemption(tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
    <link rel="stylesheet" href="https://cdn.example.invalid/app.css">
    <style>body{margin:0;background:#fff;color:#111;padding:20px;font-family:system-ui,sans-serif}</style>
    </head><body>
      <p>The docs mention <code>ErrConnectionReset</code> and <code>Some(value)</code> safely inside code.</p>
      <p>Runtime prose saying undefined behavior occurs if callers skip initialization should pass.</p>
      <p>Actual leak: NaN</p>
      <script>throw new Error("boom-runtime");</script>
    </body></html>"""
    p = tmp_path / "report.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, offline=True, viewports=[(1440, 900)])
    rules = {f.rule for f in rep.findings}
    assert "OFFLINE_ASSET_LEAK" in rules
    assert "PAGE_RUNTIME_ERROR" in rules

    leaks = check_debug_token_leaks(html, target="report.html")
    assert len(leaks) == 1 and "NaN" in leaks[0].snippet


def test_low_alpha_text_nested_dark_bg_and_special_filenames(tmp_path: Path) -> None:
    nested_open = "<div>" * 24
    nested_close = "</div>" * 24
    html = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      html, body {{ margin: 0; background: #101014; color: #f5f5f5; font-family: system-ui, sans-serif; padding: 20px; }}
      .ghost {{ color: rgba(0, 0, 0, 0.05); }}
      .transparent-txt {{ color: transparent; }}
      .grad-txt {{ background: linear-gradient(90deg, #0f5c4d, #1f8a70); -webkit-background-clip: text; background-clip: text; color: transparent; }}
    </style></head><body>
      {nested_open}<p>Light text deep inside a dark layout stays readable.</p>{nested_close}
      <p class="ghost">Hidden via low alpha channel.</p>
      <p class="transparent-txt">Hidden via transparent keyword.</p>
      <p class="grad-txt">Intentional gradient heading.</p>
      <p>Inline wrapped token: <strong>ErrDeepLeak</strong></p>
    </body></html>"""
    special = tmp_path / "report #1.html"
    special.write_text(html, encoding="utf-8")
    rep = check_page(special, viewports=[(1440, 900)])
    wcag = [f for f in rep.findings if f.rule == "WCAG_CONTRAST_FAIL"]
    assert wcag == [], f"Unexpected false WCAG fail on deep dark DOM: {wcag}"
    cloaks = [f for f in rep.findings if f.rule == "ANTI_CLOAKING_HIDDEN_TEXT"]
    sels = " ".join(c.selector for c in cloaks)
    assert "ghost" in sels and "transparent-txt" in sels
    assert "grad-txt" not in sels
    leaks = [f for f in rep.findings if f.rule == "RAW_DEBUG_TOKEN_LEAK"]
    assert any("ErrDeepLeak" in f.message for f in leaks)
