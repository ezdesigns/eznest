"""Release policy and draft publication boundaries."""
import copy
import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tools import auto_release as release
from tools import macos_release as mac
import update_manifest
import update_manifest_support

COMMIT = 'a' * 40
OTHER = 'b' * 40
VERSION = '1.0.0-rc.6'
TAG = 'v' + VERSION


def event():
    return {'repository': {'full_name': release.REPO}, 'workflow_run': {
        'head_repository': {'full_name': release.REPO}, 'event': 'push', 'head_branch': 'main',
        'path': '.github/workflows/test.yml', 'head_sha': COMMIT,
        'status': 'completed', 'conclusion': 'success'}}


class FakeGitHub:
    def __init__(self):
        self.tip = COMMIT
        self.rows = []
        self.tag = None
        self.assets = []
        self.writes = []
        self.corrupt_upload = False
        self.fail_upload = None

    def releases(self):
        return iter(self.rows)

    def tag_commit(self, _tag):
        return self.tag

    def request(self, method, path, data=None, **_kwargs):
        if method == 'GET' and path.endswith('git/ref/heads/main'):
            return {'object': {'sha': self.tip}}
        if method == 'GET' and '/compare/' in path:
            return {'status': getattr(self, 'compare_status', 'ahead')}
        if method == 'GET' and '/assets?' in path:
            return copy.deepcopy(self.assets)
        if method == 'GET' and path.endswith('/releases/7'):
            return copy.deepcopy(self.rows[0])
        self.writes.append((method, path, data))
        if method == 'POST':
            row = {**data, 'id': 7}
            self.rows.append(row)
            return row
        if method == 'PATCH':
            self.rows[0].update(data)
            return self.rows[0]
        raise AssertionError((method, path))

    def upload(self, _tag, path):
        if path.name == self.fail_upload:
            raise release.ReleaseError('Fixture upload interruption')
        body = Path(path).read_bytes()
        self.assets.append({'name': path.name, 'id': len(self.assets) + 1,
                            'body': body, 'digest': 'sha256:' +
                            ('0' * 64 if self.corrupt_upload else release.digest(path))})

    def asset_bytes(self, asset):
        return asset['body']


class WindowsPreviewPolicyTests(unittest.TestCase):
    def test_every_release_including_release_candidates_requires_signing(self):
        for version in ('1.0.0-rc.8', '1.0.0-rc.9', '1.0.0-rc.10', '1.0.0-rc.11', '1.0.0-rc.12',
                        '1.0.0-rc.13', '1.0.0-rc.100', '1.0.0', '1.0.1', '2.0.0-beta.1'):
            with self.subTest(version=version), patch.object(release, 'unsigned_preview_enabled', return_value=False):
                state = release.plan(FakeGitHub(), event(), version)
                self.assertTrue(state['windows_require_signed'])
                self.assertTrue(state['should_release'])

    def test_unsigned_preview_flag_selects_the_existing_unsigned_windows_path(self):
        with patch.object(release, 'unsigned_preview_enabled', return_value=True):
            state = release.plan(FakeGitHub(), event(), '1.0.0-rc.12')
        self.assertFalse(state['windows_require_signed'])
        self.assertTrue(state['should_release'])
        self.assertTrue(release.unsigned_preview_enabled({
            'app': 'eznest', 'version': '1.0.0-rc.12', 'windowsUnsignedPreview': True}))
        self.assertFalse(release.unsigned_preview_enabled({
            'app': 'eznest', 'version': '1.0.0-rc.12', 'windowsUnsignedPreview': 'true'}))
        self.assertFalse(release.unsigned_preview_enabled({'app': 'eznest', 'version': '1.0.0-rc.12'}))

    def test_unsigned_release_candidate_is_rejected_before_upload(self):
        api = FakeGitHub()
        payload = event()
        with patch.object(release, 'plan', return_value={
            'should_release': True, 'sha': COMMIT, 'version': '1.0.0-rc.12', 'tag': 'v1.0.0-rc.12',
            'windows_require_signed': False, 'reason': 'New version, checked main commit.'}), \
             patch.object(release, 'unsigned_preview_enabled', return_value=False):
            with self.assertRaises(release.ReleaseError):
                release.publish(api, payload, '1.0.0-rc.12', Path('.'), upload=api.upload)
        self.assertEqual(api.writes, [])

    def test_missing_policy_output_cannot_disable_release_signing(self):
        workflow = (release.ROOT / '.github/workflows/auto-release.yml').read_text(encoding='utf-8')
        self.assertIn("require_signed: ${{ needs.plan.outputs.windows_require_signed != 'false' }}", workflow)
        windows = (release.ROOT / '.github/workflows/windows-installer.yml').read_text(encoding='utf-8')
        self.assertIn("inputs.require_signed == true || startsWith(github.ref, 'refs/tags/v')", windows)
        self.assertIn('EZNEST_SIGNING_PUBLISHER', windows)
        self.assertIn('does not match the pinned publisher', windows)
        self.assertIn('HashAlgorithmName', windows)
        self.assertIn('sha256', windows)

    def test_unsigned_installer_bytes_are_refused_without_a_publisher_tool(self):
        with self.assertRaisesRegex(release.ReleaseError, 'not signed'):
            release.authenticode_publisher(b'synthetic windows package')


def artifacts(root):
    win, apple = root / 'windows', root / 'macos'
    win.mkdir(); apple.mkdir()
    exe, pkg = win / 'eznest-setup.exe', apple / f'eznest-shop-arm64-{VERSION}.pkg'
    exe.write_bytes(b'synthetic windows package'); pkg.write_bytes(b'synthetic mac package')
    for path in (exe, pkg):
        path.with_name(path.name + '.sha256').write_text(release.digest(path) + '  ' + path.name + '\n')
    win_receipt = dict(version=VERSION, commit=COMMIT, sha256=release.digest(exe), windowsSigned=True)
    mac_receipt = dict(version=VERSION, commit=COMMIT, sha256=release.digest(pkg), architecture='arm64',
                       applicationNotarized=True, packageNotarized=True, packageSigned=True,
                       installed=True, offlineFileFlows=True, restartPersistence=True, cleanup=True)
    (win / 'BUILD.json').write_text(json.dumps(win_receipt))
    (win / 'manifest.json').write_text(json.dumps({**win_receipt, 'filename': exe.name}))
    (apple / 'MACOS-RELEASE.json').write_text(json.dumps(mac_receipt))


