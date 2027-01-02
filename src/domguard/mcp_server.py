"""Pure-stdlib newline-delimited JSON-RPC 2.0 stdio MCP server for domguard."""

from __future__ import annotations

import contextlib
import json
import sys
from typing import Any

from domguard import __version__
from domguard.facts import diff_fact_files
from domguard.physics import check_page, check_site
from domguard.types import CheckReport, DEFAULT_VIEWPORTS, Viewport

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
_MAX_VIEWPORT_DIM = 16384

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "domguard_check",
        "description": (
            "Render a local HTML file, static site directory, or http(s) URL in headless Chromium across "
            "desktop/tablet/mobile viewports (including open Shadow DOM) and fail closed on horizontal "
            "overflow, clipped text, in-flow sibling overlap, anti-cloaking/demoted baseline facts, "
            "composited WCAG 2.1 contrast failures, broken or distorted images, mobile tap-target/CLS "
            "defects, objective table overflow/truncation/IEEE-float leaks, conditional RTL defects, "
            "blocked redirects, leaked debug tokens, offline asset leaks, and optional baseline fact drops."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "HTML file path, site directory, or http(s) URL."},
                "entry_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Entry HTML paths relative to target when target is a directory.",
                },
                "viewports": {
                    "type": "array",
                    "items": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 2,
                        "maxItems": 2,
                    },
                    "description": "List of [width, height] viewports. Defaults to 1440x900, 1024x768, 390x844.",
                },
                "offline": {"type": "boolean", "default": False},
                "allow_external": {"type": "boolean", "default": False},
                "cloak_min_words": {"type": "integer", "default": 40, "minimum": 1},
                "baseline": {"type": "string", "description": "Optional baseline HTML/Markdown file path."},
                "required_literals": {"type": "array", "items": {"type": "string"}},
                "save_shots_dir": {"type": "string", "description": "Optional directory to save PNG screenshots."},
                "interactive": {"type": "boolean", "default": False, "description": "Opt-in click probe for tabs, disclosures, and modals."},
                "interactive_max_steps": {"type": "integer", "default": 8, "minimum": 1, "maximum": 30, "description": "Max controls clicked when interactive=true."},
                "stress_rtl": {"type": "boolean", "default": False, "description": "Opt-in realistic Arabic/mixed-LTR text stress pass (in-memory only, restored afterward)."},
                "diff_rtl": {"type": "boolean", "default": False, "description": "Opt-in LTR-vs-RTL geometric mirroring differential check (restored afterward)."},
                "check_agent_stability": {"type": "boolean", "default": False, "description": "Opt-in post-idle target drift, occlusion, and detachment probe."},
                "settle_ms": {"type": "integer", "default": 1500, "minimum": 0, "maximum": 10000, "description": "Post-idle wait in ms for check_agent_stability (0..10000)."},
                "check_interactions": {"type": "boolean", "default": False, "description": "Opt-in guarded post-interaction accessibility and contrast probe (max 12 steps)."},
                "check_dark": {"type": "boolean", "default": False, "description": "Opt-in dark-mode media emulation pass across viewports."},
                "check_mobile": {"type": "boolean", "default": False, "description": "Include 390x844 mobile viewport overflow and contrast pass."},
                "sweep_widths": {"type": "boolean", "default": False, "description": "Opt-in single-load critical viewport width and @media breakpoint overflow sweep."},
                "strict": {"type": "boolean", "default": False},
            },
            "required": ["target"],
        },
    },
    {
        "name": "domguard_diff_facts",
        "description": (
            "Verify byte-exact retention of code blocks, inline code, CLI flags, URLs, file paths, versions, "
            "and numbers/prices between baseline and candidate HTML or Markdown files without launching a browser."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "baseline": {"type": "string", "description": "Path to baseline HTML, Markdown, or text file."},
                "candidate": {"type": "string", "description": "Path to candidate HTML, Markdown, or text file."},
                "required_literals": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["baseline", "candidate"],
        },
    },
]


