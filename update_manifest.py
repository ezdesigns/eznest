"""Check a shop update manifest signed with an offline key.

PUBLIC_KEY is the pin. The matching private key is not in this repository.
A release with no manifest, or a manifest marked as a database change, is refused.
The download is kept only when its hash matches the signed manifest.

Ed25519 is implemented here, not with the cryptography package. That package is
not a dependency, and adding it would pull a native library into every shop
installer. This module is sign and verify only, and tests check it against the
RFC 8032 vectors. The private key never lives in this file.
"""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

ASSET = 'update-manifest.json'
UNSIGNED_NAME = 'update-manifest-unsigned.json'
MAX_BYTES = 4096
EXPIRY_DAYS = 180
MISSING = 'This release has no update manifest. It was not installed.'
UNCHECKED = 'This update manifest could not be checked. It was not installed.'
SCHEMA = 'This release changes the shop database. It was not installed.'

# TODO(Ezven): Replace PLACEHOLDER with the 64-character hex Ed25519 public key
# from the keypair you generate offline. See docs/update-signing.md.
# Do not generate the private key in this repository or in CI, and do not commit it.
# Until this pin is a real public key, every manifest fails closed and no download
# notice is shown.
PUBLIC_KEY = 'PLACEHOLDER'


class UpdateRejected(ValueError):
    """A release the shop must not offer or install. reason is a short log label."""

    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


def _reject(message, reason):
    raise UpdateRejected(message, reason)

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _sha512(data):
    return hashlib.sha512(data).digest()


def _inv(value):
    value %= _P
    if value == 0:
        raise ZeroDivisionError
    return pow(value, _P - 2, _P)


def _recover_x(y, sign):
    if y >= _P:
        return None
    y2 = y * y % _P
    try:
        x2 = (y2 - 1) * _inv(_D * y2 + 1) % _P
    except ZeroDivisionError:
        return None
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _I % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _point_add(first, second):
    x1, y1, z1, t1 = first
    x2, y2, z2, t2 = second
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = (2 * _D * t1 * t2) % _P
    d = (2 * z1 * z2) % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _point_mul(scalar, point):
    result = (0, 1, 1, 0)
    addend = point
    while scalar:
        if scalar & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        scalar >>= 1
    return result


def _encode(point):
    x, y, z, _t = point
    inv_z = _inv(z)
    x, y = x * inv_z % _P, y * inv_z % _P
    raw = bytearray(y.to_bytes(32, 'little'))
    raw[31] |= (x & 1) << 7
    return bytes(raw)


def _decode(raw):
    if len(raw) != 32:
        return None
    value = int.from_bytes(raw, 'little')
    sign = (value >> 255) & 1
    y = value & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def _clamp(raw):
    scalar = int.from_bytes(raw, 'little')
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return scalar


def _affine(point):
    x, y, z, _t = point
    inv_z = _inv(z)
    return (x * inv_z % _P, y * inv_z % _P)


def generate_seed():
    return secrets.token_bytes(32)


def public_bytes(seed):
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise ValueError('Signing key must be 32 bytes.')
    scalar = _clamp(_sha512(bytes(seed))[:32])
    return _encode(_point_mul(scalar, _base_point()))


def public_hex(seed):
    return public_bytes(seed).hex()


def _base_point():
    y = (4 * _inv(5)) % _P
    x = _recover_x(y, 0)
    return (x, y, 1, x * y % _P)


def sign(seed, message):
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise ValueError('Signing key must be 32 bytes.')
    if not isinstance(message, (bytes, bytearray)):
        raise ValueError('Manifest bytes are required.')
    digest = _sha512(bytes(seed))
    scalar = _clamp(digest[:32])
    prefix = digest[32:]
    public = _encode(_point_mul(scalar, _base_point()))
    nonce = int.from_bytes(_sha512(prefix + bytes(message)), 'little') % _L
    commitment = _encode(_point_mul(nonce, _base_point()))
    challenge = int.from_bytes(_sha512(commitment + public + bytes(message)), 'little') % _L
    proof = (nonce + challenge * scalar) % _L
    return commitment + proof.to_bytes(32, 'little')


