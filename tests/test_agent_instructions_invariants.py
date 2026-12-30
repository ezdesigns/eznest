"""Executable invariants converted from EZNest instruction, security, and contract docs.

Covers mechanically enforceable claims from:
- SECURITY.md
- CONTRIBUTING.md
- docs/telemetry-contract.md
- docs/output-telemetry.md
- docs/output-pairing.md
- docs/PRODUCTION-FILES.md
- .github/workflows/*.yml

Each validator helper is paired with negative-control tests proving it catches
synthetic violations before any corresponding prose is pruned.
"""
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf.generic import DictionaryObject, NameObject

import app_info
import engine
import import_limits
import output_gate
import output_remote
import pdf_io
import shop_auth
import shop_deploy
import stock_output
import telemetry
import telemetry_output
import update_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]

# Allowed top-level wire keys for eznest-observation/1 (docs/output-telemetry.md).
TELEMETRY_WIRE_KEYS = frozenset({
    'schema',
    'requestId',
    'kind',
    'instanceId',
    'nestId',
    'occurredAt',
    'appVersion',
    'materialClass',
    'bands',
})

# Regexes for sensitive patterns that must never appear in telemetry wire payloads.
_TELEMETRY_PII_PATTERNS = {
    'job_code': re.compile(r'\bEZ-[0-9]{4,12}\b'),
    'osa_token': re.compile(r'\bosa_[A-Za-z0-9_-]{43}\b'),
    'email': re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'),
    'currency_price': re.compile(r'(?:[$€£¥]\s*\d+(?:\.\d{1,2})?|\b\d+(?:\.\d{2})\s*(?:USD|EUR|GBP|CAD)\b)'),
    'file_extension': re.compile(r'(?i)\b[\w-]+\.(?:pdf|ai|svg|eps|cdr|psd|png|jpg|jpeg)\b'),
}

# Secret patterns that must never appear in tracked non-test source files.
_SECRET_PATTERNS = {
    'github_pat': re.compile(
        r'\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b'
    ),
    'private_key_pem': re.compile(
        r'-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----'
    ),
    'aws_access_key': re.compile(r'\bAKIA[0-9A-Z]{16}\b'),
    'output_shop_token': re.compile(r'\bosa_[A-Za-z0-9_-]{43}\b'),
}

_BINARY_SUFFIXES = frozenset({
    '.png', '.jpg', '.jpeg', '.webp', '.webm', '.ico', '.pdf',
    '.woff', '.woff2', '.ttf', '.otf', '.zip', '.bin', '.exe', '.pkg',
})

_PINNED_REQ_RE = re.compile(
    r'^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9_,.-]+\])?==[0-9]+(?:\.[0-9]+)*(?:[A-Za-z0-9._+-]*)?$'
)


def assert_no_telemetry_pii_leak(payload, forbidden_values=()):
    """Verify a wire telemetry payload obeys the strict allowlist and leaks no PII."""
    if not isinstance(payload, dict):
        raise AssertionError('Telemetry payload must be a dict.')
    extra_keys = set(payload) - TELEMETRY_WIRE_KEYS
    missing_keys = TELEMETRY_WIRE_KEYS - set(payload)
    if extra_keys or missing_keys:
        raise AssertionError(
            f'Telemetry wire keys drifted: extra={sorted(extra_keys)} missing={sorted(missing_keys)}'
        )
    serialized = json.dumps(payload, sort_keys=True)
    for token in forbidden_values:
        if token and token in serialized:
            raise AssertionError(f'Forbidden local value leaked into telemetry payload: {token!r}')
    for label, pattern in _TELEMETRY_PII_PATTERNS.items():
        match = pattern.search(serialized)
        if match:
            raise AssertionError(f'Sensitive pattern ({label}) leaked into telemetry payload: {match.group(0)!r}')


def validate_pinned_requirements(text, source_name='requirements.txt'):
    """Ensure every requirement line is exact-pinned with == (no ranges or bare names)."""
    violations = []
    pinned_count = 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        if line.startswith('-r ') or line.startswith('--requirement '):
            continue
        if not _PINNED_REQ_RE.fullmatch(line):
            violations.append(f'{source_name}:{lineno}: unpinned or invalid requirement {line!r}')
        else:
            pinned_count += 1
    if pinned_count == 0 and not violations:
        violations.append(f'{source_name}: contains no pinned dependencies')
    return violations


def validate_version_json(data):
    """Validate version.json schema and strict semver/prerelease format."""
    violations = []
    if not isinstance(data, dict):
        return ['version.json must be a JSON object']
    if data.get('app') != 'eznest':
        violations.append(f"version.json 'app' must be 'eznest', got {data.get('app')!r}")
    version = data.get('version')
    if not isinstance(version, str) or not telemetry_output.VERSION.fullmatch(version):
        violations.append(
            f"version.json 'version' must match X.Y.Z[-(alpha|beta|rc).N], got {version!r}"
        )
    channel = data.get('channel')
    if not isinstance(channel, str) or not channel.strip():
        violations.append(f"version.json 'channel' must be a non-empty string, got {channel!r}")
    return violations


