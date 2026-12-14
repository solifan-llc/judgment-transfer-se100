"""Exercise the product boundaries on an isolated test workspace."""
import argparse
from errno import ENOSPC
from http.cookies import SimpleCookie
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from uuid import uuid4


POLICY = '検査記録がある場合は「引渡に回す」。それ以外は「人の確認待ち」。'


def require(condition, error):
    if not condition:
        raise RuntimeError(error)


def workflow(source):
    ref = {'source_id':source['source_id'], 'version_hash':source['version_hash'],
           'locator':'line:1', 'quote':POLICY}
    field = {'field_id':'inspected', 'type':'boolean', 'label':'検査記録',
             'description':'対象案件に検査記録があるか', 'required':True}
    actions = [{'action_id':key, 'label':title, 'description':title, 'terminal':True,
                'effects':[], 'disposition':disposition} for key, title, disposition in (
                    ('handoff', '引渡に回す', 'PROPOSE'), ('hold', '人の確認待ち', 'HOLD'))]
    rule = {'rule_id':'checked', 'priority':1, 'statement':POLICY, 'action_id':'handoff',
            'when':{'all':[{'field_id':'inspected','operator':'exists','value':True},
                            {'field_id':'inspected','operator':'eq','value':True}], 'any':[]},
            'source_refs':[ref], 'approved_by':None}
    return {'schema_version':'1.0', 'domain_id':'verified_delivery', 'version':0, 'title':'検査記録の確認',
            'goal':'対象案件の検査を確認', 'input_fields':[field],
            'state_fields':[{'field_id':'phase', 'type':'string', 'label':'確認の状態',
                             'description':'検査の状態', 'required':False}], 'actions':actions,
            'rules':[rule], 'default_action_id':'hold', 'source_hashes':{source['source_id']:source['version_hash']}}


def request_body(approval):
    return {'request_id':approval['request_id'], 'token':approval['token'], 'reviewer_name':'検証責任者', 'confirmed':True}


def test_flow(owner, signer, count=1):
    wid = owner('/workspaces', body={'goal':'【更新検証】検査記録の確認', 'approval_process':'review_then_approve'})['workspace_id']
    source = owner('/sources', file=(wid, '検査手順_初版.txt', POLICY.encode()))
    body = workflow(source)
    bad = workflow(source)
    bad['rules'][0]['source_refs'][0]['quote'] = ''
    blocked = owner('/domains/draft', body={'workspace_id':wid, 'domain':bad}, status=400)
    require(blocked['error']['code'] == 'INVALID_INPUT', 'An empty textual citation was accepted.')
    draft = owner('/domains/draft', body={'workspace_id':wid,'domain':body})
    def issue(draft_id):
        return owner(f'/workspaces/{wid}/approval-requests', body={'kind':'workflow','target':draft_id,
                     'base_version':-1,'reviewer_name':'検証担当','approver_name':'検証責任者'})
    old = issue(draft['draft_id'])
    owner('/sources', file=(wid, '検査手順_確認版.txt', POLICY.encode(), source['source_id']))
    bad_link = signer('/approval-requests/preview', body=old,status=409)
    require(bad_link['error']['code']=='STALE', 'The former approval link survived same-byte source replacement.')
    bad_link = signer('/approval-requests/confirm', body=request_body(old),status=409)
    require(bad_link['error']['code']=='STALE', 'The stale link could commit an approval.')
    new = owner('/domains/draft', body={'workspace_id':wid,'domain':body})
    linked = issue(new['draft_id'])
    preview = signer('/approval-requests/preview', body=linked)
    require(preview['sources'][source['source_id']]=='検査手順_確認版.txt', 'Approval preview did not show current originals.')
    receipt = signer('/approval-requests/confirm', body=request_body(linked))
    again = signer('/approval-requests/confirm', body=request_body(linked))
    require(again==receipt and receipt['version']==0, 'Approval was not replayed idempotently.')
    case = {'case_id':'tested_case','domain_id':'verified_delivery','split':'dev','stratum':'normal',
            'facts':{'inspected':True}, 'initial_state':{'phase':None}, 'raw_text':'検査記録あり'}
    cases = [{**case, 'case_id':'tested_case_' + str(index + 1)} for index in range(count)]
    owner('/cases/import', body={'workspace_id':wid,'cases':cases,'reviewer_name':'検証担当'})
    run = owner('/runs', body={'workspace_id':wid,'approved_version':0,'arm':'C_JT_RULES','split':'dev',
                             'repeats':1,'case_ids':[item['case_id'] for item in cases],
                             'reviewer_name':'検証担当'})['run_id']
    receipts = []
    for _ in cases:
        step = owner(f'/runs/{run}/step',body={})
        require(step['receipt']['action_id']=='handoff' and step['terminal'], 'The approved conditions did not execute.')
        receipts.append(step['receipt'])
    require(len({row['receipt_id'] for row in receipts}) == count, 'A result receipt was duplicated.')
    finalized = owner('/history/fix',body={'run_id':run,'reviewer_name':'検証担当'})
    require(finalized['snapshot']['receipts'] == receipts, 'The result did not preserve all issued receipts.')
    original_path = f'/history/{receipt["record_id"]}/sources/{source["source_id"]}'
    require(owner(original_path, raw=True) == POLICY.encode(), 'The approved original was not returned unchanged.')
    print(f'PASS 差し替えで旧承認を失効させ、別セッションの承認・{count}件のルール実行・証跡と原本の再表示を確認', flush=True)
    return wid, source, run, receipts[0], original_path, finalized['record_id']


