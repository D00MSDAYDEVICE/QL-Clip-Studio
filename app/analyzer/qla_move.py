"""v0.18.13 saved movement and collision-bounds data (EXPERIMENTAL; no check, flag or score uses any of this).

What the demo holds, and what it does not:
  * Physical key presses are NOT recorded (demos hold only what the server sends; player input never appears).
  * movementDir (8 directions) is recorded for every player, every snapshot (25 ms). The game derives it from the
    forward/side movement of the player's latest input: 0 forward, 1 forward-left, 2 left, 3 back-left, 4 back,
    5 back-right, 6 right, 7 forward-right. It is relative to where the player faces, NOT a world direction.
    It is only a direction STATE: with no movement input it keeps its old value (a held 'left' turns into 1), so
    a value can be stale. Opposite keys held together (cancelled) and no side input look the same.
  * So a reversal is an OBSERVED DIRECTION-STATE CHANGE (left side {1,2,3} to right side {5,6,7} or back), which
    camera turning cannot cause. It only counts as ELIGIBLE when sideways velocity relative to the view really
    reverses too; otherwise the reason it was set aside is stored. Nothing here can show that a script was used:
    this is a movement-reversal SIGNATURE, at 25 ms resolution.
  * solid: the collision bounds the server transmits for each player (used by clients for prediction). Standing
    15/24/32 and crouched 15/24/16 are the stock sizes; anything else is a server/game-configuration observation.
    Described as transmitted collision bounds, not as proof of the exact damage-registration shape.

Saved per demo (side file only):
  movement.records  per player stretch (one slot, one identity, no gap over 100 ms): header + run-length rows
                    [ms since previous change, dir, on ground 0/1, bounds code] stored only when one of them changes.
                    Bounds code: 0 none (dead/not solid), 1 standing, 2 crouched, 9 other (raw values counted).
  movement.reversals per player: one row per observed direction-state reversal, fields REV_FIELDS.
  movement.counts   per player: denominators and exclusion counts (numerator AND denominator are always kept).
  physics           the server's movement settings (configstring with pmove_*), factory and custom-settings flag.
"""
import math
from collections import Counter, defaultdict

import numpy as np

LEFT, RIGHT = {1, 2, 3}, {5, 6, 7}
OFFS = (-3, -1, 0, 1, 2, 4, 6, 8)        # snapshots relative to the first one showing the new side
ENTITYNUM_NONE = 1023
EV_JUMP_PAD, EV_PAIN, EV_FIRE = 9, 53, 20
PMF_DUCKED, PMF_TIME_KNOCKBACK = 1, 64
MOVING = 100.0          # u/s sideways before the change, else 'stationary or slow' (stale direction possible)
IMPULSE = 200.0         # u/s change in one 25 ms step: more than running acceleration + friction allow
TURNING = 30.0          # deg of view turn across the window: flagged (context), not excluded
SPLIT_MS = 100          # a player missing for longer than this starts a new stretch
STATUS = ('eligible', 'no sideways velocity reversal', 'stationary or slow before', 'snapshot gap',
          'knockback or impulse', 'jump pad', 'incomplete window', 'no Steam ID')
REV_FIELDS = ['t', 'from_dir', 'to_dir', 'neutral_snaps', 'status', 'flags', 'view_turn_ddeg'] + \
             ['vleft_%+d' % o for o in OFFS] + ['ground_bits']
FLAG_BITS = dict(turning=1, airborne=2, firing=4, crouched=8, recorder_exact=16)
STOCK_BOUNDS = {(15, 24, 32): 1, (15, 24, 16): 2}


def decode_solid(s):
    if s == 0:
        return 0, None
    x, zd, zu = s & 255, (s >> 8) & 255, ((s >> 16) & 255) - 32
    return STOCK_BOUNDS.get((x, zd, zu), 9), (x, zd, zu)


def side(md):
    return 'L' if md in LEFT else ('R' if md in RIGHT else None)


