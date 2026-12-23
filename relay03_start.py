"""Run from the existing private launcher after it prepares its token map.
Replace the relay script argument with /trusted/relay03_start.py ENTRY RELAY.
Keep all receive flags. ENTRY is the absolute path of collector03.entry.json.
"""
import json
import os
import re
import stat
import sys
from pathlib import Path

KEY = 'AIJIJU_COLLECTOR_TOKENS'
DEVICE = 'collector-03'


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate device')
    return result


def merged(current, path):
    old = json.loads(current, object_pairs_hook=unique)
    if not isinstance(old, dict) or not old or not all(
            name and isinstance(token, str) and token.strip() for name, token in old.items()):
        raise ValueError('invalid existing device map')
    if not path.is_absolute():
        raise ValueError('absolute path required')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077
                or st.st_uid not in (0, os.geteuid()) or st.st_size > 512):
            raise ValueError('unsafe entry')
        entry = json.load(f, object_pairs_hook=unique)
    if not isinstance(entry, dict) or set(entry) != {DEVICE} or not re.fullmatch(
            r'[a-zA-Z0-9_-]{43}', entry[DEVICE]):
        raise ValueError('wrong entry')
    token = entry[DEVICE]
    if DEVICE in old and old[DEVICE] != token:
        raise ValueError('rotation refused')
    if any(v == token and k != DEVICE for k, v in old.items()):
        raise ValueError('shared key refused')
    old[DEVICE] = token
    return json.dumps(old)


if __name__ == '__main__':
    try:
        entry, relay, *args = sys.argv[1:]
        target = Path(relay).resolve(strict=True)
        if target != Path.cwd()/'relay_T_v0.1.0.py' or args[:1] != ['receive']:
            raise ValueError()
        os.environ[KEY] = merged(os.environ[KEY], Path(entry))
    except Exception:
        sys.exit('relay configuration invalid; restore previous launcher')
    os.execv(sys.executable, [sys.executable, str(target), *args])
