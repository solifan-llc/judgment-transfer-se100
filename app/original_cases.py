"""Versioned original-document checks alongside an approved workspace."""
from io import BytesIO
import re

from flask import g, jsonify, request, send_file

from adapters.evidence import inspect_file, validate_ref
from adapters.source_locations import SourceLocations
from core.models import JTError, digest
from fresh_check import available, evidence_for, text_field
from history import verify_record
from original_bindings import approved_bindings, approved_result, revision_keys
from review_document_links import compare_originals, comparison_requirements
from review_materials import materials, normal, same_source_snapshot, source_signatures
from review_questions import _OPTIONAL, _SPLIT, _documents_requested
from service import now
from review_grounding import POLICY
from review_validity import valid_snapshot
from storage.repository import read_original


PAGE_SIZE = 25
ORIGINAL_LIMIT = 100 * 1024 * 1024
CASE_ID = re.compile(r'^oc_[a-f0-9]{32}$')


def approval_plan(service, domain, approval, sources):
    """Offer only comparisons explicitly present in the approved, current sources."""
    citations = [ref for rule in domain['rules'] for ref in rule['source_refs']]
    if not citations:
        return None
    resolver = SourceLocations(sources.values(), service.blobs, layout_pdf=True)
    for ref in citations:
        validate_ref(ref, sources[ref['source_id']], service.blobs)
    evidence = [(sentence.strip(), ref, material)
                for material in materials(resolver) for ref in material.passages
                for sentence in _SPLIT.split(normal(ref['quote'])) if sentence.strip()]
    requirements = []
    for requirement in comparison_requirements(evidence, _documents_requested, _OPTIONAL):
        # The comparison clause must appear in an approved rule's own original citation.
        clause = requirement['clause']
        sid = requirement['source_refs'][-1]['source_id']
        if any(ref['source_id'] == sid and clause in normal(ref['quote']) for ref in citations):
            requirements.append(requirement)
    binding = approved_bindings(domain, requirements)
    if not binding:
        return None
    comparison, fields = binding
    return {'evidence_policy': POLICY, 'version': domain['version'], 'record_id': approval['record_id'], 'record_hash': approval['record_hash'],
            'domain_hash': digest(domain), 'source_signatures': source_signatures(sources.values()),
            'titles': comparison['titles'], 'requirements': [comparison], 'bindings': fields,
            'cited_sources': [sources[sid] for sid in sorted(
                {ref['source_id'] for ref in comparison['source_refs']})]}


def case_key(wid, case_id):
    if not CASE_ID.fullmatch(case_id):
        raise JTError('NOT_FOUND', 'Original case not found.', 404)
    return 'original_cases', f'{wid}-{case_id}'


def revision_key(wid, case_id, revision):
    return 'original_case_revisions', f'{wid}-{case_id}-{revision}'


def saved_revision(get, wid, case_id, revision):
    item = get(*revision_key(wid, case_id, revision))
    if not item:
        raise JTError('NOT_FOUND', 'Original case revision not found.', 404)
    if (item.get('workspace_id') != wid or item.get('case_id') != case_id or item.get('revision') != revision
            or item.get('record_hash') != digest({k:v for k,v in item.items() if k != 'record_hash'})):
        raise JTError('RECORD_INTEGRITY', 'The original case record could not be verified.', 409)
    return item


def prior_keys(get, older):
    """A .50 amendment with unreadable IDs must not hide a key from a prior revision."""
    if not older or 'case_keys' in older or older['revision'] == 1:
        return older
    revisions = []
    node = older
    while 'case_keys' not in node and node['revision'] > 1:
        revisions.append(node['checks'])
        parent = saved_revision(get,node['workspace_id'],node['case_id'],node['revision'] - 1)
        if parent['record_hash'] != node['previous_record_hash']:
            raise JTError('RECORD_INTEGRITY', 'The case revision chain could not be verified.', 409)
        node = parent
    for checks in reversed(revisions):
        node = {'case_keys':revision_keys(node,checks)}
    return node


def caption(item):
    return {k:item[k] for k in ('case_id', 'title', 'revision', 'status', 'recorded_at', 'approval_version', 'plan_hash', 'validity_day')}


