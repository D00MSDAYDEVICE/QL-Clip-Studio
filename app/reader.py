"""Reads a demo with the analyzer's own reader (qla_extract) for the app's checks and for best plays, and says so when that does not
work. A demo that cannot be read must never look like a demo in which nothing happened."""
import json
import math
import os
import re
import shutil
import struct
import subprocess

STEP_MS = 25                    # Quake Live servers send 40 pictures of the game a second, and every check is made for that
DENSE = 60                      # pictures a second: above this a recording is thinned out for best plays
LOST = 0.05                     # share of the time that may be missing. In 25 demos it was 0.1% on average and 1% at most
JUDGED = (36, 44)               # outside of this nobody is judged: the checks count snapshots, and they were only ever tried with 40


class Unreadable(RuntimeError):
    """The demo could not be read, with the reason in plain words. fault: whose it is, the demo's own ('input'), or of the reader that stopped at it ('reader'), or of this PC and its
    programs ('program')."""
    def __init__(self, text='', fault='input'):
        super().__init__(text)
        self.fault = fault


def reason(ex):
    """An error in one line, in plain words where there are any."""
    if isinstance(ex, MemoryError):
        return 'there was not enough memory for it'
    text = ' '.join(str(ex).split())[:300]
    return text if isinstance(ex, RuntimeError) and text else ('%s: %s' % (type(ex).__name__, text)).rstrip(': ')


def code_text(code):
    """An exit code the way Windows shows it: 0xC0000005 instead of -1073741819."""
    if code is None:
        return 'no exit code'
    if code < 0 and code > -100:
        return 'signal %d' % -code
    return 'code %d' % code if 0 <= code < 1000 else 'code 0x%08X' % (code & 0xFFFFFFFF)


def times(folder):
    """(pictures a second, how many pictures, first time, last time, the share of the time that is in no picture) of an extracted demo, without loading it. A picture has to come
    after the one before; one that does not counts as a hole too."""
    steps, n, first, last = {}, 0, None, None
    with open(os.path.join(folder, 'pov.csv'), encoding='utf-8', errors='replace') as f:
        next(f, '')
        for line in f:
            p = line.split(',', 2)
            if len(p) < 3:
                continue
            try:
                t = int(p[1])
            except ValueError:
                continue
            if last is not None:
                steps[max(0, t - last)] = steps.get(max(0, t - last), 0) + 1
            first, last, n = t if first is None else first, t, n + 1
    good = {ms: k for ms, k in steps.items() if ms > 0}
    if not good:
        return 0, n, first, last, 1.0
    half, seen, usual = sum(good.values()) / 2, 0, 0
    for ms in sorted(good):
        seen += good[ms]
        if seen >= half:
            usual = ms
            break
    lost = sum((ms - usual) * k for ms, k in good.items() if ms > 1.5 * usual) + usual * steps.get(0, 0)
    return round(1000 / usual), n, first, last, lost / max(1, sum(ms * k for ms, k in good.items()))


def thin(folder):
    """Leaves one picture per 25 ms, line by line, so that even a huge recording needs little memory. What happened in between is moved to
    the next picture that is left."""
    keep, nxt = [], None
    pov, ents, evs = (os.path.join(folder, x) for x in ('pov.csv', 'ents.csv', 'events.csv'))

    def rewrite(path, line_for):
        tmp = path + '.part'
        with open(path, encoding='utf-8', errors='replace') as a, open(tmp, 'w', encoding='utf-8') as b:
            b.write(next(a, ''))
            for line in a:
                p = line.split(',', 2)
                try:
                    out = line_for(p, line) if len(p) == 3 else None
                except ValueError:
                    out = None
                if out:
                    b.write(out)
        os.replace(tmp, path)

    def first(p, line):
        nonlocal nxt
        t = int(p[1])
        if nxt is not None and nxt - 10000 < t < nxt:
            return None
        nxt = (t if nxt is None or not 0 <= t - nxt < STEP_MS else nxt) + STEP_MS
        keep.append(t)
        return line
    rewrite(pov, first)
    have = set(keep)
    rewrite(ents, lambda p, line: line if int(p[1]) in have else None)
    import bisect
    keep.sort()

    def later(p, line):
        i = bisect.bisect_left(keep, int(p[1]))
        return '%s,%d,%s' % (p[0], keep[min(i, len(keep) - 1)], p[2]) if keep else None
    if os.path.isfile(evs):
        rewrite(evs, later)


