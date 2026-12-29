import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modforge.loadorder import (
    merge_order,
    parse_loadorder_txt,
    parse_plugins_txt,
    prepend_base,
    read_order,
    read_text,
    scan_data_plugins,
)
from modforge.report import _fmt_masters, render_json, render_text, short_path


class ReadTextTests(unittest.TestCase):
    def test_encodings_bom_and_nul_cleanup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            utf8_bom_nuls = root / "bom-nuls.txt"
            utf8_bom_nuls.write_bytes(b"\x00\xef\xbb\xbf*\x00One.esp\n")
            self.assertEqual(read_text(utf8_bom_nuls), "*One.esp\n")

            be_bom = root / "be-bom.txt"
            be_bom.write_bytes(b"\xfe\xff" + "*Be.esp\n".encode("utf-16-be"))
            self.assertEqual(read_text(be_bom), "*Be.esp\n")

            be_bom_odd = root / "be-bom-odd.txt"
            be_bom_odd.write_bytes(b"\xfe\xff" + "*Be.esp\n".encode("utf-16-be") + b"\x00")
            self.assertEqual(read_text(be_bom_odd), "*Be.esp\n")

            utf8_non_ascii = root / "utf8.txt"
            utf8_non_ascii.write_bytes("*Mød.esp\n".encode("utf-8"))
            self.assertEqual(read_text(utf8_non_ascii), "*Mød.esp\n")

            with self.assertRaises(OSError):
                read_text(root / "does-not-exist.txt")


class ParseListTests(unittest.TestCase):
    def test_parse_plugins_txt_enabled_disabled_and_names(self):
        text = "\n".join(
            [
                "# comment",
                "   # indented comment",
                "",
                "*One.esp",
                "Two.esp",
                "*  Sub\\Dir\\Three.ESM",
                "*",
                "*   ",
                "   *Spaced.esp  ",
                "*C:\\Mods\\Nested\\Four.esp",
            ]
        )
        enabled, disabled = parse_plugins_txt(text)
        self.assertEqual(enabled, ["One.esp", "Three.ESM", "Spaced.esp", "Four.esp"])
        self.assertEqual(disabled, ["Two.esp"])

    def test_parse_loadorder_txt_keeps_unstarred_and_strips_stars(self):
        text = "# c\nOne.esp\n*Two.esp\nSub\\Three.esp\n*\n\n"
        self.assertEqual(parse_loadorder_txt(text), ["One.esp", "Two.esp", "Three.esp"])


class MergeOrderTests(unittest.TestCase):
    def test_empty_load_names_falls_back_to_copy_of_enabled(self):
        enabled = ["One.esp", "Two.esp"]
        for load_names in (None, []):
            with self.subTest(load_names=load_names):
                result = merge_order(enabled, ["One.esp"], load_names, True)
                self.assertEqual(result, ["One.esp", "Two.esp"])
                result.append("Three.esp")
                self.assertEqual(enabled, ["One.esp", "Two.esp"])

    def test_load_names_with_plugins_present(self):
        result = merge_order(
            ["MissingInLoad.esp", "AlsoEnabled.esp", "Extra1.esp", "Extra2.esp"],
            ["Blocked.esp"],
            ["Blocked.esp", "AlsoEnabled.esp", "NotEnabled.esp", "Update.esm", "ALSOENABLED.esp", "Skyrim.esm"],
            True,
        )
        self.assertEqual(
            result,
            ["AlsoEnabled.esp", "Update.esm", "Skyrim.esm", "MissingInLoad.esp", "Extra1.esp", "Extra2.esp"],
        )

    def test_load_names_without_plugins_present(self):
        result = merge_order(
            ["Ignored.esp"],
            ["Off.esp"],
            ["B.esp", "Off.esp", "b.ESP", "A.esp"],
            False,
        )
        self.assertEqual(result, ["B.esp", "A.esp"])


