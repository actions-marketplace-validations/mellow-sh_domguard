"""Objective static HTML checks for unambiguous runtime/debug token leaks."""

from __future__ import annotations

import re
from typing import Any

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from domguard.facts import extract_hidden_selector_props, inspect_and_sanitize_unicode, is_hidden_node
from domguard.types import Finding

_SKIP_TAGS = frozenset({"script", "style", "svg", "template", "noscript", "code", "pre", "kbd", "samp"})

RAW_DEBUG_TOKEN_RE = re.compile(
    r"(?:\[object Object\]|"
    r"\bErr[A-Z][A-Za-z0-9]{2,}\b|"
    r"\bSome\([^)\n]{1,40}\)|"
    r"\bOk\([^)\n]{1,40}\)|"
    r"\bNaN\b|"
    r"\bundefined\b)"
)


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
    hidden_classes, hidden_ids = extract_hidden_selector_props(tree)
    root = tree.body or tree.root
    if root is None:
        return findings

    def _walk(node: Any) -> None:
        tag = (node.tag or "").lower()
        if not tag or tag.startswith("-"):
            return
        if tag in _SKIP_TAGS:
            return
        if is_hidden_node(node, hidden_classes, hidden_ids):
            return
        cur = node.child
        while cur is not None:
            ctag = (cur.tag or "").lower()
            if ctag == "-text":
                # Check each direct text node independently so inline children cannot fuse phantom tokens.
                chunk = inspect_and_sanitize_unicode(cur.text_content or "").strip()
                if chunk:
                    for m in RAW_DEBUG_TOKEN_RE.finditer(chunk):
                        tok = m.group(0)
                        if tok == "undefined" and len(chunk.split()) >= 6:
                            continue
                        key = (tok, chunk[:60])
                        if key in seen:
                            continue
                        seen.add(key)
                        findings.append(
                            Finding(
                                rule="RAW_DEBUG_TOKEN_LEAK",
                                severity="error",
                                target=target,
                                selector=_node_selector_hint(node),
                                snippet=chunk[:100],
                                message=f"Raw runtime/debug token leaked in visible UI outside <code>: {tok!r}.",
                            )
                        )
            elif not ctag.startswith("-"):
                _walk(cur)
            cur = cur.next

    _walk(root)
    return findings
