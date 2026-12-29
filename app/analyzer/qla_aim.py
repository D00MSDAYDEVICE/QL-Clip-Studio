"""Aim-level triggerbot tests for exact-aim players, plus data for the slow-motion aim replay.

Crossing test: every time the crosshair sweeps onto an enemy hitbox during a fast swipe while the railgun is
ready, did the player fire? A triggerbot fires on nearly every such crossing; people mostly don't.

Time on target: for each rail shot, how long the crosshair had been on the target's hitbox when the shot left.
A triggerbot fires on first contact; people usually need a short moment to react.

Between 25 ms snapshots the crosshair and target are interpolated linearly, using the time each snapshot's
aim was actually sampled (commandTime). Results are estimates with a few milliseconds of uncertainty.
"""
import math
import numpy as np
import qla_analyze as A

HALF_W = 15.0          # hitbox half width (units)
HALF_H = 28.0          # hitbox half height (box is -24..32 around the origin, centre +4)
CENTER_Z = 4.0
FAST = 150.0           # deg/s, same as the report's fast-swipe threshold
SUB = 20               # interpolation steps per snapshot interval
FIRE_WINDOW_MS = 75    # a shot this soon after entering the hitbox counts as firing on the crossing


def target_angles(d, i, pos):
    p = d.pov
    eye = np.array([p['ox'][i], p['oy'][i], p['oz'][i] + p['viewheight'][i]])
    v = pos + np.array([0.0, 0.0, CENTER_Z]) - eye
    horiz = math.hypot(v[0], v[1])
    dist = math.sqrt(horiz * horiz + v[2] * v[2])
    yaw = math.degrees(math.atan2(v[1], v[0]))
    pitch = -math.degrees(math.atan2(v[2], horiz))
    dist = max(dist, 1.0)
    return yaw, pitch, math.degrees(math.atan2(HALF_W, dist)), math.degrees(math.atan2(HALF_H, dist)), dist


def rel(d, i, ang):
    """Target offset from the crosshair (deg) at snapshot i."""
    p = d.pov
    return A.angdiff(ang[0], p['yaw'][i]), ang[1] - p['pitch'][i]


def enemy_angles(d, i, c):
    t = int(d.pov['t'][i])
    pos = d.positions_at(t - A.LAG_COMP_MS) or d.positions_at(t)
    out = {}
    for e, ps in pos.items():
        if e != c and d.enemies(c, e, t):
            out[e] = target_angles(d, i, ps)
    return out


def inside(dy, dp, hy, hp):
    return abs(dy) <= hy and abs(dp) <= hp


def interval_contact(o0, o1):
    """First interpolation step (0..SUB) at which the crosshair is on the hitbox, or None."""
    (dy0, dp0, hy0, hp0), (dy1, dp1, hy1, hp1) = o0, o1
    ddy = A.angdiff(dy1, dy0)
    for k in range(SUB + 1):
        s = k / SUB
        if inside(dy0 + s * ddy, dp0 + s * (dp1 - dp0), hy0 + s * (hy1 - hy0), hp0 + s * (hp1 - hp0)):
            return k
    return None


PASS_MAX_MS = 150     # the crosshair must leave the hitbox within this long of touching it...
PASS_KEEP = 0.6       # ... still moving at 60%+ of its entry speed, and on the far side of the enemy


def _pass_through(d, c, i, e, o0, speed):
    """If the crosshair swept across enemy e and out the other side without slowing (a pass, not a landing),
    return the snapshot time it was last on them; else None. o0: offsets before contact (snapshot i-1)."""
    p = d.pov
    t0 = p['cmdTime'][i - 1]
    last_on = int(p['t'][i])
    for j in range(i, min(d.n, i + 8)):
        if not d.full_aim(j, c):
            return None
        a = enemy_angles(d, j, c).get(e)
        if a is None:
            return None
        dy, dp = rel(d, j, a)
        if inside(dy, dp, a[2], a[3]):
            last_on = int(p['t'][j])
            continue
        dt = p['cmdTime'][j] - t0
        if dt <= 0 or dt > PASS_MAX_MS + 25:
            return None
        v = A.view_speed(p['pitch'][i - 1], p['yaw'][i - 1], p['pitch'][j], p['yaw'][j], dt)
        crossed = (dy * o0[0] < 0 and abs(o0[0]) > o0[2]) or (dp * o0[1] < 0 and abs(o0[1]) > o0[3])
        return last_on if (crossed and v >= PASS_KEEP * speed) else None
    return None


def rail_times(d, c):
    return sorted(r['t'] for r in d.rails if r['shooter'] == c % 64)


