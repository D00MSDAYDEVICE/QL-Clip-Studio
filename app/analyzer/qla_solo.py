"""1v1 awareness: when it is down to one player on each side, there is no doubt who the threat is.

Solo moments:
  Duel                        the whole match (both players alive)
  Clan Arena / Arena Kings    from the moment each team has exactly one player alive until the round ends
                              (round starts and ends come from the server; who is alive from the kill messages)
Freeze Tag is left out: thawed players come back, so the alive count isn't reliable from the demo.

Two measurements, both needing only rough view direction, so they work for EVERY player in a demo (whole-degree
aim is plenty):
  facing    every second while the lone enemy is hidden behind walls: is the enemy within 30 deg of where the
            player is looking? People wander, check items and get turned around; a wallhacker's view keeps
            drifting toward the enemy.
  aware     each time the lone enemy lands the first hit of an exchange: was the enemy within the player's view
            (50 deg either side) just before? Normal players get caught from behind or the side; someone almost
            never caught off guard over many 1v1s stands out.
"""
import math
from collections import defaultdict

import numpy as np

import qla_analyze as A
import qla_aim as M

FACE_DEG = 30.0
VIEW_DEG = 50.0
SAMPLE_MS = 1000
QUIET_MS = 4000      # a hit starts a new exchange if the player wasn't hit in the last 4 s
NO_FIRE_MS = 2000    # ... and hadn't fired in the last 2 s (otherwise they were already fighting)
MAX_DIST = 2500.0


def round_windows(d):
    """[(start, end)] of live rounds, from the server's round status and the 'wins the round' messages."""
    starts = sorted(t for t, v in d.round_cs if t >= 0 and '\\time\\' not in v)
    ends = sorted(d.round_ends)
    out = []
    for k, s in enumerate(starts):
        nxt = starts[k + 1] if k + 1 < len(starts) else d.t1
        e = next((x for x in ends if s < x <= nxt), nxt)
        out.append((s, e))
    return out


def solo_windows(d):
    """[(t0, t1, a, b)]: stretches with exactly one player alive on each side (a, b are client numbers)."""
    gt = d.gametype_id
    out = []
    if gt == 1:   # duel
        players = sorted({c for c, tl in d.pinfo.items() if any(i.get('t') in ('0', '1', '2') for _, i in tl)})
        if len(players) == 2:
            out.append((d.t0, d.t1, players[0], players[1]))
        return out
    if gt not in (4,):   # Clan Arena family (Arena Kings and other CA factories included)
        return out
    deaths = defaultdict(list)
    for o in d.obits:
        deaths[o['target']].append(o['t'])
    for s, e in round_windows(d):
        teams = {1: [], 2: []}
        for c in d.pinfo:
            tm = d.team_at(c, s)
            if tm in (1, 2) and d.steam_at(c, s):
                teams[tm].append(c)
        if not teams[1] or not teams[2]:
            continue
        died = {c: min([t for t in deaths.get(c, []) if s <= t <= e], default=None) for c in teams[1] + teams[2]}
        events = sorted(t for t in died.values() if t is not None)
        for k, t in enumerate([s] + events):
            alive1 = [c for c in teams[1] if died[c] is None or died[c] > t]
            alive2 = [c for c in teams[2] if died[c] is None or died[c] > t]
            if len(alive1) == 1 and len(alive2) == 1:
                t_end = min([x for x in events if x > t] + [e])
                if t_end - t > 1500:
                    out.append((t, t_end, alive1[0], alive2[0]))
                break
    return out


def _view(d, c, t):
    """(eye position, yaw) of client c at snapshot time t: exact for the recorded/followed player, otherwise the
    entity's (whole-degree) view. None if not in the demo at that moment."""
    i = d.pov_index.get(t)
    p = d.pov
    if i is not None and int(p['client'][i]) % 64 == c and d.full_aim(i):
        return np.array([p['ox'][i], p['oy'][i], p['oz'][i] + p['viewheight'][i]]), float(p['yaw'][i])
    row = d.ents.get(t, {}).get(c)
    if row is None:
        return None
    return row[0] + np.array([0.0, 0.0, 26.0]), float(row[1])


def _bearing_off(eye, yaw, q):
    v = q - eye
    return abs(A.angdiff(math.degrees(math.atan2(v[1], v[0])), yaw))


def _pains(d, c):
    """Times client c was hurt: pain sounds on their entity, and health drops in the exact player state."""
    out = [t for t, cc, ev, *_ in d.ent_sounds if cc == c and ev == 53]
    p = d.pov
    for i in range(1, d.n):
        if int(p['client'][i]) % 64 == c and int(p['client'][i - 1]) == int(p['client'][i]) \
                and 0 < p['health'][i] < p['health'][i - 1]:
            out.append(int(p['t'][i]))
    return sorted(set(out))


def _fires(d, c, shots):
    out = [t for t, cc, w in d.ent_fires if cc == c]
    out += [int(d.pov['t'][i]) for i, cc, w in shots if cc % 64 == c]
    return sorted(out)


def analyze(d, bsp, shots):
    """{client: dict(face_k, face_n, aware_k, aware_n, t)} for every player who had 1v1 moments."""
    wins = solo_windows(d)
    if not wins:
        return {}
    times = sorted(set(d.ents) | set(d.pov_index))
    out = defaultdict(lambda: dict(face_k=0, face_n=0, aware_k=0, aware_n=0, t=None, face_h=[0] * 36, aware_h=[0] * 36))
    for t0, t1, a, b in wins:
        for me, foe in ((a, b), (b, a)):
            o = out[me]
            o['t'] = o['t'] or t0
            # facing while the enemy is hidden, once a second (needs the map to know who is hidden)
            nxt = t0
            for t in (times if bsp is not None else ()):
                if t < t0 or t > t1:
                    continue
                if t < nxt:
                    continue
                v = _view(d, me, t)
                q = d.positions_at(t).get(foe)
                if v is None or q is None:
                    continue
                eye, yaw = v
                if float(np.linalg.norm(q - eye)) > MAX_DIST:
                    continue
                if M.visible(bsp, eye, q):
                    continue
                nxt = t + SAMPLE_MS
                o['face_n'] += 1
                b_ = _bearing_off(eye, yaw, q)
                o['face_k'] += int(b_ <= FACE_DEG)
                o['face_h'][min(35, int(b_ // 5))] += 1
            # first hit of each exchange
            pains = [t for t in _pains(d, me) if t0 <= t <= t1]
            my_fire = _fires(d, me, shots)
            foe_fire = _fires(d, foe, shots)
            last = -10 ** 9
            for tp in pains:
                fresh = tp - last >= QUIET_MS
                last = tp
                if not fresh or any(tp - NO_FIRE_MS <= x <= tp for x in my_fire):
                    continue
                if not any(tp - 1500 <= x <= tp for x in foe_fire):
                    continue    # not clearly the enemy's hit (falling, own rocket)
                tt = max([x for x in times if x <= tp - 75], default=None)
                if tt is None:
                    continue
                v = _view(d, me, tt)
                q = d.positions_at(tt).get(foe)
                if v is None or q is None:
                    continue
                o['aware_n'] += 1
                b_ = _bearing_off(v[0], v[1], q)
                o['aware_k'] += int(b_ <= VIEW_DEG)
                o['aware_h'][min(35, int(b_ // 5))] += 1
    return {c: v for c, v in out.items() if v['face_n'] or v['aware_n']}
