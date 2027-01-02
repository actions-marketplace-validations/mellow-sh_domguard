"""Injected Chromium JavaScript probes for domguard v0.3.0 RTL, stability, and interaction checks."""

from __future__ import annotations

_V03_ZERO_GOLDEN_JS = r"""
(opts) => {
  const cfg = opts || {};
  const checkRtl = cfg.checkRtl !== undefined ? Boolean(cfg.checkRtl) : true;
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const PRUNE_SUBTREE_TAGS = new Set(['svg', 'script', 'style', 'noscript', 'template', 'head', 'defs']);
  const RTL_SCRIPT_FULL_RE = /[\u0590-\u05FF\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]/;
  const STUCK_TAGS = new Set(['section', 'article', 'main', 'div', 'header', 'footer', 'aside', 'figure', 'ul', 'ol', 'form']);
  const STUCK_SKIP_ROLES = new Set(['dialog', 'alertdialog', 'tooltip', 'menu', 'listbox', 'tabpanel']);
  const STUCK_CLASS_RE = /\b(?:modal|drawer|popover|tooltip|dropdown|tab[-_]?panel|accordion[-_]?panel)\b/i;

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
      if (el.shadowRoot) collectAll(el.shadowRoot);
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

  const isDisplayedAndVisible = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (
        cur.hasAttribute('hidden') ||
        cur.hasAttribute('inert') ||
        String(cur.getAttribute('aria-hidden') || '').trim().toLowerCase() === 'true'
      ) {
        return false;
      }
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
      cur = parentOf(cur);
    }
    return true;
  };

  const effectiveOpacity = (el) => {
    let op = 1.0;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const v = parseFloat(getComputedStyle(cur).opacity);
      if (Number.isFinite(v)) op *= v;
      cur = parentOf(cur);
    }
    return op;
  };

  const isZeroScaleTransform = (cs) => {
    if (!cs) return false;
    const scRaw = String(cs.scale || '').trim().toLowerCase();
    if (scRaw && scRaw !== 'none') {
      const scParts = scRaw.split(/\s+/).filter(Boolean);
      const parseSc = (s) => (s.endsWith('%') ? parseFloat(s.slice(0, -1)) / 100 : parseFloat(s));
      const sx = scParts.length >= 1 ? parseSc(scParts[0]) : 1;
      const sy = scParts.length >= 2 ? parseSc(scParts[1]) : sx;
      if ((Number.isFinite(sx) && Math.abs(sx) < 1e-4) || (Number.isFinite(sy) && Math.abs(sy) < 1e-4)) return true;
    }
    const raw = String(cs.transform || '').trim().toLowerCase();
    if (!raw || raw === 'none') return false;
    const m2 = raw.match(/^matrix\(\s*([^)]+)\)$/);
    if (m2) {
      const nums = m2[1].split(',').map((s) => parseFloat(s.trim()));
      if (nums.length >= 4 && nums.every(Number.isFinite)) {
        if (Math.hypot(nums[0], nums[1]) < 1e-4 || Math.hypot(nums[2], nums[3]) < 1e-4 || Math.abs(nums[0] * nums[3] - nums[1] * nums[2]) < 1e-5) return true;
      }
    }
    const m3 = raw.match(/^matrix3d\(\s*([^)]+)\)$/);
    if (m3) {
      const nums = m3[1].split(',').map((s) => parseFloat(s.trim()));
      if (nums.length === 16 && nums.every(Number.isFinite)) {
        const cx = nums[1] * nums[6] - nums[2] * nums[5];
        const cy = nums[2] * nums[4] - nums[0] * nums[6];
        const cz = nums[0] * nums[5] - nums[1] * nums[4];
        if (Math.hypot(nums[0], nums[1], nums[2]) < 1e-4 || Math.hypot(nums[4], nums[5], nums[6]) < 1e-4 || Math.hypot(cx, cy, cz) < 1e-5) return true;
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

  const isVisuallyClipped = (cs) => {
    const clip = String((cs && cs.clip) || '').trim();
    if (/^rect\(\s*0(?:px)?\s*,\s*0(?:px)?\s*,\s*0(?:px)?\s*,\s*0(?:px)?\s*\)$/i.test(clip)) return true;
    if (isClipPathCollapsed(cs)) return true;
    const w = parseFloat(cs.width);
    const h = parseFloat(cs.height);
    if (!Number.isNaN(w) && !Number.isNaN(h) && w <= 1 && h <= 1) {
      const ov = String(cs.overflow || '').toLowerCase();
      const ovX = String(cs.overflowX || ov).toLowerCase();
      const ovY = String(cs.overflowY || ov).toLowerCase();
      if (ov === 'hidden' || ov === 'clip' || ((ovX === 'hidden' || ovX === 'clip') && (ovY === 'hidden' || ovY === 'clip'))) {
        return true;
      }
    }
    return false;
  };

  const hasSrOnlyAncestor = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const cls = (cur.className && typeof cur.className === 'string') ? cur.className : '';
      if (/\bsr-only\b|\bvisually-hidden\b|\bscreen-reader-text\b/.test(cls)) return true;
      if (isVisuallyClipped(getComputedStyle(cur))) return true;
      cur = parentOf(cur);
    }
    return false;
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

  const hasDirectText = (el) => {
    for (const n of el.childNodes) {
      if (n.nodeType === 3 && n.textContent && n.textContent.trim().length > 0) return true;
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

  const hasRunningAnimation = (el) => {
    try {
      if (typeof el.getAnimations === 'function') {
        return el.getAnimations().some((a) => a && a.playState === 'running');
      }
    } catch (_e) {}
    return false;
  };

  // Precompute IDs referenced by visible controls so interactive fade-out modals/dialogs are excluded.
  const triggerReferencedIds = new Set();
  for (const trig of all) {
    if (!isDisplayedAndVisible(trig)) continue;
    const ctrl = (trig.getAttribute('aria-controls') || '').trim();
    if (ctrl) {
      for (const tok of ctrl.split(/\s+/)) {
        if (tok) triggerReferencedIds.add(tok);
      }
    }
    for (const attr of ['popovertarget', 'data-target', 'data-bs-target', 'data-modal', 'data-dialog']) {
      const val = (trig.getAttribute(attr) || '').trim().replace(/^#/, '');
      if (val) triggerReferencedIds.add(val);
    }
  }

  const isTriggerControlledOrOverlay = (el) => {
    let cur = el;
    let guard = 0;
    while (cur && cur.nodeType === 1 && cur.tagName.toLowerCase() !== 'body' && guard < 20) {
      const t = cur.tagName.toLowerCase();
      if (t === 'dialog' || t === 'details' || t === 'template') return true;
      const role = (cur.getAttribute('role') || '').toLowerCase();
      if (STUCK_SKIP_ROLES.has(role)) return true;
      const cls = (cur.className && typeof cur.className === 'string') ? cur.className : '';
      if (STUCK_CLASS_RE.test(cls)) return true;
      if (cur.id && triggerReferencedIds.has(cur.id)) return true;
      cur = parentOf(cur);
      guard++;
    }
    return false;
  };

  const bodyText = (document.body ? document.body.innerText : '').slice(0, 200000);
  const hasRtl = checkRtl && (
    document.dir === 'rtl' ||
    document.documentElement.getAttribute('dir') === 'rtl' ||
    all.some((e) => e.getAttribute && e.getAttribute('dir') === 'rtl') ||
    RTL_SCRIPT_FULL_RE.test(bodyText)
  );

  const physicalTextAlign = [];
  const physicalBorderAsymmetry = [];
  const physicalPaddingAsymmetry = [];
  const viewportClip = [];
  const stuckOpacityZero = [];
  const flaggedStuck = new Set();

  for (const el of all) {
    const tag = (el.tagName || '').toLowerCase();
    if (tag === 'html' || tag === 'body') continue;
    if (!isDisplayedAndVisible(el)) continue;
    if (hasSrOnlyAncestor(el)) continue;

    const cs = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    const ownOpacity = parseFloat(cs.opacity);
    const effOp = effectiveOpacity(el);

    // STUCK_OPACITY_ZERO check runs before opacity === 0 skip.
    if (Number.isFinite(ownOpacity) && ownOpacity === 0 && STUCK_TAGS.has(tag) && stuckOpacityZero.length < 15) {
      let ancFlagged = false;
      let cur = parentOf(el);
      while (cur && cur.nodeType === 1) {
        if (flaggedStuck.has(cur)) {
          ancFlagged = true;
          break;
        }
        cur = parentOf(cur);
      }
      if (
        !ancFlagged &&
        !isZeroScaleTransform(cs) &&
        !isVisuallyClipped(cs) &&
        !hasRunningAnimation(el) &&
        !isTriggerControlledOrOverlay(el) &&
        rect.height >= 40 &&
        rect.width >= 40
      ) {
        const hasSubstantive = (
          ((el.textContent || '').trim().length >= 10) ||
          Boolean(el.querySelector('img, svg, canvas, video, table, form'))
        );
        if (hasSubstantive) {
          flaggedStuck.add(el);
          stuckOpacityZero.push({
            tag,
            selector: cssSelector(el),
            height: Math.round(rect.height),
            width: Math.round(rect.width),
            text: (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60),
          });
        }
      }
      continue;
    }

    if (ownOpacity === 0 || effOp === 0) continue;
    if (rect.width <= 0 || rect.height <= 0) continue;

    if (!hasRtl) continue;

    // Non-script-gated RTL_VIEWPORT_CLIP for visible fixed/absolute elements.
    const pos = (cs.position || '').toLowerCase();
    if ((pos === 'fixed' || pos === 'absolute') && viewportClip.length < 15) {
      const clsStr = (el.className && typeof el.className === 'string') ? el.className : '';
      const isOffscreenSkipLink = tag === 'a' && /\bskip[-_]?link\b/i.test(clsStr) && rect.right < 0;
      if (!isOffscreenSkipLink && rect.width < 0.9 * vw) {
        const visRect = getVisibleClippedRect(el, rect);
        if (!visRect.collapsed && (visRect.left < -0.5 || visRect.right > vw + 0.5)) {
          viewportClip.push({
            tag,
            pos,
            selector: cssSelector(el),
            left: Math.round(visRect.left * 10) / 10,
            right: Math.round(visRect.right * 10) / 10,
            vw,
            text: (el.innerText || '').trim().slice(0, 50),
          });
        }
      }
    }

    // Script-gated decoration rules: require computed direction === 'rtl' and Arabic/Hebrew Unicode.
    if ((cs.direction || '').toLowerCase() !== 'rtl') continue;

    const dTxt = hasDirectText(el) ? directText(el) : '';
    const isLeftAlign = (cs.textAlign || '').toLowerCase() === 'left';
    if (isLeftAlign && dTxt && RTL_SCRIPT_FULL_RE.test(dTxt) && physicalTextAlign.length < 15) {
      physicalTextAlign.push({
        tag,
        selector: cssSelector(el),
        text: dTxt.slice(0, 60),
      });
    }

    const fullText = (el.innerText || '').trim();
    if (!fullText || !RTL_SCRIPT_FULL_RE.test(fullText)) continue;

    const blw = parseFloat(cs.borderLeftWidth) || 0;
    const brw = parseFloat(cs.borderRightWidth) || 0;
    const bls = (cs.borderLeftStyle || 'none').toLowerCase();
    const brs = (cs.borderRightStyle || 'none').toLowerCase();
    const leftOnlyBorder = (blw > 0 && bls !== 'none' && bls !== 'hidden') && (brw === 0 || brs === 'none' || brs === 'hidden');
    if (leftOnlyBorder && physicalBorderAsymmetry.length < 15) {
      physicalBorderAsymmetry.push({
        tag,
        selector: cssSelector(el),
        borderLeft: Math.round(blw * 10) / 10,
        borderRight: Math.round(brw * 10) / 10,
        text: fullText.slice(0, 60),
      });
    }

    const padL = parseFloat(cs.paddingLeft) || 0;
    const padR = parseFloat(cs.paddingRight) || 0;
    if ((padL - padR) > 4.0 && (isLeftAlign || leftOnlyBorder) && physicalPaddingAsymmetry.length < 15) {
      physicalPaddingAsymmetry.push({
        tag,
        selector: cssSelector(el),
        padLeft: Math.round(padL * 10) / 10,
        padRight: Math.round(padR * 10) / 10,
        diff: Math.round((padL - padR) * 10) / 10,
        reason: isLeftAlign ? 'text-align:left' : 'left-only-border',
        text: fullText.slice(0, 60),
      });
    }
  }

  return {
    hasRtl,
    canvasColorScheme: String(getComputedStyle(document.documentElement).colorScheme || '').toLowerCase(),
    physicalTextAlign,
    physicalBorderAsymmetry,
    physicalPaddingAsymmetry,
    viewportClip,
    stuckOpacityZero,
  };
}
"""

