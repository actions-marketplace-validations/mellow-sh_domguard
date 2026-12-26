"""Headless Chromium rendered-DOM layout physics, anti-cloaking, and composited WCAG checks."""

from __future__ import annotations

from contextlib import contextmanager
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import threading
from typing import Any, Iterator
from urllib.parse import quote, urlsplit
from urllib.request import url2pathname

from coloraide import Color
from playwright.sync_api import sync_playwright

from domguard.facts import diff_facts
from domguard.static_checks import check_debug_token_leaks
from domguard.types import CheckReport, DEFAULT_VIEWPORTS, Finding, Viewport

_DOM_AUDIT_JS = r"""
async (cloakMinWords) => {
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const scrollW = document.documentElement.scrollWidth;

  // Bounded wait for visible images so naturalWidth reflects actual load status.
  const imgs = Array.from(document.querySelectorAll('img'));
  await Promise.all(imgs.map((img) => {
    if (img.complete) return Promise.resolve();
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, 2000);
      const done = () => { clearTimeout(timer); resolve(); };
      img.addEventListener('load', done, { once: true });
      img.addEventListener('error', done, { once: true });
    });
  }));

  const cssSelector = (el) => {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return `#${el.id}`;
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && parts.length < 4) {
      const tag = cur.tagName.toLowerCase();
      if (tag === 'html' || tag === 'body') {
        parts.unshift(tag);
        break;
      }
      if (cur.id) {
        parts.unshift(`#${cur.id}`);
        break;
      }
      let seg = tag;
      const clsList = (cur.className && typeof cur.className === 'string')
        ? cur.className.trim().split(/\s+/).filter(Boolean).slice(0, 2)
        : [];
      if (clsList.length > 0) {
        seg += '.' + clsList.join('.');
      }
      const parent = cur.parentElement;
      if (parent) {
        const sameTag = Array.from(parent.children).filter((c) => c.tagName === cur.tagName);
        if (sameTag.length > 1) {
          seg += `:nth-of-type(${sameTag.indexOf(cur) + 1})`;
        }
      }
      parts.unshift(seg);
      cur = parent;
    }
    return parts.join(' > ');
  };

  const isSrOnly = (el) => {
    const cls = (el.className && typeof el.className === 'string') ? el.className : '';
    if (/\bsr-only\b|\bvisually-hidden\b/.test(cls)) return true;
    const cs = getComputedStyle(el);
    return (
      cs.clip === 'rect(0px, 0px, 0px, 0px)' ||
      (parseFloat(cs.width) <= 1 && parseFloat(cs.height) <= 1 && cs.overflow === 'hidden')
    );
  };

  const isEffectivelyVisible = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden') return false;
      cur = cur.parentElement;
    }
    return true;
  };

  const isHiddenAncestor = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.hasAttribute('hidden') || cur.hasAttribute('inert') || cur.getAttribute('aria-hidden') === 'true') {
        return true;
      }
      cur = cur.parentElement;
    }
    return false;
  };

  const isExemptHiddenContainer = (el) => {
    const tag = el.tagName.toLowerCase();
    if (['details', 'dialog', 'template', 'script', 'style', 'svg', 'noscript', 'head'].includes(tag)) return true;
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (['tabpanel', 'dialog', 'menu', 'listbox'].includes(role)) return true;
    const cls = (el.className && typeof el.className === 'string') ? el.className : '';
    if (/\btab[-_]?panel\b|\baccordion[-_]?panel\b|\bmodal\b|\bdrawer\b|\bpopover\b/i.test(cls)) return true;
    if (el.hasAttribute('data-tab') || el.hasAttribute('data-panel')) return true;
    return false;
  };

  const hasDirectText = (el) => {
    for (const n of el.childNodes) {
      if (n.nodeType === 3 && n.textContent.trim().length > 0) return true;
    }
    return false;
  };

  const collectBgLayers = (el) => {
    const layers = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const raw = getComputedStyle(cur).backgroundColor;
      if (raw && raw !== 'transparent') {
        layers.push(raw);
        // Safe early exit strictly for 3-channel opaque rgb(r, g, b) syntax.
        if (/^rgb\(\s*[\d.]+\s*,\s*[\d.]+\s*,\s*[\d.]+\s*\)$/i.test(raw.trim())) {
          break;
        }
      }
      cur = cur.parentElement;
    }
    return layers;
  };

  const effectiveOpacity = (el) => {
    let op = 1.0;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const v = parseFloat(getComputedStyle(cur).opacity);
      if (!Number.isNaN(v)) op *= v;
      cur = cur.parentElement;
    }
    return op;
  };

  const isScrollableXAncestor = (el) => {
    let cur = el.parentElement;
    while (cur && cur.nodeType === 1) {
      const cs = getComputedStyle(cur);
      if (cs.overflowX === 'auto' || cs.overflowX === 'scroll') return true;
      cur = cur.parentElement;
    }
    return false;
  };

  const all = Array.from(document.querySelectorAll('*'));
  const cloaked = [];
  const clipped = [];
  const hOverflows = [];
  const unlabelledClickables = [];
  const brokenImages = [];
  const contrastPairs = [];

  for (const el of all) {
    const tag = el.tagName.toLowerCase();
    if (['script', 'style', 'meta', 'link', 'head', 'title', 'noscript', 'template', 'svg'].includes(tag)) continue;

    if (!isEffectivelyVisible(el) || isHiddenAncestor(el)) {
      if (!isSrOnly(el) && !isExemptHiddenContainer(el) && ['div', 'section', 'article', 'main', 'p', 'table', 'aside', 'footer'].includes(tag)) {
        const parent = el.parentElement;
        const parentAlreadyHidden = parent && (!isEffectivelyVisible(parent) || isHiddenAncestor(parent)) && parent.tagName.toLowerCase() !== 'body';
        const insideExempt = !!el.closest('details, dialog, [role="tabpanel"], [class*="tabpanel"], [class*="tab-panel"], [class*="accordion"], [class*="modal"], [class*="drawer"], [class*="popover"], [data-tab], [data-panel]');
        if (!parentAlreadyHidden && !insideExempt) {
          const hText = (el.textContent || '').replace(/\s+/g, ' ').trim();
          const hWords = hText ? hText.split(' ').length : 0;
          if (hWords >= cloakMinWords) {
            cloaked.push({
              tag,
              kind: 'display_hidden',
              words: hWords,
              selector: cssSelector(el),
              text: hText.slice(0, 60),
            });
          }
        }
      }
      continue;
    }

    const cs = getComputedStyle(el);
    // Anti-cloaking must run BEFORE the zero-size box skip: sub-1px / 0px font-size can collapse rect.height to 0 on Linux Chromium.
    if (hasDirectText(el) && !isSrOnly(el)) {
      const op = effectiveOpacity(el);
      const fs = parseFloat(cs.fontSize);
      if (op < 0.05 || fs < 1.0) {
        cloaked.push({
          tag,
          kind: op < 0.05 ? 'opacity' : 'font_size',
          opacity: Math.round(op * 1000) / 1000,
          fontSize: fs,
          selector: cssSelector(el),
          text: (el.innerText || el.textContent || '').trim().slice(0, 60),
        });
      }
    }

    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) {
      if (tag === 'img' && !isSrOnly(el)) {
        const src = el.currentSrc || el.getAttribute('src') || '';
        if (src && el.complete && el.naturalWidth === 0) {
          brokenImages.push({ src, selector: cssSelector(el), alt: el.getAttribute('alt') || '' });
        }
      }
      continue;
    }

    if (tag === 'img' && !isSrOnly(el)) {
      const src = el.currentSrc || el.getAttribute('src') || '';
      if (src && el.complete && el.naturalWidth === 0) {
        brokenImages.push({ src, selector: cssSelector(el), alt: el.getAttribute('alt') || '' });
      }
    }

    // Horizontal document bounds check (ignores fixed, sr-only, skip-links, and scrollable wrappers).
    if (rect.width > 2 && tag !== 'html' && tag !== 'body' && cs.position !== 'fixed' && !isSrOnly(el)) {
      const cls = (el.className && typeof el.className === 'string') ? el.className : '';
      const isOffscreenSkipLink = tag === 'a' && /\bskip[-_]?link\b/i.test(cls) && rect.right < 0;
      if (!isOffscreenSkipLink && (rect.right > vw + 2 || rect.left < -2)) {
        if (!isScrollableXAncestor(el) && !el.closest('pre, .table-wrap, table')) {
          hOverflows.push({
            tag,
            left: Math.round(rect.left),
            right: Math.round(rect.right),
            vw,
            selector: cssSelector(el),
            text: (el.innerText || '').trim().slice(0, 40),
          });
        }
      }
    }

    // Unintended overflow:hidden text clipping (excludes intentional text-overflow: ellipsis and sr-only).
    if (hasDirectText(el) && !isSrOnly(el) && (cs.overflowY === 'hidden' || cs.overflow === 'hidden')) {
      if (cs.textOverflow !== 'ellipsis' && el.scrollHeight > el.clientHeight + 3 && el.clientHeight >= 10) {
        clipped.push({
          tag,
          scrollH: Math.round(el.scrollHeight),
          clientH: Math.round(el.clientHeight),
          selector: cssSelector(el),
          text: (el.innerText || '').trim().slice(0, 40),
        });
      }
    }

    // Clickable div/span missing semantic role or accessible name.
    if ((tag === 'div' || tag === 'span') && (el.getAttribute('onclick') !== null || cs.cursor === 'pointer')) {
      const hasRole = el.hasAttribute('role') || el.closest('a, button, label, [role="button"], [role="tab"], [role="link"]');
      const hasName = (el.innerText || '').trim().length > 0 || el.hasAttribute('aria-label');
      if (!hasRole || !hasName) {
        unlabelledClickables.push({
          tag,
          selector: cssSelector(el),
          text: (el.innerText || '').trim().slice(0, 40),
        });
      }
    }

    // Raw CSS color strings for Python/coloraide modern color-space compositing.
    if (hasDirectText(el) && !isSrOnly(el) && contrastPairs.length < 150) {
      const txt = (el.innerText || '').trim();
      if (txt.length >= 2) {
        contrastPairs.push({
          fgRaw: cs.color,
          bgLayers: collectBgLayers(el),
          bgClip: (cs.webkitBackgroundClip || cs.backgroundClip || '').toLowerCase(),
          fontSize: parseFloat(cs.fontSize) || 16,
          fontWeight: parseInt(cs.fontWeight, 10) || 400,
          tag,
          selector: cssSelector(el),
          text: txt.slice(0, 40),
        });
      }
    }
  }

  // In-flow text-bearing sibling overlap (excludes fixed/sticky/absolute).
  const overlaps = [];
  const containers = Array.from(document.querySelectorAll('main, section, article, div, header, footer, nav, ul, ol'));
  for (const parent of containers) {
    if (!isEffectivelyVisible(parent)) continue;
    const flowKids = [];
    for (const k of parent.children) {
      if (!isEffectivelyVisible(k) || isSrOnly(k) || isHiddenAncestor(k)) continue;
      const kcs = getComputedStyle(k);
      if (['fixed', 'sticky', 'absolute'].includes(kcs.position)) continue;
      const r = k.getBoundingClientRect();
      if (r.width < 8 || r.height < 8) continue;
      if ((k.innerText || '').trim().length === 0) continue;
      flowKids.push({ tag: k.tagName.toLowerCase(), r, sel: cssSelector(k), text: (k.innerText || '').trim().slice(0, 28) });
    }
    for (let i = 0; i < flowKids.length && overlaps.length < 15; i++) {
      for (let j = i + 1; j < flowKids.length && overlaps.length < 15; j++) {
        const a = flowKids[i].r;
        const b = flowKids[j].r;
        const ix = Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left));
        const iy = Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
        if (ix > 2 && iy > 2) {
          const inter = ix * iy;
          const minArea = Math.min(a.width * a.height, b.width * b.height);
          if (inter / Math.max(1, minArea) > 0.08) {
            overlaps.push({
              a: flowKids[i].text,
              b: flowKids[j].text,
              selector: `${flowKids[i].sel} <> ${flowKids[j].sel}`,
              ix: Math.round(ix),
              iy: Math.round(iy),
            });
          }
        }
      }
    }
  }

  return {
    vw,
    scrollW,
    hOverflowDoc: scrollW > vw + 1,
    cloaked: cloaked.slice(0, 15),
    clipped: clipped.slice(0, 15),
    hOverflows: hOverflows.slice(0, 15),
    overlaps,
    unlabelledClickables: unlabelledClickables.slice(0, 15),
    brokenImages: brokenImages.slice(0, 15),
    contrastPairs,
  };
}
"""


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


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


