"""Unicode sanitization, hidden-DOM exclusion, and byte-exact factual preservation."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any
import unicodedata

from markdown_it import MarkdownIt
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from domguard.types import Finding

ZERO_WIDTH_BIDI_RE = re.compile(
    "["
    "\u200b\u200e\u200f"
    "\u202a-\u202e"
    "\u2060-\u2064"
    "\u2066-\u2069"
    "\ufeff"
    "\u00ad"
    "\u034f"
    "\u180e"
    "]"
)
# Strip ZWNJ/ZWJ only adjacent to ASCII/symbol tokens so Persian/Arabic and ZWJ emoji survive.
_ASCII_ADJACENT_ZWJ_RE = re.compile(
    r"(?<=[A-Za-z0-9$€£%./_-])[\u200c\u200d]+|[\u200c\u200d]+(?=[A-Za-z0-9$€£%./_-])"
)

CONFUSABLES_MAP: dict[int, str] = {
    0x0410: "A", 0x0412: "B", 0x0415: "E", 0x041A: "K", 0x041C: "M",
    0x041D: "H", 0x041E: "O", 0x0420: "P", 0x0421: "C", 0x0422: "T",
    0x0425: "X", 0x0430: "a", 0x0435: "e", 0x043E: "o", 0x0440: "p",
    0x0441: "c", 0x0443: "y", 0x0445: "x", 0x0455: "s", 0x0456: "i",
    0x0458: "j", 0x04CF: "l",
    0x0391: "A", 0x0392: "B", 0x0395: "E", 0x0396: "Z", 0x0397: "H",
    0x0399: "I", 0x039A: "K", 0x039C: "M", 0x039D: "N", 0x039F: "O",
    0x03A1: "P", 0x03A4: "T", 0x03A5: "Y", 0x03A7: "X", 0x03B1: "a",
    0x03BF: "o", 0x03C1: "p", 0x03C5: "u", 0x03B9: "i", 0x03BD: "v",
}

URL_RE = re.compile(r"https?://[^\s<>\"'\)\]`]+")
CLI_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])--?[a-zA-Z][a-zA-Z0-9_-]*(?:=[^\s,;)]+)?")
FILE_PATH_RE = re.compile(
    r"(?:"
    r"[A-Za-z]:\\(?:[^\s\\\"'<>|*?]+\\?)+"
    r"|(?<![A-Za-z0-9_$€£])(?:\.{1,2}/|/)(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+"
    r"|(?<![A-Za-z0-9_$€£])(?:[A-Za-z0-9._-]+/){2,}[A-Za-z0-9._-]+"
    r"|(?<![A-Za-z0-9_$€£])[A-Za-z0-9._-]+/[A-Za-z0-9._-]*\.[A-Za-z0-9]{1,10}\b"
    r")"
)
INLINE_BACKTICK_RE = re.compile(r"`[^`\n]+`")
FENCED_CODE_RE = re.compile(r"(?m)^(`{3,}|~{3,})[^\n]*\n[\s\S]*?^\1[ \t]*$")
_RATE_SUFFIX = r"(?:mo|yr|day|hr|wk|month|year|seat|user|s|sec|min|شهر|شهرياً|شهريا|سنة|سنوياً|سنويا|يوم|يومياً|يوميا)"
_UNIT_SUFFIX = r"(?:ms|s|sec|min|GB|MB|KB|MiB|GiB|px|rem|em|x|Hz|k|M|B)"
_CURR_SUFFIX = r"(?:EGP|USD|EUR|GBP|SAR|AED)"
_VERSION_REJECT_AFTER = (
    rf"(?:[\s]?(?:%|٪|{_CURR_SUFFIX}(?!\w)|(?:ج\.م\.?|جنيه)|(?:ms|s|sec|min|GB|MB|KB|MiB|GiB|px|rem|em|Hz)\b)"
    rf"|\s?/\s?{_RATE_SUFFIX}(?!\w))"
)
VERSION_RE = re.compile(
    rf"(?<![A-Za-z0-9$€£.,])\b(?:v\d+\.\d+(?:\.\d+)?|\d+\.\d+\.\d+)(?:-[A-Za-z0-9.]+)?\b(?!{_VERSION_REJECT_AFTER})"
)
_DIGIT = r"[0-9\u0660-\u0669]"
_NUM_BODY = rf"{_DIGIT}+(?:[,٬]{_DIGIT}{{3}})*(?:[.٫]{_DIGIT}+)?"
_OPT_RATE = rf"(?:\s?/\s?{_RATE_SUFFIX}(?!\w))?"
NUMBER_UNIT_RE = re.compile(
    rf"(?:(?:\$|€|£)\s?|(?<![A-Za-z0-9_]){_CURR_SUFFIX}\s+)?{_NUM_BODY}"
    rf"(?:"
    rf"\s?(?:%|٪)(?!\w)"
    rf"|\s?{_CURR_SUFFIX}(?!\w){_OPT_RATE}"
    rf"|\s?(?:ج\.م\.?|جنيه){_OPT_RATE}"
    rf"|\s?{_UNIT_SUFFIX}\b"
    rf"|\s?/\s?{_RATE_SUFFIX}(?!\w)"
    rf")?"
)
_RATE_PATH_RE = re.compile(rf"^{_DIGIT}+(?:[.٫]{_DIGIT}+)?/{_RATE_SUFFIX}$", re.IGNORECASE)

_CSS_DECL_RE = re.compile(r"(?:^|;)\s*([a-zA-Z_-][a-zA-Z0-9_-]*)\s*:\s*([^;{}]+)")
_FONT_SIZE_VAL_RE = re.compile(r"^(\d*\.?\d+)\s*(px|pt|rem|em|%|vw|vh)?$", re.IGNORECASE)
_SCALE_FN_RE = re.compile(r"\b(scale3d|scaleX|scaleY|scale)\s*\(\s*([^)]+)\)", re.IGNORECASE)
_SIMPLE_CLASS_RE = re.compile(r"^\.([A-Za-z_-][A-Za-z0-9_-]*)$")
_SIMPLE_ID_RE = re.compile(r"^#([A-Za-z_-][A-Za-z0-9_-]*)$")
_DEFAULT_HIDDEN_CLASS_PROPS: dict[str, str] = {
    "hidden": "display",
    "d-none": "display",
    "invisible": "visibility",
}
_DEFAULT_HIDDEN_CLASSES = frozenset(_DEFAULT_HIDDEN_CLASS_PROPS)
_RESPONSIVE_DISPLAY_RE = re.compile(
    r"^(?:"
    r"(?:sm|md|lg|xl|2xl|min-\[[^\]]+\]|max-\[[^\]]+\]):!?(?:block|flow-root|inline|inline-block|flex|inline-flex|grid|inline-grid|table|table-row|table-cell|contents|list-item)!?"
    r"|d-(?:sm|md|lg|xl|xxl)-(?:block|inline|inline-block|flex|inline-flex|grid|table|table-row|table-cell)"
    r")$"
)
_RESPONSIVE_VISIBILITY_RE = re.compile(
    r"^(?:(?:sm|md|lg|xl|2xl|min-\[[^\]]+\]|max-\[[^\]]+\]):!?visible!?|visible)$"
)
_WORD_TOKEN_RE = re.compile(r"[^\s\d.,;:!?()\[\]{}\"'/\\<>@#$%^&*+=|~`_-]+")
_HTML_SUFFIXES = frozenset({".html", ".htm"})
_MD_SUFFIXES = frozenset({".md", ".markdown"})
_AT_CONDITIONAL_RE = re.compile(
    r"@(?:media|supports|container|starting-style|scope|keyframes|-webkit-keyframes)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FactualTokens:
    code_blocks: Counter[str]
    cli_flags: Counter[str]
    urls: Counter[str]
    paths: Counter[str]
    versions: Counter[str]
    numbers: Counter[str]


def _is_mixed_script_homoglyph_word(word: str) -> bool:
    has_latin = False
    has_confusable = False
    for ch in word:
        cp = ord(ch)
        if ("A" <= ch <= "Z") or ("a" <= ch <= "z"):
            has_latin = True
        elif cp in CONFUSABLES_MAP:
            has_confusable = True
    return has_latin and has_confusable


def inspect_and_sanitize_unicode(text: str) -> str:
    """Strip zero-width/BiDi formatting chars, normalize mixed-script homoglyphs, nbsp, and NFKC."""
    if not text:
        return ""
    check_text = text[1:] if text.startswith("\ufeff") else text
    check_text = check_text.replace("\u00a0", " ")
    cleaned = ZERO_WIDTH_BIDI_RE.sub("", check_text)
    cleaned = _ASCII_ADJACENT_ZWJ_RE.sub("", cleaned)

    def _fix_mixed(m: re.Match[str]) -> str:
        word = m.group(0)
        if not _is_mixed_script_homoglyph_word(word):
            return word
        return word.translate(CONFUSABLES_MAP)

    cleaned = _WORD_TOKEN_RE.sub(_fix_mixed, cleaned)
    return unicodedata.normalize("NFKC", cleaned)


def _is_font_size_hidden(raw_val: str) -> bool:
    """Unit-aware static font-size hiding (<1px/<1pt, <0.0625rem/em, <6.25%, 0vw/0vh)."""
    m = _FONT_SIZE_VAL_RE.match(raw_val.strip())
    if not m:
        return False
    val = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit == "" or unit in {"px", "pt"}:
        return val < 1.0
    if unit in {"rem", "em"}:
        return val < 0.0625
    if unit == "%":
        return val < 6.25
    if unit in {"vw", "vh"}:
        return val <= 0.0
    return False


def _is_transform_zero_scale(raw_val: str) -> bool:
    """Return True when transform collapses X or Y to 0 (ignoring Z-axis scale3d(1,1,0))."""
    for m in _SCALE_FN_RE.finditer(raw_val):
        fn = m.group(1).lower()
        parts = [p.strip() for p in m.group(2).split(",") if p.strip()]
        nums: list[float] = []
        for p in parts:
            try:
                nums.append(float(p.rstrip("%")))
            except ValueError:
                nums.append(1.0)
        if not nums:
            continue
        if fn in {"scalex", "scaley"}:
            if abs(nums[0]) < 1e-4:
                return True
        elif fn == "scale":
            if abs(nums[0]) < 1e-4 or (len(nums) >= 2 and abs(nums[1]) < 1e-4):
                return True
        elif fn == "scale3d":
            if abs(nums[0]) < 1e-4 or (len(nums) >= 2 and abs(nums[1]) < 1e-4):
                return True
    return False


def _is_standalone_scale_zero(raw_val: str) -> bool:
    toks = raw_val.strip().lower().split()
    if not toks or toks[0] == "none":
        return False
    vals: list[float] = []
    for t in toks[:2]:
        try:
            vals.append(float(t[:-1]) / 100.0 if t.endswith("%") else float(t))
        except ValueError:
            return False
    return any(abs(v) < 1e-4 for v in vals)


def _parse_decl_visibility_delta(decl_css: str) -> list[tuple[str, bool, bool]]:
    """Return (prop_name, is_hidden, is_important) deltas in declaration order."""
    deltas: list[tuple[str, bool, bool]] = []
    for m in _CSS_DECL_RE.finditer(decl_css):
        prop = m.group(1).lower()
        raw_val = m.group(2).strip()
        is_imp = bool(re.search(r"!\s*important\s*$", raw_val, re.IGNORECASE))
        val = re.sub(r"!\s*important\s*$", "", raw_val, flags=re.IGNORECASE).strip()
        val_low = val.lower()
        if prop == "display":
            deltas.append(("display", val_low == "none", is_imp))
        elif prop == "visibility":
            if val_low in {"hidden", "collapse"}:
                deltas.append(("visibility", True, is_imp))
            elif val_low == "visible":
                deltas.append(("visibility", False, is_imp))
        elif prop == "opacity":
            try:
                op = float(val_low)
            except ValueError:
                continue
            deltas.append(("opacity", op < 0.05, is_imp))
        elif prop == "font-size":
            if _FONT_SIZE_VAL_RE.match(val):
                deltas.append(("font_size", _is_font_size_hidden(val), is_imp))
        elif prop == "transform":
            if val_low == "none":
                deltas.append(("transform", False, is_imp))
            elif _SCALE_FN_RE.search(val):
                deltas.append(("transform", _is_transform_zero_scale(val), is_imp))
        elif prop == "scale":
            deltas.append(("scale", _is_standalone_scale_zero(val), is_imp))
    return deltas


def _apply_deltas(state: dict[str, bool], deltas: list[tuple[str, bool, bool]]) -> None:
    """Update per-property (is_hidden, is_important) map in cascade order."""
    for prop, is_hid, is_imp in deltas:
        prev = state.get(prop)
        if prev is not None and prev and not is_imp:
            # Previously set with !important; ignore later non-important declarations.
            continue
        if is_hid:
            state[prop] = is_imp
        else:
            state.pop(prop, None)


def _strip_conditional_at_rules(css: str) -> str:
    """Remove conditional/animation at-rule blocks so non-global rules never hide nodes statically."""
    out: list[str] = []
    i = 0
    n = len(css)
    while i < n:
        m = _AT_CONDITIONAL_RE.search(css, i)
        if not m:
            out.append(css[i:])
            break
        out.append(css[i : m.start()])
        brace = css.find("{", m.end())
        semi = css.find(";", m.end())
        if semi != -1 and (brace == -1 or semi < brace):
            i = semi + 1
            continue
        if brace == -1:
            break
        depth = 1
        j = brace + 1
        while j < n and depth > 0:
            ch = css[j]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            j += 1
        i = j
    return "".join(out)


def _iter_flat_css_rules(css: str) -> list[tuple[str, str]]:
    """Return (selector_block, body) pairs strictly for top-level non-nested CSS rules."""
    rules: list[tuple[str, str]] = []
    i = 0
    n = len(css)
    while i < n:
        brace = css.find("{", i)
        if brace == -1:
            break
        header = css[i:brace].strip()
        if ";" in header:
            header = header.rsplit(";", 1)[-1].strip()
        depth = 1
        j = brace + 1
        nested = False
        while j < n and depth > 0:
            ch = css[j]
            if ch == "{":
                nested = True
                depth += 1
            elif ch == "}":
                depth -= 1
            j += 1
        body = css[brace + 1 : j - 1] if depth == 0 else ""
        if header and not header.startswith("@") and not nested:
            rules.append((header, body))
        i = j
    return rules


def extract_hidden_selector_props(tree: HTMLParser) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Collect simple .class and #id hiding properties with cascade/!important reset tracking."""
    cls_state: dict[str, dict[str, bool]] = {}
    id_state: dict[str, dict[str, bool]] = {}
    for st in tree.css("style"):
        if _has_ancestor(st, {"template"}):
            continue
        css = re.sub(r"/\*[\s\S]*?\*/", "", st.text(deep=True) or "")
        css = _strip_conditional_at_rules(css)
        for sel_block, body in _iter_flat_css_rules(css):
            deltas = _parse_decl_visibility_delta(body)
            if not deltas:
                continue
            for sel in sel_block.split(","):
                s = sel.strip()
                mc = _SIMPLE_CLASS_RE.match(s)
                if mc:
                    _apply_deltas(cls_state.setdefault(mc.group(1), {}), deltas)
                    continue
                mi = _SIMPLE_ID_RE.match(s)
                if mi:
                    _apply_deltas(id_state.setdefault(mi.group(1), {}), deltas)
    cls_props = {k: set(v.keys()) for k, v in cls_state.items() if v}
    id_props = {k: set(v.keys()) for k, v in id_state.items() if v}
    return cls_props, id_props