def readable(path):
    """How much of the file is in order, 0 to 1. A demo is a chain of messages, each with its length in front. The reader stops without a
    word where that chain breaks, so the rest of the match would be missing and nobody would know."""
    size, at = os.path.getsize(path), 0
    with open(path, 'rb') as f:
        while True:
            h = f.read(8)
            if not h:
                return 1.0                               # it ends early, as after a crash of the game: everything that is there was read
            if len(h) < 8:
                return at / size                         # cut off in the middle of a header
            number, n = struct.unpack('<ii', h)
            if n == -1:
                return 1.0
            if not 0 < n <= 65536 or at + 8 + n > size:         # a message that is longer than what is left of the file
                return at / size
            at += 8 + n
            f.seek(n, 1)


def read(path, extractor, tmp):
    """Extracts a demo into tmp. Returns (the local copy, dict(rate, thinned, damaged)). Raises Unreadable with the reason."""
    local = os.path.join(tmp, 'demo' + os.path.splitext(path)[1].lower())
    try:
        shutil.copyfile(path, local)
    except OSError as ex:
        raise Unreadable('the file cannot be opened (%s)' % (ex.strerror or type(ex).__name__), 'program')
    try:
        p = subprocess.run([extractor, local, tmp], capture_output=True, timeout=600, creationflags=0x08000000 if os.name == 'nt' else 0)
    except subprocess.TimeoutExpired:
        raise Unreadable('reading it took longer than 10 minutes', 'program')
    except OSError as ex:
        raise Unreadable('the demo reader could not start (%s). Security software may have blocked it' % (ex.strerror or type(ex).__name__), 'program')
    said = p.stderr.decode('utf-8', 'replace').strip()
    if p.returncode:
        raise Unreadable('the demo reader stopped with %s%s' % (code_text(p.returncode), ': ' + said[-160:].replace('\n', ' ') if said else ''), 'reader')
    try:
        with open(os.path.join(tmp, 'meta.txt'), encoding='utf-8', errors='replace') as f:
            whole = bool(re.search(r'^snapshots=\d+\s*$', f.read(), re.M))
        rate, n, first, last, lost = times(tmp)
    except OSError:
        raise Unreadable('the demo reader left nothing behind', 'program')
    if not whole:
        raise Unreadable('the demo reader stopped halfway. The disk may be full', 'program')
    if not n:
        raise Unreadable('there is no play in it. It may be damaged, or not fully downloaded yet')
    part, note = readable(local), os.environ.get('QLCS_RESULTS')
    if part < 0.98 and note:
        with open(note, 'a', encoding='utf-8') as f:
            f.write(json.dumps(dict(file=path, error='', part='only the first %d%% of it can be read, the rest is damaged' % (100 * part))) + '\n')
    if rate > DENSE:
        thin(tmp)
    return local, dict(rate=rate, thinned=rate > DENSE, damaged=bool(re.search(r'\bcorrupt\b|parse err', said)), lost=round(lost, 4))


AGAIN = {'4': 400, '5': 400, '8': 60}          # ms: grenades, rockets, plasma


def shots_tool(extractor):
    return os.path.join(os.path.dirname(extractor), 'qla_shots' + os.path.splitext(extractor)[1])


def reads_missiles(extractor):
    try:
        return subprocess.run([shots_tool(extractor)], capture_output=True, timeout=60, creationflags=0x08000000 if os.name == 'nt' else 0).returncode == 1       # it says how to use it
    except (OSError, subprocess.SubprocessError):
        return False


