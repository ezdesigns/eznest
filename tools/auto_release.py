"""Plan and atomically publish a checked, dual-platform release. No asset overwrites."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from macos_service_config import version_key
import update_manifest

# The owner attaches this to the draft after signing offline. It is the only
# extra name the publisher allows. The feed can be redirected and any
# repository's Actions login is github-actions[bot], so this signature is the
# only acceptance check. A dedicated GitHub App should be the tag-ruleset
# bypass actor (ruleset 29198431). Admins own v* tags, and a published
# release is immutable, so the signed file has to be on the draft first.
SIGNED_MANIFEST = 'update-manifest.json'

REPO = 'ezdesigns/eznest'
SHA = re.compile(r'[0-9a-f]{40}')


class ReleaseError(ValueError):
    pass


class GitHub:
    def request(self, method, path, data=None, *, missing=False):
        args = ['gh', 'api', '--method', method, path]
        if data is not None:
            args += ['--input', '-']
        result = subprocess.run(args, input=None if data is None else json.dumps(data),
                                capture_output=True, text=True)
        if result.returncode:
            if missing and 'HTTP 404' in result.stderr:
                return None
            raise ReleaseError(f'GitHub API failed: {method} {path}')
        return json.loads(result.stdout) if result.stdout.strip() else None

    def asset_bytes(self, asset):
        result = subprocess.run(
            ['gh', 'api', f'repos/{REPO}/releases/assets/{asset["id"]}',
             '-H', 'Accept: application/octet-stream'],
            capture_output=True)
        if result.returncode or not result.stdout:
            raise ReleaseError('Could not read the signed update manifest.')
        return result.stdout

    def releases(self):
        for page in range(1, 101):
            rows = self.request('GET', f'repos/{REPO}/releases?per_page=100&page={page}')
            yield from rows
            if len(rows) < 100:
                return
        raise ReleaseError('Release history exceeds the bounded scan; inspect it before publishing.')

    def tag_commit(self, tag):
        ref = self.request('GET', f'repos/{REPO}/git/ref/tags/{quote(tag, safe="")}', missing=True)
        if not ref:
            return None
        obj = ref['object']
        for _ in range(8):
            if obj['type'] == 'commit' and SHA.fullmatch(obj['sha']):
                return obj['sha']
            if obj['type'] != 'tag' or not SHA.fullmatch(obj['sha']):
                break
            obj = self.request('GET', f'repos/{REPO}/git/tags/{obj["sha"]}')['object']
        raise ReleaseError('The existing release tag does not resolve to a bounded commit.')


def trusted_run(event):
    run = event.get('workflow_run', {})
    if (event.get('repository', {}).get('full_name') != REPO
            or run.get('head_repository', {}).get('full_name') != REPO
            or run.get('event') != 'push' or run.get('head_branch') != 'main'
            or run.get('path') != '.github/workflows/test.yml'
            or run.get('status') != 'completed' or run.get('conclusion') != 'success'
            or not isinstance(run.get('head_sha'), str) or not SHA.fullmatch(run['head_sha'])):
        raise ReleaseError('Only successful Tests on this repository main push may release.')
    return run['head_sha']


def plan(github, event, version):
    commit = trusted_run(event)
    version_key(version)
    tag = 'v' + version
    tip = github.request('GET', f'repos/{REPO}/git/ref/heads/main')['object']['sha']
    # Every release, including release candidates, fails closed unless Windows is signed.
    result = {'should_release': False, 'sha': commit, 'version': version, 'tag': tag,
              'windows_require_signed': True}
    if tip != commit:
        return {**result, 'reason': 'A newer main commit supersedes this CI run.'}
    existing = None
    published = []
    for release in github.releases():
        if release['tag_name'] == tag:
            existing = release
        if not release.get('draft'):
            try:
                published.append(version_key(release['tag_name'].removeprefix('v')))
            except ValueError:
                pass
    if existing and not existing.get('draft'):
        return {**result, 'reason': 'This version is already published; nothing is overwritten.'}
    if existing and existing.get('target_commitish') != commit:
        raise ReleaseError('An existing draft belongs to another commit; preserve it and choose a new version.')
    tagged = github.tag_commit(tag)
    if tagged and tagged != commit:
        return {**result, 'reason': 'This version tag already belongs to another commit.'}
    if published and version_key(version) <= max(published):
        raise ReleaseError('version.json must be newer than every published application version.')
    return {**result, 'should_release': True, 'reason': 'New version, checked main commit.'}


def digest(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 300_000_000:
        raise ReleaseError('A release asset is not a bounded regular file.')
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def verify_sidecar(path):
    sidecar = path.with_name(path.name + '.sha256')
    digest(sidecar)
    words = sidecar.read_text().split()
    if words != [digest(path), path.name]:
        raise ReleaseError(f'Invalid final checksum for {path.name}.')
    return sidecar


PUBLISHER_ENV = 'EZNEST_SIGNING_PUBLISHER'
_PUBLISHER = re.compile(r'^thumbprint=([0-9A-Fa-f]{40}|[0-9A-Fa-f]{64});subject=(.+)$', re.DOTALL)


def pinned_publisher():
    """Subject and thumbprint from EZNEST_SIGNING_PUBLISHER. Unset or unusable fails closed."""
    raw = os.environ.get(PUBLISHER_ENV, '').strip()
    match = _PUBLISHER.fullmatch(raw)
    subject = match.group(2).strip() if match else ''
    if not match or not subject or any(char in subject for char in '\r\n'):
        raise ReleaseError('The Windows signing publisher is not configured. The draft was preserved.')
    return subject, match.group(1).lower()


def _compact(value):
    return ''.join(str(value).split())


def _pe_certificate_size(payload):
    if len(payload) < 0x40 or payload[:2] != b'MZ':
        return 0
    offset = int.from_bytes(payload[0x3C:0x40], 'little')
    if offset < 0 or offset + 26 > len(payload) or payload[offset:offset + 4] != b'PE\0\0':
        return 0
    magic = int.from_bytes(payload[offset + 24:offset + 26], 'little')
    directories = offset + 24 + (128 if magic == 0x10B else 144 if magic == 0x20B else 0)
    if magic not in (0x10B, 0x20B) or directories + 4 * 8 + 8 > len(payload):
        return 0
    certificate = directories + 4 * 8
    return int.from_bytes(payload[certificate + 4:certificate + 8], 'little')


def authenticode_publisher(payload):
    """Read the signer from eznest-setup.exe itself. Tests may replace this."""
    if not isinstance(payload, (bytes, bytearray)) or len(payload) > 300_000_000:
        raise ReleaseError('The Windows installer is not signed. The draft was preserved.')
    payload = bytes(payload)
    if _pe_certificate_size(payload) <= 0:
        raise ReleaseError('The Windows installer is not signed. The draft was preserved.')
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / 'eznest-setup.exe'
            exe.write_bytes(payload)
            verified = subprocess.run(
                ['osslsigncode', 'verify', '-in', str(exe)], capture_output=True)
            extracted = Path(folder) / 'signature.p7'
            pulled = subprocess.run(
                ['osslsigncode', 'extract-signature', '-in', str(exe), '-out', str(extracted)],
                capture_output=True)
            if verified.returncode != 0 or pulled.returncode != 0 or not extracted.is_file():
                raise ReleaseError('The Windows installer is not signed. The draft was preserved.')
            certs = subprocess.run(
                ['openssl', 'pkcs7', '-inform', 'DER', '-in', str(extracted),
                 '-print_certs', '-outform', 'PEM'], capture_output=True)
            if certs.returncode != 0 or b'BEGIN CERTIFICATE' not in certs.stdout:
                raise ReleaseError('The Windows installer is not signed. The draft was preserved.')
            pem = certs.stdout.split(b'-----END CERTIFICATE-----', 1)[0] + b'-----END CERTIFICATE-----\n'
            subject = subprocess.run(
                ['openssl', 'x509', '-noout', '-subject', '-nameopt', 'RFC2253'],
                input=pem, capture_output=True)
            thumb = subprocess.run(
                ['openssl', 'x509', '-noout', '-fingerprint', '-sha1'],
                input=pem, capture_output=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise ReleaseError('The Windows installer is not signed. The draft was preserved.') from error
    if subject.returncode != 0 or thumb.returncode != 0:
        raise ReleaseError('The Windows installer is not signed. The draft was preserved.')
    subject_text = subject.stdout.decode('utf-8', 'replace').strip()
    if subject_text.lower().startswith('subject='):
        subject_text = subject_text.split('=', 1)[1].strip()
    found = re.search(r'([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){19})', thumb.stdout.decode('utf-8', 'replace'))
    if not subject_text or not found:
        raise ReleaseError('The Windows installer is not signed. The draft was preserved.')
    return subject_text, found.group(1).replace(':', '').lower()


def require_pinned_authenticode(payload):
    """Publish and resume both use this. BUILD.json is not the signature check."""
    expected_subject, expected_thumb = pinned_publisher()
    subject, thumb = authenticode_publisher(payload)
    if _compact(subject) != _compact(expected_subject) or thumb != expected_thumb:
        raise ReleaseError(
            'The Windows installer signature does not match the pinned publisher. The draft was preserved.')


def checked_assets(directory, version, commit):
    directory = Path(directory)
    win, mac = directory / 'windows', directory / 'macos'
    if any(folder.is_symlink() or not folder.is_dir() for folder in (directory, win, mac)):
        raise ReleaseError('Use intact platform artifact directories.')
    exe = win / 'eznest-setup.exe'
    pkg = mac / f'eznest-shop-arm64-{version}.pkg'
    pins = [(win / 'BUILD.json', exe), (mac / 'MACOS-RELEASE.json', pkg)]
    for pin, binary in pins:
        digest(pin)
        receipt = json.loads(pin.read_text())
        if (receipt.get('version') != version or receipt.get('commit') != commit
                or receipt.get('sha256') != digest(binary)):
            raise ReleaseError(f'Version, commit or checksum mismatch: {pin.name}.')
        if binary == pkg and (receipt.get('architecture') != 'arm64'
                or not all(receipt.get(key) is True for key in
                           ('applicationNotarized', 'packageNotarized', 'packageSigned',
                            'installed', 'offlineFileFlows', 'restartPersistence', 'cleanup'))):
            raise ReleaseError('Signed Mac acceptance evidence is incomplete.')
    manifest = win / 'manifest.json'
    digest(manifest)
    info = json.loads(manifest.read_text())
    if (info.get('version') != version or info.get('filename') != exe.name
            or info.get('sha256') != digest(exe)):
        raise ReleaseError('Windows update manifest does not match the built installer.')
    return [exe, verify_sidecar(exe), pins[0][0], manifest,
            pkg, verify_sidecar(pkg), pins[1][0]]


def _verified_manifest(github, asset, *, version, installer_sha256):
    """Read update-manifest.json from the draft and check the pinned signature."""
    try:
        document = json.loads(github.asset_bytes(asset).decode('utf-8'))
    except (UnicodeError, ValueError) as error:
        raise ReleaseError('The signed update manifest could not be read. The draft was preserved.') from error
    try:
        checked = update_manifest.confirmed_manifest(document, version=version, asset='eznest-setup.exe')
    except ValueError as error:
        raise ReleaseError('The signed update manifest did not verify. The draft was preserved.') from error
    if not hmac.compare_digest(checked['sha256'], installer_sha256):
        raise ReleaseError('The signed manifest does not match the installer. The draft was preserved.')
    return checked


def publish(github, event, version, directory, *, upload=None, min_version=None, expires_at=None):
    # Recheck the trusted CI/main/version after both builds, before any remote mutation.
    state = plan(github, event, version)
    if not state['should_release']:
        return state
    if state.get('windows_require_signed') is not True:
        raise ReleaseError('A Windows release must be signed.')
    installer = Path(directory) / 'windows' / 'eznest-setup.exe'
    require_pinned_authenticode(installer.read_bytes())
    files = checked_assets(directory, version, state['sha'])
    tag = state['tag']
    release = next((r for r in github.releases() if r['tag_name'] == tag), None)
    if release is None:
        windows_note = 'Windows x64: signed installer; installed acceptance checks passed.\n'
        notes = (f'EZNest {version}\n\nSource: `{state["sha"]}`.\n\n'
                 + windows_note + '\n'
                 'Mac: Apple Silicon/macOS 26 experimental preview, new test installations only. '
                 'Developer ID signed, notarized and stapled; local SVG/PDF export, restart persistence '
                 'and owned VM cleanup checked. Keep updates off. Closing the browser leaves the service running.\n\n'
                 'Live OUTPUT pairing/revocation remains a separate owner-run acceptance. '
                 'Production RIP/cutting, signed upgrades/rollback, reboot/logout longevity, Intel Macs '
                 'and normal end-user uninstallation are not established by this release workflow.\n\n'
                 f'[Changelog](https://github.com/{REPO}/blob/{state["sha"]}/CHANGELOG.md)')
        # Attaches a release to a tag an admin already created. If the tag is
        # missing, GitHub would have to create it, and ruleset 29198431 can
        # refuse this token. This workflow does not change that ruleset.
        release = github.request('POST', f'repos/{REPO}/releases', {
            'tag_name': tag, 'target_commitish': state['sha'], 'name': tag,
            'draft': True, 'prerelease': '-' in version, 'body': notes})
    if not release.get('draft') or release.get('target_commitish') != state['sha']:
        raise ReleaseError('Release changed during publication; nothing is overwritten.')
    release_id = release['id']
    path = f'repos/{REPO}/releases/{release_id}/assets?per_page=100'
    present = {asset['name']: asset for asset in github.request('GET', path)}
    expected_names = {file.name for file in files}
    allowed_names = expected_names | {SIGNED_MANIFEST}
    if set(present) - allowed_names:
        raise ReleaseError('The draft contains unchecked assets; preserve it for manual inspection.')
    for file in files:
        expected = 'sha256:' + digest(file)
        if file.name in present:
            if present[file.name].get('digest') != expected:
                raise ReleaseError(f'Existing asset differs: {file.name}; it was preserved.')
            continue
        if upload is None:
            subprocess.run(['gh', 'release', 'upload', tag, str(file), '--repo', REPO], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            upload(tag, file)
    observed = {a['name']: a for a in github.request('GET', path)}
    if set(observed) - allowed_names or expected_names - set(observed):
        raise ReleaseError('Unexpected or missing uploaded assets; release remains a draft.')
    for file in files:
        if observed.get(file.name, {}).get('digest') != 'sha256:' + digest(file):
            raise ReleaseError('Uploaded asset verification failed; release remains a draft.')
    # Uploads can take minutes. Re-read mutable release/main/tag state at the public boundary.
    current = github.request('GET', f'repos/{REPO}/releases/{release_id}')
    if (not current.get('draft') or current.get('tag_name') != tag
            or current.get('target_commitish') != state['sha']):
        raise ReleaseError('Draft identity changed during upload; preserve it for inspection.')
    state = plan(github, event, version)
    if not state['should_release']:
        return state  # In particular, leave an old-main candidate private.
    installer = next(file for file in files if file.name == 'eznest-setup.exe')
    unsigned = update_manifest.unsigned_payload(
        version=version, asset=installer.name, sha256=digest(installer),
        min_version=min_version, expires_at=expires_at)
    payload_path = Path(directory) / update_manifest.UNSIGNED_NAME
    payload_path.write_text(json.dumps(unsigned, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    signed = observed.get(SIGNED_MANIFEST)
    if signed is None:
        # A published release cannot gain this file later. Leave the draft.
        return {**state, 'should_release': False,
                'reason': 'Draft is waiting for the signed update manifest. '
                          'Sign update-manifest-unsigned.json offline and attach update-manifest.json to the draft.'}
    _verified_manifest(github, signed, version=version, installer_sha256=digest(installer))
    # Published versions are immutable for this workflow. Missing/different assets never get clobbered.
    github.request('PATCH', f'repos/{REPO}/releases/{release_id}', {
        'draft': False, 'prerelease': '-' in version,
        'make_latest': 'false' if '-' in version else 'true'})
    return {**state, 'reason': 'Both checked platform artifacts published.'}


def _sha256_digest(asset):
    digest_field = asset.get('digest') if isinstance(asset, dict) else ''
    prefix = 'sha256:'
    if not isinstance(digest_field, str) or not digest_field.startswith(prefix):
        raise ReleaseError('The installer asset has no SHA-256 digest. The draft was preserved.')
    digest = digest_field[len(prefix):].strip().lower()
    if len(digest) != 64 or any(character not in '0123456789abcdef' for character in digest):
        raise ReleaseError('The installer asset has no SHA-256 digest. The draft was preserved.')
    return digest


def _commit_on_main(github, commit):
    """Same main read as publish. The tagged commit must be that tip or already on main."""
    tip = github.request('GET', f'repos/{REPO}/git/ref/heads/main')['object']['sha']
    if not isinstance(tip, str) or not SHA.fullmatch(tip) or not isinstance(commit, str) or not SHA.fullmatch(commit):
        raise ReleaseError('The tagged commit is not on main. The draft was preserved.')
    if tip == commit:
        return
    compared = github.request(
        'GET', f'repos/{REPO}/compare/{quote(commit, safe="")}...{quote(tip, safe="")}')
    if not isinstance(compared, dict) or compared.get('status') not in ('ahead', 'identical'):
        raise ReleaseError('The tagged commit is not on main. The draft was preserved.')


def _checked_build_pin(github, pin, *, version, commit, installer_sha256):
    """BUILD.json must match the installer the same way publish checks the local pin."""
    try:
        receipt = json.loads(github.asset_bytes(pin).decode('utf-8'))
    except (UnicodeError, ValueError) as error:
        raise ReleaseError('BUILD.json could not be read. The draft was preserved.') from error
    if (not isinstance(receipt, dict) or receipt.get('version') != version
            or receipt.get('commit') != commit or receipt.get('sha256') != installer_sha256):
        raise ReleaseError('Version, commit or checksum mismatch: BUILD.json.')


def resume(github, tag):
    """Publish an existing draft. Does not create a tag or a new release."""
    if not isinstance(tag, str) or not re.fullmatch(r'v\d+\.\d+\.\d+(?:-rc\.\d+)?', tag):
        raise ReleaseError('Use an existing tag such as v1.2.3. This command does not create one.')
    commit = github.tag_commit(tag)
    if not commit:
        raise ReleaseError(
            'That tag does not exist. An admin must create it first, or a dedicated release '
            'GitHub App must be the bypass actor for ruleset 29198431. This command does not create a tag.')
    _commit_on_main(github, commit)
    version = tag[1:]
    version_key(version)
    found = next((item for item in github.releases() if item.get('tag_name') == tag), None)
    if not isinstance(found, dict) or not found.get('draft'):
        raise ReleaseError('There is no draft release on that tag. Nothing was published.')
    if found.get('target_commitish') != commit:
        raise ReleaseError('The draft does not match the existing tag. It was preserved.')
    release_id = found['id']
    assets = {asset['name']: asset for asset in github.request(
        'GET', f'repos/{REPO}/releases/{release_id}/assets?per_page=100')}
    signed = assets.get(SIGNED_MANIFEST)
    exe = assets.get('eznest-setup.exe')
    pin = assets.get('BUILD.json')
    if not signed or not exe or not pin:
        raise ReleaseError(
            'The draft needs eznest-setup.exe, BUILD.json, and update-manifest.json. It was preserved.')
    installer_sha256 = _sha256_digest(exe)
    _checked_build_pin(github, pin, version=version, commit=commit, installer_sha256=installer_sha256)
    require_pinned_authenticode(github.asset_bytes(exe))
    _verified_manifest(github, signed, version=version, installer_sha256=installer_sha256)
    github.request('PATCH', f'repos/{REPO}/releases/{release_id}', {
        'draft': False, 'prerelease': '-' in version,
        'make_latest': 'false' if '-' in version else 'true'})
    return {'should_release': True, 'tag': tag, 'sha': commit, 'reason': 'Signed draft published.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('plan', 'publish', 'resume'))
    parser.add_argument('--assets', type=Path)
    parser.add_argument('--tag')
    args = parser.parse_args()
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise ReleaseError('Run only in the checked release workflow.')
    event_name = os.environ.get('GITHUB_EVENT_NAME')
    api = GitHub()
    if args.phase == 'resume':
        if event_name != 'workflow_dispatch':
            raise ReleaseError('Resume publish only from the manual workflow dispatch.')
        if os.environ.get('GITHUB_REF') != 'refs/heads/main':
            raise ReleaseError('Resume publish runs from main.')
        if not args.tag:
            raise ReleaseError('Pass --tag for the existing release tag.')
        state = resume(api, args.tag)
        print(state['reason'])
        return
    if event_name != 'workflow_run':
        raise ReleaseError('Run only in the checked release workflow.')
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    version = json.loads((ROOT / 'version.json').read_text())['version']
    state = plan(api, event, version) if args.phase == 'plan' else publish(api, event, version, args.assets)
    if args.phase == 'plan':
        with open(os.environ['GITHUB_OUTPUT'], 'a') as handle:
            for key in ('should_release', 'sha', 'version', 'tag', 'windows_require_signed'):
                value = str(state[key]).lower() if isinstance(state[key], bool) else state[key]
                handle.write(f'{key}={value}\n')
    print(state['reason'])


if __name__ == '__main__':
    try:
        main()
    except (ReleaseError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Release stopped: {error if isinstance(error, ReleaseError) else "validation or tool failure"}', file=sys.stderr)
        raise SystemExit(1)
