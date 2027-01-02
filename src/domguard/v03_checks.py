"""Python runners and finding emitters for domguard v0.3.1 checks."""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urlsplit

from domguard._dom_scripts import _DOM_AUDIT_JS, _MODAL_OCCLUSION_JS
from domguard._v03_scripts import (
    _A11Y_INTERACTION_AUDIT_JS,
    _AGENT_STABILITY_REPROBE_JS,
    _AGENT_STABILITY_SNAPSHOT_JS,
    _DEAD_INTERACTION_ARM_JS,
    _DEAD_INTERACTION_FINISH_JS,
    _EXTRACT_MEDIA_BREAKPOINTS_JS,
    _OPEN_DIALOGS_JS,
    _RTL_DIFF_JS,
    _SAFE_INTERACTION_COLLECT_JS,
    _WIDTH_SWEEP_PROBE_JS,
)
from domguard.types import Finding

_SWEEP_BASE_WIDTHS: tuple[int, ...] = (320, 480, 768, 1024, 1280, 1600, 1920)
_SWEEP_MIN_W = 240
_SWEEP_MAX_W = 2560
_SWEEP_MAX_BISECTION_STEPS = 3
_SWEEP_MAX_FLIP_INTERVALS = 4

_SAFE_INTERACTION_SKIP_RE = re.compile(
    r"\b(?:delete|remove|logout|log\s*out|sign\s*out|pay|checkout|check\s*out|submit|buy|reset|send|destroy|drop|wipe)\b",
    re.IGNORECASE,
)

DEFAULT_CANVAS_LIGHT_RGB: tuple[float, float, float] = (1.0, 1.0, 1.0)
DEFAULT_CANVAS_DARK_RGB: tuple[float, float, float] = (0.071, 0.071, 0.071)


def resolve_canvas_default_bg(canvas_color_scheme: str, *, prefer_dark: bool) -> tuple[float, float, float]:
    """Return sRGB canvas backdrop matching the document's active color-scheme."""
    if prefer_dark and "dark" in (canvas_color_scheme or "").lower():
        return DEFAULT_CANVAS_DARK_RGB
    return DEFAULT_CANVAS_LIGHT_RGB


def emit_v03_zero_golden_findings(
    data: dict[str, Any] | None,
    *,
    target_label: str,
    vp_lbl: str,
) -> list[Finding]:
    """Emit zero-golden RTL decoration, viewport-clip, and stuck-opacity findings."""
    if not isinstance(data, dict):
        return []
    findings: list[Finding] = []

    for item in data.get("physicalTextAlign") or []:
        findings.append(
            Finding(
                rule="RTL_PHYSICAL_TEXT_ALIGN",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("text") or ""),
                message=f"Physical text-align:left on Arabic/Hebrew RTL <{item.get('tag')}>; use text-align:start.",
            )
        )

    for item in data.get("physicalBorderAsymmetry") or []:
        findings.append(
            Finding(
                rule="RTL_PHYSICAL_BORDER_ASYMMETRY",
                severity="warn",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("text") or ""),
                value=float(item.get("borderLeft") or 0.0),
                message=(
                    f"Physical left-only border ({item.get('borderLeft')}px left, {item.get('borderRight')}px right) "
                    f"on Arabic/Hebrew RTL <{item.get('tag')}>; use border-inline-start."
                ),
            )
        )

    for item in data.get("physicalPaddingAsymmetry") or []:
        findings.append(
            Finding(
                rule="RTL_PHYSICAL_PADDING_ASYMMETRY",
                severity="warn",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("text") or ""),
                value=float(item.get("diff") or 0.0),
                threshold=4.0,
                message=(
                    f"Physical padding asymmetry (left={item.get('padLeft')}px, right={item.get('padRight')}px, "
                    f"paired with {item.get('reason')}) on Arabic/Hebrew RTL <{item.get('tag')}>; use padding-inline-start."
                ),
            )
        )

    for item in data.get("viewportClip") or []:
        findings.append(
            Finding(
                rule="RTL_VIEWPORT_CLIP",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("text") or ""),
                message=(
                    f"Visible position:{item.get('pos')} <{item.get('tag')}> clipped outside viewport "
                    f"({item.get('left')}..{item.get('right')} vs 0..{item.get('vw')})."
                ),
            )
        )

    for item in data.get("stuckOpacityZero") or []:
        findings.append(
            Finding(
                rule="STUCK_OPACITY_ZERO",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("text") or ""),
                value=0.0,
                message=(
                    f"Visible-height content <{item.get('tag')}> ({item.get('width')}x{item.get('height')}px) "
                    "is stuck at opacity:0 without an active animation."
                ),
            )
        )

    for item in data.get("flexMinWidthCrush") or []:
        findings.append(
            Finding(
                rule="FLEX_MIN_WIDTH_CRUSH",
                severity="warn",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("text") or ""),
                value=float(item.get("ratio") or 0.0),
                threshold=3.5,
                message=(
                    f"Short flex item <{item.get('tag')}> ({len(str(item.get('text') or ''))} chars, "
                    f"width={item.get('width')}px) crushed vertically "
                    f"(textHeight={item.get('textHeight')}px, {item.get('ratio')}x line-height {item.get('lineHeight')}px > 3.5x)."
                ),
            )
        )

    for item in data.get("imageAspectDistortion") or []:
        rel_diff = float(item.get("relDiff") or 0.0)
        findings.append(
            Finding(
                rule="IMAGE_ASPECT_DISTORTION",
                severity="warn",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("src") or ""),
                value=rel_diff,
                threshold=0.15,
                message=(
                    f"Image aspect ratio distorted by {rel_diff:.0%} "
                    f"(natural={item.get('natRatio')}, rendered={item.get('rendRatio')}, threshold=15%) without object-fit cover/contain."
                ),
            )
        )

    return findings


