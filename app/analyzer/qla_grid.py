"""Off-grid aim: view angle changes the player's mouse could not have produced.

A mouse turns the view in whole multiples of one step (sensitivity x m_yaw per mouse count), so with exact aim data
every move lands on that player's grid (within about 1 angle unit of rounding). An aimbot that writes the view angle
straight onto a target lands between grid lines.

Mouse acceleration (cl_mouseAccel) and similar settings stretch the step on fast moves, so off-grid moves are normal
for some players at speed. The test therefore compares each player with themselves, speed band by speed band:
moves that end on an enemy vs all their other moves at the same speed. Settings affect both alike; an aimbot only
affects the moves that end on an enemy.

Per-weapon sensitivity is handled by finding the grid separately for each weapon with enough movement.
"""
import math

import numpy as np

import qla_aim as M
import qla_style as S

TOL = 1.25            # angle units (360/65536 deg); rounding alone stays within about 1
MIN_STEP = 3.5        # smaller steps leave too little room between grid lines to judge
MIN_STRENGTH = 0.6    # the weapon's grid must be clear
MAX_CLEAN_OFF = 0.05  # and its slow ordinary moves at most 5% off-grid (zoom, accel or mixed settings fail this)
MIN_GRID_MOVES = 300
ON_U = 1.5            # move ends within 1.5 hitbox half-sizes of an enemy
BANDS = [(5, 30), (30, 80), (80, 200), (200, 500), (500, 1e9)]
GRID_VERSION = 3


def band_of(speed):
    for k, (lo, hi) in enumerate(BANDS):
        if lo <= speed < hi:
            return k
    return None


def analyze(d, c, yaw=None, landings=()):
    """Per (weapon, speed band) stratum: [on-enemy moves, off-grid among them, other moves, off-grid among them,
    flick landings, off-grid among them].

    Each weapon's grid is learned only from that weapon's moves that are NOT on an enemy (so an aimbot can't teach
    the tool its own grid), and a weapon is only judged when its grid is clear, coarse enough to judge, and clean
    on slow ordinary moves. Per-weapon sensitivity, zoom sensitivity and mouse acceleration that make a weapon's
    grid unclear simply leave that weapon out. On-enemy moves are compared with ordinary moves of the SAME weapon
    and speed, so the weapon mix of fights doesn't matter."""
    landings = set(landings)
    p = d.pov
    yaw = p['yaw'] if yaw is None else yaw
    idx = np.array([i for i in range(1, d.n) if int(p['client'][i]) == c and int(p['client'][i - 1]) == c
                    and d.full_aim(i, c) and d.full_aim(i - 1, c)], dtype=int)
    if len(idx) < 1500:
        return None
    u = ((yaw[idx] - yaw[idx - 1] + 180.0) % 360.0 - 180.0) * 65536.0 / 360.0
    dt = np.maximum(1.0, p['cmdTime'][idx] - p['cmdTime'][idx - 1]) / 1000.0
    speed = np.abs(u) * 360.0 / 65536.0 / dt
    weapons = p['weapon'][idx].astype(int)
    on = np.zeros(len(idx), dtype=bool)
    for j, i in enumerate(idx):
        if speed[j] < 5:
            continue
        for e, a in M.enemy_angles(d, i, c).items():
            dy = (a[0] - yaw[i] + 180.0) % 360.0 - 180.0
            dp = a[1] - p['pitch'][i]
            if a[4] < 2500 and max(abs(dy) / a[2], abs(dp) / a[3]) <= ON_U:
                on[j] = True
                break
    grids, skipped = {}, {}
    for w in sorted(set(weapons.tolist())):
        m = (weapons == w) & ~on & (speed >= 5)
        if m.sum() < MIN_GRID_MOVES:
            continue
        q = S.sens_quantum(np.concatenate([[0.0], np.cumsum(u[m] * 360.0 / 65536.0)]), min_n=MIN_GRID_MOVES)
        if not q:
            continue
        if q[0] < MIN_STEP or q[1] < MIN_STRENGTH:
            skipped[str(w)] = 'grid too fine or unclear (%.2f, %.2f)' % (q[0], q[1])
            continue
        slow = m & (speed < 80)
        res = np.abs(u[slow] - np.round(u[slow] / q[0]) * q[0])
        if len(res) >= 50 and float(np.mean(res > TOL)) > MAX_CLEAN_OFF:
            skipped[str(w)] = 'ordinary moves too often off-grid (%.0f%%)' % (100 * float(np.mean(res > TOL)))
            continue
        grids[w] = q
    # a second regular grid (zoom sensitivity, a per-weapon setting) is a setting, not a bot: a bot's moves land at
    # random between grid lines. If the moves off the main grid themselves fall on a clear grid, accept that grid
    # too, or leave the weapon out when that grid is too fine to judge.
    second = {}
    groups = {}
    for w, q in grids.items():
        groups.setdefault(round(q[0], 1), []).append(w)
    for qkey, ws in groups.items():
        q = grids[ws[0]]
        m = np.isin(weapons, ws) & (speed >= 5)
        offm = m & (np.abs(u - np.round(u / q[0]) * q[0]) > TOL) & (np.abs(u) < 400)
        uu = u[offm]
        if len(uu) < 30:
            continue
        qs = np.arange(1.0, max(1.5, q[0] - 0.2), 0.01)
        R = np.array([abs(np.exp(2j * np.pi * uu / x).mean()) for x in qs])
        if R.max() < 0.7:
            continue
        # whole fractions of the true step fit equally well, so take the largest step that fits about as well
        k = max(i for i in range(len(qs)) if R[i] >= 0.9 * R.max())
        for w in ws:
            if qs[k] >= MIN_STEP:
                second[w] = float(qs[k])
            else:
                skipped[str(w)] = 'second fine grid, likely zoom (%.2f)' % qs[k]
                del grids[w]
    strata = {}
    ctrl_seq = []   # off-grid flags of ordinary moves, in time order (to measure how bursty they are)
    for j, i in enumerate(idx):
        w = int(weapons[j])
        q = grids.get(w)
        if not q or speed[j] < 5:
            continue
        b = band_of(speed[j])
        if b is None:
            continue
        off = abs(u[j] - round(u[j] / q[0]) * q[0]) > TOL
        if off and w in second:
            off = abs(u[j] - round(u[j] / second[w]) * second[w]) > TOL
        s6 = strata.setdefault('%d:%d' % (w, b), [0, 0, 0, 0, 0, 0])
        if i in landings or i - 1 in landings:
            s6[4] += 1
            s6[5] += int(off)
        if on[j]:
            s6[0] += 1
            s6[1] += int(off)
        else:
            s6[2] += 1
            s6[3] += int(off)
            ctrl_seq.append(int(off))
    if not strata:
        return dict(step=None, strength=None, weapon_steps={}, second_steps={}, skipped=skipped, strata={}, disp=1.0,
                    version=GRID_VERSION)
    main = max(grids.items(), key=lambda kv: (weapons == kv[0]).sum())[1]
    return dict(step=main[0], strength=main[1], weapon_steps={str(w): q[0] for w, q in grids.items()},
                second_steps={str(w): x for w, x in second.items()},
                skipped=skipped, strata=strata, disp=dispersion(ctrl_seq), disp_n=len(ctrl_seq), version=GRID_VERSION)


