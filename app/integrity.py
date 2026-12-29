"""Questions about how the aim itself moves, for everybody a demo shows. This only measures; detect.py decides what is unusual.

silent: did the shot leave where the player was looking? The server writes the exact line of every rail shot into the demo, and the point where every
lightning gun hit landed. Lag does not matter: the line is compared with the whole path the crosshair took from 250 ms before to 150 ms after, so a shot
that reached the server late still lies on it. "Silent aim" turns the shot toward an enemy without showing it on the screen, or for a blink that no hand
can do: away and straight back.

steady: while an enemy flies across the view, how much does the crosshair wander about its place on that enemy? A hand follows with corrections, and the
faster the enemy the larger they get. A program that locks on keeps its place at any speed, also when it is made to wander a little on purpose.

quick: when the enemy moves differently, how soon does the crosshair answer? What people see reaches their hand after about 200 ms. A program answers at once,
and neither smoothing nor wandering on purpose changes that. A program that watches the screen instead of the game does the same."""
import csv
import math
import os

BEFORE, AFTER = 10, 6            # snapshots of 25 ms around the shot in which the crosshair may have pointed there
OFF = 3.0                        # degrees beside the whole path. In 217 demos with 31,136 rail hits, not one was this far off
TRIP = 4.0                       # a blink: this far away and back within one or two snapshots
BULLET_OFF = 5.0                 # machine guns spread their bullets a little: 28 of 22,178 real hits were more than this beside, never in more than two different seconds of a match
NEAR_OFF = 1.5                   # a silent aimbot that only helps close to the crosshair: in 499 demos 19 of 61,028 confirmed rail hits were more than this beside, never three by one player in a match
FAR_OFF = 12.0                   # degrees beside: in 499 demos with 61,028 confirmed rail hits not one, and one more than 3 degrees. Two that seemed to be 5.5 and 6.5 beside were no hits
CLOSE = 150                      # too close to measure an angle: the ends of the line are whole units
HOLDING = (2, 6, 8, 14)          # machine gun, lightning gun, plasma gun, heavy machine gun
BEAM = 800                       # the lightning gun reaches 768; a little more for the size of the player
WINDOW, FAST = 20, 20.0          # half a second in which the enemy crosses the view with at least this many degrees a second
BACK = 9                         # what is seen on the screen is up to this many snapshots old
CONE = 10.0                      # an enemy counts while this close to the crosshair


def turn(a, b):
    return (a - b + 180.0) % 360.0 - 180.0


def apart(a, b):
    return math.hypot(turn(a[0], b[0]) * math.cos(math.radians((a[1] + b[1]) / 2)), a[1] - b[1])


def blinks(views):
    """Which of these views went somewhere else and straight back, while the aim before and after was nearly at rest compared with that jump."""
    out = set()
    for n in (1, 2):
        for k in range(2, len(views) - n - 1):
            part = views[k - 2:k + n + 2]
            if any(x is None for x in part):
                continue
            a, b, there = part[1], part[-2], part[2:-2]
            far = min(min(apart(x, a), apart(x, b)) for x in there)
            if far > TRIP and max(apart(a, b), apart(part[0], a), apart(b, part[-1])) < 0.25 * far:
                out |= set(range(k, k + n))
    return out


def beside(views, end):
    """(degrees sideways, degrees) between a line to this point and the nearest place on the path of these views. The eye moves along."""
    import numpy as np
    best, u = (180.0, 180.0), np.linspace(0, 1, 21)
    for a, b in zip(views, views[1:]):
        w = end - (a[2] + u[:, None] * (b[2] - a[2]))
        yaw, pitch = np.degrees(np.arctan2(w[:, 1], w[:, 0])), -np.degrees(np.arctan2(w[:, 2], np.hypot(w[:, 0], w[:, 1])))
        side = np.abs((yaw - a[0] - u * turn(b[0], a[0]) + 180.0) % 360.0 - 180.0) * np.cos(np.radians(pitch))
        whole = np.hypot(side, pitch - a[1] - u * (b[1] - a[1]))
        i = int(whole.argmin())
        if whole[i] < best[1]:
            best = (float(side[i]), float(whole[i]))
    return best


def off_path(v, i, end, exact):
    """How far beside everything the player looked at this shot went, in degrees, and whether the aim blinked there. None when that cannot be judged."""
    import numpy as np
    look = lambda j: (*map(float, v.angles(j)), np.array([float(x) for x in v.eye(j)])) if 0 <= j < v.n and v.ok(j) else None
    views = [look(j) for j in range(i - BEFORE, i + AFTER + 1)]
    if any(views[BEFORE - j] is None for j in range(4)) or np.linalg.norm(end - views[BEFORE][2]) < CLOSE:
        return None
    skip = {k for k in blinks(views) if BEFORE - 2 <= k <= BEFORE + 2}
    if not skip and beside(views[BEFORE - 1:BEFORE + 1], end)[1] < 1.5:
        return 0.0, False
    side, whole = beside([x for k, x in enumerate(views) if x is not None and k not in skip], end)
    return (whole if exact else side), bool(skip)                       # seen by others the height of the eye is not known: they may be crouching


def rails_of(d):
    """Every rail shot of a demo once, in order. The same record twice, in one picture or sent again within a second (the gun takes 1.5), is one shot. Two different ones by one player
    in one picture cannot both be right: they stay one shot, marked as torn, about which nothing is known."""
    if not hasattr(d, 'rails_once'):
        alike = lambda a, b: all(abs(float(x) - float(y)) < 1 for k in ('start', 'end') if a.get(k) is not None and b.get(k) is not None for x, y in zip(a[k], b[k]))
        out, last = [], {}
        for r in sorted(getattr(d, 'rails', None) or (), key=lambda r: int(r['t'])):
            c, t = int(r['shooter']) % 64, int(r['t'])
            n = last.get(c)
            if n is not None and t - int(out[n]['t']) < 1000 and alike(r, out[n]):
                continue
            if n is not None and t == int(out[n]['t']):
                out[n] = dict(out[n], torn=True)
                continue
            last[c] = len(out)
            out.append(r)
        d.rails_once = out
    return d.rails_once


def height(s, e, i, start, end, places, low=None):
    """How high on the enemy a rail went through, in units from their middle, or None when they were not standing or walking on level ground, when it is not known that they stood, or
    when a few ms more or less would change it by more than HEIGHT_SURE: on a slope the line is higher or lower where they were a moment earlier. A player is 56 high. start: where
    the shot really began. places: where the enemy was when it was aimed at, first the best guess, then the earliest and the latest it can have been. low(enemy, snapshot): how far
    above that middle they reach, 32 when standing."""
    import numpy as np
    q = s.pos[e][max(0, i - 5):i + 1]
    q = q[:-1] if len(q) > 1 and not np.isfinite(q[-1]).all() else q      # this shot killed them, so they are gone already
    if any(p is None for p in places) or not np.isfinite(q).all() or np.ptp(q[:, 2]) > 1.5 or low is not None and any(low(e, j) != 32 for j in range(max(0, i - 5), max(0, i - 5) + len(q))):
        return None
    a, w = np.asarray(start, float), np.asarray(end, float) - np.asarray(start, float)
    flat = float(w[:2] @ w[:2])
    if flat < 1 or float(np.linalg.norm(places[0] - a)) < 150:
        return None
    z = [float(a[2] + (p - a)[:2] @ w[:2] / flat * w[2] - p[2]) for p in places]
    return z[0] if max(z) - min(z) <= HEIGHT_SURE else None


HEIGHT_SURE, HEIGHT_MS = 1.0, 15      # units; how many ms earlier or later the enemy may have been where they were aimed at


