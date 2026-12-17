"""The large-sheet fast path must render like the original clipped page."""
import io
import unittest
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject,
                           NameObject, NumberObject)

from pdf_export_forms import piece_form
from pdf_large_pieces import large_piece_forms
from test_pdf_export_forms import rendered


def piece(name, x):
    return {'id': name, 'bounds': (x, 0, x+40, 50),
            'clipCommands': [('m', [x, 0]), ('l', [x+40, 0]), ('l', [x+40, 50]),
                             ('l', [x, 50]), ('h', [])]}


def source(content):
    writer = PdfWriter()
    page = writer.add_blank_page(100, 50)
    image = DecodedStreamObject()
    image.set_data(bytes((255, 120, 64)))
    image.update({NameObject('/Subtype'): NameObject('/Image'),
                  NameObject('/ColorSpace'): NameObject('/DeviceRGB'),
                  NameObject('/Width'): NumberObject(1), NameObject('/Height'): NumberObject(1),
                  NameObject('/BitsPerComponent'): NumberObject(8)})
    child = DecodedStreamObject()
    child.set_data(b'0 0 1 rg 0 0 10 10 re f')
    child.update({NameObject('/Subtype'): NameObject('/Form'),
                  NameObject('/BBox'): ArrayObject(map(NumberObject, (0, 0, 10, 10))),
                  NameObject('/Matrix'): ArrayObject(map(NumberObject, (1, 0, 0, 1, 60, 30))),
                  NameObject('/Resources'): DictionaryObject()})
    objects = DictionaryObject({NameObject('/Image'): writer._add_object(image),
                                NameObject('/Child'): writer._add_object(child)})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/XObject'): objects})
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject('/Contents')] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return PdfReader(buf).pages[0]


def render_crop(page, bounds, content):
    writer = PdfWriter()
    target = writer.add_blank_page(100, 50)
    ref = piece_form(page, writer, None, bounds, selected=content)
    target[NameObject('/Resources')] = DictionaryObject({
        NameObject('/XObject'): DictionaryObject({NameObject('/Art'): ref})})
    stream = DecodedStreamObject()
    stream.set_data(b'q %d 0 40 50 re W n /Art Do Q' % bounds[0])
    target[NameObject('/Contents')] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return rendered(buf.getvalue())


class LargePieceTests(unittest.TestCase):
    def test_nested_masks_forms_and_curves_preserve_pixels_in_both_pieces(self):
        page = source(
            b'/Artifact BMC q 0 0 100 50 re W n EMC /Artifact BMC Q '
            b'0 1 0 rg 0 0 100 50 re f '
            b'q 1 0 0 1 5 5 cm q 24 24 -24 -24 re W* n '
            b'90 0 0 35 0 0 cm /Image Do Q Q '
            b'q -1 0 0 1 100 0 cm 0 0 0 rg 3 2 13 15 re f Q '
            b'1 0 0 rg 51 3 m 0 5 0 45 51 45 c h f* /Child Do EMC')
        pieces = [piece('left', 0), piece('right', 60)]
        output = large_piece_forms(page, pieces)
        self.assertNotIn(b'/Child Do', output['left'])
        self.assertIn(b'/Image Do', output['left'])
        self.assertNotIn(b'/Image Do', output['right'])
        self.assertIn(b'/Child Do', output['right'])
        for part in pieces:
            expected = render_crop(page, part['bounds'], None)
            actual = render_crop(page, part['bounds'], output[part['id']])
            self.assertTrue((expected == actual).all(), part['id'])

    def test_unsupported_paint_or_state_uses_full_page(self):
        for content in (b'10 10 3 3 re S', b'BT (ink) Tj ET', b'/Gradient sh',
                        b'q 0 0 8 8 re Q f', b'0 0 8 8 re W f', b'/Missing Do',
                        b'q 0 0 8 8 re f', b'0 0 8 8 re W'):
            with self.subTest(content=content):
                self.assertIsNone(large_piece_forms(source(content), [piece('left', 0)]))

    def test_overlapping_bounds_keep_each_paint_and_cap_duplicate_bytes(self):
        entries = [piece('one', 0), piece('two', 25)]
        page = source(b'0 1 0 rg 28 28 6 6 re f')
        result = large_piece_forms(page, entries)
        self.assertEqual(result['one'], result['two'])
        self.assertIn(b'28 28 6 6 re', result['one'])
        with patch('pdf_large_pieces._MAX_BYTES', 25):
            self.assertIsNone(large_piece_forms(page, entries))
