"""Synthetic shop used by disposable installer acceptance tests; no customer data."""
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import job_drafts
import material_inventory as inventory
import shop_members as members
import nest_counter
import telemetry


def seed(data):
    data = Path(data)
    # Never publish synthetic fixture counts, including from a restarted
    # service whose environment does not inherit the test runner's flags.
    with telemetry.database(data) as db:
        db.execute('INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)',
                   ('output_consent', json.dumps({'enabled': False, 'revision': 1})))
    nest_counter.record(data, 'a' * 32)
    nest_counter.record(data, 'b' * 32, 'a' * 32)
    nest_counter.record(data, 'c' * 32)
    nest_counter.set_sharing(data, False)
    shop = members.create(data, 'Installer acceptance shop')
    joined = members.join(data, members.invite(data)['code'], 'Test designer', 'fixture')
    revoked = members.join(data, members.invite(data)['code'], 'Removed designer', 'fixture')
    members.revoke(data, revoked['member']['id'])
    profile = {'preset-name': 'Acceptance roll', 'unit': 'mm', 'width': '500',
               'roll': '510', 'available-length': '1000', 'roll-length': '5000',
               'gap': '2', 'margin': '5', 'mark-margin': '0', 'sheet': '1000',
               'rotations': '0,90,180,270', 'auto-bleed': '0', 'bleed': '0',
               'cost': '', 'roll-cost': '', 'low-stock': '200', 'print-layout': 'sections'}
    inventory.save(data, 'acceptance-roll', profile, 0)
    inventory.reserve(data, 'acceptance-roll', 'used-job', 100, 500, 'used-layout')
    inventory.transition(data, 'used-job', 'use')
    inventory.reserve(data, 'acceptance-roll', 'waiting-job', 200, 500, 'waiting-layout')
    workspace = data / 'designers' / ('member-' + joined['member']['id'])
    workspace.mkdir(parents=True)
    artwork = json.dumps({'format': 'svg', 'parts': [{'id': 'sticker'}],
                         'svgSource': {'xml': '<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>'}})
    key = hashlib.sha256(artwork.encode()).hexdigest()
    job_drafts.save(workspace, {'revision': None, 'entries': [
        {'id': 'sticker', 'name': 'Synthetic sticker.svg', 'sourceFile': 'Synthetic sticker.svg',
         'role': 'required', 'sets': 1000, 'dataKey': key}],
        'fields': {'material': 'acceptance-roll', 'nesting-effort': '5'}, 'assets': {key: artwork}})
    return {'shop': shop['id'], 'member': joined['member'], 'token': joined['token'],
            'revokedToken': revoked['token'], 'inventory': inventory.read(data),
            'draft': job_drafts.public(workspace), 'counter': nest_counter.snapshot(data),
            'sharing': nest_counter.sharing_enabled(data),
            'consent': consent(data),
            'files': {str(p.relative_to(data)): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in workspace.rglob('*') if p.is_file()}}


def consent(data):
    with telemetry.database(data) as db:
        row = db.execute('SELECT value FROM metadata WHERE key=?', ('output_consent',)).fetchone()
    return json.loads(row[0]) if row else None


def check(data, expected):
    data = Path(data)
    assert members.status(data)['id'] == expected['shop'], 'Shop identity changed'
    assert members.member(data, expected['token']) == expected['member'], 'Returning designer needs to rejoin'
    assert members.member(data, expected['revokedToken']) is None, 'Revoked access was restored'
    assert len(members.status(data, admin=True)['members']) == 1, 'Membership changed'
    assert inventory.read(data) == expected['inventory'], 'Stock or reservations changed'
    assert nest_counter.snapshot(data) == expected['counter'], 'Nest count or installation identity changed'
    assert nest_counter.sharing_enabled(data) is False, 'Public nest counter opt-out changed'
    assert expected.get('sharing') is False, 'Fixture did not record the public counter opt-out'
    assert consent(data) == expected['consent'], 'OUTPUT activity-sharing preference changed'
    assert expected['consent'] == {'enabled': False, 'revision': 1}, 'Fixture did not record the sharing opt-out'
    workspace = data / 'designers' / ('member-' + expected['member']['id'])
    assert job_drafts.public(workspace) == expected['draft'], 'Saved upload changed'
    for name, digest in expected['files'].items():
        assert hashlib.sha256((data / name).read_bytes()).hexdigest() == digest, 'Saved artwork changed'


if __name__ == '__main__':
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('Installer fixture CLI is restricted to disposable GitHub-hosted runners.')
    action, directory, evidence = sys.argv[1:]
    if action == 'seed':
        Path(evidence).write_text(json.dumps(seed(directory)), encoding='utf-8')
    elif action == 'check':
        check(directory, json.loads(Path(evidence).read_text(encoding='utf-8')))
    else:
        raise SystemExit('Unknown fixture action')
    print('Synthetic shop, sign-in, stock, reservations, saved upload, nest count and privacy choices verified.')
