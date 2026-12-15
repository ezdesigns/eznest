import opt_out
import copy
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import sticker_library as library
from cut_mapping import defaults
from pdf_io import import_to_store, load_documents, export_pdf
from engine import part_polygon, validate_result
from nesting import fill_stickers, refine_fill, run, validate_request
from test_pdf_production import pdf_fixture, document_job
from test_fill import fixture
import test_fill
from sticker_compatibility import prepare as compatible_stickers


class StickerLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.alice = self.root / 'alice'; self.alice.mkdir()
        self.bob = self.root / 'bob'; self.bob.mkdir()
        mapping = defaults(); mapping['genericOperation'] = 'thru'
        self.data = import_to_store(pdf_fixture(), self.alice / 'documents', 0, cut_mapping=mapping, preserve=True)
        self.data['reviewed'] = True
        self.data['parts'] = self.data['parts'][:1]
        self.data['selectedPieceIds'] = [self.data['parts'][0]['pdfPieceId']]
        self.asset = library.stage(self.root, self.alice, self.data)['asset']
        self.payload = {'name': 'Shop logos', 'material': 'vinyl', 'maxPieces': 25, 'automatic': True,
                        'entries': [{'asset': self.asset, 'name': 'Logo', 'sets': 12, 'selected': True}]}

    def test_shared_mix_survives_restart_and_exports_identical_artwork(self):
        protected = self.root / 'inventory.sqlite3'; protected.write_bytes(b'untouched inventory')
        draft = self.bob / 'draft.json'; draft.write_bytes(b'untouched job')
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.alice / 'documents').iterdir()}
        saved = library.save(self.root, self.payload)
        self.assertEqual(library.read(self.root)['mixes'][0]['id'], saved['id'])
        loaded = library.load(self.root, self.bob, {'id':saved['id'], 'material':'vinyl', 'format':'pdf'})
        self.assertEqual(loaded['entries'][0]['data'], self.data)
        self.assertEqual(loaded['entries'][0]['sets'], 12)
        job = document_job(self.data)
        job['productionJobs'][0].update(role='fill', selectedPieceIds=self.data['selectedPieceIds'])
        part = job['parts'][0]; x0, y0, x1, y1 = part_polygon(part).bounds
        result = {'width':100, 'usedLength':y1-y0+4, 'placements':[{'id':part['id'], 'x':2-x0, 'y':2-y0, 'rotation':0}]}
        # Library copy must export byte-for-byte like the original import.
        self.assertEqual(export_pdf(job, result, load_documents(job, self.alice / 'documents')),
                         export_pdf(job, result, load_documents(job, self.bob / 'documents')))
        self.assertEqual(before, {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.alice / 'documents').iterdir()})
        self.assertEqual(protected.read_bytes(), b'untouched inventory')
        self.assertEqual(draft.read_bytes(), b'untouched job')

    def test_wrong_material_and_unowned_or_changed_geometry_rejected(self):
        saved = library.save(self.root, self.payload)
        for material, fmt in [('chrome','pdf'), ('vinyl','svg')]:
            with self.assertRaises(ValueError): library.load(self.root,self.bob,{'id':saved['id'],'material':material,'format':fmt})
        with self.assertRaises(ValueError): library.stage(self.root, self.bob, self.data)
        changed = copy.deepcopy(self.data); changed['parts'][0]['points'][0][0] += 1
        with self.assertRaises(ValueError): library.stage(self.root,self.alice,changed)
        self.assertEqual(library.read(self.root)['mixes'][0]['revision'], saved['revision'])

    def test_concurrent_edits_and_automatic_material_default(self):
        first = library.save(self.root,self.payload)
        second = library.save(self.root,{**self.payload,'name':'Another mix'})
        all_mixes = library.read(self.root)['mixes']
        self.assertFalse(next(m for m in all_mixes if m['id']==first['id'])['automatic'])
        with self.assertRaises(ValueError): library.save(self.root,{**self.payload,'id':first['id'],'revision':first['revision']})
        with self.assertRaises(ValueError): library.save(self.root,{**self.payload,'id':second['id'],'revision':'stale'})
        self.assertEqual(len(library.read(self.root)['mixes']),2)

    def test_invalid_limits_and_empty_selection_cannot_replace_mix(self):
        for value in [0, -1, 5001, True, 1.5]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                library.save(self.root,{**self.payload,'maxPieces':value})
        with self.assertRaises(ValueError):
            library.save(self.root,{**self.payload,'entries':[{**self.payload['entries'][0],'selected':False}]})
        self.assertEqual(library.read(self.root)['mixes'],[])

    def test_incompatible_optional_cut_color_is_reported_without_changing_main(self):
        from pypdf import PdfWriter
        from pypdf.generic import ArrayObject, NameObject, NumberObject
        writer = PdfWriter(clone_from=io.BytesIO(pdf_fixture()))
        tint = writer.pages[0]['/Resources']['/ColorSpace']['/Contour'][3].get_object()
        tint[NameObject('/C1')] = ArrayObject([NumberObject(n) for n in (1,0,0,0)])
        buffer = io.BytesIO(); writer.write(buffer)
        mapping = defaults(); mapping['genericOperation'] = 'thru'
        primary = import_to_store(pdf_fixture(),self.alice/'documents',0,cut_mapping=mapping,preserve=True)
        extra = import_to_store(buffer.getvalue(),self.alice/'documents',0,cut_mapping=mapping,preserve=True)
        job = document_job(primary)
        item = extra['parts'][0]
        part = {**item,'id':'extra:'+item['id'],'sourceJobId':'extra','perSet':1,'quantity':5}
        source = {'id':'extra','code':'B','name':'Different blue','sets':5,'partIds':[part['id']],
                  'materialId':'test','role':'fill','selectedPieceIds':[item['pdfPieceId']]}
        job['fillJobs'] = [{'source':source,'parts':[part],'maxSets':5}]
        job['documentSources']['extra'] = {'documentId':extra['documentId'],'reviewed':True,'bleedMm':0}
        complete = {**job,'productionJobs':job['productionJobs']+[source], 'parts':job['parts']+[part]}
        documents = load_documents(complete,self.alice/'documents')
        before = copy.deepcopy(job['parts'])
        compatible_stickers(job,documents)
        self.assertEqual(job['fillJobs'],[])
        self.assertEqual(job['parts'],before)
        self.assertIn('different color definitions',job['fillSkipped'][0]['reason'])
        payload = run(job)
        self.assertEqual(payload['result']['fillSummary'][0]['pieces'],0)
        export_pdf(job,payload['result'],load_documents(job,self.alice/'documents'))


