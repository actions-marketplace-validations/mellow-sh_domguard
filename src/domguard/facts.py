"""Unicode sanitization, hidden-DOM exclusion, and byte-exact factual preservation."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import html as html_lib
from pathlib import Path
import re
from typing import Any
import unicodedata

from markdown_it import MarkdownIt
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from domguard.types import Finding

ZERO_WIDTH_BIDI_RE = re.compile(
    "["
    "\u200b-\u200f"
    "\u202a-\u202e"
    "\u2060-\u2064"
    "\u2066-\u2069"
    "\ufeff"
    "\u00ad"
    "\u034f"
    "\u180e"
    "]"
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

URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+")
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
VERSION_RE = re.compile(r"\bv?\d+\.\d+(?:\.\d+)?(?:-[A-Za-z0-9.]+)?\b")
NUMBER_UNIT_RE = re.compile(
    r"(?:\$|€|£)?\d+(?:,\d{3})*(?:\.\d+)?(?:\s?(?:%|ms|s|sec|min|GB|MB|KB|MiB|GiB|px|rem|em|x|Hz|k|M|B)\b|/(?:mo|yr|day|hr|wk|month|year|seat|user)\b)?"
)
FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_RATE_PATH_RE = re.compile(r"^\d+(?:\.\d+)?/(?:mo|yr|day|hr|wk|month|year|seat|user|s|sec|min)$", re.IGNORECASE)

_CSS_RULE_HIDDEN_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_INLINE_HIDDEN_RE = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|opacity\s*:\s*0(?:\.0+)?(?:\s*;|\s*$|!)|font-size\s*:\s*0(?:px|rem|em|pt)?(?:\s*;|\s*$|!))",
    re.IGNORECASE,
)
_SIMPLE_CLASS_RE = re.compile(r"^\.([A-Za-z_-][A-Za-z0-9_-]*)$")
_SIMPLE_ID_RE = re.compile(r"^#([A-Za-z_-][A-Za-z0-9_-]*)$")
_DEFAULT_HIDDEN_CLASSES = frozenset({"d-none", "hidden", "invisible"})
_WORD_TOKEN_RE = re.compile(r"[^\s\d.,;:!?()\[\]{}\"'/\\<>@#$%^&*+=|~`_-]+")
_HTML_SUFFIXES = frozenset({".html", ".htm"})
_MD_SUFFIXES = frozenset({".md", ".markdown"})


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
    """Strip zero-width/BiDi formatting chars, normalize mixed-script homoglyphs, and apply NFKC."""
    if not text:
        return ""
    check_text = text[1:] if text.startswith("\ufeff") else text
    cleaned = ZERO_WIDTH_BIDI_RE.sub("", check_text)

    def _fix_mixed(m: re.Match[str]) -> str:
        word = m.group(0)
        if not _is_mixed_script_homoglyph_word(word):
            return word
        return word.translate(CONFUSABLES_MAP)

    cleaned = _WORD_TOKEN_RE.sub(_fix_mixed, cleaned)
    return unicodedata.normalize("NFKC", cleaned)


def _strip_conditional_at_rules(css: str) -> str:
    """Remove @media / @supports / @container blocks so screen-conditional rules never mark nodes globally hidden."""
    out: list[str] = []
    i = 0
    n = len(css)
    at_re = re.compile(r"@(?:media|supports|container)\b", re.IGNORECASE)
    while i < n:
        m = at_re.search(css, i)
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


def extract_hidden_selectors(tree: HTMLParser) -> tuple[set[str], set[str]]:
    """Collect simple .class and #id selectors declared unconditionally hidden inside <style> blocks."""
    hidden_classes: set[str] = set()
    hidden_ids: set[str] = set()
    for st in tree.css("style"):
        if _has_ancestor(st, {"template"}):
            continue
        css = re.sub(r"/\*[\s\S]*?\*/", "", st.text(deep=True) or "")
        css = _strip_conditional_at_rules(css)
        for m in _CSS_RULE_HIDDEN_RE.finditer(css):
            sel_block, body = m.group(1), m.group(2)
            if not _INLINE_HIDDEN_RE.search(body):
                continue
            for sel in sel_block.split(","):
                s = sel.strip()
                mc = _SIMPLE_CLASS_RE.match(s)
                if mc:
                    hidden_classes.add(mc.group(1))
                    continue
                mi = _SIMPLE_ID_RE.match(s)
                if mi:
                    hidden_ids.add(mi.group(1))
    return hidden_classes, hidden_ids


def _has_ancestor(node: Any, tags: set[str] | frozenset[str]) -> bool:
    cur = node.parent
    while cur is not None:
        if (cur.tag or "").lower() in tags:
            return True
        cur = cur.parent
    return False


_CODE_SKIP_DESC_TAGS = frozenset({"script", "style", "template", "noscript", "svg"})


