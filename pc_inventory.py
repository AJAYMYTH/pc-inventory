#!/usr/bin/env python3
"""
Cross-Platform PC Inventory Tool (Windows, macOS, Linux).

Lists and exports:
1. Installed Programs (Windows Registry/Store, macOS .app/Homebrew, Linux .desktop/Flatpak/Snap/AppImage/distro packages, plus optional global CLI packages)
2. Installed Skills across AI agents & plugins (.agents, Gemini/Antigravity, Claude, Codex, Cursor, Copilot, OpenCode, Junie, MiniMax, and optional workspace)
3. Configured MCP Servers across AI agents, IDEs, desktop apps, and enabled plugins (with secrets redacted)
"""

from __future__ import annotations

import argparse
import base64
import csv
import html
import io
import json
import os
import pathlib
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

try:
    import winreg
except ImportError:  # Allows importing/testing non-registry logic on non-Windows if needed
    winreg = None  # type: ignore[assignment]


@dataclass
class ProgramEntry:
    name: str
    version: str = ""
    publisher: str = ""
    source: str = ""
    location: str = ""
    icon_hint: str = ""
    icon_data_uri: str = ""


@dataclass
class SkillEntry:
    name: str
    agent: str
    kind: str  # installed | plugin | builtin | project
    description: str = ""
    path: str = ""
    source: str = ""


@dataclass
class McpEntry:
    name: str
    agent: str
    transport: str  # stdio | http | sse | unknown
    target: str = ""  # command + args or URL
    details: str = ""  # redacted env keys / header keys / status
    config_path: str = ""
    enabled: bool = True
    env_keys: list[str] = field(default_factory=list)
    header_keys: list[str] = field(default_factory=list)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _clean_text(value: Any, max_len: int = 0) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if max_len > 0 and len(text) > max_len:
        return text[: max_len - 3].rstrip() + "..."
    return text


