"""The studio's own checks, beside the released analyzer. Each demo is read once; one small line per demo is written.

1. Triggerbots, from the weapons that keep firing while the button is held (lightning gun, machine
guns). People go on firing for a moment when the enemy slips out of the crosshair, because nobody reacts at once. A program
that only fires while the crosshair is on an enemy lets go in the same instant. It needs the player's exact aim, so it works
for whoever recorded the demo and for players that person was watching.

2. Triggerbots used with the railgun. How many of all rail shots hit an enemy the crosshair had only just reached? People aim, then
fire, and miss half of them. Works for everybody, because the demo keeps the exact line of every rail shot.

3. Aim help, for everybody in the demo. How well the aim stays on a visible enemy who moves across the view, for that weapon and
distance, while firing and while not. Aim help that pulls the crosshair holds it there far more than the best players do.

4. Seeing through walls, for everybody in the demo. Is the aim closer to where hidden enemies really are than to where the same
enemies were 5 to 15 seconds earlier or later? Map knowledge, habit and favourite angles help equally with both, so they cancel
out, and every player is compared with themselves. Nobody has to be assumed clean. Sound, team chat and game sense still make
the real spot a little more likely: real players reach about 1.3 times. The limits are in detect.py."""
import bisect
import ctypes
import json
import math
import os
import shutil
import sys
import tempfile
import time

import detect
import integrity
import reader

VERSION = 7
RULE = 16                     # of corners() and closer(): a demo that was looked at under an older one gets only those parts again
ROCKETS = 16                 # the rule since which the counts of rockets are right: before, one rocket in the air counted thousands of times while a match was paused
CORNERS = 2                  # the rule since which corners() is right. What it says about a demo counts from there on
LATER = 200                  # so many of those demos with every portion of a big scan, so that new demos do not have to wait for all of them
LG_RANGE = 768 + 32             # the lightning gun reaches 768 units; a little is added for the size of the player
HOLD = ('WP_LG', 'WP_MG')
HMG = 14
FIRING = 3                      # weapon state while firing
MIN_LEAVES = 10                 # fewer than this says nothing about a match


def track(d, c, M):
    """One entry per server snapshot (25 ms): (time, weapon, crosshair on an enemy, firing), or None without exact aim."""
    p, w = d.pov, {d.consts.get(k, v) for k, v in zip(HOLD, (6, 2))} | {HMG}
    lg, out = d.consts.get('WP_LG', 6), []
    for i in range(d.n):
        g = int(p['weapon'][i])
        if g not in w or not d.full_aim(i, c):
            out.append(None)
            continue
        on = 0
        for e, a in M.enemy_angles(d, i, c).items():
            dy, dp = M.rel(d, i, a)
            if (g != lg or a[4] <= LG_RANGE) and M.inside(dy, dp, a[2], a[3]):
                on = e + 1
                break
        out.append((int(p['t'][i]), g, on, int(p['wstate'][i]) == FIRING))
    return out


def shifts(d, c, times):
    """Times at which somebody else takes over this slot, so that nobody is credited with what another person did."""
    out, was = [], None
    for t in times:
        o = d.owner(c, int(t))
        if o != was:
            out.append((int(t), o))
            was = o
    return out


def other(d, c, M):
    """Somebody as the others saw them. Made once per demo: it goes through every snapshot."""
    made = d.__dict__.setdefault('others', {})
    if c not in made:
        made[c] = M.EntView(d, c)
    return made[c]


def person(d, c, t, A):
    return A.player_key(d.steam_at(c, t), d.name_at(c, t))


def blend(ways, late=0):
    """One curve (integrity.curve) from the ones sideways and up and down, each counting by how sure it is, and how sure that is altogether."""
    w = [1 / (0.02 ** 2 + z[1] ** 2) for z in ways]
    rows = [integrity.curve(z[3], late) for z in ways]
    return [round(sum(a * r[i] for a, r in zip(w, rows)) / sum(w), 4) for i in range(len(rows[0]))] + [round(sum(w))]


def split(d, c, rows, A):
    """{player key: their rows}, by who held the slot at that moment. Every row starts with its time."""
    out = {}
    for x in rows:
        t = int(x[0])
        out.setdefault(d.owner(c, t) or 'name:' + d.name_at(c, t), []).append(x)
    return {person(d, c, int(r[0][0]), A): r for r in out.values()}


def count(s):
    """How often firing stopped the moment the crosshair left an enemy: dict(k, n, times of those stops)."""
    k = n = 0
    at = []
    for i in range(1, len(s) - 2):
        a, b, x, y = s[i - 1], s[i], s[i + 1], s[i + 2]
        if not (a and b and x and y) or not a[1] == b[1] == x[1] == y[1] or y[0] - a[0] > 120:
            continue
        if a[2] and a[3] and not b[2] and not x[2]:          # was on and firing, then off for at least two snapshots
            n += 1
            if not x[3]:
                k += 1
                at.append(b[0])
    return dict(k=k, n=n, at=at)


RAIL_OFF = -0.25      # off = not even a quarter degree inside the edge


def outline(q, eye, yaw, pitch, M):
    """How far outside the enemy's outline this direction is, in degrees and in outlines, and the distance."""
    w = q - eye
    up = w[2] + M.CENTER_Z
    h = math.hypot(w[0], w[1])
    far = max(1.0, math.sqrt(h * h + up * up))
    dy, dp = abs(M.angdiff_(math.degrees(math.atan2(w[1], w[0])), yaw)), abs(-math.degrees(math.atan2(up, h)) - pitch)
    hy, hp = math.degrees(math.atan2(M.HALF_W, far)), math.degrees(math.atan2(M.HALF_H, far))
    return max(dy - hy, dp - hp), max(dy / hy, dp / hp), far


BROKEN = 'broken'
REWIND, LAG_CAP, LAG_USUAL = 37, 100, 47      # ms: how much further than their ping a shooter's enemies lie back, the most the server goes back for a shot, and what is usual
SHOT, SHOWN = 10, 4              # ms: a single shot left that much before the picture it is in, on average. A gun that keeps firing hits by what is on the screen right then:
                                 # 9,791 pictures of 40 demos with the lightning gun and the hit counter fit best without it, at every ping. For the others both are in REWIND
EDGE, SURE = 1.0, 8.0            # units beside the body that still count as a hit by the line alone, and when the server says that there was one
CAME = 40.0                      # units beside the line within which somebody whose place at the right moment is not known may have been hit
ALONE = 5.0                      # and how much further away the next one has to be, before anybody is named by the line


class Hit:
    """What is known about one shot. Two things that must not be mixed up: did it hit, and whom.
    by: 'killed' (the server says that and whom), 'counted' (the server says that something of theirs hit somebody in this picture, and somebody was near the line; whom is only worked
    out from places), 'line' (only the line says so: 3 of 100 of these are wrong), 'missed', or 'unknown' (nothing, or what is there does not fit together).
    enemy: None when nobody can be named, and also when it killed two. off: units beside their body. proven: does the server say so, also that it missed, and not only the line?"""
    __slots__ = ('enemy', 'by', 'off', 'proven')

    def __init__(self, enemy=None, by='unknown', off=None, proven=False):
        self.enemy, self.by, self.off, self.proven = enemy, by, off, proven or by in ('killed', 'counted')

    @property
    def hit(self):
        """True, False, or None when nobody knows."""
        return None if self.by == 'unknown' else self.by != 'missed'

    @property
    def sure(self):
        """Does the server say that it hit this very enemy? Only a kill message does. The hit counter names nobody."""
        return self.enemy is not None and self.by == 'killed'


