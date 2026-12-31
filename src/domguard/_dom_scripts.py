"""Injected Chromium JavaScript probes for domguard layout, visibility, RTL, and interactive checks."""

from __future__ import annotations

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

# Single-pass computed-DOM probe spanning light DOM and open Shadow DOM (prunes non-HTML subtrees).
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
  const checkBidiIsolation = cfg.checkBidiIsolation !== undefined ? Boolean(cfg.checkBidiIsolation) : true;
  const checkTable = cfg.checkTable !== undefined ? Boolean(cfg.checkTable) : true;
  const collectRenderedText = Boolean(cfg.collectRenderedText);

  const PRUNE_SUBTREE_TAGS = new Set(['svg', 'script', 'style', 'noscript', 'template', 'head', 'defs']);

  // Recursively collect HTML elements across light DOM + open Shadow DOM, pruning SVG/script/style subtrees.
  const all = [];
  const collectAll = (root) => {
    const children = root.children;
    if (!children) return;
    for (const el of children) {
      if (!el || el.nodeType !== 1) continue;
      if (typeof SVGElement !== 'undefined' && el instanceof SVGElement) continue;
      const tag = (el.tagName || '').toLowerCase();
      if (PRUNE_SUBTREE_TAGS.has(tag)) continue;
      all.push(el);
      if (el.shadowRoot) {
        collectAll(el.shadowRoot);
      }
      collectAll(el);
    }
  };
  collectAll(document);

  const parentOf = (el) => {
    if (!el) return null;
    if (el.parentElement) return el.parentElement;
    const root = el.getRootNode ? el.getRootNode() : null;
    return (root && root.host) ? root.host : null;
  };

  const isSameOrAncestor = (anc, node) => {
    let cur = node;
    let guard = 0;
    while (cur && cur.nodeType === 1 && guard < 80) {
      if (cur === anc) return true;
      cur = parentOf(cur);
      guard++;
    }
    return false;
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

  // Bounded wait only for visible, eager (or near-viewport lazy) images so hidden/below-fold lazy imgs never stall 2s.
  const imgs = all.filter((el) => {
    if (!el.tagName || el.tagName.toLowerCase() !== 'img') return false;
    if (el.complete) return false;
    if (!isEffectivelyVisible(el) || isHiddenAncestor(el)) return false;
    const loading = (el.getAttribute('loading') || el.loading || '').toLowerCase();
    if (loading === 'lazy') {
      const r = el.getBoundingClientRect();
      if (r.top >= vh + 250 || r.bottom <= -250) return false;
    }
    return true;
  });
  await Promise.all(imgs.map((img) => new Promise((resolve) => {
    const timer = setTimeout(resolve, 2000);
    const done = () => { clearTimeout(timer); resolve(); };
    img.addEventListener('load', done, { once: true });
    img.addEventListener('error', done, { once: true });
  })));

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

  const isZeroScaleTransform = (cs) => {
    if (!cs) return false;
    // Standalone CSS `scale` property (Tailwind v4 scale-0 / scale-x-0 / scale-y-0).
    const scRaw = String(cs.scale || '').trim().toLowerCase();
    if (scRaw && scRaw !== 'none') {
      const scParts = scRaw.split(/\s+/).filter(Boolean);
      const parseSc = (s) => {
        if (s.endsWith('%')) return parseFloat(s.slice(0, -1)) / 100;
        return parseFloat(s);
      };
      const sx = scParts.length >= 1 ? parseSc(scParts[0]) : 1;
      const sy = scParts.length >= 2 ? parseSc(scParts[1]) : sx;
      if ((Number.isFinite(sx) && Math.abs(sx) < 1e-4) || (Number.isFinite(sy) && Math.abs(sy) < 1e-4)) {
        return true;
      }
    }
    const raw = String(cs.transform || '').trim().toLowerCase();
    if (!raw || raw === 'none') return false;
    const m2 = raw.match(/^matrix\(\s*([^)]+)\)$/);
    if (m2) {
      const nums = m2[1].split(',').map((s) => parseFloat(s.trim()));
      if (nums.length >= 4 && nums.every((v) => Number.isFinite(v))) {
        const [a, b, c, d] = nums;
        if (Math.hypot(a, b) < 1e-4 || Math.hypot(c, d) < 1e-4 || Math.abs(a * d - b * c) < 1e-5) {
          return true;
        }
      }
      return false;
    }
    const m3 = raw.match(/^matrix3d\(\s*([^)]+)\)$/);
    if (m3) {
      const nums = m3[1].split(',').map((s) => parseFloat(s.trim()));
      if (nums.length === 16 && nums.every((v) => Number.isFinite(v))) {
        const [x0, x1, x2] = [nums[0], nums[1], nums[2]];
        const [y0, y1, y2] = [nums[4], nums[5], nums[6]];
        const xLen = Math.hypot(x0, x1, x2);
        const yLen = Math.hypot(y0, y1, y2);
        const cx = x1 * y2 - x2 * y1;
        const cy = x2 * y0 - x0 * y2;
        const cz = x0 * y1 - x1 * y0;
        if (xLen < 1e-4 || yLen < 1e-4 || Math.hypot(cx, cy, cz) < 1e-5) return true;
      }
    }
    return false;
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

  const isOpaqueCssColor = (raw) => {
    const s = String(raw || '').trim().toLowerCase();
    if (!s || s === 'transparent') return false;
    if (s.startsWith('rgba(') || s.startsWith('hsla(')) {
      const m = s.match(/,\s*([\d.]+%?)\s*\)$/);
      if (!m) return false;
      const a = m[1].endsWith('%') ? parseFloat(m[1]) / 100 : parseFloat(m[1]);
      return Number.isFinite(a) && a >= 0.999;
    }
    if (s.includes('/')) {
      const m = s.match(/\/\s*([\d.]+%?)\s*\)$/);
      if (!m) return false;
      const a = m[1].endsWith('%') ? parseFloat(m[1]) / 100 : parseFloat(m[1]);
      return Number.isFinite(a) && a >= 0.999;
    }
    return /^(?:rgb|hsl|oklch|oklab|lch|lab|color)\(/.test(s);
  };

  const collectBgLayers = (el) => {
    const layers = [];
    let cur = el;
    let surfaceOpaque = false;
    while (cur && cur.nodeType === 1) {
      const cs = getComputedStyle(cur);
      const color = cs.backgroundColor || 'transparent';
      const bgImage = cs.backgroundImage || 'none';
      const opVal = parseFloat(cs.opacity);
      const opacity = Number.isFinite(opVal) ? Math.max(0, Math.min(1, opVal)) : 1.0;
      if (!surfaceOpaque) {
        const hasColor = color !== 'transparent' && color !== 'rgba(0, 0, 0, 0)';
        const hasBgImg = bgImage !== 'none';
        if (hasColor || hasBgImg || opacity < 0.999) {
          layers.push({ color: hasColor ? color : '', bgImage: hasBgImg ? bgImage : 'none', opacity });
        }
        if (isOpaqueCssColor(color)) {
          // Stop collecting ancestor paints behind an opaque surface, but keep walking for ancestor opacity < 1.
          surfaceOpaque = true;
        }
      } else if (opacity < 0.999) {
        layers.push({ color: '', bgImage: 'none', opacity });
      }
      cur = parentOf(cur);
    }
    return layers;
  };

  const isScrollableXAncestor = (el) => {
    let cur = parentOf(el);
    while (cur && cur.nodeType === 1) {
      const tag = cur.tagName.toLowerCase();
      if (tag === 'body' || tag === 'html') break;
      const cs = getComputedStyle(cur);
      if ((cs.overflowX === 'auto' || cs.overflowX === 'scroll') && cur.clientWidth <= vw + 2) {
        return true;
      }
      cur = parentOf(cur);
    }
    return false;
  };

  const isLineClamped = (cs) => {
    const wlc = parseInt(cs.webkitLineClamp || '', 10);
    if (!Number.isNaN(wlc) && wlc > 0) return true;
    const lc = parseInt(cs.lineClamp || '', 10);
    return !Number.isNaN(lc) && lc > 0;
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

  const getVisibleClippedRect = (node, nr) => {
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
      if (clipX || clipY || isClipPathCollapsed(acs) || isZeroScaleTransform(acs)) {
        if (isClipPathCollapsed(acs) || isZeroScaleTransform(acs)) {
          return { left: 0, top: 0, right: 0, bottom: 0, collapsed: true };
        }
        const ar = anc.getBoundingClientRect();
        if (clipX) {
          visLeft = Math.max(visLeft, ar.left);
          visRight = Math.min(visRight, ar.right);
        }
        if (clipY) {
          visTop = Math.max(visTop, ar.top);
          visBottom = Math.min(visBottom, ar.bottom);
        }
        if (visRight <= visLeft || visBottom <= visTop) {
          return { left: visLeft, top: visTop, right: visRight, bottom: visBottom, collapsed: true };
        }
      }
      curPos = (acs.position || 'static').toLowerCase();
      anc = parentOf(anc);
      guard++;
    }
    return { left: visLeft, top: visTop, right: visRight, bottom: visBottom, collapsed: false };
  };

  const isClippedByOverflowAncestor = (node) => {
    if (!node || node.nodeType !== 1) return false;
    return getVisibleClippedRect(node, node.getBoundingClientRect()).collapsed;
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

  const getVisualRects = (el, cs) => {
    if (cs.display === 'inline') {
      const rects = Array.from(el.getClientRects()).filter((r) => r.width >= 2 && r.height >= 2);
      if (rects.length > 0) return rects;
    }
    return [el.getBoundingClientRect()];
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
      if (cur.shadowRoot) {
        for (const ch of cur.shadowRoot.childNodes) walk(ch, false);
      }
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
      if (trig === el || isSameOrAncestor(el, trig)) continue;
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
    if (isScrollableXAncestor(el)) return false;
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
    return wiredAriaRefMap.get(eid).some((h) => h !== el && !isSameOrAncestor(el, h));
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

  const isLabeledByLargeLabel = (inputEl) => {
    const pLbl = closestAny(inputEl, 'label');
    if (pLbl && isVisiblyRendered(pLbl)) {
      const lr = pLbl.getBoundingClientRect();
      if (lr.width >= 24 && lr.height >= 24) return true;
    }
    if (inputEl.id) {
      try {
        const refLbl = document.querySelector(`label[for="${CSS.escape(inputEl.id)}"]`);
        if (refLbl && isVisiblyRendered(refLbl)) {
          const lr = refLbl.getBoundingClientRect();
          if (lr.width >= 24 && lr.height >= 24) return true;
        }
      } catch (_e) {}
    }
    return false;
  };

  const getTapLayerKey = (el) => {
    let cur = el;
    let guard = 0;
    while (cur && cur.nodeType === 1 && guard < 40) {
      const tag = cur.tagName.toLowerCase();
      if (tag === 'body' || tag === 'html') break;
      const cs = getComputedStyle(cur);
      const role = (cur.getAttribute('role') || '').toLowerCase();
      const isModal = (tag === 'dialog' && cur.hasAttribute('open')) || role === 'dialog' || (cur.classList && cur.classList.contains('modal'));
      if (cs.position === 'fixed' || cs.position === 'sticky' || isModal) {
        return cssSelector(cur);
      }
      cur = parentOf(cur);
      guard++;
    }
    return 'flow';
  };

  const flaggedHidden = new Set();
  const bodyText = (document.body ? document.body.innerText : '').slice(0, 200000);
  const RTL_SCRIPT_RE = /[\u0590-\u05FF\u0600-\u06FF\u0750-\u077F]/;
  const LTR_MIXED_RE = /[A-Za-z0-9\u0660-\u0669$€£%٪]|EGP|USD/;
  const hasRtl = checkRtlOpt && (
    document.dir === 'rtl' ||
    document.documentElement.getAttribute('dir') === 'rtl' ||
    all.some((e) => e.getAttribute && e.getAttribute('dir') === 'rtl') ||
    RTL_SCRIPT_RE.test(bodyText)
  );

  const RAW_ENUM_RE = /(?:\[object Object\]|\bErr[A-Z][A-Za-z0-9]{2,}\b|\bSome\([^)\n]{1,40}\)|\bOk\([^)\n]{1,40}\)|\bNaN\b|\bundefined\b|\bnull\b)/g;
  const RAW_NON_TABLE_RE = /(?:\[object Object\]|\bErr[A-Z][A-Za-z0-9]{2,}\b|\bSome\([^)\n]{1,40}\)|\bOk\([^)\n]{1,40}\)|\bNaN\b|\bundefined\b)/g;
  const IEEE_FLOAT_RE = /\b\d+\.\d*(?:000000\d+|999999\d+)\b/;
  const NUM_UNIT_RE = /(?:[0-9\u0660-\u0669][\d\u0660-\u0669,.٫٬]*\s?(?:%|٪|ms|s|MB|KB|GB|MiB|GiB|px|Hz|EGP|USD|EUR|GBP|SAR|AED|ج\.م|جنيه|\$|€|£)|(?:\$|€|£|EGP|USD|EUR|GBP|SAR|AED)\s?[0-9\u0660-\u0669])/i;
  const RIGHT_CHEVRON_RE = /[→›»➜]/;
  const SKIP_TAGS = new Set(['script', 'style', 'meta', 'link', 'head', 'title', 'noscript', 'template', 'svg']);

  const cloaked = [];
  const lowAlphaCandidates = [];
  const clipped = [];
  const hOverflows = [];
  const unlabelledClickables = [];
  const brokenImages = [];
  const contrastPairs = [];
  const contrastSeen = new Set();

  const tapSmall = [];
  const tapBoxes = [];
  const distortedImages = [];

  const rtlClipped = [];
  const rtlOverflows = [];
  const rtlMisaligned = [];
  const rtlBidiUnisolated = [];
  const rtlBidiSeen = new Set();
  let rtlNegBleed = false;

  const UA_BLOCK_ISOLATE_TAGS = new Set([
    'html', 'body', 'address', 'article', 'aside', 'blockquote', 'caption', 'center',
    'col', 'colgroup', 'dd', 'details', 'dialog', 'dir', 'div', 'dl', 'dt',
    'fieldset', 'figcaption', 'figure', 'footer', 'form', 'h1', 'h2', 'h3', 'h4',
    'h5', 'h6', 'header', 'hgroup', 'hr', 'legend', 'li', 'listing', 'main', 'menu',
    'nav', 'ol', 'p', 'plaintext', 'pre', 'search', 'section', 'summary', 'table',
    'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'ul', 'xmp',
  ]);
  const BIDI_PHONE_PLUS_RE = /(?<![A-Za-z0-9])\+\d{1,3}(?:[\s\-().]+\d{2,5}){2,5}(?!\d)/g;
  const BIDI_PHONE_FMT_RE = /(?<![A-Za-z0-9#\-])\b(?:\(\d{2,4}\)\s*|\d{2,4}[\s\-])\d{3,4}[\s\-]\d{3,4}(?:[\s\-]\d{2,4})?\b/g;
  const BIDI_ORDER_PREFIX_RE = /(?<![A-Za-z0-9])(?:#[A-Za-z]{2,10}[-_][A-Za-z0-9]{2,}(?:[-_][A-Za-z0-9]{2,})*|\b(?:ORD|INV|TRK|SKU|REF|PO|AWB|TKT|CASE)-[A-Z0-9]{2,}(?:-[A-Z0-9]{2,})*\b)/g;
  const BIDI_ORDER_HASH_RE = /(?<![A-Za-z0-9])#\d{4,}(?!\d)/g;
  const BIDI_URL_RE = /\bhttps?:\/\/[^\s<>"'()]{4,}/gi;
  const BIDI_EMAIL_RE = /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g;
  const BIDI_PRICE_RE = /(?:(?:US\$|CA\$|AU\$|[$€£¥])\s?\d+(?:,\d{3})*(?:\.\d{1,2})?(?![A-Za-z0-9])|(?<![A-Za-z0-9])\d+(?:,\d{3})*(?:\.\d{1,2})?\s*(?:USD|EUR|GBP|EGP|SAR|AED|KWD|QAR|BHD|OMR|JOD|CAD|AUD|CHF|JPY)\b|\b(?:USD|EUR|GBP|EGP|SAR|AED|KWD|QAR|BHD|OMR|JOD|CAD|AUD|CHF|JPY)\s*\d+(?:,\d{3})*(?:\.\d{1,2})?(?!\d))/g;
  const BIDI_PRODUCT_RE = /\b[A-Za-z][A-Za-z0-9.+/-]*(?:\s+[A-Za-z0-9][A-Za-z0-9.+/-]*){1,6}\b/g;

  const isEffectivelyBidiIsolated = (node) => {
    let cur = node;
    let guard = 0;
    while (cur && cur.nodeType === 1 && guard < 40) {
      const cTag = (cur.tagName || '').toLowerCase();
      if (cTag === 'html' || cTag === 'body') break;
      if (cTag === 'bdi') return true;
      const dirAttr = String(cur.getAttribute('dir') || '').trim().toLowerCase();
      if (dirAttr === 'ltr' || dirAttr === 'auto') return true;
      const ccs = getComputedStyle(cur);
      if ((ccs.direction || '').toLowerCase() === 'ltr') return true;
      const ub = (ccs.unicodeBidi || '').toLowerCase();
      if (ub === 'isolate-override' || ub === 'plaintext' || ub === 'embed') return true;
      if (ub === 'isolate' && !UA_BLOCK_ISOLATE_TAGS.has(cTag)) return true;
      if (dirAttr === 'rtl') break;
      cur = parentOf(cur);
      guard++;
    }
    return false;
  };

  const hasRtlContextInBlock = (node, chunk) => {
    if (RTL_SCRIPT_RE.test(chunk)) return true;
    const csNode = getComputedStyle(node);
    if (!String(csNode.display || '').startsWith('inline')) return false;
    let blk = parentOf(node);
    let guard = 0;
    while (blk && blk.nodeType === 1 && guard < 20) {
      const bTag = (blk.tagName || '').toLowerCase();
      if (bTag === 'body' || bTag === 'html') return false;
      const bcs = getComputedStyle(blk);
      if (!String(bcs.display || '').startsWith('inline')) break;
      blk = parentOf(blk);
      guard++;
    }
    if (!blk || blk.nodeType !== 1) return false;
    const hasInlineRtl = (cur, depth) => {
      if (depth > 8) return false;
      for (const ch of cur.childNodes) {
        if (ch.nodeType === 3) {
          if (RTL_SCRIPT_RE.test(ch.nodeValue || '')) return true;
        } else if (ch.nodeType === 1) {
          const chTag = (ch.tagName || '').toLowerCase();
          if (SKIP_TAGS.has(chTag) || chTag === 'bdi') continue;
          const chDir = String(ch.getAttribute('dir') || '').trim().toLowerCase();
          if (chDir === 'ltr' || chDir === 'auto') continue;
          const chCs = getComputedStyle(ch);
          if (!String(chCs.display || '').startsWith('inline')) continue;
          if (hasInlineRtl(ch, depth + 1)) return true;
        }
      }
      return false;
    };
    return hasInlineRtl(blk, 0);
  };

  const isTokenUnicodeIsolated = (text, matchIdx) => {
    let depth = 0;
    for (let i = 0; i < matchIdx; i++) {
      const ch = text[i];
      if (ch === '\u2066' || ch === '\u2068' || ch === '\u202A') depth += 1;
      else if (ch === '\u2069' || ch === '\u202C') depth = Math.max(0, depth - 1);
    }
    return depth > 0;
  };

  const detectBidiUnisolated = (node, nodeTag, chunk) => {
    if (rtlBidiUnisolated.length >= 15) return;
    const hasRtlCtx = hasRtlContextInBlock(node, chunk);
    const sel = cssSelector(node);
    const occupied = [];
    const pushHit = (kind, tok, start, end, checkOverlap = false) => {
      if (rtlBidiUnisolated.length >= 15) return;
      if (isTokenUnicodeIsolated(chunk, start)) return;
      if (checkOverlap && occupied.some(([s, e]) => start < e && end > s)) return;
      occupied.push([start, end]);
      const key = `${kind}|${tok}|${sel}`;
      if (rtlBidiSeen.has(key)) return;
      rtlBidiSeen.add(key);
      rtlBidiUnisolated.push({
        kind,
        token: tok,
        tag: nodeTag,
        selector: sel,
        text: chunk.slice(0, 80),
      });
    };

    BIDI_PHONE_PLUS_RE.lastIndex = 0;
    let bm;
    while ((bm = BIDI_PHONE_PLUS_RE.exec(chunk)) !== null) {
      pushHit('phone', bm[0], bm.index, bm.index + bm[0].length);
    }
    BIDI_PHONE_FMT_RE.lastIndex = 0;
    while ((bm = BIDI_PHONE_FMT_RE.exec(chunk)) !== null) {
      const digits = bm[0].replace(/\D/g, '');
      if (digits.length >= 9) {
        pushHit('phone', bm[0], bm.index, bm.index + bm[0].length, true);
      }
    }
    BIDI_ORDER_PREFIX_RE.lastIndex = 0;
    while ((bm = BIDI_ORDER_PREFIX_RE.exec(chunk)) !== null) {
      pushHit('order_id', bm[0], bm.index, bm.index + bm[0].length, true);
    }
    if (hasRtlCtx) {
      BIDI_ORDER_HASH_RE.lastIndex = 0;
      while ((bm = BIDI_ORDER_HASH_RE.exec(chunk)) !== null) {
        pushHit('order_id', bm[0], bm.index, bm.index + bm[0].length, true);
      }
    }
    BIDI_URL_RE.lastIndex = 0;
    while ((bm = BIDI_URL_RE.exec(chunk)) !== null) {
      pushHit('url_or_email', bm[0], bm.index, bm.index + bm[0].length, true);
    }
    BIDI_EMAIL_RE.lastIndex = 0;
    while ((bm = BIDI_EMAIL_RE.exec(chunk)) !== null) {
      pushHit('url_or_email', bm[0], bm.index, bm.index + bm[0].length, true);
    }
    if (hasRtlCtx) {
      BIDI_PRICE_RE.lastIndex = 0;
      while ((bm = BIDI_PRICE_RE.exec(chunk)) !== null) {
        pushHit('price', bm[0], bm.index, bm.index + bm[0].length, true);
      }
      BIDI_PRODUCT_RE.lastIndex = 0;
      while ((bm = BIDI_PRODUCT_RE.exec(chunk)) !== null) {
        const tok = bm[0].trim();
        const words = tok.split(/\s+/).filter(Boolean);
        if (words.length < 2) continue;
        if (!words.some((w) => /[A-Za-z]{2,}/.test(w))) continue;
        const hasDigit = words.some((w) => /[0-9]/.test(w));
        const hasModelHyphen = words.some((w) => /[A-Za-z]-[A-Za-z0-9]/.test(w));
        if (words.length < 3 && !hasDigit && !hasModelHyphen) continue;
        pushHit('product_name', tok, bm.index, bm.index + bm[0].length, true);
      }
    }
  };

  const tableDebugLeaks = [];
  const tableIeeeLeaks = [];
  const tableNumTruncated = [];
  const tableUnscrollable = [];
  const renderedDebugLeaks = [];
  const renderedDebugSeen = new Set();

  for (const el of all) {
    const tag = el.tagName.toLowerCase();
    if (SKIP_TAGS.has(tag)) continue;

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
    const zeroScale = !NON_CLOAK_TAGS.has(tag) && isZeroScaleTransform(cs);
    const visuallyClipped = !NON_CLOAK_TAGS.has(tag) && isVisuallyClipped(cs);
    const offscreenCloaked = !NON_CLOAK_TAGS.has(tag) && isOffscreenCloaked(el, cs, rect);
    const inSrOnly = hasSrOnlyAncestor(el);

    if (zeroScale || visuallyClipped || offscreenCloaked || (inSrOnly && !NON_CLOAK_TAGS.has(tag))) {
      const demoted = containsDemotedToken(el);
      const exemptA11y = !zeroScale && (isWiredA11yDescription(el) || insideWiredA11yDescription(el));
      const exemptDisclosure = isReachableDisclosure(el) || insideReachableDisclosure(el);
      if (demoted || (!exemptA11y && !exemptDisclosure)) {
        const hText = cleanProseText(el, false, false, true);
        const hWords = hText ? hText.split(' ').length : 0;
        if (demoted || hWords >= cloakMinWords || (zeroScale && hWords >= 1)) {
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

    // Small (2-9px) overflow:hidden/clip wrappers that conceal overflowing descendant text.
    if (
      !NON_CLOAK_TAGS.has(tag) &&
      !inSrOnly &&
      !isReachableDisclosure(el) &&
      !insideReachableDisclosure(el) &&
      (
        ((cs.overflowY === 'hidden' || cs.overflowY === 'clip') && rect.height > 0 && rect.height < 10 && el.scrollHeight > el.clientHeight + 3) ||
        ((cs.overflowX === 'hidden' || cs.overflowX === 'clip') && rect.width > 0 && rect.width < 10 && el.scrollWidth > el.clientWidth + 3)
      )
    ) {
      const hText = cleanProseText(el, false, false, true);
      const hWords = hText ? hText.split(' ').length : 0;
      const demoted = containsDemotedToken(el);
      if (demoted || hWords >= cloakMinWords || (rect.height > 0 && rect.height <= 6 && hWords >= 3 && el.scrollHeight > el.clientHeight + 8)) {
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

    // Anti-cloaking runs before zero-size box skip (sub-1px font-size and opacity can collapse or hide text).
    if (hasDirectText(el) && !inSrOnly) {
      const op = effectiveOpacity(el);
      const fs = parseFloat(cs.fontSize);
      const demoted = containsDemotedToken(el);
      const exemptDisclosure = !demoted && (isReachableDisclosure(el) || insideReachableDisclosure(el));
      if (!exemptDisclosure && (op < 0.05 || fs < 1.0)) {
        cloaked.push({
          tag,
          kind: op < 0.05 ? 'opacity' : 'font_size',
          opacity: Math.round(op * 1000) / 1000,
          fontSize: fs,
          selector: cssSelector(el),
          text: (el.innerText || el.textContent || '').trim().slice(0, 60),
        });
      }
      // Uncapped low-alpha foreground color cloaking (transparent / rgba / hsla / color slash alpha, or faded op*alpha).
      if (!exemptDisclosure && op >= 0.05 && fs >= 1.0) {
        const fgRaw = String(cs.color || '');
        if (op <= 0.1 || /transparent|rgba\(|hsla\(|\/[\s\d.]+/i.test(fgRaw)) {
          lowAlphaCandidates.push({
            fgRaw,
            elOpacity: Math.round(op * 10000) / 10000,
            bgClip: (cs.webkitBackgroundClip || cs.backgroundClip || '').toLowerCase(),
            hasBgImage: Boolean(cs.backgroundImage && cs.backgroundImage !== 'none'),
            tag,
            selector: cssSelector(el),
            text: (el.innerText || el.textContent || '').trim().slice(0, 40),
          });
        }
      }
    }

    if (rect.width <= 0 || rect.height <= 0) {
      if (
        !NON_CLOAK_TAGS.has(tag) &&
        cs.display !== 'contents' &&
        !inSrOnly &&
        !isReachableDisclosure(el) &&
        !insideReachableDisclosure(el)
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
      if (tag === 'img' && !inSrOnly) {
        const src = el.currentSrc || el.getAttribute('src') || '';
        if (src && el.complete && el.naturalWidth === 0) {
          brokenImages.push({ src, selector: cssSelector(el), alt: el.getAttribute('alt') || '' });
        }
      }
      continue;
    }

    // Detect text-bearing elements fully clipped out of view by an overflow-hidden ancestor.
    if (
      !NON_CLOAK_TAGS.has(tag) &&
      !inSrOnly &&
      !isReachableDisclosure(el) &&
      !insideReachableDisclosure(el) &&
      !isScrollableXAncestor(el) &&
      hasDirectText(el) &&
      isClippedByOverflowAncestor(el)
    ) {
      const hText = cleanProseText(el, false, false, true);
      const hWords = hText ? hText.split(' ').length : 0;
      const demoted = containsDemotedToken(el);
      if (demoted || hWords >= cloakMinWords) {
        flaggedHidden.add(el);
        cloaked.push({
          tag,
          kind: demoted ? 'demoted_baseline_fact' : 'display_hidden',
          opacity: 0,
          fontSize: 0,
          words: hWords,
          selector: cssSelector(el),
          text: hText.slice(0, 60),
        });
        continue;
      }
    }

    if (tag === 'img' && !inSrOnly) {
      const src = el.currentSrc || el.getAttribute('src') || '';
      if (src && el.complete && el.naturalWidth === 0) {
        brokenImages.push({ src, selector: cssSelector(el), alt: el.getAttribute('alt') || '' });
      } else if (el.complete && el.naturalWidth >= 16 && el.naturalHeight >= 16 && rect.width >= 24 && rect.height >= 24) {
        const fit = (cs.objectFit || '').toLowerCase();
        // object-fit: none renders at 1:1 natural aspect ratio per CSS Images Level 3.
        if (fit === '' || fit === 'fill') {
          const padH = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0)
            + (parseFloat(cs.borderLeftWidth) || 0) + (parseFloat(cs.borderRightWidth) || 0);
          const padV = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0)
            + (parseFloat(cs.borderTopWidth) || 0) + (parseFloat(cs.borderBottomWidth) || 0);
          const contentW = rect.width - padH;
          const contentH = rect.height - padV;
          if (contentW >= 16 && contentH >= 16) {
            const natRatio = el.naturalWidth / el.naturalHeight;
            const renRatio = contentW / contentH;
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
    }

    // Horizontal document bounds check (clamped by overflow-hidden/clip ancestors; ignores fixed, sr-only, skip-links).
    const visRect = getVisibleClippedRect(el, rect);
    const clsStr = (el.className && typeof el.className === 'string') ? el.className : '';
    const isOffscreenSkipLink = tag === 'a' && /\bskip[-_]?link\b/i.test(clsStr) && rect.right < 0;
    if (rect.width > 2 && !visRect.collapsed && tag !== 'html' && tag !== 'body' && cs.position !== 'fixed' && !inSrOnly) {
      if (!isOffscreenSkipLink && (visRect.right > vw + 2 || visRect.left < -2)) {
        if (!isScrollableXAncestor(el) && !closestAny(el, 'pre, .table-wrap, table')) {
          hOverflows.push({
            tag,
            left: Math.round(visRect.left),
            right: Math.round(visRect.right),
            vw,
            selector: cssSelector(el),
            text: (el.innerText || '').trim().slice(0, 40),
          });
        }
      }
    }

    // Vertical overflow:hidden/clip text clipping (exempts ellipsis, line-clamp, sr-only; scales slack for tall Arabic scripts).
    let rtlClippedThisEl = false;
    const clamped = isLineClamped(cs);
    const ellipsized = cs.textOverflow === 'ellipsis';
    const fsVal = parseFloat(cs.fontSize) || 16;
    const vSlack = Math.max(4, Math.round(fsVal * 0.35));
    const clipsVert = cs.overflowY === 'hidden' || cs.overflowY === 'clip' || cs.overflow === 'hidden' || cs.overflow === 'clip';

    // Conditional RTL / BiDi Physics (auto-enabled only when RTL / Arabic / Hebrew is present).
    if (hasRtl && !inSrOnly) {
      const dTxt = directText(el);
      const isRtlEl = cs.direction === 'rtl';
      const hasRtlDirect = RTL_SCRIPT_RE.test(dTxt);
      const inLtrScope = el.getAttribute('dir') === 'ltr' || Boolean(closestAny(el, '[dir="ltr"]'));
      if (
        (isRtlEl || hasRtlDirect) &&
        dTxt.length > 0 &&
        !ellipsized &&
        !clamped &&
        clipsVert
      ) {
        if (el.scrollHeight > el.clientHeight + vSlack && el.clientHeight >= 8 && rtlClipped.length < 10) {
          rtlClippedThisEl = true;
          rtlClipped.push({
            tag,
            scrollH: Math.round(el.scrollHeight),
            clientH: Math.round(el.clientHeight),
            selector: cssSelector(el),
            text: dTxt.slice(0, 40),
          });
        }
      }
      if ((isRtlEl || hasRtlDirect) && !ellipsized && !clamped && !isOffscreenSkipLink && !visRect.collapsed && !closestAny(el, 'pre, .table-wrap, table')) {
        const selfScrollX = cs.overflowX === 'auto' || cs.overflowX === 'scroll';
        const skipLtrCode = inLtrScope && Boolean(closestAny(el, 'pre, code'));
        const hasMixed = dTxt.length > 0 && LTR_MIXED_RE.test(dTxt);
        const clipOut = hasMixed && el.scrollWidth > el.clientWidth + 2 && !isScrollableXAncestor(el) && !selfScrollX;
        const negBleed = isRtlEl && tag !== 'html' && tag !== 'body' && cs.position !== 'fixed' && visRect.left < -2 && !isScrollableXAncestor(el) && !skipLtrCode;
        const vpOut = hasMixed && tag !== 'html' && tag !== 'body' && cs.position !== 'fixed' && (visRect.left < -2 || visRect.right > vw + 2) && !isScrollableXAncestor(el) && !skipLtrCode;
        if (negBleed) rtlNegBleed = true;
        if ((clipOut || vpOut || negBleed) && rtlOverflows.length < 10) {
          rtlOverflows.push({
            tag,
            scrollW: Math.round(el.scrollWidth),
            clientW: Math.round(el.clientWidth),
            left: Math.round(visRect.left),
            right: Math.round(visRect.right),
            selector: cssSelector(el),
            text: (dTxt || el.innerText || '').trim().slice(0, 40),
          });
        }
      }
      const inExplicitRtl = !inLtrScope && (el.getAttribute('dir') === 'rtl' || isRtlEl);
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
      if (
        checkBidiIsolation &&
        isRtlEl &&
        rtlBidiUnisolated.length < 15 &&
        !closestAny(el, 'code, pre, kbd, samp, input, textarea, select, option') &&
        !isEffectivelyBidiIsolated(el) &&
        isVisiblyRendered(el)
      ) {
        for (const n of el.childNodes) {
          if (n.nodeType !== 3) continue;
          const chunk = (n.nodeValue || '').trim();
          if (chunk) detectBidiUnisolated(el, tag, chunk);
        }
      }
    }

    if (!rtlClippedThisEl && hasDirectText(el) && !inSrOnly && !ellipsized && !clamped && clipsVert) {
      if (el.scrollHeight > el.clientHeight + vSlack && el.clientHeight >= 10) {
        clipped.push({
          tag,
          scrollH: Math.round(el.scrollHeight),
          clientH: Math.round(el.clientHeight),
          selector: cssSelector(el),
          text: (el.innerText || '').trim().slice(0, 40),
        });
      }
    }

    // Clickable div/span missing semantic role or accessible name (skips children of semantic interactive ancestors).
    if ((tag === 'div' || tag === 'span') && !inSrOnly && (el.getAttribute('onclick') !== null || cs.cursor === 'pointer')) {
      const hasOwnOnclick = el.getAttribute('onclick') !== null;
      const insideSemantic = closestAny(
        parentOf(el),
        'a[href], button, summary, label, [role="button"], [role="tab"], [role="link"], [role="menuitem"], [role="option"], [role="checkbox"], [role="radio"], [role="switch"], [role="treeitem"]'
      );
      if (hasOwnOnclick || !insideSemantic) {
        const hasRole = el.hasAttribute('role') || Boolean(insideSemantic);
        const hasName = (
          (el.innerText || '').trim().length > 0 ||
          el.hasAttribute('aria-label') ||
          el.hasAttribute('aria-labelledby') ||
          el.hasAttribute('title') ||
          Boolean(el.querySelector('img[alt], svg[aria-label]'))
        );
        if (!hasRole || !hasName) {
          unlabelledClickables.push({
            tag,
            selector: cssSelector(el),
            text: (el.innerText || '').trim().slice(0, 40),
          });
        }
      }
    }

    // Rendered non-code debug-token leaks across all visible HTML elements (including SPA/Shadow DOM).
    if (!inSrOnly && !closestAny(el, 'code, pre, kbd, samp') && isVisiblyRendered(el)) {
      for (const n of el.childNodes) {
        if (n.nodeType !== 3) continue;
        const chunk = (n.nodeValue || '').trim();
        if (!chunk) continue;
        RAW_NON_TABLE_RE.lastIndex = 0;
        let m;
        while ((m = RAW_NON_TABLE_RE.exec(chunk)) !== null) {
          const tok = m[0];
          if (tok === 'undefined' && chunk.split(/\s+/).length >= 6) continue;
          const key = `${tok}|${chunk.slice(0, 60)}`;
          if (renderedDebugSeen.has(key)) continue;
          renderedDebugSeen.add(key);
          if (renderedDebugLeaks.length < 30) {
            renderedDebugLeaks.push({
              token: tok,
              selector: cssSelector(el),
              text: chunk.slice(0, 100),
            });
          }
        }
      }
    }

    // Raw CSS color + background-image + opacity stacks for Python/coloraide WCAG compositing.
    if (hasDirectText(el) && !inSrOnly && isVisiblyRendered(el) && contrastPairs.length < 1000) {
      const txt = (el.innerText || '').trim();
      if (txt.length >= 2) {
        const bgLayers = collectBgLayers(el);
        const bgKey = bgLayers.map((l) => `${l.color}|${l.bgImage}|${l.opacity}`).join(';');
        const dedupKey = `${cs.color}|${bgKey}|${Math.round(fsVal)}|${parseInt(cs.fontWeight, 10) || 400}`;
        if (!contrastSeen.has(dedupKey)) {
          contrastSeen.add(dedupKey);
          contrastPairs.push({
            fgRaw: cs.color,
            elOpacity: Math.round(effectiveOpacity(el) * 10000) / 10000,
            bgLayers,
            bgClip: (cs.webkitBackgroundClip || cs.backgroundClip || '').toLowerCase(),
            hasBgImage: Boolean(cs.backgroundImage && cs.backgroundImage !== 'none'),
            fontSize: fsVal,
            fontWeight: parseInt(cs.fontWeight, 10) || 400,
            tag,
            selector: cssSelector(el),
            text: txt.slice(0, 40),
          });
        }
      }
    }

    // Objective Mobile Physics (vw <= 480, WCAG 2.2 AA SC 2.5.8 24x24px floor).
    if (checkMobile && !inSrOnly && isVisiblyRendered(el)) {
      const inputType = (el.getAttribute('type') || '').toLowerCase();
      const isInteractive = (
        (tag === 'a' && el.hasAttribute('href')) ||
        tag === 'button' ||
        (tag === 'input' && inputType !== 'hidden') ||
        tag === 'select' ||
        tag === 'textarea' ||
        ['button', 'tab', 'link'].includes((el.getAttribute('role') || '').toLowerCase())
      ) && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
      if (isInteractive) {
        const isNativeCheckOrRadio = tag === 'input' && (inputType === 'checkbox' || inputType === 'radio');
        const isInlineProseLink = (
          tag === 'a' &&
          cs.display === 'inline' &&
          !!closestAny(el, 'p, li, td, dd, blockquote') &&
          parseFloat(cs.paddingTop) < 2 &&
          parseFloat(cs.paddingBottom) < 2 &&
          parseFloat(cs.borderTopWidth) < 1
        );
        if (!isInlineProseLink && rect.width >= 4 && rect.height >= 4) {
          if (!isNativeCheckOrRadio && !isLabeledByLargeLabel(el)) {
            if ((rect.width < 24 || rect.height < 24) && tapSmall.length < 10) {
              tapSmall.push({
                tag,
                w: Math.round(rect.width),
                h: Math.round(rect.height),
                selector: cssSelector(el),
                text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 32),
              });
            }
          }
          if (tapBoxes.length < 80) {
            tapBoxes.push({
              el,
              rects: getVisualRects(el, cs),
              layerKey: getTapLayerKey(el),
              sel: cssSelector(el),
              text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 24),
            });
          }
        }
      }
    }

    // Objective Data-Table cell checks (also catches values wrapped inside <td><span>/<div>).
    if (checkTable && !inSrOnly && closestAny(el, 'td, th') && !closestAny(el, 'code, pre, kbd, samp')) {
      const cellDirect = directText(el);
      if (cellDirect) {
        RAW_ENUM_RE.lastIndex = 0;
        let em;
        while ((em = RAW_ENUM_RE.exec(cellDirect)) !== null && tableDebugLeaks.length < 12) {
          if ((em[0] === 'null' || em[0] === 'undefined') && cellDirect.split(/\s+/).length >= 6) continue;
          tableDebugLeaks.push({ token: em[0], selector: cssSelector(el), text: cellDirect.slice(0, 60) });
        }
        const im = cellDirect.match(IEEE_FLOAT_RE);
        if (im && tableIeeeLeaks.length < 12) {
          tableIeeeLeaks.push({ token: im[0], selector: cssSelector(el), text: cellDirect.slice(0, 60) });
        }
        if (NUM_UNIT_RE.test(cellDirect) && el.scrollWidth > el.clientWidth + 2) {
          if (cs.overflowX === 'hidden' || cs.overflowX === 'clip' || cs.overflow === 'hidden' || cs.overflow === 'clip' || cs.textOverflow === 'ellipsis') {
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

  // Mobile hitbox overlap check (same stacking layer, inline-fragment-aware, shadow-aware ancestry).
  const tapOverlaps = [];
  if (checkMobile) {
    for (let i = 0; i < tapBoxes.length && tapOverlaps.length < 8; i++) {
      for (let j = i + 1; j < tapBoxes.length && tapOverlaps.length < 8; j++) {
        const A = tapBoxes[i];
        const B = tapBoxes[j];
        if (A.layerKey !== B.layerKey) continue;
        if (isSameOrAncestor(A.el, B.el) || isSameOrAncestor(B.el, A.el)) continue;
        let hit = null;
        for (const ra of A.rects) {
          for (const rb of B.rects) {
            const ix = Math.max(0, Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left));
            const iy = Math.max(0, Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top));
            if (ix > 4 && iy > 4) {
              hit = { ix: Math.round(ix), iy: Math.round(iy) };
              break;
            }
          }
          if (hit) break;
        }
        if (hit) {
          tapOverlaps.push({
            selector: `${A.sel} <> ${B.sel}`,
            a: A.text,
            b: B.text,
            ix: hit.ix,
            iy: hit.iy,
          });
        }
      }
    }
  }

  // Objective wide-table horizontal-scroll affordability check (starts at tbl itself, stops before body/html).
  if (checkTable) {
    const tables = all.filter((el) => el.tagName && el.tagName.toLowerCase() === 'table' && isEffectivelyVisible(el) && !isHiddenAncestor(el));
    for (const tbl of tables.slice(0, 12)) {
      const tRect = tbl.getBoundingClientRect();
      if (tRect.width <= 0 || tRect.height <= 0) continue;
      if (tbl.scrollWidth > vw + 2) {
        let cur = tbl;
        let hasValidScroller = false;
        while (cur && cur.nodeType === 1) {
          const ct = cur.tagName.toLowerCase();
          if (ct === 'body' || ct === 'html') break;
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

  // In-flow text-bearing sibling overlap (inline-fragment-aware via getClientRects()).
  const overlaps = [];
  const containers = all.filter((el) =>
    ['main', 'section', 'article', 'div', 'header', 'footer', 'nav', 'ul', 'ol'].includes(el.tagName.toLowerCase())
  );
  for (const parent of containers) {
    if (!isEffectivelyVisible(parent)) continue;
    const flowKids = [];
    for (const k of parent.children) {
      if (!isEffectivelyVisible(k) || hasSrOnlyAncestor(k) || isHiddenAncestor(k)) continue;
      const kcs = getComputedStyle(k);
      if (['fixed', 'sticky', 'absolute'].includes(kcs.position)) continue;
      const kr = k.getBoundingClientRect();
      if (kr.width < 8 || kr.height < 8) continue;
      if ((k.innerText || '').trim().length === 0) continue;
      flowKids.push({
        tag: k.tagName.toLowerCase(),
        rects: getVisualRects(k, kcs),
        sel: cssSelector(k),
        text: (k.innerText || '').trim().slice(0, 28),
      });
    }
    for (let i = 0; i < flowKids.length && overlaps.length < 15; i++) {
      for (let j = i + 1; j < flowKids.length && overlaps.length < 15; j++) {
        let hit = null;
        for (const a of flowKids[i].rects) {
          for (const b of flowKids[j].rects) {
            const ix = Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left));
            const iy = Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
            if (ix > 2 && iy > 2) {
              const inter = ix * iy;
              const minArea = Math.min(a.width * a.height, b.width * b.height);
              if (inter / Math.max(1, minArea) > 0.08) {
                hit = { ix: Math.round(ix), iy: Math.round(iy) };
                break;
              }
            }
          }
          if (hit) break;
        }
        if (hit) {
          overlaps.push({
            a: flowKids[i].text,
            b: flowKids[j].text,
            selector: `${flowKids[i].sel} <> ${flowKids[j].sel}`,
            ix: hit.ix,
            iy: hit.iy,
          });
        }
      }
    }
  }

  // Optional rendered visible/collapsed factual text extraction (Shadow-DOM + computed-style aware).
  let renderedVisibleText = '';
  let renderedCollapsedText = '';
  if (collectRenderedText && document.body) {
    const visParts = [];
    const colParts = [];
    const isNodeHiddenComputed = (el) => {
      if (!el || el.nodeType !== 1) return false;
      if (isOwnHidden(el)) return true;
      const cs = getComputedStyle(el);
      if (isZeroScaleTransform(cs) || isVisuallyClipped(cs)) return true;
      const opVal = parseFloat(cs.opacity);
      if (Number.isFinite(opVal) && opVal < 0.05) return true;
      if ((el.tagName || '').toLowerCase() === 'dialog' && !el.hasAttribute('open')) return true;
      return false;
    };
    const isTextTiny = (parentEl) => {
      if (!parentEl || parentEl.nodeType !== 1) return false;
      const fs = parseFloat(getComputedStyle(parentEl).fontSize);
      return Number.isFinite(fs) && fs < 1.0;
    };
    const wrapFence = (raw) => {
      const m = raw.match(/`+/g);
      let maxLen = 2;
      if (m) {
        for (const s of m) if (s.length > maxLen) maxLen = s.length;
      }
      const f = '`'.repeat(Math.max(3, maxLen + 1));
      return `\n${f}\n${raw}\n${f}\n`;
    };
    const collectCode = (node, wantHidden) => {
      let s = '';
      const walkC = (cur, hid) => {
        if (!cur) return;
        if (cur.nodeType === 3) {
          if (wantHidden === (hid || isTextTiny(cur.parentElement))) {
            if (cur.nodeValue) s += cur.nodeValue;
          }
          return;
        }
        if (cur.nodeType !== 1) return;
        const ct = cur.tagName.toLowerCase();
        if (cur !== node && NON_PROSE_TEXT_TAGS.has(ct)) return;
        const nh = hid || (cur !== node && isNodeHiddenComputed(cur));
        if (ct === 'br') {
          if (wantHidden === nh) s += '\n';
          return;
        }
        if (cur !== node && ct === 'details' && !cur.hasAttribute('open')) {
          let seenSum = false;
          for (const ch of cur.childNodes) {
            if (!seenSum && ch.nodeType === 1 && ch.tagName.toLowerCase() === 'summary') {
              seenSum = true;
              walkC(ch, nh);
            } else {
              walkC(ch, true);
            }
          }
          return;
        }
        for (const ch of cur.childNodes) walkC(ch, nh);
      };
      walkC(node, false);
      return s;
    };
    const walkFacts = (node, inHid, outVis, outCol) => {
      if (!node) return;
      if (node.nodeType === 3) {
        const tiny = isTextTiny(node.parentElement);
        if (node.nodeValue) {
          if (inHid || tiny) outCol.push(node.nodeValue);
          else outVis.push(node.nodeValue);
        }
        return;
      }
      if (node.nodeType !== 1) return;
      const t = node.tagName.toLowerCase();
      if (NON_PROSE_TEXT_TAGS.has(t)) return;
      const nowHid = inHid || isNodeHiddenComputed(node);
      if (t === 'br') {
        (nowHid ? outCol : outVis).push('\n');
        return;
      }
      if (t === 'pre') {
        if (nowHid) {
          const allRaw = (collectCode(node, false) + '\n' + collectCode(node, true)).trim();
          if (allRaw) outCol.push(wrapFence(allRaw));
        } else {
          const vr = collectCode(node, false).trim();
          const hr = collectCode(node, true).trim();
          if (vr) outVis.push(wrapFence(vr));
          if (hr) outCol.push(wrapFence(hr));
        }
        return;
      }
      if (t === 'code' || t === 'kbd' || t === 'samp') {
        if (nowHid) {
          const rc = (collectCode(node, false) + ' ' + collectCode(node, true)).replace(/[`\r\n]+/g, ' ').replace(/\s+/g, ' ').trim();
          if (rc) outCol.push(` \`${rc}\` `);
        } else {
          const vc = collectCode(node, false).replace(/[`\r\n]+/g, ' ').replace(/\s+/g, ' ').trim();
          const hc = collectCode(node, true).replace(/[`\r\n]+/g, ' ').replace(/\s+/g, ' ').trim();
          if (vc) outVis.push(` \`${vc}\` `);
          if (hc) outCol.push(` \`${hc}\` `);
        }
        return;
      }
      if (t === 'details' && !node.hasAttribute('open')) {
        let seenSum = false;
        for (const ch of node.childNodes) {
          if (!seenSum && ch.nodeType === 1 && ch.tagName.toLowerCase() === 'summary') {
            seenSum = true;
            walkFacts(ch, nowHid, outVis, outCol);
          } else {
            walkFacts(ch, true, outVis, outCol);
          }
        }
        return;
      }
      if (t === 'a') {
        const aVis = [];
        const aCol = [];
        if (node.shadowRoot) {
          for (const ch of node.shadowRoot.childNodes) walkFacts(ch, nowHid, aVis, aCol);
        }
        for (const ch of node.childNodes) walkFacts(ch, nowHid, aVis, aCol);
        const visTxt = aVis.join('');
        const colTxt = aCol.join('');
        outVis.push(visTxt);
        outCol.push(colTxt);
        const href = (node.getAttribute('href') || '').trim();
        if (/^https?:\/\//i.test(href)) {
          const needle = href.replace(/\/+$/, '');
          if (nowHid) {
            if (!colTxt.includes(needle)) outCol.push(` (${href}) `);
          } else {
            if (!visTxt.includes(needle)) outVis.push(` (${href}) `);
          }
        }
        return;
      }
      const isBlk = BLOCK_SEP_TAGS.has(t);
      if (isBlk) {
        (nowHid ? outCol : outVis).push('\n');
      }
      if (node.shadowRoot) {
        for (const ch of node.shadowRoot.childNodes) walkFacts(ch, nowHid, outVis, outCol);
      }
      for (const ch of node.childNodes) walkFacts(ch, nowHid, outVis, outCol);
      if (isBlk) {
        (nowHid ? outCol : outVis).push('\n');
      }
    };
    walkFacts(document.body, false, visParts, colParts);
    const normLines = (arr) => arr.join('').split(/\r?\n/).map((ln) => ln.replace(/[ \t]+/g, ' ').trim()).filter(Boolean).join('\n');
    renderedVisibleText = normLines(visParts);
    renderedCollapsedText = normLines(colParts);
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
    rtlNegBleed,
    cloaked: cloaked.slice(0, 15),
    lowAlphaCandidates,
    clipped: clipped.slice(0, 15),
    hOverflows: hOverflows.slice(0, 15),
    overlaps,
    unlabelledClickables: unlabelledClickables.slice(0, 15),
    brokenImages: brokenImages.slice(0, 15),
    distortedImages,
    contrastPairs,
    renderedDebugLeaks,
    renderedVisibleText,
    renderedCollapsedText,
    mobile: checkMobile ? {
      cls: Math.round(clsVal * 10000) / 10000,
      tapSmall,
      tapOverlaps,
    } : null,
    rtl: hasRtl ? {
      clipped: rtlClipped,
      overflows: rtlOverflows,
      misaligned: rtlMisaligned,
      bidiUnisolated: rtlBidiUnisolated,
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

_DEMOTED_RECHECK_JS = r"""
(demotedTokens) => {
  if (!Array.isArray(demotedTokens) || demotedTokens.length === 0) return [];
  const escapeRe = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const rxList = demotedTokens
    .map((t) => String(t || '').trim())
    .filter(Boolean)
    .map((tok) => new RegExp(`(?<![A-Za-z0-9._-])${tok.split(/\s+/).map(escapeRe).join('\\s+')}(?![A-Za-z0-9_-]|\\.[A-Za-z0-9])`));
  if (!rxList.length) return [];
  const hits = [];
  const seen = new Set();
  const SKIP = new Set(['script', 'style', 'template', 'noscript', 'svg', 'head', 'defs']);
  const parentOf = (el) => {
    if (!el) return null;
    if (el.parentElement) return el.parentElement;
    const root = el.getRootNode ? el.getRootNode() : null;
    return (root && root.host) ? root.host : null;
  };
  const localSelector = (el) => {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return `#${el.id}`;
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && parts.length < 4) {
      const tag = cur.tagName.toLowerCase();
      if (tag === 'html' || tag === 'body') { parts.unshift(tag); break; }
      if (cur.id) { parts.unshift(`#${cur.id}`); break; }
      let seg = tag;
      const clsList = (cur.className && typeof cur.className === 'string') ? cur.className.trim().split(/\s+/).filter(Boolean).slice(0, 2) : [];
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
  const isZeroScale = (cs) => {
    const scRaw = String(cs.scale || '').trim().toLowerCase();
    if (scRaw && scRaw !== 'none') {
      const p = scRaw.split(/\s+/).filter(Boolean);
      const parseSc = (s) => s.endsWith('%') ? parseFloat(s.slice(0, -1)) / 100 : parseFloat(s);
      const sx = p.length >= 1 ? parseSc(p[0]) : 1;
      const sy = p.length >= 2 ? parseSc(p[1]) : sx;
      if ((Number.isFinite(sx) && Math.abs(sx) < 1e-4) || (Number.isFinite(sy) && Math.abs(sy) < 1e-4)) return true;
    }
    const raw = String(cs.transform || '').trim().toLowerCase();
    const m2 = raw.match(/^matrix\(\s*([^)]+)\)$/);
    if (m2) {
      const n = m2[1].split(',').map((s) => parseFloat(s.trim()));
      if (n.length >= 4 && n.every(Number.isFinite)) {
        if (Math.hypot(n[0], n[1]) < 1e-4 || Math.hypot(n[2], n[3]) < 1e-4 || Math.abs(n[0] * n[3] - n[1] * n[2]) < 1e-5) return true;
      }
    }
    const m3 = raw.match(/^matrix3d\(\s*([^)]+)\)$/);
    if (m3) {
      const n = m3[1].split(',').map((s) => parseFloat(s.trim()));
      if (n.length === 16 && n.every(Number.isFinite)) {
        const cx = n[1] * n[6] - n[2] * n[5];
        const cy = n[2] * n[4] - n[0] * n[6];
        const cz = n[0] * n[5] - n[1] * n[4];
        if (Math.hypot(n[0], n[1], n[2]) < 1e-4 || Math.hypot(n[4], n[5], n[6]) < 1e-4 || Math.hypot(cx, cy, cz) < 1e-5) return true;
      }
    }
    return false;
  };
  const isVisuallyClipped = (cs) => {
    const clip = String(cs.clip || '').trim();
    if (/^rect\(\s*0(?:px)?\s*,\s*0(?:px)?\s*,\s*0(?:px)?\s*,\s*0(?:px)?\s*\)$/i.test(clip)) return true;
    const cp = String(cs.clipPath || '').trim().toLowerCase();
    const mi = cp.match(/^inset\(([^)]+)\)/);
    if (mi) {
      const args = mi[1].split(/\s+round\s+/)[0].trim().split(/\s+/).filter(Boolean);
      const pct = (s) => { const m = String(s || '').match(/^(-?\d+(?:\.\d+)?)%$/); return m ? parseFloat(m[1]) : 0; };
      const t = args.length >= 1 ? pct(args[0]) : 0;
      const r = args.length >= 2 ? pct(args[1]) : t;
      const b = args.length >= 3 ? pct(args[2]) : t;
      const l = args.length >= 4 ? pct(args[3]) : r;
      if ((t + b) >= 100 || (l + r) >= 100) return true;
    }
    if (/^circle\(\s*0(?:\.0+)?(?:px|%)?(?:\s|\)|$)/.test(cp)) return true;
    const w = parseFloat(cs.width), h = parseFloat(cs.height);
    const ov = String(cs.overflow || '').toLowerCase();
    return (!Number.isNaN(w) && !Number.isNaN(h) && w <= 1 && h <= 1 && (ov === 'hidden' || ov === 'clip'));
  };
  const isHiddenSelf = (el) => {
    if (el.hasAttribute('hidden') || el.hasAttribute('inert')) return true;
    if (String(el.getAttribute('aria-hidden') || '').trim().toLowerCase() === 'true') return true;
    const tag = el.tagName.toLowerCase();
    if (tag === 'details' && !el.hasAttribute('open')) return true;
    if (tag === 'dialog' && !el.hasAttribute('open')) return true;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return true;
    if (isZeroScale(cs) || isVisuallyClipped(cs)) return true;
    const op = parseFloat(cs.opacity);
    if (Number.isFinite(op) && op < 0.05) return true;
    const fs = parseFloat(cs.fontSize);
    if (Number.isFinite(fs) && fs < 1.0 && Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.nodeValue && n.nodeValue.trim())) return true;
    return false;
  };
  const hasFlaggedAncestor = (el) => {
    let cur = parentOf(el);
    let g = 0;
    while (cur && g < 60) {
      if (seen.has(cur)) return true;
      cur = parentOf(cur);
      g++;
    }
    return false;
  };
  const walk = (root) => {
    const kids = root.children || [];
    for (const el of kids) {
      if (!el || el.nodeType !== 1) continue;
      const tag = el.tagName.toLowerCase();
      if (SKIP.has(tag)) continue;
      if (isHiddenSelf(el) && !hasFlaggedAncestor(el)) {
        let txt = (el.textContent || '').replace(/\s+/g, ' ').trim();
        if (tag === 'details') {
          const sum = Array.from(el.children).find((c) => c.tagName && c.tagName.toLowerCase() === 'summary');
          if (sum) {
            const sumTxt = (sum.textContent || '').replace(/\s+/g, ' ').trim();
            if (sumTxt && txt.startsWith(sumTxt)) txt = txt.slice(sumTxt.length).trim();
          }
        }
        if (txt && rxList.some((re) => re.test(txt))) {
          seen.add(el);
          hits.push({
            tag,
            kind: 'demoted_baseline_fact',
            opacity: 0,
            fontSize: 0,
            words: txt.split(' ').length,
            selector: cssSelector(el),
            text: txt.slice(0, 60),
          });
          continue;
        }
      }
      if (el.shadowRoot) walk(el.shadowRoot);
      walk(el);
    }
  };
  if (document.body) walk(document.body);
  return hits.slice(0, 15);
}
"""

_INTERACTIVE_COLLECT_JS = r"""
(maxSteps) => {
  const skipRe = /\b(delete|remove|logout|log out|sign out|reset|destroy|drop|wipe)\b/i;
  const sel = '[role="tab"], details > summary, [aria-expanded], [data-tab], [aria-controls], button:not([disabled])';
  const els = Array.from(document.querySelectorAll(sel));
  const out = [];
  const seen = new Set();
  // Clear stale markers from earlier runs on the same DOM.
  for (const old of document.querySelectorAll('[data-domguard-step]')) {
    old.removeAttribute('data-domguard-step');
  }
  let stepId = 0;
  for (let i = 0; i < els.length && out.length < maxSteps; i++) {
    const el = els[i];
    if (seen.has(el)) continue;
    const tag = el.tagName.toLowerCase();
    // Skip HTML5 implicit or explicit submit buttons (<form><button> lacks [type="submit"]).
    if (tag === 'button' && (el.type || '').toLowerCase() === 'submit') continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse' || parseFloat(cs.opacity) < 0.05) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    const combinedName = [
      el.innerText || '',
      el.getAttribute('aria-label') || '',
      el.getAttribute('title') || '',
    ].join(' ').replace(/\s+/g, ' ').trim();
    const fullName = combinedName || el.tagName;
    if (skipRe.test(fullName)) continue;
    seen.add(el);
    stepId += 1;
    el.setAttribute('data-domguard-step', String(stepId));
    out.push({ stepId, label: (fullName.slice(0, 32)) || `ctrl_${stepId}` });
  }
  return { items: out };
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
        const hitModal = hit.closest ? hit.closest('dialog[open], [role="dialog"], .modal') : null;
        if (hitModal && hitModal !== dlg) continue;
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

_STRESS_RTL_APPLY_JS = r"""
() => {
  const SKIP_SUBTREE_TAGS = new Set([
    'input', 'textarea', 'select', 'option', 'optgroup', 'script', 'style',
    'code', 'pre', 'kbd', 'samp', 'svg', 'noscript', 'template', 'iframe',
    'canvas', 'video', 'audio', 'math', 'head', 'defs',
  ]);
  const RTL_SCRIPT_RE = /[\u0590-\u05FF\u0600-\u06FF\u0750-\u077F]/;
  const PURE_NUM_RE = /^[\d\u0660-\u0669.,٫٬%٪\s]+$/;
  const HAS_ALNUM_RE = /[\p{L}\p{N}]/u;
  const PRICE_HINT_RE = /price|amount|cost|total|fee|currency|salary/i;
  const PRICE_TEXT_RE = /(?:[$€£¥]|EGP|USD|EUR|GBP|SAR|AED|ج\.م|جنيه)/i;
  const EMAIL_HINT_RE = /email|mail|sku|slug|url|handle/i;
  const PHONE_HINT_RE = /phone|tel|order|track|support|contact|ref/i;
  const BADGE_HINT_RE = /badge|tag|chip|pill|status/i;

  const FIXTURE_HEADING = 'سَمَّاعَات لَاسِلْكِيَّة احترافية iPhone 16 Pro Max 256GB إصدار محدود للشركات والمكاتب';
  const FIXTURE_PRICE = 'السعر الإجمالي: 1,249.50 EGP ($24.99) شامل الضريبة';
  const FIXTURE_PRICE_CELL = '1,249.50 EGP ($24.99)';
  const FIXTURE_EMAIL = 'support.enterprise.orders@mellow-example.invalid';
  const FIXTURE_PHONE_ORDER = 'للدعم: +20 100 123 4567 | طلب #ORD-2026-00942';
  const FIXTURE_CONTROL = 'تأكيد طلب #ORD-2026-00942';
  const FIXTURE_BADGE = 'إصدار محدود Pro Max 256GB';
  const FIXTURE_TABLE_CELL = 'باقة الشركات iPhone 16 Pro Max 256GB';
  const FIXTURE_BODY_CYCLE = [
    'للدَّعْمِ: +20 100 123 4567 | طَلَب #ORD-2026-00942 | support.enterprise.orders@mellow-example.invalid',
    'أُفُقٌ وَإِشْرَاقَةٌ: تَجْرِبَةُ التَّشْكِيلِ العَرَبِيِّ الكَامِلِ لِقِيَاسِ ارْتِفَاعِ الأَسْطُرِ وَمَنْعِ قَصِّ الحُرُوفِ العُلْيَا وَالسُّفْلَى',
    'السعر الإجمالي: 1,249.50 EGP ($24.99) شامل الضريبة',
  ];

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
      if (tag === 'html' || tag === 'body') { parts.unshift(tag); break; }
      if (cur.id) { parts.unshift(`#${cur.id}`); break; }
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

  const isSkippedSubtree = (el) => {
    let cur = el;
    let guard = 0;
    while (cur && cur.nodeType === 1 && guard < 60) {
      const t = (cur.tagName || '').toLowerCase();
      if (SKIP_SUBTREE_TAGS.has(t)) return true;
      if (typeof SVGElement !== 'undefined' && cur instanceof SVGElement) return true;
      if (cur.isContentEditable) return true;
      if (cur.hasAttribute('contenteditable') && String(cur.getAttribute('contenteditable')).toLowerCase() !== 'false') return true;
      if ((t === 'details' || t === 'dialog') && !cur.hasAttribute('open')) return true;
      if (cur.hasAttribute('hidden') || cur.hasAttribute('inert')) return true;
      if (String(cur.getAttribute('aria-hidden') || '').trim().toLowerCase() === 'true') return true;
      const cls = (cur.className && typeof cur.className === 'string') ? cur.className : '';
      if (/\bsr-only\b|\bvisually-hidden\b|\bscreen-reader-text\b/.test(cls)) return true;
      cur = parentOf(cur);
      guard++;
    }
    return false;
  };

  const isVisiblyShown = (el) => {
    let op = 1.0;
    let cur = el;
    let guard = 0;
    while (cur && cur.nodeType === 1 && guard < 60) {
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
      const v = parseFloat(cs.opacity);
      if (Number.isFinite(v)) op *= v;
      cur = parentOf(cur);
      guard++;
    }
    if (op < 0.05) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };

  const inRtlSubtree = (el, origText) => {
    const cs = getComputedStyle(el);
    if ((cs.direction || '').toLowerCase() === 'rtl') return true;
    if (RTL_SCRIPT_RE.test(origText)) return true;
    const tag = (el.tagName || '').toLowerCase();
    const dirAttr = String(el.getAttribute('dir') || '').trim().toLowerCase();
    if (tag === 'bdi' || dirAttr === 'ltr' || dirAttr === 'auto') {
      let anc = parentOf(el);
      let guard = 0;
      while (anc && anc.nodeType === 1 && guard < 20) {
        const acs = getComputedStyle(anc);
        if ((acs.direction || '').toLowerCase() === 'rtl') return true;
        if (!String(acs.display || '').startsWith('inline')) break;
        anc = parentOf(anc);
        guard++;
      }
    }
    return false;
  };

  const isLeafElement = (el) => {
    for (const ch of el.children) {
      const ct = (ch.tagName || '').toLowerCase();
      if (ct !== 'br') return false;
    }
    return true;
  };

  const pickIsolatedLtrValue = (hint, orig) => {
    if (PHONE_HINT_RE.test(hint) || /\+\d/.test(orig)) return '+20 100 123 4567';
    if (PRICE_HINT_RE.test(hint) || PRICE_TEXT_RE.test(orig)) return '1,249.50 EGP ($24.99)';
    if (EMAIL_HINT_RE.test(hint) || /@/.test(orig)) return FIXTURE_EMAIL;
    if (/#/.test(orig) || /\b(?:ORD|INV|TRK|SKU|REF)-/i.test(orig)) return '#ORD-2026-00942';
    return 'iPhone 16 Pro Max 256GB';
  };

  const all = [];
  const collectAll = (root) => {
    const children = root.children;
    if (!children) return;
    for (const el of children) {
      if (!el || el.nodeType !== 1) continue;
      if (typeof SVGElement !== 'undefined' && el instanceof SVGElement) continue;
      const t = (el.tagName || '').toLowerCase();
      if (SKIP_SUBTREE_TAGS.has(t)) continue;
      all.push(el);
      if (el.shadowRoot) collectAll(el.shadowRoot);
      collectAll(el);
    }
  };
  if (document.body) collectAll(document.body);

  const backup = [];
  const slots = [];
  let bodyIdx = 0;

  for (const el of all) {
    if (backup.length >= 120) break;
    if (!isLeafElement(el)) continue;
    if (isSkippedSubtree(el)) continue;
    if (!isVisiblyShown(el)) continue;

    let targetNode = null;
    let maxLen = 0;
    for (const n of el.childNodes) {
      if (n.nodeType !== 3) continue;
      const txt = (n.nodeValue || '').trim();
      if (txt.length > maxLen) {
        maxLen = txt.length;
        targetNode = n;
      }
    }
    if (!targetNode) continue;
    const rawVal = targetNode.nodeValue || '';
    const orig = rawVal.trim();
    if (!orig || !HAS_ALNUM_RE.test(orig) || PURE_NUM_RE.test(orig)) continue;
    if (!inRtlSubtree(el, orig)) continue;

    const tag = (el.tagName || '').toLowerCase();
    const cls = (el.className && typeof el.className === 'string') ? el.className : '';
    const hint = `${el.id || ''} ${cls}`;
    const dirAttr = String(el.getAttribute('dir') || '').trim().toLowerCase();
    const roleAttr = String(el.getAttribute('role') || '').trim().toLowerCase();
    const inTableCell = Boolean(closestAny(el, 'td, th'));

    let role = 'body';
    let replacement = '';
    if (tag === 'bdi' || dirAttr === 'ltr') {
      role = 'isolated_ltr';
      replacement = pickIsolatedLtrValue(hint, orig);
    } else if (/^h[1-4]$/.test(tag) || roleAttr === 'heading') {
      role = 'heading';
      replacement = FIXTURE_HEADING;
    } else if (PRICE_HINT_RE.test(hint) || PRICE_TEXT_RE.test(orig)) {
      role = 'price';
      replacement = inTableCell ? FIXTURE_PRICE_CELL : FIXTURE_PRICE;
    } else if (EMAIL_HINT_RE.test(hint) || /@/.test(orig)) {
      role = 'email';
      replacement = FIXTURE_EMAIL;
    } else if (PHONE_HINT_RE.test(hint) || orig.includes('+') || orig.includes('#')) {
      role = 'phone_order';
      replacement = FIXTURE_PHONE_ORDER;
    } else if (closestAny(el, 'button, a, [role="button"], [role="tab"], summary')) {
      role = 'control';
      replacement = FIXTURE_CONTROL;
    } else if (BADGE_HINT_RE.test(hint)) {
      role = 'badge';
      replacement = FIXTURE_BADGE;
    } else if (inTableCell) {
      role = 'table_cell';
      replacement = FIXTURE_TABLE_CELL;
    } else {
      role = 'body';
      replacement = FIXTURE_BODY_CYCLE[bodyIdx % FIXTURE_BODY_CYCLE.length];
      bodyIdx += 1;
    }

    backup.push({ node: targetNode, original: rawVal });
    targetNode.nodeValue = replacement;
    slots.push({
      selector: cssSelector(el),
      role,
      before: orig.slice(0, 60),
      after: replacement.slice(0, 60),
    });
  }

  window.__domguardStressRtlBackup = backup;
  return { applied: backup.length > 0, swappedCount: backup.length, slots };
}
"""

_STRESS_RTL_RESTORE_JS = r"""
() => {
  const backup = Array.isArray(window.__domguardStressRtlBackup) ? window.__domguardStressRtlBackup : [];
  let restoredCount = 0;
  for (let i = backup.length - 1; i >= 0; i--) {
    const entry = backup[i];
    if (entry && entry.node) {
      entry.node.nodeValue = entry.original;
      restoredCount += 1;
    }
  }
  delete window.__domguardStressRtlBackup;
  return { restoredCount };
}
"""
