"""Shared names: which other Steam IDs have used this player's names, and whether each looks like a different
person or a possible second account. Context only: never used in the suspicion score.

Evidence used:
  played together  two IDs on playing teams in the same match at the same time -> different people (strong)
  setup match      same player model, head model, colors, clan tag and country flag -> supports a link
  never together   across every demo where both appear -> needed for a link
"""
import re
from collections import Counter, defaultdict

GENERIC = {'unnamedplayer', 'player', 'unnamed', 'newplayer', 'anonymous', 'noname', 'quakeguy'}
LOOK_LABELS = ('model', 'head model', 'color 1', 'color 2', 'clan tag', 'country flag')
MIN_OVERLAP_MS = 10000


def norm(n):
    return re.sub(r'[^a-z0-9]+', '', (n or '').lower())


class Index:
    def __init__(self, results):
        self.names = defaultdict(Counter)     # sid -> name -> demos
        self.looks = defaultdict(Counter)     # sid -> look tuple (incl. country) -> demos
        self.spans = defaultdict(dict)        # sid -> slug -> spans
        self.by_name = defaultdict(set)       # normalized name -> sids
        self.file = {}
        for r in results:
            self.file[r['slug']] = r['file']
            for sid, R in (r.get('roster') or {}).items():
                for n in R.get('names', []):
                    self.names[sid][n] += 1
                    if norm(n) and norm(n) not in GENERIC and len(norm(n)) >= 3:
                        self.by_name[norm(n)].add(sid)
                if R.get('look'):
                    self.looks[sid][tuple(R['look']) + (R.get('country', '').upper(),)] += 1
                self.spans[sid][r['slug']] = R.get('spans', [])

    def together(self, a, b):
        """(demos where both played at the same time, demos where both appear)."""
        both = set(self.spans[a]) & set(self.spans[b])
        hit = []
        for slug in both:
            ov = 0
            for x0, x1 in self.spans[a][slug]:
                for y0, y1 in self.spans[b][slug]:
                    ov += max(0, min(x1, y1) - max(x0, y0))
            if ov >= MIN_OVERLAP_MS:
                hit.append(slug)
        return sorted(hit), sorted(both)

    def look_match(self, a, b):
        la, lb = self.looks[a], self.looks[b]
        if not la or not lb:
            return None, []
        # best agreement between any setup each account has used
        best, same = -1, []
        for x in la:
            for y in lb:
                s = [LOOK_LABELS[i] for i in range(len(LOOK_LABELS)) if x[i] and x[i] == y[i] and x[i] not in ('?', '0')]
                if len(s) > best:
                    best, same = len(s), s
        return best, same


def links_for(ix, sid, extra_names=()):
    """Other Steam IDs that used one of this player's names (from demos, plus QLStats name history if given)."""
    mine = set(ix.names[sid]) | {n for n in extra_names}
    others = defaultdict(set)
    for n in mine:
        k = norm(n)
        if not k or k in GENERIC or len(k) < 3:
            continue
        for o in ix.by_name.get(k, ()):
            if o != sid:
                others[o].update(x for x in ix.names[o] if norm(x) == k)
    out = []
    for o, shared in others.items():
        tog, both = ix.together(sid, o)
        nm, same = ix.look_match(sid, o)
        if tog:
            verdict, cls = 'Different people', 'diff'
            why = 'Played in the same match at the same time in %d demo%s' % (len(tog), '' if len(tog) == 1 else 's')
        elif nm is not None and nm >= 4:
            verdict, cls = 'Possible second account', 'alt'
            why = 'Never seen in a match together; same %s' % ', '.join(same)
        elif nm is not None and nm <= 1:
            verdict, cls = 'Probably different people', 'diff'
            why = 'Never seen together, but a different in-game setup'
        else:
            verdict, cls = 'Unclear', 'unk'
            why = 'Never seen together; setup partly matches (%s)' % (', '.join(same) or 'nothing')
        out.append(dict(steam=o, shared=sorted(shared), names=[n for n, _ in ix.names[o].most_common(6)],
                        verdict=verdict, cls=cls, why=why, together=len(tog), both=len(both),
                        demos=len(ix.spans[o])))
    order = {'alt': 0, 'unk': 1, 'diff': 2}
    out.sort(key=lambda x: (order[x['cls']], -x['demos']))
    return out


def attach(players, results):
    ix = Index(results)
    for P in players.values():
        sid = P.get('steam', '')
        if not sid.isdigit():
            continue
        extra = [n for n, _ in ((P.get('online') or {}).get('aliases') or [])]
        P['links'] = links_for(ix, sid, extra)
        L = ix.looks.get(sid)
        if L:
            look = L.most_common(1)[0][0]
            P['setup'] = dict(zip(LOOK_LABELS, look))
    return ix
