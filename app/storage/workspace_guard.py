"""Enroll a local workspace explicitly. A running SE100 never bootstraps a lost ledger."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
from threading import Lock

if __package__:
    from .durable_files import write_file
else:
    from durable_files import write_file


STATE = 'state.json'
KEY = 'local-session-secret'
INITIALIZING = '.jt-initializing'
RECOVERY = ('保存先・業務台帳・セッション鍵・登録原本の照合に失敗したため、業務の受付を停止しました。'
            '管理者は登録時の保存先と検証済みの業務バックアップを確認してください。 / '
            'Workspace storage is unavailable. Restore the verified workspace before continuing.')


class StoreUnavailable(ValueError):
    pass


def anchor_path(data):
    return data.parent / ('.' + data.name + '.jt-store-id')


def _regular(path):
    if path.is_symlink() or not path.is_file():
        raise StoreUnavailable(RECOVERY)


def _key(data):
    if data.is_symlink() or not data.is_dir():
        raise StoreUnavailable(RECOVERY)
    blob_dir = data / 'blobs'
    if blob_dir.is_symlink() or not blob_dir.is_dir():
        raise StoreUnavailable(RECOVERY)
    _regular(data / STATE)
    _regular(data / KEY)
    key = (data / KEY).read_bytes()
    if not key.strip():
        raise StoreUnavailable(RECOVERY)
    return key


def _identity(key):
    return hashlib.sha256(key).hexdigest()


def _stamp(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def bind(data, key):
    """Under the parent enrollment lock, publish the expected key digest at most once."""
    anchor = anchor_path(data)
    expected = _identity(key) + '\n'
    if anchor.exists() or anchor.is_symlink():
        _regular(anchor)
        if anchor.read_text(encoding='ascii') != expected:
            raise StoreUnavailable(RECOVERY)
    else:
        write_file(anchor, lambda output: output.write(expected), text=True, replace=False)


def unique_fields(entries):
    values = dict(entries)
    if len(values) != len(entries):
        raise StoreUnavailable(RECOVERY)
    return values


def checked_state(data):
    guard = WorkspaceGuard(data)
    with state_lock(guard.data, False):
        return guard.load_locked()[0]


def ledger_path(data):
    # Outside the workspace so replacing the entire tree cannot roll it back.
    return data.parent / ('.' + data.name + '.jt-ledger')


REQUIRED = '.jt-ledger-required'


@contextmanager
def state_lock(data, exclusive):
    try:
        lock = (data / 'state.lock').open('a')
    except OSError as exc:
        raise StoreUnavailable(RECOVERY) from exc
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield


def _signature(key, generation, digest, pending):
    value = f'JT ledger v1/{generation}/{digest}/{pending}'
    return hmac.new(key, value.encode('ascii'), hashlib.sha256).hexdigest()


def _publish(data, key, generation, digest, pending=None, *, replace=True):
    record = dict(generation=generation, digest=digest, pending=pending,
                  tag=_signature(key, generation, digest, pending))
    write_file(ledger_path(data), lambda out: json.dump(record, out), text=True, replace=replace)


def _checkpoint(data, key):
    path = ledger_path(data)
    _regular(path)
    try:
        record = json.loads(path.read_bytes(), object_pairs_hook=unique_fields)
        generation, digest, pending = record['generation'], record['digest'], record['pending']
        if (type(generation) is not int or generation < 0
                or not isinstance(digest, str) or len(digest) != 64
                or (pending is not None and (not isinstance(pending, str) or len(pending) != 64))
                or not hmac.compare_digest(_signature(key, generation, digest, pending), record['tag'])):
            raise StoreUnavailable(RECOVERY)
        return generation, digest, pending
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise StoreUnavailable(RECOVERY) from exc


def register_ledger(data, key, state):
    """Register only a checked legacy ledger or a verified staged restore under parent_lock."""
    path = ledger_path(data)
    digest = _identity(state)
    if path.exists() or path.is_symlink():
        _, current, pending = _checkpoint(data, key)
        if digest not in (current, pending):
            raise StoreUnavailable(RECOVERY)
    else:
        _publish(data, key, 0, digest, replace=False)


def mark_required(data):
    marker = data / REQUIRED
    if marker.exists() or marker.is_symlink():
        _regular(marker)
        if marker.read_bytes() != b'1':
            raise StoreUnavailable(RECOVERY)
    else:
        write_file(marker, lambda out: out.write(b'1'), replace=False)


def _registered_files(data, raw, *, legacy=False):
    """Validate links and build the same inventory used for backup and restore."""
    if __package__:
        from .workspace_backup import blob_paths
    else:
        from workspace_backup import blob_paths
    try:
        records = json.loads(raw, object_pairs_hook=unique_fields)
        expected = blob_paths(raw)
        # A sealed store can contain an as-yet unregistered upload. During
        # first adoption, stray files can also indicate a missing ledger.
        if (legacy and not expected and not any(k.startswith('sources/') for k in records)
                and any((data / 'blobs').iterdir())):
            raise StoreUnavailable(RECOVERY)
        for name, row in records.items():
            if name.startswith('workspaces/'):
                wid = name.split('/', 1)[1]
                if row.get('workspace_id', wid) != wid:
                    raise StoreUnavailable(RECOVERY)
                for sid in row.get('source_ids', []) + row.get('human_source_ids', []):
                    if f'sources/{wid}-{sid}' not in records:
                        raise StoreUnavailable(RECOVERY)
            elif name.startswith('sources/') and row.get('workspace_id'):
                wid = row['workspace_id']
                if 'workspaces/' + wid not in records:
                    raise StoreUnavailable(RECOVERY)
                if 'source_id' in row and name != f"sources/{wid}-{row['source_id']}":
                    # .50 retained a separately keyed, immutable copy of each
                    # approved procedure. Validate its full canonical identity.
                    canonical = json.dumps(row, sort_keys=True, ensure_ascii=False,
                                           separators=(',', ':'), allow_nan=False).encode()
                    if name != f"sources/{wid}-case_procedure_{_identity(canonical)[:40]}":
                        raise StoreUnavailable(RECOVERY)
        return expected
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise StoreUnavailable(RECOVERY) from exc


def _verified_stamps(data, files, previous):
    """Hash new or changed originals. Never follow a link or cache a moving target."""
    if __package__:
        from .workspace_backup import stream
    else:
        from workspace_backup import stream
    verified = {}
    try:
        for name, digest in files.items():
            path = data / name
            attributes = path.lstat()
            if not stat.S_ISREG(attributes.st_mode):
                raise StoreUnavailable(RECOVERY)
            stamp = _stamp(attributes)
            if previous.get(name) != (digest, stamp):
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, 'rb') as original:
                    if (stamp != _stamp(os.fstat(fd)) or stream(original) != digest
                            or stamp != _stamp(path.lstat())):
                        raise StoreUnavailable(RECOVERY)
            verified[name] = (digest, stamp)
    except OSError as exc:
        raise StoreUnavailable(RECOVERY) from exc
    return verified


def _verify_legacy(data, raw):
    files = _registered_files(data, raw, legacy=True)
    _verified_stamps(data, files, {})


class WorkspaceGuard:
    def __init__(self, data):
        self.data = Path(data).absolute()
        self._cache = None
        self._originals = None
        self._original_lock = Lock()
        self._original_fault = False
        self.key = self._identity_check().decode('utf-8')
        with state_lock(self.data, True):
            self.load_locked(settle=True)

    def _identity_check(self):
        try:
            key = _key(self.data)
            anchor = anchor_path(self.data)
            _regular(anchor)
            _regular(self.data / REQUIRED)
            if (anchor.read_text(encoding='ascii') != _identity(key) + '\n'
                    or (self.data / REQUIRED).read_bytes() != b'1'
                    or (hasattr(self, 'key') and self.key != key.decode('utf-8'))):
                raise StoreUnavailable(RECOVERY)
            key.decode('utf-8')
            return key
        except (OSError, UnicodeError) as exc:
            raise StoreUnavailable(RECOVERY) from exc

    def load_locked(self, *, settle=False, raw=False):
        """Caller owns state.lock; return immutable-by-convention data and its exact commit."""
        try:
            key = self._identity_check()
            generation, current, pending = _checkpoint(self.data, key)
            path = self.data / STATE
            stamp = _stamp(path.stat())
            cached = self._cache
            if not raw and cached and cached[0] == stamp:
                _, digest, result = cached
            else:
                payload = path.read_bytes()
                digest = _identity(payload)
                if digest not in (current, pending):
                    raise StoreUnavailable(RECOVERY)
                result = payload if raw else json.loads(payload)
                if not raw:
                    if not isinstance(result, dict):
                        raise StoreUnavailable(RECOVERY)
                    self._cache = (stamp, digest, result)
            if digest not in (current, pending):
                raise StoreUnavailable(RECOVERY)
            if pending is not None:
                # Atomic state replacement leaves exactly one of the two images.
                generation += int(digest == pending)
                if settle:
                    _publish(self.data, key, generation, digest)
            return result, (generation, digest)
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            raise StoreUnavailable(RECOVERY) from exc

    def commit_locked(self, previous, content, publish_state, *, snapshot=None):
        """Under EX lock, sync intent, state, and final checkpoint in that order."""
        generation, digest = previous
        key = self.key.encode('utf-8')
        following = _identity(content)
        _publish(self.data, key, generation, digest, following)
        publish_state()
        # Never pin a post-write snapshot to a path whose bytes are unverified.
        # If publication or read-back fails, retain the recovery intent so the
        # next checked read can resolve either valid image (or refuse both).
        path = self.data / STATE
        _regular(path)
        with path.open('rb') as stream:
            stamp = _stamp(os.fstat(stream.fileno()))
            if stream.read() != content or _stamp(path.stat()) != stamp:
                raise StoreUnavailable(RECOVERY)
        _publish(self.data, key, generation + 1, following)
        self._cache = (stamp, following, snapshot) if snapshot is not None else None
        return generation + 1, following

    def audit_originals(self, *, full=False):
        """Inspect one checked generation. File I/O never holds the ledger lock."""
        with self._original_lock:
            try:
                previous = None if full else self._originals
                with state_lock(self.data, False):
                    _, commit = self.load_locked()
                    refresh = not previous or previous[0] != commit
                    if refresh:
                        raw, commit = self.load_locked(raw=True)
                files = _registered_files(self.data, raw) if refresh else previous[1]
                stamps = _verified_stamps(self.data, files, previous[2] if previous else {})
                checked = datetime.now(timezone.utc).isoformat(timespec='seconds')
                last_full = previous[3] if previous else checked
                self._originals = commit, files, stamps, last_full
                self._original_fault = False
                return dict(checked_at=checked, full_check_at=last_full)
            except (OSError, ValueError) as exc:
                self._original_fault = True
                self._originals = None
                raise StoreUnavailable(RECOVERY) from exc

    def verify(self):
        if self._original_fault:
            self.audit_originals(full=True)
        with state_lock(self.data, False):
            self.load_locked()
        return self.key


@contextmanager
def parent_lock(parent):
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def enroll(data, operation):
    """Enroll a new or migrated store, or retire its checkpoint during a stopped rollback."""
    data = Path(data).absolute()
    if operation not in ('init', 'adopt', 'retire') or not data.name or data.is_symlink():
        raise StoreUnavailable(RECOVERY)
    if operation == 'init':
        data.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    anchor = anchor_path(data)
    with parent_lock(data.parent) as parent:
        anchored = anchor.exists() or anchor.is_symlink()
        if not anchored:
            if operation == 'retire' or ledger_path(data).exists():
                raise StoreUnavailable(RECOVERY)
            if operation == 'init' and not (data / INITIALIZING).is_file():
                if data.exists() and (not data.is_dir() or any(data.iterdir())):
                    raise StoreUnavailable('初期化先は新規または空のディレクトリに限ります。既存データは adopt で確認してください。')
                with tempfile.TemporaryDirectory(prefix='.jt-init-', dir=data.parent) as folder:
                    staged = Path(folder) / 'workspace'
                    staged.mkdir(mode=0o700)
                    (staged / 'blobs').mkdir(mode=0o700)
                    for name, value in ((STATE, '{}'), (KEY, secrets.token_hex(32)), (INITIALIZING, '1')):
                        write_file(staged / name, lambda output: output.write(value), text=True, replace=False)
                    staged.replace(data)
                    os.fsync(parent)
        key = _key(data)
        key.decode('utf-8')
        if anchored:
            bind(data, key)
        with state_lock(data, True):
            checkpoint = ledger_path(data)
            marker = data / REQUIRED
            sealed = checkpoint.exists() or checkpoint.is_symlink()
            if not sealed:
                if (anchored and (marker.exists() or marker.is_symlink())) or (
                        operation == 'init' and anchored and not (data / INITIALIZING).is_file()):
                    raise StoreUnavailable(RECOVERY)
                raw = (data / STATE).read_bytes()
                _verify_legacy(data, raw)
                if operation == 'retire':
                    return
                if not anchored:
                    bind(data, key)
                register_ledger(data, key, raw)
            elif operation == 'retire':
                raw = (data / STATE).read_bytes()
                register_ledger(data, key, raw)
                _verify_legacy(data, raw)
                marker.unlink(missing_ok=True)
                with parent_lock(data) as directory:
                    os.fsync(directory)
                checkpoint.unlink()
                os.fsync(parent)
                return
            else:
                register_ledger(data, key, (data / STATE).read_bytes())
            mark_required(data)
        guard = WorkspaceGuard(data)
        # The directory was published atomically. The marker permits a retry if
        # power failed before its sibling anchor was durably installed.
        (data / INITIALIZING).unlink(missing_ok=True)
        return guard


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('init', 'adopt', 'check', 'retire', 'preflight', 'audit'))
    parser.add_argument('--data', type=Path, default=Path(os.getenv('JT_DATA', Path.home()/'.local/share/jt-se100-workspace')))
    args = parser.parse_args()
    try:
        if args.operation == 'preflight':
            data = args.data.absolute()
            with state_lock(data, False):
                key = _key(data)
                _regular(anchor_path(data))
                if anchor_path(data).read_text(encoding='ascii') != _identity(key) + '\n':
                    raise StoreUnavailable(RECOVERY)
                raw = (data / STATE).read_bytes()
                _verify_legacy(data, raw)
        elif args.operation == 'audit':
            result = WorkspaceGuard(args.data).audit_originals(full=True)
            print('SE100_JT_ORIGINAL_AUDIT=PASS ' + result['full_check_at'])
        elif args.operation == 'check':
            WorkspaceGuard(args.data)
        else:
            enroll(args.data, args.operation)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'SE100_JT_STORE_GUARD=FAIL {exc}\n')
    print(f'SE100_JT_STORE_GUARD=PASS {args.operation}')


if __name__ == '__main__':
    main()
