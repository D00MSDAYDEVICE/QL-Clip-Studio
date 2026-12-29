"""Best plays: the other thing a scan can look for. Multi-kills, rockets that hit somebody in mid-air, fast flick rails, very long rails, rails at the little of
an enemy that was in sight, one-sided lightning gun fights, rounds won by the last one of a team, strong lightning gun runs and gauntlet kills, for everybody in the demo who can be seen while doing it.

This has nothing to do with the cheat checks. Nothing here is ever used to judge a player, and these clips never appear in a
report. Each demo is read once; one small line per demo is written."""
import bisect
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time

import reader

VERSION = 8
STILL_GOOD = 7                  # lines of this version can still be shown until the demo is looked at again
STORE = 'studio_plays.jsonl'
RACE = 2
CHAIN_MS = 2500                 # kills this close together belong to one multi-kill
AIR_MS, AIR_UP = 400, 40.0      # an enemy counts as in the air after this long without touching the ground, and this high above where they left it
FLICK_DEG, FLICK_MS = 60.0, 300
LONG = 1600.0                   # units, about 50 meters in the game
BEAM_MS, BEAM_SHARE, BEAM_LOOKS = 1500, 0.55, 30       # at least 0.75 seconds of firing
PIXEL = 0.25                    # a pixel rail: at most this share of the enemy's outline was not behind a wall
DUEL_MS, DUEL_LOOKS = 4000, 20  # a lightning gun fight: both fire theirs at each other in the last seconds before the kill, for half a second or more
DUEL_FACES = 15.0               # degrees: whose crosshair is further away most of the time is fighting somebody else
DUEL_SHARE, DUEL_MORE = 0.4, 0.25                      # the winner is on target so often, and by so much more often than the other
SEEN = 0.8                      # the player has to be visible for this share of the clip, or the camera cannot follow them
GOOD = 2.0                      # plays from this score on are put forward: a double kill, or something as good
STREAK, STREAK_GAP, STREAK_MOST = 5, 6000, 40000       # rail hits in a row without a miss, ms between two of them, and for all of them
RAIL = 80                       # damage of one rail hit
NAMES = {2: 'Double kill', 3: 'Triple kill', 4: 'Quad kill'}
WEAPON = dict(railgun='rail', lightning='lightning gun', lightning_discharge='lightning gun', rocket='rocket', rocket_splash='rocket', shotgun='shotgun', grenade='grenade', grenade_splash='grenade',
              railgun_headshot='rail', telefrag='telefrag', prox='proximity mine', bfg='BFG', bfg_splash='BFG',
              plasma='plasma gun', plasma_splash='plasma gun', machinegun='machine gun', heavy_machinegun='heavy machine gun', hmg='heavy machine gun', gauntlet='gauntlet', nail='nailgun', chaingun='chaingun')
MORE_MODS = {18: 'telefrag', 23: 'nail', 24: 'chaingun', 25: 'prox', 31: 'lightning_discharge', 32: 'hmg', 33: 'railgun_headshot'}      # numbers the reader has no name for. Every name only once: the later one takes the place of the first
CODE = {'rail': 'RG', 'lightning gun': 'LG', 'rocket': 'RL', 'shotgun': 'SG', 'grenade': 'GL', 'plasma gun': 'PG', 'machine gun': 'MG', 'heavy machine gun': 'HMG', 'gauntlet': 'GA', 'nailgun': 'NG',
        'chaingun': 'CG', 'proximity mine': 'PX', 'BFG': 'BFG', 'telefrag': 'TF'}
GUNS = [('RG', 'Railgun'), ('LG', 'Lightning gun'), ('RL', 'Rockets'), ('SG', 'Shotgun'), ('GL', 'Grenades'), ('PG', 'Plasma gun'), ('MG', 'Machine gun'), ('HMG', 'Heavy machine gun'), ('GA', 'Gauntlet'),
        ('NG', 'Nailgun'), ('CG', 'Chaingun'), ('PX', 'Proximity mines'), ('BFG', 'BFG'), ('TF', 'Telefrags'), ('OT', 'Anything else')]
SHOWN = 80                      # percent of the time around a kill in which the recording has to show the player
SPAN, SPAN_MOST = 2.5, 15.0     # seconds from the first to the last kill of a multi-kill search
KINDS = [('multi', 'Multi-kills'), ('air', 'Mid-air rockets'), ('flick', 'Flick rails'), ('long', 'Long rails'), ('pixel', 'Pixel rails'), ('beam', 'Lightning gun runs'), ('duel', 'One-sided LG fights'), ('pummel', 'Gauntlet kills'), ('two', 'Two with one shot'), ('streak', 'Rail streaks'), ('last', 'Last one standing')]
ALONE_MOST = 40000              # ms: how much of a round won by the last one of a team goes into a clip, counted from its end


