"""Target switching (EXPERIMENTAL, not used in flag levels).

While a player is tracking one enemy (A), a second visible enemy (B) comes close to the crosshair. Does the aim
leave A for B, and if so, how?

For every such opportunity these moments are recorded separately (server time, 25 ms snapshots):
  visible   when B last came into view (up to 2 s back; earlier = "already in view")
  near      when B came within 6 degrees of the crosshair (edge of B's hitbox)
  crossover when B's hitbox became closer to the crosshair than A's
  start     when the aim first clearly turned toward B (B closing in, A falling behind, two snapshots in a row)
  on        when the crosshair reached B's hitbox and stayed (150 ms)
Measurements:
  switch rate         share of opportunities where the aim moved to B
  start vs crossover  a "nearest target" aimbot turns at the crossover itself; people turn earlier (they saw B
                      coming) or later (reaction time), spread out. Reported with the 25 ms sampling as +-25 ms.
  precision after     how tightly the crosshair stays on B for 300 ms after reaching it (hitbox half-sizes)
  reversal response   if B changes direction within 1 s, how soon the crosshair follows the new direction
Ambiguous cases are kept out: A and B overlapping on screen, A dying or vanishing, B hidden (when the map is
known), gaps in the exact aim data. Only exact-aim players (recorder or spectated player) can be measured.
"""
import math

import numpy as np

import qla_analyze as A
import qla_aim as M

VERSION = 2            # v0.17.1: real timestamps, a check that the aim really followed B, vertical reversals

# Every timing value in one place, so validate.py can test how much the results depend on them.
DEFAULTS = dict(TRACK_MS=200, WINDOW_MS=800, HOLD_MS=150, POST_MS=300, rules='v2')
TRACK_U = 1.5          # on A: within 1.5 hitbox half-sizes
TRACK_MS = 200         # ... for at least 200 ms before an opportunity can start
NEAR_DEG = 6.0         # B's hitbox edge within 6 degrees of the crosshair
WINDOW_MS = 800        # watch for a switch this long after B comes near
ACQ_U = 1.2            # on B
HOLD_MS = 150          # ... and staying there
POST_MS = 300          # precision measured over this long after reaching B
GEO_MS = 50            # "turned at the crossover": start within 0-50 ms after it
START_DEGS = 40.0      # aim moving toward B at 40+ deg/s beyond following A, two snapshots in a row = switch started
MAX_DIST = 2500.0


def _frame(d, c, i, shift=0):
    """Enemies around the crosshair at snapshot i: e -> (dy, dp, hw, hh, u, edge, yaw, pitch).
    shift moves enemy positions in time (negative control: breaks any real link between aim and enemy)."""
    p = d.pov
    j = i + shift
    if j < 0 or j >= d.n:
        return {}
    t = int(p['t'][j])
    pos = d.positions_at(t)
    out = {}
    for e, q in (pos or {}).items():
        if e == c or not d.enemies(c, e, t):
            continue
        a = M.target_angles(d, i, q)
        if a[4] > MAX_DIST:
            continue
        dy, dp = M.rel(d, i, a)
        hw, hh = a[2], a[3]
        u = max(abs(dy) / hw, abs(dp) / hh)
        edge = math.hypot(max(0.0, abs(dy) - hw), max(0.0, abs(dp) - hh))
        out[e] = (dy, dp, hw, hh, u, edge, a[0], a[1], q)
    return out


