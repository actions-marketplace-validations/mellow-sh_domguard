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
