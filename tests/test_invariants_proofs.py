"""Formal implicit invariant proofs, concrete counterexamples, and regression locks.

Covers all core EZNest modules:
  - nesting.py
  - sheets.py
  - pdf_cut_colors.py
  - pdf_cut_geometry.py
  - output_gate.py
  - shop_auth.py
  - telemetry.py (and telemetry_output.py)
  - production.py
  - shop_deploy.py

Each test documents its invariant verdict:
  - PROVEN: concise proof sketch referencing exact source lines + property check.
  - BROKEN -> FIXED: concrete minimal counterexample that violated the invariant on
    base commit abe5408, now fixed and locked with a generalized property test.
  - BROKEN -> DOCUMENTED: concrete minimal counterexample in a hot-path file
    intentionally not edited on this branch to avoid merge conflict; marked
    @unittest.expectedFailure with exact 1-line surgical patch documented.
"""
import io
import json
import math
import os
import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
)
from shapely.geometry import Polygon

import cut_mapping
import engine
import nesting
import output_credential
import output_gate
import pdf_cut_colors
import pdf_cut_geometry
import production
import sheets
import shop_auth
import shop_deploy
import telemetry
import telemetry_output


def _rect(part_id, w, h, quantity=1, source_job_id=None, per_set=None):
    p = {
        'id': part_id, 'name': part_id, 'quantity': quantity,
        'points': [[0.0, 0.0], [float(w), 0.0], [float(w), float(h)], [0.0, float(h)]],
    }
    if source_job_id is not None:
        p['sourceJobId'] = source_job_id
    if per_set is not None:
        p['perSet'] = per_set
    return p


class NestingInvariantsTests(unittest.TestCase):
    def test_INV_NEST_1_PROVEN_fill_stickers_preserves_required_and_spacing(self):
        """[PROVEN] nesting.fill_stickers(fillArea='gaps'):
        Proof sketch:
          1. Required placements are copied as a prefix (`placed = list(result['placements'])`,
             nesting.py:80) and never mutated or reordered.
          2. Forbidden zone is `unary_union(p.buffer(gap + 0.20, join_style=2))` (nesting.py:91).
             Because miter join_style=2 strictly encloses the round Euclidean buffer of radius
             `gap + 0.20 > gap`, `not forbidden.intersects(candidate)` implies `distance >= gap`.
          3. Whole-set atomicity: `trial_shapes`/`trial_placements` are committed iff
             `len(trial_placements) == per_set` (nesting.py:137-141); otherwise discarded.
          4. Length invariance: `used = result['usedLength']` when `fillArea == 'gaps'`
             (nesting.py:154), and every candidate is clamped inside `[margin, length - margin]`.
        """
        rng = random.Random(3101)
        for i in range(6):
            width, margin, gap = 140.0, 5.0, float(rng.choice([0, 2, 4]))
            req = _rect('r1', 40, 50, quantity=1, source_job_id='jr', per_set=1)
            fill = _rect('f1', 15, 15, quantity=2, source_job_id='jf', per_set=2)
            job = {
                'materialId': 'm1',
                'settings': {'width': width, 'margin': margin, 'gap': gap, 'seconds': 1, 'rotations': [0, 90, 180, 270]},
                'parts': [req],
                'productionJobs': [{'id': 'jr', 'code': 'R', 'name': 'R', 'sets': 1, 'materialId': 'm1', 'partIds': ['r1'], 'revision': '1'}],
                'fillArea': 'gaps',
                'fillJobs': [{
                    'maxSets': 4,
                    'source': {'id': 'jf', 'code': 'F', 'name': 'F', 'role': 'fill', 'sets': 4, 'materialId': 'm1', 'partIds': ['f1'], 'revision': '1'},
                    'parts': [fill],
                }],
            }
            base = {'width': width, 'usedLength': 60.0, 'placements': [{'id': 'r1', 'x': margin, 'y': margin, 'rotation': 0}]}
            resolved, final = nesting.fill_stickers(job, base, budget=1.0)
            self.assertEqual(final['usedLength'], 60.0)
            self.assertEqual(final['placements'][0], base['placements'][0])
            self.assertEqual(final['fillSummary'][0]['pieces'] % 2, 0)
            engine.validate_result(resolved, final)

    @unittest.expectedFailure
    def test_INV_NEST_2_BROKEN_DOCUMENTED_validate_request_allows_missing_production_jobs_with_fill_jobs(self):
        """[BROKEN -> DOCUMENTED for @coordinator; not editing nesting.py to avoid conflict with eznest-perf-sub]
        Implicit invariant: Any job accepted by `nesting.validate_request(job)` must not fail
        with an unhandled `KeyError` or identity violation inside `nesting.fill_stickers`.
        Counterexample on abe5408:
          `job` with required `parts`, non-empty `fillJobs`, and omitted `productionJobs`
          passes `validate_request` (nesting.py:35 only calls `validate_identity(job)` when
          `groups` is truthy), then crashes `fill_stickers` at nesting.py:150 with
          `KeyError: 'productionJobs'` (or fails `validate_identity(resolved)` at line 165 if
          `productionJobs: []`).
        Minimal surgical patch in nesting.py:35:
          Change `if groups:` -> `if groups or fills:`
        """
        job = {
            'materialId': 'mat1',
            'settings': {'width': 100, 'margin': 5, 'gap': 2, 'seconds': 1, 'rotations': [0], 'maxLength': 100},
            'parts': [_rect('r1', 20, 20, quantity=1)],
            'fillJobs': [{
                'maxSets': 1,
                'source': {'id': 'fj1', 'code': 'F1', 'name': 'Fill1', 'role': 'fill', 'sets': 1,
                           'materialId': 'mat1', 'partIds': ['f1'], 'revision': '1'},
                'parts': [_rect('f1', 10, 10, quantity=1, source_job_id='fj1', per_set=1)],
            }],
        }
        with self.assertRaises(ValueError):
            nesting.validate_request(job)