class ReleasePolicyTests(unittest.TestCase):
    def test_only_successful_same_repo_main_push_can_release(self):
        for field, value in [('event','pull_request'), ('head_branch','feature'),
                             ('conclusion','failure'), ('status','in_progress'),
                             ('path','.github/workflows/other.yml'), ('head_sha','main; echo bad')]:
            payload = event(); payload['workflow_run'][field] = value
            with self.subTest(field=field), self.assertRaises(release.ReleaseError):
                release.plan(FakeGitHub(), payload, VERSION)
        payload = event(); payload['workflow_run']['head_repository']['full_name'] = 'attacker/fork'
        with self.assertRaises(release.ReleaseError): release.trusted_run(payload)

    def test_stale_ci_does_not_build_or_publish(self):
        api = FakeGitHub(); api.tip = OTHER
        self.assertFalse(release.plan(api, event(), VERSION)['should_release'])
        self.assertEqual(api.writes, [])

    def test_existing_public_version_and_used_tag_are_not_overwritten(self):
        for row, tag in [([{'tag_name':TAG,'draft':False}], COMMIT), ([], OTHER)]:
            api = FakeGitHub(); api.rows = row; api.tag = tag
            self.assertFalse(release.plan(api, event(), VERSION)['should_release'])
            self.assertEqual(api.writes, [])

    def test_version_must_be_supported_and_strictly_newer(self):
        api = FakeGitHub(); api.rows = [{'tag_name':'v1.0.0','draft':False}]
        with self.assertRaises(release.ReleaseError): release.plan(api, event(), VERSION)
        for version in ('1.0.0; echo bad','../v1','1.0.0-rc.6\nother=1','1.0'):
            with self.subTest(version=version), self.assertRaises(ValueError):
                release.plan(FakeGitHub(), event(), version)

    def test_draft_for_another_commit_is_preserved(self):
        api = FakeGitHub(); api.rows = [{'tag_name':TAG,'draft':True,'target_commitish':OTHER}]
        with self.assertRaises(release.ReleaseError): release.plan(api, event(), VERSION)
        self.assertEqual(api.writes, [])

    def test_new_version_and_matching_draft_are_releasable(self):
        api = FakeGitHub()
        self.assertTrue(release.plan(api, event(), VERSION)['should_release'])
        api.rows = [{'tag_name':TAG,'draft':True,'target_commitish':COMMIT}]
        self.assertTrue(release.plan(api, event(), VERSION)['should_release'])


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        artifacts(self.root)
        self.api = FakeGitHub()
        self.publisher_subject = 'CN=EZ Designs, O=EZ Designs'
        self.publisher_thumb = 'ab' * 20
        self.publisher = patch.dict(os.environ, {
            'EZNEST_SIGNING_PUBLISHER':
            f'thumbprint={self.publisher_thumb};subject={self.publisher_subject}',
        })
        self.publisher.start()
        self.authenticode = patch.object(
            release, 'authenticode_publisher',
            return_value=(self.publisher_subject, self.publisher_thumb))
        self.authenticode.start()
        self.signed_policy = patch.object(release, 'unsigned_preview_enabled', return_value=False)
        self.signed_policy.start()
        self.addCleanup(self.publisher.stop)
        self.addCleanup(self.authenticode.stop)
        self.addCleanup(self.signed_policy.stop)

    def tearDown(self): self.temp.cleanup()

    def publish(self):
        return release.publish(self.api, event(), VERSION, self.root, upload=self.api.upload)

    @property
    def _public(self):
        return update_manifest_support.PUBLIC

    def _attach_signed_manifest(self):
        exe = self.root / 'windows' / 'eznest-setup.exe'
        document = update_manifest.sign_manifest(
            update_manifest_support.SEED, version=VERSION, asset=exe.name,
            sha256=release.digest(exe), schema_change=False)
        path = self.root / 'update-manifest.json'
        path.write_text(json.dumps(document), encoding='utf-8')
        self.api.upload(VERSION, path)

    def test_both_platforms_are_verified_before_first_remote_write(self):
        pin = self.root / 'macos/MACOS-RELEASE.json'
        row = json.loads(pin.read_text(encoding="utf-8")); row['packageNotarized'] = False; pin.write_text(json.dumps(row))
        with self.assertRaises(release.ReleaseError): self.publish()
        self.assertEqual(self.api.writes, [])

    def test_source_version_checksum_and_cleanup_must_match(self):
        pin = self.root / 'macos/MACOS-RELEASE.json'
        original = json.loads(pin.read_text(encoding="utf-8"))
        for key, value in [('commit',OTHER),('version','0.1.0'),('sha256','0'*64),('cleanup',False)]:
            pin.write_text(json.dumps({**original,key:value}))
            with self.subTest(key=key), self.assertRaises(release.ReleaseError): self.publish()
            self.assertEqual(self.api.writes, [])
        pin.write_text(json.dumps(original))
        (self.root / 'windows/eznest-setup.exe.sha256').write_text('wrong checksum')
        with self.assertRaises(release.ReleaseError): self.publish()
        self.assertEqual(self.api.writes, [])

    def test_draft_then_all_checked_assets_then_publish(self):
        waiting = self.publish()
        self.assertFalse(waiting['should_release'])
        self.assertIn('signed update manifest', waiting['reason'])
        self.assertEqual([w[0] for w in self.api.writes], ['POST'])
        self.assertTrue(self.api.writes[0][2]['draft'])
        self.assertEqual(self.api.writes[0][2]['target_commitish'], COMMIT)
        self.assertEqual(len(self.api.assets), 7)
        self.assertTrue((self.root / 'update-manifest-unsigned.json').is_file())
        self.assertTrue(self.api.rows[0]['draft'])
        self._attach_signed_manifest()
        with patch('update_manifest.PUBLIC_KEY', self._public):
            published = self.publish()
        self.assertTrue(published['should_release'])
        self.assertEqual(self.api.writes[-1][0], 'PATCH')
        self.assertFalse(self.api.writes[-1][2]['draft'])
        self.assertFalse(self.api.rows[0]['draft'])

    def test_failed_upload_stays_draft_and_missing_identical_assets_resume(self):
        self.api.fail_upload = 'BUILD.json'
        with self.assertRaises(release.ReleaseError): self.publish()
        self.assertTrue(self.api.rows[0]['draft'])
        self.assertFalse(any(w[0]=='PATCH' for w in self.api.writes))
        self.api.fail_upload = None
        waiting = self.publish()
        self.assertFalse(waiting['should_release'])
        self.assertTrue(self.api.rows[0]['draft'])
        self.assertEqual(len({a['name'] for a in self.api.assets}), 7)
        self._attach_signed_manifest()
        with patch('update_manifest.PUBLIC_KEY', self._public):
            self.publish()
        self.assertFalse(self.api.rows[0]['draft'])
        self.assertEqual(len({a['name'] for a in self.api.assets}), 8)

    def test_different_existing_asset_is_not_replaced(self):
        self.api.rows = [{'tag_name':TAG,'target_commitish':COMMIT,'draft':True,'id':7}]
        self.api.assets = [{'name':'eznest-setup.exe','digest':'sha256:'+'0'*64}]
        with self.assertRaises(release.ReleaseError): self.publish()
        self.assertEqual(self.api.writes,[])

    def test_resume_uses_an_existing_tag_and_does_not_create_one(self):
        with self.assertRaisesRegex(release.ReleaseError, 'does not exist'):
            release.resume(self.api, TAG)
        self.assertEqual(self.api.writes, [])
        self.api.tag = COMMIT
        self.api.rows = [{'tag_name': TAG, 'target_commitish': COMMIT, 'draft': True, 'id': 7}]
        exe = self.root / 'windows' / 'eznest-setup.exe'
        self.api.assets = [{'name': 'eznest-setup.exe', 'id': 1, 'body': exe.read_bytes(),
                            'digest': 'sha256:' + release.digest(exe)}]
        self._attach_signed_manifest()
        with patch('update_manifest.PUBLIC_KEY', self._public), self.assertRaisesRegex(release.ReleaseError, 'BUILD.json'):
            release.resume(self.api, TAG)
        self.assertEqual(self.api.writes, [])
        pin = json.dumps({
            'version': VERSION, 'commit': COMMIT, 'sha256': release.digest(exe),
            'windowsSigned': True,
        }).encode()
        self.api.assets.append({'name': 'BUILD.json', 'id': 3, 'body': pin})
        with patch('update_manifest.PUBLIC_KEY', self._public), \
             patch.object(release, 'authenticode_publisher',
                          side_effect=release.ReleaseError('The Windows installer is not signed. The draft was preserved.')), \
             self.assertRaisesRegex(release.ReleaseError, 'not signed'):
            release.resume(self.api, TAG)
        self.assertEqual(self.api.writes, [])
        with patch('update_manifest.PUBLIC_KEY', self._public):
            state = release.resume(self.api, TAG)
        self.assertTrue(state['should_release'])
        self.assertEqual([item[0] for item in self.api.writes], ['PATCH'])
        self.assertFalse(self.api.rows[0]['draft'])

    def test_resume_stays_on_main_and_checks_the_build_pin(self):
        self.api.tag = COMMIT
        with patch.dict(os.environ, {
            'GITHUB_ACTIONS': 'true',
            'GITHUB_EVENT_NAME': 'workflow_dispatch',
            'GITHUB_REF': 'refs/heads/feature',
        }), patch('sys.argv', ['auto_release.py', 'resume', '--tag', TAG]):
            with self.assertRaisesRegex(release.ReleaseError, 'main'):
                release.main()
        self.assertEqual(self.api.writes, [])
        self.api.tip = OTHER
        self.api.compare_status = 'diverged'
        with patch.dict(os.environ, {'GITHUB_ACTIONS': 'true', 'GITHUB_REF': 'refs/heads/main'}):
            with self.assertRaisesRegex(release.ReleaseError, 'not on main'):
                release.resume(self.api, TAG)
        self.assertEqual(self.api.writes, [])
        self.api.compare_status = 'ahead'
        exe = self.root / 'windows' / 'eznest-setup.exe'
        self.api.rows = [{'tag_name': TAG, 'target_commitish': COMMIT, 'draft': True, 'id': 7}]
        pin = json.dumps({'version': VERSION, 'commit': OTHER, 'sha256': release.digest(exe)}).encode()
        self.api.assets = [
            {'name': 'eznest-setup.exe', 'id': 1, 'body': exe.read_bytes(), 'digest': 'sha256:' + release.digest(exe)},
            {'name': 'BUILD.json', 'id': 3, 'body': pin},
        ]
        self._attach_signed_manifest()
        with patch.dict(os.environ, {'GITHUB_ACTIONS': 'true', 'GITHUB_REF': 'refs/heads/main'}), \
             patch('update_manifest.PUBLIC_KEY', self._public), \
             self.assertRaisesRegex(release.ReleaseError, 'BUILD.json'):
            release.resume(self.api, TAG)
        self.assertEqual(self.api.writes, [])

    def test_preview_publish_without_the_pinned_signature_is_refused(self):
        pin = self.root / 'windows' / 'BUILD.json'
        for recorded in (None, False, True):
            receipt = json.loads(pin.read_text(encoding='utf-8'))
            receipt.pop('windowsSigned', None)
            if recorded is not None:
                receipt['windowsSigned'] = recorded
            pin.write_text(json.dumps(receipt), encoding='utf-8')
            self.api.writes.clear()
            with self.subTest(recorded=recorded), \
                 patch.object(release, 'authenticode_publisher', side_effect=release.ReleaseError(
                     'The Windows installer is not signed. The draft was preserved.')), \
                 self.assertRaisesRegex(release.ReleaseError, 'not signed'):
                release.publish(self.api, event(), '1.0.0-rc.12', self.root, upload=self.api.upload)
            self.assertEqual(self.api.writes, [])

    def test_unsigned_preview_builds_a_draft_and_does_not_publish(self):
        pin = self.root / 'windows' / 'BUILD.json'
        receipt = json.loads(pin.read_text(encoding='utf-8'))
        receipt.pop('windowsSigned', None)
        pin.write_text(json.dumps(receipt), encoding='utf-8')
        with patch.object(release, 'unsigned_preview_enabled', return_value=True), \
             patch.object(release, 'plan', return_value={
                 'should_release': True, 'sha': COMMIT, 'version': VERSION, 'tag': TAG,
                 'windows_require_signed': False, 'reason': 'New version, checked main commit.'}):
            waiting = release.publish(self.api, event(), VERSION, self.root, upload=self.api.upload)
        self.assertFalse(waiting['should_release'])
        self.assertIn('does not publish', waiting['reason'])
        self.assertEqual([w[0] for w in self.api.writes], ['POST'])
        self.assertTrue(self.api.rows[0]['draft'])
        self.assertIn('Windows protected your PC', self.api.rows[0]['body'])
        self.assertEqual(len(self.api.assets), 7)

    def test_unsigned_preview_refuses_a_signed_or_claimed_signed_installer(self):
        with patch.object(release, 'unsigned_preview_enabled', return_value=True), \
             patch.object(release, 'plan', return_value={
                 'should_release': True, 'sha': COMMIT, 'version': VERSION, 'tag': TAG,
                 'windows_require_signed': False, 'reason': 'New version, checked main commit.'}):
            with self.assertRaisesRegex(release.ReleaseError, 'cannot claim a signed installer'):
                release.publish(self.api, event(), VERSION, self.root, upload=self.api.upload)
            self.assertEqual(self.api.writes, [])
            pin = self.root / 'windows' / 'BUILD.json'
            receipt = json.loads(pin.read_text(encoding='utf-8'))
            receipt.pop('windowsSigned', None)
            pin.write_text(json.dumps(receipt), encoding='utf-8')
            signed = self.root / 'windows' / 'eznest-setup.exe'
            payload = bytearray(b'MZ' + b'\0' * 0x200)
            payload[0x3C:0x40] = (0x40).to_bytes(4, 'little')
            payload[0x40:0x44] = b'PE\0\0'
            payload[0x40 + 24:0x40 + 26] = (0x10B).to_bytes(2, 'little')
            cert = 0x40 + 24 + 96 + 4 * 8
            payload[cert:cert + 4] = (0x80).to_bytes(4, 'little')
            payload[cert + 4:cert + 8] = (16).to_bytes(4, 'little')
            signed.write_bytes(payload)
            (self.root / 'windows' / 'eznest-setup.exe.sha256').write_text(
                release.digest(signed) + '  eznest-setup.exe\n')
            receipt['sha256'] = release.digest(signed)
            pin.write_text(json.dumps(receipt), encoding='utf-8')
            (self.root / 'windows' / 'manifest.json').write_text(json.dumps({
                **receipt, 'filename': 'eznest-setup.exe'}), encoding='utf-8')
            with self.assertRaisesRegex(release.ReleaseError, 'cannot publish a signed installer'):
                release.publish(self.api, event(), VERSION, self.root, upload=self.api.upload)
            self.assertEqual(self.api.writes, [])

    def test_an_edited_build_pin_cannot_stand_in_for_the_publisher(self):
        pin = self.root / 'windows' / 'BUILD.json'
        receipt = json.loads(pin.read_text(encoding='utf-8'))
        receipt['windowsSigned'] = True
        pin.write_text(json.dumps(receipt), encoding='utf-8')
        with patch.object(release, 'authenticode_publisher', return_value=('CN=Other', 'cd' * 20)), \
             self.assertRaisesRegex(release.ReleaseError, 'pinned publisher'):
            self.publish()
        self.assertEqual(self.api.writes, [])
        waiting = self.publish()
        self.assertFalse(waiting['should_release'])
        self.assertEqual(self.api.writes[0][0], 'POST')
        self.assertTrue(self.api.rows[0]['draft'])

    def test_a_bad_update_manifest_keeps_the_draft(self):
        self.publish()
        path = self.root / 'update-manifest.json'
        path.write_text('{"manifest": {"version": "nope"}, "signature": "00"}', encoding='utf-8')
        self.api.upload(VERSION, path)
        with patch('update_manifest.PUBLIC_KEY', self._public), self.assertRaises(release.ReleaseError):
            self.publish()
        self.assertTrue(self.api.rows[0]['draft'])
        self.assertFalse(any(item[0] == 'PATCH' for item in self.api.writes))

    def test_uploaded_hash_mismatch_is_never_published(self):
        self.api.corrupt_upload=True
        with self.assertRaises(release.ReleaseError): self.publish()
        self.assertTrue(self.api.rows[0]['draft'])
        self.assertFalse(any(w[0]=='PATCH' for w in self.api.writes))

    def test_main_advancing_during_upload_leaves_a_private_draft(self):
        def upload(tag, path):
            self.api.upload(tag, path)
            self.api.tip = OTHER
        state = release.publish(self.api, event(), VERSION, self.root, upload=upload)
        self.assertFalse(state['should_release'])
        self.assertTrue(self.api.rows[0]['draft'])
        self.assertFalse(any(w[0] == 'PATCH' for w in self.api.writes))

    def test_draft_or_tag_mutation_during_upload_blocks_publication(self):
        for field, value in [('target_commitish', OTHER), ('tag_name', 'v0.0.1'), ('draft', False)]:
            self.api = FakeGitHub()
            def upload(tag, path):
                self.api.upload(tag, path)
                self.api.rows[0][field] = value
            with self.subTest(field=field), self.assertRaises(release.ReleaseError):
                release.publish(self.api, event(), VERSION, self.root, upload=upload)
            self.assertFalse(any(w[0] == 'PATCH' for w in self.api.writes))
        self.api = FakeGitHub()
        def upload(tag, path):
            self.api.upload(tag, path)
            self.api.tag = OTHER
        self.assertFalse(release.publish(self.api, event(), VERSION, self.root, upload=upload)['should_release'])
        self.assertTrue(self.api.rows[0]['draft'])
        self.assertFalse(any(w[0] == 'PATCH' for w in self.api.writes))

    def test_stale_commit_is_rechecked_after_builds(self):
        self.api.tip=OTHER
        self.assertFalse(self.publish()['should_release'])
        self.assertEqual(self.api.writes,[])


