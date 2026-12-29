"""Sight onsets for exact-aim players: the moments an enemy comes into view after being hidden.

For each onset:
  pre-aim      was the crosshair already on the spot where the enemy appeared? Split by whether the player could
               have heard that enemy in the 2 s before (qla_sound). Pre-aiming silent enemies far more often than
               other players, and about as well as with sound, is hard to explain without seeing through walls.
  acquisition  when the enemy appeared 10+ deg away: how long until the crosshair landed on them and stayed for
               75 ms. People need to see, react and move: usually 250 ms or more.
  peek shot    when the enemy appeared 10+ deg away: time until the first hitscan shot fired with the crosshair on
               them. Seeing, flicking 10+ deg and firing on target in under 200 ms is beyond normal human speed.

Times use the player's own command clock against the snapshot clock, so network latency is not counted.
Snapshots are 25 ms apart, so each time has about +-25 ms of uncertainty; only the pattern over many onsets counts.
"""
import math

import numpy as np

import qla_analyze as A
import qla_aim as M
import qla_weapons as W

MIN_HIDDEN_MS = 300        # an appearance counts if the enemy was out of sight at least this long
PREAIM_HIDDEN_MS = 1500    # for pre-aim, hidden at least 1.5 s (a real disappearance, not a flicker)
PREAIM_U = 2.0             # crosshair within 2 hitbox half-sizes of where they appeared
MAX_DIST = 3000.0
ACQ_MIN_OFF = 10.0         # enemy appeared at least 10 deg from the crosshair (to the nearest edge of their body)
ACQ_U = 1.2                # crosshair on the hitbox
ACQ_HOLD_U = 1.5
ACQ_HOLD_MS = 75           # and stays there (a sweep passing through by chance doesn't count)
PEEK_MIN_OFF = 10.0
PEEK_FAST_MS = 200
REACT_FAST_MS = 150        # acquired and held within 150 ms of first sight
HITSCAN = {'RG', 'LG', 'MG', 'HMG', 'SG'}


def _offset(d, i, c, pos):
    """(deg from the crosshair to the nearest edge of the enemy's hitbox, hitbox units, dyaw, dpitch, distance)
    for an enemy at pos, from snapshot i's view. Edge, not centre: up close the body covers many degrees."""
    a = M.target_angles(d, i, pos)
    dy, dp = M.rel(d, i, a)
    edge = math.hypot(max(0.0, abs(dy) - a[2]), max(0.0, abs(dp) - a[3]))
    return edge, max(abs(dy) / a[2], abs(dp) / a[3]), dy, dp, a[4]


def crowded(d, i, c, e, pos):
    """True if another enemy is within 10 deg on screen or 300 units of enemy e at snapshot i."""
    q = pos[e]
    a = M.target_angles(d, i, q)
    t = int(d.pov['t'][i])
    for e2, q2 in pos.items():
        if e2 in (e, c) or not d.enemies(c, e2, t):
            continue
        if float(np.linalg.norm(q2 - q)) <= M.ISO_UNITS:
            return True
        b = M.target_angles(d, i, q2)
        if math.hypot(A.angdiff(b[0], a[0]), b[1] - a[1]) <= M.ISO_DEG:
            return True
    return False


def _seen_u(d, j, e):
    """Hitbox units between the crosshair and enemy e as the player SAW them at snapshot j (no lag compensation:
    the client draws snapshot t at its own time t)."""
    q = d.positions_at(int(d.pov['t'][j])).get(e)
    if q is None:
        return None
    a = M.target_angles(d, j, q)
    dy, dp = M.rel(d, j, a)
    return max(abs(dy) / a[2], abs(dp) / a[3])


