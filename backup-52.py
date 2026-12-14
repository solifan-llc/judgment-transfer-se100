"""Encrypted, restore-tested SE100 snapshots. Never replace an existing generation."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import stat
import subprocess
import sys
import tempfile
from zipfile import ZipFile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'app'))
from storage import workspace_backup as backup
from storage.workspace_guard import WorkspaceGuard

VERSION = (ROOT / "VERSION").read_text().strip()
MARKER = '.jt-52-volume-id'
GPG = '/usr/bin/gpg'


class Refused(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def canonical(path):
    path = path.absolute()
    require(path.resolve(strict=True) == path, 'Use a real path without symlinks.')
    return path


def digest(handle):
    handle.seek(0)
    return hashlib.file_digest(handle, 'sha256').hexdigest()


@contextmanager
def volume(root, mounted):
    root = canonical(root)
    require(not mounted or (root.is_mount() and root != Path('/')), 'Mount is absent or invalid.')
    directory = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        info = os.fstat(directory)
        require(os.path.samestat(info, root.stat()), 'Mount changed.')
        if mounted:
            require(info.st_uid == os.getuid() and not info.st_mode & 0o022,
                    'The mounted root must be owned by the operator and not writable by others.')
            require(info.st_dev != root.parent.stat().st_dev, 'A separate mounted filesystem is required.')
        yield directory
    finally:
        os.close(directory)


def exclusive(directory, name, content):
    fd = os.open(name, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.fsync(directory)


def check_volume(directory, token, paths):
    device = os.fstat(directory).st_dev
    require(all(p.stat().st_dev != device for p in paths),
            'Do not use the destination volume for the source, key or plaintext scratch.')
    fd = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, 'rb', buffering=0) as handle:
        require(stat.S_ISREG(os.fstat(fd).st_mode) and re.fullmatch('[a-f0-9]{32}', token)
                and handle.read(35) == (token + '\n').encode(), 'Wrong volume identifier.')


@contextmanager
def keyfile(path):
    fd = os.open(canonical(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb', buffering=0) as handle:
        details = os.fstat(fd)
        require(stat.S_ISREG(details.st_mode) and details.st_nlink == 1
                and details.st_uid == os.getuid() and not details.st_mode & 0o077,
                'Key must be a private regular file owned by the operator.')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(re.fullmatch(rb'[a-f0-9]{64}\n', handle.read(66)), 'Wrong key format.')
        yield handle


def crypt(home, key, source, target, decrypt=False):
    # No user key ring, cached credentials, config lookup, agent, network or shell.
    key.seek(0)
    source.seek(0)
    args = [GPG, '--no-options', '--homedir', str(home), '--batch', '--no-tty',
            '--pinentry-mode', 'loopback', '--passphrase-fd', str(key.fileno()),
            '--no-symkey-cache', '--no-auto-key-retrieve', '--disable-dirmngr',
            '--no-autostart', '--no-random-seed-file', '--status-fd', '2']
    if decrypt:
        args += ['--decrypt']
    else:
        args += ['--rfc4880', '--cipher-algo', 'AES256', '--compress-algo', 'none',
                 '--s2k-digest-algo', 'SHA512', '--s2k-count', '65011712', '--symmetric']
    proc = subprocess.run(args, stdin=source, stdout=target, stderr=subprocess.PIPE,
                          pass_fds=(key.fileno(),), env={'HOME': str(home), 'LC_ALL': 'C'},
                          timeout=3600)
    status = proc.stderr.splitlines()
    expected = [b'DECRYPTION_OKAY', b'GOODMDC', b'END_DECRYPTION'] if decrypt else [b'END_ENCRYPTION']
    require(proc.returncode == 0 and all(status.count(b'[GNUPG:] ' + tag) == 1 for tag in expected),
            'GPG operation failed. Check the key, available space and integrity of the file.')
    target.flush()
    os.fsync(target.fileno())


def verify_plain(plain, scratch, dest=None):
    checks = runpy.run_path(str(ROOT/'verify-restore-51.py'))
    with ZipFile(plain) as z:
        meta = json.loads(z.read(backup.MANIFEST))
        require(meta['release'] == VERSION, 'Use the release matching the backup.')
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        test = Path(work) / 'rehearsal'
        version, count = backup.restore(plain, test)
        WorkspaceGuard(test).verify()
        ws, hist, cases, revisions = checks['check_links'](json.loads((test / backup.STATE).read_bytes()))
        for name, expected in meta['files'].items():
            require(checks['fingerprint'](test / name) == expected, 'Rehearsal hash mismatch.')
    result = dict(version=version, originals_and_media=count, workspaces=ws, history=hist,
                  cases=cases, revisions=revisions, snapshot=meta['created_at'])
    if dest is not None:
        require(backup.restore(plain, dest) == (version, count), 'Restored counts differ.')
        WorkspaceGuard(dest).verify()
        for name, expected in meta['files'].items():
            require(checks['fingerprint'](dest / name) == expected, 'Destination hash mismatch.')
        result['activated'] = False
    return result


def export(args, scratch, key):
    real = args.command == 'export'
    data = canonical(args.data)
    root = canonical(args.mount if real else args.output)
    require(not any(p.is_relative_to(data) for p in (root, args.key.absolute(), scratch)),
            'Use separate paths outside the active data directory.')
    require(not args.key.absolute().is_relative_to(root) and not scratch.is_relative_to(root),
            'Keep the key and plaintext scratch outside the output folder.')
    require(not data.is_relative_to(root), 'Use a directory separate from the source.')
    with volume(root, real) as directory:
        if real:
            check_volume(directory, args.volume_id, (data, scratch, args.key))
        name = datetime.now(timezone.utc).strftime('jt-52-%Y%m%dT%H%M%SZ-') + secrets.token_hex(12) + '.zip.gpg'
        pending = '.' + name + '.partial'
        archive = scratch / 'source.zip'
        backup.create(data, archive, VERSION)
        with archive.open('rb') as plain:
            archive.unlink()
            original_hash = digest(plain)
            fd = os.open(pending, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, 'w+b') as encrypted:
                    crypt(scratch, key, plain, encrypted)
                    sha = digest(encrypted)
                    with tempfile.TemporaryFile(dir=scratch) as clear:
                        crypt(scratch, key, encrypted, clear, decrypt=True)
                        require(digest(clear) == original_hash, 'The encrypted copy did not round trip.')
                        result = verify_plain(clear, scratch)
                    require(digest(encrypted) == sha and os.path.samestat(os.fstat(fd),
                            os.stat(pending, dir_fd=directory, follow_symlinks=False)),
                            'The encrypted copy changed before publication.')
                    if real:
                        check_volume(directory, args.volume_id, (data, scratch, args.key))
                    require(os.path.samestat(os.fstat(directory), root.stat()), 'The destination changed.')
                    os.link(pending, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                    os.fsync(directory)
            finally:
                os.unlink(pending, dir_fd=directory)
                os.fsync(directory)
        return dict(result, name=name, sha256=sha, target='mounted' if real else 'local-only')


def recover(args, scratch, key):
    require(re.fullmatch('[0-9a-fA-F]{64}', args.sha256), 'Use the original ciphertext SHA-256.')
    dest = None
    if args.command == 'restore':
        dest = args.destination.absolute()
        canonical(dest.parent)
        require(not dest.exists() and not dest.is_symlink(), 'A new, nonexistent destination is required.')
    path = canonical(args.archive)
    require(path.is_file(), 'Select a regular encrypted file.')
    with path.open('rb') as encrypted, tempfile.TemporaryFile(dir=scratch) as plain:
        expected = args.sha256.lower()
        require(digest(encrypted) == expected, 'Ciphertext SHA-256 mismatch.')
        crypt(scratch, key, encrypted, plain, decrypt=True)
        require(digest(encrypted) == expected, 'Encrypted copy changed.')
        return dict(verify_plain(plain, scratch, dest), sha256=expected)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init-key').add_argument('--key', type=Path, required=True)
    commands.add_parser('register').add_argument('--mount', type=Path, required=True)
    for command in ('export', 'local-test', 'check', 'restore'):
        sub = commands.add_parser(command)
        sub.add_argument('--key', type=Path, required=True)
        sub.add_argument('--scratch', type=Path, default=Path('/tmp'))
        if command in ('local-test', 'export'):
            sub.add_argument('--data', type=Path, required=True)
            if command == 'export':
                sub.add_argument('--mount', type=Path, required=True)
                sub.add_argument('--volume-id', required=True)
            else:
                sub.add_argument('--output', type=Path, required=True)
        else:
            sub.add_argument('--archive', type=Path, required=True)
            sub.add_argument('--sha256', required=True)
            if command == 'restore':
                sub.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'init-key':
            with volume(args.key.parent, False) as folder:
                details = os.fstat(folder)
                require(details.st_uid == os.getuid() and not details.st_mode & 0o077,
                        'Choose a private directory owned by this user.')
                exclusive(folder, args.key.name, (secrets.token_hex(32)+'\n').encode('ascii'))
            result = {'key_created': True}
        elif args.command == 'register':
            with volume(args.mount, True) as directory:
                identifier = secrets.token_hex(16)
                exclusive(directory, MARKER, (identifier+'\n').encode('ascii'))
                result = {'volume_id': identifier}
        else:
            require(os.access(GPG, os.X_OK), 'Install /usr/bin/gpg before enabling this feature.')
            with keyfile(args.key) as key, tempfile.TemporaryDirectory(dir=canonical(args.scratch),
                                                                     prefix='.jt52-') as tmp:
                scratch = Path(tmp)
                if args.command in ('export','local-test'):
                    result = export(args, scratch, key)
                else:
                    result = recover(args, scratch, key)
    except Exception as exc:
        note = str(exc) if isinstance(exc, Refused) else type(exc).__name__
        parser.exit(1, f'SE100_JT_ENCRYPTED_BACKUP=FAIL {args.command} {note}\n')
    print(f'SE100_JT_ENCRYPTED_BACKUP=PASS {args.command} '+json.dumps(result, separators=(',',':')))


if __name__ == '__main__':
    main()