class Player:
    """One player's place and aim at any time, exact or as others saw them."""
    def __init__(self, d, c, M):
        self.d, self.c = d, c
        self.pov, self.ent = M.PovView(d, c), M.EntView(d, c)

    def at(self, i):
        v = self.pov if 0 <= i < self.d.n and self.pov.ok(i) else self.ent
        return v if 0 <= i < self.d.n and v.ok(i) else None


def in_air(d, c, t):
    """(ms in the air, how far above the take-off point) for player c at time t."""
    up, last = [], None
    if d.mv is not None and c in d.mv:
        for x in d.mv[c]:
            if t - 2500 <= x[0] <= t:
                up.append((x[0], x[3] == 1023))
    for i in range(max(0, d.pov_index.get(t, 0) - 100), d.pov_index.get(t, 0) + 1):
        if d.move_fields and d.full_aim(i, c):
            up.append((int(d.pov['t'][i]), int(d.pov['groundEntPS'][i]) == 1023))
    up.sort()
    if not up or up[-1][0] < t - 150 or not up[-1][1]:
        return 0, 0.0
    for tt, air in reversed(up):
        if not air:
            break
        last = tt
    a, b = d.positions_at(last).get(c), d.positions_at(up[-1][0]).get(c)
    return up[-1][0] - last, float(b[2] - a[2]) if a is not None and b is not None else 0.0


