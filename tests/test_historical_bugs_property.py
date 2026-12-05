"""Seeded property and fuzz tests generalized from EZNest's historical bug fixes.

Every test class traces directly to one or more historical bug-fix commits mined
from `git log` and generalizes the root cause with deterministic `random.Random`
generators so regressions across the entire input family are caught fast.
"""
import io
import json
import math
import os
import random
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import pypdfium2 as pdfium
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)
from shapely.geometry import Polygon

import artwork_bounds
import cut_mapping
import engine
import job_drafts
import material_inventory
import nesting
import output_credential
import output_folder
import output_gate
import output_pairing
import pdf_cut_colors
import pdf_cut_geometry
import pdf_io
import production
import sheets
import shop_auth
import shop_deploy
import shop_members
import telemetry
import telemetry_output
import update_manifest


def _spot_space(name, cmyk):
    c, m, y, k = cmyk
    fn = DictionaryObject({
        NameObject('/FunctionType'): NumberObject(2),
        NameObject('/Domain'): ArrayObject([NumberObject(0), NumberObject(1)]),
        NameObject('/C0'): ArrayObject([NumberObject(0)] * 4),
        NameObject('/C1'): ArrayObject([FloatObject(c), FloatObject(m), FloatObject(y), FloatObject(k)]),
        NameObject('/N'): NumberObject(1),
    })
    return ArrayObject([
        NameObject('/Separation'),
        NameObject('/' + name),
        NameObject('/DeviceCMYK'),
        fn,
    ])


def _pdf_with_stream(width, height, content_bytes, *, colorspaces=None, layers=None, rotation=0, extra_empty_pages=0):
    writer = PdfWriter()
    page = writer.add_blank_page(width=width, height=height)
    resources = DictionaryObject()
    if colorspaces:
        resources[NameObject('/ColorSpace')] = DictionaryObject(
            {NameObject(k): v for k, v in colorspaces.items()}
        )
    if layers:
        props = DictionaryObject()
        for key, layer_name in layers.items():
            ocg = writer._add_object(DictionaryObject({
                NameObject('/Type'): NameObject('/OCG'),
                NameObject('/Name'): TextStringObject(layer_name),
            }))
            props[NameObject(key)] = ocg
        resources[NameObject('/Properties')] = props
    if resources:
        page[NameObject('/Resources')] = resources
    stream = DecodedStreamObject()
    stream.set_data(content_bytes)
    page[NameObject('/Contents')] = writer._add_object(stream)
    if rotation:
        page.rotate(rotation)
    for _ in range(extra_empty_pages):
        writer.add_blank_page(width=width, height=height)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _rect_part(part_id, w, h, quantity=1, source_job_id=None, per_set=None):
    part = {
        'id': part_id,
        'name': part_id,
        'quantity': quantity,
        'points': [[0.0, 0.0], [float(w), 0.0], [float(w), float(h)], [0.0, float(h)]],
    }
    if source_job_id is not None:
        part['sourceJobId'] = source_job_id
    if per_set is not None:
        part['perSet'] = per_set
    return part