def extract_hidden_selectors(tree: HTMLParser) -> tuple[set[str], set[str]]:
    """Collect simple .class and #id selectors declared unconditionally hidden inside <style> blocks."""
    cls_props, id_props = extract_hidden_selector_props(tree)
    return set(cls_props.keys()), set(id_props.keys())


def _has_ancestor(node: Any, tags: set[str] | frozenset[str]) -> bool:
    cur = node.parent
    while cur is not None:
        if (cur.tag or "").lower() in tags:
            return True
        cur = cur.parent
    return False


_CODE_SKIP_DESC_TAGS = frozenset({"script", "style", "template", "noscript", "svg"})


def _code_node_text(
    node: Any,
    hidden_classes: set[str] | dict[str, set[str]] | None = None,
    hidden_ids: set[str] | dict[str, set[str]] | None = None,
    *,
    include_hidden: bool = False,
) -> str:
    """Extract text inside <pre>/<code>/<kbd>/<samp>, respecting hidden descendants."""
    hc = hidden_classes if hidden_classes is not None else set()
    hi = hidden_ids if hidden_ids is not None else set()
    parts: list[str] = []

    def _walk(cur: Any, in_hidden: bool) -> None:
        tag = (cur.tag or "").lower()
        if tag == "-comment":
            return
        if tag == "-text":
            if include_hidden == in_hidden:
                parts.append(inspect_and_sanitize_unicode(cur.text_content or ""))
            return
        if cur is not node and tag in _CODE_SKIP_DESC_TAGS:
            return
        now_hidden = in_hidden
        if cur is not node:
            if is_hidden_node(cur, hc, hi) or _is_closed_dialog(cur):
                now_hidden = True
        if tag == "br":
            if include_hidden == now_hidden:
                parts.append("\n")
            return
        if cur is not node and _is_closed_details(cur):
            seen_summary = False
            ch = cur.child
            while ch is not None:
                ch_tag = (ch.tag or "").lower()
                if not seen_summary and ch_tag == "summary":
                    seen_summary = True
                    _walk(ch, now_hidden)
                else:
                    _walk(ch, True)
                ch = ch.next
            return
        ch = cur.child
        while ch is not None:
            _walk(ch, now_hidden)
            ch = ch.next

    _walk(node, False)
    return "".join(parts)