def onsets(d, c, bsp, snd, shots):
    p = d.pov
    idx = [i for i in range(d.n) if int(p['client'][i]) == c and d.full_aim(i, c)]
    if len(idx) < 400:
        return []
    fires = sorted((i, W.NAMES.get(w, '')) for i, cc, w in shots if cc == c)
    fire_i = [x[0] for x in fires]
    deaths = {}
    for ob in d.obits:
        deaths.setdefault(ob['target'], []).append(ob['t'])
    vis_state = {}      # e -> visible now?
    hidden_since = {}   # e -> snapshot time it was last seen (or alive start)
    alive_since = None
    prev_i = None
    out = []
    for i in idx:
        t = int(p['t'][i])
        if prev_i is None or i != prev_i + 1 or int(p['client'][prev_i]) != c:
            vis_state, hidden_since, alive_since = {}, {}, t     # respawn, death or a gap: start over
        prev_i = i
        eye = np.array([p['ox'][i], p['oy'][i], p['oz'][i] + p['viewheight'][i]])
        pos = d.positions_at(t)
        now = {}
        for e, q in pos.items():
            if e == c or not d.enemies(c, e, t):
                continue
            if float(np.linalg.norm(q - eye)) > MAX_DIST:
                now[e] = False
                continue
            now[e] = M.visible(bsp, eye, q)
        for e in set(vis_state) | set(now):
            v = now.get(e, False)
            was = vis_state.get(e)
            if was is None:
                if not v:
                    hidden_since[e] = alive_since
            elif was and not v:
                hidden_since[e] = t
            elif not was and v:
                hs = hidden_since.get(e, alive_since)
                hidden_ms = t - hs
                # hidden since this player spawned only counts once they've been alive a while;
                # an enemy who died while hidden is just respawning, not reappearing
                ok = hidden_ms >= MIN_HIDDEN_MS and (hs > alive_since or hidden_ms >= PREAIM_HIDDEN_MS)
                if ok and not any(hs - 100 <= x <= t for x in deaths.get(e, ())):
                    o = _onset(d, c, i, e, pos[e], hidden_ms, snd, fires, fire_i, bsp)
                    if o:
                        o['crowded'] = crowded(d, i, c, e, pos)
                    out.append(o)
            vis_state[e] = v
    return [o for o in out if o]


def _onset(d, c, i, e, q, hidden_ms, snd, fires, fire_i, bsp):
    p = d.pov
    t = int(p['t'][i])
    off, u, dy, dp, dist = _offset(d, i, c, q)
    heard = snd.heard(c, e, t - 2000, t) if snd else None
    # pre-aim: where was the crosshair just BEFORE they appeared, compared with where they appeared?
    pre_u = None
    if i >= 1 and int(p['client'][i - 1]) == c and d.full_aim(i - 1, c):
        a0 = M.target_angles(d, i - 1, q)
        ddy, ddp = M.rel(d, i - 1, a0)
        pre_u = max(abs(ddy) / a0[2], abs(ddp) / a0[3])
    full = getattr(snd, 'full', None) if snd else None
    o = dict(t=t, enemy=e, hidden_ms=int(hidden_ms), off=round(off, 2), u=round(u, 2), dist=round(dist),
             pos=[round(float(q[0])), round(float(q[1])), round(float(q[2]))],
             silent_full=(full.heard(c, e, t - 2000, t) is None) if full is not None else None,
             silent=heard is None, preaim=pre_u is not None and pre_u <= PREAIM_U, react_ms=None, shot_ms=None,
             weapon=None)
    hb = snd.last_heard(c, e, t, 10000) if snd else None
    o['heard_before'] = [hb['ago'], hb['what']] if hb else None
    # acquisition: first time the crosshair is on the enemy and stays there for 75 ms
    if off >= ACQ_MIN_OFF:
        on_since = None
        for j in range(i + 1, min(d.n, i + 41)):
            if int(p['client'][j]) != c or not d.full_aim(j, c):
                break
            uu = _seen_u(d, j, e)
            if uu is None:
                on_since = None
                continue
            if on_since is None and uu <= ACQ_U:
                on_since = j
            elif on_since is not None and uu > ACQ_HOLD_U:
                on_since = None
            if on_since is not None and p['t'][j] - p['t'][on_since] >= ACQ_HOLD_MS:
                o['react_ms'] = int((p['cmdTime'][on_since - 1] + p['cmdTime'][on_since]) / 2 - t)
                break
    # first hitscan shot on target within 1 s
    if off >= PEEK_MIN_OFF:
        import bisect
        k = bisect.bisect_left(fire_i, i)
        while k < len(fires):
            j, wname = fires[k]
            if p['t'][j] - t > 1000:
                break
            k += 1
            if wname not in HITSCAN or int(p['client'][j]) != c:
                continue
            uu = _seen_u(d, j, e)
            if uu is not None and uu <= 1.2:
                o['shot_ms'] = int((p['cmdTime'][j - 1] + p['cmdTime'][j]) / 2 - t)
                o['weapon'] = wname
                break
    return o