def emit_load_asset_errors(
    failed_responses: list[tuple[int, str]],
    *,
    target_label: str,
    vp_lbl: str,
) -> list[Finding]:
    """Emit BROKEN_ASSET_REQUEST for deduplicated load-time HTTP >= 400 failures."""
    findings: list[Finding] = []
    seen: set[tuple[int, str]] = set()
    for st_code, r_url in failed_responses:
        try:
            path_part = urlsplit(r_url).path.lower()
        except ValueError:
            path_part = ""
        if st_code == 404 and path_part == "/favicon.ico":
            continue
        key = (int(st_code), r_url)
        if key in seen:
            continue
        seen.add(key)
        findings.append(
            Finding(
                rule="BROKEN_ASSET_REQUEST",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                snippet=r_url[:120],
                value=float(st_code),
                message=f"HTTP {st_code} response during page load: {r_url[:140]}.",
            )
        )
    return findings


def run_diff_rtl_probe(
    page: Any,
    *,
    target_label: str,
    vp_lbl: str,
) -> tuple[list[Finding], dict[str, Any]]:
    """Compare dir='ltr' vs dir='rtl' geometry 1-to-1 and emit RTL_DIFF_MIRROR_MISMATCH."""
    try:
        res = page.evaluate(_RTL_DIFF_JS) or {}
    except Exception:
        return [], {"paired_count": 0, "checked_count": 0, "mismatches": 0, "restored": True}

    findings: list[Finding] = []
    mismatches = list(res.get("mismatches") or [])
    for m in mismatches:
        findings.append(
            Finding(
                rule="RTL_DIFF_MIRROR_MISMATCH",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=str(m.get("selector") or ""),
                snippet=str(m.get("text") or ""),
                value=float(m.get("mirrorErr") or 0.0),
                threshold=2.0,
                message=(
                    f"Element <{m.get('tag')}> (position:{m.get('pos')}) failed LTR-to-RTL mirroring "
                    f"(ltrOffset={m.get('ltrOffset')}px, rtlOffset={m.get('rtlOffset')}px, diff={m.get('mirrorErr')}px > 2.0px)."
                ),
            )
        )

    return findings, {
        "paired_count": int(res.get("pairedCount") or 0),
        "checked_count": int(res.get("checkedCount") or 0),
        "mismatches": len(findings),
        "restored": bool(res.get("restored", False)),
    }