def crossings(d, c, rg, fires=None):
    """Fast crossings onto enemy hitboxes while the given weapon (default rail) is ready."""
    p = d.pov
    fires = rail_times(d, c) if fires is None else fires
    out = []
    prev_angles = None
    in_contact = set()
    for i in range(1, d.n):
        if not (d.full_aim(i - 1, c) and d.full_aim(i, c)) or p['weapon'][i] != rg:
            prev_angles, in_contact = None, set()
            continue
        ang0 = prev_angles if prev_angles is not None else enemy_angles(d, i - 1, c)
        ang1 = enemy_angles(d, i, c)
        prev_angles = ang1
        dt = p['cmdTime'][i] - p['cmdTime'][i - 1]
        if dt <= 0:
            continue
        speed = A.view_speed(p['pitch'][i - 1], p['yaw'][i - 1], p['pitch'][i], p['yaw'][i], dt)
        now_contact = set()
        for e in ang1:
            if e not in ang0:
                continue
            o0 = rel(d, i - 1, ang0[e]) + ang0[e][2:4]
            o1 = rel(d, i, ang1[e]) + ang1[e][2:4]
            k = interval_contact(o0, o1)
            if k is None:
                continue
            now_contact.add(e)
            if e in in_contact or k == 0:
                continue  # already on target, not a new crossing
            ready = p['wtime'][i - 1] <= 0 and p['wstate'][i - 1] == 0
            if speed < FAST or not ready:
                continue
            t_entry = p['t'][i - 1] + (p['t'][i] - p['t'][i - 1]) * k / SUB
            fired = any(t_entry - 10 <= ft <= t_entry + FIRE_WINDOW_MS + 25 for ft in fires)
            ps = _pass_through(d, c, i, e, o0, speed)
            # how long a straight swipe at this speed takes to cross the hitbox (for the leading-edge check)
            vy, vp = A.angdiff(p['yaw'][i], p['yaw'][i - 1]), p['pitch'][i] - p['pitch'][i - 1]
            vv = math.hypot(vy, vp) or 1.0
            ux, uy = abs(vy) / vv, abs(vp) / vv
            chord = 2 * min(o1[2] / ux if ux > 1e-6 else 1e9, o1[3] / uy if uy > 1e-6 else 1e9)
            x = dict(t=int(p['t'][i]), t_entry=float(t_entry), enemy=e, speed=speed, dist=ang1[e][4], fired=fired,
                     passed=ps is not None, chord_ms=chord / speed * 1000.0)
            if ps is not None:
                # fired while the crosshair was on them during the pass (one snapshot of slack for fire timing)
                x['fired_pass'] = any(t_entry - 10 <= ft <= ps + 25 for ft in fires)
            out.append(x)
        in_contact = now_contact
    return out


def shot_timing(d, shot, i):
    """Estimate fire time on the interpolated crosshair path, then time on target before it."""
    p = d.pov
    c = shot['shooter']
    r = shot['_rail']
    seg = r['end'] - r['start']
    fy = math.degrees(math.atan2(seg[1], seg[0]))
    fp = -math.degrees(math.atan2(seg[2], math.hypot(seg[0], seg[1])))
    best = None
    for j in (i - 2, i - 1, i):
        if not (d.full_aim(j, c) and d.full_aim(j + 1, c)):
            continue
        ddy = A.angdiff(p['yaw'][j + 1], p['yaw'][j])
        for k in range(SUB + 1):
            s = k / SUB
            y = p['yaw'][j] + s * ddy
            pt = p['pitch'][j] + s * (p['pitch'][j + 1] - p['pitch'][j])
            err = math.hypot(A.angdiff(fy, y), fp - pt)
            if best is None or err < best[0]:
                best = (err, j, k)
    if best is None:
        return None
    err, j, k = best
    out = dict(fit_err=err, fire_t=p['cmdTime'][j] + (p['cmdTime'][j + 1] - p['cmdTime'][j]) * k / SUB,
               on_target_ms=None, contact=False)
    e = shot.get('target')
    if e is None or err > 1.0:
        return out  # crosshair path doesn't explain the shot direction well enough to time it
    # walk backwards from the fire point while the crosshair stays on the target
    steps = 0
    jj, kk = j, k
    angc = {}

    def ang(idx):
        if idx not in angc:
            angc[idx] = enemy_angles(d, idx, c).get(e)
        return angc[idx]

    while True:
        a0, a1 = ang(jj), ang(jj + 1)
        if a0 is None or a1 is None:
            break
        o0 = rel(d, jj, a0) + a0[2:4]
        o1 = rel(d, jj + 1, a1) + a1[2:4]
        s = kk / SUB
        ddy = A.angdiff(o1[0], o0[0])
        if not inside(o0[0] + s * ddy, o0[1] + s * (o1[1] - o0[1]), o0[2] + s * (o1[2] - o0[2]),
                      o0[3] + s * (o1[3] - o0[3])):
            break
        out['contact'] = True
        steps += 1
        kk -= 1
        if kk < 0:
            jj -= 1
            kk = SUB - 1
            if not (d.full_aim(jj, c) and d.full_aim(jj + 1, c)) or steps > 40 * SUB:
                break
    if out['contact']:
        step_ms = (p['cmdTime'][j + 1] - p['cmdTime'][j]) / SUB if p['cmdTime'][j + 1] > p['cmdTime'][j] else 1.25
        out['on_target_ms'] = max(0.0, (steps - 1) * step_ms)
    return out


