"""Local service-owner administration. Never accepts a password argument."""
import argparse
import datetime as dt
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import sys
import warnings

from organization_access import REGISTRY, METHOD, checked_record, management_lock, instance
from storage.repository import LocalRepository
from storage.workspace_guard import WorkspaceGuard
from werkzeug.security import generate_password_hash


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def text(value):
    return (isinstance(value,str) and 0 < len(value) <= 80 and value==value.strip()
            and all(c.isprintable() or c=='　' for c in value))


def roster(repo):
    state = repo._read_state()
    registry=state.get('/'.join(REGISTRY)) or {}
    accounts = registry.get('users',{})
    def username(uid):
        return accounts.get(uid,{}).get('login','UNASSIGNED')
    return {'organization':registry.get('name'),
            'users':[{k:u[k] for k in ('login','name','enabled')} for u in accounts.values()],
            'workspaces':[{'id':row['workspace_id'],'goal':row['goal'][:80],
                           'owner':username(row['owner']),
                           'roles':{username(uid):v for uid,v in registry.get('grants',{}).get(row['workspace_id'],{}).items()}}
                          for k,row in state.items() if k.startswith('workspaces/')]}


def act(repo, action, login=None, name=None, organization=None, workspace=None, password=None, role=None):
    if action in ('init','add','password'):
        require(isinstance(password,str) and 14<=len(password)<=256, 'パスワードは14〜256文字で指定します。')
        secret=generate_password_hash(password,method=METHOD)
    require(action in ('init','add','disable','enable','password','assign','revoke','transfer','rotate','quarantine'),
            'Unknown action')
    if action not in ('rotate','quarantine'):
        require(login is not None and re.fullmatch('[a-z][a-z0-9._-]{1,63}',login),'利用者IDは半角英小文字で始まる2〜64文字です。')
    if action in ('init','add'):
        require(text(name),'登録名を確認してください。')
    if action=='init':
        require(text(organization),'組織名を確認してください。')
    if action in ('assign','revoke','transfer'):
        require(isinstance(workspace,str) and re.fullmatch(r'ws_[a-f0-9]{32}',workspace),'業務IDを確認してください。')
    if action=='assign':
        require(role in ('viewer','approver'),'役割を確認してください。')
    def stamp():
        return secrets.token_hex(16)
    # Block only mutations, never the model or user input. All local app writers
    # take the shared side of this lock before entering their short transaction.
    with management_lock(repo.directory,exclusive=True):
        state = repo._read_state()
        active = {tuple(k.split('/',1)) for k,v in state.items()
                  if k.startswith(('review_jobs/','draft_jobs/','case_drafts/'))
                  and str(v.get('status','')).lower() in ('running','queued','retrying','storing','reading')}
        workspaces = {('workspaces',k.split('/',1)[1]) for k in state if k.startswith('workspaces/')}
        at=dt.datetime.now(dt.timezone.utc).isoformat()
        def change(values):
            db=values[REGISTRY]
            if action=='init':
                require(db is None and not active, '既に登録済み、または未完了の処理があります。')
                db=values[REGISTRY]={'schema':1,'instance':instance(repo.directory),'name':organization,'epoch':stamp(),'users':{},
                                     'grants':{},'revisions':{},'events':[]}
            else:
                require(db is not None,'組織アカウントが未設定です。')
                checked_record(db)
                if action!='quarantine':
                    require(db.get('instance')==instance(repo.directory),'復元先のアカウントを先に隔離してください。')
            users=db['users']
            uid=next((u for u,d in users.items() if d['login']==login),None)
            revoked=set()
            former=None
            if action in ('init','add'):
                require(not uid and all(v['name']!=name for v in users.values()),'同じIDまたは登録名があります。')
                uid='org_'+stamp()
                users[uid]={'login':login,'name':name,'enabled':True,'hash':secret,
                            'revision':stamp(),'cache':stamp(),'sessions':{}}
            elif action in ('rotate','quarantine'):
                revoked={key[1] for key in workspaces}
                for user in users.values():
                    user.update(sessions={},revision=stamp(),cache=stamp())
                    if action=='quarantine':
                        user.update(enabled=False,reset_required=True)
                if action=='quarantine':
                    db.update(grants={},revisions={},instance=instance(repo.directory))
            else:
                require(uid is not None,'登録されていないIDです。')
                user=users[uid]
                if action in ('disable','enable','password'):
                    if action=='password':
                        user['hash']=secret
                        user.pop('reset_required',None)
                    else:
                        require(action!='enable' or not user.get('reset_required'),'パスワードを再設定してください。')
                        user['enabled']=action=='enable'
                    user.update(sessions={}, revision=stamp(), cache=stamp(),locked=0,failures=0)
                    for key in workspaces:
                        w=values[key]
                        if w['owner']==uid:
                            revoked.add(key[1])
                        if uid in db['grants'].get(key[1],{}):
                            w.pop('pending_approval_id',None)
                            if action=='disable':
                                db['grants'][key[1]].pop(uid)
                                db['revisions'][key[1]]=stamp()
                else:
                    ws=values.get(('workspaces',workspace))
                    require(ws and not ws['owner'].startswith('admin:'),'業務IDまたは対象範囲を確認してください。')
                    require(user['enabled'] or action=='revoke','無効なIDです。')
                    require(ws['owner']!=uid,'担当者本人の兼任はできません。')
                    grants=db['grants'].setdefault(workspace,{})
                    if action=='transfer':
                        former=ws['owner']
                        if former in users:
                            users[former]['cache']=stamp()
                        ws.update(owner=uid,approval_process='review_then_approve')
                        ws.pop('review_job_id',None)
                        ws.pop('draft_job_id',None)
                        db['grants'][workspace]={}
                        revoked.add(workspace)
                        user['cache']=stamp()
                    elif action=='assign':
                        grants[uid]=role
                    elif action=='revoke':
                        require(uid in grants,'この割当は存在しません。')
                        grants.pop(uid)
                    ws.pop('pending_approval_id',None)
                    db['revisions'][workspace]=stamp()
            # Existing jobs carry a lease; clearing it makes a result from an
            # already-running inference ineligible for commit on its return.
            for wid in revoked:
                values['workspaces',wid].pop('pending_approval_id',None)
            stopped=0
            for key in active:
                job=values[key]
                if job['workspace_id'] not in revoked:
                    continue
                if key[0]=='case_drafts':
                    job.update(status='READ_FAILED',error_code='ACCESS_CHANGED')
                else:
                    job.update(status='stale',error={'code':'STALE','status':409,'retryable':False,
                                                    'message':'Account or assignment changed.'},updated_at=at)
                for field in ('lease','until','model_checkpoint','read_after','read_owner','read_until'):
                    job.pop(field,None)
                stopped+=1
            db['epoch']=stamp()
            event={'at':at,'operator_uid':os.getuid(),'action':action,'login':login,
                   'workspace':workspace,'role':role,'stopped_jobs':stopped}
            if former:
                event['previous_owner']=users.get(former,{}).get('login','UNASSIGNED')
            db['events'].append(event)
            return event
        return repo.atomic([REGISTRY,*active,*workspaces],change)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data',required=True,type=Path)
    actions=parser.add_subparsers(dest='action',required=True)
    for action in ('init','add','password','enable','disable','assign','revoke','transfer','list','events','rotate','quarantine'):
        p=actions.add_parser(action)
        if action not in ('list','events','rotate','quarantine'):
            p.add_argument('login')
        if action in ('init','add'):
            p.add_argument('name')
        if action=='init':
            p.add_argument('organization')
        if action in ('assign','revoke','transfer'):
            p.add_argument('workspace')
        if action=='assign':
            p.add_argument('role',choices=('approver','viewer'))
    opt=vars(parser.parse_args())
    data=opt.pop('data')
    try:
        require(data.is_absolute() and data.resolve(strict=True)==data and data.stat().st_uid==os.getuid(),
                'サービス所有者として正規の絶対パスを指定してください。')
        repo=LocalRepository(data,guard=WorkspaceGuard(data))
        if opt['action']=='list':
            result=roster(repo)
        elif opt['action']=='events':
            result=checked_record(repo.get(*REGISTRY))['events']
        else:
            if opt['action'] in ('init','add','password'):
                warnings.simplefilter('error', getpass.GetPassWarning)
                password=getpass.getpass('Password: ')
                require(password==getpass.getpass('Confirm: '),'入力が一致しません。')
                opt['password']=password
            result=act(repo,**opt)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    except (ValueError,OSError,getpass.GetPassWarning) as e:
        parser.exit(1,str(e)+'\n')


if __name__=='__main__':
    os.umask(0o077)
    main()
