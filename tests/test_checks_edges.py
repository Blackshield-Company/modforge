import json
import struct
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import build_plugin
from modforge.checks import (
    VANILLA_DEFAULT,
    _edid_prefixes,
    _infer_prefix,
    analyze,
    collect_mod_roots,
    default_rules_path,
    load_rules,
)
from modforge.plugin import MAX_RECORD_SCAN


def empty_rules(vanilla=("Skyrim.esm", "Update.esm")):
    return {"vanilla": list(vanilla), "by_file": {}, "path": None}


class RulesTests(unittest.TestCase):
    def test_default_rules_path_prefers_cwd_then_repo(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd = root / "cwd"
            (cwd / "rules").mkdir(parents=True)
            local_rules = cwd / "rules" / "series.json"
            local_rules.write_text("{}", encoding="utf-8")

            with mock.patch.object(Path, "cwd", return_value=cwd):
                self.assertEqual(default_rules_path(), local_rules)

            other_cwd = root / "other_cwd"
            other_cwd.mkdir()
            with mock.patch.object(Path, "cwd", return_value=other_cwd):
                self.assertEqual(default_rules_path(), ROOT / "rules" / "series.json")

    def test_load_rules_none_returns_independent_defaults(self):
        rules = load_rules(None)
        self.assertEqual(rules["vanilla"], list(VANILLA_DEFAULT))
        self.assertEqual(rules["by_file"], {})
        self.assertIsNone(rules["path"])

        rules["vanilla"].append("Extra.esm")
        self.assertEqual(load_rules(None)["vanilla"], list(VANILLA_DEFAULT))
        self.assertNotIn("Extra.esm", VANILLA_DEFAULT)

    def test_load_rules_validation_errors(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_json = root / "bad.json"
            bad_json.write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "rules file is not valid JSON"):
                load_rules(bad_json)

            not_obj = root / "list.json"
            not_obj.write_text("[1, 2]", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "rules file must be a JSON object"):
                load_rules(not_obj)

            for bad_plugins in ("notalist", 123):
                path = root / "badplugins.json"
                path.write_text(json.dumps({"plugins": bad_plugins}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "rules plugins must be a list"):
                    load_rules(path)

            with self.assertRaises(OSError):
                load_rules(root / "missing.json")

    def test_load_rules_rows_vanilla_and_falsy_plugins(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            falsy = root / "falsy.json"
            falsy.write_text(json.dumps({"vanilla": "Skyrim.esm", "plugins": {}}), encoding="utf-8")
            rules = load_rules(falsy)
            self.assertEqual(rules["vanilla"], list(VANILLA_DEFAULT))
            self.assertEqual(rules["by_file"], {})
            self.assertEqual(rules["path"], str(falsy))

            for falsy_plugins in (None, [], ""):
                falsy.write_text(json.dumps({"plugins": falsy_plugins}), encoding="utf-8")
                self.assertEqual(load_rules(falsy)["by_file"], {})

            rows = root / "rows.json"
            rows.write_text(
                json.dumps(
                    {
                        "vanilla": [123, "Skyrim.esm"],
                        "plugins": [
                            "not-a-dict",
                            {"prefix": "NOFILE_"},
                            {"file": "", "prefix": "EMPTY_"},
                            {"file": "First.esp", "prefix": "ONE_"},
                            {"file": "FIRST.ESP", "prefix": "TWO_"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            rules = load_rules(rows)
            self.assertEqual(rules["vanilla"], ["123", "Skyrim.esm"])
            self.assertEqual(list(rules["by_file"]), ["first.esp"])
            self.assertEqual(rules["by_file"]["first.esp"]["prefix"], "TWO_")


class ModRootsTests(unittest.TestCase):
    def test_collect_mod_roots_priority_sorting_and_data_root(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "Game" / "Data"
            data.mkdir(parents=True)
            sibling = data.parent / "mods"
            for name in ("Zeta", "alpha", "Beta", "OnlySibling"):
                (sibling / name).mkdir(parents=True)
            (sibling / "plain.txt").write_text("x", encoding="utf-8")

            self.assertEqual(
                collect_mod_roots(data, None),
                [sibling / "alpha", sibling / "Beta", sibling / "OnlySibling", sibling / "Zeta"],
            )

            inner = data / "mods" / "Inner"
            inner.mkdir(parents=True)
            self.assertEqual(collect_mod_roots(data, None), [inner])

            explicit = root / "explicit"
            (explicit / "ModB").mkdir(parents=True)
            (explicit / "moda").mkdir(parents=True)
            (explicit / "file.txt").write_text("x", encoding="utf-8")
            self.assertEqual(collect_mod_roots(data, explicit), [explicit / "moda", explicit / "ModB"])
            self.assertEqual(collect_mod_roots(data, root / "nonexistent"), [])

            (data / "Source" / "Scripts").mkdir(parents=True)
            self.assertEqual(collect_mod_roots(data, None), [inner, data])

            data2 = root / "Game2" / "Data"
            (data2 / "Scripts").mkdir(parents=True)
            self.assertEqual(collect_mod_roots(data2, None), [data2])


class PrefixHelperTests(unittest.TestCase):
    def test_infer_prefix_validity_threshold_and_tiebreak(self):
        self.assertIsNone(_infer_prefix([]))
        invalid = [None, "", "NoUnderscore", "_Leading", "A_one", "ABCDEFGHI_nine", "Bad-Head_x"]
        self.assertIsNone(_infer_prefix(invalid))

        self.assertEqual(_infer_prefix(["AB_1", "invalid", "A_bad"]), "AB_")
        self.assertEqual(_infer_prefix(["AB_1", "AB_2", "CD_3", "EF_4"]), "AB_")
        self.assertIsNone(_infer_prefix(["AB_1", "CD_2", "EF_3"]))
        self.assertEqual(_infer_prefix(["AAA_1", "BBB_2"]), "BBB_")

    def test_edid_prefixes_collects_valid_heads(self):
        edids = ["AB_one", "AB_two", "CD_x", "Bad-Head_y", None, "", "noUnder", "A_x"]
        self.assertEqual(_edid_prefixes(edids), {"AB_", "CD_"})


class AnalyzeEdgeTests(unittest.TestCase):
    def test_missing_plugin_and_case_insensitive_order_dedup(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "Data"
            data.mkdir()
            build_plugin.write_plugin(data / "One.esp")

            report = analyze(data, ["One.esp", "ONE.esp", "Absent.esp", "absent.esp"], empty_rules(), mod_roots=[])

            self.assertEqual(len(report["plugins"]), 2)
            first, second = report["plugins"]
            self.assertEqual(first["index"], 1)
            self.assertEqual(first["file"], "One.esp")
            self.assertIs(first["found"], True)
            self.assertEqual(first["result"], "ok")

            self.assertEqual(second["index"], 2)
            self.assertEqual(second["file"], "Absent.esp")
            self.assertIs(second["found"], False)
            self.assertIsNone(second["path"])
            self.assertEqual(second["result"], "CONFLICT")
            self.assertEqual(second["masters"], [])
            self.assertFalse(second["esl"])
            self.assertFalse(second["esm"])
            self.assertFalse(second["light"])
            self.assertFalse(second["header_only"])
            self.assertIsNone(second["hedr_records"])
            self.assertEqual(second["records"], 0)
            self.assertIsNone(second["prefix"])

            self.assertEqual(len(report["issues"]), 1)
            issue = report["issues"][0]
            self.assertEqual(issue["code"], "missing_plugin")
            self.assertEqual(issue["severity"], "hard")
            self.assertEqual(issue["plugins"], ["Absent.esp"])
            self.assertEqual(issue["details"], {"file": "Absent.esp"})
            self.assertEqual(report["summary"], {"hard": 1, "notes": 0, "missing_masters": 0, "conflicts": 1})

    def test_self_master_vanilla_header_scan_and_light_modes(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "Data"
            data.mkdir()
            build_plugin.write_plugin(
                data / "Skyrim.esm",
                esm=True,
                records=[{"type": "GLOB", "formid": 0x100, "edid": "VanillaGlob"}],
            )
            build_plugin.write_plugin(
                data / "SelfRef.esp",
                masters=["selfref.esp"],
                records=[{"type": "GLOB", "formid": 0x800, "edid": "SLF_One"}],
            )
            build_plugin.write_plugin(
                data / "ExtOnly.esl",
                esl=False,
                records=[{"type": "GLOB", "formid": 0x801, "edid": "EXT_One"}],
            )
            build_plugin.write_plugin(
                data / "FlagEsp.esp",
                esl=True,
                records=[{"type": "GLOB", "formid": 0x802, "edid": "FLG_One"}],
            )

            order = ["Skyrim.esm", "SelfRef.esp", "ExtOnly.esl", "FlagEsp.esp"]
            report = analyze(data, order, empty_rules(), mod_roots=[])

            self.assertEqual(report["issues"], [])
            self.assertEqual(report["summary"], {"hard": 0, "notes": 0, "missing_masters": 0, "conflicts": 0})
            rows = {row["file"]: row for row in report["plugins"]}

            self.assertTrue(rows["Skyrim.esm"]["header_only"])
            self.assertEqual(rows["Skyrim.esm"]["records"], 0)
            self.assertEqual(rows["Skyrim.esm"]["result"], "base")
            self.assertTrue(rows["Skyrim.esm"]["esm"])
            self.assertFalse(rows["Skyrim.esm"]["light"])

            self.assertEqual(rows["SelfRef.esp"]["masters"], ["selfref.esp"])
            self.assertFalse(rows["SelfRef.esp"]["header_only"])
            self.assertEqual(rows["SelfRef.esp"]["result"], "ok")

            self.assertFalse(rows["ExtOnly.esl"]["esl"])
            self.assertTrue(rows["ExtOnly.esl"]["light"])
            self.assertEqual(rows["ExtOnly.esl"]["result"], "ok  ESL")

            self.assertTrue(rows["FlagEsp.esp"]["esl"])
            self.assertTrue(rows["FlagEsp.esp"]["light"])
            self.assertEqual(rows["FlagEsp.esp"]["result"], "ok  ESL")

    def test_scan_skipped_large_plugin_emits_note(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "Data"
            data.mkdir()
            build_plugin.write_plugin(data / "Skyrim.esm", esm=True)

            header = build_plugin.subrecord("HEDR", struct.pack("<fiI", 1.7, 1, 0x800))
            header += build_plugin.subrecord("MAST", b"Skyrim.esm\x00")
            big = data / "Big.esp"
            with open(big, "wb") as handle:
                handle.write(build_plugin.record("TES4", 0, 0, header))
                handle.truncate(MAX_RECORD_SCAN + 1)

            report = analyze(data, ["Skyrim.esm", "Big.esp"], empty_rules(), mod_roots=[])
            self.assertEqual(len(report["issues"]), 1)
            issue = report["issues"][0]
            self.assertEqual(issue["code"], "scan_skipped")
            self.assertEqual(issue["severity"], "note")
            self.assertEqual(issue["plugins"], ["Big.esp"])
            self.assertEqual(issue["details"], {})
            self.assertEqual(issue["message"], f"record scan skipped (file larger than {MAX_RECORD_SCAN} bytes)")

            row = report["plugins"][1]
            self.assertEqual(row["file"], "Big.esp")
            self.assertTrue(row["header_only"])
            self.assertEqual(row["records"], 0)
            self.assertEqual(row["result"], "note")
            self.assertEqual(row["masters"], ["Skyrim.esm"])
            self.assertEqual(report["summary"], {"hard": 0, "notes": 1, "missing_masters": 0, "conflicts": 0})

    def test_esl_range_boundaries_overrides_and_message_truncation(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "Data"
            data.mkdir()
            build_plugin.write_plugin(data / "Skyrim.esm", esm=True)

            build_plugin.write_plugin(
                data / "Border.esl",
                esl=True,
                masters=["Skyrim.esm"],
                records=[
                    {"type": "GLOB", "formid": build_plugin.override_formid(0, 0x5000)},
                    {"type": "GLOB", "formid": build_plugin.new_formid(1, 0xFFF)},
                ],
            )
            border_report = analyze(data, ["Skyrim.esm", "Border.esl"], empty_rules(), mod_roots=[])
            self.assertEqual(border_report["issues"], [])
            self.assertEqual(border_report["plugins"][1]["result"], "ok  ESL")

            bad_locals = [0x1009, 0x1001, 0x1002, 0x1003, 0x1004, 0x1005, 0x1006, 0x1007, 0x1008, 0x1000]
            records = [
                {"type": "GLOB", "formid": build_plugin.override_formid(0, 0x7000)},
                {"type": "GLOB", "formid": build_plugin.new_formid(1, 0xFFF)},
            ] + [{"type": "GLOB", "formid": build_plugin.new_formid(1, local)} for local in bad_locals]
            build_plugin.write_plugin(data / "Wide.esl", esl=True, masters=["Skyrim.esm"], records=records)

            expected_indexes = [f"{local:03X}" for local in bad_locals]
            report = analyze(data, ["Skyrim.esm", "Wide.esl"], empty_rules(), mod_roots=[])
            esl_issues = [issue for issue in report["issues"] if issue["code"] == "esl_range"]
            self.assertEqual(len(esl_issues), 1)
            issue = esl_issues[0]
            self.assertEqual(issue["severity"], "hard")
            self.assertEqual(issue["plugins"], ["Wide.esl"])
            self.assertEqual(issue["details"], {"object_indexes": expected_indexes})
            self.assertEqual(
                issue["message"],
                f"ESL object index exceeds 0xFFF ({', '.join(expected_indexes[:8])} (+2 more))",
            )
            self.assertEqual(report["plugins"][1]["result"], "CONFLICT")

            exact_eight = [0x1000 + i for i in range(8)]
            build_plugin.write_plugin(
                data / "Eight.esl",
                esl=True,
                masters=["Skyrim.esm"],
                records=[{"type": "GLOB", "formid": build_plugin.new_formid(1, local)} for local in exact_eight],
            )
            report8 = analyze(data, ["Skyrim.esm", "Eight.esl"], empty_rules(), mod_roots=[])
            issue8 = next(issue for issue in report8["issues"] if issue["code"] == "esl_range")
            self.assertEqual(issue8["details"]["object_indexes"], [f"{local:03X}" for local in exact_eight])
            self.assertNotIn("more", issue8["message"])
            self.assertEqual(
                issue8["message"],
                f"ESL object index exceeds 0xFFF ({', '.join(f'{local:03X}' for local in exact_eight)})",
            )

    def test_masters_differ_rule_notes(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "Data"
            data.mkdir()
            build_plugin.write_plugin(data / "Skyrim.esm", esm=True)
            build_plugin.write_plugin(data / "Update.esm", esm=True)
            build_plugin.write_plugin(data / "Plugin.esp", masters=["Skyrim.esm", "Update.esm"])
            build_plugin.write_plugin(data / "NoMasters.esp")

            order = ["Skyrim.esm", "Update.esm", "Plugin.esp", "NoMasters.esp"]

            same_case_diff = empty_rules()
            same_case_diff["by_file"]["plugin.esp"] = {"file": "Plugin.esp", "masters": ["skyrim.esm", "UPDATE.ESM"]}
            report = analyze(data, order, same_case_diff, mod_roots=[])
            self.assertEqual(report["issues"], [])

            differ = empty_rules()
            differ["by_file"]["plugin.esp"] = {"file": "Plugin.esp", "masters": ["Skyrim.esm"]}
            report = analyze(data, order, differ, mod_roots=[])
            self.assertEqual(len(report["issues"]), 1)
            issue = report["issues"][0]
            self.assertEqual(issue["code"], "masters_differ")
            self.assertEqual(issue["severity"], "note")
            self.assertEqual(issue["plugins"], ["Plugin.esp"])
            self.assertEqual(
                issue["details"],
                {"actual": ["Skyrim.esm", "Update.esm"], "expected": ["Skyrim.esm"]},
            )
            rows = {row["file"]: row["result"] for row in report["plugins"]}
            self.assertEqual(rows["Plugin.esp"], "note")
            self.assertEqual(report["summary"], {"hard": 0, "notes": 1, "missing_masters": 0, "conflicts": 0})

            none_expected = empty_rules()
            none_expected["by_file"]["plugin.esp"] = {"file": "Plugin.esp", "masters": None}
            none_expected["by_file"]["nomasters.esp"] = {"file": "NoMasters.esp", "masters": None}
            report = analyze(data, order, none_expected, mod_roots=[])
            self.assertEqual(len(report["issues"]), 1)
            self.assertEqual(report["issues"][0]["details"], {"actual": ["Skyrim.esm", "Update.esm"], "expected": []})

    def test_vanilla_edit_origins_display_and_count(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "Data"
            data.mkdir()
            build_plugin.write_plugin(data / "Skyrim.esm", esm=True)
            build_plugin.write_plugin(data / "Update.esm", esm=True)
            build_plugin.write_plugin(data / "NonVanilla.esm", esm=True)

            masters = ["skyrim.esm", "NonVanilla.esm", "Update.esm"]
            build_plugin.write_plugin(
                data / "Touch.esp",
                masters=masters,
                records=[
                    {"type": "GLOB", "formid": build_plugin.override_formid(0, 0x100)},
                    {"type": "GLOB", "formid": build_plugin.override_formid(0, 0x101)},
                    {"type": "GLOB", "formid": build_plugin.override_formid(1, 0x200)},
                    {"type": "GLOB", "formid": build_plugin.override_formid(2, 0x300)},
                    {"type": "GLOB", "formid": build_plugin.new_formid(3, 0x400)},
                ],
            )
            build_plugin.write_plugin(
                data / "Allowed.esp",
                masters=["Skyrim.esm"],
                records=[{"type": "GLOB", "formid": build_plugin.override_formid(0, 0x555)}],
            )
            build_plugin.write_plugin(
                data / "DefaultRule.esp",
                masters=["Skyrim.esm"],
                records=[{"type": "GLOB", "formid": build_plugin.override_formid(0, 0x556)}],
            )

            rules = empty_rules()
            rules["by_file"] = {
                "touch.esp": {"file": "Touch.esp", "edits_vanilla": False},
                "allowed.esp": {"file": "Allowed.esp", "edits_vanilla": True},
                "defaultrule.esp": {"file": "DefaultRule.esp"},
            }
            order = ["Skyrim.esm", "NonVanilla.esm", "Update.esm", "Touch.esp", "Allowed.esp", "DefaultRule.esp"]
            report = analyze(data, order, rules, mod_roots=[])

            self.assertEqual(len(report["issues"]), 1)
            issue = report["issues"][0]
            self.assertEqual(issue["code"], "vanilla_edit")
            self.assertEqual(issue["severity"], "hard")
            self.assertEqual(issue["plugins"], ["Touch.esp"])
            self.assertEqual(issue["message"], "edits vanilla records (Skyrim.esm, Update.esm)")
            self.assertEqual(issue["details"], {"vanilla": ["Skyrim.esm", "Update.esm"], "count": 3})

            results = {row["file"]: row["result"] for row in report["plugins"]}
            self.assertEqual(results["Touch.esp"], "CONFLICT")
            self.assertEqual(results["Allowed.esp"], "ok")
            self.assertEqual(results["DefaultRule.esp"], "ok")
            self.assertEqual(report["summary"], {"hard": 1, "notes": 0, "missing_masters": 0, "conflicts": 1})

    def test_formid_override_canonicalization_dedup_and_zero_skips(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "Data"
            data.mkdir()
            build_plugin.write_plugin(data / "Skyrim.esm", esm=True)
            build_plugin.write_plugin(
                data / "Base.esp",
                records=[{"type": "GLOB", "formid": build_plugin.new_formid(0, 0x801)}],
            )
            build_plugin.write_plugin(
                data / "Patch.esp",
                masters=["Skyrim.esm", "Base.esp"],
                records=[
                    {"type": "GLOB", "formid": build_plugin.override_formid(1, 0x801)},
                    {"type": "GLOB", "formid": build_plugin.override_formid(1, 0x801)},
                ],
            )
            for name in ("ZeroA.esp", "ZeroB.esp"):
                build_plugin.write_plugin(
                    data / name,
                    masters=["Skyrim.esm"],
                    records=[
                        {"type": "GLOB", "formid": 0},
                        {"type": "GLOB", "formid": build_plugin.override_formid(5, 0x9999)},
                    ],
                )

            order = ["Skyrim.esm", "Base.esp", "Patch.esp", "ZeroA.esp", "ZeroB.esp"]
            report = analyze(data, order, empty_rules(), mod_roots=[])

            self.assertEqual(len(report["issues"]), 1)
            issue = report["issues"][0]
            self.assertEqual(issue["code"], "formid_override")
            self.assertEqual(issue["severity"], "note")
            self.assertEqual(issue["message"], "override of Base.esp:00000801")
            self.assertEqual(issue["plugins"], ["Base.esp", "Patch.esp"])
            self.assertEqual(
                issue["details"],
                {"origin": "Base.esp", "local_id": "00000801", "plugins": ["Base.esp", "Patch.esp"]},
            )

            results = {row["file"]: row["result"] for row in report["plugins"]}
            self.assertEqual(results["Base.esp"], "note")
            self.assertEqual(results["Patch.esp"], "note")
            self.assertEqual(results["Skyrim.esm"], "base")
            self.assertEqual(results["ZeroA.esp"], "ok")
            self.assertEqual(results["ZeroB.esp"], "ok")
            self.assertEqual(report["summary"], {"hard": 0, "notes": 1, "missing_masters": 0, "conflicts": 0})

    def test_borrowed_prefix_flags_borrower_only(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "Data"
            data.mkdir()
            build_plugin.write_plugin(
                data / "Owner.esp",
                records=[
                    {"type": "GLOB", "formid": 0x800, "edid": "BBB_one"},
                    {"type": "GLOB", "formid": 0x801, "edid": "BBB_two"},
                ],
            )
            build_plugin.write_plugin(
                data / "Borrower.esp",
                records=[
                    {"type": "GLOB", "formid": 0x800, "edid": "AAA_one"},
                    {"type": "GLOB", "formid": 0x801, "edid": "AAA_two"},
                    {"type": "GLOB", "formid": 0x802, "edid": "AAA_three"},
                    {"type": "GLOB", "formid": 0x803, "edid": "BBB_stolen"},
                ],
            )

            report = analyze(data, ["Owner.esp", "Borrower.esp"], empty_rules(), mod_roots=[])
            self.assertEqual(
                report["issues"],
                [
                    {
                        "severity": "hard",
                        "code": "duplicate_prefix",
                        "message": "duplicate prefix BBB_",
                        "plugins": ["Borrower.esp"],
                        "details": {"prefix": "BBB_", "plugins": ["Owner.esp", "Borrower.esp"]},
                    }
                ],
            )
            rows = {row["file"]: row for row in report["plugins"]}
            self.assertEqual(rows["Owner.esp"]["prefix"], "BBB_")
            self.assertEqual(rows["Owner.esp"]["result"], "ok")
            self.assertEqual(rows["Borrower.esp"]["prefix"], "AAA_")
            self.assertEqual(rows["Borrower.esp"]["result"], "CONFLICT")
            self.assertEqual(report["summary"], {"hard": 1, "notes": 0, "missing_masters": 0, "conflicts": 1})

    def test_script_collision_dedup_extensions_and_plugin_isolation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "Data"
            data.mkdir()
            build_plugin.write_plugin(
                data / "Clean.esp",
                records=[{"type": "GLOB", "formid": 0x800, "edid": "CLN_One"}],
            )

            mod_a = root / "AlphaMod"
            (mod_a / "Scripts" / "sub").mkdir(parents=True)
            (mod_a / "Source" / "Scripts").mkdir(parents=True)
            first_script = mod_a / "Scripts" / "sub" / "SHARED.PEX"
            first_script.write_bytes(b"pex")
            (mod_a / "Source" / "Scripts" / "shared.psc").write_text("scriptname shared", encoding="utf-8")

            (data / "Scripts").mkdir()
            data_script = data / "Scripts" / "Shared.pex"
            data_script.write_bytes(b"pex")
            (data / "Scripts" / "ignoredstem.psc").write_text("scriptname ignoredstem", encoding="utf-8")

            mod_b = root / "BetaMod"
            (mod_b / "Source" / "Scripts").mkdir(parents=True)
            (mod_b / "Source" / "Scripts" / "ignoredstem.pex").write_bytes(b"pex")
            mod_c = root / "GammaMod"
            (mod_c / "Scripts").mkdir(parents=True)
            (mod_c / "Scripts" / "ignoredstem.pex").write_bytes(b"pex")

            report = analyze(
                data,
                ["Clean.esp"],
                empty_rules(),
                mod_roots=[mod_a, data, mod_b, mod_c],
            )

            self.assertEqual(len(report["issues"]), 1)
            issue = report["issues"][0]
            self.assertEqual(issue["code"], "script_collision")
            self.assertEqual(issue["severity"], "hard")
            self.assertEqual(issue["plugins"], [])
            self.assertEqual(
                issue["details"],
                {
                    "script": "shared",
                    "mods": [mod_a.name, "Data"],
                    "files": [str(first_script), str(data_script)],
                },
            )
            self.assertEqual(issue["message"], f"script name collision: shared ({mod_a.name}, Data)")
            self.assertEqual(report["plugins"][0]["result"], "ok")
            self.assertEqual(report["summary"], {"hard": 1, "notes": 0, "missing_masters": 0, "conflicts": 1})


if __name__ == "__main__":
    unittest.main()
