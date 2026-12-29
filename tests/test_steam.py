import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import build_plugin
from modforge.cli import main
from modforge.steam import (
    discover,
    find_lists_in_prefix,
    libraries_from,
    parse_vdf,
    paths_from_vdf,
)


class SteamTests(unittest.TestCase):
    def test_parse_vdf_nested(self):
        data = parse_vdf(
            '"libraryfolders"\n{\n"0"\n{\n"path"\t"/opt/steam lib"\n"apps"\n{\n"489830"\t"1"\n}\n}\n}\n'
        )
        root = data["libraryfolders"]
        self.assertEqual(root["0"]["path"], "/opt/steam lib")
        self.assertIn("489830", root["0"]["apps"])

    def test_unbraced_libraryfolders_keeps_all_libraries(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam = root / "steam"
            apps = steam / "steamapps"
            apps.mkdir(parents=True)
            lib1 = root / "lib one"
            lib2 = root / "lib two"
            lib1.mkdir()
            lib2.mkdir()
            vdf = apps / "libraryfolders.vdf"

            for content in (
                f'"1"\t"{lib1}"\n"2"\t"{lib2}"\n',
                f'"TimeNextStatsReport"\t"0"\n"1"\t"{lib1}"\n"2"\t"{lib2}"\n',
            ):
                with self.subTest(content=content):
                    vdf.write_text(content, encoding="utf-8")
                    libs = libraries_from(vdf)
                    self.assertIn(lib1, libs)
                    self.assertIn(lib2, libs)
                    self.assertIn(steam, libs)
                    direct = paths_from_vdf(str(vdf))
                    self.assertIn(lib1, direct)
                    self.assertIn(lib2, direct)

    def test_find_lists_in_prefix_tolerates_unreadable_dirs(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "compatdata" / "489830"
            users = prefix / "pfx" / "drive_c" / "users"
            local = users / "steamuser" / "AppData" / "Local"
            skyrim_local = local / "Skyrim Special Edition"
            skyrim_local.mkdir(parents=True)
            (skyrim_local / "plugins.txt").write_text("*One.esp\n", encoding="utf-8")

            original_iterdir = Path.iterdir

            for blocked, expected_plugins in ((users, None), (local, skyrim_local / "plugins.txt")):
                def guarded_iterdir(self, _blocked=blocked):
                    if self == _blocked:
                        raise PermissionError("denied")
                    return original_iterdir(self)

                with self.subTest(blocked=blocked.name), mock.patch.object(Path, "iterdir", guarded_iterdir):
                    plugins, _loadorder = find_lists_in_prefix(prefix, 489830)
                    self.assertEqual(plugins, expected_plugins)

    def test_old_libraryfolders_and_default_appid(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam = root / "steam"
            apps = steam / "steamapps"
            data = apps / "common" / "Skyrim Special Edition" / "Data"
            data.mkdir(parents=True)
            (apps / "compatdata" / "489830" / "pfx").mkdir(parents=True)
            other = root / "other"
            (other / "steamapps").mkdir(parents=True)
            vdf = apps / "libraryfolders.vdf"
            vdf.write_text(
                "\n".join(
                    [
                        '"LibraryFolders"',
                        "{",
                        '"TimeNextStatsReport"\t\t"0"',
                        f'"1"\t\t"{other}"',
                        "}",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            found = discover(489830, steam=steam)
            self.assertEqual(found.data, data)
            self.assertEqual(found.prefix, apps / "compatdata" / "489830")
            self.assertEqual(found.game, data.parent)

    def test_configurable_appid_skips_other_compatdata(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty = root / "empty"
            (empty / "steamapps" / "common").mkdir(parents=True)
            steam = root / "steam"
            apps = steam / "steamapps"
            game = apps / "common" / "ExampleGame" / "Data"
            game.mkdir(parents=True)
            (apps / "compatdata" / "489830").mkdir(parents=True)
            (apps / "compatdata" / "123456").mkdir(parents=True)
            (apps / "appmanifest_123456.acf").write_text(
                '"AppState"\n{\n"appid"\t\t"123456"\n"installdir"\t\t"ExampleGame"\n}\n',
                encoding="utf-8",
            )
            (apps / "libraryfolders.vdf").write_text(
                "\n".join(
                    [
                        '"libraryfolders"',
                        "{",
                        '"0"',
                        "{",
                        f'"path"\t\t"{empty}"',
                        '"apps"',
                        "{",
                        "}",
                        "}",
                        '"1"',
                        "{",
                        f'"path"\t\t"{steam}"',
                        '"apps"',
                        "{",
                        '"123456"\t\t"10"',
                        "}",
                        "}",
                        "}",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            found = discover(123456, steam=steam)
            self.assertEqual(found.data, game)
            self.assertEqual(found.prefix, apps / "compatdata" / "123456")

    def test_cli_reads_prefix_plugins_txt(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam = root / "steam"
            data = steam / "steamapps" / "common" / "Skyrim Special Edition" / "Data"
            data.mkdir(parents=True)
            build_plugin.write_plugin(
                data / "Hello.esp",
                records=[{"type": "GLOB", "formid": 0x00000801, "edid": "HEL_One"}],
            )
            lists = (
                steam
                / "steamapps"
                / "compatdata"
                / "489830"
                / "pfx"
                / "drive_c"
                / "users"
                / "steamuser"
                / "AppData"
                / "Local"
                / "Skyrim Special Edition"
            )
            lists.mkdir(parents=True)
            (lists / "plugins.txt").write_text("# enabled\n*Hello.esp\n", encoding="utf-8")
            (steam / "steamapps" / "libraryfolders.vdf").write_text(
                f'"libraryfolders"\n{{\n"0"\n{{\n"path"\t\t"{steam}"\n}}\n}}\n',
                encoding="utf-8",
            )
            code, out, err = _run(
                ["--steam", str(steam), "--json", "--rules", str(ROOT / "rules" / "series.json")]
            )
            self.assertEqual(code, 0, err + out)
            report = json.loads(out)
            self.assertEqual(report["appid"], 489830)
            self.assertEqual(report["plugins"][0]["file"], "Hello.esp")
            self.assertTrue(str(report["prefix"]).endswith("489830"))


def _run(argv):
    from io import StringIO
    from contextlib import redirect_stderr, redirect_stdout

    out = StringIO()
    err = StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


if __name__ == "__main__":
    unittest.main()