def multipart(file):
    wid, name, raw, *sid = file
    boundary = uuid4().hex
    fields = {'workspace_id':wid, **({'source_id':sid[0]} if sid else {})}
    prefix = ''.join(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
                     for key,value in fields.items())
    prefix += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
               f'filename="{name}"\r\nContent-Type: text/plain\r\n\r\n')
    return prefix.encode() + raw + f'\r\n--{boundary}--\r\n'.encode(), 'multipart/form-data; boundary=' + boundary


def live_client(socket, cookies=None):
    from device_acceptance import LocalConnection
    cookies = cookies if cookies is not None else SimpleCookie()
    csrf = None
    def request(path, *, body=None, file=None, status=200, raw=False, key=None):
        headers = {'Cookie':'; '.join(f'{name}={value.value}' for name,value in cookies.items()),'X-JT-Language':'ja'}
        data = None
        if file is not None:
            data, headers['Content-Type'] = multipart(file)
        elif body is not None:
            data, headers['Content-Type'] = json.dumps(body,ensure_ascii=False).encode(), 'application/json'
        if data is not None:
            headers.update({'Idempotency-Key':key or uuid4().hex,'X-CSRF-Token':csrf})
        connection = LocalConnection(socket, timeout=20)
        try:
            connection.request('GET' if data is None else 'POST', '/api/v1'+path, data, headers)
            reply = connection.getresponse()
            content = reply.read()
            require(reply.status == status, f'{path}: expected HTTP {status}, got {reply.status}')
            for key,value in reply.getheaders():
                if key.lower() == 'set-cookie':
                    cookies.load(value)
            return content if raw else json.loads(content)
        finally:
            connection.close()
    csrf = request('/session')['csrf']
    return request


def local_client(client):
    csrf = client.get('/api/v1/session').get_json()['csrf']
    def request(path, *, body=None, file=None, status=200, raw=False, key=None):
        headers={'X-CSRF-Token':csrf,'Idempotency-Key':key or uuid4().hex,'X-JT-Language':'ja'}
        if file is not None:
            wid,name,contents,*sid = file
            data = {'workspace_id':wid,'file':(BytesIO(contents),name),**({'source_id':sid[0]} if sid else {})}
            reply = client.post('/api/v1'+path,data=data,headers=headers)
        elif body is not None:
            reply = client.post('/api/v1'+path,json=body,headers=headers)
        else:
            reply = client.get('/api/v1'+path,headers=headers)
        require(reply.status_code == status, f'{path}: expected HTTP {status}, got {reply.status_code} {reply.get_json(silent=True)}')
        return reply.data if raw else reply.get_json()
    return request


