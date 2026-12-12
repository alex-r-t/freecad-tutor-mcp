"""Safe GitHub Releases self-updater for FreeCAD Tutor MCP.

Checks and installs tagged GitHub Releases from ``alex-r-t/freecad-tutor-mcp``
without requiring Git on the student's machine. Designed to tolerate locked
``freecad-tutor-mcp.exe`` processes on Windows while Claude Desktop is running.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from freecad_tutor_mcp import PROTOCOL_VERSION

GITHUB_OWNER = "alex-r-t"
GITHUB_REPO = "freecad-tutor-mcp"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
_TRUSTED_ARCHIVE_PREFIX = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/archive/refs/tags/"
_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[.-]([0-9A-Za-z.]+))?$")

_MANAGED_DIRS = ("src", "freecad_addon", "tests")
_MANAGED_FILES = (
    "pyproject.toml",
    "README.md",
    "CLAUDE_PROJECT_INSTRUCTIONS.md",
    "LICENSE",
    "NOTICE",
    "install.bat",
    "install.ps1",
)


class UpdateError(RuntimeError):
    """Raised when checking or installing a release fails."""


def get_installed_version() -> str:
    """Return the running package version (falling back to PROTOCOL_VERSION)."""
    try:
        return importlib.metadata.version("freecad-tutor-mcp")
    except importlib.metadata.PackageNotFoundError:
        return PROTOCOL_VERSION


def _parse_version_tuple(raw: str) -> tuple[int, int, int, int, str]:
    """Parse ``v0.4.0`` / ``0.4.0-rc1`` into a sortable tuple (stable > prerelease)."""
    text = (raw or "").strip()
    match = _TAG_RE.match(text)
    if not match:
        raise UpdateError(f"Invalid semantic version/tag format: {raw!r}")
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    pre = match.group(4) or ""
    # Stable releases (no prerelease suffix) sort higher than prereleases with same M.m.p
    is_stable = 1 if not pre else 0
    return (major, minor, patch, is_stable, pre)


def _repo_root() -> Path:
    """Locate the local freecad-tutor-mcp root directory containing src/ and pyproject.toml."""
    root = Path(__file__).resolve().parents[2]
    if not (root / "pyproject.toml").is_file() or not (root / "src" / "freecad_tutor_mcp").is_dir():
        raise UpdateError(
            f"Cannot update in place from '{root}' because expected project layout is missing."
        )
    return root


def _fetch_json(url: str, timeout: float = 12.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{GITHUB_REPO}/{PROTOCOL_VERSION}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(
                f"No GitHub Releases have been published yet at https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases."
            ) from exc
        raise UpdateError(f"GitHub API request failed (HTTP {exc.code}): {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError(f"Could not reach GitHub Releases ({exc}). Check your internet connection.") from exc


def _download_file(url: str, dest: Path, timeout: float = 30.0) -> None:
    if not url.startswith(_TRUSTED_ARCHIVE_PREFIX):
        raise UpdateError(f"Refusing untrusted download URL: {url}")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"{GITHUB_REPO}/{PROTOCOL_VERSION}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as out:
            shutil.copyfileobj(resp, out)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError(f"Failed to download release archive ({exc}).") from exc


def _safe_extract_zip(zip_path: Path, extract_dir: Path) -> Path:
    """Extract a GitHub tag archive safely (preventing ZipSlip traversal) and return the root folder."""
    base_resolved = extract_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = (extract_dir / member.filename).resolve()
            if not target.is_relative_to(base_resolved):
                raise UpdateError(f"Blocked unsafe zip path traversal entry: {member.filename}")
        zf.extractall(extract_dir)

    candidates = [
        p for p in extract_dir.iterdir()
        if p.is_dir() and (p / "pyproject.toml").is_file() and (p / "freecad_addon" / "InitGui.py").is_file()
    ]
    if not candidates:
        raise UpdateError("Downloaded archive is missing pyproject.toml or freecad_addon/InitGui.py.")
    return candidates[0]


def _read_dependencies(pyproject_path: Path) -> list[str]:
    try:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        deps = data.get("project", {}).get("dependencies", [])
        return sorted(str(d).strip() for d in deps)
    except Exception:
        return []


_VERSIONED_APPDATA_RE = re.compile(r"^v(\d+)-(\d+)$")


def _appdata_version_key(path: Path) -> tuple[int, int]:
    """Return numeric ``(major, minor)`` for ``v26-3`` / ``v1-1`` directories."""
    match = _VERSIONED_APPDATA_RE.match(path.name)
    if not match:
        return (-1, -1)
    return (int(match.group(1)), int(match.group(2)))


def _find_freecad_addon_targets() -> list[Path]:
    """Find installed FreeCADTutorMCP workbench directories under %APPDATA%\\FreeCAD."""
    appdata = os.environ.get("APPDATA", "").strip()
    if not appdata:
        return []
    fc_root = Path(appdata) / "FreeCAD"
    if not fc_root.is_dir():
        return []

    targets: list[Path] = []
    # Check versioned folders first (v26-3, v1-1, v1-0, ...) numerically descending, then unversioned Mod/
    versioned_dirs = sorted(
        (d for d in fc_root.iterdir() if d.is_dir() and _VERSIONED_APPDATA_RE.match(d.name)),
        key=_appdata_version_key,
        reverse=True,
    )
    for candidate in versioned_dirs + [fc_root]:
        addon_dir = candidate / "Mod" / "FreeCADTutorMCP"
        if addon_dir.is_dir():
            targets.append(addon_dir)
    return targets


def _is_devlink_addon(addon_dir: Path, repo_addon_src: Path) -> bool:
    """Detect whether an existing Mod/FreeCADTutorMCP/InitGui.py is a thin -DevLink loader."""
    init_py = addon_dir / "InitGui.py"
    if not init_py.is_file():
        return False
    try:
        text = init_py.read_text(encoding="utf-8", errors="ignore")
        return str(repo_addon_src) in text and "freecad_addon" in text and len(text) < 1500
    except OSError:
        return False


def _sync_tree(src_root: Path, dst_root: Path) -> None:
    """Copy managed project directories and files from `src_root` into `dst_root`."""
    for rel_dir in _MANAGED_DIRS:
        src_dir = src_root / rel_dir
        if src_dir.is_dir():
            shutil.copytree(src_dir, dst_root / rel_dir, dirs_exist_ok=True)
    for rel_file in _MANAGED_FILES:
        src_file = src_root / rel_file
        if src_file.is_file():
            shutil.copy2(src_file, dst_root / rel_file)


def _sync_addon_to_freecad(repo_root: Path) -> list[str]:
    """Sync updated `freecad_addon` files into all detected FreeCAD Mod installs."""
    src_addon = repo_root / "freecad_addon"
    synced: list[str] = []
    for target in _find_freecad_addon_targets():
        if _is_devlink_addon(target, src_addon):
            synced.append(f"{target} (DevLink)")
            continue
        shutil.copytree(src_addon, target, dirs_exist_ok=True)
        synced.append(str(target))
    return synced


def _refresh_editable_metadata(repo_root: Path, deps_changed: bool) -> tuple[bool, str | None]:
    """Best-effort refresh of `.venv` package metadata; avoids touching locked .exe shims when possible."""
    uv_exe = shutil.which("uv") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "uv" / "uv.exe")
    venv_py = repo_root / ".venv" / "Scripts" / "python.exe"
    if not venv_py.is_file():
        return False, "No local .venv python found; run install.bat to rebuild .venv."

    # Only run `uv pip install` automatically when dependencies changed or uv is available,
    # avoiding WinError 5/32 failures if freecad-tutor-mcp.exe is locked by Claude Desktop.
    if not deps_changed:
        return True, None

    if Path(uv_exe).is_file() or shutil.which("uv"):
        cmd = [str(uv_exe), "pip", "install", "--python", str(venv_py), "-e", str(repo_root)]
    else:
        cmd = [str(venv_py), "-m", "pip", "install", "-e", str(repo_root)]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode == 0:
        return True, None
    return False, (
        "Dependencies changed in this release, and updating `.venv` while Claude Desktop is open hit a file lock. "
        "Close Claude Desktop completely (tray -> Quit) and double-click `install.bat` once."
    )


def check_for_updates() -> dict[str, Any]:
    """Check GitHub Releases for a newer version of FreeCAD Tutor MCP."""
    current = get_installed_version()
    current_tuple = _parse_version_tuple(current)

    release = _fetch_json(LATEST_RELEASE_API)
    tag = str(release.get("tag_name") or "").strip()
    if not tag or not _TAG_RE.match(tag):
        raise UpdateError(f"Latest GitHub release returned invalid tag_name: {tag!r}")

    latest_ver = tag.lstrip("v")
    latest_tuple = _parse_version_tuple(tag)
    update_available = latest_tuple > current_tuple

    return {
        "current_version": current,
        "latest_version": latest_ver,
        "latest_tag": tag,
        "update_available": update_available,
        "release_title": release.get("name") or tag,
        "release_notes": (release.get("body") or "").strip(),
        "published_at": release.get("published_at"),
        "release_url": release.get("html_url") or f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/tag/{tag}",
    }


def update_tutor_mcp(force: bool = False) -> dict[str, Any]:
    """Download and install the latest GitHub Release of FreeCAD Tutor MCP."""
    status = check_for_updates()
    if not status["update_available"] and not force:
        return {
            "updated": False,
            "already_up_to_date": True,
            **status,
            "message": f"Already running the latest release ({status['latest_tag']}).",
        }

    repo_root = _repo_root()
    tag = status["latest_tag"]
    archive_url = f"{_TRUSTED_ARCHIVE_PREFIX}{tag}.zip"
    deps_before = _read_dependencies(repo_root / "pyproject.toml")

    with tempfile.TemporaryDirectory(prefix="freecad_tutor_update_") as tmp:
        tmp_path = Path(tmp)
        zip_path = tmp_path / f"{tag}.zip"
        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)

        _download_file(archive_url, zip_path)
        staged_root = _safe_extract_zip(zip_path, extract_dir)
        deps_after = _read_dependencies(staged_root / "pyproject.toml")
        deps_changed = deps_before != deps_after

        # Snapshot pre-update files cleanly before overwriting in place.
        backup_dir = repo_root / ".update_backup"
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
        _sync_tree(repo_root, backup_dir)

        _sync_tree(staged_root, repo_root)

    synced_mod_dirs = _sync_addon_to_freecad(repo_root)
    venv_ok, venv_note = _refresh_editable_metadata(repo_root, deps_changed=deps_changed)

    next_steps = [
        "1. Restart FreeCAD so the updated FreeCADTutorMCP workbench loads.",
        "2. Fully quit Claude Desktop (right-click the tray icon -> Quit) and reopen it.",
    ]
    if venv_note:
        next_steps.append(f"3. {venv_note}")

    return {
        "updated": True,
        "previous_version": status["current_version"],
        "installed_version": status["latest_version"],
        "installed_tag": tag,
        "release_notes": status["release_notes"],
        "synced_freecad_mod_dirs": synced_mod_dirs,
        "dependencies_changed": deps_changed,
        "venv_refreshed": venv_ok,
        "backup_dir": str(backup_dir),
        "restart_required": True,
        "next_steps": next_steps,
    }
