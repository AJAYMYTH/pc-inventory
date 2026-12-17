import json
import pathlib
import plistlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pc_inventory


class TestPcInventory(unittest.TestCase):
    def test_parse_appx_json_single_and_list(self) -> None:
        single = json.dumps({
            "Name": "OpenAI.Codex",
            "Version": "26.1212.4238.0",
            "Publisher": "CN=OpenAI, O=OpenAI, C=US",
            "InstallLocation": r"C:\Program Files\WindowsApps\OpenAI.Codex",
        })
        items = pc_inventory.parse_appx_json(single)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].name, "OpenAI.Codex")
        self.assertEqual(items[0].publisher, "OpenAI")
        self.assertEqual(items[0].source, "Microsoft Store")

        multi = json.dumps([
            {"Name": "AppOne", "Version": "1.0", "Publisher": "CN=PubOne"},
            {"Name": "AppTwo", "Version": "2.0", "Publisher": "PubTwo"},
        ])
        self.assertEqual(len(pc_inventory.parse_appx_json(multi)), 2)

    def test_parse_skill_frontmatter_multiline_and_singleline(self) -> None:
        md = """---
name: my-custom-skill
description: >-
  First line of description
  second line here.
---

# Body
"""
        name, desc = pc_inventory.parse_skill_frontmatter(md, "fallback")
        self.assertEqual(name, "my-custom-skill")
        self.assertEqual(desc, "First line of description second line here.")

        simple = '---\nname: "quoted-skill"\ndescription: \'Quick helper\'\n---\n'
        name2, desc2 = pc_inventory.parse_skill_frontmatter(simple, "fallback")
        self.assertEqual(name2, "quoted-skill")
        self.assertEqual(desc2, "Quick helper")

    def test_collect_skills_plugins_and_excludes_marketplace_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            # Installed skill
            s1 = home / ".agents" / "skills" / "alpha"
            s1.mkdir(parents=True)
            (s1 / "SKILL.md").write_text("---\nname: alpha\ndescription: Alpha skill\n---\n", encoding="utf-8")

            # Builtin skill
            b1 = home / ".codex" / "skills" / ".system" / "sys-tool"
            b1.mkdir(parents=True)
            (b1 / "SKILL.md").write_text("---\nname: sys-tool\ndescription: Builtin\n---\n", encoding="utf-8")

            # Enabled vs disabled Gemini plugins
            (home / ".gemini" / "config" / "plugins" / "enabled-plug" / "skills" / "p1").mkdir(parents=True)
            (home / ".gemini" / "config" / "plugins" / "enabled-plug" / "skills" / "p1" / "SKILL.md").write_text(
                "---\nname: p1\ndescription: Plugin skill\n---\n", encoding="utf-8"
            )
            (home / ".gemini" / "config" / "plugins" / "disabled-plug" / "skills" / "p2").mkdir(parents=True)
            (home / ".gemini" / "config" / "plugins" / "disabled-plug" / "skills" / "p2" / "SKILL.md").write_text(
                "---\nname: p2\ndescription: Disabled\n---\n", encoding="utf-8"
            )
            (home / ".gemini" / "config" / "config.json").write_text(
                json.dumps({"plugins": {"disabled-plug": {"enabled": False}}}), encoding="utf-8"
            )

            # Marketplace catalog should NOT be treated as installed
            m1 = home / ".claude" / "plugins" / "marketplaces" / "official" / "plugins" / "cat" / "skills" / "cat-skill"
            m1.mkdir(parents=True)
            (m1 / "SKILL.md").write_text("---\nname: cat-skill\n---\n", encoding="utf-8")

            skills = pc_inventory.collect_skills(home, include_builtin=True)
            names = {s.name for s in skills}
            self.assertEqual(names, {"alpha", "sys-tool", "p1"})

            no_builtin = pc_inventory.collect_skills(home, include_builtin=False)
            self.assertEqual({s.name for s in no_builtin}, {"alpha", "p1"})

    def test_collect_mcps_json_toml_and_secret_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            (home / ".claude.json").write_text(
                json.dumps({
                    "mcpServers": {
                        "fastsh": {"command": "fastsh.exe", "args": ["mcp"], "env": {"API_SECRET": "super-secret-value"}}
                    },
                    "projects": {
                        r"C:\proj\demo": {
                            "mcpServers": {
                                "remote-api": {
                                    "url": "https://example.com/mcp",
                                    "headers": {"Authorization": "Bearer secret-token-123"},
                                }
                            }
                        }
                    },
                }),
                encoding="utf-8",
            )
            (home / ".codex").mkdir(parents=True)
            (home / ".codex" / "config.toml").write_text(
                '[mcp_servers.devfolio]\nurl = "https://mcp.devfolio.co/mcp"\n',
                encoding="utf-8",
            )

            mcps = pc_inventory.collect_mcps(home)
            self.assertEqual({m.name for m in mcps}, {"fastsh", "remote-api", "devfolio"})

            rendered_json = pc_inventory.format_output([], [], mcps, {"mcps"}, "json")
            self.assertNotIn("super-secret-value", rendered_json)
            self.assertNotIn("secret-token-123", rendered_json)
            self.assertIn("API_SECRET", rendered_json)
            self.assertIn("Authorization", rendered_json)

    def test_output_formats_and_section_parsing(self) -> None:
        progs = [pc_inventory.ProgramEntry(name="Git", version="2.47.0", publisher="Git", source="Registry")]
        skills = [pc_inventory.SkillEntry(name="fastsh", agent="antigravity/gemini", kind="installed", description="Shell tool", path="x")]
        mcps = [pc_inventory.McpEntry(name="fastsh", agent="codex", transport="stdio", target="fastsh.exe mcp")]

        md = pc_inventory.format_output(progs, skills, mcps, {"programs", "skills", "mcps"}, "markdown")
        self.assertIn("## Programs (1)", md)
        self.assertIn("## Installed Skills (1 unique, 1 total entries)", md)
        self.assertIn("## MCP Servers (1)", md)

        csv_out = pc_inventory.format_output(progs, skills, mcps, {"programs", "mcps"}, "csv")
        lines = csv_out.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[1].startswith("program,Git,"))
        self.assertTrue(lines[2].startswith("mcp,fastsh,"))

    def test_collect_cli_packages_skips_npm_temp_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            appdata = home / "AppData" / "Roaming"
            valid_pkg = appdata / "npm" / "node_modules" / "@openai" / "codex"
            temp_pkg = appdata / "npm" / "node_modules" / "@openai" / ".codex-tmp123"
            valid_pkg.mkdir(parents=True)
            temp_pkg.mkdir(parents=True)
            (valid_pkg / "package.json").write_text(json.dumps({"name": "@openai/codex", "version": "0.154.0"}), encoding="utf-8")
            (temp_pkg / "package.json").write_text(json.dumps({"name": "@openai/codex", "version": "0.144.4"}), encoding="utf-8")

            cli_progs = pc_inventory.collect_cli_packages(home, appdata=appdata)
            self.assertEqual([(p.name, p.version) for p in cli_progs], [("@openai/codex", "0.154.0")])

    def test_clean_icon_spec_and_appx_logo_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            exe = root / "MyApp.exe"
            exe.write_bytes(b"MZ")
            parsed_path, parsed_idx = pc_inventory._clean_icon_spec(f'"{exe}",-101')
            self.assertEqual(parsed_path, exe)
            self.assertEqual(parsed_idx, -101)

            app_dir = root / "StoreApp"
            (app_dir / "Assets").mkdir(parents=True)
            (app_dir / "AppxManifest.xml").write_text(
                '<Package><Properties><Logo>Assets\\Logo.png</Logo></Properties></Package>',
                encoding="utf-8",
            )
            (app_dir / "Assets" / "Logo.scale-100_contrast-white.png").write_bytes(b"png1")
            preferred = app_dir / "Assets" / "Logo.targetsize-48.png"
            preferred.write_bytes(b"png2")
            self.assertEqual(pc_inventory._pick_best_appx_logo(app_dir / "AppxManifest.xml"), preferred)

    def test_html_export_includes_icons_skills_mcps_and_escapes_xss(self) -> None:
        progs = [
            pc_inventory.ProgramEntry(
                name='App <script>alert(1)</script>',
                version="1.2.3",
                publisher="Acme Corp",
                source="Registry (System 64-bit)",
                icon_data_uri="data:image/png;base64,AAAA",
            ),
            pc_inventory.ProgramEntry(name="FallbackApp", version="0.1", source="CLI (npm -g)"),
        ]
        skills = [pc_inventory.SkillEntry(name="fastsh", agent="antigravity/gemini", kind="installed", description="Run <b>fast</b>", path="x")]
        mcps = [pc_inventory.McpEntry(name="supabase", agent="antigravity-cli", transport="http", target="https://mcp.supabase.com/mcp", details="env=[TOKEN]")]

        html_out = pc_inventory.format_output(progs, skills, mcps, {"programs", "skills", "mcps"}, "html")
        self.assertIn("<!DOCTYPE html>", html_out)
        self.assertIn('meta name="color-scheme" content="light dark"', html_out)
        self.assertIn("data:image/png;base64,AAAA", html_out)
        self.assertIn("data:image/svg+xml;base64,", html_out)
        self.assertIn("App &lt;script&gt;alert(1)&lt;/script&gt;", html_out)
        self.assertNotIn("App <script>alert(1)</script>", html_out)
        self.assertIn("fastsh", html_out)
        self.assertIn("supabase", html_out)

    def test_bundle_dir_exports_all_four_formats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            home = tmp_path / "home"
            s1 = home / ".agents" / "skills" / "demo-skill"
            s1.mkdir(parents=True)
            (s1 / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Demo\n---\n", encoding="utf-8")
            out_dir = tmp_path / "bundle"

            orig_home = pathlib.Path.home
            pathlib.Path.home = staticmethod(lambda: home)  # type: ignore[assignment]
            try:
                rc = pc_inventory.main(["--only", "skills,mcps", "--bundle-dir", str(out_dir)])
            finally:
                pathlib.Path.home = orig_home  # type: ignore[assignment]

            self.assertEqual(rc, 0)
            for fname in ("pc-inventory.html", "pc-inventory.json", "pc-inventory.csv", "pc-inventory.md"):
                f = out_dir / fname
                self.assertTrue(f.is_file(), f"Missing {fname}")
                self.assertGreater(f.stat().st_size, 0)

    def test_macos_app_bundle_and_mcp_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            app_dir = home / "Applications" / "Sample.app"
            res_dir = app_dir / "Contents" / "Resources"
            res_dir.mkdir(parents=True)
            (res_dir / "AppIcon.icns").write_bytes(b"icns")
            with (app_dir / "Contents" / "Info.plist").open("wb") as fh:
                plistlib.dump(
                    {
                        "CFBundleDisplayName": "Sample App",
                        "CFBundleShortVersionString": "2.1.0",
                        "CFBundleIdentifier": "com.example.sample",
                        "CFBundleIconFile": "AppIcon",
                    },
                    fh,
                )
            entry = pc_inventory.parse_macos_app_bundle(app_dir)
            self.assertIsNotNone(entry)
            assert entry is not None
            self.assertEqual(entry.name, "Sample App")
            self.assertEqual(entry.version, "2.1.0")
            self.assertEqual(entry.publisher, "com.example.sample")
            self.assertTrue(entry.icon_hint.endswith("AppIcon.icns"))

            # macOS Application Support & Linux XDG MCP configs
            mac_claude = home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
            mac_claude.parent.mkdir(parents=True)
            mac_claude.write_text(json.dumps({"mcpServers": {"mac-srv": {"command": "node"}}}), encoding="utf-8")

            linux_code = home / ".config" / "VSCodium" / "User" / "mcp.json"
            linux_code.parent.mkdir(parents=True)
            linux_code.write_text(json.dumps({"servers": {"linux-srv": {"url": "https://mcp.example.com"}}}), encoding="utf-8")

            mcps = pc_inventory.collect_mcps(home)
            self.assertEqual({m.name for m in mcps}, {"mac-srv", "linux-srv"})

    def test_linux_desktop_icons_and_distro_package_parsers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            desktop = home / "firefox.desktop"
            desktop.write_text(
                "[Desktop Entry]\nType=Application\nName=Firefox\nIcon=firefox\nCategories=Network;WebBrowser;\n",
                encoding="utf-8",
            )
            hidden_desktop = home / "hidden.desktop"
            hidden_desktop.write_text(
                "[Desktop Entry]\nType=Application\nName=Hidden\nNoDisplay=true\n",
                encoding="utf-8",
            )
            parsed = pc_inventory.parse_desktop_entry(desktop)
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(parsed.name, "Firefox")
            self.assertEqual(parsed.icon_hint, "firefox")
            self.assertIsNone(pc_inventory.parse_desktop_entry(hidden_desktop))

            icon_path = home / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "firefox.svg"
            icon_path.parent.mkdir(parents=True)
            icon_path.write_text("<svg></svg>", encoding="utf-8")
            self.assertEqual(pc_inventory.resolve_linux_icon_file("firefox", home=home), icon_path)

        dpkg = pc_inventory.parse_distro_packages_output("dpkg-query", "git\t1:2.43.0-1\tUbuntu Developers\n")
        rpm = pc_inventory.parse_distro_packages_output("rpm", "zsh\t5.9-1.fc40\tFedora Project\n")
        pacman = pc_inventory.parse_distro_packages_output("pacman", "neovim 0.10.2-1\n")
        apk = pc_inventory.parse_distro_packages_output("apk", "curl-8.9.1-r0\n")
        xbps = pc_inventory.parse_distro_packages_output("xbps-query", "ii ripgrep-14.1.0_1 Fast search\n")

        self.assertEqual((dpkg[0].name, dpkg[0].version, dpkg[0].source), ("git", "1:2.43.0-1", "Linux (dpkg-query)"))
        self.assertEqual((rpm[0].name, rpm[0].source), ("zsh", "Linux (rpm)"))
        self.assertEqual((pacman[0].name, pacman[0].version), ("neovim", "0.10.2-1"))
        self.assertEqual((apk[0].name, apk[0].version), ("curl", "8.9.1-r0"))
        self.assertEqual((xbps[0].name, xbps[0].version), ("ripgrep", "14.1.0_1"))


if __name__ == "__main__":
    unittest.main()
