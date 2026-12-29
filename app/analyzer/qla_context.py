"""Evidence context for through-wall moments (v0.18.1): what the player could plausibly see or hear, and what their
teammates could see. Display only: nothing here feeds a check, a threshold or a score.

Every item says where it came from:
  recorded       an event stored in the demo (a sound event, a rail trail, an explosion)
  reconstructed  worked out from recorded positions and the map (line of sight, distances)
  estimated      a Quake 3-derived model (sound level and left/right balance), not verified on Quake Live yet
  unknown        the demo does not hold the data (voice chat, players outside the recording, client settings)

Sound model (Quake 3 engine source, snd_dma.c): full volume within 80 units, then a straight-line fade to silence at
1,330 units; no muffling by walls; stereo only (left/right), so front and back sound alike. Quake Live's own engine
is closed, so these are labeled "Q3-derived estimates" everywhere they appear.
"""
import bisect, csv, math, os

import numpy as np

CTX_VERSION = 2   # v2 (0.18.7): team messages before and during the moment
FULL_VOL = 80.0
ATTEN = 0.0008                 # 1 / 1250: silent at 1,330 units
HEAR_DIST = FULL_VOL + 1.0 / ATTEN
SOUND_BEFORE_MS = 10000        # target sounds shown from 10 s before the episode
SIGHT_BEFORE_MS = 5000         # teammate sight and weapon effects from 5 s before
RUN_SPEED = 250.0              # units/s on the ground: running (walking is about 160, and silent by design)
QUIET_MIN_MS = 1000            # running this long with no footstep event recorded is noted
MATE_STEP = 4                  # teammate sight checked every 4 snapshots (100 ms)
MATE_FOV = 65.0                # half field of view assumed for "in their view" (about 130 deg; client setting unknown)
NEAR_TARGET = 400.0            # explosions this close to the hidden target are shown (owner is not in the demo)
ENTITY_NONE = 1023

SOUND_NAMES = {1: 'footstep', 2: 'footstep', 3: 'splash', 4: 'wading', 5: 'swimming', 6: 'landing', 7: 'landing',
               8: 'landing', 9: 'jump pad', 10: 'jump', 18: 'weapon switch', 20: 'firing', 21: 'item use', 53: 'pain',
               54: 'death', 55: 'death', 56: 'death'}
FOOTSTEPS = (1, 2)
IMPACTS = {45: 'bullet hit', 46: 'bullet hit', 47: 'explosion', 48: 'explosion', 49: 'explosion'}


def level(dist):
    """Q3-derived relative level, 0..1 (1 = full volume)."""
    return max(0.0, min(1.0, 1.0 - max(0.0, dist - FULL_VOL) * ATTEN))


def balance(listener_yaw, ear, src):
    """-1 = fully right, +1 = fully left, 0 = centred (in front OR behind: stereo can't tell)."""
    b = math.degrees(math.atan2(src[1] - ear[1], src[0] - ear[0]))
    rel = (b - listener_yaw + 180.0) % 360.0 - 180.0
    return math.sin(math.radians(rel))


def _wrap(a):
    return (a + 180.0) % 360.0 - 180.0


# ---------------------------------------------------------------------------------------------------------------
# Demo data the main reader does not keep

