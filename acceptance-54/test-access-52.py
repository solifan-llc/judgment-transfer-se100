"""Organization mode on a new isolated JT ledger, using the ordinary application API."""
import argparse
import os
import re
import runpy
import secrets
import sys
import tempfile
from pathlib import Path

def expect(actual,expected):
    if actual!=expected:
        raise RuntimeError('Organization gate: '+repr(actual)[:220]+' != '+repr(expected)[:150])


def run(root,tmp):
    for k in list(os.environ):
        if k.startswith('JT_'):
            del os.environ[k]
    data=tmp/'data'
    os.environ.update(JT_MODE='LOCAL_OV',JT_DATA=str(data),JT_STORE='local',JT_BUCKET='')
    sys.path.insert(0,str(root/'app'))
    from storage.workspace_guard import enroll
    from storage.repository import LocalRepository
    from storage.workspace_backup import create,restore
    from access_admin import act,roster
    from organization_access import REGISTRY
    from core.models import JTError
    enroll(data,'init')
    admin=LocalRepository(data)
    password=secrets.token_hex(20)
    act(admin,'init','owner','確認担当','受入試験',password=password)
    for login,name in [('signer','承認担当'),('other','後任担当者')]:
        act(admin,'add',login,name,password=password)
    from main import create_app
    app=create_app(testing=True)
    repo=app.extensions['jt'].repo
    helper=runpy.run_path(str(Path(__file__).with_name('verify-original-cases-51.py')))
    def transport(method,url,headers,body):
        with app.test_client(use_cookies=False) as c:
            r=c.open(url,method=method,headers=headers,data=body)
            return r.status_code,list(r.headers.items()),r.data
    def user(name):
        from http.cookies import SimpleCookie
        cookies=SimpleCookie()
        c=app.test_client()
        page=c.get('/account')
        csrf=re.search(rb'name="csrf" value="([a-f0-9]{64})"',page.data).group(1).decode()
        response=c.post('/account',data={'csrf':csrf,'login':name,'password':password})
        expect(response.status_code,303)
        for raw in response.headers.getlist('Set-Cookie'):
            cookies.load(raw)
        return helper['Client'](transport,cookies)
    guest=app.test_client()
    expect(guest.get('/').status_code,302)
    expect(guest.get('/api/v1/health').get_json()['organization_mode'],True)
    expect(guest.get('/api/v1/session').status_code,401)
    expect(guest.get('/api/v1/workspaces',headers={'X-JT-Admin':'test'}).status_code,403)
    expect(guest.post('/account',data={'login':'owner','password':password}).status_code,403)
    owner,second,signer,other=map(user,('owner','owner','signer','other'))
    path='/workspaces'
    wid=owner.post(path,{'goal':helper['WID_GOAL']})['workspace_id']
    url=path+'/'+wid
    expect(second.get(url)['approval_process'],'review_then_approve')
    other.get(url,status=404)
    act(admin,'assign','signer',workspace=wid,role='approver')
    act(admin,'assign','other',workspace=wid,role='viewer')
    expect(other.get(url)['workspace_id'],wid)
    other.upload('/sources',{'workspace_id':wid},{'file':('test.txt',b'test','text/plain')},status=404)
    owner.post('/domains/approve',{},status=403)
    signer.get(url,status=404)
    issued=[]
    class Preview:
        def post(self,path,body):
            issued.append(body)
    source=helper['approval'](owner,Preview(),wid)
    old=issued[0]
    original=url+'/sources/'+source['source_id']
    expect(other.get(original,raw=True),helper['POLICY'].encode())
    for actor in (second,other):
        actor.post('/approval-requests/preview',old,status=403)
        actor.post('/approval-requests/confirm',old,status=403)
    signer.post('/approval-requests/preview',old)
    act(admin,'revoke','signer',workspace=wid)
    signer.post('/approval-requests/confirm',old,status=403)
    act(admin,'assign','signer',workspace=wid,role='approver')
    signer.post('/approval-requests/confirm',old,status=403)
    body={'kind':'workflow','target':owner.get(url)['draft']['draft_id'],'base_version':-1,
          'reviewer_name':'確認担当','approver_name':'承認担当'}
    link=owner.post(url+'/approval-requests',body)
    signed=signer.post('/approval-requests/confirm',{**link,'reviewer_name':'承認担当','confirmed':True})
    record_url='/history/'+signed['record_id']
    record=owner.get(record_url)
    expect(record['reviewer_name'],'承認担当')
    if record['account_id']==record['task_owner_review']['account_id']:
        raise RuntimeError('Owner signed own approval')
    expect(other.get(record_url),record)
    act(admin,'revoke','other',workspace=wid)
    other.get(original,raw=True,status=404)
    other.get(record_url,status=404)
    print('PASS 組織ログイン、指定者のみの承認、別ブラウザー自己承認・再割当後の旧依頼・閲覧権限失効を確認',flush=True)

    # Exercise the actual review queue admission path, deliberately hold delivery.
    jobs=app.extensions['jt_review_jobs']
    jobs.dispatcher.enqueue=lambda jid:None
    job=owner.post('/requirements/review-jobs',{'workspace_id':wid},status=202)
    old_api='/requirements/review-jobs/'+job['job_id']
    oldop='cache-key-20261201'
    extra=owner.upload('/sources',{'workspace_id':wid},{'file':('more.txt',b'replay','text/plain')},key=oldop)
    act(admin,'transfer','other',workspace=wid)
    expect(jobs.dispatch(job['job_id']),204)
    expect(repo.get('review_jobs',job['job_id'])['status'],'stale')
    owner.get(old_api,status=404)
    owner.get(url,status=404)
    owner.get(record_url,status=404)
    owner.upload('/sources',{'workspace_id':wid},{'file':('more.txt',b'replay','text/plain')},key=oldop,status=404)
    expect(other.get(record_url),record)
    expect(other.get(original,raw=True),helper['POLICY'].encode())
    expect(other.get(url+'/sources/'+extra['source_id'],raw=True),b'replay')
    expect(roster(admin)['workspaces'][0]['owner'],'other')
    print('PASS 担当交代で未実行の資料整理を失効、旧担当者の再送を拒否、後任担当者が履歴と原本を照合',flush=True)
    from flask import g
    with app.test_request_context('/'):
        ticket=app.session_interface.get_signing_serializer(app).loads(
            other.cookies['jt_se100_workspace'].value)['org_ticket']
        g.account_stamp={'epoch':repo.get(*REGISTRY)['epoch'],'ticket':ticket}
        act(admin,'disable','other')
        try:
            repo.put('safety','forbidden',{'changed':True})
        except JTError as exc:
            expect(exc.status,403)
        else:
            raise RuntimeError('Revoked account committed a pending write.')
    expect(repo.get('safety','forbidden'),None)
    other.get(url,status=401)
    act(admin,'enable','other')
    other.get(url,status=401)
    fresh=user('other')
    expect(fresh.get(record_url),record)
    archive=tmp/'account.zip'
    create(data,archive,(root/'VERSION').read_text().strip())
    target=tmp/'restored'
    restore(archive,target)
    rebuilt=LocalRepository(target)
    from organization_access import AccountRepository
    from storage.workspace_guard import StoreUnavailable
    try:
        AccountRepository(target)
    except StoreUnavailable:
        pass
    else:
        raise RuntimeError('Restored session remained valid.')
    act(rebuilt,'quarantine')
    expect(AccountRepository(target).managed,True)
    try:
        act(rebuilt,'enable','owner')
    except ValueError:
        pass
    else:
        raise RuntimeError('A restored password remained valid.')
    if any(u['enabled'] or u['sessions'] for u in rebuilt.get(*REGISTRY)['users'].values()):
        raise RuntimeError('Restored identities should be locked')
    act(admin,'rotate')
    fresh.get(url,status=401)
    print('SE100_JT_ORGANIZATION_ACCESS=PASS',flush=True)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--application',type=Path,required=True)
    args=p.parse_args()
    with tempfile.TemporaryDirectory(prefix='jt-org-52-') as tmp:
        run(args.application.resolve(),Path(tmp).resolve())
