"""Required jobs first, followed by optional complete sticker sets in spare space."""
import copy
import json
import sys
import time
from bisect import bisect_right
from pathlib import Path
import shapely
from shapely.affinity import rotate, translate
from engine import (
    part_polygon, PIECE_CAP, ORDER_PIECE_CAP, solve, validate_job, validate_result, number,
    _inscribed_boxes, _merge_intervals,
)
from production import validate_identity


def validate_fill_jobs_shape(fills):
    """Reject malformed sticker-fill payloads before callers index fill parts."""
    if not isinstance(fills, list) or len(fills) > PIECE_CAP:
        raise ValueError(f'Choose up to {PIECE_CAP} sticker designs.')
    for fill in fills:
        if (not isinstance(fill, dict) or not isinstance(fill.get('source'), dict)
                or not isinstance(fill.get('parts'), list)
                or any(not isinstance(p, dict) or 'perSet' not in p for p in fill['parts'])):
            raise ValueError('Invalid sticker fill identity.')
        source = fill['source']
        ident, code = source.get('id'), source.get('code')
        if not isinstance(ident, str) or not ident or not isinstance(code, str) or not code:
            raise ValueError('Invalid sticker fill identity.')


def validate_request(job):
    if job['settings'].get('sheetLength') is not None:
        number(job['settings']['sheetLength'],'Maximum sheet length',10,5000)
        if job.get('fillJobs') and job.get('fillArea')=='length':
            raise ValueError('For automatic sheets, fill only leftover space. Use a single length for fixed-area sticker fill.')
    fills = job.get('fillJobs', [])
    if 'fillMaxPieces' in job and (type(job['fillMaxPieces']) is not int or not 1 <= job['fillMaxPieces'] <= ORDER_PIECE_CAP):
        raise ValueError('Enter a whole sticker mix maximum from 1 to 5000.')
    cap = ORDER_PIECE_CAP if job['settings'].get('sheetLength') is not None or job['settings'].get('continuous') else PIECE_CAP
    validate_fill_jobs_shape(fills)
    if job.get('fillArea', 'gaps') not in ('gaps', 'length'):
        raise ValueError('Choose a supported sticker fill area.')
    if not job.get('parts') and not fills:
        raise ValueError('Select a job or sticker fill design.')
    if fills and (not job.get('parts') or job.get('fillArea') == 'length') and job['settings'].get('maxLength') is None:
        raise ValueError('Enter a roll length to fill with stickers, or add required jobs and fill only their leftover space.')
    identities, codes, part_ids = set(), set(), set()
    if fills and not isinstance(job.get('parts'), list):
        raise ValueError('Add a job or use an empty parts list for sticker-only fill.')
    groups = job.get('productionJobs', [])
    if not isinstance(groups, list):
        raise ValueError('Invalid production job list. Reload the job and try again.')
    groups = groups.copy()
    if job.get('parts'):
        validate_job(job)
        if groups or fills:
            validate_identity(job)
    elif groups:
        raise ValueError('Invalid production job list. Reload the job and try again.')
    for fill in fills:
        limit = fill.get('maxSets')
        if type(limit) is not int or not 1 <= limit <= cap:
            raise ValueError(f'Sticker fill limit must be 1–{cap} complete sets.')
        source = fill['source']
        if source.get('role') != 'fill' or source.get('sets') != limit:
            raise ValueError('Invalid sticker fill identity.')
        sample = {**job, 'parts': [{**p, 'quantity': p['perSet']} for p in fill['parts']],
                  'productionJobs': [{**source, 'sets': 1}]}
        # Optional artwork that is too large simply remains unfilled. Still
        # validate its coordinates, quantities and polygon before searching.
        validate_job(sample, allow_oversize=True)
        validate_identity(sample)
        groups.append(source)
    for group in groups:
        if group['id'] in identities or group['code'] in codes or part_ids.intersection(group['partIds']):
            raise ValueError('Repeated job or piece identity in the queue.')
        identities.add(group['id']); codes.add(group['code']); part_ids.update(group['partIds'])
    cap = ORDER_PIECE_CAP if job['settings'].get('sheetLength') is not None or job['settings'].get('continuous') else PIECE_CAP
    if len(part_ids) > cap:
        raise ValueError(f'This build supports {cap} different piece designs.')


def sticker_count(fill):
    return sum(p['perSet'] * p.get('sourcePieceCount', 1) for p in fill['parts'])