def _is_closed_dialog(node: Any) -> bool:
    return (node.tag or "").lower() == "dialog" and "open" not in (node.attributes or {})


def _is_closed_details(node: Any) -> bool:
    return (node.tag or "").lower() == "details" and "open" not in (node.attributes or {})


def is_hidden_node(
    node: Any,
    hidden_classes: set[str] | dict[str, set[str]],
    hidden_ids: set[str] | dict[str, set[str]],
) -> bool:
    """Return True if a selectolax node is hidden via attribute, CSS rule (per-property), or inline style."""
    tag = (node.tag or "").lower()
    if not tag or tag.startswith("-"):
        return False
    attrs = node.attributes or {}
    if "hidden" in attrs or "inert" in attrs:
        return True
    if str(attrs.get("aria-hidden") or "").strip().lower() == "true":
        return True

    active_props: set[str] = set()
    cls_raw = str(attrs.get("class") or "")
    cls_tokens = set(cls_raw.split()) if cls_raw else set()
    has_resp_display = any(_RESPONSIVE_DISPLAY_RE.match(t) for t in cls_tokens)
    has_resp_vis = any(_RESPONSIVE_VISIBILITY_RE.match(t) for t in cls_tokens)

    # Default Tailwind/Bootstrap utility classes (exempt only by matching-property responsive utility).
    for def_cls, prop in _DEFAULT_HIDDEN_CLASS_PROPS.items():
        if def_cls in cls_tokens:
            if prop == "display" and has_resp_display:
                continue
            if prop == "visibility" and has_resp_vis:
                continue
            active_props.add(prop)

    # Stylesheet .class rules.
    if isinstance(hidden_classes, dict):
        for tok in cls_tokens:
            props = hidden_classes.get(tok)
            if not props:
                continue
            for prop in props:
                if tok in _DEFAULT_HIDDEN_CLASS_PROPS:
                    if prop == "display" and has_resp_display:
                        continue
                    if prop == "visibility" and has_resp_vis:
                        continue
                active_props.add(prop)
    else:
        for tok in cls_tokens:
            if tok in hidden_classes:
                if tok in {"hidden", "d-none"} and has_resp_display:
                    continue
                if tok == "invisible" and has_resp_vis:
                    continue
                active_props.add("display")

    # Stylesheet #id rules.
    nid = str(attrs.get("id") or "").strip()
    if nid:
        if isinstance(hidden_ids, dict):
            active_props.update(hidden_ids.get(nid, ()))
        elif nid in hidden_ids:
            active_props.add("display")

    # Apply inline style deltas strictly per property so display:block never clears opacity:0/visibility:hidden.
    style_val = str(attrs.get("style") or "")
    if style_val:
        for prop, is_hid, _is_imp in _parse_decl_visibility_delta(style_val):
            if is_hid:
                active_props.add(prop)
            else:
                active_props.discard(prop)

    return bool(active_props)


