"""Public beta notifications do not weaken executable verification."""
import opt_out
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import shop_deploy
from test_shop_deploy import ScriptedOpener

def preview():
    tag='v1.0.0-rc.99'
    return {'tag_name':tag,'prerelease':True,'assets':[
        {'name':name,'browser_download_url':f'https://github.com/ezdesigns/eznest/releases/download/{tag}/{name}'}
        for name in ('eznest-setup.exe','eznest-setup.exe.sha256')]}

class LaunchUpdateTests(unittest.TestCase):
    def test_fresh_windows_defaults_and_existing_opt_out(self):
        with tempfile.TemporaryDirectory() as folder, patch('shop_deploy.sys.frozen',True,create=True), patch('shop_deploy.sys.platform','win32'), patch.dict(os.environ):
            os.environ.pop('EZ_NEST_UPDATES',None)
            self.assertTrue(shop_deploy.updates_allowed(folder))
            self.assertEqual(shop_deploy.load_shop(folder)['channel'],'test')
            data=Path(folder)/'shop.json'
            data.write_text(json.dumps({'updates':False,'channel':'stable','printer':'Saved printer'}))
            before=data.read_bytes()
            self.assertFalse(shop_deploy.updates_allowed(folder))
            self.assertEqual(shop_deploy.load_shop(folder)['channel'],'stable')
            self.assertEqual(before,data.read_bytes())
            shop_deploy.save_shop(folder,False,False,updates=True)
            os.environ['EZ_NEST_UPDATES']='0'
            self.assertFalse(shop_deploy.updates_allowed(folder))

    def test_preview_notice_never_downloads_or_stages_an_unsigned_executable(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ,{'EZ_NEST_UPDATES':'1'}), patch('shop_deploy.sys.platform','win32'):
            shop_deploy.save_shop(folder,False,False,updates=True,channel='test')
            pages={shop_deploy.RELEASE_API:json.dumps([preview()]).encode()}
            result=shop_deploy.peek_latest(folder,'1.0.0-rc.10',ScriptedOpener(pages))
            self.assertTrue(result['updateAvailable'])
            self.assertTrue(result['manualUpdate'])
            self.assertEqual(result['releaseUrl'],'https://github.com/ezdesigns/eznest/releases/tag/v1.0.0-rc.99')
            self.assertFalse((Path(folder)/'updates').exists())
            with self.assertRaisesRegex(ValueError,'no update manifest'):
                shop_deploy.pull_latest(folder,'1.0.0-rc.10',opener=ScriptedOpener(pages))

    def test_no_fallback_for_signed_tampered_foreign_or_stable_release(self):
        base=preview()
        for mutation in ('manifest','foreign','wrong-tag','stable','no-checksum','bad-tag'):
            release=copy.deepcopy(base)
            if mutation=='manifest':release['assets'].append({'name':'update-manifest.json'})
            if mutation=='foreign':release['assets'][0]['browser_download_url']='https://evil.example/eznest-setup.exe'
            if mutation=='wrong-tag':release['tag_name']='v1.0.0-rc.98'
            if mutation=='stable':release['prerelease']=False
            if mutation=='no-checksum':release['assets'].pop()
            if mutation=='bad-tag':release['tag_name']='../unexpected'
            with self.subTest(mutation=mutation):
                self.assertIsNone(shop_deploy.manual_preview_notice(release,'1.0.0','ezdesigns/eznest'))
        self.assertIsNone(shop_deploy.manual_preview_notice(base,'1.0.0','someone/mirror'))

    def test_browser_host_has_manual_link_and_designers_cannot_install(self):
        import test_web_mvp
        from playwright.sync_api import sync_playwright,expect
        helper=test_web_mvp.WebMvpTests();helper.setUp()
        try:
            with sync_playwright() as pw:
                browser,page=helper.open_page(pw)
                try:
                    info=shop_deploy.manual_preview_notice(preview(),'1.0.0-rc.10','ezdesigns/eznest')
                    info.update(localPC=True,managedSupported=False,portableSupported=False)
                    page.route('**/api/update*',lambda route: route.fulfill(json=info))
                    page.click('#settings-open')
                    page.evaluate('info => showUpdate(info)',info)
                    page.locator('#settings-updates').evaluate('el => el.open = true')
                    expect(page.locator('#update-release')).to_be_visible()
                    expect(page.locator('#update')).to_be_hidden()
                    expect(page.locator('#shop-update-action')).to_be_visible()
                    self.assertEqual(page.locator('#update-release').get_attribute('href'),info['releaseUrl'])
                    info['localPC']=False;page.evaluate('info => showUpdate(info)',info)
                    expect(page.locator('#update-release')).to_be_hidden()
                    expect(page.locator('#shop-update-action')).to_be_hidden()
                    expect(page.locator('#shop-update-message')).to_contain_text('host PC')
                finally:browser.close()
        finally:helper.tearDown()
