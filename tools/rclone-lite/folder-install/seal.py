#!/usr/bin/env python3
"""Print a deterministic source manifest; review and pin its digest separately.

This reads source files only. It installs, imports and executes no application.
The coordinator builds the protected root-owned release tree from these same
relative paths and supplies the separately approved manifest SHA to install.py.
"""
import hashlib
import json
from pathlib import Path
import stat


def manifest(repository):
    repository = Path(repository).resolve()
    paths = set()
    for directory in ('pi','tools/rclone-lite','tools/rclone-lite/folder-install'):
        paths.update((repository/directory).glob('*.py'))
    paths.add(repository/'pi/VERSION')
    paths.update((repository/'tools/rclone-lite').glob('*.conf.in'))
    for directory in ('tools/rclone-lite/systemd','tools/rclone-lite/folder-install/units'):
        paths.update((repository/directory).glob('*.service'))
        paths.update((repository/directory).glob('*.timer'))
    files = {}
    for path in sorted(paths):
        s = path.lstat()
        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or path.resolve() != path or s.st_size > 8<<20:
            raise ValueError('source_member_needs_review')
        files[str(path.relative_to(repository))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {'schema_version':1,'files':files}


if __name__ == '__main__':
    print(json.dumps(manifest(Path(__file__).resolve().parents[3]),sort_keys=True,separators=(',',':')))