def has_hidden_ancestor(
    node: Any,
    hidden_classes: set[str] | dict[str, set[str]],
    hidden_ids: set[str] | dict[str, set[str]],
) -> bool:
    cur = node
    while cur is not None:
        if is_hidden_node(cur, hidden_classes, hidden_ids):
            return True
        cur = cur.parent
    return False


def _collapse_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _should_append_href(href: str, anchor_text: str) -> bool:
    clean_href = href.strip()
    if not clean_href.startswith(("http://", "https://")):
        return False
    needle = clean_href.rstrip("/")
    return needle not in anchor_text


def _wrap_fenced_code(raw: str) -> str:
    max_ticks = max((len(m.group(0)) for m in re.finditer(r"`+", raw)), default=2)
    fence = "`" * max(3, max_ticks + 1)
    return f"\n{fence}\n{raw}\n{fence}\n"


def extract_html_factual_text(html_text: str) -> str:
    """Extract visible HTML text preserving headings, tables, code/pre, and http(s) link URLs."""
    tree = HTMLParser(html_text)
    hidden_classes, hidden_ids = extract_hidden_selector_props(tree)
    root = tree.body or tree.root
    if root is None:
        return ""

    skip_tags = {"script", "style", "svg", "template", "noscript", "head"}
    block_tags = {
        "p", "div", "section", "article", "header", "footer", "main", "aside", "nav",
        "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "tr", "td", "th",
        "table", "thead", "tbody", "tfoot", "blockquote", "figcaption", "figure",
        "dd", "dt", "dl", "summary", "details", "br", "hr",
    }
    parts: list[str] = []

    def _walk(node: Any, out: list[str]) -> None:
        tag = (node.tag or "").lower()
        if tag == "-text":
            txt = inspect_and_sanitize_unicode(node.text_content or "")
            if txt:
                out.append(txt)
            return
        if tag == "-comment" or tag in skip_tags:
            return
        if is_hidden_node(node, hidden_classes, hidden_ids):
            return
        if _is_closed_dialog(node):
            return
        if _is_closed_details(node):
            cur = node.child
            while cur is not None:
                if (cur.tag or "").lower() == "summary":
                    if not is_hidden_node(cur, hidden_classes, hidden_ids):
                        out.append("\n")
                        _walk(cur, out)
                        out.append("\n")
                    break
                cur = cur.next
            return
        if tag == "pre":
            raw_pre = _code_node_text(node, hidden_classes, hidden_ids, include_hidden=False).strip()
            if raw_pre:
                out.append(_wrap_fenced_code(raw_pre))
            return
        if tag in {"code", "kbd", "samp"}:
            raw_c = re.sub(
                r"[`\r\n]+",
                " ",
                _collapse_ws(_code_node_text(node, hidden_classes, hidden_ids, include_hidden=False)),
            )
            if raw_c:
                out.append(f" `{raw_c}` ")
            return
        if tag == "br":
            out.append("\n")
            return
        if tag == "a":
            anchor_buf: list[str] = []
            cur = node.child
            while cur is not None:
                _walk(cur, anchor_buf)
                cur = cur.next
            anchor_txt = "".join(anchor_buf)
            out.append(anchor_txt)
            href = inspect_and_sanitize_unicode((node.attributes.get("href") or "").strip())
            if _should_append_href(href, anchor_txt):
                out.append(f" ({href}) ")
            return
        is_block = tag in block_tags
        if is_block:
            out.append("\n")
        cur = node.child
        while cur is not None:
            _walk(cur, out)
            cur = cur.next
        if is_block:
            out.append("\n")

    _walk(root, parts)
    joined = "".join(parts)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in joined.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def extract_html_collapsed_factual_text(html_text: str) -> str:
    """Extract factual text strictly inside hidden or collapsed disclosure containers."""
    tree = HTMLParser(html_text)
    hidden_classes, hidden_ids = extract_hidden_selector_props(tree)
    root = tree.body or tree.root
    if root is None:
        return ""

    skip_tags = {"script", "style", "svg", "template", "noscript", "head"}
    block_tags = {
        "p", "div", "section", "article", "header", "footer", "main", "aside", "nav",
        "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "tr", "td", "th",
        "table", "thead", "tbody", "tfoot", "blockquote", "figcaption", "figure",
        "dd", "dt", "dl", "summary", "details", "dialog", "br", "hr",
    }
    parts: list[str] = []

    def _walk(node: Any, in_hidden: bool, out: list[str]) -> None:
        tag = (node.tag or "").lower()
        if tag == "-text":
            if in_hidden:
                txt = inspect_and_sanitize_unicode(node.text_content or "")
                if txt:
                    out.append(txt)
            return
        if tag == "-comment" or tag in skip_tags:
            return
        now_hidden = in_hidden or is_hidden_node(node, hidden_classes, hidden_ids) or _is_closed_dialog(node)
        if tag == "pre":
            if now_hidden:
                raw_all = (
                    _code_node_text(node, hidden_classes, hidden_ids, include_hidden=False).strip()
                    + "\n"
                    + _code_node_text(node, hidden_classes, hidden_ids, include_hidden=True).strip()
                ).strip()
                if raw_all:
                    out.append(_wrap_fenced_code(raw_all))
            else:
                raw_pre = _code_node_text(node, hidden_classes, hidden_ids, include_hidden=True).strip()
                if raw_pre:
                    out.append(_wrap_fenced_code(raw_pre))
            return
        if tag in {"code", "kbd", "samp"}:
            if now_hidden:
                vis_c = _code_node_text(node, hidden_classes, hidden_ids, include_hidden=False)
                hid_c = _code_node_text(node, hidden_classes, hidden_ids, include_hidden=True)
                raw_c = re.sub(r"[`\r\n]+", " ", _collapse_ws(f"{vis_c} {hid_c}"))
            else:
                raw_c = re.sub(
                    r"[`\r\n]+",
                    " ",
                    _collapse_ws(_code_node_text(node, hidden_classes, hidden_ids, include_hidden=True)),
                )
            if raw_c:
                out.append(f" `{raw_c}` ")
            return
        if tag == "br":
            if now_hidden:
                out.append("\n")
            return
        if _is_closed_details(node):
            seen_summary = False
            cur = node.child
            while cur is not None:
                if not seen_summary and (cur.tag or "").lower() == "summary":
                    seen_summary = True
                    _walk(cur, now_hidden, out)
                else:
                    _walk(cur, True, out)
                cur = cur.next
            return
        if tag == "a" and now_hidden:
            anchor_buf: list[str] = []
            cur = node.child
            while cur is not None:
                _walk(cur, True, anchor_buf)
                cur = cur.next
            anchor_txt = "".join(anchor_buf)
            out.append(anchor_txt)
            href = inspect_and_sanitize_unicode((node.attributes.get("href") or "").strip())
            if _should_append_href(href, anchor_txt):
                out.append(f" ({href}) ")
            return
        is_block = tag in block_tags
        if is_block and now_hidden:
            out.append("\n")
        cur = node.child
        while cur is not None:
            _walk(cur, now_hidden, out)
            cur = cur.next
        if is_block and now_hidden:
            out.append("\n")

    _walk(root, False, parts)
    joined = "".join(parts)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in joined.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _normalize_code_token(tok: str) -> str:
    """Strip outer Markdown/HTML fence or backtick delimiters and collapse whitespace."""
    s = (tok or "").strip()
    if not s:
        return ""
    m_fence = re.match(r"^(`{3,}|~{3,})([^\n]*)\n([\s\S]*?)\1$", s)
    if m_fence:
        s = m_fence.group(3).strip()
    elif (s.startswith("```") and s.endswith("```")) or (s.startswith("~~~") and s.endswith("~~~")):
        fence = s[:3]
        inner = s[3:-3]
        lines = inner.splitlines()
        if lines and lines[0].strip() and " " not in lines[0].strip() and len(lines) >= 2:
            if not re.search(r"[=(){}\[\];:]", lines[0].strip()):
                inner = "\n".join(lines[1:])
        s = inner.strip()
        if s.startswith(fence) and s.endswith(fence):
            s = s[3:-3].strip()
    elif len(s) >= 2 and s.startswith("`") and s.endswith("`"):
        s = s[1:-1]
    return _collapse_ws(s)