def local(app_path):
    from unittest.mock import Mock, patch

    sys.path.insert(0,str((app_path/'app').resolve()))
    with tempfile.TemporaryDirectory(prefix='jt-product-verification-') as directory:
        temp = Path(directory)
        data = temp/'data'
        os.environ.update(JT_DATA=str(data),JT_MODE='LOCAL_OV',JT_STORE='local',JT_BUCKET='')
        os.environ.pop('JT_SESSION_SECRET',None)
        from storage.workspace_guard import enroll
        enroll(data, 'init')
        import config
        from adapters.local_ov import OpenVINOAdapter
        from main import create_app
        from release_integrity import MANIFEST, verify_runtime
        from core.models import digest
        from storage.repository import Blobs, DELETE, LocalRepository

        def create():
            repo, blobs = LocalRepository(config.DATA), Blobs(config.DATA)
            return create_app(repo,OpenVINOAdapter(repo,blobs,Mock()),blobs,testing=True)

        app = create()
        service = app.extensions['jt']
        repo = service.repo
        client = app.test_client()
        owner = local_client(client)
        wid, source, run, receipt, original_path, finalized = test_flow(owner, local_client(app.test_client()))
        owner_id = repo.get('workspaces',wid)['owner']
        with patch.object(repo,'_read_state',wraps=repo._read_state) as reads:
            service.run_view(run,{'owner':owner_id},export=True)
            require(reads.call_count==1,'The results screen mixes repository reads from different snapshots.')

        # Restore the stopped service's documented data directory backup into an empty location.
        restored = temp/'restored'
        shutil.copytree(data,restored)
        enroll(restored, 'adopt')
        with patch.object(config,'DATA',restored):
            reopened = create().test_client()
            cookie = client.get_cookie('jt_se100_workspace')
            reopened.set_cookie(cookie.key,cookie.value)
            restored_api = local_client(reopened)
            require(restored_api(original_path,raw=True)==POLICY.encode() and
                    restored_api('/history/'+finalized)['snapshot']['receipts']==[receipt],
                    'The original or result was lost when reopened from the backup data.')
        print('PASS 1スナップショットで結果表示、別の保存先へ復元して既存セッションと承認原本・証跡を再表示',flush=True)

        path = data/'blobs'/source['blob_id']
        path.write_bytes(POLICY.encode()+b'\nSimulated storage damage')
        unavailable = owner(original_path,status=503)
        require(unavailable['error']['code']=='ORIGINAL_INTEGRITY','Archive delivered modified bytes.')
        unavailable = owner(f'/workspaces/{wid}/sources/{source["source_id"]}',status=503)
        require(unavailable['error']['code']=='ORIGINAL_INTEGRITY','Workspace delivered modified bytes.')
        path.unlink()
        require(owner(original_path,status=503)['error']['code']=='ORIGINAL_UNAVAILABLE','The missing original was misclassified.')
        path.write_bytes(POLICY.encode())

        key = ('receipts',receipt['receipt_id'])
        def omit(values): values[key] = DELETE
        repo.atomic([key],omit)
        before = owner(f'/workspaces/{wid}/history')['records']
        blocked = owner('/history/fix',body={'run_id':run,'reviewer_name':'検証担当'},status=409)
        require(blocked['error']['code']=='RESULT_EVIDENCE_INCOMPLETE' and
                owner(f'/workspaces/{wid}/history')['records']==before,
                'A result with missing evidence entered the finalized history.')
        record = repo.get('history',finalized)
        repo.put('history',finalized,{**record,'memo':'書き込み後の破損を模したテスト'})
        require(owner('/history/'+finalized,status=409)['error']['code']=='RECORD_INTEGRITY',
                'A changed finalized record was shown as verified.')

        names = set(data.iterdir())
        original_state = repo.path.read_bytes()
        def failed_save(state, output, **kwargs):
            output.write('{')
            raise OSError(ENOSPC,'Simulated storage failure')
        with patch('storage.repository.json.dump',side_effect=failed_save):
            try:
                repo.put('test','interrupted',{'value':1})
            except OSError as error:
                require(error.errno==ENOSPC,'Unexpected write error.')
            else:
                raise RuntimeError('The failed write reported success.')
        require(repo.path.read_bytes()==original_state and set(data.iterdir())==names,'The failed write damaged or left files in saved state.')
        with patch('storage.repository.write_file') as writes:
            repo.atomic([('workspaces',wid)],lambda values:values[('workspaces',wid)])
            require(not writes.called,'A read transaction rewrote the workspace file.')
        print('PASS 原本の不一致・欠損と未完備の証跡を拒否、書込み失敗時に旧記録を保持',flush=True)

        old = 'rj_'+uuid4().hex+'00000000'
        source_hashes = {source['source_id']:source['version_hash']}
        repo.put('review_jobs',old,{'job_id':old,'workspace_id':wid,'owner':owner_id,'status':'running',
                                   'revision':'stored-previous-build','source_hashes':source_hashes,'until':time.time()+170})
        require(owner('/requirements/review-jobs/'+old)['status']=='stale',
                'An old release left a review running indefinitely.')
        print('PASS 更新前に中断した整理を再整理が必要な状態に戻す',flush=True)
        enroll(temp/'batch', 'init')
        with patch.object(config,'DATA',temp/'batch'):
            batch = create()
            test_flow(local_client(batch.test_client()),local_client(batch.test_client()),count=100)
        runtime = temp/'runtime'
        (runtime/'app').mkdir(parents=True)
        module = runtime/'app/module.py'
        module.write_bytes(b'value = 1\n')
        manifest = f'{digest(module.read_bytes())}  app/module.py\n'.encode()
        (runtime/MANIFEST).write_bytes(manifest)
        verify_runtime(runtime,digest(manifest))
        module.write_bytes(b'value = 2\n')
        try:
            verify_runtime(runtime,digest(manifest))
        except RuntimeError:
            print('PASS 起動時に配布ファイルを全照合し、実行ファイルが異なる場合に停止する',flush=True)
        else:
            raise RuntimeError('A changed executable was accepted by startup verification.')
        print('SE100_JT_PRODUCT_REGRESSION=PASS',flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--application',type=Path,required=True)
    parser.add_argument('--socket',type=Path)
    args = parser.parse_args()
    if args.socket:
        owner, signer = live_client(args.socket), live_client(args.socket)
        health = owner('/health')
        require((health['status'],health['mode'],health['package_version'])==('ok','LOCAL_OV','1.0.98-se100.54'),
                'The target device version is different.')
        ready = owner('/readiness')
        require(ready['status']=='ready' and ready['checks']['storage'] and ready['checks']['model_files'],
                'Local persistence or on-device inference is unavailable.')
        test_flow(owner,signer)
        print('SE100_JT_PRODUCT_ACCEPTANCE=PASS',flush=True)
    else:
        local(args.application)


if __name__ == '__main__':
    main()
