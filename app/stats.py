"""What the matches in the demos say about how people play: kills, deaths, accuracy, damage, wins. All of it is the server's own count, as it stood on the scoreboard. It has nothing to do with
the checks for cheating and never says anything about them.

A small program of its own (qla_stats, on Uber Demo Tools) writes down what the server announced; `matches` makes one row out of every match, and `board` adds the matches of a person up."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time

VERSION = 3
STORE = 'studio_stats.jsonl'
CHAT = 'studio_chat.jsonl'               # what people wrote, one line for each demo. Only to search in: no check reads it, and it is in no report
GUNS = ('GA', 'MG', 'SG', 'GL', 'RL', 'LG', 'RG', 'PG', 'BFG', 'GH', 'NG', 'PX', 'CG', 'HMG')      # weapon 1, 2, 3... of the game
NAMES = dict(GA='Gauntlet', MG='Machine gun', SG='Shotgun', GL='Grenades', RL='Rockets', LG='Lightning gun', RG='Railgun', PG='Plasma gun', BFG='BFG', GH='Hook', NG='Nailgun', PX='Mines', CG='Chaingun', HMG='Heavy machine gun', TF='Telefrags', OT='Anything else')
HOW = {1: 'SG', 2: 'GA', 3: 'MG', 4: 'GL', 5: 'GL', 6: 'RL', 7: 'RL', 8: 'PG', 9: 'PG', 10: 'RG', 11: 'LG', 12: 'BFG', 13: 'BFG',
       18: 'TF', 23: 'NG', 24: 'CG', 25: 'PX', 31: 'LG', 32: 'HMG', 33: 'RG'}      # how somebody was killed, by the game's number
TYPES = {0: 'FFA', 1: 'Duel', 2: 'Race', 3: 'TDM', 4: 'Clan Arena', 5: 'CTF', 6: 'One Flag', 8: 'Harvester', 9: 'Freeze Tag', 10: 'Domination', 11: 'Attack & Defend', 12: 'Red Rover'}
TEAMS = (3, 4, 5, 6, 8, 9, 10, 11)
AT_ONCE = ('LG', 'RG', 'HMG', 'MG')                     # these hit in the same moment they are fired. Of a rail at most one hit counts, as on the scoreboard
FLYING = ('RL', 'PG')                                   # these hit later. Grenades and the shotgun are left out: for them this is not what the scoreboard says
FEW = dict(RL=10, RG=10)                                 # with fewer shots (30 of the others) an accuracy worked out here says nothing
WARMUP = ('PRE_GAME', 'COUNT_DOWN')

# Where the numbers stand in a row of the scoreboard, after client and team: score, time, kills, deaths, accuracy, and what only this mode has.
ROWS = dict(
    scores_ca=dict(first=4, each=16, team=(2, 3), score=0, time=2, kills=3, deaths=4, acc=5, dmg=8, imp=9, exc=10, gau=11),
    scores_ctf=dict(first=38, each=17, team=(36, 37), score=0, time=2, kills=3, deaths=4, acc=5, imp=7, exc=8, gau=9, dfd=10, ass=11, cap=12),
    scores_tdm=dict(first=32, each=15, team=(30, 31), score=0, time=2, kills=3, deaths=4, acc=5, imp=7, exc=8, gau=9, dmg=12),
    scores_ft=dict(first=32, each=17, team=(30, 31), score=0, time=2, kills=3, deaths=4, acc=5, imp=7, exc=8, thw=10, dmg=13))
EXTRA = ('imp', 'exc', 'gau', 'dfd', 'ass', 'cap', 'thw')


class Broken(RuntimeError):
    """The small program could not read this demo."""


def clean(name):
    return re.sub(r'\^.', '', name or '').strip() or '?'


def info(text):
    p = text.strip().strip('"').split('\\')
    p = p[1:] if p and p[0] == '' else p
    return dict(zip(p[::2], p[1::2]))


def ints(words):
    out = []
    for w in words:
        try:
            out.append(int(w))
        except ValueError:
            out.append(0)
    return out


def matches(text):
    """The matches of one demo from what qla_stats wrote, one row each. Only what was played counts: not the warm-up, and nothing of a match that was broken off and begun again."""
    lines = [x.split('\t') for x in text.split('\n') if x]
    if not lines or lines[-1][0] != 'end':
        raise Broken('the end is missing')
    if lines[-1][2] == '0':
        raise Broken('there is no picture in it that can be read')
    out, m = [], None
    for x in lines:
        if x[0] == 'g':
            if m:
                out += m.all()
            m = Match(int(x[1]))
        elif m and x[0] == 's':
            m.config(None, int(x[1]), x[2])
        elif m and x[0] == 'c':
            m.command(int(x[1]), x[2])
        elif m and x[0] == 'k':
            m.kill(*map(int, x[1:5]))
        elif m and x[0] == 'a':
            m.fired(*map(int, x[1:]))
        elif m and x[0] == 'p':
            m.seen(int(x[1]), int(x[2]))
        elif m and x[0] == 'end':
            m.last = int(x[3])
            out += m.all()
    return out


def chat(text):
    """What was written in one demo, from what qla_stats wrote: dict(people=[[key, name]], says=[[server time, ms since the beginning, who, to the team only, text]], map, host, at), or None when nobody wrote."""
    who, people, index, says, first, head = {}, [], {}, [], None, {}
    for x in (x.split('\t', 2) for x in text.split('\n') if x):
        if x[0] == 'g':
            who = {}
        elif x[0] in 'pa' and first is None:
            first = int(x[1])
        elif x[0] in 'sc' and len(x) == 3:
            i, s = (x[1], x[2]) if x[0] == 's' else (x[2].split(' ', 2) + ['', ''])[1:3] if x[2].startswith('cs ') else ('', '')
            if i == '0':
                head.update({k: v for k, v in info(s).items() if k in ('mapname', 'sv_hostname', 'g_levelStartTime') and v})
            elif i.isdigit() and 529 <= int(i) < 593:
                who[int(i) - 529] = info(s)
        elif x[0] == 'h' and len(x) == 3:
            m = re.match(r't?chat "?(\d\d) (.*?)\x19: (.*?)"?$', x[2])
            said = re.sub(r'\^\d', '', m[3]).strip() if m else ''
            if not said:
                continue
            p = who.get(int(m[1])) or {}
            name, sid = clean(p.get('n') or re.sub(r'\x19|\(|\)', '', m[2])), p.get('st') or ''
            k = 'steam:' + sid if sid and sid != '0' else 'name:' + name.lower()
            if (k, name) not in index:
                index[k, name] = len(people)
                people.append([k, name])
            t = int(x[1])
            says.append([t, max(0, t - (t if first is None else first)), index[k, name], int(x[2].startswith('tchat')), said])
    at = head.get('g_levelStartTime', '')
    return dict(people=people, says=says, map=head.get('mapname', '').lower(), host=clean(head.get('sv_hostname')), at=int(at) if at.isdigit() else 0) if says else None


class Match:
    def __init__(self, me):
        self.me, self.who, self.head, self.state, self.team = me, {}, {}, '', {}
        self.first, self.last, self.start, self.over, self.finished = None, 0, None, False, []
        self.clear()

    def clear(self):
        self.rows, self.order, self.guns, self.took, self.acc, self.dead, self.score = {}, [], {}, {}, {}, [], {6: None, 7: None}
        self.shots, self.own, self.shot_at = {}, None, {}

    def key(self, c):
        p = self.who.get(c)
        if not p:
            return None
        sid = p.get('st') or ''
        return ('steam:' + sid if sid and sid != '0' else 'name:' + clean(p.get('n')).lower(), clean(p.get('n')))

    def config(self, t, i, s):
        s = s.strip().strip('"')
        if i == 0:
            head = dict(self.head, **info(s))
            new = head.get('g_gameState', '')
            if new != self.state:
                if t is not None and self.state:                         # it begins now, or it is over and the next warm-up begins. What was before is a match only if it was played to its end
                    if self.over and self.state not in WARMUP:
                        self.finished.append(self.done())
                    self.clear()
                    self.over, self.first = False, t
                if new == 'IN_PROGRESS' and t is not None and self.state:
                    self.start = t
                self.state = new
            self.head = head
        elif i in (6, 7):
            if s.lstrip('-').isdigit() and not (self.over and self.rows):      # after the end they are only set back
                self.score[i] = int(s)
        elif i == 14:
            self.over = self.over or t is not None and s == '1'      # one that was there from the beginning can be left over from the match before
        elif 529 <= i < 593:
            p = info(s)
            if p.get('n') and 'skill' not in p:                          # a skill: that is a bot
                self.who[i - 529] = p
            else:
                self.who.pop(i - 529, None)

    def command(self, t, s):
        self.last = max(self.last, t)
        w = s.split(' ', 2)
        if w[0] == 'cs' and len(w) == 3 and w[1].isdigit():
            return self.config(t, int(w[1]), w[2])
        a = s.split()
        if a[0] in ROWS:
            self.table(a)
        elif a[0] in ('castats', 'tdmstats', 'ctfstats') and len(a) > 6 and a[1].isdigit() and int(a[1]) < len(self.order):
            self.over = True                                             # these only come at the very end
            c, v = self.order[int(a[1])], ints(a)
            k = self.key(c)
            if not k or c not in self.rows:
                return
            dmg, took = {'castats': (2, 3), 'tdmstats': (5, 6), 'ctfstats': (3, 4)}[a[0]]
            self.took[k] = v[took]
            self.rows[c][1]['dmg'] = v[dmg]
            if a[0] == 'castats' and len(v) >= 32:
                self.guns[k] = {g: (v[4 + 2 * i], v[5 + 2 * i]) for i, g in enumerate(GUNS) if v[4 + 2 * i] or v[5 + 2 * i]}
        elif a[0] == 'scores_duel' and len(a) > 2 and a[1].isdigit() and len(a) == 2 + int(a[1]) * 91:
            self.duel(ints(a))
        elif a[0] == 'acc' and self.pov is not None:
            self.acc[self.pov] = (t, ints(a[1:]))

    pov = None

    def seen(self, t, c):
        self.first = t if self.first is None else self.first
        self.last, self.pov = max(self.last, t), c

    def fired(self, t, c, state, hits, *ammo):
        """Counts shots by the ammunition that is gone, and hits by the game's own count of them, only for whoever recorded this. The server tells the accuracy of each weapon only in matches
        with about a dozen people or fewer."""
        now, old = (state, hits, ammo), self.own
        self.own = now if c == self.me else None
        if not self.own or not old or state or old[0] or self.state in WARMUP or self.over:
            return
        gone = {g: a - b for g, a, b in zip(GUNS, old[2], ammo) if 0 < a - b <= 6}
        for g, n in gone.items():
            self.shots.setdefault(g, [0, 0])[0] += n
            self.shot_at[g] = t
        left = hits - old[1]
        if left <= 0:                                                    # a team mate counts backwards
            return
        for g in AT_ONCE:
            if g in gone:
                n = min(left, gone[g])
                self.shots[g][1] += n
                left = 0 if g == 'RG' else left - n
        if 'SG' in gone:                                                 # every pellet counts
            return
        late = [g for g in self.shot_at if g not in AT_ONCE and g != 'SG' and t - self.shot_at[g] <= 4000]
        if left > 0 and late:
            self.shots[max(late, key=self.shot_at.get)][1] += 1          # one rocket that hurts two people is one hit

    def table(self, a):
        r, v = ROWS[a[0]], ints(a)
        first, each = r['first'], r['each']
        n, rest = divmod(len(v) - first, each)
        if n < 1 or rest:                                                # another layout, as in older demos: nothing is guessed
            return
        self.score = {6: v[r['team'][0]], 7: v[r['team'][1]]}
        self.order = []
        for i in range(n):
            at = first + i * each
            c, side, k = v[at], v[at + 1], None
            self.order.append(c)
            k = self.key(c)
            if k:
                self.rows[c] = (k, dict({x: v[at + 2 + p] for x, p in r.items() if x not in ('first', 'each', 'team')}, side=side))

    def duel(self, v):
        self.order = []
        for i in range(v[1]):
            at = 2 + i * 91
            c, k = v[at], None
            self.order.append(c)
            k = self.key(c)
            if not k:
                continue
            z = v[at + 1:at + 91]
            self.rows[c] = (k, dict(score=z[0], time=z[2], kills=z[3], deaths=z[4], acc=z[5], dmg=z[7], imp=z[8], exc=z[9], gau=z[10], side=0))
            self.guns[k] = {g: (z[22 + 5 * j], z[24 + 5 * j], z[20 + 5 * j], z[21 + 5 * j]) for j, g in enumerate(GUNS) if z[21 + 5 * j]}

    def kill(self, t, a, b, how):
        self.last = max(self.last, t)
        if self.state in WARMUP or any(x[2] == b and t - x[0] < 1000 for x in self.dead[-8:]):      # nobody dies twice within a second: the same news, sent again
            return
        self.dead.append((t, a, b, HOW.get(how, 'OT'), self.key(a), self.key(b), (self.who.get(a) or {}).get('t'), (self.who.get(b) or {}).get('t')))

    def all(self):
        """The matches of this beginning that were played, also one that goes on when the recording stops."""
        return [m for m in self.finished + ([] if self.state in WARMUP else [self.done()]) if m]

    def done(self):
        h = self.head
        if not h.get('mapname') or self.first is None:
            return None
        kind = int(h['g_gametype']) if h.get('g_gametype', '').isdigit() else -1
        people, index, rows = [], {}, []

        def at(k):
            if k[0] not in index:
                index[k[0]] = len(people)
                people.append(list(k))
            return index[k[0]]
        for c, (k, x) in self.rows.items():
            if x['side'] == 3 or not (x['kills'] or x['deaths'] or x['score'] or x.get('dmg')):      # somebody who watched
                continue
            i, g = at(k), {n: list(z) for n, z in self.guns.get(k, {}).items()}
            row = dict(p=i, side=x['side'], score=x['score'], k=x['kills'], d=x['deaths'], mins=x['time'], acc=x['acc'], guns=g)
            row.update({n: x[n] for n in ('dmg', *EXTRA) if x.get(n)})
            if k in self.took:
                row['took'] = self.took[k]
            old = next((r for r in rows if r['p'] == i), None)
            if old:                                                      # came back on another place
                rows.remove(old)
                row = max(old, row, key=lambda r: r['mins'])
            rows.append(row)
        # the accuracy of whoever's own view it is, for the modes that do not tell it at the end
        me = self.key(self.me)
        if me and me[0] in index and self.acc.get(self.me):
            r = next((r for r in rows if r['p'] == index[me[0]]), None)
            t, v = self.acc[self.me]                                      # the server only tells it now and then, so an early one is not the match
            if r is not None and not r['guns'] and t - self.first > .7 * (self.last - self.first):
                r['guns'] = {g: [a] for g, a in zip(GUNS, v[1:]) if a}
        if me and me[0] in index:
            r = next((r for r in rows if r['p'] == index[me[0]]), None)
            if r is not None:                                            # what the server told goes first
                r['guns'].update({g: [round(100 * h / n)] for g, (n, h) in self.shots.items() if g in AT_ONCE + FLYING and g not in r['guns'] and n >= FEW.get(g, 30)})
        kills = {}
        for _, a, b, gun, ka, kb, ta, tb in self.dead:
            if ka and kb and a != b and not (kind in TEAMS and ta == tb and ta in ('1', '2')):
                q = at(ka), at(kb), gun
                kills[q] = kills.get(q, 0) + 1
        if not rows and not kills:
            return None
        red, blue = self.score[6], self.score[7]
        stamp = int(h['g_levelStartTime']) if h.get('g_levelStartTime', '').isdigit() else 0
        return dict(map=h['mapname'].lower(), kind=kind, mode=clean(h.get('g_factoryTitle') or TYPES.get(kind, 'Not known')), host=clean(h.get('sv_hostname')), at=stamp, secs=round((self.last - (self.start if self.start is not None else self.first)) / 1000), whole=self.start is not None, over=self.over,
                    red=red, blue=blue, by=me[0] if me else '', people=people, rows=rows, kills=[[*q, n] for q, n in kills.items()])


def tool(extractor):
    return os.path.join(os.path.dirname(extractor), 'qla_stats' + os.path.splitext(extractor)[1])


def works(extractor):
    try:
        return subprocess.run([tool(extractor)], capture_output=True, timeout=60, creationflags=0x08000000 if os.name == 'nt' else 0).returncode == 1       # it says how to use it
    except (OSError, subprocess.SubprocessError):
        return False


def read(path, extractor):
    """matches() and chat() of one demo."""
    fd, tmp = tempfile.mkstemp(prefix='qlcs_s_')
    os.close(fd)
    try:
        p = subprocess.run([tool(extractor), path, tmp], capture_output=True, timeout=300, creationflags=0x08000000 if os.name == 'nt' else 0)
        with open(tmp, encoding='utf-8', errors='replace') as f:
            text = f.read()
        if p.returncode or not text:
            raise Broken('the demo could not be read')
        return matches(text), chat(text)
    finally:
        os.remove(tmp)


def main(extractor, folder, reports, workers, listed):
    """Reads the demos on the list and adds one line for each to the store."""
    import helpers
    with open(listed, encoding='utf-8') as f:
        todo = [((x, x), (os.path.join(folder, x), extractor)) for x in json.load(f)]
    print('Reading the score of %d demos' % len(todo), flush=True)
    t, n = time.time(), 0
    with open(os.path.join(reports, STORE), 'a', encoding='utf-8') as out, open(os.path.join(reports, CHAT), 'a', encoding='utf-8') as wrote:
        def got(key, x):
            nonlocal n
            n += 1
            path = os.path.join(folder, key[1])
            try:
                found, said = x.result()
                st = os.stat(path)
                wrote.write(json.dumps(dict(said or {}, file=key[1], size=st.st_size, mtime=int(st.st_mtime)), separators=(',', ':'), ensure_ascii=False) + '\n')     # also an empty one: it takes the place of an older one
                wrote.flush()
                out.write(json.dumps(dict(file=key[1], size=st.st_size, mtime=int(st.st_mtime), v=VERSION, matches=found), separators=(',', ':')) + '\n')
                print('[%d/%d] stats %s' % (n, len(todo), key[1]), flush=True)
            except Exception as ex:
                import reader
                print('[%d/%d] FAILED %s: %s' % (n, len(todo), key[1], reader.reason(ex)), flush=True)
        helpers.run(read, todo, workers, got)
    print('Stats done in %.0f s.' % (time.time() - t), flush=True)


def load(reports):
    """{file: the last line about it}."""
    out = {}
    try:
        with open(os.path.join(reports, STORE), encoding='utf-8') as f:
            for line in f:
                try:
                    x = json.loads(line)
                    out[x['file']] = x
                except (ValueError, KeyError, TypeError):
                    continue                                             # cut off in the middle of writing
    except OSError:
        pass
    return out


_LINES = {}


def _chats(reports, files):
    """Every line of the chat store that counts, as text: the last one about a demo, if that is as it was then."""
    path = os.path.join(reports, CHAT)
    try:
        st = os.stat(path)
    except OSError:
        return
    stamp = st.st_mtime_ns, st.st_size
    if _LINES.get(path, (0,))[0] != stamp:
        at = {}
        with open(path, 'rb') as f:
            while True:
                a, line = f.tell(), f.readline()
                if not line:
                    break
                try:
                    x = json.loads(line)
                    at[x['file']] = a, len(line), (x['size'], x['mtime']), bool(x.get('says'))
                except (ValueError, KeyError, TypeError):
                    continue
        _LINES.clear()
        _LINES[path] = stamp, at
    with open(path, 'rb') as f:
        for name, (a, n, s, any_) in _LINES[path][1].items():
            if any_ and s == tuple(files.get(name, ())):
                f.seek(a)
                yield f.read(n).decode('utf-8', 'replace')


def search_chat(reports, files, text='', who='', role='wrote', since=0, team=True, most=300):
    """What was written with this text in it, the newest first: dict(n, demos, rows). who: a name, a part of one, or a player's key. role: 'wrote' or 'named', for lines in which others mention them.
    When several people recorded a match the same line counts once."""
    fold = lambda s: re.sub(r'\s+', ' ', s).strip().casefold()
    text, who = fold(text), who.strip()
    key, part = who if re.match(r'(steam|name):', who) else '', fold(who)
    if re.fullmatch(r'7656119\d{10}', part):
        key = 'steam:' + part
    quick = [json.dumps(w, ensure_ascii=False)[1:-1] for w in text.split(' ') if w]
    names = {part} if part and not key else set()
    found, demos = {}, 0
    if key and role == 'named':                                          # all names of this person that are long enough to say anything
        for raw in _chats(reports, files):
            if key in raw:
                names |= {fold(n) for k, n in json.loads(raw)['people'] if k == key}
        names = {n for n in names if len(n) >= 3} | ({part[5:]} if part.startswith('name:') else set())
    named = re.compile('|'.join(r'(?<!\w)%s(?!\w)' % re.escape(n) for n in sorted(names, key=len, reverse=True))) if names else None
    if who and role == 'named' and not named:
        return dict(n=0, demos=0, rows=[])
    for raw in _chats(reports, files):
        low = raw.casefold()
        if any(q not in low for q in quick) or key and role == 'wrote' and key not in raw:
            continue
        x, demos = json.loads(raw), demos + 1
        if since and x['at'] < since:
            continue
        ok = [not who or role == 'named' or (k == key if key else part in fold(n)) for k, n in x['people']]
        for t, ms, p, only, said in x['says']:
            s = fold(said)
            if not ok[p] or only and not team or text not in s or who and role == 'named' and (not named.search(s) or x['people'][p][0] == key):
                continue
            found.setdefault((x['map'], x['at'], x['host'], t, x['people'][p][0], said) if x['at'] else (x['file'], t, p, said), dict(at=x['at'], t=t, ms=ms, key=x['people'][p][0], name=x['people'][p][1], team=only, text=said, map=x['map'], file=x['file']))
    rows = sorted(found.values(), key=lambda r: (r['at'], r['file'], r['t']), reverse=True)
    return dict(n=len(rows), demos=len({r['file'] for r in rows}), rows=rows[:most])


def around(reports, files, name, t, near=8):
    """The lines before and after one, to see what it was about."""
    for raw in _chats(reports, {name: files[name]} if name in files else {}):
        x = json.loads(raw)
        i = min(range(len(x['says'])), key=lambda i: abs(x['says'][i][0] - t))
        return [dict(ms=ms, name=x['people'][p][1], team=only, text=said, this=q == t) for q, ms, p, only, said in x['says'][max(0, i - near):i + near + 1]]
    return []


def known(saved):
    """What todo needs of load()."""
    return {f: (x.get('v'), x.get('size'), x.get('mtime')) for f, x in saved.items()}


def todo(have, files):
    """The demos not read yet, or changed since. have: known(). files: {relative path: [size, time]}."""
    return [r for r, s in sorted(files.items()) if have.get(r) != (VERSION, *s)]


def played(saved):
    """Every match once, the newest first, from load(). Several people may have recorded the same one: the recording that saw most of it counts, and what only another one knows about
    somebody's guns is added."""
    best = {}
    for x in saved.values():
        for m in x['matches']:
            m = dict(m, file=x['file'], at=m['at'] or 0)
            who = tuple(sorted((m['people'][r['p']][0], r['k'], r['d']) for r in m['rows']))      # old demos do not say when it was. The same people may play twice with the same result, but not with the same kills
            k = (m['map'], m['at'], m['host']) if m['at'] else (m['map'], m['red'], m['blue'], who)
            best.setdefault(k, []).append(m)
    out = []
    for same in best.values():
        same.sort(key=lambda m: (m['over'], bool(m['rows']), m['secs'], m['file']), reverse=True)
        m = same[0]
        for o in same[1:]:
            guns = {o['people'][r['p']][0]: r['guns'] for r in o['rows'] if r['guns']}
            if any(not r['guns'] and m['people'][r['p']][0] in guns for r in m['rows']):
                m = dict(m, rows=[r if r['guns'] else dict(r, guns=guns.get(m['people'][r['p']][0], {})) for r in m['rows']])
        out.append(m)
    return sorted(out, key=lambda m: m['at'], reverse=True)