def load_extra(d, ext_dir):
    """Reads (once per demo) the sound events sent as separate events (a player's second event in one server frame
    goes out this way: many footsteps and shots), explosions and bullet impacts, and ground contact per player."""
    if getattr(d, '_ctx_extra', None) is not None:
        return d._ctx_extra
    sounds, impacts = [], []
    p = os.path.join(ext_dir, 'events.csv')
    if os.path.exists(p):
        with open(p, encoding='utf-8', errors='replace') as f:
            for r in csv.DictReader(f):
                ev = int(r['event']) & ~0x300
                t = int(r['t'])
                pos = (float(r['ox']), float(r['oy']), float(r['oz']))
                if ev in SOUND_NAMES and int(r['clientNum']) < 64:
                    sounds.append((t, int(r['clientNum']), ev) + pos)
                elif ev in IMPACTS:
                    impacts.append((t, ev) + pos)
    ground = {}
    p = os.path.join(ext_dir, 'ents.csv')
    if os.path.exists(p):
        with open(p, encoding='utf-8', errors='replace') as f:
            rd = csv.reader(f)
            h = next(rd)
            ix = {k: i for i, k in enumerate(h)}
            gi = ix.get('groundEnt')
            for r in rd:
                num = int(r[ix['num']])
                if num >= 64:
                    continue
                g = int(r[gi]) if gi is not None and r[gi] not in ('', None) else -1
                ground.setdefault(num, []).append((int(r[ix['t']]), float(r[ix['x']]), float(r[ix['y']]),
                                                   float(r[ix['z']]), g != ENTITY_NONE and g >= 0))
    d._ctx_extra = dict(sounds=sorted(sounds), impacts=sorted(impacts), ground=ground)
    return d._ctx_extra


class Ear:
    """Where the listener's ears were, and which way they faced, at any server time."""

    def __init__(self, d, c, coarse):
        self.d, self.c, self.coarse = d, c, coarse
        self.ts = d.pov['t']

    def at(self, t):
        d, p = self.d, self.d.pov
        k = int(np.searchsorted(self.ts, t))
        for j in (k, k - 1, k + 1, k - 2, k + 2):
            if not (0 <= j < d.n) or abs(int(self.ts[j]) - t) > 60:
                continue
            if not self.coarse:
                if int(p['client'][j]) == self.c:
                    return np.array([p['ox'][j], p['oy'][j], p['oz'][j] + p['viewheight'][j]]), float(p['yaw'][j])
            else:
                r = d.ents.get(int(self.ts[j]), {}).get(self.c)
                if r is not None:
                    return r[0] + np.array([0.0, 0.0, 26.0]), float(r[1])
        return None, None


def _owner_ok(d, slot, t, steam):
    return not steam or d.owner(slot, t) in ('', steam)


# ---------------------------------------------------------------------------------------------------------------