def run_agent_stability_probe(
    page: Any,
    *,
    target_label: str,
    vp_lbl: str,
    settle_ms: int,
) -> tuple[list[Finding], dict[str, Any]]:
    """Wait for post-idle settle window and detect target drift, occlusion, or detachment."""
    eff_settle = max(0, min(10000, int(settle_ms)))
    try:
        page.wait_for_load_state("networkidle", timeout=3000)
    except Exception:
        pass

    try:
        snap = page.evaluate(_AGENT_STABILITY_SNAPSHOT_JS) or {}
    except Exception:
        return [], {"snapshotted": 0, "drifted": 0, "occluded": 0, "detached": 0, "settle_ms": eff_settle}

    snap_count = int(snap.get("snapshottedCount") or 0)
    if snap_count == 0:
        return [], {"snapshotted": 0, "drifted": 0, "occluded": 0, "detached": 0, "settle_ms": eff_settle}

    if eff_settle > 0:
        try:
            page.wait_for_timeout(eff_settle)
        except Exception:
            pass

    try:
        reprobe = page.evaluate(_AGENT_STABILITY_REPROBE_JS) or {}
    except Exception:
        return [], {"snapshotted": snap_count, "drifted": 0, "occluded": 0, "detached": 0, "settle_ms": eff_settle}

    findings: list[Finding] = []
    drifted = list(reprobe.get("drifted") or [])
    occluded = list(reprobe.get("occluded") or [])
    detached = list(reprobe.get("detached") or [])

    for item in drifted:
        findings.append(
            Finding(
                rule="AGENT_TARGET_DRIFT",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("text") or ""),
                message=(
                    f"Interactive <{item.get('tag')}> drifted after {eff_settle}ms settle "
                    f"(dx={item.get('dx')}px, dy={item.get('dy')}px); original center is outside target bounds."
                ),
            )
        )

    for item in occluded:
        pts_list = list(item.get("points") or ["center"])
        pts_str = ", ".join(str(p) for p in pts_list)
        if item.get("mode") == "pointer_events_none_overlay":
            occ_msg = (
                f"Interactive <{item.get('tag')}> is visually occluded by pointer-events:none overlay "
                f"{item.get('occluder')} at {pts_str} after {eff_settle}ms settle (shift={item.get('moveDist')}px)."
            )
        else:
            occ_msg = (
                f"Interactive <{item.get('tag')}> is occluded at {pts_str} by "
                f"{item.get('occluder')} after {eff_settle}ms settle (shift={item.get('moveDist')}px)."
            )
        findings.append(
            Finding(
                rule="AGENT_TARGET_OCCLUDED",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("text") or ""),
                message=occ_msg,
            )
        )

    for item in detached:
        findings.append(
            Finding(
                rule="AGENT_TARGET_DETACHED",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=str(item.get("selector") or ""),
                snippet=str(item.get("text") or ""),
                message=(
                    f"Interactive <{item.get('tag')}> became unavailable ({item.get('reason')}) "
                    f"after {eff_settle}ms settle."
                ),
            )
        )

    return findings, {
        "snapshotted": snap_count,
        "drifted": len(drifted),
        "occluded": len(occluded),
        "detached": len(detached),
        "settle_ms": eff_settle,
    }


def _emit_a11y_findings(
    data: dict[str, Any] | None,
    *,
    target_label: str,
    vp_lbl: str,
    seen_a11y: set[tuple[str, str]],
) -> list[Finding]:
    if not isinstance(data, dict):
        return []
    out: list[Finding] = []

    for item in data.get("labelInName") or []:
        sel = str(item.get("selector") or "")
        key = ("LABEL_IN_NAME", sel)
        if key in seen_a11y:
            continue
        seen_a11y.add(key)
        out.append(
            Finding(
                rule="LABEL_IN_NAME",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=sel,
                snippet=str(item.get("visibleText") or ""),
                message=(
                    f"WCAG 2.5.3: visible text {item.get('visibleText')!r} is missing from "
                    f"aria-label {item.get('ariaLabel')!r} on <{item.get('tag')}>."
                ),
            )
        )

    for item in data.get("scrollRegionNoTabindex") or []:
        sel = str(item.get("selector") or "")
        key = ("SCROLL_REGION_NO_TABINDEX", sel)
        if key in seen_a11y:
            continue
        seen_a11y.add(key)
        out.append(
            Finding(
                rule="SCROLL_REGION_NO_TABINDEX",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=sel,
                snippet=str(item.get("text") or ""),
                value=float(item.get("scrollH") or 0),
                threshold=float(item.get("clientH") or 0),
                message=(
                    f"WCAG 2.1.1: scrollable <{item.get('tag')}> (scrollH={item.get('scrollH')} > "
                    f"clientH={item.get('clientH')}) lacks tabindex>=0 or a focusable descendant."
                ),
            )
        )

    for item in data.get("targetSizeSmall") or []:
        sel = str(item.get("selector") or "")
        key = ("TARGET_SIZE_SMALL", sel)
        if key in seen_a11y:
            continue
        seen_a11y.add(key)
        w = int(item.get("w") or 0)
        h = int(item.get("h") or 0)
        out.append(
            Finding(
                rule="TARGET_SIZE_SMALL",
                severity="warn",
                target=target_label,
                viewport=vp_lbl,
                selector=sel,
                snippet=str(item.get("text") or ""),
                value=float(min(w, h)),
                threshold=24.0,
                message=f"WCAG 2.5.8: interactive <{item.get('tag')}> target {w}x{h}px < 24x24px without clearance.",
            )
        )

    return out


