"""Byte-exact HTML/Markdown factual preservation and anti-cloaking tests."""

from __future__ import annotations

from pathlib import Path

from domguard.facts import diff_fact_files, diff_facts, extract_html_factual_text


def test_css_only_html_edit_preserves_all_facts() -> None:
    base = """<!DOCTYPE html><html><head><style>body{color:#000}</style></head><body>
      <h1>Pricing v2.4.0</h1>
      <p>Run <code>tool --port 8080</code> or visit <a href="https://example.com/docs">docs</a>.</p>
      <table><tr><td>Starter</td><td>$29/mo</td><td>99.5%</td></tr></table>
    </body></html>"""
    cand = """<!DOCTYPE html><html><head><style>body{color:#1a1916;background:#f7f5f0;padding:24px}</style></head><body>
      <h1>Pricing v2.4.0</h1>
      <p>Run <code>tool --port 8080</code> or visit <a href="https://example.com/docs">docs</a>.</p>
      <table><tr><td>Starter</td><td>$29/mo</td><td>99.5%</td></tr></table>
    </body></html>"""
    assert diff_facts(base, cand, baseline_suffix=".html") == []


def test_hiding_section_with_display_none_fails_factual_recall() -> None:
    base = """<!DOCTYPE html><html><body>
      <p>Annual plan costs $199/mo with 30 days refund.</p>
    </body></html>"""
    cand = """<!DOCTYPE html><html><head><style>.hide-me { display: none; }</style></head><body>
      <div class="hide-me"><p>Annual plan costs $199/mo with 30 days refund.</p></div>
    </body></html>"""
    assert "$199/mo" not in extract_html_factual_text(cand)
    findings = diff_facts(base, cand, baseline_suffix=".html")
    assert any(f.rule == "FACT_DROPPED" and "$199/mo" in f.snippet for f in findings)


def test_markdown_fact_diff_ignores_comments_and_catches_drops(tmp_path: Path) -> None:
    b = tmp_path / "base.md"
    c_ok = tmp_path / "ok.md"
    c_bad = tmp_path / "bad.md"
    b.write_text(
        "# Tool v1.2.0\n\nUse `cli --strict` and see [guide](https://docs.example.org/guide) for $49/mo plans.\n\n```sh\ncli --strict ./site\n```\n",
        encoding="utf-8",
    )
    c_ok.write_text(
        "# Tool v1.2.0\n\n<!-- reworded -->\nPass `cli --strict` and read the [full guide](https://docs.example.org/guide). Plans start at $49/mo.\n\n```sh\ncli --strict ./site\n```\n",
        encoding="utf-8",
    )
    c_bad.write_text(
        "# Tool\n\nPass the strict flag and read the guide.\n",
        encoding="utf-8",
    )
    assert diff_fact_files(b, c_ok) == []
    bad = diff_fact_files(b, c_bad, required_literals=["SLA-24h"])
    snippets = " ".join(f.snippet for f in bad)
    assert "v1.2.0" in snippets
    assert "https://docs.example.org/guide" in snippets
    assert "$49/mo" in snippets
    assert "SLA-24h" in snippets


def test_required_literals_reject_hidden_html_and_comments() -> None:
    cand = """<!DOCTYPE html><html><head><style>.h{display:none}</style></head><body>
      <div class="h">SLA-24h</div>
      <!-- SECRET-COMMENT -->
      <p>Visible content only.</p>
    </body></html>"""
    findings = diff_facts("", cand, baseline_suffix=".html", required_literals=["SLA-24h", "SECRET-COMMENT"])
    snips = {f.snippet for f in findings}
    assert "SLA-24h" in snips and "SECRET-COMMENT" in snips


def test_media_print_hidden_rules_and_prose_slashes_do_not_corrupt_facts() -> None:
    base = """<!DOCTYPE html><html><head><style>
      @media print { .screen-only { display: none; } }
    </style></head><body>
      <div class="screen-only"><p>HTML/CSS and CI/CD pricing: $79/mo.</p></div>
    </body></html>"""
    cand = """<!DOCTYPE html><html><head><style>
      @media print { .screen-only { display: none; } }
    </style></head><body>
      <div class="screen-only"><p>HTML and CSS plus CI and CD pricing: $79/mo.</p></div>
    </body></html>"""
    assert "$79/mo" in extract_html_factual_text(base)
    assert diff_facts(base, cand, baseline_suffix=".html") == []