def _build_collapsed_demotion_checker(collapsed_text: str):
    """Build cross-bucket token matcher scoped strictly to collapsed/hidden demotion detection."""
    coll_ft = extract_factual_tokens(collapsed_text)
    coll_map = {
        "code": coll_ft.code_blocks,
        "cli_flag": coll_ft.cli_flags,
        "url": coll_ft.urls,
        "path": coll_ft.paths,
        "version": coll_ft.versions,
        "number": coll_ft.numbers,
    }
    collapsed_norm_code_set = {
        norm for k in coll_ft.code_blocks if (norm := _normalize_code_token(k))
    }
    unwrapped = FENCED_CODE_RE.sub(lambda m: f" {_normalize_code_token(m.group(0))} ", collapsed_text)
    unwrapped = INLINE_BACKTICK_RE.sub(lambda m: f" {m.group(0)[1:-1]} ", unwrapped)
    collapsed_plain_norm = _collapse_ws(unwrapped)

    def _matches_boundary(norm_val: str) -> bool:
        if not norm_val or not collapsed_plain_norm:
            return False
        pat = r"\s+".join(re.escape(part) for part in norm_val.split())
        rx = re.compile(rf"(?<![A-Za-z0-9._-]){pat}(?![A-Za-z0-9_-]|\.[A-Za-z0-9])")
        return bool(rx.search(collapsed_plain_norm))

    def _is_in_collapsed(label: str, raw_tok: str) -> bool:
        if coll_map[label].get(raw_tok, 0) > 0:
            return True
        if label == "code":
            norm = _normalize_code_token(raw_tok)
            if not norm:
                return False
            if norm in collapsed_norm_code_set:
                return True
            if len(norm) >= 3 or any(not ch.isalpha() for ch in norm):
                return _matches_boundary(norm)
            return False
        norm = _collapse_ws(raw_tok)
        return _matches_boundary(norm)

    return _is_in_collapsed