class SheetsInvariantsTests(unittest.TestCase):
    def test_INV_SHEET_1_PROVEN_seam_stitching_and_guillotine_separation(self):
        """[PROVEN] sheets.split_nest & sheets.continuous_nest:
        Proof sketch:
          1. In `split_nest` (sheets.py:109-131), every piece cell is rounded outward to
             `vw >= (x1 - x0) + 0.22`, placed at `x + 0.11 - x0`, and subsequent free rectangles
             begin at `x + vw + gap`. Thus right edge <= `x + vw - 0.11` and next left edge
             >= `x + vw + gap + 0.11`, giving clearance >= `gap + 0.22 > gap`.
          2. In `continuous_nest` strip stitching (sheets.py:56-62), sheet k starts at
             `offset_k = sum_{j<k} (L_j - 2*margin + gap)`. Since sheet j pieces satisfy
             `y <= L_j - margin` and sheet j+1 pieces satisfy `y >= margin`, their stitched
             vertical gap is >= `(offset_j + L_j - margin + gap) - (offset_j + L_j - margin) = gap`,
             and `length = offset_m + 2*margin - gap` preserves exact top/bottom margins.
        """
        rng = random.Random(3201)
        for i in range(6):
            w = float(rng.choice([120, 160]))
            m = float(rng.choice([0, 5]))
            g = float(rng.choice([0, 3]))
            job = {
                'settings': {'width': w, 'margin': m, 'gap': g, 'seconds': 1, 'rotations': [0, 90, 180, 270], 'sheetLength': 90.0},
                'parts': [_rect(f's{i}', 25, 25, quantity=rng.randint(5, 10))],
            }
            res = sheets.split_nest(job)
            self.assertAlmostEqual(sum(s['usedLength'] for s in res['sheets']), res['usedLength'], places=4)
            offset = 0.0
            for idx, s in enumerate(res['sheets']):
                self.assertEqual(s['index'], idx)
                self.assertAlmostEqual(s['offset'], offset, places=4)
                offset += s['usedLength']
            sheets.validate_sheets(job, res)

    def test_INV_SHEET_2_BROKEN_FIXED_validate_sheets_none_sheetLength_and_bool_fields(self):
        """[BROKEN -> FIXED] sheets.validate_sheets:
        Counterexamples on abe5408:
          (a) `settings['sheetLength'] = None` with `continuous = False` caused
              `job['settings'].get('sheetLength', 5000)` to return `None`, crashing with
              `TypeError: unsupported operand type(s) for +: 'NoneType' and 'float'`.
          (b) `sheets[0] = {'index': False, 'offset': False, ...}` bypassed `sheet['index'] != 0`
              and `abs(sheet['offset'] - 0) > 0.001` because `False == 0` in Python.
        """
        base_job = {
            'settings': {'width': 100, 'margin': 5, 'gap': 2, 'seconds': 1, 'rotations': [0], 'sheetLength': None, 'continuous': False},
            'parts': [_rect('p1', 20, 20, quantity=1)],
        }
        good_result = {
            'width': 100, 'usedLength': 30,
            'placements': [{'id': 'p1', 'x': 5, 'y': 5, 'rotation': 0, 'sheet': 0}],
            'sheets': [{'index': 0, 'offset': 0, 'usedLength': 30, 'pieces': 1, 'area': 400}],
        }
        shapes = sheets.validate_sheets(base_job, good_result)
        self.assertEqual(len(shapes), 1)

        # Bool disguised as int/float MUST be rejected.
        for bad_sheet in (
            {'index': False, 'offset': 0, 'usedLength': 30},
            {'index': 0, 'offset': False, 'usedLength': 30},
            {'index': 0, 'offset': float('nan'), 'usedLength': 30},
            {'index': 0, 'offset': float('inf'), 'usedLength': 30},
        ):
            bad_res = dict(good_result, sheets=[bad_sheet])
            with self.assertRaises(ValueError):
                sheets.validate_sheets(base_job, bad_res)


