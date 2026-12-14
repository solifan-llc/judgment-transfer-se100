"""Check .49 through the same review-job, source replacement and saved-workspace APIs as the UI."""
import argparse
import importlib.util
import json
import os
import sys
import tempfile
import time
from http.cookies import SimpleCookie
from pathlib import Path
from uuid import uuid4


VERSION = '1.0.98-se100.54'
POLICY = 'original-passages-v8'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def product_helpers(directory):
    path = directory / 'verify-product-51.py'
    spec = importlib.util.spec_from_file_location('jt_product_acceptance', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def api_client(send, multipart):
    cookies = SimpleCookie()
    token = None

    def request(path, *, body=None, file=None, statuses=(200,)):
        data = None
        headers = {'X-JT-Language': 'ja'}
        if file:
            data, headers['Content-Type'] = multipart(file)
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
            headers['Content-Type'] = 'application/json'
        if data is not None:
            headers.update({'X-CSRF-Token': token, 'Idempotency-Key': uuid4().hex})
        if cookies:
            headers['Cookie'] = '; '.join(f'{key}={value.value}' for key, value in cookies.items())
        status, response_headers, payload = send('POST' if data is not None else 'GET', '/api/v1'+path, data, headers)
        for key, value in response_headers:
            if key.lower() == 'set-cookie':
                cookies.load(value)
        require(status in statuses, f'{path}: HTTP {status}; {payload[:400].decode(errors="replace")}')
        return json.loads(payload)

    token = request('/session')['csrf']
    return request


def review(api, wid, goal, poll_seconds):
    job = api('/requirements/review-jobs', body={'workspace_id': wid, 'goal': goal}, statuses=(200, 202))
    route = '/requirements/review-jobs/' + job['job_id']
    deadline = time.monotonic() + 260
    while job['status'] in ('queued', 'running', 'retrying') and time.monotonic() < deadline:
        time.sleep(poll_seconds)
        job = api(route)
    require(job['status'] == 'completed', f'{goal}: {job["status"]}, {job.get("error")}')
    result = api(route + '/result')
    saved = api('/workspaces/' + wid)
    require(saved['requirements_review'] == result and result['trace_id'] == job['result_trace_id'],
            'The workspace used by the UI did not receive this review result.')
    require(len({row['aspect'] for row in result['checks']}) == 6, 'Review missing source-check perspectives.')
    require(result['source_hashes'] == {x['source_id']:x['version_hash'] for x in saved['sources']},
            'Review cites a different set of source originals.')
    return result, job


def check_api(api, poll):
    goal = '【更新検証】入館申請番号を本人確認票と照合'
    wid = api('/workspaces', body={'goal':goal})['workspace_id']
    rule = '必要書類：入館申請書、本人確認票。両方の申請番号が一致した場合に限り入館証を交付する。'
    sid_rule = api('/sources', file=(wid, '入館手順.txt', rule.encode()))['source_id']
    sid_form = api('/sources', file=(wid, '入館申請書.txt', '入館申請書\n申請番号: V-2101'.encode()))['source_id']
    other = '本人確認票\n申請番号: V-2102'
    sid_proof = api('/sources', file=(wid, '本人確認票.txt', other.encode()))['source_id']
    mismatch, old_job = review(api, wid, goal, poll)
    differences = [q for q in mismatch['questions'] if
                   q.get('reason_code') == 'case_evidence_unverified' and
                   all(word in q['question'] for word in ('V-2101', 'V-2102', '申請番号'))]
    require(len(differences) == 1 and mismatch.get('review_status') == 'partial'
            and not any(x['kind'] == 'document_identifiers' for x in mismatch['confirmed_case_evidence']),
            'Different application IDs did not raise the targeted, unresolved review question.')
    require(set(ref['source_id'] for ref in differences[0]['source_refs']) == {sid_rule, sid_form, sid_proof},
            'The question must cite the original instruction and both records.')

    revised = other.replace('V-2102', 'V-2101')
    api('/sources', file=(wid, '本人確認票.txt', revised.encode(), sid_proof))
    matched, new_job = review(api, wid, goal, poll)
    matches = [r for r in matched['confirmed_case_evidence'] if r['kind'] == 'document_identifiers']
    require(not any(q.get('reason_code') == 'case_evidence_unverified' and '申請番号' in q['question']
                    for q in matched['questions']) and len(matches) == 1,
            'Correcting the original must resolve its specific question and retain matched evidence.')
    refs = matches[0]['source_refs']
    require(set(ref['source_id'] for ref in refs) == {sid_rule, sid_form, sid_proof}
            and {ref['source_id'] for ref in refs if 'V-2101' in ref['quote']} == {sid_form, sid_proof}
            and not any('V-2102' in ref['quote'] for ref in refs),
            'Matched evidence lost a current original or still cites the replaced number.')
    require(new_job['job_id'] != old_job['job_id'] and matched['trace_id'] != mismatch['trace_id']
            and matched['source_hashes'][sid_proof] != mismatch['source_hashes'][sid_proof]
            and matched.get('evidence_policy') == mismatch.get('evidence_policy') == POLICY,
            'Replacing the original reused an old review or policy version.')
    repeated = api('/requirements/review-jobs', body={'workspace_id': wid, 'goal': goal})
    require(repeated['job_id'] == new_job['job_id'] and repeated['result_trace_id'] == matched['trace_id'],
            'Reopening identical, already-verified input did not return its saved result.')
    print('PASS 入館手順の別番号を質問し、同じ書類の差し替え後は新しい原本2点の一致を保存・再表示', flush=True)

    # Keep the same number on both forms. Only the adverse event changes.
    cancelled = revised + '\n取消処理：完了'
    api('/sources', file=(wid, '本人確認票.txt', cancelled.encode(), sid_proof))
    blocked_review, blocked_job = review(api, wid, goal, poll)
    require(blocked_review['evidence_policy'] == POLICY and blocked_review['review_status']=='partial'
            and blocked_job['job_id'] != new_job['job_id']
            and not any(r['kind']=='document_identifiers' for r in blocked_review['confirmed_case_evidence'])
            and any(q.get('reason_code')=='case_evidence_unverified' and any(
                r['source_id']==sid_proof and '取消処理' in r['quote'] and '完了' in r['quote']
                for r in q['source_refs']) for q in blocked_review['questions']),
            'A completed revocation must block a matching identifier and cite the amended source.')
    print('SE100_JT_REVOKED_ORIGINAL=PASS 番号が一致しても取消処理の完了を原本付きで保留', flush=True)

    goal = '【更新検証】個人名義の宿泊領収書に必要な証憑'
    wid = api('/workspaces', body={'goal':goal})['workspace_id']
    note = '領収書が従業員個人名義なら、経理が本人の立替額と決済完了を確認する。'
    policy_id = api('/sources', file=(wid, '立替確認手順.txt', note.encode()))['source_id']
    receipt = '領収書\n宛名: 佐藤 花子 様\n領収書番号: H-1234\n金額: 18,600円'
    receipt_id = api('/sources', file=(wid, '領収書.txt', receipt.encode()))['source_id']
    result, _ = review(api, wid, goal, poll)
    questions = [q for q in result['questions'] if '立替額' in q['question'] and '決済完了' in q['question']]
    require(len(questions) == 1 and {r['source_id'] for r in questions[0]['source_refs']} == {policy_id, receipt_id}
            and not any(x['kind'] == 'personal_payment' for x in result['confirmed_case_evidence'])
            and result['review_status'] == 'partial' and result['evidence_policy'] == POLICY,
            'The alternate reimbursement wording did not reach the UI review with current original citations.')
    print('PASS 「従業員個人名義」の立替額と決済完了について、規程・領収書の根拠付きで不足を質問', flush=True)
    return wid, goal


def older_review(app, api, wid, goal):
    # Create a pre-upgrade fixture only inside our temporary storage. Live runs never modify historical rows.
    repo = app.extensions['jt'].repo
    workspace = repo.get('workspaces', wid)
    jid = workspace['review_job_id']
    wk, job, result_key = ('workspaces', wid), ('review_jobs', jid), ('review_job_results', jid)
    def legacy(values):
        values[wk]['requirements_review']['evidence_policy'] = 'original-passages-v5'
        values[job]['revision'] = 'caf119b0db64c80ca94d44d15920cb8a8f2f63957581f0ffd7c4fd6e60b2d6ce'
        values[result_key]['evidence_policy'] = 'original-passages-v5'
    repo.atomic([wk, job, result_key], legacy)
    archived = api('/requirements/review-jobs/'+jid+'/result')
    denied = api('/history/fix', body={'workspace_id':wid,'reviewer_name':'検証担当'}, statuses=(409,))
    require(denied['error']['code']=='STALE', 'A pre-upgrade review could be newly finalized without rechecking.')
    current, new_job = review(api, wid, goal, .05)
    require(current['evidence_policy']==POLICY and new_job['job_id']!=jid and archived['trace_id']!=current['trace_id'],
            'Unchanged originals reused a pre-upgrade review under the .49 evidence policy.')
    require(archived==api('/requirements/review-jobs/'+jid+'/result'), 'Reviewing again altered the older job record.')
    print('PASS 旧版の整理を新規確定せず、同じ原本を現行版で再整理・旧結果を維持', flush=True)


def pending_draft_regression(app, api, helpers):
    from unittest.mock import patch
    goal = '【更新検証】旧版整理からの未承認条件案'
    wid = api('/workspaces', body={'goal':goal})['workspace_id']
    source = api('/sources', file=(wid,'検査手順.txt',helpers.POLICY.encode()))
    service = app.extensions['jt']
    repo = service.repo
    original, job = review(api, wid, goal, .05)
    def modeled(*args, **kwargs):
        return helpers.workflow(source), {'trace_id':'trace_'+uuid4().hex}
    def draft(**args):
        return api('/domains/draft', body={'workspace_id':wid, **args})
    def approval(doc, status):
        return api('/domains/approve', body={'draft_id':doc['draft_id'],'base_version':-1,
                   'reviewer_name':'検証責任者'},statuses=(status,))
    def guide(doc, status):
        return api('/domains/draft', body={'workspace_id':wid, 'edit_draft_id':doc['draft_id'],
                   'guided_edit':{'kind':'action_dispositions','dispositions':{'handoff':'PROPOSE','hold':'HOLD'}}},
                   statuses=(status,))
    with patch.object(service.adapter,'draft_domain',side_effect=modeled):
        generated = draft()
        guided = guide(generated, 200)
        require(guided['review_basis']==generated['review_basis'] and guided['review_basis']['trace_id']==original['trace_id'],
                'Guided corrections did not retain the original model draft basis.')
        # Recreate the exact missing provenance of a pre-.49 model draft and its guided edit.
        wk=('workspaces',wid)
        jk=('review_jobs',job['job_id'])
        gk=('drafts',generated['draft_id'])
        hk=('drafts',guided['draft_id'])
        def legacy(v):
            v[gk].pop('review_basis')
            v[hk].pop('review_basis')
            v[wk]['requirements_review']['evidence_policy']='original-passages-v5'
            v[jk]['revision']='caf119b0db64c80ca94d44d15920cb8a8f2f63957581f0ffd7c4fd6e60b2d6ce'
        repo.atomic([wk,jk,gk,hk],legacy)
        require(approval(guided,409)['error']['code']=='STALE','An unbound old guided draft was approved.')
        current,_ = review(api,wid,goal,.05)
        require(approval(guided,409)['error']['code']=='STALE' and guide(guided,409)['error']['code']=='STALE',
                'A new review alone revalidated an obsolete draft or its guided corrections.')
        fresh=draft()
        require(fresh['review_basis']['trace_id']==current['trace_id'] and fresh['review_basis']['evidence_policy']==POLICY,
                'Regeneration did not bind the workflow to its fresh review.')
        held = api('/workspaces/'+wid)['draft']
        require(not held['requires_review_regeneration'], 'New draft was presented as stale.')
        # Change the basis precisely between initial verification and the atomic approval write.
        atomic = repo.atomic
        race = []
        def advance_before_commit(keys, callback):
            if not race and any(kind == 'domains' for kind, _ in keys):
                race.append(True)
                def change(v):
                    v[wk]['requirements_review']['trace_id'] = 'trace_'+uuid4().hex
                atomic([wk],change)
            return atomic(keys,callback)
        with patch.object(repo,'atomic',side_effect=advance_before_commit):
            require(approval(fresh,409)['error']['code']=='STALE' and race,
                    'Approval used a superseded review during concurrent commit.')
        require(api('/workspaces/'+wid)['draft']['requires_review_regeneration'], 'Stale draft has no recovery notice.')
        review(api,wid,goal,.05)
        approval(draft(),200)
        # A standalone extraction has no requirements review and can still supply an independent model draft.
        wid = api('/workspaces',body={'goal':'独立した資料抽出からの条件案'})['workspace_id']
        source = api('/sources',file=(wid,'検査手順.txt',helpers.POLICY.encode()))
        with patch.object(service.adapter,'extract',return_value=({'observations':[]},{'trace_id':'trace_'+uuid4().hex})):
            api('/sources/extract',body={'workspace_id':wid})
        independent=draft()
        require(independent['review_basis'] is None, 'A standalone extraction was incorrectly coupled to a review.')
        approval(independent,200)
    print('PASS 旧版由来の案と修正案・承認中の入れ替わりを停止、再生成した案と独立した資料抽出の案を承認',flush=True)


def isolated(app_path, helpers):
    with tempfile.TemporaryDirectory(prefix='jt-49-gates-') as tmp:
        data = Path(tmp) / 'data'
        os.environ.update(JT_MODE='LOCAL_OV', JT_STORE='local', JT_DATA=str(data), JT_BUCKET='')
        os.environ.pop('JT_SESSION_SECRET', None)
        sys.path.insert(0, str(app_path / 'app'))
        if (app_path / 'app/storage/workspace_guard.py').is_file():
            from storage.workspace_guard import enroll
            enroll(data, 'init')
        from main import create_app
        app = create_app(testing=True)
        calls = []
        def select_passages(prompt, schema, max_tokens):
            require('c' in schema['properties'], 'The ordinary selector was not called.')
            calls.append(True)
            return '{"c":[0,0,0,0,0,0]}', 1
        app.extensions['jt'].adapter.processor = select_passages
        client = app.test_client()
        def send(method, path, data, headers):
            response = client.open(path, method=method, data=data, headers=headers)
            return response.status_code, response.headers.to_wsgi_list(), response.data
        api = api_client(send, helpers.multipart)
        wid, goal = check_api(api, .05)
        older_review(app, api, wid, goal)
        pending_draft_regression(app, api, helpers)
        require(len(calls) >= 4, 'The asynchronous intake did not exercise the selector for every fresh review.')
    print('SE100_JT_CASE_GATES=PASS (isolated service, injected model selector)')


def on_device(app_path, socket_path, helpers):
    from device_acceptance import LocalConnection
    def send(method, path, data, headers):
        connection = LocalConnection(socket_path, timeout=30)
        try:
            connection.request(method, path, data, headers)
            response = connection.getresponse()
            return response.status, response.getheaders(), response.read()
        finally:
            connection.close()
    api = api_client(send, helpers.multipart)
    health = api('/health')
    require(health['mode'] == 'LOCAL_OV' and health['package_version'] == VERSION and
            health['code_hash'] == (app_path/'CODE_HASH').read_text().strip(), 'Unexpected running model or release.')
    check_api(api, 1)
    print('SE100_JT_CASE_GATES=PASS (SE100, normal intake and local model)')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--application', required=True, type=Path)
    parser.add_argument('--socket', type=Path)
    args = parser.parse_args()
    application = args.application.resolve()
    helpers = product_helpers(Path(__file__).resolve().parent)
    if args.socket:
        on_device(application, args.socket, helpers)
    else:
        isolated(application, helpers)
