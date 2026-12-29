"""PDF-native artwork isolation. Preview pixels are never used for PDF export.

Pieces own a closed boundary plus all contained mapped cut paths. Exact spots
and PDF layers classify separate operations. Ambiguous content fails closed.
"""
import base64
import copy
import hashlib
import io
import json
import math
import mmap
from contextlib import ExitStack
import re
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import LimitReachedError, PdfReadError
from pypdf.generic import (ArrayObject, ContentStream, DecodedStreamObject,
                           DictionaryObject, NameObject, NullObject, NumberObject,
                           TextStringObject, RectangleObject)
import shapely
from shapely.geometry import Polygon, LineString, box, MultiPoint
from shapely.affinity import rotate, translate
from shapely.strtree import STRtree
from pdf_cut_geometry import nesting_boundary

MM = 25.4 / 72
IDENTITY = (1, 0, 0, 1, 0, 0)
from import_limits import MAX_JSON_PDF_BYTES, MAX_PDF_BASE64_CHARS
from pdf_streaming import operations, OperationOutput, print_pdf_context, MappedPdf
MAX_PAGE_OPERATIONS = 10_000_000
MAX_CLIP_SEGMENTS = 20_000
MAX_CLIP_FACES = 2_000
MAX_REVIEW_OUTLINES = 5_000


class ReviewCandidates(list):
    """Bound temporary decoration candidates until named cuts can filter them."""
    overflowed = False

    def extend(self, values):
        room = max(0, MAX_REVIEW_OUTLINES - len(self))
        if len(values) > room:
            self.overflowed = True
        super().extend(values[:room])


def validate_layer_usage(group):
    """Illustrator CreatorInfo describes authorship, not layer visibility."""
    usage = group.get('/Usage')
    if usage is not None:
        usage = usage.get_object()
        if not isinstance(usage, DictionaryObject) or set(usage) - {'/CreatorInfo'}:
            raise ValueError('Export without conditional PDF layer print/view rules.')


def flattened_path(commands):
    """Flatten only geometry used for cutting or clipping, never ordinary ink."""
    points = []
    for op, values in commands:
        if op in ('m', 'l'):
            points.append(values)
        elif op == 'c':
            points.extend(curve_points(points[-1], values[:2], values[2:4], values[4:6]))
    return points


def clipping_region(paths, rule):
    """Interpret PDF fill rules for cut validation; never rewrite the mask.

    Polygonizing the noded edges yields faces on which winding is constant.
    Testing those faces handles holes, overlapping rings and self-crossings
    without treating every subpath as either a union or a hole. PDF closes
    open clipping subpaths implicitly (ISO 32000-1, 8.5.3.3 and 8.5.4).
    """
    import numpy as np
    from shapely.geometry import LineString
    from shapely.ops import polygonize, unary_union

    rings = []
    segment_count = 0
    for commands, _, _ in paths:
        points = flattened_path(commands)
        if any(not math.isfinite(v) for p in points for v in p):
            raise ValueError('Invalid clipping mask coordinates.')
        if len(points) < 3:
            continue
        if points[-1] != points[0]:
            points = points + [points[0]]
        segment_count += len(points) - 1
        if segment_count > MAX_CLIP_SEGMENTS:
            raise ValueError('Clipping mask is too complex to verify safely.')
        rings.append(points)
    if not rings:
        return Polygon()
    if len(rings) == 1:
        simple = Polygon(rings[0])
        if simple.is_valid:
            return simple
    faces = []
    for face in polygonize(unary_union([LineString(ring) for ring in rings])):
        faces.append(face)
        if len(faces) > MAX_CLIP_FACES:
            raise ValueError('Clipping mask is too complex to verify safely.')
    coordinates = np.asarray([(a, b) for ring in rings for a, b in zip(ring, ring[1:])])
    a, b = coordinates[:, 0], coordinates[:, 1]
    selected = []
    for face in faces:
        point = face.representative_point()
        x, y = point.x, point.y
        cross = (b[:, 0]-a[:, 0])*(y-a[:, 1]) - (x-a[:, 0])*(b[:, 1]-a[:, 1])
        winding = (int(np.count_nonzero((a[:, 1] <= y) & (b[:, 1] > y) & (cross > 0)))
                   - int(np.count_nonzero((b[:, 1] <= y) & (a[:, 1] > y) & (cross < 0))))
        if (winding % 2 != 0) if rule == b'W*' else winding != 0:
            selected.append(face)
    return unary_union(selected) if selected else Polygon()



class DeferredClip:
    """Keep source masks intact; build validation geometry only for cut checks.

    Detailed artwork-only masks may exceed the geometry budget without making
    their PDF paint invalid. q/Q and Form inheritance still carry this object,
    so any cut or candidate stroke inside the mask receives the same checks.
    """
    def __init__(self, paths, rule):
        self.paths = tuple(paths)
        self.rule = rule
        self.region = None

    def buffer(self, distance):
        if self.region is None:
            self.region = clipping_region(self.paths, self.rule)
            self.paths = None
        return self.region.buffer(distance)


def matrix(a, b):
    """a after b; PDF matrices map column vectors."""
    A, B, C, D, E, F = a
    g, h, i, j, k, l = b
    return (A*g+C*h, B*g+D*h, A*i+C*j, B*i+D*j, A*k+C*l+E, B*k+D*l+F)


def point(m, p):
    a, b, c, d, e, f = m
    x, y = map(float, p)
    return [a*x+c*y+e, b*x+d*y+f]


def curve_points(p0, p1, p2, p3, depth=0, tolerance=.02/MM):
    # Millions of subdivisions can occur in detailed prepared artwork. Scalar
    # distances avoid constructing a GEOS line and two points at each step.
    # Clamp to the segment: distance to its infinite line misses curves that
    # double back past either endpoint, including collinear control points.
    tol_sq = tolerance * tolerance
    out = []

    def _sub(x0, y0, x1, y1, x2, y2, x3, y3, d):
        if d < 14:
            dx = x3 - x0
            dy = y3 - y0
            len_sq = dx * dx + dy * dy
            ax, ay = x1 - x0, y1 - y0
            bx, by = x2 - x0, y2 - y0
            if len_sq == 0.0:
                d1 = ax * ax + ay * ay
                d2 = bx * bx + by * by
            else:
                inv = 1.0 / len_sq
                t1 = (ax * dx + ay * dy) * inv
                if t1 <= 0.0:
                    d1 = ax * ax + ay * ay
                elif t1 >= 1.0:
                    ex, ey = ax - dx, ay - dy
                    d1 = ex * ex + ey * ey
                else:
                    ex, ey = ax - t1 * dx, ay - t1 * dy
                    d1 = ex * ex + ey * ey
                t2 = (bx * dx + by * dy) * inv
                if t2 <= 0.0:
                    d2 = bx * bx + by * by
                elif t2 >= 1.0:
                    ex, ey = bx - dx, by - dy
                    d2 = ex * ex + ey * ey
                else:
                    ex, ey = bx - t2 * dx, by - t2 * dy
                    d2 = ex * ex + ey * ey
            if d1 > tol_sq or d2 > tol_sq:
                ax0, ay0 = (x0 + x1) * 0.5, (y0 + y1) * 0.5
                bx0, by0 = (x1 + x2) * 0.5, (y1 + y2) * 0.5
                cx0, cy0 = (x2 + x3) * 0.5, (y2 + y3) * 0.5
                dx0, dy0 = (ax0 + bx0) * 0.5, (ay0 + by0) * 0.5
                ex0, ey0 = (bx0 + cx0) * 0.5, (by0 + cy0) * 0.5
                fx0, fy0 = (dx0 + ex0) * 0.5, (dy0 + ey0) * 0.5
                nd = d + 1
                _sub(x0, y0, ax0, ay0, dx0, dy0, fx0, fy0, nd)
                _sub(fx0, fy0, ex0, ey0, cx0, cy0, x3, y3, nd)
                return
        out.append([x3, y3])

    _sub(p0[0], p0[1], p1[0], p1[1], p2[0], p2[1], p3[0], p3[1], depth)
    return out


def path_text(commands):
    return '\n'.join(' '.join(format(float(v), '.9f').rstrip('0').rstrip('.') or '0' for v in values)
                     + (' ' if values else '') + op for op, values in commands)


def spot_name(resources, name):
    spaces = resources['/ColorSpace'] if '/ColorSpace' in resources else {}
    value = spaces.get(name)
    if value is not None:
        value = value.get_object()
        if isinstance(value, ArrayObject) and str(value[0]) == '/Separation':
            return str(value[1]).removeprefix('/')
    return None


class GuideReviewRequired(ValueError):
    """An import cannot continue until the operator reviews these exact lines."""
    def __init__(self, review):
        super().__init__('Review possible guides before adding this file.')
        self.review = review


class CutReviewRequired(ValueError):
    def __init__(self, review):
        super().__init__('Duplicate cut types on the same outline. Choose which cut to keep.' if review.get('kind') == 'duplicate'
                         else 'Review the edges of the filled cut shapes before nesting.' if review.get('filledCount')
                         else 'These outlines are not named cut paths. Review them before nesting.')
        self.review = review


def visible_page_bounds(page):
    media, crop = page.mediabox, page.cropbox
    return (max(float(media.left), float(crop.left)), max(float(media.bottom), float(crop.bottom)),
            min(float(media.right), float(crop.right)), min(float(media.top), float(crop.top)))


def unnamed_cut_review(raw, mapping, candidates, previews=True, cut_spot=None, rotated_pages=None):
    rotated_pages = rotated_pages or {}
    # Verify on both the preview and approval requests. A CropBox may extend
    # beyond the part of the page the operator can actually see in the dialog.
    for candidate in candidates:
        normalized = rotated_pages.get(candidate['page'])
        if normalized is None:
            continue
        rotation, (left, bottom, right, top) = normalized
        if rotation % 90:
            raise ValueError('Could not verify PDF page rotation for cut review.')
        if any(not (left-.001 <= x <= right+.001 and bottom-.001 <= y <= top+.001)
               for x, y in candidate['pdfPoints']):
            raise ValueError(f'Page {candidate["page"]+1}: A cut outline extends outside the visible PDF page. '
                             'Adjust the page crop before reviewing its cuts.')
    source_hash = hashlib.sha256(raw).hexdigest()
    identity = [source_hash, mapping, [p['id'] for p in candidates]]
    if cut_spot is not None:
        identity.append(cut_spot)
    review = {'id':hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest(),
              'sourceHash':source_hash, 'count':len(candidates), 'pages':[]}
    filled = sum(bool(p.get('filledOutline')) for p in candidates)
    if filled:
        review['filledCount'] = filled
    if not previews:
        return review
    import pypdfium2 as pdfium
    with pdfium.PdfDocument(raw) as doc:
        for index in sorted({p['page'] for p in candidates}):
            page = doc[index]
            try:
                normalized = rotated_pages.get(index)
                rotation = normalized[0] if normalized is not None else 0
                if page.get_rotation() != rotation % 360:
                    raise ValueError('Could not verify PDF page rotation for cut review.')
                # The original raster and normalized paths already have the same
                # orientation. Use the normalized crop offset to place the raster.
                left, bottom, right, top = normalized[1] if normalized is not None else page.get_bbox()
                width, height = right - left, top - bottom
                render_width, render_height = page.get_size()
                if normalized is not None and not (math.isclose(width, render_width, abs_tol=.01)
                                                    and math.isclose(height, render_height, abs_tol=.01)):
                    raise ValueError('Could not align the rotated PDF crop for cut review.')
                bitmap = page.render(scale=min(2,900/max(render_width, render_height)))
                try:
                    buffer=io.BytesIO();bitmap.to_pil().save(buffer,format='PNG')
                finally:
                    bitmap.close()
                paths=[]
                for p in candidates:
                    if p['page'] != index: continue
                    pts=p['pdfPoints']; stride=max(1,math.ceil(len(pts)/160))
                    sample=pts[::stride]
                    if sample[-1]!=pts[-1]: sample.append(pts[-1])
                    paths.append({'id':p['id'],'d':'M'+' L'.join(f'{x:.3f} {-y:.3f}' for x,y in sample)+' Z'})
                review['pages'].append({'page':index+1,'viewBox':[left,-top,width,height],
                    'image':'data:image/png;base64,'+base64.b64encode(buffer.getvalue()).decode('ascii'),'paths':paths})
            finally:
                page.close()
    return review