def build(d, bsp, ext_dir, c, coarse, target, tm, ep, win):
    """Context for one through-wall moment. c: listener id, target: target id, tm: the replay's zero (server ms),
    ep: [start, end] of the episode, win: [first, last] replay frame (server ms). Times in the result are relative
    to tm."""
    import qla_aim as M
    X = load_extra(d, ext_dir)
    ear = Ear(d, c, coarse)
    slot = target % 64
    steam = d.owner(slot, tm)
    lo_s, lo_v, hi = ep[0] - SOUND_BEFORE_MS, ep[0] - SIGHT_BEFORE_MS, win[1]
    R = lambda t: int(t - tm)  # noqa: E731
    out = dict(v=CTX_VERSION, model='Q3-derived estimate', target_steam=steam, limits=[])

    # --- target sounds: both kinds of recorded sound events, attributed by Steam ID at the time
    raw = [(t, s, ev, x, y, z, 'entity event') for t, s, ev, x, y, z in d.ent_sounds if s == slot and lo_s <= t <= hi]
    raw += [(t, s, ev, x, y, z, 'separate event') for t, s, ev, x, y, z in X['sounds'] if s == slot and lo_s <= t <= hi]
    raw.sort()
    sounds, other_owner, far = [], 0, 0
    seen_keys = set()
    for t, s, ev, x, y, z, src in raw:
        if (t, ev) in seen_keys:       # the same event seen twice (it can't be: but never count one sound twice)
            continue
        seen_keys.add((t, ev))
        if not _owner_ok(d, s, t, steam):
            other_owner += 1
            continue
        e_pos, yaw = ear.at(t)
        if e_pos is None:
            sounds.append([R(t), SOUND_NAMES.get(ev, 'sound'), None, None, None, src])
            continue
        dist = float(np.linalg.norm(np.array([x, y, z]) - e_pos))
        if dist > 2.5 * HEAR_DIST:
            far += 1
            continue
        sounds.append([R(t), SOUND_NAMES.get(ev, 'sound'), round(dist), round(level(dist), 2),
                       round(balance(yaw, e_pos, (x, y)), 2), src])
    out['sounds'] = sounds
    pov_slot = {int(x) % 64 for x in d.pov['client'][max(0, d.pov_index.get(tm, 0) - 40):d.pov_index.get(tm, 0) + 40]}
    if slot in pov_slot and not sounds:
        out['sounds_unknown'] = True
        out['limits'].append("the target is the recording player: their own sounds are not stored as events")
    out['sounds_far'] = far
    out['other_owner'] = other_owner
    # what the older count (entity events only) would have said about "silent" (2 s before to the end)
    def heard(lst):
        return any(ep[0] - 2000 <= tm + x[0] <= ep[1] and x[3] and x[3] > 0 for x in lst)
    out['silent_old'] = not heard([x for x in sounds if x[5] == 'entity event'])
    out['silent_full'] = not heard(sounds)

    # --- other sounds in range during the replay (noise that could mask a footstep; information only)
    env = []
    for t, s, ev, x, y, z in list(d.ent_sounds) + X['sounds']:
        if not (win[0] <= t <= win[1]) or s == slot or s == c % 64:
            continue
        e_pos, _ = ear.at(t)
        if e_pos is None:
            continue
        lv = level(float(np.linalg.norm(np.array([x, y, z]) - e_pos)))
        if lv > 0:
            env.append([R(t), round(lv, 2), 'player'])
    for t, ev, x, y, z in X['impacts']:
        if win[0] <= t <= win[1]:
            e_pos, _ = ear.at(t)
            if e_pos is not None:
                lv = level(float(np.linalg.norm(np.array([x, y, z]) - e_pos)))
                if lv > 0:
                    env.append([R(t), round(lv, 2), IMPACTS[ev]])
    out['env'] = sorted(env)[:400]

    # --- running with no footstep event recorded
    steps = sorted(tm + x[0] for x in sounds if x[1] == 'footstep')
    g = [r for r in X['ground'].get(slot, []) if lo_v <= r[0] <= hi]
    quiet, cur = [], None
    for a, b in zip(g, g[1:]):
        dt = (b[0] - a[0]) / 1000.0
        if dt <= 0 or dt > 0.08:
            cur = None
            continue
        run = a[4] and b[4] and math.hypot(b[1] - a[1], b[2] - a[2]) / dt >= RUN_SPEED
        k = bisect.bisect_left(steps, a[0])
        step_here = k < len(steps) and steps[k] <= b[0]
        if run and not step_here:
            if cur is None:
                cur = [a[0], b[0]]
            else:
                cur[1] = b[0]
        else:
            if cur and cur[1] - cur[0] >= QUIET_MIN_MS:
                quiet.append([R(cur[0]), R(cur[1])])
            cur = None
    if cur and cur[1] - cur[0] >= QUIET_MIN_MS:
        quiet.append([R(cur[0]), R(cur[1])])
    out['quiet'] = quiet
    if not g:
        out['limits'].append('target movement not in this demo for the footstep check')

    # --- weapon effects the listener could see: the target's rail trails, explosions near the target
    eff = []
    for rl in d.rails:
        if rl['shooter'] != slot or not (lo_v <= rl['t'] <= hi) or not _owner_ok(d, slot, rl['t'], steam):
            continue
        e_pos, _ = ear.at(rl['t'])
        vis = frac = None
        if e_pos is not None and bsp is not None:
            a, b = rl['start'], rl['end']
            n = int(min(60, max(2, np.linalg.norm(b - a) / 48)))
            pts = [a + (b - a) * (k / n) for k in range(n + 1)]
            ok = [bsp.visible_any(e_pos, [q]) for q in pts]
            vis, frac = any(ok), round(sum(ok) / len(ok), 2)
        eff.append([R(rl['t']), 'rail trail', vis, frac, [round(float(rl['start'][0])), round(float(rl['start'][1])),
                                                         round(float(rl['end'][0])), round(float(rl['end'][1]))],
                    'recorded event, matched to the target'])
    for t, ev, x, y, z in X['impacts']:
        if ev not in (47, 48, 49) or not (lo_v <= t <= hi):
            continue
        q = d.positions_at(t).get(target)
        if q is None or float(np.linalg.norm(q - np.array([x, y, z]))) > NEAR_TARGET:
            continue
        e_pos, _ = ear.at(t)
        vis = bool(bsp.visible_any(e_pos, [np.array([x, y, z + 8.0])])) if (e_pos is not None and bsp is not None) else None
        eff.append([R(t), 'explosion near target', vis, None, [round(x), round(y)],
                    'recorded event; who fired it is not in the demo'])
    out['effects'] = sorted(eff, key=lambda x: x[0])

    # --- teammates who could see the target (line of sight from their position; voice chat is never recorded)
    out['mates'] = None
    if getattr(d, 'team_mode', False):
        team = d.team_at(c % 64, tm)
        roster = [s for s in getattr(d, 'pinfo', {}) if s != c % 64 and s != slot and d.team_at(s, tm) == team]
        contacts, seen_mates = {}, set()
        ts = [int(x) for x in d.pov['t'] if lo_v <= int(x) <= hi][::MATE_STEP]
        for t in ts:
            pos = d.positions_at(t)
            q = pos.get(target)
            if q is None:
                continue
            for m, mp in pos.items():
                if m % 64 == c % 64 or m == target or m % 64 not in roster:
                    continue
                seen_mates.add(m % 64)
                eye = mp + np.array([0.0, 0.0, 26.0])
                if bsp is None or not M.visible(bsp, eye, q):
                    continue
                r = d.ents.get(t, {}).get(m)
                yaw = r[1] if r is not None else None
                if yaw is None:
                    i = d.pov_index.get(t)
                    if i is not None and int(d.pov['client'][i]) == m:
                        yaw = float(d.pov['yaw'][i])
                in_view = None
                if yaw is not None:
                    bear = math.degrees(math.atan2(q[1] - mp[1], q[0] - mp[0]))
                    in_view = abs(_wrap(bear - yaw)) <= MATE_FOV
                cs = contacts.setdefault(m % 64, [])
                if cs and t - cs[-1][1] <= 150:
                    cs[-1][1] = t
                    cs[-1][2] = True if (cs[-1][2] or in_view) else (None if None in (cs[-1][2], in_view) else False)
                else:
                    cs.append([t, t, in_view])
        mates = []
        for m, cs in contacts.items():
            for a, b, iv in cs:
                mates.append([R(a), R(b), d.name_at(m, b), d.owner(m, b), iv])
        out['mates'] = dict(contacts=sorted(mates), checked=sorted(d.name_at(s, tm) for s in seen_mates),
                            missing=sorted(d.name_at(s, tm) for s in roster if s not in seen_mates))
        # where the target was at each contact's end, to say how far they moved since
        tp = {}
        for mm in mates:
            q = d.positions_at(tm + mm[1]).get(target)
            if q is not None:
                tp[mm[1]] = [round(float(q[0])), round(float(q[1]))]
        out['mates']['tpos'] = {str(k): v for k, v in tp.items()}
        q0 = d.positions_at(int(ep[0])).get(target)
        out['mates']['tpos_ep'] = [round(float(q0[0])), round(float(q0[1]))] if q0 is not None else None
    else:
        out['limits'].append('not a team mode: no teammate check')
    # --- team text messages around the moment (shown as written; the tool does not interpret them)
    out['team_chat'] = team_messages(ext_dir, ep[0] - SOUND_BEFORE_MS, hi, tm)
    out['limits'] += ['LG beams, projectiles in flight and item sounds are not checked',
                      'voice chat is never in a demo']
    return out