def validate_default_server_binding(host, lan, port):
    """Enforce loopback-only default listener (127.0.0.1, LAN off, non-privileged port)."""
    violations = []
    if host != '127.0.0.1':
        violations.append(f'Default listen host must be 127.0.0.1, got {host!r}')
    if lan is not False:
        violations.append(f'Default LAN mode must be False, got {lan!r}')
    if not isinstance(port, int) or not (1024 <= port <= 65535):
        violations.append(f'Default port must be an unprivileged port 1024..65535, got {port!r}')
    return violations


def scan_text_for_secrets(text, rel_path='<memory>'):
    """Scan text for hardcoded tokens or private keys."""
    hits = []
    for label, pattern in _SECRET_PATTERNS.items():
        for match in pattern.finditer(text):
            hits.append(f'{rel_path}: matched {label}')
    return hits


def validate_workflow_hardening(yaml_text, filename='<workflow>'):
    """Validate GitHub Actions least-privilege permissions and checkout credential policy.

    Pure-stdlib parser so CI can execute without adding PyYAML to requirements.txt.
    """
    violations = []
    lines = yaml_text.splitlines()

    # 1. Check top-level permissions block.
    top_perms_found = False
    top_contents_read = False
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            i += 1
            continue
        indent = len(line) - len(line.lstrip(' '))
        if indent == 0 and stripped.startswith('permissions:'):
            top_perms_found = True
            rest = stripped[len('permissions:'):].strip()
            if rest:
                if 'write' in rest:
                    violations.append(f'{filename}:{i + 1}: top-level permissions must not grant write ({rest!r})')
            else:
                j = i + 1
                while j < len(lines):
                    sub = lines[j]
                    sub_stripped = sub.strip()
                    if not sub_stripped or sub_stripped.startswith('#'):
                        j += 1
                        continue
                    sub_indent = len(sub) - len(sub.lstrip(' '))
                    if sub_indent == 0:
                        break
                    if sub_stripped.startswith('contents:'):
                        val = sub_stripped.split(':', 1)[1].strip()
                        if val == 'read':
                            top_contents_read = True
                        else:
                            violations.append(
                                f'{filename}:{j + 1}: top-level contents permission must be read, got {val!r}'
                            )
                    elif ': write' in sub_stripped or sub_stripped.endswith('write'):
                        violations.append(
                            f'{filename}:{j + 1}: top-level permissions must be read-only ({sub_stripped!r})'
                        )
                    j += 1
                i = j
                continue
        i += 1

    if not top_perms_found:
        violations.append(f'{filename}: missing top-level permissions block')
    elif not top_contents_read:
        violations.append(f'{filename}: top-level permissions must declare contents: read')

    # 2. Check every actions/checkout step sets persist-credentials: false.
    checkout_re = re.compile(r'^(?P<indent>\s*)(?:-\s+)?uses:\s*actions/checkout@')
    for idx, line in enumerate(lines):
        match = checkout_re.match(line)
        if not match:
            continue
        step_indent = len(match.group('indent'))
        # Normalize step block indentation: if line starts with '- uses:', sibling keys sit at step_indent + 2.
        is_list_item = line.lstrip(' ').startswith('- ')
        block_boundary = step_indent if is_list_item else max(0, step_indent - 2)
        persist_value = None
        for k in range(idx + 1, len(lines)):
            nxt = lines[k]
            nxt_stripped = nxt.strip()
            if not nxt_stripped or nxt_stripped.startswith('#'):
                continue
            nxt_indent = len(nxt) - len(nxt.lstrip(' '))
            if nxt_indent <= block_boundary or (nxt_indent == step_indent and nxt_stripped.startswith('- ')):
                break
            if nxt_stripped.startswith('persist-credentials:'):
                persist_value = nxt_stripped.split(':', 1)[1].strip().lower()
                break
        if persist_value != 'false':
            violations.append(
                f'{filename}:{idx + 1}: actions/checkout must set persist-credentials: false (got {persist_value!r})'
            )

    # 3. Check any job-level `contents: write` is guarded by an explicit `environment:`.
    in_jobs = False
    current_job = None
    job_indent = None
    job_has_env = False
    job_write_line = None

    def flush_job():
        if current_job and job_write_line is not None and not job_has_env:
            violations.append(
                f'{filename}:{job_write_line}: job {current_job!r} grants contents: write without an environment gate'
            )

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(line) - len(line.lstrip(' '))
        if indent == 0:
            flush_job()
            current_job = None
            job_indent = None
            job_has_env = False
            job_write_line = None
            in_jobs = stripped == 'jobs:'
            continue
        if not in_jobs:
            continue
        if job_indent is None:
            job_indent = indent
        if indent == job_indent and stripped.endswith(':'):
            flush_job()
            current_job = stripped[:-1].strip()
            job_has_env = False
            job_write_line = None
        elif current_job and indent > job_indent:
            if stripped.startswith('environment:'):
                job_has_env = True
            elif stripped == 'contents: write':
                job_write_line = idx + 1
    flush_job()

    return violations


