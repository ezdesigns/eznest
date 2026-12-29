"""Exercise both PDF download routes in a disposable shop, without a server socket."""
import hashlib
import io
import json
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import opt_out
import server
import test_shop_request_boundaries as fixtures
from pdf_print_modes import render_mode
from pypdf import PdfReader
from test_pdf_cut_colors import exported, fixture


class ExportCutModes(unittest.TestCase):
    request = fixtures.ShopRequestBoundaries.request
    member_cookie = fixtures.ShopRequestBoundaries.member_cookie
    batch = 'b' * 32
    manifest = {'cutSummary': {'thru': 2, 'kiss': 0, 'contour': 0}}
    pdf = b'%PDF-frozen'

    def setUp(self):
        fixtures.ShopRequestBoundaries.setUp(self)
        self.archive = self.root / 'batches' / (self.batch + '.zip')
        self.archive.parent.mkdir()
        server.STATE.update(status='ready', released=True, id=self.batch, job={})
        self.freeze(json.dumps(self.manifest))
        self.render = self.enterContext(patch('pdf_print_modes.render_mode', return_value=b'%PDF-copy'))
        self.enterContext(patch.object(server, 'record_telemetry'))
        self.enterContext(patch.object(server, 'stage_pack'))

    def freeze(self, manifest):
        buf = io.BytesIO()
        with ZipFile(buf, 'w') as archive:
            archive.writestr('artwork.pdf', self.pdf)
            if manifest is not None:
                archive.writestr('batch.json', manifest)
        self.package = buf.getvalue()
        self.archive.write_bytes(self.package)

    def download(self, query=''):
        handler = self.request('/api/print/' + self.batch + query, local=True)
        handler.do_GET()
        return handler.sent[0]

    def save(self, **changes):
        data = dict(id=self.batch, name='test', format='pdf', destination='choose',
                    path=str(self.root / 'test.pdf'), sha256=hashlib.sha256(self.package).hexdigest())
        data.update(changes)
        handler = self.request('/api/export/save', data, local=True, headers={'X-EZ-Token': server.TOKEN})
        handler.do_POST()
        return handler.sent[0][:2]

    def test_explicit_mode_download_and_local_save_use_same_frozen_data(self):
        self.render.side_effect = render_mode
        self.pdf = exported({'doc': fixture(name='CutContour Custom Thru')}).stream.getvalue()
        self.freeze(json.dumps(self.manifest))
        for mode, names in (('printer', ['/CutContour_Thru-cut']), ('ink', [])):
            with self.subTest(mode=mode):
                self.render.reset_mock()
                status, content, headers = self.download('?cutMode=' + mode)
                self.assertEqual(status, 200)
                self.assertEqual(dict(headers)['X-EZ-Cut-Mode'], mode)
                page = PdfReader(io.BytesIO(content)).pages[0]
                self.assertEqual([str(v[1]) for v in page['/Resources']['/ColorSpace'].values()], names)
                self.render.assert_called_once_with(self.pdf, self.manifest, mode)
                dest = self.root / (mode + ' - print only.pdf' if mode == 'ink' else 'kit.pdf')
                status, data = self.save(cutMode=mode, path=str(dest))
                self.assertEqual(status, 200, data)
                self.assertEqual((data['cutMode'], dest.read_bytes()), (mode, content))
                self.assertEqual(self.render.call_count, 2)
                self.assertEqual(self.archive.read_bytes(), self.package)

    def test_legacy_and_bad_metadata_never_fall_back_for_a_derived_mode(self):
        for manifest in (None, '{', '[]'):
            with self.subTest(manifest=manifest):
                self.freeze(manifest)
                self.assertEqual(self.download()[:2], (200, self.pdf))
                self.assertEqual(self.download('?cutMode=original'),
                                 (200, self.pdf, [('X-EZ-Cut-Mode', 'original')]))
                self.assertEqual(self.download('?cutMode=ink')[0], 409)
                self.assertEqual(self.save(cutMode='printer')[0], 400)
        self.assertEqual(self.save()[1]['cutMode'], 'original')
        self.assertEqual((self.root / 'test.pdf').read_bytes(), self.pdf)
        self.render.assert_not_called()

    def test_rejected_requests_do_not_render_or_save(self):
        for query in ('?cutMode=', '?cutMode=other', '?cutMode=ink&cutMode=original'):
            self.assertIn(self.download(query)[0], (400, 409))
        for changes in (dict(cutMode=None), dict(cutMode='other'), dict(cutMode='ink', id='f' * 32),
                        dict(cutMode='printer', sha256='0' * 64)):
            self.assertEqual(self.save(**changes)[0], 400)
        self.output.root = self.root
        status, data = self.save(cutMode='ink', destination='folder')
        self.assertEqual(status, 400)
        self.assertIn('My computer', data['error'])
        other = self.request('/api/print/' + self.batch + '?cutMode=printer', headers={'Cookie': self.member_cookie()})
        other.do_GET()
        self.assertEqual(other.sent[0][0], 404)
        self.render.assert_not_called()
        self.assertFalse((self.root / 'test.pdf').exists())

    def test_render_failure_does_not_send_original_or_publish_a_file(self):
        self.render.side_effect = ValueError('Could not verify cut lines.')
        self.assertEqual(self.download('?cutMode=ink')[:2], (409, {'error': 'Could not verify cut lines.'}))
        self.assertEqual(self.save(cutMode='printer'), (400, {'error': 'Could not verify cut lines.'}))
        self.assertFalse((self.root / 'test.pdf').exists())

    def test_pack_ignores_cut_options(self):
        self.output.root = self.root
        status, data = self.save(format='pack', cutMode='ink', destination='folder')
        self.assertEqual(status, 200, data)
        self.assertEqual((self.root / 'test.zip').read_bytes(), self.package)
        self.render.assert_not_called()
