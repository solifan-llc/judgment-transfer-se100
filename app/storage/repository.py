"""Short, retryable storage transactions. Never perform network/model work in callbacks."""
import copy
import json
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from core.models import JTError, digest
from storage.durable_files import write_file
from storage.workspace_guard import (RECOVERY, StoreUnavailable, WorkspaceGuard, anchor_path,
                                     ledger_path, state_lock, unique_fields)

DELETE = object()

def token(key): return key[0] + '/' + key[1]

class LocalRepository:
    def __init__(self, directory, guard=None):
        self.directory = Path(directory)
        self.guard = guard
        if self.guard is None and (anchor_path(self.directory.absolute()).is_file()
                                   or ledger_path(self.directory.absolute()).is_file()):
            self.guard = WorkspaceGuard(self.directory)
        if self.guard is None:
            self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'state.json'
        self._snapshot = ContextVar('jt_read_snapshot', default=None)
        self._encoded = None

    def _load(self):
        if self.guard is not None:
            return self.guard.load_locked()[0]
        try:
            with self.path.open(encoding='utf-8') as state:
                records = json.load(state)
        except FileNotFoundError:
            raw = self.directory / 'blobs'
            if raw.is_dir() and any(raw.iterdir()):
                raise StoreUnavailable(RECOVERY)
            return {}
        if not isinstance(records, dict):
            raise ValueError('Invalid local repository')
        return records

    def _read_state(self):
        with state_lock(self.directory, False):
            return self._load()

    @contextmanager
    def read_snapshot(self):
        """Read one committed state during a comparison, releasing the file lock before verification."""
        if self._snapshot.get() is not None:
            yield
            return
        token = self._snapshot.set(self._read_state())
        try:
            yield
        finally:
            self._snapshot.reset(token)

    def readable(self):
        try:
            self._read_state()
            return True
        except (OSError, ValueError):
            return False

    def _write_checked(self, previous, db, changed):
        """Preserve the .51 JSON wire format. Only cache the last verified commit.

        The EX lock spans the checked read, serialization, durable write and cache
        update. Any other process's commit invalidates all row bytes at once.
        Re-parse changed values to detach caller references and normalize tuples,
        numeric JSON keys, etc. exactly as a fresh process would see them.
        """
        cached = self._encoded
        if cached is not None and cached[0] == previous:
            rows = cached[1].copy()
            names = changed
        else:
            rows = {}
            names = db
        for name in names:
            if name not in db:
                rows.pop(name, None)
                continue
            encoded = json.dumps({name: db[name]}, ensure_ascii=False, allow_nan=False,
                                 separators=(',', ':')).encode('utf-8')
            if name in changed:
                db[name] = json.loads(encoded, object_pairs_hook=unique_fields)[name]
            rows[name] = encoded[1:-1]
        # Iterate db to preserve insertion order even for multi-record updates.
        parts = [b'{']
        for name in db:
            if len(parts) > 1:
                parts.append(b',')
            parts.append(rows[name])
        parts.append(b'}')
        content = b''.join(parts)
        committed = self.guard.commit_locked(previous, content,
            lambda: write_file(self.path, lambda out: out.write(content)), snapshot=db)
        self._encoded = (committed, rows)

    def atomic(self, keys, callback):
        with state_lock(self.directory, True):
            if self.guard is None:
                db = self._load()
            else:
                # Only the affected values are mutable. Readers share a checked snapshot.
                snapshot, previous = self.guard.load_locked(settle=True)
                db = snapshot.copy()
            values = {k: copy.deepcopy(db.get(token(k))) for k in keys}
            result = callback(values)
            changed = set()
            for k, v in values.items():
                name = token(k)
                if v is DELETE and name in db:
                    del db[name]
                    changed.add(name)
                elif v is not DELETE and v is not None and v != db.get(name):
                    db[name] = v
                    changed.add(name)
            if changed:
                if self.guard is None:
                    write_file(self.path, lambda out: json.dump(db, out, ensure_ascii=False, allow_nan=False), text=True)
                else:
                    self._write_checked(previous, db, changed)
            return copy.deepcopy(result)

    def unfinished_reviews(self, statuses):
        state = self._read_state()
        return sorted((copy.deepcopy(job) for key, job in state.items()
                       if key.startswith('review_jobs/') and job.get('status') in statuses),
                      key=lambda job: (job.get('created_at', ''),job['job_id']))

    def workspaces_for(self, owner):
        records = self._read_state()
        workspaces = [{key: item[key] for key in ('workspace_id', 'goal', 'status', 'created_at', 'version')}
                      for key, item in records.items()
                      if key.startswith('workspaces/') and item.get('owner') == owner
                      and (item['source_ids'] or item['version'] >= 0)]
        return copy.deepcopy(sorted(workspaces, key=lambda item: item['created_at'], reverse=True)[:100])

    def get(self, kind, identifier):
        snapshot = self._snapshot.get()
        key = token((kind, identifier))
        if snapshot is not None:
            return copy.deepcopy(snapshot.get(key))
        return copy.deepcopy(self._read_state().get(key))

    def put(self, kind, identifier, value):
        def write(values): values[(kind, identifier)] = copy.deepcopy(value)
        self.atomic([(kind, identifier)], write)

