"""Download notices require a bot-published release and a signed manifest."""
import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import shop_deploy
import update_manifest
import update_manifest_support
from test_shop_deploy import ScriptedOpener

ROOT = Path(__file__).resolve().parents[1]
ASSET = 'eznest-setup.exe'


class RecordingOpener(ScriptedOpener):
    def __init__(self, pages):
        super().__init__(pages)
        self.urls = []

    def open(self, request, timeout=None):
        self.urls.append(request.full_url)
        return super().open(request, timeout)


class UpdateNoticeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def shop(self):
        shop_deploy.save_shop(self.root, False, False, updates=True, channel='stable')
        return self.root

    def release(self, version, payload, *, author='github-actions[bot]', manifest=True,
                manifest_version=None, signature=None, schema=False, sidecar=None):
        url = f'https://github.com/ezdesigns/eznest/releases/download/v{version}/{ASSET}'
        assets = [{'name': ASSET, 'browser_download_url': url}]
        pages = {url: payload}
        digest = hashlib.sha256(payload).hexdigest()
        side = digest if sidecar is None else sidecar
        sha_url = url + '.sha256'
        assets.append({'name': ASSET + '.sha256', 'browser_download_url': sha_url})
        pages[sha_url] = f'{side}  {ASSET}\n'.encode()
        signed_version = version if manifest_version is None else manifest_version
        document = update_manifest_support.signed_document(
            payload, signed_version, ASSET, schema=schema, signature=signature)
        manifest_url = None
        if manifest:
            manifest_url, entry = update_manifest_support.manifest_release_asset(url)
            assets.append(entry)
            pages[manifest_url] = update_manifest_support.manifest_bytes(document)
        pages[shop_deploy.RELEASE_API] = json.dumps([{
            'tag_name': 'v' + version,
            'author': {'login': author},
            'assets': assets,
        }]).encode()
        return pages, manifest_url, sha_url, document

    def peek(self, pages, current='1.0.0'):
        opener = RecordingOpener(pages)
        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}), \
             patch('update_manifest.PUBLIC_KEY', update_manifest_support.PUBLIC):
            result = shop_deploy.peek_latest(self.shop(), current, opener)
        return result, opener

    def test_valid_signed_manifest_shows_a_notice_and_ignores_the_sidecar(self):
        payload = b'MZ-signed-installer'
        pages, manifest_url, sha_url, document = self.release(
            '2.0.0', payload, sidecar='ab' * 32)
        result, opener = self.peek(pages)
        self.assertTrue(result['updateAvailable'])
        self.assertNotIn('manualUpdate', result)
        self.assertEqual(result['latest'], '2.0.0')
        self.assertIn(manifest_url, opener.urls)
        self.assertNotIn(sha_url, opener.urls)
        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}), \
             patch('update_manifest.PUBLIC_KEY', update_manifest_support.PUBLIC):
            saved = shop_deploy.pull_latest(self.shop(), '1.0.0', opener=RecordingOpener(pages))
        self.assertTrue(saved['staged'])
        self.assertEqual(Path(saved['path']).read_bytes(), payload)
        self.assertEqual(
            hashlib.sha256(payload).hexdigest(),
            document['manifest']['sha256'])

    def test_forged_signature_shows_no_notice(self):
        payload = b'MZ-forged'
        signature = update_manifest_support.signed_document(payload, '2.0.0', ASSET)['signature']
        forged = ('0' if signature[0] != '0' else '1') + signature[1:]
        pages, manifest_url, sha_url, _document = self.release('2.0.0', payload, signature=forged)
        with self.assertLogs('eznest.update', level='WARNING') as logs:
            result, opener = self.peek(pages)
        self.assertFalse(result['updateAvailable'])
        self.assertNotIn('manualUpdate', result)
        self.assertEqual(logs.output, ['WARNING:eznest.update:Update notice skipped: bad signature'])
        self.assertNotIn(signature, logs.output[0])
        self.assertIn(manifest_url, opener.urls)
        self.assertNotIn(sha_url, opener.urls)

    def test_wrong_key_shows_no_notice(self):
        payload = b'MZ-other-key'
        other = bytes(range(32))
        signed = update_manifest.sign_manifest(
            other, version='2.0.0', asset=ASSET,
            sha256=hashlib.sha256(payload).hexdigest(), schema_change=False)
        self.assertNotEqual(update_manifest.public_hex(other), update_manifest_support.PUBLIC)
        pages, _manifest_url, _sha_url, _document = self.release(
            '2.0.0', payload, signature=signed['signature'])
        with self.assertLogs('eznest.update', level='WARNING') as logs:
            result, _opener = self.peek(pages)
        self.assertFalse(result['updateAvailable'])
        self.assertEqual(logs.output, ['WARNING:eznest.update:Update notice skipped: bad signature'])

    def test_tag_mismatch_shows_no_notice(self):
        payload = b'MZ-wrong-tag'
        pages, _manifest_url, _sha_url, _document = self.release(
            '2.0.0', payload, manifest_version='9.0.0')
        with self.assertLogs('eznest.update', level='WARNING') as logs:
            result, _opener = self.peek(pages)
        self.assertFalse(result['updateAvailable'])
        self.assertIn('could not be checked', result['message'])
        self.assertEqual(logs.output, ['WARNING:eznest.update:Update notice skipped: tag mismatch'])

    def test_hash_mismatch_uses_the_signed_manifest_not_the_sidecar(self):
        original, tampered = b'MZ-real', b'MZ-tampered'
        pages, _manifest_url, sha_url, _document = self.release(
            '2.0.0', original, sidecar=hashlib.sha256(tampered).hexdigest())
        pages[f'https://github.com/ezdesigns/eznest/releases/download/v2.0.0/{ASSET}'] = tampered
        opener = RecordingOpener(pages)
        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}), \
             patch('update_manifest.PUBLIC_KEY', update_manifest_support.PUBLIC), \
             self.assertLogs('eznest.update', level='WARNING') as logs:
            with self.assertRaisesRegex(ValueError, 'checksum'):
                shop_deploy.pull_latest(self.shop(), '1.0.0', opener=opener)
        self.assertEqual(logs.output, ['WARNING:eznest.update:Update notice skipped: hash mismatch'])
        self.assertNotIn(sha_url, opener.urls)
        self.assertFalse(any(path.is_file() and path.read_bytes() == tampered for path in self.root.rglob('*')))

    def test_release_by_a_non_bot_author_does_not_fetch_the_manifest(self):
        payload = b'MZ-human'
        for login in ('ezdesigns', 'github-actions', '', None):
            with self.subTest(login=login):
                author = login if login is not None else 'github-actions[bot]'
                pages, manifest_url, sha_url, _document = self.release('2.0.0', payload, author=author)
                if login is None:
                    body = json.loads(pages[shop_deploy.RELEASE_API])
                    body[0].pop('author')
                    pages[shop_deploy.RELEASE_API] = json.dumps(body).encode()
                with self.assertLogs('eznest.update', level='WARNING') as logs:
                    result, opener = self.peek(pages)
                self.assertFalse(result['updateAvailable'])
                self.assertIsNone(result['error'])
                self.assertNotIn(manifest_url, opener.urls)
                self.assertNotIn(sha_url, opener.urls)
                self.assertEqual(
                    logs.output,
                    ['WARNING:eznest.update:Update notice skipped: release author is not github-actions[bot]'])
                again = RecordingOpener(pages)
                with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}), \
                     patch('update_manifest.PUBLIC_KEY', update_manifest_support.PUBLIC), \
                     self.assertRaises(update_manifest.UpdateRejected):
                    shop_deploy.pull_latest(self.shop(), '1.0.0', opener=again)
                self.assertNotIn(manifest_url, again.urls)

    def test_missing_manifest_shows_no_notice(self):
        payload = b'MZ-no-manifest'
        pages, manifest_url, sha_url, _document = self.release('2.0.0', payload, manifest=False)
        self.assertIsNone(manifest_url)
        with self.assertLogs('eznest.update', level='WARNING') as logs:
            result, opener = self.peek(pages)
        self.assertFalse(result['updateAvailable'])
        self.assertIn('no update manifest', result['message'])
        self.assertNotIn(sha_url, opener.urls)
        self.assertEqual(logs.output, ['WARNING:eznest.update:Update notice skipped: missing manifest'])
        self.assertFalse((self.root / 'updates').exists())

    def test_version_not_newer_shows_no_notice_and_skips_the_manifest(self):
        payload = b'MZ-current'
        pages, manifest_url, sha_url, _document = self.release('1.0.0', payload)
        with self.assertLogs('eznest.update', level='WARNING') as logs:
            result, opener = self.peek(pages, current='1.0.0')
        self.assertFalse(result['updateAvailable'])
        self.assertNotIn(manifest_url, opener.urls)
        self.assertNotIn(sha_url, opener.urls)
        self.assertEqual(logs.output, ['WARNING:eznest.update:Update notice skipped: version not newer'])

    def test_placeholder_public_key_rejects_a_real_test_signature(self):
        payload = b'MZ-placeholder'
        pages, _manifest_url, _sha_url, _document = self.release('2.0.0', payload)
        opener = RecordingOpener(pages)
        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}), \
             self.assertLogs('eznest.update', level='WARNING') as logs:
            result = shop_deploy.peek_latest(self.shop(), '1.0.0', opener)
        self.assertEqual(update_manifest.PUBLIC_KEY, 'PLACEHOLDER')
        self.assertFalse(result['updateAvailable'])
        self.assertEqual(logs.output, ['WARNING:eznest.update:Update notice skipped: bad signature'])

    def test_new_installs_default_update_notices_off(self):
        script = (ROOT / 'installer' / 'eznest.iss').read_text(encoding='utf-8')
        chunk = script.split('function UpdatesFlag', 1)[1].split('function IsUpgrade', 1)[0]
        self.assertIn("Result := '0';", chunk)
        self.assertNotIn("Result := '1';", chunk)
        self.assertIsNotNone(re.search(r"Result := '0';", chunk))
        with tempfile.TemporaryDirectory() as folder, \
             patch('shop_deploy.sys.frozen', True, create=True), \
             patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ):
            os.environ.pop('EZ_NEST_UPDATES', None)
            self.assertFalse(shop_deploy.load_shop(folder)['updates'])
            self.assertFalse(shop_deploy.updates_allowed(folder))
            shop_deploy.save_shop(folder, False, False, updates=True)
            self.assertFalse(shop_deploy.updates_allowed(folder))
            os.environ['EZ_NEST_UPDATES'] = '1'
            self.assertTrue(shop_deploy.updates_allowed(folder))
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(shop_deploy, 'portable_edition', return_value=True), patch.dict(os.environ):
            os.environ.pop('EZ_NEST_UPDATES', None)
            shop_deploy.save_shop(folder, False, False, updates=True)
            self.assertFalse(shop_deploy.updates_allowed(folder))


if __name__ == '__main__':
    unittest.main()
