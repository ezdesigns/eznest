"""Select complete PDF paints in one streaming pass over a large sticker sheet.

Each result still requires the piece's original export clip. Bounds only prove
when paint cannot intersect that clip; overlapping artwork is never split here.
"""
from math import isfinite

from pypdf.errors import PdfReadError
from shapely import STRtree, box

from pdf_export_forms import clip_bounds
from pdf_streaming import operations


_PATH = {b'm', b'l', b'c', b'v', b'y', b'h', b're'}
_STATE = set(b'gs w J j M d ri i CS cs SC SCN sc scn G g RG rg K k TL'.split())
_MARKS = {b'BMC', b'BDC', b'EMC', b'MP', b'DP'}
_MAX_BYTES = 256_000_000
_MAX_REFS = 2_000_000


def _transform(transform, bounds):
    from pdf_io import point
    x, y, u, v = bounds
    corners = [point(transform, p) for p in ((x, y), (x, v), (u, y), (u, v))]
    if not all(isfinite(n) for pair in corners for n in pair):
        raise ValueError('Nonfinite paint bounds')
    xs, ys = zip(*corners)
    return min(xs), min(ys), max(xs), max(ys)


def _intersection(a, b):
    if b is None:
        return a
    return max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])


def large_piece_forms(page, pieces):
    """Return per-piece content or None to use the original shared page form."""
    try:
        return _select(page, pieces)
    except (ArithmeticError, KeyError, IndexError, TypeError, ValueError, PdfReadError):
        return None


def _select(page, pieces):
    from pdf_io import IDENTITY, matrix
    envelopes = []
    for piece in pieces:
        bounds = clip_bounds(piece['clipCommands'])
        if bounds is None:
            return None
        x, y, u, v = bounds
        # Include the entire curved clip, plus a guard for numerical precision.
        envelopes.append(box(x - .1, y - .1, u + .1, v + .1))
    tree = STRtree(envelopes)
    xobjects = page['/Resources'].get('/XObject', {})
    if hasattr(xobjects, 'get_object'):
        xobjects = xobjects.get_object()
    transform, clip = IDENTITY, None
    stack, chunks = [], []
    all_indices = set(range(len(pieces)))
    targets = all_indices.copy()
    path = bytearray()
    pending_clip = False
    references = 0

    def paint(area, data):
        nonlocal references
        x, y, u, v = _intersection(area, clip)
        if x <= u and y <= v:
            visible = tree.query(box(x, y, u, v))
            references += len(visible)
            targets.update(visible)
            chunks.append((visible, data))

    for values, op, raw in operations(page.get_contents()):
        if op in _PATH:
            if pending_clip or not all(map(isfinite, values)):
                return None
            if not path:
                if op not in (b'm', b're'):
                    return None
                left = right = values[0]
                bottom = top = values[1]
            if op == b're':
                x, y, w, h = values
                values = (x, y, x + w, y + h)
            # Bézier curves lie within the convex hull of their control points.
            for i in range(0, len(values), 2):
                x, y = values[i], values[i + 1]
                if x < left: left = x
                if x > right: right = x
                if y < bottom: bottom = y
                if y > top: top = y
            path.extend(raw)
            continue
        if len(chunks) > 150_000 or references > _MAX_REFS:
            return None
        if op in (b'W', b'W*') and path and not pending_clip:
            pending_clip = True
            path.extend(raw)
        elif op in (b'f', b'F', b'f*', b'n'):
            if path:
                area = _transform(transform, (left, bottom, right, top))
                path.extend(raw)
                if pending_clip:
                    if op != b'n':
                        return None
                    clip = _intersection(area, clip)
                    chunks.append((targets, bytes(path)))
                elif op != b'n':
                    paint(area, bytes(path))
                path.clear()
                pending_clip = False
            elif op != b'n':
                return None
        elif path:
            # Paths survive q/Q. Never drop state interleaved with construction.
            return None
        elif op == b'Do':
            obj = xobjects[values[0]].get_object()
            if obj.get('/Subtype') == '/Image':
                area = _transform(transform, (0, 0, 1, 1))
            elif obj.get('/Subtype') == '/Form':
                local = matrix(transform, tuple(map(float, obj.get('/Matrix', IDENTITY))))
                area = _transform(local, tuple(map(float, obj['/BBox'])))
            else:
                return None
            paint(area, raw)
        elif op == b'q':
            if len(stack) >= 128:
                return None
            stack.append((transform, clip, targets))
            # State chunks share this mutable set until the matching Q. Keep
            # the whole scope wherever it or any nested scope actually paints.
            targets = set()
            chunks.append((targets, raw))
        elif op == b'Q':
            chunks.append((targets, raw))
            inner = targets
            transform, clip, targets = stack.pop()
            targets.update(inner)
            references += len(inner)
        elif op in _MARKS or op in _STATE or op == b'cm':
            if op == b'cm':
                transform = matrix(transform, tuple(map(float, values)))
            if op in _MARKS:
                # A marked-content span may cross graphics-state boundaries.
                targets.update(all_indices)
            chunks.append((targets, raw))
        else:
            # Strokes, text, shading, and unfamiliar paint need the full page.
            return None
    if stack or path:
        return None
    buffers = [[] for _ in pieces]
    total = references = 0
    for indices, raw in chunks:
        total += len(indices) * len(raw)
        references += len(indices)
        if total > _MAX_BYTES or references > _MAX_REFS:
            return None
        for i in indices:
            buffers[i].append(raw)
    return {p['id']: b''.join(buffer) for p, buffer in zip(pieces, buffers)}