def guide_review(raw, mapping, cut_spot, pages):
    candidates = [p for paths in pages for p in paths if p.get('possibleGuide')]
    if not candidates:
        return None
    if len(candidates) > 50:
        raise ValueError('More than 50 dashed cut lines need review. Separate guides from cuts in the source file.')
    source_hash = hashlib.sha256(raw).hexdigest()
    identity = [source_hash, mapping, cut_spot, [p['id'] for p in candidates]]
    review_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    previews = []
    for page_index, paths in enumerate(pages):
        if not any(p.get('possibleGuide') for p in paths):
            continue
        all_points = [pt for p in paths for pt in p['pdfPoints']]
        x0 = min(pt[0] for pt in all_points); x1 = max(pt[0] for pt in all_points)
        y0 = min(-pt[1] for pt in all_points); y1 = max(-pt[1] for pt in all_points)
        pad = max(x1-x0, y1-y0, 1) * .03
        outlines = []
        for p in paths:
            # Preview only: bound the display detail without changing source cuts.
            pts = p['pdfPoints']; stride = max(1, math.ceil(len(pts)/160))
            sample = pts[::stride]
            if sample[-1] != pts[-1]: sample.append(pts[-1])
            d = 'M' + ' L'.join(f'{x:.3f} {-y:.3f}' for x,y in sample)
            if p['closed']: d += ' Z'
            outlines.append({'id':p['id'], 'd':d, 'guide':bool(p.get('possibleGuide'))})
        previews.append({'page':page_index+1, 'viewBox':[x0-pad,y0-pad,x1-x0+2*pad,y1-y0+2*pad], 'paths':outlines})
    from shapely.geometry import LineString
    return {'id':review_id, 'sourceHash':source_hash, 'pages':previews,
            'lines':[{'id':p['id'],'page':p['page']+1,'lengthMm':LineString(p['pdfPoints']).length*MM} for p in candidates]}


