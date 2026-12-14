"""Check concurrent writes through normal SE100 endpoints and rehearse a data restore."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier, Event, current_thread
import time
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

spec = spec_from_file_location('product_acceptance', Path(__file__).with_name('verify-product-51.py'))
product = module_from_spec(spec)
spec.loader.exec_module(product)
require = product.require


def entrypoints(owner):
    for name in ('invoice_routing', 'support_triage'):
        key = uuid4().hex
        trial = owner('/workspaces', body={'sample':name}, key=key)
        require(trial['status'] == 'DRAFT' and trial['draft'] and trial['case_ids']
                and len(trial['sources']) == 1, f'Starter is incomplete: {name}')
        again = owner('/workspaces', body={'sample':name}, key=key)
        require(again == trial, 'Reopening the same starter changed the saved workspace.')
    demo = owner('/demo/domestic-expense/workspace', body={})
    wid = demo['workspace_id']
    summary = owner(f'/workspaces/{wid}')
    require(len(summary['sources']) == 1 and owner('/demo/domestic-expense/workspace', body={}) == demo,
            'The domestic demo did not register its original exactly once.')
    bad = owner('/sources', file=(wid, '確認.txt', b'checked', 'src_unknown'), status=404)
    require(bad['error']['code'] == 'NOT_FOUND', 'A public replacement can create an unknown original.')


def draft_trial(owner, title):
    wid = owner('/workspaces', body={'goal':title, 'approval_process':'review_then_approve'})['workspace_id']
    source = owner('/sources', file=(wid, '検査手順.txt', product.POLICY.encode()))
    draft = owner('/domains/draft', body={'workspace_id':wid, 'domain':product.workflow(source)})
    link = owner(f'/workspaces/{wid}/approval-requests', body={'kind':'workflow', 'target':draft['draft_id'],
                 'base_version':-1, 'reviewer_name':'検証担当', 'approver_name':'検証責任者'})
    return wid, source, product.request_body(link)


def trial_request(owner, wid, count):
    cases = [{'case_id':f'checked_{n:03d}', 'domain_id':'verified_delivery', 'split':'dev', 'stratum':'normal',
              'facts':{'inspected':n % 2 == 0}, 'initial_state':{'phase':None}, 'raw_text':'検査の有無を照合'}
             for n in range(count)]
    owner('/cases/import', body={'workspace_id':wid, 'cases':cases, 'reviewer_name':'検証担当'})
    return {'workspace_id':wid, 'approved_version':0, 'arm':'C_JT_RULES', 'split':'dev', 'repeats':1,
            'case_ids':[case['case_id'] for case in cases], 'reviewer_name':'検証担当'}


def lane(owner, signer, title, count):
    wid, source, approval = draft_trial(owner, title)
    receipt = signer('/approval-requests/confirm', body=approval)
    require(signer('/approval-requests/confirm', body=approval) == receipt, 'Approval was duplicated.')
    body = trial_request(owner, wid, count)
    key = uuid4().hex
    launched = owner('/runs', body=body, key=key)
    run = launched['run_id']
    receipts = []
    for n in range(count):
        result = owner(f'/runs/{run}/step', body={})
        expected = 'handoff' if n % 2 == 0 else 'hold'
        require(result.get('terminal') and result['receipt']['action_id'] == expected, 'The wrong condition ran.')
        receipts.append(result['receipt'])
    require(owner('/runs', body=body, key=key) == launched, 'Replaying the start changed its response.')
    conflict = owner('/runs', body={**body, 'memo':'別の試行'}, key=key, status=409)
    require(conflict['error']['code'] == 'IDEMPOTENCY_CONFLICT', 'A reused key launched a different trial.')
    final_body = {'run_id':run, 'reviewer_name':'検証担当'}
    fix_key = uuid4().hex
    saved = owner('/history/fix', body=final_body, key=fix_key)
    require(owner('/history/fix', body=final_body, key=fix_key) == saved, 'Finalization did not replay.')
    require(saved['snapshot']['receipts'] == receipts, 'The case receipts changed during finalization.')
    summary_path = f'/workspaces/{wid}'
    require(owner(summary_path)['run_ids'] == [run], 'The trial appeared more than once.')
    signer(summary_path, status=404)
    signer(f'/history/{saved["record_id"]}', status=404)
    return wid, source, receipt, saved, receipts


def live(socket, lanes=2, count=2, soak_seconds=0):
    entrypoints(product.live_client(socket))
    start = Barrier(lanes)
    def check(index):
        jar = SimpleCookie()
        owner = product.live_client(socket, jar)
        signer = product.live_client(socket)
        start.wait(timeout=12)
        result = lane(owner, signer, f'【更新検証】検査の確認 {index + 1}', count)
        return jar, result
    with ThreadPoolExecutor(max_workers=lanes) as pool:
        results = list(pool.map(check, range(lanes)))
        receipts = [receipt['receipt_id'] for _, result in results for receipt in result[-1]]
        require(len(receipts) == len(set(receipts)) == lanes * count, 'Missing or repeated decision receipt.')
        if soak_seconds:
            deadline = time.monotonic() + soak_seconds
            def read_saved(item):
                jar, (_, source, approval, saved, _) = item
                owner = product.live_client(socket, jar)
                reads = 0
                while time.monotonic() < deadline:
                    require(owner(f'/history/{saved["record_id"]}') == saved, 'A saved result changed.')
                    path = f'/history/{approval["record_id"]}/sources/{source["source_id"]}'
                    require(owner(path, raw=True) == product.POLICY.encode(), 'An approved original changed.')
                    reads += 2
                    time.sleep(0.5)
                return reads
            reads = sum(pool.map(read_saved, results))
            print(f'PASS {soak_seconds}秒の並行再表示、証跡と原本の照合 {reads}回', flush=True)
    print(f'PASS 試用資料・出張デモの起動、{lanes}セッションで{len(receipts)}件を並行判定、重複記録と他の業務への混入なし', flush=True)
    return results


def isolated_transport(app):
    class Response:
        def __init__(self, response):
            self.response = response
            self.status = response.status_code

        def getheaders(self):
            return list(self.response.headers.items())

        def read(self):
            return self.response.data

    class Connection:
        def __init__(self, path, timeout):
            pass

        def request(self, method, path, body, headers):
            client = app.test_client(use_cookies=False)
            self.response = Response(client.open(path, method=method, data=body, headers=headers))

        def getresponse(self):
            return self.response

        def close(self):
            pass

    return Connection


def interleave(slow, fast, pause, *, between=lambda: None):
    ready, proceed = Event(), Event()

    def synchronize(*args, **kwargs):
        if current_thread().name.startswith('delayed'):
            ready.set()
            require(proceed.wait(20), 'The concurrent operation did not finish.')
        return pause(*args, **kwargs)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='delayed') as pool:
        delayed = pool.submit(slow, synchronize)
        try:
            require(ready.wait(15), 'The delayed request did not reach its save stage.')
            first = fast()
            between()
        finally:
            proceed.set()
        return first, delayed.result(timeout=20)


def force_races(application, app):
    service = app.extensions['jt']
    repo = service.repo
    browser = app.test_client()
    owner = product.local_client(browser)
    cookie = browser.get_cookie('jt_se100_workspace')
    mirror = app.test_client()
    mirror.set_cookie(cookie.key, cookie.value)
    other_tab = product.local_client(mirror)
    signer = product.local_client(app.test_client())
    other_signer = product.local_client(app.test_client())
    wid, _, approval = draft_trial(owner, '保存処理の競合を確認')

    def late_approval(sync):
        with patch.object(service, 'approve_domain', side_effect=sync):
            return other_signer('/approval-requests/confirm', body=approval)

    first, late = interleave(late_approval, lambda: signer('/approval-requests/confirm', body=approval), service.approve_domain)
    require(first == late, 'The same approval returned different receipts.')
    body = trial_request(owner, wid, 1)
    ctx = {'owner':repo.get('workspaces', wid)['owner'], 'operation':uuid4().hex, 'admin':False}
    atomic = repo.atomic
    launched = []

    def late_start(sync):
        def delay_run_write(keys, callback):
            if any(kind == 'runs' for kind, _ in keys) and any(kind == 'tasks' for kind, _ in keys):
                return sync(keys, callback)
            return atomic(keys, callback)
        with patch.object(repo, 'atomic', side_effect=delay_run_write):
            return other_tab('/runs', body=body, key=ctx['operation'])

    def begin():
        launched.append(owner('/runs', body=body, key=ctx['operation']))
        return launched[0]

    def advance():
        result = owner(f'/runs/{launched[0]["run_id"]}/step', body={})
        require(result['terminal'], 'The first request did not finish its case.')

    first, late = interleave(late_start, begin, atomic, between=advance)
    run = first['run_id']
    require(first == late and owner(f'/runs/{run}')['metrics']['counts']['COMPLETED'] == 1
            and owner(f'/workspaces/{wid}')['run_ids'] == [run], 'A delayed retry rolled back a completed decision.')

    result_body = {'run_id':run, 'reviewer_name':'検証担当'}
    fix_key = uuid4().hex

    def late_result(sync):
        with patch.object(service, 'run_view', side_effect=sync):
            return other_tab('/history/fix', body=result_body, key=fix_key)

    first, late = interleave(late_result, lambda: owner('/history/fix', body=result_body, key=fix_key), service.run_view)
    require(first == late, 'Finalization returned different records.')

    key = uuid4().hex
    placeholder = service.create_workspace({}, {**ctx, 'operation':key})['workspace_id']
    unfinished = repo.get('workspaces', placeholder)
    repo.put('workspaces', placeholder, {**unfinished, 'sample':'support_triage'})
    repaired = owner('/workspaces', body={'sample':'support_triage'}, key=key)
    require(repaired['workspace_id'] == placeholder and repaired['status'] == 'DRAFT' and repaired['case_ids'],
            'An older unfinished starter could not be repaired.')

    image = (application/'app/fixtures/invoice_routing/media/step_1.png').read_bytes()
    wid = owner('/workspaces', body={'goal':'画像の原本名を照合'})['workspace_id']
    with patch.object(service.adapter.media, 'extract', return_value={}) as read:
        source = owner('/sources', file=(wid, '確認前.png', image))
        replaced = owner('/sources', file=(wid, '確認済.png', image, source['source_id']))
        require(replaced['name'] == '確認済.png' and replaced['local_media'] == source['local_media']
                and read.call_count == 1, 'Same-byte replacement lost the new name or reran OCR.')
    print('PASS 承認の同時送信、遅れて届く試行開始要求、旧版の未完了業務、画像の差し替えを再現検証', flush=True)


def isolated(application, soak_seconds):
    sys.path.insert(0, str(application/'app'))
    with tempfile.TemporaryDirectory(prefix='jt48-') as folder:
        root = Path(folder)
        source_data, restored_data = root/'data', root/'restored'
        os.environ.update(JT_DATA=str(source_data), JT_MODE='LOCAL_OV', JT_STORE='local', JT_BUCKET='',
                          JT_CODE_HASH=(application/'CODE_HASH').read_text().strip())
        os.environ.pop('JT_SESSION_SECRET', None)
        from storage.workspace_guard import enroll
        enroll(source_data, 'init')
        from main import app
        from storage import workspace_backup
        force_races(application, app)
        socket = root/'isolated-transport'
        with patch('device_acceptance.LocalConnection', isolated_transport(app)):
            outcomes = live(socket, lanes=4, count=25, soak_seconds=soak_seconds)
            jar, (wid, source, approval, finalized, _) = outcomes[0]
            endpoint = f'/history/{approval["record_id"]}/sources/{source["source_id"]}'
            replacement = '新しい版の検査手順。'.encode()
            owner = product.live_client(socket, jar)
            owner('/sources', file=(wid, '検査手順_改版.txt', replacement, source['source_id']))
            require(owner(f'/workspaces/{wid}/sources/{source["source_id"]}', raw=True) == replacement,
                    'The replacement was not saved.')
            archive = root/'workspace.zip'
            later = 'バックアップ取得後の版。'.encode()
            collect = workspace_backup.blob_paths

            def online_backup(sync):
                with patch.object(workspace_backup, 'blob_paths', side_effect=sync):
                    return workspace_backup.create(source_data, archive, '1.0.98-se100.54')

            _, metadata = interleave(online_backup,
                                     lambda: owner('/sources', file=(wid, '検査手順_次版.txt', later, source['source_id'])),
                                     collect)
            require(workspace_backup.inspect_archive(archive) == metadata
                    and workspace_backup.restore(archive, restored_data) == metadata, 'Backup verification disagreed.')
            damaged = root/'damaged.zip'
            with ZipFile(archive) as intact, ZipFile(damaged, 'w') as broken:
                for name in intact.namelist():
                    payload = intact.read(name)
                    broken.writestr(name, payload+b'changed' if name == 'blobs/'+source['blob_id'] else payload)
            try:
                workspace_backup.restore(damaged, root/'unpublished')
            except ValueError:
                require(not (root/'unpublished').exists(), 'An invalid restore was published.')
            else:
                raise RuntimeError('A damaged original survived restore verification.')
            try:
                workspace_backup.restore(archive, restored_data)
            except ValueError:
                pass
            else:
                raise RuntimeError('Restore overwrote an existing destination.')
        restored_check = '''
import json, sys
from main import app
client = app.test_client(use_cookies=False)
data = json.load(sys.stdin)
for path, expected in data['originals'].items():
    reply = client.get('/api/v1' + path, headers={'Cookie': data['cookies']})
    assert reply.status_code == 200 and reply.get_data(as_text=True) == expected
reply = client.get('/api/v1/history/' + data['record']['record_id'], headers={'Cookie': data['cookies']})
assert reply.status_code == 200 and reply.get_json() == data['record']
'''
        payload = {'cookies':'; '.join(f'{name}={value.value}' for name, value in jar.items()),
                   'originals':{endpoint:product.POLICY, f'/workspaces/{wid}/sources/{source["source_id"]}':replacement.decode()},
                   'record': finalized}
        subprocess.run([sys.executable, '-c', restored_check], cwd=application/'app',
                       env={**os.environ, 'JT_DATA':str(restored_data)}, input=json.dumps(payload), text=True, check=True)
        print('PASS 稼働中に取得したバックアップを別の保存領域と別プロセスで復元、旧原本・現行原本・判定記録・既存セッションを照合', flush=True)
        print('PASS 破損した原本を含む復元と既存保存先への上書きを拒否', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--application', type=Path, required=True)
    parser.add_argument('--socket', type=Path)
    parser.add_argument('--soak-seconds', type=int, default=0)
    args = parser.parse_args()
    if args.socket:
        live(args.socket, soak_seconds=args.soak_seconds)
    else:
        isolated(args.application.resolve(), args.soak_seconds)
    print('SE100_JT_RELIABILITY=PASS', flush=True)


if __name__ == '__main__':
    main()