def test_decimal_currency_percent_unit_and_arabic_fact_diffs() -> None:
    # P0 #7: VERSION_RE must not swallow decimal prices/percentages/units; % must not use \b.
    base = "Starter $29.99/mo, 99.95% SLA, 1.5 GB, 99% refund, $1,299.50/mo"
    cand = "Starter €29.99/yr, 99.95 ms, 1.5 KB, 99 days, $1,299.50/yr"
    findings = diff_facts(base, cand, baseline_suffix=".md")
    snips = " | ".join(f.snippet for f in findings)
    for expected in ("$29.99/mo", "99.95%", "1.5 GB", "99%", "$1,299.50/mo"):
        assert expected in snips, f"Missing {expected} in {findings}"

    # Addendum #3: Egyptian Arabic currencies, percent, and Eastern Arabic numerals.
    ar_base = "الباقة الأساسية 250 ج.م شهرياً، أو 1,250 EGP، بخصم ٩٩٪ وباقة ٥٠٠ ج.م"
    ar_cand = "الباقة الأساسية 300 ج.م شهرياً، أو 1,250 USD، بخصم ٩٠٪ وباقة ٦٠٠ ج.م"
    ar_findings = diff_facts(ar_base, ar_cand, baseline_suffix=".md")
    ar_snips = " | ".join(f.snippet for f in ar_findings)
    for expected in ("250 ج.م", "1,250 EGP", "٩٩٪", "٥٠٠ ج.م"):
        assert expected in ar_snips, f"Missing Arabic fact {expected} in {ar_findings}"


def test_tailwind_responsive_css_vars_important_and_code_hidden_children() -> None:
    from domguard.static_checks import check_debug_token_leaks

    tw_html = """<!DOCTYPE html><html><head><style>
      .card { --overlay-opacity: 0; }
      @starting-style { .toast { opacity: 0; } }
      .dropdown { .menu { display: none; } }
    </style></head><body>
      <div class="hidden md:block"><p>Pro $49/mo</p><p>[object Object]</p></div>
      <div class="d-none d-lg-block"><p>Team $99/mo</p></div>
      <div class="card" style="fill-opacity: 0"><p>Enterprise $199/mo</p></div>
      <div class="toast"><p>Saved $15/mo</p></div>
      <div class="menu"><p>Active $25/mo</p></div>
      <div style="opacity: 0 !important"><p>SneakyOp $77/mo</p></div>
      <div style="font-size: 0.5px"><p>SneakyFs $88/mo</p></div>
      <div style="transform: scale(0)"><p>SneakyScale $66/mo</p></div>
      <pre><span style="display:none">HiddenCode $55/mo</span>visible_cmd --ok</pre>
      <footer>Footer leak: [object Object]</footer>
      <price-card>ErrCustomElem</price-card>
      <p>Some<sup>1</sup>(optional) and Ok<sup>*</sup>(note)</p>
      <code role="tab">undefined</code>
    </body></html>"""
    vis = extract_html_factual_text(tw_html)
    for kept in ("$49/mo", "$99/mo", "$199/mo", "$15/mo", "$25/mo", "visible_cmd --ok"):
        assert kept in vis, f"Expected visible token {kept} in:\n{vis}"
    for hidden in ("$77/mo", "$88/mo", "$66/mo", "$55/mo"):
        assert hidden not in vis, f"Expected hidden token {hidden} excluded from:\n{vis}"

    leaks = check_debug_token_leaks(tw_html, target="tw.html")
    msgs = " | ".join(f.message for f in leaks)
    assert "[object Object]" in msgs
    assert "ErrCustomElem" in msgs
    assert "Some(optional)" not in msgs
    assert "Ok(note)" not in msgs
    assert "undefined" not in msgs


def test_post_parse_unicode_entities_urls_md_html_and_flags() -> None:
    # &nbsp; matches ASCII space; double-unescape prevented; fullwidth ＜/＞ safe.
    assert diff_facts("Latency: 99 ms", "<p>Latency: 99&nbsp;ms</p>", baseline_suffix=".md", candidate_suffix=".html") == []
    assert diff_facts("Use `&lt;div&gt;`", "<p>Use <code>&amp;lt;div&amp;gt;</code></p>", baseline_suffix=".md", candidate_suffix=".html") == []
    fw_html = "<p>Compare x ＜ y and z ＞ w for $29/mo</p>"
    assert "$29/mo" in extract_html_factual_text(fw_html)

    # ZWNJ / ZWJ preserved in required_literals.
    zwnj_html = "<p>من می‌خواهم 👨‍💻</p>"
    assert diff_facts("", zwnj_html, baseline_suffix=".html", required_literals=["می‌خواهم", "👨‍💻"]) == []

    # Inline-code URL does not get trailing backtick; URL-text links not double-counted.
    from domguard.facts import extract_factual_tokens

    toks = extract_factual_tokens("See `https://api.example.com/v1` and ./pkg/-test/index.html")
    assert "https://api.example.com/v1" in toks.urls
    assert not any(u.endswith("`") for u in toks.urls)
    assert "-test" not in toks.cli_flags

    assert diff_facts(
        '<a href="https://example.com">https://example.com</a>',
        '<a href="https://example.com">Visit site</a>',
        baseline_suffix=".html",
    ) == []

    # Markdown raw HTML table is preserved.
    md_with_tbl = "# Pricing\n\n<table><tr><td>Plan</td><td>$49/mo</td></tr></table>\n"
    assert diff_facts(md_with_tbl, "# Pricing\n\nNo table.\n", baseline_suffix=".md") != []


