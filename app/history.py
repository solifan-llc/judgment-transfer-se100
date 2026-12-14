"""Named, non-editable snapshots with explicit owner-confirmed deletion."""
import copy
import time
from core.models import JTError, check, digest
from review_materials import same_source_snapshot, source_signatures
from service import ident, now, required
from storage.repository import DELETE, read_original

def actor(body):
    name = body.get('reviewer_name'); memo = body.get('memo', '')
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120 or any(ord(c) < 32 for c in name):
        raise JTError('REVIEWER_REQUIRED', 'Enter the responsible person’s name before finalizing this record.')
    if not isinstance(memo, str) or len(memo) > 2000: raise JTError('INVALID_INPUT', 'The optional note must be no more than 2000 characters.')
    return {'reviewer_name': name.strip(), 'memo': memo.strip()}

def prepared(service, ws, ctx, body, kind, snapshot, sources):
    person = actor(body); rid = ident('record', ctx, kind); key = ('history', rid)
    approval = kind in ('workflow_approval', 'teaching_approval', 'workflow_reuse')
    gated = ws.get('approval_process') == 'review_then_approve' and approval
    review = ctx.get('approval_review') if gated else None
    if gated and not review:
        raise JTError('REVIEW_REQUIRED', 'Record the task owner’s review and open the responsible person’s approval link.', 403)
    for source in sources:
        read_original(service.blobs, source)
    signatures = source_signatures(sources)
    if review and review.get('source_signatures', signatures) != signatures:
        raise JTError('STALE', 'The original materials changed after review. Request a new approval.', 409)
    record = {'record_id': rid, 'workspace_id': ws['workspace_id'], 'kind': kind,
              **person, 'recorded_at': now(), 'snapshot': copy.deepcopy(snapshot),
              'source_metadata': copy.deepcopy(sources),
              'source_hashes': {s['source_id']: s['version_hash'] for s in sources},
              'source_signatures': signatures,
              'actor_session_hash': digest(ctx.get('signing_session',ctx['owner']))[:24]}
    if ctx.get('account'):
        record['reviewer_name'] = ctx['display']
        record['account_id'] = ctx['account']
    if review:
        record['task_owner_review'] = {k:review[k] for k in ('request_id','reviewer_name','reviewed_at','review_note','approver_name','proposal_hash')}
        if review.get('organization'):
            record['task_owner_review']['account_id'] = review['organization']['reviewer_id']
    def append(values):
        w = values[('workspaces', ws['workspace_id'])]
        if values[key] is not None: raise JTError('VERSION_CONFLICT', 'This record already exists and cannot be overwritten.', 409)
        if approval and not same_source_snapshot(
                (values.get(('sources', ws['workspace_id'] + '-' + sid)) for sid in signatures), signatures):
            raise JTError('STALE', 'The evidence changed before approval. Review the current materials.', 409)
        if review:
            if w.get('pending_approval_id') != review['request_id'] or w['source_ids'] != review['source_ids'] or review['expires'] <= time.time() or (review['kind'] == 'workflow' and w.get('draft_id') != review['target']):
                raise JTError('STALE', 'This proposal was replaced or the approval link expired.', 409)
            w.pop('pending_approval_id')
        ids = w.setdefault('history_ids', [])
        if len(ids) >= 200: raise JTError('INPUT_TOO_LARGE', 'Maximum 200 finalized records per workspace.', 413)
        record['previous_record_id'] = ids[-1] if ids else None
        record['record_hash'] = digest(record)
        values[key] = copy.deepcopy(record); ids.append(rid)
        return rid
    return key, record, append