class ScanAndOrderTests(unittest.TestCase):
    def test_scan_data_plugins_sorting_and_filtering(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "Data"
            data.mkdir()
            names = [
                "B.esp",
                "a.esp",
                "Zebra.esm",
                "Skyrim.esm",
                "Update.esm",
                "A.esl",
                "b.ESL",
                "alpha.ESM",
                "Dragonborn.esm",
                "Dawnguard.esm",
                "HearthFires.esm",
                "Readme.txt",
                "Mod.bsa",
            ]
            for name in names:
                (data / name).write_bytes(b"")
            (data / "Fake.esp").mkdir()

            self.assertEqual(
                scan_data_plugins(data),
                [
                    "Skyrim.esm",
                    "Update.esm",
                    "Dawnguard.esm",
                    "HearthFires.esm",
                    "Dragonborn.esm",
                    "alpha.ESM",
                    "Zebra.esm",
                    "A.esl",
                    "b.ESL",
                    "a.esp",
                    "B.esp",
                ],
            )
            self.assertEqual(scan_data_plugins(root / "missing"), [])
            self.assertEqual(scan_data_plugins(data / "Readme.txt"), [])

    def test_prepend_base_search_dirs_disabled_and_existing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "Data"
            data.mkdir()
            search = root / "search"
            search.mkdir()
            (search / "skyrim.esm").write_bytes(b"")
            (search / "update.esm").write_bytes(b"")

            self.assertEqual(
                prepend_base(["Other.esp"], data, [], [search]),
                ["Skyrim.esm", "Update.esm", "Other.esp"],
            )
            self.assertEqual(
                prepend_base(["Other.esp"], data, ["UPDATE.ESM"], [search]),
                ["Skyrim.esm", "Other.esp"],
            )
            self.assertEqual(
                prepend_base(["SKYRIM.ESM", "Other.esp"], data, [], [search]),
                ["Update.esm", "SKYRIM.ESM", "Other.esp"],
            )

            (search / "skyrim.esm").unlink()
            (search / "Skyrim.esm").mkdir()
            self.assertEqual(
                prepend_base([], data, [], [search]),
                ["Update.esm"],
            )

    def test_read_order_loadorder_only_and_non_file_plugins_path(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "Data"
            data.mkdir()
            (data / "Skyrim.esm").write_bytes(b"")
            (data / "Foo.esp").write_bytes(b"")
            (data / "Bar.esp").write_bytes(b"")

            loadorder = data / "loadorder.txt"
            loadorder.write_text("Foo.esp\nBar.esp\n", encoding="utf-8")
            names, source = read_order(data, None, loadorder)
            self.assertEqual(source, "loadorder.txt")
            self.assertEqual(names, ["Skyrim.esm", "Foo.esp", "Bar.esp"])

            plugins_dir = data / "plugins.txt"
            plugins_dir.mkdir()
            names, source = read_order(data, plugins_dir, None)
            self.assertEqual(source, "directory")
            self.assertEqual(names, ["Skyrim.esm", "Bar.esp", "Foo.esp"])


class ReportTests(unittest.TestCase):
    def test_short_path_limits_and_path_input(self):
        self.assertEqual(short_path("x" * 42), "x" * 42)
        text = "abcdefghij" + "x" * 33
        shortened = short_path(text)
        self.assertEqual(shortened, "..." + text[-39:])
        self.assertEqual(len(shortened), 42)
        self.assertEqual(short_path("abcdefgh", 4), "...h")
        self.assertEqual(short_path(Path("folder") / "Mod.esp"), str(Path("folder") / "Mod.esp"))

    def test_fmt_masters_widths(self):
        self.assertEqual(_fmt_masters([], 24), "--")
        self.assertEqual(_fmt_masters([], 2), "--")
        self.assertEqual(_fmt_masters(["Skyrim.esm"], 24), "Skyrim.esm")
        masters = ["Alpha.esm", "Beta.esm", "Gamma.esm"]
        self.assertEqual(_fmt_masters(masters, 24), "Alpha.esm, Beta.esm, ...")
        self.assertEqual(_fmt_masters(masters, 4), "A...")
        self.assertEqual(_fmt_masters(masters, 3), "Alp")
        self.assertEqual(_fmt_masters(masters, 2), "Al")

    def _base_report(self):
        return {
            "appid": 489830,
            "data": str(Path("game") / "Data"),
            "plugins": [],
            "issues": [],
            "summary": {"conflicts": 0, "missing_masters": 0, "notes": 0},
        }

    def test_issue_dedup_case_matching_and_loose_section(self):
        report = self._base_report()
        report["plugins"] = [
            {"index": 1, "file": "Alpha.esp", "result": "CONFLICT", "prefix": "ALP_", "masters": ["Skyrim.esm"]},
            {"index": 2, "file": "Beta.esp", "result": "ok", "prefix": None, "masters": []},
        ]
        report["issues"] = [
            {"code": "c1", "message": "msg one", "plugins": ["ALPHA.ESP"]},
            {"code": "c1", "message": "msg one", "plugins": ["Alpha.esp"]},
            {"code": "c2", "message": "msg two", "plugins": ["Alpha.esp", "Beta.esp"]},
            {"code": "loose1", "message": "loose issue msg", "plugins": []},
            {"code": "loose2", "message": "no plugins key issue"},
        ]
        text = render_text(report)
        self.assertEqual(text.count("msg one"), 1)
        self.assertEqual(text.count("msg two"), 2)
        self.assertEqual(text.count("loose issue msg"), 1)
        self.assertEqual(text.count("no plugins key issue"), 1)

        lines = text.splitlines()
        row1 = next(i for i, line in enumerate(lines) if "Alpha.esp" in line and line.startswith("| 1 "))
        row2 = next(i for i, line in enumerate(lines) if "Beta.esp" in line and line.startswith("| 2 "))
        msg_one = next(i for i, line in enumerate(lines) if "msg one" in line)
        msg_two_idxs = [i for i, line in enumerate(lines) if "msg two" in line]
        loose1 = next(i for i, line in enumerate(lines) if "loose issue msg" in line)

        self.assertTrue(row1 < msg_one < row2)
        self.assertTrue(row1 < msg_two_idxs[0] < row2 < msg_two_idxs[1] < loose1)
        self.assertIn("--", lines[row2])
        self.assertIn("Skyrim.esm", lines[row1])

    def test_header_footers_widths_and_exported_trailer(self):
        report = self._base_report()
        report["appid"] = 12345
        report["plugins"] = [
            {
                "index": 1,
                "file": "VeryLongPluginNameThatExceedsNormalBoxWidthConsiderably.esp",
                "result": "ok",
                "prefix": None,
                "masters": ["Skyrim.esm", "Update.esm", "Dawnguard.esm"],
            }
        ]
        report["summary"] = {"conflicts": 1, "missing_masters": 1, "notes": 1}
        text = render_text(report)
        lines = text.splitlines()
        self.assertIn("MODFORGE   app 12345   free", lines[1])
        self.assertIn("1 conflict, 1 missing masters, 1 note", text)
        self.assertIn("Skyrim.esm, Update.es...", text)
        self.assertTrue(lines[-1].startswith("+"))

        box_lines = [line for line in lines if line.startswith(("+", "|"))]
        self.assertEqual(len(box_lines), len(lines))
        self.assertEqual(len({len(line) for line in box_lines}), 1)
        self.assertGreater(len(box_lines[0]), 66)

        report["summary"] = {"conflicts": 2, "missing_masters": 0, "notes": 2}
        report["exported"] = str(Path("out") / "report.txt")
        text = render_text(report)
        self.assertIn("2 conflicts, 0 missing masters, 2 notes", text)
        self.assertTrue(text.endswith(f"exported: {Path('out') / 'report.txt'}\n"))
        self.assertTrue(text.splitlines()[-2].startswith("+"))

        report["summary"] = {}
        report["exported"] = ""
        text = render_text(report)
        self.assertIn("0 conflicts, 0 missing masters", text)
        footer_line = next(line for line in text.splitlines() if "missing masters" in line)
        self.assertIn("0 conflicts, 0 missing masters", footer_line)
        self.assertNotIn("0 notes", footer_line)

    def test_default_appid_and_render_json_unicode(self):
        report = {"plugins": [], "issues": [], "summary": {}}
        text = render_text(report)
        self.assertIn("MODFORGE   Skyrim SE   free", text)

        payload = {"name": "Mød_É", "nested": {"x": [1, 2]}, "ok": True}
        rendered = render_json(payload)
        self.assertEqual(json.loads(rendered), payload)
        self.assertIn("Mød_É", rendered)
        self.assertIn('\n  "name"', rendered)
        self.assertTrue(rendered.endswith("\n"))
        self.assertFalse(rendered.endswith("\n\n"))


if __name__ == "__main__":
    unittest.main()