class PdfCutColorsInvariantsTests(unittest.TestCase):
    def test_INV_COLOR_1_PROVEN_two_pass_spot_reservation_prevents_collisions(self):
        """[PROVEN] pdf_cut_colors.CutColors:
        Proof sketch:
          Pass 1 (pdf_cut_colors.py:97-103) registers every original `/Separation` spot
          `names[name] = signature`, raising `ValueError` immediately if any two original
          spots share `name` with different `_signature(space[2:])`.
          Pass 2 (pdf_cut_colors.py:104-118) only renames non-original process cuts via
          `while name in names and names[name] != signature: name = f'{base}_{number}'`.
          Therefore: (i) no original spot is ever renamed; (ii) `names` maps every emitted
          spot name to a unique color definition signature (injectivity); (iii) Pass 2
          terminates in at most `len(names) + 1` iterations.
        """
        rng = random.Random(3301)
        mapping = cut_mapping.defaults()
        mapped_spot = mapping['outputs']['thru']['spot']
        # Original spots occupy BOTH CutContour_Thru-cut AND CutContour_Thru-cut_2!
        writer = PdfWriter()
        page = writer.add_blank_page(width=100, height=100)
        def sep(name, m):
            fn = DictionaryObject({
                NameObject('/FunctionType'): NumberObject(2),
                NameObject('/Domain'): ArrayObject([NumberObject(0), NumberObject(1)]),
                NameObject('/C0'): ArrayObject([NumberObject(0)] * 4),
                NameObject('/C1'): ArrayObject([FloatObject(0), FloatObject(m), FloatObject(0), FloatObject(0)]),
                NameObject('/N'): NumberObject(1),
            })
            return ArrayObject([NameObject('/Separation'), NameObject('/' + name), NameObject('/DeviceCMYK'), fn])
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/ColorSpace'): DictionaryObject({
                NameObject('/Proc'): NameObject('/DeviceCMYK'),
                NameObject('/Orig1'): sep(mapped_spot, 0.9),
                NameObject('/Orig2'): sep(mapped_spot + '_2', 0.8),
            }),
        })
        buf = io.BytesIO(); writer.write(buf)
        raw = buf.getvalue()
        docs = {'d': (raw, {'pieces': [{'cutPaths': [
            {'id': 'proc', 'page': 0, 'operation': 'thru', 'sourceColor': {'resource': '/Proc', 'values': [0.1, 0.2, 0.3, 0.4]}},
            {'id': 'o1', 'page': 0, 'operation': 'thru', 'sourceSpot': mapped_spot, 'sourceColor': {'resource': '/Orig1', 'values': [1.0]}},
            {'id': 'o2', 'page': 0, 'operation': 'thru', 'sourceSpot': mapped_spot + '_2', 'sourceColor': {'resource': '/Orig2', 'values': [1.0]}},
        ]}]})}
        cc = pdf_cut_colors.CutColors(docs, {'d': PdfReader(io.BytesIO(raw))}, mapping)
        proc_key, _ = cc.paths[('d', 'proc')]
        self.assertEqual(str(cc.spaces[proc_key][1]).removeprefix('/'), mapped_spot + '_3')

    def test_INV_COLOR_2_BROKEN_FIXED_malformed_colorspace_arrays_raise_ValueError_not_IndexError(self):
        """[BROKEN -> FIXED] pdf_cut_colors.initial_color & named_process_color:
        Counterexamples on abe5408:
          `initial_color(ArrayObject([]))` and `named_process_color('Cut', ArrayObject([]), [1.0])`
          and `ArrayObject([NameObject('/ICCBased')])` crashed with unhandled `IndexError`.
        """
        for bad_space in (ArrayObject([]), ArrayObject([NameObject('/ICCBased')])):
            with self.assertRaises(ValueError):
                pdf_cut_colors.initial_color(bad_space)
            with self.assertRaises(ValueError):
                pdf_cut_colors.named_process_color('CutContour', bad_space, [1.0])