def replay(d, shot, i, before_ms=1000, after_ms=400):
    """Compact data for the in-report slow-motion replay."""
    p = d.pov
    c = shot['shooter']
    r = shot['_rail']
    seg = r['end'] - r['start']
    fy = math.degrees(math.atan2(seg[1], seg[0]))
    fp = -math.degrees(math.atan2(seg[2], math.hypot(seg[0], seg[1])))
    t_shot = shot.get('_timing', {}) or {}
    t0 = t_shot.get('fire_t', p['cmdTime'][i])
    frames = []
    j = i
    while j > 0 and d.full_aim(j - 1, c) and p['cmdTime'][j - 1] >= t0 - before_ms:
        j -= 1
    while j < d.n and d.full_aim(j, c) and p['cmdTime'][j] <= t0 + after_ms:
        tg = []
        for e, a in enemy_angles(d, j, c).items():
            dy, dp = rel(d, j, a)
            if abs(dy) < 60 and abs(dp) < 40:
                tg.append([e, round(a[0], 3), round(a[1], 3), round(a[2], 3), round(a[3], 3), round(a[4])])
        frames.append([round(p['cmdTime'][j] - t0, 1), round(p['yaw'][j], 4), round(p['pitch'][j], 4), tg])
        j += 1
    return dict(frames=frames, fire=[round(fy, 4), round(fp, 4)], target=shot.get('target'),
                hit=bool(shot['hit']), names={str(e): d.name_at(e, shot['t']) for f in frames for e in [x[0] for x in f[3]]})


def moment_replay(d, c, t, target, rail=None, before_ms=1000, after_ms=500, bsp=None):
    """Replay data around server time t for client c (a rail shot if rail is given, else e.g. a flick)."""
    p = d.pov
    i = d.pov_index.get(int(t))
    if i is None:
        return None
    fire = None
    t0 = p['cmdTime'][i]
    if rail is not None:
        seg = rail['end'] - rail['start']
        fire = [round(math.degrees(math.atan2(seg[1], seg[0])), 4),
                round(-math.degrees(math.atan2(seg[2], math.hypot(seg[0], seg[1]))), 4)]
    frames = []
    eyes, tps = [], []
    j = i
    while j > 0 and d.full_aim(j - 1, c) and p['cmdTime'][j - 1] >= t0 - before_ms:
        j -= 1
    while j < d.n and d.full_aim(j, c) and p['cmdTime'][j] <= t0 + after_ms:
        tg = []
        tt = int(p['t'][j])
        pos = (d.positions_at(tt - A.LAG_COMP_MS) or d.positions_at(tt)) if bsp is not None else {}
        eye = np.array([p['ox'][j], p['oy'][j], p['oz'][j] + p['viewheight'][j]])
        eyes.append(eye)
        tps.append(pos[target] + np.array([0.0, 0.0, CENTER_Z]) if (bsp is not None and target in pos) else None)
        for e, a in enemy_angles(d, j, c).items():
            dy, dp = rel(d, j, a)
            if abs(dy) < 60 and abs(dp) < 40:
                hid = 1 if (bsp is not None and e == target and e in pos and not visible(bsp, eye, pos[e])) else 0
                tg.append([e, round(a[0], 3), round(a[1], 3), round(a[2], 3), round(a[3], 3), round(a[4]), hid])
        frames.append([round(p['cmdTime'][j] - t0, 1), round(p['yaw'][j], 4), round(p['pitch'][j], 4), tg])
        j += 1
    if len(frames) < 4:
        return None
    R = dict(frames=frames, fire=fire, target=target, hit=None, walls=bsp is not None)
    if bsp is not None and any(f[3] and any(x[0] == target and x[6] for x in f[3]) for f in frames):
        add_topdown(R, bsp, eyes, tps)   # map view only where the target was hidden at some point
    return R


def analyze(d, shots):
    """Adds timing to each exact-aim rail shot; returns per-player crossing stats."""
    rg = d.consts.get('WP_RG', 7)
    rails_by_t = {}
    for r in d.rails:
        rails_by_t.setdefault((r['t'], r['shooter']), r)
    for s in shots:
        s['_rail'] = rails_by_t.get((s['t'], s['shooter'] % 64))
        s['_timing'] = None
        s['on_target_ms'] = None
        s['edge_frac'] = None
        if not s['full_aim'] or s['_rail'] is None:
            continue
        i = d.pov_index.get(s['t'])
        tm = shot_timing(d, s, i)
        s['_timing'] = tm
        if tm:
            s['on_target_ms'] = tm['on_target_ms']
        s['edge_frac'] = edge_fraction(d, s, i) if s['on_target_ms'] is not None else None
    clients = sorted({s['shooter'] for s in shots if s['full_aim']} |
                     {int(c) for c in set(d.pov['client']) if True})
    lg = d.consts.get('WP_LG', 6)
    per = {}
    for c in clients:
        c = int(c)
        if not any(d.full_aim(i, c) for i in range(d.n)):
            continue
        per[c] = dict(crossings=crossings(d, c, rg), flicks=flicks(d, c), tracking=tracking(d, c, lg))
    return per


# ---------------------------------------------------------------------------------------------------------------
# Aim-enhancement signals added in v0.4

EDGE_FRAC = 0.25        # shot fired within the first 25% of the target's width along the swipe = "leading edge"
                        # (v0.15: was 15%, too narrow for a 125 fps triggerbot; 25% separates humans and bots best)
FLICK_SPEED = 250.0     # deg/s for two consecutive intervals
FLICK_STOP = 60.0       # then below this
FLICK_NEAR = 2.5        # landing within 2.5 hitbox half-sizes of an enemy counts as aimed at that enemy
FLICK_CENTER = 0.5      # landing in the centre half of the hitbox
TRACK_MAXLAG = 14       # snapshots (350 ms)


