"""Verify the installed SE100 payload before serving the declared release."""
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath
import re


MANIFEST = 'SE100_RUNTIME.sha256'


def verify_runtime(directory, fingerprint):
    root = Path(directory).resolve()
    try:
        manifest = (root / MANIFEST).read_bytes()
        if sha256(manifest).hexdigest() != fingerprint:
            raise ValueError('Runtime manifest mismatch.')
        lines = manifest.decode('utf-8').splitlines()
        if not lines:
            raise ValueError('Runtime manifest is empty.')
        seen = set()
        for item in lines:
            expected, relative = item.split('  ', 1)
            parts = PurePosixPath(relative).parts
            if (not re.fullmatch(r'[a-f0-9]{64}', expected) or not parts or parts[0] not in ('app', 'voice')
                    or '..' in parts or relative in seen):
                raise ValueError('Invalid runtime manifest entry.')
            seen.add(relative)
            path = root / relative
            if path.resolve() != path:
                raise ValueError('Runtime path mismatch: ' + relative)
            with path.open('rb') as source:
                actual = file_digest(source, 'sha256').hexdigest()
            if actual != expected:
                raise ValueError('Runtime file mismatch: ' + relative)
    except (OSError, ValueError) as error:
        raise RuntimeError('SE100 application integrity could not be verified. '
                           'Restore the verified application package before starting.') from error