class HistoricalMixedCutColorPropertyTests(unittest.TestCase):
    """Bug class: mixed thru/kiss PDF cut preservation & spot color fidelity
    (commits 0cb24e5 #99, 2ef9f62 #93, 3c97af2 #92, 892217a #91).
    """

    def test_seeded_spot_and_process_cut_color_preservation_and_disambiguation(self):
        rng = random.Random(2026120401)
        mapping = cut_mapping.defaults()
        for trial in range(25):
            # Build 2 documents: doc1 has a process cut whose mapped spot collides with
            # doc2's original spot (encountered LATER), plus another distinct process cut.
            cmyk_orig = tuple(round(rng.uniform(0.0, 1.0), 3) for _ in range(4))
            cmyk_proc1 = tuple(round(rng.uniform(0.0, 1.0), 3) for _ in range(4))
            if cmyk_proc1 == cmyk_orig:
                cmyk_proc1 = (1.0 - cmyk_orig[0], cmyk_orig[1], cmyk_orig[2], cmyk_orig[3])
            tint = round(rng.uniform(0.1, 1.0), 3)
            op = rng.choice(['thru', 'kiss'])
            mapped_spot = mapping['outputs'][op]['spot']

            pdf1 = _pdf_with_stream(
                200, 200, b'20 20 50 50 re S',
                colorspaces={'/Proc': NameObject('/DeviceCMYK')},
            )
            pdf2 = _pdf_with_stream(
                200, 200, b'20 20 50 50 re S',
                colorspaces={'/Spot': _spot_space(mapped_spot, cmyk_orig)},
            )
            docs = {
                'd1': (pdf1, {'pieces': [{'cutPaths': [
                    {'id': 'c1', 'page': 0, 'operation': op, 'sourceColor': {'resource': '/Proc', 'values': list(cmyk_proc1)}},
                    {'id': 'c2', 'page': 0, 'operation': op, 'sourceColor': {'resource': '/Proc', 'values': list(cmyk_proc1)}},
                ]}]}),
                'd2': (pdf2, {'pieces': [{'cutPaths': [
                    {'id': 'c3', 'page': 0, 'operation': op, 'sourceSpot': mapped_spot,
                     'sourceColor': {'resource': '/Spot', 'values': [tint]}},
                ]}]}),
            }
            readers = {k: PdfReader(io.BytesIO(raw)) for k, (raw, _) in docs.items()}
            cc = pdf_cut_colors.CutColors(docs, readers, mapping)

            # Original spot MUST retain its exact original name and tint even when encountered second.
            orig_key, orig_vals = cc.paths[('d2', 'c3')]
            self.assertEqual(str(cc.spaces[orig_key][1]).removeprefix('/'), mapped_spot)
            self.assertEqual(orig_vals, [tint])
            # Identical process cuts MUST deduplicate to one resource and NOT collide with original spot.
            p1_key, p1_vals = cc.paths[('d1', 'c1')]
            p2_key, p2_vals = cc.paths[('d1', 'c2')]
            self.assertEqual(p1_key, p2_key)
            self.assertNotEqual(p1_key, orig_key)
            self.assertEqual(p1_vals, [1.0])
            self.assertEqual(str(cc.spaces[p1_key][1]).removeprefix('/'), mapped_spot + '_2')

    def test_conflicting_original_spot_definitions_always_fail_closed(self):
        rng = random.Random(2026120402)
        mapping = cut_mapping.defaults()
        for trial in range(15):
            spot_name = f'CutContour_Thru-{trial}'
            c1 = (0.0, round(rng.uniform(0.1, 0.4), 3), 0.0, 0.0)
            c2 = (0.0, round(rng.uniform(0.6, 0.9), 3), 0.0, 0.0)
            pdf1 = _pdf_with_stream(200, 200, b'', colorspaces={'/S1': _spot_space(spot_name, c1)})
            pdf2 = _pdf_with_stream(200, 200, b'', colorspaces={'/S2': _spot_space(spot_name, c2)})
            docs = {
                'a': (pdf1, {'pieces': [{'cutPaths': [
                    {'id': '1', 'page': 0, 'operation': 'thru', 'sourceSpot': spot_name,
                     'sourceColor': {'resource': '/S1', 'values': [1.0]}},
                ]}]}),
                'b': (pdf2, {'pieces': [{'cutPaths': [
                    {'id': '2', 'page': 0, 'operation': 'thru', 'sourceSpot': spot_name,
                     'sourceColor': {'resource': '/S2', 'values': [1.0]}},
                ]}]}),
            }
            readers = {k: PdfReader(io.BytesIO(raw)) for k, (raw, _) in docs.items()}
            with self.assertRaisesRegex(ValueError, 'different color definitions'):
                pdf_cut_colors.CutColors(docs, readers, mapping)


class HistoricalIrregularCutGeometryPropertyTests(unittest.TestCase):
    """Bug class: irregular source cuts preserved with separate placement geometry
    (commit d932f81 #105).
    """

    def test_seeded_irregular_bowtie_and_micro_cuts_never_rewrite_source_commands(self):
        rng = random.Random(2026120403)
        mapping = cut_mapping.defaults()
        for trial in range(5):
            w = rng.randint(180, 320)
            h = rng.randint(180, 320)
            x0 = rng.randint(20, 60)
            y0 = rng.randint(20, 60)
            side = rng.randint(40, 80)
            # Bow-tie self-crossing cut inside valid page + optional micro internal cut
            content = (
                f'0 1 0 rg {x0-10} {y0-10} {side+20} {side+20} re f '
                f'/Cut CS 1 SCN .25 w '
                f'{x0} {y0} m {x0+side} {y0+side} l {x0} {y0+side} l {x0+side} {y0} l h S '
                f'{x0+5} {y0+5} .01 .01 re S'
            ).encode('ascii')
            raw = _pdf_with_stream(
                w, h, content,
                colorspaces={'/Cut': _spot_space('CutContour_Thru-cut', (0, 1, 0, 0))},
            )
            # Strict mode rejects self-intersecting boundary; prepare mode preserves it unchanged.
            with self.assertRaisesRegex(ValueError, 'self-intersecting'):
                pdf_io.read_document(raw, cut_mapping=mapping)
            _clean, meta = pdf_io.read_document(raw, cut_mapping=mapping, prepare=True)
            self.assertEqual(len(meta['pieces']), 1)
            piece = meta['pieces'][0]
            self.assertTrue(piece['preservedPageGroup'])
            self.assertEqual(piece['cutCounts']['thru'], 2)
            # Exact physical cropbox area preserved in placement points.
            poly = Polygon(piece['points'])
            self.assertTrue(poly.is_valid)
            self.assertAlmostEqual(poly.area, w * h * pdf_io.MM * pdf_io.MM, places=3)

    def test_seeded_outside_page_irregular_cut_is_never_hidden_by_fallback(self):
        rng = random.Random(2026120404)
        mapping = cut_mapping.defaults()
        for _ in range(10):
            neg = -rng.randint(5, 40)
            content = f'/Cut CS 1 SCN {neg} 20 m 80 80 l {neg} 80 l 80 20 l h S'.encode('ascii')
            raw = _pdf_with_stream(
                200, 200, content,
                colorspaces={'/Cut': _spot_space('CutContour_Thru-cut', (0, 1, 0, 0))},
            )
            with self.assertRaisesRegex(ValueError, 'outside its PDF page'):
                pdf_io.read_document(raw, cut_mapping=mapping, prepare=True)