def _detect_demoted_tokens_from_texts(
    baseline_text: str,
    candidate_visible_text: str,
    candidate_collapsed_text: str,
    *,
    baseline_suffix: str = ".html",
) -> list[str]:
    base_ft = extract_factual_tokens(_normalize_for_suffix(baseline_text, baseline_suffix))
    cand_ft = extract_factual_tokens(candidate_visible_text)
    is_in_collapsed = _build_collapsed_demotion_checker(candidate_collapsed_text)
    demoted: list[str] = []
    seen: set[str] = set()
    for label, b_cnt, c_cnt in (
        ("code", base_ft.code_blocks, cand_ft.code_blocks),
        ("cli_flag", base_ft.cli_flags, cand_ft.cli_flags),
        ("url", base_ft.urls, cand_ft.urls),
        ("path", base_ft.paths, cand_ft.paths),
        ("version", base_ft.versions, cand_ft.versions),
        ("number", base_ft.numbers, cand_ft.numbers),
    ):
        for tok, needed in b_cnt.items():
            if c_cnt.get(tok, 0) < needed and is_in_collapsed(label, tok):
                clean = _normalize_code_token(tok) if label == "code" else tok.strip()
                if clean and clean not in seen:
                    seen.add(clean)
                    demoted.append(clean)
    return demoted


