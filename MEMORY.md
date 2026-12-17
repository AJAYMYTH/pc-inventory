# PC Inventory Tool — Project Memory

## Project Overview
A zero-dependency cross-platform Python CLI tool (`pc_inventory.py`) for **Windows, macOS, and Linux** that discovers, lists, and exports:
1. **Installed Programs** across Windows (Registry/Store), macOS (`.app` bundles/Homebrew), and Linux (`.desktop` apps, Flatpak, Snap, AppImage, Homebrew, plus optional distro packages via `--system-packages`) and global CLI tools (`--cli-tools`).
2. **Installed Skills** across AI coding agents and active plugin ecosystems (`.agents`, Antigravity/Gemini, Claude Code, Codex, Cursor, GitHub Copilot, OpenCode, Junie, MiniMax, and optional workspace).
3. **Configured MCP Servers** across AI agents, IDEs, desktop clients (Windows `%APPDATA%`, macOS `~/Library/Application Support`, Linux `~/.config`), and enabled plugins, with secret values redacted.

## Technology Stack
- **Language:** Python 3.11+ (verified on Python 3.14.10), standard library only (`winreg`, `plistlib`, `tomllib`, `json`, `pathlib`, `argparse`, `subprocess`, `csv`, `html`, `base64`, `shutil`, `re`, `unittest`).
- **OS Targets:** Windows, macOS, Linux (Debian/Ubuntu/Mint, Fedora/RHEL/openSUSE, Arch/Manjaro, Alpine, Void, Gentoo, NixOS, Flatpak, Snap, AppImage).
- **Packaging & Remote:** `pyproject.toml` (`pc-inventory` entrypoint), `pc-inventory.cmd`, `LICENSE` (MIT), `.gitignore`, pushed to `https://github.com/AJAYMYTH/pc-inventory.git`.

## Project Architecture
- `pc_inventory.py` — Main CLI entrypoint, OS-specific program & icon collectors, cross-platform MCP/skill collectors, filter/grouping logic, formatters (`table`, `json`, `markdown`, `csv`, `html`), and `--bundle-dir` multi-format export.
- `pc-inventory.cmd` — Windows batch launcher invoking `python pc_inventory.py %*`.
- `assets/logo.png` — 512x512 project logo featured in `README.md`.
- `tests/test_pc_inventory.py` — Unit test suite (11 tests covering Windows, macOS, and Linux parsing/collection/export).
- `exports/` — Bundled output directory (`pc-inventory.html`, `pc-inventory.json`, `pc-inventory.csv`, `pc-inventory.md`), git-ignored by default.

## Implemented Features
- **Windows:** Registry Uninstall hives + Microsoft Store (`Get-AppxPackage`) + batched PowerShell `System.Drawing` / `ExtractIconEx` PNG icon extraction + Store `AppxManifest.xml` logo lookup.
- **macOS:** `.app` bundle `Info.plist` parsing + `.icns`/`.png` conversion via `sips` + Homebrew formulas/casks + `~/Library/Application Support` MCP config paths.
- **Linux (all distros):** XDG `.desktop` parsing + XDG theme icon lookup (`.svg`/`.png`), Flatpak, Snap, AppImage, Homebrew, `~/.config` XDG MCP config paths (`Code`, `Code - OSS`, `VSCodium`, `Cursor`, `Windsurf`, `Claude`), and `--system-packages` for `dpkg-query`, `rpm`, `pacman`, `apk`, `xbps-query`, Gentoo `/var/db/pkg`, and `nix-env`.
- **Global CLI tools (`--cli-tools`):** `cargo`, `scoop`, `npm -g` (Windows/macOS/Linux), `bun -g`, `uv`, `pipx`, `choco`.
- **Interactive HTML & Bundle export:** `--format html` and `--bundle-dir <dir>` exporting `.html`, `.json`, `.csv`, `.md`.

## Development Progress
- Implemented macOS and Linux (all distros) support across program, icon, CLI package, and MCP collectors.
- Verified 11/11 unit tests passing (`python -m unittest discover -s C:/Users/javal/pc-inventory/tests -v`).
- Verified Windows live bundle export (`programs=156, skills=353, mcps=36`).
- Committed and pushed cross-platform support to `https://github.com/AJAYMYTH/pc-inventory.git` (`main`).

## Technical Decisions
- **Separate `--system-packages` from default Linux apps:** Keeps Linux default listing focused on user-facing desktop apps (`.desktop`, Flatpak, Snap, AppImage, Homebrew) instead of thousands of `lib*` packages, while `--system-packages` exposes every distro package.
- **Git-ignore personal exports by default:** `exports/` and `pc-inventory.*` reports remain untracked via `.gitignore`.

## Dependencies & Configuration
- Runtime: Python 3.11+ (`tomllib`, `plistlib`, stdlib).
- Optional OS utilities: PowerShell on Windows (Store & PE icon extraction), `sips` on macOS (`.icns` -> `.png` conversion).

## Known Issues & Limitations
- macOS and Linux collectors were tested via unit tests on Windows; live runtime execution on physical macOS/Linux hosts has not yet been run here.

## Pending Tasks
- None.

## Next Steps
- Test live on macOS or Linux with `python3 pc_inventory.py --cli-tools --bundle-dir exports`.