class MacSigningTests(unittest.TestCase):
    def test_missing_signing_material_blocks_without_os_commands(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(mac,'run') as command:
            with self.assertRaises(ValueError): mac.preflight()
            command.assert_not_called()

    def test_wrong_publisher_and_development_identity_are_rejected(self):
        values={name:'fixture' for name in mac.REQUIRED}
        values.update(MACOS_APP_IDENTITY='Apple Development: Someone (JC6858UYM9)',
                      MACOS_INSTALLER_IDENTITY='Developer ID Installer: Someone (JC6858UYM9)')
        with patch.dict(os.environ, values, clear=True), self.assertRaises(ValueError): mac.preflight()
        values['MACOS_APP_IDENTITY']='Developer ID Application: Someone (ZZZZZZZZZZ)'
        with patch.dict(os.environ, values, clear=True), self.assertRaises(ValueError): mac.preflight()

    def test_notary_waits_on_same_submission_and_requires_accepted(self):
        identifier='a'*8+'-'+'b'*4+'-'+'c'*4+'-'+'d'*4+'-'+'e'*12
        credentials={'MACOS_NOTARY_KEY_ID':'fixture','MACOS_NOTARY_ISSUER_ID':'fixture'}
        with patch.object(mac,'run',side_effect=[json.dumps({'id':identifier}),json.dumps({'status':'Accepted'})]) as command:
            self.assertEqual(mac.notarize(Path('app.zip'),Path('key.p8'),credentials),identifier)
            self.assertEqual(command.call_count,2)
            self.assertIn(identifier,command.call_args_list[1].args[0])
        with patch.object(mac,'run',side_effect=[json.dumps({'id':identifier}),json.dumps({'status':'Invalid'})]), self.assertRaises(ValueError):
            mac.notarize(Path('app.zip'),Path('key.p8'),credentials)

class AdditionalPublicationBoundaries(unittest.TestCase):
    def test_an_unchecked_asset_in_a_draft_is_never_exposed(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); artifacts(root)
            api=FakeGitHub(); api.rows=[{'tag_name':TAG,'target_commitish':COMMIT,'draft':True,'id':7}]
            api.assets=[{'name':'private-diagnostics.txt','digest':'sha256:'+'0'*64}]
            with self.assertRaises(release.ReleaseError):
                release.publish(api,event(),VERSION,root,upload=api.upload)
            self.assertEqual(api.writes,[])

    def test_platform_directory_links_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); artifacts(root)
            linked=root/'linked'; linked.symlink_to(root, target_is_directory=True)
            with self.assertRaises(release.ReleaseError): release.checked_assets(linked,VERSION,COMMIT)

    def test_mac_finalize_requires_every_runtime_and_cleanup_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); artifacts(root)
            out=root/'macos'
            accepted=dict(version=VERSION,sha256=json.loads((out/'MACOS-RELEASE.json').read_text(encoding="utf-8"))['sha256'],
                installed=True,offlineFileFlows=True,persistenceVerified=True,restarted=True,
                sharingOff=True,updatesOff=True,loopbackOnly=True,cleanup=True)
            with patch.dict(os.environ,{'RUNNER_TEMP':str(root)}):
                for key in ('installed','offlineFileFlows','persistenceVerified','restarted','sharingOff','updatesOff','loopbackOnly','cleanup'):
                    (root/'eznest-macos-acceptance.json').write_text(json.dumps({**accepted,key:False}))
                    with self.subTest(key=key), self.assertRaises(ValueError): mac.finalize(out)
                (root/'eznest-macos-acceptance.json').write_text(json.dumps(accepted))
                mac.finalize(out)
                self.assertTrue(json.loads((out/'MACOS-RELEASE.json').read_text(encoding="utf-8"))['cleanup'])

    def test_mac_signing_cannot_touch_a_local_machine(self):
        values={name:'fixture' for name in mac.REQUIRED}
        values.update(MACOS_APP_IDENTITY='Developer ID Application: Fixture (JC6858UYM9)',
                      MACOS_INSTALLER_IDENTITY='Developer ID Installer: Fixture (JC6858UYM9)')
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ,values,clear=True), patch.object(mac,'run') as commands:
            import test_published_macos as acceptance
            with self.assertRaises(acceptance.AcceptanceError): mac.build(Path(folder)/'new')
            commands.assert_not_called()

