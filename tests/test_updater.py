"""Unit tests for the GitHub Releases updater module."""

import zipfile
from pathlib import Path

import pytest

from freecad_tutor_mcp import updater


def test_version_tuple_ordering():
    assert updater._parse_version_tuple("v0.4.1") > updater._parse_version_tuple("0.4.0")
    assert updater._parse_version_tuple("v0.4.0") > updater._parse_version_tuple("v0.4.0-rc1")
    assert updater._parse_version_tuple("v0.4.0-rc1") > updater._parse_version_tuple("0.3.9")
    with pytest.raises(updater.UpdateError):
        updater._parse_version_tuple("not-a-version")


def test_check_for_updates_detects_newer_release(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(updater, "get_installed_version", lambda: "0.4.0")
    monkeypatch.setattr(
        updater,
        "_fetch_json",
        lambda url: {
            "tag_name": "v0.4.1",
            "name": "v0.4.1 Bugfix",
            "body": "Fixes sketch constraints.",
            "published_at": "2026-12-12T12:00:00Z",
            "html_url": "https://github.com/alex-r-t/freecad-tutor-mcp/releases/tag/v0.4.1",
        },
    )
    res = updater.check_for_updates()
    assert res["update_available"] is True
    assert res["latest_version"] == "0.4.1"
    assert res["release_notes"] == "Fixes sketch constraints."

    monkeypatch.setattr(updater, "get_installed_version", lambda: "0.4.1")
    res_same = updater.check_for_updates()
    assert res_same["update_available"] is False


def test_download_url_and_zipslip_protection(tmp_path: Path):
    with pytest.raises(updater.UpdateError, match="untrusted download URL"):
        updater._download_file("https://evil.example.com/payload.zip", tmp_path / "p.zip")

    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")

    with pytest.raises(updater.UpdateError, match="traversal"):
        updater._safe_extract_zip(bad_zip, tmp_path / "out")


def test_update_tutor_mcp_syncs_repo_and_freecad_mod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Create fake local install tree + FreeCAD Mod folder + .venv stub
    repo = tmp_path / "repo"
    (repo / "src" / "freecad_tutor_mcp").mkdir(parents=True)
    (repo / "freecad_addon").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / ".venv" / "Scripts").mkdir(parents=True)
    (repo / ".venv" / "Scripts" / "python.exe").write_text("py", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nversion="0.4.0"\ndependencies=["mcp>=2.0.0"]\n', encoding="utf-8")
    (repo / "src" / "freecad_tutor_mcp" / "server.py").write_text("# old\n", encoding="utf-8")
    (repo / "freecad_addon" / "InitGui.py").write_text("# old init\n", encoding="utf-8")

    appdata = tmp_path / "AppData"
    mod_addon = appdata / "FreeCAD" / "v1-1" / "Mod" / "FreeCADTutorMCP"
    mod_addon.mkdir(parents=True)
    (mod_addon / "InitGui.py").write_text("# old mod init\n", encoding="utf-8")

    # Build a fake GitHub archive zip for v0.4.1
    archive_zip = tmp_path / "v0.4.1.zip"
    with zipfile.ZipFile(archive_zip, "w") as zf:
        prefix = "freecad-tutor-mcp-0.4.1"
        zf.writestr(f"{prefix}/pyproject.toml", '[project]\nversion="0.4.1"\ndependencies=["mcp>=2.0.0"]\n')
        zf.writestr(f"{prefix}/README.md", "# Updated README\n")
        zf.writestr(f"{prefix}/src/freecad_tutor_mcp/server.py", "# new server v0.4.1\n")
        zf.writestr(f"{prefix}/freecad_addon/InitGui.py", "# new init v0.4.1\n")

    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setattr(updater, "_repo_root", lambda: repo)
    monkeypatch.setattr(updater, "get_installed_version", lambda: "0.4.0")
    monkeypatch.setattr(
        updater,
        "_fetch_json",
        lambda url: {"tag_name": "v0.4.1", "name": "v0.4.1", "body": "New feature notes"},
    )
    monkeypatch.setattr(
        updater,
        "_download_file",
        lambda url, dest: dest.write_bytes(archive_zip.read_bytes()),
    )

    out = updater.update_tutor_mcp()
    assert out["updated"] is True
    assert out["installed_version"] == "0.4.1"
    assert out["dependencies_changed"] is False
    assert str(mod_addon) in out["synced_freecad_mod_dirs"]
    assert (repo / "src" / "freecad_tutor_mcp" / "server.py").read_text(encoding="utf-8") == "# new server v0.4.1\n"
    assert (mod_addon / "InitGui.py").read_text(encoding="utf-8") == "# new init v0.4.1\n"
    assert (repo / ".update_backup" / "freecad_addon" / "InitGui.py").read_text(encoding="utf-8") == "# old init\n"


def test_find_freecad_addon_targets_calver_and_legacy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    appdata = tmp_path / "AppData"
    for folder in ("v1-1", "v26-3", "v27-1", "v9-0"):
        (appdata / "FreeCAD" / folder / "Mod" / "FreeCADTutorMCP").mkdir(parents=True)
    (appdata / "FreeCAD" / "Mod" / "FreeCADTutorMCP").mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(appdata))

    targets = updater._find_freecad_addon_targets()
    names = [p.parts[-3] for p in targets]
    assert names == ["v27-1", "v26-3", "v9-0", "v1-1", "FreeCAD"]