_RTL_DIFF_JS = r"""
async () => {
  const SKIP_TAGS = new Set([
    'html', 'body', 'head', 'script', 'style', 'meta', 'link', 'title',
    'noscript', 'template', 'br', 'wbr', 'option', 'optgroup', 'col', 'colgroup',
  ]);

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

  const isInsideExplicitDirIsland = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const tag = cur.tagName.toLowerCase();
      if (tag === 'body' || tag === 'html') return false;
      if (cur.hasAttribute('dir')) return true;
      if (tag === 'bdi') return true;
      cur = cur.parentElement;
    }
    return false;
  };

  const isVisibleEl = (el, cs) => {
    if (!el.isConnected) return false;
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
    const op = parseFloat(cs.opacity);
    if (Number.isFinite(op) && op === 0) return false;
    const cls = (el.className && typeof el.className === 'string') ? el.className : '';
    if (/\bsr-only\b|\bvisually-hidden\b|\bscreen-reader-text\b/.test(cls)) return false;
    let cur = el.parentElement;
    while (cur && cur.nodeType === 1) {
      const pcs = getComputedStyle(cur);
      if (pcs.display === 'none' || pcs.visibility === 'hidden' || pcs.visibility === 'collapse') return false;
      const pop = parseFloat(pcs.opacity);
      if (Number.isFinite(pop) && pop === 0) return false;
      cur = cur.parentElement;
    }
    return true;
  };

  const flushLayout = async () => {
    void document.documentElement.offsetHeight;
    if (typeof requestAnimationFrame === 'function') {
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }
    void document.documentElement.offsetHeight;
  };

  const origHtmlDir = document.documentElement.getAttribute('dir');
  const origBodyDir = document.body ? document.body.getAttribute('dir') : null;
  const els = Array.from(document.querySelectorAll('*'));

  const measureAll = () => {
    const out = new Array(els.length);
    const docRect = document.documentElement.getBoundingClientRect();
    for (let i = 0; i < els.length; i++) {
      const el = els[i];
      if (!el || el.nodeType !== 1 || (typeof SVGElement !== 'undefined' && el instanceof SVGElement)) {
        out[i] = null;
        continue;
      }
      const tag = (el.tagName || '').toLowerCase();
      if (SKIP_TAGS.has(tag)) {
        out[i] = null;
        continue;
      }
      const cs = getComputedStyle(el);
      if (!isVisibleEl(el, cs)) {
        out[i] = null;
        continue;
      }
      const pos = (cs.position || 'static').toLowerCase();
      let pRect = null;
      if (pos === 'fixed') {
        pRect = docRect;
      } else if (pos === 'absolute') {
        const op = el.offsetParent || document.documentElement;
        pRect = op ? op.getBoundingClientRect() : docRect;
      } else if (el.parentElement) {
        pRect = el.parentElement.getBoundingClientRect();
      }
      const r = el.getBoundingClientRect();
      out[i] = {
        tag,
        display: (cs.display || '').toLowerCase(),
        pos,
        rect: { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height },
        pRect: pRect ? { left: pRect.left, right: pRect.right, width: pRect.width } : null,
      };
    }
    return out;
  };

  let ltr = [];
  let rtl = [];
  let restored = false;
  try {
    document.documentElement.setAttribute('dir', 'ltr');
    if (document.body && origBodyDir !== null) document.body.setAttribute('dir', 'ltr');
    await flushLayout();
    ltr = measureAll();

    document.documentElement.setAttribute('dir', 'rtl');
    if (document.body && origBodyDir !== null) document.body.setAttribute('dir', 'rtl');
    await flushLayout();
    rtl = measureAll();
  } finally {
    if (origHtmlDir === null) document.documentElement.removeAttribute('dir');
    else document.documentElement.setAttribute('dir', origHtmlDir);
    if (document.body) {
      if (origBodyDir === null) document.body.removeAttribute('dir');
      else document.body.setAttribute('dir', origBodyDir);
    }
    await flushLayout();
    restored = true;
  }

  let checkedCount = 0;
  const mismatches = [];
  for (let i = 0; i < els.length; i++) {
    const a = ltr[i];
    const b = rtl[i];
    if (!a || !b) continue;
    const el = els[i];
    if (isInsideExplicitDirIsland(el)) continue;
    // Skip computed display === 'inline' ONLY (keep inline-block, inline-flex, inline-grid, etc.).
    if (a.display === 'inline' || b.display === 'inline') continue;
    if (a.rect.width < 4 || a.rect.height < 4 || b.rect.width < 4 || b.rect.height < 4) continue;
    if (Math.abs(b.rect.width - a.rect.width) > 4.0) continue;
    if (!a.pRect || !b.pRect) continue;
    if (Math.abs(b.pRect.width - a.pRect.width) > 4.0) continue;

    checkedCount += 1;
    const ltrOffset = a.rect.left - a.pRect.left;
    const rtlOffset = b.pRect.right - b.rect.right;
    const mirrorErr = Math.abs(ltrOffset - rtlOffset);
    if (mirrorErr > 2.0 && mismatches.length < 20) {
      mismatches.push({
        selector: localSelector(el),
        tag: a.tag,
        pos: a.pos,
        ltrOffset: Math.round(ltrOffset * 100) / 100,
        rtlOffset: Math.round(rtlOffset * 100) / 100,
        mirrorErr: Math.round(mirrorErr * 100) / 100,
        text: (el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 50),
      });
    }
  }

  return {
    pairedCount: els.length,
    checkedCount,
    mismatches,
    restored,
  };
}
"""

