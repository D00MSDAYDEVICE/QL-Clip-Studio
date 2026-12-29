"""Playstyle fingerprint per player, for spotting possible second accounts.

Per demo and player, stored as counts so they can be pooled across demos (and split into halves for testing):
  sens    mouse step size (sensitivity x m_yaw) read from exact view angles: the smallest regular step the
          crosshair moves by. Exact-aim players only. Stored in 16-bit angle units (360/65536 deg).
  spd     histogram of horizontal speed while alive (50 ups bins): how much they strafe-jump, walk, stand still.
  air     samples spent in the air vs total (jumping habits).
  wmix    shots by weapon.
  dist    histogram of distance to the nearest enemy when firing, per weapon group (rail, rocket, LG/MG).
"""
import math
from collections import Counter, defaultdict

import numpy as np

import qla_analyze as A
import qla_weapons as W

SPD_BINS = 40          # 0-1000 ups in 25 ups bins (last bin is 975+)
DIST_BINS = 13         # 0-2600 units in 200 unit bins
GROUPS = {'RG': 'rail', 'RL': 'rocket', 'PG': 'rocket', 'GL': 'rocket', 'LG': 'beam', 'MG': 'beam', 'HMG': 'beam',
          'SG': 'shotgun'}
QS = np.arange(2.0, 60.0, 0.05)


def sens_quantum(yaw, min_n=800):
    """(step, strength) of the regular mouse step in a yaw series (degrees), or None if too little movement."""
    dy = (np.diff(yaw) + 180.0) % 360.0 - 180.0
    u = dy * 65536.0 / 360.0
    u = u[(np.abs(u) > 0.5) & (np.abs(u) < 400)]
    if len(u) < min_n:
        return None
    u = u[:8000]

    def strength(qs):
        return np.array([abs(np.exp(2j * np.pi * u / q).mean()) for q in qs])
    R = strength(QS)
    k = int(np.argmax(R))
    q = float(QS[k])
    # refine around the coarse peak, then prefer the largest step that is about as strong
    # (multiples of the true step score lower; whole fractions of it score the same)
    fine = np.arange(q - 0.06, q + 0.06, 0.005)
    Rf = strength(fine)
    q, r = float(fine[int(np.argmax(Rf))]), float(Rf.max())
    for m in (2, 3, 4):
        f2 = np.arange(q * m - 0.03, q * m + 0.03, 0.005)
        R2 = strength(f2)
        if r >= 0.5 and R2.max() >= 0.9 * r:
            q, r = float(f2[int(np.argmax(R2))]), float(R2.max())
    return round(q, 2), round(r, 3), int(len(u))


