"""Regression cases for equivalent Illustrator closed cuts, including reprints."""
import opt_out
import io
import tempfile
import unittest

from pypdf import PdfReader
from cut_mapping import defaults
from pdf_io import read_document, import_to_store, load_documents, export_pdf
from test_automatic_prepare import fixture
from test_mixed_cuts import mixed_fixture
from test_pdf_production import document_job

ART = '0 1 0 rg 16 16 88 68 re f /Contour CS 1 SCN '
RECT = '20 20 80 60 re S '
CURVE = '20 20 m 100 20 l 100 40 90 80 70 80 c 20 80 l h S '
REVERSE = '70 80 m 90 80 100 40 100 20 c 20 20 l 20 80 l h S '


class ReprintCuts(unittest.TestCase):
    def check_duplicate(self, first, second):
        original = fixture(ART + first, named=True)
        twice = fixture(ART + first + second, named=True)
        clean, baseline = read_document(original, cut_mapping=defaults(), prepare=True)
        actual, data = read_document(twice, cut_mapping=defaults(), prepare=True)
        self.assertEqual(data['preparedDuplicateCuts'], 1)
        self.assertEqual(len(data['pieces']), 1)
        self.assertEqual(data['pieces'][0]['cutPaths'], baseline['pieces'][0]['cutPaths'])
        self.assertEqual(data['pieces'][0]['bounds'], baseline['pieces'][0]['bounds'])
        def paints(raw):
            contents = PdfReader(io.BytesIO(raw)).pages[0].get_contents().operations
            return [(args,op) for args,op in contents if op in (b're', b'f', b'S')]
        self.assertEqual(paints(actual), paints(clean))

    def test_rectangle_shifted_reversed_or_explicitly_closed(self):
        for copy in ('100 80 m 20 80 l 20 20 l 100 20 l h S',
                     '20 80 m 100 80 l 100 20 l 20 20 l 20 80 l S',
                     '100 20 m 100 80 l 20 80 l 20 20 l 100 20 l h S',
                     '100 80 m 100 80 l 100 20 l 60 20 l 20 20 l 20 80 l h S'):
            with self.subTest(copy=copy):
                self.check_duplicate(RECT, copy)

    def test_reversed_curves_preserve_original_controls_and_ink(self):
        self.check_duplicate(CURVE, REVERSE)
        self.check_duplicate(REVERSE, CURVE)
        self.check_duplicate(CURVE, '70 80 m 20 80 l 20 20 l 100 20 l 100 40 90 80 70 80 c h S')

    def test_inner_cuts_across_placed_copies(self):
        extra = '/OC /Inner BDC q /Kiss CS 1 SCN 60 55 m 60 40 l 40 40 l 40 55 l h S Q EMC'
        _, data = read_document(mixed_fixture(extra=extra), cut_mapping=defaults(), prepare=True)
        self.assertEqual(data['preparedDuplicateCuts'], 2)
        self.assertEqual([p['cutCounts'] for p in data['pieces']], [{'thru':1,'kiss':2,'contour':0}]*2)

    def test_conflicts_keep_review(self):
        extra = '/OC /Outer BDC q /Thru CS 1 SCN 60 55 m 60 40 l 40 40 l 40 55 l h S Q EMC'
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            read_document(mixed_fixture(extra=extra), cut_mapping=defaults(), prepare=True)
        for second in ('/Contour CS 0.5 SCN 20 80 m 100 80 l 100 20 l 20 20 l h S',
                       '20 20 m 40 20.001 80 20.001 100 20 c 100 80 l 20 80 l h S'):
            with self.subTest(copy=second), self.assertRaisesRegex(ValueError, 'Duplicate'):
                read_document(fixture(ART + RECT + second, named=True), cut_mapping=defaults(), prepare=True)

    def duplicate_file(self):
        extra = '/OC /Outer BDC q /Thru CS 1 SCN 60 55 m 60 40 l 40 40 l 40 55 l h S Q EMC'
        return mixed_fixture(extra=extra, generic=False)

    def review(self, raw):
        from pdf_io import CutReviewRequired
        with self.assertRaisesRegex(CutReviewRequired, 'Duplicate') as caught:
            read_document(raw, cut_mapping=defaults(), prepare=True)
        r = caught.exception.review
        self.assertEqual(r['kind'], 'duplicate')
        self.assertEqual(r['count'], 2)
        self.assertEqual(len(r['pages'][0]['paths']), 2)
        self.assertTrue(r['pages'][0]['image'].startswith('data:image/png;base64,'))
        return dict(id=r['id'], sourceHash=r['sourceHash'], operation='thru')

    def test_resolve_only_coincident_cuts_in_working_copy(self):
        raw = self.duplicate_file()
        approval = self.review(raw)
        selected = {}
        with tempfile.TemporaryDirectory() as folder:
            for op in ('thru', 'kiss'):
                choice = dict(approval,operation=op)
                parsed = import_to_store(raw,folder,preserve=True,cut_mapping=defaults(),duplicate_approval=choice)
                doc_id = parsed['documentId']
                clean, meta = load_documents(document_job(parsed),folder)[doc_id]
                self.assertEqual(meta['reviewedDuplicateCuts'],choice)
                self.assertEqual(len(meta['pieces']),2)
                for piece in meta['pieces']:
                    self.assertEqual(piece['cutCounts']['thru'], 1 + (op=='thru'))
                    self.assertEqual(piece['cutCounts']['kiss'], 1 + (op=='kiss'))
                    kept = [p for p in piece['cutPaths'] if p['closed'] and p['operation']==op]
                    self.assertTrue(kept)
                    self.assertTrue(all(p['sourceSpot']==defaults()['outputs'][op]['spot'] for p in kept))
                selected[op] = (doc_id, PdfReader(io.BytesIO(clean)).pages[0].get_contents().get_data(),
                                [piece['bounds'] for piece in meta['pieces']])
            self.assertNotEqual(selected['thru'][0],selected['kiss'][0])
            self.assertEqual(selected['thru'][1:],selected['kiss'][1:])

    def test_review_rejects_wrong_file_rules_and_operation(self):
        raw = self.duplicate_file()
        approval = self.review(raw)
        changed = defaults()
        changed['genericOperation']='kiss'
        cases = [(raw,defaults(),dict(approval,operation='invalid')),
                 (raw,defaults(),dict(approval,sourceHash='0'*64)),
                 (raw,defaults(),dict(approval,id='0'*64)),
                 (raw,defaults(),dict(approval,excludedIds=[])),
                 (raw+b'\n',defaults(),approval),
                 (mixed_fixture(),defaults(),approval),
                 (raw,changed,approval)]
        for source,rules,choice in cases:
            with self.subTest(choice=choice),self.assertRaisesRegex(ValueError,'does not match'):
                read_document(source,cut_mapping=rules,prepare=True,duplicate_approval=choice)

    def test_export_retains_one_bezier_through_cut(self):
        with tempfile.TemporaryDirectory() as folder:
            parsed = import_to_store(fixture(ART + CURVE + REVERSE, named=True), folder,
                                     preserve=True, cut_mapping=defaults())
            self.assertEqual(len(parsed['parts']),1)
            job = document_job(parsed)
            docs = load_documents(job,folder)
            result = {'width':100,'usedLength':60,'placements':[
                {'id':job['parts'][0]['id'],'x':3,'y':3,'rotation':0}]}
            out = export_pdf(job,result,docs,cut_mapping=defaults())
            _,data = read_document(out,cut_mapping=defaults())
            self.assertEqual(data['preparedDuplicateCuts'],0)
            self.assertEqual(data['pieces'][0]['cutCounts'],{'thru':1,'kiss':0,'contour':0})
            cuts = data['pieces'][0]['cutPaths']
            self.assertEqual(cuts[0]['sourceSpot'],'CutContour_Thru-cut')
            self.assertEqual(sum(op=='c' for op,_ in cuts[0]['commands']),1)