class Proof:
    """What the demo itself says about shots, so that nothing rests on geometry alone. The server counts every hit of the player the demo shows (one of the numbers next to their
    health), says who killed whom with what, writes where a rail began and ended, how high everybody stands, and which moment that player last sent.

    6,834 rails of 180 demos with the counter: going by whether the line passed anywhere an enemy had been within the last 100 ms, 18 of 100 "hits" were none. The server goes back to
    the moment the shooter saw, about ping + 37 ms (the pictures and the shot itself take that long), and people are round: 15 units around their middle, 24 below it and 32 above, 16
    when crouching. Taken like that, 2 of 100 are wrong and 93 of 100 real ones are found; with a ping from the scoreboard only, 3 and 90. On other demos 4 were wrong."""
    def __init__(self, d):
        self.d, self.lines, self.dead, self.ups, self.steady_, self.pings = d, {}, {}, {}, {}, None
        for r in integrity.rails_of(d):
            self.lines.setdefault((int(r['t']), int(r['shooter']) % 64), []).append(r)
        for o in getattr(d, 'obits', None) or ():
            if o['mod'] == 'railgun' and o['attacker'] != o['target']:
                self.dead.setdefault(o['attacker'] % 64, []).append((o['t'], o['target'] % 64))

    def line(self, t, c):
        """The rail this player fired in this picture, None without one, False when there are two that differ (integrity.rails_of): then nobody knows what that is."""
        got = self.lines.get((int(t), c % 64), ())
        return None if not got else False if got[0].get('torn') else got[0]

    def killed(self, t, c):
        """Whom this player killed with the railgun at that moment, by the server's own message. Their shots are 1.5 seconds apart, so a message belongs to one shot only."""
        return {e for x, e in self.dead.get(c % 64, ()) if abs(x - t) <= 30}

    def own(self, i, c):
        p = getattr(self.d, 'pov', None)
        return p is not None and 0 < i < len(p['client']) and int(p['client'][i]) == c == int(p['client'][i - 1])

    def counted(self, i, c):
        """Did the hit counter of this player go up in this picture? None when the demo does not show it, as for everybody whose view it is not. BROKEN when it is there and says
        nothing: it went down (a new count, or a teammate was hit), it is no number, the view only just came to this player, or there is a hole before this picture."""
        p = getattr(self.d, 'pov', None)
        if p is None or 'pers1' not in p or not 0 <= i < len(p['client']) or int(p['client'][i]) != c:
            return None
        if not self.own(i, c) or not 0 < float(p['t'][i]) - float(p['t'][i - 1]) <= integrity.HOLE:
            return BROKEN
        more = float(p['pers1'][i]) - float(p['pers1'][i - 1])
        return BROKEN if not more >= 0 else more > 0

    def ping(self, c, i):
        """The usual ping of whoever has this slot, from the scoreboard, or None."""
        p = getattr(self.d, 'pov', None) or {}
        if self.pings is None:
            try:
                import qla_analyze as A
                self.pings = A.player_pings(self.d)
            except (ImportError, AttributeError):
                self.pings = {}
        return (self.pings.get(self.d.steam_at(c, int(p['t'][min(max(i, 0), len(p['t']) - 1)]))) or (None,))[0] if self.pings else None

    def steady(self, c, i):
        """How many ms ago the enemies were where this player sees them, as a rule."""
        import numpy as np
        p = getattr(self.d, 'pov', None) or {}
        if self.own(i, c) and 'cmdTime' in p:
            if c not in self.steady_:
                self.steady_[c] = float(min(300, max(0, np.median((p['t'] - p['cmdTime'])[p['client'] == c]))))
            return self.steady_[c]
        return late_by(self.ping(c, i)) - SHOWN

    def lag(self, c, i):
        """How long before this picture the enemies stood where a shot in it was aimed at. The player the demo shows sends their own time."""
        p = getattr(self.d, 'pov', None) or {}
        return float(min(300, max(0, p['t'][i] - p['cmdTime'][i]))) + SHOT if self.own(i, c) and 'cmdTime' in p else late_by(self.ping(c, i))

    def top(self, e, i):
        """How far above their middle point somebody reaches: 32, or 16 when crouching. None when the demo does not say."""
        d = self.d
        if self.own(i, e):
            return 16.0 if d.pov['viewheight'][i] < 20 else 32.0
        rows = (getattr(d, 'mv', None) or {}).get(e % 64)
        if not rows:
            return None
        if e % 64 not in self.ups:
            self.ups[e % 64] = [r[0] for r in rows]
        t = int(d.pov['t'][i])
        k = bisect.bisect_right(self.ups[e % 64], t) - 1
        z = ((rows[k][2] >> 16) & 255) - 32 if k >= 0 and t - rows[k][0] <= integrity.HOLE else 0
        return float(z) if 8 <= z <= 40 else None


def late_by(ping):
    """How many ms ago the enemies were where somebody with this ping shoots at them. Unknown for some modes: then what is usual."""
    return ping + REWIND if ping else LAG_USUAL


def proof(s):
    if not hasattr(s, 'proof'):
        s.proof = Proof(getattr(s, 'd', None))
    return s.proof


def then(s, e, i, ms):
    """Where this enemy was ms before snapshot i, by the clock and between two pictures if need be. None when that is not known: a hole, not in the recording, or somebody else, or a
    new life, has their slot by now. Whoever this very shot killed is gone at i, and was there all the same: a quarter of all rail hits kill."""
    q, t = s.pos[e], float(s.t[i]) - max(0.0, ms)
    k = int(s.t[:i + 1].searchsorted(t, 'right')) - 1
    if k < 0 or q[k][0] != q[k][0]:
        return None
    if s.t[k] == t:
        at = q[k]
    else:
        gap = float(s.t[k + 1] - s.t[k])
        if gap > integrity.HOLE or q[k + 1][0] != q[k + 1][0] or not s.same(e, k, k + 1):
            return None
        at = q[k] + (q[k + 1] - q[k]) * ((t - float(s.t[k])) / gap)
    last = next(j for j in range(i, k - 1, -1) if q[j][0] == q[j][0])
    return at if last >= i - 1 and s.same(e, k, last) else None


def beside_body(m, w, q, top, wide=15.0):
    """How many units beside somebody's body the line from m along w passes, 0 or less: through it. Bodies are upright cylinders."""
    n = w[0] * w[0] + w[1] * w[1]
    long_ = math.sqrt(n + w[2] * w[2])
    if n < 1 or long_ < 1:
        return 99.0
    k = max(0.0, min(1 + 8 / long_, ((q[0] - m[0]) * w[0] + (q[1] - m[1]) * w[1]) / n))
    side = math.hypot(m[0] + k * w[0] - q[0], m[1] + k * w[1] - q[1])
    half = math.sqrt(max(0.0, wide * wide - side * side) / n)
    z = sorted((m[2] + (k - half) * w[2] - q[2], m[2] + (k + half) * w[2] - q[2]))
    return max(side - wide, z[0] - top, -24.0 - z[1])


def muzzle(r):
    """Where a rail really began: it is drawn 4 units to the right of that and 1 below."""
    w = [float(b) - float(a) for a, b in zip(r['start'], r['end'])]
    flat = math.hypot(w[0], w[1])
    if flat <= 1:
        return tuple(map(float, r['start']))
    far = math.hypot(flat, w[2])
    return (float(r['start'][0]) - 4 * w[1] / flat - w[0] * w[2] / flat / far, float(r['start'][1]) + 4 * w[0] / flat - w[1] * w[2] / flat / far, float(r['start'][2]) + flat / far)


def struck(s, i, c, eye, end):
    """What a shot that ended here hit: a Hit. Whom the server names is never replaced by somebody else who was near the line, and somebody who may have been in the way as well,
    but whose place or height at that moment nobody knows, keeps everybody else from being named."""
    p, t = proof(s), int(s.t[i])
    r = p.line(t, c)
    if r is False:
        return Hit()
    mine = r is not None and all(abs(float(a) - float(b)) < 1 for a, b in zip(r['end'], end))      # not a bullet that landed in the same picture
    dead, sure = (p.killed(t, c), p.counted(i, c)) if mine else (set(), None)
    if sure is BROKEN and not dead:
        return Hit()
    if sure is False:
        return Hit() if dead else Hit(by='missed', proven=True)                # a kill without a hit: one of the two belongs to something else
    m, ms = muzzle(r) if mine else eye, min(LAG_CAP, p.lag(c, i))
    way, near, maybe = [float(b) - float(a) for a, b in zip(m, end)], [], False
    then_ = max(0, int(s.t[:i + 1].searchsorted(t - ms, 'right')) - 1)
    for e, q in s.pos.items():
        if e == c or dead and e % 64 not in dead or not s.foe(c, e)[i]:
            continue
        here = q[i][0] == q[i][0]
        at = then(s, e, i, ms) if here or dead else None
        if at is None:                                                         # there now, or until a moment ago, and near the line, but nobody knows where they were when it counted
            j = i if here else next((j for j in range(i - 1, max(-1, then_ - 2), -1) if q[j][0] == q[j][0]), None)
            maybe = maybe or j is not None and beside_body(m, way, q[j], 32.0) <= CAME
            continue
        top = p.top(e, then_)
        off = beside_body(m, way, at, 32.0 if top is None else top)
        if top is None and off <= (SURE if sure else EDGE) < beside_body(m, way, at, 16.0):        # over the head of somebody who crouches, and nobody knows whether they did
            maybe = True
            continue
        near.append((off, e))
    near.sort()
    if dead:
        return Hit(near[0][1], 'killed', near[0][0]) if len(dead) == 1 and near and near[0][0] <= CAME else Hit(by='killed')      # two at once: a hit, and no single victim
    alone = not maybe and near and (len(near) < 2 or near[1][0] - max(0.0, near[0][0]) >= ALONE)
    if sure:
        if not maybe and (not near or near[0][0] > CAME):
            return Hit()                                                       # something hit somebody, but nobody was anywhere near this line: a rocket that was still on its way
        return Hit(near[0][1], 'counted', near[0][0]) if alone and near[0][0] <= SURE else Hit(by='counted')
    if not near or near[0][0] > EDGE:
        return Hit() if maybe else Hit(by='missed')
    return Hit(near[0][1], 'line', near[0][0]) if alone else Hit(by='line')


BEFORE_MS, OFF_BY = (50, 75), 6            # how long before the shot the aim is looked at, and by how many ms a picture may differ from that


def before(s, i):
    """The pictures BEFORE_MS before picture i, by the clock: [(picture, how many ms before)], or None where the demo has none at those times."""
    out = []
    for ms in BEFORE_MS:
        j = min(range(max(0, i - 40), i), key=lambda j: abs(float(s.t[i] - s.t[j]) - ms), default=None)
        if j is None or abs(float(s.t[i] - s.t[j]) - ms) > OFF_BY:
            return None
        out.append((j, float(s.t[i] - s.t[j])))
    return out


