"""Clipped print fills with cut-like names need independent, unique cut ownership."""
import copy,io,tempfile,unittest
from pypdf import PdfReader,PdfWriter
from pypdf.generic import NameObject,DecodedStreamObject
from cut_mapping import defaults
from pdf_io import read_document,import_to_store
from test_pdf_production import pdf_fixture


def fixture(cuts='20 20 80 60 re S',mask='15 15 90 70 re W n',spot='Thru-cut',extra=''):
    writer=PdfWriter(clone_from=io.BytesIO(pdf_fixture()))
    page=writer.pages[0];spaces=page['/Resources']['/ColorSpace']
    spaces['/Contour'][1]=NameObject('/CutContour_Thru-cut')
    fill=copy.deepcopy(spaces['/Contour']);fill[1]=NameObject('/'+spot)
    spaces[NameObject('/PrintBlue')]=fill
    stream=DecodedStreamObject();stream.set_data((f'q {mask} /PrintBlue cs .7 scn 0 0 300 200 re f Q '+extra+' /Contour CS 1 SCN .2 w '+cuts).encode())
    page[NameObject('/Contents')]=writer._add_object(stream)
    out=io.BytesIO();writer.write(out);return out.getvalue()


class ClippedCutSpotInkTests(unittest.TestCase):
    def test_fill_remains_original_ink_with_its_clip_tint_and_single_cut(self):
        raw=fixture(); original=bytes(raw)
        clean,meta=read_document(raw,cut_mapping=defaults(),prepare=True)
        self.assertEqual(len(meta['pieces']),1)
        self.assertEqual(meta['pieces'][0]['cutCounts']['thru'],1)
        self.assertEqual(meta['pieces'][0]['cutPaths'][0]['sourceSpot'],'CutContour_Thru-cut')
        page=PdfReader(io.BytesIO(clean)).pages[0]
        self.assertEqual(page['/Resources']['/ColorSpace']['/PrintBlue'][1],'/Thru-cut')
        operations=page.get_contents().operations
        self.assertEqual(sum(op==b'f' for _,op in operations),1)
        self.assertEqual(sum(op==b'W' for _,op in operations),1)
        self.assertIn(([.7],b'scn'),operations)
        self.assertEqual(raw,original)
        with tempfile.TemporaryDirectory() as folder:
            parsed=import_to_store(raw,folder,cut_mapping=defaults(),preserve=True)
            self.assertTrue(parsed['artworkPreserved'])
            self.assertEqual(len(parsed['parts']),1)
            self.assertTrue(any('cut-like spot names' in warning for warning in parsed['warnings']))

    def test_internal_cuts_stay_with_one_outer_owner(self):
        _,meta=read_document(fixture(cuts='20 20 80 60 re S 30 30 5 5 re S 40 40 m 50 45 l S'),cut_mapping=defaults(),prepare=True)
        self.assertEqual(len(meta['pieces']),1)
        self.assertEqual(meta['pieces'][0]['cutCounts']['thru'],3)

    def test_no_owner_multiple_owners_partial_cuts_and_same_spot_still_reject(self):
        for options in ({'cuts':''},{'cuts':'20 20 20 60 re S 60 20 20 60 re S'},
                        {'cuts':'10 20 80 60 re S'},{'mask':''},
                        {'spot':'CutContour_Thru-cut'},
                        {'cuts':'20 20 m 80 60 l S'}):
            with self.subTest(options=options),self.assertRaisesRegex(ValueError,'filled shapes'):
                read_document(fixture(**options),cut_mapping=defaults(),prepare=True)

    def test_strict_clients_still_require_stroked_cuts(self):
        with self.assertRaisesRegex(ValueError,'filled shapes'):
            read_document(fixture(),cut_mapping=defaults())

if __name__=='__main__':unittest.main()