def result(m, r):
    """1 for a win, 0 for a draw, -1 for a loss, None when nobody knows: the recording has no end, or this person was there for less than half of it."""
    if not m['over'] or 2 * r['mins'] < max(o['mins'] for o in m['rows']):
        return None
    if m['kind'] in TEAMS:
        if m['red'] is None or m['blue'] is None or r['side'] not in (1, 2):
            return None
        d = (m['red'] - m['blue']) * (1 if r['side'] == 1 else -1)
    else:
        others = [o['score'] for o in m['rows'] if o is not r]
        if not others or m['kind'] == 2:
            return None
        d = r['score'] - max(others)
    return (d > 0) - (d < 0)


class Sum:
    """Matches of one person added up."""
    __slots__ = ('n', 'w', 'l', 't', 'k', 'd', 'mins', 'dmg', 'dm', 'took', 'tm', 'acc', 'am', 'rw', 'rl', 'extra', 'guns')

    def __init__(self):
        self.n = self.w = self.l = self.t = self.k = self.d = self.mins = self.dmg = self.dm = self.took = self.tm = self.acc = self.am = self.rw = self.rl = 0
        self.extra, self.guns = {}, {}

    def add(self, m, r):
        mins, won = max(1, r['mins']), result(m, r)
        self.n += 1
        self.w += won == 1
        self.l += won == -1
        self.t += won == 0
        self.k += r['k']
        self.d += r['d']
        self.mins += mins
        if 'dmg' in r:
            self.dmg, self.dm = self.dmg + r['dmg'], self.dm + mins
        if 'took' in r:
            self.took, self.tm = self.took + r['took'], self.tm + mins
        if r['acc']:
            self.acc, self.am = self.acc + r['acc'] * mins, self.am + mins
        if won is not None and m['kind'] == 4 and r['side'] in (1, 2):
            a, b = (m['red'], m['blue']) if r['side'] == 1 else (m['blue'], m['red'])
            self.rw, self.rl = self.rw + a, self.rl + b
        for g, z in r['guns'].items():
            if z[0]:
                q = self.guns.setdefault(g, [0, 0, 0])
                q[0], q[1], q[2] = q[0] + z[0] * mins, q[1] + mins, q[2] + 1
        for x in EXTRA:
            if r.get(x):
                self.extra[x] = self.extra.get(x, 0) + r[x]
        return won

    def out(self):
        per = lambda a, b, n=2: round(a / b, n) if b else None
        return dict(n=self.n, w=self.w, l=self.l, t=self.t, win=per(100 * self.w, self.w + self.l + self.t, 1), k=self.k, d=self.d, kd=per(self.k, max(1, self.d)), mins=round(self.mins), kpm=per(self.k, self.mins),
                    dpm=per(self.dmg, self.dm, 0), tpm=per(self.took, self.tm, 0), acc=per(self.acc, self.am, 1), rw=self.rw, rl=self.rl, extra=self.extra)