def fix_review(service, body, ctx):
    wid = required(body, 'workspace_id'); ws = service.workspace(wid, ctx)
    review = ws.get('requirements_review')
    if not review: raise JTError('EXTRACTION_REQUIRED', 'Review the materials before finalizing a record.', 409)
    from review_grounding import current_review
    if service.adapter.mode == 'LOCAL_OV' and not current_review(review):
        raise JTError('STALE', 'Review the original materials again with the current version before finalizing.', 409)
    sources = service.sources(ws); hashes = {s['source_id']: s['version_hash'] for s in sources}
    signatures = source_signatures(sources)
    if (review['source_hashes'] != hashes or review['goal'] != ws['goal']
            or review.get('source_signatures', signatures) != signatures):
        raise JTError('STALE', 'Review the current materials before finalizing.', 409)
    key, record, append = prepared(service, ws, ctx, body, 'requirements_review', review, sources)
    wk = ('workspaces', wid); source_keys = [('sources', wid+'-'+sid) for sid in hashes]
    def commit(values):
        w = values[wk]
        if w.get('requirements_review') != review or w['goal'] != ws['goal'] or w['source_ids'] != ws['source_ids']:
            raise JTError('STALE', 'The review changed before it was finalized.', 409)
        if service.adapter.mode == 'LOCAL_OV' and not current_review(review):
            raise JTError('STALE', 'The review date changed. Recheck the materials before finalizing.', 409)
        saved = [values[key] for key in source_keys]
        if any(source is None for source in saved) or source_signatures(saved) != signatures:
            raise JTError('STALE', 'The source changed before fixation.', 409)
        append(values)
        return record
    return service.repo.atomic([wk, key] + source_keys, commit)

def fix_result(service, body, ctx):
    run = service.owned('runs', required(body, 'run_id'), ctx)
    ws = service.workspace(run['workspace_id'], ctx)
    person = actor(body)
    rid = ident('record', ctx, 'test_result')
    key = ('history', rid)

    def replay(record):
        verify_record(rid, record)
        if (record['workspace_id'] != ws['workspace_id'] or record['snapshot']['run']['run_id'] != run['run_id']
                or any(record[field] != value for field, value in person.items())):
            raise JTError('IDEMPOTENCY_CONFLICT', 'This request already finalizes a different result.', 409)
        return record

    if prior := service.repo.get(*key):
        return replay(prior)
    result = service.run_view(run['run_id'], ctx, export=True)
    if not result['metrics']['complete']:
        raise JTError('NOT_READY', 'Wait for the test to finish or stop before finalizing its result.', 409)
    verify_result_evidence(run, result)
    snapshot = {k:result[k] for k in ('run','tasks','metrics','receipts')}
    # Evidence trace references stay linked to the original immutable run;
    # copying every provider payload would needlessly inflate the fixed record.
    snapshot['case_evidence'] = [{k:v for k,v in x.items() if k != 'extraction_trace'} for x in result.get('case_evidence', [])]
    for evidence in snapshot['case_evidence']:
        for source in evidence.get('sources', []):
            read_original(service.blobs, source)
    sources = run.get('evidence_sources_snapshot', result['source_metadata'])
    if {s['source_id']:s['version_hash'] for s in sources} != run['source_hashes']:
        raise JTError('STALE', 'The original evidence versions must be available before finalizing this result.', 409)
    key, record, append = prepared(service, ws, ctx, body, 'test_result', snapshot, sources)
    def commit(values):
        if values[key] is not None:
            return replay(values[key])
        append(values)
        return record
    return service.repo.atomic([('workspaces', ws['workspace_id']), key], commit)