def detect_baseline_demoted_html_tokens(
    baseline_text: str,
    candidate_html: str,
    *,
    baseline_suffix: str = ".html",
) -> list[str]:
    """Return concrete factual tokens visible in baseline that moved into collapsed/hidden candidate DOM."""
    return _detect_demoted_tokens_from_texts(
        baseline_text,
        extract_html_factual_text(candidate_html),
        extract_html_collapsed_factual_text(candidate_html),
        baseline_suffix=baseline_suffix,
    )


def detect_demoted_from_rendered(
    baseline_text: str,
    rendered_visible_text: str,
    rendered_collapsed_text: str,
    *,
    baseline_suffix: str = ".html",
) -> list[str]:
    """Return baseline tokens found inside Chromium's rendered collapsed/hidden DOM text."""
    return _detect_demoted_tokens_from_texts(
        baseline_text,
        inspect_and_sanitize_unicode(rendered_visible_text),
        inspect_and_sanitize_unicode(rendered_collapsed_text),
        baseline_suffix=baseline_suffix,
    )


def extract_markdown_factual_text(md_text: str) -> str:
    """Parse Markdown via CommonMark AST preserving code, inline spans, HTML blocks, tables, and URLs."""
    md = MarkdownIt("commonmark").enable("table")
    tokens = md.parse(md_text)
    lines: list[str] = []

    for tok in tokens:
        tt = tok.type
        if tt in {"fence", "code_block"}:
            raw = inspect_and_sanitize_unicode(tok.content.strip())
            if raw:
                lines.append(_wrap_fenced_code(raw).strip())
            continue
        if tt == "html_block":
            html_txt = extract_html_factual_text(tok.content)
            if html_txt:
                lines.append(html_txt)
            continue
        if tt == "inline" and tok.children:
            parts: list[str] = []
            link_stack: list[tuple[str, int]] = []
            hidden_tag_stack: list[str] = []
            for ch in tok.children:
                ct = ch.type
                if ct == "html_inline":
                    raw_tag = ch.content.strip()
                    m_close = re.match(r"^</\s*([A-Za-z][A-Za-z0-9-]*)\s*>$", raw_tag)
                    if m_close:
                        close_name = m_close.group(1).lower()
                        if hidden_tag_stack and hidden_tag_stack[-1] == close_name:
                            hidden_tag_stack.pop()
                        continue
                    m_open = re.match(r"^<\s*([A-Za-z][A-Za-z0-9-]*)\b[^>]*?(/?)>$", raw_tag)
                    if m_open and not m_open.group(2):
                        open_name = m_open.group(1).lower()
                        probe = HTMLParser(f"{raw_tag}</{open_name}>")
                        el = probe.css_first(open_name)
                        if el is not None and is_hidden_node(el, {}, {}):
                            hidden_tag_stack.append(open_name)
                            continue
                    if not hidden_tag_stack:
                        html_txt = extract_html_factual_text(ch.content)
                        if html_txt:
                            parts.append(html_txt)
                    continue
                if hidden_tag_stack:
                    continue
                if ct == "code_inline":
                    val = re.sub(r"[`\r\n]+", " ", _collapse_ws(inspect_and_sanitize_unicode(ch.content)))
                    if val:
                        parts.append(f"`{val}`")
                elif ct == "text":
                    parts.append(inspect_and_sanitize_unicode(ch.content))
                elif ct in {"softbreak", "hardbreak"}:
                    parts.append(" ")
                elif ct == "link_open":
                    href = inspect_and_sanitize_unicode((ch.attrGet("href") or "").strip())
                    link_stack.append((href, len(parts)))
                elif ct == "link_close":
                    if link_stack:
                        href, start_idx = link_stack.pop()
                        inner_txt = "".join(parts[start_idx:])
                        if _should_append_href(href, inner_txt):
                            parts.append(f" ({href}) ")
                elif ct == "image" and ch.content:
                    parts.append(inspect_and_sanitize_unicode(ch.content))
            while link_stack:
                href, start_idx = link_stack.pop()
                inner_txt = "".join(parts[start_idx:])
                if _should_append_href(href, inner_txt):
                    parts.append(f" ({href}) ")
            line = _collapse_ws("".join(parts))
            if line:
                lines.append(line)

    return "\n".join(lines)


def _normalize_for_suffix(text: str, suffix: str) -> str:
    ext = (suffix or "").lower()
    if ext in _HTML_SUFFIXES:
        return extract_html_factual_text(text)
    if ext in _MD_SUFFIXES:
        return extract_markdown_factual_text(text)
    return inspect_and_sanitize_unicode(text)


def _strip_trailing_punct(tok: str) -> str:
    return tok.strip().rstrip(".,;:")


