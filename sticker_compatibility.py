"""Keep incompatible optional PDF stickers out without changing source colors."""
import hashlib
import io

from pypdf import PdfReader
from cut_mapping import output_mapping
from pdf_cut_colors import CutColors


def prepare(job, documents):
    if not job.get('fillJobs') or not documents:
        return
    readers = {key: PdfReader(io.BytesIO(raw)) for key, (raw, _) in documents.items()}
    mapping = output_mapping(job.get('outputProfile') or {})

    def check(ids):
        subset = {key: documents[key] for key in ids}
        CutColors(subset, readers, mapping)
        profiles = None
        for key in ids:
            intents = readers[key].root_object.get('/OutputIntents')
            if intents is not None:
                hashes = [hashlib.sha256(o.get_object()['/DestOutputProfile'].get_data()).hexdigest()
                          for o in intents.get_object() if '/DestOutputProfile' in o.get_object()]
                if profiles is not None and profiles != hashes:
                    raise ValueError('Different PDF output profiles. Use matching profiles; no colors were changed.')
                profiles = hashes

    sources = job['documentSources']
    accepted = {sources[s['id']]['documentId'] for s in job.get('productionJobs', [])}
    check(accepted)  # Required jobs must never be silently omitted.
    kept, skipped, rejected = [], list(job.get('fillSkipped', [])), {}
    for fill in job['fillJobs']:
        ident = sources[fill['source']['id']]['documentId']
        reason = rejected.get(ident)
        if ident not in accepted and reason is None:
            try:
                check(accepted | {ident})
                accepted.add(ident)
            except ValueError as error:
                reason = rejected[ident] = str(error)
        if reason:
            skipped.append({'id':fill['source']['id'], 'name':fill['source']['name'], 'code':fill['source']['code'],
                            'sets':0, 'maxSets':fill['maxSets'], 'pieces':0, 'reason':reason})
        else:
            kept.append(fill)
    job['fillJobs'] = kept
    job['fillSkipped'] = skipped