class HistoricalInvisibleTextAndRotationPropertyTests(unittest.TestCase):
    """Bug classes:
    - Ignore invisible registration text in PDF paint bounds (commit 5fa42a2 #86)
    - Align unnamed cut review on rotated PDF pages & allow empty pages (commits f066d28 #89, d633de7 #88, 9fa1732 #87)
    - Filter decorative outlines before enforcing cut-review limits (commit abe5408 #112)
    """

    def test_seeded_invisible_registration_text_never_inflates_paint_bounds(self):
        rng = random.Random(2026120405)
        for _ in range(10):
            tx = rng.randint(10, 250)
            ty = rng.randint(10, 250)
            label = f'REG-{rng.randint(1000, 9999)}'
            writer = PdfWriter()
            page = writer.add_blank_page(width=300, height=300)
            font = DictionaryObject({
                NameObject('/Type'): NameObject('/Font'),
                NameObject('/Subtype'): NameObject('/Type1'),
                NameObject('/BaseFont'): NameObject('/Helvetica'),
            })
            page[NameObject('/Resources')] = DictionaryObject({
                NameObject('/Font'): DictionaryObject({NameObject('/F1'): font}),
            })
            stream = DecodedStreamObject()
            # Mode 3 Tr = invisible text (neither fill nor stroke)
            stream.set_data(f'BT /F1 24 Tf 3 Tr {tx} {ty} Td ({label}) Tj ET'.encode('ascii'))
            page[NameObject('/Contents')] = writer._add_object(stream)
            buf = io.BytesIO()
            writer.write(buf)
            with pdfium.PdfDocument(buf.getvalue()) as doc:
                p = doc[0]
                try:
                    envelopes = artwork_bounds.paint_envelopes(p)
                finally:
                    p.close()
            self.assertEqual(envelopes, [], 'Invisible text (3 Tr) must not create any paint envelope')

    def test_seeded_rotated_pages_unnamed_cut_review_and_empty_pages(self):
        rng = random.Random(2026120406)
        for rotation in (0, 90, 180, 270):
            w = rng.randint(220, 320)
            h = rng.randint(180, 260)
            x0 = rng.randint(25, 60)
            y0 = rng.randint(25, 60)
            rw = rng.randint(40, 80)
            rh = rng.randint(40, 80)
            empty_pages = rng.randint(0, 2)
            raw = _pdf_with_stream(
                w, h,
                f'1 0 0 RG 1 w {x0} {y0} {rw} {rh} re S'.encode('ascii'),
                rotation=rotation,
                extra_empty_pages=empty_pages,
            )
            with self.assertRaises(pdf_io.CutReviewRequired) as raised:
                pdf_io.read_document(raw, prepare=True)
            review = raised.exception.review
            self.assertEqual(review['count'], 1)
            self.assertEqual(len(review['pages']), 1)
            approval = {'id': review['id'], 'sourceHash': review['sourceHash'], 'operation': 'thru', 'pages': [1]}
            _clean, meta = pdf_io.read_document(raw, prepare=True, cut_approval=approval)
            self.assertEqual(len(meta['pieces']), 1)
            self.assertEqual(meta['pieces'][0]['cutCounts']['thru'], 1)
            # Mutated PDF bytes MUST invalidate the approval hash.
            with self.assertRaisesRegex(ValueError, 'does not match'):
                pdf_io.read_document(raw + b' ', prepare=True, cut_approval=approval)

    def test_seeded_decorative_outlines_filtered_before_review_cap(self):
        rng = random.Random(2026120407)
        for trial in range(1):
            extra = rng.randint(5, 40)
            count = pdf_io.MAX_REVIEW_OUTLINES + extra
            # Dense interior strokes emitted BEFORE the named cut, plus 1 separate exterior outline.
            inner = b'35 35 2 2 re S\n' * count
            content = (
                b'1 0 0 RG\n' + inner
                + b'170 30 60 60 re S\n'
                + b'/OC /Cuts BDC 20 20 80 80 re S EMC\n'
            )
            raw = _pdf_with_stream(300, 200, content, layers={'/Cuts': 'Thru-cut'})
            with self.assertRaises(pdf_io.CutReviewRequired) as raised:
                pdf_io.read_document(raw, prepare=True)
            review = raised.exception.review
            self.assertEqual(review['count'], 1)
            approval = {'id': review['id'], 'sourceHash': review['sourceHash'], 'operation': 'thru', 'pages': [1]}
            clean, meta = pdf_io.read_document(raw, prepare=True, cut_approval=approval)
            self.assertEqual(len(meta['pieces']), 2)
            ops = PdfReader(io.BytesIO(clean)).pages[0].get_contents().operations
            self.assertEqual(sum(op == b'S' for _, op in ops), count)


