"""Makes the zip that people download:  python build.py --launcher "QL Clip Studio.exe"

Only what is named in build_files.json gets in. It stops when a file is there that is not on that list, when one of the list is missing, when a program or an archive has other bytes than it
says there, and when a name or a text looks like something that must never be given to anybody. A new file has to be put on the list by hand, which somebody then sees in the pull request."""
import argparse
import hashlib
import io
import json
import os
import re
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLACES = ('app', 'native', 'launcher')
NEVER = re.compile(r'\.(dm_\d+|bsp|pk3|jsonl|mp4|avi|mkv|csv|log|mp3|wav|ogg|flac|db|sqlite|env|pem|key|pdb)$', re.I)
PRIVATE = {'a Steam ID': re.compile(rb'7656119\d{10}'), 'a folder of somebody': re.compile(rb'(?i)[a-z]:[\\/]{1,2}users[\\/]{1,2}(?!public\b)[a-z0-9]|/home/[a-z0-9]|/Users/[a-z0-9]'),
           'a key': re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----(\\[rn]|\s)*(M[A-Z]|b3Bl)[A-Za-z0-9+/=]{30}|\bgh[pousr]_[A-Za-z0-9]{30}|github_pat_\w{20}|discord(app)?\.com/api/webhooks/\d')}


def look(name, raw, deep=0):
    """What must not be in this file, or in an archive inside it."""
    if NEVER.search(name):
        return ['%s: such a file must never be in here' % name]
    wrong = ['%s: %s is in it' % (name, what) for what, x in PRIVATE.items() if x.search(raw) or x.search(raw.replace(b'\0', b''))]
    if raw[:2] == b'PK':
        if deep > 2:
            return wrong + ['%s: too many archives in one another' % name]
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                for i in z.infolist():
                    if not i.is_dir():
                        wrong += look(name + '/' + i.filename, z.read(i), deep + 1)
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as ex:
            wrong.append('%s: cannot be opened (%s)' % (name, ex))
    return wrong


def collect(here=HERE):
    """({file: what is in it}, what is wrong). build_files.json: {file: SHA-256 of a program or an archive, or null for a text}."""
    with open(os.path.join(here, 'build_files.json'), encoding='utf-8') as f:
        listed = json.load(f)
    there, raw, wrong = set(), {}, []
    for place in PLACES:
        for d, sub, names in os.walk(os.path.join(here, place)):
            sub[:] = [x for x in sub if x != '__pycache__']
            there |= {os.path.relpath(os.path.join(d, n), here).replace(os.sep, '/') for n in names}
    wrong += ['%s: not in build_files.json' % k for k in sorted(there - set(listed))] + ['%s: missing' % k for k in sorted(set(listed) - there)]
    for k in sorted(there & set(listed)):
        with open(os.path.join(here, *k.split('/')), 'rb') as f:
            raw[k] = f.read()
        if listed[k] and hashlib.sha256(raw[k]).hexdigest() != listed[k]:
            wrong.append('%s: not the bytes that build_files.json names' % k)
        elif not listed[k] and b'\0' in raw[k]:
            wrong.append('%s: not a text, so build_files.json has to name its SHA-256' % k)
        wrong += look(k, raw[k])
    return raw, wrong


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--launcher', help='QL Clip Studio.exe, built from launcher/')
    p.add_argument('--check', action='store_true', help='only say whether everything is as it should be')
    a = p.parse_args()
    raw, wrong = collect()
    if wrong:
        sys.exit('No zip was made.\n' + '\n'.join(wrong))
    if a.check:
        return print('%d files, all of them as they should be' % len(raw))
    if not a.launcher:
        p.error('--launcher is missing')
    out = {k: v for k, v in raw.items() if k.startswith('app/')}
    out['app/files.json'] = json.dumps({k[4:]: hashlib.sha256(v).hexdigest() for k, v in out.items()}, indent=1).encode()
    for k, path in (('QL Clip Studio.exe', a.launcher), ('Read me.txt', os.path.join(HERE, 'Read me.txt')), ('LICENSE.txt', os.path.join(HERE, 'LICENSE'))):
        with open(path, 'rb') as f:
            out[k] = f.read()
        wrong += look(k, out[k])
    if wrong:
        sys.exit('No zip was made.\n' + '\n'.join(wrong))
    out.update({'app/analyzer/source/' + k[7:]: v for k, v in raw.items() if k.startswith('native/')})      # the GPL wants the source beside the programs
    version = re.search(rb"^VERSION = '([\d.]+)", raw['app/studio.py'], re.M)[1].decode()
    os.makedirs(os.path.join(HERE, 'dist'), exist_ok=True)
    path = os.path.join(HERE, 'dist', 'QL_Clip_Studio_%s.zip' % version)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for k in sorted(out):
            z.writestr('QL Clip Studio/' + k, out[k])
    with open(path, 'rb') as f:
        print(path, hashlib.sha256(f.read()).hexdigest())


if __name__ == '__main__':
    main()
