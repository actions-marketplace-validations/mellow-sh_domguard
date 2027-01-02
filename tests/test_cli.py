"""CLI contract tests: exit codes, formats, NO_COLOR compliance, stdout/stderr separation."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples" / "broken_agent_edit"


def _run_cli(*args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "domguard.cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )


def test_cli_version_and_missing_file_fault_anatomy() -> None:
    ver = _run_cli("--version")
    assert ver.returncode == 0
    assert ver.stdout.strip() == "domguard 0.3.1"
    assert ver.stderr == ""

    miss = _run_cli("check", "does-not-exist-12345.html")
    assert miss.returncode == 2
    assert miss.stdout == ""
    assert "error[FILE_NOT_FOUND]" in miss.stderr
    assert "-->" in miss.stderr
    assert "help:" in miss.stderr


def test_cli_json_github_and_no_color(tmp_path: Path) -> None:
    baseline = str(EXAMPLES_DIR / "baseline.html")
    broken = str(EXAMPLES_DIR / "broken.html")

    ok_res = _run_cli("check", baseline, "--format", "json")
    assert ok_res.returncode == 0
    payload_ok = json.loads(ok_res.stdout)
    assert payload_ok["ok"] is True
    assert payload_ok["error_count"] == 0

    bad_res = _run_cli(
        "check", broken, "--baseline", baseline, "--format", "json", "--save-shots", str(tmp_path / "shots")
    )
    assert bad_res.returncode == 1
    payload_bad = json.loads(bad_res.stdout)
    assert payload_bad["ok"] is False
    assert payload_bad["error_count"] >= 5

    gh_res = _run_cli("check", broken, "--baseline", baseline, "--format", "github")
    assert gh_res.returncode == 1
    assert "::error " in gh_res.stdout
    assert "domguard FAIL:" in gh_res.stdout

    txt_res = _run_cli("check", broken, "--no-color", env_extra={"NO_COLOR": "1"})
    assert txt_res.returncode == 1
    assert "\033[" not in txt_res.stdout
    assert "FAIL:" in txt_res.stdout


def test_cli_diff_subcommand_no_browser(tmp_path: Path) -> None:
    b = tmp_path / "a.md"
    c = tmp_path / "b.md"
    b.write_text("Price is $25/mo and version is v1.0.0.\n", encoding="utf-8")
    c.write_text("Price is $30/mo.\n", encoding="utf-8")
    res = _run_cli("diff", str(b), str(c), "--format", "json")
    assert res.returncode == 1
    data = json.loads(res.stdout)
    assert data["error_count"] >= 2


def test_github_property_escaping_and_http_offline_routed_baseline(tmp_path: Path) -> None:
    from domguard.cli import _escape_gh_prop
    from domguard.physics import _ephemeral_http_server, check_page

    assert _escape_gh_prop("C:\\a,b:c%d\ne") == "C%3A\\a%2Cb%3Ac%25d%0Ae"

    site = tmp_path / "srv"
    site.mkdir()
    (site / "index.html").write_text(
        "<!DOCTYPE html><html><head><link rel='stylesheet' href='https://evil.example.invalid/x.css'></head>"
        "<body><p>Status: <strong>ErrLiveUrl</strong></p></body></html>",
        encoding="utf-8",
    )
    base = tmp_path / "base.html"
    base.write_text("<!DOCTYPE html><html><body><p>Must keep $123/mo</p></body></html>", encoding="utf-8")
    with _ephemeral_http_server(site) as base_url:
        rep = check_page(f"{base_url}/index.html", offline=True, baseline=base, viewports=[(1440, 900)])
    rules = {f.rule for f in rep.findings}
    assert "OFFLINE_ASSET_LEAK" in rules
    assert "RAW_DEBUG_TOKEN_LEAK" in rules
    assert "FACT_DROPPED" in rules


def test_cli_hook_install_browsers_no_allow_external_and_github_file_path(tmp_path: Path) -> None:
    from unittest.mock import MagicMock, patch

    from domguard.cli import _run_install_browsers

    # install-browsers invokes python -m playwright install chromium inside own env.
    with patch("domguard.cli.subprocess.run", return_value=MagicMock(returncode=0)) as mock_run:
        assert _run_install_browsers(with_deps=False) == 0
        args_called = mock_run.call_args.args[0]
        assert args_called == [sys.executable, "-m", "playwright", "install", "chromium"]

    # Claude Code PostToolUse hook: exit 0 clean, exit 2 + stderr on fail, exit 0 non-HTML.
    def _run_hook(file_path: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "domguard.cli", "hook"],
            input=json.dumps({"tool_input": {"file_path": file_path}}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )

    assert _run_hook(str(EXAMPLES_DIR / "baseline.html")).returncode == 0
    assert _run_hook("src/app.py").returncode == 0
    bad_hook = _run_hook(str(EXAMPLES_DIR / "broken.html"))
    assert bad_hook.returncode == 2
    assert "FAIL:" in bad_hook.stderr

    # --format github preserves relative path instead of basename.
    repo_root = Path(__file__).resolve().parents[1]
    gh = subprocess.run(
        [sys.executable, "-m", "domguard.cli", "check", "examples/broken_agent_edit/broken.html", "--format", "github", "--viewports", "1440x900"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert gh.returncode == 1
    assert "file=examples/broken_agent_edit/broken.html" in gh.stdout

    # --no-allow-external is accepted and enforced on HTTP targets.
    site = tmp_path / "no_ext"
    site.mkdir()
    (site / "index.html").write_text(
        "<!DOCTYPE html><html><head><link rel='stylesheet' href='https://evil.example.invalid/x.css'></head><body><p>ok</p></body></html>",
        encoding="utf-8",
    )
    from domguard.physics import _ephemeral_http_server

    with _ephemeral_http_server(site) as base_url:
        res_no_ext = _run_cli("check", f"{base_url}/index.html", "--no-allow-external", "--viewports", "1440x900")
        assert res_no_ext.returncode == 0

    # --entry rejected on non-directory target.
    res_bad_entry = _run_cli("check", str(EXAMPLES_DIR / "baseline.html"), "--entry", "other.html")
    assert res_bad_entry.returncode == 2


def test_cli_stress_rtl_opt_in(tmp_path: Path) -> None:
    card = tmp_path / "rtl_short_card.html"
    card.write_text(
        """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
          * { box-sizing: border-box; }
          body { margin: 0; padding: 16px; background: #fff; color: #111; font-family: system-ui, sans-serif; }
          .card { width: 320px; border: 1px solid #d4d4d8; border-radius: 8px; padding: 16px; }
          .card h2 { margin: 0 0 8px; font-size: 20px; line-height: 1.4; height: 28px; overflow: hidden; }
          .card p { margin: 0; font-size: 14px; line-height: 1.5; white-space: nowrap; }
        </style></head><body>
          <article class="card">
            <h2>سماعات ممتازة</h2>
            <p>شحن سريع</p>
          </article>
        </body></html>""",
        encoding="utf-8",
    )
    res_off = _run_cli("check", str(card), "--viewports", "390x844", "--format", "json")
    assert res_off.returncode == 0, res_off.stdout
    data_off = json.loads(res_off.stdout)
    assert data_off["ok"] is True
    assert data_off["error_count"] == 0

    res_on = _run_cli("check", str(card), "--viewports", "390x844", "--stress-rtl", "--format", "json")
    assert res_on.returncode == 1, res_on.stdout
    data_on = json.loads(res_on.stdout)
    assert data_on["ok"] is False
    assert any(f["rule"] == "STRESS_RTL" for f in data_on["findings"]), data_on["findings"]


def test_cli_v03_flags_and_settle_ms_bounds(tmp_path: Path) -> None:
    bad_settle = _run_cli("check", str(EXAMPLES_DIR / "baseline.html"), "--settle-ms", "-1")
    assert bad_settle.returncode == 2
    assert "INVALID_ARGUMENT" in bad_settle.stderr

    bad_settle_hi = _run_cli("check", str(EXAMPLES_DIR / "baseline.html"), "--settle-ms", "20000")
    assert bad_settle_hi.returncode == 2
    assert "INVALID_ARGUMENT" in bad_settle_hi.stderr

    clean_file = tmp_path / "clean_v03.html"
    clean_file.write_text(
        """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>
          :root { color-scheme: light dark; --bg: #fff; --fg: #0f172a; --accent: #0f766e; }
          @media (prefers-color-scheme: dark) { :root { --bg: #0f172a; --fg: #f8fafc; --accent: #2dd4bf; } }
          * { box-sizing: border-box; }
          body { margin: 0; padding: 20px; background: var(--bg); color: var(--fg); font-family: system-ui, sans-serif; }
          .note { border-inline-start: 3px solid var(--accent); padding-block: 10px; padding-inline-start: 14px; padding-inline-end: 10px; }
        </style></head><body><h1>Clean v0.3.0</h1><p class="note">Logical CSS stays symmetric.</p></body></html>""",
        encoding="utf-8",
    )
    res_ok = _run_cli(
        "check",
        str(clean_file),
        "--viewports",
        "1440x900",
        "--diff-rtl",
        "--check-agent-stability",
        "--settle-ms",
        "150",
        "--check-interactions",
        "--check-dark",
        "--check-mobile",
        "--sweep-widths",
        "--format",
        "json",
    )
    assert res_ok.returncode == 0, res_ok.stdout
    data = json.loads(res_ok.stdout)
    assert "390x844" in data["viewports"]
    vp_meta = data["metrics"]["clean_v03.html"]["viewports"]["1440x900"]
    assert "diff_rtl" in vp_meta
    assert "agent_stability" in vp_meta
    assert "sweep_widths" in vp_meta
    assert vp_meta["sweep_widths"]["reloads"] == 0
    assert "check_interactions" in vp_meta
    assert "1440x900@dark" in data["metrics"]["clean_v03.html"]["viewports"]