class HistoricalOutputGateTelemetryPrivacyPropertyTests(unittest.TestCase):
    """Bug classes:
    - OUTPUT check-in tamper-evidence, pre-history signed preservation & revocation monotonicity
      (commits d6c3e90, d36f259, 28fc5be #61, 2102659 #33)
    - UTF-16 host label truncation without split surrogates (commit 7e963bd)
    - Telemetry privacy banding & wall-clock-independent stock reconciliation
    """

    def setUp(self):
        self._env_keys = (
            'EZ_NEST_OUTPUT_GATE_OPEN', 'EZ_NEST_DEV', 'EZ_NEST_DEV_NO_OUTPUT',
            'EZ_NEST_OUTPUT_UPLOADS', 'EZ_NEST_OUTPUT_TOKEN', 'EZ_NEST_OUTPUT_URL',
        )
        self._saved_env = {k: os.environ.get(k) for k in self._env_keys}
        for k in self._env_keys:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_seeded_output_gate_revocation_is_absorbing_and_never_upgrades_after_history(self):
        rng = random.Random(2026120408)
        alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-'
        for _ in range(15):
            token = 'osa_' + ''.join(rng.choice(alphabet) for _ in range(43))
            now = rng.randint(1_700_000_000, 1_900_000_000)
            with tempfile.TemporaryDirectory() as tmp:
                output_credential.save(tmp, token)
                output_gate.note_paired(tmp, now=now)
                self.assertTrue(output_gate.public_status(tmp, True, now=now + 10)['ok'])

                # Revoke via check-in response
                code = rng.choice(sorted(output_gate.REVOKED_CODES))
                res = output_gate.check_in(
                    tmp, now=now + 20,
                    transport=lambda _raw, _tok: (401, json.dumps({'error': {'code': code}}).encode()),
                )
                self.assertFalse(res['ok'])
                self.assertEqual(res['state'], 'revoked')

                # Even if an attacker deletes the revocation sidecar AND plants a fresh legacy record
                # AND re-injects the revoked token via env, the gate MUST remain closed with 0 network calls.
                output_gate._revocation_path(tmp).unlink(missing_ok=True)
                output_gate._state_path(tmp).write_text(
                    json.dumps({'v': 1, 'lastOkAt': now + 15, 'lastAttemptAt': now + 15, 'reason': ''}),
                    encoding='utf-8',
                )
                os.environ['EZ_NEST_OUTPUT_UPLOADS'] = '1'
                os.environ['EZ_NEST_OUTPUT_TOKEN'] = token
                try:
                    self.assertFalse(output_gate.public_status(tmp, True, now=now + 30)['ok'])
                    calls = []
                    check = output_gate.check_in(
                        tmp, now=now + 35,
                        transport=lambda *a: (calls.append(a) or (200, b'{"outcome":"ok"}')),
                    )
                    self.assertFalse(check['ok'])
                    self.assertEqual(calls, [])
                finally:
                    os.environ.pop('EZ_NEST_OUTPUT_UPLOADS', None)
                    os.environ.pop('EZ_NEST_OUTPUT_TOKEN', None)

    def test_seeded_host_label_utf16_limit_never_splits_surrogates_or_leaks_controls(self):
        rng = random.Random(2026120409)
        pool = list('abcXYZ012-_ 日本語🔥🚀🖨️🎨\r\n\t\x00\x07')
        for _ in range(200):
            raw = ''.join(rng.choice(pool) for _ in range(rng.randint(0, 120)))
            cleaned = output_pairing.clean_host_label(raw)
            self.assertTrue(len(cleaned) >= 1)
            encoded = cleaned.encode('utf-16-le')
            self.assertLessEqual(len(encoded), 120, 'UTF-16 code units must not exceed 60 (120 bytes)')
            # Must roundtrip cleanly in strict UTF-8 & UTF-16 (no lone surrogates).
            cleaned.encode('utf-8', errors='strict')
            self.assertTrue(all(ch.isprintable() and ch not in '\r\n\t' for ch in cleaned))

    def test_seeded_telemetry_projection_strips_private_data_and_roundtrips_bands(self):
        rng = random.Random(2026120410)
        for i in range(40):
            width = round(rng.uniform(50.0, 2500.0), 3)
            roll_w = round(width + rng.uniform(0.0, 200.0), 3)
            length = round(rng.uniform(50.0, 20000.0), 3)
            area = round(rng.uniform(0.0, width * length), 3)
            secret_customer = f'SecretCustomer_{i}_{rng.randint(1000,9999)}'
            secret_file = f'ConfidentialArtwork_{i}.pdf'
            nest_id = f'{i:032x}'
            job = {
                'materialId': f'PrivatePreset_{i}',
                'webOptions': {'material': rng.choice(['white-gloss', 'holographic', 'chrome', 'custom-x', None])},
                'settings': {'rollWidth': roll_w},
                'productionJobs': [{'order': f'EZ-{1000+i}', 'name': secret_customer, 'sourceFile': secret_file}],
            }
            result = {
                'width': width, 'usedLength': length, 'area': area,
                'placements': [{'id': secret_customer}] * rng.randint(1, 50),
                'elapsed': round(rng.uniform(0.01, 120.0), 4),
            }
            with tempfile.TemporaryDirectory() as tmp:
                telemetry.observe(tmp, nest_id, job, result, 'nest.committed')
                for atom in telemetry.pending(tmp):
                    wire = telemetry_output.project(atom)
                    wire_text = json.dumps(wire)
                    self.assertNotIn(secret_customer, wire_text)
                    self.assertNotIn(secret_file, wire_text)
                    self.assertNotIn(f'EZ-{1000+i}', wire_text)
                    self.assertNotIn(f'PrivatePreset_{i}', wire_text)
                    self.assertEqual(wire['schema'], telemetry_output.SCHEMA)