def edge_fraction(d, s, i):
    """Where inside the target the shot fired, as a fraction of the time a straight swipe takes to cross it."""
    p = d.pov
    c = s['shooter']
    if s.get('on_target_ms') is None or not (d.full_aim(i - 1, c) and d.full_aim(i + 1, c)):
        return None
    a = enemy_angles(d, i, c).get(s.get('target'))
    if not a:
        return None
    vy = A.angdiff(p['yaw'][i + 1], p['yaw'][i - 1])
    vp = p['pitch'][i + 1] - p['pitch'][i - 1]
    v = math.hypot(vy, vp)
    if v == 0 or not s['speed'] or s['speed'] != s['speed']:
        return None
    ux, uy = abs(vy) / v, abs(vp) / v
    chord = 2 * min(a[2] / ux if ux > 1e-6 else 1e9, a[3] / uy if uy > 1e-6 else 1e9)
    cross_ms = chord / s['speed'] * 1000.0
    return s['on_target_ms'] / cross_ms if cross_ms > 0 else None


def flicks(d, c):
    """Fast flicks that stop near an enemy: where they land (in hitbox half-sizes) and whether they get corrected."""
    p = d.pov
    out = []
    i = 3
    while i < d.n - 7:
        if int(p['client'][i]) != c or not all(d.full_aim(k, c) for k in range(i - 3, i + 7)):
            i += 1
            continue
        s1 = d.speed_between(i - 3, i - 2, c)
        s2 = d.speed_between(i - 2, i - 1, c)
        s3 = d.speed_between(i - 1, i, c)
        s4 = d.speed_between(i, i + 1, c)
        s5 = d.speed_between(i + 1, i + 2, c)
        # a real stop: slow for at least 75 ms, not a momentary pause in the middle of a swipe
        if not (s1 >= FLICK_SPEED and s2 >= FLICK_SPEED and s3 < FLICK_STOP and s4 < 80 and s5 < 80):
            i += 1
            continue
        best = None
        for e, a in enemy_angles(d, i, c).items():
            dy, dp = rel(d, i, a)
            u = max(abs(dy) / a[2], abs(dp) / a[3])
            if a[4] < 1500 and (best is None or u < best[0]):
                best = (u, e)
        if best and best[0] <= FLICK_NEAR:
            u0, e = best
            later = []
            for k in range(i + 1, i + 7):
                a2 = enemy_angles(d, k, c).get(e)
                if a2:
                    dy, dp = rel(d, k, a2)
                    later.append(max(abs(dy) / a2[2], abs(dp) / a2[3]))
            out.append(dict(t=int(p['t'][i]), enemy=e, land=u0, center=u0 <= FLICK_CENTER,
                            corrected=bool(later) and u0 > FLICK_CENTER and min(later) < 0.7 * u0))
        i += 4
    return out


def tracking(d, c, lg):
    """Cross-correlation sums between the target's own sideways motion and the crosshair, while firing the LG.
    Returned as sums so they can be pooled across demos. lg may be one weapon number or a set of them."""
    p = d.pov
    wset = set(lg) if isinstance(lg, (set, list, tuple)) else {lg}
    segs, cur = [], []
    for i in range(1, d.n):
        rec = None
        if d.full_aim(i, c) and d.full_aim(i - 1, c) and p['weapon'][i] in wset and p['wstate'][i] == 3:
            t = int(p['t'][i])
            pos1 = d.positions_at(t - A.LAG_COMP_MS) or {}
            pos0 = d.positions_at(t - A.LAG_COMP_MS - 25) or {}
            eye = np.array([p['ox'][i], p['oy'][i], p['oz'][i] + p['viewheight'][i]])
            best = None
            for e, q in pos1.items():
                if e == c or e not in pos0 or not d.enemies(c, e, t):
                    continue
                v = q - eye
                dist = float(np.linalg.norm(v))
                if dist > 800:
                    continue
                dy = A.angdiff(math.degrees(math.atan2(v[1], v[0])), p['yaw'][i])
                if abs(dy) <= 12 and (best is None or abs(dy) < best[1]):
                    best = (e, abs(dy), q, pos0[e], v)
            if best:
                e, _, q, q0, v = best
                hn = math.hypot(v[0], v[1])
                if hn > 1:
                    vel = (q - q0) / 0.025
                    tw = math.degrees((vel[0] * -v[1] + vel[1] * v[0]) / hn / hn)
                    dt = (p['cmdTime'][i] - p['cmdTime'][i - 1]) / 1000.0 or 0.025
                    rec = (e, tw, A.angdiff(p['yaw'][i], p['yaw'][i - 1]) / dt)
        if rec and (not cur or cur[-1][0] == rec[0]):
            cur.append(rec)
        else:
            if len(cur) >= 16:
                segs.append(cur)
            cur = [rec] if rec else []
    if len(cur) >= 16:
        segs.append(cur)
    num = [0.0] * (TRACK_MAXLAG + 1)
    db = dc = 0.0
    n = 0
    for sgm in segs:
        tw = np.array([x[1] for x in sgm])
        cw = np.array([x[2] for x in sgm])
        tw -= tw.mean()
        cw -= cw.mean()
        for L in range(TRACK_MAXLAG + 1):
            if len(tw) - L > 4:
                num[L] += float(np.dot(tw[:len(tw) - L], cw[L:]))
        db += float(np.dot(tw, tw))
        dc += float(np.dot(cw, cw))
        n += len(sgm)
    return dict(num=num, db=db, dc=dc, n=n)