def silent(s, M, folder, struck, low=None, where=None):
    """{(client, who held the slot): dict(rail=[off, hits], miss=[off, misses], beam=[bursts off, hits off, hits], at=[(time, enemy, degrees, client, exact, weapon)],
    zaps=[(snapshot, enemy, degrees beside everywhere they looked)] of the lightning gun)}.
    struck(i, client, view, end): what a shot hit (triggers.Hit). where(rail, client, snapshot, enemy): where it began, and the places of that enemy that height() needs. A shot of
    which nobody knows whether it hit counts neither way."""
    import numpy as np
    d, views, out, had = s.d, {}, {}, set()

    def view(c, exact):
        if (c, exact) not in views:
            views[c, exact] = M.PovView(d, c) if exact else getattr(d, 'others', {}).get(c) or M.EntView(d, c)
        return views[c, exact]
    new = lambda: dict(rail=[0, 0], miss=[0, 0], beam=[0, 0, 0], bullet=[0, 0], at=[], zaps=[], ends=[], heights=[])
    for r in rails_of(d):
        c, i = int(r['shooter']), d.pov_index.get(int(r['t']))
        if i is None or i < 4 or c not in s.pos or not s.same(c, i - 3, i) or (c, i) in had:
            continue
        had.add((c, i))
        exact = bool(d.full_aim(i, c))
        v = view(c, exact)
        x = off_path(v, i, r['end'], exact)
        y = struck(i, c, v, r['end']) if x is not None else None      # without a path nobody knows where they stood either: the demo may not show them in this very snapshot
        if y is None or y.hit is None:
            continue
        e, o = y.enemy, out.setdefault((c, d.owner(c, int(r['t']))), new())
        z = height(s, e, i, *where(r, c, i, e), low) if y.sure and where else None
        if z is not None:
            o['heights'].append((round(z, 1), int(r['t']), int(e), 'RG'))
        o['rail' if y.hit else 'miss'][1] += 1
        if x[0] > OFF:
            o['rail' if y.hit else 'miss'][0] += 1
        if x[0] > NEAR_OFF:
            if y.hit:
                o['at'].append((int(r['t']), e, round(x[0], 1), c, exact, 'RG' if x[0] > OFF else 'RN'))
                o['ends'].append((int(r['t']), e, np.array([float(z) for z in r['end']]), float(x[0]), 'RG'))
    gun, hit, bit, last = d.consts.get('WP_LG', 6), d.consts.get('EV_MissileHit', 47), 1 << d.consts.get('EF_FIRING', 8), {}
    try:
        f = open(os.path.join(folder, 'events.csv'), encoding='utf-8', errors='replace', newline='')
    except OSError:
        return out
    with f:
        flesh = d.consts.get('EV_BulletHitFlesh', 45)
        for r in csv.DictReader(f):
            if int(r['event']) & ~0x300 == flesh:                    # machine guns: the shooter is known, and the bullets spread a little
                t, c = int(r['t']), int(r['other'])
                i = d.pov_index.get(t)
                if i is None or i < 4:
                    continue
                me = int(d.pov['client'][i])
                exact = me % 64 == c and bool(d.full_aim(i, me))
                c, end = me if exact else c, np.array([float(r['ox']), float(r['oy']), float(r['oz'])])
                if c not in s.pos or not s.same(c, i - 3, i) or not np.linalg.norm(s.pos[c][i] - end) > 200:
                    continue
                x = off_path(view(c, exact), i, end, exact)
                if x is None:
                    continue
                o = out.setdefault((c, d.owner(c, t)), new())
                o['bullet'][0] += 1
                if x[0] > BULLET_OFF and t - last.get((c, 'mg'), -9999) >= 1000:      # one bad second counts once
                    o['bullet'][1] += 1
                    o['at'].append((t, struck(i, c, view(c, exact), end).enemy, round(x[0], 1), c, exact, 'MG'))
                    last[c, 'mg'] = t
                continue
            if int(r['event']) & ~0x300 != hit or int(r['weapon']) != gun:
                continue
            t, e = int(r['t']), int(r['other'])
            i = d.pov_index.get(t)
            if i is None or i < 4:
                continue
            end, me, fire = np.array([float(r['ox']), float(r['oy']), float(r['oz'])]), int(d.pov['client'][i]), []
            for c, (w, flags) in d.ent_weap.get(t, {}).items():
                if w == gun and flags & bit and c != e:
                    fire.append((c, False))
            if int(d.pov['weapon'][i]) == gun and me % 64 != e and d.full_aim(i, me):
                fire = [x for x in fire if x[0] % 64 != me % 64] + [(me, True)]
            near = [(c, exact) for c, exact in fire if c in s.pos and s.pos[c][i][0] == s.pos[c][i][0] and np.linalg.norm(s.pos[c][i] - end) < BEAM]
            if len(near) != 1 or not s.foe(near[0][0], e)[i] or not s.same(near[0][0], i - 3, i):
                continue                                             # who fired has to be certain
            c, exact = near[0]
            x = off_path(view(c, exact), i, end, exact)
            if x is None:
                continue
            o = out.setdefault((c, d.owner(c, t)), new())
            o['beam'][2] += 1
            o['zaps'].append((i, e, float(x[0])))
            o['ends'].append((t, e, end, float(x[0]), 'LG'))
            if t - last.get((c, 'height'), -9999) >= 500:              # one look every half second: in between the aim hardly had time to change
                q = s.pos[e][max(0, i - 5):i + 1, 2]
                if np.isfinite(q).all() and np.ptp(q) <= 1.5:
                    o['heights'].append((round(float(end[2] - q[-1]), 1), t, e, 'LG'))
                    last[c, 'height'] = t
            if x[0] > OFF:
                o['beam'][1] += 1
                if t - last.get((c, e), -9999) > 1000:
                    o['beam'][0] += 1
                    o['at'].append((t, e, round(x[0], 1), c, exact, 'LG'))
                last[c, e] = t
    return out


ELSEWHEN = tuple(40 * k for k in (-8, -6, -5, -4, -3, 3, 4, 5, 6, 8))      # snapshots: 3 to 8 seconds before and after
ASIDE, ABOVE, WIDE_OPEN, BLIND_FAR = 6.0, 18.0, 30.0, 1500.0               # degrees sideways and up or down, where nobody may be seen, units


def blind(s, v, track, shots, look, exact=False):
    """Shots of rockets, grenades, plasma, rails and shotguns fired while nobody could be seen near the crosshair: rows of (time, weapon, went where a hidden enemy was, how
    often it would have been where the same enemies were at the same other moments, 3 to 8 seconds before and after, that enemy). People shoot into corners a lot, but no more
    often where somebody really is. shots: [(snapshot, weapon)]. look(enemy, snapshot): can they be seen? True, False or None for unknown. exact: the shooter's own demo, which
    leaves out only those who could not be seen."""
    import numpy as np
    (yaw, pitch, eye, *_), up, out, last, known = track, np.array([0.0, 0.0, 4.0]), [], -99, {}

    def visible(e, i):
        """True, False, or None when it is not known, at this very snapshot."""
        if (e, i) not in known:
            x = look(e, i) if np.isfinite(s.pos[e][i]).all() and np.isfinite(eye[i]).all() else None
            known[e, i] = None if x is None else bool(x)
        return known[e, i]

    def side(i, q):
        a, b, far = bearings(q[None], eye[i][None], up)
        return abs(float(turn(float(a[0]), float(yaw[i])))), abs(float(b[0] - pitch[i])), float(far[0])
    for i, gun in sorted(set(shots)):
        if i < -ELSEWHEN[0] or i > s.n - ELSEWHEN[-1] - 1 or i - last < 8 or not np.isfinite(yaw[i]) or not np.isfinite(eye[i]).all() or not s.same(v.c, i - 24, i):
            continue
        last, hidden, seen = i, [], False
        for e, q in s.pos.items():
            if e == v.c or not np.isfinite(q[i]).all() or not s.foe(v.c, e)[i]:
                continue
            a, b, far = side(i, q[i])
            if a < WIDE_OPEN and b < WIDE_OPEN and visible(e, i) is not False:
                seen = True                                           # or nobody knows
                break
            if far < BLIND_FAR and s.same(e, i - 24, i) and all(visible(e, i - k) is False for k in (0, 1, 2, 3, 4, 8, 12, 16, 20, 24)):      # hidden for 600 ms, and known to be
                hidden.append(e)
        if seen or not hidden:
            continue

        def there(e, o):
            q = s.pos[e][i + o]
            if not np.isfinite(q).all() or not s.same(e, min(i, i + o), max(i, i + o)):      # only within the same life
                return None
            a, b, far = side(i, q)
            return a < ASIDE and b < ABOVE and far < BLIND_FAR
        at = {e: {o: x for o in ELSEWHEN for x in [there(e, o)] if x is not None} for e in hidden}
        # Everybody is looked at together, now and at each of the other moments: teammates move together or cover different places, so one by one would be another question.
        # Whoever is missing at too many of these moments counts neither way.
        while at:
            both = [o for o in ELSEWHEN if all(o in x for x in at.values())]
            if len(both) >= 5 and sum(o < 0 for o in both) >= 2 and sum(o > 0 for o in both) >= 2:
                break
            at.pop(min(at, key=lambda e: (len(at[e]), e)))
        if at:
            now = [e for e in at if there(e, 0)]
            out.append((int(s.t[i]), gun, bool(now), round(sum(any(x[o] for x in at.values()) for o in both) / len(both), 3), int(now[-1]) if now else -1))
    return out


