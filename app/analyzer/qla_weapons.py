"""All-weapon analysis (v0.9).

Shots: every shot by the exact-aim player comes from the player-state event list (EV_FIRE_WEAPON with the weapon
held); every other player's shots come from the fire events on their entity. Rail trails remain the source for
rail hit geometry.

Signals added here:
  shotgun crossings  same triggerbot test as the rail: the crosshair sweeps onto an enemy with the shotgun ready;
                     did it fire within 75 ms?
  MG/HMG tracking    same instant-follow test as the lightning gun, while firing the machine gun or heavy MG.
  projectile lead    rockets and plasma fired at a sideways-moving enemy where leading is needed: was the shot aimed
                     at the exact point a linear prediction says the enemy will be? People lead approximately;
                     a prediction aimbot leads exactly.
"""
import math
from collections import Counter, defaultdict

import numpy as np

import qla_analyze as A
import qla_aim as M

NAMES = {1: 'Gauntlet', 2: 'MG', 3: 'SG', 4: 'GL', 5: 'RL', 6: 'LG', 7: 'RG', 8: 'PG', 9: 'BFG', 10: 'Hook',
         11: 'NG', 12: 'PL', 13: 'CG', 14: 'HMG'}
EV_FIRE = 20
PROJ_SPEED = {5: 1000.0, 8: 2000.0}   # QL defaults: rocket 1000 ups, plasma 2000 ups
LEAD_MIN = 3.0           # only shots where a correct lead is at least 3 degrees sideways
LEAD_EXACT = 0.2         # within 20% of the needed lead (and under 1 deg) counts as an exact lead
LEAD_MAX_OFF = 12.0      # the enemy must be within 12 deg of the aim (the shot was meant for them)


def wnum(d, name, default):
    return d.consts.get('WP_' + name, default)


def pov_shots(d):
    """[(snapshot index, client, weapon)] for every shot the exact-aim player fired."""
    p = d.pov
    out = []
    prev_c, prev_seq = None, None
    for i in range(d.n):
        c = int(p['client'][i])
        seq = int(p['evseq'][i])
        if c == prev_c and prev_seq is not None and d.full_aim(i, c):
            for s in range(max(prev_seq, seq - 2), seq):
                ev = int(p['ev%d' % (s & 1)][i]) & ~0x300
                if ev == EV_FIRE:
                    out.append((i, c, int(p['weapon'][i])))
        prev_c, prev_seq = c, seq
    return out


def entity_shot_counts(d):
    """client -> Counter(weapon -> shots) for every player entity in the demo (not the recorder)."""
    out = defaultdict(Counter)
    for c, (t, wp) in d.ent_fire_events():
        out[c][wp] += 1
    return out


def shot_counts(d, shots):
    """client -> {weapon name: shots}, from the exact-aim player's own events and everyone else's entity events."""
    out = defaultdict(Counter)
    for i, c, w in shots:
        out[c][NAMES.get(w, str(w))] += 1
    # a followed player is the player state, not an entity, so the two sources never count the same shot
    for c, cnt in entity_shot_counts(d).items():
        for w, n in cnt.items():
            out[c][NAMES.get(w, str(w))] += n
    return out


def sg_crossings(d, c, shots):
    sg = wnum(d, 'SG', 3)
    fires = sorted(int(d.pov['t'][i]) for i, cc, w in shots if cc == c and w == sg)
    return M.crossings(d, c, sg, fires)


def lead_shots(d, c, shots):
    """Rocket and plasma shots at moving enemies where a lead was needed, and whether the lead was exact."""
    p = d.pov
    out = []
    for i, cc, w in shots:
        if cc != c or w not in PROJ_SPEED or i < 1:
            continue
        t = int(p['t'][i])
        now = d.positions_at(t - A.LAG_COMP_MS) or {}
        before = d.positions_at(t - A.LAG_COMP_MS - 50) or {}
        eye = np.array([p['ox'][i], p['oy'][i], p['oz'][i] + p['viewheight'][i]])
        ay = float(p['yaw'][i])
        best = None
        for e, q in now.items():
            if e == c or e not in before or not d.enemies(c, e, t):
                continue
            v = q - eye
            dist = float(np.linalg.norm(v))
            if not 250 <= dist <= 1600:
                continue
            off = abs(A.angdiff(math.degrees(math.atan2(v[1], v[0])), ay))
            if off <= LEAD_MAX_OFF and (best is None or off < best[1]):
                best = (e, off, q, before[e], dist)
        if not best:
            continue
        e, _, q, q0, dist = best
        vel = (q - q0) / 0.05
        if np.linalg.norm(vel[:2]) > 900:   # teleport or respawn between samples
            continue
        tau = intercept(q - eye, vel, PROJ_SPEED[w])
        if tau is None:
            continue
        hit_pt = q + vel * tau
        y_now = math.degrees(math.atan2(q[1] - eye[1], q[0] - eye[0]))
        y_int = math.degrees(math.atan2(hit_pt[1] - eye[1], hit_pt[0] - eye[0]))
        need = A.angdiff(y_int, y_now)
        if abs(need) < LEAD_MIN:
            continue
        err = A.angdiff(ay, y_int)
        exact = abs(err) <= min(1.0, LEAD_EXACT * abs(need))
        out.append(dict(t=t, enemy=e, weapon=NAMES[w], need=round(need, 2), err=round(err, 2),
                        led=round(A.angdiff(ay, y_now) / need, 2), exact=exact, dist=round(dist)))
    return out


def intercept(rel, vel, speed):
    """Time for a projectile from the origin to meet a target at rel moving at vel (linear), or None."""
    a = float(vel @ vel) - speed * speed
    b = 2.0 * float(rel @ vel)
    c = float(rel @ rel)
    if abs(a) < 1e-9:
        return -c / b if b < 0 else None
    disc = b * b - 4 * a * c
    if disc < 0:
        return None
    r = [(-b - math.sqrt(disc)) / (2 * a), (-b + math.sqrt(disc)) / (2 * a)]
    r = [x for x in r if x > 0]
    return min(r) if r else None


def lead_summary(L):
    return dict(n=len(L), exact=sum(1 for x in L if x['exact'])) if L else None


def analyze(d):
    """Per exact-aim client: shotgun crossings, MG/HMG tracking, projectile lead. Plus shot counts for everyone."""
    shots = pov_shots(d)
    mg = {wnum(d, 'MG', 2), wnum(d, 'HMG', 14)}
    per = {}
    for c in sorted({cc for _, cc, _ in shots} | {int(x) for x in set(d.pov['client'])}):
        if not any(d.full_aim(i, c) for i in range(d.n)):
            continue
        per[c] = dict(sg_crossings=sg_crossings(d, c, shots), lead=lead_shots(d, c, shots),
                      tracking_mg=M.tracking(d, c, mg))
    return per, shot_counts(d, shots), shots