def track_summary(t):
    """Lag (ms) at which the crosshair best follows the target, and how sharp an instant follow is."""
    if not t or t['n'] < 200 or t['db'] <= 0 or t['dc'] <= 0:
        return None
    r = [x / math.sqrt(t['db'] * t['dc']) for x in t['num']]
    L = max(range(len(r)), key=lambda k: r[k])
    off = 0.0
    if 0 < L < len(r) - 1:
        den = r[L - 1] - 2 * r[L] + r[L + 1]
        off = 0.5 * (r[L - 1] - r[L + 1]) / den if den else 0.0
    instant = (r[0] + r[1]) / 2 - (r[5] + r[6] + r[7]) / 3   # follow at 0-25 ms vs at 125-175 ms
    return dict(lag_ms=(L + off) * 25.0, peak=max(r), instant=instant, n=t['n'])


# ---------------------------------------------------------------------------------------------------------------
# Wallhack signal (v0.6): following enemies the player cannot see

WALL_CONE = 15.0         # only check visibility for enemies within this many degrees of the crosshair
WALL_GRACE_MS = 500      # ignore the first half second after an enemy disappears (everyone holds aim there)
WALL_MIN_SNAPS = 4       # samples are every 50 ms, so at least 200 ms after the grace period
WALL_STRIDE = 2
WALL_MAX_DIST = 2000.0
WALL_ON_U = 1.5          # crosshair within 1.5 hitbox half-sizes (or 2.5 deg) counts as on the hidden enemy
WALL_MIN_MOVE = 4.0      # the hidden enemy must move at least this many degrees across the screen during the episode
WALL_MIN_EPISODE_MS = 1000   # (v0.14) an episode only counts if the lone hidden enemy stays near the crosshair this long
WALL_MIN_RUN_MS = 1000       # (v0.14) "followed" needs one unbroken stretch this long with the crosshair on them...
WALL_RUN_MOVE = 4.0          # ... while they moved at least this many degrees across the screen during that stretch
WALL_RUN_GAP = 1             # one off-target sample (50 ms) inside a stretch is forgiven (rounding and jitter)
ISO_DEG = 10.0           # a target only counts when no other enemy is within 10 deg of it on screen
ISO_UNITS = 300.0        # ... or within 300 units of it (a group moving together can't be told apart)


def isolated(targets, e):
    """True if enemy e has no other enemy near it, on screen or in the world. targets: id -> (yaw, pitch, .., pos)."""
    a = targets[e]
    for e2, b in targets.items():
        if e2 == e:
            continue
        if math.hypot(angdiff_(b[0], a[0]), b[1] - a[1]) <= ISO_DEG:
            return False
        if float(np.linalg.norm(b[5] - a[5])) <= ISO_UNITS:
            return False
    return True


def sight_points(pos, eye):
    """Points on the target's body; the target counts as visible if ANY of them can be seen. v0.18.4: nine points
    (head, upper and lower sides, feet) instead of five, so a sliver seen through a gap or under a ledge counts."""
    v = pos - eye
    h = math.hypot(v[0], v[1]) or 1.0
    side = np.array([-v[1] / h, v[0] / h, 0.0]) * 12.0
    c = pos + np.array([0.0, 0.0, CENTER_Z])
    up, low = pos + np.array([0.0, 0.0, 18.0]), pos + np.array([0.0, 0.0, -12.0])
    return (c, pos + np.array([0.0, 0.0, 26.0]), pos + np.array([0.0, 0.0, -18.0]), c + side, c - side,
            up + side, up - side, low + side, low - side)


def visible(bsp, eye, pos):
    return bsp.visible_any(eye, sight_points(pos, eye))


class PovView:
    """Exact aim of the recording/followed player."""
    coarse = False

    def __init__(self, d, c):
        self.d, self.c, self.n = d, c, d.n
        self.t = d.pov['t']

    def ok(self, i):
        return self.d.full_aim(i, self.c)

    def eye(self, i):
        p = self.d.pov
        return np.array([p['ox'][i], p['oy'][i], p['oz'][i] + p['viewheight'][i]])

    def angles(self, i):
        return self.d.pov['yaw'][i], self.d.pov['pitch'][i]


class EntView:
    """Another player as the demo saw them: exact position, view angles rounded to whole degrees."""
    coarse = True

    def __init__(self, d, c):
        self.d, self.c, self.n = d, c, d.n
        self.t = d.pov['t']
        self.rows = [d.ents.get(int(t), {}).get(c) for t in self.t]

    def ok(self, i):
        return self.rows[i] is not None

    def eye(self, i):
        return self.rows[i][0] + np.array([0.0, 0.0, 26.0])

    def angles(self, i):
        r = self.rows[i]
        return r[1], r[2]