class PdfCutGeometryInvariantsTests(unittest.TestCase):
    def test_INV_GEOM_1_PROVEN_preserve_page_group_preserves_cuts_and_physical_area(self):
        """[PROVEN] pdf_cut_geometry.preserve_page_group:
        Proof sketch:
          `envelope = box(*map(float, page.cropbox))` (pdf_cut_geometry.py:16) has corners in
          `[x0, x1] x [y0, y1]`. Mapping `(x, y) -> ((x - x0)*MM, (y1 - y)*MM)` is a rigid
          translation + reflection scaled uniformly by `MM`, so all output coordinates are >= 0,
          output area == `cropbox.area * MM^2`, `cutPaths` is stored unmodified, and `cutCounts`
          equals `cut_mapping.counts(piece)`.
        """
        rng = random.Random(3401)
        for _ in range(30):
            x0, y0 = rng.uniform(-50, 50), rng.uniform(-50, 50)
            w, h = rng.uniform(20, 400), rng.uniform(20, 400)
            page = SimpleNamespace(cropbox=[x0, y0, x0 + w, y0 + h])
            paths = [
                {'id': f'c{k}', 'operation': rng.choice(cut_mapping.OPERATIONS), 'commands': [('m', [0, 0])]}
                for k in range(rng.randint(1, 10))
            ]
            snapshot = json.dumps(paths)
            pieces = pdf_cut_geometry.preserve_page_group(page, paths)
            self.assertEqual(len(pieces), 1)
            piece = pieces[0]
            self.assertEqual(json.dumps(piece['cutPaths']), snapshot)
            self.assertEqual(sum(piece['cutCounts'].values()), len(paths))
            poly = Polygon(piece['points'])
            self.assertTrue(poly.is_valid)
            self.assertAlmostEqual(poly.area, w * h * (25.4 / 72) ** 2, places=4)
            for px, py in piece['points']:
                self.assertGreaterEqual(px, -1e-9)
                self.assertGreaterEqual(py, -1e-9)

    def test_INV_GEOM_2_BROKEN_FIXED_nesting_boundary_handles_explicit_None_placementBoundary(self):
        """[BROKEN -> FIXED] pdf_cut_geometry.nesting_boundary:
        Counterexample on abe5408:
          `path = {'pdfPoints': [[0,0],[10,0],[10,10],[0,10]], 'placementBoundary': None}`
          returned an empty 0-area `Polygon()` because `dict.get('placementBoundary', default)`
          returns `None` when the key is present with value `None`.
        """
        pts = [[0, 0], [10, 0], [10, 10], [0, 10]]
        poly = pdf_cut_geometry.nesting_boundary({'pdfPoints': pts, 'placementBoundary': None})
        self.assertFalse(poly.is_empty)
        self.assertAlmostEqual(poly.area, 100.0)


