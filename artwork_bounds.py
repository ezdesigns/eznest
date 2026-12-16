"""Conservative print envelopes. Original PDF paint is never rewritten or scaled.

PDFium supplies path/text/image/shading bounds and source clipping. These are
used only to keep neighbouring artwork apart and reserve nesting space. Paint
that connects multiple cut pieces keeps those pieces together as one unit.
"""
import ctypes
from collections import OrderedDict
import math

from shapely.affinity import affine_transform
from shapely.geometry import Polygon, LineString, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

MM = 25.4 / 72
PAD = .40 / MM  # Conservative enclosure/antialias guard; never changes PDF paint.
IDENTITY = (1, 0, 0, 1, 0, 0)


def transformed(shape, matrix):
    a, b, c, d, e, f = matrix
    return affine_transform(shape, (a, c, b, d, e, f))


def enclosing_polygon(points):
    shape = Polygon(points)
    # Compound/self-intersecting fill rules may leave holes. Overestimating the
    # footprint is safe; repairing with buffer(0) can discard painted lobes.
    return shape if shape.is_valid else shape.convex_hull


def compact_enclosure(envelope):
    """Keep detailed paint inside a bounded-complexity nesting outline."""
    if len(envelope.exterior.coords) <= 5001:
        return envelope
    # A small outward guard lets near-collinear paint vertices be removed.
    # Prove coverage: a plain simplify can cut corners off existing bleed.
    for tolerance_mm in (.02, .05, .1):
        tolerance = tolerance_mm / MM
        candidate = envelope.simplify(tolerance, preserve_topology=True).buffer(tolerance * 1.02, quad_segs=2)
        if candidate.geom_type == 'Polygon' and candidate.is_valid and len(candidate.exterior.coords) <= 5001 and candidate.covers(envelope):
            return candidate
    raise ValueError('Artwork outline is too complex to nest safely. Keep this group together in Illustrator.')


def path_parts(count, segment_at, tolerance):
    import pypdfium2.raw as api
    from pdf_io import curve_points
    if not 0 <= count <= 100000:
        raise ValueError('Artwork path is too complex to separate safely.')
    paths, points, controls = [], [], []
    for index in range(count):
        segment = segment_at(index)
        x, y = ctypes.c_float(), ctypes.c_float()
        if not segment or not api.FPDFPathSegment_GetPoint(segment, x, y):
            raise ValueError('An artwork path could not be read.')
        point = [x.value, y.value]
        kind = api.FPDFPathSegment_GetType(segment)
        if kind == api.FPDF_SEGMENT_MOVETO:
            if points:
                paths.append(points)
            points = [point]
        elif kind == api.FPDF_SEGMENT_LINETO:
            points.append(point)
        elif kind == api.FPDF_SEGMENT_BEZIERTO:
            controls.append(point)
            if len(controls) == 3:
                if not points:
                    raise ValueError('An artwork curve has no start.')
                points += curve_points(points[-1], *controls, tolerance=tolerance)
                controls = []
        else:
            raise ValueError('An artwork path uses an unsupported segment.')
        if api.FPDFPathSegment_GetClose(segment) and points:
            if points[0] != points[-1]:
                points.append(points[0])
            paths.append(points)
            points = []
    if controls:
        raise ValueError('An artwork curve is incomplete.')
    if points:
        paths.append(points)
    return paths