class TelemetryAndStockPrivacyInvariantsTest(unittest.TestCase):
    def _sample_atom(self):
        return {
            'schema': telemetry.SCHEMA,
            'id': 'a' * 64,
            'type': 'nest.created',
            'source': 'eznest',
            'instanceId': 'b' * 32,
            'nestId': 'c' * 32,
            'appVersion': app_info.VERSION,
            'occurredAt': '2026-12-04T12:00:00Z',
            'payload': {
                'materialClass': 'moto_regular',
                'lengthMmBand': '[250,500)',
                'printableWidthMmBand': '[1200,1300)',
                # Private local fields that must NEVER pass through to OUTPUT:
                'jobCodes': ['EZ-998877'],
                'rollId': 'd' * 32,
                'customerName': 'Acme Motorsports LLC',
                'fileName': 'acme-rider-kit-final.pdf',
                'filePath': r'C:\Customers\Acme\acme-rider-kit-final.pdf',
                'price': '$145.00',
                'email': 'orders@acmemoto.example',
                'customMaterialName': 'Secret Holographic Foil',
                'exactLengthMm': 381.25,
                'token': 'osa_' + 'X' * 43,
            },
        }

    def test_telemetry_projection_strips_pii_filenames_prices_and_job_codes(self):
        atom = self._sample_atom()
        projected = telemetry_output.project(atom)
        forbidden = (
            'Acme Motorsports LLC',
            'acme-rider-kit-final.pdf',
            'C:\\Customers',
            '$145.00',
            'orders@acmemoto.example',
            'EZ-998877',
            'Secret Holographic Foil',
            '381.25',
            'd' * 32,
            'osa_' + 'X' * 43,
        )
        assert_no_telemetry_pii_leak(projected, forbidden_values=forbidden)

    def test_negative_control_telemetry_pii_detector_catches_synthetic_leaks(self):
        clean = telemetry_output.project(self._sample_atom())
        cases = [
            ('extra_key', {**clean, 'customerName': 'Jane Doe'}, ()),
            ('filename_in_field', {**clean, 'appVersion': 'order-42.pdf'}, ()),
            ('price_in_field', {**clean, 'materialClass': '$99.50'}, ()),
            ('job_code_in_field', {**clean, 'kind': 'EZ-123456'}, ()),
            ('email_in_field', {**clean, 'kind': 'buyer@shop.example'}, ()),
            ('osa_token_in_field', {**clean, 'kind': 'osa_' + 'Z' * 43}, ()),
            ('explicit_forbidden', {**clean, 'materialClass': 'SecretBrand'}, ('SecretBrand',)),
        ]
        for label, mutated, forbidden in cases:
            with self.subTest(case=label):
                with self.assertRaises(AssertionError):
                    assert_no_telemetry_pii_leak(mutated, forbidden_values=forbidden)

    def test_telemetry_dispatch_defaults_disabled_and_unwired(self):
        sig = inspect.signature(telemetry.dispatch)
        self.assertIs(sig.parameters['enabled'].default, False)
        self.assertIsNone(sig.parameters['registered_schema'].default)
        with tempfile.TemporaryDirectory() as tmp:
            called = []
            sent = telemetry.dispatch(tmp, lambda atom: called.append(atom) or True)
            self.assertEqual(sent, 0)
            self.assertEqual(called, [])

    def test_stock_plain_name_blocks_pii_paths_urls_jobs_tokens_and_hidden_default(self):
        self.assertEqual(stock_output.plain_name('Gloss White 54', show=True), 'Gloss White 54')
        self.assertIsNone(stock_output.plain_name('Gloss White 54', show=False))
        unsafe_names = [
            'customer@example.com',
            'https://example.com/stock',
            'www.example.com',
            r'C:\Users\Shop\vinyl.pdf',
            '/etc/passwd',
            '../secrets',
            'Roll EZ-123456',
            'osa_' + 'A' * 43,
            'Call 512-555-0199',
            'Line\nBreak',
            'X' * (stock_output.NAME_LIMIT + 1),
        ]
        for name in unsafe_names:
            with self.subTest(name=name):
                self.assertIsNone(stock_output.plain_name(name, show=True))


class PinnedDependenciesInvariantsTest(unittest.TestCase):
    def test_repo_requirements_files_are_strictly_pinned(self):
        for rel in ('requirements.txt', 'requirements-build.txt'):
            path = REPO_ROOT / rel
            violations = validate_pinned_requirements(path.read_text(encoding='utf-8'), rel)
            self.assertEqual(violations, [], f'{rel} failed pin check: {violations}')

    def test_negative_control_requirements_validator_catches_unpinned_specs(self):
        bad_cases = [
            ('bare_pkg', 'requests\n'),
            ('gte_range', 'numpy>=2.5.3\n'),
            ('compatible_release', 'pillow~=13.0.0\n'),
            ('wildcard', 'shapely==2.*\n'),
            ('git_url', 'git+https://github.com/example/pkg.git\n'),
            ('empty_file', '# only a comment\n'),
        ]
        for label, content in bad_cases:
            with self.subTest(case=label):
                violations = validate_pinned_requirements(content, f'synthetic-{label}.txt')
                self.assertTrue(violations, f'Expected violation for {label}')


