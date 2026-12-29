"""Choose printer spot names or omit generated contours in a saved PDF copy.

Only accept the single-page format emitted by pdf_io.export_pdf. Never search
inside artwork for a color or remove original paths based on appearance.
"""
from collections import Counter
import io
import re

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import ArrayObject, DecodedStreamObject, NameObject

from cut_mapping import OPERATIONS, output_mapping
from pdf_cut_colors import _signature


_INVALID = 'Could not verify the cut lines in this layout. Keep the original names or save the complete pack for review.'
_HEADER = re.compile(
    rb'/OC (/EZCutLayer[0-9]*) BDC\n/EZOverprint gs\n'
    rb'(/EZCut[0-9]*) CS [-+.0-9eE]+ SCN\n0\.25 w\n')
_END = b'\nS\nEMC\n'
_CUT = re.compile(r'/EZCut[0-9]*')


def _cut_blocks(data):
    # Exact generated blocks only. These top-level paths have no text, nested
    # marked content, XObject calls, clipping operations or graphics state.
    cursor = 0
    while True:
        start = data.find(b'/OC /EZCutLayer', cursor)
        if start < 0:
            return
        header = _HEADER.match(data, start)
        if not header or (start and data[start-1] != 10):
            raise ValueError(_INVALID)
        end = data.find(_END, header.end())
        if end < 0 or not re.fullmatch(rb'[0-9 .\-mlch\n]+', data[header.end():end]):
            raise ValueError(_INVALID)
        cursor = end + len(_END)
        yield start, cursor, header[1].decode('ascii'), header[2].decode('ascii'), header.span(2)


def _printer_names(spaces, operations, outputs):
    assigned, signatures = {}, {}
    for key, operation in operations.items():
        space = spaces[key]
        current = str(space[1]).removeprefix('/')
        name = outputs[operation]['spot']
        if name.casefold() in ('none', 'all', 'registration', 'lnregmark') or '/' in name:
            raise ValueError('Choose a valid printer cut name in Settings.')
        # Preserve a generated suffix for a second color of the same type.
        # The printer still sees the configured prefix. Never collapse
        # distinct color definitions into a single ambiguous PDF separation.
        if re.fullmatch(re.escape(name) + r'_[0-9]+', current):
            name = current
        identity = (operation, _signature(space[2:]))
        if signatures.setdefault(name.casefold(), identity) != identity:
            raise ValueError('Different cut colors share one printer name. Keep the original names and check the cut paths in your RIP.')
        if name != current:
            assigned[key] = name
    return assigned


def render_mode(pdf_bytes, manifest, mode):
    """Derive a local save from a frozen pack, without releasing it again."""
    if mode == 'original':
        return pdf_bytes
    if mode not in ('printer', 'ink'):
        raise ValueError('Choose printer names, original names or print only.')
    try:
        return _render(pdf_bytes, manifest, mode)
    except (KeyError, IndexError, AttributeError, TypeError, PdfReadError, UnicodeError) as exc:
        raise ValueError(_INVALID) from exc


def _render(pdf_bytes, manifest, mode):
    counts = manifest['cutSummary']
    if any(op not in OPERATIONS or type(n) is not int or n < 0 for op, n in counts.items()):
        raise ValueError(_INVALID)
    outputs = output_mapping(manifest.get('outputProfile') or {})['outputs']
    reader = PdfReader(io.BytesIO(pdf_bytes))
    if len(reader.pages) != 1 or reader.metadata.get('/Creator') != 'eznest':
        raise ValueError(_INVALID)
    page = reader.pages[0]
    resources = page['/Resources']
    props, spaces = resources['/Properties'], resources['/ColorSpace']
    data = page.get_contents().get_data()
    if '/EZPrint' not in props or b'/OC /EZPrint BDC\n' not in data:
        raise ValueError(_INVALID)
    by_layer = {outputs[op]['layer']: op for op in OPERATIONS}
    used, actual, sections = {}, Counter(), []
    split = {}
    generated = {k for k in spaces if _CUT.fullmatch(k)}
    next_key = len(generated)
    cursor = 0
    for start, end, layer, key, (left, right) in _cut_blocks(data):
        op = by_layer[props[layer]['/Name']]
        if used.setdefault(key, op) != op and mode == 'printer':
            # One generic source spot can occur on two different cut layers.
            # Split the generated reference only, leaving both tints intact.
            if (key, op) not in split:
                while '/EZCut' + str(next_key) in spaces:
                    next_key += 1
                alias = '/EZCut' + str(next_key)
                spaces[NameObject(alias)] = spaces[key]
                split[key, op] = alias
                used[alias] = op
            sections.extend((data[cursor:left], split[key, op].encode('ascii')))
            cursor = right
        actual[op] += 1
        if mode == 'ink':
            sections.append(data[cursor:start])
            cursor = end
    unused = generated - set(used)
    if (not actual or actual != Counter(counts) or not set(used) <= generated | set(split.values())
            or any(re.search(re.escape(k.encode('ascii')) + rb'(?=[\x00\t\n\f\r ()<>[\]{}/%]|$)', data) for k in unused)
            or data.count(b'\nS\n') != sum(actual.values())):
        raise ValueError(_INVALID)
    if any(len(spaces[k]) != 4 or spaces[k][0] != '/Separation' for k in set(used) | unused):
        raise ValueError(_INVALID)
    if mode == 'printer':
        changes = _printer_names(spaces, used, outputs)
        if not changes and not split and not unused:
            return pdf_bytes
        for key in unused:
            del spaces[key]
        for key, name in changes.items():
            # The original space may also be referenced inside the artwork.
            # Replace only the generated cutter resource on this page.
            source = spaces[key]
            spaces[NameObject(key)] = ArrayObject([source[0], NameObject('/' + name), *source[2:]])
    if sections:
        sections.append(data[cursor:])
        clean = b''.join(sections)
    if mode == 'ink':
        if b'/EZCut' in clean:
            raise ValueError(_INVALID)
        for key in generated:
            del spaces[key]
        for key in list(props):
            if re.fullmatch(r'/EZCutLayer[0-9]*', key):
                del props[key]
        oc = reader.root_object['/OCProperties']
        retained = ArrayObject(props.raw_get(k) for k in props)
        for parent, key in ((oc, '/OCGs'), (oc['/D'], '/ON'), (oc['/D'], '/Order')):
            parent[NameObject(key)] = retained
    writer = PdfWriter(clone_from=reader)
    if sections:
        stream = DecodedStreamObject()
        stream.set_data(clean)
        writer.pages[0].replace_contents(stream.flate_encode())
    if mode == 'ink':
        writer.add_metadata({'/Title': 'Print only - no cutter paths'})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