def chosen(ms, kinds=(), maps=(), since=0):
    """Only these game modes and maps. None of them means all of them."""
    return [m for m in ms if (not kinds or m['kind'] in kinds) and (not maps or m['map'] in maps) and (not since or m['at'] >= since)]


def names_of(ms):
    """{who: [their names, the newest first]}. ms: the newest first."""
    out = {}
    for m in ms:
        for r in m['rows']:
            k, n = m['people'][r['p']]
            have = out.setdefault(k, [])
            if n not in have and len(have) < 12:
                have.append(n)
    return out


def by_gun(x):
    """{weapon: [accuracy, in how many matches it was told]} of a Sum."""
    return {g: [round(a / t, 1), n] for g, (a, t, n) in x.guns.items()}


def board(ms):
    """Everybody in these matches, added up: [dict(key, names, ...)], who played most first."""
    sums, names = {}, names_of(ms)
    for m in ms:
        for r in m['rows']:
            sums.setdefault(m['people'][r['p']][0], Sum()).add(m, r)
    return sorted((dict(x.out(), key=k, names=names[k]) for k, x in sums.items()), key=lambda x: (-x['n'], x['names'][0].lower()))


def person(ms, key, last=60):
    """All about one person in these matches."""
    total, maps, modes, guns, wins, trend, recent, foes = Sum(), {}, {}, {}, {}, [], [], {}
    for m in reversed(ms):
        r = next((r for r in m['rows'] if m['people'][r['p']][0] == key), None)
        if r is None:
            continue
        won = total.add(m, r)
        maps.setdefault(m['map'], Sum()).add(m, r)
        modes.setdefault(m['kind'], Sum()).add(m, r)
        mins = max(1, r['mins'])
        for g, z in r['guns'].items():
            q = guns.setdefault(g, dict(k=0, acc=0., am=0., n=0))
            if z[0]:
                q['acc'], q['am'], q['n'] = q['acc'] + z[0] * mins, q['am'] + mins, q['n'] + 1
        i = r['p']
        for a, b, g, n in m['kills']:
            if a == i:
                guns.setdefault(g, dict(k=0, acc=0., am=0., n=0))['k'] += n
                foes.setdefault(m['people'][b][0], [0, 0, ''])[0] += n
                foes[m['people'][b][0]][2] = m['people'][b][1]
            elif b == i:
                foes.setdefault(m['people'][a][0], [0, 0, ''])[1] += n
                foes[m['people'][a][0]][2] = m['people'][a][1]
        recent.append(dict(at=m['at'], map=m['map'], kind=m['kind'], mode=m['mode'], file=m['file'], red=m['red'], blue=m['blue'], side=r['side'], won=won, k=r['k'], d=r['d'], acc=r['acc'] or None, dpm=round(r['dmg'] / mins) if 'dmg' in r else None, mins=r['mins'], over=m['over']))
        trend.append((m['at'], r['k'], r['d'], r['acc'] or None, {g: z[0] for g, z in r['guns'].items() if z[0]}))
    if not total.n:
        return None
    kills = sum(q['k'] for q in guns.values())
    arms = [dict(gun=g, name=NAMES.get(g, g), k=q['k'], share=round(100 * q['k'] / kills, 1) if kills else None, acc=round(q['acc'] / q['am'], 1) if q['am'] else None, n=q['n']) for g, q in guns.items()]
    rows = lambda d, name: sorted((dict(x.out(), guns=by_gun(x), **{name: k}) for k, x in d.items()), key=lambda x: (-x['n'], str(x[name])))
    return dict(total.out(), key=key, names=names_of(ms).get(key, ['?']), maps=rows(maps, 'map'), modes=[dict(x, name=TYPES.get(x['kind'], 'Not known')) for x in rows(modes, 'kind')], guns=sorted(arms, key=lambda x: (-x['k'], -(x['acc'] or 0))),
                foes=sorted((dict(key=k, name=v[2], k=v[0], d=v[1]) for k, v in foes.items()), key=lambda x: -(x['k'] + x['d']))[:12], recent=recent[::-1][:last], trend=running(trend))


def running(rows, most=200, over=10):
    """[(when, K/D, accuracy, {weapon: accuracy})], oldest first, thinned out to `most`: always of the last ten matches, for a weapon of the last ten that tell its accuracy.
    A weapon is left out before the first of them and after the last."""
    out, had = [], {}
    last = {g: i for i, x in enumerate(rows) for g in x[4]}
    for i, x in enumerate(rows):
        part = rows[max(0, i + 1 - over):i + 1]
        acc = [y[3] for y in part if y[3]]
        for g, a in x[4].items():
            had.setdefault(g, []).append(a)
        out.append((x[0], round(sum(y[1] for y in part) / max(1, sum(y[2] for y in part)), 2), round(sum(acc) / len(acc), 1) if acc else None,
                    {g: round(sum(v[-over:]) / len(v[-over:]), 1) for g, v in had.items() if last[g] >= i}))
    step = max(1, len(out) // most)
    return out[::-1][::step][::-1]


if __name__ == '__main__':
    import scan_worker  # noqa: F401  (switches on Windows' efficiency mode when that is asked for)
    main(*sys.argv[2:5], int(sys.argv[5]), sys.argv[6])