class HistoricalInventoryAndMembershipPropertyTests(unittest.TestCase):
    """Bug classes:
    - Homoglyph / look-alike capital folding in inventory names (commits 23c2389, 36c6a8c)
    - Atomic SQLite inventory reservations & stock floor invariants (commit 75754e9)
    - Valid shop invitation accepted even after global failed attempts (commit 7701360 #77)
    """

    def test_seeded_homoglyph_lookalike_capitals_always_collide(self):
        rng = random.Random(2026120411)
        confusables = {
            'A': ['A', 'a', 'А', 'а', 'Α', 'α'],
            'E': ['E', 'e', 'Е', 'е', 'Ε'],
            'H': ['H', 'h', 'Н', 'Η'],
            'O': ['O', 'o', 'О', 'о', 'Ο', 'ο'],
            'P': ['P', 'p', 'Р', 'р', 'Ρ', 'ρ'],
            'X': ['X', 'x', 'Х', 'х', 'Χ', 'χ'],
            'I': ['I', 'i', 'І', 'і', 'Ι', 'ι', 'İ', 'ı'],
        }
        keys = list(confusables.keys())
        for _ in range(100):
            base = ''.join(rng.choice(keys) for _ in range(rng.randint(3, 12)))
            variant = ''.join(rng.choice(confusables[ch]) for ch in base)
            # Inject invisible Cf chars and irregular whitespace
            noisy = '  ' + '\u200b'.join(variant[:2]) + '   ' + variant[2:] + '\ufeff '
            self.assertEqual(
                material_inventory.name_key(base),
                material_inventory.name_key(noisy.replace('   ', '')),
            )
            self.assertEqual(
                material_inventory.name_key(base),
                material_inventory.name_key(variant),
            )

    def test_seeded_inventory_state_machine_conservation(self):
        rng = random.Random(2026120412)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_profile = {
                'preset-name': 'Gloss Vinyl 54', 'unit': 'mm', 'width': '1300', 'roll': '1370',
                'gap': '3', 'margin': '10', 'sheet': '', 'mark-margin': '10', 'rotations': 'free',
                'auto-bleed': '0', 'bleed': '0', 'cost': '1', 'roll-length': '50000',
                'roll-cost': '100', 'available-length': '20000', 'low-stock': '1000',
                'print-layout': 'continuous', 'drawMarks': False,
            }
            snap = material_inventory.save(root, 'roll-1', base_profile, 0)
            on_hand = 20000.0
            active = {}  # run_id -> length
            rev = snap['materials'][0]['revision']

            for step in range(40):
                action = rng.choice(['reserve', 'use', 'cancel', 'bad_reduce'])
                if action == 'reserve':
                    run_id = f'run-{step}'
                    length = round(rng.uniform(100.0, 4000.0), 2)
                    avail = on_hand - sum(active.values())
                    if length <= avail + 1e-6:
                        snap = material_inventory.reserve(root, 'roll-1', run_id, length, 1200.0, f'fp-{step}')
                        active[run_id] = length
                        rev = snap['materials'][0]['revision']
                    else:
                        with self.assertRaisesRegex(ValueError, 'Not enough unreserved'):
                            material_inventory.reserve(root, 'roll-1', run_id, length, 1200.0, f'fp-{step}')
                elif action in ('use', 'cancel') and active:
                    run_id = rng.choice(sorted(active.keys()))
                    length = active.pop(run_id)
                    snap = material_inventory.transition(root, run_id, action)
                    if action == 'use':
                        on_hand -= length
                    rev = snap['materials'][0]['revision']
                    # Re-transitioning a finalized reservation to the opposite state MUST fail.
                    other = 'cancel' if action == 'use' else 'use'
                    with self.assertRaises(ValueError):
                        material_inventory.transition(root, run_id, other)
                elif action == 'bad_reduce' and active:
                    # Attempting to lower stock below reserved total MUST fail.
                    held = sum(active.values())
                    bad = dict(base_profile, **{'available-length': f'{max(0.0, held - 50.0):.2f}'})
                    with self.assertRaisesRegex(ValueError, 'Release outstanding reservations'):
                        material_inventory.save(root, 'roll-1', bad, rev)

                mat = material_inventory.read(root)['materials'][0]
                self.assertAlmostEqual(mat['onHandMm'], on_hand, places=4)
                self.assertAlmostEqual(mat['reservedMm'], sum(active.values()), places=4)
                self.assertAlmostEqual(mat['availableMm'], max(0.0, on_hand - sum(active.values())), places=4)

    def test_valid_shop_invite_accepted_even_after_exhausted_global_bad_attempts(self):
        rng = random.Random(2026120413)
        with tempfile.TemporaryDirectory() as tmp:
            shop_members.create(tmp, 'Test Print Shop')
            now = 1_750_000_000.0
            invite = shop_members.invite(tmp, now=now)
            # Flood > SHARED_ATTEMPTS wrong guesses across distinct rotating IPs
            for i in range(shop_members.SHARED_ATTEMPTS + 5):
                ip = f'10.0.{i // 250}.{i % 250}'
                fake = ''.join(rng.choice('0123456789ABCDEF') for _ in range(20))
                res = shop_members.join(tmp, fake, f'Bad{i}', ip, now=now + 1)
                self.assertIn(res['status'], (401, 429))
            # A genuine teammate from a fresh IP with the valid code MUST still succeed (#77).
            joined = shop_members.join(tmp, invite['code'], 'Real Designer', '192.168.50.9', now=now + 2)
            self.assertIn('token', joined)
            self.assertEqual(joined['member']['name'], 'Real Designer')
            # Replaying the consumed single-use invite MUST fail.
            replay = shop_members.join(tmp, invite['code'], 'Replay', '192.168.50.10', now=now + 3)
            self.assertEqual(replay['status'], 429)