class OfflineAcceptanceTests(unittest.TestCase):
    def test_offline_flow_never_pairs_and_records_only_local_evidence(self):
        import test_published_macos as acceptance
        import macos_svg_acceptance
        class API:
            def request(self, path, body=None):
                if path == '/api/telemetry/output': return 200, {'configured':False,'enabled':False}
                if path == '/api/work/discard': return 200, {}
                raise AssertionError('Unexpected API path: ' + path)
            def session(self): return {'pid':1}
            def healthy(self): return {'pid':2}
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); receipt=root/'eznest-macos-acceptance.json'
            receipt.write_text(json.dumps({'installed':True,'unpairedApiOpen':True,'paired':False}))
            with patch.object(acceptance,'LocalAPI',return_value=API()), \
                 patch.object(acceptance,'preview_settings'), patch.object(acceptance,'pdf_file_flow',return_value={'format':'pdf'}), \
                 patch.object(macos_svg_acceptance,'svg_file_flow',return_value={'format':'svg'}), \
                 patch.object(acceptance,'verify_persistence') as persistence, patch.object(acceptance,'command') as command:
                acceptance.offline(root)
                self.assertEqual([e['format'] for e in persistence.call_args.args[1]],['pdf','svg'])
                self.assertEqual(command.call_count,1)
                self.assertIn('kickstart',command.call_args.args[0])
                saved=json.loads(receipt.read_text(encoding="utf-8"))
                self.assertFalse(saved['paired'])
                self.assertTrue(saved['offlineFileFlows'])
                self.assertTrue(saved['sharingOff'])

    def test_offline_acceptance_refuses_an_already_paired_installation(self):
        import test_published_macos as acceptance
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'eznest-macos-acceptance.json').write_text(json.dumps({'installed':True,'unpairedApiOpen':True,'paired':True}))
            with patch.object(acceptance,'LocalAPI') as api, self.assertRaises(acceptance.AcceptanceError):
                acceptance.offline(root)
            api.assert_not_called()

    def test_svg_acceptance_opens_the_simple_view_with_its_controls(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / 'tests/macos_svg_acceptance.py').read_text(encoding="utf-8")
        self.assertIn("page.goto(ORIGIN + '/?view=simple'", source)
        simple = (root / 'web.html').read_text(encoding="utf-8")
        for control in ('edit-material', 'start-nesting', 'save-destination'):
            self.assertIn('id="' + control + '"', simple)

    def test_release_workflow_keeps_secrets_and_write_access_out_of_pr_jobs(self):
        root=Path(__file__).resolve().parents[1]
        workflow=(root/'.github/workflows/auto-release.yml').read_text(encoding="utf-8")
        validate=workflow.split('  validate:',1)[1].split('  plan:',1)[0]
        self.assertNotIn('secrets.',validate)
        source_browser = workflow.split('  source-browser:', 1)[1].split('  plan:', 1)[0]
        self.assertIn('runs-on: macos-26-intel', source_browser)
        self.assertIn('architecture: x64', source_browser)
        self.assertIn('python -m playwright install --only-shell chromium', source_browser)
        self.assertIn("EZ_NEST_TEST_BROWSER_CHANNEL: ''", source_browser)
        self.assertIn('python -m unittest discover -s tests -p test_macos_svg_flow.py', source_browser)
        mac_release = workflow.split('  macos:', 1)[1].split('  publish:', 1)[0]
        self.assertIn('runs-on: macos-26\n', mac_release)
        self.assertIn('architecture: arm64', mac_release)
        self.assertIn('python tests/test_published_macos.py Offline', mac_release)
        self.assertIn("github.event_name == 'workflow_run'",workflow)
        self.assertIn('needs: [plan, windows, macos]',workflow)
        self.assertEqual(workflow.count('contents: write'), 2)
        resume = workflow.split('  resume:', 1)[1]
        self.assertIn("github.event_name == 'workflow_dispatch'", resume)
        self.assertIn('TAG: ${{ inputs.tag }}', resume)
        self.assertIn('"$TAG"', resume)
        self.assertNotIn('"${{ inputs.tag }}"', resume)
        self.assertIn("^v[0-9]+\\.[0-9]+\\.[0-9]+(-rc\\.[0-9]+)?$", resume)
        self.assertIn('refs/heads/main', resume)
        self.assertIn('ref: main', resume)
        for script in resume.split('run: |')[1:]:
            self.assertNotIn('${{', script.split('\n      - ', 1)[0])
        self.assertNotIn('secrets:',workflow.split('  windows:',1)[1].split('  macos:',1)[0])
        windows=(root/'.github/workflows/windows-installer.yml').read_text(encoding="utf-8")
        self.assertIn('workflow_call:',windows)
        self.assertNotIn('  publish:',windows)
        self.assertNotIn('--clobber',windows)


