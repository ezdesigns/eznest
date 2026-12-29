import io
import unittest

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject

from cut_mapping import defaults, counts
from pdf_cut_colors import _signature
from pdf_io import export_pdf
from pdf_print_modes import render_mode
from test_pdf_cut_colors import fixture


def frozen(docs, marks=False, mapping=None):
    mapping = mapping or defaults()
    parts = [{'id': key + piece['id'], 'documentId': key, 'pdfPieceId': piece['id']}
             for key, (_, meta) in docs.items() for piece in meta['pieces']]
    result = {'width': 400, 'usedLength': 160, 'placements': [
        {'id': part['id'], 'x': 10+i*80, 'y': 12, 'rotation': 0}
        for i, part in enumerate(parts)]}
    raw = export_pdf({'parts': parts, 'settings': {'drawRegmarks': marks}}, result, docs,
                     cut_mapping=mapping, sheet_id='sheet123')
    paths = [c for _, meta in docs.values() for p in meta['pieces'] for c in p['cutPaths']]
    return raw, {'cutSummary': counts({'cutPaths': paths}), 'outputProfile': {'cutMapping': mapping}}


def page(raw):
    return PdfReader(io.BytesIO(raw)).pages[0]


class PdfPrintModesTests(unittest.TestCase):
    def test_shared_generic_spot_gets_two_independent_printer_tools(self):
        from pdf_io import read_document
        from test_mixed_cuts import mixed_fixture
        raw, manifest = frozen({'a': read_document(mixed_fixture(), cut_mapping=defaults())})
        self.assertEqual(len(page(raw)['/Resources']['/ColorSpace']), 1)
        p = page(render_mode(raw, manifest, 'printer'))
        spaces = p['/Resources']['/ColorSpace']
        names = [spaces[args[0]][1] for args, op in p.get_contents().operations if op == b'CS']
        self.assertEqual(names.count('/CutContour_Thru-cut'), 2)
        self.assertEqual(names.count('/CutContour_Kiss-cut'), 4)
        self.assertEqual(len(names), 6)
        ink = page(render_mode(raw, manifest, 'ink'))
        self.assertNotIn(b'/EZCut', ink.get_contents().get_data())

    def test_named_inputs_follow_the_printer_without_recoloring_or_moving_art(self):
        original, manifest = frozen({'a': fixture(name='Thru-cut', tint=.7),
                                     'b': fixture((0, 1, 0), True, 'Kiss-cut', 'kiss', .4)})
        self.assertIs(render_mode(original, manifest, 'original'), original)
        raw = render_mode(original, manifest, 'printer')
        before, after = page(original), page(raw)
        self.assertEqual(after.get_contents().get_data(), before.get_contents().get_data())
        self.assertEqual(after.mediabox, before.mediabox)
        refs = before['/Resources']['/ColorSpace']
        result = after['/Resources']['/ColorSpace']
        self.assertEqual({v[1] for v in result.values()}, {'/CutContour_Thru-cut', '/CutContour_Kiss-cut'})
        for k, v in refs.items():
            self.assertEqual(_signature(v[2:]), _signature(result[k][2:]))
        self.assertIs(render_mode(raw, manifest, 'printer'), raw)

    def test_print_only_retains_original_objects_marks_and_label(self):
        raw, manifest = frozen({'a': fixture(name='Thru-cut'),
                                'b': fixture(name='Kiss-cut', operation='kiss')}, marks=True)
        clean = render_mode(raw, manifest, 'ink')
        before = page(raw)
        reader = PdfReader(io.BytesIO(clean))
        p = reader.pages[0]
        self.assertEqual(p.mediabox, before.mediabox)
        self.assertEqual(p.cropbox, before.cropbox)
        self.assertEqual(set(p['/Resources']['/ColorSpace']), {'/EZReg'})
        self.assertEqual(set(p['/Resources']['/Properties']), {'/EZPrint', '/EZRegLayer'})
        for k, v in before['/Resources']['/XObject'].items():
            self.assertEqual(p['/Resources']['/XObject'][k].get_data(), v.get_object().get_data())
        body = p.get_contents().get_data()
        self.assertNotIn(b'/EZCut', body)
        self.assertIn(b'(sheet123)', body)
        self.assertIn(b'/EZReg CS', body)
        self.assertEqual(body.count(b'/OC /EZPrint BDC'), 4)
        for items in [reader.root_object['/OCProperties']['/OCGs'],
                      reader.root_object['/OCProperties']['/D']['/Order'],
                      reader.root_object['/OCProperties']['/D']['/ON']]:
            self.assertEqual({v.get_object()['/Name'] for v in items}, {'Print', 'LNRegmark'})

    def test_custom_profile_is_taken_from_frozen_job(self):
        mapping = defaults()
        mapping['outputs']['thru'].update(spot='LNThru-cut', layer='Cut layer')
        original, manifest = frozen({'a': fixture(name='Thru-cut')}, mapping=mapping)
        p = page(render_mode(original, manifest, 'printer'))
        self.assertEqual(p['/Resources']['/ColorSpace']['/EZCut'][1], '/LNThru-cut')
        self.assertEqual(p['/Resources']['/Properties']['/EZCutLayer']['/Name'], 'Cut layer')

    def test_uncertain_counts_and_damaged_cut_blocks_fail_closed(self):
        raw, manifest = frozen({'a': fixture(name='Thru-cut')})
        writer = PdfWriter(clone_from=io.BytesIO(raw))
        p = writer.pages[0]
        stream = DecodedStreamObject()
        stream.set_data(p.get_contents().get_data().replace(b'0.25 w', b'0.25 w\n/Art1 Do', 1))
        p.replace_contents(stream)
        damaged = io.BytesIO()
        writer.write(damaged)
        for mode in ('printer', 'ink'):
            for body, info in ((raw, {}), (raw, dict(manifest, cutSummary={'thru': 1})),
                               (damaged.getvalue(), manifest)):
                with self.assertRaises(ValueError):
                    render_mode(body, info, mode)
        with self.assertRaises(ValueError):
            render_mode(raw, manifest, 'bad-mode')

    def test_conflicting_spots_never_merge_different_tints(self):
        raw, manifest = frozen({'a': fixture(name='A blue'), 'b': fixture((1, 0, 0), name='B red')})
        with self.assertRaisesRegex(ValueError, 'Different cut colors'):
            render_mode(raw, manifest, 'printer')
        self.assertIs(render_mode(raw, manifest, 'original'), raw)