class VersionContractInvariantsTest(unittest.TestCase):
    def test_version_json_is_valid_semver_and_matches_app_info(self):
        data = json.loads((REPO_ROOT / 'version.json').read_text(encoding='utf-8'))
        self.assertEqual(validate_version_json(data), [])
        self.assertEqual(app_info.VERSION, data['version'])

    def test_negative_control_version_validator_catches_malformed_versions(self):
        bad_cases = [
            ('missing_version', {'app': 'eznest', 'channel': 'rc'}),
            ('v_prefix', {'app': 'eznest', 'version': 'v1.0.0', 'channel': 'rc'}),
            ('two_parts', {'app': 'eznest', 'version': '1.0', 'channel': 'rc'}),
            ('bad_prerelease', {'app': 'eznest', 'version': '1.0.0-dev.1', 'channel': 'rc'}),
            ('wrong_app', {'app': 'other', 'version': '1.0.0', 'channel': 'stable'}),
            ('empty_channel', {'app': 'eznest', 'version': '1.0.0', 'channel': ''}),
            ('non_dict', ['1.0.0']),
        ]
        for label, payload in bad_cases:
            with self.subTest(case=label):
                self.assertTrue(validate_version_json(payload), f'Expected violation for {label}')


class SecurityAndOutputDefaultsInvariantsTest(unittest.TestCase):
    def test_server_defaults_are_loopback_only(self):
        server_src = (REPO_ROOT / 'server.py').read_text(encoding='utf-8')
        self.assertIn("HOST = os.environ.get('EZ_NEST_HOST', '127.0.0.1')", server_src)
        self.assertIn("LAN = os.environ.get('EZ_NEST_LAN', '') == '1'", server_src)
        self.assertIn("PORT = int(os.environ.get('EZ_NEST_PORT', '8765'))", server_src)

        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in ('EZ_NEST_HOST', 'EZ_NEST_LAN', 'EZ_NEST_PORT')
        }
        code = (
            'import json, server; '
            'print(json.dumps({"host": server.HOST, "lan": server.LAN, "port": server.PORT}))'
        )
        out = subprocess.check_output(
            [sys.executable, '-c', code],
            cwd=str(REPO_ROOT),
            env=clean_env,
            text=True,
        )
        observed = json.loads(out)
        self.assertEqual(
            validate_default_server_binding(observed['host'], observed['lan'], observed['port']),
            [],
        )

    def test_negative_control_binding_validator_catches_non_loopback_defaults(self):
        bad_cases = [
            ('all_interfaces', '0.0.0.0', False, 8765),
            ('empty_host', '', False, 8765),
            ('lan_ip', '192.168.1.50', False, 8765),
            ('lan_default_true', '127.0.0.1', True, 8765),
            ('privileged_port', '127.0.0.1', False, 80),
        ]
        for label, host, lan, port in bad_cases:
            with self.subTest(case=label):
                self.assertTrue(validate_default_server_binding(host, lan, port))

    def test_launcher_rejects_non_loopback_host_flag(self):
        launcher_src = (REPO_ROOT / 'launcher.py').read_text(encoding='utf-8')
        self.assertIn("if args.host is not None and args.host != '127.0.0.1':", launcher_src)

    def test_output_remote_and_stock_share_flags_default_closed(self):
        self.assertIs(output_remote.READY, False)
        web_js = (REPO_ROOT / 'web.js').read_text(encoding='utf-8')
        self.assertIn('const STOCK_SHARE_ENDPOINT_READY = false;', web_js)

    def test_output_origin_allowlist_and_https_only(self):
        self.assertEqual(shop_deploy.DEFAULT_OUTPUT_URL, 'https://output.jeezlabs.io')
        with patch.dict(os.environ, {'EZ_NEST_OUTPUT_URL': ''}, clear=False):
            self.assertTrue(shop_deploy.output_url_allowed('https://output.jeezlabs.io'))
            self.assertFalse(shop_deploy.output_url_allowed('https://evil.example'))
            self.assertEqual(shop_deploy.normalize_output_base('http://output.jeezlabs.io'), '')
            self.assertEqual(shop_deploy.normalize_output_base('https://output.jeezlabs.io/path'), '')
            self.assertEqual(shop_deploy.normalize_output_base('https://user:pass@output.jeezlabs.io'), '')
            self.assertEqual(shop_deploy.normalize_output_base('https://output.jeezlabs.io?x=1'), '')

    def test_updates_disabled_by_default_and_file_tokens_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / 'github-token').write_text('ghp_' + 'A' * 36, encoding='utf-8')
            (tmp_path / 'shop.json').write_text(
                json.dumps({'githubToken': 'ghp_' + 'B' * 36, 'token': 'ghp_' + 'C' * 36}),
                encoding='utf-8',
            )
            env_patch = {'EZ_NEST_UPDATES': '', 'EZ_NEST_GITHUB_TOKEN': ''}
            with patch.dict(os.environ, env_patch, clear=False):
                os.environ.pop('EZ_NEST_UPDATES', None)
                os.environ.pop('EZ_NEST_GITHUB_TOKEN', None)
                with patch.object(shop_deploy, 'portable_edition', return_value=False):
                    self.assertFalse(shop_deploy.updates_allowed(tmp_path))
                    self.assertEqual(shop_deploy.github_token(tmp_path), '')

    def test_output_gate_grace_and_dev_escape_fail_closed(self):
        self.assertEqual(output_gate.CHECK_IN_MAX_AGE_DAYS, 14)
        self.assertEqual(output_gate.OFFLINE_BANNER_AFTER_DAYS, 3)
        with patch.dict(
            os.environ,
            {'EZ_NEST_DEV_NO_OUTPUT': '1', 'EZ_NEST_OUTPUT_GATE_OPEN': '1'},
            clear=False,
        ):
            os.environ.pop('EZ_NEST_DEV', None)
            self.assertFalse(output_gate.dev_mode())
            self.assertFalse(output_gate.dev_escape())
            self.assertFalse(output_gate.gate_opt_out())

    def test_shop_auth_session_and_lockout_constants_match_security_policy(self):
        self.assertEqual(shop_auth.ABSOLUTE_SECONDS, 8 * 3600)
        self.assertEqual(shop_auth.IDLE_SECONDS, 60 * 60)
        self.assertEqual(shop_auth.LOCK_AFTER, 5)
        self.assertEqual(shop_auth.LOCK_SECONDS, 60)
        self.assertEqual(shop_auth.LOCK_SECONDS * (1 << shop_auth.LOCK_CAP_SHIFT), 64 * 60)