def rails(s, M):
    """For everybody who fired the railgun in view of the demo: {(client, slot owner): dict(k, n, times)}. k counts the shots that hit an
    enemy the crosshair had not reached 50 to 75 ms before. The demo keeps the exact line of every rail shot, so this also works for
    players whose aim is only known in whole degrees. People take about 200 ms to react, so they mostly aim first and then fire,
    and they miss half of their shots. A program that fires by itself does both every time. With by: k and n of the hits, apart by how they are known."""
    d, views, out = s.d, {}, {}
    for r in integrity.rails_of(d):
        c, i = int(r['shooter']), d.pov_index.get(int(r['t']))
        if i is None or i < 8 or c not in s.pos:
            continue
        exact = bool(d.full_aim(i, c))
        if (c, exact) not in views:
            views[c, exact] = M.PovView(d, c) if exact else other(d, c, M)
        v, ago = views[c, exact], before(s, i)
        first = min([i - 4] + [j for j, _ in ago or ()])
        if ago is None or not all(v.ok(j) for j in range(first, i + 1)) or not s.same(c, first, i):
            continue
        x = struck(s, i, c, v.eye(i), r['end'])
        o = out.setdefault((c, d.owner(c, int(r['t']))), dict(k=0, n=0, at=[], by={}))
        if x.by == 'missed':
            o['n'] += 1
            continue
        ms = min(LAG_CAP, proof(s).lag(c, i))
        was = [then(s, x.enemy, i, ms + g) for _, g in ago] if x.enemy is not None else [None]
        if any(q is None for q in was):                            # nobody knows whom it hit or where they were before, or they came out of a teleporter: this shot says nothing
            continue
        o['n'] += 1
        sooner = min(outline(p, v.eye(j), *v.angles(j), M)[0] for p, (j, _) in zip(was, ago)) > RAIL_OFF
        w = o['by'].setdefault(x.by, [0, 0])
        w[0], w[1] = w[0] + sooner, w[1] + 1
        if sooner:
            o['k'] += 1
            o['at'].append((int(r['t']), x.enemy, c, exact))
    return out


def busiest(at, span=4000, most=3):
    """The stretches with the most instant stops, for clips: [(time, how many)], best first, not overlapping."""
    out, left = [], sorted(at)
    while left and len(out) < most:
        t, m = max(((t, sum(1 for x in left if t <= x < t + span)) for t in left), key=lambda x: x[1])
        if m < 3:
            break
        inside = [x for x in left if t <= x < t + span]
        out.append((inside[0], inside[-1], m))
        left = [x for x in left if not t - span <= x < t + 2 * span]
    return out


SHIFTS = (-15000, -10000, -7000, -5000, 5000, 7000, 10000, 15000)
STEP = 6                        # every 150 ms
NEAR = 4.0                      # degrees: how close counts as near
HIDDEN_MS, FAR, MOVED = 1500, 2200.0, 150.0
APART_MS = 3000                 # looks at the same enemy with a longer pause than this between them are separate encounters
STILL_MS, STILL = 750, 60.0    # an enemy who stands still, or is frozen in Freeze Tag, may be known to be there: left out
FOLLOWING = 4096                # the recorder is watching somebody else
RACE = 2                        # the one mode without enemies


HELD_STEPS, HELD_DEG = 3, 2.0   # the aim did not turn by even 2 degrees for 0.45 s before and after: somebody holding a corner
FOLLOWED = 0.5                  # an aim that goes along with less than half of the enemy's movement did not follow them
LAGS = (0, 4, 8, 12)      # in snapshots of 25 ms
FOLLOW_MS, MOVED_DEG, COPIED = (2000, 1300, 700), 3.0, 0.5   # looked at before an enemy comes into view or a shot hits a hidden one; an enemy who hardly moved cannot be followed


def along(d, v, e, a, b, M):
    """How far the aim went along with one enemy between two times: (share of the enemy's movement across the view, how much of that movement the aim
    really copied, at most 1 and below 0 for an aim that swings about by itself, degrees the enemy moved), or None
    when the game sent too few of their positions. Measured against a fixed point on the map, so strafing while watching a doorway is not movement."""
    import numpy as np
    times, first, rows = d.pov['t'], None, []

    def look(eye, q):
        w = q - eye
        return math.degrees(math.atan2(w[1], w[0])), -math.degrees(math.atan2(w[2] + M.CENTER_Z, math.hypot(w[0], w[1])))

    for i in range(int(np.searchsorted(times, a)), min(d.n, int(np.searchsorted(times, b, side='right')))):
        q = d.positions_at(int(times[i])).get(e) if v.ok(i) else None
        if q is None:
            continue
        first = q if first is None else first
        eye = v.eye(i)
        (y0, p0), (y1, p1), (y, p) = look(eye, first), look(eye, q), v.angles(i)
        rows.append((M.angdiff_(y1, y0), p1 - p0, M.angdiff_(y, y0), p - p0))
    if len(rows) < 8:
        return None
    r = np.array(rows, float)
    r[:, 2] = np.unwrap(r[:, 2], period=360)
    best, copy = 0.0, -9.0
    for lag in LAGS:                                                 # whoever follows by eye is a moment behind
        p, q = r[:len(r) - lag, :2], r[lag:, 2:]
        if len(p) < 8:
            break
        p, q = p - p.mean(0), q - q.mean(0)
        moved = float((p ** 2).sum())
        if moved > 1e-6:
            best, copy = max(best, float((p * q).sum()) / moved), max(copy, 1 - float(((p - q) ** 2).sum()) / moved)
    return best, copy, float(math.hypot(*np.ptp(r[:, :2], axis=0)))


def holding(d, v, e, kind, t, t0, t1, M):
    """Was the player only watching a place, such as the doorway somebody stepped behind, and not following them behind the wall? Only an aim that goes
    along with the hidden enemy says anything. Where the game did not send an enemy who was out of sight, nobody could follow them, with or without help."""
    if kind in ('wall', 'wallx'):
        x = along(d, v, e, t0, t1, M)
        return None if x is None else x[0] < FOLLOWED
    looks = [along(d, v, e, t - ms, t, M) for ms in FOLLOW_MS]        # they may have turned to the enemy only just before
    return not any(x and x[2] >= MOVED_DEG and x[1] >= COPIED for x in looks)


class Sight:
    """Can this eye see any part of a player there? The analyzer's own nine points and its own compiled tracer."""
    def __init__(self):
        self.eye, self.body = (ctypes.c_double * 3)(), (ctypes.c_double * 27)()
        self.e, self.p = ctypes.cast(self.eye, ctypes.c_void_p), ctypes.cast(self.body, ctypes.c_void_p)

    def ask(self, look, c, eye, q, half):
        x, y, z = q
        vx, vy, cz = x - eye[0], y - eye[1], z + half
        h = math.hypot(vx, vy) or 1.0
        sx, sy = -vy / h * 12.0, vx / h * 12.0
        l, r, m, n = x + sx, x - sx, y + sy, y - sy
        self.eye[:] = eye
        self.body[:] = (x, y, cz, x, y, z + 26.0, x, y, z - 18.0, l, m, cz, r, n, cz, l, m, z + 18.0, r, n, z + 18.0, l, m, z - 12.0, r, n, z - 12.0)
        return bool(look(c, self.e, self.p, 9))


def tracer(bsp):
    """(function, map) of the compiled tracer, or None when the analyzer goes without it."""
    lib, c = getattr(sys.modules.get(type(bsp).__module__), '_LIB', None), getattr(bsp, '_c', None)
    return (lib.qla_visible, c) if lib and c is not None else None


class Quick:
    """What near() asks over and over, for all players of one demo: where everybody is, who has which slot, who can see whom. The answers
    are the analyzer's own, without going through numpy for every single question, which took most of the time."""
    def __init__(self, d, bsp, M):
        self.d, self.bsp, self.M, self.spots, self.who, self.side, self.saw = d, bsp, M, {}, {}, {}, {}      # saw: {player: {enemy: 1 visible, 2 hidden, for every look of near()}}
        self.sight, self.look = Sight(), tracer(bsp) if M is sys.modules.get('qla_aim') else None

    def at(self, t):
        x = self.spots.get(t)
        if x is None:
            x = self.spots[t] = {e: (float(q[0]), float(q[1]), float(q[2])) for e, q in self.d.positions_at(t).items()}
        return x

    def owner(self, e, t):
        x = self.who.get((e, t))
        if x is None:
            x = self.who[e, t] = self.d.owner(e, t)
        return x

    def enemies(self, a, b, t):
        x = self.side.get((a, b, t))
        if x is None:
            x = self.side[a, b, t] = self.side[b, a, t] = self.d.enemies(a, b, t)
        return x

    def visible(self, eye, q):
        if not self.look:
            import numpy as np
            return self.M.visible(self.bsp, np.array(eye), np.array(q))
        return self.sight.ask(*self.look, eye, q, self.M.CENTER_Z)