_AGENT_STABILITY_SNAPSHOT_JS = r"""
() => {
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const vh = document.documentElement.clientHeight || window.innerHeight;
  const PRUNE_SUBTREE_TAGS = new Set(['svg', 'script', 'style', 'noscript', 'template', 'head', 'defs']);
  const INTERACTIVE_SEL = 'a[href], button, input:not([type="hidden"]), select, textarea, summary, [role="button"], [role="link"], [role="tab"], [role="menuitem"], [role="checkbox"], [role="radio"], [role="switch"], [tabindex]:not([tabindex="-1"])';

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

  const isVisible = (el) => {
    let op = 1.0;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (
        cur.hasAttribute('hidden') ||
        cur.hasAttribute('inert') ||
        String(cur.getAttribute('aria-hidden') || '').trim().toLowerCase() === 'true'
      ) {
        return false;
      }
      const cls = (cur.className && typeof cur.className === 'string') ? cur.className : '';
      if (/\bsr-only\b|\bvisually-hidden\b|\bscreen-reader-text\b/.test(cls)) return false;
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
      const v = parseFloat(cs.opacity);
      if (Number.isFinite(v)) op *= v;
      cur = parentOf(cur);
    }
    return op >= 0.05;
  };

  const hasActiveCssAnimation = (el) => {
    let cur = el;
    let guard = 0;
    while (cur && cur.nodeType === 1 && cur.tagName.toLowerCase() !== 'body' && guard < 20) {
      try {
        if (typeof cur.getAnimations === 'function' && cur.getAnimations().some((a) => a && a.playState === 'running')) {
          return true;
        }
      } catch (_e) {}
      cur = parentOf(cur);
      guard++;
    }
    return false;
  };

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
      if (el.shadowRoot) collectAll(el.shadowRoot);
      collectAll(el);
    }
  };
  if (document.body) collectAll(document.body);

  const targets = [];
  for (const el of all) {
    if (targets.length >= 20) break;
    let matches = false;
    try { matches = el.matches(INTERACTIVE_SEL); } catch (_e) {}
    if (!matches) continue;
    if (el.disabled || String(el.getAttribute('aria-disabled') || '').toLowerCase() === 'true') continue;
    const cs = getComputedStyle(el);
    if ((cs.pointerEvents || '').toLowerCase() === 'none') continue;
    if (!isVisible(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) continue;
    const cx0 = r.left + r.width / 2;
    const cy0 = r.top + r.height / 2;
    if (cx0 < 0 || cx0 >= vw || cy0 < 0 || cy0 >= vh) continue;
    if (hasActiveCssAnimation(el)) continue;
    targets.push({
      el,
      selector: cssSelector(el),
      tag: (el.tagName || '').toLowerCase(),
      text: (el.innerText || el.getAttribute('aria-label') || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 48),
      cx0,
      cy0,
    });
  }

  window.__domguardStabilityTargets = targets;
  return { snapshottedCount: targets.length };
}
"""

