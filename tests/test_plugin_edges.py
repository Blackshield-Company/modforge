import struct
import sys
import unittest
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import build_plugin
from modforge.plugin import (
    COMPRESSED_FLAG,
    MAX_DECOMPRESSED,
    MAX_HEADER,
    extract_edid,
    find_plugin_file,
    iter_subrecords,
    parse_plugin,
)


class SubrecordTests(unittest.TestCase):
    def test_stops_cleanly_on_truncated_tails(self):
        first = build_plugin.subrecord("EDID", b"One\x00")
        second = build_plugin.subrecord("DATA", b"\x01\x02\x03")

        self.assertEqual(list(iter_subrecords(first + second)), [(b"EDID", b"One\x00"), (b"DATA", b"\x01\x02\x03")])
        self.assertEqual(list(iter_subrecords(first + b"DAT")), [(b"EDID", b"One\x00")])
        self.assertEqual(list(iter_subrecords(first + b"DATA\x03")), [(b"EDID", b"One\x00")])

        partial_payload = b"DATA" + struct.pack("<H", 4) + b"ab"
        self.assertEqual(list(iter_subrecords(first + partial_payload)), [(b"EDID", b"One\x00")])
        self.assertEqual(list(iter_subrecords(b"X" * 5)), [])

    def test_zero_length_subrecords_are_yielded(self):
        empty_data = build_plugin.subrecord("DATA", b"")
        self.assertEqual(list(iter_subrecords(empty_data)), [(b"DATA", b"")])

        xxxx_zero = b"XXXX" + struct.pack("<H", 4) + struct.pack("<I", 0) + b"DATA"
        self.assertEqual(list(iter_subrecords(xxxx_zero)), [(b"DATA", b"")])
        self.assertEqual(list(iter_subrecords(xxxx_zero + empty_data)), [(b"DATA", b""), (b"DATA", b"")])

    def test_xxxx_truncation_stops_without_partial_yield(self):
        prefix = build_plugin.subrecord("EDID", b"Before\x00")
        base = b"XXXX" + struct.pack("<H", 4)

        self.assertEqual(list(iter_subrecords(base + b"\x04\x00")), [])
        self.assertEqual(list(iter_subrecords(prefix + base + struct.pack("<I", 3) + b"AB")), [(b"EDID", b"Before\x00")])

        xxxx_full = base + struct.pack("<I", 5) + b"DATA" + b"abc"
        self.assertEqual(list(iter_subrecords(prefix + xxxx_full)), [(b"EDID", b"Before\x00")])
        self.assertEqual(list(iter_subrecords(xxxx_full)), [])

        complete = base + struct.pack("<I", 3) + b"DATA" + b"abc"
        self.assertEqual(list(iter_subrecords(prefix + complete)), [(b"EDID", b"Before\x00"), (b"DATA", b"abc")])

    def test_extract_edid_cstring_rules(self):
        self.assertIsNone(extract_edid(b""))
        self.assertIsNone(extract_edid(build_plugin.subrecord("DATA", b"payload")))

        two = build_plugin.subrecord("EDID", b"First_Name\x00") + build_plugin.subrecord("EDID", b"Second\x00")
        self.assertEqual(extract_edid(two), "First_Name")

        non_ascii = build_plugin.subrecord("EDID", b"\xe9\xff\x00trailing")
        self.assertEqual(extract_edid(non_ascii), b"\xe9\xff".decode("latin1"))
        self.assertEqual(extract_edid(build_plugin.subrecord("EDID", b"\x00")), "")

        no_edid_before_cutoff = build_plugin.subrecord("DATA", b"x") + b"EDID\x09\x00abc"
        self.assertIsNone(extract_edid(no_edid_before_cutoff))