class OutputGateInvariantsTests(unittest.TestCase):
    def setUp(self):
        self._env_keys = (
            'EZ_NEST_OUTPUT_GATE_OPEN', 'EZ_NEST_DEV', 'EZ_NEST_DEV_NO_OUTPUT',
            'EZ_NEST_OUTPUT_UPLOADS', 'EZ_NEST_OUTPUT_TOKEN', 'EZ_NEST_OUTPUT_URL',
        )
        self._saved = {k: os.environ.get(k) for k in self._env_keys}
        for k in self._env_keys:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_INV_GATE_1_PROVEN_clock_skew_expiry_and_token_secrecy(self):
        """[PROVEN] output_gate.public_status:
        Proof sketch:
          `_verdict` (output_gate.py:458-463) requires `0 < last <= stamp`; any `last > stamp`
          returns `open: False, state: 'reconnect'`. `public_status` (output_gate.py:487-496)
          enforces `age >= CHECK_IN_MAX_AGE` -> closed, `OFFLINE_BANNER_AFTER <= age < CHECK_IN_MAX_AGE`
          -> open with banner, `age < OFFLINE_BANNER_AFTER` -> open with `banner=None`.
          Neither `_view`, `_write_signed`, nor `_note_history` ever includes the raw token;
          only `credential_fingerprint(token)` (SHA-256 domain-separated hex) is stored.
        """
        tok = 'osa_' + 'Z' * 43
        t0 = 1_800_000_000
        with tempfile.TemporaryDirectory() as d:
            output_credential.save(d, tok)
            output_gate.note_paired(d, now=t0)
            # Future clock skew (t0 - 1 < t0) -> closed
            self.assertFalse(output_gate.public_status(d, True, now=t0 - 1)['ok'])
            # Fresh (age < 3d) -> ok, no banner
            fresh = output_gate.public_status(d, True, now=t0 + output_gate.OFFLINE_BANNER_AFTER - 1)
            self.assertTrue(fresh['ok'])
            self.assertIsNone(fresh['banner'])
            # Offline grace [3d, 14d) -> ok with banner
            grace = output_gate.public_status(d, True, now=t0 + output_gate.OFFLINE_BANNER_AFTER)
            self.assertTrue(grace['ok'])
            self.assertIsNotNone(grace['banner'])
            # Expired (age >= 14d) -> closed
            expired = output_gate.public_status(d, True, now=t0 + output_gate.CHECK_IN_MAX_AGE)
            self.assertFalse(expired['ok'])
            self.assertEqual(expired['state'], 'reconnect')
            # Token never appears in state/history files or views
            for p in (output_gate._state_path(d), output_gate._history_path(d)):
                self.assertNotIn(tok, p.read_text(encoding='utf-8'))

    def test_INV_GATE_2_BROKEN_FIXED_note_disconnected_preserves_pre_history_revocations(self):
        """[BROKEN -> FIXED] output_gate.note_disconnected:
        Counterexample on abe5408:
          On a computer upgrading from a pre-history signed build (signed `output-checkin.json`
          containing `mac` and `revoked: [fp]`, with no `output-checkin-history.json` yet),
          calling `note_disconnected()` overwrote `output-checkin.json` without first calling
          `_note_history()`, wiping both the revocation fingerprint and signed history.
        """
        tok = 'osa_' + 'A' * 43
        fp = output_gate.credential_fingerprint(tok)
        with tempfile.TemporaryDirectory() as d:
            body = output_gate._signed_body({
                'lastOkAt': 1000, 'lastAttemptAt': 1000, 'reason': '',
                'credential': fp, 'revoked': [fp],
            })
            output_gate._write_state(d, dict(body, mac=output_gate._mac(tok, body)))
            self.assertFalse(output_gate._history_path(d).exists())
            output_gate.note_disconnected(d, now=1010)
            self.assertTrue(output_gate._history_path(d).exists())
            self.assertTrue(output_gate._known_revoked(d, tok))

    def test_INV_GATE_3_BROKEN_FIXED_record_altered_catches_truncated_mac_and_bool_timestamps(self):
        """[BROKEN -> FIXED] output_gate._record_altered & _signed_body:
        Counterexamples on abe5408:
          (a) Truncating `mac` in a signed record from 64 chars to 63 chars made `_record_altered`
              return `False`, downgrading tamper detection from `'revoked'` to `'unchecked'`.
          (b) `_signed_body({'lastOkAt': True, 'lastAttemptAt': True, ...})` preserved `True`
              because `isinstance(True, int)` is `True` in Python.
        """
        tok = 'osa_' + 'B' * 43
        fp = output_gate.credential_fingerprint(tok)
        with tempfile.TemporaryDirectory() as d:
            body = output_gate._signed_body({
                'lastOkAt': 1000, 'lastAttemptAt': 1000, 'reason': '',
                'credential': fp, 'revoked': [],
            })
            good_mac = output_gate._mac(tok, body)
            for tampered_mac in (good_mac[:-1], 'x', '0' * 64, good_mac + '0'):
                output_gate._write_state(d, dict(body, mac=tampered_mac))
                self.assertTrue(output_gate._record_altered(d, tok))
                verdict = output_gate._verdict(d, tok, 1005)
                self.assertFalse(verdict['open'])
                self.assertEqual(verdict['state'], 'revoked')

        clean_body = output_gate._signed_body({
            'lastOkAt': True, 'lastAttemptAt': False, 'reason': '', 'credential': fp, 'revoked': [],
        })
        self.assertIsNone(clean_body['lastOkAt'])
        self.assertIsNone(clean_body['lastAttemptAt'])


