"""v7 to v8 transition in a throwaway ledger; no service, model or user data."""
import argparse
from datetime import timedelta
import os
from pathlib import Path
import runpy
import sys
import tempfile
from unittest.mock import patch

OLD, NEW = 'original-passages-v7', 'original-passages-v8'


def test(root, home):
    for name in list(os.environ):
        if name.startswith('JT_'):
            del os.environ[name]
    data = home / 'db'
    os.environ.update(JT_MODE='LOCAL_OV', JT_DATA=str(data), JT_STORE='local', JT_BUCKET='', HOME=str(home))
    sys.path.insert(0, str(root / 'app'))
    here = Path(__file__).resolve().parent
    helpers = runpy.run_path(str(here / 'verify-original-cases-51.py'))
    gates = runpy.run_path(str(here / 'verify-gates-51.py'))
    require = helpers['require']
    from storage.workspace_guard import enroll
    enroll(data, 'init')
    from main import create_app
    from condition_chat import context
    import original_cases
    import requirements_review
    import review_grounding
    import review_document_links
    import review_validity

    require(original_cases.POLICY == requirements_review.POLICY == review_grounding.POLICY == NEW,
            'The parser, published result and approval plan disagree about evidence policy.')
    ui = (root / 'app/web/review-jobs.js').read_text(encoding='utf-8')
    require(NEW in ui and OLD not in ui, 'The UI accepts an obsolete evidence policy.')

    app = create_app(testing=True)
    service = app.extensions['jt']
    repo = service.repo
    calls = []
    def select_passages(prompt, schema, max_tokens):
        require('c' in schema['properties'], 'Unexpected model request.')
        calls.append(True)
        return '{"c":[0,0,0,0,0,0]}', 1
    service.adapter.processor = select_passages

    def send(method, path, headers, body):
        with app.test_client(use_cookies=False) as c:
            answer = c.open(path, method=method, headers=headers, data=body)
            return answer.status_code, answer.headers.to_wsgi_list(), answer.data
    api = gates['api_client'](lambda m,p,b,h: send(m,p,h,b), gates['product_helpers'](here).multipart)
    goal = helpers['WID_GOAL']
    wid = api('/workspaces', body={'goal':goal})['workspace_id']
    api('/sources', file=(wid, 'procedure.txt', helpers['POLICY'].encode()))
    # Keep the code hash unchanged to test the policy guard independently.
    with patch.object(requirements_review, 'POLICY', OLD), patch.object(review_grounding, 'POLICY', OLD):
        previous, job = gates['review'](api, wid, goal, .025)
        require(context(service,repo.get('workspaces',wid))[1] == previous, 'Missing original discussion context.')
    require(previous['evidence_policy'] == OLD, 'Previous version was not staged.')
    require(not context(service,repo.get('workspaces',wid))[1], 'A new discussion received stale evidence.')
    def stale():
        response = api('/history/fix', body={'workspace_id':wid,'reviewer_name':'試験担当者'}, statuses=(409,))
        require(response['error']['code']=='STALE', 'An obsolete or expired review could be finalized.')
    stale()
    response = api('/domains/draft', body={'workspace_id':wid}, statuses=(409,))
    require(response['error']['code']=='STALE', 'An obsolete review could generate a new draft.')
    before = len(calls)
    current, new_job = gates['review'](api, wid, goal, .025)
    require(new_job['job_id']!=job['job_id'] and current['trace_id']!=previous['trace_id']
            and current['evidence_policy']==NEW and len(calls)>before, 'Reused previous policy.')
    before = len(calls)
    require(gates['review'](api,wid,goal,.025)[1]['job_id']==new_job['job_id'] and len(calls)==before,
            'Duplicate request against the current policy used inference again.')
    require(api('/requirements/review-jobs/'+job['job_id']+'/result')==previous,
            'The original review receipt was overwritten.')
    require(context(service,repo.get('workspaces',wid))[1]==current, 'Current discussion lost its evidence.')
    key=('workspaces',wid)
    yesterday=(review_validity.comparison_day()-timedelta(days=1)).isoformat()
    repo.atomic([key],lambda rows:rows[key]['requirements_review'].update(validity_day=yesterday))
    stale()
    require(not context(service,repo.get(*key))[1], 'Expired discussion evidence still active.')
    print('PASS 旧版の整理結果を保存。確認済みの扱いと条件相談から除外し、再整理後は同じ受付を再利用。')

    owner, signer = helpers['Client'](send), helpers['Client'](send)
    wid = owner.post('/workspaces', {'goal':goal,'approval_process':'review_then_approve'})['workspace_id']
    helpers['approval'](owner, signer, wid)
    base = '/workspaces/'+wid
    url = base+'/original-cases'
    form = {'reviewer_name':'照合者','title':'入館申請','revision':0}
    left = helpers['form']('入館申請書','V-7401','総務部')
    n, content, mime = helpers['form']('本人確認票','V-7401','総務部')
    docs = {'left':left,'right':(n, content+'取消処理：完了\n'.encode(), mime)}
    # Reproduce a positive historic receipt. The production v8 path below is unpatched.
    with patch.object(original_cases,'POLICY',OLD), patch.object(
            review_document_links, 'assess', lambda *a,**k:review_validity.Validity('readable',())):
        form['plan_id'] = owner.get(url)['plan']['id']
        original = owner.upload(url,form,docs)
    require(original['status']=='matched' and original['evidence_policy']==OLD,'Historical fixture is invalid.')
    first = url+'/'+original['case_id']+'/1'
    snapshot = owner.get(base+'/history')
    updated = owner.get(url)
    require(updated['plan']['id']!=form['plan_id'] and updated['cases'][0]['plan_hash']==form['plan_id']
            and updated['cases'][0]['revision']==1, 'The v7 outcome was auto-applied or replaced.')
    response = owner.upload(url,form,docs,status=409)
    require(response['error']['code']=='STALE','An obsolete plan accepted new materials.')
    request = {**form,'plan_id':updated['plan']['id'],'revision':1,'case_id':original['case_id']}
    revised = owner.upload(url, request, {}, key='check-old-original-v8')
    require(revised['evidence_policy']==NEW and revised['revision']==2 and revised['status']=='hold'
            and revised['decision'] is None and revised['approval_hash']==original['approval_hash']
            and revised['previous_record_hash']==original['record_hash']
            and revised['originals']==original['originals'] and owner.get(first)==original
            and owner.get(first+'/originals/1',raw=True)==docs['right'][1]
            and owner.upload(url,request,{},key='check-old-original-v8')==revised
            and owner.get(base+'/history')==snapshot,
            'Recheck must retain approval, history and original bytes without creating a duplicate.')
    print('SE100_JT_POLICY=PASS (v7 to v8, old plan blocked, explicit recheck with original approval and history preserved)')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--application',type=Path,required=True)
    args=parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='jt-policy-54-') as home:
        test(args.application.resolve(strict=True),Path(home))
