# PC Inventory Tool

A zero-dependency Python CLI tool for Windows that lists and exports:
1. **Installed Programs** (Windows Uninstall Registry + Microsoft Store apps + optional global CLI packages, with real extracted icons in HTML mode)
2. **Installed Skills** across AI coding agents, active plugins, built-ins, and optional workspace directories (`.agents`, Antigravity/Gemini, Claude Code, Codex, Cursor, Copilot, OpenCode, Junie, MiniMax)
3. **Configured MCP Servers** across AI agents, IDEs, desktop clients, and enabled plugins (JSON and TOML configs, with secret values redacted)

## Quick Start

```powershell
# Full inventory (table format)
python pc_inventory.py

# Or via the Windows batch wrapper
.\pc-inventory.cmd
```

## Export Formats

```powershell
# Bundle all 4 formats (.html, .json, .csv, .md) into ./exports
python pc_inventory.py --cli-tools --bundle-dir exports

# Single-format exports
python pc_inventory.py --cli-tools --format html --out exports\pc-inventory.html
python pc_inventory.py --cli-tools --format markdown --out exports\pc-inventory.md
python pc_inventory.py --cli-tools --format json --out exports\pc-inventory.json
python pc_inventory.py --cli-tools --format csv --out exports\pc-inventory.csv
```

## Common Options

```powershell
# List only skills and MCPs (skips programs)
python pc_inventory.py --only skills,mcps

# Filter by keyword
python pc_inventory.py --filter cloudflare

# Skip Microsoft Store apps or built-in agent skills
python pc_inventory.py --no-store --no-builtin-skills

# Show every per-agent skill installation separately
python pc_inventory.py --only skills --flat-skills

# Include project-local skills and MCP configs from a workspace
python pc_inventory.py --workspace C:\path\to\project
```

## Testing

```powershell
python -m unittest discover -s tests -v
```

## Security & Privacy
- MCP `env` and `headers` display **key names only**; values are never printed or exported.
- Generated reports (`exports/`, `pc-inventory.*`) are excluded in `.gitignore` by default so personal machine paths and installed app lists are not pushed unintentionally to a public repository.