def analyze(d, c, bsp=None, shift=0, frames=None, params=None):
    """Opportunities and switches for exact-aim client c. Returns dict(events=[...], vis_checked=bool).
    params: overrides of DEFAULTS (rules='v1' reproduces v0.17.0 exactly, for comparison)."""
    P = dict(DEFAULTS, **(params or {}))
    p = d.pov
    idx = [i for i in range(d.n) if int(p['client'][i]) == c and d.full_aim(i, c)]
    if len(idx) < 400:
        return dict(events=[], vis_checked=bsp is not None)
    F = frames if frames is not None else {}
    for i in idx:
        if i not in F:
            F[i] = _frame(d, c, i, shift)
    ok = set(idx)

    def eye(i):
        return np.array([p['ox'][i], p['oy'][i], p['oz'][i] + p['viewheight'][i]])

    def visible(i, e):
        if bsp is None:
            return None
        f = F.get(i) or {}
        if e not in f:
            return False
        return M.visible(bsp, eye(i), f[e][8])

    events = []
    track_e, track_since, miss = None, None, 0
    busy_until = -1
    k = 0
    while k < len(idx):
        i = idx[k]
        f = F[i]
        # who is being tracked
        on = [e for e, v in f.items() if v[4] <= TRACK_U]
        if track_e is not None and track_e in on:
            miss = 0
        elif track_e is not None and miss < 1 and track_e in f:
            miss += 1
        else:
            track_e = min(on, key=lambda e: f[e][4]) if on else None
            track_since = int(p['t'][i]) if track_e is not None else None
            miss = 0
        if (track_e is None or int(p['t'][i]) - track_since < P['TRACK_MS'] or i <= busy_until
                or k == 0 or idx[k - 1] != i - 1):
            k += 1
            continue
        # a competing enemy comes near
        cands = [e for e, v in f.items() if e != track_e and v[5] <= NEAR_DEG]
        if not cands:
            k += 1
            continue
        b = min(cands, key=lambda e: f[e][5])
        ev = _follow(d, c, F, ok, i, track_e, b, visible, P)
        if ev is not None:
            events.append(ev)
            busy_until = ev['_end']
        k += 1
    for ev in events:
        ev.pop('_end', None)
    return dict(events=events, vis_checked=bsp is not None, rules=P['rules'])