def team_messages(ext_dir, t0, t1, tm):
    """Team-only chat the recording player's game received between t0 and t1: [[t relative to tm, text]].
    Quake 3-based games usually add the sender's map location to team messages. Global chat is left out."""
    import re
    p = os.path.join(ext_dir, 'cmds.txt')
    out = []
    if not os.path.exists(p):
        return out
    with open(p, encoding='utf-8', errors='replace') as f:
        for line in f:
            parts = line.rstrip('\n').split('\t')
            if len(parts) < 3 or not parts[2].startswith('tchat '):
                continue
            try:
                t = int(parts[1])
            except ValueError:
                continue
            if not (t0 <= t <= t1):
                continue
            txt = parts[2][6:].strip().strip('"')
            txt = re.sub(r'\^.', '', re.sub(r'^\d+ ', '', txt)).strip()
            out.append([int(t - tm), txt[:160]])
    return out[:20]


# ---------------------------------------------------------------------------------------------------------------
# Reading it back (pages and videos)

def aim_onsets(R):
    """Times (ms) when the crosshair started closing on the target: distance to the target shrinking at 30+ deg/s
    for two samples in a row, after not doing so."""
    F, tg = R['frames'], R.get('target')
    err = []
    for f in F:
        x = next((z for z in f[3] if z[0] == tg), None)
        err.append((f[0], math.hypot(_wrap(f[1] - x[1]), f[2] - x[2]) if x else None))
    out, closing_prev = [], False
    for k in range(2, len(err)):
        (t0, e0), (t1, e1), (t2, e2) = err[k - 2], err[k - 1], err[k]
        if None in (e0, e1, e2) or t1 <= t0 or t2 <= t1:
            closing_prev = False
            continue
        v1, v2 = (e0 - e1) / (t1 - t0) * 1000, (e1 - e2) / (t2 - t1) * 1000
        closing = v1 >= 30 and v2 >= 30
        if closing and not closing_prev:
            out.append(t0)
        closing_prev = closing
    return out