def public(item):
    def metadata(source):
        return {k:v for k,v in source.items() if k != 'blob_id'} if source else None
    return {**item, 'originals':[metadata(src) for src in item['originals']],
            'policy_sources':[metadata(src) for src in item['policy_sources']]}


def listing(service, wid, ctx, cursor):
    with service.repo.read_snapshot():
        ws = service.workspace(wid, ctx)
        plan = None
        if ws['version'] >= 0 and ws['status'] == 'READY' and not (ws.get('frozen') or ws.get('recovery_study')):
            try:
                domain = service.domain(ws)
                plan = approval_plan(service,domain,*evidence_for(service,ws,domain))
            except JTError as exc:
                if exc.code not in ('HANDOVER_UNAVAILABLE','STALE','APPROVAL_REQUIRED'):
                    raise
        index = service.repo.get('original_case_indexes', wid) or {'case_ids': []}
        reverse_order = list(reversed(index['case_ids']))
        page = reverse_order[cursor:cursor + PAGE_SIZE]
        summaries = [service.repo.get(*case_key(wid, cid)) for cid in page]
        if any(not summary for summary in summaries):
            raise JTError('RECORD_INTEGRITY', 'A registered original case is missing from the ledger.', 409)
    return {'plan': {'id':digest(plan), 'version':plan['version'], 'titles':plan['titles'],
                     'fields':list(dict.fromkeys(f for r in plan['requirements'] for f in r['fields'])),
                     'source_refs': list({(r['source_id'],r['locator']):r for requirement in plan['requirements']
                                          for r in requirement['source_refs']}.values())} if plan else None,
            'cases': summaries, 'next_offset': cursor + len(page) if cursor + len(page) < len(reverse_order) else None}


def revision_number(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,10}', value):
        raise JTError('INVALID_INPUT', 'Enter the current case revision.')
    return int(value)


def uploaded_original(file, wid, cid, slot):
    if file is None or not file.filename:
        return None, None
    if not file.filename.lower().endswith(('.txt', '.pdf')):
        raise JTError('INVALID_INPUT', 'Choose UTF-8 text or a PDF with selectable text.')
    data = file.read()
    metadata, _ = inspect_file(file.filename, data, file.mimetype, pdf_pages=20)
    sid = 'case_original_' + digest([wid,cid,slot,metadata])[:40]
    return {**metadata,'workspace_id':wid,'case_id':cid,'source_id':sid,'human':False,
            'blob_id':digest([wid,sid,metadata['version_hash']])}, data


