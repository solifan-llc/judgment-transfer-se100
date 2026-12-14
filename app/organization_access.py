"""Single-organization accounts, bound to a guarded local JT ledger.

No identity is accepted from a browser header. Management commands are available
to the local service owner only. Access changes and business writes are ordered
under a file lock on the existing workspace directory.
"""
from contextlib import contextmanager
import fcntl
import hmac
import os
import secrets
from pathlib import Path
import time

from flask import g, has_request_context, redirect, render_template, request, session
from werkzeug.security import check_password_hash

from core.models import JTError, digest
from storage.repository import LocalRepository
from storage.workspace_guard import StoreUnavailable, RECOVERY

REGISTRY = ('organization', 'accounts_v1')
VIEW = {'workspace_get','history_list','history_get','history_source','local_source_passages',
        'source_download','cited_video','cited_image','fresh_check_history','original_case_list',
        'original_case_result','original_case_procedure','original_case_download','run_get','run_handover'}
DIRECT_APPROVAL = {'domain_approve','teaching_approve','domain_rollback'}
METHOD = 'scrypt:32768:8:3'
SESSION_SECONDS = 8 * 3600


def denied():
    return JTError('FORBIDDEN', '登録された担当者と権限を確認してください。 / Check the assigned user and role.', 403)


@contextmanager
def management_lock(path, exclusive=False):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def instance(data):
    """A moved copy must pass administrator quarantine before it can serve users."""
    machine = Path('/etc/machine-id')
    identity = machine.read_text().strip() if machine.is_file() else ''
    return digest(['local-org-v1',identity,str(data.resolve()),data.stat().st_ino])


def checked_record(record):
    if not (isinstance(record, dict) and record.get('schema') == 1 and record.get('epoch')
            and isinstance(record.get('users'),dict) and record['users']
            and isinstance(record.get('grants'),dict)):
        raise StoreUnavailable(RECOVERY)
    return record


def current(record, token):
    if not isinstance(token,str) or not token:
        return None
    handle = digest(token)
    for uid, user in checked_record(record)['users'].items():
        if user['enabled'] and user['sessions'].get(handle, 0) > time.time():
            return uid, user
    return None


def permitted(record, stamp):
    if stamp is None:
        return record is None
    return bool(record and stamp['epoch'] == record['epoch'] and current(record, stamp['ticket']))


class AccountRepository(LocalRepository):
    """Enforce revocation at the commit point, including idempotency receipts."""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        record = self.get(*REGISTRY)
        self.managed = record is not None
        if self.managed or os.environ.get('JT_REQUIRE_ACCOUNTS') == '1':
            if checked_record(record).get('instance') != instance(self.directory):
                raise StoreUnavailable('復元先のアカウントを隔離してください。 / Run access_admin.py quarantine on the restored copy first.')

    def atomic(self, keys, callback):
        keys = list(keys)
        with management_lock(self.directory):
            def authorize(values):
                db = values[REGISTRY] if REGISTRY in keys else values.pop(REGISTRY)
                if self.managed != (db is not None):
                    raise StoreUnavailable(RECOVERY)
                if has_request_context() and hasattr(g, 'account_stamp'):
                    if not permitted(db, g.account_stamp):
                        raise denied()
                return callback(values)
            return super().atomic(keys if REGISTRY in keys else [*keys, REGISTRY], authorize)

    def workspaces_for(self, owner):
        if not self.managed:
            return super().workspaces_for(owner)
        state = self._read_state()
        record = checked_record(state['/'.join(REGISTRY)])
        out = []
        for k, item in state.items():
            if not k.startswith('workspaces/'):
                continue
            role = 'owner' if item['owner'] == owner else record['grants'].get(item['workspace_id'],{}).get(owner)
            if role in ('owner', 'viewer'):
                row = {key:item[key] for key in ('workspace_id','goal','status','created_at','version')}
                row['role'] = role
                out.append(row)
        return sorted(out, key=lambda item:item['created_at'], reverse=True)[:100]


def authenticate(repo, username, password):
    if not isinstance(password, str) or not 1 <= len(password) <= 256 or len(username) > 64:
        return None
    # Use the same password verifier for unknown accounts. Keep expensive work
    # outside the ledger transaction, then recheck the credential before issuing.
    record = checked_record(repo.get(*REGISTRY))
    selected = next(((u,d) for u,d in record['users'].items() if d['login']==username),None)
    uid, user = selected or ('', next(iter(record['users'].values())))
    if user.get('locked',0) > time.time():
        return None
    ok = check_password_hash(user['hash'], password)
    if not uid:
        return None
    def issue(values):
        db = checked_record(values[REGISTRY])
        live = db['users'].get(uid)
        now = int(time.time())
        if (not live or db['epoch'] != record['epoch'] or not live['enabled']
                or live['hash'] != user['hash'] or live.get('locked',0) > now):
            return None
        if not ok:
            live['failures'] = live.get('failures',0)+1
            if live['failures'] >= 5:
                live.update(locked=now+300, failures=0)
            return None
        ticket = secrets.token_hex(32)
        prior = digest(session.get('org_ticket',''))
        for member in db['users'].values():
            member['sessions'].pop(prior,None)
        valid = sorted((e,h) for h,e in live['sessions'].items() if e>now)
        sessions = {h:e for e,h in valid[-7:]}
        sessions[digest(ticket)] = now + SESSION_SECONDS
        live.update(sessions=sessions,locked=0,failures=0)
        return ticket
    return repo.atomic([REGISTRY], issue)


