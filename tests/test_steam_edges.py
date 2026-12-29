import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modforge.steam import (
    discover,
    find_game,
    find_lists_in_prefix,
    find_prefix,
    libraries_from,
    normalize_prefix,
    parse_vdf,
    paths_from_vdf,
    read_installdir,
    steamapps_dir,
)


class ParseVdfEdgeTests(unittest.TestCase):
    def test_comments_quoted_slashes_and_escapes(self):
        text = (
            "// header comment\n"
            '"root"\n{\n'
            "\t// inner comment\n"
            '\t"url" "http://example//path" // trailing comment\n'
            '\t"path" "C:\\\\Steam\\\\Library" "quote" "a\\"b"\n'
            "}\n// eof comment without newline"
        )

        self.assertEqual(
            parse_vdf(text),
            {
                "root": {
                    "url": "http://example//path",
                    "path": "C:\\Steam\\Library",
                    "quote": 'a"b',
                }
            },
        )

    def test_unquoted_braced_and_duplicate_keys(self):
        self.assertEqual(
            parse_vdf("root { key value sub { inner 42 } key override }"),
            {"root": {"key": "override", "sub": {"inner": "42"}}},
        )
        self.assertEqual(parse_vdf('{ "a" "1" }'), {"a": "1"})
        self.assertEqual(parse_vdf('"a" "1" "a" "2"'), {"a": "2"})

    def test_error_paths_raise_value_error(self):
        cases = [
            ("", "unexpected end of vdf"),
            ("  \n\t ", "unexpected end of vdf"),
            ("// comment only", "unexpected end of vdf"),
            (r'"a" "unclosed', "unterminated string in vdf"),
            ('"a" "endslash\\', "unterminated string in vdf"),
            ('"root" { "b" "c"', "unterminated object in vdf"),
            ("}", "unexpected closing brace"),
            ('"a" "b" }', "unexpected closing brace"),
            ('"root" { "key" }', "unexpected character"),
        ]
        for text, fragment in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as ctx:
                    parse_vdf(text)
                self.assertIn(fragment, str(ctx.exception))


