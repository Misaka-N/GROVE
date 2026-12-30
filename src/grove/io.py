"""Small durable file helpers. Files are evidence; SQLite owns control state."""
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n'
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.'+path.name)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text); f.flush(); os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def read_json(path):
    return json.loads(Path(path).read_text())


def digest_tree(path):
    root = Path(path)
    digest = hashlib.sha256()
    for file in sorted(root.rglob('*')):
        if file.is_symlink(): raise ValueError('Symlinks are not accepted in frozen evidence')
        if file.is_dir(): continue
        if not file.is_file(): raise ValueError('Only regular files are accepted')
        digest.update(str(file.relative_to(root)).encode()+b'\0')
        with file.open('rb') as f:
            for chunk in iter(lambda: f.read(1024*1024), b''): digest.update(chunk)
        digest.update(b'\0')
    return digest.hexdigest()


def freeze_tree(source, target):
    source = Path(source)
    if source.is_symlink() or not source.is_dir(): raise ValueError('Expected an ordinary directory')
    before = digest_tree(source)
    shutil.copytree(source, target)
    if before != digest_tree(target) or before != digest_tree(source):
        raise ValueError('Source changed during freezing; submit again after writes stop')
    return before


def contained(root, relative):
    root = Path(root).resolve()
    path = root/relative
    path.resolve().relative_to(root)
    if any(p.is_symlink() for p in [path, *path.parents] if p != root and root in p.parents):
        raise ValueError('Symlink path is not permitted')
    return path