def view_targets(d, v, i):
    """Enemies of v.c at snapshot i: id -> (yaw, pitch, half-width deg, half-height deg, dist, position)."""
    c = v.c
    t = int(v.t[i])
    pos = d.positions_at(t - A.LAG_COMP_MS) or d.positions_at(t)
    eye = v.eye(i)
    out = {}
    for e, q in pos.items():
        if e == c or not d.enemies(c, e, t):
            continue
        w = q + np.array([0.0, 0.0, CENTER_Z]) - eye
        horiz = math.hypot(w[0], w[1])
        dist = max(1.0, math.sqrt(horiz * horiz + w[2] * w[2]))
        out[e] = (math.degrees(math.atan2(w[1], w[0])), -math.degrees(math.atan2(w[2], horiz)),
                  math.degrees(math.atan2(HALF_W, dist)), math.degrees(math.atan2(HALF_H, dist)), dist, q)
    return out


def wall_tracking(d, c, bsp, view=None):
    """Episodes where an enemy is hidden behind walls and moving, with how closely the crosshair followed them."""
    v = view or PovView(d, c)
    on_u, on_deg = (2.0, 3.0) if v.coarse else (WALL_ON_U, 2.5)   # looser when aim is rounded to whole degrees
    vis_cache = {}
    tgt_cache = {}

    def targets(i):
        if i not in tgt_cache:
            tgt_cache[i] = view_targets(d, v, i)
        return tgt_cache[i]

    def vis(i, e):
        key = (i, e)
        if key not in vis_cache:
            a = targets(i).get(e)
            vis_cache[key] = None if a is None else visible(bsp, v.eye(i), a[5])
        return vis_cache[key]

    def last_visible(i, e):
        j = i
        while j > 0 and v.t[i] - v.t[j] <= 2000 and v.ok(j):
            if vis(j, e):
                return v.t[i] - v.t[j]
            j -= WALL_STRIDE
        return v.t[i] - v.t[j] if j > 0 else 99999

    def seen_ago(i, e):
        """ms since enemy e was last in sight (looking back up to 5 s), or None."""
        j = i
        while j > 0 and v.t[i] - v.t[j] <= 5000 and v.ok(j):
            if vis(j, e):
                return int(v.t[i] - v.t[j])
            j -= WALL_STRIDE
        return None

    episodes = []
    cur = {}
    for i in range(0, v.n, WALL_STRIDE):
        if not v.ok(i):
            episodes += list(cur.values())
            cur = {}
            continue
        yaw, pitch = v.angles(i)
        seen = set()
        for e, a in targets(i).items():
            dy, dp = angdiff_(a[0], yaw), a[1] - pitch
            off = math.hypot(dy, dp)
            if off > WALL_CONE or a[4] > WALL_MAX_DIST:
                continue
            if vis(i, e) is not False:
                continue
            if last_visible(i, e) < WALL_GRACE_MS:
                continue
            u = max(abs(dy) / a[2], abs(dp) / a[3])
            on = u <= on_u or off <= on_deg
            if e not in cur:
                cur[e] = dict(enemy=e, t0=int(v.t[i]), samples=[], seen_ago=seen_ago(i, e))
            ep = cur[e]
            ep['samples'].append((int(v.t[i]), a[0], yaw, on, off, isolated(targets(i), e)))
            seen.add(e)
        for e in list(cur):
            if e not in seen:
                episodes.append(cur.pop(e))
    episodes += list(cur.values())
    out = []
    for ep in episodes:
        s = ep['samples']
        if len(s) < WALL_MIN_SNAPS:
            continue
        bear = [x[1] for x in s]
        moved = max(abs(angdiff_(b_, bear[0])) for b_ in bear)
        if moved < WALL_MIN_MOVE:
            continue  # enemy standing still behind a wall: aiming at their last spot is normal
        # only moments when this enemy was on their own count: with a group bunched together, following "them" is
        # not following one person, and in crowded lobbies the crosshair lines up with someone by chance
        iso = [x for x in s if x[5]]
        if len(iso) < WALL_MIN_SNAPS:
            continue
        iso_ms = iso[-1][0] - iso[0][0] + 25 * WALL_STRIDE
        if iso_ms < WALL_MIN_EPISODE_MS:
            continue  # too short to tell following from coincidence
        on_frac = sum(1 for x in iso if x[3]) / len(iso)
        run_ms, run_move, run_t = _longest_run(s, span=True)
        rev = False
        for k in range(2, len(s) - 2):
            v1 = angdiff_(s[k][1], s[k - 2][1])
            v2 = angdiff_(s[k + 2][1], s[k][1])
            if v1 * v2 < 0 and abs(v1) > 1.5 and abs(v2) > 1.5 and all(x[3] for x in s[k:k + 3]):
                rev = True
                break
        tracked = on_frac >= 0.6 and run_ms >= WALL_MIN_RUN_MS and run_move >= WALL_RUN_MOVE
        out.append(dict(t=ep['t0'], t_end=s[-1][0], enemy=ep['enemy'], snaps=len(s), on_frac=on_frac, moved=moved,
                        tracked=tracked, reversal=rev, ms=s[-1][0] - s[0][0], run_ms=run_ms, run_t=run_t,
                        seen_ago=ep.get('seen_ago'),
                        on_ms=sum(25 * WALL_STRIDE for x in iso if x[3])))
    return out