def extract_page(page, writer, cut_spot, page_index, mapping, candidates=None, unnamed_operation=None, image_bounds=None,
                 allow_mixed_artwork=False, approved_outline_ids=None, preparation=None, candidate_filter=None,
                 filled_operation=None):
    """Extract all mapped operations; flatten static layer visibility in print art."""
    from shapely.geometry import LineString
    from cut_mapping import classify
    paths_found=[]; budget=[0]; removed=[0]; mask_bounds={}
    cut_spot_artwork=[]
    source_colors={}; source_keys={}
    first_candidate = len(candidates) if candidates is not None else 0
    candidate_serial = [first_candidate]
    from pdf_filled_outlines import FilledOutlines
    filled = FilledOutlines(cut_spot, page_index) if allow_mixed_artwork and candidates is not None else None

    def process_stroke_style(state):
        space=state['strokeSpace']
        if not isinstance(space,NameObject) or str(space) not in ('/DeviceRGB','/DeviceCMYK','/DeviceGray'):
            return None
        return json.dumps([str(space),state['strokeValues']],separators=(',',':'))

    def ordinary_ink(spot):
        return allow_mixed_artwork and classify(mapping,spot,[],cut_spot) is None

    def kept_artwork():
        if preparation is not None:preparation['mixedLayerArtwork']=preparation.get('mixedLayerArtwork',0)+1

    def remember_color(state):
        space=state['strokeSpace']
        identity=str(space) if isinstance(space,NameObject) else id(space)
        if identity not in source_keys:
            key='/EZNSourceCut'+str(len(source_keys))
            existing=page['/Resources'].get('/ColorSpace',DictionaryObject()).get_object()
            while key in existing or key in source_colors:key+='x'
            source_keys[identity]=key;source_colors[NameObject(key)]=space
        return {'resource':source_keys[identity],'values':list(state['strokeValues'])}

    def image_extent(obj):
        # Only proven zero-alpha borders may be excluded from nesting space.
        # Inspect the original 8-bit soft mask, never a thresholded preview.
        full=(0,0,1,1); mask=obj.get('/SMask')
        if mask is None or '/Mask' in obj or obj.get('/ImageMask'): return full
        mask=mask.get_object(); w=int(obj.get('/Width',0));h=int(obj.get('/Height',0))
        if (not 0<w*h<=16_000_000 or mask.get('/Width')!=w or mask.get('/Height')!=h or
            mask.get('/BitsPerComponent')!=8 or mask.get('/ColorSpace')!='/DeviceGray' or
            list(mask.get('/Decode',[0,1]))!=[0,1]): return full
        key=(id(mask),w,h)
        if key not in mask_bounds:
            from PIL import Image
            data=mask.get_data()
            if len(data)!=w*h: return full
            bbox=Image.frombytes('L',(w,h),data).getbbox()
            if bbox:
                x0,y0,x1,y1=bbox
                # One native pixel on each side also encloses interpolation.
                mask_bounds[key]=(max(0,x0-1)/w, max(0,h-y1-1)/h, min(w,x1+1)/w, min(h,h-y0+1)/h)
            else: mask_bounds[key]=full  # Keep a conservative empty-image box.
        return mask_bounds[key]

    def layer_names(value, resources):
        if value is None:return []
        if isinstance(value,NameObject):
            value=resources.get('/Properties',DictionaryObject()).get_object().get(value)
            if value is None:raise ValueError('A PDF layer reference is missing.')
        value=value.get_object()
        if not isinstance(value,DictionaryObject) or value.get('/Type')!='/OCG':
            raise ValueError('Conditional PDF layer visibility is not supported. Export all layers visible.')
        validate_layer_usage(value)
        return [str(value.get('/Name',''))]

    def visit(stream, resources, initial=IDENTITY, depth=0, inherited=None, clips=None, inherited_layers=None):
        if depth>16:raise ValueError('PDF forms are nested too deeply.')
        content=ContentStream(stream,writer)
        resources=DictionaryObject(resources.get_object())
        xobjects=DictionaryObject(resources['/XObject'] if '/XObject' in resources else {})
        resources[NameObject('/XObject')]=xobjects
        state=dict(inherited or {'stroke':None,'fill':None,'dashed':False,'textMode':0,
                                'strokeSpace':NameObject('/DeviceGray'),'strokeValues':[0.0]})
        state.update(matrix=initial,clips=list(clips or []))
        layers=list(inherited_layers or []); marks=[]; stack=[]
        paths=[]; commands=[]; points=[]; pending_clip=None; output=OperationOutput(writer)

        for value in resources.get('/Properties',DictionaryObject()).get_object().values():
            value=value.get_object()
            if isinstance(value,DictionaryObject) and value.get('/Type') in ('/OCG','/OCMD'):layer_names(value,resources)

        def finish_path(close=False):
            nonlocal commands,points
            if points:
                closed=close or (len(points)>2 and math.dist(points[0],points[-1])<1e-5)
                if close and (not commands or commands[-1][0]!='h'):commands.append(('h',[]))
                paths.append((commands,points,closed))
            commands=[];points=[]

        for operands,op,original in operations(content):
            output.original=(operands,op,original)
            budget[0]+=1
            if budget[0]>MAX_PAGE_OPERATIONS:raise ValueError('PDF page is too complex. Export a smaller print-only file.')
            if op==b'q':stack.append({**state,'clips':list(state['clips'])})
            elif op==b'Q':
                if not stack:raise ValueError('PDF graphics state is unbalanced.')
                state=stack.pop()
            elif op==b'cm':state['matrix']=matrix(state['matrix'],tuple(map(float,operands)))
            elif op in (b'CS',b'cs'):
                space=resources.get('/ColorSpace',DictionaryObject()).get_object().get(operands[0])
                if space is not None:
                    space=space.get_object()
                    if isinstance(space,ArrayObject) and space[0]=='/DeviceN':
                        for name in space[1]:
                            if classify(mapping,str(name).removeprefix('/'),[],cut_spot):
                                raise ValueError('DeviceN cut colors are not supported. Export cut colors as Separation spots or use a supported layer-mapped source.')
                state['stroke' if op==b'CS' else 'fill']=spot_name(resources,operands[0])
                if op==b'CS':
                    from pdf_cut_colors import initial_color
                    state['strokeSpace']=space if space is not None else operands[0]
                    state['strokeValues']=initial_color(state['strokeSpace'])
            elif op in (b'SC',b'SCN'):state['strokeValues']=[float(v) for v in operands if isinstance(v,(int,float))]
            elif op in (b'G',b'RG',b'K'):
                state['stroke']=None
                state['strokeSpace']=NameObject({b'G':'/DeviceGray',b'RG':'/DeviceRGB',b'K':'/DeviceCMYK'}[op])
                state['strokeValues']=[float(v) for v in operands]
            elif op in (b'g',b'rg',b'k'):state['fill']=None
            elif op==b'd':state['dashed']=bool(operands[0])
            elif op==b'Tr':state['textMode']=int(operands[0])
            elif op==b'gs':
                settings=resources.get('/ExtGState',DictionaryObject()).get_object().get(operands[0])
                if settings is not None and '/D' in settings.get_object():state['dashed']=bool(settings.get_object()['/D'][0])
            elif op in (b'BDC',b'BMC'):
                marks.append(list(layers))
                if op==b'BDC' and operands[0]=='/OC':
                    layers+=layer_names(operands[1],resources)
                    # All permitted source layers are visible; retain their visual
                    # content without copying cut-layer wrappers into print art.
                    operands=[NameObject('/Artifact')];op=b'BMC'
            elif op==b'EMC':
                if not marks:raise ValueError('PDF marked content is unbalanced.')
                layers=marks.pop()
            elif op==b'm':
                finish_path();point_value=point(state['matrix'],operands)
                points=[point_value];commands=[('m',point_value)]
            elif op==b'l':
                if not points:raise ValueError('PDF line has no starting point.')
                point_value=point(state['matrix'],operands);points.append(point_value);commands.append(('l',point_value))
            elif op in (b'c',b'v',b'y'):
                if not points:raise ValueError('PDF curve has no starting point.')
                coords=[point(state['matrix'],operands[i:i+2]) for i in range(0,len(operands),2)]
                if op==b'v':coords.insert(0,points[-1])
                if op==b'y':coords.append(coords[-1])
                points.append(coords[-1]);commands.append(('c',[v for p in coords for v in p]))
            elif op==b're':
                finish_path();x,y,w,h=map(float,operands)
                points=[point(state['matrix'],p) for p in [(x,y),(x+w,y),(x+w,y+h),(x,y+h)]]
                commands=[('m',points[0])]+[('l',p) for p in points[1:]];finish_path(True)
            elif op==b'h':finish_path(True)
            elif op in (b'W',b'W*'):pending_clip=op
            elif op in (b'S',b's',b'f',b'F',b'f*',b'B',b'B*',b'b',b'b*',b'n'):
                finish_path(op in (b's',b'b',b'b*'))
                strokes=op in (b'S',b's',b'B',b'B*',b'b',b'b*')
                fills=op in (b'f',b'F',b'f*',b'B',b'B*',b'b',b'b*')
                stroke_type=classify(mapping,state['stroke'],layers,cut_spot) if strokes else None
                fill_type=classify(mapping,state['fill'],layers,cut_spot) if fills else None
                if filled and cut_spot in layers and (fills or strokes):
                    filled.add(paths, layers, state, pending_clip, strokes, fill_type)
                if fill_type in ('thru','kiss','contour') and ordinary_ink(state['fill']):
                    fill_type=None;kept_artwork()
                from_unlabeled=False
                if (candidates is not None and strokes and not fills and not stroke_type and
                        not state['dashed'] and not pending_clip and paths and all(p[2] for p in paths)):
                    proposed=[]
                    for cmd,pts,closed in paths:
                        pts=flattened_path(cmd)
                        if not 3<=len(pts)<=5000 or any(not math.isfinite(v) for p in pts for v in p): break
                        geom=Polygon(pts);line=LineString(pts+[pts[0]])
                        if not geom.is_valid or geom.area*MM*MM<.01: break
                        if any(not c.buffer(.001).covers(line) for c in state['clips']): break
                        proposed.append({'id':f'p{page_index+1}-outline{candidate_serial[0]+len(proposed)+1}',
                                         'page':page_index,'pdfPoints':pts,'strokeStyle':process_stroke_style(state)})
                    if len(proposed)==len(paths):
                        candidate_serial[0] += len(proposed)
                        candidates.extend([p for p in proposed if candidate_filter(p)] if candidate_filter else proposed)
                        if unnamed_operation in ('kiss','thru') and (approved_outline_ids is None or all(p['id'] in approved_outline_ids for p in proposed)):
                            stroke_type=unnamed_operation;from_unlabeled=True
                if 'regmark' in (stroke_type,fill_type):
                    if (stroke_type not in (None,'regmark') or fill_type not in (None,'regmark')) or pending_clip:
                        raise ValueError('Registration paint conflicts with cutting or clipping. Separate it in the source.')
                    removed[0]+=1;op=b'n'
                else:
                    if fill_type:
                        # A clipped print fill can reuse a cut-like spot name.
                        # Keep its exact paint only after proving below that its
                        # mask owns an independent, unambiguous stroked piece.
                        if (allow_mixed_artwork and not strokes and not pending_clip
                                and state['fill'] and any(isinstance(c, DeferredClip) for c in state['clips'])):
                            cut_spot_artwork.append((fill_type, state['fill'], list(state['clips'])))
                            fill_type=None
                        else:
                            raise ValueError('Cut layers/colors must contain vector strokes, not filled shapes.')
                    if stroke_type:
                        if state['dashed'] and fills:raise ValueError('Dashed cuts combined with filled artwork need review in the source. Separate guides from artwork first.')
                        if pending_clip:raise ValueError('A cut stroke also changes the clipping path. Separate the cut from artwork clipping.')
                        for cmd,pts,closed in paths:
                            if state['dashed'] and closed:raise ValueError('Dashed closed cuts may be perforations. Review their cutting setup in the source; they cannot be excluded as open guides.')
                            pts=flattened_path(cmd)
                            if len(pts)<2 or len(pts)>5000 or any(not math.isfinite(v) for p in pts for v in p):raise ValueError('Invalid or oversized cut path.')
                            line=LineString(pts+[pts[0]] if closed else pts)
                            # A closed, exactly collinear slit has no interior.
                            # Preserve its source commands as an internal cut;
                            # group_paths still requires a unique outer owner.
                            boundary=closed and line.convex_hull.geom_type=='Polygon'
                            geom=Polygon(pts) if boundary else line
                            irregular = not geom.is_valid or geom.is_empty or (boundary and geom.area*MM*MM<.01) or (not boundary and geom.length*MM<.01)
                            if irregular and not allow_mixed_artwork:
                                raise ValueError('A cut path is self-intersecting or too small.')
                            # Only the stroke must be visible, not the enclosed
                            # interior (which can legitimately surround a hole).
                            if any(not c.buffer(.001).covers(line) for c in state['clips']):raise ValueError('A cut path is clipped. Correct its source clipping structure.')
                            paths_found.append({'id':f'p{page_index+1}-cut{len(paths_found)+1}','page':page_index,'commands':cmd,'pdfPoints':pts,'closed':closed,'boundary':boundary,'operation':stroke_type,'sourceSpot':state['stroke'],'sourceLayers':list(layers)})
                            if irregular:
                                # Placement only: retain the exact cutter commands.
                                hull = MultiPoint(pts).convex_hull
                                if hull.geom_type != 'Polygon':
                                    hull = hull.buffer(.01)
                                paths_found[-1].update(placementBoundary=list(hull.exterior.coords),
                                                       boundary=True, irregularCut=True)
                            paths_found[-1]['sourceColor']=remember_color(state)
                            if not fills and not state['dashed']:paths_found[-1]['strokeStyle']=process_stroke_style(state)
                            if from_unlabeled: paths_found[-1]['fromUnlabeled']=True
                            if state['dashed']:paths_found[-1]['possibleGuide']=True
                            if len(paths_found)>2000:raise ValueError('Use no more than 2000 cut paths per page.')
                        if op in (b'b',b'b*'):output.append(([],b'h'))
                        op=(b'f*' if op.endswith(b'*') else b'f') if fills else b'n'
                if pending_clip:
                    state['clips'].append(DeferredClip(paths,pending_clip));pending_clip=None
                paths=[]
                if op==b'n' and (stroke_type or fill_type):
                    # Removed cut strokes no longer need a million inert path
                    # commands in the print Form. Keep graphics-state operators
                    # and every filled/printed path; only nonpainting paths go.
                    output.finish_path(remove=True)
                else:
                    output.finish_path()
            elif op==b'Do':
                ref=xobjects.get(operands[0])
                if ref is not None:
                    obj=ref.get_object();object_layers=layers+layer_names(obj.get('/OC'),resources)
                    layer_type=classify(mapping,None,object_layers,cut_spot)
                    if filled and cut_spot in object_layers:
                        filled.invalid = True
                    elif filled and not layer_type and obj.get('/Subtype')=='/Image':
                        filled.image(state)
                    if layer_type=='regmark':removed[0]+=1;continue
                    if obj.get('/Subtype')=='/Form':
                        transform=matrix(state['matrix'],tuple(map(float,obj.get('/Matrix',IDENTITY))))
                        form_clips=list(state['clips'])
                        if '/BBox' in obj:
                            x0,y0,x1,y1=map(float,obj['/BBox']);form_clips.append(Polygon([point(transform,p) for p in [(x0,y0),(x1,y0),(x1,y1),(x0,y1)]]))
                        body,nested=visit(obj,obj['/Resources'] if '/Resources' in obj else resources,transform,depth+1,state,form_clips,object_layers)
                        clone=DecodedStreamObject()
                        for k,v in obj.items():
                            if k not in ('/Length','/Filter','/DecodeParms','/Resources','/OC'):clone[k]=v
                        clone.set_data(body);clone[NameObject('/Resources')]=nested
                        key=NameObject('/EZNForm'+str(budget[0]));xobjects[key]=writer._add_object(clone);operands=[key]
                    else:
                        if layer_type:
                            if not allow_mixed_artwork:raise ValueError('A cut layer contains an image instead of vector paths.')
                            kept_artwork()
                        if image_bounds is not None and obj.get('/Subtype')=='/Image':
                            def rect(values):
                                x0,y0,x1,y1=values
                                return list(Polygon([point(state['matrix'],p) for p in ((x0,y0),(x1,y0),(x1,y1),(x0,y1))]).bounds)
                            image_bounds.append({'page':page_index,'box':rect((0,0,1,1)),'paint':rect(image_extent(obj))})
                        if '/OC' in obj:
                            clone=copy.copy(obj);clone.pop('/OC',None)
                            if hasattr(clone,'indirect_reference'):del clone.indirect_reference
                            key=NameObject('/EZNImage'+str(budget[0]));xobjects[key]=writer._add_object(clone);operands=[key]
            elif op in (b'Tj',b'TJ',b"'",b'"',b'sh',b'INLINE IMAGE'):
                if filled and cut_spot in layers:
                    filled.invalid = True
                layer_type=classify(mapping,state['fill'],layers,cut_spot)
                if op in (b'Tj',b'TJ',b"'",b'"') and state['textMode'] in (1,2,5,6):
                    stroke_type=classify(mapping,state['stroke'],layers,cut_spot)
                    if layer_type and stroke_type and layer_type!=stroke_type:raise ValueError('Text has conflicting cut or registration colors.')
                    layer_type=stroke_type or layer_type
                if layer_type=='regmark':
                    removed[0]+=1
                    if op in (b'Tj',b'TJ',b"'",b'"'):
                        if state['textMode']>=4:raise ValueError('Registration text also clips artwork. Separate it in the source.')
                        # Invisible text preserves text positioning for subsequent art.
                        output.extend([([NumberObject(3)],b'Tr'),(operands,op),([NumberObject(state['textMode'])],b'Tr')])
                    continue
                if layer_type:
                    ink=ordinary_ink(state['fill'])
                    if op in (b'Tj',b'TJ',b"'",b'"') and state['textMode'] in (1,2,5,6):ink=ink and ordinary_ink(state['stroke'])
                    if not ink:raise ValueError('Cut layers/colors contain text or non-vector paint. Outline the cut geometry first.')
                    kept_artwork()
            output.append((operands,op))
        if stack or marks:raise ValueError('PDF graphics or marked-content state is unbalanced.')
        return output.get_data(),resources

    body,resources=visit(page.get_contents(),page['/Resources'])
    if filled and not paths_found and not candidate_filter and candidate_serial[0] == first_candidate:
        proposed = filled.review(visible_page_bounds(page))
        candidates.extend(proposed)
        if proposed and filled_operation:
            # Filled guides have no source stroke. Keep the fill untouched and
            # emit a separate spot stroke using the reviewed operation's color.
            rgb = [0, 0, 1] if filled_operation == 'thru' else [1, 0, 1]
            color = remember_color({'strokeSpace': NameObject('/DeviceRGB'), 'strokeValues': rgb})
            for p in proposed:
                paths_found.append({**p, 'operation':filled_operation, 'sourceColor':color,
                                    'sourceSpot':None, 'closed':True, 'boundary':True, 'fromUnlabeled':True})
    for operation, spot, clips in cut_spot_artwork:
        error = 'Cut layers/colors must contain vector strokes, not filled shapes.'
        # Do not reinterpret a spot used for both filled and stroked cuts.
        if any(p['sourceSpot'] == spot for p in paths_found):
            raise ValueError(error)
        region = clips[0].buffer(0)
        for clip in clips[1:]:
            region = region.intersection(clip.buffer(0))
        visible = region.buffer(.001)
        owned = []
        for path in paths_found:
            pts = path['pdfPoints']
            line = LineString(pts + [pts[0]] if path['closed'] else pts)
            if not visible.intersects(line):
                continue
            if not visible.covers(line):
                raise ValueError(error)
            owned.append((path, Polygon(pts) if path['boundary'] else line))
        owners = [path for path, shape in owned if path['boundary']
                  and path['operation'] == operation and shape.is_valid
                  and all(shape.buffer(.001).covers(other) for _, other in owned)]
        if len(owners) != 1:
            raise ValueError(error)
    if cut_spot_artwork and preparation is not None:
        preparation['cutSpotArtwork'] = preparation.get('cutSpotArtwork', 0) + len(cut_spot_artwork)

    spaces=DictionaryObject(resources.get('/ColorSpace',DictionaryObject()).get_object())
    spaces.update(source_colors);resources[NameObject('/ColorSpace')]=spaces
    stream=DecodedStreamObject();stream.set_data(body)
    page[NameObject('/Contents')]=writer._add_object(stream);page[NameObject('/Resources')]=resources
    return paths_found, removed[0], budget[0] == 0


def can_verify_empty_contents(page):
    """Filtered streams can decode to nothing after a lenient parser recovery."""
    contents = page.get('/Contents')
    if contents is None or isinstance(contents, NullObject):
        return True
    contents = contents.get_object()
    streams = contents if isinstance(contents, ArrayObject) else (contents,)
    for entry in streams:
        stream = entry.get_object() if entry is not None else None
        if not isinstance(stream, DecodedStreamObject) or '/F' in stream or '/Filter' in stream:
            return False
    return True