def fill_stickers(job, result, budget=None, copy_limit=PIECE_CAP):
    """Greedy contact/grid search; preserve all required placements and quantities.

    Attempts complete sets in queue order, one per job per round. The finite
    grid/time/copy limits mean the result is a best-found fill, not an optimum.
    """
    started = time.monotonic()
    fills = job.get('fillJobs', [])
    resolved = copy.deepcopy(job)
    # A sticker-only request may have no production list until its first set fits.
    resolved.setdefault('productionJobs', [])
    resolved.pop('fillJobs', None)
    shapes = validate_result(job, result) if job.get('parts') else []
    settings = job['settings']
    width, margin, gap = settings['width'], settings['margin'], settings['gap']
    length = settings['maxLength'] if job.get('fillArea') == 'length' or not shapes else result['usedLength']
    guard = 0.10
    # Required layouts can touch the exact operator margin after compaction.
    # An extra edge inset would reject equal-height stickers in genuine gaps.
    left, top, right, bottom = margin, margin, width - margin, length - margin
    deadline = started + (budget if budget is not None else min(15, max(3, settings['seconds'])))
    angles = settings['rotations'] if settings['rotations'] is not None else list(range(0, 360, 15))
    placed = list(result.get('placements', []))
    extras = 0
    extra_limit = job.get('fillMaxPieces', ORDER_PIECE_CAP)
    counts = [0] * len(fills)
    failed = set()
    pad = gap + guard * 2
    _lib_intersects = shapely.lib.intersects

    def _rel_inscribed(poly, x0, y0):
        boxes = _inscribed_boxes(poly)
        if boxes:
            return tuple((ix0 - x0, iy0 - y0, ix1 - x0, iy1 - y0) for ix0, iy0, ix1, iy1 in boxes)
        rp = poly.representative_point()
        return ((rp.x - x0, rp.y - y0, rp.x - x0, rp.y - y0),)

    def _make_buf(poly):
        buf = poly.buffer(pad, join_style=2)
        shapely.prepare(buf)
        bx0, by0, bx1, by1 = buf.bounds
        inner = _inscribed_boxes(buf)
        return (buf, bx0, by0, bx1, by1, poly.bounds, inner)

    orientations = {}
    ordered_parts = []
    for fill in fills:
        for part in fill['parts']:
            base_poly = part_polygon(part)
            entries = []
            for angle in angles:
                poly = rotate(base_poly, angle, origin=(0, 0))
                x0, y0, x1, y1 = poly.bounds
                p_in = _rel_inscribed(poly, x0, y0)
                coords = shapely.get_coordinates(poly)
                simple = len(poly.interiors) == 0
                entries.append((angle, poly, coords, simple, x0, y0, x1 - x0, y1 - y0, p_in))
            orientations[part['id']] = entries
        ordered_parts.append(sorted(fill['parts'], key=lambda p: part_polygon(p).area, reverse=True))

    shape_bufs = [_make_buf(p) for p in shapes]

    def find(part, occupied_bufs):
        sorted_bufs = sorted(occupied_bufs, key=lambda ob: ob[1]) if occupied_bufs else ()
        for angle, polygon, coords, simple, x0, y0, w, h, p_boxes in orientations[part['id']]:
            if w > right - left + 1e-7 or h > bottom - top + 1e-7:
                continue
            # Contacts recover close fits; a bounded grid also enters concavities.
            step = max(0.5, min(w, h) / 4, max(right-left, bottom-top) / 120)
            xs = {left, right-w}; ys = {top, bottom-h}
            xs.update(left+i*step for i in range(int((right-left-w)/step)+1))
            ys.update(top+i*step for i in range(int((bottom-top-h)/step)+1))
            for ob in sorted_bufs:
                a, b, c, d = ob[5]
                xs.update((c+gap+0.201, a-gap-w-0.201))
                ys.update((d+gap+0.201, b-gap-h-0.201))
            xs = sorted(x for x in xs if left-1e-8 <= x <= right-w+1e-8)
            ys = sorted(y for y in ys if top-1e-8 <= y <= bottom-h+1e-8)
            if not xs or not ys:
                continue
            if not sorted_bufs:
                if time.monotonic() >= deadline:
                    return None
                x, y = xs[0], ys[0]
                dx, dy = x - x0, y - y0
                cand = shapely.polygons(coords + (dx, dy)) if simple else translate(polygon, dx, dy)
                return cand, {'id':part['id'], 'x':dx, 'y':dy, 'rotation':angle}
            n_xs = len(xs)
            for y in ys:
                if time.monotonic() >= deadline:
                    return None
                yh = y + h
                # sorted_bufs is already sorted by bx0, so row_bufs preserves bx0 order!
                row_bufs = [ob for ob in sorted_bufs if ob[2] <= yh and ob[4] >= y]
                if not row_bufs:
                    x = xs[0]
                    dx, dy = x - x0, y - y0
                    cand = shapely.polygons(coords + (dx, dy)) if simple else translate(polygon, dx, dy)
                    return cand, {'id':part['id'], 'x':dx, 'y':dy, 'rotation':angle}
                blocked = []
                for ob in row_bufs:
                    b_boxes = ob[6]
                    if not b_boxes:
                        continue
                    for ibx0, iby0, ibx1, iby1 in b_boxes:
                        for px0, py0, px1, py1 in p_boxes:
                            if iby0 <= y + py1 and y + py0 <= iby1:
                                blocked.append((ibx0 - px1, ibx1 - px0))
                b_starts, b_ends = _merge_intervals(blocked)
                n_blk = len(b_starts)
                bi = 0
                xi = 0
                while xi < n_xs:
                    x = xs[xi]
                    while bi < n_blk and b_ends[bi] < x:
                        bi += 1
                    if bi < n_blk and b_starts[bi] <= x:
                        xi = bisect_right(xs, b_ends[bi], xi + 1)
                        continue
                    xw = x + w
                    overlapping = None
                    for ob in row_bufs:
                        if ob[1] > xw:
                            break
                        if ob[3] >= x:
                            if overlapping is None:
                                overlapping = [ob[0]]
                            else:
                                overlapping.append(ob[0])
                    if overlapping is None:
                        dx, dy = x - x0, y - y0
                        cand = shapely.polygons(coords + (dx, dy)) if simple else translate(polygon, dx, dy)
                        return cand, {'id':part['id'], 'x':dx, 'y':dy, 'rotation':angle}
                    if time.monotonic() >= deadline:
                        return None
                    dx, dy = x - x0, y - y0
                    candidate = shapely.polygons(coords + (dx, dy)) if simple else translate(polygon, dx, dy)
                    hit = False
                    for b in overlapping:
                        if _lib_intersects(b, candidate):
                            hit = True
                            break
                    if not hit:
                        return candidate, {'id':part['id'], 'x':dx, 'y':dy, 'rotation':angle}
                    xi += 1
        return None

    while len(placed) < copy_limit and time.monotonic() < deadline:
        progress = False
        for index, fill in enumerate(fills):
            per_set = sum(p['perSet'] for p in fill['parts'])
            if extras + sticker_count(fill) > extra_limit:
                continue
            if index in failed or counts[index] >= fill['maxSets'] or len(placed)+per_set > copy_limit:
                continue
            trial_shapes, trial_bufs, trial_placements = [], [], []
            # Place the most restrictive pieces first, retaining whole-set rollback.
            complete = True
            for part in ordered_parts[index]:
                for _ in range(part['perSet']):
                    found = find(part, shape_bufs + trial_bufs)
                    if found is None:
                        complete = False
                        break
                    shape, placement = found
                    trial_shapes.append(shape); trial_bufs.append(_make_buf(shape)); trial_placements.append(placement)
                if not complete:
                    break
            if len(trial_placements) != per_set:
                failed.add(index)
                continue
            shapes.extend(trial_shapes); shape_bufs.extend(trial_bufs); placed.extend(trial_placements)
            counts[index] += 1; progress = True
            extras += sticker_count(fill)
        if not progress:
            break
    summaries = []
    for index, fill in enumerate(fills):
        count = counts[index]
        summaries.append({'id':fill['source']['id'], 'name':fill['source']['name'], 'code':fill['source']['code'],
                          'sets':count, 'maxSets':fill['maxSets'], 'pieces':count*sticker_count(fill)})
        if count:
            resolved['productionJobs'].append({**fill['source'], 'sets':count, 'maxSets':fill['maxSets']})
            resolved['parts'].extend({**p, 'quantity':p['perSet']*count} for p in fill['parts'])
    if not placed:
        raise ValueError('No complete sticker set fitted in this area. Increase the length or check the preset.')
    used = length if job.get('fillArea') == 'length' or not job.get('parts') else result['usedLength']
    area = sum(p.area for p in shapes)
    final = {**result, 'placements':placed, 'width':width, 'usedLength':used, 'area':area,
             'utilization':area/(width*used), 'validated':True, 'fillSummary':summaries,
             'fillBaseLength': result['usedLength'],
             'fillLimited': len(placed) >= copy_limit or time.monotonic() >= deadline,
             'fillElapsed':time.monotonic()-started}
    if settings.get('continuous'):
        final['placements'] = [{**p, 'sheet':0} for p in placed]
        final['sheets'] = [{'index':0, 'offset':0, 'usedLength':used, 'pieces':len(placed), 'area':area}]
    validate_result(resolved, final)
    validate_identity(resolved)
    return resolved, final