def verify(public_key, message, signature):
    key = _hex_bytes(public_key, 32)
    sig = _hex_bytes(signature, 64)
    if key is None or sig is None or not isinstance(message, (bytes, bytearray)):
        return False
    point = _decode(key)
    commitment = _decode(sig[:32])
    proof = int.from_bytes(sig[32:], 'little')
    if point is None or commitment is None or proof >= _L:
        return False
    challenge = int.from_bytes(_sha512(sig[:32] + key + bytes(message)), 'little') % _L
    left = _point_mul(proof, _base_point())
    right = _point_add(commitment, _point_mul(challenge, point))
    return _affine(left) == _affine(right)


def _hex_bytes(value, size):
    if isinstance(value, (bytes, bytearray)) and len(value) == size:
        return bytes(value)
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if len(text) != size * 2 or any(character not in '0123456789abcdef' for character in text):
        return None
    return bytes.fromhex(text)


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    if not isinstance(value, str) or len(value) != 20 or not value.endswith('Z'):
        return None
    try:
        parsed = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return parsed


def default_expiry(now=None, days=180):
    moment = _now() if now is None else now
    return (moment + timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')


def _version_key(text):
    import shop_deploy
    return shop_deploy._numbers(text)


def _below(version, minimum):
    """True when version is older than minimum. Unreadable pairs are below unless identical."""
    try:
        return _version_key(version) < _version_key(minimum)
    except (TypeError, ValueError):
        return version != minimum


def canonical(manifest):
    payload = {
        'asset': manifest['asset'],
        'expiresAt': manifest['expiresAt'],
        'minVersion': manifest['minVersion'],
        'schemaChange': manifest['schemaChange'],
        'sha256': manifest['sha256'],
        'version': manifest['version'],
    }
    return json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('ascii')


def sign_manifest(seed, *, version, asset, sha256, schema_change, min_version=None, expires_at=None):
    if schema_change is not True and schema_change is not False:
        raise ValueError('schema_change must be true or false.')
    if not isinstance(sha256, str):
        raise ValueError('A SHA-256 hex digest is required.')
    if min_version is None:
        min_version = version
    if expires_at is None:
        expires_at = default_expiry()
    if not isinstance(min_version, str) or not isinstance(expires_at, str):
        raise ValueError('min_version and expires_at are required.')
    body = {
        'asset': asset,
        'expiresAt': expires_at,
        'minVersion': min_version,
        'schemaChange': schema_change,
        'sha256': sha256.strip().lower(),
        'version': version,
    }
    return {'manifest': body, 'signature': sign(seed, canonical(body)).hex()}


def unsigned_payload(*, version, asset, sha256, min_version=None, expires_at=None, schema_change=False):
    """The file release automation writes. The owner signs this payload offline."""
    if min_version is None:
        min_version = version
    if expires_at is None:
        expires_at = default_expiry()
    return {
        'asset': asset,
        'expiresAt': expires_at,
        'minVersion': min_version,
        'schemaChange': bool(schema_change),
        'sha256': sha256.strip().lower(),
        'version': version,
    }


def remembered_minimum(directory):
    """Return the saved floor.

    A missing file has no saved floor. A file that is present but unreadable
    is rejected.
    """
    path = Path(directory) / 'updates' / 'minimum-version.json'
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError) as error:
        raise UpdateRejected(UNCHECKED, 'floor unreadable') from error
    value = data.get('minVersion') if isinstance(data, dict) else None
    if not isinstance(value, str) or not value:
        _reject(UNCHECKED, 'floor unreadable')
    return value


