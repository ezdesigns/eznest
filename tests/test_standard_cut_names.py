"""Standard cut aliases must recognize operations without changing production data."""
import io
import unittest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject
from cut_mapping import classify, defaults, validate
from pdf_io import read_document
from test_mixed_cuts import mixed_fixture
from test_pdf_cut_colors import exported


def short_spots(forms=False, thru='Thru-cut', kiss='Kiss-cut'):
    writer = PdfWriter(clone_from=io.BytesIO(mixed_fixture(forms=forms, layers=False, generic=False, registration=False)))
    resources = writer.pages[0]['/Resources']
    while '/XObject' in resources:
        resources = next(iter(resources['/XObject'].values())).get_object()['/Resources']
    resources['/ColorSpace']['/Thru'][1] = NameObject('/'+thru)
    resources['/ColorSpace']['/Kiss'][1] = NameObject('/'+kiss)
    out = io.BytesIO(); writer.write(out)
    return out.getvalue()


class StandardCutNameTests(unittest.TestCase):
    def test_exact_aliases_only_and_conflicts_still_reject(self):
        mapping=validate(defaults())
        for name in ('Thru-cut','thru-cut','LNThru-cut'):
            self.assertEqual(classify(mapping,name,[]),'thru')
        for name in ('Kiss-cut','kiss-cut','LNKiss-cut'):
            self.assertEqual(classify(mapping,name,[]),'kiss')
        for name in ('Thru-cut review','Kiss-cut unknown'):
            with self.assertRaisesRegex(ValueError,'Unmapped'):
                classify(mapping,name,[])
        with self.assertRaisesRegex(ValueError,'Conflicting'):
            classify(mapping,'Thru-cut',['Kiss-cut'])
        with self.assertRaisesRegex(ValueError,'Unspecified'):
            classify(mapping,'CutContour',[])

    def test_short_spot_names_import_and_export_with_original_art_and_cuts(self):
        for forms in (False,True):
            raw=short_spots(forms)
            original=bytes(raw)
            clean,meta=read_document(raw,cut_mapping=defaults())
            baseline_clean,baseline=read_document(mixed_fixture(forms=forms,layers=False,generic=False,registration=False),cut_mapping=defaults())
            self.assertEqual(len(meta['pieces']),2)
            for actual,expected in zip(meta['pieces'],baseline['pieces']):
                self.assertEqual(actual['cutCounts'],{'thru':1,'kiss':2,'contour':0})
                self.assertEqual(actual['points'],expected['points'])
                self.assertEqual([c['commands'] for c in actual['cutPaths']],[c['commands'] for c in expected['cutPaths']])
                self.assertEqual([c['sourceSpot'] for c in actual['cutPaths']],['Thru-cut','Kiss-cut','Kiss-cut'])
            result=exported({'doc':(clean,meta)})
            spaces={str(s[1]):s for s in result.pages[0]['/Resources']['/ColorSpace'].values()}
            self.assertEqual(set(spaces),{'/Thru-cut','/Kiss-cut'})
            for space in spaces.values():
                self.assertEqual(space[2],'/DeviceCMYK')
                self.assertEqual(list(space[3].get_object()['/C1']),[0,1,0,0])
            self.assertEqual(raw,original)

if __name__=='__main__':unittest.main()