def _code_node_text(node: Any) -> str:
    """Extract text inside <pre>/<code>/<kbd>/<samp> skipping nested script/style/template/noscript/svg."""
    parts: list[str] = []

    def _walk(cur: Any) -> None:
        tag = (cur.tag or "").lower()
        if tag == "-comment":
            return
        if tag == "-text":
            parts.append(html_lib.unescape(cur.text_content or ""))
            return
        if cur is not node and tag in _CODE_SKIP_DESC_TAGS:
            return
        if tag == "br":
            parts.append("\n")
            return
        ch = cur.child
        while ch is not None:
            _walk(ch)
            ch = ch.next

    _walk(node)
    return "".join(parts)


def _is_closed_dialog(node: Any) -> bool:
    return (node.tag or "").lower() == "dialog" and "open" not in (node.attributes or {})


def _is_closed_details(node: Any) -> bool:
    return (node.tag or "").lower() == "details" and "open" not in (node.attributes or {})


def _first_direct_summary(details_node: Any) -> Any | None:
    cur = details_node.child
    while cur is not None:
        if (cur.tag or "").lower() == "summary":
            return cur
        cur = cur.next
    return None


def is_hidden_node(node: Any, hidden_classes: set[str], hidden_ids: set[str]) -> bool:
    """Return True if a selectolax node is hidden via attribute, inline style, or simple CSS rule."""
    tag = (node.tag or "").lower()
    if not tag or tag.startswith("-"):
        return False
    attrs = node.attributes or {}
    if "hidden" in attrs or "inert" in attrs:
        return True
    if str(attrs.get("aria-hidden") or "").strip().lower() == "true":
        return True
    style_val = str(attrs.get("style") or "")
    if style_val and _INLINE_HIDDEN_RE.search(style_val):
        return True
    nid = str(attrs.get("id") or "").strip()
    if nid and nid in hidden_ids:
        return True
    cls_raw = str(attrs.get("class") or "")
    if cls_raw:
        cls_tokens = set(cls_raw.split())
        if cls_tokens & _DEFAULT_HIDDEN_CLASSES or cls_tokens & hidden_classes:
            return True
    return False


def has_hidden_ancestor(node: Any, hidden_classes: set[str], hidden_ids: set[str]) -> bool:
    cur = node
    while cur is not None:
        if is_hidden_node(cur, hidden_classes, hidden_ids):
            return True
        cur = cur.parent
    return False


def _collapse_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def extract_html_factual_text(html_text: str) -> str:
    """Extract visible HTML text preserving headings, tables, code/pre, and http(s) link URLs."""
    clean_text = inspect_and_sanitize_unicode(html_text)
    tree = HTMLParser(clean_text)
    hidden_classes, hidden_ids = extract_hidden_selectors(tree)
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

    def _walk(node: Any) -> None:
        tag = (node.tag or "").lower()
        if tag == "-text":
            txt = html_lib.unescape(node.text_content or "")
            if txt:
                parts.append(txt)
            return
        if tag == "-comment" or tag in skip_tags:
            return
        if is_hidden_node(node, hidden_classes, hidden_ids):
            return
        if _is_closed_dialog(node):
            return
        if _is_closed_details(node):
            summary = _first_direct_summary(node)
            if summary is not None and not is_hidden_node(summary, hidden_classes, hidden_ids):
                parts.append("\n")
                _walk(summary)
                parts.append("\n")
            return
        if tag == "pre":
            raw_pre = _code_node_text(node).strip()
            if raw_pre:
                parts.append(f"\n```\n{raw_pre}\n```\n")
            return
        if tag in {"code", "kbd", "samp"}:
            raw_c = re.sub(r"[`\r\n]+", " ", _collapse_ws(_code_node_text(node)))
            if raw_c:
                parts.append(f" `{raw_c}` ")
            return
        if tag == "br":
            parts.append("\n")
            return
        is_block = tag in block_tags
        if is_block:
            parts.append("\n")
        cur = node.child
        while cur is not None:
            _walk(cur)
            cur = cur.next
        if tag == "a":
            href = (node.attributes.get("href") or "").strip()
            if href.startswith(("http://", "https://")):
                parts.append(f" ({href}) ")
        if is_block:
            parts.append("\n")

    _walk(root)
    joined = "".join(parts)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in joined.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def extract_html_collapsed_factual_text(html_text: str) -> str:
    """Extract factual text strictly inside hidden or collapsed disclosure containers."""
    clean_text = inspect_and_sanitize_unicode(html_text)
    tree = HTMLParser(clean_text)
    hidden_classes, hidden_ids = extract_hidden_selectors(tree)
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

    def _walk(node: Any, in_hidden: bool) -> None:
        tag = (node.tag or "").lower()
        if tag == "-text":
            if in_hidden:
                txt = html_lib.unescape(node.text_content or "")
                if txt:
                    parts.append(txt)
            return
        if tag == "-comment" or tag in skip_tags:
            return
        now_hidden = in_hidden or is_hidden_node(node, hidden_classes, hidden_ids) or _is_closed_dialog(node)
        if tag == "pre" and now_hidden:
            raw_pre = _code_node_text(node).strip()
            if raw_pre:
                parts.append(f"\n```\n{raw_pre}\n```\n")
            return
        if tag in {"code", "kbd", "samp"} and now_hidden:
            raw_c = re.sub(r"[`\r\n]+", " ", _collapse_ws(_code_node_text(node)))
            if raw_c:
                parts.append(f" `{raw_c}` ")
            return
        if tag == "br":
            if now_hidden:
                parts.append("\n")
            return
        if _is_closed_details(node):
            summary = _first_direct_summary(node)
            cur = node.child
            while cur is not None:
                if summary is not None and cur == summary:
                    _walk(cur, now_hidden)
                else:
                    _walk(cur, True)
                cur = cur.next
            return
        is_block = tag in block_tags
        if is_block and now_hidden:
            parts.append("\n")
        cur = node.child
        while cur is not None:
            _walk(cur, now_hidden)
            cur = cur.next
        if tag == "a" and now_hidden:
            href = (node.attributes.get("href") or "").strip()
            if href.startswith(("http://", "https://")):
                parts.append(f" ({href}) ")
        if is_block and now_hidden:
            parts.append("\n")

    _walk(root, False)
    joined = "".join(parts)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in joined.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _normalize_code_token(tok: str) -> str:
    """Strip outer Markdown/HTML fence or backtick delimiters and collapse whitespace."""
    s = (tok or "").strip()
    if not s:
        return ""
    if (s.startswith("```") and s.endswith("```")) or (s.startswith("~~~") and s.endswith("~~~")):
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