def _longest_run(s, span=False):
    """Longest unbroken stretch (ms) with the crosshair on the lone hidden enemy, and how far they moved across the
    screen during it. Samples: (t, bearing, yaw, on, off, isolated). With span=True, also [start, end] server times
    of that stretch (for the replay's highlighted interval; not used by any check)."""
    best = (0, 0.0, None)
    k = 0
    while k < len(s):
        if not (s[k][3] and s[k][5]):
            k += 1
            continue
        j, last, gap = k, k, 0
        while j + 1 < len(s) and s[j + 1][5] and s[j + 1][0] - s[j][0] <= 25 * WALL_STRIDE * 2:
            j += 1
            if s[j][3]:
                last, gap = j, 0
            else:
                gap += 1
                if gap > WALL_RUN_GAP:
                    break
        ms = s[last][0] - s[k][0] + 25 * WALL_STRIDE
        mv = max(abs(angdiff_(s[x][1], s[k][1])) for x in range(k, last + 1))
        if ms > best[0]:
            best = (ms, mv, [s[k][0], s[last][0] + 25 * WALL_STRIDE])
        k = last + 1
    return best if span else best[:2]


def angdiff_(a, b):
    return (a - b + 180.0) % 360.0 - 180.0


WIRE_MAX = 1800


def add_wire(R, bsp, eyes):
    """See-through walls for the crosshair view: outline edges of nearby walls in front of the shooter, plus the
    shooter's eye position per frame so the replay can project them (like r_shownormals in game)."""
    pts = [e for e in eyes if e is not None]
    if bsp is None or not pts:
        return
    E = bsp.wire_edges()
    if not len(E):
        return
    c = np.mean(pts, axis=0)
    yaws = [f[1] for f in R['frames']]
    vy = math.radians(float(np.median(yaws)))
    mid = (E[:, :3] + E[:, 3:]) / 2.0
    v = mid - c
    dist = np.linalg.norm(v, axis=1)
    fwd_ = v[:, 0] * math.cos(vy) + v[:, 1] * math.sin(vy)
    keep = (dist < 1600) & (np.abs(v[:, 2]) < 700) & ((fwd_ > -150) | (dist < 250))
    idx = np.where(keep)[0]
    idx = idx[np.argsort(dist[idx])][:WIRE_MAX]
    R['wire'] = [int(x) for x in np.round(E[idx]).astype(int).ravel()]
    R['eyes'] = [[round(float(e[0])), round(float(e[1])), round(float(e[2]))] if e is not None else None for e in eyes]


def add_topdown(R, bsp, eyes, targets):
    """Top-down map slice at the shooter's eye height, plus shooter/target positions per frame."""
    import qla_bsp
    pts = [p for p in eyes if p is not None] + [p for p in targets if p is not None]
    if bsp is None or not pts:
        return
    try:
        add_wire(R, bsp, eyes)
    except Exception:
        pass
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    pad = 450
    x0, x1, y0, y1 = min(xs) - pad, max(xs) + pad, min(ys) - pad, max(ys) + pad
    z = float(np.median([p[2] for p in eyes if p is not None]))
    polys, segs = qla_bsp.slice_walls(bsp, z, x0, y0, x1, y1)
    # which map, which part of it and which level, so the layout makes sense at a glance
    k = len(eyes) // 2
    e_mid = next((e for e in eyes[k:] + eyes[:k] if e is not None), None)
    t_mid = next((t for t in targets[k:] + targets[:k] if t is not None), None)
    info = dict(map=getattr(bsp, 'name', '') or '', level=bsp.level(z - 26) if hasattr(bsp, 'level') else '',
                you=bsp.place(e_mid) if hasattr(bsp, 'place') else '',
                them=bsp.place(t_mid) if hasattr(bsp, 'place') and t_mid is not None else '')
    R['top'] = dict(box=[round(x0), round(y0), round(x1), round(y1)], polys=polys, segs=segs, z=round(z), info=info,
                    pos=[[round(e[0]), round(e[1]), round(tt[0]), round(tt[1]), round(tt[2] - e[2])]
                         if e is not None and tt is not None else None for e, tt in zip(eyes, targets)])


def view_replay(d, v, t, target, bsp=None, before_ms=1000, after_ms=500):
    """Replay frames for any view (exact or another player's rounded aim), times relative to server time t."""
    frames = []
    eyes, tps = [], []
    idx = [i for i in range(v.n) if v.ok(i) and t - before_ms <= v.t[i] <= t + after_ms]
    for j in idx:
        yaw, pitch = v.angles(j)
        tg = []
        eye = v.eye(j)
        vt = view_targets(d, v, j)
        eyes.append(eye)
        tps.append(vt[target][5] + np.array([0.0, 0.0, CENTER_Z]) if target in vt else None)
        for e, a in vt.items():
            dy, dp = angdiff_(a[0], yaw), a[1] - pitch
            if abs(dy) < 60 and abs(dp) < 40:
                hid = 1 if (bsp is not None and e == target and not visible(bsp, eye, a[5])) else 0
                tg.append([e, round(a[0], 3), round(a[1], 3), round(a[2], 3), round(a[3], 3), round(a[4]), hid])
        frames.append([round(float(v.t[j]) - t, 1), round(float(yaw), 4), round(float(pitch), 4), tg])
    if len(frames) < 4:
        return None
    R = dict(frames=frames, fire=None, target=target, hit=None, walls=bsp is not None, coarse=v.coarse)
    add_topdown(R, bsp, eyes, tps)
    return R