def _effective_port(scheme: str, port: int | None) -> int | None:
    if port is not None:
        return port
    if scheme == "http":
        return 80
    if scheme == "https":
        return 443
    return None


def _is_same_origin(url: str, allowed_origin: str) -> bool:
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


def _is_allowed_file_url(url: str, allowed_file_root: Path | None) -> bool:
    if allowed_file_root is None:
        return False
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    if (u.scheme or "").lower() != "file":
        return False
    if u.netloc and u.netloc.lower() != "localhost":
        return False
    try:
        local_str = url2pathname(u.path)
        target_path = Path(local_str).resolve()
        root_res = allowed_file_root.resolve()
        return target_path.is_relative_to(root_res)
    except (OSError, ValueError):
        return False


def _parse_srgb_rgba(raw: str) -> tuple[float, float, float, float] | None:
    if not raw or raw.strip().lower() == "transparent":
        return None
    try:
        c = Color(raw.strip())
        alpha = float(c.alpha())
        if alpha <= 0.0:
            return None
        srgb = c.convert("srgb")
        r = max(0.0, min(1.0, float(srgb["red"])))
        g = max(0.0, min(1.0, float(srgb["green"])))
        b = max(0.0, min(1.0, float(srgb["blue"])))
        return (r, g, b, max(0.0, min(1.0, alpha)))
    except Exception:
        return None