class StickerMixNestingTests(unittest.TestCase):
    def test_refinement_keeps_excluded_sticker_reason(self):
        job, baseline = test_fill.FillTests().repack_fixture()
        resolved, result = fill_stickers(job,baseline,budget=.2)
        omitted = {'id':'omitted','name':'Other sticker','sets':0,'maxSets':5,'pieces':0,'reason':'Different colors'}
        result['fillSummary'].append(omitted)
        _, improved = refine_fill(job,resolved,result,budget=2)
        self.assertEqual(improved['fillSummary'][-1],omitted)
        self.assertEqual(improved['fillSummary'][0]['sets'],1)

    def mixed(self):
        job, baseline = fixture()
        second = copy.deepcopy(job['fillJobs'][0])
        second['source'].update(id='second',code='C',partIds=['second'])
        second['parts'][0].update(id='second',sourceJobId='second')
        job['fillJobs'].append(second)
        job['fillMaxPieces'] = 5
        return job, baseline

    def test_even_mix_caps_total_and_each_design_without_changing_main(self):
        job, baseline = self.mixed(); before = copy.deepcopy(job)
        resolved, result = fill_stickers(job,baseline)
        self.assertEqual([s['sets'] for s in result['fillSummary']], [3,2])
        self.assertEqual(result['placements'][0], baseline['placements'][0])
        self.assertEqual(result['usedLength'], baseline['usedLength'])
        self.assertEqual(job,before)
        validate_result(resolved,result)

    def test_sizes_that_do_not_fit_do_not_block_other_variants(self):
        job, baseline = self.mixed()
        job['fillJobs'][0]['parts'][0]['points'] = [[0,0],[200,0],[200,200],[0,200]]
        job['fillJobs'][1]['source']['sets'] = job['fillJobs'][1]['maxSets'] = 2
        _, result = fill_stickers(job,baseline)
        self.assertEqual([s['sets'] for s in result['fillSummary']], [0,2])
        self.assertEqual(result['usedLength'],baseline['usedLength'])

    def test_total_limit_applies_across_sections(self):
        job, _ = self.mixed()
        job['parts'][0]['quantity'] = job['productionJobs'][0]['sets'] = 2
        job['settings'].update(sheetLength=60,maxLength=None)
        result = run(job)
        self.assertTrue(result['ok'],result)
        self.assertEqual(sum(s['pieces'] for s in result['result']['fillSummary']),5)
        validate_result(result['job'],result['result'])

    def test_invalid_mix_cap_rejected(self):
        job, _ = self.mixed()
        for value in [0,-1,True,1.5,5001,'25']:
            job['fillMaxPieces'] = value
            with self.subTest(value=value), self.assertRaises(ValueError): validate_request(job)

    def test_joined_stickers_count_toward_total_as_actual_pieces(self):
        job, baseline = self.mixed()
        job['fillJobs'][0]['parts'][0]['sourcePieceCount'] = 3
        _, result = fill_stickers(job,baseline)
        self.assertEqual([s['sets'] for s in result['fillSummary']], [1,2])
        self.assertEqual(sum(s['pieces'] for s in result['fillSummary']),5)


if __name__ == '__main__': unittest.main()
