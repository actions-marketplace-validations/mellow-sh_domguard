"""domguard: deterministic Playwright layout physics, anti-cloaking, and factual preservation."""

from domguard.facts import (
    detect_baseline_demoted_html_tokens,
    detect_demoted_from_rendered,
    diff_fact_files,
    diff_facts,
    diff_rendered_facts,
    extract_factual_tokens,
    extract_html_collapsed_factual_text,
    extract_html_factual_text,
)
from domguard.physics import check_page, check_site
from domguard.static_checks import check_debug_token_leaks
from domguard.types import CheckOptions, CheckReport, DEFAULT_VIEWPORTS, Finding, Viewport

__version__ = "0.3.0"

__all__ = [
    "__version__",
    "CheckOptions",
    "CheckReport",
    "DEFAULT_VIEWPORTS",
    "Finding",
    "Viewport",
    "check_debug_token_leaks",
    "check_page",
    "check_site",
    "detect_baseline_demoted_html_tokens",
    "detect_demoted_from_rendered",
    "diff_fact_files",
    "diff_facts",
    "diff_rendered_facts",
    "extract_factual_tokens",
    "extract_html_collapsed_factual_text",
    "extract_html_factual_text",
]