def has_content_operators(page):
    content = page.get_contents()
    return content is not None and next(operations(content), None) is not None


def verify_blank_pages(raw, page_count, blank_pages):
    # Lenient parsing can hide artwork behind a duplicate /Contents key.
    # Re-read only when there are pages that would otherwise be skipped.
    stream = raw if isinstance(raw, mmap.mmap) else io.BytesIO(raw)
    stream.seek(0)
    message = 'Could not verify blank PDF pages. Re-export a print-only PDF.'
    try:
        reader = PdfReader(stream, strict=True)
        if len(reader.pages) != page_count:
            raise ValueError(message)
        for index in sorted(blank_pages):
            page = reader.pages[index]
            if page.get('/Annots') or not can_verify_empty_contents(page) or has_content_operators(page):
                raise ValueError(message)
    except LimitReachedError:
        raise
    except PdfReadError as error:
        raise ValueError(message) from error


def _closed_cut_key(path):
    """Match a closed vector loop from any anchor, in either direction.

    This key is only for comparison. Keep the selected source path (including
    its handles, start point, stroke and direction) untouched for the cutter.
    """
    commands = path['commands']
    if not path['closed'] or path.get('irregularCut'):
        return json.dumps(commands, separators=(',', ':'))
    first = previous = tuple(commands[0][1])
    edges = []
    for op, values in commands[1:]:
        end = first if op == 'h' else tuple(values[-2:])
        if op == 'c':
            edges.append((previous, tuple(values[:2]), tuple(values[2:4]), end))
        elif previous != end:
            edges.append((previous, end))
        previous = end
    if previous != first or not edges:
        # The parser also accepts very small gaps as closed for placement.
        # Those aren't exact joins and must not become new cutter segments.
        return json.dumps(commands, separators=(',', ':'))

    # Only straight, exactly collinear subdivisions of a line are redundant.
    # Never infer equivalence from tessellated curves or a distance threshold.
    def redundant(before, after):
        if len(before) != 2 or len(after) != 2:
            return False
        a, b = before
        c = after[-1]
        if (b[0]-a[0])*(c[1]-a[1]) != (b[1]-a[1])*(c[0]-a[0]):
            return False
        return (b[0]-a[0])*(c[0]-b[0]) + (b[1]-a[1])*(c[1]-b[1]) > 0

    # Rotate at every occurrence of the minimum vertex so both collinear start
    # points and self-touching loops canonicalize identically.
    min_pt = min(edge[0] for edge in edges)
    best = None
    for pivot, start_edge in enumerate(edges):
        if start_edge[0] != min_pt:
            continue
        ordered = []
        for edge in edges[pivot:] + edges[:pivot]:
            if ordered and redundant(ordered[-1], edge):
                ordered[-1] = (ordered[-1][0], edge[-1])
            else:
                ordered.append(edge)
        forward = tuple(ordered)
        backward = tuple(edge[::-1] for edge in reversed(ordered))
        candidate = forward if forward < backward else backward
        if best is None or candidate < best:
            best = candidate
    return best


def prepare_duplicate_cuts(paths, resources, generic_spot, conflicts=None):
    """Remove only proven duplicate strokes, never approximate or reshape a cut."""
    from pdf_cut_colors import _signature
    # Most cuts are unique. Avoid building and storing a second full set of
    # vectors for large sticker sheets. Equal loops share the same extremes.
    candidates = {}
    for path in paths:
        if not path.get('boundary', path['closed']):
            continue
        anchors = [tuple(v[-2:]) for _, v in path['commands'] if v]
        candidates.setdefault((min(anchors), max(anchors)), []).append(path)
    groups = {}
    for bucket in candidates.values():
        if len(bucket) > 1:
            for path in bucket:
                groups.setdefault(_closed_cut_key(path), []).append(path)
    removed = set()
    def definition(path):
        source = path.get('sourceColor')
        if not source:
            return None
        space = resources['/ColorSpace'][source['resource']]
        return (path['operation'], path.get('sourceSpot'), _signature(space), tuple(source['values']))
    for group in groups.values():
        if len(group) < 2:
            continue
        # Offer a choice only for two unambiguous source definitions tracing
        # the very same closed vector. Never change the operation of a stroke.
        if (conflicts is not None and {p['operation'] for p in group} == {'thru', 'kiss'}
                and all(p['closed'] and not p.get('irregularCut') and p.get('sourceColor') for p in group)
                and len({definition(p) for p in group}) == 2):
            conflicts.append(group)
            continue
        explicit = [p for p in group if p['operation'] in ('thru', 'kiss') and p.get('sourceSpot') != generic_spot]
        definitions = {definition(p) for p in explicit}
        if explicit and len(definitions) == 1 and None not in definitions:
            # A named through/kiss cut disambiguates its identical generic copy.
            keeper = explicit[0]
            for path in group:
                generic_copy = path.get('sourceSpot') == generic_spot and path['operation'] in ('contour', keeper['operation'])
                if path is not keeper and (generic_copy or definition(path) == definition(keeper)):
                    removed.add(path['id'])
        elif not explicit:
            definitions = {definition(p) for p in group}
            if len(definitions) == 1 and None not in definitions:
                removed.update(p['id'] for p in group[1:])
    return [path for path in paths if path['id'] not in removed], len(removed)


def _review_duplicate_cuts(raw, mapping, cut_spot, groups, approval, rotated_pages,
                           cut_approval, guide_approval):
    """A through/kiss conflict can only be settled for this exact import."""
    error = 'The duplicate cut review does not match this file. Add it again and choose the cut type.'
    if not groups:
        if approval is not None:
            raise ValueError(error)
        return set()
    candidates = [group[0] for group in groups]
    review = unnamed_cut_review(raw, mapping, candidates, previews=approval is None,
                                cut_spot=cut_spot, rotated_pages=rotated_pages)
    # Bind both alternatives on every page and any earlier review decisions.
    choices = [[(p['id'], p['operation']) for p in group] for group in groups]
    identity = ['duplicate-v1', review['id'], choices, cut_approval, guide_approval]
    review['id'] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    review['kind'] = 'duplicate'
    if approval is None:
        raise CutReviewRequired(review)
    if (not isinstance(approval, dict) or set(approval) != {'id', 'sourceHash', 'operation'}
            or approval['id'] != review['id'] or approval['sourceHash'] != review['sourceHash']
            or approval['operation'] not in ('thru', 'kiss')):
        raise ValueError(error)
    excluded = set()
    for group in groups:
        keeper = next(p for p in group if p['operation'] == approval['operation'])
        excluded.update(p['id'] for p in group if p is not keeper)
    return excluded


def group_paths(paths):
    """Outermost closed contours own contained cuts; ambiguous geometry rejects."""
    from shapely.geometry import LineString
    if not paths:raise ValueError('No cut lines found. Check the cut spot names or cut layer mapping, then import a file with vector cut strokes.')
    closed={i:Polygon(p['pdfPoints']) for i,p in enumerate(paths) if p.get('boundary',p['closed'])}
    open_paths=[LineString(p['pdfPoints']) for p in paths if not p.get('boundary',p['closed'])]
    if len(open_paths) > 1:
        open_tree = STRtree(open_paths)
        oi, oj = open_tree.query(open_paths, predicate='intersects')
        for i, j in zip(oi, oj):
            if i < j and open_paths[i].equals(open_paths[j]):
                raise ValueError('Duplicate/coincident open cuts need review in the source.')
    keys=list(closed); geometries=list(closed.values()); tree=STRtree(geometries)
    outer={i:p for i,p in closed.items() if not any(keys[k]!=i and geometries[k].covers(p) for k in tree.query(p))}
    for i,a in closed.items():
        for position in tree.query(a):
            j=keys[position]; b=closed[j]
            if j<=i:continue
            if a.equals(b):raise ValueError('Duplicate/coincident cut boundaries need review in the source.')
            # Interior tool paths may cross while still belonging to one outer
            # piece. Preserve them; the ownership check below still requires
            # every cut to fit wholly inside exactly one outer boundary.
            if i in outer and j in outer and a.intersection(b).area>.001:raise ValueError('Cut boundaries overlap without a unique piece owner.')
    if not outer:raise ValueError('No closed piece boundary found. Open cut paths need a containing closed boundary.')
    owned={i:[] for i in outer}
    outer_keys=list(outer); boundaries=[p.buffer(.001) for p in outer.values()]
    for b in boundaries:
        shapely.prepare(b)
    owner_tree=STRtree(boundaries)
    for index,path in enumerate(paths):
        geometry=closed[index] if index in closed else LineString(path['pdfPoints'])
        owners=[outer_keys[k] for k in owner_tree.query(geometry) if boundaries[k].covers(geometry)]
        if len(owners)!=1:raise ValueError('A cut path has no unique piece owner. Keep every cut inside one closed piece boundary.')
        owned[owners[0]].append(path)
    return [{**paths[i],'cutPaths':owned[i]} for i in outer]


