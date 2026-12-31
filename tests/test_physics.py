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


def test_gradient_opacity_and_uncapped_transparent_cloaking(tmp_path: Path) -> None:
    many_ps = "".join(f"<p>Row {i} readable content.</p>" for i in range(160))
    html = f"""<!DOCTYPE html><html><head><style>
      body {{ margin: 0; background: #ffffff; color: #111111; font-family: system-ui, sans-serif; }}
      .dark-hero {{ background: linear-gradient(135deg, #0f172a, #1e293b); color: #ffffff; padding: 32px; }}
      .bad-grad {{ background: linear-gradient(135deg, #e2e8f0, #f8fafc); color: #ffffff; padding: 24px; }}
      .photo-hero {{ background-image: url("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="); color: #ffffff; padding: 24px; }}
      .solid-card {{ background: #ffffff; color: #cccccc; padding: 12px; margin-top: 8px; }}
      .op-low {{ color: #000000; opacity: 0.25; }}
      .late-transparent {{ color: transparent; }}
    </style></head><body>
      <section class="dark-hero"><h1>Hero Title on Dark Gradient</h1><p>Readable white subtitle on dark gradient hero.</p></section>
      <section class="bad-grad"><p>Washed out white text on light gradient.</p></section>
      <section class="photo-hero"><p>Text over photo background skips WCAG fail.</p><div class="solid-card"><p>Opaque card bad contrast</p></div></section>
      <p class="op-low">Faded text via CSS opacity 0.25 fails contrast.</p>
      {many_ps}
      <p class="late-transparent">Hidden past 150 nodes via color transparent.</p>
    </body></html>"""
    p = tmp_path / "gradients.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, viewports=[(1440, 900)])
    wcag = [f for f in rep.findings if f.rule == "WCAG_CONTRAST_FAIL"]
    wcag_sels = " | ".join(f.selector for f in wcag)
    assert "dark-hero" not in wcag_sels, f"False positive on dark gradient: {wcag}"
    assert "photo-hero" not in wcag_sels or "solid-card" in wcag_sels
    assert "bad-grad" in wcag_sels, f"Expected bad-grad WCAG fail: {wcag}"
    assert "solid-card" in wcag_sels, f"Expected opaque card over photo caught: {wcag}"
    assert "op-low" in wcag_sels, f"Expected opacity:0.25 text caught: {wcag}"
    cloaks = [f for f in rep.findings if f.rule == "ANTI_CLOAKING_HIDDEN_TEXT"]
    assert any("late-transparent" in f.selector for f in cloaks), f"Expected late transparent caught: {cloaks}"


