"""Test .51-compatible historical records, validity changes, and lossless rechecking."""
import argparse
import os
from pathlib import Path
import runpy
import sys
import tempfile
from datetime import date
from unittest.mock import patch


def test(application, home):
    for name in list(os.environ):
        if name.startswith('JT_'):
            del os.environ[name]
    os.environ.update(JT_MODE='LOCAL_OV', JT_DATA=str(home/'db'), JT_STORE='local', JT_BUCKET='')
    sys.path.insert(0,str(application/'app'))
    helpers=runpy.run_path(str(Path(__file__).with_name('verify-original-cases-51.py')))
    require=helpers['require']
    from storage.workspace_guard import enroll
    enroll(home/'db','init')
    from main import create_app
    from core.models import digest
    import original_cases
    import review_validity
    import review_document_links
    app=create_app(testing=True)
    repo=app.extensions['jt'].repo
    def send(method, path, headers, body):
        with app.test_client(use_cookies=False) as c:
            r=c.open(path,method=method,headers=headers,data=body)
            return r.status_code,list(r.headers.items()),r.data
    owner, signer = helpers['Client'](send), helpers['Client'](send)
    wid=owner.post('/workspaces',{'goal':helpers['WID_GOAL'],'approval_process':'review_then_approve'})['workspace_id']
    helpers['approval'](owner,signer,wid)
    endpoint=f'/workspaces/{wid}/original-cases'
    plan=owner.get(endpoint)['plan']
    form={'title':'照合','reviewer_name':'受付担当','revision':0,'plan_id':plan['id']}
    def docs(num, line):
        left=helpers['form']('入館申請書',num,'総務部')
        name,body,mime=helpers['form']('本人確認票',num,'総務部')
        return {'left':left, 'right':(name,body+(line+'\n').encode(),mime)}
    # Simulate a prior parser that overlooked this status. Both the immutable
    # record and the case index retain the .51 structure, without reusing a key.
    old=docs('V-5012','申請状況：取消済み')
    with patch.object(review_document_links,'assess',lambda *a,**kw:review_validity.Validity('readable',())):
        receipt=owner.upload(endpoint,form,old)
    require(receipt['status']=='matched','Prior outcome not reproduced.')
    cid=receipt['case_id']
    k=original_cases.revision_key(wid,cid,1)
    summary=original_cases.case_key(wid,cid)
    def legacy(values):
        row=values[k]
        row['plan_hash']=digest('previous plan')
        for field in ['validity_day','evidence_policy','record_hash']:
            row.pop(field,None)
        row['record_hash']=digest(row)
        for field in ('validity_day','plan_hash'):
            values[summary].pop(field,None)
    repo.atomic([k,summary],legacy)
    path=endpoint+'/'+cid
    prior=owner.get(path+'/1')
    require(prior['status']=='matched' and prior['plan_hash']!=plan['id'],'No historical marker.')
    key='recheck-previous-record'
    body={**form,'case_id':cid,'revision':1}
    result=owner.upload(endpoint,body,{},key=key)
    require(result['status']=='hold' and not result['decision'] and result['revision']==2 and
            result['previous_record_hash']==prior['record_hash'] and result['originals']==prior['originals']
            and result==owner.upload(endpoint,body,{},key=key) and owner.get(path+'/1')==prior and
            owner.get(path+'/2/originals/1',raw=True)==old['right'][1], 'Historical recheck or idempotency failed.')
    owner.upload(endpoint,{**body,'revision':2},{},status=400)
    owner.upload(endpoint,{**body,'revision':2},docs('V-5033','状態：有効'),status=409)
    signer.get(path+'/2',status=404)
    print('PASS 旧照合を保存したまま原本の再登録なしで取消を保留。再送・別番号への差し替え・別利用者を確認。')
    for day in [date(2026,12,31),date(2027,1,1)]:
        with patch.object(review_validity, 'comparison_day',return_value=day),patch.object(review_document_links, 'comparison_day',return_value=day):
            if day.year==2026:
                valid=owner.upload(endpoint,form,docs('V-6011','有効期限：2026年12月31日'))
                require(valid['status']=='matched' and valid.get('validity_day')==day.isoformat(),'Expiry day must be inclusive.')
            else:
                expired=owner.upload(endpoint,{**form,'case_id':valid['case_id'],'revision':1},{})
                require(expired['status']=='hold' and expired['decision'] is None and
                        expired['validity_day']==day.isoformat() and expired['previous_record_hash']==valid['record_hash'],
                        'Expired evidence was reused or had no date.')
    print('SE100_JT_RECHECK=PASS (retained receipts, no upload, calendar rollover)')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--application',type=Path,required=True)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as home:
        test(args.application.resolve(strict=True),Path(home))
