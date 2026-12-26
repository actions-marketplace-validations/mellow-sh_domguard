"""Security containment and permissive-license dependency hygiene tests."""

from __future__ import annotations

import importlib.metadata as md
from pathlib import Path
import re

import pytest

from domguard.physics import _is_allowed_file_url, _is_same_origin, check_site

_FORBIDDEN_LICENSE_RE = re.compile(r"\b(?:agpl|gpl|lgpl|sspl|cc-by-nc|cc-by-sa|proprietary)\b", re.IGNORECASE)


def test_same_origin_blocks_userinfo_port_and_host_spoofs() -> None:
    origin = "http://127.0.0.1:41234"
    assert _is_same_origin("http://127.0.0.1:41234/app.js", origin)
    assert not _is_same_origin("http://127.0.0.1:41235/app.js", origin)
    assert not _is_same_origin("https://127.0.0.1:41234/app.js", origin)
    assert not _is_same_origin("http://127.0.0.1@evil.example/app.js", origin)
    assert not _is_same_origin("http://user:pass@127.0.0.1:41234/app.js", origin)
    assert not _is_same_origin("http://127.0.0.1.evil.example:41234/app.js", origin)
    assert _is_same_origin("http://example.com:80/a", "http://example.com/b")
    assert _is_same_origin("https://example.com:443/a", "https://example.com/b")


def test_file_url_containment_blocks_escape(tmp_path: Path) -> None:
    root = tmp_path / "report_dir"
    root.mkdir()
    inside = root / "report.html"
    inside.write_text("<h1>ok</h1>", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    assert _is_allowed_file_url(inside.as_uri(), root)
    assert not _is_allowed_file_url(outside.as_uri(), root)
    assert not _is_allowed_file_url("file://evil.example/c$/secret.txt", root)
    assert not _is_allowed_file_url("http://127.0.0.1:8080/admin", root)


def test_check_site_rejects_entry_path_traversal(tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (tmp_path / "outside.html").write_text("<h1>secret</h1>", encoding="utf-8")
    with pytest.raises(ValueError, match="escapes site root"):
        check_site(site, entry_paths=["../outside.html"])


def test_runtime_dependencies_are_permissive() -> None:
    # Walk the exact installed runtime dependency closure starting from domguard.
    seen: set[str] = set()
    queue = ["domguard"]
    while queue:
        pkg = queue.pop(0)
        norm = re.sub(r"[-_.]+", "-", pkg).lower()
        if norm in seen:
            continue
        seen.add(norm)
        meta = md.metadata(pkg)
        lic = " ".join(
            [
                meta.get("License-Expression") or "",
                meta.get("License") or "",
                " ".join(meta.get_all("Classifier") or []),
            ]
        )
        assert not _FORBIDDEN_LICENSE_RE.search(lic), f"Disallowed license on {pkg}: {lic[:200]}"
        for req in md.requires(pkg) or []:
            if "extra ==" in req:
                continue
            dep_name = re.split(r"[\s\[<>=!~;@]", req, maxsplit=1)[0].strip()
            if dep_name:
                queue.append(dep_name)
    assert {"domguard", "playwright", "coloraide", "selectolax", "markdown-it-py"} <= seen