class FirestoreRepository:
    def __init__(self, project):
        from google.cloud import firestore
        self.client = firestore.Client(project=project)
        self.firestore = firestore

    def ref(self, key): return self.client.collection('jt_' + key[0]).document(key[1])

    @contextmanager
    def read_snapshot(self):
        # Multi-read snapshots are provided by the local repository only.
        yield

    def atomic(self, keys, callback):
        keys = list(dict.fromkeys(keys))
        transaction = self.client.transaction(max_attempts=5)
        @self.firestore.transactional
        def run(tx):
            values = {}
            for key in keys:
                snapshot = self.ref(key).get(transaction=tx)
                values[key] = json.loads(snapshot.to_dict()['payload']) if snapshot.exists else None
            original = copy.deepcopy(values)
            result = callback(values)
            for key, value in values.items():
                if value is DELETE:
                    if original[key] is not None: tx.delete(self.ref(key))
                elif value is not None and value != original[key]:
                    data = json.dumps(value, ensure_ascii=False, allow_nan=False)
                    if len(data.encode()) > 850000: raise JTError('INPUT_TOO_LARGE', 'Stored record exceeds the prototype limit.', 413)
                    tx.set(self.ref(key), {'payload': data})
            return result
        return run(transaction)

    def get(self, kind, identifier):
        snapshot = self.ref((kind, identifier)).get()
        return json.loads(snapshot.to_dict()['payload']) if snapshot.exists else None

    def put(self, kind, identifier, value):
        def write(values): values[(kind, identifier)] = value
        self.atomic([(kind, identifier)], write)

class Blobs:
    def __init__(self, directory, bucket=None, project=None):
        self.directory = Path(directory) / 'blobs'
        self.directory.mkdir(parents=True, exist_ok=True)
        self.bucket_name = bucket
        if bucket:
            from google.cloud import storage
            self.bucket = storage.Client(project=project).bucket(bucket)

    def put(self, identifier, data, mime):
        if self.bucket_name:
            self.bucket.blob('sources/' + identifier).upload_from_string(data, content_type=mime, timeout=30)
        else:
            path = self.directory / identifier
            try:
                if not path.exists():
                    write_file(path, lambda out: out.write(data), replace=False)
                    return
            except FileExistsError:
                pass
            if path.read_bytes() != data:
                raise JTError('ORIGINAL_INTEGRITY', 'The saved original differs from the registered file. '
                              'Restore the verified original. / 保存した原本が登録時と異なります。確認済みの原本から復元してください。', 503)

    def get(self, identifier):
        if self.bucket_name: return self.bucket.blob('sources/' + identifier).download_as_bytes(timeout=30)
        return (self.directory / identifier).read_bytes()

    def uri(self, identifier):
        return 'gs://' + self.bucket_name + '/sources/' + identifier if self.bucket_name else None


def read_original(blobs, source):
    """Read exactly the bytes identified by the saved source metadata."""
    try:
        original = blobs.get(source['blob_id'])
    except (OSError, KeyError) as exc:
        raise JTError('ORIGINAL_UNAVAILABLE', 'The registered original could not be opened. '
                      'Restore the saved original. / 登録済みの原本を開けません。保存先を確認してください。', 503) from exc
    if digest(original) != source['version_hash']:
        raise JTError('ORIGINAL_INTEGRITY', 'The registered original does not match its fingerprint. '
                      'Restore the verified original. / 登録済みの原本が照合できません。確認済みの原本から復元してください。', 503)
    return original
