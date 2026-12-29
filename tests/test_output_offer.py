"""Local browser-only review of the optional OUTPUT waitlist handoff."""
import opt_out
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

import material_inventory
import server
import shop_members
import test_web_mvp
from test_material_inventory import values


class OutputOfferTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_web_mvp.WebMvpTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def test_one_time_host_preview_and_redacted_link(self):
        from playwright.sync_api import sync_playwright, expect
        for ident, unit, width, physical, stock in [
                ('private-a', 'in', '51.59', '54', '240'),
                ('private-b', 'mm', '508', '600', ''),
                ('private-c', 'cm', '71.12', '80', '99999'),
                ('private-d', 'in', '3', '4', '4')]:
            p = values(stock)
            p.update(unit=unit, width=width, roll=physical)
            p.update({'roll-length': '', 'preset-name': ident, 'cost': '23'})
            material_inventory.save(server.WORK, ident, p, 0)
        material_inventory.reserve(server.WORK, 'private-a', 'order1', 1828.8, 800, 'private')
        for name in ['First', 'Second', 'Removed']:
            code = shop_members.invite(server.WORK)['code']
            shop_members.join(server.WORK, code, name, 'test')
        members = shop_members.status(server.WORK, admin=True)['members']
        shop_members.revoke(server.WORK, next(m['id'] for m in members if m['name'] == 'Removed'))
        before = material_inventory.read(server.WORK)
        with patch.dict(os.environ, {'EZ_NEST_OUTPUT_UPLOADS': ''}), sync_playwright() as pw:
            browser = test_web_mvp.launch_browser(pw)
            try:
                context = browser.new_context(viewport={'width': 960, 'height': 760})
                visits = []
                def capture(route):
                    visits.append((route.request.url, route.request.headers.get('referer')))
                    route.fulfill(body='Test waitlist')
                context.route('https://output.jeezlabs.io/**', capture)
                page = context.new_page()
                page.goto(self.fixture.url())
                page.click('#shop-team-open')
                page.click('#team-offer-work')
                dialog = page.locator('#shop-team-dialog')
                send = dialog.get_by_role('button', name='Continue to OUTPUT')
                add = dialog.get_by_role('button', name='+ Add roll')
                expect(send).to_be_disabled()
                plain = dialog.get_by_role('link', name='Join without adding rolls')
                expect(plain).to_have_attribute('href', 'https://output.jeezlabs.io/waitlist?from=eznest-app')
                def choose(index, name, kind):
                    dialog.get_by_label(f'Roll {index}', exact=True).select_option(label=name)
                    dialog.get_by_label(f'Material type {index}', exact=True).select_option(kind)
                def payload():
                    with context.expect_page() as opened:
                        send.click()
                    tab = opened.value
                    tab.wait_for_load_state()
                    self.assertIsNone(tab.evaluate('window.opener'))
                    self.assertEqual(visits[-1], ('https://output.jeezlabs.io/waitlist?from=eznest-app', None))
                    fragment = urlsplit(tab.url).fragment
                    self.assertTrue(fragment.startswith('eznest='))
                    tab.close()
                    return json.loads(unquote(fragment.split('=', 1)[1]))
                choose(1, 'private-a', 'chrome')
                preview = dialog.locator('.team-offer-preview')
                expect(preview).to_contain_text('51.5 in printable · 10+ ft free')
                self.assertFalse(visits)
                expected = {'v': 1, 'rolls': [{'kind': 'chrome', 'width': 51.5, 'feet': 10}]}
                self.assertEqual(payload(), expected)
                add.click()
                expect(send).to_be_disabled()
                expect(add).to_be_disabled()
                expect(dialog.get_by_label('Roll 2', exact=True).locator('option', has_text='private-a')).to_be_disabled()
                choose(2, 'private-b', 'banner')
                add.click()
                choose(3, 'private-c', 'reflective')
                expect(add).to_be_hidden()
                dialog.get_by_label('Include linked member count (2–5)').check()
                expected['team'] = '2-5'
                expected['rolls'].extend([{'kind': 'banner', 'width': 20, 'feet': None},
                                          {'kind': 'reflective', 'width': 28, 'feet': 500}])
                self.assertEqual(payload(), expected)
                for width in (960, 320):
                    page.set_viewport_size({'width': width, 'height': 640})
                    self.assertTrue(dialog.evaluate('d => d.scrollWidth <= d.clientWidth'))
                    page.screenshot(path=str(test_web_mvp.SCREENSHOTS / f'offer-preview-{width}.png'))
                dialog.get_by_label('Remove roll 2').click()
                choose(2, 'private-d', 'paper')
                expect(preview).to_contain_text('Under 5 ft free')
                page.keyboard.press('Escape')
                page.click('#shop-team-open')
                page.click('#team-offer-work')
                expect(send).to_be_disabled()
                self.assertFalse(dialog.locator('input[type=checkbox]').is_checked())
                self.assertEqual(len(visits), 2)
                self.assertEqual(material_inventory.read(server.WORK), before)
                self.assertFalse(server.load_shop(server.WORK)['outputNetwork'])
            finally:
                browser.close()

    def test_waitlist_needs_no_stock_or_shop_details(self):
        from playwright.sync_api import sync_playwright, expect
        with patch.dict(os.environ, {'EZ_NEST_OUTPUT_UPLOADS': ''}), sync_playwright() as pw:
            browser = test_web_mvp.launch_browser(pw)
            try:
                page = browser.new_page()
                page.goto(self.fixture.url())
                page.click('#shop-team-open')
                page.click('#team-offer-work')
                link = page.get_by_role('link', name='Join without adding rolls')
                expect(link).to_have_attribute('href', 'https://output.jeezlabs.io/waitlist?from=eznest-app')
                expect(link).to_have_attribute('rel', 'noopener noreferrer')
                expect(link).to_have_attribute('referrerpolicy', 'no-referrer')
                self.assertFalse(server.load_shop(server.WORK)['outputNetwork'])
            finally:
                browser.close()

    def test_not_available_on_other_computers_or_when_output_is_off(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as pw:
            browser = test_web_mvp.launch_browser(pw)
            try:
                for local, setting in ((True, '0'), (False, '')):
                    with patch.dict(os.environ, {'EZ_NEST_OUTPUT_UPLOADS': setting}):
                        page = browser.new_page()
                        if not local:
                            def remote(route):
                                reply = route.fetch().json()
                                reply.update(localPC=False, authenticated=True)
                                route.fulfill(json=reply)
                            page.route('**/api/session', remote)
                        page.goto(self.fixture.url())
                        page.click('#shop-team-open')
                        expect(page.locator('#shop-team-dialog')).to_contain_text('People')
                        expect(page.locator('#team-offer-work')).to_have_count(0)
                        page.close()
            finally:
                browser.close()