def _write_msg(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_bool(raw: Any, param_name: str, *, default: bool = False) -> bool:
    if raw is None:
        return default
    if not isinstance(raw, bool):
        raise ValueError(f"Parameter '{param_name}' must be a boolean.")
    return raw


def _parse_int(raw: Any, param_name: str, *, default: int, min_val: int, max_val: int | None = None) -> int:
    if raw is None:
        return default
    if not _is_strict_int(raw):
        raise ValueError(f"Parameter '{param_name}' must be an integer.")
    if raw < min_val or (max_val is not None and raw > max_val):
        bound = f"{min_val}..{max_val}" if max_val is not None else f">= {min_val}"
        raise ValueError(f"Parameter '{param_name}' must be {bound}.")
    return raw


def _parse_opt_str(raw: Any, param_name: str) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ValueError(f"Parameter '{param_name}' must be a string.")
    return raw


def _parse_viewports(raw: Any) -> list[Viewport] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw:
        raise ValueError("viewports must be a non-empty list of [width, height] pairs.")
    out: list[Viewport] = []
    for item in raw:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError("Each viewport must be a [width, height] array.")
        w, h = item[0], item[1]
        if not (_is_strict_int(w) and _is_strict_int(h)):
            raise ValueError("Viewport dimensions must be integers.")
        if not (1 <= w <= _MAX_VIEWPORT_DIM and 1 <= h <= _MAX_VIEWPORT_DIM):
            raise ValueError(f"Viewport dimensions must be in 1..{_MAX_VIEWPORT_DIM}.")
        out.append((w, h))
    return out


def _parse_str_list(raw: Any, param_name: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError(f"Parameter '{param_name}' must be a list of strings.")
    return list(raw)


def _call_tool(name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    if not isinstance(args, dict):
        return {"error": "Tool arguments must be a JSON object."}, True

    if name == "domguard_check":
        target = args.get("target")
        if not isinstance(target, str) or not target.strip():
            return {"error": "Parameter 'target' must be a non-empty string."}, True
        vps = _parse_viewports(args.get("viewports"))
        strict = _parse_bool(args.get("strict"), "strict", default=False)
        offline = _parse_bool(args.get("offline"), "offline", default=False)
        allow_external = _parse_bool(args.get("allow_external"), "allow_external", default=False)
        cloak_min_words = _parse_int(args.get("cloak_min_words"), "cloak_min_words", default=40, min_val=1)
        baseline = _parse_opt_str(args.get("baseline"), "baseline")
        req_lits = _parse_str_list(args.get("required_literals"), "required_literals")
        entry_paths = _parse_str_list(args.get("entry_paths"), "entry_paths")
        shots = _parse_opt_str(args.get("save_shots_dir"), "save_shots_dir")
        interactive = _parse_bool(args.get("interactive"), "interactive", default=False)
        stress_rtl = _parse_bool(args.get("stress_rtl"), "stress_rtl", default=False)
        diff_rtl = _parse_bool(args.get("diff_rtl"), "diff_rtl", default=False)
        check_agent_stability = _parse_bool(args.get("check_agent_stability"), "check_agent_stability", default=False)
        settle_ms = _parse_int(args.get("settle_ms"), "settle_ms", default=1500, min_val=0, max_val=10000)
        check_interactions = _parse_bool(args.get("check_interactions"), "check_interactions", default=False)
        check_dark = _parse_bool(args.get("check_dark"), "check_dark", default=False)
        check_mobile = _parse_bool(args.get("check_mobile"), "check_mobile", default=False)
        sweep_widths = _parse_bool(args.get("sweep_widths"), "sweep_widths", default=False)
        interactive_max_steps = _parse_int(
            args.get("interactive_max_steps"),
            "interactive_max_steps",
            default=8,
            min_val=1,
            max_val=30,
        )

        from pathlib import Path
        from urllib.parse import urlsplit

        parsed = urlsplit(target)
        is_url = parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)
        if not is_url and Path(target).is_dir():
            rep = check_site(
                target,
                entry_paths=entry_paths or None,
                viewports=vps or list(DEFAULT_VIEWPORTS),
                offline=offline,
                allow_external=allow_external,
                cloak_min_words=cloak_min_words,
                save_shots_dir=shots,
                baseline=baseline,
                required_literals=req_lits,
                interactive=interactive,
                interactive_max_steps=interactive_max_steps,
                stress_rtl=stress_rtl,
                diff_rtl=diff_rtl,
                check_agent_stability=check_agent_stability,
                settle_ms=settle_ms,
                check_interactions=check_interactions,
                check_dark=check_dark,
                check_mobile=check_mobile,
                sweep_widths=sweep_widths,
            )
        else:
            if entry_paths:
                raise ValueError("Parameter 'entry_paths' is only valid when target is a local directory.")
            rep = check_page(
                target,
                viewports=vps or list(DEFAULT_VIEWPORTS),
                offline=offline,
                allow_external=allow_external,
                cloak_min_words=cloak_min_words,
                save_shots_dir=shots,
                baseline=baseline,
                required_literals=req_lits,
                interactive=interactive,
                interactive_max_steps=interactive_max_steps,
                stress_rtl=stress_rtl,
                diff_rtl=diff_rtl,
                check_agent_stability=check_agent_stability,
                settle_ms=settle_ms,
                check_interactions=check_interactions,
                check_dark=check_dark,
                check_mobile=check_mobile,
                sweep_widths=sweep_widths,
            )
        return rep.to_dict(strict=strict), False

    if name == "domguard_diff_facts":
        baseline = args.get("baseline")
        candidate = args.get("candidate")
        if not isinstance(baseline, str) or not isinstance(candidate, str):
            return {"error": "Parameters 'baseline' and 'candidate' must be file path strings."}, True
        req_lits = _parse_str_list(args.get("required_literals"), "required_literals")
        findings = diff_fact_files(baseline, candidate, required_literals=req_lits)
        rep = CheckReport(targets=[candidate], viewports=[], findings=findings)
        return rep.to_dict(strict=False), False

    return {"error": f"Unknown tool: {name}"}, True


def handle_message(msg: Any) -> dict[str, Any] | None:
    """Process one parsed JSON-RPC 2.0 request/notification dict."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _error_response(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid JSON-RPC 2.0 request.")

    has_id = "id" in msg
    req_id = msg.get("id")
    method = msg.get("method")
    if "params" in msg and msg["params"] is not None and not isinstance(msg["params"], dict):
        return _error_response(req_id, -32602, "Invalid params: expected a JSON object.") if has_id else None
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if not isinstance(method, str):
        return _error_response(req_id, -32600, "Missing method name.") if has_id else None

    if not has_id:
        return None

    if method == "initialize":
        client_ver = params.get("protocolVersion")
        ver = client_ver if isinstance(client_ver, str) and client_ver in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "domguard", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str):
            return _error_response(req_id, -32602, "tools/call requires string 'name'.")
        try:
            with contextlib.redirect_stdout(sys.stderr):
                payload, is_err = _call_tool(name, arguments)
        except Exception as exc:
            payload, is_err = {"error": f"{type(exc).__name__}: {exc}"}, True
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "isError": is_err,
            },
        }

    return _error_response(req_id, -32601, f"Method not found: {method}")


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def run_stdio_server() -> int:
    """Serve MCP JSON-RPC 2.0 requests line-by-line over stdin/stdout."""
    _ensure_utf8_stdio()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            _write_msg(_error_response(None, -32700, f"Parse error: {exc.msg}"))
            continue
        resp = handle_message(msg)
        if resp is not None:
            _write_msg(resp)
    return 0
