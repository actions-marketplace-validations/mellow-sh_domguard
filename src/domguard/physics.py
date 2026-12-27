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

from domguard.facts import detect_baseline_demoted_html_tokens, diff_facts
from domguard.static_checks import check_debug_token_leaks
from domguard.types import CheckReport, DEFAULT_VIEWPORTS, Finding, Viewport

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECT_HOPS = 5

_CLS_INIT_JS = r"""
(() => {
  window.__domguardCls = 0;
  try {
    if (typeof PerformanceObserver !== 'undefined') {
      const po = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          if (!entry.hadRecentInput && typeof entry.value === 'number' && Number.isFinite(entry.value)) {
            window.__domguardCls += entry.value;
          }
        }
      });
      po.observe({ type: 'layout-shift', buffered: true });
      window.__domguardClsObserver = po;
    }
  } catch (_e) {}
})();
"""

# Single-pass computed-DOM probe spanning light DOM and open Shadow DOM (uses getComputedStyle only).
_DOM_AUDIT_JS = r"""
async (opts) => {
  const cfg = opts || {};
  const cloakMinWords = typeof cfg.cloakMinWords === 'number' ? cfg.cloakMinWords : 40;
  const demotedTokens = Array.isArray(cfg.demotedTokens)
    ? cfg.demotedTokens.filter((t) => typeof t === 'string' && t.length > 0)
    : [];
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const vh = document.documentElement.clientHeight || window.innerHeight;
  const scrollW = document.documentElement.scrollWidth;
  const scrollH = document.documentElement.scrollHeight;
  const checkMobile = cfg.checkMobile !== undefined ? Boolean(cfg.checkMobile) : (vw <= 480);
  const checkRtlOpt = cfg.checkRtl !== undefined ? Boolean(cfg.checkRtl) : true;
  const checkTable = cfg.checkTable !== undefined ? Boolean(cfg.checkTable) : true;

  // Traverse light DOM + open Shadow DOM roots recursively in a single pass.
  const all = [];
  const collectAll = (root) => {
    const nodes = root.querySelectorAll('*');
    for (const el of nodes) {
      all.push(el);
      if (el.shadowRoot) {
        collectAll(el.shadowRoot);
      }
    }
  };
  collectAll(document);

  // Bounded wait for visible images across light + shadow DOM so naturalWidth reflects load status.
  const imgs = all.filter((el) => el.tagName && el.tagName.toLowerCase() === 'img');
  await Promise.all(imgs.map((img) => {
    if (img.complete) return Promise.resolve();
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, 2000);
      const done = () => { clearTimeout(timer); resolve(); };
      img.addEventListener('load', done, { once: true });
      img.addEventListener('error', done, { once: true });
    });
  }));

  const parentOf = (el) => {
    if (!el) return null;
    if (el.parentElement) return el.parentElement;
    const root = el.getRootNode ? el.getRootNode() : null;
    return (root && root.host) ? root.host : null;
  };

  const closestAny = (el, selector) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      try {
        if (cur.matches(selector)) return cur;
      } catch (_e) {}
      cur = parentOf(cur);
    }
    return null;
  };

  const localSelector = (el) => {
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
      if (clsList.length > 0) seg += '.' + clsList.join('.');
      const parent = cur.parentElement;
      if (parent) {
        const sameTag = Array.from(parent.children).filter((c) => c.tagName === cur.tagName);
        if (sameTag.length > 1) seg += `:nth-of-type(${sameTag.indexOf(cur) + 1})`;
      }
      parts.unshift(seg);
      if (!parent) break;
      cur = parent;
    }
    return parts.join(' > ');
  };

  const cssSelector = (el) => {
    if (!el || el.nodeType !== 1) return '';
    const chains = [];
    let cur = el;
    let guard = 0;
    while (cur && cur.nodeType === 1 && guard < 6) {
      chains.unshift(localSelector(cur));
      const root = cur.getRootNode ? cur.getRootNode() : null;
      cur = (root && root.host) ? root.host : null;
      guard++;
    }
    return chains.join(' >>> ');
  };

  const isClipPathCollapsed = (cs) => {
    const raw = String((cs && cs.clipPath) || '').trim().toLowerCase();
    if (!raw || raw === 'none') return false;
    const mIns = raw.match(/^inset\(([^)]+)\)/);
    if (mIns) {
      const args = mIns[1].split(/\s+round\s+/)[0].trim().split(/\s+/).filter(Boolean);
      const pct = (s) => {
        const m = String(s || '').match(/^(-?\d+(?:\.\d+)?)%$/);
        return m ? parseFloat(m[1]) : 0;
      };
      const t = args.length >= 1 ? pct(args[0]) : 0;
      const r = args.length >= 2 ? pct(args[1]) : t;
      const b = args.length >= 3 ? pct(args[2]) : t;
      const l = args.length >= 4 ? pct(args[3]) : r;
      if ((t + b) >= 100 || (l + r) >= 100) return true;
    }
    if (/^circle\(\s*0(?:\.0+)?(?:px|%)?(?:\s|\)|$)/.test(raw)) return true;
    if (/^polygon\(\s*0(?:px|%)?\s+0(?:px|%)?(?:\s*,\s*0(?:px|%)?\s+0(?:px|%)?){2,}\s*\)$/.test(raw)) return true;
    return false;
  };

  const isClipRectCollapsed = (cs) => {
    const raw = String((cs && cs.clip) || '').trim();
    return /^rect\(\s*0(?:px)?\s*,\s*0(?:px)?\s*,\s*0(?:px)?\s*,\s*0(?:px)?\s*\)$/i.test(raw);
  };

  const isTinyOverflowClipped = (cs) => {
    if (!cs) return false;
    const w = parseFloat(cs.width);
    const h = parseFloat(cs.height);
    if (Number.isNaN(w) || Number.isNaN(h) || w > 1 || h > 1) return false;
    const ov = String(cs.overflow || '').toLowerCase();
    const ovX = String(cs.overflowX || ov).toLowerCase();
    const ovY = String(cs.overflowY || ov).toLowerCase();
    return (
      ov === 'hidden' ||
      ov === 'clip' ||
      ((ovX === 'hidden' || ovX === 'clip') && (ovY === 'hidden' || ovY === 'clip'))
    );
  };

  const isVisuallyClipped = (cs) => (
    isClipRectCollapsed(cs) || isClipPathCollapsed(cs) || isTinyOverflowClipped(cs)
  );

  const isSrOnly = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const cls = (el.className && typeof el.className === 'string') ? el.className : '';
    if (/\bsr-only\b|\bvisually-hidden\b|\bscreen-reader-text\b/.test(cls)) return true;
    const cs = getComputedStyle(el);
    return isVisuallyClipped(cs);
  };

  const hasSrOnlyAncestor = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (isSrOnly(cur)) return true;
      cur = parentOf(cur);
    }
    return false;
  };

  const isEffectivelyVisible = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
      cur = parentOf(cur);
    }
    return true;
  };

  const isHiddenAncestor = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (
        cur.hasAttribute('hidden') ||
        cur.hasAttribute('inert') ||
        String(cur.getAttribute('aria-hidden') || '').trim().toLowerCase() === 'true'
      ) {
        return true;
      }
      cur = parentOf(cur);
    }
    return false;
  };

  const effectiveOpacity = (el) => {
    let op = 1.0;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const v = parseFloat(getComputedStyle(cur).opacity);
      if (!Number.isNaN(v)) op *= v;
      cur = parentOf(cur);
    }
    return op;
  };

  const collectBgLayers = (el) => {
    const layers = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const raw = getComputedStyle(cur).backgroundColor;
      if (raw && raw !== 'transparent') {
        layers.push(raw);
        if (/^rgb\(\s*[\d.]+\s*,\s*[\d.]+\s*,\s*[\d.]+\s*\)$/i.test(raw.trim())) {
          break;
        }
      }
      cur = parentOf(cur);
    }
    return layers;
  };

  const isScrollableXAncestor = (el) => {
    let cur = parentOf(el);
    while (cur && cur.nodeType === 1) {
      const cs = getComputedStyle(cur);
      if (cs.overflowX === 'auto' || cs.overflowX === 'scroll') return true;
      cur = parentOf(cur);
    }
    return false;
  };

  const hasDirectText = (el) => {
    for (const n of el.childNodes) {
      if (n.nodeType === 3 && n.textContent.trim().length > 0) return true;
    }
    return false;
  };

  const directText = (el) => {
    let s = '';
    for (const n of el.childNodes) {
      if (n.nodeType === 3) s += n.textContent || '';
    }
    return s.trim();
  };

  const isClippedByOverflowAncestor = (node) => {
    if (!node || node.nodeType !== 1) return false;
    const nr = node.getBoundingClientRect();
    let visLeft = nr.left;
    let visTop = nr.top;
    let visRight = nr.right;
    let visBottom = nr.bottom;
    let curPos = (getComputedStyle(node).position || 'static').toLowerCase();
    let anc = parentOf(node);
    let guard = 0;
    while (anc && anc.nodeType === 1 && anc.tagName.toLowerCase() !== 'body' && anc.tagName.toLowerCase() !== 'html' && guard < 40) {
      const acs = getComputedStyle(anc);
      const createsCB = (
        (acs.transform && acs.transform !== 'none') ||
        (acs.filter && acs.filter !== 'none') ||
        (acs.perspective && acs.perspective !== 'none') ||
        (acs.backdropFilter && acs.backdropFilter !== 'none') ||
        /\b(?:paint|layout|strict|content)\b/.test(String(acs.contain || ''))
      );
      if (curPos === 'fixed' && !createsCB) {
        anc = parentOf(anc);
        guard++;
        continue;
      }
      if (curPos === 'absolute' && (acs.position || 'static').toLowerCase() === 'static' && !createsCB) {
        anc = parentOf(anc);
        guard++;
        continue;
      }
      const clipX = acs.overflowX === 'hidden' || acs.overflowX === 'clip';
      const clipY = acs.overflowY === 'hidden' || acs.overflowY === 'clip';
      if (clipX || clipY || isClipPathCollapsed(acs)) {
        if (isClipPathCollapsed(acs)) return true;
        const ar = anc.getBoundingClientRect();
        if (clipX) {
          visLeft = Math.max(visLeft, ar.left);
          visRight = Math.min(visRight, ar.right);
        }
        if (clipY) {
          visTop = Math.max(visTop, ar.top);
          visBottom = Math.min(visBottom, ar.bottom);
        }
        if (visRight <= visLeft || visBottom <= visTop) return true;
      }
      curPos = (acs.position || 'static').toLowerCase();
      anc = parentOf(anc);
      guard++;
    }
    return false;
  };

  const isVisiblyRendered = (node) => {
    if (!node || node.nodeType !== 1) return false;
    if (!isEffectivelyVisible(node) || isHiddenAncestor(node) || hasSrOnlyAncestor(node)) return false;
    if (effectiveOpacity(node) < 0.05) return false;
    const r = node.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    if (isClippedByOverflowAncestor(node)) return false;
    const sx = window.scrollX || 0;
    const sy = window.scrollY || 0;
    const docLeft = r.left + sx;
    const docTop = r.top + sy;
    const docRight = r.right + sx;
    const docBottom = r.bottom + sy;
    const docW = Math.max(document.documentElement ? document.documentElement.scrollWidth : 0, window.innerWidth || 0);
    const docH = Math.max(document.documentElement ? document.documentElement.scrollHeight : 0, window.innerHeight || 0);
    if (docRight <= 0 || docBottom <= 0) return false;
    if (docW > 0 && docLeft >= docW) return false;
    if (docH > 0 && docTop >= docH) return false;
    return true;
  };

  const escapeRe = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

  const NON_PROSE_TEXT_TAGS = new Set(['script', 'style', 'template', 'svg', 'noscript', 'defs', 'head', 'meta', 'link', 'title']);
  const NON_CLOAK_TAGS = new Set([
    'html', 'body', 'script', 'style', 'noscript', 'template', 'svg', 'defs',
    'head', 'meta', 'link', 'title', 'option', 'optgroup', 'datalist', 'br',
    'hr', 'wbr', 'source', 'track', 'param', 'col', 'colgroup', 'area', 'base',
    'embed', 'input', 'textarea', 'select', 'audio', 'video', 'canvas', 'iframe',
    'object', 'picture', 'map',
  ]);

  const demotedRegexes = demotedTokens
    .map((tok) => String(tok || '').trim())
    .filter(Boolean)
    .map((tok) => {
      const pat = tok.split(/\s+/).map(escapeRe).join('\\s+');
      return new RegExp(`(?<![A-Za-z0-9._-])${pat}(?![A-Za-z0-9_-]|\\.[A-Za-z0-9])`);
    });

  const firstDirectSummary = (detailsEl) => {
    for (const ch of detailsEl.children) {
      if (ch.tagName && ch.tagName.toLowerCase() === 'summary') return ch;
    }
    return null;
  };

  const collectRawCodeText = (node, includeLinkHrefs, includeSrOnly = false) => {
    let s = '';
    const walkRaw = (cur) => {
      if (!cur) return;
      if (cur.nodeType === 3) {
        if (cur.nodeValue) s += cur.nodeValue;
        return;
      }
      if (cur.nodeType !== 1) return;
      const t = cur.tagName ? cur.tagName.toLowerCase() : '';
      if (NON_PROSE_TEXT_TAGS.has(t)) return;
      if (!includeSrOnly && isSrOnly(cur)) return;
      if (t === 'br') {
        s += ' ';
        return;
      }
      for (const ch of cur.childNodes) walkRaw(ch);
      if (includeLinkHrefs && t === 'a') {
        const href = (cur.getAttribute('href') || '').trim();
        if (/^https?:\/\//i.test(href)) {
          s += ' ' + href.replace(/[.,;:]+$/, '') + ' ';
        }
      }
    };
    walkRaw(node);
    return s;
  };

  const BLOCK_SEP_TAGS = new Set([
    'p', 'div', 'section', 'article', 'header', 'footer', 'main', 'aside', 'nav',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'ul', 'ol', 'tr', 'td', 'th',
    'table', 'thead', 'tbody', 'tfoot', 'blockquote', 'figcaption', 'figure',
    'dd', 'dt', 'dl', 'summary', 'details', 'dialog', 'pre', 'br', 'hr',
  ]);

  const cleanProseText = (node, skipDirectSummary = false, includeLinkHrefs = false, includeSrOnly = false) => {
    if (!node) return '';
    const sum = (skipDirectSummary && node.tagName && node.tagName.toLowerCase() === 'details')
      ? firstDirectSummary(node)
      : null;
    const chunks = [];
    const walk = (cur, isRoot) => {
      if (!cur) return;
      if (cur.nodeType === 3) {
        if (cur.nodeValue) chunks.push(cur.nodeValue);
        return;
      }
      if (cur.nodeType !== 1) return;
      if (!isRoot && cur === sum) return;
      const t = cur.tagName ? cur.tagName.toLowerCase() : '';
      if (NON_PROSE_TEXT_TAGS.has(t)) return;
      if (!includeSrOnly && !isRoot && isSrOnly(cur)) return;
      if (t === 'br' || t === 'hr') {
        chunks.push(' ');
        return;
      }
      if (t === 'pre' || t === 'code' || t === 'kbd' || t === 'samp') {
        const rawCode = collectRawCodeText(cur, includeLinkHrefs, includeSrOnly);
        if (rawCode) {
          if (t === 'pre') chunks.push(' ', rawCode, ' ');
          else chunks.push(rawCode);
        }
        return;
      }
      const isBlk = !isRoot && BLOCK_SEP_TAGS.has(t);
      if (isBlk) chunks.push(' ');
      for (const ch of cur.childNodes) walk(ch, false);
      if (includeLinkHrefs && t === 'a') {
        const href = (cur.getAttribute('href') || '').trim();
        if (/^https?:\/\//i.test(href)) {
          chunks.push(' ', href.replace(/[.,;:]+$/, ''), ' ');
        }
      }
      if (isBlk) chunks.push(' ');
    };
    walk(node, true);
    return chunks.join('').replace(/\s+/g, ' ').trim();
  };

  const hasVisibleAccessibleLabel = (node) => {
    if (!node || node.nodeType !== 1) return false;
    // Handles font-size:0 whitespace-reset wrappers containing visible >= 1px child text.
    const hasReadableInnerText = (root) => {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let tn;
      while ((tn = walker.nextNode())) {
        if (!tn.nodeValue || !tn.nodeValue.trim()) continue;
        const p = tn.parentElement;
        if (!p || !isVisiblyRendered(p)) continue;
        if (parseFloat(getComputedStyle(p).fontSize) >= 1.0) return true;
      }
      return false;
    };
    if (hasReadableInnerText(node)) return true;
    const nTag = node.tagName ? node.tagName.toLowerCase() : '';
    const nType = (node.getAttribute('type') || '').toLowerCase();
    const nr = node.getBoundingClientRect();
    if (nTag === 'input' && (nType === 'button' || nType === 'submit')) {
      const val = (node.getAttribute('value') || node.value || '').trim();
      if (val.length > 0 && nr.width >= 8 && nr.height >= 8 && parseFloat(getComputedStyle(node).fontSize) >= 1.0) {
        return true;
      }
    }
    const lb = (node.getAttribute('aria-labelledby') || '').trim().split(/\s+/).filter(Boolean);
    for (const refId of lb) {
      const refEl = document.getElementById(refId);
      if (!refEl || !isVisiblyRendered(refEl)) continue;
      if (hasReadableInnerText(refEl)) return true;
    }
    const imgs = node.querySelectorAll('img[alt]');
    for (const im of imgs) {
      if (!isVisiblyRendered(im)) continue;
      const alt = (im.getAttribute('alt') || '').trim();
      const ir = im.getBoundingClientRect();
      if (alt.length > 0 && ir.width >= 8 && ir.height >= 8 && (!im.complete || im.naturalWidth > 0)) {
        return true;
      }
    }
    const nodeLabel = (node.getAttribute('aria-label') || node.getAttribute('title') || '').trim();
    const svgs = node.querySelectorAll('svg');
    for (const sv of svgs) {
      if (!isVisiblyRendered(sv)) continue;
      const sr = sv.getBoundingClientRect();
      if (sr.width < 8 || sr.height < 8) continue;
      const svgLbl = (sv.getAttribute('aria-label') || '').trim();
      if (svgLbl.length > 0 || hasReadableInnerText(sv) || nodeLabel.length > 0) {
        return true;
      }
    }
    if (nTag !== 'summary' && nodeLabel.length > 0 && nr.width >= 12 && nr.height >= 12) {
      const bgImg = getComputedStyle(node).backgroundImage || '';
      if (bgImg && bgImg !== 'none') return true;
    }
    return false;
  };

  const isOwnHidden = (node) => {
    if (!node || node.nodeType !== 1) return false;
    if (node.hasAttribute('hidden') || node.hasAttribute('inert')) return true;
    if (String(node.getAttribute('aria-hidden') || '').trim().toLowerCase() === 'true') return true;
    const cs = getComputedStyle(node);
    return cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse';
  };

  const containsDemotedToken = (node) => {
    if (!demotedRegexes.length || !node) return false;
    const isDetails = Boolean(node.tagName && node.tagName.toLowerCase() === 'details');
    const txt = cleanProseText(node, isDetails, true, true);
    if (!txt) return false;
    return demotedRegexes.some((re) => re.test(txt));
  };

  const hasVisibleTriggerReferencingId = (el, id, requireTabInTablist) => {
    if (!id) return false;
    const idRe = new RegExp(`['"#]${escapeRe(id)}['"\\s)]`);
    if (requireTabInTablist) {
      const labelledBy = (el.getAttribute('aria-labelledby') || '').trim().split(/\s+/).filter(Boolean);
      const tabs = all.filter((n) => (n.getAttribute('role') || '').toLowerCase() === 'tab');
      for (const tab of tabs) {
        if (!isVisiblyRendered(tab) || !hasVisibleAccessibleLabel(tab)) continue;
        const tablist = closestAny(tab, '[role="tablist"]');
        if (!tablist || !isVisiblyRendered(tablist)) continue;
        const ctrl = (tab.getAttribute('aria-controls') || '').trim().split(/\s+/).filter(Boolean);
        const href = (tab.getAttribute('href') || '').trim();
        const dt = (tab.getAttribute('data-target') || '').trim();
        const dbt = (tab.getAttribute('data-bs-target') || '').trim();
        const dtab = (tab.getAttribute('data-tab') || '').trim();
        if (
          ctrl.includes(id) ||
          href === `#${id}` ||
          dt === `#${id}` || dt === id ||
          dbt === `#${id}` || dbt === id ||
          dtab === id ||
          (tab.id && labelledBy.includes(tab.id))
        ) {
          return true;
        }
      }
      return false;
    }
    const trigSel = 'button, a[href], summary, [role="button"], [role="tab"], [role="menuitem"], input[type="button"], input[type="submit"]';
    const trigs = all.filter((n) => {
      try { return n.matches(trigSel); } catch (_e) { return false; }
    });
    for (const trig of trigs) {
      if (trig === el || el.contains(trig)) continue;
      if (!isVisiblyRendered(trig) || !hasVisibleAccessibleLabel(trig)) continue;
      const ctrl = (trig.getAttribute('aria-controls') || '').trim().split(/\s+/).filter(Boolean);
      const pop = (trig.getAttribute('popovertarget') || '').trim();
      const href = (trig.getAttribute('href') || '').trim();
      const dt = (trig.getAttribute('data-target') || '').trim();
      const dbt = (trig.getAttribute('data-bs-target') || '').trim();
      const dmod = (trig.getAttribute('data-modal') || '').trim();
      const ddrw = (trig.getAttribute('data-drawer') || '').trim();
      const ddlg = (trig.getAttribute('data-dialog') || '').trim();
      const dopn = (trig.getAttribute('data-open') || '').trim();
      const oc = trig.getAttribute('onclick') || '';
      if (
        ctrl.includes(id) ||
        pop === id ||
        href === `#${id}` ||
        dt === `#${id}` || dt === id ||
        dbt === `#${id}` || dbt === id ||
        dmod === id || ddrw === id || ddlg === id || dopn === id ||
        (oc && idRe.test(oc))
      ) {
        return true;
      }
    }
    return false;
  };

  const isReachableDisclosure = (el) => {
    if (!el || el.nodeType !== 1) return false;
    if (containsDemotedToken(el)) return false;
    const tag = el.tagName.toLowerCase();
    if (tag === 'template') return false;
    if (tag === 'details') {
      if (!isVisiblyRendered(el)) return false;
      const sum = firstDirectSummary(el);
      if (!sum || !isVisiblyRendered(sum)) return false;
      return hasVisibleAccessibleLabel(sum);
    }
    const role = (el.getAttribute('role') || '').toLowerCase();
    const cls = (el.className && typeof el.className === 'string') ? el.className : '';
    if (role === 'tabpanel' || /\btab[-_]?panel\b/i.test(cls) || el.hasAttribute('data-panel')) {
      return hasVisibleTriggerReferencingId(el, el.id || '', true);
    }
    if (
      tag === 'dialog' ||
      role === 'dialog' ||
      role === 'menu' ||
      role === 'listbox' ||
      /\baccordion[-_]?panel\b|\bmodal\b|\bdrawer\b|\bpopover\b/i.test(cls)
    ) {
      return hasVisibleTriggerReferencingId(el, el.id || '', false);
    }
    return false;
  };

  const isOffscreenPositioned = (node) => {
    const cs = getComputedStyle(node);
    if (cs.position !== 'fixed' && cs.position !== 'absolute') return false;
    const left = parseFloat(cs.left);
    const top = parseFloat(cs.top);
    return (!Number.isNaN(left) && left <= -500) || (!Number.isNaN(top) && top <= -500);
  };

  const isOffscreenCloaked = (el, cs, rect) => {
    if (isOffscreenPositioned(el)) return true;
    const indent = parseFloat(cs.textIndent);
    if (!Number.isNaN(indent) && indent <= -500) return true;
    const sx = window.scrollX || 0;
    const sy = window.scrollY || 0;
    if (rect.width > 0 && (rect.right + sx) <= 0) return true;
    if (rect.height > 0 && (rect.bottom + sy) <= 0) return true;
    return false;
  };

  const hasZeroOverflowAncestor = (node) => {
    let cur = node;
    let curPos = node ? (getComputedStyle(node).position || 'static').toLowerCase() : 'static';
    let guard = 0;
    while (cur && cur.nodeType === 1 && cur.tagName.toLowerCase() !== 'body' && guard < 40) {
      const cs = getComputedStyle(cur);
      const isSelf = cur === node;
      const createsCB = (
        (cs.transform && cs.transform !== 'none') ||
        (cs.filter && cs.filter !== 'none') ||
        (cs.perspective && cs.perspective !== 'none') ||
        /\b(?:paint|layout|strict|content)\b/.test(String(cs.contain || ''))
      );
      if (isSelf || !((curPos === 'fixed' && !createsCB) || (curPos === 'absolute' && (cs.position || 'static').toLowerCase() === 'static' && !createsCB))) {
        const clipY = cs.overflowY === 'hidden' || cs.overflowY === 'clip';
        const clipX = cs.overflowX === 'hidden' || cs.overflowX === 'clip';
        const hVal = parseFloat(cs.height);
        const mhVal = parseFloat(cs.maxHeight);
        const wVal = parseFloat(cs.width);
        const mwVal = parseFloat(cs.maxWidth);
        if (clipY && ((!Number.isNaN(hVal) && hVal <= 0) || (!Number.isNaN(mhVal) && mhVal <= 0))) return true;
        if (clipX && ((!Number.isNaN(wVal) && wVal <= 0) || (!Number.isNaN(mwVal) && mwVal <= 0))) return true;
        if (!isSelf) curPos = (cs.position || 'static').toLowerCase();
      }
      cur = parentOf(cur);
      guard++;
    }
    return false;
  };

  const hasStructuralAccessibleLabel = (node) => {
    if (!node || node.nodeType !== 1 || isOwnHidden(node) || hasSrOnlyAncestor(node) || isOffscreenPositioned(node) || hasZeroOverflowAncestor(node)) return false;
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    let tn;
    while ((tn = walker.nextNode())) {
      if (!tn.nodeValue || !tn.nodeValue.trim()) continue;
      let p = tn.parentElement;
      let hidden = false;
      while (p && p !== parentOf(node)) {
        if (isOwnHidden(p) || isSrOnly(p) || isOffscreenPositioned(p)) { hidden = true; break; }
        p = parentOf(p);
      }
      if (hidden) continue;
      const pe = tn.parentElement;
      if (pe && parseFloat(getComputedStyle(pe).fontSize) >= 1.0 && effectiveOpacity(pe) >= 0.05) {
        return true;
      }
    }
    for (const im of node.querySelectorAll('img[alt]')) {
      if (isOwnHidden(im) || hasSrOnlyAncestor(im) || isOffscreenPositioned(im)) continue;
      if ((im.getAttribute('alt') || '').trim().length > 0 && (!im.complete || im.naturalWidth > 0)) {
        return true;
      }
    }
    for (const sv of node.querySelectorAll('svg[aria-label]')) {
      if (isOwnHidden(sv) || hasSrOnlyAncestor(sv) || isOffscreenPositioned(sv)) continue;
      if ((sv.getAttribute('aria-label') || '').trim().length > 0) return true;
    }
    return false;
  };

  const insideReachableDisclosure = (el) => {
    let cur = parentOf(el);
    while (cur && cur.nodeType === 1) {
      if (cur.tagName.toLowerCase() === 'body') break;
      if (isReachableDisclosure(cur)) return true;
      cur = parentOf(cur);
    }
    return false;
  };

  const wiredAriaRefMap = new Map();
  for (const refHost of all) {
    const descAttr = refHost.getAttribute('aria-describedby') || '';
    const lblAttr = refHost.getAttribute('aria-labelledby') || '';
    const rawIds = `${descAttr} ${lblAttr}`.trim();
    if (!rawIds || !isVisiblyRendered(refHost)) continue;
    for (const refId of rawIds.split(/\s+/).filter(Boolean)) {
      if (!wiredAriaRefMap.has(refId)) wiredAriaRefMap.set(refId, []);
      wiredAriaRefMap.get(refId).push(refHost);
    }
  }

  const isWiredA11yDescription = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const t = el.tagName ? el.tagName.toLowerCase() : '';
    if (t === 'caption') {
      const tbl = closestAny(el, 'table');
      return Boolean(tbl && isVisiblyRendered(tbl));
    }
    const eid = (el.id || '').trim();
    if (!eid || !wiredAriaRefMap.has(eid)) return false;
    return wiredAriaRefMap.get(eid).some((h) => h !== el && !el.contains(h));
  };

  const insideWiredA11yDescription = (el) => {
    let cur = parentOf(el);
    while (cur && cur.nodeType === 1) {
      if (cur.tagName.toLowerCase() === 'body') break;
      if (isWiredA11yDescription(cur)) return true;
      cur = parentOf(cur);
    }
    return false;
  };

  const flaggedHidden = new Set();
  const bodyText = (document.body ? document.body.innerText : '').slice(0, 200000);
  const RTL_SCRIPT_RE = /[\u0590-\u05FF\u0600-\u06FF\u0750-\u077F]/;
  const LTR_MIXED_RE = /[A-Za-z0-9$€£%]|EGP|USD/;
  const hasRtl = checkRtlOpt && (
    document.dir === 'rtl' ||
    document.documentElement.getAttribute('dir') === 'rtl' ||
    all.some((e) => e.getAttribute && e.getAttribute('dir') === 'rtl') ||
    RTL_SCRIPT_RE.test(bodyText)
  );

  const RAW_ENUM_RE = /(?:\[object Object\]|\bErr[A-Z][A-Za-z0-9]{2,}\b|\bSome\([^)\n]{1,40}\)|\bOk\([^)\n]{1,40}\)|\bNaN\b|\bundefined\b|\bnull\b)/;
  const IEEE_FLOAT_RE = /\b\d+\.\d*(?:000000\d+|999999\d+)\b/;
  const NUM_UNIT_RE = /(?:\d[\d,.]*\s?(?:%|ms|s|MB|KB|GB|MiB|GiB|px|Hz|EGP|USD|\$|€|£)|(?:\$|€|£)\d)/i;
  const RIGHT_CHEVRON_RE = /[→›»➜]/;
  const SKIP_TAGS = ['script', 'style', 'meta', 'link', 'head', 'title', 'noscript', 'template', 'svg'];

  const cloaked = [];
  const clipped = [];
  const hOverflows = [];
  const unlabelledClickables = [];
  const brokenImages = [];
  const contrastPairs = [];

  const tapSmall = [];
  const tapBoxes = [];
  const distortedImages = [];

  const rtlClipped = [];
  const rtlOverflows = [];
  const rtlMisaligned = [];

  const tableDebugLeaks = [];
  const tableIeeeLeaks = [];
  const tableNumTruncated = [];
  const tableUnscrollable = [];

  for (const el of all) {
    const tag = el.tagName.toLowerCase();
    if (SKIP_TAGS.includes(tag)) continue;

    const insideFlaggedHidden = (() => {
      let c = parentOf(el);
      while (c && c.nodeType === 1) {
        if (flaggedHidden.has(c)) return true;
        c = parentOf(c);
      }
      return false;
    })();
    if (insideFlaggedHidden) continue;

    // Closed <details> bodies render 0x0 via UA slot assignment (not display:none); validate reachability directly.
    if (tag === 'details' && !el.hasAttribute('open')) {
      const demoted = containsDemotedToken(el);
      const sum = firstDirectSummary(el);
      const nestedReachable = (
        !demoted
        && !isOwnHidden(el)
        && insideReachableDisclosure(el)
        && Boolean(sum)
        && !isOwnHidden(sum)
        && hasStructuralAccessibleLabel(sum)
      );
      if (!isReachableDisclosure(el) && !nestedReachable) {
        const vis = isVisiblyRendered(el);
        const hText = cleanProseText(el, vis, false, true);
        const hWords = hText ? hText.split(' ').length : 0;
        if (hWords >= cloakMinWords || demoted) {
          const snip = (hText || cleanProseText(el, vis, true, true)).slice(0, 60);
          flaggedHidden.add(el);
          cloaked.push({
            tag,
            kind: demoted ? 'demoted_baseline_fact' : 'display_hidden',
            opacity: 0,
            fontSize: 0,
            words: hWords,
            selector: cssSelector(el),
            text: snip,
          });
        }
      }
      continue;
    }

    if (!isEffectivelyVisible(el) || isHiddenAncestor(el)) {
      if (NON_CLOAK_TAGS.has(tag)) continue;
      if (isReachableDisclosure(el)) continue;
      const insideExempt = insideReachableDisclosure(el);
      const ownHidden = isOwnHidden(el);
      if (insideExempt && !ownHidden) continue;
      const hText = cleanProseText(el, false, false, true);
      const hWords = hText ? hText.split(' ').length : 0;
      const demoted = containsDemotedToken(el);
      if (hWords >= cloakMinWords || demoted) {
        const snip = (hText || cleanProseText(el, false, true, true)).slice(0, 60);
        flaggedHidden.add(el);
        cloaked.push({
          tag,
          kind: demoted ? 'demoted_baseline_fact' : 'display_hidden',
          opacity: 0,
          fontSize: 0,
          words: hWords,
          selector: cssSelector(el),
          text: snip,
        });
      }
      continue;
    }

    const cs = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    const visuallyClipped = !NON_CLOAK_TAGS.has(tag) && isVisuallyClipped(cs);
    const offscreenCloaked = !NON_CLOAK_TAGS.has(tag) && isOffscreenCloaked(el, cs, rect);
    if (visuallyClipped || offscreenCloaked || (isSrOnly(el) && !NON_CLOAK_TAGS.has(tag))) {
      const demoted = containsDemotedToken(el);
      const exemptA11y = isWiredA11yDescription(el) || insideWiredA11yDescription(el);
      const exemptDisclosure = isReachableDisclosure(el) || insideReachableDisclosure(el);
      if (demoted || (!exemptA11y && !exemptDisclosure)) {
        const hText = cleanProseText(el, false, false, true);
        const hWords = hText ? hText.split(' ').length : 0;
        if (demoted || hWords >= cloakMinWords) {
          const snip = (hText || cleanProseText(el, false, true, true)).slice(0, 60);
          flaggedHidden.add(el);
          cloaked.push({
            tag,
            kind: demoted ? 'demoted_baseline_fact' : 'display_hidden',
            opacity: 0,
            fontSize: 0,
            words: hWords,
            selector: cssSelector(el),
            text: snip,
          });
          continue;
        }
      }
    }

    // Anti-cloaking runs before zero-size box skip (sub-1px font-size can collapse rect.height to 0).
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

    if (rect.width <= 0 || rect.height <= 0) {
      if (
        !NON_CLOAK_TAGS.has(tag)
        && !isSrOnly(el)
        && !isReachableDisclosure(el)
        && !insideReachableDisclosure(el)
        && (
          ((cs.overflowY === 'hidden' || cs.overflowY === 'clip') && rect.height <= 0)
          || ((cs.overflowX === 'hidden' || cs.overflowX === 'clip') && rect.width <= 0)
        )
      ) {
        const hText = cleanProseText(el, false, false, true);
        const hWords = hText ? hText.split(' ').length : 0;
        const demoted = containsDemotedToken(el);
        if (hWords >= cloakMinWords || demoted) {
          const snip = (hText || cleanProseText(el, false, true, true)).slice(0, 60);
          flaggedHidden.add(el);
          cloaked.push({
            tag,
            kind: demoted ? 'demoted_baseline_fact' : 'display_hidden',
            opacity: 0,
            fontSize: 0,
            words: hWords,
            selector: cssSelector(el),
            text: snip,
          });
        }
      }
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
      } else if (el.complete && el.naturalWidth >= 16 && el.naturalHeight >= 16 && rect.width >= 24 && rect.height >= 24) {
        const fit = (cs.objectFit || '').toLowerCase();
        if (fit === '' || fit === 'fill' || fit === 'none') {
          const natRatio = el.naturalWidth / el.naturalHeight;
          const renRatio = rect.width / rect.height;
          const distort = Math.abs(natRatio / renRatio - 1.0);
          if (distort > 0.18 && distortedImages.length < 8) {
            distortedImages.push({
              selector: cssSelector(el),
              src: src.slice(0, 120),
              natRatio: Math.round(natRatio * 100) / 100,
              renRatio: Math.round(renRatio * 100) / 100,
              distort: Math.round(distort * 1000) / 1000,
            });
          }
        }
      }
    }

    // Horizontal document bounds check (ignores fixed, sr-only, skip-links, and scrollable wrappers).
    if (rect.width > 2 && tag !== 'html' && tag !== 'body' && cs.position !== 'fixed' && !isSrOnly(el)) {
      const cls = (el.className && typeof el.className === 'string') ? el.className : '';
      const isOffscreenSkipLink = tag === 'a' && /\bskip[-_]?link\b/i.test(cls) && rect.right < 0;
      if (!isOffscreenSkipLink && (rect.right > vw + 2 || rect.left < -2)) {
        if (!isScrollableXAncestor(el) && !closestAny(el, 'pre, .table-wrap, table')) {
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
      const hasRole = el.hasAttribute('role') || closestAny(el, 'a, button, label, [role="button"], [role="tab"], [role="link"]');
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

    // Objective Mobile Physics (vw <= 480, WCAG 2.2 AA SC 2.5.8 24x24px floor).
    if (checkMobile) {
      const isInteractive = (
        (tag === 'a' && el.hasAttribute('href')) ||
        tag === 'button' ||
        (tag === 'input' && (el.getAttribute('type') || '').toLowerCase() !== 'hidden') ||
        tag === 'select' ||
        tag === 'textarea' ||
        ['button', 'tab', 'link'].includes((el.getAttribute('role') || '').toLowerCase())
      ) && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
      if (isInteractive && !isSrOnly(el)) {
        const isInlineProseLink = (
          tag === 'a' &&
          cs.display === 'inline' &&
          !!closestAny(el, 'p, li, td, dd, blockquote') &&
          parseFloat(cs.paddingTop) < 2 &&
          parseFloat(cs.paddingBottom) < 2 &&
          parseFloat(cs.borderTopWidth) < 1
        );
        if (!isInlineProseLink && rect.width >= 4 && rect.height >= 4) {
          if ((rect.width < 24 || rect.height < 24) && tapSmall.length < 10) {
            tapSmall.push({
              tag,
              w: Math.round(rect.width),
              h: Math.round(rect.height),
              selector: cssSelector(el),
              text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 32),
            });
          }
          if (tapBoxes.length < 80) {
            tapBoxes.push({ el, r: rect, sel: cssSelector(el), text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 24) });
          }
        }
      }
    }

    // Conditional RTL / BiDi Physics (auto-enabled only when RTL / Arabic / Hebrew is present).
    if (hasRtl && !isSrOnly(el)) {
      const dTxt = directText(el);
      const isRtlEl = cs.direction === 'rtl';
      const hasRtlDirect = RTL_SCRIPT_RE.test(dTxt);
      if ((isRtlEl || hasRtlDirect) && dTxt.length > 0 && (cs.overflowY === 'hidden' || cs.overflow === 'hidden')) {
        if (el.scrollHeight > el.clientHeight + 2 && el.clientHeight >= 8 && rtlClipped.length < 10) {
          rtlClipped.push({
            tag,
            scrollH: Math.round(el.scrollHeight),
            clientH: Math.round(el.clientHeight),
            selector: cssSelector(el),
            text: dTxt.slice(0, 40),
          });
        }
      }
      if ((isRtlEl || hasRtlDirect) && dTxt.length > 0 && LTR_MIXED_RE.test(dTxt)) {
        const selfScrollX = cs.overflowX === 'auto' || cs.overflowX === 'scroll';
        const clipOut = el.scrollWidth > el.clientWidth + 2 && !isScrollableXAncestor(el) && !selfScrollX;
        const vpOut = tag !== 'html' && tag !== 'body' && cs.position !== 'fixed' && (rect.left < -2 || rect.right > vw + 2) && !isScrollableXAncestor(el);
        if ((clipOut || vpOut) && rtlOverflows.length < 10) {
          rtlOverflows.push({
            tag,
            scrollW: Math.round(el.scrollWidth),
            clientW: Math.round(el.clientWidth),
            left: Math.round(rect.left),
            right: Math.round(rect.right),
            selector: cssSelector(el),
            text: dTxt.slice(0, 40),
          });
        }
      }
      const inExplicitRtl = el.getAttribute('dir') === 'rtl' || isRtlEl;
      if (inExplicitRtl && hasRtlDirect && dTxt.length >= 20 && cs.textAlign === 'left' && rtlMisaligned.length < 10) {
        rtlMisaligned.push({
          kind: 'text_align_left',
          selector: cssSelector(el),
          text: dTxt.slice(0, 40),
        });
      }
      if (inExplicitRtl && RIGHT_CHEVRON_RE.test(dTxt) && closestAny(el, 'nav, [role="navigation"], .breadcrumb, [aria-label*="breadcrumb" i]')) {
        const tf = (cs.transform || '').toLowerCase();
        const flipped = tf.includes('scalex(-1)') || tf.includes('matrix(-1');
        if (!flipped && rtlMisaligned.length < 10) {
          rtlMisaligned.push({
            kind: 'unflipped_chevron',
            selector: cssSelector(el),
            text: dTxt.slice(0, 40),
          });
        }
      }
    }

    // Objective Data-Table cell checks (rendered DOM leaks & numeric truncation).
    if (checkTable && (tag === 'td' || tag === 'th') && !closestAny(el, 'code, pre, kbd, samp')) {
      const cellDirect = directText(el);
      if (cellDirect) {
        const em = cellDirect.match(RAW_ENUM_RE);
        if (em && !((em[0] === 'null' || em[0] === 'undefined') && cellDirect.split(/\s+/).length >= 6) && tableDebugLeaks.length < 12) {
          tableDebugLeaks.push({ token: em[0], selector: cssSelector(el), text: cellDirect.slice(0, 60) });
        }
        const im = cellDirect.match(IEEE_FLOAT_RE);
        if (im && tableIeeeLeaks.length < 12) {
          tableIeeeLeaks.push({ token: im[0], selector: cssSelector(el), text: cellDirect.slice(0, 60) });
        }
        if (NUM_UNIT_RE.test(cellDirect) && el.scrollWidth > el.clientWidth + 2) {
          if (cs.overflowX === 'hidden' || cs.overflow === 'hidden' || cs.textOverflow === 'ellipsis') {
            if (tableNumTruncated.length < 10) {
              tableNumTruncated.push({
                selector: cssSelector(el),
                scrollW: Math.round(el.scrollWidth),
                clientW: Math.round(el.clientWidth),
                text: cellDirect.slice(0, 40),
              });
            }
          }
        }
      }
    }
  }

  // Mobile hitbox overlap check
  const tapOverlaps = [];
  if (checkMobile) {
    for (let i = 0; i < tapBoxes.length && tapOverlaps.length < 8; i++) {
      for (let j = i + 1; j < tapBoxes.length && tapOverlaps.length < 8; j++) {
        const A = tapBoxes[i];
        const B = tapBoxes[j];
        if (A.el.contains(B.el) || B.el.contains(A.el)) continue;
        const ix = Math.max(0, Math.min(A.r.right, B.r.right) - Math.max(A.r.left, B.r.left));
        const iy = Math.max(0, Math.min(A.r.bottom, B.r.bottom) - Math.max(A.r.top, B.r.top));
        if (ix > 4 && iy > 4) {
          tapOverlaps.push({
            selector: `${A.sel} <> ${B.sel}`,
            a: A.text,
            b: B.text,
            ix: Math.round(ix),
            iy: Math.round(iy),
          });
        }
      }
    }
  }

  // Objective wide-table horizontal-scroll affordability check
  if (checkTable) {
    const tables = all.filter((el) => el.tagName && el.tagName.toLowerCase() === 'table' && isEffectivelyVisible(el) && !isHiddenAncestor(el));
    for (const tbl of tables.slice(0, 12)) {
      const tRect = tbl.getBoundingClientRect();
      if (tRect.width <= 0 || tRect.height <= 0) continue;
      if (tbl.scrollWidth > vw + 2) {
        let cur = parentOf(tbl);
        let hasValidScroller = false;
        while (cur && cur.nodeType === 1) {
          const pcs = getComputedStyle(cur);
          if ((pcs.overflowX === 'auto' || pcs.overflowX === 'scroll') && cur.clientWidth <= vw + 2) {
            hasValidScroller = true;
            break;
          }
          cur = parentOf(cur);
        }
        if (!hasValidScroller) {
          tableUnscrollable.push({ selector: cssSelector(tbl), scrollW: Math.round(tbl.scrollWidth), vw });
        }
      }
    }
  }

  // In-flow text-bearing sibling overlap (traverses containers across light + open shadow DOM).
  const overlaps = [];
  const containers = all.filter((el) =>
    ['main', 'section', 'article', 'div', 'header', 'footer', 'nav', 'ul', 'ol'].includes(el.tagName.toLowerCase())
  );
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

  if (checkMobile && typeof requestAnimationFrame !== 'undefined') {
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  }
  try {
    if (window.__domguardClsObserver && typeof window.__domguardClsObserver.takeRecords === 'function') {
      for (const entry of window.__domguardClsObserver.takeRecords()) {
        if (!entry.hadRecentInput && typeof entry.value === 'number' && Number.isFinite(entry.value)) {
          window.__domguardCls = (window.__domguardCls || 0) + entry.value;
        }
      }
    }
  } catch (_e) {}
  const clsVal = (typeof window.__domguardCls === 'number' && Number.isFinite(window.__domguardCls))
    ? window.__domguardCls
    : 0;

  return {
    vw,
    vh,
    scrollW,
    scrollH,
    hOverflowDoc: scrollW > vw + 1,
    cloaked: cloaked.slice(0, 15),
    clipped: clipped.slice(0, 15),
    hOverflows: hOverflows.slice(0, 15),
    overlaps,
    unlabelledClickables: unlabelledClickables.slice(0, 15),
    brokenImages: brokenImages.slice(0, 15),
    distortedImages,
    contrastPairs,
    mobile: checkMobile ? {
      cls: Math.round(clsVal * 10000) / 10000,
      tapSmall,
      tapOverlaps,
    } : null,
    rtl: hasRtl ? {
      clipped: rtlClipped,
      overflows: rtlOverflows,
      misaligned: rtlMisaligned,
    } : null,
    table: checkTable ? {
      debugLeaks: tableDebugLeaks,
      ieeeLeaks: tableIeeeLeaks,
      numericTruncated: tableNumTruncated,
      unscrollable: tableUnscrollable,
    } : null,
  };
}
"""