def detect_baseline_demoted_html_tokens(
    baseline_text: str,
    candidate_html: str,
    *,
    baseline_suffix: str = ".html",
) -> list[str]:
    """Return concrete factual tokens visible in baseline that moved into collapsed/hidden candidate DOM."""
    base_ft = extract_factual_tokens(_normalize_for_suffix(baseline_text, baseline_suffix))
    cand_ft = extract_factual_tokens(extract_html_factual_text(candidate_html))
    is_in_collapsed = _build_collapsed_demotion_checker(extract_html_collapsed_factual_text(candidate_html))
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


def extract_markdown_factual_text(md_text: str) -> str:
    """Parse Markdown via CommonMark AST preserving code, inline spans, tables, and http(s) URLs."""
    clean_text = inspect_and_sanitize_unicode(md_text)
    md = MarkdownIt("commonmark").enable("table")
    tokens = md.parse(clean_text)
    lines: list[str] = []

    for tok in tokens:
        tt = tok.type
        if tt in {"fence", "code_block"}:
            raw = tok.content.strip()
            if raw:
                lines.append(f"```\n{raw}\n```")
            continue
        if tt == "inline" and tok.children:
            parts: list[str] = []
            for ch in tok.children:
                ct = ch.type
                if ct == "code_inline":
                    val = re.sub(r"[`\r\n]+", " ", _collapse_ws(ch.content))
                    if val:
                        parts.append(f"`{val}`")
                elif ct == "text":
                    parts.append(ch.content)
                elif ct in {"softbreak", "hardbreak"}:
                    parts.append(" ")
                elif ct == "link_open":
                    href = (ch.attrGet("href") or "").strip()
                    if href.startswith(("http://", "https://")):
                        parts.append(f" ({href}) ")
                elif ct == "image" and ch.content:
                    parts.append(ch.content)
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
    fenced = FENCED_CODE_RE.findall(text)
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
    # Extract numbers before masking flags only? Flags don't start with digits; keep URL-scrubbed text for flags/versions.
    flags = CLI_FLAG_RE.findall(scrubbed_no_url)
    versions = VERSION_RE.findall(scrubbed_no_path)
    scrubbed_no_ver = VERSION_RE.sub(" ", scrubbed_no_path)
    numbers = NUMBER_UNIT_RE.findall(scrubbed_no_ver)
    return FactualTokens(
        code_blocks=Counter(c.strip() for c in fenced + inline_code if c.strip()),
        cli_flags=Counter(f.strip() for f in flags if f.strip()),
        urls=Counter(u for u in urls if u),
        paths=Counter(p for p in raw_paths if p),
        versions=Counter(v.strip() for v in versions if v.strip()),
        numbers=Counter(n.strip() for n in numbers if n.strip()),
    )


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

    for lit in required_literals:
        if lit and lit not in cand_norm:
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
