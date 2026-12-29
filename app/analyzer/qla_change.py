"""Changes over time: did a player's numbers jump at some point and stay up?

For every player with enough dated demos in their most-played mode, every split between an earlier and a later
period is tried (at least 3 demos on each side). For each check, a one-sided exact test asks whether the later
rate is higher than the earlier one by more than chance. The smallest chance is corrected for the number of
splits and checks tried, and the step must also be meaningful (closing 20%+ of the gap to "every time", or
tripling a rare event). Mouse step (sensitivity) changes between the periods are shown as context, because a new
setup changes how someone plays.

Context only: never used in the suspicion score. Opponents, maps and teammates also change over time, so a
change is a reason to look closer at the later demos, not evidence by itself.
"""
import math
from collections import Counter

MIN_DEMOS = 8          # dated demos in the main mode before a player is checked
MIN_SIDE = 3           # demos on each side of a split
KEYS = {  # key: (label, minimum events on each side)
    'edge': ('Fires at the leading edge on fast swipes', 6),
    'cross': ('Fires when sweeping across an enemy', 8),
    'snap': ('Fast flicks that stop dead-center', 8),
    'acq': ('Locks onto enemies the instant they appear', 15),
    'peek': ('Lands on-target shots instantly after a peek', 10),
    'lead': ('Projectile aimed at the exact predicted spot', 15),
    'crosssg': ('Shotgun fires when sweeping across an enemy', 8),
    'wall': ('Follows enemies through walls', 6),
    'wallx': ('Follows enemies through walls (others\' demos)', 6),
    'wallq': ('Follows silent enemies through walls', 6),
    'preaim': ('Pre-aims where hidden enemies reappear', 15),
    'wallshot': ('Shoots at enemies hidden behind walls', 10),
}
CLEAR, POSSIBLE = 0.001, 0.01


def _lchoose(n, k):
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def fisher_greater(ka, na, kb, nb):
    """One-sided exact test: chance that the later period (a) shows at least ka hits if both periods share one rate."""
    K, N = ka + kb, na + nb
    if K == 0 or na == 0:
        return 1.0
    lo, hi = max(0, K - nb), min(K, na)
    den = _lchoose(N, K)
    tot = 0.0
    for x in range(max(ka, lo), hi + 1):
        tot += math.exp(_lchoose(na, x) + _lchoose(nb, K - x) - den)
    return min(1.0, tot)


def meaningful(rb, ra):
    if ra <= rb:
        return False
    return (ra - rb) >= 0.2 * (1 - rb) or (ra >= 3 * max(rb, 0.005) and ra - rb >= 0.04)


def _sens(results_by_slug, steam, slugs):
    qs = []
    for s in slugs:
        st = ((results_by_slug.get(s) or {}).get('styles') or {}).get(steam)
        if st and st.get('sens') and st['sens'][1] >= 0.5:
            qs.append(round(st['sens'][0], 2))
    return Counter(qs).most_common(1)[0][0] if qs else None


QLSTATS_MODE = {'Clan Arena': 'ca', 'Arena Kings': 'ca', 'Duel': 'duel', 'Freeze Tag': 'ft', 'CTF': 'ctf',
                'Capture the Flag': 'ctf', 'Free For All': 'ffa', 'Team Deathmatch': 'tdm', 'Attack & Defend': 'ad',
                'CTFS': 'ad'}


def _context(rows, s, steam, results_by_slug, ratings):
    """Who they played with and where, before and after the split: average QLStats rating of the other players
    in those matches, and the maps."""
    out = {}
    for side, part in (('before', rows[:s]), ('after', rows[s:])):
        vals, maps = [], []
        for x in part:
            r = results_by_slug.get(x['slug']) or {}
            maps.append(x.get('map') or r.get('map') or '?')
            for sid in (r.get('roster') or {}):
                if sid != steam and sid in ratings:
                    vals.append(ratings[sid])
        out[side] = dict(rating=round(sum(vals) / len(vals)) if vals else None, n=len(vals), maps=Counter(maps))
    mb, ma = set(out['before']['maps']), set(out['after']['maps'])
    out['shared_maps'] = len(mb & ma)
    out['maps_after'] = len(ma)
    return out


