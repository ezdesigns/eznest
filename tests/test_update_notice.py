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
                manifest_version=None, signature=None, schema=False, sidecar=None,
                min_version=None, expires_at=None):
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
            payload, signed_version, ASSET, schema=schema, signature=signature,
            min_version=min_version, expires_at=expires_at)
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

    def test_signed_release_from_an_admin_or_github_app_is_offered(self):
        payload = b'MZ-admin'
        for login in ('ezdesigns', 'eznest-release[bot]'):
            with self.subTest(login=login):
                pages, manifest_url, sha_url, _document = self.release('2.0.0', payload, author=login)
                result, opener = self.peek(pages)
                self.assertTrue(result['updateAvailable'])
                self.assertIn(manifest_url, opener.urls)
                self.assertNotIn(sha_url, opener.urls)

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

    def test_new_windows_installs_check_for_signed_updates(self):
        script = (ROOT / 'installer' / 'eznest.iss').read_text(encoding='utf-8')
        chunk = script.split('function UpdatesFlag', 1)[1].split('function IsUpgrade', 1)[0]
        self.assertIn("Result := '1';", chunk)
        self.assertNotIn("Result := '0';", chunk)
        with tempfile.TemporaryDirectory() as folder, \
             patch('shop_deploy.sys.frozen', True, create=True), \
             patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ):
            os.environ.pop('EZ_NEST_UPDATES', None)
            self.assertTrue(shop_deploy.load_shop(folder)['updates'])
            self.assertTrue(shop_deploy.updates_allowed(folder))
            (Path(folder) / 'shop.json').write_text('{"updates": false}', encoding='utf-8')
            self.assertFalse(shop_deploy.load_shop(folder)['updates'])
            self.assertFalse(shop_deploy.updates_allowed(folder))
            shop_deploy.save_shop(folder, False, False, updates=True)
            self.assertTrue(shop_deploy.updates_allowed(folder))
            os.environ['EZ_NEST_UPDATES'] = '0'
            self.assertFalse(shop_deploy.updates_allowed(folder))
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(shop_deploy, 'portable_edition', return_value=True), patch.dict(os.environ):
            os.environ.pop('EZ_NEST_UPDATES', None)
            shop_deploy.save_shop(folder, False, False, updates=True)
            self.assertTrue(shop_deploy.updates_allowed(folder))
            os.environ['EZ_NEST_UPDATES'] = '0'
            self.assertFalse(shop_deploy.updates_allowed(folder))


    def test_network_error_and_non_json_feed_show_no_notice(self):
        from urllib.error import URLError

        class Down(RecordingOpener):
            def open(self, request, timeout=None):
                raise URLError('down')

        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}):
            result = shop_deploy.peek_latest(self.shop(), '1.0.0', Down({}))
        self.assertFalse(result['updateAvailable'])
        self.assertIn('reach', result['message'])
        pages = {shop_deploy.RELEASE_API: b'not-json'}
        result, _opener = self.peek(pages)
        self.assertFalse(result['updateAvailable'])
        self.assertIn('reach', result['message'])

    def test_expired_manifest_and_version_below_the_signed_minimum(self):
        payload = b'MZ-policy'
        expired, _manifest_url, _sha_url, _document = self.release(
            '2.0.0', payload, expires_at='2000-01-01T00:00:00Z')
        with self.assertLogs('eznest.update', level='WARNING') as logs:
            result, _opener = self.peek(expired)
        self.assertFalse(result['updateAvailable'])
        self.assertIn('expired', logs.output[0])
        low, _manifest_url, _sha_url, _document = self.release(
            '1.5.0', payload, min_version='2.0.0')
        with self.assertLogs('eznest.update', level='WARNING') as logs:
            result, _opener = self.peek(low, current='1.0.0')
        self.assertFalse(result['updateAvailable'])
        self.assertIn('below min_version', logs.output[0])

    def test_a_shop_below_min_version_is_offered_the_update(self):
        payload = b'MZ-revoke'
        pages, _manifest_url, _sha_url, _document = self.release('2.0.0', payload, min_version='1.5.0')
        result, _opener = self.peek(pages, current='1.0.0')
        self.assertTrue(result['updateAvailable'])
        self.assertTrue(result['required'])
        self.assertIn('required update', result['message'])
        self.assertEqual(result['latest'], '2.0.0')
        self.assertIsNone(update_manifest.remembered_minimum(self.root))
        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}), \
             patch('update_manifest.PUBLIC_KEY', update_manifest_support.PUBLIC):
            saved = shop_deploy.pull_latest(self.shop(), '1.0.0', opener=RecordingOpener(pages))
        self.assertTrue(saved['required'])
        self.assertTrue(saved['staged'])

    def test_a_shop_already_at_min_version_gets_a_normal_notice(self):
        pages, _manifest_url, _sha_url, _document = self.release('2.0.0', b'MZ-optional', min_version='1.5.0')
        result, _opener = self.peek(pages, current='1.5.0')
        self.assertTrue(result['updateAvailable'])
        self.assertFalse(result['required'])
        self.assertNotIn('required update', result['message'])

    def test_missing_floor_uses_the_installed_version_and_a_bad_floor_is_rejected(self):
        self.assertIsNone(update_manifest.remembered_minimum(self.root))
        self.assertFalse(update_manifest.below_remembered_minimum(self.root, '2.0.0', '1.0.0'))
        self.assertTrue(update_manifest.below_remembered_minimum(self.root, '1.0.0', '2.0.0'))
        pages, _manifest_url, _sha_url, _document = self.release('2.0.0', b'MZ-open-floor', min_version='1.0.0')
        offered, _opener = self.peek(pages, current='1.0.0')
        self.assertTrue(offered['updateAvailable'])
        self.assertFalse(offered['required'])
        shop = self.shop()
        (shop / 'updates').mkdir()
        for text in ('{', '[]', '{"minVersion": ""}'):
            (shop / 'updates' / 'minimum-version.json').write_text(text, encoding='utf-8')
            with self.subTest(text=text):
                with self.assertRaises(update_manifest.UpdateRejected):
                    update_manifest.remembered_minimum(shop)
        with self.assertLogs('eznest.update', level='WARNING') as logs:
            hidden, _opener = self.peek(pages, current='1.0.0')
        self.assertFalse(hidden['updateAvailable'])
        self.assertIn('floor unreadable', logs.output[0])

    def test_notice_does_not_block_a_later_signed_fix(self):
        payload = b'MZ-shown'
        pages, _manifest_url, _sha_url, _document = self.release('2.0.0', payload, min_version='2.0.0')
        result, _opener = self.peek(pages)
        self.assertTrue(result['updateAvailable'])
        self.assertIsNone(update_manifest.remembered_minimum(self.root))
        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}), \
             patch('update_manifest.PUBLIC_KEY', update_manifest_support.PUBLIC):
            saved = shop_deploy.pull_latest(self.shop(), '1.0.0', opener=RecordingOpener(pages))
        self.assertTrue(saved['staged'])
        self.assertIsNone(update_manifest.remembered_minimum(self.root))
        fix, _manifest_url, _sha_url, _document = self.release('1.5.0', b'MZ-fix', min_version='1.0.0')
        offered, _opener = self.peek(fix, current='1.0.0')
        self.assertTrue(offered['updateAvailable'])
        self.assertEqual(offered['latest'], '1.5.0')

    def test_floor_is_raised_only_after_a_successful_install(self):
        import installer_update
        payload = b'MZ-installed'
        manifest = update_manifest_support.stored_manifest(payload, '2.0.0', 'eznest-setup.exe', min_version='1.5.0')
        install = self.root / 'app'
        data = self.root / 'shop'
        install.mkdir()
        data.mkdir()
        shop_deploy.save_shop(data, False, False, updates=True)
        (install / 'version.json').write_text('{"version":"1.0.0"}', encoding='utf-8')
        (install / 'eznest.py').write_text('raise SystemExit(0)\n', encoding='utf-8')
        stub = (
            'import json, os, sys, time\n'
            'from pathlib import Path\n'
            'data = Path(os.environ["EZ_NEST_DATA"])\n'
            'if "--update-confirm" in sys.argv:\n'
            '    applying = json.loads((data / "updates" / "applying.json").read_text(encoding="utf-8"))\n'
            '    (data / "updates" / "healthy.json").write_text('
            'json.dumps({"version": applying["version"], "pid": os.getpid()}), encoding="utf-8")\n'
            'time.sleep(2)\n'
            'raise SystemExit(0)\n'
        )
        with patch('update_manifest.PUBLIC_KEY', update_manifest_support.PUBLIC):
            installer_update.stage_file(
                data, '2.0.0', hashlib.sha256(payload).hexdigest(), payload,
                'eznest-setup.exe', manifest=manifest)
            self.assertIsNone(update_manifest.remembered_minimum(data))

            def runner(setup, install_root, data_dir):
                self.assertEqual(setup.read_bytes(), payload)
                (install_root / 'version.json').write_text('{"version":"2.0.0"}', encoding='utf-8')
                (install_root / 'eznest.py').write_text(stub, encoding='utf-8')

            result = installer_update.apply_and_confirm(install, data, timeout=5, runner=runner)
        self.assertTrue(result['ok'])
        self.assertEqual(update_manifest.remembered_minimum(data), '1.5.0')
        older, _manifest_url, _sha_url, _document = self.release('1.2.0', b'MZ-old', min_version='1.0.0')
        opener = RecordingOpener(older)
        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}), \
             patch('update_manifest.PUBLIC_KEY', update_manifest_support.PUBLIC), \
             self.assertLogs('eznest.update', level='WARNING') as logs:
            refused = shop_deploy.peek_latest(data, '1.0.0', opener)
        self.assertFalse(refused['updateAvailable'])
        self.assertIn('replayed manifest', logs.output[0])
        installer_update.reap_left_running()

    def test_redirected_feed_still_requires_a_signature(self):
        payload = b'MZ-redirect'
        api = 'https://api.github.com/repos/other-org/nest/releases?per_page=5'
        version = '2.0.0'
        url = f'https://github.com/other-org/nest/releases/download/v{version}/{ASSET}'
        document = update_manifest_support.signed_document(payload, version, ASSET)
        manifest_url, entry = update_manifest_support.manifest_release_asset(url)
        pages = {
            api: json.dumps([{
                'tag_name': 'v' + version,
                'author': {'login': 'eznest-release[bot]'},
                'assets': [{'name': ASSET, 'browser_download_url': url}, entry],
            }]).encode(),
            url: payload,
            manifest_url: update_manifest_support.manifest_bytes(document),
        }
        opener = RecordingOpener(pages)
        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1', 'EZ_NEST_RELEASE_API': api}), \
             patch('update_manifest.PUBLIC_KEY', update_manifest_support.PUBLIC):
            result = shop_deploy.peek_latest(self.shop(), '1.0.0', opener)
        self.assertTrue(result['updateAvailable'])
        self.assertIn(api, opener.urls)
        (self.root / 'release-api').write_text(api + '\n', encoding='utf-8')
        unsigned = {api: json.dumps([{'tag_name': 'v9.0.0', 'author': {'login': 'github-actions[bot]'},
                                      'assets': [{'name': ASSET, 'browser_download_url': url}]}]).encode()}
        with patch('shop_deploy.sys.platform', 'win32'), patch.dict(os.environ, {'EZ_NEST_UPDATES': '1'}, clear=False):
            os.environ.pop('EZ_NEST_RELEASE_API', None)
            missed = shop_deploy.peek_latest(self.shop(), '1.0.0', RecordingOpener(unsigned))
        self.assertFalse(missed['updateAvailable'])

    def test_pending_without_a_manifest_is_ignored(self):
        import installer_update
        incoming = self.root / 'updates' / 'incoming'
        incoming.mkdir(parents=True)
        target = incoming / ASSET
        target.write_bytes(b'MZ')
        installer_update.write_json(self.root / 'updates' / 'pending.json', {
            'verified': True,
            'file': str(target),
            'sha256': hashlib.sha256(b'MZ').hexdigest(),
            'version': '2.0.0',
            'filename': ASSET,
        })
        self.assertIsNone(installer_update.pending_state(self.root))
        with self.assertRaisesRegex(ValueError, 'no update manifest'):
            installer_update.stage_file(self.root, '2.0.0', hashlib.sha256(b'MZ').hexdigest(), b'MZ', ASSET)


if __name__ == '__main__':
    unittest.main()