_AGENT_STABILITY_REPROBE_JS = r"""
() => {
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const vh = document.documentElement.clientHeight || window.innerHeight;
  const saved = Array.isArray(window.__domguardStabilityTargets) ? window.__domguardStabilityTargets : [];
  const drifted = [];
  const occluded = [];
  const detached = [];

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

  const isVisible = (el) => {
    let op = 1.0;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (
        cur.hasAttribute('hidden') ||
        cur.hasAttribute('inert') ||
        String(cur.getAttribute('aria-hidden') || '').trim().toLowerCase() === 'true'
      ) {
        return false;
      }
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
      const v = parseFloat(cs.opacity);
      if (Number.isFinite(v)) op *= v;
      cur = parentOf(cur);
    }
    return op >= 0.05;
  };

  const hitTopElement = (x, y, target) => {
    let hit = document.elementFromPoint(x, y);
    let guard = 0;
    while (hit && hit.shadowRoot && typeof hit.shadowRoot.elementFromPoint === 'function' && guard < 8) {
      if (hit === target || isSameOrAncestor(target, hit)) return hit;
      const inner = hit.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === hit) break;
      hit = inner;
      guard++;
    }
    return hit;
  };

  try {
    for (const item of saved) {
      const el = item.el;
      if (!el || !el.isConnected || !isVisible(el)) {
        detached.push({
          selector: item.selector,
          tag: item.tag,
          text: item.text,
          reason: (!el || !el.isConnected) ? 'disconnected' : 'hidden',
        });
        continue;
      }
      const rt = el.getBoundingClientRect();
      if (rt.width < 2 || rt.height < 2) {
        detached.push({
          selector: item.selector,
          tag: item.tag,
          text: item.text,
          reason: `collapsed(${Math.round(rt.width)}x${Math.round(rt.height)})`,
        });
        continue;
      }
      const cx0 = item.cx0;
      const cy0 = item.cy0;
      if (cx0 < rt.left || cx0 > rt.right || cy0 < rt.top || cy0 > rt.bottom) {
        const cxT = rt.left + rt.width / 2;
        const cyT = rt.top + rt.height / 2;
        drifted.push({
          selector: item.selector,
          tag: item.tag,
          text: item.text,
          dx: Math.round((cxT - cx0) * 10) / 10,
          dy: Math.round((cyT - cy0) * 10) / 10,
        });
        continue;
      }
      const cxT = rt.left + rt.width / 2;
      const cyT = rt.top + rt.height / 2;
      const moveDist = Math.hypot(cxT - cx0, cyT - cy0);
      if (moveDist < 2.0 && cxT >= 0 && cxT < vw && cyT >= 0 && cyT < vh) {
        const hit = hitTopElement(cxT, cyT, el);
        if (hit && hit !== el && !isSameOrAncestor(el, hit) && !isSameOrAncestor(hit, el)) {
          occluded.push({
            selector: item.selector,
            tag: item.tag,
            text: item.text,
            occluder: cssSelector(hit),
            moveDist: Math.round(moveDist * 100) / 100,
          });
        }
      }
    }
  } finally {
    delete window.__domguardStabilityTargets;
  }

  return {
    checkedCount: saved.length,
    drifted,
    occluded,
    detached,
  };
}
"""

