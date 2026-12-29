import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import build_plugin
from modforge.plugin import extract_edid, iter_subrecords, parse_plugin


class PluginParserTests(unittest.TestCase):
    def test_header_flags_masters_hedr_and_edid(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            esp = Path(tmp) / "Sample.esp"
            build_plugin.write_plugin(
                esp,
                masters=["Skyrim.esm", "Update.esm"],
                esl=True,
                esm=True,
                records=[
                    {
                        "type": "GLOB",
                        "formid": build_plugin.new_formid(2, 0x801),
                        "edid": "SSR_Power",
                    }
                ],
            )
            plugin = parse_plugin(esp)
            self.assertIsNone(plugin.parse_error)
            self.assertTrue(plugin.esm)
            self.assertTrue(plugin.esl)
            self.assertEqual(plugin.masters, ["Skyrim.esm", "Update.esm"])
            self.assertEqual(plugin.hedr_records, 2)
            self.assertEqual(len(plugin.records), 1)
            self.assertEqual(plugin.records[0].edid, "SSR_Power")
            self.assertEqual(plugin.records[0].formid, build_plugin.new_formid(2, 0x801))
            self.assertFalse(plugin.records[0].compressed)

    def test_compressed_record_edid(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            esp = Path(tmp) / "Compressed.esp"
            formid = build_plugin.new_formid(0, 0x801)
            build_plugin.write_plugin(
                esp,
                records=[{"type": "GLOB", "formid": formid, "edid": "CMP_Value", "compress": True}],
            )
            plugin = parse_plugin(esp)
            self.assertIsNone(plugin.parse_error, plugin.parse_error)
            self.assertEqual(len(plugin.records), 1)
            self.assertTrue(plugin.records[0].compressed)
            self.assertEqual(plugin.records[0].edid, "CMP_Value")
            self.assertEqual(plugin.records[0].formid, formid)

    def test_xxxx_subrecord_preserves_payload_and_alignment(self):
        from tempfile import TemporaryDirectory

        big = b"\xab" * 70000
        xxxx = b"XXXX" + struct.pack("<H", 4) + struct.pack("<I", len(big)) + b"DATA" + big
        edid_sub = build_plugin.subrecord("EDID", build_plugin.cstr("BIG_AfterXXXX"))
        data = xxxx + edid_sub

        items = list(iter_subrecords(data))
        self.assertEqual([typ for typ, _payload in items], [b"DATA", b"EDID"])
        self.assertEqual(items[0][1], big)
        self.assertEqual(extract_edid(data), "BIG_AfterXXXX")

        with TemporaryDirectory() as tmp:
            esp = Path(tmp) / "Xxxx.esp"
            header = build_plugin.subrecord("HEDR", struct.pack("<fiI", 1.7, 1, 0x800))
            body = build_plugin.grup(b"GLOB", [build_plugin.record(b"GLOB", 0, 0x800, data)])
            esp.write_bytes(build_plugin.record("TES4", 0, 0, header) + body)
            plugin = parse_plugin(esp)
            self.assertIsNone(plugin.parse_error, plugin.parse_error)
            self.assertEqual(len(plugin.records), 1)
            self.assertEqual(plugin.records[0].edid, "BIG_AfterXXXX")

    def test_compressed_record_declared_size_mismatch_rejected(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            esp = Path(tmp) / "BadSize.esp"
            raw = build_plugin.subrecord("EDID", build_plugin.cstr("CMP_Wrong"))
            payload = struct.pack("<I", len(raw) - 1) + zlib.compress(raw)
            rec = build_plugin.record(b"GLOB", 0x00040000, 0x800, payload)
            header = build_plugin.subrecord("HEDR", struct.pack("<fiI", 1.7, 1, 0x800))
            esp.write_bytes(build_plugin.record("TES4", 0, 0, header) + build_plugin.grup(b"GLOB", [rec]))

            plugin = parse_plugin(esp)
            self.assertIsNotNone(plugin.parse_error)
            self.assertEqual(plugin.records, [])

    def test_compressed_record_output_not_unbounded(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            esp = Path(tmp) / "Bomb.esp"
            raw = b"\x00" * (4 * 1024 * 1024)
            payload = struct.pack("<I", 16) + zlib.compress(raw)
            rec = build_plugin.record(b"GLOB", 0x00040000, 0x800, payload)
            header = build_plugin.subrecord("HEDR", struct.pack("<fiI", 1.7, 1, 0x800))
            esp.write_bytes(build_plugin.record("TES4", 0, 0, header) + build_plugin.grup(b"GLOB", [rec]))

            plugin = parse_plugin(esp)
            self.assertIsNotNone(plugin.parse_error)
            self.assertEqual(plugin.records, [])

    @unittest.skipUnless((ROOT / "reference" / "esp_check.py").is_file(), "reference/ not present (gitignored)")
    def test_reference_esp_check_accepts_synthetic(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            esp = Path(tmp) / "Checked.esp"
            build_plugin.write_plugin(
                esp,
                masters=["Skyrim.esm"],
                esl=True,
                records=[
                    {
                        "type": "GLOB",
                        "formid": build_plugin.new_formid(1, 0x801),
                        "edid": "SSR_One",
                    },
                    {
                        "type": "GLOB",
                        "formid": build_plugin.new_formid(1, 0x802),
                        "edid": "SSR_Two",
                        "compress": True,
                    },
                ],
            )
            proc = subprocess.run(
                [sys.executable, str(ROOT / "reference" / "esp_check.py"), str(esp)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("OK", proc.stdout)

    def test_not_a_plugin(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            bad = Path(tmp) / "nope.esp"
            bad.write_bytes(b"NOPE" + b"\x00" * 32)
            plugin = parse_plugin(bad)
            self.assertIsNotNone(plugin.parse_error)

    def test_header_only_still_reads_masters(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            esp = Path(tmp) / "Big.esp"
            build_plugin.write_plugin(
                esp,
                masters=["Skyrim.esm"],
                records=[{"type": "GLOB", "formid": 0x00000801, "edid": "BIG_One"}],
            )
            plugin = parse_plugin(esp, scan_records=False)
            self.assertIsNone(plugin.parse_error)
            self.assertTrue(plugin.header_only)
            self.assertEqual(plugin.masters, ["Skyrim.esm"])
            self.assertEqual(plugin.records, [])
            self.assertIsNotNone(plugin.hedr_records)


if __name__ == "__main__":
    unittest.main()