def remember_minimum(directory, min_version):
    """Raise the revoked-below floor. An older manifest cannot lower it."""
    if not isinstance(min_version, str) or not min_version:
        try:
            return remembered_minimum(directory)
        except UpdateRejected:
            return None
    try:
        current = remembered_minimum(directory)
    except UpdateRejected:
        current = None
    if current is not None and not _below(current, min_version):
        return current
    path = Path(directory) / 'updates' / 'minimum-version.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps({'minVersion': min_version}) + '\n', encoding='utf-8')
    temporary.replace(path)
    return min_version


def below_remembered_minimum(directory, version, installed=None):
    """True when version is older than the floor.

    A missing floor file uses the installed version. An unreadable file is rejected.
    """
    floor = remembered_minimum(directory)
    if floor is None:
        if not isinstance(installed, str) or not installed:
            return False
        floor = installed
    return _below(version, floor)


def confirmed_manifest(document, *, version, asset, public_key=None, installed=None):
    """Return the checked manifest, or raise UpdateRejected with a short message.

    The signature is checked before the version, file name, or hash is trusted.
    A bad signature is rejected even when the unsigned fields look right.
    """
    if not isinstance(document, dict) or not isinstance(version, str) or not isinstance(asset, str):
        _reject(UNCHECKED, 'bad signature')
    manifest = document.get('manifest')
    signature = document.get('signature')
    if not isinstance(manifest, dict) or not isinstance(signature, str):
        _reject(UNCHECKED, 'bad signature')
    schema = manifest.get('schemaChange')
    name = manifest.get('asset')
    digest = manifest.get('sha256')
    found = manifest.get('version')
    minimum = manifest.get('minVersion')
    expires = manifest.get('expiresAt')
    if schema is not True and schema is not False:
        _reject(UNCHECKED, 'bad signature')
    if (not isinstance(name, str) or not name or name != Path(name).name
            or any(mark in name for mark in '/\\:')):
        _reject(UNCHECKED, 'bad signature')
    if not isinstance(found, str) or not isinstance(minimum, str) or not isinstance(digest, str):
        _reject(UNCHECKED, 'bad signature')
    digest = digest.strip().lower()
    if len(digest) != 64 or any(character not in '0123456789abcdef' for character in digest):
        _reject(UNCHECKED, 'bad signature')
    if _stamp(expires) is None:
        _reject(UNCHECKED, 'bad signature')
    signature = signature.strip().lower()
    if len(signature) != 128 or any(character not in '0123456789abcdef' for character in signature):
        _reject(UNCHECKED, 'bad signature')
    body = {
        'asset': name,
        'expiresAt': expires,
        'minVersion': minimum,
        'schemaChange': schema,
        'sha256': digest,
        'version': found,
    }
    try:
        message = canonical(body)
    except UnicodeEncodeError as error:
        raise UpdateRejected(UNCHECKED, 'bad signature') from error
    key = PUBLIC_KEY if public_key is None else public_key
    if not verify(key, message, signature):
        _reject(UNCHECKED, 'bad signature')
    if found != version:
        _reject(UNCHECKED, 'tag mismatch')
    if name != asset:
        _reject(UNCHECKED, 'bad signature')
    if _stamp(expires) <= _now():
        _reject(UNCHECKED, 'expired')
    if _below(found, minimum):
        _reject(UNCHECKED, 'below min_version')
    # installed is the version the shop is running. Below minVersion, this release is required.
    required = isinstance(installed, str) and bool(installed) and _below(installed, minimum)
    if schema is True:
        _reject(SCHEMA, 'database change')
    return {
        'asset': name,
        'expiresAt': expires,
        'minVersion': minimum,
        'schemaChange': False,
        'sha256': digest,
        'version': found,
        'signature': signature,
        'required': required,
    }


def check_stored_manifest(stored, *, version, asset, public_key=None, installed=None):
    """Check a manifest dict that already includes its signature field."""
    if not isinstance(stored, dict):
        raise ValueError(UNCHECKED)
    return confirmed_manifest(
        {'manifest': stored, 'signature': stored.get('signature')},
        version=version,
        asset=asset,
        public_key=public_key,
        installed=installed,
    )