def turned(p, i, ms, M):
    """The biggest change of view direction within ms before snapshot i."""
    v = p.at(i)
    if not v:
        return 0.0
    y, q = v.angles(i)
    best = 0.0
    for j in range(i - 1, i - ms // 25 - 1, -1):
        w = p.at(j)
        if not w:
            break
        a, b = w.angles(j)
        best = max(best, math.hypot(M.angdiff_(a, y) * math.cos(math.radians(q)), b - q))
    return best


def beam(d, p, victim, i, M, back=BEAM_MS, counts=False):
    """Share of the looks while really firing the lightning gun, in the last moments before the kill, with the crosshair on this enemy. counts: (looks on target, looks, looks at which it was at least within DUEL_FACES degrees) instead."""
    on = n = faces = 0
    up, lg, bit = M.CENTER_Z, d.consts.get('WP_LG', 6), 1 << d.consts.get('EF_FIRING', 8)
    for j in range(i, max(0, i - back // 25), -1):
        v = p.at(j)
        q = d.positions_at(int(d.pov['t'][j])).get(victim)
        if not v or q is None:
            continue
        gun, flags = d.ent_weap.get(int(d.pov['t'][j]), {}).get(p.c, (0, 0)) if v.coarse else (int(d.pov['weapon'][j]), bit if int(d.pov['wstate'][j]) == 3 else 0)
        if gun != lg or not flags & bit:
            continue
        eye = v.eye(j)
        w = [q[0] - eye[0], q[1] - eye[1], q[2] + up - eye[2]]
        h = math.hypot(w[0], w[1])
        far = max(1.0, math.hypot(h, w[2]))
        y, z = v.angles(j)
        slack = 0.7 if v.coarse else 0.0
        n += 1
        side, high = abs(M.angdiff_(math.degrees(math.atan2(w[1], w[0])), y)), abs(-math.degrees(math.atan2(w[2], h)) - z)
        faces += far < 800 and side <= DUEL_FACES and high <= DUEL_FACES
        on += far < 800 and side <= math.degrees(math.atan2(15.0, far)) + slack and high <= math.degrees(math.atan2(28.0, far)) + slack
    return (on, n, faces) if counts else on / n if n >= BEAM_LOOKS else 0.0


def firing(d, c, a, b):
    """What player c fires from a to b, for videos in time with music: (beams of the lightning gun [[from, to]], times of single shots)."""
    lg, bit, single = d.consts.get('WP_LG', 6), 1 << d.consts.get('EF_FIRING', 8), [d.consts.get(k, n) for k, n in (('WP_RG', 7), ('WP_RL', 5), ('WP_GL', 4), ('WP_SG', 3))]
    beams, shots, was = [], [], None
    ts = d.pov_times = getattr(d, 'pov_times', None) or sorted(d.pov_index)
    for t in ts[bisect.bisect_left(ts, a):bisect.bisect_right(ts, b)]:
        i = d.pov_index[t]
        if int(d.pov['client'][i]) == c:
            gun, on = int(d.pov['weapon'][i]), int(d.pov['wstate'][i]) == 3
            if on and gun in single and was == (gun, False):
                shots.append(t)
        else:
            gun, flags = d.ent_weap.get(t, {}).get(c, (0, 0))
            on = bool(flags & bit)
        was = gun, on
        if on and gun == lg:
            if beams and t - beams[-1][1] <= 150:
                beams[-1][1] = t
            else:
                beams.append([t, t])
    shots += [t for t, k, w in d.ent_fires if k == c and a <= t <= b and w in single]
    return [x for x in beams if x[1] - x[0] >= 300], sorted(set(shots))


def outline(eye, at, top, bsp):
    """The share of somebody's outline, as seen from this eye, that no wall of the map covers. Doors, lifts and other players are not looked at."""
    x, y = at[0] - eye[0], at[1] - eye[1]
    flat = math.hypot(x, y)
    if flat < 1:
        return 1.0
    side, free, n = (-y / flat, x / flat), 0, 0
    for a in range(-13, 14, 4):
        for k in range(9):
            z = -22.0 + k * (top + 20.0) / 8
            n += 1
            free += not bsp.blocked(eye, (float(at[0] + a * side[0]), float(at[1] + a * side[1]), float(at[2] + z)))
    return free / n


def sliver(s, p, c, v, i, bsp):
    """How much of the enemy was in sight when this rail killed them, or None when that is not known. Where they were on the shooter's screen comes from the line of the shot (triggers.struck)."""
    import triggers
    r = triggers.proof(s).line(int(s.t[i]), c)
    eye = p.at(i)
    if not r or eye is None:
        return None
    at_eye = [float(q) for q in eye.eye(i)]
    x = triggers.struck(s, i, c, at_eye, r['end'])
    if x.by != 'killed' or x.enemy is None or x.enemy % 64 != v % 64:
        return None
    ms = min(triggers.LAG_CAP, triggers.proof(s).lag(c, i))
    at = triggers.then(s, x.enemy, i, ms)
    if at is None:
        return None
    top = triggers.proof(s).top(x.enemy, max(0, int(s.t[:i + 1].searchsorted(int(s.t[i]) - ms, 'right')) - 1))
    return outline(at_eye, [float(q) for q in at], 32.0 if top is None else float(top), bsp)


def duel(d, mine, theirs, i, M):
    """(how often the winner was on target, how often the loser was) while both fired the lightning gun at each other before the kill, or None when it was no such fight."""
    got = [beam(d, x, y.c, i, M, DUEL_MS, True) for x, y in ((mine, theirs), (theirs, mine))]
    return tuple(float(on / n) for on, n, _ in got) if all(n >= DUEL_LOOKS and faces >= n / 2 for _, n, faces in got) else None


def find(d, M, bsp=None):
    """bsp: the map, or None when it is not here or another version of it was played. Then there are no pixel rails.
    The plays of one demo: [dict(client, t0, t1, t, kinds, title, say, score, victims)]."""
    by, players, out, scene = {}, {}, [], None
    if bsp is not None and any(o['mod'] == 'railgun' for o in d.obits):
        import triggers
        scene = triggers.Scene(d)
    for o in sorted(d.obits, key=lambda o: o['t']):
        a, v = o['attacker'], o['target']
        if a != v and 0 <= a < 64 and 0 <= v < 64 and o['mod'] in WEAPON and d.enemies(a, v, o['t']):
            by.setdefault(a, []).append(o)
    for a, kills in by.items():
        p = players[a] = Player(d, a, M)
        groups = []
        for o in kills:
            if groups and o['t'] - groups[-1][-1]['t'] <= CHAIN_MS:
                groups[-1].append(o)
            else:
                groups.append([o])
        for g in groups:
            t0, t1 = g[0]['t'], g[-1]['t']
            i0, i1 = d.pov_index.get(t0), d.pov_index.get(t1)
            if i0 is None or i1 is None:
                continue
            span = range(max(0, i0 - 60), min(d.n, i1 + 20))
            if sum(1 for j in span if p.at(j)) < SEEN * len(span):
                continue
            n, score, kinds, extra = len(g), 0.0, [], []
            if n >= 2:
                kinds.append('multi')
                score += {2: 2.0, 3: 5.0, 4: 8.0}.get(n, 8.0 + 2 * (n - 4))
            if any(x['t'] == y['t'] and x['mod'] == y['mod'] == 'railgun' for x, y in zip(g, g[1:])):
                kinds.append('two')
                extra.append('two with one rail')
                score += 2.5
            best = {}
            for o in g:
                i, v = d.pov_index.get(o['t']), o['target']
                eye = p.at(i)
                q = next((x for x in (d.positions_at(o['t'] - k).get(v) for k in (0, 25, 50, 75, 100)) if x is not None), None)
                far = float(sum((q[k] - eye.eye(i)[k]) ** 2 for k in range(3)) ** .5) if q is not None and eye else 0.0
                if o['mod'] == 'rocket':
                    ms, up = in_air(d, v, o['t'])
                    if ms >= AIR_MS and up >= AIR_UP and far >= 250:
                        best['air'] = max(best.get('air', (0,)), (2.5 + min(2.0, far / 600) + min(1.0, up / 200), 'a mid-air rocket'))
                if o['mod'] == 'railgun':
                    w = turned(p, i, FLICK_MS, M)
                    if w >= FLICK_DEG:
                        best['flick'] = max(best.get('flick', (0,)), (1.5 + min(3.0, (w - FLICK_DEG) / 30), 'a %d degree flick rail' % (round(w / 5) * 5)))
                    if far >= LONG:
                        best['long'] = max(best.get('long', (0,)), (1.5 + min(2.0, (far - LONG) / 600), 'a very long rail'))
                    part = sliver(scene, p, a, v, i, bsp) if scene is not None else None
                    if part and part <= PIXEL:
                        best['pixel'] = max(best.get('pixel', (0,)), (2.5 + 10 * (PIXEL - part) + min(1.0, far / 1500), 'a pixel rail with %d%% of the enemy in sight' % max(1, round(100 * part))))
                if o['mod'] == 'lightning':
                    s = beam(d, p, v, i, M)
                    if s >= BEAM_SHARE:
                        best['beam'] = max(best.get('beam', (0,)), (1.5 + 6 * (s - BEAM_SHARE), '%d%% of the time' % round(100 * s)))
                    x = duel(d, p, players.setdefault(v, Player(d, v, M)), i, M)
                    if x and x[0] >= DUEL_SHARE and x[0] - x[1] >= DUEL_MORE:
                        best['duel'] = max(best.get('duel', (0,)), (2.5 + 6 * (x[0] - x[1] - DUEL_MORE), 'an LG fight won with %d%% on target against %d%%' % (round(100 * x[0]), round(100 * x[1]))))
                if o['mod'] == 'gauntlet':
                    best['pummel'] = (3.0, 'a gauntlet kill')
            for k, (s, text) in best.items():
                kinds.append(k)
                extra += [text] if k != 'beam' and not (k == 'pummel' and n >= 2) else []
                score += s
            if not kinds:
                continue
            guns = list(dict.fromkeys(WEAPON[o['mod']] for o in g))
            first = {'air': 'Mid-air rocket', 'flick': 'Flick rail', 'long': 'Long rail', 'pixel': 'Pixel rail', 'duel': 'One-sided LG fight', 'beam': 'Lightning gun run', 'pummel': 'Gauntlet kill', 'two': 'Two with one rail'}
            title = NAMES.get(n, '%d kills in a row' % n) if n >= 2 else first[max(best, key=lambda k: best[k][0])]
            secs = (t1 - t0) / 1000.0
            join = lambda a: a[0] if len(a) == 1 else ', '.join(a[:-1]) + ' and ' + a[-1]
            say = '%d kills in %.1f seconds with the %s%s.' % (n, max(0.1, secs), join(guns), ', including ' + join(extra) if extra else '') if n >= 2 else (extra[0][0].upper() + join(extra)[1:] + '.' if extra else '')
            if 'beam' in best:
                say = (say + ' While firing, the crosshair was on target %s.' % best['beam'][1]).strip()
            beams, shots = firing(d, a, t0 - 3000, t1 + 200)
            out.append(dict(client=a, t=t1, t0=t0, t1=t1, zaps=beams, shots=shots, kinds=kinds, title=title, say=say, score=round(score, 2), victims=[o['target'] for o in g], guns=[CODE.get(w, 'OT') for w in guns],
                            exact=bool(p.at(i1) is p.pov)))
    return sorted(out, key=lambda x: -x['score'])


def streaks(d, M):
    """Rail hits in a row without a miss, whether anybody died or not: plays in the shape of find(). A shot the demo does not show well ends the row."""
    import triggers
    by, out = {}, []
    for r in triggers.integrity.rails_of(d):
        by.setdefault(int(r['shooter']), []).append(r)
    if not any(len(x) >= STREAK for x in by.values()):
        return []
    scene = triggers.Scene(d)
    ends = sorted(getattr(d, 'round_ends', None) or [])
    died = {}
    for o in d.obits:
        died.setdefault(o['target'], []).append(o['t'])
    for c, shots in by.items():
        if len(shots) < STREAK or c not in scene.pos:
            continue
        p, row = Player(d, c, M), []

        def done():
            if len(row) >= STREAK:
                t0, t1 = row[0][0], row[-1][0]
                span = range(max(0, d.pov_index[t0] - 60), min(d.n, d.pov_index[t1] + 20))
                if sum(1 for j in span if p.at(j)) >= SEEN * len(span):
                    n, them = len(row), list(dict.fromkeys(e for _, e in row if e is not None))
                    dead = sum(1 for o in d.obits if o['attacker'] == c and o['mod'] == 'railgun' and t0 <= o['t'] <= t1)
                    beams, single = firing(d, c, t0 - 3000, t1 + 200)
                    out.append(dict(client=c, t=t1, t0=t0, t1=t1, zaps=beams, shots=single, kinds=['streak'], guns=['RG'], title='%d rail hits in a row' % n, score=round(2.0 + 0.8 * (n - STREAK) + 0.5 * dead, 2), victims=them, exact=bool(p.at(d.pov_index[t1]) is p.pov),
                                    say='%d rail hits in %.0f seconds without a miss, about %d damage%s.' % (n, max(1, (t1 - t0) / 1000), n * RAIL, ', %d kill%s' % (dead, '' if dead == 1 else 's') if dead else '')))
            row.clear()
        for r in shots:
            t, i = int(r['t']), d.pov_index.get(int(r['t']))
            v = p.at(i) if i is not None else None
            x = triggers.struck(scene, i, c, v.eye(i), r['end']) if v is not None and i >= 8 else triggers.Hit()
            if row and (t - row[-1][0] > STREAK_GAP or t - row[0][0] > STREAK_MOST or bisect.bisect_left(ends, t) != bisect.bisect_left(ends, row[-1][0]) or any(row[-1][0] < x <= t for x in died.get(c, ()))):
                done()
            if not x.hit:                                         # or nobody knows
                done()
            else:
                row.append((t, x.enemy))
        done()
    return out


def rounds(folder):
    """What the server says about rounds: {2 and 3 for red and blue: [(time, how many are alive)]}, [(time, who won)] and when each round begins."""
    left, won, begin = {1: [], 2: []}, [], []
    try:
        with open(os.path.join(folder, 'cmds.txt'), encoding='utf-8', errors='replace') as f:
            for line in f:
                p = line.rstrip('\n').split('\t', 2)
                if len(p) < 3 or not p[1].lstrip('-').isdigit():
                    continue
                t, s = int(p[1]), p[2]
                m = re.match(r'cs 66([34]) "?(\d+)"?$', s)
                if m:
                    left[int(m[1]) - 2].append((t, int(m[2])))
                elif re.match(r'cs 661 "?\\round\\', s):
                    begin.append(t)
                elif s.startswith('print ') and 'WINS the round' in s:
                    m = re.search(r'\b(RED|BLUE) TEAM', re.sub(r'\^\d', '', s))
                    if m:
                        won.append((t, 1 if m[1] == 'RED' else 2))
    except OSError:
        pass
    return left, won, begin


def alone(d, M, folder, got):
    """Rounds won by the last one of a team who was still alive, with at least one kill in that time. As plays in the shape of find(), or, when all those
    kills are one play in got already, that one says so too. How many are alive is what the server counts, up to a quarter of a second late."""
    left, won, begin = rounds(folder)
    obits, out = sorted(d.obits, key=lambda o: o['t']), []
    for end, team in won:
        begun = max([t for t in begin if t < end] + [t for t, _ in won if t < end], default=None)
        mine = [x for x in left[team] if begun is not None and begun <= x[0] <= end]
        if not mine or mine[-1][1] != 1:
            continue
        at = next(t for j, (t, n) in enumerate(mine) if n == 1 and all(k == 1 for _, k in mine[j:]))
        at = max((o['t'] for o in obits if at - 400 <= o['t'] <= at and d.team_at(o['target'], o['t']) == team), default=at)
        there = [n for t, n in left[3 - team] if t <= at]
        kills = [o for o in obits if at < o['t'] <= end + 50 and d.enemies(o['attacker'], o['target'], o['t']) and d.team_at(o['attacker'], o['t']) == team and o['mod'] in WEAPON]
        if not there or not kills:
            continue
        a = kills[-1]['attacker']                                    # a rocket of somebody who has just died can still kill
        kills = [o for o in kills if o['attacker'] == a]
        if any(o['target'] == a and at < o['t'] < end for o in obits):
            continue
        # the count is late: who fell in the moment before is still in it
        n = max(len(kills), there[-1] - sum(1 for o in obits if d.team_at(o['target'], o['t']) == 3 - team and max(t for t, _ in left[3 - team] if t <= at) < o['t'] <= at))
        kills = [o for o in kills if o['t'] >= end - ALONE_MOST]
        i0, i1 = (d.pov_index.get(kills[j]['t']) for j in (0, -1)) if kills else (None, None)
        if i0 is None or i1 is None:
            continue
        p = Player(d, a, M)
        span = range(max(0, i0 - 60), min(d.n, i1 + 20))
        if sum(1 for j in span if p.at(j)) < SEEN * len(span):
            continue
        t0, t1, k = kills[0]['t'], kills[-1]['t'], len(kills)
        say = 'The last one alive on the team, against %d, and won the round.' % n
        more = 1.0 + 1.5 * n if n > 1 else 0.5                       # one against one is how most rounds end
        x = next((x for x in got if x['client'] == a and x['t0'] <= t0 and x['t1'] >= t1 and 'streak' not in x['kinds']), None)
        if x:
            x.update(kinds=x['kinds'] + ['last'], say=(x['say'] + ' ' + say).strip(), score=round(x['score'] + more, 2))
            x['title'] = x['title'] if n < 2 or len(x['victims']) > n else 'Last one standing, 1 against %d' % n
            continue
        beams, shots = firing(d, a, t0 - 3000, t1 + 200)
        out.append(dict(client=a, t=t1, t0=t0, t1=t1, zaps=beams, shots=shots, kinds=['last'], guns=list(dict.fromkeys(CODE.get(WEAPON[o['mod']], 'OT') for o in kills)), title='Last one standing, 1 against %d' % n,
                        say=say + (' %d kills in %.0f seconds.' % (k, (t1 - t0) / 1000) if k > 1 else ''), score=round(more + 0.5 * k, 2), victims=[o['target'] for o in kills], exact=bool(p.at(i1) is p.pov)))
    return out


def index(d, M):
    """Every kill in the demo, not only the standout ones: (people, [[time, killer, victim, weapon, how much of it can be filmed in percent,
    exact view, which life of the killer, same team, for how many ms the beam was on before]]). killer and victim are places in people."""
    who, people, players, deaths, out = {}, [], {}, {}, []
    ends = sorted(getattr(d, 'round_ends', None) or [])              # in Clan Arena every round is a new life, also for those who survived

    def person(c, t):
        k = d.owner(c, t) or 'name:' + d.name_at(c, t)
        if k not in who:
            who[k] = len(people)
            people.append((c, t))
        return who[k]
    for o in sorted(d.obits, key=lambda o: o['t']):
        a, v, t = o['attacker'], o['target'], o['t']
        i = d.pov_index.get(t)
        if i is not None and a != v and 0 <= a < 64 and 0 <= v < 64:
            if a not in players:
                players[a] = Player(d, a, M)
            p = players[a]
            span = range(max(0, i - 60), min(d.n, i + 20))
            seen = sum(p.at(j) is not None for j in span)
            out.append([t, person(a, t), person(v, t), CODE.get(WEAPON.get(o['mod']), 'OT'), round(100 * seen / max(1, len(span))), int(p.at(i) is p.pov), deaths.get(a, 0) * 1000 + bisect.bisect_left(ends, t), int(not d.enemies(a, v, t)), next((t - x for x, y in firing(d, a, t - 4000, t + 100)[0] if x < t <= y + 150), 0) if o['mod'] == 'lightning' else 0])
        if 0 <= v < 64:
            deaths[v] = deaths.get(v, 0) + 1
    return people, out


def groups(kills, least=1, most=0, span=SPAN, guns=(), every=True, victim=None, life=True):
    """One player's kills of one match as clips: [[kill, ...]]. least and most: how many kills (most 0 = no limit). span: seconds from the
    first to the last of them, never more. guns: weapons that count; every: all kills of a clip with those, else at least one. victim: a
    place in people who has to be among the killed. A kill is in one clip only, and the biggest clips are made first."""
    ks = sorted((k for k in kills if not guns or not every or k[3] in guns), key=lambda k: k[0])
    out, left = [], list(ks)
    if least <= 1:                                          # single kills: neighbors share a clip, so that nothing is shown twice
        fit = [k for k in left if (not guns or k[3] in guns) and (victim is None or k[2] == victim)]
        for k in fit:
            if out and k[0] - out[-1][-1][0] <= CHAIN_MS and k[6] == out[-1][-1][6]:
                out[-1].append(k)
            else:
                out.append([k])
        return out
    while True:
        best, i = [], 0
        for j in range(len(left)):
            while left[j][0] - left[i][0] > span * 1000 or life and left[i][6] != left[j][6]:
                i += 1
            if j + 1 - i > len(best):
                best = left[i:j + 1]
        if len(best) < least:
            break
        left = [k for k in left if k not in best]
        if (not most or len(best) <= most) and (not guns or any(k[3] in guns for k in best)) and (victim is None or any(k[2] == victim for k in best)):
            out.append(best)
    return sorted(out, key=lambda g: g[0][0])


def playing(folder, first):
    """live(t): is the match on at that time? The server says so itself: PRE_GAME is the warm-up, COUNT_DOWN the last seconds before the
    start. Kills from then do not count. A demo that does not say it counts from beginning to end."""
    at = []
    for name, cut in (('meta.txt', None), ('cmds.txt', 'cs 0 ')):
        try:
            with open(os.path.join(folder, name), encoding='utf-8', errors='replace') as f:
                for line in f:
                    m = re.search(r'\\g_gameState\\([A-Z_]+)', line)
                    if not m:
                        continue
                    if cut is None:
                        at.append((-1, m[1]))
                        continue
                    p = line.split('\t', 2)
                    if len(p) == 3 and p[2].startswith(cut) and p[1].lstrip('-').isdigit():
                        at.append((int(p[1]), m[1]))
        except OSError:
            pass
    return lambda t: next((s for a, s in reversed(at) if a <= t), '') not in ('PRE_GAME', 'COUNT_DOWN')


def find_kills(demos, who='', victim='', guns=(), every=True, least=3, exact=False, span=SPAN, life=True):
    """Clips by what the person asked for, from every demo in demos ([(saved line, where a single demo is)]). Returns (clips, how many
    more cannot be filmed because no recording shows that player then). The same clip from several recordings of one match comes once,
    from the recording that shows it best."""
    guns, best, unseen = tuple(g for g in guns if g in dict(GUNS)), {}, set()
    for x, single in demos:
        keys = {k[0]: i for i, k in enumerate(x['people'])}
        if who and who not in keys or victim and victim not in keys:
            continue
        per = {}
        for k in x['kills']:
            if not k[7]:                                    # team mates do not count
                per.setdefault(k[1], []).append(k)
        for a, ks in per.items():
            if who and a != keys[who]:
                continue
            for g in groups(ks, least, least if exact else 0, min(max(0.0, span), SPAN_MOST), guns, every, keys[victim] if victim else None, life):
                key, seen = (x['people'][a][0], x['map'], tuple((k[0], k[3]) for k in g)), min(k[4] for k in g)
                if seen < SHOWN:
                    unseen.add(key)
                    continue
                rank = (all(k[5] for k in g), seen)
                if key not in best or rank > best[key][0]:
                    best[key] = (rank, x, single, a, g)
    return [b[1:] for b in best.values()], len(unseen - set(best))


def one(path, rel, extractor, analyzer, reports='', sources=()):
    """Everything the app needs to show one demo's plays, without the analyzer's own results. reports: where the analyzer keeps its copies of maps. sources: where else maps can be."""
    import hashlib
    sys.path[:0] = [] if analyzer in sys.path else [analyzer]
    import qla_aim as M
    import qla_analyze as A
    import run_analyzer as RA
    tmp = tempfile.mkdtemp(prefix='qlcs_p_')
    try:
        local, info = reader.read(path, extractor, tmp)
        digest = hashlib.sha1()
        with open(local, 'rb') as f:
            for b in iter(lambda: f.read(1 << 20), b''):
                digest.update(b)
        with open(os.path.join(tmp, 'meta.txt'), 'a', encoding='utf-8') as f:
            f.writelines('MOD_%s=%d\n' % (name, n) for n, name in MORE_MODS.items())
        d = A.Demo(tmp, local)
        for o in d.obits:
            o['mod'] = dict(railgun_headshot='railgun', lightning_discharge='lightning').get(o['mod'], o['mod'])
        live = playing(tmp, d.t0)
        d.obits = [o for o in d.obits if live(o['t'])]
        race = d.gametype_id == RACE or not d.n
        bsp = RA.get_map(d.map, sources, reports) if reports and not race else None
        if bsp is not None:
            import triggers
            bsp = bsp if triggers.fits(d, bsp, triggers.Scene(d), tmp, M) == 'fits' else None      # another version of the map has its walls elsewhere
        got = [] if race else find(d, M, bsp) + streaks(d, M)
        got += [] if race else alone(d, M, tmp, got)
        people, kills = ([], []) if race else index(d, M)
        for x in got:
            c, t = x['client'], x['t']
            them = x.pop('victims')
            x.update(key=A.player_key(d.steam_at(c, t), d.name_at(c, t)), player=d.name_at(c, t), against=[d.name_at(v, t) for v in them], on=[A.player_key(d.steam_at(v, t), d.name_at(v, t)) for v in them], clock=d.demo_clock(t))
        own = {}
        for i in range(0, d.n, 20):
            if not int(d.pov['pm_flags'][i]) & 4096:
                c = int(d.pov['client'][i])
                own[c] = own.get(c, 0) + 1
        by = {}
        if own:
            c = max(own, key=own.get)
            t = d.t0 + 1000
            by = dict(key=A.player_key(d.steam_at(c, t), d.name_at(c, t)), name=d.name_at(c, t))
        return dict(file=rel, slug=re.sub(r'[^A-Za-z0-9._-]', '_', os.path.splitext(os.path.basename(rel))[0]), sha1=digest.hexdigest(), rate=info['rate'], size=os.path.getsize(path), map=d.map, gametype=d.mode, teams=reader.team_size(d),
                    first=d.t0, last=d.t1, by=by, plays=got, kills=kills, people=[[A.player_key(d.steam_at(c, t), d.name_at(c, t)), d.name_at(c, t), c % 64] for c, t in people])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_LOADED = {}


def load(reports):
    """{file: saved line} for the demos looked at so far. Read again only when the file changed; nobody may change what this returns."""
    path = os.path.join(reports, STORE)
    try:
        st = os.stat(path)
    except OSError:
        return {}
    if _LOADED.get(path, (0,))[0] != (st.st_mtime_ns, st.st_size):
        _LOADED[path] = ((st.st_mtime_ns, st.st_size), _load(reports))
        for p in list(_LOADED)[:-20]:
            del _LOADED[p]
    return dict(_LOADED[path][1])


def _load(reports):
    out = {}
    try:
        with open(os.path.join(reports, STORE), encoding='utf-8') as f:
            for line in f:
                try:
                    x = json.loads(line)
                    if x['v'] == VERSION or x['v'] == STILL_GOOD and x['file'] not in out:
                        out[x['file']] = x
                except (ValueError, KeyError, TypeError):
                    continue                              # a line that was cut off
    except OSError:
        pass
    return out


def _job(path, rel, extractor, analyzer, reports='', sources=()):
    st = os.stat(path)
    return dict(one(path, rel, extractor, analyzer, reports, sources), mtime=int(st.st_mtime))


def todo(folder, reports, files):
    """The demos not looked at yet, or changed since. files: {relative path: [size, time]}."""
    have = load(reports)
    return [r for r, s in sorted(files.items()) if r not in have or have[r]['v'] != VERSION or [have[r]['size'], have[r]['mtime']] != list(s)]


def main(analyzer, extractor, folder, reports, workers, listed):
    import helpers
    sources = []
    try:                                                      # the maps, for how much of an enemy was in sight. Without them everything else is found all the same
        sys.path[:0] = [] if analyzer in sys.path else [analyzer]
        import qla_bsp
        import run_analyzer as RA
        sources = RA.map_sources()
        os.makedirs(os.path.join(reports, 'maps'), exist_ok=True)
        qla_bsp.see_through_scripts(sources, os.path.join(reports, 'maps', '_materials.json'))      # once, before the helpers all want it
    except Exception as ex:
        print('Maps could not be read: %s' % reader.reason(ex), flush=True)
    with open(listed, encoding='utf-8') as f:
        jobs = [(r, (os.path.join(folder, r), r, extractor, analyzer, reports, sources)) for r in json.load(f)]
    os.makedirs(reports, exist_ok=True)
    t, n = time.time(), 0
    with open(os.path.join(reports, STORE), 'a', encoding='utf-8') as out:
        def got(rel, x):
            nonlocal n
            n += 1
            try:
                out.write(json.dumps(dict(x.result(), v=VERSION), separators=(',', ':')) + '\n')
                out.flush()
                print('[%d/%d] best plays %s' % (n, len(jobs), rel), flush=True)
            except Exception as ex:
                print('[%d/%d] FAILED %s: %s' % (n, len(jobs), rel, reader.reason(ex)), flush=True)
        helpers.run(_job, jobs, workers, got)
    print('Best plays done in %.0f s.' % (time.time() - t), flush=True)


if __name__ == '__main__':
    import scan_worker  # noqa: F401  (switches on Windows' efficiency mode when that is asked for)
    main(*sys.argv[1:5], int(sys.argv[5]), sys.argv[6])