class ShopAuthInvariantsTests(unittest.TestCase):
    def setUp(self):
        shop_auth.reset_for_tests()

    def tearDown(self):
        shop_auth.reset_for_tests()

    def test_INV_AUTH_1_PROVEN_backoff_cap_and_session_expiry_bounds(self):
        """[PROVEN] shop_auth.backoff_seconds & session_valid:
        Proof sketch:
          `shift = min(max(int(strikes), 1) - 1, 6)` -> `backoff_seconds` is non-decreasing
          and bounded in `[60, 3840]` for all integers `strikes`.
          `session_valid` checks `record['ip'] == normalize_ip(ip)` and
          `now - issued <= ABSOLUTE_SECONDS` and `now - seen <= IDLE_SECONDS` (shop_auth.py:345).
        """
        prev = 0
        for s in range(-2, 25):
            b = shop_auth.backoff_seconds(s)
            self.assertGreaterEqual(b, prev)
            self.assertLessEqual(b, shop_auth.LOCK_SECONDS * (2 ** shop_auth.LOCK_CAP_SHIFT))
            prev = b
        sid = shop_auth.issue_session('192.168.1.5', now=100.0)
        self.assertTrue(shop_auth.session_valid(sid, '192.168.1.5', now=100.0 + shop_auth.IDLE_SECONDS))
        self.assertFalse(shop_auth.session_valid(sid, '192.168.1.5', now=100.0 + 2 * shop_auth.IDLE_SECONDS + 1))

    def test_INV_AUTH_2_BROKEN_FIXED_non_power_of_two_scrypt_n_rejected_before_login(self):
        """[BROKEN -> FIXED] shop_auth._parse_record:
        Counterexample on abe5408:
          `shop-pin.json` with `n=5000` (not a power of 2) passed `2**12 <= n <= 2**15` so
          `pin_status` returned `'ok'`, then `login_attempt` crashed with unhandled
          `ValueError: n must be a power of 2.`.
        """
        rng = random.Random(3601)
        bad_ns = [5000, 12288, 16385, 16384.5, True, '16384'] + [
            n for n in (rng.randint(4097, 32767) for _ in range(25)) if (n & (n - 1)) != 0
        ]
        with tempfile.TemporaryDirectory() as d:
            for bad_n in bad_ns:
                shop_auth.reset_for_tests()
                (Path(d) / shop_auth.PIN_FILE).write_text(json.dumps({
                    'v': 1, 'policy': 2, 'salt': 'aa' * 16, 'hash': 'bb' * 32,
                    'n': bad_n, 'r': 8, 'p': 1,
                }), encoding='utf-8')
                self.assertEqual(shop_auth.pin_status(d), 'invalid')
                self.assertFalse(shop_auth.pin_configured(d))
                self.assertEqual(shop_auth.login_attempt(d, '192.168.1.10', '12345678'), 'missing')

    def test_INV_AUTH_3_BROKEN_FIXED_normalize_ip_canonicalizes_all_ipv6_and_mapped_forms(self):
        """[BROKEN -> FIXED] shop_auth.normalize_ip:
        Counterexamples on abe5408:
          `'0:0:0:0:0:ffff:127.0.0.1'` and `'::ffff:7f00:1'` did not normalize to `'127.0.0.1'`,
          and `'0:0:0:0:0:0:0:1'` did not normalize to `'::1'`, allowing per-IP lockout/session
          key mismatches across equivalent IP notations.
        """
        for variant in ('127.0.0.1', '::ffff:127.0.0.1', '0:0:0:0:0:ffff:127.0.0.1', '::ffff:7f00:1', '0000:0000:0000:0000:0000:ffff:7f00:0001'):
            self.assertEqual(shop_auth.normalize_ip(variant), '127.0.0.1')
        for variant in ('::1', '0:0:0:0:0:0:0:1', '0000::0001'):
            self.assertEqual(shop_auth.normalize_ip(variant), '::1')
        for variant in ('2001:db8::1', '2001:0db8:0:0::1', '2001:db8:0000:0000:0000:0000:0000:0001'):
            self.assertEqual(shop_auth.normalize_ip(variant), '2001:db8::1')
        # Non-IP strings retain safe fallback
        self.assertEqual(shop_auth.normalize_ip(None), 'unknown')
        self.assertEqual(shop_auth.normalize_ip('  local  '), 'local')


