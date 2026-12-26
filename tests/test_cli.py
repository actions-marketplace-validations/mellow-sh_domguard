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
    assert ver.stdout.strip() == "domguard 0.1.0"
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