def register(app, repo):
    @app.route('/account', methods=['GET','POST'])
    def organization_login():
        if not repo.managed:
            raise JTError('NOT_FOUND','Local accounts are disabled.',404)
        record = checked_record(repo.get(*REGISTRY))
        user = current(record,session.get('org_ticket'))
        def page(error=None):
            if not session.get('account_csrf'):
                session['account_csrf'] = secrets.token_hex(32)
            return render_template('account-52.html', display=user[1]['name'] if user else None,
                                   org=record['name'], error=error, csrf=session['account_csrf'],
                                   approval=request.args.get('next')=='approval')
        if request.method == 'GET':
            return page()
        origin=request.headers.get('Origin')
        if (origin and origin.rstrip('/')!=request.host_url.rstrip('/')) or (
                request.mimetype != 'application/x-www-form-urlencoded' or (request.content_length or 0)>4096
                or not session.get('account_csrf')
                or not hmac.compare_digest(request.form.get('csrf','').encode(),session['account_csrf'].encode())):
            raise denied()
        target = '/assets/approval/index.html' if request.args.get('next')=='approval' else '/'
        if request.form.get('action')=='logout':
            handle = digest(session.get('org_ticket',''))
            def revoke(values):
                for member in checked_record(values[REGISTRY])['users'].values():
                    member['sessions'].pop(handle,None)
            repo.atomic([REGISTRY], revoke)
            session.clear()
            response = redirect('/account',303)
            response.headers['Clear-Site-Data'] = '"storage", "cache"'
            return response
        ticket = authenticate(repo,request.form.get('login','').strip(),request.form.get('password',''))
        if not ticket:
            return page('ログインできませんでした。入力内容を確認してください。 / Sign-in failed.'),401
        session.clear()
        session.update(org_ticket=ticket, sid=secrets.token_hex(24))
        return redirect(target,303)


def control(repo):
    """Invoked ahead of the legacy browser-owner and administrator paths."""
    if request.endpoint in ('health','local_readiness','organization_login'):
        return None
    if not repo.managed:
        return None
    if request.endpoint == 'static' and request.path != '/assets/approval/index.html':
        return None
    if request.headers.get('X-JT-Admin'):
        raise denied()
    db = checked_record(repo.get(*REGISTRY))
    ticket = session.get('org_ticket')
    member = current(db, ticket)
    if not member:
        if request.endpoint == 'home':
            return redirect('/account')
        if request.path == '/assets/approval/index.html':
            return redirect('/account?next=approval')
        raise JTError('ACCOUNT_REQUIRED','/account でログインしてください。 / Sign in at /account.',401)
    uid, user = member
    g.account_stamp = {'epoch':db['epoch'], 'ticket':ticket}
    g.org_name = user['name']
    g.org_user = uid
    g.org_cache = user['cache']
    g.org_grants = db['grants']
    if request.endpoint in DIRECT_APPROVAL or request.endpoint in {'history_delete','history_reset','evaluation_page'}:
        raise denied()
    return None


def constrain(ctx):
    if not hasattr(g,'org_user'):
        return
    ctx.update(owner=g.org_user, account=g.org_user, display=g.org_name, admin=False,
               account_generation=g.org_cache,
               operation=digest([g.org_cache,ctx['operation']]))
    if request.method in ('GET','HEAD') and request.endpoint in VIEW:
        ctx['readable'] = {wid for wid, grants in g.org_grants.items() if grants.get(g.org_user)=='viewer'}


def guard_response(repo,response):
    if hasattr(g,'account_stamp') and response.status_code < 400:
        if not permitted(repo.get(*REGISTRY),g.account_stamp):
            response.close()
            from flask import jsonify
            response=jsonify(error={'code':'ACCESS_CHANGED','message':'権限を再確認してください。 / Recheck your access.'})
            response.status_code=403
    if request.endpoint == 'organization_login' or request.path=='/assets/approval/index.html':
        response.headers['Cache-Control']='no-store'
    return response


def approval_scope(repo, ws, ctx, approver):
    if not ctx.get('account'):
        return None
    record = checked_record(repo.get(*REGISTRY))
    roles = record['grants'].get(ws['workspace_id'],{})
    users = record['users']
    eligible = [uid for uid,role in roles.items() if role=='approver' and uid!=ws['owner']
                and uid in users and users[uid]['enabled'] and users[uid]['name']==approver]
    if len(eligible)!=1 or ctx['account']!=ws['owner']:
        raise denied()
    signer=eligible[0]
    return {'reviewer_id':ws['owner'],'approver_id':signer,
            'reviewer_generation':users[ws['owner']]['revision'],
            'signer_generation':users[signer]['revision'],
            'role_revision':record['revisions'][ws['workspace_id']]}


def check_approval(repo, ws, doc):
    if not getattr(repo,'managed',False):
        return
    scope = doc.get('organization')
    if not scope or not has_request_context() or scope['approver_id']!=getattr(g,'org_user',None):
        raise denied()
    expected=approval_scope(repo,ws,{'account':ws['owner']},doc['approver_name'])
    record=checked_record(repo.get(*REGISTRY))
    if expected!=scope or not record['users'][ws['owner']]['enabled']:
        raise denied()