def save(service, wid, form, files, ctx):
    with service.repo.read_snapshot():
        ws = service.workspace(wid, ctx)
        title = text_field(form, 'title', 160)
        person = ctx.get('display') or text_field(form, 'reviewer_name', 120)
        parent = revision_number(form.get('revision'))
        if (set(form) - {'case_id','revision','plan_id','title','reviewer_name'}
                or any(len(form.getlist(field)) > 1 for field in form)
                or set(files) - {'left','right'} or any(len(files.getlist(slot)) > 1 for slot in ('left','right'))):
            raise JTError('INVALID_INPUT', 'Supply one original per indicated document role.')
        case_id = form.get('case_id') or 'oc_' + digest([wid,ctx['owner'],ctx['operation']])[:32]
        ck = case_key(wid, case_id)
        receipt_key = 'original_case_requests', digest([wid,ctx['owner'],ctx['operation']])
        uploads = [uploaded_original(files.get(side),wid,case_id,slot) for slot,side in enumerate(('left','right'))]
        metadata = [item for item,_ in uploads]
        fingerprint = digest([case_id,parent,title,person,form.get('plan_id'),metadata])
        prior = service.repo.get(*receipt_key)
        if prior:
            if prior['digest'] != fingerprint:
                raise JTError('IDEMPOTENCY_CONFLICT', 'The request already records different original materials.', 409)
            return public(saved_revision(service.repo.get,wid,case_id,prior['revision']))
        current = service.repo.get(*ck)
        if (current and current['revision'] != parent) or (current is None and parent != 0):
            raise JTError('VERSION_CONFLICT', 'Reopen the case before replacing its originals.', 409)
        available(ws,ws['version'])
        domain = service.domain(ws)
        approval, sources = evidence_for(service,ws,domain)
        plan = approval_plan(service,domain,approval,sources)
        if not plan or digest(plan) != form.get('plan_id'):
            raise JTError('STALE', 'Reload the approved original checks before submitting.', 409)
        older = saved_revision(service.repo.get,wid,case_id,parent) if current else None
        previous = older['originals'] if older else [None,None]
        originals = [new or old for new,old in zip(metadata,previous,strict=True)]
        if originals == previous and (not older or (older['plan_hash'] == digest(plan) and valid_snapshot(older))):
            raise JTError('INVALID_INPUT', 'Choose at least one new or corrected original.')
        # Parse the exact uploaded bytes. Existing slots are read and verified from storage.
        raw_by_id = {source['blob_id']: (data if data is not None else read_original(service.blobs,source))
                     for source,(_,data) in zip(originals,uploads,strict=True) if source}
        declared = [source for source in originals if source]
        documents = {item.source['source_id']: item for item in materials(SourceLocations(declared,raw_by_id,layout_pdf=True))}
        groups = [[documents[source['source_id']]] if source else [] for source in originals]
        checks = []
        for requirement in plan['requirements']:
            candidates = compare_originals(requirement, groups)
            for check in candidates:
                for record, group, correct_title in zip(check['records'],groups,plan['titles'],strict=True):
                    if group and group[0].readable and not group[0].headed((correct_title,)):
                        record.pop('identified_key',None)
                        record.update(document_status='unexpected_document', value_status='value_unconfirmed',
                                      value=None, source_refs=[])
                        check['status']='unverified_key'
                checks.append(check)
        keys_for_case = revision_keys(prior_keys(service.repo.get,older),checks)
        decision = approved_result(domain,approval,sources,title,plan['bindings'],checks)
        matched = (decision and decision['outcome'] == 'PROPOSE' and
                   all(check['status']=='matched' for check in checks))

    days = {r['validity_day'] for check in checks for r in check['records'] if r.get('validity_day')}
    if len(days) > 1:
        raise JTError('STALE','The date changed. Check the originals again. / 日付が変わりました。再照合してください。',409)
    revision = parent+1
    item = {
        'workspace_id':wid, 'case_id':case_id, 'revision':revision,'title':title,'recorded_at':now(),
        'reviewer_name':person,'actor_session_hash':digest(ctx['owner'])[:24],
        'approval_version':plan['version'],'approval_record_id':plan['record_id'],
        'approval_hash':plan['record_hash'],'plan_hash':digest(plan),
        'evidence_policy':POLICY,'validity_day':next(iter(days),None),
        'status':'matched' if matched else 'hold', 'case_keys':keys_for_case, 'decision':decision,
        'originals':originals,'policy_sources':plan['cited_sources'],'checks':checks,
        'previous_record_hash':older['record_hash'] if older else None,
    }
    item['record_hash'] = digest(item)
    wk = 'workspaces', wid
    ik = 'original_case_indexes', wid
    rk = revision_key(wid, case_id, revision)
    ak = 'history', plan['record_id']
    dk = 'domains', f'{wid}-v{plan["version"]}'
    policy = [('sources',wid+'-'+sid) for sid in plan['source_signatures']]
    original_keys = {('sources',wid+'-'+src['source_id']):src for src in declared}
    # Preserve the cited policy bytes even if the shared procedure is later replaced
    # or the earlier application performs a backup after rollback.
    historic_policy = {('sources',wid+'-case_procedure_'+digest(src)[:40]):src
                       for src in plan['cited_sources']}

    def state_check(values):
        active = values[wk]
        if not active or active['owner'] != ctx['owner']:
            raise JTError('NOT_FOUND', 'Workspace not found.', 404)
        available(active, plan['version'])
        saved = values[ck]
        if saved != current or values[rk]:
            raise JTError('VERSION_CONFLICT', 'Another request saved a newer original case revision.', 409)
        approved, active_domain = values[ak], values[dk]
        if (not approved or plan['record_id'] not in active.get('history_ids', ())
                or verify_record(plan['record_id'],approved)['record_hash'] != plan['record_hash']
                or not active_domain or active_domain.get('record_id') != plan['record_id']
                or digest(active_domain['domain']) != plan['domain_hash']
                or not same_source_snapshot([values[key] for key in policy],plan['source_signatures'])):
            raise JTError('STALE', 'The approval or its originals changed before this case was recorded.', 409)
        for key, source in original_keys.items():
            known = values[key]
            if known is not None and known != source:
                raise JTError('RECORD_INTEGRITY', 'The registered case original differs from this revision.', 409)
            if known is None and source not in metadata:
                raise JTError('RECORD_INTEGRITY', 'An earlier case original is missing from storage.', 409)
        added_bytes = sum(src['size'] for key,src in original_keys.items() if values[key] is None)
        if active.get('original_case_bytes',0) + added_bytes > ORIGINAL_LIMIT:
            raise JTError('INPUT_TOO_LARGE', 'The workspace has reached its original-case storage limit.', 413)
        return added_bytes

    keys = [wk,ik,ck,rk,ak,dk,receipt_key,*policy,*original_keys,*historic_policy]
    def commit(values, *, publish):
        receipt = values[receipt_key]
        if receipt:
            if receipt['digest'] != fingerprint:
                raise JTError('IDEMPOTENCY_CONFLICT', 'The request already records different original materials.', 409)
            return receipt['revision']
        if not valid_snapshot(item):
            raise JTError('STALE','Check the validity date again. / 日付が変わりました。再照合してください。',409)
        added_bytes = state_check(values)
        if not publish:
            return None
        active = values[wk]
        index = values[ik] or {'case_ids':[]}
        if current is None:
            index['case_ids'].append(case_id)
        for key, source in {**original_keys,**historic_policy}.items():
            values[key] = source
        active['original_case_bytes'] = active.get('original_case_bytes',0) + added_bytes
        values[ik], values[ck], values[rk] = index, caption(item), item
        values[receipt_key] = {'digest':fingerprint,'revision':revision}
        return revision

    saved = service.repo.atomic(keys, lambda values: commit(values,publish=False))
    if saved is None:
        for source,data in uploads:
            if source and data is not None:
                service.blobs.put(source['blob_id'],data,source['mime'])
        saved = service.repo.atomic(keys,lambda values:commit(values,publish=True))
    return public(saved_revision(service.repo.get,wid,case_id,saved))


