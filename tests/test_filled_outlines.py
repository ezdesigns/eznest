"""A filled cut template must be proved, previewed and approved as a whole."""
import io
import tempfile
import unittest
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (DecodedStreamObject, DictionaryObject, NameObject,
                           NumberObject, TextStringObject)

from cut_mapping import defaults
from pdf_io import CutReviewRequired, export_pdf, import_to_store, load_documents, read_document
from test_pdf_production import document_job
from test_artwork_preservation import rendered


CURVE = '10 10 m 10 50 l 50 50 l 50 10 l 40 5 20 5 10 10 c f'


def sheet(shape=CURVE, image_x=8, layer='CutContour', extra='', rotate=False, step=80):
    writer = PdfWriter()
    page = writer.add_blank_page(160, 80)
    image = DecodedStreamObject()
    image.set_data(bytes([230, 80, 20]))
    image.update({NameObject('/Type'): NameObject('/XObject'), NameObject('/Subtype'): NameObject('/Image'),
                  NameObject('/Width'): NumberObject(1), NameObject('/Height'): NumberObject(1),
                  NameObject('/ColorSpace'): NameObject('/DeviceRGB'), NameObject('/BitsPerComponent'): NumberObject(8)})
    layers = DictionaryObject()
    for key, name in (('/C', layer), ('/P', 'Print')):
        layers[NameObject(key)] = writer._add_object(DictionaryObject({
            NameObject('/Type'): NameObject('/OCG'), NameObject('/Name'): TextStringObject(name)}))
    page[NameObject('/Resources')] = DictionaryObject({
        NameObject('/Properties'): layers,
        NameObject('/XObject'): DictionaryObject({NameObject('/Im'):writer._add_object(image)})})
    stream = DecodedStreamObject()
    stream.set_data((f'/OC /C BDC 1 g {shape} {step+10} 10 40 40 re f {extra} EMC '
                     f'/OC /P BDC q 44 0 0 48 {image_x} 5 cm /Im Do Q q 44 0 0 48 {step+8} 5 cm /Im Do Q EMC').encode())
    page[NameObject('/Contents')] = writer._add_object(stream)
    if rotate:
        page.rotate(90)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class FilledOutlineTests(unittest.TestCase):
    def test_confirmed_curve_retains_print_fills_images_and_bleed(self):
        for operation, rotate in [('thru', False), ('kiss', True)]:
            raw = sheet(rotate=rotate)
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as folder:
                with self.assertRaises(CutReviewRequired) as raised:
                    import_to_store(raw, folder, preserve=True, cut_mapping=defaults())
                review = raised.exception.review
                self.assertEqual((review['count'], review['filledCount']), (2, 2))
                self.assertEqual(len(review['pages'][0]['paths']), 2)
                approval = {k:review[k] for k in ('id', 'sourceHash')}
                approval.update(operation=operation, pages=[1])
                with self.assertRaisesRegex(ValueError, 'does not match'):
                    read_document(raw+b'\n', prepare=True, cut_mapping=defaults(), cut_approval=approval)
                parsed = import_to_store(raw, folder, preserve=True, cut_mapping=defaults(), cut_approval=approval)
                self.assertEqual([p['cutCounts'][operation] for p in parsed['parts']], [1, 1])
                job = document_job(parsed)
                docs = load_documents(job, folder)
                clean, meta = docs[parsed['documentId']]
                ops = PdfReader(io.BytesIO(clean)).pages[0].get_contents().operations
                self.assertEqual(sum(op == b'f' for _, op in ops), 2)
                self.assertEqual(sum(op == b'Do' for _, op in ops), 2)
                cut = meta['pieces'][0]['cutPaths'][0]
                self.assertEqual(cut['commands'][-1][0], 'c')
                if not rotate:
                    self.assertEqual(cut['commands'][-1][1], [40,5,20,5,10,10])
                self.assertGreater(meta['pieces'][0]['bounds'][2]-meta['pieces'][0]['bounds'][0], 43)
                layout = {'width':90, 'usedLength':40, 'placements':[
                    {'id':p['id'], 'x':3+35*i, 'y':3, 'rotation':0} for i,p in enumerate(job['parts'])]}
                pdf = export_pdf(job, layout, docs, cut_mapping=defaults())
                output = PdfReader(io.BytesIO(pdf)).pages[0]
                self.assertEqual(sum(op == b'S' for _, op in output.get_contents().operations), 2)
                self.assertEqual(output['/Resources']['/ColorSpace']['/EZCut'][1], '/'+defaults()['outputs'][operation]['spot'])

    def test_no_partial_recovery_or_decoration_inference(self):
        for case in ({'layer':'Logos'}, {'image_x':66}, {'shape':'10 10 m 50 10 l 50 50 l f'},
                     {'shape':'10 10 40 40 re 20 20 10 10 re f*'}, {'shape':'10 10 95 40 re f'},
                     {'shape':'q 20 20 5 5 re W n 10 10 40 40 re f Q'}, {'extra':'1 1 2 2 re f'}):
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, 'No cut lines'):
                read_document(sheet(**case), prepare=True)
        with self.assertRaisesRegex(ValueError, 'vector strokes'):
            read_document(sheet())

    def test_existing_cut_strokes_take_precedence_over_background(self):
        _, meta = read_document(sheet(extra='7 4 127 52 re S'), prepare=True)
        self.assertEqual(sum(len(p['cutPaths']) for p in meta['pieces']), 1)
        self.assertIsNone(meta['reviewedCutOutlines'])

    def test_close_template_keeps_all_print_when_reassembled(self):
        from pdf_io import MM
        from pdf_large_pieces import large_piece_forms
        raw = sheet(step=47)
        with self.assertRaises(CutReviewRequired) as raised:
            read_document(raw, prepare=True)
        approval = {k:raised.exception.review[k] for k in ('id','sourceHash')}
        approval.update(operation='kiss', pages=[1])
        with tempfile.TemporaryDirectory() as folder:
            parsed = import_to_store(raw, folder, preserve=True, cut_approval=approval)
            self.assertEqual(len(parsed['parts']), 2)
            job = document_job(parsed)
            docs = load_documents(job, folder)
            clean, meta = docs[parsed['documentId']]
            placements = []
            for part, p in zip(job['parts'], meta['pieces']):
                x, y = p['anchor']
                placements.append({'id':part['id'],'rotation':0,'x':x*MM,'y':(80-y)*MM})
                p['cutPaths'] = []  # Compare only printed paint at source positions.
            with patch('pdf_export_forms.MAX_PRUNED_PAGE_BYTES', 1), patch('pdf_piece_objects.MAX_SOURCE_BYTES', 1), \
                    patch('pdf_large_pieces.large_piece_forms', wraps=large_piece_forms) as select:
                out = export_pdf(job, {'width':160*MM,'usedLength':80*MM,'placements':placements}, docs)
                select.assert_called_once()
            self.assertTrue((rendered(raw) == rendered(out)).all())
