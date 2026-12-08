"""Detailed artwork masks are preserved without unnecessary cut verification."""
import io
import unittest
from unittest.mock import patch
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
from pdf_io import read_document
from test_pdf_production import pdf_fixture
import pypdfium2 as pdfium


def rendered(raw):
    with pdfium.PdfDocument(raw) as doc:
        page = doc[0]
        try:
            bitmap = page.render(scale=1)
            try:
                return bitmap.to_pil().tobytes()
            finally:
                bitmap.close()
        finally:
            page.close()


def fixture(cuts=True, clipped=False):
    writer = PdfWriter(clone_from=io.BytesIO(pdf_fixture(forms=True)))
    form = writer.pages[0]['/Resources']['/XObject']['/Panel'].get_object()
    # More than 20,000 mask segments; source groups may use masks this detailed
    # to hide a texture. No cut depends on this mask unless explicitly tested.
    mask = '10 10 110 90 re ' * 5001
    ink = '0 0 1 rg 0 0 150 120 re f '
    cut = '/Contour CS 1 SCN 20 20 80 60 re S ' if cuts else ''
    form.set_data(('q ' + mask + 'W n ' + ink +
                   (cut + 'Q' if clipped else 'Q ' + cut)).encode('ascii'))
    out = io.BytesIO(); writer.write(out); return out.getvalue()


class DeferredArtworkClipTests(unittest.TestCase):
    def test_complex_artwork_mask_keeps_pixels_and_exact_mask_operators(self):
        raw = fixture()
        clean, meta = read_document(raw, prepare=True)
        self.assertEqual(len(meta['pieces']), 2)
        self.assertEqual(sum(len(p['cutPaths']) for p in meta['pieces']), 2)
        self.assertEqual(rendered(clean), rendered(fixture(cuts=False)))
        reader = PdfReader(io.BytesIO(clean))
        forms = reader.pages[0]['/Resources']['/XObject'].values()
        preserved = [r.get_object().get_data() for r in forms if b'W' in r.get_object().get_data()]
        self.assertTrue(preserved)
        for body in preserved:
            self.assertEqual(body.count(b'10 10 110 90 re'), 5001)

    def test_complex_mask_that_actually_clips_a_cut_still_requires_verification(self):
        with self.assertRaisesRegex(ValueError, 'Clipping mask is too complex'):
            read_document(fixture(clipped=True), prepare=True)

    def test_artwork_only_masks_are_not_polygonized(self):
        with patch('pdf_io.clipping_region', side_effect=AssertionError('unused mask evaluated')):
            clean, meta = read_document(fixture(), prepare=False)
        self.assertEqual(len(meta['pieces']), 2)