def _composite_bg_srgb(bg_layers: list[str]) -> tuple[float, float, float]:
    # Collect from topmost ancestor to element, stopping once we hit an opaque layer.
    parsed: list[tuple[float, float, float, float]] = []
    for raw in bg_layers:
        rgba = _parse_srgb_rgba(raw)
        if rgba is None:
            continue
        parsed.append(rgba)
        if rgba[3] >= 0.999:
            break
    out_r, out_g, out_b = 1.0, 1.0, 1.0
    for r, g, b, a in reversed(parsed):
        out_r = r * a + out_r * (1.0 - a)
        out_g = g * a + out_g * (1.0 - a)
        out_b = b * a + out_b * (1.0 - a)
    return (out_r, out_g, out_b)


def _check_contrast_pairs(pairs: list[dict[str, Any]], target: str, vp_lbl: str) -> list[Finding]:
    findings: list[Finding] = []
    seen_keys: set[tuple[str, str]] = set()
    wcag_count = 0
    for p in pairs:
        sel = str(p.get("selector") or p.get("tag") or "")
        txt = str(p.get("text") or "")
        bg_clip = str(p.get("bgClip") or "").lower()
        fg_rgba = _parse_srgb_rgba(str(p.get("fgRaw") or ""))
        if fg_rgba is None or fg_rgba[3] <= 0.1:
            if "text" not in bg_clip:
                alpha_val = 0.0 if fg_rgba is None else round(fg_rgba[3], 3)
                key = ("alpha", sel)
                if key not in seen_keys:
                    seen_keys.add(key)
                    findings.append(
                        Finding(
                            rule="ANTI_CLOAKING_HIDDEN_TEXT",
                            severity="error",
                            target=target,
                            viewport=vp_lbl,
                            selector=sel,
                            snippet=txt,
                            value=alpha_val,
                            threshold=0.1,
                            message=f"Near-transparent text color in <{p['tag']}> (alpha={alpha_val}).",
                        )
                    )
            continue
        if wcag_count >= 12:
            continue
        bg_rgb = _composite_bg_srgb(list(p.get("bgLayers") or []))
        fg_a = fg_rgba[3]
        fg_eff = [
            max(0.0, min(1.0, fg_rgba[0] * fg_a + bg_rgb[0] * (1.0 - fg_a))),
            max(0.0, min(1.0, fg_rgba[1] * fg_a + bg_rgb[1] * (1.0 - fg_a))),
            max(0.0, min(1.0, fg_rgba[2] * fg_a + bg_rgb[2] * (1.0 - fg_a))),
        ]
        fg_c = Color("srgb", fg_eff)
        bg_c = Color("srgb", list(bg_rgb))
        ratio = float(fg_c.contrast(bg_c, method="wcag21"))
        fs = float(p.get("fontSize", 16.0))
        fw = int(p.get("fontWeight", 400))
        is_large = fs >= 24.0 or (fs >= 18.66 and fw >= 700)
        req = 3.0 if is_large else 4.5
        if ratio < req:
            key = (sel, txt[:20])
            if key in seen_keys:
                continue
            seen_keys.add(key)
            wcag_count += 1
            dl = abs(float(fg_c.convert("oklch")["lightness"]) - float(bg_c.convert("oklch")["lightness"]))
            findings.append(
                Finding(
                    rule="WCAG_CONTRAST_FAIL",
                    severity="error",
                    target=target,
                    viewport=vp_lbl,
                    selector=sel,
                    value=round(ratio, 2),
                    threshold=req,
                    message=f"Contrast {ratio:.2f}:1 < {req:.1f}:1 (OKLCH dL={dl:.2f}) on <{p['tag']}>.",
                    snippet=txt,
                )
            )
    return findings


