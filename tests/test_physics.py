"""Live Playwright physics, anti-cloaking, modern color contrast, and broken-image tests."""

from __future__ import annotations

from pathlib import Path

from domguard import check_page, check_site
from domguard.static_checks import check_debug_token_leaks

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples" / "broken_agent_edit"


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


def test_cloaking_exemptions_and_opacity_font_size_detection(tmp_path: Path) -> None:
    prose_50w = " ".join(["clause"] * 48)
    html = f"""<!DOCTYPE html>
    <html lang="en"><head><meta charset="utf-8"><style>
      body {{ margin: 0; background: #fff; color: #111; font-family: system-ui, sans-serif; padding: 20px; }}
      .sr-only {{ position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0,0,0,0); }}
      .op-cloak {{ opacity: 0.01; }}
      .fs-cloak {{ font-size: 0.5px; }}
      .tab-panel {{ display: none; }}
      .hidden-leak {{ display: none; }}
    </style></head><body>
      <h1>Exemption test</h1>
      <span class="sr-only">{prose_50w}</span>
      <details><summary>Toggle</summary><p>{prose_50w}</p></details>
      <div class="tab-panel" role="tabpanel"><p>{prose_50w}</p></div>
      <div class="modal" hidden><p>{prose_50w}</p></div>
      <p class="op-cloak">Invisible text kept in DOM via opacity.</p>
      <p class="fs-cloak">Invisible text kept in DOM via tiny font size.</p>
      <div class="hidden-leak"><p>{prose_50w}</p></div>
    </body></html>"""
    p = tmp_path / "cloak.html"
    p.write_text(html, encoding="utf-8")
    rep = check_page(p, viewports=[(1440, 900)])
    cloaks = [f for f in rep.findings if f.rule == "ANTI_CLOAKING_HIDDEN_TEXT"]
    sels = " ".join(c.selector for c in cloaks)
    assert len(cloaks) == 3, f"Expected strictly 3 cloaks (opacity, font-size, hidden-leak), got: {cloaks}"
    assert "op-cloak" in sels
    assert "fs-cloak" in sels
    assert "hidden-leak" in sels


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


def test_clipped_text_and_unlabelled_clickable_and_site_dir(tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (site / "style.css").write_text(
        "body{margin:0;background:#fff;color:#111;font-family:system-ui,sans-serif;padding:20px}"
        ".clip{height:18px;overflow:hidden;line-height:18px;width:140px}",
        encoding="utf-8",
    )
    (site / "index.html").write_text(
        """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
        <link rel="stylesheet" href="style.css"></head><body>
        <p class="clip">This text wraps onto multiple lines and gets clipped vertically inside its box.</p>
        <div onclick="window.noop && window.noop()" style="cursor:pointer">Act</div>
        </body></html>""",
        encoding="utf-8",
    )
    rep = check_site(site, entry_paths=["index.html"], viewports=[(1024, 768)])
    rules = {f.rule for f in rep.findings}
    assert "TEXT_CLIPPED_OVERFLOW_HIDDEN" in rules
    assert "UNLABELLED_CLICKABLE" in rules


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