class TelemetryInvariantsTests(unittest.TestCase):
    def test_INV_TEL_1_PROVEN_roll_balance_identities_and_band_projection_roundtrip(self):
        """[PROVEN] telemetry.roll_balance & telemetry.band -> telemetry_output.band:
        Proof sketch:
          1. For `estimated = remaining_mm - consumed`:
             `availableToAllocateMm = max(0, estimated - reserved)` and
             `shortfallMm = max(0, reserved - estimated)` are mutually exclusive
             (`available * shortfall == 0`) and satisfy `available - shortfall == estimated - reserved`.
          2. For every finite `v in [0, 1e12]` and every `(key, step)` in `telemetry_output.BANDS`
             (all steps are exact binary floats: 0.25, 5, 10, 15, 100, 250), `telemetry.band(v, step)`
             produces `'0'` or `'[lo,lo+step)'` which `telemetry_output.band(..., key)` accepts.
        """
        rng = random.Random(3701)
        for key, step in telemetry_output.BANDS.items():
            upper = 100.0 if key == 'unusedPrintablePercentBand' else 1e12
            samples = [0, 0.0, 1e-6, step / 2, step, step * 1.5, upper] + [
                rng.uniform(0.0, min(upper, 1e6)) for _ in range(20)
            ]
            for v in samples:
                b = telemetry.band(v, step)
                projected = telemetry_output.band(b, key)
                self.assertIsNotNone(projected)

        # Roll balance accounting identities
        with tempfile.TemporaryDirectory() as d:
            mkey = '1' * 32
            rid = '2' * 32
            telemetry.record_stock(d, rid, mkey, 5000.0, '3' * 32, 0)
            job = {'materialId': None, 'settings': {}, 'productionJobs': []}
            for i in range(4):
                nid = f'{i+10:032x}'
                res = {'width': 100.0, 'usedLength': 1500.0, 'area': 10000.0, 'placements': [{}]}
                telemetry.observe(d, nid, job, res)
                with telemetry.database(d) as db:
                    snap = json.loads(telemetry.get_nest(db, nid)['snapshot'])
                    snap['materialKey'] = mkey
                    db.execute('UPDATE nests SET snapshot=? WHERE id=?', (json.dumps(snap), nid))
                telemetry.link(d, nid, [], rid)
                telemetry.observe(d, nid, job, res, 'nest.committed')
                if i == 0:
                    telemetry.transition(d, nid, 'queue')
                    telemetry.transition(d, nid, 'printed')
                with telemetry.database(d) as db:
                    bal = telemetry.roll_balance(db, rid)
                    est = bal['remaining_mm'] - bal['confirmedPlannedUseSinceReadingMm']
                    self.assertEqual(bal['availableToAllocateMm'] * bal['shortfallMm'], 0)
                    self.assertAlmostEqual(
                        bal['availableToAllocateMm'] - bal['shortfallMm'],
                        est - bal['reservedMm'],
                        places=6,
                    )

    def test_INV_TEL_2_BROKEN_FIXED_record_stock_int_float_idempotency_and_area_bounds(self):
        """[BROKEN -> FIXED] telemetry.record_stock & telemetry.measurements:
        Counterexamples on abe5408:
          (a) `record_stock(..., remaining_mm=1000, ...)` followed by retry with `1000.0`
              raised `ValueError` because `json.dumps([..., 1000, 0]) != json.dumps([..., 1000.0, 0])`.
          (b) `measurements(job, {'width': 1e12, 'usedLength': 1e12, 'area': 1.0})` succeeded
              with `printableAreaM2 = 1e18`, which then crashed `telemetry.payload(snapshot)`!
        """
        with tempfile.TemporaryDirectory() as d:
            rid, mkey, req = 'a' * 32, 'b' * 32, 'c' * 32
            telemetry.record_stock(d, rid, mkey, 1000, req, 0)
            # Mathematically equal float retry MUST succeed idempotently.
            telemetry.record_stock(d, rid, mkey, 1000.0, req, 0)
            self.assertEqual(telemetry.status(d)['rolls'][0]['remaining_mm'], 1000.0)
            # Different value with same request_id MUST still fail.
            with self.assertRaises(ValueError):
                telemetry.record_stock(d, rid, mkey, 1000.5, req, 0)

        with self.assertRaises(ValueError):
            telemetry.measurements({}, {'width': 1e12, 'usedLength': 1e12, 'area': 1.0})