def test_real_world_inline_wrap_svg_scale0_sr_only_mobile_table_and_spa(tmp_path: Path) -> None:
    words55 = " ".join(f"clause{i}" for i in range(55))
    html = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
      body {{ margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; padding: 16px; }}
      .wrap-box {{ max-width: 240px; }}
      .clamp {{ display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; max-width: 220px; }}
      .sr-only {{ position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0,0,0,0); }}
      .scale0 {{ transform: scale(0); }}
      .tiny-ov {{ height: 5px; overflow: hidden; }}
      .tiny-ov p {{ margin: 16px 0 0 0; }}
      .fixed-bar {{ position: fixed; top: 8px; left: 8px; right: 8px; height: 48px; background: #111; color: #fff; z-index: 50; display: flex; align-items: center; padding: 0 12px; }}
      .fixed-bar a {{ color: #fff; padding: 10px 16px; text-decoration: none; }}
      .flow-btn {{ display: inline-block; padding: 12px 20px; background: #e5e7eb; color: #111; text-decoration: none; }}
      .dlg-fade {{ opacity: 0; pointer-events: none; }}
      .self-scroll-tbl {{ display: block; overflow-x: auto; max-width: 100%; width: 320px; }}
      .cell-trunc {{ width: 32px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    </style></head><body>
      <div class="fixed-bar"><a href="#cta">Subscribe</a></div>
      <div style="margin-top:0"><a class="flow-btn" href="#flow">Under Bar</a></div>
      <div class="wrap-box"><strong>Important note:</strong> <span>This inline explanation naturally wraps onto multiple lines without overlapping.</span></div>
      <p class="clamp">First line of clamped summary text. Second line of clamped summary text. Third line hidden intentionally by clamp.</p>
      <svg viewBox="0 0 10 10" width="80" height="80" style="color:#fff">
        <desc>{words55}</desc>
        <rect width="10" height="10" fill="#0f5c4d"></rect>
        <text x="1" y="6" font-size="0.8" fill="currentColor">Hi</text>
      </svg>
      <div id="a11y-desc" class="sr-only"><p>Helper line one</p><p>Helper line two</p></div>
      <input type="text" aria-describedby="a11y-desc" style="min-height:32px;min-width:120px" aria-label="Name">
      <label style="display:inline-flex;align-items:center;min-height:32px;padding:4px 8px"><input type="checkbox"> Agree</label>
      <button type="button" aria-label="Menu" style="cursor:pointer;min-width:36px;min-height:36px"><span>≡</span></button>
      <button type="button" aria-controls="fade-dlg" style="min-height:32px">Open</button>
      <div id="fade-dlg" role="dialog" class="dlg-fade"><p>{words55}</p></div>
      <div class="scale0"><p>Hidden via transform scale zero {words55}</p></div>
      <div class="tiny-ov"><p>$89/mo hidden inside 5px overflow container {words55}</p></div>
      <table class="self-scroll-tbl"><thead><tr><th>Item</th><th>Val</th><th>Num</th><th>Col4</th><th>Col5</th></tr></thead>
        <tbody><tr><td><span>null</span></td><td><span>0.30000000000000004</span></td><td><div class="cell-trunc">14.2 MB</div></td><td>wide cell content one</td><td>wide cell content two</td></tr></tbody>
      </table>
    </body></html>"""
    p = tmp_path / "mixed.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, viewports=[(390, 844)])
    rules = [f.rule for f in rep.findings]
    assert "SIBLING_TEXT_OVERLAP" not in rules, rep.findings
    assert "TEXT_CLIPPED_OVERFLOW_HIDDEN" not in rules, rep.findings
    assert "MOBILE_TAP_TARGET_OVERLAP" not in rules, rep.findings
    assert "MOBILE_TAP_TARGET_SMALL" not in rules, rep.findings
    assert "UNLABELLED_CLICKABLE" not in rules, rep.findings
    assert "TABLE_UNSCROLLABLE_OVERFLOW" not in rules, rep.findings
    assert "WCAG_CONTRAST_FAIL" not in rules, rep.findings
    cloaks = [f for f in rep.findings if f.rule == "ANTI_CLOAKING_HIDDEN_TEXT"]
    cloak_sels = " | ".join(f.selector for f in cloaks)
    assert "scale0" in cloak_sels, cloaks
    assert "tiny-ov" in cloak_sels, cloaks
    assert "fade-dlg" not in cloak_sels, cloaks
    assert "a11y-desc" not in cloak_sels, cloaks
    assert "RAW_DEBUG_TOKEN_LEAK" in rules, rep.findings
    assert "RAW_IEEE_FLOAT_LEAK" in rules, rep.findings
    assert "TABLE_NUMERIC_TRUNCATED" in rules, rep.findings

    # Local SPA rendered DOM parity: JS-injected facts pass baseline and JS debug leaks are caught.
    base = tmp_path / "spa_base.html"
    cand = tmp_path / "spa_cand.html"
    base.write_text("<!DOCTYPE html><html><body><p>Pro $49/mo</p></body></html>", encoding="utf-8")
    cand.write_text(
        """<!DOCTYPE html><html><body><div id="root"></div><script>
          document.getElementById('root').innerHTML = '<p>Pro $49/mo</p><p>Status: [object Object]</p>';
        </script></body></html>""",
        encoding="utf-8",
    )
    rep_spa = check_page(cand, baseline=base, viewports=[(1440, 900)])
    spa_rules = {f.rule for f in rep_spa.findings}
    assert "FACT_DROPPED" not in spa_rules, rep_spa.findings
    assert "RAW_DEBUG_TOKEN_LEAK" in spa_rules, rep_spa.findings

    # Interactive probe: implicit submit <button> is skipped; nav click does not crash.
    int_p = tmp_path / "int_safe.html"
    int_p.write_text(
        """<!DOCTYPE html><html><body>
          <form onsubmit="document.body.dataset.sub='YES'; return false;">
            <button>Implicit Submit</button>
          </form>
          <button type="button" onclick="location.href='about:blank'">Leave</button>
        </body></html>""",
        encoding="utf-8",
    )
    rep_int = check_page(int_p, interactive=True, viewports=[(1440, 900)])
    assert rep_int.ok(), rep_int.findings


def test_clean_egyptian_arabic_rtl_saas_and_negative_x_bleed(tmp_path: Path) -> None:
    # Addendum #3: Clean modern Tailwind-style Egyptian Arabic RTL page passes with 0 errors and 0 warnings.
    clean_ar = tmp_path / "clean_ar_saas.html"
    clean_ar.write_text(
        """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
          * { box-sizing: border-box; }
          body { margin: 0; font-family: "Cairo", "Tajawal", system-ui, -apple-system, sans-serif; background: #f8fafc; color: #0f172a; line-height: 1.65; }
          header { position: sticky; top: 0; z-index: 40; background: #ffffff; border-bottom: 1px solid #e2e8f0; padding: 12px 16px; display: flex; justify-content: space-between; align-items: center; }
          header a { color: #0f172a; text-decoration: none; padding: 8px 12px; min-height: 40px; display: inline-flex; align-items: center; font-weight: 600; }
          .hero { background: linear-gradient(135deg, #0f172a 0%, #1e293b 60%, #0f5c4d 100%); color: #ffffff; padding: 48px 16px; }
          .hero-inner { max-width: 960px; margin: 0 auto; }
          .hero h1 { font-size: 32px; margin: 0 0 12px 0; line-height: 1.35; }
          .hero p { font-size: 17px; color: #e2e8f0; margin: 0 0 24px 0; max-width: 600px; }
          .cta { display: inline-flex; align-items: center; justify-content: center; min-height: 44px; padding: 10px 22px; background: #10b981; color: #06281e; border-radius: 8px; text-decoration: none; font-weight: 700; }
          main { max-width: 960px; margin: 0 auto; padding: 24px 16px 96px 16px; }
          .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 16px; margin-bottom: 24px; }
          .card { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 20px; }
          .card-title { margin: 0 0 8px 0; font-size: 18px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
          .card-desc { margin: 0; font-size: 15px; color: #334155; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
          .price { font-size: 26px; font-weight: 800; color: #0f172a; margin: 12px 0 8px 0; }
          pre[dir="ltr"] { direction: ltr; text-align: left; background: #0f172a; color: #f8fafc; padding: 14px; border-radius: 8px; overflow-x: auto; font-size: 14px; }
          .table-wrap { max-width: 100%; overflow-x: auto; background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; }
          table { width: 100%; border-collapse: collapse; min-width: 480px; }
          th, td { padding: 12px 14px; text-align: right; border-bottom: 1px solid #f1f5f9; }
          .inline-note strong { font-weight: 700; }
          .mob-cta { display: none; }
          @media (max-width: 480px) {
            .mob-cta { display: flex; position: fixed; bottom: 0; left: 0; right: 0; height: 64px; background: #0f172a; align-items: center; justify-content: space-between; padding: 0 16px; z-index: 50; }
            .mob-cta a { color: #ffffff; background: #047857; padding: 10px 18px; min-height: 40px; border-radius: 8px; text-decoration: none; display: inline-flex; align-items: center; font-weight: 700; }
            .mob-cta span { color: #f8fafc; font-weight: 700; }
          }
        </style></head><body>
          <header><a href="#top">domguard مصر</a><a href="#pricing">الأسعار</a></header>
          <section class="hero"><div class="hero-inner">
            <h1>أَدَاةُ فَحْصِ صَفَحَاتِ الوِيبِ وَدَعْمِ العَرَبِيَّةِ</h1>
            <p>بتكشف مشاكل التصميم على الموبايل وتداخل العناصر والتباين في متصفح Chromium حقيقي من غير أي تعقيد.</p>
            <a class="cta" href="#start">ابدأ دلوقتي مجاناً</a>
          </div></section>
          <main>
            <div class="grid">
              <article class="card">
                <h2 class="card-title">طلب رقم 1042 - تفاصيل الفاتورة الشهرية للباقة الاحترافية لشركات القاهرة</h2>
                <div class="price">250 ج.م / شهر</div>
                <p class="card-desc">دعم كامل لتنسيق RTL والخطوط العربية مع التشكيل الكامل وقص السطور المنظم بدون إنذارات كاذبة على أي شاشة.</p>
              </article>
              <article class="card">
                <h2 class="card-title">الباقة المتقدمة — ١,٢٥٠ EGP</h2>
                <div class="price">٥٠٠ ج.م</div>
                <p class="card-desc">مناسبة للفرق التي تحتاج مراجعة تلقائية في GitHub Actions وربط مباشر مع Claude Code عبر أداة MCP.</p>
              </article>
            </div>
            <p class="inline-note"><strong>ملاحظة هامة:</strong> <span>تقدر تتواصل معانا على الرقم <bdi dir="ltr">+20 100 555 0199</bdi> أو تشغل الأداة مباشرة على مشروعك الحالي بدون أي إعدادات إضافية.</span></p>
            <pre dir="ltr"><code>uv tool install git+https://github.com/mellow-sh/domguard.git@v0.2.1
domguard install-browsers
domguard check ./dist</code></pre>
            <div class="table-wrap"><table>
              <thead><tr><th>الباقة</th><th>السعر</th><th>نسبة التوافر</th></tr></thead>
              <tbody>
                <tr><td><span>الأساسية</span></td><td><span>250 ج.م</span></td><td><span>99.95%</span></td></tr>
                <tr><td><span>الشركات</span></td><td><span>1,250 EGP</span></td><td><span>٩٩٪</span></td></tr>
              </tbody>
            </table></div>
          </main>
          <div class="mob-cta"><span>250 ج.م / شهر</span><a href="#buy">اشترك الآن</a></div>
        </body></html>""",
        encoding="utf-8",
    )
    rep_clean = check_page(clean_ar, viewports=[(1440, 900), (1024, 768), (390, 844)])
    assert rep_clean.error_count == 0, f"Unexpected errors on clean AR SaaS: {rep_clean.findings}"
    assert rep_clean.warn_count == 0, f"Unexpected warnings on clean AR SaaS: {rep_clean.findings}"

    # Negative-X bleed on Arabic RTL mobile (390x844) must be caught.
    bleed_ar = tmp_path / "bleed_ar.html"
    bleed_ar.write_text(
        """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
          body { margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; }
          .bleed { width: 520px; background: #f1f5f9; padding: 16px; }
        </style></head><body><div class="bleed">عنصر عربي عريض يخرج خارج الشاشة ناحية اليسار على الموبايل</div></body></html>""",
        encoding="utf-8",
    )
    rep_bleed = check_page(bleed_ar, viewports=[(390, 844)])
    assert not rep_bleed.ok(), rep_bleed.findings
    assert any(f.rule in {"HORIZONTAL_VIEWPORT_OVERFLOW", "RTL_BIDI_OVERFLOW"} for f in rep_bleed.findings), rep_bleed.findings


def test_review2_gradients_opacity_single_alpha_scale_rtl_clip_and_mobile_leak(tmp_path: Path) -> None:
    words45 = " ".join(f"item{i}" for i in range(45))
    html = f"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
      body {{ margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; }}
      .transp-grad {{ background: linear-gradient(to bottom, transparent, #0f172a); color: #fff; padding: 16px; }}
      .half-grad {{ background: linear-gradient(90deg, #0f172a, #e2e8f0); color: #fff; padding: 16px; }}
      .scrim-ok {{ background-image: linear-gradient(rgba(0,0,0,0.75), rgba(0,0,0,0.75)), linear-gradient(#fff, #fff); color: #fff; padding: 16px; }}
      .op-parent {{ opacity: 0.15; }}
      .op-child {{ background: #000; color: #fff; padding: 8px; }}
      .ghost-once {{ color: rgba(0, 0, 0, 0.04); }}
      .standalone-scale {{ scale: 0; }}
      .scale-z {{ transform: scale3d(1, 1, 0); }}
      .rtl-blob-wrap {{ position: relative; overflow: hidden; padding: 16px; }}
      .rtl-blob {{ position: absolute; left: -64px; top: -16px; width: 160px; height: 160px; background: rgba(16,185,129,0.2); border-radius: 999px; }}
      .mob-only {{ display: none; }}
      @media (max-width: 480px) {{ .mob-only {{ display: block; }} }}
    </style></head><body>
      <section class="transp-grad"><p>نص أبيض على تدرج شفاف</p></section>
      <section class="half-grad"><p>نص أبيض على نصف فاتح</p></section>
      <section class="scrim-ok"><p>نص أبيض فوق طبقة تعتيم داكنة</p></section>
      <div class="op-parent"><p class="op-child">مخفي بشفافية الأب</p></div>
      <p class="ghost-once">شفافية منخفضة جداً مرة واحدة</p>
      <div class="standalone-scale"><p>{words45}</p></div>
      <div class="scale-z"><p>مرئي بالكامل لأن المحور Z فقط</p></div>
      <section dir="rtl" class="rtl-blob-wrap"><div class="rtl-blob"></div><h1>عنوان عربي سليم</h1></section>
      <div class="mob-only">خطأ موبايل: [object Object]</div>
    </body></html>"""
    p = tmp_path / "r2.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, viewports=[(1440, 900), (390, 844)])

    wcag_sels = " | ".join(f.selector for f in rep.findings if f.rule == "WCAG_CONTRAST_FAIL")
    assert "transp-grad" in wcag_sels, rep.findings
    assert "half-grad" in wcag_sels, rep.findings
    assert "op-child" in wcag_sels, rep.findings
    assert "scrim-ok" not in wcag_sels, rep.findings

    # R2 P1 #3: ghost-once emits EXACTLY ONE ANTI_CLOAKING_HIDDEN_TEXT per viewport (not duplicated).
    ghost_1440 = [f for f in rep.findings if f.rule == "ANTI_CLOAKING_HIDDEN_TEXT" and f.viewport == "1440x900" and "ghost-once" in f.selector]
    assert len(ghost_1440) == 1, ghost_1440

    # R2 P1 #4: standalone scale:0 caught; scale3d(1,1,0) NOT falsely flagged.
    cloak_sels = " | ".join(f.selector for f in rep.findings if f.rule == "ANTI_CLOAKING_HIDDEN_TEXT")
    assert "standalone-scale" in cloak_sels, rep.findings
    assert "scale-z" not in cloak_sels, rep.findings

    # R2 P1 #5: overflow-hidden decorative blob does NOT trigger RTL_BIDI_OVERFLOW / ELEMENT_HORIZONTAL_CLIP.
    assert not any(f.rule in {"RTL_BIDI_OVERFLOW", "ELEMENT_HORIZONTAL_CLIP"} and "rtl-blob" in f.selector for f in rep.findings), rep.findings

    # R2 P1 #7: mobile-only md:hidden debug leak caught at 390x844.
    assert any(f.rule == "RAW_DEBUG_TOKEN_LEAK" and f.viewport == "390x844" and "[object Object]" in f.message for f in rep.findings), rep.findings

    # R2 P1 #7 (2nd half): broken.html emits BOTH [object Object] and ErrQueueTimeout from the same 40-char snippet.
    rep_brk = check_page(EXAMPLES_DIR / "broken.html", viewports=[(1440, 900)])
    dbg_msgs = " | ".join(f.message for f in rep_brk.findings if f.rule == "RAW_DEBUG_TOKEN_LEAK")
    assert "[object Object]" in dbg_msgs and "ErrQueueTimeout" in dbg_msgs, dbg_msgs


def test_rtl_bidi_isolation_and_stress_rtl_before_after(tmp_path: Path) -> None:
    # 1) Short 2-word Arabic RTL card passes normal checks, but fails --stress-rtl on real long mixed text.
    short_card = tmp_path / "rtl_short_card.html"
    short_card.write_text(
        """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
          * { box-sizing: border-box; }
          body { margin: 0; padding: 16px; background: #ffffff; color: #111827; font-family: system-ui, sans-serif; }
          .row { display: flex; gap: 12px; max-width: 340px; }
          .card { border: 1px solid #d4d4d8; border-radius: 10px; padding: 14px; background: #f8fafc; }
          .card-title { margin: 0 0 8px; font-size: 18px; line-height: 1.3; height: 24px; overflow: hidden; }
          .card-meta { margin: 0; font-size: 14px; line-height: 1.5; white-space: nowrap; }
        </style></head><body>
          <div class="row">
            <article class="card">
              <h2 class="card-title">سماعات ذكية</h2>
              <p class="card-meta">شحن سريع</p>
            </article>
          </div>
        </body></html>""",
        encoding="utf-8",
    )
    rep_short_off = check_page(short_card, viewports=[(1440, 900), (390, 844)])
    assert rep_short_off.error_count == 0 and rep_short_off.warn_count == 0, rep_short_off.findings

    rep_short_stress = check_page(short_card, viewports=[(1440, 900), (390, 844)], stress_rtl=True)
    stress_findings = [f for f in rep_short_stress.findings if f.rule == "STRESS_RTL"]
    assert stress_findings, f"Expected STRESS_RTL findings, got: {rep_short_stress.findings}"
    stress_msgs = " | ".join(f.message for f in stress_findings)
    assert "RTL_GLYPH_CLIPPED" in stress_msgs or "TEXT_CLIPPED_OVERFLOW_HIDDEN" in stress_msgs, stress_msgs
    assert "RTL_BIDI_OVERFLOW" in stress_msgs or "HORIZONTAL_VIEWPORT_OVERFLOW" in stress_msgs, stress_msgs
    for vp in ("1440x900", "390x844"):
        st_meta = rep_short_stress.metrics[short_card.name]["viewports"][vp]["stress_rtl"]
        assert st_meta["applied"] is True and st_meta["restored"] is True and st_meta["slots_swapped"] >= 2

    # 2) Wide RTL card with unisolated mixed LTR tokens passes geometry checks, fails RTL_BIDI_UNISOLATED.
    uniso_card = tmp_path / "rtl_unisolated.html"
    uniso_card.write_text(
        """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
          * { box-sizing: border-box; }
          body { margin: 0; padding: 20px; background: #ffffff; color: #111827; font-family: system-ui, sans-serif; line-height: 1.7; }
          .card { max-width: 720px; border: 1px solid #d4d4d8; border-radius: 10px; padding: 20px; overflow-wrap: anywhere; }
          .card h2 { margin: 0 0 8px; font-size: 20px; }
          .card p { margin: 0 0 8px; font-size: 15px; }
          .iso { unicode-bidi: isolate; }
        </style></head><body>
          <article class="card">
            <h2 class="u-product">سماعات لاسلكية احترافية iPhone 16 Pro Max 256GB إصدار محدود</h2>
            <p class="u-price">السعر الإجمالي: 1,250.50 EGP ($129.99) شامل الضريبة</p>
            <p class="u-phone">للدعم الفني: +20 100 123 4567</p>
            <p class="u-order">رقم الطلب #ORD-2026-00942</p>
            <p class="u-email">البريد: support.enterprise.orders@mellow-example.invalid</p>
            <p class="u-nested">السعر النهائي: <span class="nested-price">$129.99</span></p>
            <p class="ok-isolated">معزول: <bdi>+20 100 555 0100</bdi> | <span dir="ltr">$49.99</span> | <span dir="auto">#ORD-2026-00100</span> | <span class="iso">iPhone 16 Pro Max 256GB</span></p>
          </article>
        </body></html>""",
        encoding="utf-8",
    )
    rep_uniso = check_page(uniso_card, viewports=[(1440, 900)])
    bidi_findings = [f for f in rep_uniso.findings if f.rule == "RTL_BIDI_UNISOLATED"]
    bidi_msgs = " | ".join(f.message for f in bidi_findings)
    bidi_sels = " | ".join(f.selector for f in bidi_findings)
    assert "phone" in bidi_msgs and "+20 100 123 4567" in bidi_msgs, bidi_findings
    assert "price" in bidi_msgs and "1,250.50 EGP" in bidi_msgs and "$129.99" in bidi_msgs, bidi_findings
    assert "order_id" in bidi_msgs and "#ORD-2026-00942" in bidi_msgs, bidi_findings
    assert "url_or_email" in bidi_msgs and "support.enterprise.orders@mellow-example.invalid" in bidi_msgs, bidi_findings
    assert "product_name" in bidi_msgs and "iPhone 16 Pro Max 256GB" in bidi_msgs, bidi_findings
    assert "nested-price" in bidi_sels, bidi_findings
    assert "ok-isolated" not in bidi_sels, bidi_findings
    assert all("<bdi>" in f.message and 'dir="ltr"' in f.message and "unicode-bidi: isolate" in f.message for f in bidi_findings)

    # 3) Properly isolated + resilient card passes normal, bidi, and --stress-rtl with 0 findings.
    fixed_card = tmp_path / "rtl_fixed_card.html"
    fixed_card.write_text(
        """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
          * { box-sizing: border-box; }
          body { margin: 0; padding: 16px; background: #ffffff; color: #111827; font-family: system-ui, sans-serif; line-height: 1.7; }
          .row { display: flex; max-width: 100%; }
          .card { flex: 1 1 auto; min-width: 0; max-width: 720px; border: 1px solid #d4d4d8; border-radius: 10px; padding: 16px; background: #f8fafc; overflow-wrap: anywhere; }
          .card h2 { margin: 0 0 8px; font-size: 18px; line-height: 1.65; overflow-wrap: anywhere; }
          .card p { margin: 0 0 8px; font-size: 14px; line-height: 1.7; overflow-wrap: anywhere; }
        </style></head><body>
          <div class="row">
            <article class="card">
              <h2 class="card-title">سماعات ذكية <bdi dir="ltr">iPhone 16 Pro Max 256GB</bdi></h2>
              <p class="card-price">السعر الإجمالي: <bdi dir="ltr">1,250.50 EGP ($129.99)</bdi> شامل الضريبة</p>
              <p class="card-phone">للدعم الفني: <span dir="ltr">+20 100 123 4567</span> | طلب <bdi>#ORD-2026-00942</bdi></p>
              <p class="card-email">البريد: <bdi dir="ltr">support.enterprise.orders@mellow-example.invalid</bdi></p>
              <p class="card-meta">شحن سريع</p>
            </article>
          </div>
        </body></html>""",
        encoding="utf-8",
    )
    rep_fixed = check_page(fixed_card, viewports=[(1440, 900), (390, 844)], stress_rtl=True)
    assert rep_fixed.error_count == 0, f"Unexpected errors on fixed RTL card: {rep_fixed.findings}"
    assert rep_fixed.warn_count == 0, f"Unexpected warnings on fixed RTL card: {rep_fixed.findings}"


def test_stress_rtl_safety_and_dom_restoration(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright

    from domguard._dom_scripts import _STRESS_RTL_APPLY_JS, _STRESS_RTL_RESTORE_JS

    page_file = tmp_path / "rtl_safety.html"
    page_file.write_text(
        """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
          body { margin: 0; padding: 16px; background: #fff; color: #111; font-family: system-ui, sans-serif; line-height: 1.7; overflow-wrap: anywhere; }
          .hidden-note { display: none; }
        </style></head><body>
          <h1 id="title">عنوان قصير</h1>
          <p id="desc">وصف مختصر</p>
          <input id="inp" value="قيمة الإدخال">
          <textarea id="ta">نص داخل مربع</textarea>
          <select id="sel"><option value="1">خيار واحد</option></select>
          <code id="cd">code_token</code>
          <pre id="pr">pre_token</pre>
          <div id="ce" contenteditable="true">محتوى قابل للتعديل</div>
          <p id="hid" class="hidden-note">مخفي</p>
          <script id="sc">window.__keepMe = "orig_script";</script>
          <style id="st">.keep-style { color: inherit; }</style>
        </body></html>""",
        encoding="utf-8",
    )

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 720})
            page.goto(page_file.as_uri(), wait_until="domcontentloaded")
            before = page.evaluate(
                """() => ({
                  title: document.getElementById('title').textContent,
                  desc: document.getElementById('desc').textContent,
                  inp: document.getElementById('inp').value,
                  ta: document.getElementById('ta').value,
                  sel: document.getElementById('sel').options[0].textContent,
                  cd: document.getElementById('cd').textContent,
                  pr: document.getElementById('pr').textContent,
                  ce: document.getElementById('ce').textContent,
                  hid: document.getElementById('hid').textContent,
                  sc: document.getElementById('sc').textContent,
                  st: document.getElementById('st').textContent,
                })"""
            )
            apply_res = page.evaluate(_STRESS_RTL_APPLY_JS)
            assert apply_res["applied"] is True and apply_res["swappedCount"] == 2, apply_res
            during = page.evaluate(
                """() => ({
                  title: document.getElementById('title').textContent,
                  desc: document.getElementById('desc').textContent,
                  inp: document.getElementById('inp').value,
                  ta: document.getElementById('ta').value,
                  sel: document.getElementById('sel').options[0].textContent,
                  cd: document.getElementById('cd').textContent,
                  pr: document.getElementById('pr').textContent,
                  ce: document.getElementById('ce').textContent,
                  hid: document.getElementById('hid').textContent,
                  sc: document.getElementById('sc').textContent,
                  st: document.getElementById('st').textContent,
                })"""
            )
            assert during["title"] != before["title"] and during["desc"] != before["desc"]
            for key in ("inp", "ta", "sel", "cd", "pr", "ce", "hid", "sc", "st"):
                assert during[key] == before[key], f"Protected node {key} mutated: {before[key]!r} -> {during[key]!r}"

            restore_res = page.evaluate(_STRESS_RTL_RESTORE_JS)
            assert restore_res["restoredCount"] == 2
            after = page.evaluate(
                """() => ({
                  title: document.getElementById('title').textContent,
                  desc: document.getElementById('desc').textContent,
                  hasBackup: '__domguardStressRtlBackup' in window,
                })"""
            )
            assert after["title"] == before["title"]
            assert after["desc"] == before["desc"]
            assert after["hasBackup"] is False
        finally:
            browser.close()

    rep_offline = check_page(page_file, offline=True, stress_rtl=True, viewports=[(1280, 720)])
    assert not any(f.rule == "OFFLINE_ASSET_LEAK" for f in rep_offline.findings), rep_offline.findings