def physics(d):
    """Movement settings the server sent (pmove_* configstring), factory and whether settings were customized."""
    import qla_analyze as A

    def last(k):
        v = d.cs.get(k)
        if isinstance(v, list):
            v = v[-1][1] if v and isinstance(v[-1], (tuple, list)) else (v[-1] if v else '')
        return v or ''
    pm = ''
    for k, v in d.cs.items():
        s = last(k)
        if isinstance(s, str) and '\\pmove_' in s:
            pm = s
            break
    info0 = A.parse_info(last(0)) if last(0) else {}
    settings = A.parse_info(pm) if pm else {}
    import hashlib
    return dict(factory=info0.get('g_factory', ''), custom_settings=info0.get('g_customSettings', ''),
                gravity=info0.get('g_gravity', ''), pmove=settings,
                physics_id=hashlib.sha1(pm.encode('utf-8')).hexdigest()[:10] if pm else None,
                known=bool(pm))


def _ent_streams(d):
    """Per player slot: lists of samples (t, dir, solid, ground, vx, vy, yaw, event, dead, crouched, knock, jumppad,
    firing, src) from the transmitted player entities (every player except the recorder's own POV)."""
    out = {}
    for num, rows in (d.mv or {}).items():
        S = []
        for (t, md, so, gr, vx, vy, yaw, ev, dead) in rows:
            code, _ = decode_solid(so)
            S.append((t, md, so, gr != ENTITYNUM_NONE and gr >= 0, vx, vy, yaw, dead, code == 2, ev == EV_PAIN,
                      ev == EV_JUMP_PAD, ev == EV_FIRE, code))
        out[('ent', num)] = S
    return out


def _pov_streams(d):
    """The recorder's (or followed player's) exact player state, per client id."""
    p = d.pov
    out = defaultdict(list)
    if not getattr(d, 'move_fields', False):
        return out
    last_ev = {}
    for i in range(d.n):
        c = int(p['client'][i])
        dead = int(p['pm_type'][i]) != 0 or not d.full_aim(i)
        evs = {int(p['ev0'][i]) & ~0x300, int(p['ev1'][i]) & ~0x300} if last_ev.get(c) != int(p['evseq'][i]) else set()
        last_ev[c] = int(p['evseq'][i])
        fl = int(p['pm_flags'][i])
        crouch = bool(fl & PMF_DUCKED)
        knock = bool(fl & PMF_TIME_KNOCKBACK) and p['pm_time'][i] > 0
        out[('pov', c)].append((int(p['t'][i]), int(p['movementDir'][i]), -1, int(p['groundEntPS'][i]) != ENTITYNUM_NONE,
                                float(p['vx'][i]), float(p['vy'][i]), float(p['yaw'][i]), dead, crouch,
                                knock or EV_PAIN in evs, int(p['jumppad'][i]) > 0 or EV_JUMP_PAD in evs,
                                int(p['wstate'][i]) == 3, 0 if dead else (2 if crouch else 1)))
    return out


def _vleft(vx, vy, yaw):
    y = math.radians(yaw)
    return -vx * math.sin(y) + vy * math.cos(y)


def _stretches(d, key, S):
    """Split one slot's samples into stretches: alive, one identity, no absence over SPLIT_MS."""
    import qla_analyze as A
    import bisect
    src, slot = key
    cur, cur_id, out = [], None, []
    tl = d.pinfo.get(int(slot) % 64, [])
    times = [tt for tt, _ in tl]
    cache = {}

    def ident(t):
        j = bisect.bisect_right(times, t) - 1            # same rule as Demo.info_at, cached per info change
        if j not in cache:
            info = tl[j][1] if j >= 0 else {}
            steam = info.get('st', '')
            name = A.clean_name(info.get('n', 'client%d' % (int(slot) % 64)))
            cache[j] = (A.player_key(steam, A.clean_name(name) if name else ''), steam)
        return cache[j]
    for s in S:
        t = s[0]
        if s[7]:                                  # dead
            if cur:
                out.append((cur_id, cur))
            cur, cur_id = [], None
            continue
        pid = ident(t)
        if cur and (pid != cur_id or t - cur[-1][0] > SPLIT_MS):
            out.append((cur_id, cur))
            cur = []
        cur_id = pid
        cur.append(s)
    if cur:
        out.append((cur_id, cur))
    return out


