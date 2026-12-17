# PC Inventory Tool — Project Memory

## Project Overview
A standalone Windows CLI script tool (`pc_inventory.py`) that discovers, lists, and exports:
1. **Installed Programs** (Windows Uninstall Registry + Microsoft Store Appx packages + optional global CLI packages, with real extracted icons in HTML mode).
2. **Installed Skills** across AI coding agents and active plugin ecosystems on the machine (`.agents`, Antigravity/Gemini, Claude Code, Codex, Cursor, GitHub Copilot, OpenCode, Junie, MiniMax, and optional project workspace).
3. **Configured MCP Servers** across AI agents, IDEs, desktop clients, and enabled plugins (JSON and TOML configs), with secret values redacted.

## Technology Stack
- **Language:** Python 3.11+ (verified on Python 3.14.10), standard library only (`winreg`, `tomllib`, `json`, `pathlib`, `argparse`, `subprocess`, `csv`, `html`, `base64`, `shutil`, `re`, `unittest`).
- **OS Target:** Windows (with PowerShell 5.1 fallback for `Get-AppxPackage` Store apps and `System.Drawing` / `ExtractIconEx` batch PE/ICO icon extraction).
- **Wrapper & Packaging:** `pc-inventory.cmd`, `pyproject.toml`, `LICENSE` (MIT), `.gitignore`.

## Project Architecture
- `pc_inventory.py` — Main CLI entrypoint, collectors (`collect_programs`, `collect_skills`, `collect_mcps`), icon extractor (`populate_program_icons`), filter/grouping logic, formatters (`table`, `json`, `markdown`, `csv`, `html`), and `--bundle-dir` multi-format export.
- `pc-inventory.cmd` — Windows batch launcher invoking `python pc_inventory.py %*`.
- `tests/test_pc_inventory.py` — Unit test suite (9 tests).
- `exports/` — Bundled output directory (`pc-inventory.html`, `pc-inventory.json`, `pc-inventory.csv`, `pc-inventory.md`), git-ignored by default.
- `pyproject.toml`, `LICENSE`, `.gitignore`, `README.md`, `MEMORY.md` — GitHub packaging and documentation.

## Implemented Features
- **Programs collector:** Reads `HKLM` (64-bit & WOW6432Node) and `HKCU` Uninstall registry keys (filtering system components/updates and deduplicating by name+version), queries Microsoft Store apps via `Get-AppxPackage` (disable with `--no-store`), and optionally scans global CLI packages (`cargo`, `scoop`, `npm -g`, `bun -g`, `uv`, `choco` via `--cli-tools`).
- **Windows program icon extraction (HTML mode):** Extracts real 32x32 PNG icons from registry `DisplayIcon`/`InstallLocation` executables (via a single batched PowerShell `System.Drawing` + `ExtractIconEx` call) and Store `AppxManifest.xml` logo assets, falling back to deterministic SVG monogram badges.
- **Interactive HTML export (`--format html`):** Self-contained offline HTML report featuring an Icon Grid & Sortable Table toggle for programs, tabbed sections for Programs, Skills, and MCP Servers, live search (`/`) updating counts across all tabs, dropdown filters, light/dark theme toggle, responsive container-query tables, and HTML escaping.
- **Bundle export (`--bundle-dir <dir>`):** Exports `pc-inventory.html`, `pc-inventory.json`, `pc-inventory.csv`, and `pc-inventory.md` together in one run.
- **Skills & MCP collectors:** Active-only plugin discovery across major AI coding agents with secret values redacted in MCP outputs.

## Development Progress
- Added `--bundle-dir` multi-format export and generated all 4 formats (`html`, `json`, `csv`, `md`) into `C:\Users\javal\pc-inventory\exports`.
- Verified 9/9 unit tests passing (`python -m unittest discover -s C:/Users/javal/pc-inventory/tests -v`).
- Prepared GitHub repository structure (`pyproject.toml`, `LICENSE`, `.gitignore`, `README.md`) and initialized local `git` repository on `main`.

## Technical Decisions
- **Git-ignore personal exports by default:** `exports/` and `pc-inventory.*` reports are listed in `.gitignore` so personal machine paths, installed app lists, and project references are not committed to a public GitHub repository unless explicitly requested.
- **Batch PE icon extraction:** Extracts all Win32 `.exe`/`.ico`/`.dll` icons in one PowerShell invocation via stdin JSON.

## Dependencies & Configuration
- Runtime: Python 3.11+ (for built-in `tomllib`).
- Optional: Windows PowerShell (`powershell.exe`) for Microsoft Store (`Get-AppxPackage`) enumeration and Win32 icon extraction.

## Known Issues & Limitations
- `pc-inventory.csv` in the project root was locked by another process during cleanup; `exports/` holds the fresh bundled outputs.

## Pending Tasks
- Add the user's GitHub remote URL and `git push -u origin main` once the user shares the repository URL.

## Next Steps
- Push to GitHub when the user provides the repository URL.