def dispersion(seq, block=20):
    """How bursty off-grid moves are: variance / mean of counts in blocks of 20 consecutive moves (1 = random)."""
    x = [sum(seq[i:i + block]) for i in range(0, len(seq) - block + 1, block)]
    if len(x) < 10:
        return 1.0
    m = sum(x) / len(x)
    if m <= 0:
        return 1.0
    v = sum((a - m) ** 2 for a in x) / (len(x) - 1)
    return max(1.0, v / m)


def pool(items):
    """Sum strata across demos. Returns (strata list, burstiness)."""
    out = {}
    dn = sum(it.get('disp_n', 0) for it in items)
    disp = (sum(it.get('disp', 1.0) * it.get('disp_n', 0) for it in items) / dn) if dn else 1.0
    for it in items:
        for k, s6 in (it.get('strata') or {}).items():
            o = out.setdefault(k, [0, 0, 0, 0, 0, 0])
            for x in range(6):
                o[x] += s6[x]
    return [[k] + v for k, v in out.items()], disp


LOCK_BANDS = (0, 1)   # 5-80 deg/s
MIN_RATIO = 3.0       # off-grid on enemies at least 3x the player's own normal rate (and statistically clear)


def combined(strata, disp=1.0):
    """Both tests (all on-enemy moves; flick landings only), each against the same weapon and speed. Returns the
    stronger one, corrected for using two. Counts are divided by the player's burstiness so clustered off-grid
    moves aren't treated as independent."""
    def side(n_i, k_i, bands):
        st = [s[1:] for s in strata if int(s[0].split(':')[1]) in bands]
        k = sum(s[k_i] for s in st)
        n = sum(s[n_i] for s in st)
        e = sum(s[n_i] * (s[3] + 1.0) / (s[2] + 2.0) for s in st)
        p = poisson_sf(int(round(k / disp)), e / disp)
        if n and k < MIN_RATIO * e:
            p = max(p, 0.5)
        return dict(k=k, e=e, n=n, p=p)
    # a lock-on bot shows in slow tracking moves, where mouse acceleration barely bends the grid;
    # snaps are fast by nature, so the snap test uses every speed
    lock = dict(side(0, 1, LOCK_BANDS), kind='moves')
    snap = dict(side(4, 5, range(len(BANDS))), kind='snaps')
    best = min((lock, snap), key=lambda t: t['p'])
    return dict(best, p=min(1.0, 2 * best['p']), other=snap if best is lock else lock, disp=round(disp, 2))


def poisson_sf(k, mu):
    """P(X >= k) for X ~ Poisson(mu). Sums the upper tail directly (v0.18.3): the old 1 - P(X < k) lost all
    precision below about 1e-9 (results there were too small, even 0). Same values to 13 digits above that."""
    if k <= 0:
        return 1.0
    if mu <= 0:
        return 0.0
    lm = math.log(mu)
    j = k
    term = math.exp(-mu + k * lm - math.lgamma(k + 1))
    total = term
    while True:
        j += 1
        term *= mu / j
        total += term
        if j > mu and term < total * 1e-17:
            break
    return min(1.0, total)