def _read_json(path: pathlib.Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _read_toml(path: pathlib.Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Programs Collector
# ---------------------------------------------------------------------------

def _reg_str(key: Any, value_name: str) -> str:
    if winreg is None:
        return ""
    try:
        val, _ = winreg.QueryValueEx(key, value_name)
        return str(val).strip() if val is not None else ""
    except OSError:
        return ""


def _reg_int(key: Any, value_name: str) -> int | None:
    if winreg is None:
        return None
    try:
        val, _ = winreg.QueryValueEx(key, value_name)
        return int(val)
    except (OSError, TypeError, ValueError):
        return None


def collect_registry_programs() -> list[ProgramEntry]:
    """Collect installed Win32/desktop programs from Windows Uninstall registry hives."""
    if winreg is None:
        return []

    hives = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "Registry (System 64-bit)"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", "Registry (System 32-bit)"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "Registry (User)"),
    ]

    dedup: dict[tuple[str, str], ProgramEntry] = {}
    for root, subkey_path, source_label in hives:
        try:
            parent = winreg.OpenKey(root, subkey_path)
        except OSError:
            continue

        with parent:
            subkey_count = winreg.QueryInfoKey(parent)[0]
            for idx in range(subkey_count):
                try:
                    sub_name = winreg.EnumKey(parent, idx)
                    with winreg.OpenKey(parent, sub_name) as item_key:
                        display_name = _reg_str(item_key, "DisplayName")
                        if not display_name:
                            continue
                        if _reg_int(item_key, "SystemComponent") == 1:
                            continue
                        if _reg_str(item_key, "ParentKeyName"):
                            continue
                        release_type = _reg_str(item_key, "ReleaseType").lower()
                        if release_type in {"update", "hotfix", "security update"}:
                            continue

                        version = _reg_str(item_key, "DisplayVersion")
                        publisher = _reg_str(item_key, "Publisher")
                        install_loc = _reg_str(item_key, "InstallLocation")
                        uninstall_str = _reg_str(item_key, "UninstallString")
                        display_icon = _reg_str(item_key, "DisplayIcon")
                        location = install_loc or uninstall_str
                        key = (display_name.lower(), version.lower())
                        existing = dedup.get(key)
                        if existing is None:
                            dedup[key] = ProgramEntry(
                                name=display_name,
                                version=version,
                                publisher=publisher,
                                source=source_label,
                                location=location,
                                icon_hint=display_icon,
                            )
                        else:
                            if not existing.publisher and publisher:
                                existing.publisher = publisher
                            if not existing.location and location:
                                existing.location = location
                            if not existing.icon_hint and display_icon:
                                existing.icon_hint = display_icon
                except OSError:
                    continue

    return sorted(dedup.values(), key=lambda p: (p.name.lower(), p.version.lower()))


def _clean_appx_publisher(publisher: str) -> str:
    match = re.search(r"(?:^|,\s*)CN=([^,]+)", publisher or "")
    return match.group(1).strip() if match else publisher.strip()


def parse_appx_json(raw_json: str) -> list[ProgramEntry]:
    """Parse JSON output from PowerShell Get-AppxPackage."""
    raw_json = raw_json.strip()
    if not raw_json:
        return []
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return []

    items = data if isinstance(data, list) else [data]
    results: list[ProgramEntry] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        if not name:
            continue
        results.append(
            ProgramEntry(
                name=name,
                version=str(item.get("Version") or "").strip(),
                publisher=_clean_appx_publisher(str(item.get("Publisher") or "")),
                source="Microsoft Store",
                location=str(item.get("InstallLocation") or "").strip(),
            )
        )
    return results


def collect_store_programs() -> list[ProgramEntry]:
    """Collect non-framework Microsoft Store apps via Windows PowerShell."""
    ps_exe = shutil.which("powershell") or shutil.which("pwsh")
    if not ps_exe:
        return []
    cmd = [
        ps_exe,
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        (
            "Get-AppxPackage | "
            "Where-Object { -not $_.IsFramework -and $_.SignatureKind -eq 'Store' } | "
            "Select-Object Name, Version, Publisher, InstallLocation | "
            "ConvertTo-Json -Compress"
        ),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            return []
        return sorted(parse_appx_json(proc.stdout), key=lambda p: p.name.lower())
    except Exception:
        return []


def _resolve_appdata(home: pathlib.Path, appdata: pathlib.Path | None = None) -> pathlib.Path | None:
    if appdata is not None:
        return appdata
    if sys.platform == "win32" and home == pathlib.Path.home():
        env_appdata = os.environ.get("APPDATA", "")
        if env_appdata:
            return pathlib.Path(env_appdata)
    candidate = home / "AppData" / "Roaming"
    return candidate if candidate.is_dir() else None


def _resolve_user_config_dirs(home: pathlib.Path, appdata: pathlib.Path | None = None) -> list[tuple[str, pathlib.Path]]:
    """Return platform-appropriate IDE/desktop config roots for Windows, macOS, and Linux."""
    dirs: list[tuple[str, pathlib.Path]] = []
    resolved_appdata = _resolve_appdata(home, appdata)
    if resolved_appdata:
        dirs.append(("appdata", resolved_appdata))

    mac_app_support = home / "Library" / "Application Support"
    if mac_app_support.is_dir():
        dirs.append(("macos", mac_app_support))

    xdg_env = os.environ.get("XDG_CONFIG_HOME", "") if home == pathlib.Path.home() else ""
    xdg_cfg = pathlib.Path(xdg_env) if xdg_env else (home / ".config")
    if xdg_cfg.is_dir():
        dirs.append(("linux-xdg", xdg_cfg))
    return dirs


def _scan_node_modules_dir(npm_root: pathlib.Path, source_label: str) -> list[ProgramEntry]:
    entries: list[ProgramEntry] = []
    if not npm_root.is_dir():
        return entries
    for pkg_dir in sorted(npm_root.iterdir()):
        if pkg_dir.name.startswith(".") or not pkg_dir.is_dir():
            continue
        if pkg_dir.name.startswith("@"):
            for scoped_dir in sorted(pkg_dir.iterdir()):
                if scoped_dir.name.startswith(".") or not scoped_dir.is_dir():
                    continue
                pkg = _read_json(scoped_dir / "package.json")
                if isinstance(pkg, dict):
                    entries.append(ProgramEntry(
                        name=str(pkg.get("name") or f"{pkg_dir.name}/{scoped_dir.name}"),
                        version=str(pkg.get("version") or ""),
                        source=source_label,
                        location=str(scoped_dir),
                    ))
        else:
            pkg = _read_json(pkg_dir / "package.json")
            if isinstance(pkg, dict):
                entries.append(ProgramEntry(
                    name=str(pkg.get("name") or pkg_dir.name),
                    version=str(pkg.get("version") or ""),
                    source=source_label,
                    location=str(pkg_dir),
                ))
    return entries


def collect_cli_packages(home: pathlib.Path, appdata: pathlib.Path | None = None) -> list[ProgramEntry]:
    """Collect globally installed CLI tools/packages from common developer ecosystems."""
    entries: list[ProgramEntry] = []
    resolved_appdata = _resolve_appdata(home, appdata)

    # Cargo crates (~/.cargo/.crates.toml)
    cargo_toml = _read_toml(home / ".cargo" / ".crates.toml")
    if cargo_toml and isinstance(cargo_toml.get("v1"), dict):
        for pkg_key in cargo_toml["v1"]:
            parts = str(pkg_key).split()
            name = parts[0] if parts else str(pkg_key)
            version = parts[1] if len(parts) > 1 else ""
            entries.append(ProgramEntry(name=name, version=version, source="CLI (cargo)", location=str(home / ".cargo" / "bin")))

    # Scoop apps (~/scoop/apps, Windows)
    scoop_apps = home / "scoop" / "apps"
    if scoop_apps.is_dir():
        for app_dir in sorted(scoop_apps.iterdir()):
            if not app_dir.is_dir() or app_dir.name.lower() == "scoop":
                continue
            manifest = _read_json(app_dir / "current" / "manifest.json")
            ver = str(manifest.get("version") or "") if isinstance(manifest, dict) else ""
            entries.append(ProgramEntry(name=app_dir.name, version=ver, source="CLI (scoop)", location=str(app_dir)))

    # Global npm packages across Windows, macOS, and Linux
    npm_roots: list[pathlib.Path] = []
    if resolved_appdata:
        npm_roots.append(resolved_appdata / "npm" / "node_modules")
    for unix_npm in (
        home / ".npm-global" / "lib" / "node_modules",
        home / ".local" / "lib" / "node_modules",
        pathlib.Path("/opt/homebrew/lib/node_modules"),
        pathlib.Path("/usr/local/lib/node_modules"),
        pathlib.Path("/usr/lib/node_modules"),
    ):
        if unix_npm.is_dir():
            npm_roots.append(unix_npm)
    seen_npm: set[str] = set()
    for nr in npm_roots:
        for entry in _scan_node_modules_dir(nr, "CLI (npm -g)"):
            if entry.name not in seen_npm:
                seen_npm.add(entry.name)
                entries.append(entry)

    # Global bun packages (~/.bun/install/global/package.json)
    bun_pkg = _read_json(home / ".bun" / "install" / "global" / "package.json")
    if isinstance(bun_pkg, dict) and isinstance(bun_pkg.get("dependencies"), dict):
        for pkg_name, pkg_ver in sorted(bun_pkg["dependencies"].items()):
            entries.append(ProgramEntry(
                name=str(pkg_name),
                version=str(pkg_ver),
                source="CLI (bun -g)",
                location=str(home / ".bun" / "install" / "global"),
            ))

    # uv tools
    uv_candidates = [home / ".local" / "share" / "uv" / "tools"]
    if resolved_appdata:
        uv_candidates.append(resolved_appdata / "uv" / "tools")
    for uv_dir in uv_candidates:
        if uv_dir.is_dir():
            for tool_dir in sorted(uv_dir.iterdir()):
                if tool_dir.is_dir():
                    entries.append(ProgramEntry(name=tool_dir.name, source="CLI (uv tool)", location=str(tool_dir)))

    # pipx venvs (~/.local/share/pipx/venvs or ~/.local/pipx/venvs)
    for pipx_dir in (home / ".local" / "share" / "pipx" / "venvs", home / ".local" / "pipx" / "venvs"):
        if pipx_dir.is_dir():
            for venv_dir in sorted(pipx_dir.iterdir()):
                if venv_dir.is_dir():
                    entries.append(ProgramEntry(name=venv_dir.name, source="CLI (pipx)", location=str(venv_dir)))

    # Chocolatey packages (Windows)
    choco_lib = pathlib.Path(os.environ.get("ChocolateyInstall", r"C:\ProgramData\chocolatey")) / "lib"
    if sys.platform == "win32" and choco_lib.is_dir():
        for pkg_dir in sorted(choco_lib.iterdir()):
            if pkg_dir.is_dir() and not pkg_dir.name.startswith("."):
                entries.append(ProgramEntry(name=pkg_dir.name, source="CLI (choco)", location=str(pkg_dir)))

    return sorted(entries, key=lambda p: (p.source.lower(), p.name.lower()))


# ---------------------------------------------------------------------------
# macOS & Linux Programs Collectors
# ---------------------------------------------------------------------------

def parse_macos_app_bundle(app_dir: pathlib.Path, source_label: str = "macOS App") -> ProgramEntry | None:
    """Parse a macOS .app bundle using Info.plist."""
    plist_path = app_dir / "Contents" / "Info.plist"
    if not plist_path.is_file():
        return ProgramEntry(name=app_dir.stem, source=source_label, location=str(app_dir))
    try:
        with plist_path.open("rb") as fh:
            info = plistlib.load(fh)
    except Exception:
        return ProgramEntry(name=app_dir.stem, source=source_label, location=str(app_dir))

    name = str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or app_dir.stem).strip()
    version = str(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or "").strip()
    bundle_id = str(info.get("CFBundleIdentifier") or "").strip()
    icon_file = str(info.get("CFBundleIconFile") or info.get("CFBundleIconName") or "").strip()
    icon_hint = ""
    if icon_file:
        res_dir = app_dir / "Contents" / "Resources"
        for cand_name in (icon_file, f"{icon_file}.icns", f"{icon_file}.png"):
            cand = res_dir / cand_name
            if cand.is_file():
                icon_hint = str(cand)
                break
    return ProgramEntry(
        name=name,
        version=version,
        publisher=bundle_id,
        source=source_label,
        location=str(app_dir),
        icon_hint=icon_hint,
    )


def _run_cmd_lines(cmd: list[str], timeout: int = 12) -> list[str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            return []
        return [line for line in proc.stdout.splitlines() if line.strip()]
    except Exception:
        return []


def collect_homebrew_programs() -> list[ProgramEntry]:
    brew_exe = shutil.which("brew")
    if not brew_exe:
        return []
    entries: list[ProgramEntry] = []
    for flag, label in (("--formula", "Homebrew Formula"), ("--cask", "Homebrew Cask")):
        for line in _run_cmd_lines([brew_exe, "list", flag, "--versions"]):
            parts = line.split()
            if parts:
                entries.append(ProgramEntry(name=parts[0], version=parts[-1] if len(parts) > 1 else "", source=label))
    return entries


def collect_macos_programs(home: pathlib.Path, include_system_packages: bool = False) -> list[ProgramEntry]:
    entries: list[ProgramEntry] = []
    seen_apps: set[str] = set()
    app_roots = [
        (pathlib.Path("/Applications"), "macOS App"),
        (pathlib.Path("/System/Applications"), "macOS System App"),
        (home / "Applications", "macOS User App"),
    ]
    for root, label in app_roots:
        if not root.is_dir():
            continue
        for item in sorted(root.iterdir()):
            if item.suffix == ".app" and item.is_dir():
                entry = parse_macos_app_bundle(item, label)
                if entry and entry.name.lower() not in seen_apps:
                    seen_apps.add(entry.name.lower())
                    entries.append(entry)
    if include_system_packages or shutil.which("brew"):
        entries.extend(collect_homebrew_programs())
    return entries


def parse_desktop_entry(path: pathlib.Path, source_label: str = "Linux Desktop App") -> ProgramEntry | None:
    """Parse an XDG .desktop entry into a ProgramEntry."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None

    in_main = False
    fields: dict[str, str] = {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            in_main = line == "[Desktop Entry]"
            continue
        if not in_main or "=" not in line:
            continue
        key, val = line.split("=", 1)
        fields.setdefault(key.strip(), val.strip())

    if fields.get("NoDisplay", "").lower() == "true" or fields.get("Hidden", "").lower() == "true":
        return None
    if fields.get("Type", "Application") != "Application":
        return None
    name = fields.get("Name", "").strip()
    if not name:
        return None
    return ProgramEntry(
        name=name,
        publisher=fields.get("Categories", "").split(";")[0] if fields.get("Categories") else "",
        source=source_label,
        location=str(path),
        icon_hint=fields.get("Icon", "").strip(),
    )


def collect_linux_desktop_apps(home: pathlib.Path) -> list[ProgramEntry]:
    data_dirs = [
        (pathlib.Path("/usr/share/applications"), "Linux Desktop App"),
        (pathlib.Path("/usr/local/share/applications"), "Linux Desktop App"),
        (home / ".local" / "share" / "applications", "Linux User App"),
        (pathlib.Path("/var/lib/flatpak/exports/share/applications"), "Flatpak Desktop"),
        (home / ".local" / "share" / "flatpak" / "exports" / "share" / "applications", "Flatpak Desktop"),
        (pathlib.Path("/var/lib/snapd/desktop/applications"), "Snap Desktop"),
    ]
    dedup: dict[str, ProgramEntry] = {}
    for app_dir, label in data_dirs:
        if not app_dir.is_dir():
            continue
        for desktop_file in sorted(app_dir.glob("*.desktop")):
            entry = parse_desktop_entry(desktop_file, label)
            if entry:
                dedup.setdefault(entry.name.lower(), entry)
    return list(dedup.values())


def parse_distro_packages_output(tool: str, text: str) -> list[ProgramEntry]:
    """Parse output from common Linux distro package managers (dpkg-query, rpm, pacman, apk, xbps-query)."""
    entries: list[ProgramEntry] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if tool in {"dpkg-query", "rpm"}:
            parts = line.split("\t")
            entries.append(ProgramEntry(
                name=parts[0].strip(),
                version=parts[1].strip() if len(parts) > 1 else "",
                publisher=parts[2].strip() if len(parts) > 2 else "",
                source=f"Linux ({tool})",
            ))
        elif tool == "pacman":
            parts = line.split(None, 1)
            entries.append(ProgramEntry(name=parts[0], version=parts[1] if len(parts) > 1 else "", source="Linux (pacman)"))
        elif tool == "apk":
            m = re.match(r"^(.+?)-(\d[^-]*-r\d+)$", line)
            name, ver = (m.group(1), m.group(2)) if m else (line, "")
            entries.append(ProgramEntry(name=name, version=ver, source="Linux (apk)"))
        elif tool == "xbps-query":
            parts = line.split()
            pkg_full = parts[1] if len(parts) > 1 else parts[0]
            m = re.match(r"^(.+)-([^-]+)$", pkg_full)
            name, ver = (m.group(1), m.group(2)) if m else (pkg_full, "")
            entries.append(ProgramEntry(name=name, version=ver, source="Linux (xbps)"))
    return entries


def collect_linux_programs(home: pathlib.Path, include_system_packages: bool = False) -> list[ProgramEntry]:
    entries = collect_linux_desktop_apps(home)
    existing_names = {e.name.lower() for e in entries}

    flatpak_exe = shutil.which("flatpak")
    if flatpak_exe:
        for line in _run_cmd_lines([flatpak_exe, "list", "--app", "--columns=name,application,version"]):
            parts = line.split("\t")
            name = parts[0].strip()
            if name and name.lower() not in existing_names:
                existing_names.add(name.lower())
                entries.append(ProgramEntry(
                    name=name,
                    version=parts[2].strip() if len(parts) > 2 else "",
                    publisher=parts[1].strip() if len(parts) > 1 else "",
                    source="Flatpak",
                ))

    snap_exe = shutil.which("snap")
    if snap_exe:
        for line in _run_cmd_lines([snap_exe, "list"])[1:]:
            parts = line.split()
            if parts and parts[0].lower() not in existing_names:
                existing_names.add(parts[0].lower())
                entries.append(ProgramEntry(
                    name=parts[0],
                    version=parts[1] if len(parts) > 1 else "",
                    publisher=parts[4] if len(parts) > 4 else "",
                    source="Snap",
                ))

    for ai_dir in (home / "Applications", home / ".local" / "bin"):
        if ai_dir.is_dir():
            for p in sorted(ai_dir.glob("*.AppImage")):
                entries.append(ProgramEntry(name=p.stem, source="AppImage", location=str(p)))

    if shutil.which("brew"):
        entries.extend(collect_homebrew_programs())

    if include_system_packages:
        distro_cmds = [
            ("dpkg-query", ["dpkg-query", "-W", "-f=${Package}\t${Version}\t${Maintainer}\n"]),
            ("rpm", ["rpm", "-qa", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\t%{VENDOR}\n"]),
            ("pacman", ["pacman", "-Q"]),
            ("apk", ["apk", "info", "-v"]),
            ("xbps-query", ["xbps-query", "-l"]),
        ]
        for tool, cmd in distro_cmds:
            exe = shutil.which(tool)
            if exe:
                lines = _run_cmd_lines([exe, *cmd[1:]], timeout=20)
                if lines:
                    entries.extend(parse_distro_packages_output(tool, "\n".join(lines)))

        gentoo_db = pathlib.Path("/var/db/pkg")
        if gentoo_db.is_dir():
            for cat in sorted(gentoo_db.iterdir()):
                if cat.is_dir():
                    for pkg in sorted(cat.iterdir()):
                        if pkg.is_dir():
                            entries.append(ProgramEntry(name=f"{cat.name}/{pkg.name}", source="Linux (portage)", location=str(pkg)))

        nix_exe = shutil.which("nix-env")
        if nix_exe:
            for line in _run_cmd_lines([nix_exe, "-q"]):
                entries.append(ProgramEntry(name=line.strip(), source="Linux (nix)"))

    return entries


def collect_programs(
    home: pathlib.Path,
    include_store: bool = True,
    include_cli_tools: bool = False,
    include_system_packages: bool = False,
) -> list[ProgramEntry]:
    programs: list[ProgramEntry] = []
    if sys.platform == "win32":
        programs.extend(collect_registry_programs())
        if include_store:
            programs.extend(collect_store_programs())
    elif sys.platform == "darwin":
        programs.extend(collect_macos_programs(home, include_system_packages=include_system_packages))
    else:
        programs.extend(collect_linux_programs(home, include_system_packages=include_system_packages))

    if include_cli_tools:
        programs.extend(collect_cli_packages(home))
    return sorted(programs, key=lambda p: (p.name.lower(), p.source.lower()))


# ---------------------------------------------------------------------------
# Windows Program Icon Extraction (for HTML export)
# ---------------------------------------------------------------------------

def _clean_icon_spec(raw: str) -> tuple[pathlib.Path | None, int]:
    """Parse a Windows DisplayIcon / command string into (path, icon_index)."""
    text = (raw or "").strip()
    if not text:
        return None, 0

    idx = 0
    # Strip trailing icon index like ",0" or ",-101"
    m_idx = re.match(r'^(.+),\s*(-?\d+)\s*$', text)
    if m_idx:
        text = m_idx.group(1).strip()
        try:
            idx = int(m_idx.group(2))
        except ValueError:
            idx = 0

    text = os.path.expandvars(text.strip().strip('"').strip("'"))
    if not text:
        return None, idx

    candidate = pathlib.Path(text)
    if candidate.is_file():
        return candidate, idx

    # Handle unquoted command strings with arguments like "C:\...\app.exe /S"
    m_exe = re.search(r'([A-Za-z]:\\[^"*?<>|\r\n]+?\.(?:exe|ico|dll))', text, re.IGNORECASE)
    if m_exe:
        p = pathlib.Path(m_exe.group(1))
        if p.is_file():
            return p, idx
    return None, idx


def _resolve_program_icon_target(program: ProgramEntry) -> tuple[pathlib.Path | None, int]:
    path, idx = _clean_icon_spec(program.icon_hint)
    if path is not None:
        return path, idx

    loc_text = os.path.expandvars((program.location or "").strip().strip('"'))
    if loc_text:
        loc_path = pathlib.Path(loc_text)
        if loc_path.is_dir():
            ico_files = sorted(loc_path.glob("*.ico"))
            if ico_files:
                return ico_files[0], 0
            exes = [
                p for p in sorted(loc_path.glob("*.exe"))
                if not re.match(r'^(unins|uninstall|setup|update)', p.name, re.IGNORECASE)
            ]
            if exes:
                return exes[0], 0
        else:
            p, _ = _clean_icon_spec(loc_text)
            if p is not None and p.name.lower() != "msiexec.exe":
                return p, 0
    return None, 0


def _pick_best_appx_logo(manifest_path: pathlib.Path) -> pathlib.Path | None:
    try:
        manifest_text = manifest_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None

    m = (
        re.search(r'Square44x44Logo="([^"]+)"', manifest_text)
        or re.search(r'Square150x150Logo="([^"]+)"', manifest_text)
        or re.search(r'<Logo>([^<]+)</Logo>', manifest_text)
    )
    if not m:
        return None

    rel = m.group(1).strip().replace("\\", "/")
    app_dir = manifest_path.parent
    exact = app_dir / rel
    if exact.is_file():
        return exact

    parent = exact.parent
    if not parent.is_dir():
        return None

    candidates = [p for p in parent.glob(f"{exact.stem}*{exact.suffix}") if p.is_file()]
    if not candidates:
        return None

    def _score(p: pathlib.Path) -> tuple[int, str]:
        n = p.name.lower()
        penalty = 100 if ("contrast-black" in n or "contrast-white" in n) else 0
        if "targetsize-48" in n:
            return (penalty + 1, n)
        if "targetsize-32" in n:
            return (penalty + 2, n)
        if "scale-200" in n:
            return (penalty + 3, n)
        if "scale-100" in n:
            return (penalty + 4, n)
        if "targetsize-24" in n:
            return (penalty + 5, n)
        return (penalty + 20, n)

    return min(candidates, key=_score)


def _file_to_data_uri(path: pathlib.Path) -> str:
    ext = path.suffix.lower()
    mime = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".svg": "image/svg+xml",
        ".ico": "image/x-icon",
    }.get(ext)
    if not mime:
        return ""
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    if not raw or len(raw) > 512_000:
        return ""
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _batch_extract_pe_icons(items: list[tuple[str, int]]) -> dict[tuple[str, int], str]:
    """Extract 32x32 PNG base64 icons for Windows .exe/.ico/.dll targets in a single PowerShell call."""
    if not items:
        return {}
    ps_exe = shutil.which("powershell") or shutil.which("pwsh")
    if not ps_exe:
        return {}

    payload = json.dumps([{"path": p, "index": idx} for p, idx in items])
    ps_script = r"""
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Drawing
$code = @'
using System;
using System.Runtime.InteropServices;
public static class WinIcon {
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    public static extern int ExtractIconEx(string lpszFile, int nIconIndex, out IntPtr phiconLarge, out IntPtr phiconSmall, uint nIcons);
    [DllImport("user32.dll")]
    public static extern bool DestroyIcon(IntPtr hIcon);
}
'@
Add-Type -TypeDefinition $code -ErrorAction SilentlyContinue
$raw = [Console]::In.ReadToEnd()
if (-not $raw) { exit 0 }
$items = $raw | ConvertFrom-Json
$out = @{}
foreach ($item in $items) {
    $p = [string]$item.path
    $idx = [int]$item.index
    $key = "$p|$idx"
    if ($out.ContainsKey($key)) { continue }
    try {
        $ico = $null
        $hLarge = [IntPtr]::Zero
        $hSmall = [IntPtr]::Zero
        if ($idx -ne 0 -or $p.ToLower().EndsWith('.dll')) {
            $count = [WinIcon]::ExtractIconEx($p, $idx, [ref]$hLarge, [ref]$hSmall, 1)
            $handle = if ($hLarge -ne [IntPtr]::Zero) { $hLarge } else { $hSmall }
            if ($handle -ne [IntPtr]::Zero) {
                $ico = [System.Drawing.Icon]::FromHandle($handle).Clone()
            }
            if ($hLarge -ne [IntPtr]::Zero) { [void][WinIcon]::DestroyIcon($hLarge) }
            if ($hSmall -ne [IntPtr]::Zero) { [void][WinIcon]::DestroyIcon($hSmall) }
        }
        if ($null -eq $ico) {
            $ico = [System.Drawing.Icon]::ExtractAssociatedIcon($p)
        }
        if ($null -ne $ico) {
            $src = $ico.ToBitmap()
            $bmp = New-Object System.Drawing.Bitmap 32, 32
            $g = [System.Drawing.Graphics]::FromImage($bmp)
            $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
            $g.DrawImage($src, 0, 0, 32, 32)
            $g.Dispose()
            $src.Dispose()
            $ico.Dispose()
            $ms = New-Object System.IO.MemoryStream
            $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
            $bmp.Dispose()
            $out[$key] = 'data:image/png;base64,' + [Convert]::ToBase64String($ms.ToArray())
            $ms.Dispose()
        }
    } catch {}
}
$out | ConvertTo-Json -Compress
"""
    try:
        proc = subprocess.run(
            [ps_exe, "-NoProfile", "-NonInteractive", "-Command", ps_script],
            input=payload,
            capture_output=True,
            text=True,
            timeout=25,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        parsed = json.loads(proc.stdout.strip())
        if not isinstance(parsed, dict):
            return {}
        result: dict[tuple[str, int], str] = {}
        for k, v in parsed.items():
            if "|" in k and isinstance(v, str) and v.startswith("data:image/"):
                p_str, idx_str = k.rsplit("|", 1)
                try:
                    result[(p_str, int(idx_str))] = v
                except ValueError:
                    continue
        return result
    except Exception:
        return {}


def _extract_macos_icns_uri(icns_path: pathlib.Path) -> str:
    sips = shutil.which("sips")
    if not sips or not icns_path.is_file():
        return ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp_path = pathlib.Path(tmp.name)
        proc = subprocess.run(
            [sips, "-s", "format", "png", "-z", "32", "32", str(icns_path), "--out", str(tmp_path)],
            capture_output=True,
            timeout=5,
        )
        if proc.returncode == 0 and tmp_path.is_file():
            return _file_to_data_uri(tmp_path)
    except Exception:
        return ""
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
    return ""


def resolve_linux_icon_file(icon_hint: str, home: pathlib.Path | None = None) -> pathlib.Path | None:
    """Resolve an XDG Desktop Icon= value (path or theme icon name) to a .svg/.png file."""
    hint = (icon_hint or "").strip()
    if not hint:
        return None
    direct = pathlib.Path(hint)
    if direct.is_absolute() and direct.is_file():
        return direct if direct.suffix.lower() in {".png", ".svg", ".jpg", ".jpeg", ".ico"} else None

    home_dir = home or pathlib.Path.home()
    icon_roots = [
        home_dir / ".local" / "share" / "icons",
        pathlib.Path("/var/lib/flatpak/exports/share/icons"),
        home_dir / ".local" / "share" / "flatpak" / "exports" / "share" / "icons",
        pathlib.Path("/usr/share/icons"),
        pathlib.Path("/usr/share/pixmaps"),
        pathlib.Path("/var/lib/snapd/desktop/icons"),
    ]
    preferred_subdirs = [
        "hicolor/scalable/apps",
        "hicolor/48x48/apps",
        "hicolor/64x64/apps",
        "hicolor/32x32/apps",
        "hicolor/128x128/apps",
        "",
    ]
    exts = (".svg", ".png")
    for root in icon_roots:
        if not root.is_dir():
            continue
        for sub in preferred_subdirs:
            base = root / sub if sub else root
            if not base.is_dir():
                continue
            for ext in exts:
                cand = base / (hint if hint.endswith(ext) else f"{hint}{ext}")
                if cand.is_file():
                    return cand
    return None


def populate_program_icons(programs: list[ProgramEntry], home: pathlib.Path | None = None) -> None:
    """Populate icon_data_uri on ProgramEntry items across Windows, macOS, and Linux."""
    if sys.platform == "darwin":
        for prog in programs:
            if prog.icon_data_uri or not prog.icon_hint:
                continue
            p = pathlib.Path(prog.icon_hint)
            if p.suffix.lower() == ".icns":
                prog.icon_data_uri = _extract_macos_icns_uri(p)
            else:
                prog.icon_data_uri = _file_to_data_uri(p)
        return

    if sys.platform != "win32":
        for prog in programs:
            if prog.icon_data_uri or not prog.icon_hint:
                continue
            icon_file = resolve_linux_icon_file(prog.icon_hint, home=home)
            if icon_file is not None:
                prog.icon_data_uri = _file_to_data_uri(icon_file)
        return

    pe_targets: list[tuple[str, int]] = []
    prog_targets: dict[int, tuple[str, int]] = {}

    for i, prog in enumerate(programs):
        if prog.icon_data_uri:
            continue
        if prog.source == "Microsoft Store" and prog.location:
            logo = _pick_best_appx_logo(pathlib.Path(prog.location) / "AppxManifest.xml")
            if logo is not None:
                uri = _file_to_data_uri(logo)
                if uri:
                    prog.icon_data_uri = uri
                    continue

        target_path, idx = _resolve_program_icon_target(prog)
        if target_path is not None:
            if target_path.suffix.lower() == ".png":
                uri = _file_to_data_uri(target_path)
                if uri:
                    prog.icon_data_uri = uri
                    continue
            key = (str(target_path), idx)
            prog_targets[i] = key
            if key not in pe_targets:
                pe_targets.append(key)

    extracted = _batch_extract_pe_icons(pe_targets)
    for idx, key in prog_targets.items():
        uri = extracted.get(key)
        if uri:
            programs[idx].icon_data_uri = uri


# ---------------------------------------------------------------------------
# Skills Collector
# ---------------------------------------------------------------------------

def parse_skill_frontmatter(text: str, fallback_name: str) -> tuple[str, str]:
    """Extract (name, description) from SKILL.md YAML frontmatter without external deps."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return fallback_name, ""

    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return fallback_name, ""

    fm_lines = lines[1:end_idx]
    name = fallback_name
    description = ""
    i = 0
    while i < len(fm_lines):
        line = fm_lines[i]
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not m:
            i += 1
            continue
        key = m.group(1).strip().lower()
        val = m.group(2).strip()

        if val in {">", ">-", "|", "|-"}:
            block: list[str] = []
            i += 1
            while i < len(fm_lines) and (fm_lines[i].startswith((" ", "\t")) or not fm_lines[i].strip()):
                if fm_lines[i].strip():
                    block.append(fm_lines[i].strip())
                i += 1
            parsed = " ".join(block)
        else:
            parsed = val.strip().strip('"').strip("'")
            i += 1

        if key == "name" and parsed:
            name = parsed
        elif key == "description" and parsed:
            description = _clean_text(parsed, max_len=140)

    return name, description


def _scan_skill_root(
    root: pathlib.Path,
    agent: str,
    kind: str,
    source_label: str = "",
    skip_dirs: set[str] | None = None,
) -> list[SkillEntry]:
    if not root.is_dir():
        return []
    results: list[SkillEntry] = []
    skip = {s.lower() for s in (skip_dirs or set())}

    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []

    for child in children:
        if child.name.lower() in skip:
            continue
        if not child.is_dir():
            continue
        skill_md = child / "SKILL.md"
        if skill_md.is_file():
            try:
                content = skill_md.read_text(encoding="utf-8", errors="replace")
                name, desc = parse_skill_frontmatter(content, child.name)
            except OSError:
                name, desc = child.name, ""
            results.append(
                SkillEntry(
                    name=name,
                    agent=agent,
                    kind=kind,
                    description=desc,
                    path=str(skill_md),
                    source=source_label or str(root),
                )
            )
    return results


def _enabled_gemini_plugins(home: pathlib.Path) -> tuple[pathlib.Path, set[str], dict[str, bool]]:
    plugins_dir = home / ".gemini" / "config" / "plugins"
    cfg = _read_json(home / ".gemini" / "config" / "config.json")
    explicit_state: dict[str, bool] = {}
    if isinstance(cfg, dict) and isinstance(cfg.get("plugins"), dict):
        for plugin_name, meta in cfg["plugins"].items():
            if isinstance(meta, dict) and "enabled" in meta:
                explicit_state[plugin_name] = bool(meta["enabled"])
    installed = set()
    if plugins_dir.is_dir():
        installed = {p.name for p in plugins_dir.iterdir() if p.is_dir()}
    return plugins_dir, installed, explicit_state


def _enabled_codex_plugins(home: pathlib.Path) -> list[tuple[str, pathlib.Path]]:
    """Return list of (plugin_id, version_dir) for enabled Codex plugins."""
    cfg = _read_toml(home / ".codex" / "config.toml")
    plugins_cache = home / ".codex" / "plugins" / "cache"
    if not cfg or not plugins_cache.is_dir():
        return []

    enabled_list: list[tuple[str, pathlib.Path]] = []
    plugins_table = cfg.get("plugins")
    if not isinstance(plugins_table, dict):
        return []

    for plugin_id, meta in sorted(plugins_table.items()):
        if isinstance(meta, dict) and meta.get("enabled") is False:
            continue
        if "@" in plugin_id:
            plugin_name, marketplace = plugin_id.split("@", 1)
        else:
            continue
        plugin_dir = plugins_cache / marketplace / plugin_name
        if not plugin_dir.is_dir():
            continue
        versions = sorted([v for v in plugin_dir.iterdir() if v.is_dir()], key=lambda p: p.name)
        if versions:
            enabled_list.append((plugin_id, versions[-1]))
    return enabled_list


def collect_skills(
    home: pathlib.Path,
    include_builtin: bool = True,
    workspace: pathlib.Path | None = None,
) -> list[SkillEntry]:
    skills: list[SkillEntry] = []

    # Standard user-level skill directories
    standard_roots: list[tuple[pathlib.Path, str, str, set[str] | None]] = [
        (home / ".agents" / "skills", "shared (.agents)", "installed", None),
        (home / ".gemini" / "skills", "gemini-cli", "installed", None),
        (home / ".gemini" / "config" / "skills", "antigravity/gemini", "installed", None),
        (home / ".gemini" / "antigravity" / "skills", "antigravity-ide", "installed", None),
        (home / ".claude" / "skills", "claude-code", "installed", None),
        (home / ".codex" / "skills", "codex", "installed", {".system"}),
        (home / ".cursor" / "skills", "cursor", "installed", None),
        (home / ".cursor" / "skills-cursor", "cursor", "builtin", None),
        (home / ".copilot" / "skills", "copilot", "installed", None),
        (home / ".config" / "opencode" / "skills", "opencode", "installed", None),
        (home / ".junie" / "skills", "junie", "installed", None),
        (home / ".minimax" / "skills", "minimax", "installed", None),
    ]

    for root, agent, kind, skip in standard_roots:
        if kind == "builtin" and not include_builtin:
            continue
        skills.extend(_scan_skill_root(root, agent=agent, kind=kind, skip_dirs=skip))

    if include_builtin:
        builtin_roots = [
            (home / ".gemini" / "antigravity-cli" / "builtin" / "skills", "antigravity-cli", "builtin"),
            (home / ".gemini" / "antigravity" / "builtin" / "skills", "antigravity-ide", "builtin"),
            (home / ".codex" / "skills" / ".system", "codex", "builtin"),
            (home / ".minimax" / ".builtin-skills", "minimax", "builtin"),
        ]
        for root, agent, kind in builtin_roots:
            skills.extend(_scan_skill_root(root, agent=agent, kind=kind))

    # Antigravity / Gemini installed plugins
    plugins_dir, installed_plugins, explicit_state = _enabled_gemini_plugins(home)
    for plugin_name in sorted(installed_plugins):
        if explicit_state.get(plugin_name, True) is False:
            continue
        plugin_skills = plugins_dir / plugin_name / "skills"
        skills.extend(
            _scan_skill_root(
                plugin_skills,
                agent=f"antigravity-plugin:{plugin_name}",
                kind="plugin",
                source_label=str(plugin_skills),
            )
        )

    # Codex enabled plugins
    for plugin_id, version_dir in _enabled_codex_plugins(home):
        skills.extend(
            _scan_skill_root(
                version_dir / "skills",
                agent=f"codex-plugin:{plugin_id}",
                kind="plugin",
                source_label=str(version_dir / "skills"),
            )
        )

    # Claude Code installed plugins (from installed_plugins.json if present)
    claude_installed = _read_json(home / ".claude" / "plugins" / "installed_plugins.json")
    if isinstance(claude_installed, dict):
        plugins_map = claude_installed.get("plugins") if "plugins" in claude_installed else claude_installed
        if isinstance(plugins_map, dict):
            for plugin_id, entries in plugins_map.items():
                items = entries if isinstance(entries, list) else [entries]
                for item in items:
                    if isinstance(item, dict) and item.get("installPath"):
                        p_path = pathlib.Path(str(item["installPath"])) / "skills"
                        skills.extend(_scan_skill_root(p_path, agent=f"claude-plugin:{plugin_id}", kind="plugin"))

    # Optional workspace-local skills
    if workspace and workspace.is_dir():
        ws_roots = [
            (workspace / ".agents" / "skills", "workspace (.agents)"),
            (workspace / ".agent" / "skills", "workspace (.agent)"),
            (workspace / ".claude" / "skills", "workspace (.claude)"),
            (workspace / ".gemini" / "skills", "workspace (.gemini)"),
            (workspace / ".cursor" / "skills", "workspace (.cursor)"),
            (workspace / ".codex" / "skills", "workspace (.codex)"),
        ]
        for root, agent in ws_roots:
            skills.extend(_scan_skill_root(root, agent=agent, kind="project"))

    return sorted(skills, key=lambda s: (s.name.lower(), s.kind, s.agent.lower()))


# ---------------------------------------------------------------------------
# MCP Servers Collector
# ---------------------------------------------------------------------------

def _parse_mcp_server_spec(name: str, spec: dict[str, Any], agent: str, config_path: pathlib.Path) -> McpEntry:
    enabled = not bool(spec.get("disabled", False))
    if "enabled" in spec:
        enabled = bool(spec["enabled"])

    url = str(spec.get("url") or spec.get("serverUrl") or spec.get("httpUrl") or "").strip()
    command = str(spec.get("command") or "").strip()
    args = spec.get("args") or []
    args_str = " ".join(str(a) for a in args) if isinstance(args, list) else str(args)

    raw_type = str(spec.get("type") or "").strip().lower()
    if url:
        transport = raw_type if raw_type in {"http", "sse", "streamable-http"} else "http"
        target = url
    elif command:
        transport = raw_type if raw_type else "stdio"
        target = f"{command} {args_str}".strip()
    else:
        transport = raw_type or "unknown"
        target = ""

    env_obj = spec.get("env")
    env_keys = sorted(str(k) for k in env_obj.keys()) if isinstance(env_obj, dict) else []
    env_vars = spec.get("env_vars")
    if isinstance(env_vars, list):
        for k in env_vars:
            ks = str(k)
            if ks not in env_keys:
                env_keys.append(ks)

    headers_obj = spec.get("headers")
    header_keys = sorted(str(k) for k in headers_obj.keys()) if isinstance(headers_obj, dict) else []

    detail_parts: list[str] = []
    if not enabled:
        detail_parts.append("disabled")
    if env_keys:
        detail_parts.append(f"env=[{', '.join(env_keys)}]")
    if header_keys:
        detail_parts.append(f"headers=[{', '.join(header_keys)}]")

    return McpEntry(
        name=name,
        agent=agent,
        transport=transport,
        target=_clean_text(target, max_len=120),
        details="; ".join(detail_parts),
        config_path=str(config_path),
        enabled=enabled,
        env_keys=env_keys,
        header_keys=header_keys,
    )


def extract_mcps_from_json(path: pathlib.Path, agent: str) -> list[McpEntry]:
    data = _read_json(path)
    if not isinstance(data, dict):
        return []

    entries: list[McpEntry] = []
    for key in ("mcpServers", "servers", "mcp"):
        block = data.get(key)
        if isinstance(block, dict):
            for srv_name, spec in sorted(block.items()):
                if isinstance(spec, dict):
                    entries.append(_parse_mcp_server_spec(srv_name, spec, agent, path))

    # Claude Code per-project MCPs inside ~/.claude.json
    projects = data.get("projects")
    if isinstance(projects, dict):
        for proj_path, proj_cfg in sorted(projects.items()):
            if isinstance(proj_cfg, dict) and isinstance(proj_cfg.get("mcpServers"), dict):
                for srv_name, spec in sorted(proj_cfg["mcpServers"].items()):
                    if isinstance(spec, dict):
                        proj_label = f"{agent} [{pathlib.Path(proj_path).name or proj_path}]"
                        entries.append(_parse_mcp_server_spec(srv_name, spec, proj_label, path))

    return entries


def extract_mcps_from_codex_toml(path: pathlib.Path, agent: str = "codex") -> list[McpEntry]:
    data = _read_toml(path)
    if not isinstance(data, dict):
        return []
    servers = data.get("mcp_servers")
    if not isinstance(servers, dict):
        return []
    entries: list[McpEntry] = []
    for srv_name, spec in sorted(servers.items()):
        if isinstance(spec, dict):
            entries.append(_parse_mcp_server_spec(srv_name, spec, agent, path))
    return entries


def collect_mcps(
    home: pathlib.Path,
    workspace: pathlib.Path | None = None,
    appdata: pathlib.Path | None = None,
) -> list[McpEntry]:
    candidates: list[tuple[pathlib.Path, str]] = [
        (home / ".gemini" / "antigravity-cli" / "mcp_config.json", "antigravity-cli"),
        (home / ".gemini" / "antigravity" / "mcp_config.json", "antigravity-ide"),
        (home / ".gemini" / "config" / "mcp_config.json", "gemini-global"),
        (home / ".gemini" / "settings.json", "gemini-cli"),
        (home / ".claude.json", "claude-code"),
        (home / ".claude" / "settings.json", "claude-code"),
        (home / ".cursor" / "mcp.json", "cursor"),
        (home / ".copilot" / "mcp-config.json", "copilot"),
        (home / ".junie" / "mcp" / "mcp.json", "junie"),
        (home / ".minimax" / "mcp.json", "minimax"),
        (home / ".codeium" / "windsurf" / "mcp_config.json", "windsurf"),
        (home / ".config" / "opencode" / "opencode.json", "opencode"),
    ]
    for platform_tag, cfg_dir in _resolve_user_config_dirs(home, appdata):
        suffix = "" if platform_tag == "appdata" else f"-{platform_tag}"
        candidates.extend([
            (cfg_dir / "Claude" / "claude_desktop_config.json", "claude-desktop"),
            (cfg_dir / "claude" / "claude_desktop_config.json", "claude-desktop"),
            (cfg_dir / "Code" / "User" / "mcp.json", "vscode"),
            (cfg_dir / "Code" / "User" / "settings.json", "vscode"),
            (cfg_dir / "Code - OSS" / "User" / "mcp.json", "vscode-oss"),
            (cfg_dir / "VSCodium" / "User" / "mcp.json", "vscodium"),
            (cfg_dir / "Cursor" / "User" / "mcp.json", f"cursor{suffix or '-appdata'}"),
            (cfg_dir / "Windsurf" / "mcp_config.json", f"windsurf{suffix or '-appdata'}"),
        ])

    mcps: list[McpEntry] = []
    for path, agent in candidates:
        mcps.extend(extract_mcps_from_json(path, agent))

    # Codex TOML
    mcps.extend(extract_mcps_from_codex_toml(home / ".codex" / "config.toml", "codex"))

    # Gemini / Antigravity installed & enabled plugins
    plugins_dir, installed_plugins, explicit_state = _enabled_gemini_plugins(home)
    for plugin_name in sorted(installed_plugins):
        if explicit_state.get(plugin_name, True) is False:
            continue
        seen_in_plugin: set[str] = set()
        for fname in ("mcp_config.json", "mcp.json"):
            p = plugins_dir / plugin_name / fname
            for entry in extract_mcps_from_json(p, f"antigravity-plugin:{plugin_name}"):
                if entry.name not in seen_in_plugin:
                    seen_in_plugin.add(entry.name)
                    mcps.append(entry)

    # Codex enabled plugins
    for plugin_id, version_dir in _enabled_codex_plugins(home):
        seen_in_plugin = set()
        for fname in (".mcp.json", "mcp.json"):
            p = version_dir / fname
            for entry in extract_mcps_from_json(p, f"codex-plugin:{plugin_id}"):
                if entry.name not in seen_in_plugin:
                    seen_in_plugin.add(entry.name)
                    mcps.append(entry)

    # Optional workspace MCP configs
    if workspace and workspace.is_dir():
        ws_candidates = [
            (workspace / ".mcp.json", "workspace"),
            (workspace / ".vscode" / "mcp.json", "workspace (.vscode)"),
            (workspace / ".cursor" / "mcp.json", "workspace (.cursor)"),
            (workspace / ".agents" / "mcp_config.json", "workspace (.agents)"),
        ]
        for path, agent in ws_candidates:
            mcps.extend(extract_mcps_from_json(path, agent))

    return sorted(mcps, key=lambda m: (m.name.lower(), m.agent.lower()))


# ---------------------------------------------------------------------------
# Filtering & Formatting
# ---------------------------------------------------------------------------

def _matches_filter(query: str, *fields: str) -> bool:
    if not query:
        return True
    q = query.lower()
    return any(q in (f or "").lower() for f in fields)


def group_skills_for_display(skills: list[SkillEntry]) -> list[dict[str, str]]:
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for s in skills:
        key = (s.name.lower(), s.kind)
        bucket = grouped.get(key)
        if bucket is None:
            grouped[key] = {
                "name": s.name,
                "kind": s.kind,
                "agents": [s.agent],
                "description": s.description,
            }
        else:
            if s.agent not in bucket["agents"]:
                bucket["agents"].append(s.agent)
            if not bucket["description"] and s.description:
                bucket["description"] = s.description
    rows = []
    for bucket in grouped.values():
        rows.append({
            "name": bucket["name"],
            "kind": bucket["kind"],
            "agents": ", ".join(bucket["agents"]),
            "description": bucket["description"],
        })
    return sorted(rows, key=lambda r: (r["name"].lower(), r["kind"]))


def _render_ascii_table(headers: list[str], rows: list[list[str]], max_widths: list[int] | None = None) -> str:
    if not rows:
        return "(none found)"
    widths = [len(h) for h in headers]
    clipped_rows: list[list[str]] = []
    for row in rows:
        clipped_row = []
        for i, cell in enumerate(row):
            limit = max_widths[i] if max_widths and i < len(max_widths) else 0
            val = _clean_text(cell, max_len=limit)
            widths[i] = max(widths[i], len(val))
            clipped_row.append(val)
        clipped_rows.append(clipped_row)

    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    sep = "  ".join("-" * w for w in widths)
    out = [fmt.format(*headers), sep]
    out.extend(fmt.format(*r) for r in clipped_rows)
    return "\n".join(out)


def _render_markdown_table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "_None found._"
    esc = lambda s: _clean_text(s).replace("|", "\\|")
    out = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for r in rows:
        out.append("| " + " | ".join(esc(c) for c in r) + " |")
    return "\n".join(out)


def _svg_fallback_badge(label: str, hue: int) -> str:
    """Return a compact inline SVG monogram data URI for items without a raster icon."""
    letters = "".join(ch for ch in re.sub(r"[^A-Za-z0-9 ]", " ", label).split()[:2] for ch in ch[:1]).upper()
    if not letters:
        letters = (label[:2] or "?").upper()
    bg = f"hsl({hue % 360} 58% 42%)"
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        f'<rect width="32" height="32" rx="7" fill="{bg}"/>'
        f'<text x="16" y="21" text-anchor="middle" font-family="Segoe UI,system-ui,sans-serif" '
        f'font-size="13" font-weight="700" fill="#ffffff">{html.escape(letters)}</text></svg>'
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def _stable_hue(text: str) -> int:
    total = 0
    for ch in text:
        total = (total * 31 + ord(ch)) % 360
    return total


def _program_icon_uri(prog: ProgramEntry) -> str:
    return prog.icon_data_uri or _svg_fallback_badge(prog.name, _stable_hue(prog.name))


def _skill_badge_svg(kind: str) -> str:
    palette = {
        "installed": ("#1D5FD6", "M8 10h16M8 16h12M8 22h8"),
        "plugin": ("#7C3AED", "M12 8v5M20 8v5M9 13h14v4a7 7 0 0 1-14 0v-4ZM16 21v4"),
        "builtin": ("#0F766E", "M16 7l8 4.5v9L16 25l-8-4.5v-9L16 7Z"),
        "project": ("#B45309", "M7 10h7l2 2h9v11H7V10Z"),
    }
    color, path_d = palette.get(kind, ("#475569", "M8 16h16"))
    return (
        f'<svg class="item-icon" viewBox="0 0 32 32" aria-hidden="true">'
        f'<rect width="32" height="32" rx="8" fill="{color}" fill-opacity="0.14"/>'
        f'<path d="{path_d}" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )


def _mcp_badge_svg(transport: str) -> str:
    if transport in {"http", "sse", "streamable-http"}:
        color = "#0284C7"
        path_d = "M16 7a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm-8.5 9h17M16 7c2.6 2.5 4 5.5 4 9s-1.4 6.5-4 9c-2.6-2.5-4-5.5-4-9s1.4-6.5 4-9Z"
    else:
        color = "#15803D"
        path_d = "M7 9h18v14H7V9Zm4 5l3 2.5-3 2.5m5 0h5"
    return (
        f'<svg class="item-icon" viewBox="0 0 32 32" aria-hidden="true">'
        f'<rect width="32" height="32" rx="8" fill="{color}" fill-opacity="0.14"/>'
        f'<path d="{path_d}" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )


def format_html_output(
    programs: list[ProgramEntry],
    skills: list[SkillEntry],
    mcps: list[McpEntry],
    sections: set[str],
    group_skills: bool = True,
) -> str:
    """Render a self-contained, accessible, searchable HTML inventory with embedded program icons."""
    esc = lambda v: html.escape(str(v or ""), quote=True)
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    ordered_sections = [s for s in ("programs", "skills", "mcps") if s in sections]
    if not ordered_sections:
        ordered_sections = ["programs"]
    first_sec = ordered_sections[0]

    skill_rows_grouped = group_skills_for_display(skills) if group_skills else []
    skill_count = len(skill_rows_grouped) if group_skills else len(skills)

    tab_meta = {
        "programs": ("Programs", len(programs)),
        "skills": ("Skills", skill_count),
        "mcps": ("MCP Servers", len(mcps)),
    }

    tabs_html: list[str] = []
    for sec in ordered_sections:
        label, count = tab_meta[sec]
        selected = sec == first_sec
        fg_attr = " focusgroupstart" if selected else ""
        tabs_html.append(
            f'<button type="button" role="tab" id="tab-{sec}" data-section="{sec}" '
            f'aria-selected="{"true" if selected else "false"}"{fg_attr}>'
            f'<span class="tab-label">{esc(label)}</span>'
            f'<span class="tab-count" data-count-for="{sec}">{count}</span>'
            f"</button>"
        )

    panels_html: list[str] = []

    if "programs" in sections:
        prog_cards: list[str] = []
        prog_trs: list[str] = []
        for p in programs:
            icon_uri = _program_icon_uri(p)
            search_blob = esc(f"{p.name} {p.version} {p.publisher} {p.source} {p.location}".lower())
            source_esc = esc(p.source)
            ver_esc = esc(p.version or "—")
            pub_esc = esc(p.publisher or "—")
            loc_esc = esc(p.location or "—")
            name_esc = esc(p.name)

            prog_cards.append(
                f'<article class="prog-card" data-search="{search_blob}" data-source="{source_esc}">'
                f'<img class="prog-icon-lg" src="{icon_uri}" alt="" width="36" height="36" loading="lazy">'
                f'<div class="prog-card-body">'
                f'<div class="prog-name" title="{name_esc}">{name_esc}</div>'
                f'<div class="prog-meta"><span>{ver_esc}</span> · <span>{pub_esc}</span></div>'
                f'<div class="prog-badges"><span class="badge">{source_esc}</span></div>'
                f"</div></article>"
            )

            prog_trs.append(
                f'<tr data-search="{search_blob}" data-source="{source_esc}">'
                f'<th scope="row" data-value="{name_esc}">'
                f'<div class="cell-with-icon">'
                f'<img class="prog-icon" src="{icon_uri}" alt="" width="24" height="24" loading="lazy">'
                f'<span>{name_esc}</span>'
                f"</div></th>"
                f'<td class="mono">{ver_esc}</td>'
                f'<td>{pub_esc}</td>'
                f'<td><span class="badge">{source_esc}</span></td>'
                f'<td class="mono path-cell" title="{loc_esc}">{loc_esc}</td>'
                f"</tr>"
            )

        sources = sorted({p.source for p in programs if p.source})
        source_opts = "".join(f'<option value="{esc(s)}">{esc(s)}</option>' for s in sources)
        hidden_attr = "" if first_sec == "programs" else ' hidden="until-found"'
        tabindex_attr = ' tabindex="0"' if first_sec == "programs" else ""
        panels_html.append(
            f'<section role="tabpanel" id="panel-programs" data-section="programs" aria-labelledby="tab-programs"{tabindex_attr}{hidden_attr}>'
            f'<div class="panel-body">'
            f'<div class="panel-toolbar">'
            f'<label class="inline-field">Source <select id="program-source-filter"><option value="">All sources</option>{source_opts}</select></label>'
            f'<div class="view-switch" role="group" aria-label="Programs layout">'
            f'<button type="button" class="view-btn" data-prog-view="grid" aria-pressed="true">Icon Grid</button>'
            f'<button type="button" class="view-btn" data-prog-view="table" aria-pressed="false">Table</button>'
            f"</div></div>"
            f'<div id="programs-grid" class="prog-grid">{"".join(prog_cards) or "<p class=empty>No programs found.</p>"}</div>'
            f'<div id="programs-table-wrap" tabindex="0" role="region" aria-labelledby="programs-cap" class="table-wrapper" hidden>'
            f'<table id="programs-table" class="sortable-table" style="--label-1:\'Program\';--label-2:\'Version\';--label-3:\'Publisher\';--label-4:\'Source\';--label-5:\'Location\';">'
            f'<caption id="programs-cap" class="sr-only">Installed programs</caption>'
            f'<thead><tr>'
            f'<th scope="col" data-type="text"><button type="button" commandfor="programs-table" command="--sort" aria-description="Sortable">Program</button></th>'
            f'<th scope="col" data-type="text"><button type="button" commandfor="programs-table" command="--sort" aria-description="Sortable">Version</button></th>'
            f'<th scope="col" data-type="text"><button type="button" commandfor="programs-table" command="--sort" aria-description="Sortable">Publisher</button></th>'
            f'<th scope="col" data-type="text"><button type="button" commandfor="programs-table" command="--sort" aria-description="Sortable">Source</button></th>'
            f'<th scope="col">Location</th>'
            f"</tr></thead>"
            f'<tbody>{"".join(prog_trs)}</tbody>'
            f"</table></div>"
            f"</div></section>"
        )

    if "skills" in sections:
        skill_trs: list[str] = []
        if group_skills:
            for g in skill_rows_grouped:
                search_blob = esc(f"{g['name']} {g['kind']} {g['agents']} {g['description']}".lower())
                kind_esc = esc(g["kind"])
                name_esc = esc(g["name"])
                agents_esc = esc(g["agents"])
                desc_esc = esc(g["description"] or "—")
                skill_trs.append(
                    f'<tr data-search="{search_blob}" data-kind="{kind_esc}">'
                    f'<th scope="row" data-value="{name_esc}">'
                    f'<div class="cell-with-icon">{_skill_badge_svg(g["kind"])}<span>{name_esc}</span></div></th>'
                    f'<td><span class="badge kind-{kind_esc}">{kind_esc}</span></td>'
                    f'<td>{agents_esc}</td>'
                    f'<td>{desc_esc}</td>'
                    f"</tr>"
                )
            skill_headers = (
                '<th scope="col" data-type="text"><button type="button" commandfor="skills-table" command="--sort" aria-description="Sortable">Skill</button></th>'
                '<th scope="col" data-type="text"><button type="button" commandfor="skills-table" command="--sort" aria-description="Sortable">Kind</button></th>'
                '<th scope="col" data-type="text"><button type="button" commandfor="skills-table" command="--sort" aria-description="Sortable">Agents</button></th>'
                '<th scope="col">Description</th>'
            )
            col_vars = "--label-1:'Skill';--label-2:'Kind';--label-3:'Agents';--label-4:'Description';"
        else:
            for s in skills:
                search_blob = esc(f"{s.name} {s.kind} {s.agent} {s.description} {s.path}".lower())
                kind_esc = esc(s.kind)
                name_esc = esc(s.name)
                agent_esc = esc(s.agent)
                path_esc = esc(s.path)
                skill_trs.append(
                    f'<tr data-search="{search_blob}" data-kind="{kind_esc}">'
                    f'<th scope="row" data-value="{name_esc}">'
                    f'<div class="cell-with-icon">{_skill_badge_svg(s.kind)}<span>{name_esc}</span></div></th>'
                    f'<td><span class="badge kind-{kind_esc}">{kind_esc}</span></td>'
                    f'<td>{agent_esc}</td>'
                    f'<td class="mono path-cell" title="{path_esc}">{path_esc}</td>'
                    f"</tr>"
                )
            skill_headers = (
                '<th scope="col" data-type="text"><button type="button" commandfor="skills-table" command="--sort" aria-description="Sortable">Skill</button></th>'
                '<th scope="col" data-type="text"><button type="button" commandfor="skills-table" command="--sort" aria-description="Sortable">Kind</button></th>'
                '<th scope="col" data-type="text"><button type="button" commandfor="skills-table" command="--sort" aria-description="Sortable">Agent</button></th>'
                '<th scope="col">Path</th>'
            )
            col_vars = "--label-1:'Skill';--label-2:'Kind';--label-3:'Agent';--label-4:'Path';"

        kinds = sorted({s.kind for s in skills if s.kind})
        kind_opts = "".join(f'<option value="{esc(k)}">{esc(k)}</option>' for k in kinds)
        hidden_attr = "" if first_sec == "skills" else ' hidden="until-found"'
        tabindex_attr = ' tabindex="0"' if first_sec == "skills" else ""
        panels_html.append(
            f'<section role="tabpanel" id="panel-skills" data-section="skills" aria-labelledby="tab-skills"{tabindex_attr}{hidden_attr}>'
            f'<div class="panel-body">'
            f'<div class="panel-toolbar">'
            f'<label class="inline-field">Kind <select id="skill-kind-filter"><option value="">All kinds</option>{kind_opts}</select></label>'
            f"</div>"
            f'<div tabindex="0" role="region" aria-labelledby="skills-cap" class="table-wrapper">'
            f'<table id="skills-table" class="sortable-table" style="{col_vars}">'
            f'<caption id="skills-cap" class="sr-only">Installed AI agent skills</caption>'
            f"<thead><tr>{skill_headers}</tr></thead>"
            f'<tbody>{"".join(skill_trs)}</tbody>'
            f"</table></div>"
            f"</div></section>"
        )

    if "mcps" in sections:
        mcp_trs: list[str] = []
        for m in mcps:
            search_blob = esc(f"{m.name} {m.agent} {m.transport} {m.target} {m.details} {m.config_path}".lower())
            name_esc = esc(m.name)
            agent_esc = esc(m.agent)
            trans_esc = esc(m.transport)
            target_esc = esc(m.target or "—")
            details_esc = esc(m.details or ("enabled" if m.enabled else "disabled"))
            cfg_esc = esc(m.config_path)
            mcp_trs.append(
                f'<tr data-search="{search_blob}" data-transport="{trans_esc}">'
                f'<th scope="row" data-value="{name_esc}">'
                f'<div class="cell-with-icon">{_mcp_badge_svg(m.transport)}<span>{name_esc}</span></div></th>'
                f'<td><span class="badge">{agent_esc}</span></td>'
                f'<td class="mono">{trans_esc}</td>'
                f'<td class="mono path-cell" title="{target_esc}">{target_esc}</td>'
                f'<td class="mono" title="{cfg_esc}">{details_esc}</td>'
                f"</tr>"
            )
        transports = sorted({m.transport for m in mcps if m.transport})
        trans_opts = "".join(f'<option value="{esc(t)}">{esc(t)}</option>' for t in transports)
        hidden_attr = "" if first_sec == "mcps" else ' hidden="until-found"'
        tabindex_attr = ' tabindex="0"' if first_sec == "mcps" else ""
        panels_html.append(
            f'<section role="tabpanel" id="panel-mcps" data-section="mcps" aria-labelledby="tab-mcps"{tabindex_attr}{hidden_attr}>'
            f'<div class="panel-body">'
            f'<div class="panel-toolbar">'
            f'<label class="inline-field">Transport <select id="mcp-transport-filter"><option value="">All transports</option>{trans_opts}</select></label>'
            f"</div>"
            f'<div tabindex="0" role="region" aria-labelledby="mcps-cap" class="table-wrapper">'
            f'<table id="mcps-table" class="sortable-table" style="--label-1:\'Server\';--label-2:\'Agent\';--label-3:\'Transport\';--label-4:\'Target\';--label-5:\'Details\';">'
            f'<caption id="mcps-cap" class="sr-only">Configured MCP servers</caption>'
            f'<thead><tr>'
            f'<th scope="col" data-type="text"><button type="button" commandfor="mcps-table" command="--sort" aria-description="Sortable">Server</button></th>'
            f'<th scope="col" data-type="text"><button type="button" commandfor="mcps-table" command="--sort" aria-description="Sortable">Agent</button></th>'
            f'<th scope="col" data-type="text"><button type="button" commandfor="mcps-table" command="--sort" aria-description="Sortable">Transport</button></th>'
            f'<th scope="col">Target</th>'
            f'<th scope="col">Details</th>'
            f"</tr></thead>"
            f'<tbody>{"".join(mcp_trs)}</tbody>'
            f"</table></div>"
            f"</div></section>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<script>
try{{document.querySelector('meta[name="color-scheme"]').content=localStorage.getItem("pc-inventory-scheme")??"light dark";}}catch(e){{}}
</script>
<title>PC Inventory — Programs, Skills &amp; MCPs</title>
<style>
:root {{
  color-scheme: light dark;
  --bg: #f5f7fa;
  --surface: #ffffff;
  --surface-subtle: #edf1f7;
  --border: #d9e1ec;
  --ink: #131a24;
  --muted: #526075;
  --accent: #1d5fd6;
  --accent-soft: #e6effd;
  --scrollbar-track: #edf1f7;
  --scrollbar-thumb: #9aa7bc;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0e131b;
    --surface: #151c27;
    --surface-subtle: #1c2533;
    --border: #2a3547;
    --ink: #edf2f7;
    --muted: #9aa7bc;
    --accent: #6aa3ff;
    --accent-soft: #1d2d47;
    --scrollbar-track: #151c27;
    --scrollbar-thumb: #4b5a73;
  }}
}}
@supports (color: light-dark(white, black)) {{
  :root {{
    --bg: light-dark(#f5f7fa, #0e131b);
    --surface: light-dark(#ffffff, #151c27);
    --surface-subtle: light-dark(#edf1f7, #1c2533);
    --border: light-dark(#d9e1ec, #2a3547);
    --ink: light-dark(#131a24, #edf2f7);
    --muted: light-dark(#526075, #9aa7bc);
    --accent: light-dark(#1d5fd6, #6aa3ff);
    --accent-soft: light-dark(#e6effd, #1d2d47);
    --scrollbar-track: light-dark(#edf1f7, #151c27);
    --scrollbar-thumb: light-dark(#9aa7bc, #4b5a73);
  }}
}}
:root:has(> head > meta[name="color-scheme"][content="dark"]) {{ color-scheme: dark; }}
:root:has(> head > meta[name="color-scheme"][content="light"]) {{ color-scheme: light; }}

*, *::before, *::after {{ box-sizing: border-box; }}
[hidden]:not([hidden="until-found"]) {{ display: none !important; }}
html {{
  accent-color: var(--accent);
  scrollbar-color: var(--scrollbar-thumb) var(--scrollbar-track);
}}
body {{
  margin: 0;
  font-family: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, sans-serif;
  background: var(--bg);
  color: var(--ink);
  line-height: 1.45;
}}
.sr-only {{
  position: absolute;
  inline-size: 1px;
  block-size: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}}
.app {{
  max-inline-size: 1360px;
  margin-inline: auto;
  padding: 1.25rem clamp(0.85rem, 2vw, 1.75rem) 2.5rem;
}}
.topbar {{
  display: flex;
  flex-wrap: wrap;
  gap: 1rem;
  align-items: center;
  justify-content: space-between;
  margin-block-end: 1rem;
}}
.brand h1 {{
  margin: 0;
  font-size: clamp(1.3rem, 2vw, 1.65rem);
  font-weight: 700;
  letter-spacing: -0.02em;
}}
.brand p {{
  margin: 0.15rem 0 0;
  font-size: 0.875rem;
  color: var(--muted);
}}
.controls {{
  display: flex;
  flex-wrap: wrap;
  gap: 0.6rem;
  align-items: center;
  flex: 1 1 320px;
  justify-content: flex-end;
}}
.search-box {{
  position: relative;
  flex: 1 1 260px;
  max-inline-size: 420px;
}}
.search-box input {{
  inline-size: 100%;
  padding: 0.55rem 2.2rem 0.55rem 0.85rem;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--ink);
  font: inherit;
}}
.search-box kbd {{
  position: absolute;
  inset-inline-end: 0.55rem;
  inset-block-start: 50%;
  transform: translateY(-50%);
  font-size: 0.75rem;
  padding: 0.1rem 0.4rem;
  border: 1px solid var(--border);
  border-radius: 4px;
  color: var(--muted);
  pointer-events: none;
}}
.theme-toggle {{
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.52rem 0.8rem;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--ink);
  font: inherit;
  font-size: 0.875rem;
  cursor: pointer;
}}
.theme-toggle .theme-label-light {{ display: none; }}
.theme-toggle .theme-label-dark {{ display: inline; }}
@media (prefers-color-scheme: dark) {{
  :root:not(:has(> head > meta[name="color-scheme"][content="light"])) .theme-toggle .theme-label-light {{ display: inline; }}
  :root:not(:has(> head > meta[name="color-scheme"][content="light"])) .theme-toggle .theme-label-dark {{ display: none; }}
}}
:root:has(> head > meta[name="color-scheme"][content="dark"]) .theme-toggle .theme-label-light {{ display: inline; }}
:root:has(> head > meta[name="color-scheme"][content="dark"]) .theme-toggle .theme-label-dark {{ display: none; }}

.tablist {{
  display: flex;
  gap: 0.25rem;
  overflow-x: auto;
  border-block-end: 1px solid var(--border);
  margin-block-end: 0.75rem;
  scrollbar-width: none;
}}
[role="tab"] {{
  position: relative;
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.65rem 1rem;
  border: 0;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}}
[role="tab"][aria-selected="true"] {{
  color: var(--accent);
}}
[role="tab"][aria-selected="true"]::after {{
  content: "";
  position: absolute;
  inset: auto 0 0;
  border-block-end: 3px solid var(--accent);
}}
.tab-count {{
  font-size: 0.78rem;
  font-variant-numeric: tabular-nums;
  padding: 0.1rem 0.45rem;
  border-radius: 999px;
  background: var(--surface-subtle);
  color: var(--ink);
}}
.panel-body {{
  padding-block-start: 0.25rem;
}}
.panel-toolbar {{
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: center;
  justify-content: space-between;
  margin-block-end: 0.85rem;
}}
.inline-field {{
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.875rem;
  color: var(--muted);
}}
.inline-field select {{
  padding: 0.4rem 0.6rem;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: var(--ink);
  font: inherit;
}}
.view-switch {{
  display: inline-flex;
  border: 1px solid var(--border);
  border-radius: 8px;
  overflow: hidden;
  background: var(--surface);
}}
.view-btn {{
  padding: 0.4rem 0.8rem;
  border: 0;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 0.85rem;
  font-weight: 600;
  cursor: pointer;
}}
.view-btn[aria-pressed="true"] {{
  background: var(--accent-soft);
  color: var(--accent);
}}
.prog-grid {{
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(255px, 1fr));
  gap: 0.75rem;
}}
.prog-card {{
  display: flex;
  gap: 0.75rem;
  align-items: flex-start;
  padding: 0.8rem;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
}}
.prog-icon-lg {{
  flex: none;
  border-radius: 8px;
  object-fit: contain;
}}
.prog-card-body {{
  min-inline-size: 0;
  flex: 1;
}}
.prog-name {{
  font-weight: 600;
  font-size: 0.94rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}}
.prog-meta {{
  font-size: 0.8rem;
  color: var(--muted);
  margin-block: 0.15rem 0.35rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}}
.table-wrapper {{
  overflow: auto;
  max-inline-size: 100%;
  max-block-size: min(72vh, 760px);
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  container-type: inline-size;
}}
table {{
  inline-size: 100%;
  border-collapse: separate;
  border-spacing: 0;
  font-size: 0.9rem;
}}
thead {{
  position: sticky;
  inset-block-start: 0;
  z-index: 2;
  background: var(--surface-subtle);
}}
th, td {{
  padding: 0.6rem 0.8rem;
  border-block-end: 1px solid var(--border);
  text-align: start;
  vertical-align: middle;
}}
thead th {{
  font-weight: 600;
  font-size: 0.82rem;
  color: var(--muted);
  white-space: nowrap;
}}
thead th:has(> button) {{
  padding: 0;
}}
thead th button {{
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  inline-size: 100%;
  min-block-size: 36px;
  padding: 0.55rem 0.8rem;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  font-weight: 600;
  cursor: pointer;
  text-align: start;
}}
thead th button::after {{
  content: "";
  font-size: 0.72rem;
}}
thead th[aria-sort="ascending"] button::after {{ content: "▲"; color: var(--accent); }}
thead th[aria-sort="descending"] button::after {{ content: "▼"; color: var(--accent); }}
tbody th {{
  position: sticky;
  inset-inline-start: 0;
  z-index: 1;
  background: var(--surface);
  font-weight: 600;
}}
tbody tr:hover td, tbody tr:hover th {{
  background: var(--surface-subtle);
}}
.cell-with-icon {{
  display: flex;
  align-items: center;
  gap: 0.6rem;
  min-inline-size: 180px;
}}
.prog-icon, .item-icon {{
  flex: none;
  inline-size: 24px;
  block-size: 24px;
  border-radius: 6px;
  object-fit: contain;
}}
.mono {{
  font-family: "Cascadia Mono", "Consolas", ui-monospace, monospace;
  font-size: 0.82rem;
}}
.path-cell {{
  max-inline-size: 360px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}}
.badge {{
  display: inline-block;
  padding: 0.14rem 0.5rem;
  border-radius: 999px;
  font-size: 0.75rem;
  font-weight: 600;
  background: var(--surface-subtle);
  color: var(--ink);
  white-space: nowrap;
}}
.badge.kind-installed {{ background: var(--accent-soft); color: var(--accent); }}
.empty {{ padding: 1.5rem; color: var(--muted); text-align: center; }}

@container (width < 640px) {{
  table, thead, tbody, tr, th, td {{ display: block; }}
  thead {{ display: none; }}
  tr {{ margin-block-end: 0.85rem; border-block-end: 2px solid var(--border); }}
  tbody th {{ position: sticky; inset-block-start: 0; z-index: 2; background: var(--surface-subtle); }}
  td {{ border-block-end: 1px solid var(--border); }}
  .path-cell {{ max-inline-size: none; white-space: normal; word-break: break-word; }}
  td:nth-child(2)::before {{ content: var(--label-2) ": "; font-weight: 600; color: var(--muted); }}
  td:nth-child(3)::before {{ content: var(--label-3) ": "; font-weight: 600; color: var(--muted); }}
  td:nth-child(4)::before {{ content: var(--label-4) ": "; font-weight: 600; color: var(--muted); }}
  td:nth-child(5)::before {{ content: var(--label-5) ": "; font-weight: 600; color: var(--muted); }}
}}
:focus-visible {{
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}}
</style>
</head>
<body>
<div class="app">
  <header class="topbar">
    <div class="brand">
      <h1>PC Inventory</h1>
      <p>Generated {esc(generated_at)} &middot; {len(programs)} programs &middot; {skill_count} skills &middot; {len(mcps)} MCPs</p>
    </div>
    <div class="controls">
      <div class="search-box">
        <label for="global-search" class="sr-only">Filter programs, skills, and MCP servers</label>
        <input id="global-search" type="search" placeholder="Search programs, skills, MCPs..." autocomplete="off">
        <kbd aria-hidden="true">/</kbd>
      </div>
      <button type="button" id="theme-toggle" class="theme-toggle">
        <span class="theme-label-dark">Dark theme</span>
        <span class="theme-label-light">Light theme</span>
      </button>
    </div>
  </header>

  <div class="tablist" role="tablist" focusgroup="tablist nomemory" aria-label="Inventory sections">
    {"".join(tabs_html)}
  </div>

  <div id="live-status" role="status" class="sr-only"></div>

  {"".join(panels_html)}
</div>

<script>
(() => {{
  const tabs = [...document.querySelectorAll('[role="tab"]')];
  const panels = [...document.querySelectorAll('[role="tabpanel"]')];
  const searchInput = document.getElementById('global-search');
  const statusEl = document.getElementById('live-status');
  const schemeMeta = document.querySelector('meta[name="color-scheme"]');
  const themeBtn = document.getElementById('theme-toggle');

  function activateTab(tab, moveFocus = false) {{
    const sec = tab.dataset.section;
    for (const t of tabs) {{
      const active = t === tab;
      t.setAttribute('aria-selected', active ? 'true' : 'false');
      t.toggleAttribute('focusgroupstart', active);
      t.tabIndex = active ? 0 : -1;
    }}
    for (const p of panels) {{
      const active = p.dataset.section === sec;
      if (active) {{
        p.removeAttribute('hidden');
        p.tabIndex = 0;
      }} else {{
        p.setAttribute('hidden', 'until-found');
        p.removeAttribute('tabindex');
      }}
    }}
    if (moveFocus) tab.focus();
  }}

  tabs.forEach((tab, idx) => {{
    tab.tabIndex = tab.getAttribute('aria-selected') === 'true' ? 0 : -1;
    tab.addEventListener('click', () => activateTab(tab));
    tab.addEventListener('focus', () => activateTab(tab));
    if (!Object.hasOwn(HTMLElement.prototype, 'focusGroup')) {{
      tab.addEventListener('keydown', (e) => {{
        if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {{
          e.preventDefault();
          const next = tabs[(idx + (e.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
          activateTab(next, true);
        }}
      }});
    }}
  }});

  panels.forEach((panel) => {{
    panel.addEventListener('beforematch', () => {{
      const tab = tabs.find(t => t.dataset.section === panel.dataset.section);
      if (tab) activateTab(tab);
    }});
  }});

  // Two-state color-scheme toggle synced with system preference
  const darkMql = window.matchMedia('(prefers-color-scheme: dark)');
  themeBtn?.addEventListener('click', () => {{
    const cur = schemeMeta.content;
    const renderedDark = cur === 'dark' || (cur === 'light dark' && darkMql.matches);
    const target = renderedDark ? 'light' : 'dark';
    const sysDark = darkMql.matches;
    if ((target === 'dark') === sysDark) {{
      schemeMeta.content = 'light dark';
      try {{ localStorage.removeItem('pc-inventory-scheme'); }} catch (e) {{}}
    }} else {{
      schemeMeta.content = target;
      try {{ localStorage.setItem('pc-inventory-scheme', target); }} catch (e) {{}}
    }}
  }});
  window.addEventListener('storage', (e) => {{
    if (e.key === 'pc-inventory-scheme') schemeMeta.content = e.newValue ?? 'light dark';
  }});

  // Programs grid/table view toggle
  const progGrid = document.getElementById('programs-grid');
  const progTableWrap = document.getElementById('programs-table-wrap');
  document.querySelectorAll('[data-prog-view]').forEach((btn) => {{
    btn.addEventListener('click', () => {{
      const isGrid = btn.dataset.progView === 'grid';
      document.querySelectorAll('[data-prog-view]').forEach(b => b.setAttribute('aria-pressed', b === btn ? 'true' : 'false'));
      if (progGrid && progTableWrap) {{
        progGrid.hidden = !isGrid;
        progTableWrap.hidden = isGrid;
      }}
    }});
  }});

  // Filtering across all sections
  const progSourceSel = document.getElementById('program-source-filter');
  const skillKindSel = document.getElementById('skill-kind-filter');
  const mcpTransSel = document.getElementById('mcp-transport-filter');

  function applyFilters() {{
    const q = (searchInput?.value || '').trim().toLowerCase();
    const progSource = progSourceSel?.value || '';
    const skillKind = skillKindSel?.value || '';
    const mcpTrans = mcpTransSel?.value || '';

    const countEl = (sec) => document.querySelector(`[data-count-for="${{sec}}"]`);

    if (document.getElementById('panel-programs')) {{
      let visibleProgs = 0;
      document.querySelectorAll('#programs-grid .prog-card').forEach((el) => {{
        const ok = (!q || el.dataset.search.includes(q)) && (!progSource || el.dataset.source === progSource);
        el.hidden = !ok;
        if (ok) visibleProgs++;
      }});
      document.querySelectorAll('#programs-table tbody tr').forEach((el) => {{
        const ok = (!q || el.dataset.search.includes(q)) && (!progSource || el.dataset.source === progSource);
        el.hidden = !ok;
      }});
      const c = countEl('programs');
      if (c) c.textContent = String(visibleProgs);
    }}

    if (document.getElementById('panel-skills')) {{
      let visibleSkills = 0;
      document.querySelectorAll('#skills-table tbody tr').forEach((el) => {{
        const ok = (!q || el.dataset.search.includes(q)) && (!skillKind || el.dataset.kind === skillKind);
        el.hidden = !ok;
        if (ok) visibleSkills++;
      }});
      const c = countEl('skills');
      if (c) c.textContent = String(visibleSkills);
    }}

    if (document.getElementById('panel-mcps')) {{
      let visibleMcps = 0;
      document.querySelectorAll('#mcps-table tbody tr').forEach((el) => {{
        const ok = (!q || el.dataset.search.includes(q)) && (!mcpTrans || el.dataset.transport === mcpTrans);
        el.hidden = !ok;
        if (ok) visibleMcps++;
      }});
      const c = countEl('mcps');
      if (c) c.textContent = String(visibleMcps);
    }}
  }}

  searchInput?.addEventListener('input', applyFilters);
  progSourceSel?.addEventListener('change', applyFilters);
  skillKindSel?.addEventListener('change', applyFilters);
  mcpTransSel?.addEventListener('change', applyFilters);
  document.addEventListener('keydown', (e) => {{
    if (e.key === '/' && document.activeElement !== searchInput && !e.metaKey && !e.ctrlKey && !e.altKey) {{
      e.preventDefault();
      searchInput?.focus();
    }}
  }});

  // Sortable tables using invoker commands with click fallback
  const collator = new Intl.Collator(undefined, {{ numeric: true, sensitivity: 'base' }});
  function sortTableBy(table, button) {{
    const th = button.closest('th');
    const tbody = table.tBodies[0];
    if (!th || !tbody) return;
    const direction = th.getAttribute('aria-sort') === 'ascending' ? 'descending' : 'ascending';
    for (const h of table.tHead.rows[0].cells) h.removeAttribute('aria-sort');
    th.setAttribute('aria-sort', direction);
    const idx = th.cellIndex;
    const factor = direction === 'ascending' ? 1 : -1;
    const rows = [...tbody.rows].sort((a, b) => {{
      const va = a.cells[idx]?.dataset.value ?? a.cells[idx]?.textContent.trim() ?? '';
      const vb = b.cells[idx]?.dataset.value ?? b.cells[idx]?.textContent.trim() ?? '';
      return factor * collator.compare(va, vb);
    }});
    for (const row of rows) {{
      if (typeof tbody.moveBefore === 'function') tbody.moveBefore(row, null);
      else tbody.appendChild(row);
    }}
    statusEl.textContent = `Sorted by ${{button.textContent.trim()}}, ${{direction}}, ${{rows.length}} rows`;
  }}

  document.querySelectorAll('table.sortable-table').forEach((table) => {{
    table.addEventListener('command', (e) => {{
      if (e.command === '--sort' && e.source) sortTableBy(table, e.source);
    }});
    if (!('commandForElement' in HTMLButtonElement.prototype)) {{
      table.tHead?.querySelectorAll('button[command="--sort"]').forEach((btn) => {{
        btn.addEventListener('click', () => sortTableBy(table, btn));
      }});
    }}
  }});
}})();
</script>
</body>
</html>"""


def format_output(
    programs: list[ProgramEntry],
    skills: list[SkillEntry],
    mcps: list[McpEntry],
    sections: set[str],
    fmt: str,
    group_skills: bool = True,
    wide: bool = False,
) -> str:
    if fmt == "html":
        return format_html_output(
            programs=programs,
            skills=skills,
            mcps=mcps,
            sections=sections,
            group_skills=group_skills,
        )

    if fmt == "json":
        payload: dict[str, Any] = {}
        if "programs" in sections:
            payload["programs"] = [
                {
                    "name": p.name,
                    "version": p.version,
                    "publisher": p.publisher,
                    "source": p.source,
                    "location": p.location,
                }
                for p in programs
            ]
        if "skills" in sections:
            payload["skills"] = [asdict(s) for s in skills]
        if "mcps" in sections:
            payload["mcps"] = [asdict(m) for m in mcps]
        return json.dumps(payload, indent=2, ensure_ascii=False)

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["category", "name", "version_or_transport", "source_or_kind", "publisher_or_agent", "location_or_target", "details"])
        if "programs" in sections:
            for p in programs:
                writer.writerow(["program", p.name, p.version, p.source, p.publisher, p.location, ""])
        if "skills" in sections:
            for s in skills:
                writer.writerow(["skill", s.name, "", s.kind, s.agent, s.path, s.description])
        if "mcps" in sections:
            for m in mcps:
                writer.writerow(["mcp", m.name, m.transport, "enabled" if m.enabled else "disabled", m.agent, m.target, m.details])
        return buf.getvalue().rstrip("\r\n")

    is_md = fmt == "markdown"
    blocks: list[str] = []

    if "programs" in sections:
        rows = [[p.name, p.version, p.publisher, p.source] for p in programs]
        title = f"## Programs ({len(programs)})" if is_md else f"=== PROGRAMS ({len(programs)}) ==="
        table = (
            _render_markdown_table(["Name", "Version", "Publisher", "Source"], rows)
            if is_md
            else _render_ascii_table(["Name", "Version", "Publisher", "Source"], rows, None if wide else [48, 18, 28, 24])
        )
        blocks.append(f"{title}\n{table}")

    if "skills" in sections:
        if group_skills:
            grouped = group_skills_for_display(skills)
            rows = [[g["name"], g["kind"], g["agents"], g["description"]] for g in grouped]
            title = (
                f"## Installed Skills ({len(grouped)} unique, {len(skills)} total entries)"
                if is_md
                else f"=== INSTALLED SKILLS ({len(grouped)} unique, {len(skills)} total entries) ==="
            )
            table = (
                _render_markdown_table(["Name", "Kind", "Agents", "Description"], rows)
                if is_md
                else _render_ascii_table(["Name", "Kind", "Agents", "Description"], rows, None if wide else [32, 10, 40, 56])
            )
        else:
            rows = [[s.name, s.kind, s.agent, s.path] for s in skills]
            title = f"## Installed Skills ({len(skills)})" if is_md else f"=== INSTALLED SKILLS ({len(skills)}) ==="
            table = (
                _render_markdown_table(["Name", "Kind", "Agent", "Path"], rows)
                if is_md
                else _render_ascii_table(["Name", "Kind", "Agent", "Path"], rows, None if wide else [30, 10, 28, 60])
            )
        blocks.append(f"{title}\n{table}")

    if "mcps" in sections:
        rows = [[m.name, m.agent, m.transport, m.target, m.details] for m in mcps]
        title = f"## MCP Servers ({len(mcps)})" if is_md else f"=== MCP SERVERS ({len(mcps)}) ==="
        table = (
            _render_markdown_table(["Name", "Agent", "Transport", "Target", "Details"], rows)
            if is_md
            else _render_ascii_table(["Name", "Agent", "Transport", "Target", "Details"], rows, None if wide else [24, 24, 15, 52, 32])
        )
        blocks.append(f"{title}\n{table}")

    return "\n\n".join(blocks)


def _parse_sections(only_values: list[str] | None) -> set[str]:
    if not only_values:
        return {"programs", "skills", "mcps"}
    valid = {"programs", "skills", "mcps", "all"}
    chosen: set[str] = set()
    for raw in only_values:
        for part in raw.split(","):
            token = part.strip().lower()
            if token not in valid:
                raise ValueError(f"Unknown section '{token}'. Choose from: programs, skills, mcps, all.")
            if token == "all":
                return {"programs", "skills", "mcps"}
            chosen.add(token)
    return chosen or {"programs", "skills", "mcps"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pc_inventory",
        description="List installed Windows programs, AI agent skills, and configured MCP servers.",
    )
    parser.add_argument(
        "--only",
        action="append",
        help="Sections to include (comma-separated or repeated): programs, skills, mcps, all (default: all).",
    )
    parser.add_argument(
        "--format",
        choices=["table", "json", "markdown", "csv", "html"],
        default="table",
        help="Output format (default: table).",
    )
    parser.add_argument("--filter", default="", help="Case-insensitive substring filter across entries.")
    parser.add_argument("--no-store", action="store_true", help="Skip Microsoft Store (Appx) enumeration.")
    parser.add_argument(
        "--cli-tools",
        action="store_true",
        help="Also include global CLI packages (cargo, scoop, npm -g, bun -g, uv, pipx, choco).",
    )
    parser.add_argument(
        "--system-packages",
        action="store_true",
        help="On Linux/macOS, also include distro/system packages (dpkg, rpm, pacman, apk, xbps, portage, nix).",
    )
    parser.add_argument("--no-builtin-skills", action="store_true", help="Exclude built-in/system agent skills.")
    parser.add_argument(
        "--flat-skills",
        action="store_true",
        help="List every per-agent skill installation separately instead of grouping by name.",
    )
    parser.add_argument(
        "--workspace",
        type=pathlib.Path,
        default=None,
        help="Optional project directory to also scan for workspace-local skills and MCP configs.",
    )
    parser.add_argument(
        "--wide",
        action="store_true",
        help="Disable column truncation in table output.",
    )
    parser.add_argument("--out", type=pathlib.Path, default=None, help="Write output to a file (UTF-8).")
    parser.add_argument(
        "--bundle-dir",
        type=pathlib.Path,
        default=None,
        help="Export html, json, csv, and md files together into the specified directory.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        sections = _parse_sections(args.only)
    except ValueError as exc:
        parser.error(str(exc))
        return 2

    home = pathlib.Path.home()
    workspace = args.workspace.resolve() if args.workspace else None
    q = args.filter.strip()

    programs: list[ProgramEntry] = []
    if "programs" in sections:
        programs = [
            p
            for p in collect_programs(
                home,
                include_store=not args.no_store,
                include_cli_tools=args.cli_tools,
                include_system_packages=args.system_packages,
            )
            if _matches_filter(q, p.name, p.publisher, p.source, p.location)
        ]
        if (args.format == "html" or args.bundle_dir) and programs:
            populate_program_icons(programs, home=home)

    skills: list[SkillEntry] = []
    if "skills" in sections:
        skills = [
            s
            for s in collect_skills(home, include_builtin=not args.no_builtin_skills, workspace=workspace)
            if _matches_filter(q, s.name, s.agent, s.kind, s.description, s.path)
        ]

    mcps: list[McpEntry] = []
    if "mcps" in sections:
        mcps = [
            m
            for m in collect_mcps(home, workspace=workspace)
            if _matches_filter(q, m.name, m.agent, m.transport, m.target, m.details, m.config_path)
        ]

    if args.bundle_dir:
        args.bundle_dir.mkdir(parents=True, exist_ok=True)
        bundle_targets = [
            ("html", "pc-inventory.html"),
            ("json", "pc-inventory.json"),
            ("csv", "pc-inventory.csv"),
            ("markdown", "pc-inventory.md"),
        ]
        written: list[str] = []
        for fmt_name, filename in bundle_targets:
            content = format_output(
                programs=programs,
                skills=skills,
                mcps=mcps,
                sections=sections,
                fmt=fmt_name,
                group_skills=not args.flat_skills,
                wide=args.wide,
            )
            target_file = args.bundle_dir / filename
            target_file.write_text(content + "\n", encoding="utf-8")
            written.append(str(target_file))
        print(
            f"Exported bundle to {args.bundle_dir} "
            f"(programs={len(programs)}, skills={len(skills)}, mcps={len(mcps)}): "
            + ", ".join(pathlib.Path(w).name for w in written)
        )
        return 0

    output = format_output(
        programs=programs,
        skills=skills,
        mcps=mcps,
        sections=sections,
        fmt=args.format,
        group_skills=not args.flat_skills,
        wide=args.wide,
    )

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output + "\n", encoding="utf-8")
        print(
            f"Wrote inventory to {args.out} "
            f"(programs={len(programs)}, skills={len(skills)}, mcps={len(mcps)})"
        )
    else:
        print(output)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