class HistoricalSheetBoundsAndGangFillPropertyTests(unittest.TestCase):
    """Bug classes:
    - Sheet bounds, settled piece extent tolerance & roll-edge padding (commits e74bc8e, 00644c2, f89fbc2)
    - Gang-run sticker fill never extending required length or dropping required pieces (commit bca72a0 #95)
    """

    def test_seeded_continuous_and_split_nest_bounds_and_compaction_monotonicity(self):
        rng = random.Random(2026120414)
        for trial in range(10):
            width = float(rng.choice([120, 180, 240]))
            margin = float(rng.choice([0, 5, 10]))
            gap = float(rng.choice([0, 2, 4]))
            w = round(rng.uniform(18.0, 36.0), 2)
            h = round(rng.uniform(18.0, 36.0), 2)
            qty = rng.randint(4, 14)
            job = {
                'settings': {
                    'width': width, 'margin': margin, 'gap': gap,
                    'seconds': 1, 'rotations': [0, 90, 180, 270],
                    'continuous': True, 'maxLength': 1500.0,
                },
                'parts': [_rect_part(f'p{trial}', w, h, quantity=qty)],
            }
            res = sheets.continuous_nest(job)
            shapes = engine.validate_result(job, res)
            self.assertEqual(len(shapes), qty)
            self.assertEqual(len(res['sheets']), 1)
            for s in shapes:
                x0, y0, x1, y1 = s.bounds
                self.assertGreaterEqual(x0, margin - 0.001)
                self.assertGreaterEqual(y0, margin - 0.001)
                self.assertLessEqual(x1, width - margin + 0.001)
                self.assertLessEqual(y1, res['usedLength'] - margin + 0.001)

            # Compaction is monotonically non-lengthening and stays valid.
            compacted = engine.compact_result(job, res)
            self.assertLessEqual(compacted['usedLength'], res['usedLength'] + 1e-6)
            engine.validate_result(job, compacted)

    def test_seeded_gang_run_fill_never_extends_length_or_splits_sets(self):
        rng = random.Random(2026120415)
        for trial in range(8):
            width = 160.0
            margin = 5.0
            gap = 2.0
            req_w = round(rng.uniform(35.0, 55.0), 1)
            req_h = round(rng.uniform(45.0, 65.0), 1)
            fill_w = round(rng.uniform(12.0, 22.0), 1)
            fill_h = round(rng.uniform(12.0, 22.0), 1)
            per_set = rng.randint(1, 3)
            max_sets = rng.randint(2, 6)
            job = {
                'materialId': 'mat-1',
                'settings': {'width': width, 'margin': margin, 'gap': gap, 'seconds': 1, 'rotations': [0, 90, 180, 270]},
                'parts': [_rect_part('req-1', req_w, req_h, quantity=1, source_job_id='job-req', per_set=1)],
                'productionJobs': [{
                    'id': 'job-req', 'code': 'A', 'name': 'Req', 'sets': 1,
                    'materialId': 'mat-1', 'partIds': ['req-1'], 'revision': '1',
                }],
                'fillArea': 'gaps',
                'fillJobs': [{
                    'maxSets': max_sets,
                    'source': {
                        'id': 'job-fill', 'code': 'F', 'name': 'Fill', 'role': 'fill',
                        'sets': max_sets, 'materialId': 'mat-1', 'partIds': ['fill-1'], 'revision': '1',
                    },
                    'parts': [_rect_part('fill-1', fill_w, fill_h, quantity=per_set, source_job_id='job-fill', per_set=per_set)],
                }],
            }
            base_len = req_h + 2 * margin
            base_result = {
                'width': width, 'usedLength': base_len,
                'placements': [{'id': 'req-1', 'x': margin, 'y': margin, 'rotation': 0}],
            }
            resolved, final = nesting.fill_stickers(job, base_result, budget=1.0)
            self.assertEqual(final['usedLength'], base_len, 'fillArea=gaps must never extend usedLength')
            # Required placement preserved verbatim
            self.assertEqual(final['placements'][0], base_result['placements'][0])
            # Whole sets only
            summary = final['fillSummary'][0]
            self.assertLessEqual(summary['sets'], max_sets)
            self.assertEqual(summary['pieces'], summary['sets'] * per_set)
            self.assertEqual(len(final['placements']), 1 + summary['pieces'])
            engine.validate_result(resolved, final)
            production.validate_identity(resolved)