class ParsePluginEdgeTests(unittest.TestCase):
    def test_missing_file_returns_plugin_with_parse_error(self):
        with TemporaryDirectory() as tmp:
            missing = Path(tmp) / "Absent.esp"
            plugin = parse_plugin(missing)
            self.assertIsNotNone(plugin.parse_error)
            self.assertEqual(plugin.filename, "Absent.esp")
            self.assertEqual(plugin.path, missing)
            self.assertEqual(plugin.records, [])
            self.assertEqual(plugin.flags, 0)
            self.assertFalse(plugin.header_only)

    def test_short_and_non_tes4_headers(self):
        with TemporaryDirectory() as tmp:
            short = Path(tmp) / "Short.esp"
            short.write_bytes(b"TES4\x01\x00\x00")
            plugin = parse_plugin(short)
            self.assertIn("file too small", plugin.parse_error)
            self.assertEqual(plugin.records, [])

            bad_magic = Path(tmp) / "Magic.esp"
            bad_magic.write_bytes(struct.pack("<4sIII", b"GRUP", 0, 0, 0) + b"\x00" * 8)
            plugin = parse_plugin(bad_magic)
            self.assertEqual(plugin.parse_error, "not a TES4 plugin")

    def test_header_too_large_and_truncated_and_short_hedr(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            huge = root / "HugeHeader.esp"
            huge.write_bytes(struct.pack("<4sIII", b"TES4", MAX_HEADER + 1, 0, 0) + b"\x00" * 64)
            plugin = parse_plugin(huge)
            self.assertIn("header too large", plugin.parse_error)
            self.assertEqual(plugin.records, [])

            trunc = root / "TruncHeader.esp"
            trunc.write_bytes(struct.pack("<4sIII", b"TES4", 40, 0, 0) + b"\x00" * 20)
            plugin = parse_plugin(trunc)
            self.assertIn("truncated TES4 header", plugin.parse_error)

            bad_hedr = root / "ShortHedr.esp"
            header = build_plugin.subrecord("HEDR", b"\x00" * 11)
            bad_hedr.write_bytes(build_plugin.record("TES4", 0, 0, header))
            plugin = parse_plugin(bad_hedr)
            self.assertIn("HEDR shorter than 12 bytes", plugin.parse_error)
            self.assertIsNone(plugin.hedr_version)
            self.assertIsNone(plugin.hedr_records)

    def test_nested_groups_and_bare_records_walk_in_order(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "Groups.esp"
            r1 = build_plugin.record(b"GLOB", 0, 0x101, build_plugin.subrecord("EDID", b"E_One\x00"))
            r2 = build_plugin.record(b"GLOB", 0, 0x102, build_plugin.subrecord("EDID", b"E_Two\x00"))
            r3 = build_plugin.record(b"NPC_", 0, 0x103, build_plugin.subrecord("EDID", b"E_Three\x00"))
            r4 = build_plugin.record(b"GLOB", 0, 0x104, build_plugin.subrecord("EDID", b"E_Four\x00"))
            r5 = build_plugin.record(b"KYWD", 0, 0x105, build_plugin.subrecord("EDID", b"E_Five\x00"))
            r6 = build_plugin.record(b"GLOB", 0, 0x106, build_plugin.subrecord("EDID", b"E_Six\x00"))

            inner = build_plugin.grup(b"GLOB", [r2, r3])
            outer = build_plugin.grup(b"NPC_", [r1, inner, r4])
            second = build_plugin.grup(b"KYWD", [r6])
            body = outer + r5 + second

            header = build_plugin.subrecord("HEDR", struct.pack("<fiI", 1.71, 6, 0x900))
            header += build_plugin.subrecord("MAST", b"Skyrim.esm\x00")
            path.write_bytes(build_plugin.record("TES4", 1, 0, header) + body)

            plugin = parse_plugin(path)
            self.assertIsNone(plugin.parse_error, plugin.parse_error)
            self.assertTrue(plugin.esm)
            self.assertFalse(plugin.esl)
            self.assertAlmostEqual(plugin.hedr_version, 1.71, places=5)
            self.assertEqual(plugin.hedr_next_object_id, 0x900)
            self.assertEqual([r.type for r in plugin.records], ["GLOB", "GLOB", "NPC_", "GLOB", "KYWD", "GLOB"])
            self.assertEqual([r.formid for r in plugin.records], [0x101, 0x102, 0x103, 0x104, 0x105, 0x106])
            self.assertEqual(
                [r.edid for r in plugin.records],
                ["E_One", "E_Two", "E_Three", "E_Four", "E_Five", "E_Six"],
            )

    def test_walk_errors_discard_partial_records(self):
        good = build_plugin.record(b"GLOB", 0, 0x800, build_plugin.subrecord("EDID", b"OK_First\x00"))
        header = build_plugin.subrecord("HEDR", struct.pack("<fiI", 1.7, 1, 0x800))
        header += build_plugin.subrecord("MAST", b"Skyrim.esm\x00")

        cases = {
            "small_grup": struct.pack("<4sI4sIHHHH", b"GRUP", 16, b"GLOB", 0, 0, 0, 0, 0),
            "overrun_grup": struct.pack("<4sI4sIHHHH", b"GRUP", 500, b"GLOB", 0, 0, 0, 0, 0) + b"\x00" * 40,
            "overrun_record": struct.pack("<4sIIIHHHH", b"GLOB", 100, 0, 0x801, 0, 0, 44, 0) + b"ab",
            "truncated_record_header": b"GLOB\x04\x00",
        }

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for label, bad_tail in cases.items():
                with self.subTest(case=label):
                    path = root / f"{label}.esp"
                    path.write_bytes(build_plugin.record("TES4", 0, 0, header) + good + bad_tail)
                    plugin = parse_plugin(path)
                    self.assertIsNotNone(plugin.parse_error)
                    self.assertEqual(plugin.records, [])
                    self.assertEqual(plugin.masters, ["Skyrim.esm"])
                    self.assertAlmostEqual(plugin.hedr_version, 1.7, places=5)
                    self.assertEqual(plugin.hedr_records, 1)

            self.assertIn("bad GRUP size", parse_plugin(root / "small_grup.esp").parse_error)
            self.assertIn("bad GRUP size", parse_plugin(root / "overrun_grup.esp").parse_error)
            self.assertIn("record overruns file", parse_plugin(root / "overrun_record.esp").parse_error)
            self.assertIn("truncated record", parse_plugin(root / "truncated_record_header.esp").parse_error)

    def test_compressed_record_failure_modes(self):
        header = build_plugin.subrecord("HEDR", struct.pack("<fiI", 1.7, 1, 0x800))

        short_payload = struct.pack("<4sIIIHHHH", b"GLOB", 3, COMPRESSED_FLAG, 0x800, 0, 0, 44, 0) + b"\x01\x00\x00"
        too_big_raw = b"a" * 16
        too_big_payload = struct.pack("<I", MAX_DECOMPRESSED + 1) + zlib.compress(too_big_raw)
        bad_zlib_payload = b"\x0a\x00\x00\x00not-a-valid-zlib-stream"
        under_declared_raw = b"tiny"
        under_declared_payload = struct.pack("<I", 100) + zlib.compress(under_declared_raw)

        cases = {
            "short": (short_payload, "compressed record too short"),
            "too_large": (struct.pack("<4sIIIHHHH", b"GLOB", len(too_big_payload), COMPRESSED_FLAG, 0x800, 0, 0, 44, 0) + too_big_payload, "compressed record too large"),
            "bad_zlib": (struct.pack("<4sIIIHHHH", b"GLOB", len(bad_zlib_payload), COMPRESSED_FLAG, 0x800, 0, 0, 44, 0) + bad_zlib_payload, None),
            "under_declared": (struct.pack("<4sIIIHHHH", b"GLOB", len(under_declared_payload), COMPRESSED_FLAG, 0x800, 0, 0, 44, 0) + under_declared_payload, "compressed record size mismatch"),
        }

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for label, (record_bytes, expected_fragment) in cases.items():
                with self.subTest(case=label):
                    path = root / f"{label}.esp"
                    path.write_bytes(build_plugin.record("TES4", 0, 0, header) + record_bytes)
                    plugin = parse_plugin(path)
                    self.assertIsNotNone(plugin.parse_error)
                    if expected_fragment is not None:
                        self.assertIn(expected_fragment, plugin.parse_error)
                    self.assertEqual(plugin.records, [])

    def test_max_bytes_boundary_and_explicit_header_only(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "Sized.esp"
            build_plugin.write_plugin(
                path,
                masters=["Skyrim.esm"],
                records=[
                    {"type": "GLOB", "formid": 0x800, "edid": "SZ_One"},
                    {"type": "GLOB", "formid": 0x801, "edid": "SZ_Two"},
                ],
            )
            size = path.stat().st_size

            exact = parse_plugin(path, max_bytes=size)
            self.assertIsNone(exact.parse_error)
            self.assertFalse(exact.header_only)
            self.assertIsNone(exact.scan_skipped)
            self.assertEqual(len(exact.records), 2)

            over = parse_plugin(path, max_bytes=size - 1)
            self.assertIsNone(over.parse_error)
            self.assertTrue(over.header_only)
            self.assertEqual(over.scan_skipped, f"file larger than {size - 1} bytes")
            self.assertEqual(over.records, [])
            self.assertEqual(over.masters, ["Skyrim.esm"])

            manual = parse_plugin(path, scan_records=False)
            self.assertIsNone(manual.parse_error)
            self.assertTrue(manual.header_only)
            self.assertIsNone(manual.scan_skipped)
            self.assertEqual(manual.records, [])


class FindPluginFileTests(unittest.TestCase):
    def test_skips_non_directories_and_finds_case_insensitively(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            not_dir = root / "plain.txt"
            not_dir.write_text("x", encoding="utf-8")
            folder1 = root / "one"
            folder1.mkdir()
            folder2 = root / "two"
            folder2.mkdir()
            target = folder2 / "MixedName.esp"
            target.write_bytes(b"data")

            found = find_plugin_file("mixedname.esp", [None, root / "missing", not_dir, folder1, folder2])
            self.assertIsNotNone(found)
            self.assertTrue(found.is_file())
            self.assertEqual(found.parent, folder2)
            self.assertEqual(found.name.casefold(), "mixedname.esp")

            self.assertIsNone(find_plugin_file("MixedName.esp", []))
            self.assertIsNone(find_plugin_file("MixedName.esp", [None, not_dir, folder1]))

    def test_first_folder_wins_and_directories_ignored(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder1 = root / "one"
            folder2 = root / "two"
            folder1.mkdir()
            folder2.mkdir()
            (folder1 / "mod.esp").write_bytes(b"1")
            (folder2 / "MOD.ESP").write_bytes(b"2")

            found = find_plugin_file("Mod.esp", [folder1, folder2])
            self.assertIsNotNone(found)
            self.assertEqual(found.parent, folder1)
            self.assertEqual(found.name.casefold(), "mod.esp")

            (folder1 / "DirOnly.esp").mkdir()
            self.assertIsNone(find_plugin_file("DirOnly.esp", [folder1]))

    def test_unreadable_directory_iteration_falls_through(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder1 = root / "one"
            folder2 = root / "two"
            folder1.mkdir()
            folder2.mkdir()
            target = folder2 / "Target.esp"
            target.write_bytes(b"ok")

            original_iterdir = Path.iterdir

            def guarded_iterdir(self):
                if self == folder1:
                    raise PermissionError("denied")
                return original_iterdir(self)

            with mock.patch.object(Path, "iterdir", guarded_iterdir):
                found = find_plugin_file("Target.esp", [folder1, folder2])
            self.assertEqual(found, target)


if __name__ == "__main__":
    unittest.main()