def analyze(d):
    """Returns (summary for the result file, side-file payload). Never raises for missing fields: says so instead."""
    phys = physics(d)
    if not getattr(d, 'ent_move_fields', False) or not getattr(d, 'move_fields', False):
        why = 'extractor without movement fields (older qla_extract)'
        return dict(available=False, reason=why, physics=phys), dict(available=False, reason=why, physics=phys)
    streams = _ent_streams(d)
    streams.update(_pov_streams(d))
    per_player, revs = {}, defaultdict(list)
    counts = defaultdict(lambda: dict(samples=0, moving=0, changes=0, status=Counter(), bounds=Counter(),
                                      odd_bounds=Counter(), stretches=0, gap_steps=0))
    for key, S in streams.items():
        src = key[0]
        for (pk, steam), st in _stretches(d, key, S):
            if len(st) < 2:
                continue
            C = counts[pk]
            C['stretches'] += 1
            C['samples'] += len(st)
            # change lists (time in 25 ms steps): direction state, ground contact, collision bounds
            for s in st:
                C['bounds'][s[12]] += 1
                if s[12] == 9 and s[2] >= 0:
                    C['odd_bounds'][str(decode_solid(s[2])[1])] += 1
            P = per_player.setdefault(pk, dict(steam=steam, stretches=[], samples=[]))
            P['stretches'].append([st[0][0], st[-1][0], len(st), src, key[1] % 64])
            P['samples'].append(st)
            ts = [s[0] for s in st]
            C['gap_steps'] += sum(1 for a, b in zip(ts, ts[1:]) if b - a > 25)
            vl = [_vleft(s[4], s[5], s[6]) for s in st]
            sp = [math.hypot(s[4], s[5]) for s in st]
            C['moving'] += sum(1 for v in sp if v >= MOVING)
            lastside, lasti = None, None
            for k, s in enumerate(st):
                sd = side(s[1])
                if not sd:
                    continue
                if lastside and sd != lastside:
                    C['changes'] += 1
                    w = _window(st, vl, k, lasti, lastside, steam, src)
                    C['status'][STATUS[w[4]]] += 1
                    if w[4] in KEEP_ROWS:
                        revs[pk].append(w)
                lastside, lasti = sd, k
    records = {}
    for pk, P in per_player.items():
        chans = ([], [], [])
        for st in sorted(P['samples'], key=lambda x: x[0][0]):
            if chans[0]:
                for ch in chans:                     # 'absent' marker between stretches
                    ch.append((st[0][0] - 25, ABSENT))
            for s in st:
                chans[0].append((s[0], s[1]))
                chans[1].append((s[0], int(s[3])))
                chans[2].append((s[0], s[12]))
        P['stretches'].sort()
        records[pk] = dict(steam=P['steam'], t0=P['stretches'][0][0], stretches=P['stretches'],
                           dir=rle(chans[0]), ground=rle(chans[1]), bounds=rle(chans[2]))
    summ = {pk: dict(samples=c['samples'], moving=c['moving'], reversals_seen=c['changes'], status=dict(c['status']),
                     stretches=c['stretches'], gap_steps=c['gap_steps'],
                     bounds={str(k): v for k, v in c['bounds'].items()}, odd_bounds=dict(c['odd_bounds']))
            for pk, c in counts.items()}
    side_file = dict(available=True, physics=phys, rev_fields=REV_FIELDS, status_names=list(STATUS),
                     flag_bits=FLAG_BITS, offsets=list(OFFS), rows_kept_for=[STATUS[i] for i in sorted(KEEP_ROWS)],
                     record_format='per player: stretches [t0, t1, samples, src, slot]; dir/ground/bounds change '
                                   'lists from t0: base64 zlib bytes, pairs (25 ms steps since previous change, '
                                   'value); a step byte of 255 adds 255 steps; value 254 = not visible/alive',
                     records=records, reversals={pk: pack_rev(v) for pk, v in revs.items()}, counts=summ)
    return dict(available=True, physics=phys, counts=summ), side_file