_A11Y_INTERACTION_AUDIT_JS = r"""
() => {
  const PRUNE_SUBTREE_TAGS = new Set(['svg', 'script', 'style', 'noscript', 'template', 'head', 'defs']);
  const LABEL_SEL = 'a[href], button, [role="button"], [role="link"], [role="tab"], [role="menuitem"], [role="checkbox"], [role="radio"], [role="switch"], summary, input[type="button"], input[type="submit"], input[type="reset"]';
  const FOCUSABLE_DESC_SEL = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"]), [contenteditable]:not([contenteditable="false"])';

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

  const isVisible = (el) => {
    let op = 1.0;
    let cur = el;
    let child = null;
    while (cur && cur.nodeType === 1) {
      if (
        cur.hasAttribute('hidden') ||
        cur.hasAttribute('inert') ||
        String(cur.getAttribute('aria-hidden') || '').trim().toLowerCase() === 'true'
      ) {
        return false;
      }
      if ((cur.tagName || '').toLowerCase() === 'details' && !cur.hasAttribute('open') && child !== null) {
        if ((child.tagName || '').toLowerCase() !== 'summary') return false;
      }
      const cls = (cur.className && typeof cur.className === 'string') ? cur.className : '';
      if (/\bsr-only\b|\bvisually-hidden\b|\bscreen-reader-text\b/.test(cls)) return false;
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
      const v = parseFloat(cs.opacity);
      if (Number.isFinite(v)) op *= v;
      child = cur;
      cur = parentOf(cur);
    }
    if (op < 0.05) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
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

  const isLabeledByLargeLabel = (inputEl) => {
    const pLbl = closestAny(inputEl, 'label');
    if (pLbl && isVisible(pLbl)) {
      const lr = pLbl.getBoundingClientRect();
      if (lr.width >= 24 && lr.height >= 24) return true;
    }
    if (inputEl.id) {
      try {
        const refLbl = document.querySelector(`label[for="${CSS.escape(inputEl.id)}"]`);
        if (refLbl && isVisible(refLbl)) {
          const lr = refLbl.getBoundingClientRect();
          if (lr.width >= 24 && lr.height >= 24) return true;
        }
      } catch (_e) {}
    }
    return false;
  };

  const visibleLabelText = (el) => {
    const tag = (el.tagName || '').toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && (type === 'button' || type === 'submit' || type === 'reset')) {
      return String(el.getAttribute('value') || el.value || '').trim();
    }
    const chunks = [];
    const walk = (node) => {
      if (!node) return;
      if (node.nodeType === 3) {
        if (node.nodeValue) chunks.push(node.nodeValue);
        return;
      }
      if (node.nodeType !== 1) return;
      const t = (node.tagName || '').toLowerCase();
      if (PRUNE_SUBTREE_TAGS.has(t)) return;
      if (node.hasAttribute('hidden') || String(node.getAttribute('aria-hidden') || '').toLowerCase() === 'true') return;
      const cls = (node.className && typeof node.className === 'string') ? node.className : '';
      if (/\bsr-only\b|\bvisually-hidden\b|\bscreen-reader-text\b/.test(cls)) return;
      const cs = getComputedStyle(node);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return;
      const op = parseFloat(cs.opacity);
      if (Number.isFinite(op) && op < 0.05) return;
      for (const ch of node.childNodes) walk(ch);
    };
    walk(el);
    return chunks.join(' ').replace(/\s+/g, ' ').trim();
  };

  const normalizeLabel = (s) => (
    String(s || '')
      .normalize('NFKC')
      .toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, ' ')
      .trim()
  );

  const orderedTokenSubsequence = (needle, haystack) => {
    const nToks = needle.split(' ').filter(Boolean);
    const hToks = haystack.split(' ').filter(Boolean);
    let idx = 0;
    for (const nt of nToks) {
      let found = false;
      while (idx < hToks.length) {
        if (hToks[idx] === nt) {
          found = true;
          idx += 1;
          break;
        }
        idx += 1;
      }
      if (!found) return false;
    }
    return nToks.length > 0;
  };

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
      if (el.shadowRoot) collectAll(el.shadowRoot);
      collectAll(el);
    }
  };
  if (document.body) collectAll(document.body);

  const labelInName = [];
  const scrollRegionNoTabindex = [];
  const targetSizeSmall = [];
  const targets = [];

  for (const el of all) {
    const tag = (el.tagName || '').toLowerCase();
    if (!isVisible(el)) continue;
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();

    // LABEL_IN_NAME (WCAG 2.5.3)
    if (labelInName.length < 15) {
      let isLblEl = false;
      try { isLblEl = el.matches(LABEL_SEL); } catch (_e) {}
      if (isLblEl) {
        const ariaLbl = (el.getAttribute('aria-label') || '').trim();
        if (ariaLbl) {
          const visRaw = visibleLabelText(el);
          const visNorm = normalizeLabel(visRaw);
          const accNorm = normalizeLabel(ariaLbl);
          if (visNorm && /\p{L}{2,}/u.test(visNorm) && !accNorm.includes(visNorm) && !orderedTokenSubsequence(visNorm, accNorm)) {
            labelInName.push({
              tag,
              selector: cssSelector(el),
              visibleText: visRaw.slice(0, 60),
              ariaLabel: ariaLbl.slice(0, 60),
            });
          }
        }
      }
    }

    // SCROLL_REGION_NO_TABINDEX (WCAG 2.1.1)
    if (
      scrollRegionNoTabindex.length < 15 &&
      tag !== 'html' &&
      tag !== 'body' &&
      tag !== 'textarea' &&
      tag !== 'select' &&
      (cs.overflowY === 'auto' || cs.overflowY === 'scroll') &&
      el.clientHeight >= 20 &&
      el.scrollHeight > el.clientHeight + 4
    ) {
      const tiRaw = el.getAttribute('tabindex');
      const selfFocusable = tiRaw !== null && parseInt(tiRaw, 10) >= 0;
      let hasFocusableDesc = false;
      if (!selfFocusable) {
        const descs = el.querySelectorAll(FOCUSABLE_DESC_SEL);
        for (const d of descs) {
          if (isVisible(d)) {
            hasFocusableDesc = true;
            break;
          }
        }
      }
      if (!selfFocusable && !hasFocusableDesc) {
        scrollRegionNoTabindex.push({
          tag,
          selector: cssSelector(el),
          scrollH: Math.round(el.scrollHeight),
          clientH: Math.round(el.clientHeight),
          text: (el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 50),
        });
      }
    }

    // Collect interactive targets for TARGET_SIZE_SMALL (WCAG 2.5.8 with 24px spacing clearance)
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    const isInteractive = (
      (tag === 'a' && el.hasAttribute('href')) ||
      tag === 'button' ||
      (tag === 'input' && inputType !== 'hidden') ||
      tag === 'select' ||
      tag === 'textarea' ||
      tag === 'summary' ||
      ['button', 'tab', 'link', 'menuitem', 'checkbox', 'radio', 'switch'].includes((el.getAttribute('role') || '').toLowerCase())
    ) && !el.disabled && String(el.getAttribute('aria-disabled') || '').toLowerCase() !== 'true';
    if (isInteractive) {
      const isNativeCheckOrRadio = tag === 'input' && (inputType === 'checkbox' || inputType === 'radio');
      const isInlineProseLink = (
        tag === 'a' &&
        cs.display === 'inline' &&
        Boolean(closestAny(el, 'p, li, td, dd, blockquote')) &&
        parseFloat(cs.paddingTop) < 2 &&
        parseFloat(cs.paddingBottom) < 2 &&
        parseFloat(cs.borderTopWidth) < 1
      );
      if (!isInlineProseLink && r.width >= 4 && r.height >= 4) {
        targets.push({
          el,
          tag,
          selector: cssSelector(el),
          text: (el.innerText || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 40),
          rect: r,
          cx: r.left + r.width / 2,
          cy: r.top + r.height / 2,
          layerKey: getTapLayerKey(el),
          exemptSize: isNativeCheckOrRadio || isLabeledByLargeLabel(el),
        });
      }
    }
  }

  for (let i = 0; i < targets.length && targetSizeSmall.length < 15; i++) {
    const a = targets[i];
    if (a.exemptSize) continue;
    if (a.rect.width >= 24 && a.rect.height >= 24) continue;
    let lacksClearance = false;
    for (let j = 0; j < targets.length; j++) {
      if (i === j) continue;
      const b = targets[j];
      if (a.layerKey !== b.layerKey) continue;
      if (isSameOrAncestor(a.el, b.el) || isSameOrAncestor(b.el, a.el)) continue;
      const dx = Math.max(b.rect.left - a.cx, 0, a.cx - b.rect.right);
      const dy = Math.max(b.rect.top - a.cy, 0, a.cy - b.rect.bottom);
      const distRect = Math.hypot(dx, dy);
      const bSmall = b.rect.width < 24 || b.rect.height < 24;
      const centerDist = Math.hypot(a.cx - b.cx, a.cy - b.cy);
      if (distRect < 12.0 || (bSmall && centerDist < 24.0)) {
        lacksClearance = true;
        break;
      }
    }
    if (lacksClearance) {
      targetSizeSmall.push({
        tag: a.tag,
        selector: a.selector,
        w: Math.round(a.rect.width),
        h: Math.round(a.rect.height),
        text: a.text,
      });
    }
  }

  return {
    labelInName,
    scrollRegionNoTabindex,
    targetSizeSmall,
  };
}
"""

