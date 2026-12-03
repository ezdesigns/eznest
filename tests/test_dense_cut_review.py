"""Detailed printed strokes must not exhaust the cut-review limit."""
import io
import unittest
from pypdf import PdfWriter, PdfReader
from pypdf.generic import DictionaryObject,NameObject,TextStringObject,DecodedStreamObject
from pdf_io import read_document,CutReviewRequired


def fixture(named=True, separate=False, outside=False, rotation=0):
    writer=PdfWriter();page=writer.add_blank_page(width=300,height=200)
    layer=writer._add_object(DictionaryObject({NameObject('/Type'):NameObject('/OCG'),NameObject('/Name'):TextStringObject('Thru-cut')}))
    page[NameObject('/Resources')]=DictionaryObject({NameObject('/Properties'):DictionaryObject({NameObject('/Cuts'):layer})})
    # Same color as the real cut: only geometric ownership disambiguates this
    # decoration. Put the named cut last to catch order-dependent handling.
    detail=b'170 30 2 2 re S\n' if outside else b'30 30 2 2 re S\n'
    content=b'1 0 0 RG\n'+detail*5002
    if separate:content+=b'160 20 80 80 re S\n'
    if named:content+=b'/OC /Cuts BDC 20 20 80 80 re S EMC\n'
    stream=DecodedStreamObject();stream.set_data(content)
    page[NameObject('/Contents')]=writer._add_object(stream.flate_encode())
    if rotation:page.rotate(rotation)
    out=io.BytesIO();writer.write(out);return out.getvalue()


class DenseCutReviewTests(unittest.TestCase):
    def test_many_printed_outlines_do_not_block_named_cut_or_disappear(self):
        raw=fixture()
        clean,meta=read_document(raw,prepare=True)
        self.assertEqual(sum(len(p['cutPaths']) for p in meta['pieces']),1)
        self.assertEqual(meta['pieces'][0]['cutCounts']['thru'],1)
        ops=PdfReader(io.BytesIO(clean)).pages[0].get_contents().operations
        self.assertEqual(sum(op==b'S' for _,op in ops),5002)

    def test_separate_outline_after_overflow_still_requires_review_and_stable_approval(self):
        for rotation in (0,90):
            raw=fixture(separate=True,rotation=rotation)
            with self.subTest(rotation=rotation),self.assertRaises(CutReviewRequired) as raised:
                read_document(raw,prepare=True)
            review=raised.exception.review
            self.assertEqual(review['count'],1)
            approval={k:review[k] for k in ('id','sourceHash')}
            approval.update(operation='thru',pages=[1])
            clean,meta=read_document(raw,prepare=True,cut_approval=approval)
            self.assertEqual(sum(len(p['cutPaths']) for p in meta['pieces']),2)
            ops=PdfReader(io.BytesIO(clean)).pages[0].get_contents().operations
            self.assertEqual(sum(op==b'S' for _,op in ops),5002)

    def test_truly_ambiguous_outlines_are_never_silently_discarded(self):
        with self.assertRaisesRegex(ValueError,'no recognized cut name'):
            read_document(fixture(named=False),prepare=True)
        with self.assertRaisesRegex(ValueError,'still need cut review'):
            read_document(fixture(outside=True),prepare=True)


if __name__=='__main__':unittest.main()
