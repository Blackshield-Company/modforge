import json
import runpy
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import build_plugin
from modforge import __version__
from modforge.cli import (
    _is_inside,
    cli_entry,
    export_allowed,
    forbidden_roots,
    locate_lists,
    main,
)
from modforge.steam import GamePaths


def run_cli(argv):
    out = StringIO()
    err = StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def write_rules(path, vanilla=("Skyrim.esm", "Update.esm"), plugins=()):
    path.write_text(
        json.dumps({"vanilla": list(vanilla), "plugins": list(plugins)}),
        encoding="utf-8",
    )
    return path


class EntryPointTests(unittest.TestCase):
    def test_help_version_and_bad_arguments_via_main(self):
        code, out, err = run_cli(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(out, f"modforge {__version__}\n")
        self.assertEqual(err, "")

        code, out, err = run_cli(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("--data", out)
        self.assertIn("--export", out)
        self.assertEqual(err, "")

        code, out, err = run_cli(["--appid", "not-a-number"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("error", err.lower())

        code, out, err = run_cli(["--definitely-unknown"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")

    def test_cli_entry_and_module_main(self):
        out = StringIO()
        with mock.patch.object(sys, "argv", ["modforge", "--version"]), redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                cli_entry()
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(out.getvalue(), f"modforge {__version__}\n")

        out = StringIO()
        with mock.patch.object(sys, "argv", ["modforge", "--version"]), redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                runpy.run_module("modforge", run_name="__main__")
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(f"modforge {__version__}", out.getvalue())


class ExportGuardTests(unittest.TestCase):
    def test_forbidden_roots_variants(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "game" / "Data"
            roots = forbidden_roots(data, root / "other_game", root / "compat" / "489830" / "PFX")
            self.assertEqual(
                roots,
                [data, data.parent, root / "other_game", root / "compat" / "489830"],
            )

            custom_data = root / "CustomDir"
            self.assertEqual(forbidden_roots(custom_data, None, None), [custom_data])
            upper_data = root / "DATA"
            self.assertEqual(forbidden_roots(upper_data, None, None), [upper_data, root])

    def test_export_allowed_boundaries_and_traversal(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "game" / "Data"
            prefix = root / "compat" / "489830"

            self.assertFalse(export_allowed(data, data, None, None))
            self.assertFalse(export_allowed(data / "sub" / "r.json", data, None, None))
            self.assertFalse(export_allowed(data.parent / "r.json", data, None, None))
            self.assertFalse(export_allowed(data / ".." / "escape.json", data, None, None))
            self.assertFalse(export_allowed(data / "sub" / ".." / "out.json", data, None, None))
            self.assertTrue(export_allowed(data / ".." / ".." / "out.json", data, None, None))

            self.assertTrue(export_allowed(root / "game2" / "r.json", data, None, None))
            self.assertFalse(export_allowed(root / "game" / "Data2" / "r.json", data, None, None))

            self.assertFalse(export_allowed(prefix / "report.txt", data, None, prefix / "pfx"))
            self.assertFalse(export_allowed(prefix / "pfx" / "report.txt", data, None, prefix))
            self.assertTrue(export_allowed(root / "anywhere.json", None, None, None))

            custom_data = root / "CustomPlugins"
            self.assertTrue(export_allowed(custom_data.parent / "sibling.json", custom_data, None, None))
            self.assertTrue(export_allowed(root / "CustomPlugins2" / "sibling.json", custom_data, None, None))
            self.assertFalse(export_allowed(custom_data / "inside.json", custom_data, None, None))

    def test_is_inside_handles_errors_and_component_prefixes(self):
        root = Path("rootdir")
        self.assertTrue(_is_inside(root / "sub" / "file.txt", root))
        self.assertFalse(_is_inside(Path("rootdir2") / "file.txt", root))

        with mock.patch.object(Path, "resolve", side_effect=OSError("boom")):
            self.assertFalse(_is_inside(root / "file.txt", root))


class LocateListsTests(unittest.TestCase):
    def test_local_priority_and_prefix_fallback(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "Game" / "Data"
            data.mkdir(parents=True)
            prefix = root / "compat" / "489830"

            def write_lists(folder, names):
                folder.mkdir(parents=True, exist_ok=True)
                for name in names:
                    (folder / name).write_text(name, encoding="utf-8")

            write_lists(data, ["plugins.txt", "loadorder.txt"])
            write_lists(data.parent, ["plugins.txt", "loadorder.txt"])
            prefix_lists = prefix / "pfx" / "drive_c" / "users" / "steamuser" / "AppData" / "Local" / "Skyrim Special Edition"
            write_lists(prefix_lists, ["plugins.txt", "loadorder.txt"])

            self.assertEqual(locate_lists(data, prefix, 489830), (data / "plugins.txt", data / "loadorder.txt"))

            with mock.patch("modforge.cli.find_lists_in_prefix", return_value=(None, None)) as mocked:
                self.assertEqual(locate_lists(data, prefix, 489830), (data / "plugins.txt", data / "loadorder.txt"))
                mocked.assert_not_called()

            (data / "loadorder.txt").unlink()
            self.assertEqual(locate_lists(data, prefix, 489830), (data / "plugins.txt", data.parent / "loadorder.txt"))

            (data.parent / "loadorder.txt").unlink()
            self.assertEqual(locate_lists(data, prefix, 489830), (data / "plugins.txt", prefix_lists / "loadorder.txt"))

            (data / "plugins.txt").unlink()
            self.assertEqual(locate_lists(data, None, 489830), (data.parent / "plugins.txt", None))

            only_parent_load = root / "only_parent_load" / "Data"
            only_parent_load.mkdir(parents=True)
            write_lists(only_parent_load.parent, ["loadorder.txt"])
            self.assertEqual(
                locate_lists(only_parent_load, prefix, 489830),
                (prefix_lists / "plugins.txt", only_parent_load.parent / "loadorder.txt"),
            )


class CliRunEdgeTests(unittest.TestCase):
    def test_rules_argument_errors(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "Data"
            data.mkdir()

            missing_rules = root / "missing.json"
            code, out, err = run_cli(["--data", str(data), "--rules", str(missing_rules)])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("rules file not found", err)

            code, out, err = run_cli(["--data", str(data), "--rules", str(data)])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("rules file not found", err)

            bad_json = root / "bad.json"
            bad_json.write_text("{broken", encoding="utf-8")
            code, out, err = run_cli(["--data", str(data), "--rules", str(bad_json)])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("rules file is not valid JSON", err)

            list_json = root / "list.json"
            list_json.write_text("[1, 2]", encoding="utf-8")
            code, out, err = run_cli(["--data", str(data), "--rules", str(list_json)])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("rules file must be a JSON object", err)

    def test_default_rules_fallback_and_repo_rules_loaded(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "Data"
            data.mkdir()
            build_plugin.write_plugin(data / "Skyrim.esm", esm=True)

            missing_default = root / "missing-default.json"
            with mock.patch("modforge.cli.default_rules_path", return_value=missing_default):
                code, out, err = run_cli(["--data", str(data), "--json"])
            self.assertEqual(code, 0, err)
            self.assertIn("rules file not found", err)
            report = json.loads(out)
            self.assertIsNone(report["rules"])
            self.assertEqual(report["tool"], "modforge")
            self.assertEqual(report["version"], __version__)
            self.assertIs(report["free"], True)
            self.assertIs(report["read_only"], True)
            self.assertEqual(report["plugins"][0]["result"], "base")

            bad_default = root / "bad-default.json"
            bad_default.write_text("not json", encoding="utf-8")
            with mock.patch("modforge.cli.default_rules_path", return_value=bad_default):
                code, out, err = run_cli(["--data", str(data), "--json"])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("rules file is not valid JSON", err)

            code, out, err = run_cli(["--data", str(data), "--json"])
            self.assertEqual(code, 0, err)
            report = json.loads(out)
            self.assertIsNotNone(report["rules"])
            self.assertTrue(str(report["rules"]).endswith("series.json"))

    def test_data_mods_and_steam_discovery_errors(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "Data"
            data.mkdir()
            rules = write_rules(root / "rules.json")

            for bad_data in (root / "missing_data", rules):
                code, out, err = run_cli(["--data", str(bad_data), "--rules", str(rules)])
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("data folder not found", err)

            for bad_mods in (root / "missing_mods", rules):
                code, out, err = run_cli(["--data", str(data), "--rules", str(rules), "--mods", str(bad_mods)])
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("mods folder not found", err)

            steam = root / "steam"
            (steam / "steamapps").mkdir(parents=True)
            for appid in (489830, 777):
                code, out, err = run_cli(["--steam", str(steam), "--appid", str(appid), "--rules", str(rules)])
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn(f"data folder not found for app {appid} (pass --data)", err)

            fake_paths = GamePaths(appid=555, data=root / "not_created_data")
            with mock.patch("modforge.cli.discover", return_value=fake_paths):
                code, out, err = run_cli(["--appid", "555", "--rules", str(rules)])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("app 555", err)

    def test_metadata_fields_and_mods_search_dirs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "game" / "DATA"
            data.mkdir(parents=True)
            rules = write_rules(root / "rules.json")

            mods = root / "mods"
            (mods / "ModFolder").mkdir(parents=True)
            nested = build_plugin.write_plugin(
                mods / "ModFolder" / "Nested.esp",
                records=[{"type": "GLOB", "formid": 0x800, "edid": "NES_One"}],
            )
            build_plugin.write_plugin(mods / "DirectOnly.esp")
            (data / "plugins.txt").write_text("*Nested.esp\n*DirectOnly.esp\n", encoding="utf-8")

            prefix_arg = root / "compat" / "489830" / "pfx"
            code, out, err = run_cli(
                [
                    "--data",
                    str(data),
                    "--prefix",
                    str(prefix_arg),
                    "--mods",
                    str(mods),
                    "--rules",
                    str(rules),
                    "--appid",
                    "123456",
                    "--json",
                ]
            )
            self.assertEqual(code, 1, err)
            report = json.loads(out)
            self.assertEqual(report["appid"], 123456)
            self.assertEqual(report["data"], str(data.resolve()))
            self.assertEqual(report["game"], str(data.parent.resolve()))
            self.assertEqual(report["prefix"], str((root / "compat" / "489830").resolve()))
            self.assertEqual(report["rules"], str(rules))
            self.assertEqual(report["load_order_source"], "plugins.txt")

            rows = {row["file"]: row for row in report["plugins"]}
            self.assertEqual(set(rows), {"Nested.esp", "DirectOnly.esp"})
            self.assertIs(rows["Nested.esp"]["found"], True)
            self.assertEqual(Path(rows["Nested.esp"]["path"]).resolve(), nested.resolve())
            self.assertIs(rows["DirectOnly.esp"]["found"], False)

    def test_list_autolocation_and_explicit_list_override(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "Game" / "Data"
            data.mkdir(parents=True)
            rules = write_rules(root / "rules.json")
            build_plugin.write_plugin(data / "Child.esp")
            build_plugin.write_plugin(data / "Decoy.esp")
            (data.parent / "plugins.txt").write_text("*Child.esp\n", encoding="utf-8")

            code, out, err = run_cli(["--data", str(data), "--rules", str(rules), "--json"])
            self.assertEqual(code, 0, err)
            report = json.loads(out)
            self.assertEqual(report["load_order_source"], "plugins.txt")
            self.assertEqual([row["file"] for row in report["plugins"]], ["Child.esp"])
            self.assertEqual(report["game"], str(data.parent.resolve()))

            custom_plugins = root / "lists" / "custom_plugins.txt"
            custom_loadorder = root / "lists" / "custom_loadorder.txt"
            custom_plugins.parent.mkdir(parents=True)
            custom_plugins.write_text("*Decoy.esp\n", encoding="utf-8")
            custom_loadorder.write_text("Decoy.esp\n", encoding="utf-8")

            code, out, err = run_cli(
                [
                    "--data",
                    str(data),
                    "--rules",
                    str(rules),
                    "--plugins",
                    str(custom_plugins),
                    "--loadorder",
                    str(custom_loadorder),
                    "--json",
                ]
            )
            self.assertEqual(code, 0, err)
            report = json.loads(out)
            self.assertEqual(report["load_order_source"], "plugins.txt+loadorder.txt")
            self.assertEqual([row["file"] for row in report["plugins"]], ["Decoy.esp"])


class ExportRunTests(unittest.TestCase):
    def test_refused_export_still_outputs_report_without_exported_key(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "game" / "Data"
            data.mkdir(parents=True)
            build_plugin.write_plugin(data / "Solo.esp")
            (data / "plugins.txt").write_text("*Solo.esp\n", encoding="utf-8")
            rules = write_rules(root / "rules.json")

            prefix = root / "compat" / "489830"
            target = prefix / "report.json"
            code, out, err = run_cli(
                [
                    "--data",
                    str(data),
                    "--prefix",
                    str(prefix),
                    "--rules",
                    str(rules),
                    "--export",
                    str(target),
                    "--json",
                ]
            )
            self.assertEqual(code, 2)
            self.assertIn("inside the game or prefix", err)
            self.assertFalse(target.exists())
            report = json.loads(out)
            self.assertNotIn("exported", report)
            self.assertEqual(report["data"], str(data.resolve()))

    def test_successful_export_with_hard_conflicts_exits_1_and_matches_stdout(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "game" / "Data"
            data.mkdir(parents=True)
            build_plugin.write_plugin(
                data / "One.esp",
                records=[{"type": "GLOB", "formid": 0x800, "edid": "DUP_A"}],
            )
            build_plugin.write_plugin(
                data / "Two.esp",
                records=[{"type": "GLOB", "formid": 0x801, "edid": "DUP_B"}],
            )
            (data / "plugins.txt").write_text("*One.esp\n*Two.esp\n", encoding="utf-8")
            rules = write_rules(root / "rules.json")

            dest = root / "nested" / "deep" / "report.json"
            code, out, err = run_cli(
                ["--data", str(data), "--rules", str(rules), "--export", str(dest), "--json"]
            )
            self.assertEqual(code, 1, err)
            self.assertEqual(err, "")
            self.assertTrue(dest.is_file())
            self.assertEqual(out, dest.read_text(encoding="utf-8"))
            saved = json.loads(out)
            self.assertEqual(saved["exported"], str(dest.resolve()))
            self.assertGreater(saved["summary"]["hard"], 0)


if __name__ == "__main__":
    unittest.main()