FLIES = {4: (650, 750), 5: (900, 1100), 8: (1900, 2100)}      # grenades, rockets, plasma: units a second, for telling them from anything a server changed
THROWN = 0.2                                   # a grenade leaves a little above the crosshair
HANDS, HUNG, LEAP, SWIFT = 25.0, 10.0, 1.6, 0.25          # units: how far from the eyes a shot begins (1 in 1,000 further than 16) how far nobody gets in one snapshot from standing, or in a millisecond at all; the share of a turn that stays open
ASTRAY, FAR_ASTRAY = 3.0, 8.0                  # degrees beside everywhere the player looked: 1 in 2,800 and 1 in 32,000 of 384,000 real rockets, grenades and plasma balls
AHEAD, AHEAD_LEAST, AHEAD_OF = 1.0, 3.0, 4     # degrees from the exact spot, how much of a lead it has to take, and how many snapshots old the enemy may have been for them


def launches(s, c, track, missiles):
    """Did the rockets, grenades and plasma of one player leave where they were looking? Rows of (time, weapon, degrees beside everywhere they looked from 100 ms before to 75 ms
    after, snapshot, where it began, which way). missiles: what reader.missiles() read, a program that moves only the shot and not the view shows here at once, hit or miss.
    Where nobody can say where they looked, the shot is left out: somebody whose connection hangs stands still for some snapshots and is far away in the next, and what happened in
    between is in no demo. And a hand does not turn in a straight line from one snapshot to the next: a quarter of the swiftest turn around the shot is allowed for."""
    import numpy as np
    (yaw, pitch, eye, *_), out, q = track, [], np.linspace(0, 1, 9)
    for t, gun, at, way in missiles.get(c % 64, ()):
        fast = float(np.linalg.norm(way))
        i = int(np.searchsorted(s.t, t))
        if gun not in FLIES or not FLIES[gun][0] < fast < FLIES[gun][1] or i < 5 or i > s.n - 5 or not s.same(c, i - 4, i + 3):
            continue
        y, p = yaw[i - 4:i + 4], pitch[i - 4:i + 4]
        if not np.isfinite(y).all() or not np.isfinite(eye[i - 4:i + 4]).all():
            continue
        steps = np.linalg.norm(np.diff(eye[i - 4:i + 4], axis=0), axis=1)
        turns = np.hypot(turn(y[1:], y[:-1]) * np.cos(np.radians(p[1:])), np.diff(p))
        if np.linalg.norm(at - eye[i - 1]) > HANDS + steps[3]:
            continue                                                  # it has to have begun where they stood
        still = (steps < .5) & (turns < .1)
        if any(still[j] and still[j + 1] and steps[j + 2] > HUNG for j in range(5)) or (steps > LEAP * np.diff(s.t[i - 4:i + 4])).any():
            continue
        a = np.radians((y[:-1, None] + turn(y[1:], y[:-1])[:, None] * q).ravel())
        b = np.radians((p[:-1, None] + np.diff(p)[:, None] * q).ravel())
        u = way / fast
        up = THROWN if gun == 4 else 0.0
        near = float(((np.cos(b) * np.cos(a) * u[0] + np.cos(b) * np.sin(a) * u[1] + (up - np.sin(b)) * u[2]) / np.sqrt(np.cos(b) ** 2 + (up - np.sin(b)) ** 2)).max())
        off = math.degrees(math.acos(max(-1.0, min(1.0, near))))
        out.append((int(t), int(gun), round(off if off > SWIFT * turns.max() else 0.0, 1), i, at, u * fast))
    return out


def nearest_to(s, c, i, at, way):
    """The enemy this shot went closest to, within 30 degrees, or None."""
    import numpy as np
    best, u = (30.0, None), way / np.linalg.norm(way)
    for e, q in s.pos.items():
        if e != c and np.isfinite(q[i]).all() and s.foe(c, e)[i]:
            r = q[i] - at
            x = math.degrees(math.acos(max(-1.0, min(1.0, float(r @ u) / max(1.0, float(np.linalg.norm(r)))))))
            best = min(best, (x, e))
    return best[1]


def ahead(s, c, rows, look):
    """Rockets and plasma at an enemy on the move, where hitting takes a lead of at least 3 degrees: how close to the exact spot did it go, sideways? Rows of (time, weapon,
    enemy, [degrees off if the player saw that enemy 0, 1, 2 and 3 snapshots late]). People get within one degree 1 time in 9. look(enemy, snapshot): can they be seen?"""
    import numpy as np
    out, late = [], np.arange(AHEAD_OF)
    for t, gun, _, i, at, way in rows:
        if gun == 4:
            continue                                                  # they are lobbed
        ids = [e for e, q in s.pos.items() if e != c and i > AHEAD_OF + 3 and s.same(e, i - AHEAD_OF - 2, i) and s.foe(c, e)[i]]
        if not ids:
            continue
        q = np.stack([s.pos[e][i - AHEAD_OF - 2:i + 1] for e in ids], 1)                          # snapshots, enemies, xyz
        now, was, dt = q[AHEAD_OF + 2 - late], q[AHEAD_OF - late], (s.t[i - late] - s.t[i - late - 2]) / 1000.0
        go, rel = (now - was) / dt[:, None, None], now - at
        fast = float(np.linalg.norm(way))
        a, b, d = (go ** 2).sum(2) - fast ** 2, 2 * (rel * go).sum(2), (rel ** 2).sum(2)
        with np.errstate(invalid='ignore'):
            when = (-b - np.sqrt(b * b - 4 * a * d)) / (2 * a)
        meet = rel + go * when[..., None]
        there, here, shot = np.degrees(np.arctan2(meet[..., 1], meet[..., 0])), np.degrees(np.arctan2(rel[..., 1], rel[..., 0])), math.degrees(math.atan2(way[1], way[0]))
        off, lead, far = np.abs(turn(shot, there)), np.abs(turn(there, here)), np.sqrt(d[0])
        fits = (off[0] < 12) & (lead[0] >= AHEAD_LEAST) & (far > 300) & (far < 1800) & (np.linalg.norm(go[0], axis=1) < 900) & np.isfinite(off).all(0)
        for k in sorted(np.flatnonzero(fits), key=lambda k: off[0][k]):
            if look(ids[k], i):
                out.append((t, gun, ids[k], [round(float(x), 2) for x in off[:, k]]))
                break
    return out


SHOTS, FULL, PAUSE = 40, 36, 1.3      # two seconds of lightning gun fire, how many hits are unusual, and how much longer it may take with short breaks
MOVES = 150.0                     # units a second: somebody who stands about is no test of anybody's aim
BESIDE, WILD, TOGETHER = 1.5, 30.0, 12      # degrees; a hit further away than WILD was somebody else's; snapshots between two hits that belong together