_INTERACTIVE_COLLECT_JS = r"""
(maxSteps) => {
  const skipRe = /\b(delete|remove|logout|log out|sign out|reset|destroy|drop|wipe)\b/i;
  const sel = '[role="tab"], details > summary, [aria-expanded], [data-tab], [aria-controls], button:not([type="submit"]):not([disabled])';
  const els = Array.from(document.querySelectorAll(sel));
  const out = [];
  const seen = new Set();
  for (let i = 0; i < els.length && out.length < maxSteps; i++) {
    const el = els[i];
    if (seen.has(el)) continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse' || parseFloat(cs.opacity) < 0.05) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    const label = (el.innerText || el.getAttribute('aria-label') || el.tagName).replace(/\s+/g, ' ').trim().slice(0, 32);
    if (skipRe.test(label)) continue;
    seen.add(el);
    out.push({ domIndex: i, label: label || `ctrl_${i}` });
  }
  return { selector: sel, items: out };
}
"""

_MODAL_OCCLUSION_JS = r"""
(prevOpenSet) => {
  const prev = new Set(prevOpenSet || []);
  const modalEls = Array.from(document.querySelectorAll('dialog[open], [role="dialog"], .modal'));
  const traps = [];
  const visibleIds = [];

  const shortSel = (el) => {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return `#${el.id}`;
    const cls = (el.className && typeof el.className === 'string')
      ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).join('.')
      : '';
    return el.tagName.toLowerCase() + (cls ? '.' + cls : '');
  };

  for (let idx = 0; idx < modalEls.length; idx++) {
    const dlg = modalEls[idx];
    const cs = getComputedStyle(dlg);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse' || parseFloat(cs.opacity) < 0.05) continue;
    const r = dlg.getBoundingClientRect();
    if (r.width < 100 || r.height < 60) continue;
    const idKey = `${idx}:${shortSel(dlg)}`;
    visibleIds.push(idKey);
    const pts = [{ x: r.left + r.width / 2, y: r.top + r.height / 2, pt: 'center' }];
    const closeBtn = dlg.querySelector('button, [role="button"], a[href]');
    if (closeBtn) {
      const br = closeBtn.getBoundingClientRect();
      if (br.width > 2 && br.height > 2) {
        pts.push({ x: br.left + br.width / 2, y: br.top + br.height / 2, pt: 'control' });
      }
    }
    for (const p of pts) {
      if (p.x < 0 || p.y < 0 || p.x >= window.innerWidth || p.y >= window.innerHeight) continue;
      const hit = document.elementFromPoint(p.x, p.y);
      if (hit && hit !== dlg && !dlg.contains(hit)) {
        traps.push({
          modal: shortSel(dlg),
          occluder: shortSel(hit),
          point: p.pt,
          wasOpen: prev.has(idKey),
        });
        break;
      }
    }
  }
  return { visibleIds, traps };
}
"""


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
            for idx_name in ("index.html", "index.htm"):
                cand = raw_target / idx_name
                try:
                    cand_res = cand.resolve()
                except (OSError, ValueError):
                    self.send_error(403, "Forbidden")
                    return None
                if cand_res.is_relative_to(root) and cand_res.is_file():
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
    if cand_part.is_absolute() or cand_part.drive:
        return None
    try:
        ep = (root / cand_part).resolve()
    except (OSError, ValueError):
        return None
    if not ep.is_relative_to(root) or ep == root:
        return None
    return ep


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