def analyze(P, results_by_slug=None, ratings=None):
    rows = [x for x in P.get('per_demo') or [] if x.get('date')]
    if len(rows) < MIN_DEMOS:
        return None
    mode = Counter(x.get('gt') for x in rows).most_common(1)[0][0]
    rows = sorted([x for x in rows if x.get('gt') == mode], key=lambda x: (x['date'], x['slug']))
    if len(rows) < MIN_DEMOS:
        return None
    n = len(rows)
    tests = 0
    best = None
    for key, (label, mn) in KEYS.items():
        ks = [int((x.get(key) or (0, 0))[0]) for x in rows]
        ns = [int((x.get(key) or (0, 0))[1]) for x in rows]
        if sum(ns) < 2 * mn:
            continue
        ck, cn = [0], [0]
        for a, b in zip(ks, ns):
            ck.append(ck[-1] + a)
            cn.append(cn[-1] + b)
        for s in range(MIN_SIDE, n - MIN_SIDE + 1):
            kb, nb = ck[s], cn[s]
            ka, na = ck[n] - kb, cn[n] - nb
            if nb < mn or na < mn:
                continue
            tests += 1
            rb, ra = kb / nb, ka / na
            if not meaningful(rb, ra):
                continue
            p = fisher_greater(ka, na, kb, nb)
            if best is None or p < best['p']:
                best = dict(key=key, label=label, split=s, p=p, before=(kb, nb, s), after=(ka, na, n - s),
                            date=rows[s]['date'][:10], first=rows[0]['date'][:10], last=rows[-1]['date'][:10])
    if best is None or tests == 0:
        return dict(mode=mode, demos=n, tests=tests, level='', best=None)
    best['padj'] = min(1.0, best['p'] * tests)
    level = 'Clear change' if best['padj'] < CLEAR else 'Possible change' if best['padj'] < POSSIBLE else ''
    if level and results_by_slug is not None and P.get('steam'):
        s = best['split']
        best['sens_before'] = _sens(results_by_slug, P['steam'], [x['slug'] for x in rows[:s]])
        best['sens_after'] = _sens(results_by_slug, P['steam'], [x['slug'] for x in rows[s:]])
        best['later'] = [x['slug'] for x in rows[s:]][:20]
        if ratings is not None:
            best['ctx'] = _context(rows, s, P['steam'], results_by_slug, ratings.get(QLSTATS_MODE.get(mode, ''), {}))
    return dict(mode=mode, demos=n, tests=tests, level=level, best=best)


def attach(players, results):
    by = {r['slug']: r for r in results}
    # QLStats rating per mode for everyone looked up (context for who they played against)
    ratings = {}
    for P in players.values():
        for m, v in (((P.get('online') or {}).get('ratings')) or {}).items():
            if P.get('steam') and v and v[0]:
                ratings.setdefault(m, {})[P['steam']] = v[0]
    n = 0
    for P in players.values():
        c = analyze(P, by, ratings)
        P['change'] = c
        n += bool(c and c['level'])
    return n


def describe(c):
    """One plain sentence for a flagged change."""
    b = c['best']
    kb, nb, db = b['before']
    ka, na, da = b['after']
    s = ('%s: %.0f%% in %d demos before %s (%d of %d), then %.0f%% in %d demos after (%d of %d). Chance of a jump '
         'this large by luck, allowing for every split and check tried: %s.' % (
             b['label'], 100.0 * kb / nb, db, b['date'], kb, nb, 100.0 * ka / na, da, ka, na, chance(b['padj'])))
    ctx = b.get('ctx')
    if ctx:
        rb, ra = ctx['before']['rating'], ctx['after']['rating']
        if rb and ra:
            s += ' Other players in those matches averaged a QLStats rating of %d before and %d after%s.' % (
                rb, ra, ' (weaker opponents later can raise some numbers)' if ra < rb - 75 else '')
        s += ' Maps: %d of the %d maps played after were also played before.' % (ctx['shared_maps'], ctx['maps_after'])
    sb, sa = b.get('sens_before'), b.get('sens_after')
    if sb and sa and abs(sb - sa) > 0.004 * max(sb, sa) + 0.02:
        s += ' Their mouse step also changed (%.2f to %.2f), so a new setup may explain part of it.' % (sb, sa)
    elif sb and sa:
        s += ' Same mouse step in both periods.'
    return s


def chance(p):
    if p <= 0:
        return 'essentially none'
    if p >= 0.5:
        return 'about even'
    return '1 in %s' % format(int(round(1 / p)), ',')
