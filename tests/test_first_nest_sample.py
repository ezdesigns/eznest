"""The public sample must stay byte-exact on Windows and import as advertised."""
import opt_out
import hashlib
from pathlib import Path
import tempfile
import unittest

from cut_mapping import defaults
from pdf_io import import_to_store


class FirstNestSampleTests(unittest.TestCase):
    def test_download_matches_checkout_and_has_both_operations(self):
        data = (Path(__file__).resolve().parents[1] / "examples" / "eznest-first-nest.pdf").read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(),
                         "42a239fe9abfd4cc148e8e05ef9bb44bba965cf6f03da094b842a2bf5e51a6d6")
        with tempfile.TemporaryDirectory() as directory:
            result = import_to_store(data, Path(directory), cut_mapping=defaults(), preserve=True)
        self.assertTrue(result["artworkPreserved"])
        self.assertEqual(len(result["parts"]), 2)
        for piece in result["parts"]:
            self.assertEqual(piece["cutCounts"]["thru"], 1)
            self.assertEqual(piece["cutCounts"]["kiss"], 2)
            self.assertEqual(piece["cutCounts"].get("contour", 0), 0)
