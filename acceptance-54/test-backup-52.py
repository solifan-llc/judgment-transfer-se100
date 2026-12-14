"""Round trip of an isolated synthetic workspace. Never touches a real mount."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory


def require(ok, label):
    if not ok:
        raise RuntimeError(label)


def run(root, scratch):
    sys.path.insert(0, str(root / 'app'))
    from storage.workspace_guard import enroll, WorkspaceGuard
    data = scratch / 'data'
    output = scratch / 'output'
    keys = scratch / 'keys'
    key = keys / 'primary'
    wrong = keys / 'wrong'
    restored = scratch / 'restored'
    for directory in (data, data / 'blobs', output, keys):
        directory.mkdir(mode=0o700)
    secret = secrets.token_hex(32)
    original = ('試験用データ' + secrets.token_hex(32)).encode('utf-8')
    blob_id = sha256(original).hexdigest()
    (data / 'blobs' / blob_id).write_bytes(original)
    (data / 'local-session-secret').write_text(secret)
    state = {'workspaces/x':{'workspace_id':'x','source_ids':['src']},
             'sources/x-src':{'source_id':'src','workspace_id':'x','blob_id':blob_id,'version_hash':blob_id}}
    (data / 'state.json').write_text(json.dumps(state))
    enroll(data, 'adopt')

    def cli(*args, fail=False):
        proc = subprocess.run([sys.executable, '-I', '-B', str(root/'backup-52.py'), *map(str,args)],
            capture_output=True, text=True, timeout=30, cwd=scratch)
        result = proc.stdout + proc.stderr
        require(secret not in result and (not key.exists() or key.read_text().strip() not in result), 'Secret leakage')
        if fail:
            require(proc.returncode == 1 and 'SE100_JT_ENCRYPTED_BACKUP=FAIL' in proc.stderr, 'Unexpected success: '+str(args[0]))
            return None
        require(proc.returncode == 0 and 'SE100_JT_ENCRYPTED_BACKUP=PASS' in proc.stdout, result)
        return json.loads(proc.stdout.split(' ',2)[-1])

    cli('init-key','--key',key)
    cli('init-key','--key',key,fail=True)
    cli('init-key','--key',wrong)
    cli('register','--mount',output,fail=True)
    cli('export','--mount',output,'--volume-id','a'*32,'--data',data,'--key',key,'--scratch',scratch,fail=True)
    require(not list(output.iterdir()), 'A missing mount must not receive backup files')
    create = ['local-test','--data',data,'--key',key,'--output',output,'--scratch',scratch]
    key.chmod(0o644)
    cli(*create,fail=True)
    key.chmod(0o600)
    if not os.access('/usr/bin/gpg', os.X_OK):
        cli(*create,fail=True)
        print('SE100_JT_ENCRYPTED_REGRESSION=SKIP /usr/bin/gpg unavailable; encryption is disabled.')
        return
    result = cli(*create)
    path = output / result['name']
    sealed = path.read_bytes()
    digest = sha256(sealed).hexdigest()
    require(not any(p in sealed for p in (secret.encode(),original,key.read_bytes())) and
            result['target']=='local-only' and result['sha256']==digest and result['originals_and_media']==1,
            'Invalid encrypted export')
    require(list(output.iterdir())==[path], 'Temporary data in destination')
    read = ['--scratch',scratch,'--archive',path,'--sha256',digest]
    cli('check','--key',key,*read)
    cli('restore','--key',wrong,*read,'--destination',restored,fail=True)
    require(not restored.exists(), 'Published with wrong key')
    damaged = scratch / 'corrupt.gpg'
    damaged.write_bytes(sealed[:-10])
    cli('restore','--key',key,'--scratch',scratch,'--archive',damaged,'--sha256',digest,'--destination',restored,fail=True)
    cli('restore','--key',key,'--scratch',scratch,'--archive',damaged,
        '--sha256',sha256(damaged.read_bytes()).hexdigest(),'--destination',restored,fail=True)
    require(not restored.exists(), 'Damaged input was published')
    cli('restore','--key',key,*read,'--destination',restored)
    cli('restore','--key',key,*read,'--destination',restored,fail=True)
    WorkspaceGuard(restored).verify()
    for name in ('state.json','local-session-secret','blobs/'+blob_id):
        require((data/name).read_bytes()==(restored/name).read_bytes(), 'Restore changed a file')
    (data/'state.json').write_text('{}')
    cli(*create,fail=True)
    require(list(output.iterdir())==[path] and path.read_bytes()==sealed, 'Bad ledger altered a previous backup')
    print('SE100_JT_ENCRYPTED_REGRESSION=PASS local-only, wrong key, corruption, missing mount, ledger, no overwrite, restored files')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--application', type=Path, required=True)
    application = parser.parse_args().application.resolve(strict=True)
    os.umask(0o077)
    with TemporaryDirectory() as work:
        run(application, Path(work).resolve())
