"""Match a Windows code-signing publisher by certificate subject.

Azure Artifact Signing replaces the certificate every few days. The subject
stays the same, so a pin names that subject and does not trust a thumbprint.
A file that still contains only a 40-character thumbprint keeps the old check.
"""
import re

_LEGACY = re.compile(
    r'^thumbprint=(?:(sha1|sha256):)?([0-9A-Fa-f]+);subject=(.+)$',
    re.DOTALL | re.IGNORECASE)
_OIDS = {
    '2.5.4.3': 'CN',
    '2.5.4.10': 'O',
    '2.5.4.11': 'OU',
    '2.5.4.7': 'L',
    '2.5.4.8': 'ST',
    '2.5.4.6': 'C',
    '1.2.840.113549.1.9.1': 'EMAILADDRESS',
}
_ALIASES = {'S': 'ST', 'E': 'EMAILADDRESS', 'EMAIL': 'EMAILADDRESS'}


def subject_key(text):
    """Normalized distinguished-name pairs, or None when text is not a subject."""
    raw = str(text or '').strip()
    if not raw or any(char in raw for char in '\r\n'):
        return None
    parts = []
    buf = []
    quoted = False
    escape = False
    for char in raw:
        if escape:
            buf.append(char)
            escape = False
            continue
        if char == '\\':
            escape = True
            continue
        if char == '"':
            quoted = not quoted
            continue
        if char == ',' and not quoted:
            parts.append(''.join(buf))
            buf = []
            continue
        buf.append(char)
    if escape or quoted:
        return None
    parts.append(''.join(buf))
    pairs = []
    for part in parts:
        piece = part.strip()
        if '=' not in piece:
            return None
        key, value = piece.split('=', 1)
        key = key.strip().upper()
        if key.startswith('OID.'):
            key = key[4:]
        key = _OIDS.get(key, _ALIASES.get(key, key))
        value = ''.join(value.split())
        if not key or not value or not re.fullmatch(r'[A-Z0-9.]+', key):
            return None
        pairs.append((key, value))
    if not pairs:
        return None
    return tuple(sorted(pairs))


def same(left, right):
    found = subject_key(left)
    return found is not None and found == subject_key(right)


def parse_pin(raw):
    """Return (subject, thumbprint, algorithm) or None.

    ``subject=<distinguished name>`` is the pin to use. A legacy
    ``thumbprint=...;subject=...`` value is still accepted; callers must not
    treat the thumbprint as the publisher identity.
    """
    text = str(raw or '').strip()
    if not text or any(char in text for char in '\r\n'):
        return None
    if 'thumbprint=' in text.lower():
        match = _LEGACY.fullmatch(text)
        if not match:
            return None
        prefix, thumb, subject = match.group(1), match.group(2), match.group(3).strip()
        prefix = prefix.lower() if prefix else ''
        if prefix == 'sha1' and len(thumb) == 40:
            algorithm = 'sha1'
        elif prefix == 'sha256' and len(thumb) == 64:
            algorithm = 'sha256'
        elif not prefix and len(thumb) == 40:
            algorithm = 'sha1'
        elif not prefix and len(thumb) == 64:
            algorithm = 'sha256'
        else:
            return None
        if subject_key(subject) is None:
            return None
        return subject, thumb.lower(), algorithm
    match = re.fullmatch(r'(?i)subject=(.+)', text)
    if not match:
        return None
    subject = match.group(1).strip()
    if subject_key(subject) is None:
        return None
    return subject, '', ''


def file_configured(text):
    """True when an installed app recorded a subject or a legacy thumbprint."""
    raw = str(text or '').strip().lstrip('\ufeff')
    if re.fullmatch(r'[A-Fa-f0-9]{40}', raw):
        return True
    if len(raw) > 500 or any(char in raw for char in '\r\n'):
        return False
    parsed = parse_pin(raw)
    return bool(parsed and parsed[0] and not parsed[1])
