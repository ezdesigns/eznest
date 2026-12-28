"""Exercise cut-name choices on the same frozen batch, never a live shop."""
import io
import unittest
from pathlib import Path

from pypdf import PdfReader

import test_web_mvp
from test_mixed_cuts import mixed_fixture


class WebCutExportTests(unittest.TestCase):
    def test_cut_choices_no_auto_send_and_one_release(self):
        from playwright.sync_api import expect, sync_playwright
        fixture = test_web_mvp.WebMvpTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        with sync_playwright() as playwright:
            browser, page = fixture.open_page(playwright)
            try:
                requests = []
                page.on('request', lambda req: requests.append(req.url))
                page.select_option('#nesting-effort', '5')
                page.set_input_files('#file', {'name': 'Sample.pdf', 'mimeType': 'application/pdf',
                                               'buffer': mixed_fixture(generic=False, registration=False)})
                fixture.start_nesting(page)
                page.wait_for_function("() => !busy && current?.result", timeout=90000)
                page.evaluate("() => { $('hot-folder').value = 'Example'; }")
                page.click('#export')
                expect(page.locator('#save-format')).to_have_value('pdf')
                expect(page.locator('#save-cuts')).to_have_value('printer')
                expect(page.locator('#save-destination')).to_have_value('folder')
                note = page.locator('#save-cuts-note')
                for name in ('CutContour_Thru-cut', 'CutContour_Kiss-cut', 'ONYX'):
                    expect(note).to_contain_text(name)
                page.evaluate("() => { $('cut-preset').value='ln'; applyCutPreset(); }")
                expect(note).to_contain_text('LNThru-cut')
                expect(note).to_contain_text('LNKiss-cut')
                page.set_viewport_size({'width': 390, 'height': 720})
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                page.set_viewport_size({'width': 1280, 'height': 900})
                page.fill('#save-name', 'A'*100)
                page.select_option('#save-cuts', 'ink')
                expect(page.locator('#save-destination')).to_have_value('download')
                self.assertTrue(page.locator('#save-destination option[value=folder]').is_disabled())
                self.assertEqual(len(page.input_value('#save-name')), 100)
                self.assertTrue(page.input_value('#save-name').endswith(' - print only'))
                expect(note).to_contain_text('No cutter data')
                page.select_option('#save-format', 'pack')
                expect(page.locator('#save-cuts')).to_be_hidden()
                expect(note).to_contain_text('original cut names')
                self.assertEqual(page.input_value('#save-name'), 'A'*100)
                page.fill('#save-name', 'Test')
                page.select_option('#save-format', 'pdf')
                page.select_option('#save-cuts', 'ink')
                # A stale host might ignore the mode and return a combined PDF.
                page.route('**/api/print/**', lambda r: r.fulfill(
                    status=200, content_type='application/pdf', body=b'%PDF-1.7'), times=1)
                page.click('#confirm-send')
                expect(page.locator('#status')).to_contain_text('did not confirm', timeout=30000)
                expect(page.locator('#saved-heading')).to_be_hidden()
                page.route('**/api/print/**', lambda r: r.fulfill(
                    status=409, json={'error': 'Unverified cutter profile.'}), times=1)
                page.click('#confirm-send')
                expect(page.locator('#status')).to_contain_text('Unverified cutter profile.')
                with page.expect_download() as pending:
                    page.click('#confirm-send')
                item = pending.value
                self.assertEqual(item.suggested_filename, 'Test - print only.pdf')
                pdf = PdfReader(io.BytesIO(Path(item.path()).read_bytes()))
                self.assertNotIn(b'/EZCutLayer', pdf.pages[0].get_contents().get_data())
                page.click('#export')
                expect(page.locator('#save-cuts')).to_have_value('printer')
                expect(page.locator('#save-name')).to_have_value('Test')
                page.evaluate("() => { $('cut-preset').value='output'; applyCutPreset(); }")
                expect(note).to_contain_text('LNThru-cut')
                page.select_option('#save-destination', 'download')
                with page.expect_download() as printer:
                    page.click('#confirm-send')
                pdf = PdfReader(io.BytesIO(Path(printer.value.path()).read_bytes()))
                colors = pdf.pages[0]['/Resources']['/ColorSpace']
                self.assertEqual({str(colors[key][1]) for key in colors if key.startswith('/EZCut')},
                                 {'/LNThru-cut', '/LNKiss-cut'})
                page.click('#export')
                page.select_option('#save-destination', 'download')
                page.select_option('#save-cuts', 'original')
                with page.expect_download():
                    page.click('#confirm-send')
                self.assertEqual(sum(url.endswith('/api/release') for url in requests), 1)
                self.assertFalse(any('/api/export/save' in url for url in requests))
                self.assertTrue(any(url.endswith('?cutMode=ink') for url in requests))
                self.assertTrue(any(url.endswith('?cutMode=original') for url in requests))
            finally:
                browser.close()
