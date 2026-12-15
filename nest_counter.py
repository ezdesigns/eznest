"""Lifetime completed nests, independent of artwork, stock, and OUTPUT accounts."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import uuid

SCHEMA = 'eznest-count/1'
_DATABASE_LOCK = threading.RLock()
DISCLOSURE = ('When sharing is on, eznest sends this completed-nest total and a random installation ID '
              'to OUTPUT for the public counter. No files, filenames, customer details, '
              'or inventory are included. Turn sharing off in Settings; your local count keeps working.')


def installation_sharing_default():
    root = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
    path = root / 'counter-sharing-default'
    try:
        return path.read_text(encoding='utf-8').strip() == '1'
    except FileNotFoundError:
        return True  # Existing installations retain their previous default.
    except OSError:
        return False


def sharing_enabled(directory):
    path = Path(directory) / 'counter-sharing.json'
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return isinstance(value, dict) and value.get('enabled') is True
    except FileNotFoundError:
        return installation_sharing_default()
    except (OSError, ValueError):
        return False


def set_sharing(directory, enabled):
    if type(enabled) is not bool:
        raise ValueError('Choose whether to share the public nest count.')
    # A separate preference never rewrites jobs, inventory or the counter database.
    path = Path(directory) / 'counter-sharing.json'
    with _DATABASE_LOCK:
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'enabled': enabled}) + '\n', encoding='utf-8')
        os.replace(temporary, path)


@contextmanager
def database(directory):
    # All designers and the reporter share one host process. Queue its brief
    # transactions before opening SQLite, rather than letting competing busy
    # handlers starve a writer on slower Windows disks. SQLite still protects
    # against a separate process; no network work is performed under this lock.
    with _DATABASE_LOCK:
        with _database(directory) as db:
            yield db


@contextmanager
def _database(directory):
    path = Path(directory) / 'nest-counter.sqlite3'
    db = sqlite3.connect(path, timeout=2)
    try:
        with db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS identity (singleton INTEGER PRIMARY KEY CHECK(singleton=1), installation_id TEXT NOT NULL, started_at TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0)')
            db.execute('CREATE TABLE IF NOT EXISTS completions (run_id TEXT PRIMARY KEY, root_id TEXT NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS completion_roots ON completions(root_id)')
            db.execute('INSERT OR IGNORE INTO identity(singleton,installation_id,started_at) VALUES(1,?,?)',
                       (str(uuid.uuid4()), datetime.now(timezone.utc).isoformat()))
            yield db
    finally:
        db.close()


def record(directory, run_id, previous_id=None):
    """One successful new nest; improvements alias the original completed run."""
    if not isinstance(run_id, str) or not re.fullmatch('[a-f0-9]{32}', run_id):
        raise ValueError('Invalid nest identity')
    with database(directory) as db:
        old = db.execute('SELECT root_id FROM completions WHERE run_id=?', (previous_id,)).fetchone()
        root = old[0] if old else run_id
        db.execute('INSERT OR IGNORE INTO completions VALUES(?,?)', (run_id, root))


def reporting_allowed(directory):
    # Existing explicit privacy choices remain effective; no OUTPUT account is linked.
    if not sharing_enabled(directory):
        return False
    choice = os.environ.get('EZ_NEST_COUNTER_UPLOADS', '')
    if choice == '0' or os.environ.get('EZ_NEST_DEV') == '1':
        return False
    # An owner can enable counts alone while keeping all OUTPUT activity off.
    if choice == '1':
        return True
    # Local-only's default OUTPUT gate is not a choice about community counts.
    # The launcher uses local-default only when it did not inherit an opt-out.
    if os.environ.get('EZ_NEST_OUTPUT_UPLOADS') == '0' and choice != 'local-default':
        return False
    path = Path(directory) / 'telemetry.sqlite3'
    if path.exists():
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                row = db.execute('SELECT value FROM metadata WHERE key=?', ('output_consent',)).fetchone()
                choice = json.loads(row[0]) if row else {}
                if choice.get('revision', 0) > 0 and choice.get('enabled') is False:
                    return False
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return False
    return True


def snapshot(directory):
    with database(directory) as db:
        ident, started, acknowledged = db.execute('SELECT installation_id,started_at,acknowledged FROM identity WHERE singleton=1').fetchone()
        total = db.execute('SELECT COUNT(DISTINCT root_id) FROM completions').fetchone()[0]
    return {'installationId': ident, 'completedNests': total, 'startedAt': started, 'acknowledged': acknowledged}


def status(directory):
    value = snapshot(directory)
    return {'completedNests': value['completedNests'], 'startedAt': value['startedAt'],
            'sharingEnabled': sharing_enabled(directory),
            'reporting': 'automatic' if reporting_allowed(directory) else 'paused', 'disclosure': DISCLOSURE}


def transport(payload):
    # Fixed HTTPS origin, no redirects/cookies/credentials; bounded response and timeout.
    connection = http.client.HTTPSConnection('output.jeezlabs.io', timeout=5)
    try:
        connection.request('POST', '/api/community/eznest', json.dumps(payload).encode(),
                           {'Content-Type': 'application/json', 'User-Agent': 'EzNest-CommunityCounter/1'})
        response = connection.getresponse()
        raw = response.read(1025)
        if response.status != 200 or len(raw) > 1024:
            raise ValueError('Counter report not accepted')
        return json.loads(raw)
    finally:
        connection.close()


def send_once(directory, *, send=transport, paused=lambda: False):
    if paused() or not reporting_allowed(directory):
        return False
    value = snapshot(directory)
    if value['completedNests'] <= value['acknowledged']:
        return False
    payload = {key: value[key] for key in ('installationId', 'completedNests')}
    # Drain a long offline backlog in bounded increments accepted by the receiver.
    payload['completedNests'] = min(value['completedNests'], value['acknowledged'] + 500)
    payload['schema'] = SCHEMA
    if paused() or not reporting_allowed(directory):
        return False
    receipt = send(payload)
    if (not isinstance(receipt, dict) or receipt.get('schema') != SCHEMA
            or type(receipt.get('acceptedNests')) is not int
            or receipt['acceptedNests'] < payload['completedNests']
            or receipt['acceptedNests'] > 10000000):
        raise ValueError('Invalid counter receipt')
    with database(directory) as db:
        db.execute('UPDATE identity SET acknowledged=MAX(acknowledged,?) WHERE singleton=1', (min(value['completedNests'], receipt['acceptedNests']),))
    return True


def run(directory, stop, paused=lambda: False):
    delay = 60
    while not stop.wait(delay):
        try:
            send_once(directory, paused=paused)
            delay = 300
        except Exception:
            # No exception or network failure can stop a nest or alter stock.
            delay = min(3600, delay * 2)