def pauses(folder):
    """When the match was stopped by a timeout, as the server says it (configstring 669 holds when it began, and is empty when play goes on): [(from, to)]."""
    out, since = [], None
    def paused(x):
        return x.strip().strip('"').strip() not in ('', '0')
    try:
        with open(os.path.join(folder, 'meta.txt'), encoding='utf-8', errors='replace') as f:
            if any(paused(x[7:]) for x in f if x.startswith('cs 669 ')):
                since = 0
        with open(os.path.join(folder, 'cmds.txt'), encoding='utf-8', errors='replace') as f:
            for line in f:
                p = line.rstrip('\n').split('\t', 2)
                if len(p) == 3 and p[2].startswith('cs 669 ') and p[1].lstrip('-').isdigit():
                    if paused(p[2][7:]):
                        since = int(p[1]) if since is None else since
                    elif since is not None:
                        out, since = out + [(since, int(p[1]))], None
    except OSError:
        return []
    return out + ([(since, math.inf)] if since is not None else [])


def missiles(demo, extractor, tmp):
    """{client: [(when it was fired, weapon, where it began, speed in x, y, z)]} of every rocket, grenade and plasma ball, or None when that program is not there or cannot
    run. The rest of the demo is read all the same.
    While a match is paused the server moves the time at which a rocket in the air began, 40 times a second, so that it looks like a new one each time: 5,140 for one rocket in one
    demo. Nobody can shoot then, so nothing of a pause counts, and neither does the same rocket once more."""
    import csv

    import numpy as np
    out, path = {}, os.path.join(tmp, 'shots.csv')
    try:
        subprocess.run([shots_tool(extractor), demo, path], capture_output=True, timeout=300, check=True, creationflags=0x08000000 if os.name == 'nt' else 0)
        with open(path, encoding='ascii', errors='replace', newline='') as f:
            rows = list(csv.reader(f))[1:]
        if not rows or rows[-1][:1] != ['end'] or rows[-1][1:2] not in (['whole'], ['early']):      # it stopped at something it could not read
            return None
        stops, last = pauses(tmp), {}
        for t, start, owner, gun, *x in rows[:-1]:
            again, last[owner, gun, *x] = int(t) - last.get((owner, gun, *x), -math.inf) < AGAIN.get(gun, 0), int(t)      # from the same spot the same way, sooner than that gun can fire
            if again or any(a <= int(t) <= b for a, b in stops):
                continue
            if int(t) - int(start) <= 150:                             # it may have come into view long after it was fired
                x = np.array([float(z) for z in x])
                out.setdefault(int(owner), []).append((int(start) + 50, int(gun), x[:3], x[3:]))      # the server lets them begin 50 ms ahead
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return out


def judged(info):
    """'' when the checks are made for this recording, else why nobody in it can be judged."""
    if not info['rate']:
        return 'it cannot be told at how many pictures a second it was recorded, so nobody in it can be judged'
    if not JUDGED[0] <= info['rate'] <= JUDGED[1]:
        return 'it was recorded at %d pictures a second. The checks are made for 40, so nobody in it can be judged' % info['rate']
    if info.get('lost', 0) > LOST:
        return '%d%% of the match is missing from the recording, in many small holes, so nobody in it can be judged' % round(100 * info['lost'])
    return ''


def on_purpose(why):
    """Whether this reason is a decision (see judged), and not something that went wrong."""
    return why.endswith('nobody in it can be judged')


def guard():
    """In a helper of the released analyzer: refuses a recording the analyzer is not made for before it is loaded. It would give wrong
    results, and at 500 pictures a second one demo needs more memory than most PCs have. Every other demo goes through untouched."""
    import qla_analyze as A
    if getattr(A, 'guarded', False):
        return
    real, A.guarded = A.analyze_demo, True

    def analyze_demo(outdir, demo_path, bsp=None):
        rate = times(outdir)[0]
        if rate > DENSE:
            raise Unreadable(judged(dict(rate=rate)))
        return real(outdir, demo_path, bsp)
    A.analyze_demo = analyze_demo


def team_size(d):
    """How many play on the bigger team most of the time, so 4 for a 4 against 4: 1 for duels, None where there are no teams."""
    if d.mode == 'Duel':
        return 1
    seen = []
    for t in range(int(d.t0) + 5000, int(d.t1), 15000):
        teams = [d.team_at(c, t) for c in list(d.pinfo) if d.info_at(c, t).get('n')]
        a, b = teams.count(1), teams.count(2)
        if a and b:
            seen.append(max(a, b))
    return sorted(seen)[len(seen) // 2] if seen else None