def sound_aim(R, window=1000):
    """For each target sound inside the replay: the nearest start of aim movement toward the target within 1 s, as
    (sound t, kind, delta ms, 'before'|'alongside'|'after'). Descriptive only; +-50 ms sampling uncertainty."""
    ctx = R.get('ctx') or {}
    ons = aim_onsets(R)
    t0, t1 = R['frames'][0][0], R['frames'][-1][0]
    out = []
    for s in ctx.get('sounds') or []:
        if not (t0 <= s[0] <= t1) or not ons:
            continue
        o = min(ons, key=lambda x: abs(x - s[0]))
        dlt = o - s[0]
        if abs(dlt) > window:
            continue
        out.append((s[0], s[1], int(dlt), 'alongside' if abs(dlt) <= 50 else ('after' if dlt > 0 else 'before')))
    return out


def start_vs_sound(R):
    """How the start of the tracking relates to the target's last recorded sound in range (descriptive)."""
    m, ctx = R.get('mark') or {}, R.get('ctx') or {}
    hl = m.get('run') or m.get('ep')
    if not hl or ctx.get('sounds_unknown'):
        return None
    ons = [o for o in aim_onsets(R) if hl[0] - 600 <= o <= hl[0] + 200]
    if not ons:
        return None
    o = ons[0]
    snd = [s for s in ctx.get('sounds') or [] if s[3] and o - 2000 <= s[0] <= o + 50]
    if not snd:
        return 'aim started closing on the target with no target sound event recorded in range in the 2 s before'
    s = snd[-1]
    dlt = o - s[0]
    if abs(dlt) <= 50:
        return 'aim started closing on the target at about the same time as a %s (%+d ms, +-50 ms)' % (s[1], dlt)
    return 'aim started closing on the target %d ms after a %s (+-50 ms)' % (dlt, s[1])