def _safe_shot_stem(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("_")[:80] or "page"


def _audit_url_with_playwright(
    browser: Any,
    url: str,
    *,
    target_label: str,
    viewports: list[Viewport],
    offline: bool,
    allow_external: bool,
    cloak_min_words: int,
    save_shots_dir: Path | None,
    deny_all_non_file: bool,
    allowed_file_root: Path | None,
    allowed_origin: str | None,
    capture_html: bool = False,
) -> tuple[list[Finding], dict[str, str], dict[str, Any], str]:
    findings: list[Finding] = []
    screenshots: dict[str, str] = {}
    vp_metrics: dict[str, Any] = {}
    offline_leaks: set[str] = set()
    aborted_external: set[str] = set()
    api_404_urls: set[str] = set()
    console_errors: list[tuple[str, str]] = []
    page_errors: list[str] = []
    rendered_html = ""

    if save_shots_dir is not None:
        save_shots_dir.mkdir(parents=True, exist_ok=True)

    for vw, vh in viewports:
        vp_lbl = f"{vw}x{vh}"
        ctx = browser.new_context(viewport={"width": vw, "height": vh}, device_scale_factor=1)
        page = ctx.new_page()

        def _handle_route(route: Any) -> None:
            r_url = route.request.url
            low_url = r_url.lower()
            if deny_all_non_file:
                if low_url.startswith(("data:", "blob:")):
                    route.continue_()
                    return
                if low_url.startswith("file://") and _is_allowed_file_url(r_url, allowed_file_root):
                    route.continue_()
                    return
                aborted_external.add(r_url)
                if offline:
                    offline_leaks.add(r_url[:140])
                route.abort()
                return
            if low_url.startswith(("data:", "blob:")):
                route.continue_()
                return
            if allowed_origin is not None and _is_same_origin(r_url, allowed_origin):
                route.continue_()
                return
            if allow_external and low_url.startswith(("http://", "https://")):
                route.continue_()
                return
            aborted_external.add(r_url)
            if offline:
                offline_leaks.add(r_url[:140])
            route.abort()

        def _handle_response(resp: Any) -> None:
            if not offline and resp.status == 404 and "/api/" in resp.url:
                api_404_urls.add(resp.url)

        def _handle_console(msg: Any) -> None:
            if msg.type != "error":
                return
            loc = msg.location or {}
            msg_url = str(loc.get("url") or "") if isinstance(loc, dict) else ""
            console_errors.append((msg.text, msg_url))

        page.route("**/*", _handle_route)
        page.on("response", _handle_response)
        page.on("console", _handle_console)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            page.evaluate("() => window.scrollTo(0, 0)")
            page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
            dom = page.evaluate(_DOM_AUDIT_JS, int(cloak_min_words))
            if capture_html and not rendered_html:
                rendered_html = page.content()
            if save_shots_dir is not None:
                shot_file = save_shots_dir / f"{_safe_shot_stem(target_label)}_{vp_lbl}.png"
                page.screenshot(path=str(shot_file), full_page=False, animations="disabled", timeout=20000)
                screenshots[f"{target_label}@{vp_lbl}"] = str(shot_file)
        finally:
            ctx.close()

        vp_metrics[vp_lbl] = {
            "vw": dom.get("vw"),
            "scroll_w": dom.get("scrollW"),
            "h_overflow_doc": bool(dom.get("hOverflowDoc")),
            "broken_images": len(dom.get("brokenImages") or []),
            "overlaps": len(dom.get("overlaps") or []),
            "cloaked": len(dom.get("cloaked") or []),
        }

        if dom.get("hOverflowDoc"):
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

        for clk in dom.get("cloaked") or []:
            if clk.get("kind") == "display_hidden":
                msg = f"Hidden container <{clk['tag']}> conceals {clk.get('words')} words of DOM text."
            elif clk.get("kind") == "opacity":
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

        findings.extend(_check_contrast_pairs(dom.get("contrastPairs") or [], target_label, vp_lbl))

    for leak in sorted(offline_leaks):
        findings.append(
            Finding(
                rule="OFFLINE_ASSET_LEAK",
                severity="error",
                target=target_label,
                snippet=leak,
                message=f"Offline HTML artifact attempted external network request: {leak}",
            )
        )

    for err, msg_url in console_errors[:10]:
        if msg_url and msg_url in aborted_external and ("ERR_FAILED" in err or "Failed to load resource" in err):
            if "404" not in err:
                continue
        if not offline and msg_url and msg_url in api_404_urls and "404" in err and "status of 404" in err:
            continue
        findings.append(
            Finding(
                rule="CONSOLE_ERROR",
                severity="error",
                target=target_label,
                message=f"Browser console error: {err[:180]}",
            )
        )

    for pe in page_errors[:5]:
        findings.append(
            Finding(
                rule="PAGE_RUNTIME_ERROR",
                severity="error",
                target=target_label,
                message=f"Uncaught page runtime exception: {pe[:180]}",
            )
        )

    return findings, screenshots, vp_metrics, rendered_html


def _is_http_url(target: str) -> bool:
    u = urlsplit(target)
    return u.scheme.lower() in {"http", "https"} and bool(u.netloc)


def _baseline_findings_for_html(
    html_text: str,
    *,
    target_label: str,
    baseline_path: str | Path,
    required_literals: list[str] | tuple[str, ...],
) -> list[Finding]:
    bp = Path(baseline_path)
    if not bp.is_file():
        raise FileNotFoundError(f"Baseline file not found: {bp}")
    return diff_facts(
        bp.read_text(encoding="utf-8", errors="replace"),
        html_text,
        baseline_suffix=bp.suffix,
        candidate_suffix=".html",
        target=target_label,
        required_literals=required_literals,
    )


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
) -> CheckReport:
    """Audit a single local HTML file or an explicit http(s) URL across viewports."""
    vps = list(viewports) if viewports else list(DEFAULT_VIEWPORTS)
    vp_labels = [f"{w}x{h}" for w, h in vps]
    shots_dir = Path(save_shots_dir).resolve() if save_shots_dir else None
    report = CheckReport(targets=[], viewports=vp_labels)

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
                pw_findings, shots, vp_metrics, rendered_html = _audit_url_with_playwright(
                    browser,
                    target_str,
                    target_label=target_str,
                    viewports=vps,
                    offline=offline,
                    allow_external=eff_allow_ext,
                    cloak_min_words=cloak_min_words,
                    save_shots_dir=shots_dir,
                    deny_all_non_file=False,
                    allowed_file_root=None,
                    allowed_origin=origin,
                    capture_html=True,
                )
            finally:
                browser.close()
        if rendered_html:
            report.findings.extend(check_debug_token_leaks(rendered_html, target=target_str))
            if baseline:
                report.findings.extend(
                    _baseline_findings_for_html(
                        rendered_html,
                        target_label=target_str,
                        baseline_path=baseline,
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
    label = html_path.name
    report.targets.append(str(html_path))
    report.findings.extend(check_debug_token_leaks(html_text, target=label))
    if baseline or required_literals:
        if baseline:
            report.findings.extend(
                _baseline_findings_for_html(
                    html_text,
                    target_label=label,
                    baseline_path=baseline,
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
                    target=label,
                    required_literals=required_literals,
                )
            )

    eff_allow_ext = False if allow_external is None else bool(allow_external)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--force-device-scale-factor=1", "--disable-gpu-sandbox"])
        try:
            if offline:
                pw_findings, shots, vp_metrics, _ = _audit_url_with_playwright(
                    browser,
                    html_path.as_uri(),
                    target_label=label,
                    viewports=vps,
                    offline=True,
                    allow_external=False,
                    cloak_min_words=cloak_min_words,
                    save_shots_dir=shots_dir,
                    deny_all_non_file=True,
                    allowed_file_root=html_path.parent,
                    allowed_origin=None,
                )
                transport = "file_offline"
            else:
                with _ephemeral_http_server(html_path.parent) as base_url:
                    pw_findings, shots, vp_metrics, _ = _audit_url_with_playwright(
                        browser,
                        f"{base_url}/{quote(html_path.name, safe='')}",
                        target_label=label,
                        viewports=vps,
                        offline=False,
                        allow_external=eff_allow_ext,
                        cloak_min_words=cloak_min_words,
                        save_shots_dir=shots_dir,
                        deny_all_non_file=False,
                        allowed_file_root=None,
                        allowed_origin=base_url,
                    )
                transport = "http_local"
        finally:
            browser.close()

    report.findings.extend(pw_findings)
    report.screenshots.update(shots)
    report.metrics[label] = {"transport": transport, "viewports": vp_metrics}
    return report


def check_site(
    root: str | Path,
    *,
    entry_paths: list[str] | tuple[str, ...] | None = None,
    viewports: list[Viewport] | tuple[Viewport, ...] | None = None,
    allow_external: bool = False,
    cloak_min_words: int = 40,
    save_shots_dir: str | Path | None = None,
    baseline: str | Path | None = None,
    required_literals: list[str] | tuple[str, ...] = (),
) -> CheckReport:
    """Audit one or more HTML entry points in a local site directory over ephemeral localhost HTTP."""
    site_root = Path(root).resolve()
    if not site_root.is_dir():
        raise NotADirectoryError(f"Site directory not found: {site_root}")
    entries = list(entry_paths) if entry_paths else ["index.html"]
    vps = list(viewports) if viewports else list(DEFAULT_VIEWPORTS)
    vp_labels = [f"{w}x{h}" for w, h in vps]
    shots_dir = Path(save_shots_dir).resolve() if save_shots_dir else None
    report = CheckReport(targets=[], viewports=vp_labels)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--force-device-scale-factor=1", "--disable-gpu-sandbox"])
        try:
            with _ephemeral_http_server(site_root) as base_url:
                for raw_entry in entries:
                    rel = raw_entry.replace("\\", "/").lstrip("/")
                    html_path = (site_root / rel).resolve()
                    if not html_path.is_relative_to(site_root):
                        raise ValueError(f"Entry path escapes site root: {raw_entry}")
                    if not html_path.is_file():
                        raise FileNotFoundError(f"Site entry HTML not found: {html_path}")
                    report.targets.append(str(html_path))
                    html_text = html_path.read_text(encoding="utf-8", errors="replace")
                    report.findings.extend(check_debug_token_leaks(html_text, target=rel))
                    if baseline:
                        report.findings.extend(
                            _baseline_findings_for_html(
                                html_text,
                                target_label=rel,
                                baseline_path=baseline,
                                required_literals=required_literals,
                            )
                        )
                    elif required_literals:
                        report.findings.extend(
                            diff_facts(
                                "",
                                html_text,
                                baseline_suffix=".html",
                                candidate_suffix=".html",
                                target=rel,
                                required_literals=required_literals,
                            )
                        )
                    pw_findings, shots, vp_metrics, _ = _audit_url_with_playwright(
                        browser,
                        f"{base_url}/{quote(rel, safe='/')}",
                        target_label=rel,
                        viewports=vps,
                        offline=False,
                        allow_external=allow_external,
                        cloak_min_words=cloak_min_words,
                        save_shots_dir=shots_dir,
                        deny_all_non_file=False,
                        allowed_file_root=None,
                        allowed_origin=base_url,
                    )
                    report.findings.extend(pw_findings)
                    report.screenshots.update(shots)
                    report.metrics[rel] = {"transport": "http_local", "viewports": vp_metrics}
        finally:
            browser.close()

    return report
