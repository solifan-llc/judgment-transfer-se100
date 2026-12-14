"""Isolated startup and runtime original checks. No device, inference or production data."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def run(application, root):
    for name in list(os.environ):
        if name.startswith('JT_'):
            del os.environ[name]
    store, model = root / 'store', root / 'model'
    model.mkdir(mode=0o700)
    for suffix in ('xml', 'bin'):
        (model / ('openvino_model.' + suffix)).write_bytes(b'test')
    os.environ.update(JT_MODE='LOCAL_OV', JT_STORE='local', JT_DATA=str(store), JT_BUCKET='',
                      JT_CODE_HASH='local-unpackaged', JT_OV_MODEL_DIR=str(model),
                      HOME=str(root), TMPDIR=str(root))
    sys.path.insert(0, str(application / 'app'))
    from storage import workspace_guard as g
    from storage import workspace_backup as backup
    from storage.repository import Blobs, LocalRepository
    g.enroll(store, 'init')
    repo = LocalRepository(store)
    blobs = Blobs(store)
    payload = b'original'
    digest = hashlib.sha256(payload).hexdigest()
    path = store / 'blobs' / digest
    src = dict(workspace_id='w', source_id='a', blob_id=digest, version_hash=digest)
    blobs.put(digest, payload, 'text/plain')
    repo.put('workspaces', 'w', dict(workspace_id='w', source_ids=['a']))
    repo.put('sources', 'w-a', src)

    def manual(expected):
        r = subprocess.run([sys.executable, '-B', str(application/'app/storage/workspace_guard.py'),
                            'audit', '--data', str(store)], capture_output=True, timeout=15)
        require(r.returncode == (0 if expected else 1)
                and (b'SE100_JT_ORIGINAL_AUDIT=PASS' if expected else b'SE100_JT_STORE_GUARD=FAIL')
                    in r.stdout + r.stderr, 'Unexpected standalone audit result')

    with patch.object(backup, 'stream', wraps=backup.stream) as stream:
        from main import app, create_app
        client = app.test_client()
        require(stream.call_count == 1, 'Expected one complete startup read')
        for _ in range(5):
            require(client.get('/api/v1/health').status_code == 200, 'Valid store rejected')
            ready = client.get('/api/v1/readiness')
            require(ready.status_code == 200 and ready.json['checks'].get('originals')
                    and ready.json['original_integrity']['full_check_at'], 'Missing integrity status')
        repo.put('events', 'test', {'n':1})
        require(client.get('/api/v1/health').status_code == 200 and stream.call_count == 1,
                'Unchanged originals should not be rehashed on each probe')
        media = b'transcript'
        mhash = hashlib.sha256(media).hexdigest()
        blobs.put(mhash, media, 'application/json')
        src['local_media'] = {'blob_id':mhash, 'digest':mhash}
        repo.put('sources', 'w-a', src)
        require(client.get('/api/v1/health').status_code == 200 and stream.call_count == 2,
                'Newly registered media was skipped or all bytes were reread')
    manual(True)
    before = (store / 'state.json').read_bytes()
    duplicate = root / 'other'
    duplicate.write_bytes(payload)

    for fault in ('missing', 'changed', 'symlink', 'media'):
        where = store / 'blobs' / mhash if fault == 'media' else path
        if fault == 'changed':
            old = where.stat()
            where.write_bytes(b'Original')
            os.utime(where, ns=(old.st_atime_ns, old.st_mtime_ns))
        else:
            where.unlink()
            if fault == 'symlink':
                where.symlink_to(duplicate)
        # Refuse an ordinary first request without relying on prior monitoring.
        if fault in ('missing', 'media'):
            require(client.post('/api/v1/workspaces', json={'goal':'must not commit'}).status_code == 503,
                    'A mutating request ran before the health probe detected original loss')
        else:
            require(client.get('/api/v1/workspaces').status_code == 503, 'List served without intact originals')
        for url in ('/api/v1/health', '/api/v1/readiness', '/', '/api/v1/workspaces'):
            require(client.get(url).status_code == 503, 'Incorrect status for ' + fault + ' on ' + url)
        require(client.post('/api/v1/workspaces', json={'goal':'must not commit'}).status_code == 503,
                'Write was admitted during original loss')
        try:
            create_app(testing=True)
        except g.StoreUnavailable:
            pass
        else:
            raise AssertionError('Restart admitted ' + fault)
        manual(False)
        require((store / 'state.json').read_bytes() == before, 'Audit changed the ledger')
        where.unlink(missing_ok=True)
        where.write_bytes(media if fault == 'media' else payload)
        require(client.get('/api/v1/health').status_code == 200 and
                client.get('/api/v1/readiness').status_code == 200, 'Verified recovery not recognized')
    manual(True)
    print('PASS 原本欠落・同サイズ変更・リンク置換・処理済みメディア欠落で起動と受付を停止し、原状復帰を確認')
    print('PASS 手動全件検証・稼働確認時の差分検査。未変更の原本は繰り返し読み込まない')
    print('SE100_JT_ORIGINAL_INTEGRITY=PASS')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--application', type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='jt54-check-') as tmp:
        run(args.application.resolve(strict=True), Path(tmp))
