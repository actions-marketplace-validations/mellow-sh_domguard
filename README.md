# domguard

Headless Chromium checks for rendered HTML layout bugs, hidden DOM text, composited WCAG 2.1 contrast, broken images, leaked debug strings, and missing facts after an edit. It runs locally on Python with Playwright, ColorAide, Selectolax, and markdown-it-py, with no model weights to download.

## Why I built it

Accessibility-tree tools are good for clicking through a UI, but they do not see rendered pixels. When coding agents edit HTML or CSS, they regularly leave behind pages that look fine to DOM queries while failing in a real browser. Typical examples include horizontal scroll on narrow mobile screens, cards overlapping from negative margins, faded text on top of translucent backgrounds, or broken blocks hidden with `display: none` so errors disappear. Agents also sometimes drop prices, links, or CLI flags when rewriting a page.

This tool loads each page in Chromium at desktop, tablet, and phone viewports (`1440x900`, `1024x768`, and `390x844` by default). It inspects computed styles and element bounding boxes directly, prints actionable CSS selectors for failures, and returns a non-zero exit code when an error rule fires.

![Mobile screenshot of the bundled broken agent-edit example](docs/demos/broken.html_390x844.png)

## Install

Requires Python 3.11 or newer.

```sh
uv tool install git+https://github.com/mellow-sh/domguard.git
playwright install chromium
```

Or run it directly without installing globally:

```sh
uvx --from git+https://github.com/mellow-sh/domguard.git domguard check ./dist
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

# Standalone HTML report tested strictly offline over file://
domguard check ./out/report.html --offline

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
| `ANTI_CLOAKING_HIDDEN_TEXT` | error | Visible text uses `opacity < 0.05` or `font-size < 1px`. Also flags hidden containers holding 40 or more words outside `sr-only`, `details`, `dialog`, tab panels, accordions, modals, drawers, and popovers. |
| `WCAG_CONTRAST_FAIL` | error | Alpha-composited sRGB contrast falls below 4.5:1 for normal text or 3.0:1 for large text. Parses `rgb()`, `rgba()`, `hsl()`, `oklch()`, `lab()`, and `color()`. |
| `BROKEN_IMAGE` | error | Visible `<img>` finished loading with `naturalWidth === 0`. Skips external images that were blocked by default local isolation. |
| `RAW_DEBUG_TOKEN_LEAK` | error | Visible `[object Object]`, `ErrXxx`, `Some(...)`, `Ok(...)`, or standalone `NaN`/`undefined` appears outside `<code>` or `<pre>`. |
| `OFFLINE_ASSET_LEAK` | error | Page attempts an external network request while `--offline` is enabled. |
| `CONSOLE_ERROR` | error | Browser logs a console error during load. Skips aborted external requests and `/api/*` 404 responses on local static previews. |
| `PAGE_RUNTIME_ERROR` | error | Page throws an uncaught JavaScript exception during load. |
| `UNLABELLED_CLICKABLE` | warn | Clickable `div` or `span` lacks a semantic role or accessible name. |
| `FACT_DROPPED` | error | A code block, inline code span, CLI flag, URL, file path, version, number, or `--require` string from `--baseline` is missing. Hidden DOM nodes are stripped before counting. |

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

Copy [`examples/claude_code_hook.json`](examples/claude_code_hook.json) into your project settings to run the check automatically whenever Claude Code edits an HTML file (requires `python` on `PATH` and `playwright install chromium`).

## MCP server

The CLI also includes a stdio JSON-RPC 2.0 server with two tools: `domguard_check` and `domguard_diff_facts`. The `domguard_check` tool defaults to `allow_external: false` for local files and HTTP(S) URLs alike.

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
- uses: mellow-sh/domguard@v0.1.0
  with:
    target: ./dist
    viewports: 1440x900,1024x768,390x844
    baseline: ./baseline/index.html
    save-shots: .domguard-shots
```

If a run fails with screenshot output enabled, the action uploads the rendered PNG files as an artifact named `domguard-screenshots`.

## Python API

```python
from domguard import check_page, check_site, diff_fact_files

report = check_page("examples/broken_agent_edit/broken.html", baseline="examples/broken_agent_edit/baseline.html")
print(report.ok(), report.error_count, report.warn_count)

site_report = check_site("./dist", entry_paths=["index.html", "pricing.html"])
fact_findings = diff_fact_files("docs/old.md", "docs/new.md", required_literals=["SLA-24h"])
```

## Security

Local site checks bind strictly to loopback on an ephemeral port, enforce exact scheme, hostname, and port matching, and reject URL userinfo spoofing. Offline checks restrict `file://` loads to the target file's parent directory and abort every external or localhost HTTP request. Directory entry paths are resolved on disk before serving and rejected if they escape the site root.

## License

MIT. See [LICENSE](LICENSE).
