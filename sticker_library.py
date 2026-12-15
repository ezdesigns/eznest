"""Explicitly saved shop sticker mixes. Originals and private drafts stay intact.

Artwork is immutable and local. A preset is a selection of prepared sizes, never
permission to rescale artwork. Counts are per run, not outstanding order stock.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import shutil
import uuid
from contextlib import contextmanager

from job_drafts import key, validate_artwork


@contextmanager
def database(root):
    folder = Path(root) / 'sticker-library'
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / 'mixes.sqlite3', timeout=15)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS mixes (id TEXT PRIMARY KEY, revision TEXT NOT NULL, body TEXT NOT NULL)')
        with db:
            yield db
    finally:
        db.close()


def immutable(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(content).digest():
            raise ValueError('Saved sticker artwork changed. Add the original again.')
        return
    temporary = path.with_name(uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('xb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def copy_document(source, target):
    """Stream large print files; never hold a second PDF-sized buffer in RAM."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        with source.open('rb') as left, target.open('rb') as right:
            while True:
                block = left.read(1024 * 1024)
                if block != right.read(1024 * 1024):
                    raise ValueError('Saved sticker artwork changed. Add the original again.')
                if not block:
                    return
    temporary = target.with_name(uuid.uuid4().hex + '.tmp')
    try:
        with source.open('rb') as reader, temporary.open('xb') as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def stage(root, workspace, data):
    """Only the signed-in designer's imported artwork can enter the shared library."""
    validate_artwork(workspace, data, 'fill')
    if data['format'] == 'pdf' and data.get('reviewed') is not True:
        raise ValueError('Review the sticker cuts before saving a mix.')
    if len(data['parts']) != 1:
        raise ValueError('Save one complete sticker per mix entry.')
    folder = Path(root) / 'sticker-library'
    if data['format'] == 'pdf':
        ident = key(data['documentId'])
        for suffix in ('.pdf', '.json', '.source.pdf'):
            source = Path(workspace) / 'documents' / (ident + suffix)
            if source.exists():
                copy_document(source, folder / 'documents' / source.name)
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf-8')
    asset = hashlib.sha256(raw).hexdigest()
    immutable(folder / 'artwork' / (asset + '.json'), raw)
    return {'asset': asset}


def quantity(value):
    if type(value) is not int or not 1 <= value <= 5000:
        raise ValueError('Enter a whole maximum from 1 to 5000.')
    return value


def text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ValueError('Enter a short ' + label + '.')
    return value.strip()


def read(root):
    with database(root) as db:
        return {'mixes': [dict(json.loads(body), id=ident, revision=revision)
                          for ident, revision, body in db.execute('SELECT id, revision, body FROM mixes ORDER BY rowid')]}


def save(root, payload):
    name = text(payload.get('name'), 'mix name')
    material = text(payload.get('material'), 'material')
    entries = payload.get('entries')
    if not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        raise ValueError('Save between 1 and 100 sticker designs in a mix.')
    clean, formats = [], set()
    for item in entries:
        asset = key(item.get('asset'))
        data = json.loads((Path(root) / 'sticker-library' / 'artwork' / (asset + '.json')).read_text('utf-8'))
        formats.add(data['format'])
        clean.append({'asset': asset, 'name': text(item.get('name'), 'sticker name'),
                      'sets': quantity(item.get('sets')), 'selected': item.get('selected') is not False})
    if len(formats) != 1 or not any(e['selected'] for e in clean):
        raise ValueError('Select at least one sticker; keep PDF and SVG in separate mixes.')
    body = {'name': name, 'material': material, 'format': formats.pop(), 'entries': clean,
            'maxPieces': quantity(payload.get('maxPieces')), 'automatic': payload.get('automatic') is True}
    ident = payload.get('id') or uuid.uuid4().hex
    if not isinstance(ident, str) or len(ident) != 32 or any(c not in '0123456789abcdef' for c in ident):
        raise ValueError('Invalid sticker mix.')
    revision = uuid.uuid4().hex
    with database(root) as db:
        db.execute('BEGIN IMMEDIATE')
        old = db.execute('SELECT revision FROM mixes WHERE id=?', (ident,)).fetchone()
        if (old[0] if old else None) != payload.get('revision'):
            raise ValueError('This mix changed on another PC. Reload saved mixes before saving.')
        # At most one automatic mix per material and artwork format.
        if body['automatic']:
            for other_id, other_raw in db.execute('SELECT id, body FROM mixes WHERE id != ?', (ident,)).fetchall():
                other = json.loads(other_raw)
                if other['material'] == material and other['format'] == body['format'] and other['automatic']:
                    other['automatic'] = False
                    db.execute('UPDATE mixes SET body=?, revision=? WHERE id=?', (json.dumps(other), uuid.uuid4().hex, other_id))
        db.execute('INSERT OR REPLACE INTO mixes VALUES (?, ?, ?)', (ident, revision, json.dumps(body)))
    return dict(body, id=ident, revision=revision)


def load(root, workspace, payload):
    mix = next((m for m in read(root)['mixes'] if m['id'] == payload.get('id')), None)
    if not mix:
        raise ValueError('This sticker mix is unavailable. Reload saved mixes.')
    if mix['material'] != payload.get('material') or mix['format'] != payload.get('format'):
        raise ValueError('Choose a mix saved for this material and file type.')
    entries = []
    folder = Path(root) / 'sticker-library'
    for item in mix['entries']:
        asset = key(item['asset'])
        raw = (folder / 'artwork' / (asset + '.json')).read_bytes()
        if hashlib.sha256(raw).hexdigest() != asset:
            raise ValueError('Saved sticker artwork changed. Add the original again.')
        data = json.loads(raw)
        if data['format'] == 'pdf':
            ident = key(data['documentId'])
            for suffix in ('.pdf', '.json', '.source.pdf'):
                source = folder / 'documents' / (ident + suffix)
                if source.exists():
                    copy_document(source, Path(workspace) / 'documents' / source.name)
        validate_artwork(workspace, data, 'fill')
        entries.append({'id': 'mix-' + uuid.uuid4().hex, 'name': item['name'], 'sourceFile': item['name'],
                        'revision': asset, 'role': 'fill', 'sets': item['sets'], 'selected': item['selected'],
                        'status': 'ready', 'materialId': 'web-roll', 'origin': 'files', 'data': data})
    return {'mix': mix, 'entries': entries}