def summary(R):
    """Lines for the evidence summary: (observed, possible explanations found, not found / unknown, data)."""
    m = R.get('mark') or {}
    ctx = R.get('ctx')
    if ctx and ctx.get('error'):
        ctx = None
    hl = m.get('run') or m.get('ep')
    obs = []
    if m.get('run'):
        obs.append('crosshair on the hidden target %.1f s without a break (highlighted)' % ((hl[1] - hl[0]) / 1000.0))
    elif m.get('ep'):
        obs.append('hidden-target episode of %.1f s (highlighted)' % ((hl[1] - hl[0]) / 1000.0))
    found, missing = [], []
    if m.get('seen') is not None and m.get('ep'):
        found.append('last in direct sight %.1f s before' % ((m['ep'][0] - m['seen']) / 1000.0))
    elif m.get('src') == 'exact':
        missing.append('not in direct sight in the 5 s before')
    if ctx and hl:
        h0, h1 = hl
        snd = [s for s in ctx.get('sounds') or [] if s[3]]
        before = [s for s in snd if s[0] < h0]
        during = [s for s in snd if h0 <= s[0] <= h1]
        if ctx.get('sounds_unknown'):
            missing.append('target sounds not available in this demo')
        elif before:
            s = before[-1]
            found.append('last target sound %.1f s before: %s, est. level %d%%, %s' % (
                (h0 - s[0]) / 1000.0, s[1], round(100 * s[3]), side(s[4])))
        else:
            missing.append('no target sound event recorded within hearing range in the 10 s before')
        if ctx.get('sounds_unknown'):
            pass
        elif during:
            loud = max(during, key=lambda s: s[3])
            found.append('%d target sound%s during it (loudest %s, est. %d%%)' % (
                len(during), '' if len(during) == 1 else 's', loud[1], round(100 * loud[3])))
        else:
            missing.append('no target sound event recorded within hearing range during it')
        if ctx.get('quiet'):
            q = max(ctx['quiet'], key=lambda x: x[1] - x[0])
            missing.append('target ran %.1f s with no footstep event recorded (audibility unknown)' % ((q[1] - q[0]) / 1000.0))
        vis = [e for e in ctx.get('effects') or [] if e[2] and e[0] <= h1]
        if vis:
            e = vis[-1]
            found.append('%s visible %s' % (e[1], ('%.1f s before' % ((h0 - e[0]) / 1000.0)) if e[0] < h0 else 'during it'))
        else:
            missing.append('no visible weapon effect from the target')
        mt = ctx.get('mates')
        if mt is not None:
            pre = [x for x in mt['contacts'] if x[1] <= h0] or [x for x in mt['contacts'] if x[0] <= h1]
            if pre:
                x = max(pre, key=lambda x: x[1]) if pre[0][1] <= h0 else min(pre, key=lambda x: x[0])
                age = (h0 - x[1]) / 1000.0
                moved = ''
                tp, te = (mt.get('tpos') or {}).get(str(x[1])), mt.get('tpos_ep')
                if tp and te:
                    moved = ', target moved %d units since' % round(math.hypot(te[0] - tp[0], te[1] - tp[1]))
                found.append('teammate %s had line of sight %s%s%s (communication unknown)' % (
                    x[2], ('%.1f s before' % age) if age > 0 else 'during it',
                    ', facing away' if x[4] is False else '', moved))
            else:
                missing.append('no teammate in this demo had line of sight')
            if mt.get('missing'):
                missing.append('%d teammate%s not in this demo' % (len(mt['missing']), '' if len(mt['missing']) == 1 else 's'))
        tc = ctx.get('team_chat')
        if tc:
            pre_tc = [x for x in tc if x[0] <= h1]
            if pre_tc:
                x = pre_tc[-1]
                when = ('%.1f s before' % ((h0 - x[0]) / 1000.0)) if x[0] < h0 else 'during it'
                found.append('team message %s: "%s" (shown as written)' % (when, x[1][:70]))
        elif tc is not None:
            missing.append('no team text message in the 10 s before')
        sa = start_vs_sound(R)
        if sa:
            found.append(sa) if 'after' in sa or 'same time' in sa else missing.append(sa)
    elif m.get('kind') == 'wall':
        missing.append('sound, teammate and weapon-effect context not built for this replay')
    return obs, found, missing


def side(b):
    if b is None:
        return 'direction unknown'
    if b > 0.35:
        return 'from the left'
    if b < -0.35:
        return 'from the right'
    return 'centred (front or behind)'