@print_pdf_context
def read_document(raw, bleed_mm=0, cut_spot='CutContour', cut_mapping=None, guide_approval=None, cut_approval=None, prepare=False,
                  _approved_outline_ids=None, *, duplicate_approval=None):
    from cut_mapping import import_mapping,counts,classify
    if not raw[:1024].lstrip().startswith(b'%PDF-'):raise ValueError('Use PDF, or save AI with Create PDF Compatible File enabled.')
    if not isinstance(cut_spot,str) or not cut_spot or len(cut_spot)>80 or any(ord(c)<32 for c in cut_spot):raise ValueError('Enter a valid generic cut spot name.')
    if type(bleed_mm) not in (int,float) or not math.isfinite(bleed_mm) or not 0<=bleed_mm<=25:raise ValueError('Existing artwork bleed must be between 0 and 25 mm.')
    mapping=import_mapping(cut_mapping,cut_spot)
    extraction_mapping = mapping
    if not mapping['genericOperation']:
        # First give exact copies of a named cut a chance to disambiguate a
        # generic stroke. Any remaining generic path still requires a choice.
        extraction_mapping = {**mapping, 'genericOperation': 'contour'}
    if isinstance(raw, mmap.mmap): raw.seek(0)
    reader=PdfReader(raw if isinstance(raw, mmap.mmap) else io.BytesIO(raw),strict=False)
    if reader.is_encrypted:raise ValueError('Export an unencrypted PDF for nesting.')
    if not 1<=len(reader.pages)<=25:raise ValueError('Import between 1 and 25 PDF pages at a time.')
    if '/OCProperties' in reader.root_object:
        properties=reader.root_object['/OCProperties'];default=properties.get('/D',DictionaryObject()).get_object()
        if str(default.get('/BaseState','/ON'))!='/ON' or default.get('/OFF') or default.get('/AS'):raise ValueError('Export a print-only PDF with all layers visible. Hidden or conditional visibility is unsupported.')
        for group in properties.get('/OCGs',[]):
            validate_layer_usage(group.get_object())
    writer=PdfWriter();pieces=[];registration_removed=0;path_count=0;page_paths=[];candidates=ReviewCandidates();image_bounds=[]
    blank_pages = set()
    rotated_pages = {}
    known_cuts = False
    preparation={}
    unnamed_operation = None
    approved_pages = None
    approval_error = 'The cut review does not match this file. Add it again and review its outlines.'
    if cut_approval is not None:
        approval_fields = {'id', 'sourceHash', 'operation'}
        if (not isinstance(cut_approval, dict) or set(cut_approval) not in (approval_fields, approval_fields | {'pages'})
                or cut_approval['operation'] not in ('kiss', 'thru')):
            raise ValueError(approval_error)
        unnamed_operation = cut_approval['operation']
        if 'pages' in cut_approval:
            approved_pages = cut_approval['pages']
            if (not isinstance(approved_pages, list) or len(approved_pages) > len(reader.pages)
                    or any(type(number) is not int or not 1 <= number <= len(reader.pages) for number in approved_pages)):
                raise ValueError(approval_error)
    for i,original in enumerate(reader.pages):
        if original.get('/Annots'):raise ValueError('Flatten annotations/forms in a print-only PDF before nesting.')
        if float(original.get('/UserUnit',1))!=1:raise ValueError('PDF UserUnit scaling is unsupported. Export at actual size with standard PDF units.')
        # Native Illustrator editing data is not PDF paint and is not needed in
        # the local print source. Preserve the original uploaded AI separately.
        page=writer.add_page(original, excluded_keys=['/PieceInfo', '/Thumb'])
        # Rotation normalization inserts operators even in an empty stream.
        rotation = page.rotation
        if rotation and (not can_verify_empty_contents(original) or has_content_operators(page)):
            # pypdf replaces content in place. Detach streams that other pages may share.
            content = page.get_contents()
            if content is not None:
                page[NameObject('/Contents')] = content
            page.transfer_rotation_to_content()
            rotated_pages[i] = (rotation, visible_page_bounds(page))
        first_candidate = len(candidates)
        operation = unnamed_operation if approved_pages is None or i + 1 in approved_pages else None
        paths, removed, blank = extract_page(page, writer, cut_spot, i, extraction_mapping, candidates,
                                             operation if _approved_outline_ids is not None else None, image_bounds,
                                             allow_mixed_artwork=prepare,approved_outline_ids=_approved_outline_ids,preparation=preparation,
                                             filled_operation=operation)
        if candidates.overflowed:
            mapped=[p for p in paths if not p.get('fromUnlabeled')]
            if not mapped:
                raise ValueError('More than 5000 closed artwork outlines have no recognized cut name. '
                                 'Name the actual cut layer or spot color so printed detail is not treated as cuts.')
            # The first pass may encounter thousands of decorative strokes
            # before the named cuts. Re-scan only on overflow, with those cuts
            # now known; never truncate the set that an operator must review.
            styles={p['strokeStyle'] for p in mapped if p.get('strokeStyle') and p.get('boundary')}
            boundaries=[nesting_boundary(p) for p in mapped if p.get('boundary')]
            boundary_tree = STRtree(boundaries) if boundaries else None
            del candidates[first_candidate:]
            candidates.overflowed=False
            if prepare and styles:
                def eligible(candidate):
                    return candidate.get('strokeStyle') in styles and (
                        boundary_tree is None or len(boundary_tree.query(Polygon(candidate['pdfPoints']), predicate='intersects')) == 0)
                scratch=PdfWriter()
                retry=scratch.add_page(original,excluded_keys=['/PieceInfo','/Thumb'])
                if i in rotated_pages:
                    content=retry.get_contents()
                    if content is not None:retry[NameObject('/Contents')]=content
                    retry.transfer_rotation_to_content()
                extract_page(retry,scratch,cut_spot,i,extraction_mapping,candidates,
                             allow_mixed_artwork=prepare,candidate_filter=eligible)
            if candidates.overflowed:
                raise ValueError('More than 5000 separate unnamed outlines still need cut review. '
                                 'Name the actual cut layer or spot color before nesting.')
        if any(not path.get('fromUnlabeled') for path in paths):
            known_cuts = True
            # Only offer separate outlines with the same process stroke style as
            # an established cut. Interior decoration remains printed artwork.
            mapped=[p for p in paths if not p.get('fromUnlabeled')]
            styles={p['strokeStyle'] for p in mapped if p.get('strokeStyle') and p.get('boundary')}
            if not (prepare and styles):
                del candidates[first_candidate:]
            else:
                boundaries=[nesting_boundary(p) for p in mapped if p.get('boundary')]
                boundary_tree = STRtree(boundaries) if boundaries else None
                candidates[first_candidate:]=[c for c in candidates[first_candidate:] if c.get('strokeStyle') in styles
                    and (boundary_tree is None or len(boundary_tree.query(Polygon(c['pdfPoints']), predicate='intersects')) == 0)]
        registration_removed += removed
        path_count += len(paths)
        if path_count>5000:raise ValueError('Use no more than 5000 cut paths per file.')
        if blank and can_verify_empty_contents(original):
            blank_pages.add(i)
        page_paths.append(paths)
    if len(blank_pages) == len(page_paths):
        raise ValueError('No cut lines found. Every PDF page is blank.')
    if blank_pages:
        verify_blank_pages(raw, len(page_paths), blank_pages)
    if candidates:
        # In a mixed file the generic spot can change mapped cuts on other pages
        # without changing the unnamed candidates. Keep legacy IDs for all-unnamed files.
        review = unnamed_cut_review(raw, mapping, candidates, previews=cut_approval is None,
                                    cut_spot=cut_spot if known_cuts or any(p.get('filledOutline') for p in candidates) else None,
                                    rotated_pages=rotated_pages)
        if cut_approval is None: raise CutReviewRequired(review)
        review_pages = sorted({candidate['page'] + 1 for candidate in candidates})
        # Older approvals had no page list and were only valid on documents with no mapped cuts.
        scope_matches = not known_cuts if approved_pages is None else approved_pages == review_pages
        if cut_approval['id'] != review['id'] or cut_approval['sourceHash'] != review['sourceHash'] or not scope_matches:
            raise ValueError(approval_error)
        if _approved_outline_ids is None and not all(p.get('filledOutline') for p in candidates):
            return read_document(raw,bleed_mm,cut_spot,cut_mapping,guide_approval,cut_approval,prepare,
                                 _approved_outline_ids={c['id'] for c in candidates}, duplicate_approval=duplicate_approval)
    elif cut_approval is not None:
        raise ValueError('This file has no matching unnamed cut review. Add the original file again.')
    review=guide_review(raw,mapping,cut_spot,page_paths)
    excluded=[]
    if review:
        expected=[p['id'] for p in review['lines']]
        if guide_approval is None:raise GuideReviewRequired(review)
        if (not isinstance(guide_approval,dict) or guide_approval.get('id')!=review['id']
                or guide_approval.get('sourceHash')!=review['sourceHash'] or guide_approval.get('excludedIds')!=expected):
            raise ValueError('The guide review does not match this file and cut mapping. Add the file again and review its lines.')
        excluded=expected
    elif guide_approval is not None:
        raise ValueError('This file has no matching guide review. Add the original file again.')
    duplicate_cuts = 0
    conflicts = []
    for i, (page, paths) in enumerate(zip(writer.pages, page_paths)):
        if i in blank_pages:
            continue
        kept = [p for p in paths if p['id'] not in excluded]
        page_paths[i], removed = prepare_duplicate_cuts(
            kept, page['/Resources'], cut_spot, conflicts if prepare else None)
        duplicate_cuts += removed
    rejected = _review_duplicate_cuts(raw, mapping, cut_spot, conflicts, duplicate_approval,
                                       rotated_pages, cut_approval, guide_approval)
    for i,(page,paths) in enumerate(zip(writer.pages,page_paths)):
        # Keep original page indexes for artwork and previews. Only pages with
        # no source operators can skip the cut requirement.
        if i in blank_pages:
            continue
        if rejected:
            paths = [p for p in paths if p['id'] not in rejected]
        if not mapping['genericOperation']:
            for path in paths:
                if path['operation'] == 'contour' and not path.get('fromUnlabeled'):
                    classify(mapping, path.get('sourceSpot'), path.get('sourceLayers', []), cut_spot)
        prepared = None
        irregular = any(p.get('irregularCut') for p in paths)
        if prepare and (len(paths) <= 200 or irregular):
            from pdf_source_groups import prepare_groups
            crop = box(*map(float,page.cropbox))
            if any(not crop.buffer(.001).covers(LineString(p['pdfPoints'])) for p in paths):
                raise ValueError('A cut path extends outside its PDF page. Nothing was removed.')
            prepared = prepare_groups(page, writer, paths)
            if not prepared and irregular:
                from pdf_cut_geometry import preserve_page_group
                prepared = preserve_page_group(page, paths)
        if prepared:
            for piece_number,piece in enumerate(prepared,1):
                name = f'Page {i+1} · print-only artwork {piece_number} (no cuts)' if piece.get('printOnly') else f'Page {i+1} · piece {piece_number}'
                if piece.get('preservedPageGroup') or piece.get('preservedArtworkGroup'):
                    name = f'Page {i+1} · kept together'
                piece.update(id='pdf-'+str(len(pieces)+1),name=name)
                pieces.append(piece)
            continue
        page_pieces=group_paths(paths);crop=box(*map(float,page.cropbox))
        envelopes=[Polygon(p['pdfPoints']).buffer(bleed_mm/MM,join_style=2) if bleed_mm else Polygon(p['pdfPoints']) for p in page_pieces]
        envelope_tree=STRtree(envelopes)
        for piece_number,piece in enumerate(page_pieces,1):
            envelope=envelopes[piece_number-1]
            if not crop.buffer(.001).covers(envelope):raise ValueError('A piece plus bleed extends outside its PDF page. Correct the source or bleed setting.')
            if any(k<piece_number-1 and envelope.intersection(envelopes[k]).area>.001 for k in envelope_tree.query(envelope)):raise ValueError('Pieces or their bleed areas overlap. Separate printable pieces in the source.')
            x0,y0,x1,y1=envelope.bounds
            piece.update(id='pdf-'+str(len(pieces)+1),name=f'Page {i+1} · piece {piece_number}',anchor=[x0,y1],bounds=[x0,y0,x1,y1],
                         points=[[(x-x0)*MM,(y1-y)*MM] for x,y in envelope.exterior.coords[:-1]],
                         clipCommands=[('m',list(envelope.exterior.coords[0]))]+[('l',list(p)) for p in envelope.exterior.coords[1:]]+[('h',[])])
            if not bleed_mm:piece['clipCommands']=piece['commands']
            piece['cutCounts']=counts(piece);pieces.append(piece)
        if len(pieces)>5000:raise ValueError('Use no more than 5000 pieces per file.')
    if '/OutputIntents' in reader.root_object:writer.root_object[NameObject('/OutputIntents')]=reader.root_object['/OutputIntents'].clone(writer)
    # Source optional-content wrappers were flattened only after visibility checks.
    writer.root_object.pop('/OCProperties',None)
    buf=io.BytesIO();writer.write(buf)
    warnings=['Review piece ownership, cut types, size and existing bleed. Ink coverage and nested separate pieces are not automatically identified.']
    if registration_removed:warnings.append(f'{registration_removed} registration paint object(s) removed. Let the RIP generate new sheet registration marks.')
    if excluded:warnings.append(f'{len(excluded)} dashed guide line(s) excluded after operator review. Original artwork and remaining cuts are unchanged.')
    if duplicate_cuts:warnings.append(f'{duplicate_cuts} identical duplicate cut outline(s) removed from the working copy. Original artwork and retained cuts are unchanged.')
    if conflicts:
        operation = 'through cut' if duplicate_approval['operation'] == 'thru' else 'kiss cut'
        warnings.append(f'Kept one {operation} per highlighted outline after duplicate cut review ({len(conflicts)} total).')
    if preparation.get('mixedLayerArtwork'):warnings.append('Printed artwork found on cut layers was preserved as artwork; existing vector cuts were kept separately.')
    if preparation.get('cutSpotArtwork'):warnings.append(f"{preparation['cutSpotArtwork']} clipped fill(s) using cut-like spot names were preserved as printed artwork; their separate original cut strokes were kept unchanged.")
    return buf.getvalue(),{'modelVersion':2,'pieces':pieces,'bleedMm':bleed_mm,'cutSpot':cut_spot,'cutMapping':mapping,
                          'reviewedDuplicateCuts':duplicate_approval,
                          'registrationPaintRemoved':registration_removed,'preparedDuplicateCuts':duplicate_cuts,'excludedGuideIds':excluded,'reviewedCutOutlines':cut_approval,'imagePaintBounds':image_bounds,'warnings':warnings,'pages':len(reader.pages)}