def analyze(d, shots):
    """Steam ID -> style dict for one demo. Client slots can change hands mid-demo, so every sample is credited to
    whoever held the slot at that moment."""
    p = d.pov
    out = defaultdict(lambda: dict(sens=None, spd=[0] * SPD_BINS, air=[0, 0], wmix={}, dist={}))
    # exact-aim players: mouse step size from the player state, per (client, owner) run
    runs = defaultdict(list)
    cur, start = None, 0
    for i in range(d.n + 1):
        c = int(p['client'][i]) if i < d.n else -1
        ok = i < d.n and d.full_aim(i, c)
        key = (c, d.owner(c, int(p['t'][i]))) if ok else None
        if key != cur:
            if cur is not None and cur[1].isdigit() and i - start > 20:
                runs[cur[1]].append(np.asarray(p['yaw'][start:i]))
            cur, start = key, i
    for sid, ys in runs.items():
        dy = np.concatenate([(np.diff(y) + 180.0) % 360.0 - 180.0 for y in ys])
        q = sens_quantum(np.concatenate([[0.0], np.cumsum(dy)]))
        if q and q[1] >= 0.3:
            out[sid]['sens'] = list(q)
    # movement for everyone, measured the same way for all: from positions 25 ms apart
    last = {}
    for t in sorted(set(d.ents) | set(d.pov_index)):
        for c, pos in d.positions_at(t).items():
            prev = last.get(c)
            last[c] = (t, pos)
            if prev is None or t - prev[0] != 25:
                continue
            v = (pos - prev[1]) / 0.025
            h = math.hypot(v[0], v[1])
            if h > 2000:   # teleport or respawn
                continue
            sid = d.owner(c, t)
            if not sid.isdigit():
                continue
            o = out[sid]
            o['spd'][min(SPD_BINS - 1, int(h // 25))] += 1
            o['air'][0] += int(abs(v[2]) > 40)
            o['air'][1] += 1
    # shots by weapon, and distance to the nearest enemy at each shot
    fires = [(int(p['t'][i]), c, w) for i, c, w in shots] + list(d.ent_fires)
    seen = Counter()
    for t, c, w in fires:
        sid = d.owner(c, t)
        if not sid.isdigit():
            continue
        name = W.NAMES.get(w, str(w))
        o = out[sid]
        o['wmix'][name] = o['wmix'].get(name, 0) + 1
        g = GROUPS.get(name)
        if not g or seen[(sid, g)] > 400:
            continue
        pos = d.positions_at(t) or d.positions_at(t - 25)
        if c not in pos:
            continue
        ds = [float(np.linalg.norm(q - pos[c])) for e, q in pos.items() if e != c and d.enemies(c, e, t)]
        if not ds:
            continue
        seen[(sid, g)] += 1
        h = o['dist'].setdefault(g, [0] * DIST_BINS)
        h[min(DIST_BINS - 1, int(min(ds) // 200))] += 1
    return {k: v for k, v in out.items() if v['air'][1] >= 400 or v['sens']}


# ---------------------------------------------------------------------------------------------------------------
# Comparing players

def pool(styles):
    """Combine per-demo style dicts into one."""
    P = dict(sens=[], spd=np.zeros(SPD_BINS), air=np.zeros(2), wmix=Counter(), dist=defaultdict(lambda: np.zeros(DIST_BINS)))
    for s in styles:
        if s.get('sens'):
            P['sens'].append(s['sens'])
        P['spd'] += np.array(s['spd'])
        P['air'] += np.array(s['air'])
        P['wmix'].update(s.get('wmix') or {})
        for g, h in (s.get('dist') or {}).items():
            P['dist'][g] += np.array(h)
    return P


def sens_of(P):
    """Most common sensitivity step across demos, with how many demos agree."""
    if not P['sens']:
        return None
    qs = sorted(x[0] for x in P['sens'])
    best = max(qs, key=lambda q: sum(1 for x in qs if abs(x - q) <= 0.004 * q + 0.02))
    agree = [x for x in qs if abs(x - best) <= 0.004 * best + 0.02]
    return dict(q=round(float(np.median(agree)), 2), agree=len(agree), demos=len(qs))


def features(P):
    """Fixed-length vector of comparable numbers, plus how much data each part rests on."""
    sp = P['spd'] / P['spd'].sum() if P['spd'].sum() else None
    f, w = [], []
    if sp is not None and P['spd'].sum() >= 2000:
        cum = np.cumsum(sp)
        f += [float(np.searchsorted(cum, q)) * 25 for q in (0.25, 0.5, 0.75, 0.9)]
        f += [float(sp[:4].sum()), float(sp[16:].sum()), float(P['air'][0] / max(1, P['air'][1]))]
        w += [1, 1, 1, 1, 1, 1, 1]
    else:
        f += [np.nan] * 7
        w += [0] * 7
    tot = sum(P['wmix'].values())
    for wp in ('RG', 'RL', 'LG', 'PG', 'GL', 'SG', 'MG', 'HMG'):
        if tot >= 150:
            f.append(P['wmix'].get(wp, 0) / tot)
            w.append(1)
        else:
            f.append(np.nan)
            w.append(0)
    for g in ('rail', 'rocket', 'beam'):
        h = P['dist'].get(g)
        if h is not None and h.sum() >= 30:
            cum = np.cumsum(h / h.sum())
            f.append(float(np.searchsorted(cum, 0.5)) * 200)
            w.append(1)
        else:
            f.append(np.nan)
            w.append(0)
    return np.array(f, dtype=float), np.array(w, dtype=float)


FEATURE_NAMES = (['speed 25th pct', 'median speed', 'speed 75th pct', 'speed 90th pct', 'time standing still',
                  'time at 400+ ups', 'time in the air'] +
                 ['share of %s shots' % x for x in ('rail', 'rocket', 'LG', 'plasma', 'grenade', 'shotgun', 'MG', 'HMG')] +
                 ['usual %s range' % x for x in ('rail', 'rocket', 'LG/MG')])


def distance(fa, fb, sd):
    """Mean squared standardized difference over the features both players have; (distance, features used)."""
    ok = ~np.isnan(fa) & ~np.isnan(fb) & (sd > 0)
    if ok.sum() < 8:
        return None, 0
    z = (fa[ok] - fb[ok]) / sd[ok]
    return float(np.sqrt(np.mean(z * z))), int(ok.sum())


def sens_match(a, b):
    if not a or not b:
        return None
    return abs(a['q'] - b['q']) <= 0.004 * max(a['q'], b['q']) + 0.02