def refine_fill(job, resolved, result, budget):
    """Repack required pieces plus complete filler sets within the existing length.

    A failed trial never replaces the validated incumbent. No extra material,
    relaxed gaps, new angles, or partial sets are accepted to improve coverage.
    """
    limit = result['usedLength']
    counts = {s['id']: s['sets'] for s in result['fillSummary']}
    fills = sorted(job['fillJobs'], key=lambda f: sum(part_polygon(p).area*p['perSet'] for p in f['parts']), reverse=True)
    deadline = time.monotonic() + budget
    remaining = float(budget)
    attempts = 0
    failed = set()
    while remaining > 0 and attempts < 3 and time.monotonic() < deadline:
        if sum(s['pieces'] for s in result['fillSummary']) >= job.get('fillMaxPieces', ORDER_PIECE_CAP):
            break
        eligible = [f for f in fills if f['source']['id'] not in failed
                    and counts[f['source']['id']] < f['maxSets']
                    and sum(s['pieces'] for s in result['fillSummary']) + sticker_count(f) <= job.get('fillMaxPieces', ORDER_PIECE_CAP)
                    and len(result['placements']) + sum(p['perSet'] for p in f['parts']) <= PIECE_CAP]
        if not eligible:
            break
        fill = eligible[0]
        trial_counts = {**counts, fill['source']['id']: counts[fill['source']['id']] + 1}
        trial = copy.deepcopy(job)
        trial.setdefault('productionJobs', [])
        trial.pop('fillJobs', None)
        for f in job['fillJobs']:
            count = trial_counts[f['source']['id']]
            if count:
                trial['productionJobs'].append({**f['source'], 'sets':count, 'maxSets':f['maxSets']})
                trial['parts'].extend({**p, 'quantity':p['perSet']*count} for p in f['parts'])
        trial['settings'].update(maxLength=limit,
                                 seed=(int(job['settings'].get('seed',42)) + attempts + 1) % 2147483648)
        attempts += 1
        from local_search import repack
        local_budget = min(1, remaining*.3, max(0,deadline-time.monotonic()))
        remaining -= local_budget
        additions = [p['id'] for p in fill['parts'] for _ in range(p['perSet'])]
        try:
            validate_identity(trial)
            # First freeze most of the incumbent and reinsert a small local
            # neighborhood plus the complete new set. Restart globally only
            # when local repair fails and the remaining budget can support it.
            candidate = repack(trial,result,local_budget,additions)
            if candidate is result:
                seconds = min(int(remaining), int(max(0,deadline-time.monotonic())))
                if seconds < 1:
                    failed.add(fill['source']['id'])
                    continue
                seconds = max(1, seconds // max(1, 3-attempts))
                remaining -= seconds
                trial['settings']['seconds'] = seconds
                candidate = solve(trial)
            validate_result(trial, candidate)
        except ValueError:
            failed.add(fill['source']['id'])
            continue
        candidate['usedLength'] = limit
        candidate['utilization'] = candidate['area'] / (candidate['width'] * limit)
        candidate['fillSummary'] = [s if s.get('reason') else {**s, 'sets':trial_counts[s['id']],
                                    'pieces':trial_counts[s['id']] * sticker_count(next(f for f in job['fillJobs'] if f['source']['id']==s['id']))}
                                   for s in result['fillSummary']]
        candidate['fillLimited'] = True  # Bounded search, not a proof of maximal fill.
        # Restore the operator's settings; the temporary length cap was a trial constraint.
        trial['settings'] = copy.deepcopy(job['settings'])
        validate_result(trial, candidate)
        validate_identity(trial)
        resolved, result, counts = trial, candidate, trial_counts
    result['fillRepackAttempts'] = attempts
    return resolved, result

def _run(job):
    progress = job.pop('_progress', None)
    validate_request(job)
    if job['settings'].get('continuous'):
        from sheets import continuous_nest
        required = {k:v for k,v in job.items() if k != 'fillJobs'}
        result = continuous_nest(required, progress)
        if job.get('fillJobs'):
            resolved, result = fill_stickers(job, result, copy_limit=ORDER_PIECE_CAP)
            return {'ok':True, 'job':resolved, 'result':result, 'requestJob':job}
        return {'ok': True, 'result': result}
    if job['settings'].get('sheetLength') is not None:
        from sheets import split_nest, subset
        if not job.get('parts'):
            raise ValueError('For sticker-only fill, use a roll length and leave automatic sheets off.')
        result = split_nest(job, progress if not job.get('fillJobs') else None)
        if job.get('fillJobs'):
            # Fill each sheet without extending it; carry remaining whole-set limits.
            merged=copy.deepcopy(job); merged.pop('fillJobs',None)
            summaries={f['source']['id']:{'id':f['source']['id'],'name':f['source']['name'],'code':f['source']['code'],'sets':0,'maxSets':f['maxSets'],'pieces':0} for f in job['fillJobs']}
            placements=[]; remaining=min(ORDER_PIECE_CAP-len(result['placements']), job.get('fillMaxPieces', ORDER_PIECE_CAP)); limited=False
            for sheet in result['sheets']:
                local=[{**p,'y':p['y']-sheet['offset']} for p in result['placements'] if p['sheet']==sheet['index']]
                local_job=subset(job,local); local_job['settings']={**job['settings'],'maxLength':sheet['usedLength']}; local_job['fillArea']='gaps'
                local_job['productionJobs']=[]
                local_job['fillJobs']=[]
                for fill in job['fillJobs']:
                    available=min(fill['maxSets']-summaries[fill['source']['id']]['sets'],remaining//sticker_count(fill))
                    if available>0: local_job['fillJobs'].append({**fill,'source':{**fill['source'],'sets':available},'maxSets':available})
                # fill_stickers validates identities; sheet subsets are incomplete
                # sets, so run geometry fill with a per-sheet synthetic identity.
                if local_job['fillJobs']:
                    local_job['productionJobs']=[{**s,'sets':1,'partIds':[p['id'] for p in local_job['parts'] if p['sourceJobId']==s['id']]} for s in job['productionJobs'] if any(p['sourceJobId']==s['id'] for p in local_job['parts'])]
                    local_job['parts']=[{**p,'perSet':p['quantity']} for p in local_job['parts']]
                    resolved,filled=fill_stickers(local_job,{'width':result['width'],'usedLength':sheet['usedLength'],'placements':local},budget=max(1,min(5,job['settings']['seconds']/len(result['sheets']))),copy_limit=min(PIECE_CAP,len(local)+remaining))
                    local=filled['placements']
                    limited=limited or filled['fillLimited']
                    for summary in filled['fillSummary']:
                        target=summaries[summary['id']]; target['sets']+=summary['sets']; target['pieces']+=summary['pieces']; remaining-=summary['pieces']
                placements.extend({**p,'sheet':sheet['index'],'y':p['y']+sheet['offset']} for p in local)
            for fill in job['fillJobs']:
                count=summaries[fill['source']['id']]['sets']
                if count:
                    merged['productionJobs'].append({**fill['source'],'sets':count})
                    merged['parts'].extend({**p,'quantity':p['perSet']*count} for p in fill['parts'])
            result.update(placements=placements,fillSummary=list(summaries.values()),fillLimited=limited or remaining<=0,fillBaseLength=result['usedLength'])
            shapes=validate_result(merged,result); result['area']=sum(s.area for s in shapes); result['utilization']=result['area']/(result['width']*result['usedLength'])
            for sheet in result['sheets']:
                sheet['pieces']=sum(p['sheet']==sheet['index'] for p in result['placements'])
                sheet['area']=sum(shape.area for p,shape in zip(result['placements'],shapes) if p['sheet']==sheet['index'])
            return {'ok':True,'job':merged,'result':result,'requestJob':job}
        return {'ok':True,'result':result}
    # Optional stickers are placed after the required search. They do not take
    # part of the configured search time, and a failed filler trial cannot
    # shorten the time spent on the required pieces.
    result = solve(job, progress) if job.get('parts') else {'placements':[], 'usedLength':job['settings']['maxLength'], 'elapsed':0, 'engine':'eznest sticker fill'}
    if job.get('fillJobs'):
        resolved, result = fill_stickers(job, result)
        return {'ok':True, 'job':resolved, 'result':result, 'requestJob':job}
    return {'ok':True, 'result':result}


def run(job):
    started=time.monotonic()
    payload=_run(job)
    if job.get('fillSkipped'):
        payload['result']['fillSummary'] = payload['result'].get('fillSummary', []) + job['fillSkipped']
        payload['result'].setdefault('fillBaseLength', payload['result']['usedLength'])
    payload['result']['elapsed']=time.monotonic()-started
    return payload


def worker(request, output):
    request, output = Path(request), Path(output)
    try:
        job = json.loads(request.read_text(encoding='utf-8-sig'))
        job['_progress'] = str(output.with_name('progress.json'))
        payload = run(job)
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        payload = {'ok':False, 'error':str(error)}
    temporary = output.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload), encoding='utf-8')
    temporary.replace(output)


if __name__ == '__main__':
    worker(*sys.argv[1:3])
