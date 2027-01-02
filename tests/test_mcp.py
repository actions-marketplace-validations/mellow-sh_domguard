"""Live stdio JSON-RPC 2.0 MCP server handshake and tool execution tests."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples" / "broken_agent_edit"


def _send_lines(lines: list[str]) -> list[dict]:
    proc = subprocess.run(
        [sys.executable, "-m", "domguard.cli", "mcp"],
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode == 0, f"MCP stderr: {proc.stderr}"
    out = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    return out


def test_mcp_stdio_handshake_tools_and_error_handling(tmp_path: Path) -> None:
    base_md = tmp_path / "base.md"
    cand_md = tmp_path / "cand.md"
    base_md.write_text("CLI runs `tool --check` at $10/mo.\n", encoding="utf-8")
    cand_md.write_text("CLI runs without flags.\n", encoding="utf-8")

    reqs = [
        "{bad json",
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "domguard_diff_facts", "arguments": {"baseline": str(base_md), "candidate": str(cand_md)}},
        }),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "domguard_check", "arguments": {"target": str(EXAMPLES_DIR / "baseline.html"), "viewports": [[1440, 900]]}},
        }),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "unknown_tool", "arguments": {}},
        }),
    ]
    resps = _send_lines(reqs)
    # notifications/initialized emits zero response -> 7 responses for 8 lines
    assert len(resps) == 7
    assert resps[0]["error"]["code"] == -32700
    assert resps[1]["id"] == 1 and resps[1]["result"]["serverInfo"]["name"] == "domguard"
    assert resps[2]["id"] == 2 and resps[2]["result"] == {}
    tool_names = [t["name"] for t in resps[3]["result"]["tools"]]
    assert set(tool_names) == {"domguard_check", "domguard_diff_facts"}

    diff_res = resps[4]["result"]
    assert diff_res["isError"] is False
    diff_payload = json.loads(diff_res["content"][0]["text"])
    assert diff_payload["ok"] is False and diff_payload["error_count"] >= 2

    chk_res = resps[5]["result"]
    assert chk_res["isError"] is False
    chk_payload = json.loads(chk_res["content"][0]["text"])
    assert chk_payload["ok"] is True and chk_payload["error_count"] == 0

    unk_res = resps[6]["result"]
    assert unk_res["isError"] is True


def test_mcp_protocol_validation_and_utf8_output(tmp_path: Path) -> None:
    from domguard.mcp_server import PROTOCOL_VERSION, handle_message

    init_resp = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "9999-01-01"}})
    assert init_resp is not None and init_resp["result"]["protocolVersion"] == PROTOCOL_VERSION

    bad_params = handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": "bad"})
    assert bad_params is not None and bad_params["error"]["code"] == -32602

    notif_with_id = handle_message({"jsonrpc": "2.0", "id": 3, "method": "notifications/initialized"})
    assert notif_with_id is not None and notif_with_id["error"]["code"] == -32601

    bad_list = handle_message({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "domguard_diff_facts", "arguments": {"baseline": "a.md", "candidate": "b.md", "required_literals": "SLA-24h"}},
    })
    assert bad_list is not None and bad_list["result"]["isError"] is True

    # Verify UTF-8 non-cp1252 characters survive stdio without PYTHONUTF8=1
    import os
    a = tmp_path / "u_a.md"
    b = tmp_path / "u_b.md"
    a.write_text("Route → ✓ مرحبا v1.0.0\n", encoding="utf-8")
    b.write_text("Changed\n", encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONUTF8", None)
    env["PYTHONIOENCODING"] = "cp1252"
    req = json.dumps({
        "jsonrpc": "2.0",
        "id": 9,
        "method": "tools/call",
        "params": {"name": "domguard_diff_facts", "arguments": {"baseline": str(a), "candidate": str(b), "required_literals": ["→ ✓ مرحبا"]}},
    })
    proc = subprocess.run(
        [sys.executable, "-m", "domguard.cli", "mcp"],
        input=(req + "\n").encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    parsed = json.loads(proc.stdout.decode("utf-8").strip())
    assert "→ ✓ مرحبا" in parsed["result"]["content"][0]["text"]


def test_mcp_strict_bool_and_int_validation() -> None:
    from domguard.mcp_server import handle_message

    for bad_args in (
        {"target": "index.html", "allow_external": "false"},
        {"target": "index.html", "interactive": "false"},
        {"target": "index.html", "stress_rtl": "false"},
        {"target": "index.html", "diff_rtl": "false"},
        {"target": "index.html", "check_agent_stability": 1},
        {"target": "index.html", "settle_ms": -5},
        {"target": "index.html", "settle_ms": 15000},
        {"target": "index.html", "settle_ms": True},
        {"target": "index.html", "check_interactions": "true"},
        {"target": "index.html", "check_dark": "yes"},
        {"target": "index.html", "check_mobile": 0},
        {"target": "index.html", "sweep_widths": "true"},
        {"target": "index.html", "offline": 1},
        {"target": "index.html", "cloak_min_words": -1},
        {"target": "index.html", "viewports": [[True, 900]]},
        {"target": "index.html", "viewports": [[100000, 900]]},
        {"target": "https://example.com", "entry_paths": ["a.html"]},
    ):
        resp = handle_message({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "domguard_check", "arguments": bad_args},
        })
        assert resp is not None and resp["result"]["isError"] is True, f"Expected error for {bad_args}"