def _sign_tools():
    return shutil.which('osslsigncode') and shutil.which('openssl')


def _u16(value):
    return struct.pack('<H', value)


def _u32(value):
    return struct.pack('<I', value)


def _tiny_pe(magic):
    """A one-section PE large enough for osslsigncode to attach a signature."""
    dos = bytearray(0x80)
    dos[0:2] = b'MZ'
    struct.pack_into('<I', dos, 0x3C, 0x80)
    if magic == 0x10B:
        coff = _u16(0x14C) + _u16(1) + _u32(0) + _u32(0) + _u32(0) + _u16(224) + _u16(0x0102)
        optional = bytearray(224)
        struct.pack_into('<H', optional, 0, 0x10B)
        struct.pack_into('<I', optional, 28, 0x400000)
        struct.pack_into('<I', optional, 72, 0x100000)
        struct.pack_into('<I', optional, 76, 0x1000)
        struct.pack_into('<I', optional, 80, 0x100000)
        struct.pack_into('<I', optional, 84, 0x1000)
        struct.pack_into('<I', optional, 92, 16)
    else:
        coff = _u16(0x8664) + _u16(1) + _u32(0) + _u32(0) + _u32(0) + _u16(240) + _u16(0x0022)
        optional = bytearray(240)
        struct.pack_into('<H', optional, 0, 0x20B)
        struct.pack_into('<Q', optional, 24, 0x140000000)
        struct.pack_into('<Q', optional, 72, 0x100000)
        struct.pack_into('<Q', optional, 80, 0x1000)
        struct.pack_into('<Q', optional, 88, 0x100000)
        struct.pack_into('<Q', optional, 96, 0x1000)
        struct.pack_into('<I', optional, 108, 16)
    optional[2] = 14
    struct.pack_into('<I', optional, 16, 0x1000)
    struct.pack_into('<I', optional, 20, 0x1000)
    struct.pack_into('<I', optional, 32, 0x1000)
    struct.pack_into('<I', optional, 36, 0x200)
    struct.pack_into('<H', optional, 40, 6)
    struct.pack_into('<H', optional, 48, 6)
    struct.pack_into('<I', optional, 56, 0x2000)
    struct.pack_into('<I', optional, 60, 0x200)
    struct.pack_into('<H', optional, 68, 3)
    section = bytearray(40)
    section[0:5] = b'.text'
    struct.pack_into('<I', section, 8, 1)
    struct.pack_into('<I', section, 12, 0x1000)
    struct.pack_into('<I', section, 16, 0x200)
    struct.pack_into('<I', section, 20, 0x200)
    struct.pack_into('<I', section, 36, 0x60000020)
    blob = bytes(dos) + b'PE\0\0' + coff + bytes(optional) + bytes(section)
    blob += bytes(0x200 - len(blob)) + b'\xC3' + bytes(0x1FF)
    return blob


