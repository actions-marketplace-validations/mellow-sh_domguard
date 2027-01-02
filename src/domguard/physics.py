"""Headless Chromium rendered-DOM layout physics, anti-cloaking, and composited WCAG checks."""

from __future__ import annotations

from contextlib import contextmanager
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import math
from pathlib import Path
import re
import socket
import threading
from typing import Any, Iterator
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import url2pathname

from coloraide import Color
from playwright.sync_api import sync_playwright

from domguard._dom_scripts import (
    _CLS_INIT_JS,
    _DEMOTED_RECHECK_JS,
    _DOM_AUDIT_JS,
    _INTERACTIVE_COLLECT_JS,
    _MODAL_OCCLUSION_JS,
    _STRESS_RTL_APPLY_JS,
    _STRESS_RTL_RESTORE_JS,
)
from domguard._v03_scripts import _V03_ZERO_GOLDEN_JS
from domguard.v03_checks import (
    DEFAULT_CANVAS_LIGHT_RGB,
    emit_load_asset_errors,
    emit_v03_zero_golden_findings,
    resolve_canvas_default_bg,
    run_agent_stability_probe,
    run_diff_rtl_probe,
    run_safe_interactions_probe,
    run_sweep_widths_probe,
)
from domguard.facts import (
    detect_demoted_from_rendered,
    diff_facts,
    diff_rendered_facts,
)
from domguard.static_checks import check_debug_token_leaks
from domguard.types import CheckReport, DEFAULT_VIEWPORTS, Finding, Viewport

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECT_HOPS = 5
_LDH_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.?$")
_IPV4_PART_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*)$")
_GRADIENT_FN_RE = re.compile(r"(?:repeating-)?(?:linear|radial|conic)-gradient\s*\(", re.IGNORECASE)
_GRAD_SKIP_PREFIX_RE = re.compile(
    r"^(?:to\s+(?:top|bottom|left|right)(?:\s+(?:top|bottom|left|right))?"
    r"|circle|ellipse|closest-side|closest-corner|farthest-side|farthest-corner"
    r"|at\s+.*|from\s+.*|in\s+.*"
    r"|[-+]?\d*\.?\d+(?:deg|grad|rad|turn))$",
    re.IGNORECASE,
)
_GRAD_STOP_POS_RE = re.compile(r"(?:\s+(?:[-+]?\d*\.?\d+(?:%|px|em|rem|vw|vh|deg|grad|rad|turn)|calc\([^)]*\)))+$", re.IGNORECASE)
_INTERACTIVE_SKIP_RE = re.compile(r"\b(delete|remove|logout|log out|sign out|reset|destroy|drop|wipe)\b", re.IGNORECASE)
_CROSS_ORIGIN_STRIP_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization"})
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_STRESS_RTL_RULES = frozenset(
    {
        "HORIZONTAL_VIEWPORT_OVERFLOW",
        "ELEMENT_HORIZONTAL_CLIP",
        "TEXT_CLIPPED_OVERFLOW_HIDDEN",
        "SIBLING_TEXT_OVERLAP",
        "RTL_GLYPH_CLIPPED",
        "RTL_BIDI_OVERFLOW",
        "TABLE_UNSCROLLABLE_OVERFLOW",
        "TABLE_NUMERIC_TRUNCATED",
        "MOBILE_TAP_TARGET_OVERLAP",
    }
)


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def list_directory(self, path: str | Any) -> Any:
        self.send_error(403, "Directory listing disabled")
        return None

    def send_head(self) -> Any:
        try:
            root = Path(self.directory).resolve()
            raw_target = Path(self.translate_path(self.path))
            resolved = raw_target.resolve()
        except (OSError, ValueError):
            self.send_error(403, "Forbidden")
            return None
        if not resolved.is_relative_to(root):
            self.send_error(403, "Forbidden")
            return None
        if resolved.is_dir():
            # Mirror stdlib index precedence: validate the FIRST existing/symlinked index and fail closed on escape.
            for idx_name in ("index.html", "index.htm"):
                cand = raw_target / idx_name
                if cand.is_symlink() or cand.exists():
                    try:
                        cand_res = cand.resolve()
                    except (OSError, ValueError):
                        self.send_error(403, "Forbidden")
                        return None
                    if not cand_res.is_relative_to(root) or not cand_res.is_file():
                        self.send_error(403, "Forbidden")
                        return None
                    return super().send_head()
            self.send_error(403, "Directory listing disabled")
            return None
        return super().send_head()