def register(app, service):
    if service.adapter.mode != 'LOCAL_OV':
        return

    @app.get('/api/v1/workspaces/<wid>/original-cases')
    def original_case_list(wid):
        return jsonify(listing(service,wid,g.ctx,revision_number(request.args.get('offset','0'))))

    @app.post('/api/v1/workspaces/<wid>/original-cases')
    def original_case_save(wid):
        return jsonify(save(service,wid,request.form,request.files,g.ctx))

    @app.get('/api/v1/workspaces/<wid>/original-cases/<cid>/<revision>')
    def original_case_result(wid,cid,revision):
        service.workspace(wid,g.ctx)
        case_key(wid,cid)
        return jsonify(public(saved_revision(service.repo.get,wid,cid,revision_number(revision))))

    @app.get('/api/v1/workspaces/<wid>/original-cases/<cid>/<revision>/procedure/<int:slot>')
    def original_case_procedure(wid,cid,revision,slot):
        service.workspace(wid,g.ctx)
        case_key(wid,cid)
        item = saved_revision(service.repo.get,wid,cid,revision_number(revision))
        if slot >= len(item['policy_sources']):
            raise JTError('NOT_FOUND', 'Approved procedure source not found.', 404)
        src = item['policy_sources'][slot]
        return send_file(BytesIO(read_original(service.blobs,src)), as_attachment=True,
                         download_name=src['name'], mimetype=src['mime'])

    @app.get('/api/v1/workspaces/<wid>/original-cases/<cid>/<revision>/originals/<int:slot>')
    def original_case_download(wid,cid,revision,slot):
        service.workspace(wid,g.ctx)
        case_key(wid,cid)
        item = saved_revision(service.repo.get,wid,cid,revision_number(revision))
        if slot not in (0,1) or item['originals'][slot] is None:
            raise JTError('NOT_FOUND', 'Original document not found.', 404)
        src = item['originals'][slot]
        return send_file(BytesIO(read_original(service.blobs,src)), as_attachment=True,
                         download_name=src['name'], mimetype=src['mime'])