class ProductionAndShopDeployInvariantsTests(unittest.TestCase):
    def test_INV_PROD_1_PROVEN_csv_formula_neutralization(self):
        """[PROVEN] production.make_package CSV neutralization:
        Proof sketch:
          Every string cell in `piece-checklist.csv` whose `lstrip()` starts with any of
          `('=', '+', '-', '@')` is prefixed with a single quote `'` (production.py:221).
        """
        job = {
            'materialId': 'm1',
            'settings': {'width': 100, 'margin': 5, 'gap': 2, 'seconds': 1, 'rotations': [0]},
            'parts': [_rect('p1', 20, 20, quantity=1, source_job_id='j1', per_set=1)],
            'productionJobs': [{
                'id': 'j1', 'code': 'A', 'name': '=HYPERLINK("http://evil")',
                'customer': '  +1+1', 'order': '-2+3', 'kit': '@SUM(A1)',
                'sets': 1, 'materialId': 'm1', 'partIds': ['p1'], 'revision': '1',
            }],
        }
        res = {'width': 100, 'usedLength': 30, 'placements': [{'id': 'p1', 'x': 5, 'y': 5, 'rotation': 0}]}
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 30"><g id="ez-part-1"/></svg>'
        zbytes, _data = production.make_package(job, res, 'a' * 32, svg, svg)
        from zipfile import ZipFile
        with ZipFile(io.BytesIO(zbytes)) as zf:
            csv_text = zf.read('piece-checklist.csv').decode('utf-8-sig')
        for dangerous in ('\'=HYPERLINK', '\'  +1+1', '\'-2+3', '\'@SUM'):
            self.assertIn(dangerous, csv_text)

    def test_INV_PROD_2_BROKEN_FIXED_media_metadata_rejects_nan_inf_and_negatives(self):
        """[BROKEN -> FIXED] production.media_metadata:
        Counterexample on abe5408:
          `media_metadata({'rollWidthMm': float('nan'), 'printableWidthMm': float('inf'), 'markMarginMm': -5.0})`
          kept all three invalid floats, causing `json.dumps` to emit invalid JSON `NaN`/`Infinity`.
        """
        cleaned = production.media_metadata({
            'name': 'Gloss', 'rollWidthMm': float('nan'),
            'printableWidthMm': float('inf'), 'markMarginMm': -5.0,
        })
        self.assertEqual(cleaned, {'name': 'Gloss'})
        # Valid finite non-negative numbers are still retained.
        good = production.media_metadata({'rollWidthMm': 1370, 'printableWidthMm': 1320.5, 'markMarginMm': 0})
        self.assertEqual(good, {'rollWidthMm': 1370.0, 'printableWidthMm': 1320.5, 'markMarginMm': 0.0})

    def test_INV_PROD_3_BROKEN_FIXED_validate_svg_payload_blocks_animateMotion_and_external_url(self):
        """[BROKEN -> FIXED] production.validate_svg_payload:
        Counterexamples on abe5408:
          `<animateMotion .../>` and `fill="url(https://evil.example/x#g)"` /
          `filter="url(https://evil.example/f#x)"` bypassed the SVG release security boundary.
        """
        blocked = [
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><animateMotion path="M0,0 L10,10"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><handler/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect fill="url(https://evil.example/x#g)"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect filter="URL(\'http://evil.example/f#x\')"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect clip-path="url(javascript:alert(1))"/></svg>',
        ]
        for payload in blocked:
            with self.assertRaises(ValueError):
                production.validate_svg_payload(payload)
        # Local fragment url(#id) MUST remain allowed!
        local_ok = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><defs><linearGradient id="g1"/></defs><rect fill="url(#g1)"/></svg>'
        production.validate_svg_payload(local_ok)

    def test_INV_DEPLOY_1_BROKEN_FIXED_output_url_validators_never_crash_on_bad_ports_or_allow_crlf(self):
        """[BROKEN -> FIXED] shop_deploy.normalize_output_base & allowed_output_request:
        Counterexamples on abe5408:
          `'https://output.jeezlabs.io:bad/api'` and `'https://output.jeezlabs.io:99999/api'`
          raised unhandled `ValueError` instead of returning `''`/`False`, and
          `'https://output.jeezlabs.io/api\\r\\nX: 1'` returned `True`.
        """
        for bad in (
            'https://output.jeezlabs.io:bad',
            'https://output.jeezlabs.io:99999',
            'https://output.jeezlabs.io:bad/api',
            'https://output.jeezlabs.io:99999/api',
            'https://output.jeezlabs.io/api\r\nX-Injected: 1',
            'https://output.jeezlabs.io/api with space',
        ):
            self.assertEqual(shop_deploy.normalize_output_base(bad), '')
            self.assertFalse(shop_deploy.allowed_output_request(bad))
        self.assertTrue(shop_deploy.allowed_output_request('https://output.jeezlabs.io/api/shop/agent/check-in'))


if __name__ == '__main__':
    unittest.main()