_SAFE_INTERACTION_COLLECT_JS = r"""
(maxSteps) => {
  const cap = Math.max(1, Math.min(12, parseInt(maxSteps, 10) || 12));
  const skipRe = /\b(?:delete|remove|logout|log\s*out|sign\s*out|pay|checkout|check\s*out|submit|buy|reset|send|destroy|drop|wipe)\b/i;

  for (const old of document.querySelectorAll('[data-domguard-safe-step]')) {
    old.removeAttribute('data-domguard-safe-step');
  }

  const isVisible = (el) => {
    let op = 1.0;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (
        cur.hasAttribute('hidden') ||
        cur.hasAttribute('inert') ||
        String(cur.getAttribute('aria-hidden') || '').trim().toLowerCase() === 'true'
      ) {
        return false;
      }
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
      const v = parseFloat(cs.opacity);
      if (Number.isFinite(v)) op *= v;
      cur = cur.parentElement;
    }
    if (op < 0.05) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 4 && r.height >= 4;
  };

  const isSafeDialogOpener = (el) => {
    if (el.hasAttribute('aria-haspopup') && String(el.getAttribute('aria-haspopup') || '').toLowerCase() === 'dialog') {
      return true;
    }
    for (const attr of ['popovertarget', 'data-modal', 'data-dialog']) {
      if (el.hasAttribute(attr)) return true;
    }
    const ctrl = (el.getAttribute('aria-controls') || '').trim();
    if (ctrl) {
      for (const id of ctrl.split(/\s+/)) {
        const target = id ? document.getElementById(id) : null;
        if (!target) continue;
        const tTag = (target.tagName || '').toLowerCase();
        const tRole = (target.getAttribute('role') || '').toLowerCase();
        if (tTag === 'dialog' || tRole === 'dialog' || tRole === 'alertdialog') return true;
      }
    }
    return false;
  };

  const buckets = [
    { kind: 'tab', els: Array.from(document.querySelectorAll('[role="tab"][aria-selected="false"]')) },
    { kind: 'summary', els: Array.from(document.querySelectorAll('details:not([open]) > summary')) },
    { kind: 'expandable', els: Array.from(document.querySelectorAll('[aria-expanded="false"]')) },
    {
      kind: 'dialog_opener',
      els: Array.from(document.querySelectorAll('[aria-haspopup="dialog"], [popovertarget], [data-modal], [data-dialog], button[aria-controls], [role="button"][aria-controls]')).filter(isSafeDialogOpener),
    },
  ];

  const seen = new Set();
  const items = [];
  let stepId = 0;

  for (const bucket of buckets) {
    for (const el of bucket.els) {
      if (items.length >= cap) break;
      if (seen.has(el)) continue;
      if (el.disabled || String(el.getAttribute('aria-disabled') || '').toLowerCase() === 'true') continue;
      const tag = (el.tagName || '').toLowerCase();
      const explicitType = (el.getAttribute('type') || '').toLowerCase();
      if (tag === 'button' && (explicitType === 'submit' || (!explicitType && Boolean(el.form)))) continue;
      if (!isVisible(el)) continue;
      const combinedName = [
        el.innerText || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('title') || '',
        el.getAttribute('value') || '',
        el.getAttribute('name') || '',
      ].join(' ').replace(/\s+/g, ' ').trim();
      if (combinedName && skipRe.test(combinedName)) continue;
      seen.add(el);
      stepId += 1;
      el.setAttribute('data-domguard-safe-step', String(stepId));
      items.push({
        stepId,
        kind: bucket.kind,
        label: (combinedName || `${bucket.kind}_${stepId}`).slice(0, 32),
      });
    }
    if (items.length >= cap) break;
  }

  return { items };
}
"""

_OPEN_DIALOGS_JS = r"""
() => {
  const modalEls = Array.from(document.querySelectorAll('dialog[open], [role="dialog"], [role="alertdialog"], .modal'));
  const openIds = [];
  const shortSel = (el) => {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return `#${el.id}`;
    const cls = (el.className && typeof el.className === 'string')
      ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).join('.')
      : '';
    return el.tagName.toLowerCase() + (cls ? '.' + cls : '');
  };
  for (let i = 0; i < modalEls.length; i++) {
    const dlg = modalEls[i];
    if (dlg.hasAttribute('hidden') || dlg.hasAttribute('inert')) continue;
    const cs = getComputedStyle(dlg);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') continue;
    const op = parseFloat(cs.opacity);
    if (Number.isFinite(op) && op < 0.05) continue;
    const r = dlg.getBoundingClientRect();
    if (r.width < 80 || r.height < 40) continue;
    openIds.push(`${i}:${shortSel(dlg)}`);
  }
  return openIds;
}
"""
