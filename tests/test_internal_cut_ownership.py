"""Internal cut intersections do not make the enclosing piece ambiguous."""
import tempfile
import unittest
import pypdfium2 as pdfium
from cut_mapping import defaults
from pdf_io import read_document,import_to_store,load_documents,export_pdf
from test_mixed_cuts import mixed_fixture
from test_pdf_production import document_job


def fixture(extra=''):
    return mixed_fixture(generic=False,registration=False,extra=extra)


def rendered(raw):
    with pdfium.PdfDocument(raw) as doc:
        page=doc[0]
        try:
            bitmap=page.render(scale=1)
            try:return bitmap.to_pil().tobytes()
            finally:bitmap.close()
        finally:page.close()


class InternalCutOwnershipTests(unittest.TestCase):
    def test_crossing_internal_cuts_keep_original_artwork_and_cut_geometry(self):
        raw=fixture('/Kiss CS 1 SCN 50 45 20 15 re S')
        reference,baseline=read_document(fixture(),cut_mapping=defaults(),prepare=True)
        clean,meta=read_document(raw,cut_mapping=defaults(),prepare=True)
        self.assertEqual(len(meta['pieces']),2)
        for before,piece in zip(baseline['pieces'],meta['pieces']):
            self.assertEqual(piece['cutCounts'],{'thru':1,'kiss':3,'contour':0})
            self.assertEqual(piece['bounds'],before['bounds'])
            for old,new in zip(before['cutPaths'],piece['cutPaths']):
                self.assertEqual(old['commands'],new['commands'])
                self.assertEqual(old['sourceSpot'],new['sourceSpot'])
                self.assertEqual(old['strokeStyle'],new['strokeStyle'])
        self.assertEqual(rendered(clean),rendered(reference))
        with tempfile.TemporaryDirectory() as folder:
            parsed=import_to_store(raw,folder,preserve=True,cut_mapping=defaults())
            job=document_job(parsed);docs=load_documents(job,folder)
            result={'width':130,'usedLength':70,'placements':[
                {'id':job['parts'][0]['id'],'x':2,'y':2,'rotation':0},
                {'id':job['parts'][1]['id'],'x':70,'y':2,'rotation':0}]}
            output=export_pdf(job,result,docs,cut_mapping=defaults())
            _,nested=read_document(output,cut_mapping=defaults())
            self.assertEqual(len(nested['pieces']),2)
            self.assertEqual(sum(p['cutCounts']['thru'] for p in nested['pieces']),2)
            self.assertEqual(sum(p['cutCounts']['kiss'] for p in nested['pieces']),6)

    def test_crossing_outer_pieces_and_conflicting_duplicates_still_reject(self):
        for extra,message in [('/Thru CS 1 SCN 100 80 50 40 re S','overlap'),
                              ('/Thru CS 1 SCN 40 40 20 15 re S','Duplicate'),
                              ('/Kiss CS 1 SCN 150 140 m 160 140 l S','unique piece owner')]:
            with self.subTest(extra=extra),self.assertRaisesRegex(ValueError,message):
                read_document(fixture(extra),cut_mapping=defaults(),prepare=True)


if __name__=='__main__':unittest.main()
