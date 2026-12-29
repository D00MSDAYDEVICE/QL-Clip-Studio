"""A second look at the analyzer's scores. It never changes them; it adds three things they do not cover.

1. How rare a result really is. The analyzer's chances assume a model of honest play. In its own results for 34,627 demos,
   15 of 19 checks behave as the model says, but 4 give extreme scores to far too many players (see OVERFLAGS). A level that
   rests on one of those alone is marked as needing support.
2. One-match and one-evening spikes. Scores are pooled over all of a player's demos, so cheating in one match out of forty is diluted away.
   Here every match, and every evening of matches, is compared with the same player's other matches.
3. Everything together. The analyzer goes by a player's single worst check. Here the mildly odd ones add up too, which is what
   makes one demo enough to notice something.
Signs from different checks in the same match add up (a truncated product test, with its limits set by simulation).

All limits were set by simulation on players rebuilt from the real results (tests/simulate_detection.py). triggers.py adds
checks of its own that need the demo itself. Known blind spots: triggerbots with a built-in delay, and aim help so mild that it
looks like a good player.
"""
import bisect
import hashlib
import math
import re

import chart
import insight

# check: how many times more players than expected reach a "1 in 1,000" score, over real players (November 2026 results)
OVERFLAGS = dict(facing=(23, 1242), cross=(12, 900), grid=(14, 735), track=(6, 684))
TOP_PERCENT = dict(facing='1 in 100 real players does this in more than 86% of chances', cross='1 in 100 real players does this in more than 87% of chances')
LABELS = {'Faces the hidden enemy in 1v1s': 'facing', 'Fires when sweeping across an enemy': 'cross',
          'Aim moves the mouse could not make': 'grid', 'Aim moves the mouse could not make (snaps)': 'grid',
          'Lightning gun follows targets instantly': 'track'}
FAMILY = dict(acq='aim', peek='aim', snap='aim', lead='aim', edge='trigger', cross='trigger', crosssg='trigger', hold='trigger', fresh='trigger', wall='wall',
              wallx='wall', preaim='wall', wallshot='wall')
FAMILY_NAME = dict(aim='aim help', trigger='a triggerbot', wall='seeing through walls')
# how much one honest player's rate varies from match to match (smaller = varies more); replaced by the real value when the
# results hold enough matches to measure it. Without that, CAUTION widens it: in simulation, honest players who vary four
# times more than assumed would otherwise cause 13 to 24 false alarms per 100 players
WITHIN = dict(hold=30, fresh=50, acq=40, peek=30, snap=60, lead=60, edge=30, cross=12, crosssg=12, wall=150, wallx=150, preaim=60, wallshot=40)
CAUTION, MARGIN = 0.25, 0.7
SPREAD = dict(hold=40, fresh=50, acq=138, peek=68, snap=300, lead=300, edge=97, cross=10, crosssg=12, wall=400, wallx=400, preaim=197, wallshot=116)
SHRINK = 40
# checks that look at the same thing: the same rail shot, the same enemy coming into view, the same enemy behind a wall. Only the
# strongest of them counts, or one event would be its own second witness
SAME = dict(edge='rail', cross='rail', fresh='rail', acq='appear', peek='appear', wall='follow', wallx='follow')
# what does not support one of the over-flagging checks, because it measures the same behavior
RELATED = dict(facing=('sense', 'chase', 'blind'), cross=('cross', 'edge', 'fresh'), track=('stick', 'quick'))
EVENING_S = 4 * 3600                    # matches closer together than this belong to the same evening
# below SPIKE_P it is shown; below SPIKE_SURE it also counts as a strong sign. Stricter when many players are searched at once.
SPIKE_P, SPIKE_SURE, MANY = 0.03, 0.01, 50
CROWD = 3
WHOLE_CAUTION = 0.5                     # treats real players as differing twice as much as measured, so linked skills do not add up to a flag
CA = ('Clan Arena', 'scrimca', 'blueca')
HIGH = dict(hold=.03, fresh=.33, edge=.298, cross=.54, snap=.111, wall=.004, wallx=.005, crosssg=.721, lead=.053, preaim=.07, wallshot=.024, acq=.121, peek=.076)
_memo = {}


def bb_sf(k, n, a, b):
    """Chance of at least k in n when the rate itself varies (beta-binomial)."""
    if k <= 0:
        return 1.0
    key = k, n, a, b
    if key in _memo:
        return _memo[key]
    lg = math.lgamma
    c = lg(n + 1) + lg(a + b) - lg(a) - lg(b) - lg(n + a + b)
    tot = 0.0
    for j in range(k, n + 1):
        t = math.exp(c - lg(j + 1) - lg(n - j + 1) + lg(j + a) + lg(n - j + b))
        tot += t
        if t < tot * 1e-10 and j > k + 8:
            break
    if len(_memo) > 400000:
        _memo.clear()
    _memo[key] = tot = min(1.0, tot)
    return tot


def support(parts):
    """How many separate events stand behind these checks at least: checks of the same thing may all have counted the same one.
    parts: [(chance, check, times, chances, usual)]"""
    by = {}
    for x in parts:
        by[SAME.get(x[1], x[1])] = max(by.get(SAME.get(x[1], x[1]), 0), x[2])
    return sum(by.values())


def add_up(ps):
    """One chance for a whole match from the chances of its checks. Only checks that are unusual by themselves (under 5%)
    add up, so many ordinary ones cannot hide a real sign or create a false one."""
    if not ps:
        return 1.0
    m = len(ps)
    s = -sum(math.log(max(p, 1e-15)) for p in ps if p < 0.05)
    both = 10 ** (-2 - (s - (6.2 + 0.5 * m)) / (2.9 + 0.13 * m)) if s else 1.0
    return min(1.0, 2 * min(both, min(ps) * m))


def one_each(ps):
    """[chance] with checks of the same thing reduced to their strongest one, made as much less unusual as there were tries.
    ps: {check: chance}"""
    by = {}
    for c, p in ps.items():
        by.setdefault(SAME.get(c, c), []).append(p)
    return [min(1.0, min(x) * len(x)) for x in by.values()]


def typical(key, pool, group, mine=(0, 0)):
    """Usual rate for a check: the reference, moved toward what everyone else does on the same map and mode in these demos."""
    t = base_rate(key, group)
    k, n = pool.get((key, group), (0, 0))
    k, n = k - mine[0], n - mine[1]
    return max(1e-4, (k + 60 * t) / (n + 60))


def base_rate(key, group):
    """Usual rate from the reference. Modes other than Clan Arena can run higher (people respawn), so there the highest rate
    seen for any map and mode is used."""
    return insight.REF[key][1] if group and group[1] in CA else max(insight.REF[key][1], HIGH[key])


# Aim near hidden enemies, against the same enemies' spots at other times (triggers.py). The logarithm of the ratio: (what is
# usual, how much players differ, extra noise when there is little to go by). First for players somebody else's demo saw, then for
# the ones who recorded it: their demo only holds enemies near them, so theirs is higher without any help. Fitted on
# 1,115 matches of 406 players on 15 maps in Clan Arena, TDM and CTF, then widened. Nobody was assumed to be clean.
NEAR, NEAR_TAIL = ((0.05, 0.14, 1.6), (0.22, 0.26, 0.7)), 12
REST = 5                                # without its most telling encounter a result may be this much less unusual, not more
MEASURED = re.compile(r'\bTDM\b|Team Deathmatch|CTF|Clan Arena|Arena Kings|scrimca|blueca', re.I)     # what is normal is known here
UNMEASURED = 5                          # elsewhere (Duel, FFA, Freeze Tag, Red Rover, ...) a result has to be this much more unusual


def near_z(a, b, usual=NEAR[0]):
    mu, sd, noise = usual
    return (math.log((a + 1) / (b + 1)) - mu) / math.sqrt(sd * sd + noise / (b + 3))