def run_safe_interactions_probe(
    page: Any,
    *,
    target_label: str,
    vp_lbl: str,
    vw: int,
    offline: bool,
    aborted_external: set[str],
    baseline_dom: dict[str, Any],
    interaction_wall: list[bool],
    max_steps: int,
    cloak_min_words: int,
    demoted_tokens: list[str],
    emit_dom_core_fn: Callable[..., list[Finding]],
    check_contrast_fn: Callable[..., list[Finding]],
    check_low_alpha_fn: Callable[..., list[Finding]],
    default_canvas_rgb: tuple[float, float, float] = DEFAULT_CANVAS_LIGHT_RGB,
) -> tuple[list[Finding], dict[str, Any]]:
    """Run guarded post-interaction accessibility and contrast checks (max 12 safe steps)."""
    eff_steps = max(1, min(12, int(max_steps)))
    findings: list[Finding] = []
    seen_a11y: set[tuple[str, str]] = set()
    seen_modal_traps: set[tuple[str, str]] = set()
    seen_esc_traps: set[str] = set()
    seen_dead_sels: set[str] = set()
    steps_run = 0
    dialogs_tested = 0
    post_click_count = 0
    dead_interactions = 0
    get_req_count = [0]

    def _on_get_req(req: Any) -> None:
        try:
            if (getattr(req, "method", "GET") or "GET").upper() == "GET":
                get_req_count[0] += 1
        except Exception:
            pass

    interaction_wall[0] = True
    req_listener_attached = False
    try:
        try:
            page.on("request", _on_get_req)
            req_listener_attached = True
        except Exception:
            req_listener_attached = False
        try:
            page.evaluate(
                "() => { if (!('__domguardOrigOpen' in window)) { window.__domguardOrigOpen = window.open; window.open = () => { window.__domguardPopupAttempted = true; return null; }; } }"
            )
        except Exception:
            pass

        base_core = emit_dom_core_fn(
            baseline_dom,
            target_label=target_label,
            vp_lbl=vp_lbl,
            vw=vw,
            offline=offline,
            aborted_external=aborted_external,
            include_non_core=True,
        )
        base_core_sigs = {(f.rule, f.selector, (f.snippet or "")[:30]) for f in base_core}
        base_contrast = check_contrast_fn(
            baseline_dom.get("contrastPairs") or [],
            target_label,
            vp_lbl,
            default_bg=default_canvas_rgb,
        )
        base_contrast_sigs = {(f.rule, f.selector, (f.snippet or "")[:20]) for f in base_contrast}
        base_alpha = check_low_alpha_fn(
            baseline_dom.get("lowAlphaCandidates") or [],
            target_label,
            vp_lbl,
        )
        base_alpha_sigs = {(f.rule, f.selector) for f in base_alpha}

        try:
            base_a11y = page.evaluate(_A11Y_INTERACTION_AUDIT_JS) or {}
        except Exception:
            base_a11y = {}
        a11y_initial = _emit_a11y_findings(
            base_a11y,
            target_label=target_label,
            vp_lbl=vp_lbl,
            seen_a11y=seen_a11y,
        )
        findings.extend(a11y_initial)

        try:
            plan = page.evaluate(_SAFE_INTERACTION_COLLECT_JS, eff_steps) or {}
            items = list(plan.get("items") or [])
            init_open_dialogs = set(page.evaluate(_OPEN_DIALOGS_JS) or [])
            prev_modals = list((page.evaluate(_MODAL_OCCLUSION_JS, []) or {}).get("visibleIds") or [])
        except Exception:
            return findings, {
                "steps_run": 0,
                "dialogs_tested": 0,
                "a11y_findings": len(a11y_initial),
                "post_click_findings": 0,
            }

        for step_idx, item in enumerate(items, 1):
            step_id = int(item["stepId"])
            label = str(item.get("label") or f"step_{step_id}")
            item_selector = str(item.get("selector") or "")
            step_loc = f"{vp_lbl}@safe:{step_idx}:{label}"

            click_ok = False
            get_before = get_req_count[0]
            dead_probe_res: dict[str, Any] = {}
            try:
                locator = page.locator(f'[data-domguard-safe-step="{step_id}"]')
                if locator.count() == 0 or not locator.first.is_visible(timeout=500):
                    continue
                live_parts = [
                    (locator.first.inner_text(timeout=500) or "").strip(),
                    (locator.first.get_attribute("aria-label", timeout=500) or "").strip(),
                    (locator.first.get_attribute("title", timeout=500) or "").strip(),
                ]
                live_name = " ".join(p for p in live_parts if p)
                if live_name and _SAFE_INTERACTION_SKIP_RE.search(live_name):
                    continue
                try:
                    page.evaluate(_DEAD_INTERACTION_ARM_JS, step_id)
                except Exception:
                    pass
                locator.first.click(timeout=2000)
                page.wait_for_timeout(120)
                page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
                )
                click_ok = True
            except Exception:
                continue
            finally:
                try:
                    dead_probe_res = page.evaluate(_DEAD_INTERACTION_FINISH_JS) or {}
                except Exception:
                    dead_probe_res = {}

            if not click_ok:
                continue

            steps_run += 1

            if dead_probe_res.get("armed"):
                had_effect = bool(
                    int(dead_probe_res.get("mutationCount") or 0) > 0
                    or dead_probe_res.get("urlChanged")
                    or dead_probe_res.get("ariaChanged")
                    or dead_probe_res.get("popoverChanged")
                    or dead_probe_res.get("dialogChanged")
                    or dead_probe_res.get("scrollChanged")
                    or dead_probe_res.get("focusMovedToOther")
                    or dead_probe_res.get("popupAttempted")
                    or get_req_count[0] > get_before
                )
                if not had_effect:
                    dedup_sel = item_selector or f"step:{step_id}"
                    if dedup_sel not in seen_dead_sels:
                        seen_dead_sels.add(dedup_sel)
                        dead_interactions += 1
                        findings.append(
                            Finding(
                                rule="SILENT_DEAD_INTERACTION",
                                severity="warn",
                                target=target_label,
                                viewport=step_loc,
                                selector=item_selector,
                                snippet=label,
                                message=(
                                    f"Safe interactive control {label!r} produced no DOM mutation, "
                                    "aria/state change, URL/hash change, or GET request after click."
                                ),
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
                break

            if isinstance(post_dom, dict):
                post_core = emit_dom_core_fn(
                    post_dom,
                    target_label=target_label,
                    vp_lbl=step_loc,
                    vw=vw,
                    offline=offline,
                    aborted_external=aborted_external,
                    include_non_core=True,
                )
                for pf in post_core:
                    sig = (pf.rule, pf.selector, (pf.snippet or "")[:30])
                    if sig in base_core_sigs:
                        continue
                    base_core_sigs.add(sig)
                    findings.append(pf)
                    post_click_count += 1

                post_alpha = check_low_alpha_fn(
                    post_dom.get("lowAlphaCandidates") or [],
                    target_label,
                    step_loc,
                )
                for af in post_alpha:
                    sig = (af.rule, af.selector)
                    if sig in base_alpha_sigs:
                        continue
                    base_alpha_sigs.add(sig)
                    findings.append(af)
                    post_click_count += 1

                post_contrast = check_contrast_fn(
                    post_dom.get("contrastPairs") or [],
                    target_label,
                    step_loc,
                    default_bg=default_canvas_rgb,
                )
                for cf in post_contrast:
                    sig = (cf.rule, cf.selector, (cf.snippet or "")[:20])
                    if sig in base_contrast_sigs:
                        continue
                    base_contrast_sigs.add(sig)
                    findings.append(cf)
                    post_click_count += 1

            try:
                post_a11y = page.evaluate(_A11Y_INTERACTION_AUDIT_JS) or {}
            except Exception:
                post_a11y = {}
            new_a11y = _emit_a11y_findings(
                post_a11y,
                target_label=target_label,
                vp_lbl=step_loc,
                seen_a11y=seen_a11y,
            )
            findings.extend(new_a11y)
            post_click_count += len(new_a11y)

            try:
                open_now = set(page.evaluate(_OPEN_DIALOGS_JS) or [])
                mod_res = page.evaluate(_MODAL_OCCLUSION_JS, prev_modals) or {}
            except Exception:
                continue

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

            newly_opened = open_now - init_open_dialogs
            if newly_opened:
                dialogs_tested += len(newly_opened)
                try:
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(120)
                    still_open = set(page.evaluate(_OPEN_DIALOGS_JS) or [])
                except Exception:
                    still_open = set()
                for dlg_id in sorted(newly_opened & still_open):
                    if dlg_id in seen_esc_traps:
                        continue
                    seen_esc_traps.add(dlg_id)
                    findings.append(
                        Finding(
                            rule="INTERACTIVE_DIALOG_ESCAPE_TRAP",
                            severity="warn",
                            target=target_label,
                            viewport=step_loc,
                            selector=dlg_id.split(":", 1)[-1],
                            message=f"Dialog {dlg_id.split(':', 1)[-1]} did not close when pressing Escape.",
                        )
                    )
                    post_click_count += 1
                prev_modals = list(still_open)
            else:
                prev_modals = list(mod_res.get("visibleIds") or [])
    finally:
        interaction_wall[0] = False
        if req_listener_attached:
            try:
                page.remove_listener("request", _on_get_req)
            except Exception:
                pass
        try:
            page.evaluate(
                "() => { if ('__domguardOrigOpen' in window) { window.open = window.__domguardOrigOpen; delete window.__domguardOrigOpen; } }"
            )
        except Exception:
            pass

    total_a11y = sum(
        1 for f in findings if f.rule in {"LABEL_IN_NAME", "SCROLL_REGION_NO_TABINDEX", "TARGET_SIZE_SMALL"}
    )
    return findings, {
        "steps_run": steps_run,
        "dialogs_tested": dialogs_tested,
        "a11y_findings": total_a11y,
        "post_click_findings": post_click_count,
        "dead_interactions": dead_interactions,
    }


def run_sweep_widths_probe(
    page: Any,
    *,
    target_label: str,
    base_vw: int,
    base_vh: int,
) -> tuple[list[Finding], dict[str, Any]]:
    """Sweep critical viewport widths without reloading and bisect overflow sign flips."""
    media_bps: list[int] = []
    try:
        raw_bps = page.evaluate(_EXTRACT_MEDIA_BREAKPOINTS_JS) or []
        if isinstance(raw_bps, list):
            media_bps = sorted({int(b) for b in raw_bps if _SWEEP_MIN_W <= int(b) <= _SWEEP_MAX_W})
    except Exception:
        media_bps = []

    width_set: set[int] = set(_SWEEP_BASE_WIDTHS)
    for bp in media_bps:
        for cand in (bp - 1, bp, bp + 1):
            if _SWEEP_MIN_W <= cand <= _SWEEP_MAX_W:
                width_set.add(cand)
    initial_widths = sorted(width_set)

    samples: dict[int, dict[str, Any]] = {}
    bisection_steps = 0

    def _probe_width(w: int) -> dict[str, Any]:
        if w in samples:
            return samples[w]
        page.set_viewport_size({"width": w, "height": base_vh})
        res = page.evaluate(_WIDTH_SWEEP_PROBE_JS) or {}
        samples[w] = res
        return res

    try:
        for w in initial_widths:
            try:
                _probe_width(w)
            except Exception:
                continue

        tested_init = sorted(samples.keys())
        flips: list[tuple[int, int]] = []
        for idx in range(len(tested_init) - 1):
            wa = tested_init[idx]
            wb = tested_init[idx + 1]
            if bool(samples[wa].get("broken")) != bool(samples[wb].get("broken")) and (wb - wa) > 1:
                flips.append((wa, wb))

        for wa, wb in flips[:_SWEEP_MAX_FLIP_INTERVALS]:
            lo, hi = wa, wb
            used_root_probe = False
            for step in range(_SWEEP_MAX_BISECTION_STEPS):
                if hi - lo <= 1:
                    break
                lo_broken = bool(samples[lo].get("broken"))
                hi_broken = bool(samples[hi].get("broken"))
                if lo_broken == hi_broken:
                    break
                cand: int | None = None
                if step == 0 and lo_broken and not hi_broken:
                    sw_lo = int(round(float(samples[lo].get("scrollW") or 0)))
                    if lo < sw_lo - 2 < hi and (sw_lo - 2) not in samples:
                        cand = sw_lo - 2
                        used_root_probe = True
                    elif lo < sw_lo - 1 < hi and (sw_lo - 1) not in samples:
                        cand = sw_lo - 1
                elif step == 1 and used_root_probe and lo + 1 < hi and (lo + 1) not in samples:
                    sw_lo = int(round(float(samples[lo].get("scrollW") or 0)))
                    if lo == sw_lo - 2:
                        cand = lo + 1
                if cand is None or cand <= lo or cand >= hi or cand in samples:
                    cand = (lo + hi) // 2
                    if cand in samples or cand <= lo or cand >= hi:
                        break
                try:
                    _probe_width(cand)
                except Exception:
                    break
                bisection_steps += 1
                cand_broken = bool(samples[cand].get("broken"))
                if cand_broken != lo_broken:
                    hi = cand
                else:
                    lo = cand
    finally:
        try:
            page.set_viewport_size({"width": base_vw, "height": base_vh})
            page.evaluate(
                "() => { void document.documentElement.offsetHeight; return new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))); }"
            )
        except Exception:
            pass

    all_sorted = sorted(samples.keys())
    ranges: list[list[int]] = []
    cur_run: list[int] = []
    for w in all_sorted:
        if bool(samples[w].get("broken")):
            cur_run.append(w)
        elif cur_run:
            ranges.append(cur_run)
            cur_run = []
    if cur_run:
        ranges.append(cur_run)

    findings: list[Finding] = []
    ranges_meta: list[dict[str, Any]] = []
    for run in ranges:
        w_lo = run[0]
        w_hi = run[-1]
        peak_w = max(run, key=lambda w: float(samples[w].get("overflowPx") or 0.0))
        peak_sample = samples[peak_w]
        peak_ov = float(peak_sample.get("overflowPx") or 0.0)
        peak_sw = float(peak_sample.get("scrollW") or 0.0)
        offender = peak_sample.get("offender")
        if not isinstance(offender, dict):
            for rw in run:
                cand_off = samples[rw].get("offender")
                if isinstance(cand_off, dict):
                    offender = cand_off
                    break
        offender_sel = str(offender.get("selector") or "") if isinstance(offender, dict) else ""
        offender_text = str(offender.get("text") or "") if isinstance(offender, dict) else ""
        vp_lbl = f"{w_lo}..{w_hi}x{base_vh}" if w_lo != w_hi else f"{w_lo}x{base_vh}"
        ranges_meta.append(
            {
                "w_lo": w_lo,
                "w_hi": w_hi,
                "peak_width": peak_w,
                "peak_overflow_px": peak_ov,
                "scroll_w": peak_sw,
                "offender": offender_sel or "html",
            }
        )
        msg = (
            f"Viewport breakpoint overflow across [{w_lo}, {w_hi}]px "
            f"(peak at {peak_w}px: scrollWidth={int(round(peak_sw))} > {peak_w}, +{peak_ov:.1f}px)"
        )
        if offender_sel:
            msg += f"; offender: {offender_sel}."
        else:
            msg += "."
        findings.append(
            Finding(
                rule="VIEWPORT_BREAKPOINT_OVERFLOW",
                severity="error",
                target=target_label,
                viewport=vp_lbl,
                selector=offender_sel or "html",
                snippet=offender_text,
                value=peak_ov,
                threshold=1.0,
                message=msg,
            )
        )

    return findings, {
        "reloads": 0,
        "media_breakpoints": media_bps,
        "widths_tested": all_sorted,
        "bisection_steps": bisection_steps,
        "breaking_ranges": ranges_meta,
    }