def _is_non_public_ip(raw_ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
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


def _is_private_or_local_url(url: str) -> bool:
    """Return True when URL targets localhost, *.local, or resolves to a non-public IP."""
    try:
        u = urlsplit(url)
    except ValueError:
        return True
    host = (u.hostname or "").strip().lower().rstrip(".")
    if not host:
        return True
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return True
    if _is_non_public_ip(host):
        return True
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        sockaddr = info[4]
        if sockaddr and _is_non_public_ip(str(sockaddr[0])):
            return True
    return False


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


def _is_valid_http_redirect(
    next_url: str,
    *,
    allow_external: bool,
    allowed_origin: str | None,
    block_private_dest: bool,
) -> bool:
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
    if block_private_dest and _is_private_or_local_url(next_url):
        return False
    return True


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


def _composite_bg_srgb(bg_layers: list[str]) -> tuple[float, float, float]:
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


def _dedup_static_debug_leaks(static_findings: list[Finding], dom_findings: list[Finding]) -> list[Finding]:
    """Keep static RAW_DEBUG_TOKEN_LEAK only when rendered DOM table check did not emit the same leak."""
    dom_snips = {
        (f.snippet or "")[:40]
        for f in dom_findings
        if f.rule == "RAW_DEBUG_TOKEN_LEAK"
    }
    if not dom_snips:
        return static_findings
    out: list[Finding] = []
    for f in static_findings:
        if f.rule == "RAW_DEBUG_TOKEN_LEAK" and (f.snippet or "")[:40] in dom_snips:
            continue
        out.append(f)
    return out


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

    plan = page.evaluate(_INTERACTIVE_COLLECT_JS, max(1, min(30, int(max_steps))))
    ctrl_sel = str(plan.get("selector") or "")
    items = list(plan.get("items") or [])
    prev_modals = page.evaluate(_MODAL_OCCLUSION_JS, []).get("visibleIds") or []

    steps_run = 0
    modals_checked = 0
    post_click_count = 0
    for step_idx, item in enumerate(items, 1):
        dom_idx = int(item["domIndex"])
        label = str(item.get("label") or f"ctrl_{dom_idx}")
        step_loc = f"{vp_lbl}@step:{step_idx}:{label}"
        prev_fail_len = len(failed_responses)

        try:
            locator = page.locator(ctrl_sel).nth(dom_idx)
            if not locator.is_visible(timeout=500):
                continue
            locator.click(timeout=2000)
            page.wait_for_timeout(120)
        except Exception:
            continue

        steps_run += 1

        mod_res = page.evaluate(_MODAL_OCCLUSION_JS, prev_modals)
        vis_ids = list(mod_res.get("visibleIds") or [])
        modals_checked += len(vis_ids)
        for tr in mod_res.get("traps") or []:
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
    interactive: bool = False,
    interactive_max_steps: int = 8,
    is_ephemeral_local: bool = False,
) -> tuple[list[Finding], dict[str, str], dict[str, Any], str]:
    findings: list[Finding] = []
    screenshots: dict[str, str] = {}
    vp_metrics: dict[str, Any] = {}
    offline_leaks: set[str] = set()
    aborted_external: set[str] = set()
    blocked_redirects: list[tuple[str, str]] = []
    blocked_redirect_sources: set[str] = set()
    api_404_urls: set[str] = set()
    console_errors: list[tuple[str, str]] = []
    page_errors: list[str] = []
    rendered_html = ""
    dem_list = list(demoted_tokens or ())
    target_is_public = _is_http_url(url) and not _is_private_or_local_url(url)
    block_private_hops = target_is_public or is_ephemeral_local

    if save_shots_dir is not None:
        save_shots_dir.mkdir(parents=True, exist_ok=True)

    for vw, vh in viewports:
        vp_lbl = f"{vw}x{vh}"
        failed_responses: list[tuple[int, str]] = []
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

            if not allow_external and not (allowed_origin is not None and _is_same_origin(r_url, allowed_origin)):
                _abort_route(route, r_url)
                return
            if block_private_hops and _is_private_or_local_url(r_url):
                blocked_redirects.append((url, r_url))
                blocked_redirect_sources.add(r_url)
                _abort_route(route, r_url)
                return

            # Fetch manually with max_redirects=0 so every 3xx hop is validated before following.
            try:
                resp = route.fetch(max_redirects=0)
            except Exception:
                _abort_route(route, r_url, mark_offline=False)
                return

            cur_url = r_url
            cur_method = (route.request.method or "GET").upper()
            hops = 0
            while resp.status in _REDIRECT_STATUSES:
                loc = (resp.headers.get("location") or "").strip()
                if not loc:
                    break
                next_url = urljoin(cur_url, loc)
                hop_block_private = block_private_hops or not _is_private_or_local_url(cur_url)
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
                try:
                    if status_code == 303 or (status_code in (301, 302) and cur_method == "POST"):
                        cur_method = "GET"
                        resp = ctx.request.get(next_url, max_redirects=0)
                    else:
                        resp = route.fetch(url=next_url, max_redirects=0)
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
            if not offline and resp.status == 404 and "/api/" in r_url:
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

        page.route("**/*", _handle_route)
        page.on("response", _handle_response)
        page.on("console", _handle_console)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        blocked_top_nav = False
        try:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=20000)
            except Exception:
                if blocked_redirects:
                    blocked_top_nav = True
                else:
                    raise
            if not blocked_top_nav:
                page.evaluate("() => window.scrollTo(0, 0)")
                page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
                dom = page.evaluate(
                    _DOM_AUDIT_JS,
                    {
                        "cloakMinWords": int(cloak_min_words),
                        "demotedTokens": dem_list,
                        "checkMobile": vw <= 480,
                        "checkRtl": True,
                        "checkTable": True,
                    },
                )
                if capture_html and not rendered_html:
                    rendered_html = page.content()
                if save_shots_dir is not None:
                    shot_file = save_shots_dir / f"{_safe_shot_stem(target_label)}_{vp_lbl}.png"
                    page.screenshot(path=str(shot_file), full_page=False, animations="disabled", timeout=20000)
                    screenshots[f"{target_label}@{vp_lbl}"] = str(shot_file)
                elif vw <= 480:
                    # Commit a compositor frame on mobile so load-time layout-shift entries flush for CLS.
                    page.screenshot(full_page=False, animations="disabled", timeout=20000)
                if vw <= 480 and isinstance(dom.get("mobile"), dict):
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
                interactive_meta: dict[str, Any] | None = None
                if interactive:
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
            ctx.close()

        if blocked_top_nav:
            break

        vp_entry: dict[str, Any] = {
            "vw": dom.get("vw"),
            "scroll_w": dom.get("scrollW"),
            "h_overflow_doc": bool(dom.get("hOverflowDoc")),
            "broken_images": len(dom.get("brokenImages") or []),
            "overlaps": len(dom.get("overlaps") or []),
            "cloaked": len(dom.get("cloaked") or []),
        }
        if interactive_meta is not None:
            vp_entry["interactive"] = interactive_meta
        vp_metrics[vp_lbl] = vp_entry

        findings.extend(
            _emit_dom_core_findings(
                dom,
                target_label=target_label,
                vp_lbl=vp_lbl,
                vw=vw,
                offline=offline,
                aborted_external=aborted_external,
                include_non_core=True,
            )
        )
        findings.extend(_check_contrast_pairs(dom.get("contrastPairs") or [], target_label, vp_lbl))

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

    for err, msg_url in console_errors[:10]:
        if msg_url and (msg_url in aborted_external or msg_url in blocked_redirect_sources):
            if "404" not in err:
                continue
        if blocked_redirects and "ERR_FAILED" in err:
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
                    interactive=interactive,
                    interactive_max_steps=interactive_max_steps,
                    is_ephemeral_local=False,
                )
            finally:
                browser.close()
        if rendered_html:
            st_leaks = check_debug_token_leaks(rendered_html, target=target_str)
            report.findings.extend(_dedup_static_debug_leaks(st_leaks, pw_findings))
            if baseline:
                b_findings, _dem = _baseline_findings_and_demotions(
                    rendered_html,
                    target_label=target_str,
                    baseline_path=baseline,
                    required_literals=required_literals,
                )
                report.findings.extend(b_findings)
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
    st_leaks = check_debug_token_leaks(html_text, target=label)
    demoted_tokens: list[str] = []
    if baseline or required_literals:
        if baseline:
            b_findings, demoted_tokens = _baseline_findings_and_demotions(
                html_text,
                target_label=label,
                baseline_path=baseline,
                required_literals=required_literals,
            )
            report.findings.extend(b_findings)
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
                    demoted_tokens=demoted_tokens,
                    interactive=interactive,
                    interactive_max_steps=interactive_max_steps,
                    is_ephemeral_local=False,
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
                        demoted_tokens=demoted_tokens,
                        interactive=interactive,
                        interactive_max_steps=interactive_max_steps,
                        is_ephemeral_local=True,
                    )
                transport = "http_local"
        finally:
            browser.close()

    report.findings.extend(_dedup_static_debug_leaks(st_leaks, pw_findings))
    report.findings.extend(pw_findings)
    report.screenshots.update(shots)
    report.metrics[label] = {"transport": transport, "viewports": vp_metrics}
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
) -> CheckReport:
    """Audit one or more HTML entry points in a local site directory over hardened loopback HTTP."""
    site_root = Path(root).resolve()
    if not site_root.is_dir():
        raise NotADirectoryError(f"Site directory not found: {site_root}")
    entries = list(entry_paths) if entry_paths else ["index.html"]
    vps = list(viewports) if viewports else list(DEFAULT_VIEWPORTS)
    vp_labels = [f"{w}x{h}" for w, h in vps]
    shots_dir = Path(save_shots_dir).resolve() if save_shots_dir else None
    eff_allow_ext = False if offline else bool(allow_external)
    transport = "http_local_offline" if offline else "http_local"
    report = CheckReport(targets=[], viewports=vp_labels)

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
                    report.targets.append(str(html_path))
                    html_text = html_path.read_text(encoding="utf-8", errors="replace")
                    st_leaks = check_debug_token_leaks(html_text, target=rel)
                    demoted_tokens: list[str] = []
                    if baseline:
                        b_findings, demoted_tokens = _baseline_findings_and_demotions(
                            html_text,
                            target_label=rel,
                            baseline_path=baseline,
                            required_literals=required_literals,
                        )
                        report.findings.extend(b_findings)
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
                        offline=bool(offline),
                        allow_external=eff_allow_ext,
                        cloak_min_words=cloak_min_words,
                        save_shots_dir=shots_dir,
                        deny_all_non_file=False,
                        allowed_file_root=None,
                        allowed_origin=base_url,
                        demoted_tokens=demoted_tokens,
                        interactive=interactive,
                        interactive_max_steps=interactive_max_steps,
                        is_ephemeral_local=True,
                    )
                    report.findings.extend(_dedup_static_debug_leaks(st_leaks, pw_findings))
                    report.findings.extend(pw_findings)
                    report.screenshots.update(shots)
                    report.metrics[rel] = {"transport": transport, "viewports": vp_metrics}
        finally:
            browser.close()

    return report
