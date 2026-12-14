"""Create and verify a backup of one committed SE100 workspace state."""
import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

if __package__:
    from .workspace_guard import WorkspaceGuard, bind, mark_required, parent_lock, register_ledger, state_lock, unique_fields
else:
    from workspace_guard import WorkspaceGuard, bind, mark_required, parent_lock, register_ledger, state_lock, unique_fields


MANIFEST = 'workspace-backup.json'
STATE = 'state.json'
SECRET = 'local-session-secret'
FINGERPRINT = re.compile(r'[0-9a-f]{64}')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def blob_paths(state):
    records = json.loads(state, object_pairs_hook=unique_fields)
    require(isinstance(records, dict), '保存状態の形式が正しくありません。')
    # A case reserves its metadata before the last byte of an upload is accepted.
    pending = {f'sources/{row["workspace_id"]}-{sid}'
               for key, row in records.items() if key.startswith('case_drafts/') and row.get('blob_ready') is False
               for sid in row['source_ids']}
    expected = {}

    def include(blob, fingerprint):
        require(isinstance(blob, str) and FINGERPRINT.fullmatch(blob)
                and isinstance(fingerprint, str) and FINGERPRINT.fullmatch(fingerprint),
                '原本の登録情報を照合できません。')
        path = 'blobs/' + blob
        require(expected.setdefault(path, fingerprint) == fingerprint, '同じ原本に異なる照合値が記録されています。')

    def add_sources(sources):
        for source in sources:
            include(source['blob_id'], source['version_hash'])
            if media := source.get('local_media'):
                include(media['blob_id'], media['digest'])

    for key, row in records.items():
        if key.startswith('sources/') and key not in pending:
            add_sources((row,))
        elif key.startswith('original_case_revisions/'):
            canonical = json.dumps({name:value for name,value in row.items() if name != 'record_hash'},
                                   sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            require(key == f'original_case_revisions/{row["workspace_id"]}-{row["case_id"]}-{row["revision"]}'
                    and row.get('record_hash') == checksum(canonical.encode()), '案件原本の照合記録を検証できません。')
            add_sources(source for source in row['originals'] if source)
            add_sources(row['policy_sources'])
        elif key.startswith('runs/'):
            add_sources(row.get('evidence_sources_snapshot', []))
        elif key.startswith('history/'):
            canonical = json.dumps({name: value for name, value in row.items() if name != 'record_hash'},
                                   sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            require(row.get('record_id') == key[len('history/'):] and row.get('record_hash') == checksum(canonical.encode()),
                    '確定済みの記録を照合できません。')
            add_sources(row['source_metadata'])
            for evidence in row['snapshot'].get('case_evidence', []):
                add_sources(evidence.get('sources', []))
    return expected


def stream(source, target=None):
    fingerprint = hashlib.sha256()
    while block := source.read(1024 * 1024):
        fingerprint.update(block)
        if target is not None:
            target.write(block)
    return fingerprint.hexdigest()


def inspect_archive(path, target=None):
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read(MANIFEST), object_pairs_hook=unique_fields)
        require(manifest.get('format') == 1 and isinstance(manifest.get('release'), str), '復元用ファイルの形式が異なります。')
        files = manifest['files']
        state = archive.read(STATE)
        secret = archive.read(SECRET)
        require(secret.strip(), 'セッション鍵が空です。')
        originals = blob_paths(state)
        actual = {STATE: checksum(state), SECRET: checksum(secret), **originals}
        entries = archive.namelist()
        require(actual == files and len(entries) == len(actual) + 1 and set(entries) == {*actual, MANIFEST},
                '復元用ファイルに不足、重複、または照合値の不一致があります。')
        if target is not None:
            (target / 'blobs').mkdir()
        for name, expected in actual.items():
            with archive.open(name) as source:
                if target is None:
                    found = stream(source)
                else:
                    with (target / name).open('xb') as output:
                        found = stream(source, output)
                        output.flush()
                        os.fsync(output.fileno())
            require(found == expected, f'復元用ファイルを照合できません（{name}）。')
        return manifest['release'], len(originals)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create(data, path, release):
    require(data.is_dir(), 'SE100の保存先がありません。')
    guard = WorkspaceGuard(data)
    with state_lock(data, False):
        state, _ = guard.load_locked(raw=True)
        secret = guard.key.encode('utf-8')
    originals = blob_paths(state)
    files = {STATE: checksum(state), SECRET: checksum(secret), **originals}
    manifest = {'format': 1, 'release': release, 'created_at': datetime.now(timezone.utc).isoformat(), 'files': files}
    # The state lock is released before reading originals. Registered original
    # IDs are immutable, including the versions retained in prior approvals.
    with tempfile.NamedTemporaryFile(prefix='.jt-backup-', dir=path.parent) as output:
        with ZipFile(output, 'w', compression=ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False))
            for name, contents in ((STATE, state), (SECRET, secret)):
                with BytesIO(contents) as source, archive.open(name, 'w') as member:
                    stream(source, member)
            for name, expected in originals.items():
                with (data / name).open('rb') as source, archive.open(name, 'w', force_zip64=True) as member:
                    require(stream(source, member) == expected, f'登録済みの原本が一致しません（{name}）。')
        output.flush()
        os.fsync(output.fileno())
        verified = inspect_archive(output.name)
        os.link(output.name, path)
        sync_directory(path.parent)
    return verified


def restore(path, destination):
    require(not destination.exists() and not destination.is_symlink(), '復元先には、存在しない新しいパスを指定してください。')
    with tempfile.TemporaryDirectory(prefix='.jt-restore-', dir=destination.parent) as folder:
        staged = Path(folder) / 'workspace'
        staged.mkdir(mode=0o700)
        verified = inspect_archive(path, staged)
        mark_required(staged)
        sync_directory(staged / 'blobs')
        sync_directory(staged)
        with parent_lock(destination.parent):
            require(not destination.exists() and not destination.is_symlink(), '復元先は既に使用中です。')
            key = (staged / SECRET).read_bytes()
            key.decode('utf-8')
            # A crash after the anchor and before publication permits only the
            # same workspace to resume. Never replace another store's enrollment.
            bind(destination, key)
            register_ledger(destination, key, (staged / STATE).read_bytes())
            # Ubuntu's atomic no-replace rename publishes the entire restored
            # tree at once, without an empty destination after a power loss.
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            if rename(-100, os.fsencode(staged), -100, os.fsencode(destination), 1):
                failure = ctypes.get_errno()
                raise OSError(failure, os.strerror(failure), destination)
            sync_directory(destination.parent)
    return verified


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation', required=True)
    capture = commands.add_parser('create')
    capture.add_argument('archive', type=Path)
    capture.add_argument('--data', type=Path,
                         default=Path(os.getenv('JT_DATA', Path.home()/'.local/share/jt-se100-workspace')))
    verify = commands.add_parser('verify')
    verify.add_argument('archive', type=Path)
    recover = commands.add_parser('restore')
    recover.add_argument('archive', type=Path)
    recover.add_argument('destination', type=Path)
    args = parser.parse_args()
    try:
        if args.operation == 'create':
            release = (Path(__file__).resolve().parents[2] / 'VERSION').read_text().strip()
            release, count = create(args.data, args.archive, release)
        elif args.operation == 'restore':
            release, count = restore(args.archive, args.destination)
        else:
            release, count = inspect_archive(args.archive)
    except (BadZipFile, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(1, f'SE100_JT_BACKUP=FAIL {exc}\n')
    print(f'SE100_JT_BACKUP=PASS {args.operation} version={release} originals_and_media={count}')


if __name__ == '__main__':
    main()
