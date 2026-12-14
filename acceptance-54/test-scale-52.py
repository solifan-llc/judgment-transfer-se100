"""Isolated ledger, rollback and optional synthetic application-scale checks for .52."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import runpy
import statistics
import sys
import tempfile
import time
from unittest.mock import patch


def require(ok, reason):
    if not ok:
        raise AssertionError(reason)


def compact(db):
    return json.dumps(db, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def isolation(path):
    from storage import repository as storage
    from storage import workspace_guard as guard

    guard.enroll(path, 'init')
    writer, peer = storage.LocalRepository(path), storage.LocalRepository(path)
    key = ('events', 'new"\n\\項目')
    payload = {'values': [{'text': '第一版😀\n改行\t\\'}], 'tuple': (1, 2), 'a': [None, 1.5, True]}
    expected = json.loads(compact(payload))

    def add(values):
        values[key] = payload
        return payload

    result = writer.atomic([key], add)
    payload['values'].clear()
    result['a'].clear()
    fetched = writer.get(*key)
    fetched['tuple'].append('改変')
    require(writer.get(*key) == peer.get(*key) == expected, 'Snapshot shares a reference with the caller')
    before = (writer.path.read_bytes(), guard.ledger_path(path).read_bytes())

    def abort(values):
        values[key]['a'].clear()
        raise InterruptedError()

    try:
        writer.atomic([key], abort)
    except InterruptedError:
        pass
    else:
        raise AssertionError('Callback failure was concealed')
    for value in ({'bad': float('inf')}, {'bad': {1: 1, '1': 2}}):
        try:
            writer.put(*key, value)
        except ValueError:
            pass
        else:
            raise AssertionError('Invalid or ambiguous JSON stored')
    writer.atomic([key], lambda values: values[key])
    require(writer.get(*key) == expected and (writer.path.read_bytes(), guard.ledger_path(path).read_bytes()) == before,
            'Abort, invalid value or read-only transaction modified the ledger')
    with writer.read_snapshot():
        peer.put(*key, {'v': 2})
        require(writer.get(*key) == expected, 'An existing read snapshot was mutated by a subsequent commit')
        writer.put('events', 'newer', {'n': 3})
    require(writer.get(*key) == {'v': 2} and peer.get('events', 'newer') == {'n': 3},
            'An old row cache overwrote a separate committed update')

    def multi(values):
        values[key] = storage.DELETE
        values['events', 'b'] = {'number': 10}
        values['events', 'a'] = {'number': 20}

    writer.atomic([key], multi)
    require(writer.path.read_bytes() == compact({'events/newer': {'n': 3}, 'events/b': {'number': 10},
                                                  'events/a': {'number': 20}}), 'Noncanonical row bytes')
    require(peer.get(*key) is None, 'Deleted row was visible')
    for name in ('newer', 'a', 'b'):
        peer.atomic([('events', name)], lambda values: values.update({('events', name): storage.DELETE}))
    require(writer.path.read_bytes() == b'{}' and writer.get('events', 'b') is None,
            'A legitimate empty transaction failed')

    def increment(index):
        repo = (writer, peer)[index % 2]
        total = ('counter', 'shared')
        entry = ('progress', str(index))

        def put(values):
            values[total] = {'count': (values[total] or {}).get('count', 0) + 1}
            values[entry] = {'index': index}
        repo.atomic([total, entry], put)

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(increment, range(40)))
    cold = storage.LocalRepository(path)
    for repo in (writer, peer, cold):
        with repo.read_snapshot():
            require(repo.get('counter', 'shared') == {'count': 40} and all(
                repo.get('progress', str(i)) == {'index': i} for i in range(40)), 'Concurrent writes differ')
    current = writer.path.read_bytes()
    require(current == compact(json.loads(current)), 'Ledger bytes no longer match the previous compact JSON format')
    # Simulate a writer returning success after placing the wrong bytes.
    real_publish = storage.write_file
    def wrong(target, unused):
        real_publish(target, lambda out: out.write(b'{"unexpected":{}}'))

    with patch.object(storage, 'write_file', side_effect=wrong):
        try:
            writer.put('progress', '41', {'index': 41})
        except guard.StoreUnavailable:
            pass
        else:
            raise AssertionError('Corrupt publish was acknowledged')
    require(not writer.readable() and not peer.readable(), 'Corrupt bytes hidden by cached state')
    writer.path.write_bytes(current)
    fresh = storage.LocalRepository(path)
    require(fresh.get('counter', 'shared') == {'count': 40} and fresh.get('progress', '41') is None,
            'Uncommitted row became visible after repair')
    print('PASS 変更行の再利用、スナップショット分離、異常書込みの拒否と復旧、4並列40件の再読出し', flush=True)


def extended(root, path):
    from storage import workspace_backup, workspace_guard
    from storage.repository import LocalRepository

    aux = runpy.run_path(str(Path(__file__).with_name('verify-original-cases-51.py')))
    os.environ.update(JT_MODE='LOCAL_OV', JT_STORE='local', JT_BUCKET='', JT_DATA=str(path))
    workspace_guard.enroll(path, 'init')
    import config
    require(Path(config.DATA).resolve() == path and config.STORE == 'local' and config.MODE == 'LOCAL_OV',
            'Application storage is not isolated')
    from main import create_app
    app = create_app(testing=True)

    def transport(method, url, headers, data):
        with app.test_client(use_cookies=False) as client:
            resp = client.open(url, method=method, headers=headers, data=data)
            return resp.status_code, list(resp.headers.items()), resp.data

    owner = aux['Client'](transport)
    signer = aux['Client'](transport)
    wid = owner.post('/workspaces', {'goal': aux['WID_GOAL'], 'approval_process': 'review_then_approve'})['workspace_id']
    aux['approval'](owner, signer, wid)
    url = f'/workspaces/{wid}/original-cases'
    plan = owner.get(url)['plan']
    times, cases = [], set()
    for i in range(1, 1001):
        number = f'V-{i:04d}'
        docs = {'left': aux['form']('入館申請書', number, '総務部'), 'right': aux['form']('本人確認票', number, '総務部')}
        fields = {'title': f'入館 {number}', 'reviewer_name': '受付担当', 'revision': 0, 'plan_id': plan['id']}
        start = time.perf_counter()
        row = owner.upload(url, fields, docs)
        times.append(1000 * (time.perf_counter() - start))
        require(row['status'] == 'matched' and len(row['checks']) == 2 and row['case_id'] not in cases,
                f'Invalid synthetic case {i}')
        cases.add(row['case_id'])
        if i in (10, 120, 500, 1000):
            print(json.dumps({'range': [i-9, i], 'median_ms': round(statistics.median(times[-10:]), 2),
                              'ledger_bytes': (path/'state.json').stat().st_size}), flush=True)
    archive = path.parent / 'trial.zip'
    target = path.parent / 'restored'
    version = (root/'VERSION').read_text().strip()
    require(workspace_backup.create(path, archive, version) == workspace_backup.restore(archive, target) == (version, 2001),
            'Synthetic restoration count differs')
    require((path/'state.json').read_bytes() == (target/'state.json').read_bytes(), 'Restored ledger changed')
    recovered = LocalRepository(target)
    all_ids = recovered.get('original_case_indexes', wid)['case_ids']
    require(len(all_ids) == 1000 and set(all_ids) == cases, 'Missing or duplicate cases after restoration')
    p95 = statistics.quantiles(times[-100:], n=100, method='inclusive')[94]
    print('SE100_JT_SCALE_1000=PASS ' + json.dumps({
        'scope': 'isolated synthetic TXT, Flask test client, no inference, sequential',
        'cases': 1000, 'originals': 2001, 'p95_last100_ms': round(p95, 2)}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--application', type=Path, required=True)
    parser.add_argument('--extended', action='store_true', help='Register 1000 synthetic pairs and restore a fresh copy')
    args = parser.parse_args()
    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith('JT_'):
            del os.environ[key]
    app_root = args.application.resolve(strict=True)
    sys.path.insert(0, str(app_root/'app'))
    with tempfile.TemporaryDirectory(prefix='jt54-scale-') as tmp:
        trial = Path(tmp).resolve()
        isolation(trial/'scratch')
        if args.extended:
            extended(app_root, trial/'application')
    print('SE100_JT_LEDGER_CACHE=PASS', flush=True)