def streak(s, fire, zaps):
    """How many of SHOTS lightning gun shots in a row hit one enemy on the move: (stretches looked at, [(hits, time, end, enemy)], the best first, none of them overlapping).
    The gun fires every 50 ms, so that is two seconds. fire: firing the lightning gun, for every snapshot."""
    import numpy as np
    k, need = np.flatnonzero(fire), 2 * SHOTS
    if len(k) < need or not zaps:
        return 0, []
    first, last = k[:len(k) - need + 1], k[need - 1:]
    who = {}
    for i, e, _ in zaps:
        who.setdefault(e, set()).add(i)
    out, looked = [], 0
    for e, hit in who.items():
        hit, q, step = np.array(sorted(hit)), s.pos.get(e), np.zeros(s.n)
        if q is None:
            continue
        with np.errstate(invalid='ignore'):
            step[1:] = np.nan_to_num(np.hypot(q[1:, 0] - q[:-1, 0], q[1:, 1] - q[:-1, 1]))
        way = np.cumsum(np.where(step < 60, step, 0))
        n = np.searchsorted(hit, last, 'right') - np.searchsorted(hit, first, 'left')
        ok = (s.t[last] - s.t[first] <= 25 * need * PAUSE) & ((way[last] - way[first]) * 1000 >= MOVES * (s.t[last] - s.t[first])) & (n >= 4)
        at, free = np.flatnonzero(ok), -1
        while free < n.size and (j := int(np.searchsorted(at, max(0, free)))) < len(at):
            looked, free = looked + 1, int(at[j]) + need
        n = np.where(ok, n, 0)
        while n.max() >= SHOTS // 2:
            j = int(n.argmax())
            out.append((int(min(SHOTS, n[j])), int(s.t[first[j]]), int(s.t[last[j]]), int(e)))
            n[max(0, j - need + 1):j + need] = 0
    return looked, sorted(out, reverse=True)[:6]