def test_review2_unit_aware_font_size_compiled_tailwind_cascade_and_rates() -> None:
    # R2 P0 #1: normal rem/em font sizes must NOT be treated as hidden.
    h_fs = """<!DOCTYPE html><html><head><style>
      .text-sm { font-size: 0.875rem; }
      .text-xs { font-size: 0.75rem; }
      .tiny-rem { font-size: 0.04rem; }
    </style></head><body>
      <p class="text-sm">Small $49/mo</p>
      <p class="text-xs">XS $29/mo</p>
      <small style="font-size: 0.85em">InlineEm $19/mo</small>
      <p class="tiny-rem">TinyRem $77/mo</p>
    </body></html>"""
    vis_fs = extract_html_factual_text(h_fs)
    for kept in ("$49/mo", "$29/mo", "$19/mo"):
        assert kept in vis_fs, vis_fs
    assert "$77/mo" not in vis_fs

    # R2 P0 #2 + P1 #10 + P1 #11: compiled .hidden/.invisible/.d-none, per-property overrides, cascade resets.
    h_tw = """<!DOCTYPE html><html><head><style>
      .hidden { display: none; }
      .invisible { visibility: hidden; }
      .d-none { display: none; }
      .fade { opacity: 0; }
      .ghost { opacity: 0; }
      .inv { visibility: hidden; }
      .reset-me { display: none; }
      .reset-me { display: block; }
      .custom-hidden { display: none; }
      .sc0 { scale: 0; }
      .sc10 { transform: scale(1, 0); }
      .scz0 { transform: scale3d(1, 1, 0); }
    </style></head><body>
      <div class="hidden md:block">RespShow $11/mo</div>
      <div class="hidden md:!block">ImpShow $12/mo</div>
      <div class="hidden md:flow-root">FlowShow $13/mo</div>
      <div class="d-none d-lg-block">BsShow $14/mo</div>
      <div class="invisible md:visible">VisShow $15/mo</div>
      <div class="invisible md:block">StillInv $61/mo</div>
      <div class="hidden md:visible">StillHidden $62/mo</div>
      <div class="fade" style="opacity: 1">OpReset $16/mo</div>
      <div class="ghost" style="display: block">StillOp $63/mo</div>
      <div class="inv" style="display: block">StillVis $64/mo</div>
      <div class="reset-me">CascadeReset $17/mo</div>
      <div class="custom-hidden md:block">StillCustom $65/mo</div>
      <div class="sc0">ScaleZero $66/mo</div>
      <div class="sc10">Scale10 $67/mo</div>
      <div class="scz0">ScaleZ0 $18/mo</div>
    </body></html>"""
    vis_tw = extract_html_factual_text(h_tw)
    for kept in ("$11/mo", "$12/mo", "$13/mo", "$14/mo", "$15/mo", "$16/mo", "$17/mo", "$18/mo"):
        assert kept in vis_tw, f"Expected {kept} visible in:\n{vis_tw}"
    for hid in ("$61/mo", "$62/mo", "$63/mo", "$64/mo", "$65/mo", "$66/mo", "$67/mo"):
        assert hid not in vis_tw, f"Expected {hid} hidden in:\n{vis_tw}"

    # R2 P1 #9: prefix currency codes, Arabic /شهر->/سنة rates, and /s->/min rates.
    assert diff_facts("Plan EGP 250", "Plan USD 250") != []
    assert diff_facts("250 ج.م/شهر", "250 ج.م/سنة") != []
    assert diff_facts("Limit 49/s", "Limit 49/min") != []
    assert diff_facts("MYUSD 250", "MYEUR 250") == []
