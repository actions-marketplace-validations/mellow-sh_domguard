"""Command-line interface for domguard."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Sequence
from urllib.parse import urlsplit

from domguard import __version__
from domguard.facts import diff_fact_files
from domguard.mcp_server import run_stdio_server
from domguard.physics import check_page, check_site
from domguard.types import CheckReport, DEFAULT_VIEWPORTS, Finding, Viewport


def _parse_viewports_arg(raw: str) -> list[Viewport]:
    vps: list[Viewport] = []
    for part in raw.split(","):
        item = part.strip().lower()
        if not item:
            continue
        if "x" not in item:
            raise ValueError(f"Invalid viewport '{part}'. Expected WxH such as 1440x900.")
        w_s, h_s = item.split("x", 1)
        w, h = int(w_s), int(h_s)
        if w <= 0 or h <= 0:
            raise ValueError(f"Viewport '{part}' must have positive dimensions.")
        vps.append((w, h))
    if not vps:
        raise ValueError("At least one viewport is required.")
    return vps


def _use_color(no_color_flag: bool) -> bool:
    if no_color_flag:
        return False
    if os.environ.get("NO_COLOR", "") != "":
        return False
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    return bool(hasattr(sys.stdout, "isatty") and sys.stdout.isatty())


def _paint(text: str, code: str, enabled: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if enabled else text


def _emit_error(code: str, summary: str, detail: str, fix_hint: str) -> None:
    sys.stderr.write(
        f"error[{code}]: {summary}\n"
        f"  --> {detail}\n"
        f"  = note: domguard exited with code 2\n"
        f"  help: {fix_hint}\n"
    )


def _format_text(report: CheckReport, *, strict: bool, color: bool) -> str:
    lines: list[str] = []
    for f in report.findings:
        sev_lbl = "ERROR" if f.severity == "error" else "WARN "
        sev_col = "31;1" if f.severity == "error" else "33;1"
        loc_parts = [f.target]
        if f.viewport:
            loc_parts.append(f.viewport)
        if f.selector:
            loc_parts.append(f.selector)
        loc = " | ".join(p for p in loc_parts if p)
        lines.append(f"{_paint(sev_lbl, sev_col, color)} [{f.rule}] {loc}: {f.message}")
        if f.snippet:
            lines.append(f"      snippet: {f.snippet}")

    status = "PASS" if report.ok(strict=strict) else "FAIL"
    status_col = "32;1" if status == "PASS" else "31;1"
    summary = (
        f"{_paint(status, status_col, color)}: "
        f"{report.error_count} error(s), {report.warn_count} warning(s) "
        f"across {len(report.targets)} target(s)"
    )
    lines.append(summary)
    return "\n".join(lines)


def _escape_gh_cmd(s: str) -> str:
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_gh_prop(s: str) -> str:
    return _escape_gh_cmd(s).replace(":", "%3A").replace(",", "%2C")


def _format_github(report: CheckReport, *, strict: bool) -> str:
    lines: list[str] = []
    for f in report.findings:
        lvl = "error" if f.severity == "error" else "warning"
        meta = [f"title={_escape_gh_prop(f.rule)}"]
        if f.target and "://" not in f.target:
            meta.append(f"file={_escape_gh_prop(f.target)}")
        body_parts = [f.message]
        if f.viewport:
            body_parts.insert(0, f"[{f.viewport}]")
        if f.selector:
            body_parts.append(f"(selector: {f.selector})")
        lines.append(f"::{lvl} {','.join(meta)}::{_escape_gh_cmd(' '.join(body_parts))}")
    status = "PASS" if report.ok(strict=strict) else "FAIL"
    lines.append(f"domguard {status}: {report.error_count} error(s), {report.warn_count} warning(s).")
    return "\n".join(lines)


def _render_report(report: CheckReport, *, fmt: str, strict: bool, no_color: bool) -> str:
    if fmt == "json":
        return json.dumps(report.to_dict(strict=strict), indent=2, ensure_ascii=False)
    if fmt == "github":
        return _format_github(report, strict=strict)
    return _format_text(report, strict=strict, color=_use_color(no_color))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="domguard",
        description="Deterministic Playwright layout physics, anti-cloaking, WCAG contrast, and fact-preservation gate.",
    )
    parser.add_argument("--version", action="version", version=f"domguard {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Check an HTML file, static site directory, or http(s) URL.")
    p_check.add_argument("target", help="HTML file path, site directory, or http(s) URL.")
    p_check.add_argument("--entry", action="append", default=[], help="Entry HTML path relative to directory target (repeatable).")
    p_check.add_argument(
        "--viewports",
        default=",".join(f"{w}x{h}" for w, h in DEFAULT_VIEWPORTS),
        help="Comma-separated WxH viewports (default: 1440x900,1024x768,390x844).",
    )
    p_check.add_argument("--offline", action="store_true", help="Strict offline mode; fail on external requests (file:// for single HTML, loopback HTTP for directories).")
    p_check.add_argument("--allow-external", action="store_true", default=None, help="Allow external CDN/font/image requests.")
    p_check.add_argument("--baseline", default=None, help="Baseline HTML/Markdown file for byte-exact fact retention.")
    p_check.add_argument("--require", action="append", default=[], help="Required literal string that must remain visible (repeatable).")
    p_check.add_argument("--cloak-min-words", type=int, default=40, help="Word threshold for hidden display:none cloaking (default: 40).")
    p_check.add_argument("--interactive", action="store_true", help="Opt-in click probe for tabs/dialogs/controls to catch modal traps and post-click defects.")
    p_check.add_argument("--interactive-max-steps", type=int, default=8, help="Max controls clicked when --interactive is set (default: 8, clamped 1..30).")
    p_check.add_argument("--save-shots", default=None, help="Directory to save viewport PNG screenshots.")
    p_check.add_argument("--format", choices=["text", "json", "github"], default="text", help="Output format (default: text).")
    p_check.add_argument("--strict", action="store_true", help="Fail with exit code 1 on warnings too.")
    p_check.add_argument("--no-color", action="store_true", help="Disable ANSI color codes.")

    p_diff = sub.add_parser("diff", help="Check byte-exact factual preservation without launching a browser.")
    p_diff.add_argument("baseline", help="Baseline HTML, Markdown, or text file.")
    p_diff.add_argument("candidate", help="Candidate HTML, Markdown, or text file.")
    p_diff.add_argument("--require", action="append", default=[], help="Required literal string that must remain present (repeatable).")
    p_diff.add_argument("--format", choices=["text", "json", "github"], default="text", help="Output format (default: text).")
    p_diff.add_argument("--no-color", action="store_true", help="Disable ANSI color codes.")

    sub.add_parser("mcp", help="Run the stdio JSON-RPC 2.0 MCP server.")
    return parser


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "mcp":
        return run_stdio_server()

    if args.command == "diff":
        b_path = Path(args.baseline)
        c_path = Path(args.candidate)
        if not b_path.is_file():
            _emit_error("FILE_NOT_FOUND", "Baseline file does not exist", str(b_path), "Pass a readable path to an existing HTML, Markdown, or text file.")
            return 2
        if not c_path.is_file():
            _emit_error("FILE_NOT_FOUND", "Candidate file does not exist", str(c_path), "Pass a readable path to an existing HTML, Markdown, or text file.")
            return 2
        findings: list[Finding] = diff_fact_files(b_path, c_path, required_literals=args.require)
        report = CheckReport(targets=[str(c_path)], viewports=[], findings=findings)
        sys.stdout.write(_render_report(report, fmt=args.format, strict=False, no_color=args.no_color) + "\n")
        return 0 if report.ok() else 1

    # check command
    try:
        vps = _parse_viewports_arg(args.viewports)
    except ValueError as exc:
        _emit_error("INVALID_VIEWPORT", str(exc), args.viewports, "Use comma-separated positive WxH pairs like 1440x900,390x844.")
        return 2

    target = args.target
    parsed = urlsplit(target)
    is_url = parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)

    try:
        interactive_steps = max(1, min(30, int(args.interactive_max_steps)))
        if not is_url and Path(target).is_dir():
            report = check_site(
                target,
                entry_paths=args.entry or None,
                viewports=vps,
                offline=bool(args.offline),
                allow_external=bool(args.allow_external) if args.allow_external is not None else False,
                cloak_min_words=args.cloak_min_words,
                save_shots_dir=args.save_shots,
                baseline=args.baseline,
                required_literals=args.require,
                interactive=bool(args.interactive),
                interactive_max_steps=interactive_steps,
            )
        else:
            report = check_page(
                target,
                viewports=vps,
                offline=bool(args.offline),
                allow_external=args.allow_external,
                cloak_min_words=args.cloak_min_words,
                save_shots_dir=args.save_shots,
                baseline=args.baseline,
                required_literals=args.require,
                interactive=bool(args.interactive),
                interactive_max_steps=interactive_steps,
            )
    except (FileNotFoundError, NotADirectoryError) as exc:
        _emit_error("FILE_NOT_FOUND", str(exc), target, "Verify the file or directory path exists and check any --entry or --baseline flags.")
        return 2
    except ValueError as exc:
        _emit_error("INVALID_ARGUMENT", str(exc), target, "Check --entry paths stay inside the target directory and arguments are valid.")
        return 2
    except Exception as exc:
        _emit_error(type(exc).__name__.upper(), str(exc), target, "Ensure Chromium is installed via 'playwright install chromium' and the target is reachable.")
        return 2

    sys.stdout.write(_render_report(report, fmt=args.format, strict=bool(args.strict), no_color=bool(args.no_color)) + "\n")
    return 0 if report.ok(strict=bool(args.strict)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
