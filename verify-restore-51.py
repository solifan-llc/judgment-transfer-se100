"""業務控えを一時領域へ復元し、原本・履歴と旧版を含む案件の整合性を確認します。
--data は書き込み停止中の元データとの比較に使用します。稼働先への復元は行いません。
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from zipfile import ZipFile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent / 'app'))
from storage import workspace_backup as backup
from storage.workspace_guard import WorkspaceGuard


class CheckError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise CheckError(message)


def fingerprint(path):
    require(path.is_file() and not path.is_symlink(), '通常ファイルを指定してください。')
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def capacity(archive_path, parent):
    fs = os.statvfs(parent)
    unit = max(4096, fs.f_frsize)
    with ZipFile(archive_path) as z:
        entries = z.infolist()
        required = sum(((f.file_size + unit - 1) // unit + 1) * unit for f in entries)
    free = fs.f_bavail * fs.f_frsize
    require(free >= required + 16 * 1024 * 1024,
            f'一時復元先の容量が不足しています。必要 {required + 16 * 1024 * 1024} bytes、空き {free} bytes。')
    require(not fs.f_files or fs.f_favail > len(entries) + 16, '一時復元先のファイル作成可能数が不足しています。')
    return required


def check_links(state):
    workspaces = {key.split('/', 1)[1]: value for key, value in state.items() if key.startswith('workspaces/')}
    history = revisions = cases = 0
    for wid, ws in workspaces.items():
        require(wid == ws['workspace_id'], '業務の識別情報を照合できません。')
        for sid in ws.get('source_ids', []) + ws.get('human_source_ids', []):
            src = state.get(f'sources/{wid}-{sid}')
            require(src and src['source_id'] == sid, '現行の資料が見つかりません。')
        for rid in ws.get('history_ids', []):
            item = state.get('history/' + rid)
            require(item and item['workspace_id'] == wid, '確定済みの履歴が見つかりません。')
            history += 1
        ids = state.get('original_case_indexes/' + wid, {}).get('case_ids', [])
        require(len(set(ids)) == len(ids), '案件の索引に重複があります。')
        for cid in ids:
            base = wid + '-' + cid
            latest = state.get('original_cases/' + base)
            require(latest and latest['case_id'] == cid and 1 <= latest['revision'] <= len(state),
                    '案件の現行版が見つかりません。')
            cases += 1
            previous = None
            for rev in range(1, latest['revision'] + 1):
                row = state.get(f'original_case_revisions/{base}-{rev}')
                require(row and row['workspace_id'] == wid and row['case_id'] == cid and row['revision'] == rev
                        and row['previous_record_hash'] == previous, '案件の訂正履歴が連続していません。')
                previous = row['record_hash']
                revisions += 1
            require(all(row[k] == latest[k] for k in ('title', 'revision', 'status', 'approval_version', 'recorded_at')),
                    '案件の最新状態と履歴が一致しません。')
    require(cases == sum(k.startswith('original_cases/') for k in state)
            and revisions == sum(k.startswith('original_case_revisions/') for k in state),
            '業務の索引からたどれない案件または旧版があります。')
    return len(workspaces), history, cases, revisions


def rehearse(args):
    begin = time.monotonic()
    archive = args.archive.absolute()
    original = args.data.resolve(strict=True) if args.data else None
    if original:
        require(not args.data.is_symlink() and original.is_dir() and not (original / 'blobs').is_symlink()
                and (original / 'blobs').is_dir(), '比較用の保存先を確認してください。')
    parent = (args.scratch or archive.parent).resolve(strict=True)
    require(parent.is_dir() and not (original and parent.is_relative_to(original)),
            '一時復元先は稼働データの外に指定してください。')
    sha = fingerprint(archive)
    if args.expected_sha256 is not None:
        require(sha == args.expected_sha256.lower(), '控え全体のSHA-256が一致しません。')
    required = capacity(archive, parent)
    with tempfile.TemporaryDirectory(dir=parent, prefix='.jt51-verify-') as staging:
        target = Path(staging) / 'restore'
        # restore checks the complete ZIP inventory, all current and historical
        # file hashes, finalized record hashes and case revision hashes.
        version, count = backup.restore(archive, target)
        WorkspaceGuard(target).verify()
        raw = (target / backup.STATE).read_bytes()
        blobs = backup.blob_paths(raw)
        require(len(blobs) == count, '復元原本の数が一致しません。')
        records = json.loads(raw)
        if original and not records:
            require(not any((original / 'blobs').iterdir()),
                    '元の保存先に原本が残っているため、空の台帳を正常な控えとは確認できません。')
        w, h, c, r = check_links(records)
        files = {backup.STATE: hashlib.sha256(raw).hexdigest(),
                 backup.SECRET: fingerprint(target / backup.SECRET), **blobs}
        # Read the newly published files back from disk. If supplied, the
        # stopped source is only opened for reading; its guard is never enrolled.
        with ZipFile(archive) as z:
            manifest = json.loads(z.read(backup.MANIFEST))
        require(all(manifest['files'].get(name) == value for name, value in files.items()),
                '復元した台帳または鍵の照合値が一致しません。')
        for name, expected in files.items():
            path = target / name
            if name in blobs:
                require(fingerprint(path) == expected, '復元後の原本が控えと一致しません。')
            if original:
                source = original / name
                require(not source.is_symlink() and source.is_file() and source.stat().st_size == path.stat().st_size,
                        '元データに欠落またはサイズの不一致があります。')
                with source.open('rb') as a, path.open('rb') as b:
                    while True:
                        chunk = a.read(1024 * 1024)
                        require(chunk == b.read(1024 * 1024), '元データと復元先の内容が一致しません。')
                        if not chunk:
                            break
        if original:
            require(fingerprint(original / backup.STATE) == files[backup.STATE]
                    and fingerprint(original / backup.SECRET) == files[backup.SECRET],
                    '検査中に元データが更新されました。')
        require(fingerprint(archive) == sha, '検査中に控えが変更されました。')
    print(f'SE100_JT_RESTORE_REHEARSAL=PASS version={version} workspaces={w} history={h} '
          f'cases={c} revisions={r} originals_and_media={count} '
          f'source_compare={"PASS" if original else "NOT_REQUESTED"} '
          f'scratch_estimate_bytes={required} elapsed_s={time.monotonic()-begin:.2f} sha256={sha}', flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True, help='検査する業務控えZIP')
    parser.add_argument('--data', type=Path, help='比較対象の停止中の保存先（読み取りのみ）')
    parser.add_argument('--scratch', type=Path, help='一時復元先の親ディレクトリ。既定は控えと同じ場所')
    parser.add_argument('--expected-sha256', help='控え作成時に別途記録したZIP全体のSHA-256')
    try:
        rehearse(parser.parse_args())
    except CheckError as err:
        parser.exit(1, f'SE100_JT_RESTORE_REHEARSAL=FAIL {err}\n')
    except Exception as err:
        parser.exit(1, f'SE100_JT_RESTORE_REHEARSAL=FAIL {type(err).__name__} 控えと復元先を確認してください。\n')