def cut_bounds(piece):
    points = [point for path in piece.get('cutPaths') or [] for point in path.get('pdfPoints') or []]
    if len(points) < 2:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def bleed_artwork_matrix(bounds, bleed_mm):
    """Scale artwork about the cut-bounds center so each side grows by bleed_mm.

    The returned PDF matrix is applied only to the clip and art. Cut strokes stay
    on the original contour.
    """
    if not bounds or isinstance(bleed_mm, bool) or not isinstance(bleed_mm, (int, float)):
        return None
    if not math.isfinite(bleed_mm) or bleed_mm <= 0:
        return None
    x0, y0, x1, y1 = bounds
    width, height = x1 - x0, y1 - y0
    if width <= 1e-6 or height <= 1e-6:
        return None
    bleed = bleed_mm / MM
    sx = (width + 2 * bleed) / width
    sy = (height + 2 * bleed) / height
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return (sx, 0, 0, sy, cx * (1 - sx), cy * (1 - sy))



def prepare_nesting_geometry(job, documents=None):
    """Reserve exported paint while preserving source coordinates and cut paths.

    PDF Bezier controls enclose the exact clipped path, so the convex hull is
    conservative even when the cut polygon was flattened for the search. Apply
    the same nonuniform matrix as export, including any existing import bleed.
    Never accept a client-supplied print envelope.
    """
    bleed = job.get('settings', {}).get('autoBleedMm') or 0
    if type(bleed) not in (int, float) or not math.isfinite(bleed) or not 0 <= bleed <= 25:
        raise ValueError('Auto bleed must be from 0 to 25 mm.')
    parts = job.get('parts', []) + [p for fill in job.get('fillJobs', []) for p in fill['parts']]
    piece_maps = {}
    for part in parts:
        part.pop('nestingPoints', None)
        if not bleed:
            continue
        original = Polygon(part['points'])
        if part.get('documentId'):
            doc_id = part['documentId']
            if not documents or doc_id not in documents:
                raise ValueError('Load the original PDF before adding auto bleed.')
            meta = documents[doc_id][1]
            if meta.get('artworkPreserved'):
                raise ValueError('Prepared artwork already retains its bleed; automatic enlargement is unavailable.')
            by_piece = piece_maps.get(doc_id)
            if by_piece is None:
                by_piece = piece_maps[doc_id] = {p['id']: p for p in meta['pieces']}
            piece = by_piece[part['pdfPieceId']]
            transform = bleed_artwork_matrix(cut_bounds(piece), bleed)
            if transform is None:
                continue
            controls = [point(transform, values[i:i+2]) for op, values in piece['clipCommands']
                        for i in range(0, len(values), 2)]
            x0, y1 = piece['anchor']
            envelope = MultiPoint([((x-x0)*MM, (y1-y)*MM) for x, y in controls]).convex_hull
            envelope = original.union(envelope).convex_hull
        else:
            # SVG auto bleed uses round strokes; miter space contains that paint.
            envelope = original.buffer(bleed, join_style=2)
        part['nestingPoints'] = [list(p) for p in envelope.exterior.coords[:-1]]


def validate_auto_bleed_export(job, result, documents):
    """Independently reject a stale/tampered layout at the final PDF boundary."""
    if not job.get('settings', {}).get('autoBleedMm'):
        return
    import numpy as np
    checked = copy.deepcopy(job)
    prepare_nesting_geometry(checked, documents)
    parts = {p['id']: p for p in checked['parts']}
    base_polygons = {pid: Polygon(p.get('nestingPoints', p['points'])) for pid, p in parts.items()}
    orientations = {}
    settings = checked.get('settings', {})
    margin, gap = settings.get('margin', 0), settings.get('gap', 0)
    sheets = result.get('sheets') or [{'index': 0, 'offset': 0, 'usedLength': result['usedLength']}]
    by_sheet = {}
    for placement in result['placements']:
        by_sheet.setdefault(placement.get('sheet', 0), []).append(placement)
    for sheet in sheets:
        sheet_placements = by_sheet.get(sheet['index'], ())
        if not sheet_placements:
            continue
        boundary = box(margin, margin, result['width']-margin, sheet['usedLength']-margin)
        covered = boundary.buffer(.001)
        shapely.prepare(covered)
        b_x0, b_y0, b_x1, b_y1 = boundary.bounds
        offset = sheet['offset']
        n_occ = len(sheet_placements)
        grouped_indices = {}
        grouped_offsets = {}
        for idx, placement in enumerate(sheet_placements):
            key = (placement['id'], placement['rotation'])
            if key not in orientations:
                poly = rotate(base_polygons[placement['id']], placement['rotation'], origin=(0, 0))
                orientations[key] = (poly, shapely.get_coordinates(poly), len(poly.interiors) == 0)
            grouped_indices.setdefault(key, []).append(idx)
            grouped_offsets.setdefault(key, []).append((placement['x'], placement['y'] - offset))
        occupied = [None] * n_occ
        for key, indices in grouped_indices.items():
            poly, coords, simple = orientations[key]
            offsets = grouped_offsets[key]
            if simple and len(indices) > 1:
                off_arr = np.asarray(offsets, dtype=np.float64)
                batch = shapely.polygons(coords[None, :, :] + off_arr[:, None, :])
                for pos, geom in zip(indices, batch):
                    occupied[pos] = geom
            else:
                for pos, (px, py) in zip(indices, offsets):
                    occupied[pos] = shapely.polygons(coords + (px, py)) if simple else translate(poly, px, py)
        occ_arr = np.asarray(occupied, dtype=object)
        all_bounds = shapely.bounds(occ_arr)
        outside = ((all_bounds[:, 0] < b_x0) | (all_bounds[:, 1] < b_y0) |
                   (all_bounds[:, 2] > b_x1) | (all_bounds[:, 3] > b_y1))
        for idx in np.flatnonzero(outside):
            if not covered.covers(occupied[int(idx)]):
                raise ValueError('Auto bleed needs more space. Nest again with this bleed setting before exporting.')
        if n_occ > 1:
            tree = STRtree(occ_arr)
            li, ri = tree.query(occ_arr, predicate='dwithin', distance=gap)
            mask = li < ri
            if np.any(mask):
                la, rb = li[mask], ri[mask]
                dists = shapely.distance(occ_arr[la], occ_arr[rb])
                if np.any(dists + .001 < gap):
                    raise ValueError('Auto bleed needs more space. Nest again with this bleed setting before exporting.')
                zero_mask = dists == 0.0
                if np.any(zero_mask):
                    for a_i, b_i in zip(la[zero_mask], rb[zero_mask]):
                        if occupied[int(a_i)].intersection(occupied[int(b_i)]).area > .0001:
                            raise ValueError('Auto bleed needs more space. Nest again with this bleed setting before exporting.')


def regmark_operators(width_mm, height_mm, margin_mm):
    """Corner LNRegmark strokes in PDF points. No barcode."""
    band = margin_mm if isinstance(margin_mm, (int, float)) and not isinstance(margin_mm, bool) and margin_mm > 1 else 6
    inset = min(band * 0.4, width_mm * 0.2, height_mm * 0.2) / MM
    arm = min(max(band * 0.5, 4), 14) / MM
    width, height = width_mm / MM, height_mm / MM
    corners = ((inset, inset, 1, 1), (width - inset, inset, -1, 1), (inset, height - inset, 1, -1), (width - inset, height - inset, -1, -1))
    parts = []
    for x, y, sx, sy in corners:
        parts.append(f'{x:.3f} {y:.3f} m {x + sx * arm:.3f} {y:.3f} l {x:.3f} {y:.3f} m {x:.3f} {y + sy * arm:.3f} l')
    return ' '.join(parts) + ' S'


def form_from_page(page, writer, content=None, resources=None, bounds=None, shared_resources=None):
    from pdf_shading import solid_shadings, compatible_forms
    bbox = page.get('/CropBox', page.mediabox)
    if bounds is not None:
        # Owned artwork has already been proved to fit inside these bounds.
        # Retain the source page crop while avoiding a whole-page selection box.
        bbox = RectangleObject([max(float(bbox[0]), bounds[0]), max(float(bbox[1]), bounds[1]),
                                min(float(bbox[2]), bounds[2]), min(float(bbox[3]), bounds[3])])
    if shared_resources is None:
        content, resources = solid_shadings(page.get_contents().get_data() if content is None else content,
                                            page['/Resources'] if resources is None else resources, bbox)
        shared_resources = resources.clone(writer)
        compatible_forms(shared_resources, writer)
    form = DecodedStreamObject(); form.set_data(content)
    form.update({NameObject('/Type'):NameObject('/XObject'),NameObject('/Subtype'):NameObject('/Form'),
                 NameObject('/BBox'):bbox.clone(writer),NameObject('/Resources'):shared_resources})
    if '/Group' in page: form[NameObject('/Group')]=page['/Group'].clone(writer)
    return writer._add_object(form.flate_encode())


def sheet_id_operators(width_mm, height_mm, margin_mm, sheet_id):
    """Small layout id in the bottom margin, outside the corner mark area. No barcode."""
    if not isinstance(sheet_id, str) or not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z-]{0,79}', sheet_id):
        return ''
    band = margin_mm if isinstance(margin_mm, (int, float)) and not isinstance(margin_mm, bool) and margin_mm > 0 else 4
    x = (width_mm / 2) / MM
    y = max(band * 0.28, 1.6) / MM
    return f'q 0 g BT /EZSheetFont 6 Tf {x:.2f} {y:.2f} Td ({sheet_id}) Tj ET Q'


