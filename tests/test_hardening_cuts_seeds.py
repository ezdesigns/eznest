"""Replay-seed and property tests for #139/#140/#142/#143 hardening findings."""
import opt_out
import copy
import io
import json
import unittest
from unittest.mock import patch
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

import nesting
import pdf_io
import print_export
import server
import test_shop_request_boundaries as fixtures
from cut_mapping import defaults
from pdf_io import _closed_cut_key
from pdf_print_modes import render_mode
from test_fill import fixture as fill_fixture
from test_pdf_cut_colors import exported, fixture as color_fixture


class HardeningCutsSeedTests(unittest.TestCase):
    def test_seed_corrupt_zip_zlib_returns_clean_error_not_crash(self):
        good_pdf = exported({'doc': color_fixture(name='CutContour Custom Thru')}).stream.getvalue()
        buf = io.BytesIO()
        with ZipFile(buf, 'w', compression=ZIP_DEFLATED) as archive:
            archive.writestr('artwork.pdf', good_pdf)
            archive.writestr('batch.json', json.dumps({'cutSummary': {'thru': 2, 'kiss': 0, 'contour': 0}}))
        corrupt = bytearray(buf.getvalue())
        corrupt[80] ^= 0xFF
        with self.assertRaisesRegex(ValueError, 'damaged'):
            print_export.export_content(bytes(corrupt), 'job', 'pdf', 'ink')

        # Also verify the server /api/print/<id> handler returns 409 cleanly.
        helper = fixtures.ShopRequestBoundaries()
        helper.setUp()
        try:
            bid = 'd' * 32
            (helper.root / 'batches').mkdir(exist_ok=True)
            (helper.root / 'batches' / f'{bid}.zip').write_bytes(bytes(corrupt))
            handler = helper.request(f'/api/print/{bid}?cutMode=ink', local=True)
            handler.do_GET()
            status, body = handler.sent[0][:2]
            self.assertEqual(status, 409)
            self.assertIn('damaged', body['error'])
        finally:
            helper.doCleanups()

    def test_seed_sticker_only_rejects_orphan_and_malformed_production_or_fill_jobs(self):
        job, _ = fill_fixture()
        for bad_prod in (
            [{'id': 'orphan', 'code': 'O1', 'name': 'Orphan', 'sets': 1, 'partIds': ['missing']}],
            [{'bogus': 1}],
            [123],
        ):
            with self.subTest(productionJobs=bad_prod), self.assertRaises(ValueError):
                nesting.validate_request({**job, 'parts': [], 'productionJobs': bad_prod})
        for bad_fills in (
            [None],
            [{}],
            [{'maxSets': 1, 'source': None, 'parts': []}],
            [{'maxSets': 1, 'source': {'role': 'fill', 'sets': 1}, 'parts': None}],
            [{'maxSets': 1, 'source': {'role': 'fill', 'sets': 1}, 'parts': [None]}],
            [{'maxSets': 1, 'source': {'role': 'fill', 'sets': 1}, 'parts': [{'id': 'p1'}]}],
        ):
            with self.subTest(fillJobs=bad_fills), self.assertRaises(ValueError):
                nesting.validate_request({**job, 'parts': [], 'productionJobs': [], 'fillJobs': bad_fills})

    def test_fill_source_id_and_code_must_be_nonempty_strings(self):
        job, _ = fill_fixture()
        for field, value in (
            ('id', None),
            ('id', ''),
            ('id', 12),
            ('code', None),
            ('code', ''),
            ('code', ['B']),
        ):
            bad = copy.deepcopy(job)
            if value is None:
                bad['fillJobs'][0]['source'].pop(field)
            else:
                bad['fillJobs'][0]['source'][field] = value
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, 'Invalid sticker fill identity'):
                nesting.validate_request(bad)
        nesting.validate_request(job)

    def test_solve_rejects_malformed_fill_jobs_before_walking_parts(self):
        job, _ = fill_fixture()
        helper = fixtures.ShopRequestBoundaries()
        helper.setUp()
        try:
            for fill_jobs in (
                [None],
                [{}],
                [{'maxSets': 1, 'source': {'role': 'fill', 'sets': 1}, 'parts': None}],
                [{'maxSets': 1, 'source': {'role': 'fill', 'sets': 1, 'id': 'stickers'}, 'parts': []}],
            ):
                payload = {**job, 'fillJobs': fill_jobs}
                handler = helper.request('/api/solve', payload, local=True, headers={'X-EZ-Token': server.TOKEN})
                handler.do_POST()
                status, body = handler.sent[0][:2]
                with self.subTest(fillJobs=fill_jobs):
                    self.assertEqual(status, 400)
                    self.assertEqual(body.get('error'), 'Invalid sticker fill identity.')
        finally:
            helper.doCleanups()

    def test_print_and_export_map_remaining_zip_read_failures(self):
        good_pdf = exported({'doc': color_fixture(name='CutContour Custom Thru')}).stream.getvalue()
        buf = io.BytesIO()
        with ZipFile(buf, 'w', compression=ZIP_DEFLATED) as archive:
            archive.writestr('artwork.pdf', good_pdf)
            archive.writestr('batch.json', json.dumps({'cutSummary': {'thru': 2, 'kiss': 0, 'contour': 0}}))
        package = buf.getvalue()
        truncated = package[: max(22, len(package) // 3)]

        with self.assertRaisesRegex(ValueError, 'damaged'):
            print_export.export_content(truncated, 'job', 'pdf', 'ink')
        for error in (EOFError('truncated'), RuntimeError('encrypted'), BadZipFile('bad')):
            with self.subTest(export_error=type(error).__name__), patch.object(ZipFile, 'read', side_effect=error):
                with self.assertRaisesRegex(ValueError, 'damaged'):
                    print_export.export_content(package, 'job', 'pdf', 'ink')

        helper = fixtures.ShopRequestBoundaries()
        helper.setUp()
        try:
            bid = 'e' * 32
            zip_path = helper.root / 'batches' / f'{bid}.zip'
            zip_path.parent.mkdir(exist_ok=True)
            zip_path.write_bytes(package)
            handler = helper.request(f'/api/print/{bid}?cutMode=ink', local=True)
            handler.do_GET()
            self.assertEqual(handler.sent[0][0], 200)

            zip_path.write_bytes(truncated)
            handler = helper.request(f'/api/print/{bid}?cutMode=ink', local=True)
            handler.do_GET()
            status, body = handler.sent[0][:2]
            self.assertEqual(status, 409)
            self.assertIn('damaged', body['error'])
            self.assertEqual(zip_path.read_bytes(), truncated)

            zip_path.write_bytes(package)
            for error in (EOFError('truncated'), RuntimeError('encrypted'), BadZipFile('bad')):
                with self.subTest(print_error=type(error).__name__), patch.object(server.ZipFile, 'read', side_effect=error):
                    handler = helper.request(f'/api/print/{bid}?cutMode=ink', local=True)
                    handler.do_GET()
                    status, body = handler.sent[0][:2]
                    self.assertEqual(status, 409)
                    self.assertIn('damaged', body['error'])
                    self.assertEqual(zip_path.read_bytes(), package)
        finally:
            helper.doCleanups()

    def test_seed_render_mode_handles_unused_cut_colors_from_unplaced_pieces(self):
        w = PdfWriter()
        page = w.add_blank_page(width=400, height=400)
        t1 = w._add_object(DictionaryObject({NameObject('/FunctionType'): NumberObject(2), NameObject('/Domain'): ArrayObject([NumberObject(0), NumberObject(1)]), NameObject('/C0'): ArrayObject([NumberObject(0)] * 4), NameObject('/C1'): ArrayObject([NumberObject(0), NumberObject(1), NumberObject(0), NumberObject(0)]), NameObject('/N'): NumberObject(1)}))
        t2 = w._add_object(DictionaryObject({NameObject('/FunctionType'): NumberObject(2), NameObject('/Domain'): ArrayObject([NumberObject(0), NumberObject(1)]), NameObject('/C0'): ArrayObject([NumberObject(0)] * 4), NameObject('/C1'): ArrayObject([NumberObject(1), NumberObject(0), NumberObject(0), NumberObject(0)]), NameObject('/N'): NumberObject(1)}))
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/ColorSpace'): DictionaryObject({
            NameObject('/T'): ArrayObject([NameObject('/Separation'), NameObject('/Thru-cut'), NameObject('/DeviceCMYK'), t1]),
            NameObject('/K'): ArrayObject([NameObject('/Separation'), NameObject('/Kiss-cut'), NameObject('/DeviceCMYK'), t2]),
        })})
        st = DecodedStreamObject()
        st.set_data(b'0.2 0.3 0.4 rg 20 20 50 50 re f 200 20 50 50 re f /T CS 1 SCN 20 20 50 50 re S /K CS 1 SCN 200 20 50 50 re S')
        page[NameObject('/Contents')] = w._add_object(st)
        buf = io.BytesIO(); w.write(buf)
        clean, meta = pdf_io.read_document(buf.getvalue(), cut_mapping=defaults(), prepare=True)
        # Test both: piece 0 placed (/EZCut used, /EZCut1 unused) AND piece 1 placed (/EZCut unused, /EZCut1 used — prefix substring trap).
        for piece_idx, expected_spot, expected_summary in (
            (0, '/CutContour_Thru-cut', {'thru': 1, 'kiss': 0, 'contour': 0}),
            (1, '/CutContour_Kiss-cut', {'thru': 0, 'kiss': 1, 'contour': 0}),
        ):
            with self.subTest(piece_idx=piece_idx):
                job = {
                    'settings': {'width': 200, 'margin': 5, 'gap': 2},
                    'parts': [{'id': 'p1', 'documentId': 'doc', 'pdfPieceId': meta['pieces'][piece_idx]['id'], 'quantity': 1, 'points': meta['pieces'][piece_idx]['points']}],
                }
                res = {'width': 200, 'usedLength': 100, 'placements': [{'id': 'p1', 'x': 10, 'y': 10, 'rotation': 0}]}
                pdf_bytes = pdf_io.export_pdf(job, res, {'doc': (clean, meta)}, cut_mapping=defaults())
                manifest = {'cutSummary': expected_summary}

                out_printer = render_mode(pdf_bytes, manifest, 'printer')
                cs_printer = PdfReader(io.BytesIO(out_printer)).pages[0]['/Resources']['/ColorSpace']
                self.assertEqual([str(v.get_object()[1]) for v in cs_printer.values()], [expected_spot])

                out_ink = render_mode(pdf_bytes, manifest, 'ink')
                cs_ink = PdfReader(io.BytesIO(out_ink)).pages[0]['/Resources']['/ColorSpace']
                self.assertEqual(list(cs_ink.keys()), [])

    def test_property_closed_cut_key_canonical_across_collinear_rotations_reversals_and_repeated_min(self):
        # 1. Self-touching loop visiting (0,0) twice must canonicalize regardless of start visit.
        p_a = {'closed': True, 'commands': [('m', [0, 0]), ('l', [10, 0]), ('l', [10, 10]), ('l', [0, 0]), ('l', [0, 10]), ('l', [5, 15]), ('h', [])]}
        p_b = {'closed': True, 'commands': [('m', [0, 0]), ('l', [0, 10]), ('l', [5, 15]), ('l', [0, 0]), ('l', [10, 0]), ('l', [10, 10]), ('h', [])]}
        self.assertEqual(_closed_cut_key(p_a), _closed_cut_key(p_b))

        # 2. Collinear subdivisions along axis-aligned & exact integer-slope diagonals match unsubdivided loop in any rotation/direction.
        base_pts = [(0.0, 0.0), (12.0, 0.0), (12.0, 8.0), (0.0, 4.0)]
        base = {'closed': True, 'commands': [('m', list(base_pts[0]))] + [('l', list(p)) for p in base_pts[1:]] + [('h', [])]}
        base_key = _closed_cut_key(base)
        sub_pts = [(0.0, 0.0), (3.0, 0.0), (6.0, 0.0), (12.0, 0.0), (12.0, 4.0), (12.0, 8.0), (6.0, 6.0), (3.0, 5.0), (0.0, 4.0), (0.0, 2.0)]
        for shift in range(len(sub_pts)):
            rotated = sub_pts[shift:] + sub_pts[:shift]
            for seq in (rotated, [rotated[0]] + list(reversed(rotated[1:]))):
                cand = {'closed': True, 'commands': [('m', list(seq[0]))] + [('l', list(p)) for p in seq[1:]] + [('h', [])]}
                self.assertEqual(_closed_cut_key(cand), base_key)

        # 3. 180-degree backtrack spike is NOT collapsed as redundant.
        spike = {'closed': True, 'commands': [('m', [0.0, 0.0]), ('l', [5.0, 0.0]), ('l', [10.0, 0.0]), ('l', [5.0, 0.0]), ('h', [])]}
        self.assertEqual(len(_closed_cut_key(spike)), 2)


if __name__ == '__main__':
    unittest.main()