def summary(on):
    """Poolable counts for the signals."""
    # pre-aim only counts enemies who appeared on their own (a group coming through a door is easy to "pre-aim")
    pre = [o for o in on if o['hidden_ms'] >= PREAIM_HIDDEN_MS and not o.get('crowded')]
    qs = [o for o in pre if o['silent']]
    ld = [o for o in pre if not o['silent']]
    qf = [o for o in pre if o.get('silent_full')]
    rx = [o for o in on if o['react_ms'] is not None]
    pk = [o for o in on if o['shot_ms'] is not None]
    return dict(pre_q_n=len(qs), pre_q_k=sum(o['preaim'] for o in qs),
                pre_qf_n=len(qf), pre_qf_k=sum(o['preaim'] for o in qf),
                pre_l_n=len(ld), pre_l_k=sum(o['preaim'] for o in ld),
                react_n=len(rx), react_k=sum(1 for o in rx if o['react_ms'] <= REACT_FAST_MS),
                react_ms=sorted(o['react_ms'] for o in rx),
                peek_n=len(pk), peek_k=sum(1 for o in pk if o['shot_ms'] <= PEEK_FAST_MS),
                peek_ms=sorted(o['shot_ms'] for o in pk), onsets=len(on))


# ---------------------------------------------------------------------------------------------------------------
# Shots fired at enemies hidden behind walls (v0.12)

WS_BURST_GAP_MS = 150      # shots closer together than this are one burst (LG/MG fire many events)
WS_CONE = 20.0             # a hidden enemy within 20 deg of the aim makes the burst an opportunity
WS_VISIBLE_CLEAR = 3.0     # a visible enemy within 3 deg of the aim explains the shot: not counted
WS_RECENT_MS = 500         # enemy seen within the last 0.5 s: shooting where they just went is normal
WS_MAX_DIST = 2500.0
PROJ = {'RL', 'PG', 'GL', 'BFG'}


def wallshots(d, c, bsp, snd, shots):
    """Shot bursts with a hidden enemy in front: was the aim on the hidden enemy?"""
    p = d.pov
    mine = sorted((i, W.NAMES.get(w, '')) for i, cc, w in shots if cc == c and d.full_aim(i, c))
    bursts, cur = [], []
    for i, wn in mine:
        if cur and p['t'][i] - p['t'][cur[-1][0]] > WS_BURST_GAP_MS:
            bursts.append(cur)
            cur = []
        cur.append((i, wn))
    if cur:
        bursts.append(cur)
    out = []
    vis_cache = {}

    def vis_at(j, e):
        key = (j, e)
        if key not in vis_cache:
            q = d.positions_at(int(p['t'][j])).get(e)
            if q is None:
                vis_cache[key] = False
            else:
                eye = np.array([p['ox'][j], p['oy'][j], p['oz'][j] + p['viewheight'][j]])
                vis_cache[key] = M.visible(bsp, eye, q)
        return vis_cache[key]

    for b in bursts:
        opp = hit = None
        for i, wn in b[:4]:
            t = int(p['t'][i])
            eye = np.array([p['ox'][i], p['oy'][i], p['oz'][i] + p['viewheight'][i]])
            explained = False
            cands = []
            for e, q in d.positions_at(t).items():
                if e == c or not d.enemies(c, e, t) or float(np.linalg.norm(q - eye)) > WS_MAX_DIST:
                    continue
                edge, u, _, _, dist = _offset(d, i, c, q)
                if M.visible(bsp, eye, q):
                    if edge <= WS_VISIBLE_CLEAR:
                        explained = True
                    continue
                if edge <= WS_CONE:
                    cands.append((u, e, dist))
            if explained or not cands:
                continue
            allpos = d.positions_at(t)
            cands = [x for x in cands if not crowded(d, i, c, x[1], allpos)]
            if not cands:
                continue
            # leave out enemies seen in the last half second (shooting where someone just ducked is normal)
            back = [j for j in (i - 10, i - 20) if j >= 0 and int(p['client'][j]) == c]
            cands = [x for x in cands if not any(vis_at(j, x[1]) for j in back)]
            if not cands:
                continue
            u, e, dist = min(cands)
            if opp is None:
                opp = (t, e, dist, wn)
            if u <= (1.5 if wn in PROJ else 1.0):
                hit = (t, e, dist, wn)
                break
        if opp:
            t, e, dist, wn = hit or opp
            heard = snd.heard(c, e, t - 2000, t) if snd else None
            full = getattr(snd, 'full', None) if snd else None
            out.append(dict(t=t, enemy=e, dist=round(dist), weapon=wn, on=hit is not None, silent=heard is None,
                            silent_full=(full.heard(c, e, t - 2000, t) is None) if full is not None else None))
    return out


def wallshot_summary(ws):
    q = [x for x in ws if x['silent']]
    qf = [x for x in ws if x.get('silent_full')]
    return dict(ws_n=len(ws), ws_k=sum(1 for x in ws if x['on']), wsq_n=len(q), wsq_k=sum(1 for x in q if x['on']),
                wsqf_n=len(qf), wsqf_k=sum(1 for x in qf if x['on']))
