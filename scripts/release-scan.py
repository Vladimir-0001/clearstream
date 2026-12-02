"""Source boundary check for a public export. Reports file paths and rule names, never matched values.

Usage: python3 scripts/release-scan.py [ROOT] [--denylist FILE]

The public rules below are generic. Installation-specific patterns (your machine names, domain, account names,
LAN addresses) belong in a private denylist file that stays outside the repository: pass it with --denylist or set
CLEARSTREAM_RELEASE_DENYLIST. One Python regex per line, case-insensitive unless the line starts with "cs:";
blank lines and lines starting with "#" are ignored.
"""
import os
import re
import sys
from pathlib import Path

SKIP = {'.git', '.venv', 'node_modules', '__pycache__', '.pytest_cache', 'runtime', 'artifacts', 'volumes'}
FORBIDDEN = {'.env', 'USER.md', 'AGENTS.md', 'bootstrap-token', 'id_rsa', 'id_ed25519'}
FORBIDDEN_SUFFIX = {'.db', '.sqlite', '.sqlite3', '.pem', '.p12', '.key', '.keystore', '.jks'}
PATTERNS = {
    'private-key': rb'-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----',
    'github-token': rb'gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,}',
    'cloud-key': rb'AKIA[A-Z0-9]{16}|AIza[0-9A-Za-z_-]{35}',
    'slack-token': rb'xox[abprs]-[A-Za-z0-9-]{10,}',
    'jwt': rb'eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}',
    'wireguard-private-key': rb'(?i)PrivateKey\s*=\s*[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=',
    'home-path': rb'/home/(?!user/|runner/|app/|node/)[a-z][a-z0-9_-]{1,31}/',
}
# Joins 'abc' + 'def' style literals so values split across string concatenation still match.
CONCAT = re.compile(rb"""(['"])\s*\+\s*(['"])""")


def load_denylist(path):
    rules = []
    if not path:
        return rules
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.rstrip('\n')
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        flags = re.I
        if line.startswith('cs:'):
            line, flags = line[3:], 0
        rules.append((f'private-denylist:{number}', re.compile(line.encode(), flags)))
    return rules


def scan(root, denylist=None):
    rules = [(name, re.compile(p)) for name, p in PATTERNS.items()] + load_denylist(denylist)
    failures, count = [], 0
    for p in sorted(root.rglob('*')):
        rel = p.relative_to(root)
        if any(part in SKIP for part in rel.parts):
            continue
        if p.is_symlink():
            failures.append((str(rel), 'symlink'))
            continue
        if not p.is_file():
            continue
        count += 1
        if p.name in FORBIDDEN or p.suffix in FORBIDDEN_SUFFIX:
            failures.append((str(rel), 'prohibited-file'))
        data = p.read_bytes()
        binary = b'\0' in data[:8192]
        joined = CONCAT.sub(b'', data)
        name = str(rel).encode()
        for rule, pattern in rules:
            if binary:
                # random bytes in compressed fonts/images can spell a short word; only longer matches count there
                hit = any(len(m.group(0)) > 4 for m in pattern.finditer(data))
            else:
                hit = pattern.search(data) or pattern.search(joined)
            if hit or (rule.startswith('private') and pattern.search(name)):
                failures.append((str(rel), rule))
    return count, failures


if __name__ == '__main__':
    args = sys.argv[1:]
    denylist = os.environ.get('CLEARSTREAM_RELEASE_DENYLIST')
    if '--denylist' in args:
        i = args.index('--denylist')
        denylist = args[i + 1]
        del args[i:i + 2]
    count, failures = scan(Path(args[0] if args else '.'), denylist)
    for name, rule in failures:
        print(f'{rule}: {name}')
    print(f'Checked {count} files with {"a private denylist" if denylist else "public rules only"}; '
          f'{len(failures)} boundary findings')
    raise SystemExit(bool(failures))