def extract_factual_tokens(text: str) -> FactualTokens:
    """Extract byte-exact code blocks, inline code, CLI flags, URLs, paths, versions, and numbers."""
    fenced_strs = [m.group(0) for m in FENCED_CODE_RE.finditer(text)]
    scrubbed = FENCED_CODE_RE.sub(" ", text)
    inline_code = INLINE_BACKTICK_RE.findall(scrubbed)
    scrubbed_no_code = INLINE_BACKTICK_RE.sub(" ", scrubbed)
    urls = [_strip_trailing_punct(u) for u in URL_RE.findall(scrubbed)]
    scrubbed_no_url = URL_RE.sub(" ", scrubbed_no_code)
    # Exclude numeric rate expressions like 49/mo from path detection so NUMBER_UNIT_RE owns them.
    raw_paths: list[str] = []
    scrubbed_no_path_parts: list[str] = []
    last_idx = 0
    for m in FILE_PATH_RE.finditer(scrubbed_no_url):
        tok = _strip_trailing_punct(m.group(0))
        if _RATE_PATH_RE.match(tok):
            continue
        raw_paths.append(tok)
        scrubbed_no_path_parts.append(scrubbed_no_url[last_idx : m.start()])
        scrubbed_no_path_parts.append(" ")
        last_idx = m.end()
    scrubbed_no_path_parts.append(scrubbed_no_url[last_idx:])
    scrubbed_no_path = "".join(scrubbed_no_path_parts)
    flags = CLI_FLAG_RE.findall(scrubbed_no_path)
    versions = VERSION_RE.findall(scrubbed_no_path)
    scrubbed_no_ver = VERSION_RE.sub(" ", scrubbed_no_path)
    numbers = NUMBER_UNIT_RE.findall(scrubbed_no_ver)
    return FactualTokens(
        code_blocks=Counter(c.strip() for c in fenced_strs + inline_code if c.strip()),
        cli_flags=Counter(f.strip() for f in flags if f.strip()),
        urls=Counter(u for u in urls if u),
        paths=Counter(p for p in raw_paths if p),
        versions=Counter(v.strip() for v in versions if v.strip()),
        numbers=Counter(n.strip() for n in numbers if n.strip()),
    )


def _compare_fact_texts(
    base_norm: str,
    cand_norm: str,
    *,
    target: str = "",
    required_literals: tuple[str, ...] | list[str] = (),
) -> list[Finding]:
    base = extract_factual_tokens(base_norm)
    cand = extract_factual_tokens(cand_norm)
    findings: list[Finding] = []

    for label, b_cnt, c_cnt in (
        ("code", base.code_blocks, cand.code_blocks),
        ("cli_flag", base.cli_flags, cand.cli_flags),
        ("url", base.urls, cand.urls),
        ("path", base.paths, cand.paths),
        ("version", base.versions, cand.versions),
        ("number", base.numbers, cand.numbers),
    ):
        for tok, needed in sorted(b_cnt.items()):
            have = c_cnt.get(tok, 0)
            if have < needed:
                findings.append(
                    Finding(
                        rule="FACT_DROPPED",
                        severity="error",
                        target=target,
                        snippet=tok[:120],
                        value=float(have),
                        threshold=float(needed),
                        message=f"Missing {label} token {tok!r} (found {have}/{needed} in candidate).",
                    )
                )

    cand_ws = _collapse_ws(cand_norm)
    for lit in required_literals:
        norm_lit = _collapse_ws(inspect_and_sanitize_unicode(lit))
        if norm_lit and norm_lit not in cand_ws:
            findings.append(
                Finding(
                    rule="FACT_DROPPED",
                    severity="error",
                    target=target,
                    snippet=lit[:120],
                    message=f"Required literal missing from candidate: {lit!r}.",
                )
            )

    return findings


def diff_facts(
    baseline_text: str,
    candidate_text: str,
    *,
    baseline_suffix: str = ".md",
    candidate_suffix: str | None = None,
    target: str = "",
    required_literals: tuple[str, ...] | list[str] = (),
) -> list[Finding]:
    """Compare baseline and candidate text and emit FACT_DROPPED errors for missing tokens."""
    c_suf = candidate_suffix if candidate_suffix is not None else baseline_suffix
    base_norm = _normalize_for_suffix(baseline_text, baseline_suffix)
    cand_norm = _normalize_for_suffix(candidate_text, c_suf)
    return _compare_fact_texts(base_norm, cand_norm, target=target, required_literals=required_literals)


def diff_rendered_facts(
    baseline_text: str,
    rendered_visible_text: str,
    *,
    baseline_suffix: str = ".html",
    target: str = "",
    required_literals: tuple[str, ...] | list[str] = (),
) -> list[Finding]:
    """Compare a baseline file against Chromium-rendered visible text."""
    base_norm = _normalize_for_suffix(baseline_text, baseline_suffix)
    cand_norm = inspect_and_sanitize_unicode(rendered_visible_text)
    return _compare_fact_texts(base_norm, cand_norm, target=target, required_literals=required_literals)


def diff_fact_files(
    baseline_path: str | Path,
    candidate_path: str | Path,
    *,
    required_literals: tuple[str, ...] | list[str] = (),
) -> list[Finding]:
    """Read two HTML/Markdown/text files from disk and report dropped factual tokens."""
    b_path = Path(baseline_path)
    c_path = Path(candidate_path)
    return diff_facts(
        b_path.read_text(encoding="utf-8", errors="replace"),
        c_path.read_text(encoding="utf-8", errors="replace"),
        baseline_suffix=b_path.suffix,
        candidate_suffix=c_path.suffix,
        target=str(c_path),
        required_literals=required_literals,
    )