@contextmanager
def _ephemeral_http_server(root: Path) -> Iterator[str]:
    handler = functools.partial(_QuietHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


def _resolve_contained_site_entry(site_root: Path, entry: str) -> Path | None:
    """Resolve a site entry_path strictly within site_root, returning None on escape or invalid path."""
    raw = str(entry)
    if "\x00" in raw or raw.startswith(("\\\\", "//")):
        return None
    root = site_root.resolve()
    rel = raw.replace("\\", "/").lstrip("/")
    if not rel:
        return None
    cand_part = Path(rel)
    if cand_part.is_absolute() or cand_part.drive or _DRIVE_PREFIX_RE.match(rel):
        return None
    try:
        ep = (root / cand_part).resolve()
    except (OSError, ValueError):
        return None
    if not ep.is_relative_to(root) or ep == root:
        return None
    return ep


def _display_target_label(resolved_path: Path, raw_target: str | Path) -> str:
    """Preserve CWD-relative POSIX path for GitHub annotations without altering screenshot stems."""
    try:
        cwd = Path.cwd().resolve()
        if resolved_path.is_relative_to(cwd):
            return resolved_path.relative_to(cwd).as_posix()
    except (OSError, ValueError):
        pass
    return Path(raw_target).as_posix()


def _has_unsafe_url_syntax(url: str) -> bool:
    """Reject backslashes before ?/#, ASCII control chars, or whitespace to prevent WHATWG parser drift."""
    if not url:
        return True
    for ch in url:
        o = ord(ch)
        if o < 0x20 or o == 0x7F or ch.isspace():
            return True
    head = re.split(r"[?#]", url, maxsplit=1)[0]
    return "\\" in head


def _parse_ipv4_shorthand(host: str) -> ipaddress.IPv4Address | None:
    """Parse non-canonical WHATWG IPv4 forms (decimal/octal/hex single int or 2-4 dotted parts)."""
    stripped = host.rstrip(".")
    if not stripped:
        return None
    parts = stripped.split(".")
    if len(parts) > 4:
        return None
    if not all(_IPV4_PART_RE.match(p) for p in parts):
        return None
    nums: list[int] = []
    for p in parts:
        try:
            if p.lower().startswith("0x"):
                nums.append(int(p, 16))
            elif len(p) > 1 and p.startswith("0"):
                nums.append(int(p, 8))
            else:
                nums.append(int(p, 10))
        except ValueError:
            return None
    if any(n < 0 for n in nums):
        return None
    if any(n > 255 for n in nums[:-1]):
        return None
    rem_bits = 8 * (5 - len(nums))
    if nums[-1] >= (1 << rem_bits):
        return None
    ipv4_int = 0
    for n in nums[:-1]:
        ipv4_int = (ipv4_int << 8) | n
    ipv4_int = (ipv4_int << rem_bits) | nums[-1]
    return ipaddress.IPv4Address(ipv4_int)


def _parse_ip_strict(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return _parse_ipv4_shorthand(host)


def _effective_port(scheme: str, port: int | None) -> int | None:
    if port is not None:
        return port
    if scheme == "http":
        return 80
    if scheme == "https":
        return 443
    return None


def _is_same_origin(url: str, allowed_origin: str) -> bool:
    if _has_unsafe_url_syntax(url):
        return False
    try:
        u = urlsplit(url)
        a = urlsplit(allowed_origin)
        u_port = u.port
        a_port = a.port
    except ValueError:
        return False
    if u.username is not None or u.password is not None:
        return False
    us = (u.scheme or "").lower()
    as_ = (a.scheme or "").lower()
    if not us or us != as_:
        return False
    uh = (u.hostname or "").lower()
    ah = (a.hostname or "").lower()
    if not uh or uh != ah:
        return False
    return _effective_port(us, u_port) == _effective_port(as_, a_port)


def _is_non_public_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    )


def _classify_private_or_local(url: str, *, fail_closed_dns: bool = False) -> str | None:
    """Return 'private', 'dns_error', or None for an HTTP(S) URL."""
    if _has_unsafe_url_syntax(url):
        return "private"
    try:
        u = urlsplit(url)
        _ = u.port
    except ValueError:
        return "private"
    if u.username is not None or u.password is not None:
        return "private"
    host = (u.hostname or "").strip().lower().rstrip(".")
    if not host:
        return "private"
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return "private"
    parsed_ip = _parse_ip_strict(host)
    if parsed_ip is not None:
        return "private" if _is_non_public_ip(parsed_ip) else None
    # Reject colon-bearing non-IP hosts and percent-encoded non-IP hosts before DNS resolution.
    if ":" in host or "%" in host or not _LDH_HOST_RE.match(host):
        return "private"
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return "dns_error" if fail_closed_dns else None
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            addr = _parse_ip_strict(str(sockaddr[0]))
            if addr is not None and _is_non_public_ip(addr):
                return "private"
    return None


def _is_private_or_local_url(url: str, *, fail_closed_dns: bool = False) -> bool:
    """Return True when URL has unsafe syntax, targets localhost/*.local, or resolves to a non-public IP."""
    return _classify_private_or_local(url, fail_closed_dns=fail_closed_dns) is not None


def _is_allowed_file_url(url: str, allowed_file_root: Path | None) -> bool:
    if allowed_file_root is None or not url or "\x00" in url or "\\" in url:
        return False
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    if (u.scheme or "").lower() != "file":
        return False
    if u.netloc and u.netloc.lower() != "localhost":
        return False
    # Block UNC-style file://localhost//server/share and file:////server/share before Win32 Path.resolve().
    if u.path.startswith(("//", "/\\")):
        return False
    try:
        local_str = url2pathname(u.path)
        if local_str.startswith(("\\\\", "//")):
            return False
        target_path = Path(local_str).resolve()
        root_res = allowed_file_root.resolve()
        return target_path.is_relative_to(root_res)
    except (OSError, ValueError):
        return False


def _is_valid_http_redirect(
    next_url: str,
    *,
    allow_external: bool,
    allowed_origin: str | None,
    block_private_dest: bool,
) -> bool:
    if _has_unsafe_url_syntax(next_url):
        return False
    try:
        u = urlsplit(next_url)
        _ = u.port
    except ValueError:
        return False
    if (u.scheme or "").lower() not in {"http", "https"} or not u.netloc:
        return False
    if u.username is not None or u.password is not None:
        return False
    if not allow_external:
        if allowed_origin is None or not _is_same_origin(next_url, allowed_origin):
            return False
    if block_private_dest and _is_private_or_local_url(next_url, fail_closed_dns=True):
        return False
    return True


def _norm_url_for_match(url: str) -> str:
    try:
        u = urlsplit(url)
        scheme = u.scheme.lower()
        host = (u.hostname or "").lower()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = _effective_port(scheme, u.port)
        default_port = 80 if scheme == "http" else 443 if scheme == "https" else None
        netloc = f"{host}:{port}" if port is not None and port != default_port else host
        path = u.path or "/"
        query = f"?{u.query}" if u.query else ""
        return f"{scheme}://{netloc}{path}{query}"
    except ValueError:
        return url


def _parse_srgb_rgba(raw: str) -> tuple[float, float, float, float] | None:
    if not raw or raw.strip().lower() == "transparent":
        return None
    try:
        c = Color(raw.strip())
        alpha = float(c.alpha())
        if not math.isfinite(alpha) or alpha <= 0.0:
            return None
        srgb = c.convert("srgb")
        r_raw = float(srgb["red"])
        g_raw = float(srgb["green"])
        b_raw = float(srgb["blue"])
        if not (math.isfinite(r_raw) and math.isfinite(g_raw) and math.isfinite(b_raw)):
            return None
        r = max(0.0, min(1.0, r_raw))
        g = max(0.0, min(1.0, g_raw))
        b = max(0.0, min(1.0, b_raw))
        return (r, g, b, max(0.0, min(1.0, alpha)))
    except Exception:
        return None


def _split_css_top_level(expr: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(expr):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(expr[start:idx].strip())
            start = idx + 1
    tail = expr[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _extract_gradient_layers(bg_image: str) -> list[list[tuple[float, float, float, float]]] | None:
    """Parse per-gradient stop lists bottom-to-top; preserve transparent as (0,0,0,0); None on url()/unparseable."""
    raw = (bg_image or "").strip()
    if not raw or raw.lower() == "none":
        return []
    if re.search(r"\burl\s*\(", raw, re.IGNORECASE):
        return None
    layers: list[list[tuple[float, float, float, float]]] = []
    for m in _GRADIENT_FN_RE.finditer(raw):
        open_idx = m.end() - 1
        depth = 1
        j = open_idx + 1
        while j < len(raw) and depth > 0:
            if raw[j] == "(":
                depth += 1
            elif raw[j] == ")":
                depth -= 1
            j += 1
        inner = raw[open_idx + 1 : j - 1] if depth == 0 else ""
        stops: list[tuple[float, float, float, float]] = []
        for arg in _split_css_top_level(inner, ","):
            if not arg or _GRAD_SKIP_PREFIX_RE.match(arg):
                continue
            cand = _GRAD_STOP_POS_RE.sub("", arg).strip()
            if cand.lower() == "transparent":
                stops.append((0.0, 0.0, 0.0, 0.0))
                continue
            parsed = _parse_srgb_rgba(cand)
            if parsed is not None:
                stops.append(parsed)
            else:
                try:
                    c = Color(cand)
                    if float(c.alpha()) <= 0.0:
                        stops.append((0.0, 0.0, 0.0, 0.0))
                except Exception:
                    pass
        if not stops:
            return None
        layers.append(stops)
    if not layers:
        return None
    # CSS Backgrounds & Borders paints the first listed gradient on top -> reverse to bottom-to-top.
    layers.reverse()
    return layers


def _extract_gradient_stops(bg_image: str) -> list[tuple[float, float, float, float]] | None:
    """Flattened gradient stops helper (bottom-to-top) preserving transparent stops."""
    layers = _extract_gradient_layers(bg_image)
    if layers is None:
        return None
    if not layers:
        return []
    return [st for layer in layers for st in layer]


def _pick_spread_stops(bgs: list[tuple[float, float, float]], cap: int = 8) -> list[tuple[float, float, float]]:
    if len(bgs) <= cap:
        return bgs
    scored = sorted(bgs, key=lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2])
    # Always retain darkest and lightest stops alongside evenly spaced intermediates.
    out = [scored[0], scored[-1]]
    step = (len(scored) - 1) / float(cap - 1)
    for i in range(1, cap - 1):
        out.append(scored[int(round(i * step))])
    return out


def _blend_rgb(
    top: tuple[float, float, float],
    bottom: tuple[float, float, float],
    alpha: float,
) -> tuple[float, float, float]:
    a = max(0.0, min(1.0, alpha))
    return (
        top[0] * a + bottom[0] * (1.0 - a),
        top[1] * a + bottom[1] * (1.0 - a),
        top[2] * a + bottom[2] * (1.0 - a),
    )


def _normalize_bg_layers(bg_layers: list[Any]) -> list[dict[str, Any]]:
    norm: list[dict[str, Any]] = []
    for item in bg_layers:
        if isinstance(item, dict):
            norm.append(
                {
                    "color": str(item.get("color") or ""),
                    "bgImage": str(item.get("bgImage") or "none"),
                    "opacity": float(item.get("opacity", 1.0)),
                }
            )
        elif isinstance(item, str):
            norm.append({"color": item, "bgImage": "none", "opacity": 1.0})
    return norm


def _composite_bg_srgb(bg_layers: list[Any]) -> tuple[float, float, float]:
    """Legacy helper returning a single representative sRGB background."""
    layers = _normalize_bg_layers(bg_layers)
    out = (1.0, 1.0, 1.0)
    for layer in reversed(layers):
        behind = out
        cur = behind
        rgba = _parse_srgb_rgba(layer["color"])
        if rgba is not None:
            cur = _blend_rgb(rgba[:3], cur, rgba[3])
        g_layers = _extract_gradient_layers(layer["bgImage"])
        if g_layers:
            for g in g_layers:
                cur = _blend_rgb(g[0][:3], cur, g[0][3])
        op = layer["opacity"]
        out = _blend_rgb(cur, behind, op) if op < 0.999 else cur
    return out


def _eval_contrast_candidates(
    fg_rgba: tuple[float, float, float, float],
    bg_layers: list[Any],
    *,
    default_bg: tuple[float, float, float] = DEFAULT_CANVAS_LIGHT_RGB,
) -> list[tuple[tuple[float, float, float], tuple[float, float, float]]] | None:
    """Compute CSS-Compositing-faithful (fg_rgb, bg_rgb) pairs across multi-layer gradients and group opacity."""
    layers = _normalize_bg_layers(bg_layers)
    # Track (un-faded group_bg, behind_bg, opacity) per layer so fg alpha blends onto un-faded group surface first.
    states: list[tuple[tuple[float, float, float], list[tuple[float, float, float, tuple[float, float, float]]]]] = [
        (default_bg, [])
    ]
    for layer in reversed(layers):
        op = max(0.0, min(1.0, layer["opacity"]))
        rgba = _parse_srgb_rgba(layer["color"])
        g_layers = _extract_gradient_layers(layer["bgImage"])
        if g_layers is None:
            return None
        next_states: list[tuple[tuple[float, float, float], list[tuple[float, float, float, tuple[float, float, float]]]]] = []
        for behind_rgb, hist in states:
            cur_list = [behind_rgb]
            if rgba is not None:
                cur_list = [_blend_rgb(rgba[:3], b, rgba[3]) for b in cur_list]
            if g_layers:
                for g_stops in g_layers:
                    expanded: list[tuple[float, float, float]] = []
                    for b in cur_list:
                        for st in g_stops:
                            expanded.append(_blend_rgb(st[:3], b, st[3]))
                    if len(expanded) > 8:
                        keep = _pick_spread_stops(expanded, 8)
                        cur_list = keep
                    else:
                        cur_list = expanded
            for group_bg in cur_list:
                if op < 0.999:
                    next_states.append((group_bg, hist + [(op, behind_rgb)]))
                else:
                    next_states.append((group_bg, hist))
        if len(next_states) > 8:
            scored = sorted(next_states, key=lambda st: 0.2126 * st[0][0] + 0.7152 * st[0][1] + 0.0722 * st[0][2])
            picked = [scored[0], scored[-1]]
            step = (len(scored) - 1) / 7.0
            for i in range(1, 7):
                picked.append(scored[int(round(i * step))])
            states = picked
        else:
            states = next_states

    # Blend fg onto each un-faded group surface, then apply ancestor/self opacity layers top-down to both fg and bg.
    pairs: list[tuple[tuple[float, float, float], tuple[float, float, float]]] = []
    for group_bg, hist in states:
        fg_rgb = _blend_rgb(fg_rgba[:3], group_bg, fg_rgba[3])
        bg_rgb = group_bg
        for op, behind_rgb in reversed(hist):
            fg_rgb = _blend_rgb(fg_rgb, behind_rgb, op)
            bg_rgb = _blend_rgb(bg_rgb, behind_rgb, op)
        pairs.append((fg_rgb, bg_rgb))
    return pairs


def _check_low_alpha_candidates(candidates: list[dict[str, Any]], target: str, vp_lbl: str) -> list[Finding]:
    """Sole emitter of low-alpha foreground ANTI_CLOAKING_HIDDEN_TEXT (uncapped across DOM size)."""
    findings: list[Finding] = []
    seen_keys: set[str] = set()
    for p in candidates:
        bg_clip = str(p.get("bgClip") or "").lower()
        has_bg_img = bool(p.get("hasBgImage"))
        if "text" in bg_clip and has_bg_img:
            continue
        raw = str(p.get("fgRaw") or "").strip()
        if not raw:
            continue
        if raw.lower() == "transparent":
            alpha_val = 0.0
        else:
            try:
                alpha_val = float(Color(raw).alpha())
            except Exception:
                continue
            if not math.isfinite(alpha_val):
                continue
        el_op = float(p.get("elOpacity", 1.0))
        eff_alpha = max(0.0, min(1.0, alpha_val * el_op))
        if eff_alpha <= 0.1:
            sel = str(p.get("selector") or p.get("tag") or "")
            if sel in seen_keys:
                continue
            seen_keys.add(sel)
            findings.append(
                Finding(
                    rule="ANTI_CLOAKING_HIDDEN_TEXT",
                    severity="error",
                    target=target,
                    viewport=vp_lbl,
                    selector=sel,
                    snippet=str(p.get("text") or ""),
                    value=round(eff_alpha, 3),
                    threshold=0.1,
                    message=f"Near-transparent text color in <{p['tag']}> (alpha={round(eff_alpha, 3)}).",
                )
            )
    return findings


def _check_contrast_pairs(
    pairs: list[dict[str, Any]],
    target: str,
    vp_lbl: str,
    *,
    default_bg: tuple[float, float, float] = DEFAULT_CANVAS_LIGHT_RGB,
) -> list[Finding]:
    findings: list[Finding] = []
    seen_keys: set[tuple[str, str]] = set()
    wcag_count = 0
    for p in pairs:
        sel = str(p.get("selector") or p.get("tag") or "")
        txt = str(p.get("text") or "")
        bg_clip = str(p.get("bgClip") or "").lower()
        has_bg_img = bool(p.get("hasBgImage"))
        if "text" in bg_clip and has_bg_img:
            continue
        fg_rgba = _parse_srgb_rgba(str(p.get("fgRaw") or ""))
        el_op = float(p.get("elOpacity", 1.0))
        # Low-alpha ANTI_CLOAKING_HIDDEN_TEXT is emitted solely by _check_low_alpha_candidates.
        if fg_rgba is None or (fg_rgba[3] * el_op) <= 0.1:
            continue
        if wcag_count >= 12:
            continue
        cand_pairs = _eval_contrast_candidates(fg_rgba, list(p.get("bgLayers") or []), default_bg=default_bg)
        if cand_pairs is None:
            continue
        worst_ratio = float("inf")
        worst_fg = None
        worst_bg = None
        for fg_eff, bg_rgb in cand_pairs:
            fg_c = Color("srgb", list(fg_eff))
            bg_c = Color("srgb", list(bg_rgb))
            ratio = float(fg_c.contrast(bg_c, method="wcag21"))
            if ratio < worst_ratio:
                worst_ratio = ratio
                worst_fg = fg_c
                worst_bg = bg_c
        if worst_fg is None or worst_bg is None:
            continue
        fs = float(p.get("fontSize", 16.0))
        fw = int(p.get("fontWeight", 400))
        is_large = fs >= 24.0 or (fs >= 18.66 and fw >= 700)
        req = 3.0 if is_large else 4.5
        if worst_ratio < req:
            key = (sel, txt[:20])
            if key in seen_keys:
                continue
            seen_keys.add(key)
            wcag_count += 1
            dl = abs(float(worst_fg.convert("oklch")["lightness"]) - float(worst_bg.convert("oklch")["lightness"]))
            findings.append(
                Finding(
                    rule="WCAG_CONTRAST_FAIL",
                    severity="error",
                    target=target,
                    viewport=vp_lbl,
                    selector=sel,
                    value=round(worst_ratio, 2),
                    threshold=req,
                    message=f"Contrast {worst_ratio:.2f}:1 < {req:.1f}:1 (OKLCH dL={dl:.2f}) on <{p['tag']}>.",
                    snippet=txt,
                )
            )
    return findings


def _emit_dom_core_findings(
    dom: dict[str, Any],
    *,
    target_label: str,
    vp_lbl: str,
    vw: int,
    offline: bool,
    aborted_external: set[str],
    include_non_core: bool = True,
) -> list[Finding]:
    findings: list[Finding] = []
    if dom.get("hOverflowDoc") or (dom.get("rtlNegBleed") and not (dom.get("rtl") or {}).get("overflows")):
        findings.append(
            Finding(
                rule="HORIZONTAL_VIEWPORT_OVERFLOW",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector="html",
                value=float(dom.get("scrollW", 0)),
                threshold=float(vw),
                message=f"Horizontal overflow at {vp_lbl}: scrollWidth={dom.get('scrollW')} > clientWidth={vw}.",
            )
        )

    for clk in dom.get("cloaked") or []:
        kind = clk.get("kind")
        if kind == "demoted_baseline_fact":
            msg = f"Baseline-visible fact demoted into hidden/collapsed <{clk['tag']}> ({clk.get('words')}w)."
        elif kind == "display_hidden":
            msg = f"Hidden container <{clk['tag']}> conceals {clk.get('words')} words of DOM text."
        elif kind == "opacity":
            msg = f"Near-invisible text in <{clk['tag']}> (opacity={clk.get('opacity')})."
        else:
            msg = f"Tiny cloaked text in <{clk['tag']}> (fontSize={clk.get('fontSize')}px)."
        findings.append(
            Finding(
                rule="ANTI_CLOAKING_HIDDEN_TEXT",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=clk.get("selector", ""),
                snippet=clk.get("text", ""),
                message=msg,
            )
        )

    for lap in dom.get("overlaps") or []:
        findings.append(
            Finding(
                rule="SIBLING_TEXT_OVERLAP",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=lap.get("selector", ""),
                message=f"In-flow sibling overlap ({lap['ix']}x{lap['iy']}px) between {lap['a']!r} and {lap['b']!r}.",
            )
        )

    for img in dom.get("brokenImages") or []:
        src = str(img.get("src") or "")
        if src in aborted_external and not offline:
            continue
        findings.append(
            Finding(
                rule="BROKEN_IMAGE",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=img.get("selector", ""),
                snippet=src[:120],
                message=f"Visible <img> failed to load (naturalWidth=0): {src[:120]}.",
            )
        )

    tbl = dom.get("table") or {}
    for leak in tbl.get("debugLeaks") or []:
        findings.append(
            Finding(
                rule="RAW_DEBUG_TOKEN_LEAK",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=leak.get("selector", ""),
                snippet=str(leak.get("text") or ""),
                message=f"Raw runtime/debug token leaked in rendered table cell: {leak.get('token')!r}.",
            )
        )
    for leak in tbl.get("ieeeLeaks") or []:
        findings.append(
            Finding(
                rule="RAW_IEEE_FLOAT_LEAK",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=leak.get("selector", ""),
                snippet=str(leak.get("text") or ""),
                message=f"Unformatted IEEE-754 float leaked in rendered table cell: {leak.get('token')!r}.",
            )
        )

    if not include_non_core:
        return findings

    for ov in dom.get("hOverflows") or []:
        findings.append(
            Finding(
                rule="ELEMENT_HORIZONTAL_CLIP",
                severity="warn",
                target=target_label,
                viewport=vp_lbl,
                selector=ov.get("selector", ""),
                snippet=ov.get("text", ""),
                message=f"<{ov['tag']}> extends beyond viewport width ({ov['left']}..{ov['right']} vs 0..{ov['vw']}).",
            )
        )

    for cl in dom.get("clipped") or []:
        findings.append(
            Finding(
                rule="TEXT_CLIPPED_OVERFLOW_HIDDEN",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=cl.get("selector", ""),
                snippet=cl.get("text", ""),
                value=float(cl.get("scrollH", 0)),
                threshold=float(cl.get("clientH", 0)),
                message=f"Text clipped inside overflow:hidden <{cl['tag']}> (scrollH={cl['scrollH']} > clientH={cl['clientH']}).",
            )
        )

    for uc in dom.get("unlabelledClickables") or []:
        findings.append(
            Finding(
                rule="UNLABELLED_CLICKABLE",
                severity="warn",
                target=target_label,
                viewport=vp_lbl,
                selector=uc.get("selector", ""),
                snippet=uc.get("text", ""),
                message=f"Clickable <{uc['tag']}> missing semantic role or accessible name.",
            )
        )

    for di in dom.get("distortedImages") or []:
        findings.append(
            Finding(
                rule="IMAGE_ASPECT_DISTORTED",
                severity="warn",
                target=target_label,
                viewport=vp_lbl,
                selector=di.get("selector", ""),
                snippet=str(di.get("src") or ""),
                value=float(di["distort"]),
                threshold=0.18,
                message=(
                    f"Image aspect ratio distorted by {di['distort']:.0%} "
                    f"(natural={di['natRatio']}, rendered={di['renRatio']})."
                ),
            )
        )

    mob = dom.get("mobile")
    if isinstance(mob, dict):
        cls_val = float(mob.get("cls") or 0.0)
        if cls_val > 0.25:
            findings.append(
                Finding(
                    rule="MOBILE_LAYOUT_SHIFT_CLS",
                    severity="error",
                    target=target_label,
                    viewport=vp_lbl,
                    value=cls_val,
                    threshold=0.25,
                    message=f"Mobile CLS={cls_val:.3f} > 0.25 (severe layout shift).",
                )
            )
        elif cls_val > 0.10:
            findings.append(
                Finding(
                    rule="MOBILE_LAYOUT_SHIFT_CLS",
                    severity="warn",
                    target=target_label,
                    viewport=vp_lbl,
                    value=cls_val,
                    threshold=0.10,
                    message=f"Mobile CLS={cls_val:.3f} > 0.10 (elevated layout shift).",
                )
            )
        for sm in mob.get("tapSmall") or []:
            findings.append(
                Finding(
                    rule="MOBILE_TAP_TARGET_SMALL",
                    severity="warn",
                    target=target_label,
                    viewport=vp_lbl,
                    selector=sm.get("selector", ""),
                    snippet=str(sm.get("text") or ""),
                    value=float(min(sm["w"], sm["h"])),
                    threshold=24.0,
                    message=f"Interactive <{sm['tag']}> tap target {sm['w']}x{sm['h']}px < 24x24px.",
                )
            )
        for ov in mob.get("tapOverlaps") or []:
            findings.append(
                Finding(
                    rule="MOBILE_TAP_TARGET_OVERLAP",
                    severity="error",
                    target=target_label,
                    viewport=vp_lbl,
                    selector=ov.get("selector", ""),
                    snippet=f"{ov.get('a', '')} <> {ov.get('b', '')}",
                    message=f"Overlapping mobile tap targets ({ov['ix']}x{ov['iy']}px).",
                )
            )

    rtl = dom.get("rtl")
    if isinstance(rtl, dict):
        for rc in rtl.get("clipped") or []:
            findings.append(
                Finding(
                    rule="RTL_GLYPH_CLIPPED",
                    severity="error",
                    target=target_label,
                    viewport=vp_lbl,
                    selector=rc.get("selector", ""),
                    snippet=str(rc.get("text") or ""),
                    value=float(rc["scrollH"]),
                    threshold=float(rc["clientH"]),
                    message=f"RTL/BiDi text vertically clipped inside <{rc['tag']}> (scrollH={rc['scrollH']} > clientH={rc['clientH']}).",
                )
            )
        for ro in rtl.get("overflows") or []:
            findings.append(
                Finding(
                    rule="RTL_BIDI_OVERFLOW",
                    severity="error",
                    target=target_label,
                    viewport=vp_lbl,
                    selector=ro.get("selector", ""),
                    snippet=str(ro.get("text") or ""),
                    message=f"Mixed RTL/LTR token overflow in <{ro['tag']}> (scrollW={ro['scrollW']}, clientW={ro['clientW']}).",
                )
            )
        for rm in rtl.get("misaligned") or []:
            kind = rm.get("kind")
            msg = (
                "RTL block has explicit text-align:left."
                if kind == "text_align_left"
                else "RTL navigation contains unflipped right chevron."
            )
            findings.append(
                Finding(
                    rule="RTL_DIRECTIONAL_MISALIGN",
                    severity="warn",
                    target=target_label,
                    viewport=vp_lbl,
                    selector=rm.get("selector", ""),
                    snippet=str(rm.get("text") or ""),
                    message=msg,
                )
            )
        for bu in rtl.get("bidiUnisolated") or []:
            kind = str(bu.get("kind") or "token")
            tok = str(bu.get("token") or "")
            tag = str(bu.get("tag") or "")
            findings.append(
                Finding(
                    rule="RTL_BIDI_UNISOLATED",
                    severity="error",
                    target=target_label,
                    viewport=vp_lbl,
                    selector=str(bu.get("selector") or ""),
                    snippet=str(bu.get("text") or ""),
                    message=(
                        f"Unisolated LTR {kind} token {tok!r} inside RTL <{tag}>; "
                        'wrap token in <bdi> or dir="ltr" (or CSS unicode-bidi: isolate).'
                    ),
                )
            )

    for tr in tbl.get("numericTruncated") or []:
        findings.append(
            Finding(
                rule="TABLE_NUMERIC_TRUNCATED",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=tr.get("selector", ""),
                snippet=str(tr.get("text") or ""),
                value=float(tr["scrollW"]),
                threshold=float(tr["clientW"]),
                message=f"Numeric/unit table cell truncated (scrollW={tr['scrollW']} > clientW={tr['clientW']}).",
            )
        )
    for us in tbl.get("unscrollable") or []:
        findings.append(
            Finding(
                rule="TABLE_UNSCROLLABLE_OVERFLOW",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=us.get("selector", ""),
                value=float(us["scrollW"]),
                threshold=float(us["vw"]),
                message=f"Wide table (scrollW={us['scrollW']} > vw={us['vw']}) lacks horizontal scroll wrapper.",
            )
        )

    return findings


def _emit_rendered_debug_leaks(
    leaks: list[dict[str, Any]],
    existing: list[Finding],
    *,
    target_label: str,
    vp_lbl: str,
) -> list[Finding]:
    """Emit non-table rendered debug token leaks deduplicated by (token, snippet[:40])."""
    seen_tok_snip: set[tuple[str, str]] = set()
    existing_tbl_leaks = [f for f in existing if f.rule == "RAW_DEBUG_TOKEN_LEAK"]
    out: list[Finding] = []
    for leak in leaks:
        snip = str(leak.get("text") or "")
        tok = str(leak.get("token") or "")
        key = (tok, snip[:40])
        if key in seen_tok_snip:
            continue
        if any(repr(tok) in f.message and (f.snippet or "")[:40] == snip[:40] for f in existing_tbl_leaks):
            continue
        seen_tok_snip.add(key)
        out.append(
            Finding(
                rule="RAW_DEBUG_TOKEN_LEAK",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=str(leak.get("selector") or ""),
                snippet=snip,
                message=f"Raw runtime/debug token leaked in visible UI outside <code>: {tok!r}.",
            )
        )
    return out


def _dedup_static_debug_leaks(static_findings: list[Finding], dom_findings: list[Finding]) -> list[Finding]:
    """Keep static RAW_DEBUG_TOKEN_LEAK only when rendered DOM did not emit the same (token, snippet)."""
    dom_leaks = [f for f in dom_findings if f.rule == "RAW_DEBUG_TOKEN_LEAK"]
    if not dom_leaks:
        return static_findings
    out: list[Finding] = []
    for f in static_findings:
        if f.rule == "RAW_DEBUG_TOKEN_LEAK":
            snip40 = (f.snippet or "")[:40]
            if any((df.snippet or "")[:40] == snip40 and df.message.rsplit(":", 1)[-1] == f.message.rsplit(":", 1)[-1] for df in dom_leaks):
                continue
        out.append(f)
    return out


def _run_stress_rtl_probe(
    page: Any,
    *,
    target_label: str,
    vp_lbl: str,
    vw: int,
    offline: bool,
    aborted_external: set[str],
    baseline_dom: dict[str, Any],
    cloak_min_words: int,
    demoted_tokens: list[str],
) -> tuple[list[Finding], dict[str, Any]]:
    baseline_geom = _emit_dom_core_findings(
        baseline_dom,
        target_label=target_label,
        vp_lbl=vp_lbl,
        vw=vw,
        offline=offline,
        aborted_external=aborted_external,
        include_non_core=True,
    )
    base_sigs = {(f.rule, f.selector) for f in baseline_geom if f.rule in _STRESS_RTL_RULES}

    try:
        apply_res = page.evaluate(_STRESS_RTL_APPLY_JS) or {}
    except Exception:
        return [], {"applied": False, "slots_swapped": 0, "new_findings": 0, "restored": True}

    slots = list(apply_res.get("slots") or [])
    swapped_count = int(apply_res.get("swappedCount") or 0)
    if swapped_count == 0:
        try:
            page.evaluate(_STRESS_RTL_RESTORE_JS)
        except Exception:
            pass
        return [], {"applied": False, "slots_swapped": 0, "new_findings": 0, "restored": True}

    slot_by_sel: dict[str, dict[str, Any]] = {}
    for sl in slots:
        sel = str(sl.get("selector") or "")
        if sel and sel not in slot_by_sel:
            slot_by_sel[sel] = sl

    findings: list[Finding] = []
    restored = False
    try:
        page.evaluate(
            "() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )
        stress_dom = page.evaluate(
            _DOM_AUDIT_JS,
            {
                "cloakMinWords": int(cloak_min_words),
                "demotedTokens": list(demoted_tokens),
                "checkMobile": vw <= 480,
                "checkRtl": True,
                "checkBidiIsolation": False,
                "checkTable": True,
                "collectRenderedText": False,
            },
        )
        if isinstance(stress_dom, dict):
            stress_lbl = f"{vp_lbl}@stress_rtl"
            post_findings = _emit_dom_core_findings(
                stress_dom,
                target_label=target_label,
                vp_lbl=stress_lbl,
                vw=vw,
                offline=offline,
                aborted_external=aborted_external,
                include_non_core=True,
            )
            for pf in post_findings:
                if pf.rule not in _STRESS_RTL_RULES:
                    continue
                if (pf.rule, pf.selector) in base_sigs:
                    continue
                base_sigs.add((pf.rule, pf.selector))
                slot = slot_by_sel.get(pf.selector)
                if slot is None and " <> " in pf.selector:
                    for part in pf.selector.split(" <> "):
                        if part in slot_by_sel:
                            slot = slot_by_sel[part]
                            break
                msg = f"[stress_rtl:{pf.rule}] {pf.message}"
                if slot is not None:
                    msg += f" (before={str(slot.get('before') or '')!r} -> after={str(slot.get('after') or '')!r})"
                findings.append(
                    Finding(
                        rule="STRESS_RTL",
                        severity=pf.severity,
                        target=target_label,
                        viewport=stress_lbl,
                        selector=pf.selector,
                        snippet=pf.snippet,
                        value=pf.value,
                        threshold=pf.threshold,
                        message=msg,
                    )
                )
    except Exception:
        pass
    finally:
        try:
            page.evaluate(_STRESS_RTL_RESTORE_JS)
            restored = True
        except Exception:
            restored = False

    return findings, {
        "applied": True,
        "slots_swapped": swapped_count,
        "new_findings": len(findings),
        "restored": restored,
    }


def _run_interactive_probe(
    page: Any,
    *,
    target_label: str,
    vp_lbl: str,
    vw: int,
    offline: bool,
    aborted_external: set[str],
    baseline_dom: dict[str, Any],
    failed_responses: list[tuple[int, str]],
    max_steps: int,
    cloak_min_words: int,
    demoted_tokens: list[str],
) -> tuple[list[Finding], dict[str, Any]]:
    findings: list[Finding] = []
    base_sig = {
        (f.rule, (f.message or "")[:80], (f.snippet or "")[:40])
        for f in _emit_dom_core_findings(
            baseline_dom,
            target_label=target_label,
            vp_lbl=vp_lbl,
            vw=vw,
            offline=offline,
            aborted_external=aborted_external,
            include_non_core=False,
        )
    }

    seen_req: set[tuple[int, str]] = set()
    seen_modal_traps: set[tuple[str, str]] = set()
    for st_code, r_url in failed_responses:
        key = (st_code, r_url)
        if key in seen_req:
            continue
        seen_req.add(key)
        findings.append(
            Finding(
                rule="INTERACTIVE_BROKEN_REQUEST",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                snippet=r_url[:120],
                value=float(st_code),
                message=f"HTTP {st_code} response during page load: {r_url[:140]}",
            )
        )

    try:
        plan = page.evaluate(_INTERACTIVE_COLLECT_JS, max(1, min(30, int(max_steps))))
        items = list((plan or {}).get("items") or [])
        prev_modals = (page.evaluate(_MODAL_OCCLUSION_JS, []) or {}).get("visibleIds") or []
    except Exception:
        return findings, {"steps_run": 0, "modals_checked": 0, "failed_requests": len(seen_req), "post_click_findings": 0}

    steps_run = 0
    modals_checked = 0
    post_click_count = 0
    for step_idx, item in enumerate(items, 1):
        step_id = int(item["stepId"])
        label = str(item.get("label") or f"ctrl_{step_id}")
        step_loc = f"{vp_lbl}@step:{step_idx}:{label}"
        prev_fail_len = len(failed_responses)

        try:
            locator = page.locator(f'[data-domguard-step="{step_id}"]')
            if locator.count() == 0 or not locator.first.is_visible(timeout=500):
                continue
            live_parts = [
                (locator.first.inner_text(timeout=500) or "").strip(),
                (locator.first.get_attribute("aria-label", timeout=500) or "").strip(),
                (locator.first.get_attribute("title", timeout=500) or "").strip(),
            ]
            live_name = " ".join(p for p in live_parts if p)
            if live_name and _INTERACTIVE_SKIP_RE.search(live_name):
                continue
            locator.first.click(timeout=2000)
            page.wait_for_timeout(120)
        except Exception:
            continue

        steps_run += 1

        try:
            mod_res = page.evaluate(_MODAL_OCCLUSION_JS, prev_modals) or {}
        except Exception:
            # Control likely navigated or destroyed the execution context; record requests and stop safely.
            for st_code, r_url in failed_responses[prev_fail_len:]:
                key = (st_code, r_url)
                if key not in seen_req:
                    seen_req.add(key)
                    findings.append(
                        Finding(
                            rule="INTERACTIVE_BROKEN_REQUEST",
                            severity="error",
                            target=target_label,
                            viewport=step_loc,
                            snippet=r_url[:120],
                            value=float(st_code),
                            message=f"HTTP {st_code} response after interaction '{label}': {r_url[:140]}",
                        )
                    )
                    post_click_count += 1
            break

        vis_ids = list(mod_res.get("visibleIds") or [])
        modals_checked += len(vis_ids)
        for tr in mod_res.get("traps") or []:
            trap_key = (str(tr.get("modal") or ""), str(tr.get("occluder") or ""))
            if trap_key in seen_modal_traps:
                continue
            seen_modal_traps.add(trap_key)
            findings.append(
                Finding(
                    rule="INTERACTIVE_MODAL_OCCLUSION_TRAP",
                    severity="error",
                    target=target_label,
                    viewport=step_loc,
                    message=(
                        f"Modal {tr.get('modal')} is occluded at {tr.get('point')} "
                        f"by {tr.get('occluder')} (z-index / backdrop trap)."
                    ),
                )
            )
            post_click_count += 1
        prev_modals = vis_ids

        for st_code, r_url in failed_responses[prev_fail_len:]:
            key = (st_code, r_url)
            if key in seen_req:
                continue
            seen_req.add(key)
            findings.append(
                Finding(
                    rule="INTERACTIVE_BROKEN_REQUEST",
                    severity="error",
                    target=target_label,
                    viewport=step_loc,
                    snippet=r_url[:120],
                    value=float(st_code),
                    message=f"HTTP {st_code} response after interaction '{label}': {r_url[:140]}",
                )
            )
            post_click_count += 1

        try:
            post_dom = page.evaluate(
                _DOM_AUDIT_JS,
                {
                    "cloakMinWords": int(cloak_min_words),
                    "demotedTokens": list(demoted_tokens),
                    "checkMobile": vw <= 480,
                    "checkRtl": True,
                    "checkTable": True,
                    "collectRenderedText": False,
                },
            )
        except Exception:
            continue
        post_core = _emit_dom_core_findings(
            post_dom,
            target_label=target_label,
            vp_lbl=step_loc,
            vw=vw,
            offline=offline,
            aborted_external=aborted_external,
            include_non_core=False,
        )
        for pf in post_core:
            sig = (pf.rule, (pf.message or "").replace(step_loc, vp_lbl)[:80], (pf.snippet or "")[:40])
            if sig in base_sig:
                continue
            base_sig.add(sig)
            findings.append(pf)
            post_click_count += 1

    return findings, {
        "steps_run": steps_run,
        "modals_checked": modals_checked,
        "failed_requests": len(seen_req),
        "post_click_findings": post_click_count,
    }


def _safe_shot_stem(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("_")[:80] or "page"


def _audit_url_with_playwright(
    browser: Any,
    url: str,
    *,
    target_label: str,
    shot_label: str | None = None,
    viewports: list[Viewport],
    offline: bool,
    allow_external: bool,
    cloak_min_words: int,
    save_shots_dir: Path | None,
    deny_all_non_file: bool,
    allowed_file_root: Path | None,
    allowed_origin: str | None,
    capture_html: bool = False,
    demoted_tokens: list[str] | None = None,
    baseline_raw: str | None = None,
    baseline_suffix: str = ".html",
    interactive: bool = False,
    interactive_max_steps: int = 8,
    stress_rtl: bool = False,
    diff_rtl: bool = False,
    check_agent_stability: bool = False,
    settle_ms: int = 1500,
    check_interactions: bool = False,
    check_dark: bool = False,
    sweep_widths: bool = False,
    is_ephemeral_local: bool = False,
) -> tuple[list[Finding], dict[str, str], dict[str, Any], str, str, str]:
    findings: list[Finding] = []
    screenshots: dict[str, str] = {}
    vp_metrics: dict[str, Any] = {}
    offline_leaks: set[str] = set()
    aborted_external: set[str] = set()
    blocked_redirects: list[tuple[str, str]] = []
    blocked_redirect_sources: set[str] = set()
    rendered_html = ""
    rendered_visible_text = ""
    rendered_collapsed_text = ""
    dem_list = list(demoted_tokens or ())
    effective_shot_label = shot_label if shot_label is not None else target_label
    target_is_public = _is_http_url(url) and not _is_private_or_local_url(url, fail_closed_dns=False)
    block_private_hops = target_is_public or is_ephemeral_local

    if save_shots_dir is not None:
        save_shots_dir.mkdir(parents=True, exist_ok=True)

    for vp_idx, (vw, vh) in enumerate(viewports):
        vp_lbl = f"{vw}x{vh}"
        failed_responses: list[tuple[int, str]] = []
        api_404_urls: set[str] = set()
        console_errors: list[tuple[str, str]] = []
        page_errors: list[str] = []
        top_nav_blocked = False
        prefetched_top: list[Any] | None = None
        interaction_wall = [False]

        ctx = browser.new_context(
            viewport={"width": vw, "height": vh},
            device_scale_factor=1,
            service_workers="block",
        )
        page = ctx.new_page()

        def _abort_route(route: Any, req_url: str, *, mark_offline: bool = True) -> None:
            aborted_external.add(req_url)
            if offline and mark_offline:
                offline_leaks.add(req_url[:140])
            try:
                route.abort()
            except Exception:
                pass

        def _on_popup(popup: Any) -> None:
            if popup is page:
                return
            def _log_popup_req(req: Any) -> None:
                p_url = str(req.url or "")
                if not p_url or p_url == "about:blank":
                    return
                if offline:
                    offline_leaks.add(p_url[:140])
                elif block_private_hops and _classify_private_or_local(p_url, fail_closed_dns=True) == "private":
                    blocked_redirects.append((url, p_url))
            try:
                popup.on("request", _log_popup_req)
            except Exception:
                pass
            try:
                p_url = popup.url or ""
                if p_url and p_url != "about:blank":
                    if offline:
                        offline_leaks.add(p_url[:140])
                    elif block_private_hops and _classify_private_or_local(p_url, fail_closed_dns=True) == "private":
                        blocked_redirects.append((url, p_url))
            except Exception:
                pass
            try:
                popup.close()
            except Exception:
                pass

        def _handle_ws_route(ws: Any) -> None:
            ws_url = str(ws.url or "")
            if deny_all_non_file or offline:
                aborted_external.add(ws_url)
                if offline:
                    offline_leaks.add(ws_url[:140])
                try:
                    ws.close(code=1008, reason="Blocked")
                except Exception:
                    pass
                return
            if _has_unsafe_url_syntax(ws_url):
                blocked_redirects.append((url, ws_url))
                try:
                    ws.close(code=1008, reason="Blocked")
                except Exception:
                    pass
                return
            try:
                u = urlsplit(ws_url)
                scheme_map = {"ws": "http", "wss": "https"}
                if u.scheme.lower() not in scheme_map or not u.netloc:
                    blocked_redirects.append((url, ws_url))
                    ws.close(code=1008, reason="Blocked")
                    return
                http_equiv = f"{scheme_map[u.scheme.lower()]}://{u.netloc}{u.path or '/'}"
            except Exception:
                try:
                    ws.close(code=1008, reason="Blocked")
                except Exception:
                    pass
                return
            if not allow_external and not (allowed_origin is not None and _is_same_origin(http_equiv, allowed_origin)):
                aborted_external.add(ws_url)
                try:
                    ws.close(code=1008, reason="Blocked")
                except Exception:
                    pass
                return
            if block_private_hops and _is_private_or_local_url(http_equiv, fail_closed_dns=True):
                blocked_redirects.append((url, ws_url))
                try:
                    ws.close(code=1008, reason="Blocked")
                except Exception:
                    pass
                return
            ws.connect_to_server()

        def _handle_route(route: Any) -> None:
            nonlocal prefetched_top
            req = route.request
            r_url = req.url
            low_url = r_url.lower()
            if (
                prefetched_top is not None
                and req.is_navigation_request()
                and req.frame == page.main_frame
                and _norm_url_for_match(r_url) == _norm_url_for_match(prefetched_top[0])
            ):
                _pf_url, pf_resp = prefetched_top
                prefetched_top = None
                try:
                    route.fulfill(response=pf_resp)
                except Exception:
                    pass
                finally:
                    try:
                        pf_resp.dispose()
                    except Exception:
                        pass
                return

            if interaction_wall[0]:
                method_up = (req.method or "GET").upper()
                if method_up != "GET":
                    try:
                        route.abort()
                    except Exception:
                        pass
                    return
                if req.is_navigation_request() and req.frame == page.main_frame:
                    cur_page_url = page.url or url
                    if _norm_url_for_match(r_url) != _norm_url_for_match(cur_page_url):
                        try:
                            route.abort()
                        except Exception:
                            pass
                        return
                if allowed_origin is not None and low_url.startswith(("http://", "https://")) and not _is_same_origin(r_url, allowed_origin):
                    try:
                        route.abort()
                    except Exception:
                        pass
                    return

            if deny_all_non_file:
                if low_url.startswith(("data:", "blob:")):
                    route.continue_()
                    return
                if low_url.startswith("file://") and _is_allowed_file_url(r_url, allowed_file_root):
                    route.continue_()
                    return
                _abort_route(route, r_url)
                return
            if low_url.startswith(("data:", "blob:")):
                route.continue_()
                return
            if not low_url.startswith(("http://", "https://")):
                _abort_route(route, r_url)
                return

            is_local_srv_hit = is_ephemeral_local and allowed_origin is not None and _is_same_origin(r_url, allowed_origin)
            if is_local_srv_hit:
                route.continue_()
                return

            if _has_unsafe_url_syntax(r_url):
                blocked_redirects.append((url, r_url))
                blocked_redirect_sources.add(r_url)
                _abort_route(route, r_url)
                return

            if not allow_external and not (allowed_origin is not None and _is_same_origin(r_url, allowed_origin)):
                _abort_route(route, r_url)
                return
            if block_private_hops:
                cls = _classify_private_or_local(r_url, fail_closed_dns=True)
                if cls == "private":
                    blocked_redirects.append((url, r_url))
                    blocked_redirect_sources.add(r_url)
                    _abort_route(route, r_url)
                    return
                if cls == "dns_error":
                    _abort_route(route, r_url, mark_offline=False)
                    return

            # Fetch manually with max_redirects=0 so every 3xx hop is validated before following.
            try:
                resp = route.fetch(max_redirects=0)
            except Exception:
                _abort_route(route, r_url, mark_offline=False)
                return

            cur_url = r_url
            cur_method = (req.method or "GET").upper()
            cur_headers = {
                k: v for k, v in (req.headers or {}).items()
                if k.lower() not in {"host", "content-length"}
            }
            cur_body: Any = req.post_data_buffer if cur_method not in {"GET", "HEAD"} else None
            hops = 0
            while resp.status in _REDIRECT_STATUSES:
                loc = (resp.headers.get("location") or "").strip()
                if not loc:
                    break
                next_url = urljoin(cur_url, loc)
                hop_block_private = block_private_hops or not _is_private_or_local_url(cur_url, fail_closed_dns=False)
                if not _is_valid_http_redirect(
                    next_url,
                    allow_external=allow_external,
                    allowed_origin=allowed_origin,
                    block_private_dest=hop_block_private,
                ):
                    try:
                        resp.dispose()
                    except Exception:
                        pass
                    blocked_redirects.append((cur_url, next_url))
                    blocked_redirect_sources.add(cur_url)
                    _abort_route(route, next_url)
                    return
                hops += 1
                if hops > _MAX_REDIRECT_HOPS:
                    try:
                        resp.dispose()
                    except Exception:
                        pass
                    blocked_redirects.append((cur_url, next_url))
                    blocked_redirect_sources.add(cur_url)
                    _abort_route(route, next_url, mark_offline=False)
                    return
                status_code = resp.status
                try:
                    resp.dispose()
                except Exception:
                    pass
                if status_code == 303 or (status_code in (301, 302) and cur_method == "POST"):
                    cur_method = "GET"
                    cur_body = None
                    cur_headers = {k: v for k, v in cur_headers.items() if k.lower() != "content-type"}
                if not _is_same_origin(next_url, cur_url):
                    cur_headers = {k: v for k, v in cur_headers.items() if k.lower() not in _CROSS_ORIGIN_STRIP_HEADERS}
                try:
                    resp = ctx.request.fetch(
                        next_url,
                        method=cur_method,
                        headers=cur_headers,
                        data=cur_body,
                        max_redirects=0,
                    )
                except Exception:
                    _abort_route(route, next_url, mark_offline=False)
                    return
                cur_url = next_url

            try:
                route.fulfill(response=resp)
            except Exception:
                pass
            finally:
                try:
                    resp.dispose()
                except Exception:
                    pass

        def _handle_response(resp: Any) -> None:
            r_url = resp.url
            if is_ephemeral_local and not offline and resp.status == 404 and "/api/" in r_url:
                api_404_urls.add(r_url)
                return
            if resp.status >= 400 and r_url not in aborted_external:
                failed_responses.append((int(resp.status), r_url))

        def _handle_console(msg: Any) -> None:
            if msg.type != "error":
                return
            loc = msg.location or {}
            msg_url = str(loc.get("url") or "") if isinstance(loc, dict) else ""
            console_errors.append((msg.text, msg_url))

        if vw <= 480:
            page.add_init_script(_CLS_INIT_JS)

        ctx.on("page", _on_popup)
        ctx.route("**/*", _handle_route)
        ctx.route_web_socket("**/*", _handle_ws_route)
        page.on("response", _handle_response)
        page.on("console", _handle_console)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        dom: dict[str, Any] | None = None
        v03_zero: dict[str, Any] | None = None
        load_failed_snapshot: list[tuple[int, str]] = []
        interactive_meta: dict[str, Any] | None = None
        stress_rtl_meta: dict[str, Any] | None = None
        diff_rtl_meta: dict[str, Any] | None = None
        stability_meta: dict[str, Any] | None = None
        sweep_widths_meta: dict[str, Any] | None = None
        safe_interactions_meta: dict[str, Any] | None = None
        light_canvas_rgb = DEFAULT_CANVAS_LIGHT_RGB
        try:
            nav_url = url
            # Pre-resolve top-level HTTP(S) redirects so Chromium navigates to final_url (fixing base URI, cookies, origin).
            if not deny_all_non_file and not is_ephemeral_local and _is_http_url(url):
                if _has_unsafe_url_syntax(url) or (block_private_hops and _is_private_or_local_url(url, fail_closed_dns=True)):
                    blocked_redirects.append((url, url))
                    top_nav_blocked = True
                else:
                    cur_url = url
                    hops = 0
                    resp = ctx.request.get(cur_url, max_redirects=0)
                    while resp.status in _REDIRECT_STATUSES:
                        loc = (resp.headers.get("location") or "").strip()
                        if not loc:
                            break
                        next_url = urljoin(cur_url, loc)
                        hop_block_private = block_private_hops or not _is_private_or_local_url(cur_url, fail_closed_dns=False)
                        if not _is_valid_http_redirect(
                            next_url,
                            allow_external=allow_external,
                            allowed_origin=allowed_origin,
                            block_private_dest=hop_block_private,
                        ):
                            try:
                                resp.dispose()
                            except Exception:
                                pass
                            blocked_redirects.append((cur_url, next_url))
                            blocked_redirect_sources.add(cur_url)
                            top_nav_blocked = True
                            break
                        hops += 1
                        if hops > _MAX_REDIRECT_HOPS:
                            try:
                                resp.dispose()
                            except Exception:
                                pass
                            blocked_redirects.append((cur_url, next_url))
                            blocked_redirect_sources.add(cur_url)
                            top_nav_blocked = True
                            break
                        try:
                            resp.dispose()
                        except Exception:
                            pass
                        resp = ctx.request.get(next_url, max_redirects=0)
                        cur_url = next_url
                    if not top_nav_blocked:
                        nav_url = cur_url
                        prefetched_top = [nav_url, resp]

            if not top_nav_blocked:
                page.goto(nav_url, wait_until="domcontentloaded", timeout=20000)
                page.evaluate("() => window.scrollTo(0, 0)")
                page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
                want_rendered = vp_idx == 0 or baseline_raw is not None
                dom = page.evaluate(
                    _DOM_AUDIT_JS,
                    {
                        "cloakMinWords": int(cloak_min_words),
                        "demotedTokens": dem_list,
                        "checkMobile": vw <= 480,
                        "checkRtl": True,
                        "checkTable": True,
                        "collectRenderedText": want_rendered,
                    },
                )
                try:
                    v03_zero = page.evaluate(_V03_ZERO_GOLDEN_JS, {"checkRtl": True}) or {}
                except Exception:
                    v03_zero = {}
                light_canvas_rgb = resolve_canvas_default_bg(
                    str((v03_zero or {}).get("canvasColorScheme") or ""),
                    prefer_dark=False,
                )
                load_failed_snapshot = list(failed_responses)
                if isinstance(dom, dict):
                    vp_vis = str(dom.get("renderedVisibleText") or "")
                    vp_col = str(dom.get("renderedCollapsedText") or "")
                    if vp_idx == 0:
                        rendered_visible_text = vp_vis
                        rendered_collapsed_text = vp_col
                    if baseline_raw is not None:
                        computed_dem = detect_demoted_from_rendered(
                            baseline_raw,
                            vp_vis,
                            vp_col,
                            baseline_suffix=baseline_suffix,
                        )
                        if computed_dem:
                            for t in computed_dem:
                                if t not in dem_list:
                                    dem_list.append(t)
                            recheck_hits = page.evaluate(_DEMOTED_RECHECK_JS, computed_dem) or []
                            if recheck_hits:
                                existing = list(dom.get("cloaked") or [])
                                seen_sel = {c.get("selector") for c in existing}
                                for rh in recheck_hits:
                                    if rh.get("selector") not in seen_sel:
                                        existing.append(rh)
                                        seen_sel.add(rh.get("selector"))
                                dom["cloaked"] = existing[:15]
                if capture_html and not rendered_html:
                    rendered_html = page.content()
                if save_shots_dir is not None:
                    shot_file = save_shots_dir / f"{_safe_shot_stem(effective_shot_label)}_{vp_lbl}.png"
                    page.screenshot(path=str(shot_file), full_page=False, animations="disabled", timeout=20000)
                    screenshots[f"{effective_shot_label}@{vp_lbl}"] = str(shot_file)
                elif vw <= 480:
                    # Commit a compositor frame on mobile so load-time layout-shift entries flush for CLS.
                    page.screenshot(full_page=False, animations="disabled", timeout=20000)
                if vw <= 480 and isinstance(dom, dict) and isinstance(dom.get("mobile"), dict):
                    cls_post = float(
                        page.evaluate(
                            """() => {
                              try {
                                if (window.__domguardClsObserver && typeof window.__domguardClsObserver.takeRecords === 'function') {
                                  for (const entry of window.__domguardClsObserver.takeRecords()) {
                                    if (!entry.hadRecentInput && typeof entry.value === 'number' && Number.isFinite(entry.value)) {
                                      window.__domguardCls = (window.__domguardCls || 0) + entry.value;
                                    }
                                  }
                                }
                              } catch (_e) {}
                              return (typeof window.__domguardCls === 'number' && Number.isFinite(window.__domguardCls)) ? window.__domguardCls : 0;
                            }"""
                        )
                        or 0.0
                    )
                    dom["mobile"]["cls"] = round(max(float(dom["mobile"].get("cls") or 0.0), cls_post), 4)
                if diff_rtl and isinstance(dom, dict):
                    dr_findings, diff_rtl_meta = run_diff_rtl_probe(
                        page,
                        target_label=target_label,
                        vp_lbl=vp_lbl,
                    )
                    findings.extend(dr_findings)
                if stress_rtl and isinstance(dom, dict):
                    sr_findings, stress_rtl_meta = _run_stress_rtl_probe(
                        page,
                        target_label=target_label,
                        vp_lbl=vp_lbl,
                        vw=vw,
                        offline=offline,
                        aborted_external=aborted_external,
                        baseline_dom=dom,
                        cloak_min_words=cloak_min_words,
                        demoted_tokens=dem_list,
                    )
                    findings.extend(sr_findings)
                if check_agent_stability and isinstance(dom, dict):
                    stab_findings, stability_meta = run_agent_stability_probe(
                        page,
                        target_label=target_label,
                        vp_lbl=vp_lbl,
                        settle_ms=settle_ms,
                    )
                    findings.extend(stab_findings)
                if sweep_widths and vp_idx == 0 and isinstance(dom, dict):
                    sw_findings, sweep_widths_meta = run_sweep_widths_probe(
                        page,
                        target_label=target_label,
                        base_vw=vw,
                        base_vh=vh,
                    )
                    findings.extend(sw_findings)
                if check_interactions and isinstance(dom, dict):
                    safe_int_findings, safe_interactions_meta = run_safe_interactions_probe(
                        page,
                        target_label=target_label,
                        vp_lbl=vp_lbl,
                        vw=vw,
                        offline=offline,
                        aborted_external=aborted_external,
                        baseline_dom=dom,
                        interaction_wall=interaction_wall,
                        max_steps=min(12, max(1, int(interactive_max_steps))),
                        cloak_min_words=cloak_min_words,
                        demoted_tokens=dem_list,
                        emit_dom_core_fn=_emit_dom_core_findings,
                        check_contrast_fn=_check_contrast_pairs,
                        check_low_alpha_fn=_check_low_alpha_candidates,
                        default_canvas_rgb=light_canvas_rgb,
                    )
                    findings.extend(safe_int_findings)
                if interactive and isinstance(dom, dict):
                    int_findings, interactive_meta = _run_interactive_probe(
                        page,
                        target_label=target_label,
                        vp_lbl=vp_lbl,
                        vw=vw,
                        offline=offline,
                        aborted_external=aborted_external,
                        baseline_dom=dom,
                        failed_responses=failed_responses,
                        max_steps=interactive_max_steps,
                        cloak_min_words=cloak_min_words,
                        demoted_tokens=dem_list,
                    )
                    findings.extend(int_findings)
        finally:
            if prefetched_top is not None:
                try:
                    prefetched_top[1].dispose()
                except Exception:
                    pass
                prefetched_top = None
            ctx.close()

        for err, msg_url in console_errors[:10]:
            if msg_url and (msg_url in aborted_external or msg_url in blocked_redirect_sources):
                if "404" not in err:
                    continue
            if top_nav_blocked and "ERR_FAILED" in err:
                continue
            if is_ephemeral_local and not offline and msg_url and msg_url in api_404_urls and "404" in err and "status of 404" in err:
                continue
            findings.append(
                Finding(
                    rule="CONSOLE_ERROR",
                    severity="error",
                    target=target_label,
                    viewport=vp_lbl,
                    message=f"Browser console error: {err[:180]}",
                )
            )

        for pe in page_errors[:5]:
            findings.append(
                Finding(
                    rule="PAGE_RUNTIME_ERROR",
                    severity="error",
                    target=target_label,
                    viewport=vp_lbl,
                    message=f"Uncaught page runtime exception: {pe[:180]}",
                )
            )

        if top_nav_blocked:
            break

        if dom is not None:
            vp_entry: dict[str, Any] = {
                "vw": dom.get("vw"),
                "scroll_w": dom.get("scrollW"),
                "h_overflow_doc": bool(dom.get("hOverflowDoc")),
                "broken_images": len(dom.get("brokenImages") or []),
                "overlaps": len(dom.get("overlaps") or []),
                "cloaked": len(dom.get("cloaked") or []),
            }
            if stress_rtl_meta is not None:
                vp_entry["stress_rtl"] = stress_rtl_meta
            if diff_rtl_meta is not None:
                vp_entry["diff_rtl"] = diff_rtl_meta
            if stability_meta is not None:
                vp_entry["agent_stability"] = stability_meta
            if sweep_widths_meta is not None:
                vp_entry["sweep_widths"] = sweep_widths_meta
            if safe_interactions_meta is not None:
                vp_entry["check_interactions"] = safe_interactions_meta
            if interactive_meta is not None:
                vp_entry["interactive"] = interactive_meta
            vp_metrics[vp_lbl] = vp_entry

            dom_findings = _emit_dom_core_findings(
                dom,
                target_label=target_label,
                vp_lbl=vp_lbl,
                vw=vw,
                offline=offline,
                aborted_external=aborted_external,
                include_non_core=True,
            )
            findings.extend(dom_findings)
            v03_findings = emit_v03_zero_golden_findings(
                v03_zero,
                target_label=target_label,
                vp_lbl=vp_lbl,
            )
            findings.extend(v03_findings)
            findings.extend(
                emit_load_asset_errors(
                    load_failed_snapshot,
                    target_label=target_label,
                    vp_lbl=vp_lbl,
                )
            )
            findings.extend(
                _emit_rendered_debug_leaks(
                    dom.get("renderedDebugLeaks") or [],
                    dom_findings,
                    target_label=target_label,
                    vp_lbl=vp_lbl,
                )
            )
            alpha_findings = _check_low_alpha_candidates(dom.get("lowAlphaCandidates") or [], target_label, vp_lbl)
            contrast_findings = _check_contrast_pairs(
                dom.get("contrastPairs") or [],
                target_label,
                vp_lbl,
                default_bg=light_canvas_rgb,
            )
            findings.extend(alpha_findings)
            findings.extend(contrast_findings)

            if check_dark:
                light_sigs = {
                    (f.rule, f.selector)
                    for f in (dom_findings + v03_findings + alpha_findings + contrast_findings)
                }
                dark_lbl = f"{vp_lbl}@dark"
                dark_ctx = browser.new_context(
                    viewport={"width": vw, "height": vh},
                    device_scale_factor=1,
                    service_workers="block",
                    color_scheme="dark",
                )
                dark_page = dark_ctx.new_page()
                try:
                    dark_page.emulate_media(color_scheme="dark")

                    def _dark_route(route: Any) -> None:
                        req = route.request
                        r_url = req.url
                        low_url = r_url.lower()
                        if deny_all_non_file:
                            if low_url.startswith(("data:", "blob:")):
                                route.continue_()
                                return
                            if low_url.startswith("file://") and _is_allowed_file_url(r_url, allowed_file_root):
                                route.continue_()
                                return
                            route.abort()
                            return
                        if low_url.startswith(("data:", "blob:")):
                            route.continue_()
                            return
                        if not low_url.startswith(("http://", "https://")):
                            route.abort()
                            return
                        if is_ephemeral_local and allowed_origin is not None and _is_same_origin(r_url, allowed_origin):
                            route.continue_()
                            return
                        if _has_unsafe_url_syntax(r_url):
                            route.abort()
                            return
                        if not allow_external and not (allowed_origin is not None and _is_same_origin(r_url, allowed_origin)):
                            route.abort()
                            return
                        if block_private_hops and _is_private_or_local_url(r_url, fail_closed_dns=True):
                            route.abort()
                            return
                        try:
                            resp = route.fetch(max_redirects=0)
                            cur_url = r_url
                            cur_method = (req.method or "GET").upper()
                            cur_headers = {
                                k: v for k, v in (req.headers or {}).items()
                                if k.lower() not in {"host", "content-length"}
                            }
                            cur_body: Any = req.post_data_buffer if cur_method not in {"GET", "HEAD"} else None
                            hops = 0
                            while resp.status in _REDIRECT_STATUSES:
                                loc = (resp.headers.get("location") or "").strip()
                                if not loc:
                                    break
                                next_url = urljoin(cur_url, loc)
                                hop_block = block_private_hops or not _is_private_or_local_url(cur_url, fail_closed_dns=False)
                                if not _is_valid_http_redirect(
                                    next_url,
                                    allow_external=allow_external,
                                    allowed_origin=allowed_origin,
                                    block_private_dest=hop_block,
                                ):
                                    resp.dispose()
                                    route.abort()
                                    return
                                hops += 1
                                if hops > _MAX_REDIRECT_HOPS:
                                    resp.dispose()
                                    route.abort()
                                    return
                                status_code = resp.status
                                resp.dispose()
                                if status_code == 303 or (status_code in (301, 302) and cur_method == "POST"):
                                    cur_method = "GET"
                                    cur_body = None
                                    cur_headers = {k: v for k, v in cur_headers.items() if k.lower() != "content-type"}
                                if not _is_same_origin(next_url, cur_url):
                                    cur_headers = {k: v for k, v in cur_headers.items() if k.lower() not in _CROSS_ORIGIN_STRIP_HEADERS}
                                resp = dark_ctx.request.fetch(
                                    next_url,
                                    method=cur_method,
                                    headers=cur_headers,
                                    data=cur_body,
                                    max_redirects=0,
                                )
                                cur_url = next_url
                            route.fulfill(response=resp)
                            resp.dispose()
                        except Exception:
                            try:
                                route.abort()
                            except Exception:
                                pass

                    dark_ctx.route("**/*", _dark_route)
                    dark_page.goto(nav_url, wait_until="domcontentloaded", timeout=20000)
                    dark_page.evaluate("() => window.scrollTo(0, 0)")
                    dark_page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
                    dark_dom = dark_page.evaluate(
                        _DOM_AUDIT_JS,
                        {
                            "cloakMinWords": int(cloak_min_words),
                            "demotedTokens": dem_list,
                            "checkMobile": vw <= 480,
                            "checkRtl": True,
                            "checkTable": True,
                            "collectRenderedText": False,
                        },
                    )
                    dark_v03 = dark_page.evaluate(_V03_ZERO_GOLDEN_JS, {"checkRtl": True}) or {}
                    dark_canvas_rgb = resolve_canvas_default_bg(
                        str(dark_v03.get("canvasColorScheme") or ""),
                        prefer_dark=True,
                    )
                    if save_shots_dir is not None:
                        dark_shot = save_shots_dir / f"{_safe_shot_stem(effective_shot_label)}_{vp_lbl}_dark.png"
                        dark_page.screenshot(path=str(dark_shot), full_page=False, animations="disabled", timeout=20000)
                        screenshots[f"{effective_shot_label}@{dark_lbl}"] = str(dark_shot)
                    if isinstance(dark_dom, dict):
                        d_all: list[Finding] = []
                        d_all.extend(
                            _emit_dom_core_findings(
                                dark_dom,
                                target_label=target_label,
                                vp_lbl=dark_lbl,
                                vw=vw,
                                offline=offline,
                                aborted_external=aborted_external,
                                include_non_core=True,
                            )
                        )
                        d_all.extend(
                            emit_v03_zero_golden_findings(
                                dark_v03,
                                target_label=target_label,
                                vp_lbl=dark_lbl,
                            )
                        )
                        d_all.extend(
                            _check_low_alpha_candidates(
                                dark_dom.get("lowAlphaCandidates") or [],
                                target_label,
                                dark_lbl,
                            )
                        )
                        d_all.extend(
                            _check_contrast_pairs(
                                dark_dom.get("contrastPairs") or [],
                                target_label,
                                dark_lbl,
                                default_bg=dark_canvas_rgb,
                            )
                        )
                        new_dark = [df for df in d_all if (df.rule, df.selector) not in light_sigs]
                        findings.extend(new_dark)
                        vp_metrics[dark_lbl] = {
                            "vw": dark_dom.get("vw"),
                            "scroll_w": dark_dom.get("scrollW"),
                            "h_overflow_doc": bool(dark_dom.get("hOverflowDoc")),
                            "new_findings": len(new_dark),
                        }
                finally:
                    dark_ctx.close()

    seen_redir: set[tuple[str, str]] = set()
    for src, dst in blocked_redirects:
        if (src, dst) in seen_redir:
            continue
        seen_redir.add((src, dst))
        findings.append(
            Finding(
                rule="BLOCKED_REDIRECT",
                severity="error",
                target=target_label,
                snippet=dst[:120],
                message=f"Blocked disallowed redirect hop from {src[:100]} to {dst[:120]}.",
            )
        )

    for leak in sorted(offline_leaks):
        if any(dst[:140] == leak for _s, dst in blocked_redirects):
            continue
        findings.append(
            Finding(
                rule="OFFLINE_ASSET_LEAK",
                severity="error",
                target=target_label,
                snippet=leak,
                message=f"Offline HTML artifact attempted external network request: {leak}",
            )
        )

    return findings, screenshots, vp_metrics, rendered_html, rendered_visible_text, rendered_collapsed_text


def _is_http_url(target: str) -> bool:
    u = urlsplit(target)
    return u.scheme.lower() in {"http", "https"} and bool(u.netloc)


def _baseline_findings_and_demotions(
    html_text: str,
    *,
    target_label: str,
    baseline_path: str | Path,
    required_literals: list[str] | tuple[str, ...],
) -> tuple[list[Finding], list[str]]:
    bp = Path(baseline_path)
    if not bp.is_file():
        raise FileNotFoundError(f"Baseline file not found: {bp}")
    base_raw = bp.read_text(encoding="utf-8", errors="replace")
    findings = diff_facts(
        base_raw,
        html_text,
        baseline_suffix=bp.suffix,
        candidate_suffix=".html",
        target=target_label,
        required_literals=required_literals,
    )
    demoted = detect_baseline_demoted_html_tokens(base_raw, html_text, baseline_suffix=bp.suffix)
    return findings, demoted


def check_page(
    target: str | Path,
    *,
    viewports: list[Viewport] | tuple[Viewport, ...] | None = None,
    offline: bool = False,
    allow_external: bool | None = None,
    cloak_min_words: int = 40,
    save_shots_dir: str | Path | None = None,
    baseline: str | Path | None = None,
    required_literals: list[str] | tuple[str, ...] = (),
    interactive: bool = False,
    interactive_max_steps: int = 8,
    stress_rtl: bool = False,
    diff_rtl: bool = False,
    check_agent_stability: bool = False,
    settle_ms: int = 1500,
    check_interactions: bool = False,
    check_dark: bool = False,
    check_mobile: bool = False,
    sweep_widths: bool = False,
) -> CheckReport:
    """Audit a single local HTML file or an explicit http(s) URL across viewports."""
    vps = list(viewports) if viewports else list(DEFAULT_VIEWPORTS)
    if check_mobile and (390, 844) not in vps:
        vps.append((390, 844))
    vp_labels = [f"{w}x{h}" for w, h in vps]
    shots_dir = Path(save_shots_dir).resolve() if save_shots_dir else None
    report = CheckReport(targets=[], viewports=vp_labels)

    baseline_raw: str | None = None
    baseline_suffix = ".html"
    if baseline:
        bp = Path(baseline)
        if not bp.is_file():
            raise FileNotFoundError(f"Baseline file not found: {bp}")
        baseline_raw = bp.read_text(encoding="utf-8", errors="replace")
        baseline_suffix = bp.suffix

    target_str = str(target)
    if _is_http_url(target_str):
        u = urlsplit(target_str)
        origin = f"{u.scheme.lower()}://{u.netloc}"
        eff_allow_ext = True if allow_external is None else bool(allow_external)
        if offline:
            eff_allow_ext = False
        report.targets.append(target_str)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=["--force-device-scale-factor=1", "--disable-gpu-sandbox"])
            try:
                pw_findings, shots, vp_metrics, rendered_html, vis_txt, _col_txt = _audit_url_with_playwright(
                    browser,
                    target_str,
                    target_label=target_str,
                    shot_label=target_str,
                    viewports=vps,
                    offline=offline,
                    allow_external=eff_allow_ext,
                    cloak_min_words=cloak_min_words,
                    save_shots_dir=shots_dir,
                    deny_all_non_file=False,
                    allowed_file_root=None,
                    allowed_origin=origin,
                    capture_html=True,
                    baseline_raw=baseline_raw,
                    baseline_suffix=baseline_suffix,
                    interactive=interactive,
                    interactive_max_steps=interactive_max_steps,
                    stress_rtl=stress_rtl,
                    diff_rtl=diff_rtl,
                    check_agent_stability=check_agent_stability,
                    settle_ms=settle_ms,
                    check_interactions=check_interactions,
                    check_dark=check_dark,
                    sweep_widths=sweep_widths,
                    is_ephemeral_local=False,
                )
            finally:
                browser.close()
        if vis_txt:
            if baseline_raw is not None:
                report.findings.extend(
                    diff_rendered_facts(
                        baseline_raw,
                        vis_txt,
                        baseline_suffix=baseline_suffix,
                        target=target_str,
                        required_literals=required_literals,
                    )
                )
            elif required_literals:
                report.findings.extend(
                    diff_rendered_facts(
                        "",
                        vis_txt,
                        baseline_suffix=".html",
                        target=target_str,
                        required_literals=required_literals,
                    )
                )
        elif rendered_html:
            st_leaks = check_debug_token_leaks(rendered_html, target=target_str)
            report.findings.extend(_dedup_static_debug_leaks(st_leaks, pw_findings))
            if baseline_raw is not None:
                report.findings.extend(
                    diff_facts(
                        baseline_raw,
                        rendered_html,
                        baseline_suffix=baseline_suffix,
                        candidate_suffix=".html",
                        target=target_str,
                        required_literals=required_literals,
                    )
                )
            elif required_literals:
                report.findings.extend(
                    diff_facts(
                        "",
                        rendered_html,
                        baseline_suffix=".html",
                        candidate_suffix=".html",
                        target=target_str,
                        required_literals=required_literals,
                    )
                )
        report.findings.extend(pw_findings)
        report.screenshots.update(shots)
        report.metrics[target_str] = {"transport": "http_live", "viewports": vp_metrics}
        return report

    html_path = Path(target_str).resolve()
    if not html_path.is_file():
        raise FileNotFoundError(f"HTML file not found: {html_path}")
    html_text = html_path.read_text(encoding="utf-8", errors="replace")
    shot_label = html_path.name
    finding_label = _display_target_label(html_path, target)
    report.targets.append(str(html_path))
    # Let Chromium compute rendered demoted tokens directly (never feed static CSS regexes into browser runs).
    demoted_tokens: list[str] = []

    eff_allow_ext = False if allow_external is None else bool(allow_external)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--force-device-scale-factor=1", "--disable-gpu-sandbox"])
        try:
            if offline:
                pw_findings, shots, vp_metrics, _, vis_txt, _ = _audit_url_with_playwright(
                    browser,
                    html_path.as_uri(),
                    target_label=finding_label,
                    shot_label=shot_label,
                    viewports=vps,
                    offline=True,
                    allow_external=False,
                    cloak_min_words=cloak_min_words,
                    save_shots_dir=shots_dir,
                    deny_all_non_file=True,
                    allowed_file_root=html_path.parent,
                    allowed_origin=None,
                    demoted_tokens=demoted_tokens,
                    baseline_raw=baseline_raw,
                    baseline_suffix=baseline_suffix,
                    interactive=interactive,
                    interactive_max_steps=interactive_max_steps,
                    stress_rtl=stress_rtl,
                    diff_rtl=diff_rtl,
                    check_agent_stability=check_agent_stability,
                    settle_ms=settle_ms,
                    check_interactions=check_interactions,
                    check_dark=check_dark,
                    sweep_widths=sweep_widths,
                    is_ephemeral_local=False,
                )
                transport = "file_offline"
            else:
                with _ephemeral_http_server(html_path.parent) as base_url:
                    pw_findings, shots, vp_metrics, _, vis_txt, _ = _audit_url_with_playwright(
                        browser,
                        f"{base_url}/{quote(html_path.name, safe='')}",
                        target_label=finding_label,
                        shot_label=shot_label,
                        viewports=vps,
                        offline=False,
                        allow_external=eff_allow_ext,
                        cloak_min_words=cloak_min_words,
                        save_shots_dir=shots_dir,
                        deny_all_non_file=False,
                        allowed_file_root=None,
                        allowed_origin=base_url,
                        demoted_tokens=demoted_tokens,
                        baseline_raw=baseline_raw,
                        baseline_suffix=baseline_suffix,
                        interactive=interactive,
                        interactive_max_steps=interactive_max_steps,
                        stress_rtl=stress_rtl,
                        diff_rtl=diff_rtl,
                        check_agent_stability=check_agent_stability,
                        settle_ms=settle_ms,
                        check_interactions=check_interactions,
                        check_dark=check_dark,
                        sweep_widths=sweep_widths,
                        is_ephemeral_local=True,
                    )
                transport = "http_local"
        finally:
            browser.close()

    if baseline_raw is not None:
        if vis_txt:
            report.findings.extend(
                diff_rendered_facts(
                    baseline_raw,
                    vis_txt,
                    baseline_suffix=baseline_suffix,
                    target=finding_label,
                    required_literals=required_literals,
                )
            )
        else:
            report.findings.extend(
                diff_facts(
                    baseline_raw,
                    html_text,
                    baseline_suffix=baseline_suffix,
                    candidate_suffix=".html",
                    target=finding_label,
                    required_literals=required_literals,
                )
            )
    elif required_literals:
        if vis_txt:
            report.findings.extend(
                diff_rendered_facts(
                    "",
                    vis_txt,
                    baseline_suffix=".html",
                    target=finding_label,
                    required_literals=required_literals,
                )
            )
        else:
            report.findings.extend(
                diff_facts(
                    "",
                    html_text,
                    baseline_suffix=".html",
                    candidate_suffix=".html",
                    target=finding_label,
                    required_literals=required_literals,
                )
            )
    if not vis_txt:
        st_leaks = check_debug_token_leaks(html_text, target=finding_label)
        report.findings.extend(_dedup_static_debug_leaks(st_leaks, pw_findings))
    report.findings.extend(pw_findings)
    report.screenshots.update(shots)
    report.metrics[shot_label] = {"transport": transport, "viewports": vp_metrics}
    return report


def check_site(
    root: str | Path,
    *,
    entry_paths: list[str] | tuple[str, ...] | None = None,
    viewports: list[Viewport] | tuple[Viewport, ...] | None = None,
    offline: bool = False,
    allow_external: bool = False,
    cloak_min_words: int = 40,
    save_shots_dir: str | Path | None = None,
    baseline: str | Path | None = None,
    required_literals: list[str] | tuple[str, ...] = (),
    interactive: bool = False,
    interactive_max_steps: int = 8,
    stress_rtl: bool = False,
    diff_rtl: bool = False,
    check_agent_stability: bool = False,
    settle_ms: int = 1500,
    check_interactions: bool = False,
    check_dark: bool = False,
    check_mobile: bool = False,
    sweep_widths: bool = False,
) -> CheckReport:
    """Audit one or more HTML entry points in a local site directory over hardened loopback HTTP."""
    site_root = Path(root).resolve()
    if not site_root.is_dir():
        raise NotADirectoryError(f"Site directory not found: {site_root}")
    entries = list(entry_paths) if entry_paths else ["index.html"]
    vps = list(viewports) if viewports else list(DEFAULT_VIEWPORTS)
    if check_mobile and (390, 844) not in vps:
        vps.append((390, 844))
    vp_labels = [f"{w}x{h}" for w, h in vps]
    shots_dir = Path(save_shots_dir).resolve() if save_shots_dir else None
    eff_allow_ext = False if offline else bool(allow_external)
    transport = "http_local_offline" if offline else "http_local"
    report = CheckReport(targets=[], viewports=vp_labels)

    baseline_raw: str | None = None
    baseline_suffix = ".html"
    if baseline:
        bp = Path(baseline)
        if not bp.is_file():
            raise FileNotFoundError(f"Baseline file not found: {bp}")
        baseline_raw = bp.read_text(encoding="utf-8", errors="replace")
        baseline_suffix = bp.suffix

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--force-device-scale-factor=1", "--disable-gpu-sandbox"])
        try:
            with _ephemeral_http_server(site_root) as base_url:
                for raw_entry in entries:
                    html_path = _resolve_contained_site_entry(site_root, raw_entry)
                    if html_path is None:
                        raise ValueError(f"Entry path escapes site root: {raw_entry}")
                    if not html_path.is_file():
                        raise FileNotFoundError(f"Site entry HTML not found: {html_path}")
                    rel = html_path.relative_to(site_root).as_posix()
                    finding_label = _display_target_label(html_path, Path(root) / rel)
                    report.targets.append(str(html_path))
                    html_text = html_path.read_text(encoding="utf-8", errors="replace")
                    demoted_tokens: list[str] = []
                    pw_findings, shots, vp_metrics, _, vis_txt, _ = _audit_url_with_playwright(
                        browser,
                        f"{base_url}/{quote(rel, safe='/')}",
                        target_label=finding_label,
                        shot_label=rel,
                        viewports=vps,
                        offline=bool(offline),
                        allow_external=eff_allow_ext,
                        cloak_min_words=cloak_min_words,
                        save_shots_dir=shots_dir,
                        deny_all_non_file=False,
                        allowed_file_root=None,
                        allowed_origin=base_url,
                        demoted_tokens=demoted_tokens,
                        baseline_raw=baseline_raw,
                        baseline_suffix=baseline_suffix,
                        interactive=interactive,
                        interactive_max_steps=interactive_max_steps,
                        stress_rtl=stress_rtl,
                        diff_rtl=diff_rtl,
                        check_agent_stability=check_agent_stability,
                        settle_ms=settle_ms,
                        check_interactions=check_interactions,
                        check_dark=check_dark,
                        sweep_widths=sweep_widths,
                        is_ephemeral_local=True,
                    )
                    if baseline_raw is not None:
                        if vis_txt:
                            report.findings.extend(
                                diff_rendered_facts(
                                    baseline_raw,
                                    vis_txt,
                                    baseline_suffix=baseline_suffix,
                                    target=finding_label,
                                    required_literals=required_literals,
                                )
                            )
                        else:
                            report.findings.extend(
                                diff_facts(
                                    baseline_raw,
                                    html_text,
                                    baseline_suffix=baseline_suffix,
                                    candidate_suffix=".html",
                                    target=finding_label,
                                    required_literals=required_literals,
                                )
                            )
                    elif required_literals:
                        if vis_txt:
                            report.findings.extend(
                                diff_rendered_facts(
                                    "",
                                    vis_txt,
                                    baseline_suffix=".html",
                                    target=finding_label,
                                    required_literals=required_literals,
                                )
                            )
                        else:
                            report.findings.extend(
                                diff_facts(
                                    "",
                                    html_text,
                                    baseline_suffix=".html",
                                    candidate_suffix=".html",
                                    target=finding_label,
                                    required_literals=required_literals,
                                )
                            )
                    if not vis_txt:
                        st_leaks = check_debug_token_leaks(html_text, target=finding_label)
                        report.findings.extend(_dedup_static_debug_leaks(st_leaks, pw_findings))
                    report.findings.extend(pw_findings)
                    report.screenshots.update(shots)
                    report.metrics[rel] = {"transport": transport, "viewports": vp_metrics}
        finally:
            browser.close()

    return report