def paint_envelopes(page, image_bounds=None, cuts=None, label_for=None):
    import pypdfium2.raw as api
    from pdf_io import matrix
    budget = [0, 0]
    cuts = cuts or []
    cut_tree = STRtree(cuts)
    clip_cache = OrderedDict()
    crop = box(*page.get_bbox())
    image_bounds = image_bounds or []
    image_tree = STRtree([box(*item['box']) for item in image_bounds])

    def visit(objects, parent=IDENTITY, inherited=crop, depth=0, inherited_label=None):
        if depth > 15:
            raise ValueError('Artwork forms are nested too deeply.')
        for obj in objects:
            label = label_for(obj) if label_for is not None and depth == 0 else inherited_label
            budget[0] += 1
            if budget[0] > 1_000_000:
                raise ValueError('Too many artwork objects to separate safely.')
            # Registration text retains its advance but paints nothing in invisible mode.
            if (obj.type == api.FPDF_PAGEOBJ_TEXT and
                    api.FPDFTextObj_GetTextRenderMode(obj) == api.FPDF_TEXTRENDERMODE_INVISIBLE):
                continue
            local = obj.get_matrix().get() if obj.type in (api.FPDF_PAGEOBJ_PATH, api.FPDF_PAGEOBJ_FORM) else IDENTITY
            total = matrix(parent, local)
            # Frobenius norm bounds amplification under nonuniform transforms.
            amplification = max(1, math.sqrt(sum(v*v for v in total[:4])))
            tolerance = .01 / MM / amplification
            clipping = inherited
            clip = api.FPDFPageObj_GetClipPath(obj)
            if clip:
                # Illustrator often attaches the same curved clipping boundary
                # to every tiny fill. PDFium gives each object a different handle,
                # so key by complete segment data, not a pointer or bounding box.
                clip_key = []
                for index in range(max(0, api.FPDFClipPath_CountPaths(clip))):
                    count = api.FPDFClipPath_CountPathSegments(clip,index)
                    if not 0 <= count <= 100000:
                        raise ValueError('Artwork path is too complex to separate safely.')
                    segments=[]
                    for k in range(count):
                        segment=api.FPDFClipPath_GetPathSegment(clip,index,k)
                        x,y=ctypes.c_float(),ctypes.c_float()
                        if not segment or not api.FPDFPathSegment_GetPoint(segment,x,y):
                            raise ValueError('An artwork path could not be read.')
                        segments.append((api.FPDFPathSegment_GetType(segment),bool(api.FPDFPathSegment_GetClose(segment)),x.value,y.value))
                    clip_key.append(tuple(segments))
                key=(tuple(clip_key),tuple(parent),tolerance,inherited.wkb)
                if key in clip_cache:
                    clipping=clip_cache[key];clip_cache.move_to_end(key)
                else:
                    for index in range(len(clip_key)):
                        paths = path_parts(len(clip_key[index]),
                                           lambda k: api.FPDFClipPath_GetPathSegment(clip, index, k), tolerance)
                        polygons = [enclosing_polygon(p) for p in paths if len(p) >= 3]
                        clipping = clipping.intersection(transformed(unary_union(polygons), parent).buffer(PAD))
                    clip_cache[key]=clipping
                    if len(clip_cache)>256:clip_cache.popitem(last=False)
            # Prove that a fill is fully clipped away or lies inside an existing
            # cut before flattening its curves. Illustrator patterns often retain
            # thousands of invisible shapes outside each piece's clipping mask.
            if obj.type == api.FPDF_PAGEOBJ_PATH:
                fill, stroke = ctypes.c_int(), ctypes.c_int()
                if not api.FPDFPath_GetDrawMode(obj, fill, stroke):
                    raise ValueError('Artwork paint style could not be read.')
                if fill.value and not stroke.value:
                    count = api.FPDFPath_CountSegments(obj)
                    if not 0 <= count <= 100000:
                        raise ValueError('Artwork path is too complex to separate safely.')
                    xs, ys = [], []
                    for index in range(count):
                        segment = api.FPDFPath_GetPathSegment(obj, index)
                        x, y = ctypes.c_float(), ctypes.c_float()
                        if not segment or not api.FPDFPathSegment_GetPoint(segment, x, y):
                            raise ValueError('An artwork path could not be read.')
                        xs.append(x.value); ys.append(y.value)
                    if xs:
                        # Beziers lie within the convex hull of all control points.
                        enclosure = transformed(box(min(xs),min(ys),max(xs),max(ys)), total).buffer(PAD).intersection(clipping)
                        if enclosure.is_empty or any(cuts[i].covers(enclosure) for i in cut_tree.query(enclosure)):
                            continue
            budget[1] += 1
            if budget[1] > 100000:
                raise ValueError('Too many artwork outlines outside cuts to separate safely.')
            if obj.type == api.FPDF_PAGEOBJ_FORM:
                yield from visit(page.get_objects(form=obj, max_depth=1), total, clipping, depth+1, label)
                continue
            bounds = transformed(box(*obj.get_bounds()), parent)
            shape = bounds
            if obj.type == api.FPDF_PAGEOBJ_IMAGE and image_bounds:
                # Match all source image instances at this position. An opaque
                # image at the same bounds must still reserve its full canvas.
                matches = [image_bounds[i] for i in image_tree.query(bounds)
                           if all(abs(a-b)<.01 for a,b in zip(bounds.bounds,image_bounds[i]['box']))]
                if matches:
                    shape = unary_union([box(*item['paint']) for item in matches]).buffer(.02)
            if obj.type == api.FPDF_PAGEOBJ_PATH:
                fill, stroke = ctypes.c_int(), ctypes.c_int()
                if not api.FPDFPath_GetDrawMode(obj, fill, stroke):
                    raise ValueError('Artwork paint style could not be read.')
                paths = path_parts(api.FPDFPath_CountSegments(obj), lambda k: api.FPDFPath_GetPathSegment(obj, k), tolerance)
                parts = [enclosing_polygon(p) for p in paths if fill.value and len(p) >= 3]
                if stroke.value:
                    width = ctypes.c_float()
                    if not api.FPDFPageObj_GetStrokeWidth(obj, width):
                        raise ValueError('Artwork stroke width could not be read.')
                    # Continuous square-cap/miter envelopes cover dashed, bevel
                    # and round strokes too. PDFium object bounds can omit curved
                    # stroke extrema, so they must not truncate this envelope.
                    parts += [LineString(p).buffer(max(width.value/2, .05/MM), cap_style=3,
                              join_style=2, mitre_limit=1000000) for p in paths if len(p) >= 2]
                shape = transformed(unary_union(parts), total).buffer(PAD)
            else:
                # Bounds-based paint needs the same enclosure guard as paths.
                shape = shape.buffer(PAD)
            if not shape.is_empty:
                envelope = shape.intersection(clipping)
                yield (label, envelope) if label_for is not None else envelope

    return list(visit(page.get_objects(max_depth=1)))