def _follow(d, c, F, ok, i0, a, b, visible, P=None):
    """Watch one opportunity from snapshot i0 (B just came near while tracking A)."""
    P = P or dict(DEFAULTS)
    v2 = P['rules'] != 'v1'
    p = d.pov
    t0 = int(p['t'][i0])
    ev = dict(t=t0, a=a, b=b, outcome='stayed', t_vis=None, t_x=None, t_start=None, t_on=None, err=None, rev=None,
              rev_v=None, follow=None, amb=None)
    v0 = visible(i0, b)
    if v0 is False:
        return None                          # B hidden: not an opportunity a fair player could take
    # when did B come into view (looking back up to 2 s)
    if v0:
        j = i0
        while j - 2 in ok and t0 - int(p['t'][j - 2]) <= 2000 and visible(j - 2, b):
            j -= 2
        ev['t_vis'] = int(p['t'][j]) if t0 - int(p['t'][j]) < 2000 else None   # None = in view for 2 s+
    end = i0
    on_run = 0
    prev = None
    prev_closing = False
    first_t = None
    i_on = None
    ovl, n_win = set(), 0
    i = i0
    on_t0 = None
    while i in ok and int(p['t'][i]) - t0 <= P['WINDOW_MS'] + P['HOLD_MS']:
        f = F[i]
        end = i
        if a not in f:
            ev['amb'] = 'first target died or vanished'
            break
        if b not in f:
            ev['amb'] = 'second target vanished'
            break
        A_, B_ = f[a], f[b]
        tt = int(p['t'][i])
        n_win += 1
        # overlapping on screen: which one the aim is on is unclear at that moment (checked at the end)
        if abs(A_[0] - B_[0]) < A_[2] + B_[2] and abs(A_[1] - B_[1]) < A_[3] + B_[3]:
            ovl.add(tt)
        if ev['t_x'] is None and (B_[5], B_[4]) < (A_[5], A_[4]):
            ev['t_x'] = tt
        if prev is not None and ev['t_start'] is None:
            # the crosshair's own movement, minus enemy A's movement across the screen: when tracking A this is near
            # zero; when the aim leaves A for B it points toward B. Independent of where B itself is heading.
            dt = max(1e-3, (p['cmdTime'][i] - p['cmdTime'][i - 1]) / 1000.0)
            vx = A.angdiff(float(p['yaw'][i]), float(p['yaw'][i - 1])) - A.angdiff(A_[6], prev[0][6])
            vy = float(p['pitch'][i] - p['pitch'][i - 1]) - (A_[7] - prev[0][7])
            bx, by = A.angdiff(B_[6], float(p['yaw'][i])), B_[7] - float(p['pitch'][i])
            bn = math.hypot(bx, by) or 1.0
            toward = (vx * bx + vy * by) / bn / dt          # deg/s of aim movement toward B, beyond following A
            if toward >= START_DEGS:
                if not prev_closing:
                    first_t = int(p['t'][i - 1])            # movement began in the interval ending at snapshot i
                # confirmed by a second snapshot of it, or by arriving on B right away (a snap)
                if prev_closing or B_[4] <= ACQ_U:
                    ev['t_start'] = first_t
                prev_closing = True
            else:
                prev_closing = False
        if B_[4] <= ACQ_U and A_[4] > TRACK_U:
            on_run += 1
            if on_run == 1:
                on_t0 = tt
            # v2: real elapsed time (a snapshot covers about 25 ms); v1 (v0.17.0): snapshot count x 25 ms
            held = (tt - on_t0 + 25) if v2 else on_run * 25
            if held >= P['HOLD_MS'] and ev['t_on'] is None:
                ev['t_on'] = on_t0 if v2 else int(p['t'][i - on_run + 1])
                ev['outcome'] = 'switched'
                i_on = i - on_run + 1
                break
        else:
            on_run = 0
        prev = (A_, B_)
        i += 1
    if not ev['amb']:
        if ev['outcome'] == 'switched' and (ev['t_on'] in ovl or (ev['t_start'] is not None and ev['t_start'] in ovl)):
            ev['amb'] = 'targets overlapped as the aim moved'
        elif ev['outcome'] != 'switched' and n_win and len(ovl) > 0.5 * n_win:
            ev['amb'] = 'targets overlapped most of the time'
    if ev['amb']:
        ev['outcome'] = 'ambiguous'
    elif ev['outcome'] == 'switched':
        # precision after reaching B, and response to B changing direction
        us = []
        j = i_on
        while j in ok and int(p['t'][j]) - ev['t_on'] <= P['POST_MS'] and b in F[j]:
            us.append(F[j][b][4])
            j += 1
        ev['err'] = round(float(np.mean(us)), 3) if len(us) >= max(2, P['POST_MS'] // 50) else None
        if v2:
            ev['follow'] = _follow_gain(d, F, ok, i_on, b, P['POST_MS'])
            # was B really the target? Either the aim visibly set off toward B, or it then moved WITH B
            moving = ev['follow'] is not None
            if ev['t_start'] is None and not (moving and ev['follow'] >= FOLLOW_MIN):
                ev['amb'] = 'not clearly aimed at the second enemy'
                ev['outcome'] = 'ambiguous'
        ev['rev'] = _reversal(d, F, ok, i_on, b, axis=0, timed=v2)
        if v2:
            ev['rev_v'] = _reversal(d, F, ok, i_on, b, axis=1, timed=True)
        end = max(end, j)
    ev['_end'] = end
    if ev['t_start'] is not None and ev['t_x'] is not None:
        ev['start_vs_x'] = ev['t_start'] - ev['t_x']
    return ev


FOLLOW_MIN = 0.5      # the aim moved with B at least half as much as B moved across the screen
FOLLOW_SPEED = 10.0   # deg/s: below this B is nearly still, and following can't be told from resting there


def _follow_gain(d, F, ok, i_on, b, post_ms):
    """How much the crosshair moved WITH B after reaching it: 1 = exactly with it, 0 = not at all.
    None if B was nearly still over the window (then moving "with" it can't be told from resting on it)."""
    p = d.pov
    t_on = int(p['t'][i_on])
    num = den = path = 0.0
    t_first = t_last = None
    j = i_on
    while j + 1 in ok and int(p['t'][j + 1]) - t_on <= max(post_ms, 300) and b in F[j] and b in F[j + 1]:
        by = A.angdiff(F[j + 1][b][6], F[j][b][6])
        bp = F[j + 1][b][7] - F[j][b][7]
        cy = A.angdiff(float(p['yaw'][j + 1]), float(p['yaw'][j]))
        cp = float(p['pitch'][j + 1] - p['pitch'][j])
        num += cy * by + cp * bp
        den += by * by + bp * bp
        path += math.hypot(by, bp)
        t_first = t_first if t_first is not None else int(p['t'][j])
        t_last = int(p['t'][j + 1])
        j += 1
    if t_first is None or t_last <= t_first or den <= 0:
        return None
    if path / ((t_last - t_first) / 1000.0) < FOLLOW_SPEED:
        return None
    return round(num / den, 3)


def _reversal(d, F, ok, i_on, b, axis=0, timed=True):
    """If B reverses direction within 1 s after the switch (axis 0: sideways, 1: up/down), ms until the
    crosshair's motion reverses too. timed=False reproduces v0.17.0 (snapshot count x 25 ms, sideways only)."""
    p = d.pov
    t_on = int(p['t'][i_on])
    ys = []
    j = i_on
    while j in ok and int(p['t'][j]) - t_on <= 1000 and b in F[j]:
        if axis == 0:
            ys.append((int(p['t'][j]), F[j][b][6], float(p['yaw'][j])))
        else:
            ys.append((int(p['t'][j]), F[j][b][7], float(p['pitch'][j])))
        j += 1
    if len(ys) < 12:
        return None
    diff = (lambda x, y: A.angdiff(x, y)) if axis == 0 else (lambda x, y: x - y)
    tv = [diff(ys[k + 1][1], ys[k][1]) for k in range(len(ys) - 1)]     # target's movement per snapshot
    cv = [diff(ys[k + 1][2], ys[k][2]) for k in range(len(ys) - 1)]     # crosshair's movement per snapshot
    thr = 0.3 if axis == 0 else 0.2
    for k in range(2, len(tv) - 3):
        if tv[k - 1] * tv[k] < 0 and abs(tv[k - 2]) > thr and abs(tv[k + 1]) > thr and tv[k - 2] * tv[k + 1] < 0:
            new = 1 if tv[k + 1] > 0 else -1
            for m in range(k, min(len(cv), k + 12)):
                if cv[m] * new > thr / 2 and (m + 1 >= len(cv) or cv[m + 1] * new > 0):
                    return (ys[m][0] - ys[k][0]) if timed else (m - k) * 25
            return 300
    return None


TIGHT_U = 0.3         # "locked on": within 0.3 hitbox half-sizes of B's center on average for 300 ms after the switch
GEO_LO = -25          # start counted as "at the crossover" from 25 ms before (sampling) ...
GEO_HI = 75           # ... to 75 ms after it


def inject_switcher(d, c, res, rng, delay=(0, 0), share=1.0, sticky=False, smooth=1.0, hold_ms=400,
                    offset_sd=0.0, jitter_sd=0.0, overshoot=0.0):
    """Simulated target-switching aimbot on top of the player's real aim: on opportunities where the second enemy
    became the closer one, the view moves onto it `delay` ms after that moment (sticky: only once it is less than
    half as far as the first) and follows it for hold_ms.
      smooth     1 = jumps there in one step; e.g. 0.35 = covers 35% of the remaining distance each snapshot
      offset_sd  aims at a point off the center (fixed for each switch, in hitbox half-sizes), like a bot set to a
                 random bone or a human-looking offset
      jitter_sd  wobble every snapshot (hitbox half-sizes)
      overshoot  passes the target by this share of the move, then corrects back (looks like a human flick)
    Modifies d.pov yaw/pitch in place; returns how many switches were injected."""
    p = d.pov
    n = 0
    for ev in res['events']:
        if ev['outcome'] == 'ambiguous' or ev['t_x'] is None or rng.random() >= share:
            continue
        t_go = ev['t_x']
        i = d.pov_index.get(t_go)
        if i is None:
            continue
        if sticky:
            j, found = i, False
            while j < d.n and int(p['t'][j]) - t_go <= WINDOW_MS:
                f = _frame(d, c, j)
                if ev['a'] in f and ev['b'] in f and f[ev['b']][5] < 0.5 * f[ev['a']][5]:
                    found = True
                    break
                j += 1
            if not found:
                continue
            i = j
        i += int(round(rng.uniform(*delay) / 25.0))
        if i >= d.n:
            continue
        t_start = int(p['t'][i])
        ox, oy = rng.normal(0, offset_sd), rng.normal(0, offset_sd)
        sy, sp = float(p['yaw'][i]), float(p['pitch'][i])
        y0, p0 = sy, sp
        arrived = 0
        j = i
        while j < d.n and int(p['t'][j]) - t_start <= hold_ms and int(p['client'][j]) == c and d.full_aim(j, c):
            f = _frame(d, c, j)
            if ev['b'] not in f:
                break
            fb = f[ev['b']]
            gy = fb[6] + (ox + rng.normal(0, jitter_sd)) * fb[2]
            gp = fb[7] + (oy + rng.normal(0, jitter_sd)) * fb[3]
            if overshoot and arrived < 2:
                gy += A.angdiff(gy, y0) * overshoot
                gp += (gp - p0) * overshoot
            k = 1.0 if smooth >= 1 else smooth
            sy = sy + A.angdiff(gy, sy) * k
            sp = sp + (gp - sp) * k
            if abs(A.angdiff(gy, sy)) < fb[2] * 1.5:
                arrived += 1
            p['yaw'][j] = sy + rng.normal(0, 0.05)
            p['pitch'][j] = sp + rng.normal(0, 0.05)
            j += 1
        n += 1
    return n


def summary(res):
    """Pooled numbers for one player in one demo (summed across demos later)."""
    evs = res['events']
    good = [e for e in evs if e['outcome'] != 'ambiguous']
    sw = [e for e in good if e['outcome'] == 'switched']
    crossed = [e for e in good if e['t_x'] is not None]
    sx = [e['start_vs_x'] for e in sw if e.get('start_vs_x') is not None]
    return dict(n=len(good), amb=len(evs) - len(good), sw=len(sw), crossed=len(crossed),
                crossed_sw=sum(1 for e in crossed if e['outcome'] == 'switched'),
                geo=sum(1 for e in sw if e.get('start_vs_x') is not None and GEO_LO <= e['start_vs_x'] <= GEO_HI),
                tight=sum(1 for e in sw if e['err'] is not None and e['err'] <= TIGHT_U), sx=sx[:200],
                rev_v=[e['rev_v'] for e in sw if e.get('rev_v') is not None][:200],
                follow=[e['follow'] for e in sw if e.get('follow') is not None][:200], rules=res.get('rules', 'v2'),
                err=[e['err'] for e in sw if e['err'] is not None][:200],
                rev=[e['rev'] for e in sw if e['rev'] is not None][:200],
                vis_checked=res['vis_checked'], v=VERSION)


def examples(res, n=4):
    """The switches that started closest to the crossover, for replays."""
    sw = [e for e in res['events'] if e['outcome'] == 'switched' and e.get('start_vs_x') is not None]
    sw.sort(key=lambda e: abs(e['start_vs_x'] - 25))
    return sw[:n]


def pool(summaries):
    out = dict(n=0, amb=0, sw=0, crossed=0, crossed_sw=0, geo=0, tight=0, sx=[], err=[], rev=[], rev_v=[], follow=[],
               demos=0, vis=0)
    for s in summaries:
        if not s:
            continue
        out['demos'] += 1
        out['vis'] += int(bool(s.get('vis_checked')))
        for k in ('n', 'amb', 'sw', 'crossed', 'crossed_sw', 'geo', 'tight'):
            out[k] += s.get(k, 0)
        for k in ('sx', 'err', 'rev', 'rev_v', 'follow'):
            out[k] += s.get(k) or []
    return out


def med(xs):
    return float(np.median(xs)) if xs else None
