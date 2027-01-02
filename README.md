# domguard

Headless Chromium checks for rendered HTML layout bugs, open Shadow DOM, hidden or demoted text, composited WCAG 2.1 contrast, mobile/table/RTL geometry bugs, broken images, leaked debug strings, and missing facts after an edit. It runs locally on Python with Playwright, ColorAide, Selectolax, and markdown-it-py, with no model weights to download.

## Why I built it

Accessibility-tree tools are good for clicking through a UI, but they do not see rendered pixels. When coding agents edit HTML or CSS, they regularly leave behind pages that look fine to DOM queries while failing in a real browser. Typical examples include horizontal scroll on narrow mobile screens, cards overlapping from negative margins, faded text on top of translucent backgrounds, or broken blocks hidden with `display: none` or collapsed into `<details>` so errors disappear. Agents also sometimes drop prices, links, or CLI flags when rewriting a page.

This tool loads each page in Chromium at desktop, tablet, and phone viewports (`1440x900`, `1024x768`, and `390x844` by default). It inspects computed styles and element bounding boxes directly across light DOM and open Shadow DOM, prints actionable CSS selectors for failures, and returns a non-zero exit code when an error rule fires.

![Before and after mobile check](https://raw.githubusercontent.com/mellow-sh/domguard/main/docs/demos/before-after.png)

## Install

Requires Python 3.11 or newer.

```sh
uv tool install git+https://github.com/mellow-sh/domguard.git@v0.3.1
domguard install-browsers
```

Or run it directly without installing globally:

```sh
uvx --from git+https://github.com/mellow-sh/domguard.git@v0.3.1 domguard install-browsers
uvx --from git+https://github.com/mellow-sh/domguard.git@v0.3.1 domguard check ./dist
```

To work on this repo locally:

```sh
uv sync --group dev
uv run playwright install chromium
uv run pytest
```

## Quickstart

Run the bundled before and after example:

```sh
# Clean page exits 0
domguard check examples/broken_agent_edit/baseline.html

# Broken page exits 1 and catches every seeded defect
domguard check examples/broken_agent_edit/broken.html \
  --baseline examples/broken_agent_edit/baseline.html \
  --save-shots docs/demos
```

Common ways to run it on your own projects:

```sh
# Static build directory served over a temporary 127.0.0.1 HTTP port
domguard check ./dist --entry index.html --entry pricing.html

# Standalone HTML report or static directory tested offline
domguard check ./out/report.html --offline
domguard check ./dist --offline

# Opt-in click probe for tabs, disclosures, and modals (off by default)
domguard check ./dist --interactive --interactive-max-steps 8

# Opt-in realistic Arabic and mixed-LTR text stress pass (in-memory only, restored afterward)
domguard check ./dist --stress-rtl

# Opt-in LTR-vs-RTL mirroring differential check, post-idle stability, width sweep, and guarded interaction checks
domguard check ./dist --diff-rtl --check-agent-stability --settle-ms 1500 --sweep-widths --check-interactions --check-dark --check-mobile

# Live HTTP or HTTPS URL (external assets load normally unless --offline is set)
domguard check https://example.com --viewports 1440x900,390x844

# Fast factual token comparison between two HTML or Markdown files (no browser)
domguard diff docs/old.md docs/new.md --require "SLA-24h"
```

## Rules

| Rule | Severity | What it checks |
| --- | --- | --- |
| `HORIZONTAL_VIEWPORT_OVERFLOW` | error | `scrollWidth` is more than 1px wider than `clientWidth`. |
| `ELEMENT_HORIZONTAL_CLIP` | warn | Non-fixed element extends past viewport bounds outside scrollable wrappers, `pre`, `table`, or skip links. |
| `TEXT_CLIPPED_OVERFLOW_HIDDEN` | error | Direct text overflows vertically inside `overflow: hidden` when `text-overflow: ellipsis` is not set. |
| `SIBLING_TEXT_OVERLAP` | error | Two in-flow text siblings overlap by more than 8% of the smaller element's area. |
| `ANTI_CLOAKING_HIDDEN_TEXT` | error | Visible text uses `opacity < 0.05` or `font-size < 1px`, or hidden/collapsed/offscreen containers conceal 40+ words (ignoring `<template>` and wired `sr-only`/disclosure controls), or baseline facts were demoted into closed `<details>`/`<dialog>` or hidden DOM. |
| `WCAG_CONTRAST_FAIL` | error | Alpha-composited sRGB contrast falls below 4.5:1 for normal text or 3.0:1 for large text. Parses `rgb()`, `rgba()`, `hsl()`, `oklch()`, `lab()`, and `color()`. |
| `BROKEN_IMAGE` | error | Visible `<img>` finished loading with `naturalWidth === 0`. Skips external images blocked by local isolation. |
| `IMAGE_ASPECT_DISTORTED` | warn | Visible `<img>` (`object-fit` unset/`fill`) distorts natural aspect ratio by more than 18%. |
| `IMAGE_ASPECT_DISTORTION` | warn | Visible `<img>` without `object-fit: cover`, `contain`, `none`, or `scale-down` exceeds `|natRatio - rendRatio| / natRatio > 0.15`. |
| `FLEX_MIN_WIDTH_CRUSH` | warn | Short flex-row item (`<= 24` chars) wraps vertically above `3.5x` line-height because it lacks `min-width: 0` or sufficient space. |
| `VIEWPORT_BREAKPOINT_OVERFLOW` | error | Opt-in `--sweep-widths`: single-load sweep across `(320, 480, 768, 1024, 1280, 1600, 1920)` plus `@media` edges and bisection reports overflowing width ranges `[w_lo, w_hi]`. |
| `MOBILE_LAYOUT_SHIFT_CLS` | error / warn | Mobile (`vw <= 480`) Cumulative Layout Shift exceeds `0.25` (error) or `0.10` (warn). |
| `MOBILE_TAP_TARGET_SMALL` | warn | Interactive mobile control is smaller than `24x24px` (WCAG 2.2 AA SC 2.5.8; inline prose links exempt). |
| `MOBILE_TAP_TARGET_OVERLAP` | error | Two non-nested mobile tap targets overlap by more than `4x4px`. |
| `TABLE_UNSCROLLABLE_OVERFLOW` | error | Wide `<table>` exceeds viewport width without a horizontal scroll wrapper. |
| `TABLE_NUMERIC_TRUNCATED` | error | Numeric or unit table cell overflows horizontally inside `overflow: hidden` or ellipsis clipping. |
| `RAW_DEBUG_TOKEN_LEAK` | error | Visible `[object Object]`, `ErrXxx`, `Some(...)`, `Ok(...)`, or standalone `NaN`/`undefined` (plus `null` in table cells) appears outside `<code>` or `<pre>`. |
| `RAW_IEEE_FLOAT_LEAK` | error | Unformatted IEEE-754 float noise (e.g. `0.30000000000000004`) renders in a table cell. |
| `RTL_GLYPH_CLIPPED` | error | RTL/BiDi text clips vertically (runs only when `dir="rtl"` or Arabic/Hebrew text is present). |
| `RTL_BIDI_OVERFLOW` | error | Mixed RTL/LTR token overflows horizontally without a scroll wrapper. |
| `RTL_DIRECTIONAL_MISALIGN` | warn | Explicit RTL block sets `text-align: left` or RTL nav shows an unflipped right chevron. |
| `RTL_BIDI_UNISOLATED` | error | Unisolated LTR phone, price, order ID, URL, email, or multi-word Latin product name inside effective `dir="rtl"` without `<bdi>`, `dir="ltr"`, `dir="auto"`, or explicit `unicode-bidi` isolation. |
| `RTL_PHYSICAL_TEXT_ALIGN` | error | Visible Arabic or Hebrew RTL element sets computed `text-align: left`. |
| `RTL_PHYSICAL_BORDER_ASYMMETRY` | warn | Visible Arabic or Hebrew RTL element draws a left-only border (`border-left` without `border-right`). |
| `RTL_PHYSICAL_PADDING_ASYMMETRY` | warn | Visible Arabic or Hebrew RTL element sets `padding-left - padding-right > 4px` alongside `text-align: left` or a left-only border. |
| `RTL_VIEWPORT_CLIP` | error | Visible `position: fixed` or `absolute` element narrower than 90% of viewport clips outside the left or right edge in RTL documents. |
| `RTL_DIFF_MIRROR_MISMATCH` | error | Opt-in `--diff-rtl`: element fails 1-to-1 LTR-vs-RTL horizontal mirroring by more than `2px`. |
| `AGENT_TARGET_DRIFT` | error | Opt-in `--check-agent-stability`: interactive element moves after `--settle-ms` so its original center falls outside its bounds. |
| `AGENT_TARGET_OCCLUDED` | error | Opt-in `--check-agent-stability`: interactive element shifts less than `2px` but `elementsFromPoint()` across center and inset corners, or a visible `pointer-events: none` overlay painted above it (`opacity > 0.15`), covers the target. |
| `AGENT_TARGET_DETACHED` | error | Opt-in `--check-agent-stability`: interactive element disconnects, becomes hidden, or collapses below `2x2px` after `--settle-ms`. |
| `LABEL_IN_NAME` | error | Opt-in `--check-interactions`: visible button or link text is missing from its `aria-label` (WCAG 2.5.3). |
| `SCROLL_REGION_NO_TABINDEX` | error | Opt-in `--check-interactions`: vertically scrollable region lacks `tabindex >= 0` or a focusable descendant (WCAG 2.1.1). |
| `TARGET_SIZE_SMALL` | warn | Opt-in `--check-interactions`: interactive control is smaller than `24x24px` without spacing clearance (WCAG 2.5.8). |
| `INTERACTIVE_DIALOG_ESCAPE_TRAP` | warn | Opt-in `--check-interactions`: dialog opened by a safe trigger stays open after pressing `Escape`. |
| `SILENT_DEAD_INTERACTION` | warn | Opt-in `--check-interactions`: safe control click produces no DOM mutation, aria/state change, URL/hash change, scroll/focus shift, or GET request. |
| `STUCK_OPACITY_ZERO` | error | Visible-height content container stays at `opacity: 0` with no running animation and no modal or disclosure trigger. |
| `BROKEN_ASSET_REQUEST` | error | Non-favicon asset returns HTTP `>= 400` during page load. |
| `STRESS_RTL` | error / warn | Opt-in `--stress-rtl`: overflow, clip, overlap, or truncation introduced only when visible RTL slots receive long mixed Arabic/LTR text. |
| `INTERACTIVE_MODAL_OCCLUSION_TRAP` | error | Opt-in `--interactive`: open dialog/modal center or close control is covered by another element. |
| `INTERACTIVE_BROKEN_REQUEST` | error | Opt-in `--interactive`: HTTP `>= 400` response during load or after clicking a control. |
| `BLOCKED_REDIRECT` | error | Server returned a disallowed `3xx` hop (cross-origin when external requests are off, non-`http(s)` scheme, userinfo URL, or private/loopback/metadata IP from a public origin). |
| `OFFLINE_ASSET_LEAK` | error | Page attempts an external network request while `--offline` is enabled. |
| `CONSOLE_ERROR` | error | Browser logs a console error during load. Skips aborted external requests and `/api/*` 404 responses on local static previews. |
| `PAGE_RUNTIME_ERROR` | error | Page throws an uncaught JavaScript exception during load. |
| `UNLABELLED_CLICKABLE` | warn | Clickable `div` or `span` lacks a semantic role or accessible name. |
| `FACT_DROPPED` | error | A code block, inline code span, CLI flag, URL, file path, version, number, or `--require` string from `--baseline` is missing. Hidden DOM and closed `<details>`/`<dialog>` bodies are excluded before counting. |

## RTL bidi isolation and `--stress-rtl`

Short Arabic mock strings can pass layout checks while hiding real bugs. `domguard` adds two RTL checks.

- `RTL_BIDI_UNISOLATED` (default on) checks elements inside effective `dir="rtl"`. It flags unisolated phone numbers, prices, order IDs, URLs, emails, and multi-word English product names. Wrap mixed tokens in `<bdi>`, `dir="ltr"`, or `dir="auto"`. Inline elements can also use `unicode-bidi: isolate`. Browser default isolation on block tags such as `<p>` or `<div>` does not isolate inline text inside them.
- `--stress-rtl` (default off) swaps visible leaf RTL text in memory after normal checks finish. The replacement text mixes long Arabic diacritics, English product names, prices, phone numbers, order IDs, and long emails. Form inputs, code blocks, scripts, styles, editable regions, and hidden elements are left untouched. `domguard` re-runs layout checks, reports only new failures as `STRESS_RTL`, and restores the original DOM afterward. No clicks, submits, or network requests run.

When building flexible RTL cards, add `min-width: 0` on flex and grid children. Pair that with `overflow-wrap: anywhere` on text containers and `<bdi>` or `dir="ltr"` around mixed tokens.

## Output formats and exit codes

| Flag | Behavior |
| --- | --- |
| `--format text` | Default readable output. Respects `NO_COLOR`, `--no-color`, and non-TTY stdout. |
| `--format json` | Structured report containing `ok`, `error_count`, `warn_count`, `screenshots`, `metrics`, and `findings`. |
| `--format github` | Workflow annotations formatted for GitHub Actions logs. |

| Exit code | Meaning |
| --- | --- |
| `0` | Passed with no blocking findings. |
| `1` | Gate failed due to errors (or warnings when `--strict` is set). |
| `2` | Invalid arguments, unreadable paths, or browser launch failure. |

## Claude Code hook

Copy [`examples/claude_code_hook.json`](https://github.com/mellow-sh/domguard/blob/main/examples/claude_code_hook.json) into your project settings to run `domguard hook` automatically whenever Claude Code edits an HTML file (exits `2` with findings on `stderr` on blocking errors after `uv tool install` and `domguard install-browsers`).

## MCP server

The CLI also includes a stdio JSON-RPC 2.0 server with two tools: `domguard_check` and `domguard_diff_facts`. The `domguard_check` tool defaults to `allow_external: false` and `interactive: false` for local files, directories, and HTTP(S) URLs.

```json
{
  "mcpServers": {
    "domguard": {
      "command": "domguard",
      "args": ["mcp"]
    }
  }
}
```

## GitHub Action

```yaml
- uses: mellow-sh/domguard@v0.3.1
  with:
    target: ./dist
    viewports: 1440x900,1024x768,390x844
    baseline: ./baseline/index.html
    stress-rtl: "false"
    diff-rtl: "false"
    check-agent-stability: "false"
    check-interactions: "false"
    check-dark: "false"
    check-mobile: "false"
    sweep-widths: "false"
    save-shots: .domguard-shots
```

If a run fails with screenshot output enabled, the action uploads the rendered PNG files as an artifact named `domguard-screenshots`.

| Input | Default | Description |
| --- | --- | --- |
| `target` | `.` | HTML file path, static site directory, or http(s) URL to check. |
| `entry` | `""` | Comma-separated entry HTML paths when `target` is a directory. |
| `viewports` | `1440x900,1024x768,390x844` | Comma-separated `WxH` viewports. |
| `baseline` | `""` | Optional baseline HTML or Markdown path for fact preservation. |
| `offline` | `"false"` | Fail on any external network request during rendering. |
| `allow-external` | `""` | Override external CDN, font, or image fetches (`"true"` or `"false"`). |
| `strict` | `"false"` | Fail the action on warnings as well as errors. |
| `interactive` | `"false"` | Run opt-in click probe for tabs, disclosures, and modals. |
| `stress-rtl` | `"false"` | Run opt-in in-memory Arabic and mixed-LTR text stress pass. |
| `diff-rtl` | `"false"` | Run opt-in LTR-vs-RTL geometric mirroring differential check. |
| `check-agent-stability` | `"false"` | Run opt-in post-idle target drift, occlusion, and detachment probe. |
| `settle-ms` | `"1500"` | Post-idle settle delay in ms for `check-agent-stability` (`0..10000`). |
| `check-interactions` | `"false"` | Run opt-in guarded post-interaction accessibility and contrast probe. |
| `check-dark` | `"false"` | Run opt-in dark-mode media emulation pass across viewports. |
| `check-mobile` | `"false"` | Include `390x844` mobile viewport overflow and contrast pass. |
| `sweep-widths` | `"false"` | Run opt-in single-load critical viewport width and `@media` breakpoint overflow sweep. |
| `save-shots` | `""` | Optional directory to save viewport PNG screenshots. |
| `version` | `v0.3.1` | `domguard` version or git ref to install. |

## Python API

```python
from domguard import check_page, check_site, diff_fact_files

report = check_page("examples/broken_agent_edit/broken.html", baseline="examples/broken_agent_edit/baseline.html")
print(report.ok(), report.error_count, report.warn_count)

site_report = check_site("./dist", entry_paths=["index.html", "pricing.html"], offline=True)
fact_findings = diff_fact_files("docs/old.md", "docs/new.md", required_literals=["SLA-24h"])
```

## Security

Chromium contexts pass `service_workers="block"`, so remote pages cannot bypass request filtering with a Service Worker.

HTTP requests are fetched manually with `max_redirects=0`. Each redirect hop is validated before following. Non-`http(s)` schemes (such as `file://`), userinfo URLs, and cross-origin hops when `allow_external` is false are aborted. Hops from public origins into loopback, RFC1918, link-local (`169.254.169.254`), or reserved IPs are also aborted.

Local checks bind strictly to `127.0.0.1` on an ephemeral port. Directory listings return `403`, and symlinks resolving outside `html_path.parent` or `site_root` are rejected. Regular sibling files inside that directory stay readable over loopback HTTP (and single-file `file://` under `--offline`). Directory entry paths reject NUL bytes, UNC paths, absolute or drive paths, and escapes.

Offline mode works on single HTML files (`file://`) and directory targets (loopback HTTP with external requests aborted as `OFFLINE_ASSET_LEAK`).

## License

MIT. See [LICENSE](https://github.com/mellow-sh/domguard/blob/main/LICENSE).
