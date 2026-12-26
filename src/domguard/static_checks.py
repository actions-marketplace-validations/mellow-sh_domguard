"""Objective static HTML checks for unambiguous runtime/debug token leaks."""

from __future__ import annotations

import re
from typing import Any

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from domguard.facts import extract_hidden_selectors, has_hidden_ancestor
from domguard.types import Finding

_SKIP_ANCESTORS = frozenset({"script", "style", "svg", "template", "noscript", "code", "pre", "kbd", "samp"})

RAW_DEBUG_TOKEN_RE = re.compile(
    r"(?:\[object Object\]|"
    r"\bErr[A-Z][A-Za-z0-9]{2,}\b|"
    r"\bSome\([^)\n]{1,40}\)|"
    r"\bOk\([^)\n]{1,40}\)|"
    r"\bNaN\b|"
    r"\bundefined\b)"
)


def _iter_direct_text_nodes(node: Any) -> list[Any]:
    out = []
    cur = node.child
    while cur is not None:
        if cur.tag == "-text":
            out.append(cur)
        cur = cur.next
    return out


def _has_ancestor(node: Any, tags: frozenset[str]) -> bool:
    cur = node.parent
    while cur is not None:
        if (cur.tag or "").lower() in tags:
            return True
        cur = cur.parent
    return False


def _node_selector_hint(node: Any) -> str:
    tag = (node.tag or "node").lower()
    attrs = node.attributes or {}
    nid = (attrs.get("id") or "").strip()
    if nid:
        return f"#{nid}"
    cls = (attrs.get("class") or "").strip().split()
    if cls:
        return f"{tag}.{'.'.join(cls[:2])}"
    return tag


def check_debug_token_leaks(html_text: str, *, target: str) -> list[Finding]:
    """Flag leaked runtime/debug tokens in visible non-code HTML text nodes."""
    findings: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    tree = HTMLParser(html_text)
    hidden_classes, hidden_ids = extract_hidden_selectors(tree)

    for node in tree.css("p, li, td, th, span, div, h1, h2, h3, h4, h5, h6, button, a, label, [role='tab'], figcaption, strong, b, em, i, small, mark, dd, dt, blockquote, summary, cite, time"):
        if _has_ancestor(node, _SKIP_ANCESTORS):
            continue
        if has_hidden_ancestor(node, hidden_classes, hidden_ids):
            continue
        direct = "".join(ch.text_content or "" for ch in _iter_direct_text_nodes(node)).strip()
        if not direct:
            continue
        for m in RAW_DEBUG_TOKEN_RE.finditer(direct):
            tok = m.group(0)
            # Allow normal prose sentences discussing 'undefined' conceptually (e.g. docs).
            if tok == "undefined" and len(direct.split()) >= 6:
                continue
            key = (tok, direct[:60])
            if key in seen:
                continue
            seen.add(key)
            findings.append(
                Finding(
                    rule="RAW_DEBUG_TOKEN_LEAK",
                    severity="error",
                    target=target,
                    selector=_node_selector_hint(node),
                    snippet=direct[:100],
                    message=f"Raw runtime/debug token leaked in visible UI outside <code>: {tok!r}.",
                )
            )

    return findings