def verify_result_evidence(run, result):
    """A finalized result needs the receipts and traces for the decisions it reports."""
    def incomplete():
        return JTError('RESULT_EVIDENCE_INCOMPLETE',
                       'Some decision receipts or traces could not be verified. Inspect the saved test before finalizing. / '
                       '判定の証跡が揃っていないため、結果を確定できません。保存済みの試行を確認してください。', 409)

    if digest(run['domain']) != run['domain_hash'] or result['metrics'].get('missing_trace_count'):
        raise incomplete()
    receipts = {}
    for entry in result['receipts']:
        if not entry:
            raise incomplete()
        try:
            check('Receipt', entry)
        except JTError:
            raise incomplete() from None
        if entry['receipt_id'] in receipts:
            raise incomplete()
        receipts[entry['receipt_id']] = entry
    for task in result['tasks']:
        ids = task['receipt_ids']
        if (len(ids) != task['step_index'] or len(ids) != len(set(ids))
                or (task['status'] == 'COMPLETED' and (not ids or not task.get('decision')))):
            raise incomplete()
        previous = None
        for index, rid in enumerate(ids):
            receipt = receipts.get(rid)
            expected_id = 'receipt_' + digest([run['run_id'], run['arm'], task['case_id'], task['repeat'], index])[:40]
            if (not receipt or (receipt['run_id'], receipt['task_id'], receipt['case_id'], receipt['domain_hash'])
                    != (run['run_id'], task['task_id'], task['case_id'], run['domain_hash'])
                    or rid != expected_id or (previous and (
                        previous['after_state'] != receipt['before_state'] or previous['case_hash'] != receipt['case_hash']))):
                raise incomplete()
            previous = receipt
        if ids:
            last = receipts[ids[-1]]
            decision = task.get('decision', {})
            if (last['after_state'] != task['state'] or last['action_id'] != decision.get('action_id')
                    or last['rule_ids'] != decision.get('rule_ids')):
                raise incomplete()

def records(service, wid, ctx):
    ws = service.workspace(wid, ctx)
    wk = ('workspaces', wid); ids = ws.get('history_ids', [])
    keys = [('history', rid) for rid in ids]
    def read(values):
        if values[wk].get('history_ids', []) != ids:
            raise JTError('HISTORY_CHANGED', 'History changed. Open it again to see the latest records.', 409)
        return [{k:values[key][k] for k in ('record_id','kind','reviewer_name','memo','recorded_at','record_hash','previous_record_id')}
                for key in reversed(keys) if values[key] is not None]
    return service.repo.atomic([wk] + keys, read)


def saved_record(service, rid, ctx):
    record = service.owned('history', rid, ctx)
    return verify_record(rid, record)

def verify_record(rid, record):
    if (record.get('record_id') != rid or record.get('record_hash')
            != digest({key: value for key, value in record.items() if key != 'record_hash'})):
        raise JTError('RECORD_INTEGRITY', 'The finalized record could not be verified. / '
                      '保存した記録の整合性を確認できません。確認済みのバックアップを照合してください。', 409)
    return record

def remove(service, body, ctx, reset=False):
    """Delete only named history snapshots, keeping active work and test results."""
    wid = required(body, 'workspace_id'); ws = service.workspace(wid, ctx)
    if body.get('confirmed') is not True:
        raise JTError('CONFIRMATION_REQUIRED', 'Confirm the history deletion before continuing.', 409)
    ids = body.get('record_ids') if reset else [required(body, 'record_id')]
    if not isinstance(ids, list) or len(ids) > 200 or any(not isinstance(rid, str) or not rid for rid in ids) or len(set(ids)) != len(ids):
        raise JTError('INVALID_INPUT', 'Select the history records to delete.')
    if reset and set(ids) != set(ws.get('history_ids', [])):
        raise JTError('HISTORY_CHANGED', 'History changed. Open it again before resetting.', 409)
    wk = ('workspaces', wid); keys = [('history', rid) for rid in ids]
    def commit(values):
        w = values[wk]
        if not w or w['owner'] != ctx['owner']:
            raise JTError('NOT_FOUND', 'Workspace not found.', 404)
        if reset and set(ids) != set(w.get('history_ids', [])):
            raise JTError('HISTORY_CHANGED', 'History changed. Open it again before resetting.', 409)
        for key in keys:
            record = values[key]
            if key[1] not in w.get('history_ids', []) or not record or record['workspace_id'] != wid:
                raise JTError('NOT_FOUND', 'History record not found in this workspace.', 404)
        w['history_ids'] = [rid for rid in w.get('history_ids', []) if rid not in ids]
        for key in keys: values[key] = DELETE
        return {'workspace_id': wid, 'deleted_record_ids': ids, 'deleted_count': len(ids)}
    return service.repo.atomic([wk] + keys, commit)