def t_tail(z, nu=NEAR_TAIL):
    """Chance above z for a curve with heavier ends than a normal one, because real players differ and nobody is assumed clean."""
    if z <= 0:
        return 0.5
    if nu % 2 == 0:                                         # an exact, much quicker sum, good down to where rounding would show
        cc, term, total = nu / (nu + z * z), 1.0, 1.0
        for i in range(1, nu // 2):
            term *= cc * (2 * i - 1) / (2 * i)
            total += term
        u = (1 - z / math.sqrt(nu + z * z) * total) / 2
        if u > 1e-9:
            return u
    c = math.exp(math.lgamma((nu + 1) / 2) - math.lgamma(nu / 2)) / math.sqrt(nu * math.pi)
    f = lambda x: c * (1 + x * x / nu) ** (-(nu + 1) / 2)
    n, h, u = 400, 1.0 / 400, 0.0
    for i in range(n):                                      # the tail, with x = z + s / (1 - s)
        s = (i + 0.5) * h
        u += f(z + s / (1 - s)) / (1 - s) ** 2 * h
    return min(0.5, u)


_kept = {}


def once_each(look):
    """While review() runs, a look at one match is not done again with the same usual values: the joint ones ask for the same as the single ones."""
    def f(ms, mus=None):
        if len(ms) != 1 or 'on' not in _kept:
            return look(ms, mus)
        key = look, id(ms[0]), (mus or {}).get(ms[0].get('group'), 0)
        x = _kept.get(key, key)
        if x is key:
            x = _kept[key] = look(ms, mus)
        return x
    return f


def unmeasured(ms, what, mus):
    """True when one of these matches is in a mode, or on a map, for which nobody knows yet what is normal."""
    return any(not MEASURED.search(str(m['group'][1])) and m['group'] not in (mus or {}) for m in ms if m.get(what))


# The same for two other ideas of "near", each with what is usual for it: right on the enemy, and beside them. Somebody who sees through walls either
# looks straight at people or takes care not to, so the width in between is now one of three. In one demo a wallhack used for 20% / 10% of a match
# is found 93 / 62 times in 100 instead of 87 / 45, one that only looks beside enemies 49 instead of 52, and no real player-match (0 of 1,115) comes near the limit.
WIDTHS = ((2.5, ((-0.02, 0.138, 1.3), (0.03, 0.18, 1.5)), 0.7), (5.5, ((0.04, 0.127, 2.0), (0.15, 0.18, 1.8)), 2))       # degrees, usual, the least to go by
THREE = 1.5                             # the widths mostly see the same looks: over 1,115 real player-matches, taking the best of all three was like 1.45 tries


def near_sets(own):
    """[(where its numbers begin in a match's list, usual values, least looks elsewhere, degrees)]: the first for lists that only hold the 4 degrees."""
    return [(0, NEAR[own], 2, 4.0)] + [(5 + 4 * i, usual[own], least, w) for i, (w, usual, least) in enumerate(WIDTHS)]


def near_sum(ms, own, at=0, usual=None):
    """(near the real spots, near the others, the same two without the encounter that matters most), over the matches of one kind: seen in
    somebody else's recording (own = 0) or in the player's own (1). at, usual: see near_sets."""
    x = [m['near'][own][at:at + 4] for m in ms if m.get('near') and len(m['near'][own]) > at + 3]
    a, b = sum(v[0] for v in x), sum(v[1] for v in x)
    ta, tb = min(((v[2], v[3]) for v in x), key=lambda t: near_z(a - t[0], b - t[1], usual or NEAR[own]), default=(0, 0))
    return a, b, a - ta, b - tb


@once_each
def near_look(ms, mus=None):
    """dict(p, parts) from all of these matches together, or None. mus: usual value per map, where that is higher than normal.
    It has to stay unusual without the encounter that matters most: one long stare is one sign, however many looks it holds. The two
    kinds of recordings have different normal values, so they are never mixed: each is looked at by itself, and that counts as two tries."""
    best, kinds = [], set()
    wide = any(len(m['near'][own]) > 5 and m['near'][own][1] for m in ms if m.get('near') for own in (0, 1))
    for own in (0, 1):
        for i, (at, (mu, sd, noise), least, w) in enumerate(near_sets(own)):
            if i and not wide:
                continue
            a, b, ra, rb = near_sum(ms, own, at, (mu, sd, noise))
            if min(b, rb) < least or min(a, ra) < 5:
                continue
            mu = max([mu] + [near_usual(mus, g, i, own) for g in {m['group'] for m in ms if m.get('near')}])
            z = [near_z(x, y, (mu, sd, noise)) for x, y in ((a, b), (ra, rb))]
            best.append((max(t_tail(z[0]), t_tail(z[1]) / REST), a, b, mu, w))
            kinds.add(own)
    if not best:
        return None
    p, a, b, mu, w = min(best)
    return dict(p=min(0.5, p * len(kinds) * (THREE if wide else 1) * (UNMEASURED if unmeasured(ms, 'near', mus) else 1)), part=dict(check='sense', k=round(a), n=round(b), usual=math.exp(mu), say='aimed %s hidden enemies %.1f times as often as at '
                'the places those enemies were at other moments (%.1f times is usual)' % ('right at' if w < 5 else 'at or just beside', (a + 1) / (b + 1), math.exp(mu))))


def near_totals(ms):
    """What near_value needs from these matches: (near the real spots, near the others) for each width and kind of recording, and at the end how many hold all widths."""
    out = [0.0] * (4 * (1 + len(WIDTHS)) + 1)
    for v in (m['near'] for m in ms if m.get('near')):
        for i in range(1 + len(WIDTHS)):
            at = 5 + 4 * (i - 1) if i else 0
            for own in (0, 1):
                if len(v[own]) > at + 3:
                    out[4 * i + 2 * own] += v[own][at]
                    out[4 * i + 2 * own + 1] += v[own][at + 1]
        out[-1] += any(len(v[own]) > 5 for own in (0, 1))
    return out


def near_value(ms, t=None):
    """The player's own usual values for near_look, 0 where there is too little: for others' recordings and their own, for each of near_sets."""
    t = t or near_totals(ms)
    out = [math.log((max(a, 0.0) + 1) / (b + 1)) if b >= 10 else 0 for a, b in zip(t[0:-1:2], t[1:-1:2])]
    return tuple(out if t[-1] else out[:2])


# How well the aim stays on visible, moving enemies (triggers.py): the log odds against what is usual for that weapon and distance.
# (typical, spread between players, extra noise when there is little to go by) while firing and while not. On 6,021 player-matches of 981 people the spread is 0.19 and 0.15
# with this much noise. With these limits 3 of 5,957 real ones are below 0.01, where 60 may be.
STICK = ((0.0, 0.18, 2.5), (0.0, 0.18, 2.5))
STICK_TAIL, STICK_MIN = 12, 60


def stick_value(x, i):
    """(log odds against usual, how sure) for looks while firing (i = 0) or not (i = 1), or None when there are too few."""
    k, n, e = x[3 * i:3 * i + 3]
    if n < STICK_MIN:
        return None
    r = e / n
    return math.log((k + 4 * r) / (n - k + 4 * (1 - r))) - math.log(r / (1 - r)), n * r * (1 - r)


def stick_z(x, mu=(0, 0)):
    """The more unusual of the two, in spreads."""
    z = [-9.0]
    for i in (0, 1):
        v = stick_value(x, i)
        if v:
            m, sd, noise = STICK[i]
            z.append((v[0] - max(m, mu[i])) / math.sqrt(sd * sd + noise / v[1]))
    return max(z)


def stick_rest(sticks):
    """All looks without the one encounter that matters most, separately for firing and not firing."""
    out = [sum(x[i] for x in sticks) for i in range(6)]
    for i in (0, 3):
        all_ = out[i:i + 3]
        rest = [[a - b for a, b in zip(all_, x[6 + i:9 + i])] for x in sticks if len(x) >= 12]
        out[i:i + 3] = min(rest, key=lambda r: stick_z(([0, 0, 0] if i else []) + r + ([] if i else [0, 0, 0])), default=all_)
    return out


@once_each
def stick_look(ms, mus=None):
    x = [sum(m['stick'][i] for m in ms if m.get('stick')) for i in range(6)]
    y = stick_rest([m['stick'] for m in ms if m.get('stick')])
    mu = [max([0] + [(mus or {}).get(m['group'], (0, 0))[i] for m in ms if m.get('stick')]) for i in (0, 1)]
    z = [stick_z(x[:3] + [0, 0, 0], mu), stick_z([0, 0, 0] + x[3:], mu)]
    if max(z) <= 0:
        return None
    i = z.index(max(z))
    k, n, e = x[3 * i:3 * i + 3]
    rest = stick_z(y[:3] + [0, 0, 0] if i == 0 else [0, 0, 0] + y[3:], mu)
    return dict(p=min(0.5, 2 * max(t_tail(z[i], STICK_TAIL), t_tail(rest, STICK_TAIL) / REST) * (UNMEASURED if unmeasured(ms, 'stick', mus) else 1)), part=dict(check='stick', k=round(k), n=round(n), usual=e / n, say='kept the crosshair on moving enemies in '
                '%d%% of looks%s (%d%% is usual for these weapons and distances)' % (round(100 * k / n), ' while firing' if i == 0 else ' while not firing', round(100 * e / n))))


def stick_totals(ms):
    out = [0.0] * 6
    for v in (m['stick'] for m in ms if m.get('stick')):
        for i in range(6):
            out[i] += v[i]
    return out


def stick_own(ms, t=None):
    x = t or stick_totals(ms)
    return tuple((stick_value(x, i) or (0,))[0] for i in (0, 1))


# Half seconds in which an enemy flew across the view and the crosshair wandered about its place on them less than half as much as is usual at that speed
# (integrity.windows, STILL): [half seconds, very steady ones, the same two while firing], then again for the encounter that matters most. In 117 demos with 1,476
# player-matches of 578 people 7% were like that, for everybody nearly the same, and 7% in 100 other demos. STEADY is what is allowed for, STEADY_AB how much
# one match may differ from the next (small numbers: a lot). Over four or more matches that evens out by half.
STEADY, STEADY_AB, STEADY_MIN = (0.08, 0.09), (60, 45), 8


def steady_value(x, i):
    """The share of very steady ones, over everything (0) or while firing (1), or None."""
    return x[2 * i + 1] / x[2 * i] if x[2 * i] >= STEADY_MIN else None


def steady_p(k, n, usual, i=0, matches=1):
    ab = STEADY_AB[i] * (2 if matches >= 4 else 1)
    return bb_sf(int(k), int(n), usual * ab, (1 - usual) * ab) if n else 1.0


@once_each
def steady_look(ms, mus=None):
    """Like near_look: it has to stay unusual without the one encounter that matters most."""
    xs, best = [m['steady'] for m in ms if m.get('steady')], (1.0, 0, 0, 0, 0)
    x = [sum(v[j] for v in xs) for j in range(4)]
    for i in (0, 1):
        n, k = x[2 * i:2 * i + 2]
        if n < STEADY_MIN or k < 3:
            continue
        usual = min(0.9, max([STEADY[i]] + [(mus or {}).get(m['group'], (0, 0))[i] for m in ms if m.get('steady')]))
        tn, tk = max(((v[4 + 2 * i], v[5 + 2 * i]) for v in xs), key=lambda t: t[1] - usual * t[0])
        best = min(best, (max(steady_p(k, n, usual, i, len(xs)), steady_p(k - tk, n - tn, usual, i, len(xs)) / REST), i, k, n, usual))
    p, i, k, n, usual = best
    if p >= 0.5:
        return None
    return dict(p=min(0.5, 2 * p * (UNMEASURED if unmeasured(ms, 'steady', mus) else 1)), part=dict(check='steady', k=int(k), n=int(n), usual=usual, say='kept the crosshair on the same spot of enemies flying across the view%s '
                'in %d of %d half seconds, far steadier than a hand (%d%% is usual)' % (' while firing' if i else '', k, n, round(100 * usual))))


def steady_totals(ms):
    return [float(sum(m['steady'][j] for m in ms if m.get('steady'))) for j in range(4)]


def steady_own(ms, t=None):
    x = t or steady_totals(ms)
    return tuple(steady_value(x, i) or 0 for i in (0, 1))


# Shots that hit an enemy although they left beside everywhere the player looked (integrity.silent): [rail hits like that, rail hits, bursts of lightning gun hits like
# that, those hits, all lightning gun hits]. In 217 demos there were 0 in 31,136 rail hits, and 212 bursts in 143,427 lightning gun hits, never more than 3 by one
# player: somebody the demo did not show for a moment. The rates here are several times higher than that.
SILENT_RAIL, SILENT_BEAM, SILENT_SHARE = 1 / 5000, 0.005, 0.25
SNAP = 0.02                             # rail hits with an aim that jumped as the shot left (integrity.snaps): 1 in 130 in 263 demos, and never more than 1 in 12 over 30 hits


def tail(k, n, r):
    """Chance of at least k in n."""
    if k <= 0:
        return 1.0
    q, total = (1 - r) ** n, 0.0
    for i in range(k):
        total += q
        q *= (n - i) / (i + 1) * r / (1 - r)
    if 1 - total > 1e-9:
        return 1 - total
    lg = lambda i: math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * math.log(r) + (n - i) * math.log(1 - r)
    return min(1.0, sum(math.exp(lg(i)) for i in range(k, min(n, k + 60) + 1)))


def jerk_p(jumps, back, n):
    """An aim that jumps as the gun begins to fire, and back as it stops: the chance of this many in n bursts of fire. In 34,871 bursts there were 66 and 1."""
    a = tail(jumps, n, 0.01) if jumps >= 4 and jumps >= 0.1 * n else 1.0
    return min(1.0, 2 * min(a, tail(back, n, 1 / 5000) if back >= 2 else 1.0))


def silent_look(ms, mus=None):
    k, n, bursts, off, hits, jumps, back, held = (int(sum(m['silent'][j] for m in ms if m.get('silent') and len(m['silent']) > j)) for j in range(8))
    ps = [(tail(k, n, SILENT_RAIL) if k >= 2 else 1.0, k, n, 'hit with %d of %d rail shots that did not leave where they were looking' % (k, n)),
          (tail(bursts, hits, SILENT_BEAM) if bursts >= 3 and off >= SILENT_SHARE * hits else 1.0, off, hits, 'hit %d of %d times with a lightning gun that was not pointing at the enemy' % (off, hits)),
          (jerk_p(jumps, back, held), max(jumps, back), held, 'had their aim jump at the very instant the gun began to fire, %d of %d times' % (max(jumps, back), held))]
    snapped, shots = (int(sum(m['silent'][j] for m in ms if m.get('silent') and len(m['silent']) > j)) for j in (8, 9))
    ps.append((tail(snapped, shots, SNAP) if snapped >= 3 and snapped >= 0.1 * shots else 1.0, snapped, shots, 'had their aim jump onto somebody at the very instant of the shot in %d of %d rail hits' % (snapped, shots)))
    i = min(range(4), key=lambda j: ps[j][0])
    p, a, b, say = ps[i]
    if p == 1:
        return None
    return dict(p=min(0.5, 4 * p), part=dict(check=('silent', 'silent', 'jerk', 'jerk')[i], k=a, n=b, usual=0, say=say + ' (rare in the 499 demos these checks were made with)'))


# How soon the aim answers an enemy who moves differently (integrity.quick): how much of the new movement the crosshair took over within 150 ms. What people see
# reaches their hand after about 200 ms, so for them it is close to nothing. Their ping comes on top and is allowed for (integrity.late). Four ways to look at it, because many aimbots help only while firing, or only close to
# an enemy. (usual, how much one match differs from the next) for each, sideways and then up and down, first for others seen in a recording, then for those whose aim
# is known exactly, a little widened from what 263 demos showed. It is the same on every map, and hardly different from person to person (QUICK_PEOPLE). The two
# directions have nothing to do with each other (their correlation is 0.04), so both together say a lot more than one.
QUICK = ((((0.038, 0.022), (0.051, 0.025), (0.018, 0.030), (0.028, 0.038)), ((0.034, 0.018), (0.065, 0.037), (0.026, 0.027), (0.056, 0.048))),
         (((0.025, 0.017), (0.041, 0.021), (0.011, 0.021), (0.019, 0.020)), ((0.020, 0.012), (0.040, 0.016), (0.023, 0.014), (0.040, 0.018))))
QUICK_WHEN = ('', ' while firing', ' when the crosshair was already close to them', ' while firing with the crosshair already close to them')
QUICK_PEOPLE, QUICK_TAIL, QUICK_TRIES = (0.010, 0.014, 0.012, 0.014), (30, 8), 3      # the four ways mostly see the same moments


QUICK_LEAST = 400                # how much there has to be to go by for the narrower ways: with less, the one real player in 499 demos who looked like a program was only chance


def quick_totals(ms):
    """How much more than usual, over matches and directions, each counting by how sure it is: [sum, weight] for each of QUICK_WHEN."""
    out = [0.0] * 8
    for v in (m['quick'] for m in ms if m.get('quick')):
        for way in (0, 1):
            for i in range(4):
                x, sure = v[8 * way + 2 * i:8 * way + 2 * i + 2]
                if sure > 0:
                    usual, differs = QUICK[int(v[16])][way][i]
                    w = 1 / (differs ** 2 + sure ** 2)
                    out[2 * i], out[2 * i + 1] = out[2 * i] + w * (x - usual), out[2 * i + 1] + w
    return out


def quick_value(x, i):
    """How much more than usual on average, from quick_totals."""
    return x[2 * i] / x[2 * i + 1] if x[2 * i + 1] > 1 else None


def quick_z(x, i, usual=0.0):
    v = quick_value(x, i)
    return -9.0 if v is None else (v - max(usual, 0.0)) / math.sqrt(1 / x[2 * i + 1] + QUICK_PEOPLE[i] ** 2)


def quick_own(ms, t=None):
    x = t or quick_totals(ms)
    return tuple(max(0.0, quick_value(x, i) or 0.0) for i in range(4))


@once_each
def quick_look(ms, mus=None):
    """With several matches it has to stay unusual without the most unusual one."""
    xs, best = [m for m in ms if m.get('quick')], (1.0, 0, 0)
    whole_, each = quick_totals(xs), [quick_totals([m]) for m in xs]
    for i in range(4):
        if i and whole_[2 * i + 1] < QUICK_LEAST:
            continue
        usual = max([0] + [(mus or {}).get(m['group'], (0, 0, 0, 0))[i] for m in xs])
        z = quick_z(whole_, i, usual)
        if z <= 0:
            continue
        many = sum(x[2 * i + 1] > 0 for x in each)
        nu = QUICK_TAIL[i > 0 and many < 3]                       # one match has only a few encounters like that, and then a fluke can look like a lot
        p = t_tail(z, nu)
        if many > 1:
            p = max(p, t_tail(min(quick_z([a - b for a, b in zip(whole_, x)], i, usual) for x in each if x[2 * i + 1] > 0), nu) / REST)
        best = min(best, (p, i, quick_value(whole_, i)))
    p, i, v = best
    if p * QUICK_TRIES >= 0.5:
        return None
    usual = QUICK[0][0][i][0]
    return dict(p=min(0.5, QUICK_TRIES * p * (UNMEASURED if unmeasured(ms, 'quick', mus) else 1)), part=dict(check='quick', k=round(100 * (v + usual)), n=100, usual=usual, say='answered enemies who moved '
                'differently within 150 ms of seeing it%s, sooner than a person can see and react: %d%% of the new movement was already in the aim (%d%% is usual)' % (QUICK_WHEN[i], round(100 * (v + usual)), round(100 * usual))))


# How much the aim goes along with enemies behind walls when they move differently (integrity.chases): [how much, how sure], sideways and then up and down, and
# whether the aim is known exactly. Nobody can know such a movement, so it is nearly nothing for everybody; what is left are sounds and the first moment after
# somebody went out of sight. Usual values as for QUICK, from 258 demos with 782 people. People differ by 0.001 from each other. It has nothing to do with near_look (their
# correlation is 0.02): that one asks whether the aim is at the right place, this one whether it moves with them.
CHASE = (((0.0075, 0.0045), (0.0036, 0.0038)), ((0.0036, 0.0035), (0.0019, 0.0030)))
CHASE_PEOPLE, CHASE_TAIL = 0.0014, (30, 8)
CHASE_SURE = 250000              # how much there has to be to go by before a map's own value counts


def chase_totals(ms, mus=None):
    """How much more than usual, over matches and directions, each counting by how sure it is: [sum, weight]. mus: how much more is usual on a map."""
    out = [0.0, 0.0]
    for m in (m for m in ms if m.get('chase')):
        v, here = m['chase'], max(0.0, (mus or {}).get(m.get('group'), (0,))[0])
        for way in (0, 1):
            x, sure = v[2 * way:2 * way + 2]
            if sure > 0:
                usual, differs = CHASE[int(v[4])][way]
                w = 1 / (differs ** 2 + sure ** 2)
                out[0], out[1] = out[0] + w * (x - usual - here), out[1] + w
    return out


def chase_z(x, usual=0.0):
    return (x[0] / x[1] - max(usual, 0.0)) / math.sqrt(1 / x[1] + CHASE_PEOPLE ** 2) if x[1] > 1 else -9.0


def chase_own(ms, t=None):
    x = t or chase_totals(ms)
    return (max(0.0, x[0] / x[1]) if x[1] > 1 else 0.0,)


def chase_look(ms, mus=None):
    """With several matches it has to stay unusual without the most unusual one."""
    xs = [m for m in ms if m.get('chase')]
    whole_, each = chase_totals(xs, mus), [chase_totals([m], mus) for m in xs]
    z = chase_z(whole_)
    if z <= 0:
        return None
    nu = CHASE_TAIL[len(xs) < 3]                                  # as in quick_look
    p = t_tail(z, nu)
    if len(xs) > 1:
        p = max(p, t_tail(min(chase_z([a - b for a, b in zip(whole_, x)]) for x in each), nu) / REST)
    normal = CHASE[0][0][0]
    v = whole_[0] / whole_[1] + normal
    return dict(p=min(0.5, p * (UNMEASURED if unmeasured(ms, 'chase', mus) else 1)), part=dict(check='chase', k=round(1000 * v), n=1000, usual=normal, say='moved the aim along with enemies behind walls '
                'whenever those moved differently, %.1f times as much as is usual' % (v / normal)))


# Shots fired while nobody could be seen near the crosshair: how many went where a hidden enemy was (integrity.blind), of how many, and how many would have by chance,
# judged by where the same enemies were some seconds earlier and later. In 499 demos with 5,900 player-matches people hit such a spot 0.95 times as often as by chance:
# hearing somebody or knowing the map does not show here. One match scatters a little more than chance alone, and the maps of 2025 that were changed since are apart.
BLIND_MORE, BLIND_CV, BLIND_LEAST = 1.05, (0.065, 0.04, 0.02), 4
MAPS_BLIND = dict(akclassics=2.1, **{'4charon': 2.1})
BLIND_ITEMS = 1.9                       # with flags and armor to fight over people know where somebody will come: 1.3 to 2.6 times as often as by chance in TDM and CTF


def blind_totals(ms):
    return [float(sum(m['blind'][j] for m in ms if m.get('blind'))) for j in range(3)]


def blind_own(ms, t=None):
    k, _, e = t or blind_totals(ms)
    return (max(1.0, k / e) if e >= 4 else 1.0,)


def blind_look(ms, mus=None):
    """With several matches it has to stay unusual without the most unusual one."""
    xs = [m for m in ms if m.get('blind')]
    here = lambda m: max(1.0, (mus or {}).get(m.get('group'), (1.0,))[0], MAPS_BLIND.get(str((m.get('group') or ('',))[0]).lower(), 1.0), 1.0 if (m.get('group') or CA[:1])[-1] in (*CA, 'Arena Kings') or 'CA' in str(m['group'][-1]).split() else BLIND_ITEMS)
    rows = [(m['blind'][0], m['blind'][2] * here(m) * BLIND_MORE) for m in xs]

    def chance(rows):
        k, e = int(sum(a for a, _ in rows)), 0.7 + sum(b for _, b in rows)      # what is expected is itself only counted at ten other moments, so a little more than that
        r = 1 / BLIND_CV[(len(rows) >= 3) + (len(rows) >= 10)]
        q = r / (r + e)
        x, total = q ** r, 0.0
        for j in range(k):
            total, x = total + x, x * (r + j) / (j + 1) * (1 - q)
        return max(1e-9, 1 - total) if k >= BLIND_LEAST else 1.0
    p = chance(rows)
    if len(rows) > 1:
        for i in range(len(rows)) if p < 0.1 else ():                  # without any one of them the rest may be up to REST times less unusual, no more
            p = max(p, chance(rows[:i] + rows[i + 1:]) / REST)
    k, n, e = blind_totals(xs)
    return dict(p=min(0.5, p * (UNMEASURED if unmeasured(ms, 'blind', mus) else 1)), part=dict(check='blind', k=int(k), n=int(n), usual=round(e / max(1, n), 3), say='fired at the very spot where a hidden enemy was in %d of %d shots with nobody in sight, '
                '%.1f times as often as at the same enemies\' other spots (about as often is usual)' % (k, n, k / max(0.5, e)))) if p < 0.5 else None


# How long the fire button was held, for guns that keep firing (integrity.lengths): people hold it for anything from an instant to many seconds. The two lengths next
# to each other that somebody has most often hold a third of all presses at most.
EVEN, EVEN_AB, EVEN_MIN = 0.35, 60, 12


def even_look(ms, mus=None):
    xs = [m['even'] for m in ms if m.get('even')]
    x = [sum(v) for v in zip(*xs)]
    n = sum(x)
    if n < EVEN_MIN:
        return None
    k, i = max((x[i] + x[i + 1], i) for i in range(1, len(x) - 2))        # not the shortest: tapping the button is ordinary
    p = 3 * bb_sf(int(k), int(n), EVEN * EVEN_AB, (1 - EVEN) * EVEN_AB)
    return dict(p=p, part=dict(check='even', k=int(k), n=int(n), usual=EVEN, say='held the fire button for nearly the same time, %d to %d ms, in %d of %d bursts' % (25 * (i + 4), 25 * (i + 6), k, n))) if p < 0.5 else None


def even_totals(ms):
    return [float(sum(v)) for v in zip(*(m['even'] for m in ms if m.get('even')))]


# How often a gun that keeps firing stopped within 150 ms after the crosshair had slipped off somebody (integrity.let_go): 3,783 of 107,807 real cases, and
# 18 in 100 at most for anybody with 40 or more. What is allowed for, and how much people may differ.
LET, LET_AB = 0.08, 16


def letgo_look(ms, mus=None):
    k, n = (sum(m['letgo'][j] for m in ms if m.get('letgo')) for j in (0, 1))
    p = bb_sf(int(k), int(n), LET * LET_AB, (1 - LET) * LET_AB) if k >= 3 else 1.0
    return dict(p=p, part=dict(check='letgo', k=int(k), n=int(n), usual=0.03, say='stopped firing within 150 ms after the aim slipped off an enemy in %d of %d cases, sooner than a person can react '
                '(3%% is usual)' % (k, n))) if p < 0.5 else None


def letgo_totals(ms):
    return [float(sum(m['letgo'][j] for m in ms if m.get('letgo'))) for j in (0, 1)]


# How often the aim, resting at first, got onto a visible enemy 8 to 25 degrees away the way a program does, the largest piece first (integrity.locks): [so many times,
# cases, cases with 15 degrees or more]. With everybody taken where the player saw them, in 499 demos 635 of 35,529 real cases, 9,015 of them beyond 15 degrees, and never more
# than 19 in 100 for anybody with 20 or more. LOCK is what is usual below and beyond, a little rounded up, LOCK_MORE how much more is allowed for, LOCK_AB how much people may differ
LOCK, LOCK_MORE, LOCK_AB = (0.022, 0.009), 1.55, 60


def locks_look(ms, mus=None):
    k, n, far = locks_totals(ms)
    usual = (LOCK[0] * (n - far) + LOCK[1] * far) / n if n else 0
    a = LOCK_MORE * usual * LOCK_AB
    p = bb_sf(int(k), int(n), a, LOCK_AB - a) if k >= 3 else 1.0
    return dict(p=p, part=dict(check='locks', k=int(k), n=int(n), usual=usual, say='got onto an enemy with the largest piece of the way first in %d of %d cases, where a hand gathers speed '
                '(%.1f%% is usual)' % (k, n, 100 * usual))) if p < 0.5 else None


def locks_totals(ms):
    return [float(sum(m['locks'][j] for m in ms if m.get('locks'))) for j in (0, 1, 2)]


# The lightning gun fires every 50 ms. How often at least 36 of 40 shots in a row hit one enemy on the move (integrity.streak), of how many such stretches, and how long
# hits went on while the gun pointed 1.5 to 30 degrees beside them (integrity.beside_them: every hit beyond the third in a row). In 499 demos with 5,926 player-matches a
# stretch like that came up 5 times in 13,127 and never twice for anybody in a match; the longest run of hits beside was 7, once in 347,494 hits.
ZAPS, ZAPS_WIDE = 1 / 300, 1 / 30000      # the second: runs of 8 hits or more beside the enemy, for every lightning gun hit. In 359,401 there was none, 7 at most. It takes two
NEAR_RAIL = 1 / 1000                    # rail hits more than 1.5 degrees beside: 19 of 61,028 confirmed ones, never three by one player in a match. It takes three
BESIDE_RAIL = 1 / 50000                 # rail hits that left 12 degrees or more beside everywhere the player looked: none in 61,028. A video of a silent aimbot shows one like that


def zaps_look(ms, mus=None):
    k, n, wide, hits, far, rails, near = zaps_totals(ms)
    a = tail(int(k), int(n), ZAPS) if k >= 3 else 1.0
    b = tail(int(wide), int(max(wide, hits)), ZAPS_WIDE) if wide >= 2 else 1.0
    c = tail(int(far), int(max(far, rails)), BESIDE_RAIL) if far >= 2 else 1.0      # one alone can be a mistake in the measurement: it is a moment to watch, not a reason to name somebody
    e = tail(int(near), int(max(near, rails)), NEAR_RAIL) if near >= 3 else 1.0
    p = min(0.5, 4 * min(a, b, c, e))
    if e < min(a, b, c) and p < 0.5:
        return dict(p=p, part=dict(check='silent', k=int(near), n=int(rails), usual=0, say='hit somebody with %d of %d rail shots that went beside everywhere they were looking, by more than 1.5 degrees (nobody had three in one match in the 499 demos these checks were made with)' % (near, rails)))
    if c <= min(a, b) and p < 0.5:
        return dict(p=p, part=dict(check='silent', k=int(far), n=int(rails), usual=0, say='hit somebody with %d of %d rail shots that went at least 12 degrees beside everywhere they were looking (not seen in 61,028 rail hits of the demos these checks were made with)' % (far, rails)))
    return dict(p=p, part=dict(check='zaps', k=int(k), n=int(n), usual=0, say='hit with at least 36 of 40 lightning gun shots in a row in %d of %d stretches of two seconds, against enemies on the move (5 of 13,127 in the demos these checks were made with)' % (k, n))
                if a <= b else dict(check='beside', k=int(wide), n=int(hits), usual=0, say='%d times kept hitting with the lightning gun, 8 hits or more in a row, while it pointed beside the enemy (7 in a row is the most in 359,401 hits of other people)' % wide)) if p < 0.5 else None


# Every rocket, grenade and plasma ball, as the server let it fly (integrity.launches): how many left more than 3 and more than 8 degrees beside everywhere the player looked. Of
# 384,000 in 499 demos 139 and 12, never more than three and one by one player in a match. And of those at an enemy on the move, how many went within one degree of the
# exact spot (integrity.ahead): 11 in 100, and everybody is the same there, apart from chance.
ASTRAY, FAR_ASTRAY, AHEAD, AHEAD_SAME = 1 / 300, 1 / 3000, 0.15, 60


def flown_look(ms, mus=None):
    x = flown_totals(ms)
    n, near, far, shots, right = int(x[0]), int(x[1]), int(x[2]), int(x[3]), int(max(x[4:8]))
    a = min(tail(near, n, ASTRAY) if near >= 4 else 1.0, tail(far, n, FAR_ASTRAY) if far >= 2 else 1.0)
    b, hits, off = flown_p(x[3:8]), int(x[8]), int(x[9])
    c = tail(off, hits, ASTRAY) if off >= 4 else 1.0
    if c < min(a, b) and c < 0.25:
        return dict(p=2 * c, part=dict(check='silent', k=off, n=hits, usual=0, say='hit with a machine gun in %d different seconds while it pointed more than 5 degrees beside, in %d hits (two is the most in a match in the demos these checks were made with)' % (off, hits)))
    p = min(0.5, 2 * min(a, b))
    if p >= 0.5:
        return None
    return dict(p=p, part=dict(check='astray', k=near, n=n, usual=0, say='fired %d of %d rockets, grenades and plasma balls that left more than 3 degrees beside everywhere they were looking (three is the most in a match in the demos these checks were made with)' % (near, n))
                if a <= b else dict(check='ahead', at=x[4:8].index(max(x[4:8])), k=right, n=shots, usual=0.11, say='put %d of %d rockets and plasma balls within one degree of the exact spot ahead of an enemy on the move (1 in 9 is usual, for everybody)' % (right, shots)))


def flown_p(x):
    """How unusual these are for leading a moving enemy exactly: x = [shots, right if they saw the enemy 0, 1, 2, 3 snapshots late]."""
    return 4 * bb_sf(int(max(x[1:])), int(x[0]), AHEAD_SAME * AHEAD, AHEAD_SAME * (1 - AHEAD)) if max(x[1:]) >= 5 else 1.0      # the best of four guesses


# Where rails and the lightning gun hit enemies on level ground, up and down (integrity.height): a program aims at the same height every time, a hand does not. In 499
# demos with 19,647 rail hits and 54,643 looks at the lightning gun, one every half second, half of all player-matches had 1 of 4 within 2 units, one in a hundred 1 of 2, the
# highest 2 of 3.
HEIGHTS, HEIGHT_SAME, HEIGHT_WIDE, HEIGHT_LEAST = (((2.0, 0.25), (6.0, 0.48)), ((2.0, 0.40), (6.0, 0.70))), 100, 2.0, 6      # units and share, for the rail and for the lightning gun:
# in a match of close lightning gun fights everybody stays at one height. In five demos of 2014 all four players had 1 of 3 within 2 units and 6 of 10 within 6, not only the one
# who was accused. And whoever keeps the crosshair level hits everybody on the same floor at their own eye height, near or far. So hits up there say nothing:
HEIGHT_LEVEL = 18.0
HEIGHT_USUAL = ((0.25, 0.40), (0.25, 0.40))      # what half of all player-matches have, within 2 and 6 units: only for comparing, the limits above are wider on purpose


def height_totals(ms):
    """All heights of the rail, and of the lightning gun."""
    return [sorted(z for m in ms if m.get('height') for z in m['height'][i] if z < HEIGHT_LEVEL) for i in (0, 1)]


def heights(v):
    return [[x[0] for x in v['heights'] if x[3] == g] for g in ('RG', 'LG')]


def same_height(v, wide=2.0):
    """(how many of these heights lie within so many units of each other, from where)."""
    v = sorted(v)
    return max(((bisect.bisect_right(v, z + wide) - i, z) for i, z in enumerate(v)), default=(0, 0.0))


def height_best(ms):
    """(chance, hits at one height, of, gun, width, from which height, what is usual), the most unusual of rail and lightning gun and of both widths. The clips that are shown come
    from the same one."""
    ps = [(1.0, 0, 0, 'RG', 2.0, 0.0, 0.25)]
    for v, gun, rates, usual in zip(height_totals(ms), ('RG', 'LG'), HEIGHTS, HEIGHT_USUAL):
        for (wide, rate), half in zip(rates, usual):
            k, low = same_height(v, wide)
            if k >= HEIGHT_LEAST:
                ps.append((3 * bb_sf(k, len(v), HEIGHT_SAME * rate, HEIGHT_SAME * (1 - rate)), k, len(v), gun, wide, low, half))
    return min(ps)


def height_look(ms, mus=None):
    p, k, n, gun, wide, low, half = height_best(ms)
    return dict(p=p, part=dict(check='height', at=(gun, low, wide), k=k, n=n, usual=half, say='hit enemies at the same height, to within %d units, in %d of %d looks at the %s (%d in 100 is usual)' % (
        wide, k, n, 'rail' if gun == 'RG' else 'lightning gun', 100 * half))) if p < 0.5 else None


# How soon somebody who comes into view is hit with the railgun (integrity.firsts): within 175 ms, which is guessing for everybody, and within 250 ms, which only quick people manage
# now and then. How often that is usual depends on how far from the crosshair the enemy came into view: 6,768 such hits of 641 people, for each of
# which a kill message says whom it hit. Reactions begin at 200 ms: twice as many hits as in the 25 ms before, and then more and more.
FIRST = (175, 250)
FIRST_AT = (3, 8, 20)               # degrees
FIRST_USUAL = ((0.031, 0.008, 0.005, 0.002), (0.102, 0.059, 0.025, 0.0075))
FIRST_CV, FIRST_LEAST = ((0.45, 0.45), (0.35, 0.3)), (3, 4)      # how much people may differ, for one or two matches and for more; the least to go by


def first_usual(far):
    i = sum(far >= x for x in FIRST_AT)
    return tuple(t[i] for t in FIRST_USUAL)


def nb_sf(k, mean, cv2):
    """How often luck alone gives k or more where this many are usual, when people differ by this much (gamma and Poisson)."""
    r = 1 / cv2
    p = r / (r + mean)
    x, below = p ** r, 0.0
    for j in range(int(k)):
        below += x
        x *= (r + j) / (j + 1) * (1 - p)
    return max(1e-12, 1 - below)


FIRST_MODE = 1.7, 2.3                    # in other modes than Clan Arena, and in organized matches, people hit sooner: up to 1.8 times as often within 175 ms, 2.2 within 250


def first_own(ms, t=None):
    k, e, k2, e2, *_ = t or first_totals(ms)
    return (max(1.0, k / e) if e >= 4 else 1.0, max(1.0, k2 / e2) if e2 >= 4 else 1.0)


def first_look(ms, mus=None):
    """With several matches it has to stay unusual without any one of them."""
    xs = [m for m in ms if m.get('first')]
    mode = lambda m, i: 1.0 if str((m.get('group') or ('', 'Clan Arena'))[-1]) == 'Clan Arena' else FIRST_MODE[i]
    here = lambda m, i: max(mode(m, i), ((mus or {}).get(m.get('group')) or (1.0, 1.0))[i])
    many, ps = len(xs) >= 3, []
    for i in (0, 1):
        rows = [(m['first'][2 * i], m['first'][2 * i + 1] * here(m, i)) for m in xs]
        chance = lambda rows: nb_sf(sum(k for k, _ in rows), 0.2 + 1.1 * sum(e for _, e in rows), FIRST_CV[i][many]) if sum(k for k, _ in rows) >= FIRST_LEAST[i] else 1.0
        p = chance(rows)
        for j in range(len(rows)) if len(rows) > 1 and p < 0.1 else ():
            p = max(p, chance(rows[:j] + rows[j + 1:]) / REST)
        ps.append((p, sum(k for k, _ in rows), sum(e for _, e in rows)))
    i = int(ps[1][0] < ps[0][0])
    p, k, e = 2 * ps[i][0], ps[i][1], ps[i][2]
    n = int(first_totals(xs)[4])
    return dict(p=p, part=dict(check='first', k=int(k), n=n, usual=e / max(1, n), at=FIRST[i], say='hit enemies with the railgun within %.2f seconds of their coming into view, %d times in %d such hits, where %.1f would be usual' % (FIRST[i] / 1000, k, n, e))) if p < 0.5 else None


def first_totals(ms):
    return [float(sum(m['first'][j] for m in ms if m.get('first'))) for j in range(5)]


def flown_totals(ms):
    return [float(sum(m['flown'][j] for m in ms if m.get('flown') and len(m['flown']) > j)) for j in range(10)]


def zaps_totals(ms):
    return [float(sum(m['zaps'][j] for m in ms if m.get('zaps') and len(m['zaps']) > j)) for j in range(7)]


def silent_totals(ms):
    return [float(sum(m['silent'][j] for m in ms if m.get('silent') and len(m['silent']) > j)) for j in range(10)]


def silent_own(ms, t=None):
    return (0, 0)


# Many matches of one player. Somebody who cheats a little, or carefully, in all of them is only a little above the usual every time, but over and over. How much
# that average differs between people was measured on 1,557 demos: (typical, between people, between two matches of one person, between maps), in the spreads of the
# single match. One match has nothing to do with the last one, so thirty of them say a lot. Slightly widened, because nobody knows who in there plays clean.
SEASON_MIN = 8
SEASON_NEAR = ((-0.16, 0.22, 1.02, 0.21), (0.02, 0.22, 1.02, 0.18), (-0.09, 0.22, 1.02, 0.21))      # for each of near_sets


def season(rows, usual):
    """rows: [(value, map)]. (chance, how many are above the typical value, how many), or None. It has to hold without the most unusual match."""
    if len(rows) < SEASON_MIN:
        return None
    typical_, people, matches, maps = usual

    def z(x):
        here = {}
        for _, g in x:
            here[g] = here.get(g, 0) + 1
        n = len(x)
        return (sum(v for v, _ in x) / n - typical_) / math.sqrt(people ** 2 + maps ** 2 * sum(c * c for c in here.values()) / n / n + matches ** 2 / n)
    rest = sorted(rows, key=lambda x: x[0])[:-1]
    return max(t_tail(z(rows), 30), t_tail(z(rest), 30) / REST), sum(v > typical_ for v, _ in rows), len(rows)


def near_season(ms, mus=None):
    """Only from other people's recordings: too few people recorded enough of their own matches to know what is usual there."""
    best = []
    for i, (at, usual, _, w) in enumerate(near_sets(0)):
        here = lambda g: (max(usual[0], near_usual(mus, g, i, 0)), *usual[1:])
        rows = [(near_z(v[at], v[at + 1], here(m['group'])), str(m['group'][0]).lower()) for m in ms if m.get('near') for v in [m['near'][0]] if len(v) > at + 1 and v[at] + v[at + 1] >= 8]
        x = season(rows, SEASON_NEAR[i])
        if x:
            best.append((*x, w))
    if not best:
        return None
    p, k, n, w = min(best)
    return dict(p=min(0.5, p * THREE * (UNMEASURED if unmeasured(ms, 'near', None) else 1)), part=dict(check='sense', k=k, n=n, usual=0.5, say='aimed %s hidden enemies more than is usual in %d of %d matches, '
                'too steadily for luck' % ('right at' if w < 5 else 'at or just beside', k, n)))


def together(look, over):
    """Everything added up, or match by match, whichever says more. That is two tries."""
    def f(ms, mus=None):
        a, b = look(ms, mus), over(ms, mus)
        if not b:
            return a
        x = min((x for x in (a, b) if x), key=lambda x: x['p'])
        return dict(x, p=min(0.5, 2 * x['p']))
    return f


def fisher(ps):
    """The chance that the product of so many independent chances is this small."""
    x = -sum(math.log(max(1e-300, p)) for p in ps)
    term = total = 1.0
    for i in range(1, len(ps)):
        term *= x / i
        total += term
    return min(1.0, math.exp(-x) * total)


def joint(*checks, sure=1):
    """Several checks that have nothing to do with each other in people (their results hardly correlate: 0.17 at most, mostly under 0.05). Then mild results in
    all of them together say more than the strongest one alone. checks: [(name, look, how many usual values)]. One that says nothing counts as an even chance,
    one that could not be measured does not count. sure: how much too careful the result was found to be on real players."""
    def f(ms, mus=None):
        got, at = [], 0
        for what, look, n in checks:
            if any(m.get(what) for m in ms):
                x = look(ms, {g: v[at:at + n] for g, v in (mus or {}).items()})
                got.append((x['p'] if x else 0.5, x))
            at += n
        if not any(x for _, x in got):
            return None
        first, *rest = sorted((g for g in got if g[1]), key=lambda g: g[0])
        return dict(p=min(0.5, fisher([p for p, _ in got]) / sure), part=dict(first[1]['part'], p=first[0]), more=[dict(x['part'], p=p) for p, x in rest if p < 0.2])      # each with its own chance: a weak one explains, it does not support
    return f


def every_own(*checks):
    """What each of them says is usual for this player, one after the other, always as many values as joint() expects."""
    def f(ms, t):
        out, at = (), 0
        for own, wide, n in checks:
            v = tuple(own(None, t[at:at + wide]))[:n]
            out, at = out + v + (0,) * (n - len(v)), at + wide
        return out
    return f


def every_total(*totals):
    return lambda ms: [x for f in totals for x in f(ms)]


# The three looks at aim are each so careful that all together come out too high: of 6,167 real player-matches 21 got 0.01 or less with a third of the result, where 62 may.
# But the first two are not quite apart since the aim is compared with where the player saw the enemies (in 53 matches both are below 0.2, where chance makes 20), so only a part
# of that is taken back
AIMS_SURE = 1.5
AIMS = (('stick', stick_look, 2), ('steady', steady_look, 2), ('quick', quick_look, 4))
aims_own, aims_totals = every_own((stick_own, 6, 2), (steady_own, 4, 2), (quick_own, 8, 4)), every_total(stick_totals, steady_totals, quick_totals)
both_own, both_totals = every_own((near_value, 4 * (1 + len(WIDTHS)) + 1, 6), (chase_own, 2, 1)), every_total(near_totals, chase_totals)
ALL_LOOKS = (('near', 'wall', near_look, near_value), ('stick', 'aim', stick_look, stick_own), ('steady', 'aim', steady_look, steady_own), ('silent', 'aim', silent_look, silent_own),
         ('chase', 'wall', chase_look, chase_own), ('quick', 'aim', quick_look, quick_own),
         ('both', 'wall', joint(('near', near_look, 6), ('chase', chase_look, 1)), both_own), ('aims', 'aim', joint(*AIMS, sure=AIMS_SURE), aims_own), ('even', 'trigger', even_look, silent_own), ('letgo', 'trigger', letgo_look, silent_own), ('locks', 'aim', locks_look, silent_own), ('zaps', 'aim', zaps_look, silent_own), ('blind', 'wall', blind_look, blind_own), ('flown', 'aim', flown_look, silent_own), ('height', 'aim', height_look, silent_own), ('first', 'aim', first_look, first_own))
TOTALS = dict(near=near_totals, stick=stick_totals, steady=steady_totals, silent=silent_totals, chase=chase_totals, both=both_totals, aims=aims_totals, letgo=letgo_totals, locks=locks_totals, zaps=zaps_totals, blind=blind_totals, flown=flown_totals, height=lambda ms: [], first=first_totals, quick=quick_totals, even=even_totals)      # with these, a player's other matches are everything minus the one looked at
ALL_LONG = dict(near=together(near_look, near_season), silent=silent_look, both=joint(('near', together(near_look, near_season), 6), ('chase', chase_look, 1)), quick=quick_look, aims=joint(*AIMS, sure=AIMS_SURE), even=even_look, letgo=letgo_look, locks=locks_look, zaps=zaps_look, blind=blind_look, flown=flown_look, height=height_look, first=first_look)
# LONG: the ones that single somebody out, over all matches of a player. The others count only together with the ones that look at the same kind of help
# On trial: measured and shown when somebody is looked up, but they put nobody on the list and have no say in who is the most unusual. For 'first' and 'height' too few hits are
# certain, and how high a hit was cannot be checked with anything in a demo. For 'blind' it was only checked with kills whether somebody could be seen. On the demos they were
# made with they changed nothing: nobody more or less.
TRIAL = ('first', 'blind', 'height')


def use(trial=TRIAL, off=()):
    """Which looks count, for the list and for the order alike."""
    global LOOKS, LONG
    LOOKS = tuple(x for x in ALL_LOOKS if x[0] not in trial and x[0] not in off)
    LONG = {k: v for k, v in ALL_LONG.items() if k not in trial and k not in off}


use()
TRIES = 4                              # that many different looks at one player by chance, so each has to be that much more unusual: near, quick and the two joint ones. The
# ones at shots beside the aim, how long the button is held and when it is let go are no gamble: their rates are set so high that nobody gets near them. The same goes for
# shots at hidden enemies, exact leads and heights: of 5,300 to 5,900 real player-matches 1, 1 and none came below 0.01, where 55 are allowed


def once(parts):
    """Every check only once, the first time it comes up."""
    return [q for i, q in enumerate(parts) if q['check'] not in [x['check'] for x in parts[:i]]]


ALREADY = ('near', 'chase', 'both', 'blind', 'quick', 'aims')      # these allow for modes nobody measured themselves


def careful(x, ms, what, mus):
    """In a mode, or on a map, for which nobody knows what is normal, everything has to be more unusual."""
    return dict(x, p=min(1.0, x['p'] * UNMEASURED)) if x and what not in ALREADY and unmeasured(ms, what, mus) else x


def signed(x):
    """Everything a look says, each with how unusual it is by itself."""
    return [dict(x['part'], p=x['part'].get('p', x['p']))] + x.get('more', [])


def with_looks(w, looks, limit, look_limit=None):
    """Joins the checks above to the counted ones. looks: [(family, result)]. Each of them has to be TRIES times as unusual.
    None unless something is beyond its limit."""
    look_limit = look_limit or limit
    odd = bool(w) and w['p'] < 0.05
    w = dict(w, p=min(1.0, w['p'] * TRIES)) if w else None
    good = sorted((x for x in looks if x[1] and x[1]['p'] * TRIES < look_limit), key=lambda x: x[1]['p'])
    if not good or w and w['p'] <= good[0][1]['p'] * TRIES and w['p'] < limit * 0.1:
        return w if w and w['p'] < limit else None
    keep = w if odd else dict(families=[], parts=[])
    return dict(p=min(good[0][1]['p'] * TRIES, w['p'] if w else 1.0), families=sorted(set(keep['families']) | {f for f, _ in good}), parts=once([q for _, x in good for q in signed(x)] + keep['parts']))


def whole(ms, pool=None):
    """All of a player's matches together, every check added up, against how real players differ from each other. This is what
    can work from a single demo: several mildly odd checks count, not only the single worst one. pool: what everybody did
    on each map. Where a map makes something ordinary, the higher rate counts, so a map can clear a player but never blame one."""
    ps, parts, here, kept = {}, [], {}, {}
    for m in ms if pool else ():                   # the player's own share of the pool
        for c in FAMILY:
            a = here.setdefault((c, m['group']), [0, 0])
            a[0], a[1] = a[0] + m['c'][c][0], a[1] + m['c'][c][1]
    def usual(c, g):
        if (c, g) not in kept:
            kept[c, g] = max(base_rate(c, g), typical(c, pool, g, here[c, g]) if pool else 0)
        return kept[c, g]
    for c in FAMILY:
        k, n = sum(m['c'][c][0] for m in ms), sum(m['c'][c][1] for m in ms)
        if n < 2:
            continue
        t = sum(m['c'][c][1] * usual(c, m['group']) for m in ms) / n
        ab = SPREAD[c] * WHOLE_CAUTION
        p = bb_sf(k, n, t * ab, (1 - t) * ab)
        ps[c] = p
        if p < 0.05 and k >= 2:
            parts.append((p, c, k, n, t))
    if not parts or support(parts) < 3:
        return None
    parts.sort()
    return dict(p=add_up(one_each(ps)), families=sorted({FAMILY[x[1]] for x in parts}), parts=[dict(check=c, k=k, n=n, usual=t, p=p) for p, c, k, n, t in parts])


def within(matches):
    """Measures how much each check varies between matches of the same player, when there is enough data."""
    out = {c: max(3.0, v * CAUTION) for c, v in WITHIN.items()}
    acc = {}
    for ms in matches.values():
        if len(ms) < 4:
            continue
        for c in FAMILY:
            K, N = sum(m['c'][c][0] for m in ms), sum(m['c'][c][1] for m in ms)
            if N < 40 or K < 2:
                continue
            r = K / N
            a = acc.setdefault(c, [0.0, 0.0, 0])
            for m in ms:
                k, n = m['c'][c]
                if n >= 3:
                    a[0] += (k - n * r) ** 2 / n - r * (1 - r)
                    a[1] += (n - 1) * r * (1 - r)
                    a[2] += 1
    for c, (num, den, cnt) in acc.items():
        if cnt >= 300 and den > 0:
            rho = max(num / den, 1e-3)
            out[c] = min(max((1 / rho - 1) * MARGIN, 3.0), float(WITHIN[c]))
    return out


def spikes(ms, pool, conc, limit=SPIKE_P):
    """Matches where a player does things far more often than in their own other matches and than others on that map.
    ms: [{demo, group, c: {check: (k, n)}}]. Returns [{demo, p, parts}], p already corrected for the number of matches."""
    tot = {c: (sum(m['c'][c][0] for m in ms), sum(m['c'][c][1] for m in ms)) for c in FAMILY}
    here = {}                                      # the player's own share of the pool: never compare someone with themselves
    if pool:
        for m in ms:
            for c in FAMILY:
                a = here.setdefault((c, m['group']), [0, 0])
                a[0], a[1] = a[0] + m['c'][c][0], a[1] + m['c'][c][1]
    kept = {}
    def usual(c, g):
        if (c, g) not in kept:
            kept[c, g] = typical(c, pool, g, here.get((c, g), (0, 0)))
        return kept[c, g]
    units = [[m] for m in ms] + evenings(ms)
    out, alone = [], {}
    for u in units:
        ps, parts = {}, []
        for c in FAMILY:
            k, n = sum(m['c'][c][0] for m in u), sum(m['c'][c][1] for m in u)
            if n < 2:
                continue
            t = sum(m['c'][c][1] * usual(c, m['group']) for m in u) / n
            K, N = tot[c][0] - k, tot[c][1] - n
            own = (K + SHRINK * t) / (N + SHRINK)
            e = min(max(own, t), 0.95)                 # must beat both their own habit and the usual rate
            p = bb_sf(k, n, e * conc[c], (1 - e) * conc[c])
            ps[c] = p
            if p < 0.05 and k >= 2:
                parts.append((p, c, k, n, e))
        if not parts:
            continue
        parts.sort()
        p, size = add_up(one_each(ps)), len(u)
        if size == 1:
            alone[u[0]['demo']] = p
        elif p >= min(alone.get(m['demo'], 1.0) for m in u):
            continue                                       # one match explains the evening: only that match counts
        else:                                              # leave out matches of that evening that look ordinary
            u = [m for m in u if any(m['c'][c][0] >= 2 and m['c'][c][0] > 1.5 * e * m['c'][c][1] for _, c, _, _, e in parts)]
        padj = min(1.0, p * len(units))                    # matches and evenings overlap, so they are not taken as independent
        fam = {FAMILY[x[1]] for x in parts}
        if padj < limit and support(parts) >= 3:
            out += [dict(demo=m['demo'], p=padj, span=size, families=sorted(fam), parts=[dict(check=c, k=k, n=n, usual=e, p=q) for q, c, k, n, e in parts]) for m in u]
    best = {}
    for x in sorted(out, key=lambda x: (x['p'], x['span'])):
        best.setdefault(x['demo'], x)
    return list(best.values())


def look_spikes(ms, mus, limit, found):
    """Matches, and evenings of matches, where one of these checks is far above the same player's other matches. An evening is what
    finds a mild cheat that no single match gives away."""
    out = {x['demo']: x for x in found}
    more = lambda a, b: tuple(map(max, a, b)) if isinstance(a, tuple) else max(a, b)
    units = [[m] for m in ms] + evenings(ms)
    for what, family, look_, own_ in LOOKS:
        if what not in LONG:
            continue
        alone, whole_, sums = {}, TOTALS[what](ms), TOTALS[what]
        for u in units:
            u = [m for m in u if m.get(what)]
            if not u:
                continue
            own = own_(None, [round(a - b, 6) for a, b in zip(whole_, sums(u))])
            usual = {m['group']: own if mus[what].get(m['group']) is None else more(own, mus[what][m['group']]) for m in u}
            look = look_(u, usual)
            new = UNMEASURED if unmeasured(u, what, mus[what]) else 1
            p = min(1.0, look['p'] * TRIES * new * len(units)) if look else 1
            if len(u) == 1:
                alone[u[0]['demo']] = min(p, alone.get(u[0]['demo'], 1))
            elif p >= min(alone.get(m['demo'], 1) for m in u):
                continue                                       # one match explains the evening: only that match counts
            else:                                              # leave out matches of that evening that look ordinary
                u = [m for m in u if (look_([m], usual) or dict(p=1))['p'] < 0.2] or u
            if p >= limit:
                continue
            for m in u:
                was = out.get(m['demo'])
                if was and p >= was['p'] and look['part']['check'] in [q['check'] for q in was['parts']]:
                    continue                                   # the match by itself already says this
                here = signed(look)
                part = once(here + (was['parts'] if was else []) if not was or p < was['p'] else was['parts'] + here)
                out[m['demo']] = dict(demo=m['demo'], p=min(p, was['p'] if was else 1), span=len(u) if not was or p < was['p'] else was['span'], families=sorted({family} | set(was['families'] if was else [])), parts=part)
    return sorted(out.values(), key=lambda x: (x['p'], x['demo']))      # the same whatever order the demos came in


def evenings(ms):
    """Matches played in one sitting, when that is more than one match and not nearly everything. Cheats tend to stay on for an
    evening, and several matches together show what one is too short for. An evening counts as one unit that can be off as a
    whole, exactly like a single match, so a player's good night is not mistaken for proof."""
    ms = sorted((m for m in ms if m.get('at')), key=lambda m: m['at'])
    runs = []
    for m in ms:
        if runs and m['at'] - runs[-1][-1]['at'] < EVENING_S:
            runs[-1].append(m)
        else:
            runs.append([m])
    return [r for r in runs if 2 <= len(r) <= len(ms) * 0.6]


def second_look(level, top, more=()):
    """What to think of the analyzer's own level. top: its 'Top finding' text. more: the checks that stand out for this player
    here. Only one that looks at something else supports the level. Returns (weight, sentence)."""
    if level not in ('High', 'Elevated', 'Watch'):
        return '', ''
    key = next((v for k, v in LABELS.items() if top.startswith(k)), '')
    if key and set(more) - set(RELATED.get(key, ())):
        return 'solid', 'The check behind this level over-flags when it stands alone, but here a check of something else points the same way.'
    if key:
        x, n = OVERFLAGS[key]
        return 'needs support', ('This level rests on one check that over-flags: across %s real players, about %d times more than '
                                 'expected reached a score this extreme. %sLook for a second, different sign.' % (
                                     format(n, ','), x, TOP_PERCENT[key] + '. ' if key in TOP_PERCENT else ''))
    return 'solid', 'The check behind this level does not over-flag: over thousands of players, scores this extreme were about as rare as they should be.'


def limits(players):
    """(one match, everything together, one of the LOOKS over all matches). The more players are searched, the more extreme a result has
    to be to be shown. The last one can be less strict in a big folder, because its normal values were widened on purpose: among 406
    real players the most unusual one was still six times above it, where luck alone would have put about four below."""
    return (SPIKE_P, 0.01, 0.01) if players < MANY else (SPIKE_SURE, 0.003, 0.01) if players < 1000 else (0.002, 0.001, 0.003) if players < 3000 else (0.001, 0.0005, 0.0015)


def gather(results):
    """({player key: [match]}, {(check, map and mode): [times, chances]}). Each demo file counts once."""
    matches, pool, seen = {}, {}, set()
    for r in results:
        if r['sha1'] in seen or r['bots']:
            continue
        seen.add(r['sha1'])
        g = (r['map'].lower(), r['gametype'])
        for key, c in r['counts']:
            if not key:
                continue
            if not key.startswith('steam:'):
                key += '@' + r['slug']                   # a name only means the same person inside one demo
            cc = {x: c.get(x, (0, 0)) for x in FAMILY}
            if not any(n for _, n in cc.values()) and not any(c.get(x) for x, *_ in ALL_LOOKS):
                continue
            matches.setdefault(key, []).append(dict(demo=r['slug'], group=g, c=cc, at=r.get('level_start'), near=c.get('near'), stick=c.get('stick'), steady=c.get('steady'), silent=c.get('silent'),
                                                     quick=c.get('quick'), curve=c.get('curve'), chase=c.get('chase'), even=c.get('even'), letgo=c.get('letgo'), locks=c.get('locks'), zaps=c.get('zaps'), blind=c.get('blind'), flown=c.get('flown'), height=c.get('height'), first=c.get('first'), reacts=c.get('reacts'),
                                                     both=c.get('near') or c.get('chase'), aims=c.get('stick') or c.get('steady') or c.get('quick')))
            for x, (k, n) in cc.items():
                a = pool.setdefault((x, g), [0, 0])
                a[0], a[1] = a[0] + k, a[1] + n
    return matches, pool


ENOUGH = (5, 25)                        # looks at hidden enemies' other spots: below the first nearly nothing can be found, from the second on a wallhack used for a fifth of the
# time was found 97 times in 100 in new demos, in between 76


def standing(matches):
    """Where everybody is on the two looks at aim, for looking up one player: {player key: [dict(id, value, usual, looks, above, others, enough)]}.
    above: percent of the other players here with less, or None when there are fewer than 20 to compare with."""
    out, rank = {}, {}
    for key, ms in matches.items():
        rows = []
        for own in (0, 1):
            a, b, *_ = near_sum(ms, own)
            if b >= 2:
                rows.append(dict(id='near' + 'so'[own], value=(a + 1) / (b + 1), usual=math.exp(NEAR[own][0]), looks=round(b), z=near_z(a, b, NEAR[own]), enough=sum(b >= x for x in ENOUGH)))
        x = stick_totals(ms)
        for i in (0, 1):
            v = stick_value(x, i)
            if v:
                k, n, e = x[3 * i:3 * i + 3]
                rows.append(dict(id=('fire', 'rest')[i], value=k / n, usual=e / n, looks=round(n), z=(v[0] - STICK[i][0]) / math.sqrt(STICK[i][1] ** 2 + STICK[i][2] / v[1]), enough=1 + (n >= 600)))
        x = steady_totals(ms)
        v = steady_value(x, 0)
        if v is not None:
            rows.append(dict(id='steady', value=v, usual=0.07, looks=round(x[0]), z=(v - 0.07) / math.sqrt(0.02 ** 2 + 0.07 / x[0]), enough=1 + (x[0] >= 40)))
        x = quick_totals(ms)
        v = quick_value(x, 0)
        if v is not None:
            rows.append(dict(id='quick', value=max(0.0, v + QUICK[0][0][0][0]), usual=QUICK[0][0][0][0], looks=sum(1 for m in ms if m.get('quick')), z=quick_z(x, 0), enough=1 + (x[1] > 2500),
                             curve=chart.answer([(m.get('curve'), m['quick'][16]) for m in ms if m.get('quick')])))
        x = chase_totals(ms)
        if x[1] > 1:
            rows.append(dict(id='chase', value=max(0.0, x[0] / x[1] / CHASE[0][0][0] + 1), usual=1.0, looks=sum(1 for m in ms if m.get('chase')), z=chase_z(x), enough=1 + (x[1] > 80000)))
        k, n, far = locks_totals(ms)
        if n >= 5:
            usual = LOCK[0] * (n - far) + LOCK[1] * far
            rows.append(dict(id='locks', value=round(k), usual=usual / n, looks=round(n), z=(k - usual) / math.sqrt(usual + 1), enough=1 + (n >= 40)))
        k, n, e = blind_totals(ms)
        if e >= 1:
            rows.append(dict(id='blind', value=k / e, usual=1.0, looks=round(n), z=(k - e) / math.sqrt(e + 1), enough=1 + (e >= 6)))
        v = max(height_totals(ms), key=lambda v: same_height(v)[0] / (len(v) + 4))
        if len(v) >= 8:
            k = same_height(v)[0]
            rows.append(dict(id='height', value=k / len(v), usual=0.25, looks=len(v), z=(k - 0.25 * len(v)) / math.sqrt(0.17 * len(v) + 1), enough=1 + (len(v) >= 30)))
        x = flown_totals(ms)
        if x[3] >= 5:
            rows.append(dict(id='ahead', value=max(x[4:8]) / x[3], usual=0.11, looks=round(x[3]), z=(max(x[4:8]) - 0.11 * x[3]) / math.sqrt(0.1 * x[3] + 1), enough=1 + (x[3] >= 40)))
        x, v = first_totals(ms), sorted(t for m in ms for t in m.get('reacts') or ())
        if len(v) >= 8:
            rows.append(dict(id='first', value=v[len(v) // 2] / 1000, usual=0.6, looks=len(v), z=(x[2] - x[3]) / math.sqrt(x[3] + 1), enough=1 + (len(v) >= 30)))
        x = silent_totals(ms)
        if x[1] + x[4]:
            rows.append(dict(id='silent', value=(x[0] + x[3]) / (x[1] + x[4]), usual=0.002, looks=round(x[1] + x[4]), z=x[0] * 10 + x[2] / (x[4] + 50), enough=2))
        for r in rows:
            rank.setdefault(r['id'], []).append(r['z'])
        if rows:
            out[key] = rows
    for v in rank.values():
        v.sort()
    for rows in out.values():
        for r in rows:
            v, z = rank[r['id']], r.pop('z')
            r['others'] = len(v) - 1
            r['above'] = round(100 * bisect.bisect_left(v, z) / (len(v) - 1)) if len(v) > 20 else None
    return out


# Maps where everybody's aim is near hidden enemies more often than elsewhere, because of the way the map is built: the enemies come from one side, or are in the
# same place again and again. Logarithms for each of near_sets, from other people's recordings in 29 demos. For folders with few demos of such a map. They were twice
# as high as long as demos from before the maps were updated counted (triggers.fits).
MAPS = dict(akclassics=(0.64, 0.61, 0.63), **{'4charon': (0.43, 0.43, 0.41)})


def near_usual(mus, group, i, own):
    """What is usual on this map for near_sets(own)[i], 0 when nobody knows."""
    here = (mus or {}).get(group) or ()
    return max(here[2 * i + own] if len(here) > 2 * i + own else 0, 0 if own else MAPS.get(str(group[0]).lower(), (0, 0, 0))[i])


def map_chase(matches):
    """How much more than usual the aim goes along with hidden enemies on a map: everybody there except the one player who is highest, as in map_near(). For
    walls that a map file shows and the game did not have, too few shots may tell (triggers.fits)."""
    at, out = {}, {}
    for key, ms in matches.items():
        for m in ms:
            if m.get('chase'):
                a, b = chase_totals([dict(chase=m['chase'])])
                x = at.setdefault(m['group'], {}).setdefault(key, [0.0, 0.0])
                x[0], x[1] = x[0] + a, x[1] + b
    for g, people in at.items():
        rest = sorted(people.values(), key=chase_z)[:-1]
        a, b = sum(x[0] for x in rest), sum(x[1] for x in rest)
        if len(rest) >= 4 and b >= CHASE_SURE:
            out[g] = max(0.0, a / (b + CHASE_SURE))
    return out


def map_blind(matches):
    """How much more often than by chance people on a map shoot where a hidden enemy is: everybody there except the one who is highest."""
    at, out = {}, {}
    for key, ms in matches.items():
        for m in ms:
            if m.get('blind'):
                x = at.setdefault(m['group'], {}).setdefault(key, [0.0, 0.0])
                x[0], x[1] = x[0] + m['blind'][0], x[1] + m['blind'][2]
    for g, people in at.items():
        rest = sorted(people.values(), key=lambda x: (x[0] - x[1]) / math.sqrt(x[1] + 1))[:-1]
        k, e = sum(x[0] for x in rest), sum(x[1] for x in rest)
        if len(rest) >= 4 and e >= 10:
            out[g] = (max(1.0, (k + 10) / (e + 10)),)
    return out


def map_first(matches):
    """How much more often than usual people on a map and in a mode hit somebody they have just seen: everybody there except the one who is highest."""
    at, out = {}, {}
    for key, ms in matches.items():
        for m in ms:
            if m.get('first'):
                x = at.setdefault(m['group'], {}).setdefault(key, [0.0] * 4)
                for j in range(4):
                    x[j] += m['first'][j]
    for g, people in at.items():
        here = []
        for i in (0, 2):
            rest = sorted(people.values(), key=lambda x: (x[i] - x[i + 1]) / math.sqrt(x[i + 1] + 1))[:-1]
            k, e = sum(x[i] for x in rest), sum(x[i + 1] for x in rest)
            here.append(max(1.0, (k + 8) / (e + 8)) if len(rest) >= 4 else 1.0)
        out[g] = tuple(here)
    return out


def map_near(matches):
    """What by_map() says for aim near hidden enemies: added up over everybody there except the one player who is highest, so that nobody sets their own standard.
    With little to go by it stays close to what is usual elsewhere."""
    at, sets, out = {}, [s for own in (0, 1) for s in [near_sets(own)]], {}
    for key, ms in matches.items():
        for m in ms:
            v = m.get('near')
            if v:
                x = at.setdefault(m['group'], {}).setdefault(key, [0.0] * 12)
                for own in (0, 1):
                    for i, (j, *_) in enumerate(sets[own]):
                        if len(v[own]) > j + 1:
                            x[4 * i + 2 * own] += v[own][j]
                            x[4 * i + 2 * own + 1] += v[own][j + 1]
    for g, people in at.items():
        row = []
        for i in range(3):
            for own in (0, 1):
                usual = sets[own][i][1]
                x = [(v[4 * i + 2 * own], v[4 * i + 2 * own + 1]) for v in people.values() if v[4 * i + 2 * own] + v[4 * i + 2 * own + 1] > 0]
                if len(x) < 5:
                    row.append(0)
                    continue
                x.sort(key=lambda p: near_z(*p, usual))
                a, b = sum(p[0] for p in x[:-1]), sum(p[1] for p in x[:-1])
                w = 0.25 / (0.25 + usual[2] * (1 / (a + 1) + 1 / (b + 1)))
                row.append(usual[0] + w * (math.log((a + 1) / (b + 1)) - usual[0]))
        if sum(1 for ms in matches.values() for m in ms if m['group'] == g and m.get('near')) >= 20:
            out[g] = tuple(row)
    return out


def by_map(matches):
    """Usual values per map and mode for the two looks at aim, where there are enough matches to know."""
    mus = {}
    for what, _, _, value in ALL_LOOKS[:2]:                    # a map where something is easy clears players; it never blames one
        at = {}
        for ms in matches.values():
            for m in ms:
                v = value([m]) if m.get(what) else None
                if v and any(v):
                    at.setdefault(m['group'], []).append(v)
        mid = lambda v: sorted(v)[len(v) // 2]
        mus[what] = {g: tuple(mid(y) if len(y) >= 20 else 0 for y in ([x[i] for x in v if len(x) > i and (what == 'stick' or x[i])] for i in range(max(map(len, v))))) for g, v in at.items() if len(v) >= 20}
    here, ways = map_near(matches), map_chase(matches)
    fill = lambda v, n: (*v[:n], *[0] * (n - len(v)))
    mus.update(near=here, both={g: fill(here.get(g, ()), 6) + (ways.get(g, 0),) for g in {*here, *ways}}, aims={g: fill(v, 2) + (0,) * 6 for g, v in mus['stick'].items()}, steady={}, silent={}, quick={}, chase={g: (v,) for g, v in ways.items()}, even={}, letgo={}, locks={}, zaps={}, blind=map_blind(matches), flown={}, height={}, first=map_first(matches))
    return mus


def places(matches, pool, mus):
    """Everybody in order, the most unusual first: {player key: (place, chance)}. No limit is used, so somebody is always first, and that alone means
    nothing. It is for choosing whom to watch: on 449 people in demos nobody tuned on, somebody with a wallhack for a tenth of one match came among the
    first 20 in 64 of 100 cases, with a slow aim pull in 77, where the limits find 26 and 24."""
    chance = {}
    for key, ms in matches.items():
        p = [w['p'] for w in [look(ms, mus[what]) for what, look in LONG.items() if any(m.get(what) for m in ms)] + [whole(ms, pool)] if w]
        if p:
            chance[key] = min(p)
    return {k: (i + 1, chance[k]) for i, k in enumerate(sorted(chance, key=lambda k: (chance[k], hashlib.sha256(k.encode()).digest())))}      # between equals nothing about who they are decides


def review(results, got=None, mus=None):
    """{player key: dict(spikes, matches)} for every player in the saved results. got: what gather() said about them. mus: what by_map() did."""
    matches, pool = got or gather(results)
    _kept.clear()
    _kept['on'] = True
    try:
        return _review(matches, pool, mus)
    finally:
        _kept.clear()


class Found(dict):
    """What review() found. crowded: {demo: how many people stood out in it at once}. That points to the match and not to them, so they are left out, but it has to be said."""

    def __init__(self, found, crowded):
        super().__init__(found)
        self.crowded = crowded


def _review(matches, pool, mus):
    conc = within(matches)
    limit, whole_limit, look_limit = limits(len({k.split('@')[0] for k in matches}))
    found = {key: [dict(x, p=x['p'] * TRIES) for x in spikes(ms, pool, conc, limit / TRIES)] for key, ms in matches.items() if len(ms) >= 3}
    mus = mus or by_map(matches)
    for key, ms in matches.items():
        if len(ms) >= 3:
            found[key] = look_spikes(ms, mus, limit, found[key])
            _kept.clear()
            _kept['on'] = True
    crowd = {}
    for s in found.values():
        for x in s:
            crowd[x['demo']] = crowd.get(x['demo'], 0) + 1
    alls = {key: whole(ms, pool) for key, ms in matches.items()}
    alls = {key: with_looks(w, [(f, careful(LONG[what](matches[key], mus[what]), matches[key], what, mus[what])) for what, f, _, _ in LOOKS if what in LONG and any(m.get(what) for m in matches[key])], whole_limit, look_limit) for key, w in alls.items()}
    alls = {key: w for key, w in alls.items() if w}
    solo = {}
    for key in alls:
        if len(matches[key]) == 1:
            solo[matches[key][0]['demo']] = solo.get(matches[key][0]['demo'], 0) + 1
    out = {}
    for key, ms in matches.items():
        s = [x for x in found.get(key, []) if crowd[x['demo']] < CROWD]     # several players at once points to the match (map, rules, lag), not to them
        w = alls.get(key)
        if w and len(ms) == 1 and solo[ms[0]['demo']] >= CROWD:
            w = None
        if s or w:
            out[key] = dict(spikes=s, matches=len(ms), whole=w)
    return Found(out, crowded={d: n for x in (crowd, solo) for d, n in x.items() if n >= CROWD})


def of(looks, key, demo):
    return looks.get(key) or looks.get('%s@%s' % (key, demo)) or {}


def pretty_whole(w, matches):
    a = [x.get('say') or '%s %d times in %d chances (%s is usual)' % (insight.WHAT[x['check']], x['k'], x['n'], insight.rate_text(x['usual'])[0].lower() + insight.rate_text(x['usual'])[1:]) for x in w['parts'][:3]]
    return 'Added up over %s, this player %s. That is %s the limit for being listed: a reason to watch, not a measure of how likely cheating is.' % (
        'this demo' if matches == 1 else 'all %d demos' % matches, a[0] if len(a) == 1 else ', '.join(a[:-1]) + ' and ' + a[-1], how_far(w['p']))


def how_far(p):
    """How far beyond the limit, in words. The number itself says nothing about how likely it is that somebody cheats, and it was never checked how often it happens by luck."""
    return 'just beyond' if p > 0.003 else 'clearly beyond' if p > 0.0001 else 'far beyond'


def pretty(sp, matches):
    a = sp['parts'][0]
    where = 'In this one match, out of %d' % matches if sp['span'] == 1 else 'Over the %d matches of this evening, out of %d' % (sp['span'], matches)
    if a.get('say'):
        return '%s, this player %s. That is %s the limit for being listed: a reason to watch, not a measure of how likely cheating is.' % (where, a['say'], how_far(sp['p']))
    return '%s, this player %s %d times in %d chances. %s would be usual for them. That is %s the limit for being listed: a reason to watch, not a measure of how likely cheating is.' % (
        where, insight.WHAT[a['check']], a['k'], a['n'], insight.rate_text(a['usual']),
        how_far(sp['p']))