@print_pdf_context
def export_pdf(job, result, documents, cut_spot='CutContour', cut_layer='CutContour', sheet_filter=None, cut_mapping=None, sheet_id=None, preview=False):
    """Transform a piece's print art and every owned cut using one rigid matrix."""
    validate_auto_bleed_export(job, result, documents)
    from cut_mapping import output_mapping,OPERATIONS
    mapping=output_mapping({'cutMapping':cut_mapping} if cut_mapping else {'cutSpot':cut_spot,'cutLayer':cut_layer})
    writer=PdfWriter();writer.pdf_header='%PDF-1.7'
    from pdf_export_forms import invocation_bounds, piece_form, clip_bounds
    forms={};readers={};analyzed={};output_intents=[]
    object_pages={}
    streamed_pages={}
    for ident,(raw,meta) in documents.items():
        reader=PdfReader(io.BytesIO(raw));readers[ident]=reader
        if reader.pdf_header>writer.pdf_header:writer.pdf_header=reader.pdf_header
        if '/OutputIntents' in reader.root_object:
            intents=reader.root_object['/OutputIntents']
            profiles=[hashlib.sha256(o.get_object()['/DestOutputProfile'].get_data()).hexdigest() for o in intents if '/DestOutputProfile' in o.get_object()]
            if output_intents and output_intents[0]!=profiles:raise ValueError('Source PDFs have different output profiles. Use compatible source PDFs before mixing jobs.')
            if not output_intents:
                output_intents.append(profiles);writer.root_object[NameObject('/OutputIntents')]=intents.clone(writer)
        for page_index,page in enumerate(reader.pages):
            analyzed[(ident,page_index)]=invocation_bounds(page,reader)
            if analyzed[(ident,page_index)] is None and meta.get('artworkPreserved'):
                from pdf_piece_objects import MAX_SOURCE_BYTES
                from pdf_large_pieces import large_piece_forms
                pieces = [p for p in meta['pieces'] if p['page'] == page_index]
                if (len(pieces) > 1 and all('sourceObjectIds' not in p and not p.get('preservedPageGroup') for p in pieces)
                        and len(page.get_contents().get_data()) > MAX_SOURCE_BYTES):
                    streams = large_piece_forms(page, pieces)
                    if streams is not None:
                        # The streaming selector rejects shading operators.
                        # Normalize nested Forms once and reference one shared
                        # resource dictionary across all original-size stickers.
                        from pdf_shading import compatible_forms
                        resources = page['/Resources'].clone(writer)
                        compatible_forms(resources, writer)
                        streamed_pages[(ident,page_index)] = (streams, writer._add_object(resources))
                        continue
            if meta.get('artworkPreserved') and not preview or any(p['page']==page_index and 'sourceObjectIds' in p for p in meta['pieces']):
                from pdf_piece_objects import analyze_objects
                try:
                    object_pages[(ident,page_index)] = analyze_objects(page,reader,keep_unseen=any(p['page']==page_index and 'sourceObjectIds' in p for p in meta['pieces']))
                except ValueError:
                    # Uncertain object ownership retains the established export;
                    # optimization must never discard artwork or block a job.
                    object_pages[(ident,page_index)] = None
    active=[op for op in OPERATIONS if any(c['operation']==op for raw,meta in documents.values() for p in meta['pieces'] for c in p['cutPaths'])]
    settings=job.get('settings') or {}
    draw_marks=settings.get('drawRegmarks') is True
    bleed_mm=settings.get('autoBleedMm') or 0
    if bleed_mm and any(meta.get('artworkPreserved') for _,meta in documents.values()):
        raise ValueError('Original artwork preservation does not allow automatic enlargement.')
    groups={};keys={}
    from pdf_cut_colors import CutColors
    cut_colors=CutColors(documents,readers,mapping)
    for index,operation in enumerate(active):
        config=mapping['outputs'][operation];keys[operation]=('/EZCut'+(str(index) if index else ''),'/EZCutLayer'+(str(index) if index else ''))
        groups[operation]=writer._add_object(DictionaryObject({NameObject('/Type'):NameObject('/OCG'),NameObject('/Name'):TextStringObject(config['layer'])}))
    reg_group=reg_space=None
    if draw_marks:
        reg_group=writer._add_object(DictionaryObject({NameObject('/Type'):NameObject('/OCG'),NameObject('/Name'):TextStringObject('LNRegmark')}))
        reg_tint=DictionaryObject({NameObject('/FunctionType'):NumberObject(2),NameObject('/Domain'):ArrayObject([NumberObject(0),NumberObject(1)]),NameObject('/C0'):ArrayObject([NumberObject(0)]*4),NameObject('/C1'):ArrayObject([NumberObject(0),NumberObject(0),NumberObject(0),NumberObject(1)]),NameObject('/N'):NumberObject(1)})
        reg_space=ArrayObject([NameObject('/Separation'),NameObject('/LNRegmark'),NameObject('/DeviceCMYK'),writer._add_object(reg_tint)])
    print_group = writer._add_object(DictionaryObject({NameObject('/Type'):NameObject('/OCG'),NameObject('/Name'):TextStringObject('Print')}))
    layers=ArrayObject(([print_group] if print_group else [])+list(groups.values())+([reg_group] if reg_group else []))
    writer.root_object[NameObject('/OCProperties')]=DictionaryObject({NameObject('/OCGs'):layers,NameObject('/D'):DictionaryObject({NameObject('/Order'):layers,NameObject('/ON'):layers})})
    parts={p['id']:p for p in job['parts']}
    piece_maps={ident:{p['id']:p for p in meta['pieces']} for ident,(_,meta) in documents.items()}
    clip_text_cache={}; cut_chunk_cache={}; bleed_cache={}
    sheets=result.get('sheets') or [{'index':0,'offset':0,'usedLength':result['usedLength']}]
    placements_by_sheet={}
    for placement in result['placements']:
        placements_by_sheet.setdefault(placement.get('sheet',0),[]).append(placement)
    for sheet in sheets:
        if sheet_filter is not None and sheet['index']!=sheet_filter:continue
        if not 0<sheet['usedLength']<=5000 or not 0<result['width']<=5000:raise ValueError('PDF sheets are limited to 5000 mm per side. Set a maximum sheet length for a longer batch.')
        page_width=sheet.get('previewWidth',result['width']) if preview else result['width']
        page=writer.add_blank_page(width=page_width/MM,height=sheet['usedLength']/MM)
        color_spaces={NameObject(key):space.clone(writer) for key,space in cut_colors.spaces.items()}
        properties={NameObject(keys[op][1]):groups[op] for op in active}
        if print_group:
            properties[NameObject('/EZPrint')] = print_group
        if draw_marks:
            color_spaces[NameObject('/EZReg')]=reg_space
            properties[NameObject('/EZRegLayer')]=reg_group
        resources=DictionaryObject({NameObject('/XObject'):DictionaryObject(),NameObject('/ColorSpace'):DictionaryObject(color_spaces),
            NameObject('/Properties'):DictionaryObject(properties),
            NameObject('/ExtGState'):DictionaryObject({NameObject('/EZOverprint'):DictionaryObject({NameObject('/Type'):NameObject('/ExtGState'),NameObject('/OP'):__import__('pypdf').generic.BooleanObject(True)})})})
        page[NameObject('/Resources')]=resources;chunks=[];form_keys={}
        for placement in placements_by_sheet.get(sheet['index'],()):
            part=parts[placement['id']];ident=part['documentId']
            piece=piece_maps[ident][part['pdfPieceId']]
            x0,y1=piece['anchor'];theta=math.radians(placement['rotation']);c,s=math.cos(theta),math.sin(theta)
            tx=placement['x']/MM-c*x0-s*y1
            ty=(sheet['usedLength']-(placement['y']-sheet['offset']))/MM+s*x0-c*y1
            form_id=(ident,piece['page'],piece['id'])
            if form_id not in forms:
                source_page=readers[ident].pages[piece['page']]
                clip=clip_bounds(piece['clipCommands'])
                selected = None
                if piece.get('preservedPageGroup'):
                    # Keep the whole page, with no inferred object selection.
                    selected = None
                elif 'sourceObjectIds' in piece:
                    from pdf_piece_objects import select_object_ids
                    owned = object_pages.get((ident,piece['page']))
                    if owned is None or len(owned[1]) != piece['sourceObjectCount']:
                        raise ValueError('Prepared artwork could not be verified. Add the original file again.')
                    selected = select_object_ids(owned,piece['sourceObjectIds'])
                elif (ident,piece['page']) in object_pages and all(op in ('m','l','h') for op,_ in piece['clipCommands']):
                    from pdf_piece_objects import select_objects
                    envelope=Polygon([values for op,values in piece['clipCommands'] if op in ('m','l')])
                    selected=select_objects(object_pages[(ident,piece['page'])],envelope)
                # Streaming prunes only disjoint paint. Keep the exact original
                # envelope clip, including for objects spanning multiple pieces.
                streamed = streamed_pages.get((ident,piece['page']))
                ref=(form_from_page(source_page,writer,content=streamed[0][piece['id']],bounds=clip,
                                    shared_resources=streamed[1]) if streamed is not None else
                     form_from_page(source_page,writer) if piece.get('preservedPageGroup') else
                     piece_form(source_page,writer,analyzed[(ident,piece['page'])],clip,selected=selected[0])
                     if selected is not None and clip is not None else
                     piece_form(source_page,writer,analyzed[(ident,piece['page'])],clip)
                     if clip is not None else form_from_page(source_page,writer))
                forms[form_id]=(ref,selected is not None)
            if form_id not in form_keys:
                key=NameObject('/Art'+str(len(resources['/XObject'])+1))
                form_keys[form_id]=key;resources['/XObject'][key]=forms[form_id][0]
            key=form_keys[form_id]
            placement_cm=f'{c:.9f} {-s:.9f} {s:.9f} {c:.9f} {tx:.9f} {ty:.9f}'
            piece_key=(ident,piece['id'])
            if piece_key not in bleed_cache:
                bleed=bleed_artwork_matrix(cut_bounds(piece), bleed_mm) if piece.get('cutPaths') else None
                bleed_cache[piece_key]=' '.join(f'{v:.9f}' for v in bleed) if bleed else None
            bleed_cm=bleed_cache[piece_key]
            do_op=('/OC /EZPrint BDC\n'+str(key)+' Do\nEMC') if print_group else (str(key)+' Do')
            if bleed_cm:
                if piece_key not in clip_text_cache:
                    clip_text_cache[piece_key]=path_text(piece['clipCommands'])+'\nW n\n'
                chunk='q\n'+placement_cm+' cm\nq\n'+bleed_cm+' cm\nq\n'+clip_text_cache[piece_key]+do_op+'\nQ\nQ\n'
            else:
                if forms[form_id][1]:
                    clip_commands=''
                else:
                    if piece_key not in clip_text_cache:
                        clip_text_cache[piece_key]=path_text(piece['clipCommands'])+'\nW n\n'
                    clip_commands=clip_text_cache[piece_key]
                chunk='q\n'+placement_cm+' cm\nq\n'+clip_commands+do_op+'\nQ\n'
            if piece_key not in cut_chunk_cache:
                cut_chunk_cache[piece_key]=''.join(
                    '/OC '+keys[path['operation']][1]+' BDC\n/EZOverprint gs\n'+cut_colors.paint(ident,path)+'\n0.25 w\n'+path_text(path['commands'])+'\nS\nEMC\n'
                    for path in piece['cutPaths'])
            chunks.append(chunk+cut_chunk_cache[piece_key]+'Q')
        if draw_marks:
            band=settings.get('markMargin') or settings.get('margin') or 0
            chunks.append('q\n/OC /EZRegLayer BDC\n/EZOverprint gs\n/EZReg CS 1 SCN\n0.4 w\n'+regmark_operators(result['width'], sheet['usedLength'], band)+'\nEMC\nQ')
        label=sheet_id_operators(result['width'], sheet['usedLength'], settings.get('markMargin') or settings.get('margin') or 0, sheet_id)
        if label:
            resources[NameObject('/Font')]=DictionaryObject({NameObject('/EZSheetFont'):DictionaryObject({
                NameObject('/Type'):NameObject('/Font'), NameObject('/Subtype'):NameObject('/Type1'), NameObject('/BaseFont'):NameObject('/Helvetica')})})
            chunks.append(label)
        stream=DecodedStreamObject();stream.set_data('\n'.join(chunks).encode('ascii'));page[NameObject('/Contents')]=writer._add_object(stream.flate_encode())
    writer.add_metadata({'/Creator':'eznest','/Title':'Nested artwork and separate cut operations — review in RIP'})
    out=io.BytesIO();writer.write(out);return out.getvalue()