def _window(st, vl, k, lasti, from_side, steam, src):
    n = len(st)
    t = st[k][0]
    neutral = k - lasti - 1
    idx = [k + o for o in OFFS]
    inside = all(0 <= i < n for i in idx) and lasti - 3 >= 0
    flags = 0
    lo, hi = max(0, min(idx[0], lasti - 1)), min(n - 1, idx[-1])
    win = st[lo:hi + 1]
    dyaw = 0.0
    if inside:
        dyaw = abs((st[idx[-1]][6] - st[idx[0]][6] + 180.0) % 360.0 - 180.0)
    if dyaw > TURNING:
        flags |= FLAG_BITS['turning']
    if not st[k][3]:
        flags |= FLAG_BITS['airborne']
    if any(s[11] for s in win):
        flags |= FLAG_BITS['firing']
    if st[k][8]:
        flags |= FLAG_BITS['crouched']
    if src == 'pov':
        flags |= FLAG_BITS['recorder_exact']
    vals = [int(round(vl[i])) if 0 <= i < n else 0 for i in idx]
    gbits = sum((1 << j) for j, i in enumerate(idx) if 0 <= i < n and st[i][3])
    # status, most basic reason first
    sgn = 1 if from_side == 'L' else -1          # left input pushes vleft positive
    before = vl[lasti]
    after = [vl[i] for i in range(k, min(n, k + 9))]
    if not inside:
        status = 6
    elif any(b[0] - a[0] > 25 for a, b in zip(win, win[1:])):
        status = 3
    elif not steam:
        status = 7
    elif any(s[10] for s in win):
        status = 5
    elif any(s[9] for s in win) or any(
            math.hypot(b[4] - a[4], b[5] - a[5]) > IMPULSE for a, b in zip(win, win[1:])):
        status = 4
    elif sgn * before < MOVING:
        status = 2
    elif not any(-sgn * v > 0 for v in after):
        status = 1
    else:
        status = 0
    return [t, st[lasti][1], st[k][1], neutral, status, flags, int(round(dyaw * 10))] + vals + [gbits]


ABSENT = 254             # change-list value: player not visible / not alive (between stretches)
KEEP_ROWS = {0, 1}       # full rows for these statuses; every status is counted


def rle(samples):
    """[(t, value)] -> base64 change list. Only changes are stored; values 0-255."""
    import base64, zlib
    out = bytearray()
    last, lt = None, samples[0][0] if samples else 0
    for t, v in samples:
        if v != last:
            steps = max(0, int(round((t - lt) / 25.0)))
            while steps >= 255:
                out += bytes((255, 0))
                steps -= 255
            out += bytes((steps, max(0, min(255, int(v)))))
            last, lt = v, t
    return base64.b64encode(zlib.compress(bytes(out), 9)).decode('ascii')


def unrle(text, t0):
    """base64 change list -> [(t, value)] (t to the nearest 25 ms)."""
    import base64, zlib
    b = zlib.decompress(base64.b64decode(text))
    out, t, carry = [], t0, 0
    for i in range(0, len(b), 2):
        st, v = b[i], b[i + 1]
        if st == 255:
            carry += 255
            continue
        t += (carry + st) * 25
        carry = 0
        out.append((t, v))
    return out


def pack_rev(rows):
    """Reversal rows -> compact bytes: t as ms since the previous row (int32), then bytes/int8 fields."""
    import base64, zlib
    a = bytearray()
    lt = 0
    for r in rows:
        t, fd, td, neu, stt, fl, turn = r[:7]
        v, gb = r[7:-1], r[-1]
        a += int(t - lt).to_bytes(4, 'little', signed=True)
        lt = t
        a += bytes((fd * 8 + td, min(255, neu), stt, fl, min(255, turn // 10), gb))
        a += bytes((max(-127, min(127, int(round(x / 10.0)))) & 255) for x in v)
    return base64.b64encode(zlib.compress(bytes(a), 9)).decode('ascii') + ':%d' % len(rows)


def unpack_rev(text):
    """-> list of rows as REV_FIELDS (velocities back in u/s, to the nearest 10; view turn to the nearest deg)."""
    import base64, zlib
    b, n = text.rsplit(':', 1)
    a = zlib.decompress(base64.b64decode(b))
    rows, t, k, w = [], 0, 0, 10 + len(OFFS)
    for _ in range(int(n)):
        t += int.from_bytes(a[k:k + 4], 'little', signed=True)
        fd, neu, stt, fl, turn, gb = a[k + 4:k + 10]
        v = [(x - 256 if x > 127 else x) * 10 for x in a[k + 10:k + w]]
        rows.append([t, fd // 8, fd % 8, neu, stt, fl, turn * 100] + v + [gb])
        k += w
    return rows
