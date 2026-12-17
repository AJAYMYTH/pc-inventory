<p align="center">
  <img src="assets/logo.png" alt="pc-inventory logo" width="128" />
</p>

# PC Inventory Tool (`pc-inventory`)

A zero-dependency Python CLI tool for **Windows, macOS, and Linux** that lists and exports:
1. **Installed Programs**
   - **Windows:** Uninstall Registry (`HKLM`/`HKCU`), Microsoft Store (`Appx`), and `.exe`/`.ico`/Store icons in HTML mode
   - **macOS:** `.app` bundles (`/Applications`, `/System/Applications`, `~/Applications`) with `Info.plist` metadata + `.icns`/`.png` icons via `sips`, plus Homebrew formulas/casks
   - **Linux (all distros):** XDG `.desktop` apps + theme icons, Flatpak, Snap, AppImage, Homebrew, plus optional `--system-packages` for `dpkg` (Debian/Ubuntu/Mint), `rpm` (Fedora/RHEL/openSUSE), `pacman` (Arch/Manjaro), `apk` (Alpine), `xbps-query` (Void), `portage` (Gentoo), and `nix-env` (NixOS)
   - **Global CLI tools (`--cli-tools`):** `cargo`, `npm -g`, `bun -g`, `uv`, `pipx`, `scoop`, `choco`
2. **Installed Skills** across AI coding agents, active plugins, built-ins, and optional workspace directories (`.agents`, Antigravity/Gemini, Claude Code, Codex, Cursor, Copilot, OpenCode, Junie, MiniMax)
3. **Configured MCP Servers** across AI agents, IDEs, desktop clients (Windows `%APPDATA%`, macOS `~/Library/Application Support`, Linux `~/.config`), and enabled plugins (with secret values redacted)

## Quick Start

```bash
# Full inventory (table format)
python3 pc_inventory.py

# Or install globally as a CLI command (zero external deps)
pip install .
pc-inventory
```

On Windows PowerShell / Command Prompt:
```powershell
python pc_inventory.py
.\pc-inventory.cmd
```

## Export Formats

```bash
# Bundle all 4 formats (.html, .json, .csv, .md) into ./exports
python3 pc_inventory.py --cli-tools --bundle-dir exports

# Single-format exports
python3 pc_inventory.py --cli-tools --format html --out exports/pc-inventory.html
python3 pc_inventory.py --cli-tools --format markdown --out exports/pc-inventory.md
python3 pc_inventory.py --cli-tools --format json --out exports/pc-inventory.json
python3 pc_inventory.py --cli-tools --format csv --out exports/pc-inventory.csv
```

## Common Options

```bash
# Include Linux/macOS distro packages (dpkg, rpm, pacman, apk, xbps, portage, nix)
python3 pc_inventory.py --system-packages

# List only skills and MCPs
python3 pc_inventory.py --only skills,mcps

# Filter by keyword
python3 pc_inventory.py --filter cloudflare

# Skip Microsoft Store apps (Windows) or built-in agent skills
python3 pc_inventory.py --no-store --no-builtin-skills

# Show every per-agent skill installation separately
python3 pc_inventory.py --only skills --flat-skills

# Include project-local skills and MCP configs from a workspace
python3 pc_inventory.py --workspace /path/to/project
```

## Testing

```bash
python3 -m unittest discover -s tests -v
```

## Security & Privacy
- MCP `env` and `headers` display **key names only**; values are never printed or exported.
- Generated reports (`exports/`, `pc-inventory.*`) are excluded in `.gitignore` by default so personal machine paths and installed app lists are not pushed unintentionally to a public repository.