class VdfLibrariesTests(unittest.TestCase):
    def test_paths_from_vdf_filters_entries_and_appends_steamapps_parent(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps = root / "steam" / "steamapps"
            apps.mkdir(parents=True)
            vdf = apps / "libraryfolders.vdf"
            vdf.write_text(
                "\n".join(
                    [
                        '"libraryfolders"',
                        "{",
                        '"0" { "path" "/lib0" }',
                        '"1" { "path" "" }',
                        '"2" { "path" { "nested" "x" } }',
                        '"TimeNextStatsReport" "999"',
                        '"3" "/legacy/three"',
                        "}",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                paths_from_vdf(vdf),
                [Path("/lib0"), Path("/legacy/three"), root / "steam"],
            )

    def test_paths_from_vdf_multi_key_root_and_non_steamapps_parent(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "custom"
            folder.mkdir()
            vdf = folder / "libraryfolders.vdf"

            vdf.write_text('{ "0" { "path" "/a" } "1" { "path" "/b" } }', encoding="utf-8")
            self.assertEqual(paths_from_vdf(vdf), [Path("/a"), Path("/b")])

            vdf.write_text('"0" { "path" "/x" } "TimeNextStatsReport" "0"\n', encoding="utf-8")
            self.assertEqual(paths_from_vdf(vdf), [Path("/x")])

            wrapped = folder / "wrapped.vdf"
            wrapped.write_text('"libraryfolders" { "0" { "path" "/single" } }', encoding="utf-8")
            self.assertEqual(paths_from_vdf(wrapped), [Path("/single")])

            bom_vdf = folder / "bom.vdf"
            bom_vdf.write_bytes(b'\xef\xbb\xbf"0" "/bomlib"')
            self.assertEqual(paths_from_vdf(bom_vdf), [Path("/bomlib")])

    def test_libraries_from_file_inputs_and_dedup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib_a = root / "libA"
            lib_b = root / "libB"

            elsewhere = root / "elsewhere"
            elsewhere.mkdir()
            standalone = elsewhere / "libraryfolders.vdf"
            standalone.write_text(f'"0" "{lib_a}"\n"{lib_a}" "{lib_a}"\n', encoding="utf-8")
            self.assertEqual(libraries_from(standalone), [lib_a])

            other_file = root / "other.vdf"
            other_file.write_text(f'"0" "{lib_a}"\n', encoding="utf-8")
            self.assertEqual(libraries_from(other_file), [])

            steam = root / "steam"
            apps = steam / "steamapps"
            apps.mkdir(parents=True)
            vdf = apps / "libraryfolders.vdf"
            vdf.write_text(f'"0" "{lib_b}"\n"1" "{steam}"\n', encoding="utf-8")

            self.assertEqual(libraries_from(apps), [steam, lib_b])
            self.assertEqual(libraries_from(steam), [steam, lib_b])

    def test_libraries_from_bad_vdf_does_not_discard_other_sources(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam = root / "steam"
            apps = steam / "steamapps"
            apps.mkdir(parents=True)
            extra = root / "extra"

            (apps / "libraryfolders.vdf").write_text('"broken" { "x"', encoding="utf-8")
            self.assertEqual(libraries_from(steam), [steam])

            good = steam / "libraryfolders.vdf"
            good.write_text(f'"0" "{extra}"\n', encoding="utf-8")
            self.assertEqual(libraries_from(steam), [steam, extra])

    def test_steamapps_dir_rules(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "steam"
            (lib / "steamapps").mkdir(parents=True)
            self.assertEqual(steamapps_dir(lib), lib / "steamapps")

            bare_apps = root / "bare" / "steamapps"
            self.assertEqual(steamapps_dir(bare_apps), bare_apps)

            plain = root / "plain"
            plain.mkdir()
            self.assertEqual(steamapps_dir(plain), plain / "steamapps")


class InstallAndGameTests(unittest.TestCase):
    def test_read_installdir_variants(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "appmanifest_1.acf"
            self.assertIsNone(read_installdir(manifest))

            cases = [
                ('"AppState" {', None),
                ('"installdir" "FlatGame"', "FlatGame"),
                ('"AppState" { "installdir" "WrappedGame" }', "WrappedGame"),
                ('"AppState" { "installdir" "" }', None),
                ('"AppState" "bad" "installdir" "TopGame"', None),
                ('"AppState" { "other" "x" }', None),
            ]
            for content, expected in cases:
                with self.subTest(content=content):
                    manifest.write_text(content, encoding="utf-8")
                    self.assertEqual(read_installdir(manifest), expected)

    def test_find_game_fallbacks_and_complete_preference(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib1 = root / "lib1"
            apps1 = lib1 / "steamapps"

            known_data = apps1 / "common" / "Skyrim Special Edition" / "Data"
            known_data.mkdir(parents=True)
            self.assertEqual(find_game([lib1], 489830), (lib1, known_data.parent, known_data))

            self.assertEqual(find_game([lib1], 987654), (None, None, None))

            manifest1 = apps1 / "appmanifest_123.acf"
            manifest1.write_text('"AppState" { "installdir" "GameA" }', encoding="utf-8")
            expected_game1 = apps1 / "common" / "GameA"
            self.assertEqual(find_game([lib1], 123), (lib1, expected_game1, None))
            self.assertIsNone(find_game([lib1], 123)[2])

            manifest1.unlink()
            self.assertEqual(find_game([lib1], 123), (None, None, None))

            manifest1.write_text('"AppState" { "installdir" "GameA" }', encoding="utf-8")
            lib2 = root / "lib2"
            data2 = lib2 / "steamapps" / "common" / "GameA" / "Data"
            data2.mkdir(parents=True)
            (lib2 / "steamapps" / "appmanifest_123.acf").write_text(
                '"AppState" { "installdir" "GameA" }',
                encoding="utf-8",
            )
            self.assertEqual(find_game([lib1, lib2], 123), (lib2, data2.parent, data2))

    def test_find_prefix_order_and_steamapps_input(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib1 = root / "lib1"
            lib2 = root / "lib2"
            pref1 = lib1 / "steamapps" / "compatdata" / "489830"
            pref2 = lib2 / "steamapps" / "compatdata" / "489830"
            pref1.mkdir(parents=True)
            pref2.mkdir(parents=True)

            explicit = root / "explicit_lib"
            explicit_pref = explicit / "steamapps" / "compatdata" / "489830"
            explicit_pref.mkdir(parents=True)

            self.assertEqual(find_prefix([lib1, lib2], 489830, preferred=explicit), explicit_pref)
            self.assertEqual(find_prefix([lib1, lib2], 489830, preferred=root / "nope"), pref1)
            self.assertEqual(find_prefix([None, lib2 / "steamapps"], 489830), pref2)
            self.assertIsNone(find_prefix([None, lib1], 111222))
            self.assertIsNone(find_prefix([], 489830))

    def test_normalize_prefix(self):
        self.assertEqual(normalize_prefix(Path("compat") / "pfx"), Path("compat"))
        self.assertEqual(normalize_prefix(Path("compat") / "PFX"), Path("compat"))
        self.assertEqual(normalize_prefix("compat/489830"), Path("compat/489830"))


class PrefixListsTests(unittest.TestCase):
    def _write_list(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_none_missing_users_and_public_user(self):
        self.assertEqual(find_lists_in_prefix(None, 489830), (None, None))

        with TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "compat"
            prefix.mkdir()
            self.assertEqual(find_lists_in_prefix(prefix, 489830), (None, None))

            wine_users = prefix / "drive_c" / "users"
            public_local = wine_users / "Public" / "AppData" / "Local" / "Skyrim Special Edition"
            self._write_list(public_local / "plugins.txt", "*Public.esp\n")
            wine_users.mkdir(parents=True, exist_ok=True)
            (wine_users / "not-a-user-dir").write_text("x", encoding="utf-8")
            self.assertEqual(find_lists_in_prefix(prefix, 489830), (None, None))

    def test_prefix_normalization_and_direct_wine_dir(self):
        with TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "compatdata" / "489830"
            plugins = self._write_list(
                prefix
                / "pfx"
                / "drive_c"
                / "users"
                / "steamuser"
                / "AppData"
                / "Local"
                / "Skyrim Special Edition"
                / "plugins.txt",
                "*One.esp\n",
            )
            self.assertEqual(find_lists_in_prefix(prefix, 489830), (plugins, None))
            self.assertEqual(find_lists_in_prefix(prefix / "pfx", 489830), (plugins, None))

        with TemporaryDirectory() as tmp:
            wine_root = Path(tmp) / "direct_wine"
            plugins = self._write_list(
                wine_root
                / "drive_c"
                / "users"
                / "steamuser"
                / "AppData"
                / "Local"
                / "Skyrim Special Edition"
                / "plugins.txt",
                "*Direct.esp\n",
            )
            self.assertEqual(find_lists_in_prefix(wine_root, 489830), (plugins, None))

    def test_preferred_vs_fallback_and_split_sources(self):
        with TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "compat"
            local = prefix / "pfx" / "drive_c" / "users" / "steamuser" / "AppData" / "Local"
            docs_known = (
                prefix
                / "pfx"
                / "drive_c"
                / "users"
                / "steamuser"
                / "Documents"
                / "My Games"
                / "Skyrim Special Edition"
            )
            local_known = local / "Skyrim Special Edition"

            aaa_plugins = self._write_list(local / "AAAOther" / "plugins.txt", "*Fallback.esp\n")
            docs_plugins = self._write_list(docs_known / "plugins.txt", "*Docs.esp\n")

            self.assertEqual(find_lists_in_prefix(prefix, 489830), (docs_plugins, None))

            local_plugins = self._write_list(local_known / "plugins.txt", "*Local.esp\n")
            self.assertEqual(find_lists_in_prefix(prefix, 489830), (local_plugins, None))

            bbb_loadorder = self._write_list(local / "BBBLoadOnly" / "loadorder.txt", "Load.esp\n")
            self.assertEqual(find_lists_in_prefix(prefix, 489830), (local_plugins, bbb_loadorder))

            self.assertEqual(
                find_lists_in_prefix(prefix, 123456),
                (aaa_plugins, bbb_loadorder),
            )


class DiscoverEdgeTests(unittest.TestCase):
    def test_discover_default_roots_mocked_and_gamepaths_lists(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam = root / "steam"
            data = steam / "steamapps" / "common" / "Skyrim Special Edition" / "Data"
            data.mkdir(parents=True)
            compat = steam / "steamapps" / "compatdata" / "489830"
            lists_dir = compat / "pfx" / "drive_c" / "users" / "steamuser" / "AppData" / "Local" / "Skyrim Special Edition"
            lists_dir.mkdir(parents=True)
            plugins_txt = lists_dir / "plugins.txt"
            loadorder_txt = lists_dir / "loadorder.txt"
            plugins_txt.write_text("*Skyrim.esm\n", encoding="utf-8")
            loadorder_txt.write_text("Skyrim.esm\n", encoding="utf-8")

            missing_root = root / "missing_default"
            with mock.patch(
                "modforge.steam.default_steam_roots",
                return_value=[missing_root, steam, steam],
            ):
                found = discover(489830)

            self.assertEqual(found.appid, 489830)
            self.assertEqual(found.library, steam)
            self.assertEqual(found.game, data.parent)
            self.assertEqual(found.data, data)
            self.assertEqual(found.prefix, compat)
            self.assertEqual(found.plugins_txt, plugins_txt)
            self.assertEqual(found.loadorder_txt, loadorder_txt)

    def test_discover_explicit_prefix_and_missing_game(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam = root / "steam"
            (steam / "steamapps" / "common").mkdir(parents=True)

            custom_prefix = root / "custom_compat"
            custom_plugins = (
                custom_prefix
                / "pfx"
                / "drive_c"
                / "users"
                / "steamuser"
                / "AppData"
                / "Local"
                / "Skyrim Special Edition"
                / "plugins.txt"
            )
            custom_plugins.parent.mkdir(parents=True)
            custom_plugins.write_text("*Custom.esp\n", encoding="utf-8")

            found = discover(489830, steam=steam, prefix=custom_prefix / "pfx")
            self.assertIsNone(found.library)
            self.assertIsNone(found.game)
            self.assertIsNone(found.data)
            self.assertEqual(found.prefix, custom_prefix)
            self.assertEqual(found.plugins_txt, custom_plugins)
            self.assertIsNone(found.loadorder_txt)


if __name__ == "__main__":
    unittest.main()