@print_pdf_context
def import_to_store(raw, folder, bleed_mm=0, cut_spot='CutContour', cut_mapping=None, preserve=False, guide_approval=None, cut_approval=None, duplicate_approval=None):
    folder=Path(folder); folder.mkdir(parents=True,exist_ok=True)
    clean,meta=read_document(raw,0 if preserve else bleed_mm,cut_spot,cut_mapping,guide_approval,cut_approval,
                             prepare=preserve,duplicate_approval=duplicate_approval)
    if preserve:
        from artwork_bounds import preserve_artwork
        meta=preserve_artwork(clean,meta)
    identity=[2,bleed_mm,cut_spot,meta['cutMapping']]
    if preserve:identity=['preserve-artwork-v2',cut_spot,meta['cutMapping']]
    identity.append('source-cut-colors-v1-duplicate-preparation-v1')
    if any(c.get('irregularCut') for p in meta['pieces'] for c in p['cutPaths']):
        identity.append('irregular-cut-placement-v1')
    if meta['excludedGuideIds']:identity.append({'excludedGuideIds':meta['excludedGuideIds']})
    if duplicate_approval:
        identity.append({'reviewedDuplicateCuts':duplicate_approval})
    if cut_approval:
        # The review ID already binds the candidate pages. Keep existing document IDs stable.
        identity.append({'reviewedCutOutlines': {key: cut_approval[key] for key in ('id', 'sourceHash', 'operation')}})
    digest=hashlib.sha256(raw)
    source_hash=digest.hexdigest()
    digest.update(json.dumps(identity,sort_keys=True).encode())
    ident=digest.hexdigest()
    meta.update(id=ident,sourceHash=source_hash)
    # Preview in a separate process through the import worker. PDFium is not thread-safe.
    import pypdfium2 as pdfium
    preview_parts=[];preview_sheets=[];placements=[];preview_items=[];offset=0
    for index,piece in enumerate(meta['pieces']):
        w=(piece['bounds'][2]-piece['bounds'][0])*MM; h=(piece['bounds'][3]-piece['bounds'][1])*MM
        preview_items.append({'id':piece['id'],'documentId':ident,'pdfPieceId':piece['id']})
        preview_sheets.append({'index':index,'offset':offset,'usedLength':h,'previewWidth':w})
        placements.append({'id':piece['id'],'x':0,'y':offset,'rotation':0,'sheet':index});offset+=h
    # One PDF document shares the source Form across all preview pages. Parsing
    # and copying a detailed AI once per piece can take minutes for a full kit.
    preview=export_pdf({'parts':preview_items}, {'width':max(s['previewWidth'] for s in preview_sheets),'usedLength':offset,'placements':placements,'sheets':preview_sheets}, {ident:(clean,meta)},cut_spot,cut_mapping=meta['cutMapping'],preview=True)
    # Keep a large order's screen thumbnails bounded. The print export below
    # still uses the original PDF objects at their original resolution.
    preview_edge=min(600, max(32, int(math.sqrt(6_000_000 / len(meta['pieces'])))))
    from pdf_cut_colors import CutColors
    preview_colors=CutColors({ident:(clean,meta)},{ident:PdfReader(io.BytesIO(clean))},meta['cutMapping'])
    with pdfium.PdfDocument(preview) as doc:
      for index,piece in enumerate(meta['pieces']):
        w=preview_sheets[index]['previewWidth']; h=preview_sheets[index]['usedLength']
        page=doc[index]; bitmap=None
        try:
            bitmap=page.render(scale=min(2,preview_edge/max(page.get_size())),fill_color=(255,255,255,0))
            image=bitmap.to_pil(); buffer=io.BytesIO(); image.save(buffer,format='PNG')
        finally:
            if bitmap is not None:bitmap.close()
            page.close()
        unknown=[]
        for path in piece.get('cutPaths') or []:
            if path.get('operation') in ('thru','kiss','regmark'): continue
            layers=path.get('sourceLayers') or []
            if layers: unknown.append({'source':'layer','name':str(layers[0])})
            elif path.get('sourceSpot'): unknown.append({'source':'spot','name':str(path['sourceSpot'])})
        if not unknown and piece.get('cutCounts',{}).get('contour'):
            unknown.append({'source':'spot','name':cut_spot or 'CutContour'})
        preview_cuts=[]
        x0,y1=piece['anchor']
        for cut in piece['cutPaths']:
            commands=[]
            display_commands=cut['commands']
            if len(meta['pieces'])>200:
                from shapely.geometry import LineString
                pts=list(LineString(cut['pdfPoints']).simplify(.04/MM,preserve_topology=True).coords)
                display_commands=[('m',pts[0])]+[('l',p) for p in pts[1:]]+([('h',[])] if cut['closed'] else [])
            for command,values in display_commands:
                coords=[((value-x0) if index%2==0 else (y1-value))*MM for index,value in enumerate(values)]
                commands.append(('Z' if command=='h' else command.upper())+' '+' '.join(f'{v:.6f}' for v in coords))
            preview_cuts.append({'operation':cut['operation'],'d':' '.join(commands),
                                 'color':preview_colors.preview_color(ident,cut),'sourceSpot':cut.get('sourceSpot')})
        preview_parts.append({'id':piece['id'],'name':piece['name'],'points':piece['points'],'quantity':1,
                              'documentId':ident,'pdfPieceId':piece['id'],'sourcePieceCount':piece.get('sourcePieceCount',1),'cutCounts':piece['cutCounts'],'cutRefs':unknown,'previewCuts':preview_cuts,'preview':'data:image/png;base64,'+base64.b64encode(buffer.getvalue()).decode(), 'previewWidth':w,'previewHeight':h,
                              'preparationNotes':(['Print-only artwork: no cut lines'] if piece.get('printOnly') else [])+
                              (['Kept together to preserve artwork; may use more material'] if piece.get('preservedPageGroup') or piece.get('preservedArtworkGroup') else [])+
                              (['Small or crossing cut retained unchanged; check before cutting'] if any(c.get('irregularCut') for c in piece['cutPaths']) else [])+
                              (['Check automatically matched artwork'] if piece.get('automaticArtworkMatches') else [])+
                              (['Check crossing source cuts: both outlines retained'] if piece.get('retainedCrossingCuts') else [])})
    # Keep the source only while an operator still needs to choose a cut type.
    # The prepared PDF has cut strokes separated out and cannot be re-imported
    # for that choice after the browser's File object is gone.
    if any(part['cutRefs'] for part in preview_parts):
        source = folder/(ident+'.source.pdf')
        temporary = source.with_suffix('.tmp')
        with temporary.open('wb') as stream:
            for offset in range(0, len(raw), 1_048_576):
                stream.write(raw[offset:offset+1_048_576])
        temporary.replace(source)
    (folder/(ident+'.pdf')).write_bytes(clean)
    (folder/(ident+'.json')).write_text(json.dumps(meta),encoding='utf-8')
    return {'format':'pdf','documentId':ident,'parts':preview_parts,'warnings':meta['warnings'],'preparationReview':any(p['preparationNotes'] for p in preview_parts),'excludedGuideCount':len(meta['excludedGuideIds']),'bleedMm':meta['bleedMm'],'artworkPreserved':bool(meta.get('artworkPreserved')),'sourcePieceCount':meta.get('sourcePieceCount',len(meta['pieces'])),'reviewed':False,'modelVersion':2,'registrationPaintRemoved':meta['registrationPaintRemoved'],'cutMapping':meta['cutMapping']}


def load_documents(job, folder, require_review=True):
    documents={}
    for source in job['productionJobs']:
        data=job.get('documentSources',{}).get(source['id'])
        if not data: raise ValueError('PDF export requires PDF/compatible AI jobs only. Export SVG jobs in a separate batch.')
        if require_review and data.get('reviewed') is not True:
            raise ValueError('Review the detected PDF pieces and confirm existing bleed in Job options before exporting.')
        ident=data.get('documentId','')
        if len(ident)!=64 or any(c not in '0123456789abcdef' for c in ident): raise ValueError('Invalid document identity.')
        if ident in documents:
            raw,meta=documents[ident]
        else:
            try:
                raw=(Path(folder)/(ident+'.pdf')).read_bytes()
                meta=json.loads((Path(folder)/(ident+'.json')).read_text(encoding='utf-8'))
            except (OSError,ValueError):
                raise ValueError('A source PDF is unavailable. Re-add the original file.')
        if meta.get('modelVersion')!=2: raise ValueError('Re-add this PDF/AI file to review its cut types with the updated importer.')
        data['excludedGuideCount']=len(meta.get('excludedGuideIds',[]))
        documents[ident]=(raw,meta)
        source_parts=[p for p in job['parts'] if p.get('sourceJobId')==source['id']]
        actual={p['pdfPieceId']:p for p in source_parts}
        expected=set(p['id'] for p in meta['pieces'])
        selected=source.get('selectedPieceIds')
        if selected is not None:
            # Only explicitly selected optional stickers may use a subset.
            # Each one is still checked against its complete stored artwork.
            if (source.get('role')!='fill' or not isinstance(selected,list) or not selected
                    or any(not isinstance(s,str) for s in selected) or len(set(selected))!=len(selected)
                    or not set(selected).issubset(expected)):
                raise ValueError('Invalid sticker selection. Re-add the sticker file.')
            expected=set(selected)
        if len(actual)!=len(source_parts) or set(actual)!=expected: raise ValueError('PDF source pieces no longer match this job. Re-import it.')
        for p in (p for p in meta['pieces'] if p['id'] in expected):
            item=actual[p['id']]
            item['cutCounts']=p['cutCounts']
            if item.get('documentId')!=ident or item['points']!=p['points']: raise ValueError('PDF geometry does not match the original import.')
    return documents


def output_check(job, folder):
    """Readiness for this exact batch, rather than promises made by a profile."""
    issues=[]
    try:
        documents=load_documents(job,folder)
    except ValueError as error:
        issues.append(str(error)); documents={}
    profile=job.get('outputProfile',{})
    if profile.get('format','pdf')!='pdf': issues.append('Choose a PDF output profile for PDF/AI artwork.')
    if profile.get('colorMode','preserve')!='preserve': issues.append('Choose Preserve source colors; color conversion belongs in your RIP.')
    if profile.get('iccProfile'): issues.append('A specific ICC output profile is not applied by eznest. Configure color management in your RIP.')
    if profile.get('registrationOwner')=='file': issues.append('Choose RIP or finishing software for registration marks; eznest does not add them.')
    if any(meta.get('registrationPaintRemoved') for raw,meta in documents.values()) and profile.get('registrationOwner') not in ('rip','finishing'):
        issues.append('Source registration marks were removed. Choose RIP or finishing software to generate new sheet marks.')
    required=profile.get('bleedMm')
    if required is None: issues.append('Confirm required bleed in the output profile (0 for none).')
    elif any(meta['bleedMm']+1e-6<required for raw,meta in documents.values()): issues.append('An imported file reserves less existing bleed than the output profile requires. Re-import with the correct bleed.')
    return {'ready':not issues,'actualFormat':'pdf','issues':issues,'bleedVerification':'operator-reviewed; no automatic ink-coverage verification','colorHandling':'source preserved; RIP manages conversion'}


def worker(request, output, source_file=None):
    request=Path(request); output=Path(output)
    print_copy = None
    sources = ExitStack()
    try:
        data=json.loads(request.read_text(encoding='utf-8'))
        if source_file is not None:
            source = Path(source_file)
            if source.stat().st_size > 32_000_000:
                from pdf_compact import compact_pdf
                print_copy = source.with_name(source.stem + '-print.pdf')
                compact_pdf(source, print_copy)
                source = print_copy
            if not source.stat().st_size:
                raise ValueError('The selected file is empty.')
            stream = sources.enter_context(source.open('rb'))
            raw = sources.enter_context(MappedPdf(stream.fileno(), 0, access=mmap.ACCESS_READ))
        else:
            content=data['content']
            if not isinstance(content,str) or len(content)>MAX_PDF_BASE64_CHARS:
                raise ValueError('JSON PDF imports are limited to 256 MB. Use the browser file upload for larger files.')
            raw=base64.b64decode(content,validate=True)
            if len(raw)>MAX_JSON_PDF_BYTES:
                raise ValueError('JSON PDF imports are limited to 256 MB. Use the browser file upload for larger files.')
        result={'ok':True,'document':import_to_store(raw,output.parent/'documents',data.get('bleedMm',0),data.get('cutSpot','CutContour'),data.get('cutMapping'),preserve=data.get('preserveArtwork') is True,guide_approval=data.get('guideApproval'),cut_approval=data.get('cutApproval'),duplicate_approval=data.get('duplicateApproval'))}
    except CutReviewRequired as error:
        result={'ok':False,'error':str(error),'cutReview':error.review}
    except GuideReviewRequired as error:
        result={'ok':False,'error':str(error),'guideReview':error.review}
    except (MemoryError, LimitReachedError):
        result={'ok':False,'error':'This artwork needs more processing memory than is available. Close other large jobs or use a print-only PDF; the original file has not changed.'}
    except Exception as error:
        result={'ok':False,'error':str(error)}
    finally:
        sources.close()
        if print_copy is not None:
            try:
                print_copy.unlink(missing_ok=True)
            except OSError:
                pass  # The server retries cleanup after this worker exits.
    output.write_text(json.dumps(result),encoding='utf-8')


if __name__=='__main__':
    import sys
    worker(*sys.argv[1:])