def preserve_artwork(clean, meta):
    import pypdfium2 as pdfium
    from cut_mapping import counts
    pieces = []
    original_count = len(meta['pieces'])
    with pdfium.PdfDocument(clean) as document:
        for page_index in range(len(document)):
            page = document[page_index]
            try:
                source = [p for p in meta['pieces'] if p['page'] == page_index]
                if source and all('sourceObjectIds' in p or p.get('preservedPageGroup') for p in source):
                    pieces.extend(source)
                    continue
                cuts = [Polygon(p['pdfPoints']) for p in source]
                paint = paint_envelopes(page, [item for item in meta.get('imagePaintBounds',[]) if item['page']==page_index], cuts)
                # Paint already includes its first enclosure guard. Preserve the
                # extra export guard too: PDF edge antialiasing can reach beyond
                # a flattened paint boundary. Only blank guard overlap may split.
                combined = unary_union([p.buffer(PAD) for p in cuts] + [p for p in paint if not p.is_empty])
                if combined.is_empty:
                    continue
                cores = list(combined.geoms) if combined.geom_type == 'MultiPolygon' else [combined]
                cores = [g for g in cores if g.geom_type == 'Polygon']
                guarded = [Polygon(g.exterior).buffer(PAD) for g in cores]
                # Filled templates can have less empty space between stickers
                # than two extra antialias guards. Keep the complete protected
                # paint core (including its first PAD) and only spend empty
                # space on the second guard. Connected paint remains grouped.
                if source and all(p.get('filledOutline') for p in source):
                    surfaces = [Polygon(g.exterior) for g in cores]
                    neighbors = STRtree(surfaces)
                    for i, surface in enumerate(surfaces):
                        clearance = min((surface.distance(surfaces[j]) for j in neighbors.query(guarded[i])
                                         if j != i), default=math.inf)
                        if .1 < clearance <= PAD:
                            guarded[i] = surface.buffer(clearance * .45)
                combined = unary_union(guarded)
                groups = list(combined.geoms) if combined.geom_type == 'MultiPolygon' else [combined]
                envelopes = [Polygon(g.exterior) for g in groups if g.geom_type == 'Polygon']
                combined = unary_union([g.convex_hull if len(g.exterior.coords) > 5000 else g for g in envelopes])
                groups = list(combined.geoms) if combined.geom_type == 'MultiPolygon' else [combined]
                # A union can create a new enclosed void. Include anything in
                # that void before using exterior-only clips and envelopes.
                while True:
                    combined = unary_union([Polygon(g.exterior) for g in groups])
                    filled = list(combined.geoms) if combined.geom_type == 'MultiPolygon' else [combined]
                    stable = len(filled) == len(groups)
                    groups = filled
                    if stable:
                        break
                separated = []
                core_tree = STRtree(cores)
                cut_tree = STRtree(cuts)
                for group in groups:
                    members = sorted(core_tree.query(group, predicate='intersects'))
                    # Each candidate retains both guards and must exclude every
                    # other protected paint core, including cores outside this
                    # component. Otherwise retain the conservative whole group.
                    safe = members and all(
                        len(cut_tree.query(cores[i], predicate='intersects')) > 0 and
                        all(i == j for j in core_tree.query(guarded[i], predicate='intersects'))
                        for i in members)
                    if safe:
                        separated.extend(guarded[i] for i in members)
                    else:
                        separated.append(group)
                groups = separated
                owned = []
                missing = 0
                for group in groups:
                    owners = sorted(int(i) for i in cut_tree.query(group, predicate='intersects'))
                    if not owners:
                        missing += 1
                        continue
                    if group.geom_type != 'Polygon':
                        raise ValueError('An artwork outline could not be read safely. Check its shape in Illustrator; nothing was removed.')
                    owned.append((min(owners), group, owners))
                if missing:
                    label = 'artwork group has' if missing == 1 else 'artwork groups have'
                    raise ValueError(f'Page {page_index+1}: {missing} separate {label} no cut boundary. '
                                     'Add closed cut lines for separate stickers, or place decoration with its intended piece in Illustrator. '
                                     'Nothing was removed.')
                if sorted(i for _, _, owners in owned for i in owners) != list(range(len(cuts))):
                    raise ValueError('Artwork ownership is ambiguous. Keep connected pieces together in Illustrator.')
                for _, group, owners in sorted(owned, key=lambda item: item[0]):
                    # Search simplification may grow an outline. Keep that
                    # growth out of the export clip so it cannot copy nearby ink.
                    clip = Polygon(group.exterior)
                    envelope = compact_enclosure(clip)
                    x0, y0, x1, y1 = envelope.bounds
                    piece = dict(source[owners[0]])
                    piece.update(id='pdf-'+str(len(pieces)+1), sourcePieceCount=len(owners),
                                 name=source[owners[0]]['name'] if len(owners)==1 else f'Page {page_index+1} · group {len(pieces)+1} ({len(owners)} pieces)',
                                 anchor=[x0,y1], bounds=[x0,y0,x1,y1],
                                 points=[[(x-x0)*MM,(y1-y)*MM] for x,y in envelope.exterior.coords[:-1]],
                                 clipCommands=[('m',list(clip.exterior.coords[0]))]+[('l',list(p)) for p in clip.exterior.coords[1:]]+[('h',[])],
                                 cutPaths=[cut for i in owners for cut in source[i]['cutPaths']])
                    piece['cutCounts'] = counts(piece)
                    pieces.append(piece)
            finally:
                page.close()
    warnings = [w for w in meta.get('warnings',[]) if 'duplicate cut' in w or 'guide line' in w or 'cut-like spot names' in w]
    prepared = [p for p in pieces if 'sourceObjectIds' in p]
    if prepared:
        warnings.append(f'{len(prepared)} pieces prepared from original artwork groups. All artwork, bleed and retained cut paths are unchanged.')
        matched = sum(p.get('automaticArtworkMatches',0) for p in prepared)
        if matched:
            warnings.append(f'{matched} loose artwork objects were matched automatically to their graphics. Check the piece previews before printing.')
        print_only = sum(bool(p.get('printOnly')) for p in prepared)
        if print_only:
            warnings.append(f'{print_only} separate print-only artwork item(s) have no cuts. They are kept in the layout; no cut lines were invented. Review before printing.')
        crossing = sum(p.get('retainedCrossingCuts',0) for p in prepared)
        if crossing:
            warnings.append(f'{crossing} crossing cut pair(s) belong to the same source graphic. Both original outlines are retained. Check these cuts before production.')
    warnings.append('Original artwork and existing bleed retained without resizing. Connected artwork stays together. Review artwork, scale and cuts before printing.')
    irregular = sum(bool(c.get('irregularCut')) for p in pieces for c in p['cutPaths'])
    if irregular:
        warnings.append(f'{irregular} small or self-crossing cut path(s) retained unchanged. Placement uses protective outlines; check the original cuts before cutting.')
    if any(p.get('preservedPageGroup') for p in pieces):
        warnings.append('Uncertain pieces were kept together with their full page artwork and bleed. This can use more material.')
    meta.update(pieces=pieces, artworkPreserved=True, sourcePieceCount=original_count, warnings=warnings)
    return meta
