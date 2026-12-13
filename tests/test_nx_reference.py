"""Opt-in macOS test against hashes from the NX Studio GUI export."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tool"))
from validate_tiffs import inspect_tiff  # noqa: E402


@unittest.skipUnless(os.environ.get("NEF_WATCH_NX_FIXTURES"), "requires private NX fixtures")
class NXReferenceTests(unittest.TestCase):
    def test_full_size_lzw16_matches_gui(self):
        sources = Path(os.environ["NEF_WATCH_NX_FIXTURES"])
        reference = json.loads((ROOT / "validation/nx-studio-16bit.json").read_text())
        self.assertEqual(len(reference["images"]), 6)
        with tempfile.TemporaryDirectory() as tmp:
            for item in reference["images"]:
                source = sources / item["source_nef"]
                with self.subTest(source=source.name):
                    self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),
                                     item["source_sha256"])
                    output = Path(tmp) / source.with_suffix(".tif").name
                    subprocess.run(
                        [sys.executable, str(ROOT / "tool/nx_saveprocess.py"),
                         str(source), str(output), "--format", reference["format"],
                         "--cache", str(Path(tmp) / "cache")],
                        check=True, timeout=300,
                    )
                    actual = inspect_tiff(output, "helper").summary()
                    self.assertEqual(actual["contract_errors"], [])
                    self.assertEqual(actual["shape_y_x_rgb"], reference["shape_y_x_rgb"])
                    self.assertEqual(actual["dtype"], "uint16")
                    self.assertEqual(actual["orientation"], 1)
                    self.assertEqual(actual["icc_sha256"], reference["icc_sha256"])
                    self.assertEqual(actual["pixel_sha256"], item["gui_pixel_sha256"])