def beside_them(s, zaps):
    """The longest runs of hits while the gun pointed beside the enemy all the time: [(hits, time, end, enemy, degrees)], longest first. Lag and a missing moment look like
    that for one or two hits."""
    runs, was = [], None
    for i, e, far in sorted(zaps):
        if not BESIDE < far < WILD:
            was = None if was and was[1] == e else was               # one hit where they looked ends it
            continue
        if was and was[1] == e and i - was[2] <= TOGETHER:
            was[2] = i
            was[3].append(far)
        else:
            was = [i, e, i, [far]]
            runs.append(was)
    return sorted(((len(x), int(s.t[a]), int(s.t[b]), int(e), round(sorted(x)[len(x) // 2], 1)) for a, e, b, x in runs), reverse=True)[:4]


SHOWN = {'RG': 1000, 'LG': 100, 'RL': 700, 'PG': 400, 'GL': 700}     # ms: how long a shot stays in the picture


LONG_SEEN, HID = 60, 12      # snapshots: somebody in view for 1.5 seconds is nobody new; and hidden for at least 300 ms before


HOLE = 60                    # ms from one snapshot to the next: one may be missing. After a longer hole nothing is known about what came before


def in_view(i, last, see, t=None):
    """How long an enemy had been in view when a shot was fired at snapshot i, in ms: 1500 for a second and a half or longer, below 0 when they only came into view after the
    shot, None when it cannot be known. see(snapshot): True, False or None, and what is not known is never taken for hidden. Everybody is taken where the shooter saw them, so
    the ping is allowed for already. t: the time of every snapshot. They are 25 ms apart, so this is right to within 13 ms."""
    at = (lambda j: float(t[j])) if t is not None else lambda j: 25.0 * j
    now = see(i)
    if now is None:
        return None

    def hidden(j):
        """Known to be hidden at j and for all of the 300 ms before."""
        k = j
        while k >= 0 and see(k) is False:
            if at(j) - at(k) >= 25 * HID:
                return True
            k -= 1
        return False
    if now:
        k = 1
        while i - k >= 0 and at(i) - at(i - k) < 25 * LONG_SEEN and see(i - k):
            k += 1
        if i - k < 0:
            return None
        if at(i) - at(i - k) >= 25 * LONG_SEEN:
            return 25 * LONG_SEEN
        return int(round(at(i) - (at(i - k) + at(i - k + 1)) / 2)) if hidden(i - k) else None
    if not hidden(i):
        return None
    k = next((k for k in range(1, HID + 1) if i + k <= last and see(i + k) is not False), 0)
    return -int(round((at(i + k - 1) + at(i + k)) / 2 - at(i))) if k and see(i + k) else None


IN_FRONT, HIGH_LOW = 50.0, 30.0    # degrees sideways and up or down: whoever comes into view further away is not on the screen


def firsts(s, v, track, rails, look, strike, exact, drop=None):
    """How soon after an enemy came into view were they hit with the railgun? rows of (time, enemy, ms in view at most, 'RG', is it certain, how many degrees sideways the enemy was from the
    crosshair when they came into view). Certain: the server says that it hit and whom (Hit.sure). The line of the shot alone is wrong in 3 of 100, so
    those hits are kept apart. With other guns nothing but the crosshair tells whether they hit. s: the match as this player
    saw it (Seen), so the ping is allowed for. rails: [(snapshot, the line's end)]. look(eye, place): can it be seen? strike(snapshot, end): a triggers.Hit.
    Not counted: whenever it is not known who could be seen in the 300 ms before (an enemy missing from the recording is not known to be hidden), whoever is not the same life and an enemy all
    the time from there on, who came into view off the screen, and a second shot at the same enemy in the same time in view. drop: a counter for why."""
    import numpy as np
    (yaw, pitch, eye, *_), out, had = track, [], set()
    drop = {} if drop is None else drop

    def no(why):
        drop[why] = drop.get(why, 0) + 1
    for i, end in sorted(rails, key=lambda x: x[0]):
        if i < LONG_SEEN + HID or not np.isfinite(eye[i]).all() or not np.isfinite(yaw[i]) or not s.same(v.c, i - LONG_SEEN, i):
            no('shooter')
            continue
        x = strike(i, end)
        if x.enemy is None:
            no('no hit' if x.by == 'missed' else 'not known whom')
            continue
        e = x.enemy
        at = i if np.isfinite(s.pos[e][i]).all() else i - 1            # whoever this shot killed is gone already

        def see(j):
            if not 0 <= j < s.n or not np.isfinite(eye[j]).all():
                return None
            q = s.pos[e][at if j == i else j]
            x = look(eye[j], q) if np.isfinite(q).all() else None
            return None if x is None else bool(x)
        ms = in_view(i, s.n - 1, see, s.t)
        if ms is None or not 0 < ms < 25 * LONG_SEEN:
            no('not known' if ms is None else 'in view for long' if ms > 0 else 'before')
            continue
        j = next(j for j in range(i, -1, -1) if not see(j - 1))        # the first snapshot they were in view
        h = next(h for h in range(j - 1, -1, -1) if s.t[j - 1] - s.t[h] >= 25 * HID)      # since when they are known to have been hidden
        if not getattr(s, 'alike', s.same)(e, h, at) or not s.same(v.c, h, i) or not s.foe(v.c, e)[h:i + 1].all():
            no('another life')
            continue
        if (e, j) in had:
            no('again')
            continue
        had.add((e, j))
        w = s.pos[e][j if j != i else at] - eye[j]
        side, up = abs(float(turn(math.degrees(math.atan2(w[1], w[0])), float(yaw[j])))), abs(-math.degrees(math.atan2(w[2] + 4, math.hypot(w[0], w[1]))) - float(pitch[j]))
        if not side <= IN_FRONT or not up <= HIGH_LOW:
            no('off the screen')
            continue
        out.append((int(s.t[i]), int(e), int(round(float(s.t[i] - s.t[j - 1]))), 'RG', x.sure, round(side, 1)))      # at most so long: they came into view after the last picture without them
    return out


def in_sight(track, i, p):
    """Where a point is in this player's view: x and y in thousandths of the distance ahead, half the height of somebody standing there, degrees from the crosshair."""
    import numpy as np
    yaw, pitch, eye, *_ = track
    if not np.isfinite(yaw[i]) or not np.isfinite(eye[i]).all():
        return None
    a, b = math.radians(float(yaw[i])), math.radians(float(pitch[i]))
    ahead = np.array([math.cos(b) * math.cos(a), math.cos(b) * math.sin(a), -math.sin(b)])
    right = np.array([math.sin(a), -math.cos(a), 0.0])
    way = p - eye[i]
    x, y, z, far = float(way @ right), float(way @ np.cross(right, ahead)), float(way @ ahead), float(np.linalg.norm(way))
    if far < 1:
        return None
    deg = math.degrees(math.acos(max(-1.0, min(1.0, z / far))))
    if z < 0.05 * far:
        n = 99999 / max(1e-6, math.hypot(x, y))
        return round(x * n), round(y * n), 0, round(deg, 1)
    return round(1000 * x / z), round(1000 * y / z), round(28000 / z), round(deg, 1)


def picture(s, track, exact, enemy, start, end, shots, beside=None):
    """Where the enemy and the shots were in the view, for drawing on the video: one row for every snapshot: [time, enemy x, y, half their height, degrees from the crosshair to
    them, shot x, y, degrees]. x and y: thousandths of the distance ahead, right and up, so nothing depends on the field of view; 99999 beyond means behind the player.
    Without a shot the last three are None. With a rocket or plasma, x and y of the spot where it would have met the enemy may follow. shots: [(time, point it went to,
    degrees, gun[, that spot])]. beside(snapshot): how many degrees the crosshair was beside the enemy's hitbox where the player saw them, in place of the degrees to their middle. The player's own view in the video is one snapshot ahead of everybody else."""
    import numpy as np
    yaw, pitch, eye, *_ = track
    q, out = s.pos.get(enemy), []
    seen = lambda i, p: in_sight(track, i, p)
    for i in range(int(np.searchsorted(s.t, start)), min(s.n - 1, int(np.searchsorted(s.t, end)) + 1)):
        j, t = i + int(bool(exact)), int(s.t[i])
        if not np.isfinite(yaw[j]) or not np.isfinite(eye[j]).all():
            continue
        them = seen(j, q[i] + (0, 0, 4)) if q is not None and np.isfinite(q[i]).all() else None
        if them and beside:
            x = beside(i)
            them = (*them[:3], them[3] if x is None else round(max(0.0, x), 1))
        last = next((x for x in reversed(shots) if 0 <= t - x[0] < SHOWN.get(x[3], 100)), None)
        there = seen(j, np.asarray(last[1], float)) if last else None
        best = seen(j, np.asarray(last[4], float)) if there and len(last) > 4 and last[4] is not None else None      # where it would have met them
        if them or there:
            out.append([t, *(them or (None, None, None, None)), *((there[0], there[1], round(last[2], 1)) if there else (None, None, None)), *(best[:2] if best else ())])
    return out


def path(s, v):
    """(yaw, pitch, eye, firing, weapon) of one player in every snapshot."""
    import numpy as np
    n, d, bit = s.n, s.d, 1 << s.d.consts.get('EF_FIRING', 8)
    yaw, pitch, eye, fire, gun = np.full(n, np.nan), np.full(n, np.nan), np.full((n, 3), np.nan), np.zeros(n, bool), np.zeros(n, int)
    after = np.diff(s.t, prepend=s.t[0] - 25)
    for i in range(n):
        if v.ok(i) and 0 < after[i] <= HOLE:                          # behind a hole in the recording nothing is known: whatever counts snapshots in a row stops here
            yaw[i], pitch[i] = v.angles(i)
            eye[i] = v.eye(i)
            if v.coarse:
                gun[i], flags = d.ent_weap.get(int(s.t[i]), {}).get(v.c, (0, 0))
                fire[i] = bool(flags & bit)
    if not v.coarse:
        fire, gun = d.pov['wstate'] == 3, d.pov['weapon'].astype(int)
    return yaw, pitch, eye, fire, gun


LONGEST = 24                     # snapshots; how long the fire button was held is only told apart up to here


def lengths(rows):
    """How often the fire button was held for 4, 5, 6... snapshots, from bursts(), and at the end how often for longer. A program that presses it for a fixed time
    always gives the same length. One such program for Quake Live holds it for exactly 200 ms, which is 8 snapshots."""
    out = [0] * (LONGEST - 2)
    for a, b, *_ in rows:
        out[min(max(round((b - a) / 25), 4), LONGEST + 1) - 4] += 1
    return out


JUMP = 3.0                       # degrees more than the aim was moving anyway, within one snapshot


def bursts(s, track):
    """Every time somebody held the fire button of a gun that keeps firing: rows of (start, end, the aim jumped as it began, and jumped straight back as it ended, degrees).
    An aimbot that helps only while firing does that. For a hand it is too fast: in 34,871 bursts the aim jumped at the start in 66, and also back in one."""
    import numpy as np
    yaw, pitch, _, fire, gun = track
    dy, dp, out, n = turn(yaw[1:], yaw[:-1]) * np.cos(np.radians(pitch[1:])), np.diff(pitch), [], len(yaw)
    step = np.hypot(dy, dp)

    def jump(k):
        best = (0.0, k)
        for q in (k - 2, k - 1, k):
            best = max(best, (float(step[q] - 2 * max(step[q - 2], step[q - 1], step[q + 1], step[q + 2])), q))
        return best
    go = np.flatnonzero(fire[1:] & ~fire[:-1]) + 1
    for i in go:
        if i < 5 or gun[i] not in HOLDING or gun[i - 1] != gun[i]:
            continue
        rest = np.flatnonzero(~fire[i:])
        j = int(i + rest[0]) if len(rest) else n
        if j - i < 4 or j > n - 5 or not np.isfinite(step[i - 4:j + 4]).all():
            continue
        (a, p), (b, q) = jump(i), jump(j)
        big = math.hypot(dy[p], dp[p])
        back = a > JUMP - 1 and b > JUMP - 1 and math.hypot(dy[p] + dy[q], dp[p] + dp[q]) < 0.5 * big
        out.append((int(s.t[i]), int(s.t[j]), a > JUMP, back, round(big, 1)))
    return out


def bearings(q, eye, up):
    """(sideways, up and down, distance) from these eyes to these places."""
    import numpy as np
    w = q + up - eye
    flat = w[:, 0] ** 2 + w[:, 1] ** 2
    return np.degrees(np.arctan2(w[:, 1], w[:, 0])), -np.degrees(np.arctan2(w[:, 2], np.sqrt(flat))), np.sqrt(flat + w[:, 2] ** 2)


REACH_OF = {2: 1500.0, 6: 800.0, 14: 1500.0}      # machine gun, lightning gun, heavy machine gun: how far away an enemy may be
LET_GO = 5                       # snapshots after the aim left an enemy: sooner than a hand


def let_go(s, v, track, close, visible, M):
    """Every time the crosshair slipped off a visible enemy while one of these guns was firing: rows of (time, it stopped within 150 ms, enemy). People go on firing: in
    107,807 cases 3.5 in 100 had stopped by then. A triggerbot lets go. Whole degrees and a rough outline are enough for that, so it works for everybody a demo shows."""
    import numpy as np
    (yaw, pitch, eye, fire, gun), (who, _), up = track, close, np.array([0.0, 0.0, M.CENTER_Z])
    out, far = [], np.zeros(s.n)
    for g, r in REACH_OF.items():
        far[gun == g] = r
    for e in set(who[who >= 0].tolist()):
        i = np.flatnonzero((who == e) & (far > 0))
        a, b, dist = bearings(s.pos[e][i], eye[i], up)
        i, a, b, dist = (x[dist <= far[i]] for x in (i, a, b, dist))
        on = np.full(s.n, -1, np.int8)
        side = a - yaw[i]
        on[i] = (np.abs(side - 360.0 * np.round(side / 360.0)) < np.degrees(np.arctan2(M.HALF_W, dist)) + 0.5) & (np.abs(b - pitch[i]) < np.degrees(np.arctan2(28.0, dist)) + 0.5)
        for k in np.flatnonzero((on[1:] == 0) & (on[:-1] == 1)) + 1:
            if k < 6 or k > s.n - 10 or not ((on[k - 3:k] == 1).all() and (on[k:k + 3] == 0).all() and fire[k - 3:k].all() and (gun[k - 3:k + 8] == gun[k]).all()) or s.t[k + 5] - s.t[k - 3] != 200:
                continue
            if all(visible(eye[j], s.pos[e][j]) for j in range(k - 3, k)):
                out.append((int(s.t[k]), bool(not fire[k:k + LET_GO + 1].all()), int(e)))
    return sorted(out)


SNAP = 1.5                       # like JUMP, for a rail shot: the aim is often close already


def snaps(s, v, track, shots, struck):
    """Every rail shot of this player that hit somebody: rows of (time, the aim jumped as it left, enemy, degrees). A flick speeds up and slows down over several
    snapshots. An aimbot for the railgun moves the aim onto somebody in the very instant of the shot: in 51,518 hits that happened 393 times."""
    import numpy as np
    yaw, pitch, *_ = track
    out = []
    for t, end in shots:
        i = s.d.pov_index.get(int(t))
        if i is None or i < 12 or i > s.n - 8 or s.t[i + 5] - s.t[i - 5] != 250 or not s.same(v.c, i - 5, i + 5):
            continue
        k = np.arange(i - 5, i + 6)
        side, up = turn(yaw[k[1:]], yaw[k[:-1]]) * np.cos(np.radians(pitch[k[1:]])), pitch[k[1:]] - pitch[k[:-1]]
        step = np.hypot(side, up)
        if not np.isfinite(step).all():
            continue
        e = struck(i, v.c, v, end).enemy
        if e is None:
            continue
        far, j = max((float(step[j] - 2 * max(step[j - 2], step[j - 1], step[j + 1], step[j + 2])), j) for j in range(2, 7))
        out.append((int(t), far > SNAP, int(e), round(float(step[j]), 1)))
    return out


FROM, FAR, UNTIL, THERE = 8.0, 15.0, 25.0, 1.6      # degrees: how far away the aim was, from where on hands hardly ever do it, and how close it came
PIECES, FIRST = 6, 0.3            # a program is there within that many steps, and the first is at least that much of the way
RESTING, WAY = 0.8, 10           # degrees within 25 ms that still count as resting; snapshots it may take


def locks(s, v, track, up, look):
    """The way the aim gets onto somebody: every time it rested and then went straight to a visible enemy FROM to UNTIL degrees away: rows of (time, how many steps of
    25 ms it took to be there, enemy, whether it went like a program does, how much of the way was in the first step, whether it was FAR). A hand gathers speed first and slows down at the
    end. A program covers a fixed part of what is left each time it looks: the largest piece first, then less and less. Hands did that in 1 of 66 cases, planted aim help
    that closes a third to two thirds of the way in 25 ms in 23 to 38 of 100. look(enemy, snapshot) says whether they can be seen."""
    import numpy as np
    (yaw, pitch, eye, *_), c, n = track, v.c, s.n
    out, wrap = {}, lambda x: x - 360.0 * np.round(x / 360.0)
    if n < 2 * WAY:
        return []
    with np.errstate(invalid='ignore'):
        sx, sy = np.concatenate([[np.nan], wrap(yaw[1:] - yaw[:-1])]), np.concatenate([[np.nan], pitch[1:] - pitch[:-1]])
        rest = np.hypot(sx, sy) < RESTING
        ready = np.zeros(n, bool)
        ready[4:n - WAY] = rest[2:n - WAY - 2] & rest[3:n - WAY - 1] & ~rest[4:n - WAY] & (s.t[4 + WAY:] - s.t[:n - WAY - 4] == 25 * (WAY + 4))
        for e, q in s.pos.items():
            k = np.flatnonzero(ready & s.foe(c, e) & np.isfinite(q[:, 0])) if e != c else ()
            if not len(k):
                continue
            seg = s.seg(e)
            k = k[seg[k - 4] == seg[k + WAY]]
            a, b, dist = bearings(q[k], eye[k], up)
            x, y = wrap(a - yaw[k - 1]), b - pitch[k - 1]
            far = np.hypot(x, y)
            for i, f, went in zip(k.tolist(), far.tolist(), ((sx[k] * x + sy[k] * y) / np.maximum(far, 1e-6)).tolist() if len(k) else ()):
                if not (FROM <= f < UNTIL and went >= RESTING and 100 < math.dist(q[i], eye[i]) < 1800):
                    continue
                j = np.arange(i, i + WAY)
                a, b, _ = bearings(q[j], eye[j], up)
                off = np.hypot(wrap(a - yaw[j]), b - pitch[j])
                there = np.flatnonzero(off <= THERE)
                if len(there):
                    m = int(there[0])
                    moved = math.hypot(float(wrap(yaw[i + m] - yaw[i - 1])), float(pitch[i + m] - pitch[i - 1]))      # the aim went there, not they into the aim
                    left = [1.0] + (off[:m + 1] / f).tolist()
                    bits = [a - b for a, b in zip(left, left[1:])]
                    if moved >= 0.6 * f and (i not in out or out[i][0] > off[m]) and look(e, i - 1) and look(e, i - 4):
                        out[i] = float(off[m]), (int(s.t[i]), m + 1, e, m < PIECES and bits[0] >= FIRST and all(b <= a + 0.03 for a, b in zip(bits, bits[1:])), round(bits[0], 2), f >= FAR)
    return [r for _, r in out.values()]


def nearest(s, c, yaw, pitch, eye, up):
    """Which enemy is closest to the crosshair in every snapshot, -1 for none, and {enemy: (direction, distance)} for all who ever came close."""
    import numpy as np
    best, who, at, there = np.full(s.n, CONE), np.full(s.n, -1), {}, np.isfinite(yaw)
    for e, q in s.pos.items():
        if e == c:
            continue
        i = np.flatnonzero(there & s.foe(c, e) & np.isfinite(q[:, 0]))
        a, b, dist = bearings(q[i], eye[i], up)
        side = a - yaw[i]
        off = np.hypot(side - 360.0 * np.round(side / 360.0), b - pitch[i])
        close = (off <= best[i]) & (dist < 1500) & (dist > 80)
        best[i[close]], who[i[close]] = off[close], e
        if ((off < CONE) & (dist < 1500) & (dist > 80)).any():
            at[e] = np.full(s.n, np.nan), np.full(s.n, np.nan)
            at[e][0][i], at[e][1][i] = a, dist
    return who, at


SEEN = 6                         # answers within that many snapshots (150 ms) are too soon for a hand
PAST = 20                        # everything that happened in the last half second is taken into account
LEAST = 120                      # snapshots with a visible enemy near the crosshair
NARROW = 4.0                     # degrees: many aimbots only help this close to an enemy, so that nobody sees them pull
FEW = 18                         # with few encounters it looks surer than it is: this much was missing in 1,846 player-matches


def moves(s, e, k, aims, steps, eye, up, past):
    """For these snapshots and one enemy, sideways and up and down: (how they moved across the view in each of the last snapshots, how the player's own running moved
    them, the steps of the aim before, how far off it was at the beginning), and how many degrees off it was just before."""
    import numpy as np
    wrap = lambda x: x - 360.0 * np.round(x / 360.0)
    need, back = np.zeros(s.n, bool), np.arange(past)
    for j in range(past + 1):
        need[k - j] = True
    i, q = np.flatnonzero(need), s.pos[e]
    was = np.maximum(i - 1, 0)
    now, still, before = bearings(q[i], eye[i], up), bearings(q[was], eye[i], up), bearings(q[was], eye[was], up)      # still: where they would be now if only the player had moved
    place = np.zeros(s.n, int)
    place[i] = np.arange(len(i))
    rows, out = place[k[:, None] - back], []
    for way, aim in enumerate(aims):
        theirs, own = wrap(now[way] - still[way]), wrap(still[way] - before[way])
        out.append((theirs[rows], own[rows], steps[way][k[:, None] - back[1:]], wrap(now[way][place[k - past]] - aim[k - past])))
    return out, np.hypot(*(wrap(now[z][place[k - 1]] - a[k - 1]) for z, a in enumerate(aims)))


def summed(a, *cuts):
    return [a[:, x:y].sum(1, keepdims=True) for x, y in cuts]


def answers(s, v, bsp, M, track=None, close=None):
    """What quick() needs, sideways and up and down apart. One row for every snapshot in which a visible enemy was near the crosshair: (what may explain the next step
    of the aim, that step, which encounter, firing a gun that is held, time, enemy, how many degrees off it was just before). What may explain it: how the enemy moved
    across the view in each of the last PAST snapshots, how the player's own running moved them, every step of the aim before this one, and how far off it was half a
    second ago. So what the hand was doing anyway is never taken for an answer."""
    import numpy as np
    c, n, up = v.c, s.n, np.array([0.0, 0.0, M.CENTER_Z])
    yaw, pitch, eye, fire, gun = track or path(s, v)
    who, at = close or nearest(s, c, yaw, pitch, eye, up)
    wrap = lambda x: x - 360.0 * np.round(x / 360.0)
    held, out = fire & np.isin(gun, HOLDING), ([], [])
    whole = np.zeros(n, bool)                                      # where a snapshot is missing, late answers would look like early ones
    whole[SEEN + 2:] = s.t[SEEN + 2:] - s.t[:-SEEN - 2] == 25 * (SEEN + 2)
    aims = yaw, pitch
    steps = [np.concatenate([[np.nan], wrap(a[1:] - a[:-1])]) for a in aims]
    with np.errstate(invalid='ignore'):
        for e in at:
            seg, near = s.seg(e), (who == e) & whole & (np.abs(steps[0]) < 10) & (np.abs(steps[1]) < 10)
            near[PAST:] &= seg[PAST:] == seg[:-PAST]
            near[:PAST] = False
            k = np.flatnonzero(near)
            if len(k) < 10:
                continue
            parts, before_it = moves(s, e, k, aims, steps, eye, up, PAST)
            q, seen = s.pos[e], {}
            for way, (t, o, mine, off) in enumerate(parts):
                ok = (np.abs(t) < 12).all(1) & (np.abs(off) < 60) & np.isfinite(o).all(1) & np.isfinite(mine).all(1)
                for j in np.flatnonzero(ok):                       # asked last: this is what takes time
                    x = int(k[j])
                    if x not in seen:
                        seen[x] = M.visible(bsp, eye[x], q[x])
                    ok[j] = seen[x]
                if ok.sum() < 10:
                    continue
                t, o, mine, m = t[ok], o[ok], mine[ok], k[ok]
                x = np.concatenate([t[:, 1:12], t[:, :1], *summed(t, (12, 14), (14, 16), (16, PAST)), np.ones((len(m), 1)), off[ok][:, None], o[:, :3], *summed(o, (3, PAST)),
                                    mine[:, :12], *summed(mine, (12, 14), (14, 16), (16, PAST))], 1)
                out[way].append((x, steps[way][m], e * 100000 + m // 160, held[m], s.t[m].astype(int), np.full(len(m), e), before_it[ok]))
    return [tuple(np.concatenate(y) for y in zip(*z)) if z else None for z in out]


GRID, GONE, CHASE, REACH, BUSY = 6, 4, 20.0, 2200.0, 40.0      # looked at every 150 ms; hidden for that many looks; degrees; units; nobody visible that close to the crosshair
LONG = 30                        # what happened in the last 0.75 s is taken into account


def unseen(s, c, yaw, pitch, eye, up, look, known=None):
    """Which hidden enemy is closest to the crosshair in every snapshot, -1 for none, while no enemy at all can be seen near it. look(e, i): can they be seen?
    known: {enemy: what is known already, see state below}."""
    import numpy as np
    n, there = s.n, np.isfinite(yaw)
    who, best, busy, hidden = np.full(n, -1), np.full(n, CHASE), np.zeros(n, bool), {}
    for e, q in s.pos.items():
        if e == c:
            continue
        i = np.flatnonzero(there & s.foe(c, e) & np.isfinite(q[:, 0]))
        a, b, dist = bearings(q[i], eye[i], up)
        side = a - yaw[i]
        off = np.hypot(side - 360.0 * np.round(side / 360.0), b - pitch[i])
        near = dist < REACH
        state = np.zeros(n // GRID + 2, np.int8)                   # for every look: 0 unknown, 1 visible, 2 hidden
        ask = i[(i % GRID == 0) & near & (off < 1.5 * BUSY)]
        if known and e in known:
            state[ask // GRID] = known[e][ask // GRID]
            ask = ask[state[ask // GRID] == 0]
        for x in ask:
            state[x // GRID] = 1 if look(e, int(x)) else 2
        spot = i // GRID
        busy[i[((state[spot] == 1) | (state[spot + 1] == 1)) & (off < BUSY)]] = True
        ok = near & (state[spot + 1] == 2)
        for j in range(GONE):
            ok &= (spot >= j) & (state[np.maximum(spot - j, 0)] == 2)
        hidden[e] = i[ok], off[ok]
    for e, (i, off) in hidden.items():
        m = off < best[i]
        best[i[m]], who[i[m]] = off[m], e
    who[busy] = -1
    return who


def chases(s, v, up, look, track=None, known=None):
    """The same as answers() for enemies behind walls. Nobody can know how a hidden enemy moves: whoever's aim goes along with it, soon or late, sees them. Knowing the
    map, waiting at a corner or guessing where they are does not do that, because only changes of their movement count."""
    import numpy as np
    n, (yaw, pitch, eye, *_) = s.n, track or path(s, v)
    who, out, whole = unseen(s, v.c, yaw, pitch, eye, up, look, known), ([], []), np.zeros(n, bool)
    whole[LONG:] = s.t[LONG:] - s.t[:-LONG] <= 25 * LONG + 50
    wrap = lambda x: x - 360.0 * np.round(x / 360.0)
    aims = yaw, pitch
    steps = [np.concatenate([[np.nan], wrap(a[1:] - a[:-1])]) for a in aims]
    with np.errstate(invalid='ignore'):
        for e in set(who[who >= 0].tolist()):
            seg, near = s.seg(e), (who == e) & whole & (np.abs(steps[0]) < 10) & (np.abs(steps[1]) < 10)
            near[LONG:] &= seg[LONG:] == seg[:-LONG]
            near[:LONG] = False
            k = np.flatnonzero(near)
            if len(k) < 10:
                continue
            for way, (t, o, mine, off) in enumerate(moves(s, e, k, aims, steps, eye, up, LONG)[0]):
                ok = (np.abs(t) < 12).all(1) & (np.abs(off) < 90) & np.isfinite(o).all(1) & np.isfinite(mine).all(1) & (np.abs(mine) < 25).all(1)
                if ok.sum() < 10:
                    continue
                t, o, mine, m = t[ok], o[ok], mine[ok], k[ok]
                x = np.concatenate([*summed(t, *CHASED), np.ones((len(m), 1)), off[ok][:, None], *summed(o, (0, 1), (1, 3), (3, 8), (8, LONG)),
                                    mine[:, :4], *summed(mine, (4, 7), (7, 12), (12, 20), (20, LONG))], 1)
                out[way].append((x, steps[way][m], e * 100000 + m // 160, s.t[m].astype(int), np.full(len(m), e)))
    return [tuple(np.concatenate(y) for y in zip(*z)) if z else None for z in out]


CHASED = ((0, 3), (3, 6), (6, 10), (10, 14), (14, 19), (19, 24), (24, 30))
AT_ONCE = tuple([1 / SEEN] * SEEN)
ALL_ALONG = tuple((b - a) / LONG for a, b in CHASED)


WHEN = tuple(25 * k for k in range(1, 12)) + (312,)               # ms: the delays that curve() has a value for
LATE = 3                                                          # snapshots: with a ping of 85 or more


def late(ping):
    """How many snapshots later than with a ping of 10 the server learns what somebody's hand did. Everybody sees the enemies as old as their ping, so an answer looks
    that much later: in 4,419 player-matches people's aim answers most after 200 ms with a ping of 10, after 225 with 28, 250 with 60 and 275 with 80. Rounded down, and
    nothing where the ping is not known, so that a person never looks quicker than they are."""
    return min(LATE, max(0, int((ping - 10) // 25))) if ping else 0


class Seen:
    """The same match with everybody else where this player saw them, so many ms late, by the clock. What a program does at the instant something happens on the screen only shows like
    that: with the whole delay (triggers.Proof) in place of the ping alone, a planted trigger that lets go was seen 1.3 times as often, and one that jumps onto enemies 1.3 times.
    People look the same either way. Unknown (nan) next to a hole, and where somebody else, or a new life, has the slot by now."""

    def __init__(self, scene, ms):
        import numpy as np
        self.scene, self.ms, self.pos = scene, ms, dict(scene.pos)
        t = np.asarray(scene.t, float)
        self.at = k = np.searchsorted(t, t - ms, 'right') - 1        # the last picture that was old enough
        if not ms:
            return
        ok, k = k >= 0, np.maximum(k, 0)
        j = np.minimum(k + 1, scene.n - 1)
        gap = t[j] - t[k]
        part = np.where(gap > 0, (t - ms - t[k]) / np.where(gap > 0, gap, 1), 0.0)
        for e, q in scene.pos.items():
            life = scene.seg(e)
            old = np.where(part[:, None] > 0, q[k] + (q[j] - q[k]) * part[:, None], q[k])
            old[~ok | (part > 0) & ((life[k] != life[j]) | (gap > HOLE))] = np.nan
            old[(life != life[k]) & np.isfinite(q[:, 0])] = np.nan      # whoever has just died is still seen
            self.pos[e] = old

    def alike(self, e, a, b):
        """Was whom they saw here at a and at b the same life, without a break?"""
        return self.scene.same(e, int(self.at[a]), int(self.at[b]))

    def __getattr__(self, name):
        return getattr(self.scene, name)


def at_once(late_=0):
    return (0.0,) * late_ + AT_ONCE


def curve(b, late_=0):
    """How much the aim answers now what an enemy did so long ago (WHEN, after their ping), from the last thing quick() returns."""
    return [float(x) for x in ((*b[:11], *[b[12]] * LATE)[late_:late_ + 11] + (b[12],))]


def quick(x, y, met, weights=AT_ONCE):
    """(how much of an enemy's new movement the aim takes over within 150 ms, or later for somebody with a high ping (at_once), how sure that is, [(weight, encounter)], the most telling first, everything the least squares say)
    or None.
    Least squares in which sudden flicks count less, and every encounter counts as one observation when it comes to how sure it is."""
    import numpy as np
    names, which = np.unique(met, return_inverse=True)
    if len(y) < LEAST or len(names) < 10:
        return None
    w, small = np.ones(len(y)), np.eye(x.shape[1]) * 0.01
    for _ in range(4):
        inv = np.linalg.inv((x * w[:, None]).T @ x + small)
        rest = y - x @ (inv @ (x.T @ (w * y)))
        w = np.minimum(1, 1.5 * (1.4826 * np.median(np.abs(rest)) + 0.05) / np.maximum(np.abs(rest), 1e-9))
    inv = np.linalg.inv((x * w[:, None]).T @ x + small)
    b = inv @ (x.T @ (w * y))
    rest = y - x @ b
    a = np.zeros(x.shape[1])
    a[:len(weights)] = weights
    lever = (x @ (inv @ a)) * w                                   # how much each snapshot pulls the answer up or down
    per, much = np.zeros(len(names)), np.zeros(len(names))
    np.add.at(per, which, lever * rest)
    sure = max(0.001, math.sqrt(float((per ** 2).sum()) * (1 + FEW / len(names))))
    np.add.at(much, which, lever * (rest + x[:, :len(weights)] @ b[:len(weights)]))
    return float(a @ b), sure, sorted(zip(much.tolist(), names.tolist()), reverse=True), b


def windows(s, v, bsp, M, track=None, close=None):
    """Half seconds in which one visible enemy crossed the view near the crosshair: rows of (time, enemy, how much the aim wandered about its place on them in
    degrees, their speed across the view, half their width in degrees, how often they changed direction, firing at least half of the time)."""
    import numpy as np
    c, n, up = v.c, s.n, np.array([0.0, 0.0, M.CENTER_Z])
    yaw, pitch, eye, fire, _ = track or path(s, v)
    wrap = lambda x: x - 360.0 * np.round(x / 360.0)
    who, at = close or nearest(s, c, yaw, pitch, eye, up)
    out, seen = [], {}

    def hidden(i):
        if i not in seen:                                            # asked only where everything else fits: this is what takes time
            seen[i] = not M.visible(bsp, eye[i], s.pos[who[i]][i])
        return seen[i]
    for e, (a, far) in at.items():
        q = s.pos[e]
        it, seg, step_, i = who == e, s.seg(e), wrap(np.diff(a)), 0
        c_, moved = np.concatenate([[0], np.cumsum(it)]), np.concatenate([[0], np.cumsum(np.nan_to_num(np.abs(step_)))])
        with np.errstate(invalid='ignore'):
            good = np.flatnonzero((c_[WINDOW:] - c_[:-WINDOW] >= WINDOW - 1) & (moved[WINDOW - 1:] - moved[:n - WINDOW + 1] >= FAST * (WINDOW - 1) / 40) & (seg[WINDOW - 1:] == seg[:n - WINDOW + 1]))
        if not len(good):
            continue
        old, need = np.full((BACK, n), np.nan), np.zeros(n, bool)
        for k in range(WINDOW):
            need[good + k] = True
        need = np.flatnonzero(need)
        for k in range(BACK):
            j = need[need >= k]
            old[k, j] = bearings(q[j - k], eye[j], up)[0]
        for g in good:
            if g < i:
                continue
            i, j = int(g), slice(g, g + WINDOW)
            gap = wrap(yaw[j] - old[:, j])
            if not np.isfinite(gap).all():
                i += 2
                continue
            miss = [k for k in range(i, i + WINDOW) if not it[k] or hidden(k)]
            if len(miss) > 1:
                i = max(i + 2, miss[-2] + 1 if len(miss) > 1 else 0)
                continue
            step = step_[i:i + WINDOW - 1]
            speed = float(np.abs(step).mean() * 40)
            way = np.sign(step[np.abs(step) > 0.15])
            out.append((int(s.t[i]), int(e), max(0.15, float(gap.std(1).min())), speed, math.degrees(math.atan2(M.HALF_W, float(np.median(far[j])))),
                        int((way[1:] != way[:-1]).sum()), bool(fire[j].mean() >= 0.5)))
            i += WINDOW // 2
    return out


# What is usual for windows(): the logarithm of how much the aim wanders, by the enemy's speed and size, how often they turned around. Seen by others the aim is only known in
# whole degrees. Measured on 117 demos with 1,476 player-matches.
FIT = dict(seen=(0.775, 0.262, 0.118, -0.124, 0.059, 0.163), exact=(0.718, 0.161, 0.195, -0.181, 0.134, 0.131))
STILL = 0.8                      # less than half (e to the minus 0.8) of what is usual


def steadier(row, exact):
    """How much less than usual the aim wandered in this half second, as a logarithm."""
    a, b = math.log(row[3] / 40), math.log(row[4] / 2)
    f = FIT['exact' if exact else 'seen']
    return f[0] + f[1] * a + f[2] * b + f[3] * a * a + f[4] * b * b + f[5] * min(row[5], 6) / 6 - math.log(row[2])