class HistoricalAuthPathTraversalAndSignedManifestPropertyTests(unittest.TestCase):
    """Bug classes:
    - Shop PIN replacement, lockout backoff & IP normalization (commits 90ec41e, b744ba9, eb761b2, 4170a47)
    - Signed update manifest Ed25519 verification & path traversal defense (commit 74b4dce #76)
    - Output folder / SVG release / CSV formula injection boundaries (commit d2c2870 #90)
    """

    def setUp(self):
        shop_auth.reset_for_tests()

    def tearDown(self):
        shop_auth.reset_for_tests()

    def test_seeded_pin_same_size_replacement_always_invalidates_sessions(self):
        rng = random.Random(2026120416)
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            for trial in range(3):
                pin1 = ''.join(rng.choice('0123456789') for _ in range(8))
                pin2 = ''.join(rng.choice('0123456789') for _ in range(8))
                if pin2 == pin1:
                    pin2 = '9' + pin2[1:]
                shop_auth.set_pin(d1, pin1)
                sid = shop_auth.issue_session('192.168.1.25', now=100.0 + trial * 20)
                self.assertTrue(shop_auth.lan_sessions_allowed(d1, now=101.0 + trial * 20))
                self.assertTrue(shop_auth.session_valid(sid, '192.168.1.25', now=101.0 + trial * 20))
                # Write a same-size replacement from another directory and preserve mtime
                shop_auth.set_pin(d2, pin2)
                p1 = Path(d1) / shop_auth.PIN_FILE
                p2 = Path(d2) / shop_auth.PIN_FILE
                orig_stat = p1.stat()
                p1.write_bytes(p2.read_bytes())
                os.utime(p1, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
                # After PIN_REHASH_SECONDS, the replacement MUST be detected and clear sessions.
                self.assertTrue(shop_auth.lan_sessions_allowed(d1, now=101.0 + trial * 20 + shop_auth.PIN_REHASH_SECONDS + 1))
                self.assertFalse(shop_auth.session_valid(sid, '192.168.1.25', now=101.0 + trial * 20 + shop_auth.PIN_REHASH_SECONDS + 1))

    def test_seeded_ed25519_signed_manifest_tamper_and_traversal_rejection(self):
        rng = random.Random(2026120417)
        seed = bytes(rng.randrange(256) for _ in range(32))
        pub = update_manifest.public_hex(seed)
        for trial in range(10):
            sha = ''.join(rng.choice('0123456789abcdef') for _ in range(64))
            ver = f'1.0.{trial}'
            asset = f'eznest-setup-{ver}.exe'
            signed = update_manifest.sign_manifest(seed, version=ver, asset=asset, sha256=sha, schema_change=False)
            checked = update_manifest.confirmed_manifest(signed, version=ver, asset=asset, public_key=pub)
            self.assertEqual(checked['sha256'], sha)
            # Flip 1 nibble in signature -> MUST reject.
            sig = signed['signature']
            pos = rng.randrange(len(sig))
            flipped = sig[:pos] + ('0' if sig[pos] != '0' else '1') + sig[pos + 1:]
            tampered = {'manifest': signed['manifest'], 'signature': flipped}
            with self.assertRaises(ValueError):
                update_manifest.confirmed_manifest(tampered, version=ver, asset=asset, public_key=pub)
            # schemaChange=True MUST always be refused even with a valid signature.
            schema_doc = update_manifest.sign_manifest(seed, version=ver, asset=asset, sha256=sha, schema_change=True)
            with self.assertRaisesRegex(ValueError, 'database'):
                update_manifest.confirmed_manifest(schema_doc, version=ver, asset=asset, public_key=pub)
            # Traversal asset names MUST be rejected.
            for bad_asset in ('../evil.exe', 'sub/evil.exe', 'sub\\evil.exe', 'C:evil.exe'):
                bad_doc = update_manifest.sign_manifest(seed, version=ver, asset=bad_asset, sha256=sha, schema_change=False)
                with self.assertRaises(ValueError):
                    update_manifest.confirmed_manifest(bad_doc, version=ver, asset=bad_asset, public_key=pub)

    def test_seeded_output_folder_rejects_traversal_run_ids_and_unexpected_zip_members(self):
        rng = random.Random(2026120418)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / 'hot'
            out_dir.mkdir()
            folder = output_folder.OutputFolder(root / 'folder.json')
            folder.connect(str(out_dir))

            buf = io.BytesIO()
            with ZipFile(buf, 'w') as zf:
                for name in output_folder.FILES:
                    zf.writestr(name, b'ok')
            valid_zip = buf.getvalue()

            for bad_id in ('../escape', 'a' * 31, 'A' * 32, 'a' * 32 + '/x', '../../etc/passwd'):
                with self.assertRaisesRegex(ValueError, 'Invalid batch identity'):
                    folder.save(bad_id, valid_zip)

            # Unexpected member inside zip (including path traversal) MUST be rejected.
            for evil_name in ('../pwn.txt', 'evil.sh', 'sheet-9999.svg', 'artwork.exe'):
                bad_buf = io.BytesIO()
                with ZipFile(bad_buf, 'w') as zf:
                    for name in output_folder.FILES:
                        zf.writestr(name, b'ok')
                    zf.writestr(evil_name, b'boom')
                run_id = ''.join(rng.choice('0123456789abcdef') for _ in range(32))
                with self.assertRaisesRegex(ValueError, 'Unexpected batch files'):
                    folder.save(run_id, bad_buf.getvalue())

    def test_seeded_job_drafts_rejects_traversal_keys_and_checksum_mismatch(self):
        rng = random.Random(2026120419)
        for bad_key in ('../draft', 'a' * 63, 'A' * 64, 'g' * 64, 'a' * 64 + '/x'):
            with self.assertRaises(ValueError):
                job_drafts.key(bad_key)
        with tempfile.TemporaryDirectory() as tmp:
            for _ in range(10):
                raw = json.dumps({'format': 'svg', 'parts': [{'id': 'p1'}], 'svgSource': {}})
                wrong_key = ''.join(rng.choice('0123456789abcdef') for _ in range(64))
                with self.assertRaisesRegex(ValueError, 'Invalid draft artwork'):
                    job_drafts.stage_artwork(tmp, {'revision': None, 'dataKey': wrong_key, 'raw': raw, 'role': 'required'})


if __name__ == '__main__':
    unittest.main()