def near(d, v, bsp, M, ask=None):
    """Per look at a hidden enemy: (time, enemy, nearness to the real spot, average nearness to the spots at other times), and the last two once more
    for each of detect.WIDTHS."""
    widths = [NEAR] + [w for w, _, _ in detect.WIDTHS]
    ask = ask or Quick(d, bsp, M)
    at, visible, owner, turned = ask.at, ask.visible, ask.owner, M.angdiff_
    since, out, there, start, whose, up = {}, [], set(), None, {}, M.CENTER_Z
    saw = ask.saw.setdefault(v.c, {})

    def off(eye, yaw, pitch, q):
        x, y, z = q[0] - eye[0], q[1] - eye[1], q[2] + up - eye[2]
        h = math.hypot(x, y)
        return math.hypot(turned(math.degrees(math.atan2(y, x)), yaw), -math.degrees(math.atan2(z, h)) - pitch), math.sqrt(h * h + z * z)

    def apart(a, b):
        return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)

    def close(o):
        return [math.exp(-(o / w) ** 2) for w in widths]

    def resting(i, yaw, pitch):
        """The aim stayed on one spot, such as a corner: that says nothing about knowing."""
        for j in range(1, HELD_STEPS + 1):
            for k in (i - j * STEP, i + j * STEP):
                if not (0 <= k < v.n and v.ok(k)):
                    return False
                y2, p2 = v.angles(k)
                if abs(turned(y2, yaw)) >= HELD_DEG or abs(p2 - pitch) >= HELD_DEG:
                    return False
        return True

    for i in range(0, v.n, STEP):
        if not v.ok(i):
            since, there, start = {}, set(), None
            continue
        t, eye, now = int(v.t[i]), tuple(float(x) for x in v.eye(i)), at(int(v.t[i]))
        start = t if start is None else start
        yaw, pitch = (float(x) for x in v.angles(i))
        still = None
        for e, q in now.items():
            if e == v.c or not ask.enemies(v.c, e, t):
                continue
            o, dist = off(eye, yaw, pitch, q)
            if dist > FAR:
                continue
            seen = visible(eye, q)
            if e not in saw:
                saw[e] = bytearray(v.n // STEP + 2)
            saw[e][i // STEP] = 1 if seen else 2
            if seen:
                since[e], whose[e] = t, owner(e, t)
                continue
            # Out of sight since when? The game sends nobody a player they could see, so from the player's own view an enemy who was
            # not sent was hidden. In somebody else's recording it only means that the recorder could not see them: start counting now.
            who = owner(e, t)
            if e not in there and v.coarse or e not in since or whose.get(e) != who:
                since[e] = t if v.coarse or whose.get(e, who) != who else since.get(e, start)
            whose[e] = who
            if t - since[e] < HIDDEN_MS:                                  # just gone out of sight: everybody still aims there
                continue
            still = resting(i, yaw, pitch) if still is None else still
            if still:
                continue
            a, b = at(t - STILL_MS).get(e), at(t + STILL_MS).get(e)
            if a is None or b is None or max(apart(a, q), apart(b, q)) < STILL:
                continue
            other = []
            for s in SHIFTS:
                w = at(t + s).get(e)
                if w is None or apart(w, q) < MOVED or owner(e, t + s) != who:      # an enemy who stays put, or somebody else in their slot, tells nothing
                    continue
                o2, far = off(eye, yaw, pitch, w)
                if far <= FAR and not visible(eye, w):
                    other.append(close(o2))
            if len(other) >= 2:
                out.append((t, e, *(x for real, rest in zip(close(o), zip(*other)) for x in (real, sum(rest) / len(rest)))))
        there = set(now)
    return out


def encounters(rows, of, score):
    """Many looks in one encounter are not many independent signs. Returns (how many encounters, the sums of the one that matters most).
    of(rows) sums a list of rows; score(sums) says how unusual sums are. The one that matters most is the one without which the rest
    looks most ordinary."""
    by, last, n = {}, {}, {}
    for x in rows:
        t, e = x[0], x[1]
        if e not in last or t - last[e] > APART_MS:
            n[e] = n.get(e, 0) + 1
        last[e] = t
        by.setdefault((e, n[e]), []).append(x)
    every = of(rows)
    return len(by), min((of(r) for r in by.values()), key=lambda s: score([x - y for x, y in zip(every, s)])) if by else None


def stretches(rows, span=4000, most=3):
    """The seconds in which one hidden enemy was followed most closely: [(from, to, enemy, how much)]."""
    by, cand = {}, []
    for t, e, a, b, *_ in rows:
        by.setdefault(e, []).append((t, a - b))
    for e, x in by.items():
        j = 0
        for i in range(len(x)):
            while x[i][0] - x[j][0] > span:
                j += 1
            on = [y for y in x[j:i + 1] if y[1] > 0.3]
            if len(on) >= 4:
                cand.append((sum(y[1] for y in x[j:i + 1]), on[0][0], on[-1][0], e))
    out = []
    for g, a, b, e in sorted(cand, reverse=True):
        if len(out) < most and all(b < p - 2000 or a > q + 2000 for p, q, _, _ in out):
            out.append((a, b, e, round(g, 1)))
    return out


# how often the aim is on them where the player saw them, by weapon (0 = any other) and distance, while firing and while not; from 4.1 million looks in 491 real demos
STICK = (
    {0: (.691, .248, .157, .228, .291, .387),
     2: (.563, .311, .236, .328, .474, .597),
     3: (.572, .262, .165, .195, .250, .318),
     4: (.561, .192, .095, .101, .088, .120),
     5: (.532, .160, .088, .116, .169, .289),
     6: (.592, .343, .270, .341, .413, .303),
     7: (.556, .263, .188, .246, .354, .489),
     8: (.607, .296, .188, .237, .312, .411),
     14: (.536, .315, .236, .308, .401, .549)},
    {0: (.604, .212, .118, .146, .168, .236),
     2: (.568, .209, .121, .141, .166, .169),
     3: (.579, .237, .133, .136, .150, .149),
     4: (.566, .188, .094, .098, .118, .137),
     5: (.620, .210, .110, .121, .150, .180),
     6: (.594, .259, .162, .179, .210, .200),
     7: (.540, .221, .140, .166, .226, .312),
     8: (.614, .239, .135, .171, .197, .254),
     14: (.571, .204, .102, .144, .190, .205)})
CONE, ON_DEG, HALF_W = 8.0, 2.0, 15.0         # enemy this close to the crosshair, what counts as on them, half the width of a player
TURN_MS, TURN = 200, 1.5                      # only while the enemy really moves across the view: at least 1.5 degrees in 200 ms
JUMP = 120.0                                  # units in one snapshot: nobody runs or flies that fast, so it is a teleporter or a new life
DISTANCES = (0, 200, 350, 500, 700, 1000, 1600)


class Scene:
    """Where everybody is, in arrays, for one demo."""
    def __init__(self, d):
        import numpy as np
        self.d, self.t, self.n = d, d.pov['t'].astype(int), d.n
        at = {int(t): i for i, t in enumerate(self.t)}
        ids = {e for x in d.ents.values() for e in x if e < 64} | {int(c) for c in d.pov['client']}
        self.pos = {e: np.full((d.n, 3), np.nan) for e in ids}
        for i, t in enumerate(self.t):
            for e, q in d.positions_at(int(t)).items():
                if e in self.pos:
                    self.pos[e][i] = q
        self.later = np.array([at.get(int(t) + TURN_MS, -1) for t in self.t], int)
        self.foes, self.segs = {}, {}

    def seg(self, e):
        """A number per snapshot that changes whenever this slot is taken over, or its player disappears, respawns or teleports. What was
        true before such a moment says nothing about what comes after it."""
        import numpy as np
        if e not in self.segs:
            q, x = self.pos[e], np.zeros(self.n, int)
            with np.errstate(invalid='ignore'):
                x[1:] = ~(np.linalg.norm(q[1:] - q[:-1], axis=1) < JUMP) | (np.diff(self.t) > integrity.HOLE) | (np.diff(self.t) <= 0)      # and after a hole in the recording
            for t, _ in shifts(self.d, e, self.t):
                x[np.searchsorted(self.t, t)] = 1
            self.segs[e] = np.cumsum(x)
        return self.segs[e]

    def same(self, e, i, j):
        """The same player without a break from snapshot i to j?"""
        return 0 <= i and j < self.n and self.pos[e][i][0] == self.pos[e][i][0] and bool(self.seg(e)[i] == self.seg(e)[j])

    def foe(self, a, b):
        import numpy as np
        if (a, b) not in self.foes:
            x = np.zeros(self.n, bool)
            at = sorted({0} | {int(np.searchsorted(self.t, t)) for c in (a, b) for t, _ in self.d.pinfo.get(c % 64, [])})
            for i, j in zip(at, at[1:] + [self.n]):            # teams can change, in Red Rover all the time
                if i < self.n:
                    x[i:j] = self.d.enemies(a, b, int(self.t[i]))
            self.foes[a, b] = x
        return self.foes[a, b]


def stick(s, v, bsp, M):
    """How well the aim stays on a visible enemy who moves across the view: rows of (time, enemy, on them, firing, weapon,
    distance step). An enemy only counts while within 8 degrees of the crosshair, so it is about holding the aim, not finding people."""
    import numpy as np
    d, c, n, up = s.d, v.c, s.n, np.array([0.0, 0.0, M.CENTER_Z])
    wrap = lambda x: (x + 180.0) % 360.0 - 180.0
    yaw, pitch, eye = np.full(n, np.nan), np.full(n, np.nan), np.full((n, 3), np.nan)
    fire, gun, bit = np.zeros(n, bool), np.zeros(n, int), 1 << d.consts.get('EF_FIRING', 8)
    look = np.arange(0, n, 2)                                 # every other snapshot is enough, and only those are worked out
    for i in range(0, n, 2):
        if v.ok(i):
            yaw[i], pitch[i] = v.angles(i)
            eye[i] = v.eye(i)
            if v.coarse:
                w, flags = d.ent_weap.get(int(s.t[i]), {}).get(c, (0, 0))
                gun[i], fire[i] = w, bool(flags & bit)
    if not v.coarse:
        gun, fire = d.pov['weapon'].astype(int), d.pov['wstate'] == FIRING

    def bearing(e, q):
        w = q + up - e
        h = np.hypot(w[:, 0], w[:, 1])
        return np.degrees(np.arctan2(w[:, 1], w[:, 0])), -np.degrees(np.arctan2(w[:, 2], h)), np.sqrt(h * h + w[:, 2] ** 2)

    m_ = len(look)
    best, who, far, turn, side = np.full(m_, 1e9), np.full(m_, -1), np.zeros(m_), np.zeros(m_), np.zeros(m_)
    eye_, yaw_, pitch_, later = eye[look], yaw[look], pitch[look], s.later[look]
    with np.errstate(invalid='ignore'):
        for e, q in s.pos.items():
            if e == c:
                continue
            a, b, dist = bearing(eye_, q[look])
            o = np.hypot(wrap(a - yaw_), b - pitch_)
            o[~(s.foe(c, e)[look] & (dist < 1500) & (dist > 80)) | np.isnan(o)] = 1e9
            m = o < best
            best[m], who[m], far[m], side[m] = o[m], e, dist[m], a[m]
        for e in set(who[best < CONE].tolist()):
            k = np.flatnonzero((who == e) & (best < CONE) & (later >= 0))
            seg, i, j = s.seg(e), look[k], later[k]
            t = np.abs(wrap(bearing(eye[i], s.pos[e][j])[0] - side[k]))         # the enemy's own movement; the player's strafing does not count
            t[np.isnan(t) | (seg[j] != seg[i])] = 0
            turn[k] = t
    out = []
    for k in np.flatnonzero((best < CONE) & (turn >= TURN) & (turn < 40)):
        i = look[k]
        if M.visible(bsp, eye[i], s.pos[who[k]][i]):
            on = best[k] < max(ON_DEG, math.degrees(math.atan2(HALF_W, far[k])))
            out.append((int(s.t[i]), int(who[k]), bool(on), bool(fire[i]), int(min(15, max(0, gun[i]))), sum(far[k] >= x for x in DISTANCES[1:-1])))
    return out


def corners(d, own, events, M):
    """Which of the analyzer's own wall findings were only somebody watching a corner: [[kind, time, whose aim, which enemy]]."""
    spots = []
    for kind, slot, e, t, t0, t1 in events:
        i, c = d.pov_index.get(int(t)), slot
        if i is None or e is None:
            continue
        c = next((x for x in own if x % 64 == c % 64 and d.full_aim(i, x)), c)
        if holding(d, M.PovView(d, c) if d.full_aim(i, c) else other(d, c, M), e, kind, t, t0, t1, M):
            spots.append([kind, int(t), slot, e])                    # all four, so that nobody else's finding is ever taken back
    return spots


def views(d, M):
    """Everybody whose aim this demo shows for long enough: [(client, view, exact)]. Exact is the player who was recorded or watched, the others are seen by them."""
    out, own, seen = [], set(), {}
    for c in sorted({int(x) for x in d.pov['client']}):
        idx = [i for i in range(d.n) if int(d.pov['client'][i]) == c]
        if sum(1 for i in idx[::20] if d.full_aim(i, c)) * 20 > 2400:
            own.add(c)
            out.append((c, M.PovView(d, c), True))
    for x in d.ents.values():
        for e in x:
            if e < 64 and e not in own:
                seen[e] = seen.get(e, 0) + 1
    return out + [(e, other(d, e, M), False) for e, times in seen.items() if times >= 400]


def slides(o, rows, c, exact):
    """Adds one player's half seconds with an enemy flying across the view: [how many, very steady ones, the same two while firing], again for the encounter that
    says most, and the steadiest stretches for clips."""
    rows = [(*x, integrity.steadier(x, exact)) for x in rows]
    met, was = [], None
    for x in rows:
        if was is None or x[1] != was[1] or x[0] - was[0] > 1500:
            met.append([])
        met[-1].append(x)
        was = x

    def total(r):
        f = [x for x in r if x[6]]
        return [len(r), sum(x[-1] > integrity.STILL for x in r), len(f), sum(x[-1] > integrity.STILL for x in f)]
    o['steady'] = [x + y for x, y in zip(o['steady'], total(rows))]
    for j in (0, 2):
        n, k = max((total(r)[j:j + 2] for r in met), key=lambda t: t[1] - detect.STEADY[0] * t[0], default=(0, 0))
        if k - detect.STEADY[0] * n > o['steady_top'][j + 1] - detect.STEADY[0] * o['steady_top'][j]:
            o['steady_top'][j:j + 2] = [n, k]
    best = sorted((r for r in met if total(r)[1]), key=lambda r: (-total(r)[1], -sum(x[-1] for x in r) / len(r)))[:3]
    o['slid'] += [(r[0][0], r[-1][0] + 25 * integrity.WINDOW, r[0][1], round(sum(x[2] for x in r) / len(r), 1), round(sum(x[3] for x in r) / len(r)), c, exact)
                  for m in best for r in [[x for x in m if x[-1] > integrity.STILL]]]


def soon(o, got, d, c, exact, blank, A, pings=None):
    """How soon each player's aim answers what the enemy does. For sideways and then for up and down: [how much of it within 150 ms, how sure] for everything, while
    firing, when the crosshair was already close, and both, and at the end whether their aim is known exactly. Many aimbots help only close to an enemy, or only while
    firing. Also the encounters that show it best."""
    import numpy as np
    new = {}
    for way, rows in enumerate(got):
        for key, r in split(d, c, [(int(t), i) for i, t in enumerate(rows[4])], A).items() if rows else ():
            x, y, met, firing, t, foe, far = (a[[i for _, i in r]] for a in rows)
            order = np.argsort(t, kind='stable')
            q, much, at, ways = new.setdefault(key, ([0.0] * 16, {}, {}, []))
            late = integrity.late((pings or {}).get(key.partition(':')[2], (0,))[0])
            narrow = far < integrity.NARROW
            for j, f in enumerate((order, *(order[z[order]] for z in (firing, narrow, firing & narrow)))):
                z = integrity.quick(x[f], y[f], met[f], integrity.at_once(late))
                if z:
                    q[8 * way + 2 * j:8 * way + 2 * j + 2] = [round(z[0], 4), round(z[1], 4)]
                    if j == 0:
                        ways.append(z)
                    for v, m in z[2] if j == 0 else ():
                        much[m] = much.get(m, 0) + v / z[1] ** 2
                        i = met == m
                        at[m] = (int(t[i].min()), int(t[i].max()), int(foe[i][0]), c, exact)
    for key, (q, much, at, ways) in new.items():
        late = integrity.late((pings or {}).get(key.partition(':')[2], (0,))[0])
        was = o.setdefault(key, blank(c))
        if q[1] and (not was['quick'][1] or was['quick'][1] > q[1]):         # seen in two ways: the surer one
            was['quick'], was['curve'], was['soon'] = q + [int(exact)], blend(ways, late), [at[m] for m in sorted(much, key=much.get, reverse=True)[:3]]


def follows(o, scene, v, ask, track, d, exact, blank, A, M):
    """How much each player's aim goes along with enemies behind walls when they move differently: [how much, how sure], sideways and then up and down, and whether
    the aim is known exactly. Also the encounters that show it best."""
    import numpy as np
    eye, new = track[2], {}

    def look(e, i):
        a, b = eye[i], scene.pos[e][i]
        return ask.visible((float(a[0]), float(a[1]), float(a[2])), (float(b[0]), float(b[1]), float(b[2])))
    known = {e: np.frombuffer(x, np.int8) for e, x in ask.saw.get(v.c, {}).items()} if integrity.GRID == STEP else None
    for way, rows in enumerate(integrity.chases(scene, v, np.array([0.0, 0.0, M.CENTER_Z]), look, track, known)):
        for key, r in split(d, v.c, [(int(t), i) for i, t in enumerate(rows[3])], A).items() if rows else ():
            x, y, met, t, foe = (a[[i for _, i in r]] for a in rows)
            q, much, at = new.setdefault(key, ([0.0] * 4, {}, {}))
            z = integrity.quick(x, y, met, integrity.ALL_ALONG)
            if z:
                q[2 * way:2 * way + 2] = [round(z[0], 5), round(z[1], 5)]
                for w, m in z[2]:
                    much[m] = much.get(m, 0) + w / z[1] ** 2
                    i = met == m
                    at[m] = (int(t[i].min()), int(t[i].max()), int(foe[i][0]), v.c, exact)
    for key, (q, much, at) in new.items():
        was = o.setdefault(key, blank(v.c))
        if q[1] and (not was['chase'][1] or was['chase'][1] > q[1]):
            was['chase'], was['along'] = q + [int(exact)], [at[m] for m in sorted(much, key=much.get, reverse=True)[:3]]


def closer(d, scene, ask, bsp, M, A, folder):
    """{player key: what integrity.py found}."""
    import numpy as np
    blank = lambda c: dict(steady=[0] * 4, steady_top=[0] * 4, slid=[], silent=[0] * 5, jerk=[0] * 3, snaps=[0, 0], let=[0, 0], lets=[], onto=[0, 0, 0], ways=[], off=[], quick=[0.0] * 16 + [0], curve=[], soon=[], chase=[0.0] * 4 + [0], along=[], held_for=[], beats=[], zaps=[0] * 7, zapped=[], drawn=[], blind=[0, 0, 0.0], blinds=[], launch=[0, 0, 0], bullet=[0, 0], heights=[], astray=[], ahead=[0] * 5, aheads=[], first=[0, 0.0, 0, 0.0, 0], firstline=[0, 0.0, 0, 0.0, 0], firsts=[], reacts=[], rail=[0, 0], shots=[], stick=[0, 0, 0.0, 0, 0, 0.0], stick_top=[0, 0, 0.0, 0, 0, 0.0], stick_met=0, held=[], own=False, client=c)
    out = {}

    class See:
        CENTER_Z, HALF_W = M.CENTER_Z, M.HALF_W
        visible = staticmethod(lambda _, a, q: ask.visible((float(a[0]), float(a[1]), float(a[2])), (float(q[0]), float(q[1]), float(q[2]))))
    pings, shots, beams, tracks, fired = A.player_pings(d), {}, {}, {}, {}
    guns = {d.consts.get('WP_' + k, n): k for k, n in (('RG', 7), ('RL', 5), ('GL', 4), ('PG', 8), ('SG', 3))}
    for t, k, w in d.ent_fires if ask else ():
        if w in guns and w != d.consts.get('WP_RG', 7) and t in d.pov_index:
            fired.setdefault(k, []).append((d.pov_index[t], guns[w]))
    for r in integrity.rails_of(d):
        shots.setdefault(int(r['shooter']), []).append((int(r['t']), r['end']))
    seen_by, dropped = views(d, M), {}
    for c, v, exact in seen_by:
        track = integrity.path(scene, v)
        tracks[c] = track, exact
        beams[c] = track[3] & (track[4] == d.consts.get('WP_LG', 6))
        seen_at, body, own = {}, np.array([0.0, 0.0, M.CENTER_Z]), int(np.flatnonzero(d.pov['client'] == c)[-1]) if exact else 0

        def delay(key):
            """How many ms ago the enemies were where this player sees them."""
            return int(proof(scene).steady(c, own) if exact else late_by((pings.get(key.partition(':')[2]) or (None,))[0]) - SHOWN)

        def as_seen(measure):
            """measure(the match as this player saw it, how close they were to everybody) for everybody who had this slot, each with their own delay."""
            got = {}
            for key in split(d, c, [(int(t),) for t in scene.t[::40]], A):
                n = delay(key)
                if n not in seen_at:
                    s = integrity.Seen(scene, n)
                    seen_at[n] = s, integrity.nearest(s, c, *track[:3], body)
                if (n, measure) not in got:
                    got[n, measure] = split(d, c, measure(*seen_at[n]), A)
                if got[n, measure].get(key):
                    yield key, got[n, measure][key]
        for key, rows in split(d, c, integrity.snaps(scene, v, track, shots.get(c, ()), hitter(scene)), A).items():
            o = out.setdefault(key, blank(c))
            o['snaps'] = [o['snaps'][0] + sum(x[1] for x in rows), o['snaps'][1] + len(rows)]
            o['off'] = (o['off'] + [(t, e, far, c, exact, 'SNAP') for t, jumped, e, far in rows if jumped])[:12]
        close = integrity.nearest(scene, c, *track[:3], body) if ask else None
        for key, rows in split(d, c, integrity.windows(scene, v, bsp, See, track, close), A).items() if ask else ():      # who could be seen is only known with the map
            slides(out.setdefault(key, blank(c)), rows, c, exact)
        for key, rows in as_seen(lambda seen, near_: integrity.let_go(seen, v, track, near_, lambda a, b: See.visible(None, a, b), M)) if ask else ():
            o = out.setdefault(key, blank(c))
            o['let'] = [o['let'][0] + sum(x[1] for x in rows), o['let'][1] + len(rows)]
            o['lets'] = (o['lets'] + [(t, e, c, exact) for t, stopped, e in rows if stopped])[:8]
        for key, rows in as_seen(lambda seen, near_: integrity.locks(seen, v, track, body, lambda e, i: seen.pos[e][i][0] == seen.pos[e][i][0] and See.visible(None, track[2][i], seen.pos[e][i]))) if ask else ():
            o = out.setdefault(key, blank(c))
            o['onto'] = [a + b for a, b in zip(o['onto'], (sum(x[3] for x in rows), len(rows), sum(x[5] for x in rows)))]
            o['ways'] = sorted(o['ways'] + [(x[1], x[0], x[2], x[4], c, exact) for x in rows if x[3]])[:8]
        for key, rows in as_seen(lambda seen, _: stick(seen, v, bsp, See)) if ask else ():
            if exact or len(rows) >= 40:
                aims(out.setdefault(key, blank(c)), rows, c, exact)
        if ask:
            lines, strike = [(d.pov_index[t], end) for t, end in shots.get(c, ()) if t in d.pov_index], hitter(scene)
            for key, hits in as_seen(lambda seen, _: integrity.firsts(seen, v, track, lines, lambda a, b: See.visible(None, a, b), lambda i, end: strike(i, c, v, end), exact, dropped)):
                o = out.setdefault(key, blank(c))
                for x in hits:
                    a, b = detect.first_usual(x[5])
                    w = 'first' if x[4] else 'firstline'
                    o[w] = [o[w][0] + (x[2] <= detect.FIRST[0]), round(o[w][1] + a, 4), o[w][2] + (x[2] <= detect.FIRST[1]), round(o[w][3] + b, 4), o[w][4] + 1]
                o['firsts'] = sorted(o['firsts'] + [(x[2], x[0], x[1], x[3], c, exact) for x in hits if x[4] and x[2] <= detect.FIRST[1]])[:12]
                o['reacts'] = (o['reacts'] + [x[2] for x in hits if x[4] and x[5] >= 3])[:80]
            mine = [(d.pov_index[t], 'RG') for t, _ in shots.get(c, ()) if t in d.pov_index]
            mine += [(int(i), guns[int(track[4][i])]) for i in np.flatnonzero(track[3][1:] & ~track[3][:-1]) + 1 if int(track[4][i]) in guns] if exact else fired.get(c, [])
            for key, rows in split(d, c, integrity.blind(scene, v, track, mine, lambda e, i: See.visible(None, track[2][i], scene.pos[e][i]), exact), A).items():
                o = out.setdefault(key, blank(c))
                o['blind'] = [o['blind'][0] + sum(x[2] for x in rows), o['blind'][1] + len(rows), round(o['blind'][2] + sum(x[3] for x in rows), 3)]
                o['blinds'] = sorted(o['blinds'] + [(x[3], x[0], x[4], x[1], c, exact) for x in rows if x[2]])[:8]
            follows(out, scene, v, ask, track, d, exact, blank, A, M)
            soon(out, integrity.answers(scene, v, bsp, See, track, close), d, c, exact, blank, A, pings)
        gone = integrity.launches(scene, c, track, d.missiles) if getattr(d, 'missiles', None) else []
        for key, rows in split(d, c, gone, A).items():
            o = out.setdefault(key, blank(c))
            o['launch'] = [a + b for a, b in zip(o['launch'], (len(rows), sum(x[2] > integrity.ASTRAY for x in rows), sum(x[2] > integrity.FAR_ASTRAY for x in rows)))]
            for t, gun, far, i, at, way in sorted((x for x in rows if x[2] > integrity.ASTRAY), key=lambda x: -x[2])[:8]:
                e = integrity.nearest_to(scene, c, i, at, way)
                o['astray'].append((t, e, far, c, exact, guns[gun]))
                if e is not None and len(o['drawn']) < 8:
                    end = at + way * max(.2, float(np.linalg.norm(scene.pos[e][i] - at) / np.linalg.norm(way)))
                    o['drawn'].append([t, int(e), c, integrity.picture(scene, track, exact, e, t - 1500, t + 1500, [(t, end, far, guns[gun])])])
        for key, rows in split(d, c, integrity.ahead(scene, c, gone, lambda e, i: See.visible(None, track[2][i], scene.pos[e][i])) if ask else [], A).items():
            o = out.setdefault(key, blank(c))
            o['ahead'] = [a + b for a, b in zip(o['ahead'], (len(rows), *(sum(x[3][j] < integrity.AHEAD for x in rows) for j in range(integrity.AHEAD_OF))))]
            o['aheads'] = (o['aheads'] + [(x[3], x[0], x[2], guns[x[1]], c, exact) for x in rows if min(x[3]) < integrity.AHEAD])[:40]
        for key, rows in split(d, c, integrity.bursts(scene, track), A).items():
            o = out.setdefault(key, blank(c))
            o['jerk'] = [o['jerk'][0] + sum(x[2] for x in rows), o['jerk'][1] + sum(x[3] for x in rows), o['jerk'][2] + len(rows)]
            if len(o['beats']) < 4:                                # a few of the length they have most often, to watch
                most = max(range(5, integrity.LONGEST), key=lambda n: sum(round((x[1] - x[0]) / 25) in (n, n + 1) for x in rows))
                o['beats'] += [(x[0], x[1], c, exact) for x in rows if round((x[1] - x[0]) / 25) in (most, most + 1)][:4]
            o['held_for'] = [a + b for a, b in zip(o['held_for'] or [0] * 99, integrity.lengths(rows))]
            o['off'] = (o['off'] + [(x[0], None, x[4], c, exact, 'HOLD') for x in rows if x[2] or x[3]])[:12]

    for (c, sid), q in landed(scene, M, folder).items():
        o = out.setdefault(A.player_key(sid, d.name_at(c, q['at'][0][0] if q['at'] else d.t0 + 1000)), blank(c))
        o['silent'] = [a + b for a, b in zip(o['silent'], q['rail'] + q['beam'])]
        o['heights'] = (o['heights'] + [(*x, c, any(y[0] == c and y[2] for y in seen_by)) for x in q['heights']])[:250]
        o['bullet'] = [a + b for a, b in zip(o['bullet'], q['bullet'])]
        o['zaps'][4:] = [o['zaps'][4] + apart(x[0] for x in q['at'] if x[5] == 'RG' and x[2] >= integrity.FAR_OFF), o['zaps'][5] + q['rail'][1], o['zaps'][6] + apart(x[0] for x in q['at'] if x[5] in ('RG', 'RN'))]
        if c in beams and q['zaps']:
            looked, best = integrity.streak(scene, beams[c], q['zaps'])
            wide, exact = integrity.beside_them(scene, q['zaps']), any(x[0] == c and x[2] for x in seen_by)
            o['zaps'] = [a + b for a, b in zip(o['zaps'], (sum(x[0] >= integrity.FULL for x in best), looked, apart(x[1] for x in wide if x[0] >= 8), len(q['zaps'])))] + o['zaps'][4:]
            o['zapped'] = (o['zapped'] + [('beside', x[1], x[2], x[3], x[0], x[4], c, exact) for x in wide if x[0] >= 8] + [('zaps', x[1], x[2], x[3], x[0], 0, c, exact) for x in best if x[0] >= integrity.FULL])[:6]
        o['off'] = (o['off'] + q['at'])[:12]
        for a, b, e in [(x[0], x[0], x[1]) for x in q['at'] if x[5] == 'RG' or x[5] == 'RN' and o['zaps'][6] >= 3] + [x[1:4] for x in o['zapped']]:
            if c in tracks and len(o['drawn']) < 8:
                rows = integrity.picture(scene, tracks[c][0], tracks[c][1], e, a - 1500, b + 1500, [(t, end, far, gun) for t, who, end, far, gun in q['ends'] if who == e and a - 1500 <= t <= b + 1500])
                o['drawn'].append([int(a), int(e), c, rows])
    for (c, sid), q in rails(scene, M).items():
        o = out.setdefault(A.player_key(sid, d.name_at(c, q['at'][0][0] if q['at'] else d.t0 + 1000)), blank(c))
        o['rail'], o['shots'] = [o['rail'][0] + q['k'], o['rail'][1] + q['n']], o['shots'] + q['at']
    return {k: o for k, o in out.items() if o['rail'][1] or o['stick'][1] or o['stick'][4] or o['steady'][0] or o['quick'][1] or o['chase'][1] or o['jerk'][2] or o['snaps'][1] or o['let'][1] or o['onto'][1] or o['silent'][1] or o['silent'][4] or o['blind'][1] or o['launch'][0] or o['bullet'][0] or o['first'][4] or o['heights']}


def apart(times, ms=5000):
    """How many of these are at least five seconds from the one counted before: two in one fight can have one cause, such as a moment of lag."""
    n, last = 0, -math.inf
    for t in sorted(times):
        if t - last >= ms:
            n, last = n + 1, t
    return n


def hitter(scene):
    """What is known about each shot (Hit), asked for once."""
    if not hasattr(scene, 'hits'):
        scene.hits = {}

    def hit(i, c, v, end):
        k = i, c, tuple(round(float(x)) for x in end)
        if k not in scene.hits:
            scene.hits[k] = struck(scene, i, c, v.eye(i), end)
        return scene.hits[k]
    return hit


def landed(scene, M, folder):
    """integrity.silent for this demo, worked out only once."""
    if not hasattr(scene, 'landed'):
        def where(r, c, i, e):
            ms = min(LAG_CAP, proof(scene).lag(c, i))
            return muzzle(r), r['end'], [then(scene, e, i, max(0, x)) for x in (ms, ms + integrity.HEIGHT_MS, ms - integrity.HEIGHT_MS)]
        scene.landed = integrity.silent(scene, M, folder, hitter(scene), proof(scene).top, where)
    return scene.landed


def fits(d, bsp, scene=None, folder=None, M=None):
    """Is this the version of the map the demo was played on: 'fits', 'other' or 'unknown'? Workshop maps get updated, and then walls stand elsewhere: everybody in an older
    demo seems to aim at enemies behind walls. Every rail shot leaves its line in the demo, and no line goes through a wall. In 477 demos at most 5 in 100 did (they begin at
    the gun, which can stick in a wall); where the map had changed, 28 to 48 in 100. The same for lightning gun hits, from the eyes of who fired to where they hit: 3 in 100 at
    most in 419 demos, 12 to 46 where it had changed. Without enough such lines nobody knows, and then nobody may be blamed for seeing through walls."""
    import numpy as np

    def blocked(lines):
        n = through = 0
        for a, b in lines:
            a, b = np.array(a, float), np.array(b, float)
            long_ = float(np.linalg.norm(b - a))
            if long_ >= 100:
                n, through = n + 1, through + bool(bsp.blocked(a, b - (b - a) * 12 / long_))
        return n, through
    beams = []
    if scene is not None:
        for (c, _), q in landed(scene, M, folder).items():
            for t, _, end, _, gun in [x for x in q['ends'] if x[4] == 'LG'][::3]:
                beams.append((scene.pos[c][d.pov_index[t]] + np.array([0.0, 0.0, 26.0]), end))
    (n, bad), (m, wrong) = blocked((r['start'], r['end']) for r in integrity.rails_of(d)), blocked(beams)
    if bad >= 4 and bad >= 0.12 * n or wrong >= 4 and wrong >= 0.08 * m:
        return 'other'
    return 'fits' if n >= 10 or m >= 20 else 'unknown'


def again(path, extractor, analyzer, reports, events):
    """Only what is new, for a demo that was looked at before that existed."""
    sys.path[:0] = [] if analyzer in sys.path else [analyzer]
    import qla_aim as M
    import qla_analyze as A
    import run_analyzer as RA
    tmp = tempfile.mkdtemp(prefix='qlcs_t_')
    try:
        local, info = reader.read(path, extractor, tmp)
        if reader.judged(info):                                       # an older version may have looked at it all the same
            raise reader.Unreadable(reader.judged(info))
        d = A.Demo(tmp, local)
        if d.gametype_id == RACE:
            return [], {}, False, None, False
        d.missiles = reader.missiles(local, extractor, tmp)
        bsp = RA.get_map(d.map, (), reports) if reports else None
        scene = Scene(d)
        other_map = bsp is not None and fits(d, bsp, scene, tmp, M).replace('fits', '')
        bsp = None if other_map == 'other' else bsp
        return corners(d, {int(x) for x in d.pov['client']}, events, M), closer(d, scene, Quick(d, bsp, M) if bsp is not None else None, bsp, M, A, tmp), other_map, reader.team_size(d), d.missiles is None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def look(path, extractor, analyzer, reports, events, short=False):
    return again(path, extractor, analyzer, reports, events) if short else one(path, extractor, analyzer, reports, events)


def one(path, extractor, analyzer, reports='', events=()):
    """(who recorded the demo, {player: what these checks found})"""
    sys.path[:0] = [] if analyzer in sys.path else [analyzer]
    import qla_aim as M
    import qla_analyze as A
    import run_analyzer as RA
    tmp = tempfile.mkdtemp(prefix='qlcs_t_')
    try:
        local, info = reader.read(path, extractor, tmp)
        if reader.judged(info):
            raise reader.Unreadable(reader.judged(info))
        d = A.Demo(tmp, local)
        if d.gametype_id == RACE:
            return dict(held=[], rule=RULE), {}
        d.missiles = reader.missiles(local, extractor, tmp)
        out, own = {}, set()
        bsp = RA.get_map(d.map, (), reports) if reports else None          # the copy the analyzer already keeps
        scene = Scene(d)
        other_map = bsp is not None and fits(d, bsp, scene, tmp, M).replace('fits', '')
        bsp = None if other_map == 'other' else bsp
        blank = lambda c: dict(k=0, n=0, best=[], client=c, near=[[0.0] * 4 + [0], [0.0] * 4 + [0]], hot=[], own=False, rail=[0, 0], shots=[], stick=[0, 0, 0.0, 0, 0, 0.0],
                               stick_top=[0, 0, 0.0, 0, 0, 0.0], stick_met=0, held=[])
        ask = Quick(d, bsp, M) if bsp is not None else None
        for c in sorted({int(x) for x in d.pov['client']}):
            idx = [i for i in range(d.n) if int(d.pov['client'][i]) == c]
            looks = track(d, c, M)
            turns = shifts(d, c, d.pov['t'][idx])
            for n, (t, who) in enumerate(turns):
                end = turns[n + 1][0] if n + 1 < len(turns) else math.inf
                r = count(looks if len(turns) == 1 else [x if x and t <= x[0] < end else None for x in looks])
                if r['n']:
                    o = out.setdefault(person(d, c, t, A), blank(c))
                    o['k'], o['n'] = o['k'] + r['k'], o['n'] + r['n']
                    o['best'] += [(*x, c) for x in busiest(r['at'])]
            exact = sum(1 for i in idx[::20] if d.full_aim(i, c)) * 20 > 2400
            if exact and bsp is not None:
                own.add(c)
                v = M.PovView(d, c)
                for key, rows in split(d, c, near(d, v, bsp, M, ask), A).items():
                    walls(out.setdefault(key, blank(c)), rows, c, True)
        if bsp is not None:
            seen = {}
            for t, x in d.ents.items():
                for e in x:
                    if e < 64 and e not in own:
                        seen[e] = seen.get(e, 0) + 1
            for e, times in seen.items():
                if times < 400:
                    continue
                v = other(d, e, M)
                for key, rows in split(d, e, near(d, v, bsp, M, ask), A).items():
                    if len(rows) >= 60:
                        walls(out.setdefault(key, blank(e)), rows, e, False)
        for key, q in closer(d, scene, ask, bsp, M, A, tmp).items():
            o = out.setdefault(key, blank(q['client']))
            o.update({k: x for k, x in q.items() if k not in ('client', 'own') or k == 'own' and x})
        by, name = {}, {}
        for i in range(0, d.n, 20):                                   # whose own view is it, when nobody else is being watched
            if not int(d.pov['pm_flags'][i]) & FOLLOWING:
                c = int(d.pov['client'][i])
                by[c] = by.get(c, 0) + 1
        if by:
            c = max(by, key=by.get)
            t = next(int(d.pov['t'][i]) for i in range(0, d.n, 20) if int(d.pov['client'][i]) == c and not int(d.pov['pm_flags'][i]) & FOLLOWING)
            name = dict(key=A.player_key(d.steam_at(c, t), d.name_at(c, t)), name=d.name_at(c, t))
        name.update(held=corners(d, own, events, M), rule=RULE, teams=reader.team_size(d), **(dict(other_map=other_map) if other_map else {}), **(dict(unshot=True) if d.missiles is None else {}))
        short = lambda v: dict({k: [round(x, 2) for x in v[k]] for k in ('stick', 'stick_top')}, near=[[round(x, 2) for x in y] for y in v['near']])
        return name, {k: dict(v, **short(v)) for k, v in out.items() if v['n'] or v['near'][0][1] or v['near'][1][1] or v['rail'][1] or v['stick'][1] or v['stick'][4] or v.get('steady', [0])[0] or v.get('quick', [0] * 5)[1] or v.get('chase', [0] * 5)[1] or v.get('silent', [0] * 5)[4] or v.get('silent', [0] * 5)[1] or v.get('launch', [0])[0] or v.get('blind', [0] * 3)[1] or v.get('heights')}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


STORE = 'studio_triggers.jsonl'


EMPTY = dict(k=0, n=0, best=[], near=[[0.0] * 4 + [0], [0.0] * 4 + [0]], hot=[], own=False, rail=[0, 0], shots=[], stick=[0, 0, 0.0, 0, 0, 0.0], stick_top=[0, 0, 0.0, 0, 0, 0.0], stick_met=0, held=[])


CLOSER = ('steady', 'steady_top', 'slid', 'silent', 'jerk', 'snaps', 'let', 'lets', 'onto', 'ways', 'off', 'quick', 'curve', 'soon', 'chase', 'along', 'held_for', 'beats', 'zaps', 'zapped', 'drawn',
          'blind', 'blinds', 'launch', 'bullet', 'heights', 'astray', 'ahead', 'aheads', 'first', 'firstline', 'firsts', 'reacts')      # what closer() finds


def load(reports):
    """({demo slug: {player key: what was found}}, {demo slug: who recorded it}) for the demos measured so far."""
    out, by = {}, {}
    try:
        with open(os.path.join(reports, STORE), encoding='utf-8') as f:
            for line in f:
                try:
                    x = json.loads(line)
                    if x['v'] == VERSION and 'players' in x:
                        out[x['slug']], by[x['slug']] = x['players'], x.get('by') or {}
                    elif x['v'] == VERSION and x['slug'] in by:
                        by[x['slug']].update(held=x['held'], rule=x['rule'], other_map=x.get('other_map'), teams=x.get('teams'), unshot=x.get('unshot'))
                        for v in out[x['slug']].values() if 'more' in x else ():      # whatever the look before said about these goes, also for somebody the new one has nothing about
                            for a in CLOSER:
                                v.pop(a, None)
                            v.update(rail=[0, 0], shots=[], stick=[0, 0, 0.0, 0, 0, 0.0], stick_top=[0, 0, 0.0, 0, 0, 0.0], stick_met=0, held=[])
                        for k, v in (x.get('more') or {}).items():
                            out[x['slug']].setdefault(k, dict(EMPTY, client=v['client'])).update({a: b for a, b in v.items() if a not in ('client', 'own') or a == 'own' and b})
                except (ValueError, KeyError, TypeError):
                    continue                              # a line that was cut off
    except OSError:
        pass
    return out, by


def read(reports):
    return load(reports)[0]


def walls(o, rows, c, exact):
    """Adds one player's looks at hidden enemies to their totals, apart for somebody else's recording and for their own: (near the real spots,
    near the others, the same two for the encounter that matters most, how many encounters), then the first four again for each of detect.WIDTHS."""
    was, new = o['near'][int(exact)], []
    for i, (_, usual, _, _) in enumerate(detect.near_sets(int(exact))):
        if len(rows[0]) < 4 + 2 * i:
            break
        now = was[5 + 4 * (i - 1):9 + 4 * (i - 1)] if i else was[:4]
        now = now if len(now) == 4 else [0.0] * 4
        total = lambda r, j=2 + 2 * i: (sum(x[j] for x in r), sum(x[j + 1] for x in r))
        a, b = total(rows)
        n, top = encounters(rows, total, lambda s: detect.near_z(*s, usual))
        whole = (now[0] + a, now[1] + b)
        best = min((x for x in (now[2:4], top) if x), key=lambda t: detect.near_z(whole[0] - t[0], whole[1] - t[1], usual))
        new += [*whole, *best] + ([was[4] + n] if not i else [])
    o['near'][int(exact)] = new
    o['hot'], o['own'] = o['hot'] + [(*x, c, exact) for x in stretches(rows)], o['own'] or exact


def held(rows, span=4000, most=3):
    """The seconds in which the aim stayed on one moving enemy best: [(from, to, enemy, looks on them)]."""
    by, cand, out = {}, [], []
    for t, e, on, *_ in rows:
        by.setdefault(e, []).append((t, on))
    for e, x in by.items():
        j = 0
        for i in range(len(x)):
            while x[i][0] - x[j][0] > span:
                j += 1
            on = [t for t, y in x[j:i + 1] if y]
            if len(on) >= 12:                                    # 0.6 seconds or more
                cand.append((2 * len(on) - (i + 1 - j), on[0], on[-1], e, len(on)))
    for _, a, b, e, k in sorted(cand, reverse=True):
        if len(out) < most and all(b < p - 2000 or a > q + 2000 for p, q, _, _ in out):
            out.append((a, b, e, k))
    return out


def aims(o, rows, c, exact):
    """Adds one player's rows to their totals: on them, looks, and how many would be usual, while firing and while not.
    stick_top: the same for the one encounter that added most."""
    total = lambda r: (sum(x[2] for x in r), len(r), sum(usual(*x[3:6]) for x in r))
    for i, r in ((0, [x for x in rows if x[3]]), (3, [x for x in rows if not x[3]])):
        score = lambda s: detect.stick_z(([0, 0, 0] if i else []) + list(s) + ([] if i else [0, 0, 0]))
        a, (n, top) = total(r), encounters(r, total, score)
        o['stick'][i:i + 3] = [x + y for x, y in zip(o['stick'][i:i + 3], a)]
        o['stick_met'] += n
        o['stick_top'][i:i + 3] = min((x for x in (o['stick_top'][i:i + 3], top) if x), key=lambda t: score([x - y for x, y in zip(o['stick'][i:i + 3], t)]))
    o['held'], o['own'] = o['held'] + [(*x, c, exact) for x in held(rows)], o['own'] or exact


def usual(fire, gun, far):
    t = STICK[0 if fire else 1]
    return t.get(gun, t[0])[far]


WALLS = ('wall', 'wallx', 'preaim', 'wallshot')


def wall_events(r):
    """What the analyzer found about hidden enemies: [(kind, client, enemy, time, from, to)]."""
    out = []
    for p in r.get('players') or []:
        for e in p.get('events') or []:
            if e.get('type') in WALLS and e.get('t') is not None and e.get('client', p.get('client')) is not None:
                out.append((e['type'], e.get('client', p.get('client')), e.get('target'), e['t'], e.get('t0') or e['t'], e.get('t1') or e['t']))
    return out


def main(analyzer, extractor, folder, reports, workers):
    import helpers
    (done, by), todo, only, rest = load(reports), [], None, []
    if os.environ.get('QLCS_ONLY'):                          # one portion of a big folder
        with open(os.environ['QLCS_ONLY'], encoding='utf-8') as f:
            only = {os.path.normcase(x) for x in json.load(f)}
    data = os.path.join(reports, 'data')
    for f in sorted(os.listdir(data)) if os.path.isdir(data) else []:
        old = f[:-5] in done and by[f[:-5]].get('rule') != RULE
        if f.endswith('.json') and (f[:-5] not in done or old):
            try:
                with open(os.path.join(data, f), encoding='utf-8') as h:
                    r = json.load(h)
            except (OSError, ValueError):
                continue
            p, seen = os.path.join(folder, (r.get('file') or '').replace('\\', os.sep)), wall_events(r)
            if r.get('file') and os.path.isfile(p) and (old or only is None or os.path.normcase(os.path.relpath(p, folder)) in only):
                item = (r.get('slug') or f[:-5], r['file']), (p, extractor, analyzer, reports, seen, bool(old))
                rest.append((r.get('date') or '', item)) if old else todo.append(item)
    rest.sort(key=lambda x: x[0], reverse=True)
    todo += [x[1] for x in rest[:None if only is None else LATER]]
    if not todo:
        return
    print('A closer look at %d demos' % len(todo), flush=True)
    if not reader.reads_missiles(extractor):
        print('Rockets and plasma are not checked: qla_shots could not start. Security software may have blocked it.', flush=True)
    t, n = time.time(), 0
    with open(os.path.join(reports, STORE), 'a', encoding='utf-8') as out:
        def got(key, x):
            nonlocal n
            n += 1
            try:
                found = x.result()
                out.write(json.dumps(dict(slug=key[0], v=VERSION, **(dict(held=found[0], more=found[1], rule=RULE, teams=found[3], **(dict(other_map=found[2]) if found[2] else {}), **(dict(unshot=True) if found[4] else {})) if isinstance(found[0], list) else dict(by=found[0], players=found[1]))), separators=(',', ':')) + '\n')
                out.flush()
                print('[%d/%d] closer look %s' % (n, len(todo), key[0]), flush=True)
            except Exception as ex:
                print('[%d/%d] FAILED %s: %s' % (n, len(todo), key[1], reader.reason(ex)), flush=True)
        helpers.run(look, todo, workers, got)
    print('Closer look done in %.0f s.' % (time.time() - t), flush=True)


if __name__ == '__main__':
    import scan_worker  # noqa: F401  (switches on Windows' efficiency mode when that is asked for)
    main(*sys.argv[1:5], int(sys.argv[5]))