class NoHardcodedSecretsInvariantsTest(unittest.TestCase):
    def test_tracked_non_test_files_contain_no_hardcoded_secrets(self):
        tracked = subprocess.check_output(
            ['git', '-C', str(REPO_ROOT), 'ls-files'],
            text=True,
        ).splitlines()
        all_hits = []
        for rel in tracked:
            if rel.startswith('tests/'):
                continue
            path = REPO_ROOT / rel
            if path.suffix.lower() in _BINARY_SUFFIXES or not path.is_file():
                continue
            text = path.read_text(encoding='utf-8', errors='ignore')
            all_hits.extend(scan_text_for_secrets(text, rel))
        self.assertEqual(all_hits, [], f'Potential hardcoded secrets detected: {all_hits}')

    def test_update_manifest_public_key_is_not_rfc8032_test_vector(self):
        fixture = (REPO_ROOT / 'tests' / 'fixtures' / 'update_manifest_test_key.txt').read_text(encoding='utf-8')
        match = re.search(r'^public\s+([0-9a-f]{64})$', fixture, re.MULTILINE)
        self.assertIsNotNone(match)
        test_pubkey = match.group(1)
        self.assertNotEqual(update_manifest.PUBLIC_KEY.lower(), test_pubkey.lower())

    def test_negative_control_secret_scanner_catches_synthetic_tokens_and_keys(self):
        synthetic_cases = [
            ('github_classic', 'token = "ghp_' + 'a1B2' * 9 + '"'),
            ('github_fine_grained', 'token = "github_pat_' + 'x9Y8_' * 6 + '"'),
            ('pem_key', '-----BEGIN RSA PRIVATE KEY-----\nMIIE...\n-----END RSA PRIVATE KEY-----'),
            ('aws_key', 'AWS_KEY="AKIAIOSFODNN7EXAMPLE"'),
            ('osa_token', 'shop_key = "osa_' + 'Q' * 43 + '"'),
        ]
        for label, sample in synthetic_cases:
            with self.subTest(case=label):
                hits = scan_text_for_secrets(sample, f'synthetic-{label}.py')
                self.assertTrue(hits, f'Secret scanner failed to catch {label}')


class WorkflowHardeningInvariantsTest(unittest.TestCase):
    def test_all_github_workflows_enforce_read_only_defaults_and_no_persist_credentials(self):
        workflow_dir = REPO_ROOT / '.github' / 'workflows'
        workflows = sorted(workflow_dir.glob('*.yml'))
        self.assertGreaterEqual(len(workflows), 1)
        all_violations = []
        for wf in workflows:
            text = wf.read_text(encoding='utf-8')
            all_violations.extend(validate_workflow_hardening(text, wf.name))
        self.assertEqual(all_violations, [], f'Workflow policy violations: {all_violations}')

    def test_negative_control_workflow_validator_catches_policy_violations(self):
        good_wf = (
            'name: Good\n'
            'on: [push]\n'
            'permissions:\n'
            '  contents: read\n'
            'jobs:\n'
            '  test:\n'
            '    runs-on: ubuntu-latest\n'
            '    steps:\n'
            '      - uses: actions/checkout@v7\n'
            '        with:\n'
            '          persist-credentials: false\n'
        )
        self.assertEqual(validate_workflow_hardening(good_wf, 'good.yml'), [])

        bad_cases = [
            ('missing_permissions', good_wf.replace('permissions:\n  contents: read\n', '')),
            ('top_level_write', good_wf.replace('contents: read', 'contents: write')),
            ('write_all', good_wf.replace('permissions:\n  contents: read', 'permissions: write-all')),
            ('missing_persist_credentials', good_wf.replace('        with:\n          persist-credentials: false\n', '')),
            ('persist_credentials_true', good_wf.replace('persist-credentials: false', 'persist-credentials: true')),
            (
                'unguarded_job_write',
                good_wf + (
                    '  release:\n'
                    '    runs-on: ubuntu-latest\n'
                    '    permissions:\n'
                    '      contents: write\n'
                    '    steps:\n'
                    '      - run: echo publish\n'
                ),
            ),
        ]
        for label, mutated in bad_cases:
            with self.subTest(case=label):
                violations = validate_workflow_hardening(mutated, f'{label}.yml')
                self.assertTrue(violations, f'Workflow validator failed to catch {label}')