# ---------------------------------------------------------------- v0.18.12 saved tracking tracks (no check uses them)
TRACK_FIELDS = ('cmd_dt_ms', 'yaw_step_cdeg', 'pitch_step_cdeg', 'tgt_off_yaw_cdeg', 'tgt_off_pitch_cdeg', 'dist',
                'tgt_vz', 'hit')   # v0.18.13: + hit (the shooter's own confirmed-hit counter went up at this snapshot)
TRACK_CONE = 15.0        # target chosen as the enemy nearest the crosshair within this many degrees...
TRACK_MAX_DIST = 1500.0  # ... and this many units
TRACK_MIN_SNAPS = 8      # 200 ms


def track_series(d, c, weapons):
    """Per-snapshot record of every continuous-fire stretch (exact aim, firing one of `weapons`, the same enemy near
    the crosshair). Saved so hitbox-relative locking, strafe-reversal and vertical-follow tests can be built later
    without analyzing the demos again; any lag assumption can be applied afterwards because target positions are
    stored as seen at each snapshot (not shifted). Rows are int16-sized integers:
      cmd_dt_ms         time between the shooter's processed inputs (0 for the first row)
      yaw/pitch_step    crosshair change since the previous row, in 1/100 deg (first row: 0)
      tgt_off_yaw/pitch target's centre (origin + 4 units) minus the crosshair, in 1/100 deg (eye -> target)
      dist              eye to target centre, units
      tgt_vz            target's vertical speed, units/s (jumps, falls, jump pads)
      hit               1 if the shooter's confirmed-hit counter rose at this snapshot (exact-aim player only)
    Segment header: t0, weapon, target Steam ID, crosshair yaw/pitch at t0 (1/100 deg), viewheight-based eye."""
    p = d.pov
    wset = set(weapons)
    segs, cur = [], None

    def close():
        if cur and len(cur['rows']) >= TRACK_MIN_SNAPS:
            segs.append(cur)

    for i in range(1, d.n):
        ok = d.full_aim(i, c) and int(p['weapon'][i]) in wset and int(p['wstate'][i]) == 3
        best = None
        if ok:
            t = int(p['t'][i])
            eye = np.array([p['ox'][i], p['oy'][i], p['oz'][i] + p['viewheight'][i]])
            pos = d.positions_at(t)
            prev = d.positions_at(t - 25)
            for e, q in pos.items():
                if e == c or not d.enemies(c, e, t):
                    continue
                v = q + np.array([0.0, 0.0, CENTER_Z]) - eye
                dist = float(np.linalg.norm(v))
                if dist > TRACK_MAX_DIST or dist < 1:
                    continue
                ty = math.degrees(math.atan2(v[1], v[0]))
                tp = -math.degrees(math.atan2(v[2], math.hypot(v[0], v[1])))
                oy, op = A.angdiff(ty, p['yaw'][i]), tp - p['pitch'][i]
                o = math.hypot(oy, op)
                if o <= TRACK_CONE and (best is None or o < best[0]):
                    vz = (q[2] - prev[e][2]) / 0.025 if e in prev else 0.0
                    best = (o, e, oy, op, dist, vz)
        if not best or (cur and (best[1] != cur['e'] or int(p['weapon'][i]) != cur['w']
                                 or not d.full_aim(i - 1, c) or int(p['t'][i]) - cur['t1'] > 25)):
            close()
            cur = None
        if not best:
            continue
        _, e, oy, op, dist, vz = best
        t = int(p['t'][i])
        if cur is None:
            cur = dict(e=e, w=int(p['weapon'][i]), t0=t, t1=t, y0=float(p['yaw'][i]), p0=float(p['pitch'][i]),
                       rows=[], ly=float(p['yaw'][i]), lp=float(p['pitch'][i]), lc=float(p['cmdTime'][i]))
            dt, sy, sp = 0, 0, 0
        else:
            dt = int(p['cmdTime'][i] - cur['lc'])
            sy = int(round(A.angdiff(p['yaw'][i], cur['ly']) * 100))
            sp = int(round((p['pitch'][i] - cur['lp']) * 100))
        cl = lambda x: max(-32767, min(32767, int(round(x))))
        hit = int('pers1' in p and p['pers1'][i] > p['pers1'][i - 1] and int(p['client'][i - 1]) == c)
        cur['rows'].append([cl(dt), cl(sy), cl(sp), cl(oy * 100), cl(op * 100), cl(dist), cl(vz), hit])
        cur['t1'], cur['ly'], cur['lp'], cur['lc'] = t, float(p['yaw'][i]), float(p['pitch'][i]), float(p['cmdTime'][i])
    close()
    out = []
    for s in segs:
        out.append(dict(t0=s['t0'], weapon=s['w'], target=d.steam_at(s['e'], s['t0']),
                        yaw0=int(round(s['y0'] * 100)), pitch0=int(round(s['p0'] * 100)), rows=pack_rows(s['rows'])))
    return out


def pack_rows(rows):
    """int16 rows -> zlib + base64 text (about 8 bytes per snapshot)."""
    import base64, zlib
    a = np.array(rows, dtype='<i2')
    return base64.b64encode(zlib.compress(a.tobytes(), 9)).decode('ascii') + ':%d' % a.shape[1]


def unpack_rows(text):
    import base64, zlib
    b, k = text.rsplit(':', 1)
    return np.frombuffer(zlib.decompress(base64.b64decode(b)), dtype='<i2').reshape(-1, int(k))