def _openssl_subject(cert):
    text = subprocess.check_output(
        ['openssl', 'x509', '-in', str(cert), '-noout', '-subject', '-nameopt', 'RFC2253'],
        text=True).strip()
    return text.split('=', 1)[1].strip()


def _openssl_fingerprint(cert, algorithm):
    text = subprocess.check_output(
        ['openssl', 'x509', '-in', str(cert), '-noout', '-fingerprint', f'-{algorithm}'],
        text=True)
    return text.split('=', 1)[1].replace(':', '').strip().lower()


def _pin(cert, algorithm, prefix=False):
    thumb = _openssl_fingerprint(cert, algorithm)
    label = f'{algorithm}:{thumb}' if prefix else thumb
    return f'thumbprint={label};subject={_openssl_subject(cert)}'


def _make_cert(directory, name, common_name, crl_url=None):
    key = directory / f'{name}.key'
    cert = directory / f'{name}.crt'
    config = directory / f'{name}.cnf'
    crl = f'crlDistributionPoints=URI:{crl_url}\n' if crl_url else ''
    config.write_text(
        '[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n'
        '[dn]\n'
        f'CN={common_name}\nO={common_name}\n'
        '[v3]\nbasicConstraints=CA:TRUE\n'
        f'{crl}',
        encoding='utf-8')
    subprocess.check_call(
        ['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-keyout', str(key),
         '-out', str(cert), '-days', '2', '-nodes', '-config', str(config)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert, key


def _sign_pe(source, dest, cert, key, extra=None):
    command = ['osslsigncode', 'sign', '-certs', str(cert), '-key', str(key)]
    if extra is not None:
        command += ['-ac', str(extra)]
    command += ['-h', 'sha256', '-in', str(source), '-out', str(dest)]
    subprocess.check_call(command, stdout=subprocess.DEVNULL)


def _crl_der(directory, cert, key):
    (directory / 'index.txt').write_text('', encoding='utf-8')
    (directory / 'crlnumber').write_text('01\n', encoding='utf-8')
    config = directory / 'ca.cnf'
    config.write_text(
        '[ca]\ndefault_ca=CA\n[CA]\n'
        f'dir={directory}\n'
        'database=$dir/index.txt\ncrlnumber=$dir/crlnumber\n'
        f'certificate={cert}\nprivate_key={key}\n'
        'default_md=sha256\ndefault_crl_days=2\n',
        encoding='utf-8')
    pem = directory / 'crl.pem'
    subprocess.check_call(
        ['openssl', 'ca', '-batch', '-config', str(config), '-gencrl', '-out', str(pem)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    der = directory / 'crl.der'
    subprocess.check_call(
        ['openssl', 'crl', '-in', str(pem), '-inform', 'PEM', '-outform', 'DER', '-out', str(der)],
        stdout=subprocess.DEVNULL)
    return der.read_bytes()


class _FlakyCRL(http.server.BaseHTTPRequestHandler):
    remaining = 0
    body = b''

    def do_GET(self):
        if type(self).remaining:
            type(self).remaining -= 1
            self.connection.close()
            return
        data = type(self).body
        self.send_response(200)
        self.send_header('Content-Type', 'application/pkix-crl')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, _fmt, *_args):
        return


class SignatureVerificationLineTests(unittest.TestCase):
    def test_only_the_timestamp_verification_line_is_refused(self):
        output = (
            'Timestamp Server Signature verification: ok\n'
            'Signature verification: failed\n'
        ).encode()
        completed = subprocess.CompletedProcess(['osslsigncode', 'verify'], 0, stdout=output, stderr=b'')
        with patch.object(release.subprocess, 'run', return_value=completed):
            with self.assertRaisesRegex(release.ReleaseError, 'not signed'):
                release._verify_pinned_signature(Path('eznest-setup.exe'), Path('signer.pem'))


class PublisherPinFormatTests(unittest.TestCase):
    def test_sha1_and_sha256_thumbprints_are_accepted(self):
        cases = (
            ('ab' * 20, 'sha1', False),
            ('cd' * 32, 'sha256', False),
            ('ab' * 20, 'sha1', True),
            ('cd' * 32, 'sha256', True),
            ('CD' * 32, 'SHA256', True),
        )
        for thumb, prefix, labeled in cases:
            with self.subTest(prefix=prefix, labeled=labeled):
                token = f'{prefix}:{thumb}' if labeled else thumb
                with patch.dict(os.environ, {
                    'EZNEST_SIGNING_PUBLISHER': f'thumbprint={token};subject=CN=EZ Designs',
                }):
                    subject, found = release.pinned_publisher()
                self.assertEqual(subject, 'CN=EZ Designs')
                self.assertEqual(found, thumb.lower())

    def test_other_thumbprint_forms_are_rejected(self):
        rejected = (
            '',
            'thumbprint=abcd;subject=CN=X',
            'thumbprint=' + ('ab' * 16) + ';subject=CN=X',
            'thumbprint=' + ('ab' * 24) + ';subject=CN=X',
            'thumbprint=sha384:' + ('ab' * 24) + ';subject=CN=X',
            'thumbprint=sha1:' + ('ab' * 32) + ';subject=CN=X',
            'thumbprint=sha256:' + ('ab' * 20) + ';subject=CN=X',
            'thumbprint=' + ('ab' * 20) + ';subject=',
            'thumbprint=' + ('ab' * 20) + ';subject=CN=X\nY',
            'thumbprint=' + ':'.join(['AA'] * 20) + ';subject=CN=X',
            'subject=CN=X;thumbprint=' + ('ab' * 20),
        )
        for value in rejected:
            with self.subTest(value=value):
                with patch.dict(os.environ, {'EZNEST_SIGNING_PUBLISHER': value}):
                    with self.assertRaisesRegex(release.ReleaseError, 'not configured'):
                        release.pinned_publisher()


class AuthenticodeCheckerTests(unittest.TestCase):
    def setUp(self):
        if not _sign_tools():
            if os.environ.get('GITHUB_ACTIONS') == 'true' and os.name != 'nt':
                self.fail('osslsigncode and openssl are required to check a signed installer')
            self.skipTest('osslsigncode and openssl are required to check a signed installer')
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.unsigned = self.root / 'unsigned.exe'
        self.unsigned.write_bytes(_tiny_pe(0x10B))
        self.signer, self.signer_key = _make_cert(self.root, 'signer', 'EZ Nest Test')
        self.other, self.other_key = _make_cert(self.root, 'other', 'Other Signer')
        self.signed = self.root / 'signed.exe'
        _sign_pe(self.unsigned, self.signed, self.signer, self.signer_key)
        unsigned64 = self.root / 'unsigned64.exe'
        unsigned64.write_bytes(_tiny_pe(0x20B))
        self.signed64 = self.root / 'signed64.exe'
        _sign_pe(unsigned64, self.signed64, self.signer, self.signer_key)
        self.wrong = self.root / 'wrong.exe'
        _sign_pe(self.unsigned, self.wrong, self.other, self.other_key)
        self.extra = self.root / 'extra.exe'
        _sign_pe(self.unsigned, self.extra, self.signer, self.signer_key, extra=self.other)

    def tearDown(self):
        if hasattr(self, 'temp'):
            self.temp.cleanup()

    def _require(self, payload, pin):
        with patch.dict(os.environ, {'EZNEST_SIGNING_PUBLISHER': pin}):
            release.require_pinned_authenticode(payload)

    def test_signed_installer_matches_sha1_and_sha256_pins(self):
        signed = self.signed.read_bytes()
        self.assertGreater(release._pe_certificate_size(signed), 0)
        self.assertEqual(release._pe_certificate_size(self.unsigned.read_bytes()), 0)
        self.assertGreater(release._pe_certificate_size(self.signed64.read_bytes()), 0)
        for algorithm, prefix in (('sha1', False), ('sha256', False), ('sha256', True)):
            with self.subTest(algorithm=algorithm, prefix=prefix):
                self._require(signed, _pin(self.signer, algorithm, prefix))
                self._require(self.signed64.read_bytes(), _pin(self.signer, algorithm, prefix))

    def test_unsigned_pe_is_refused(self):
        with patch.dict(os.environ, {'EZNEST_SIGNING_PUBLISHER': _pin(self.signer, 'sha256')}):
            with self.assertRaisesRegex(release.ReleaseError, 'not signed'):
                release.authenticode_publisher(self.unsigned.read_bytes())

    def test_wrong_signer_is_refused(self):
        with self.assertRaisesRegex(release.ReleaseError, 'does not match'):
            self._require(self.wrong.read_bytes(), _pin(self.signer, 'sha256'))

    def test_pinned_cert_in_the_bag_is_refused_when_another_key_signed(self):
        payload = self.extra.read_bytes()
        subject, thumb = None, None
        with patch.dict(os.environ, {'EZNEST_SIGNING_PUBLISHER': _pin(self.signer, 'sha1')}):
            subject, thumb = release.authenticode_publisher(payload)
        self.assertEqual(thumb, _openssl_fingerprint(self.signer, 'sha1'))
        self.assertNotEqual(subject, _openssl_subject(self.other))
        self._require(payload, _pin(self.signer, 'sha256', prefix=True))
        with self.assertRaisesRegex(release.ReleaseError, 'does not match'):
            self._require(payload, _pin(self.other, 'sha1'))
        with self.assertRaisesRegex(release.ReleaseError, 'does not match'):
            self._require(payload, _pin(self.other, 'sha256'))

    def test_revocation_download_failure_is_not_reported_as_unsigned(self):
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()
        folder = self.root / 'revoked-net'
        folder.mkdir()
        cert, key = _make_cert(folder, 'rev', 'Revocation Net', f'http://127.0.0.1:{port}/crl')
        unsigned = folder / 'unsigned.exe'
        unsigned.write_bytes(_tiny_pe(0x10B))
        signed = folder / 'signed.exe'
        _sign_pe(unsigned, signed, cert, key)
        started = time.perf_counter()
        with self.assertRaisesRegex(release.ReleaseError, 'revocation-check network failure') as caught:
            self._require(signed.read_bytes(), _pin(cert, 'sha256'))
        self.assertNotIn('not signed', str(caught.exception))
        self.assertGreaterEqual(time.perf_counter() - started, 1.5)

    def test_revocation_download_succeeds_after_a_transient_failure(self):
        _FlakyCRL.remaining = 2
        _FlakyCRL.body = b''
        server = http.server.HTTPServer(('127.0.0.1', 0), _FlakyCRL)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        folder = self.root / 'revoked-retry'
        folder.mkdir()
        cert, key = _make_cert(folder, 'retry', 'Revocation Retry', f'http://127.0.0.1:{port}/crl')
        _FlakyCRL.body = _crl_der(folder, cert, key)
        unsigned = folder / 'unsigned.exe'
        unsigned.write_bytes(_tiny_pe(0x10B))
        signed = folder / 'signed.exe'
        _sign_pe(unsigned, signed, cert, key)
        self._require(signed.read_bytes(), _pin(cert, 'sha1'))
        self.assertEqual(_FlakyCRL.remaining, 0)