class ProductionFilesContractInvariantsTest(unittest.TestCase):
    def test_documented_production_limits_and_fail_closed_layer_rules(self):
        self.assertIsNone(import_limits.MAX_PDF_BYTES)
        self.assertEqual(import_limits.MAX_JSON_PDF_BYTES, 256_000_000)
        self.assertEqual(engine.PIECE_CAP, 800)
        self.assertEqual(engine.ORDER_PIECE_CAP, 5000)
        self.assertEqual(pdf_io.MAX_REVIEW_OUTLINES, 5000)

        # Illustrator CreatorInfo metadata is accepted.
        ok_group = DictionaryObject({
            NameObject('/Usage'): DictionaryObject({NameObject('/CreatorInfo'): DictionaryObject()})
        })
        pdf_io.validate_layer_usage(ok_group)

        # Negative controls: conditional print/view layer rules fail closed.
        for forbidden_key in ('/Print', '/View'):
            with self.subTest(layer_rule=forbidden_key):
                bad_group = DictionaryObject({
                    NameObject('/Usage'): DictionaryObject({NameObject(forbidden_key): DictionaryObject()})
                })
                with self.assertRaises(ValueError):
                    pdf_io.validate_layer_usage(bad_group)


def find_csp_html_violations(html_text, source_name='page.html'):
    """Detect inline style attributes, inline event handlers, and inline script/style blocks."""
    from html.parser import HTMLParser

    violations = []

    class _CspScanner(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self._inline_script = False
            self._inline_style = False

        def handle_starttag(self, tag, attrs):
            tag_l = tag.lower()
            line = self.getpos()[0]
            attr_names = []
            for name, _ in attrs:
                if not name:
                    continue
                low = name.lower()
                attr_names.append(low)
                if low == 'style':
                    violations.append(f'{source_name}:{line}: inline style attribute on <{tag_l}> violates style-src self')
                elif low.startswith('on') and len(low) > 2:
                    violations.append(f'{source_name}:{line}: inline event handler {low} on <{tag_l}> violates script-src self')
            if tag_l == 'style':
                self._inline_style = True
                violations.append(f'{source_name}:{line}: inline <style> tag violates style-src self')
            elif tag_l == 'script' and 'src' not in attr_names:
                self._inline_script = True

        def handle_endtag(self, tag):
            tag_l = tag.lower()
            if tag_l == 'script':
                self._inline_script = False
            elif tag_l == 'style':
                self._inline_style = False

        def handle_data(self, data):
            if self._inline_script and data.strip():
                line = self.getpos()[0]
                violations.append(f'{source_name}:{line}: inline <script> body violates script-src self')

    scanner = _CspScanner()
    scanner.feed(html_text)
    scanner.close()
    return violations


_VERSION_TOKEN_RE = re.compile(r'\b\d+\.\d+\.\d+-rc\.\d+\b')


def find_stale_version_copies(text, current_version, source_name):
    """Detect hardcoded pre-release version strings that contradict version.json."""
    violations = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for match in _VERSION_TOKEN_RE.finditer(line):
            found = match.group(0)
            if found != current_version:
                violations.append(
                    f'{source_name}:{lineno}: hardcoded version {found!r} contradicts version.json ({current_version!r})'
                )
    return violations


class CspAndVersionSourceInvariantsTest(unittest.TestCase):
    def test_shipped_html_has_no_inline_styles_scripts_or_handlers(self):
        html_files = ['web.html', 'index.html', 'production.html']
        all_violations = []
        for name in html_files:
            path = REPO_ROOT / name
            if not path.exists():
                continue
            all_violations.extend(find_csp_html_violations(path.read_text(encoding='utf-8'), name))
        self.assertEqual(all_violations, [], f'CSP violations in shipped HTML: {all_violations}')

    def test_negative_control_csp_scanner_catches_inline_violations(self):
        bad_cases = [
            ('inline_style_attr', '<pre id="telemetry-preview" style="white-space:pre-wrap"></pre>'),
            ('inline_onclick', '<button onclick="alert(1)">Click</button>'),
            ('inline_style_tag', '<style>body{color:red}</style>'),
            ('inline_script_body', '<script>window.x = 1;</script>'),
        ]
        for label, snippet in bad_cases:
            with self.subTest(case=label):
                hits = find_csp_html_violations(snippet, f'{label}.html')
                self.assertTrue(hits, f'CSP scanner failed to catch {label}')
        self.assertEqual(
            find_csp_html_violations('<script src="/web.js"></script><pre id="ok"></pre>', 'clean.html'),
            [],
        )

    def test_single_version_source_no_stale_rc_copies_in_entry_files(self):
        current = json.loads((REPO_ROOT / 'version.json').read_text(encoding='utf-8'))['version']
        entry_files = [
            'README.md',
            'START HERE.txt',
            'web.html',
            'index.html',
            'production.html',
            '.github/ISSUE_TEMPLATE/bug_report.yml',
        ]
        all_violations = []
        for rel in entry_files:
            path = REPO_ROOT / rel
            if not path.exists():
                continue
            all_violations.extend(find_stale_version_copies(path.read_text(encoding='utf-8'), current, rel))
        self.assertEqual(all_violations, [], f'Stale hardcoded versions found: {all_violations}')

    def test_negative_control_version_scanner_catches_stale_copies(self):
        hits = find_stale_version_copies('**1.0.0-rc.5** is the shop release candidate.', '1.0.0-rc.10', 'README.md')
        self.assertTrue(hits)
        self.assertEqual(find_stale_version_copies('See version.json for current version.', '1.0.0-rc.10', 'README.md'), [])


_NATIVE_CMD_RE = re.compile(r'^(?:node|python|py|pwsh)\b', re.IGNORECASE)


def validate_windows_shell_fail_fast(yaml_text, filename='<workflow>'):
    """Detect Windows pwsh multi-command run blocks that silently mask native failures.

    On windows-latest, GitHub Actions runs default `run:` steps under pwsh where
    `$PSNativeCommandUseErrorActionPreference` defaults to `$false`. Multiple
    sequential `node`/`python`/`pwsh` calls without `$PSNativeCommandUseErrorActionPreference = $true`
    or an explicit `$LASTEXITCODE` guard after each non-final command will pass
    if an earlier command fails and the last command succeeds.
    """
    violations = []
    lines = yaml_text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if re.match(r'^(?:-\s+)?run:\s*[|>][+-]?\s*$', stripped):
            run_line = i + 1
            run_indent = len(line) - len(line.lstrip(' '))
            block = []
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if nxt.strip() and (len(nxt) - len(nxt.lstrip(' '))) <= run_indent:
                    break
                block.append((j + 1, nxt.strip()))
                j += 1
            strict_native = any(
                re.search(r'\$PSNativeCommandUseErrorActionPreference\s*=\s*\$true', text, re.IGNORECASE)
                for _, text in block
            )
            if not strict_native:
                native_positions = [
                    idx for idx, (_, text) in enumerate(block)
                    if text and not text.startswith('#') and _NATIVE_CMD_RE.match(text)
                ]
                if len(native_positions) > 1:
                    for pos_idx in range(len(native_positions) - 1):
                        start = native_positions[pos_idx]
                        end = native_positions[pos_idx + 1]
                        between = '\n'.join(text for _, text in block[start + 1:end])
                        if '$LASTEXITCODE' not in between:
                            cmd_lineno, cmd_text = block[start]
                            violations.append(
                                f'{filename}:{cmd_lineno} (run block line {run_line}): '
                                f'unguarded multi-command native call {cmd_text!r} can mask non-zero exit on Windows pwsh'
                            )
            i = j
            continue
        i += 1
    return violations


def find_missing_html_bundle_assets(root, html_files, static_names):
    """Ensure every local script/stylesheet referenced by shipped HTML exists and is bundled."""
    root = Path(root)
    static_set = set(static_names)
    violations = []
    asset_re = re.compile(r'''(?:<script[^>]+src|<link[^>]+href)=["']/([^"']+\.(?:js|css))["']''')
    for rel in html_files:
        path = root / rel
        if not path.is_file():
            continue
        for asset in asset_re.findall(path.read_text(encoding='utf-8')):
            if not (root / asset).is_file():
                violations.append(f'{rel}: referenced asset /{asset} does not exist on disk')
            if asset not in static_set:
                violations.append(f'{rel}: referenced asset /{asset} is missing from build_windows.STATIC')
    return violations


class HarnessAndCiParityInvariantsTest(unittest.TestCase):
    def test_ci_workflow_runs_auto_discovered_fast_checks_before_slow_suite_and_fails_fast(self):
        test_yml = (REPO_ROOT / '.github' / 'workflows' / 'test.yml').read_text(encoding='utf-8')
        self.assertIn('python tools/run_fast_checks.py', test_yml)
        self.assertLess(
            test_yml.index('python tools/run_fast_checks.py'),
            test_yml.index('unittest discover'),
            'Fast syntax and Node checks must run before the slow Python/Playwright suite',
        )
        self.assertEqual(validate_windows_shell_fail_fast(test_yml, 'test.yml'), [])

    def test_negative_control_windows_shell_fail_fast_validator_catches_silent_masking(self):
        unsafe_wf = (
            'jobs:\n'
            '  windows:\n'
            '    runs-on: windows-latest\n'
            '    steps:\n'
            '      - name: Check interface syntax\n'
            '        run: |\n'
            '          node --check web.js\n'
            '          node --check tester-results.js\n'
        )
        hits = validate_windows_shell_fail_fast(unsafe_wf, 'unsafe.yml')
        self.assertTrue(hits, 'Expected validator to flag unguarded multi-command node block')
        safe_strict = unsafe_wf.replace(
            '        run: |\n',
            '        run: |\n          $PSNativeCommandUseErrorActionPreference = $true\n',
        )
        self.assertEqual(validate_windows_shell_fail_fast(safe_strict, 'safe-strict.yml'), [])
        safe_guard = unsafe_wf.replace(
            '          node --check web.js\n',
            '          node --check web.js\n          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n',
        )
        self.assertEqual(validate_windows_shell_fail_fast(safe_guard, 'safe-guard.yml'), [])

    def test_fast_checks_discovers_all_js_cjs_and_py_files_including_recent_tests(self):
        sys.path.insert(0, str(REPO_ROOT / 'tools'))
        try:
            import run_fast_checks
        finally:
            sys.path.pop(0)
        cjs = {p.as_posix() for p in run_fast_checks.discover_cjs_tests(REPO_ROOT)}
        self.assertIn('tests/test_cut_label_review.cjs', cjs)
        self.assertIn('tests/test_duplicate_cut_review.cjs', cjs)
        self.assertEqual(
            cjs,
            {'tests/' + p.name for p in (REPO_ROOT / 'tests').glob('test_*.cjs')},
        )
        js = {p.as_posix() for p in run_fast_checks.discover_js_files(REPO_ROOT)}
        for expected in (
            'app.js',
            'inventory-panel.js',
            'material-profile.js',
            'queue-core.js',
            'queue-inventory.js',
            'shop-profiles.js',
            'svg-io.js',
            'web.js',
            'illustrator/bridge-core.js',
            'tests/svg-tests.js',
        ):
            self.assertIn(expected, js)
        py_files = {p.as_posix() for p in run_fast_checks.discover_python_files(REPO_ROOT)}
        self.assertIn('tools/run_fast_checks.py', py_files)
        self.assertIn('pdf_io.py', py_files)

    def test_negative_control_fast_checks_catches_syntax_errors_and_never_masks_earlier_cjs_failure(self):
        import contextlib
        import io
        import shutil
        node = shutil.which('node')
        if not node:
            self.skipTest('node not installed')
        sys.path.insert(0, str(REPO_ROOT / 'tools'))
        try:
            import run_fast_checks
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'tests').mkdir()
            (root / 'bad.py').write_text('def broken(:\n', encoding='utf-8')
            (root / 'bad.js').write_text('function broken( {\n', encoding='utf-8')
            (root / 'tests' / 'test_01_fail.cjs').write_text('process.exit(1);\n', encoding='utf-8')
            (root / 'tests' / 'test_02_pass.cjs').write_text('process.exit(0);\n', encoding='utf-8')
            self.assertTrue(run_fast_checks.check_python_syntax(root))
            self.assertTrue(run_fast_checks.check_js_syntax(root, node=node))
            cjs_failures = run_fast_checks.run_cjs_tests(root, node=node)
            self.assertEqual(len(cjs_failures), 1)
            self.assertIn('tests/test_01_fail.cjs', cjs_failures[0])
            (root / 'tests' / 'test_03_hang.cjs').write_text('process.exit(0);\n', encoding='utf-8')
            timeout = run_fast_checks.subprocess.TimeoutExpired(cmd='node', timeout=60)
            with patch.object(run_fast_checks.subprocess, 'run', side_effect=timeout):
                hang_failures = run_fast_checks.run_cjs_tests(root, node=node)
            self.assertTrue(hang_failures)
            self.assertTrue(all('timed out after 60s' in item for item in hang_failures))
            out_buf, err_buf = io.StringIO(), io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc = run_fast_checks.run_all(root=root, only='all', node=node, stream=out_buf)
            self.assertEqual(rc, 1)
            self.assertIn('tests/test_01_fail.cjs', err_buf.getvalue())

    def test_shipped_html_assets_exist_and_are_bundled_in_build_windows_static(self):
        import build_windows
        html_files = ('web.html', 'index.html', 'production.html')
        self.assertEqual(
            find_missing_html_bundle_assets(REPO_ROOT, html_files, build_windows.STATIC),
            [],
        )
        # Negative control: omitting a referenced script from STATIC must fail.
        reduced = [name for name in build_windows.STATIC if name != 'web.js']
        hits = find_missing_html_bundle_assets(REPO_ROOT, ('web.html',), reduced)
        self.assertTrue(any('web.js' in h for h in hits))


if __name__ == '__main__':
    unittest.main()
