"""Quake Live demo analyzer: turns qla_extract output into per-player rail and lightning gun statistics.

Measured vs inferred:
  * "Full-aim" players are the recording player or whoever a spectator demo followed. Their view angles are
    exact (0.0055 deg), their hits come from the server's hit counter, and aim speed is measured.
  * Every visible player's rail shots come from rail-trail events (exact start and end points). For players
    without full aim data, hits are inferred by testing the trail against enemy hitboxes.
"""
import bisect, csv, math, os, re
from collections import Counter, defaultdict
import numpy as np

GAMETYPES = {0: 'FFA', 1: 'Duel', 2: 'Race', 3: 'TDM', 4: 'Clan Arena', 5: 'CTF', 6: '1-Flag CTF', 8: 'Harvester',
             9: 'Freeze Tag', 10: 'Domination', 11: 'Attack & Defend', 12: 'Red Rover'}
TEAM_NAMES = {0: 'free', 1: 'red', 2: 'blue', 3: 'spec'}


def mode_name(server):
    """The mode as players know it: the server's factory title (e.g. Arena Kings, which runs on the Clan Arena
    gametype), otherwise the gametype, marked Instagib when instagib is on (e.g. Instagib CTF)."""
    try:
        gid = int(server.get('g_gametype', '-1') or -1)
    except ValueError:
        gid = -1
    name = clean_name(server.get('g_factoryTitle', '')) if server.get('g_factoryTitle') else ''
    if not name or name == '?':
        name = GAMETYPES.get(gid, 'Unknown')
    insta = (server.get('g_instaGib') or server.get('g_instagib') or '0') not in ('0', '')
    if insta and not re.search('insta', name, re.I) and not re.match(r'^i[A-Z]', name):
        name = 'Instagib ' + name
    return name
HB_MIN = np.array([-15.0, -15.0, -24.0])
HB_MAX = np.array([15.0, 15.0, 32.0])
HIT_TOLERANCE = 0.0      # extra units around the hitbox (0 tested best against the server hit counter)
LAG_COMP_MS = 50         # enemy positions are taken this far before the rail event (lag compensation); tested best
LG_RANGE = 768.0
RAIL_DIST_BANDS = [(0, 500, 'Close (<500)'), (500, 1000, 'Mid (500-1000)'), (1000, 1500, 'Long (1000-1500)'),
                   (1500, 1e9, 'Very long (1500+)')]
SPEED_BANDS = [(0, 50, 'Steady (<50)'), (50, 150, 'Moving (50-150)'), (150, 300, 'Fast (150-300)'),
               (300, 1e9, 'Very fast (300+)')]
FAST_SPEED = 150         # deg/s; roughly the top 10% of rail shots in the first 853-shot sample


def clean_name(n):
    return re.sub(r'\^.', '', n or '').strip() or '?'


def parse_info(s):
    parts = s.strip('"').split('\\')
    if parts and parts[0] == '':
        parts = parts[1:]
    return {parts[i]: parts[i + 1] for i in range(0, len(parts) - 1, 2)}


def angdiff(a, b):
    return (a - b + 180.0) % 360.0 - 180.0


def fwd(pitch, yaw):
    p, y = math.radians(pitch), math.radians(yaw)
    return np.array([math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), -math.sin(p)])


def ang_between(u, v):
    nu, nv = np.linalg.norm(u), np.linalg.norm(v)
    if nu == 0 or nv == 0:
        return 180.0
    return math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(u, v)) / (nu * nv)))))


def view_speed(p0, y0, p1, y1, dt_ms):
    if dt_ms <= 0:
        return float('nan')
    return math.hypot(angdiff(y1, y0), p1 - p0) / (dt_ms / 1000.0)


def ray_box_hit(start, d, center, tol):
    """Slab test: does the segment start + s*d (0<=s<=1) pass through the box around center?"""
    lo = center + HB_MIN - tol
    hi = center + HB_MAX + tol
    tmin, tmax = 0.0, 1.0
    for k in range(3):
        if abs(d[k]) < 1e-9:
            if start[k] < lo[k] or start[k] > hi[k]:
                return False
            continue
        t1 = (lo[k] - start[k]) / d[k]
        t2 = (hi[k] - start[k]) / d[k]
        if t1 > t2:
            t1, t2 = t2, t1
        tmin, tmax = max(tmin, t1), min(tmax, t2)
        if tmin > tmax:
            return False
    return True


def read_csv(path):
    with open(path, newline='', encoding='utf-8', errors='replace') as f:
        r = csv.reader(f)
        header = next(r)
        rows = [row for row in r if len(row) == len(header)]
    return header, rows


def band_of(value, bands):
    for lo, hi, name in bands:
        if lo <= value < hi:
            return name
    return bands[-1][2]


POV_MOVE_COLS = ('movementDir', 'groundEntPS', 'pm_time', 'jumppad')


class Demo:
    def __init__(self, outdir, demo_path):
        self.dir = outdir
        self.file = os.path.basename(demo_path)
        self.consts = {}
        self.cs = {}
        self._load_meta()
        self._load_cmds()
        self._load_pov()
        self._load_ents()
        self._load_events()

    # ---------- loading ----------
    def _load_meta(self):
        with open(os.path.join(self.dir, 'meta.txt'), encoding='utf-8', errors='replace') as f:
            for line in f:
                line = line.rstrip('\n')
                if line.startswith('cs '):
                    _, idx, val = line.split(' ', 2)
                    self.cs[int(idx)] = val
                elif line.startswith('gamestate'):
                    pass
                elif '=' in line:
                    k, v = line.split('=', 1)
                    try:
                        self.consts[k] = int(v)
                    except ValueError:
                        self.consts[k] = v
        server = parse_info(self.cs.get(0, ''))
        self.map = server.get('mapname', '?')
        self.gametype_id = int(server.get('g_gametype', '-1') or -1)
        self.gametype = GAMETYPES.get(self.gametype_id, 'Unknown')
        self.mode = mode_name(server)
        self.hostname = clean_name(server.get('sv_hostname', ''))
        self.cs_player0 = self.consts.get('CS_FirstPlayer', 529)
        self.cs_levelstart = self.consts.get('CS_LevelStartTime', 13)
        self.team_mode = self.gametype_id in (3, 4, 5, 6, 8, 9, 10, 11, 12)

    def _load_cmds(self):
        # player info timeline: client -> list of (t, info dict)
        self.pinfo = defaultdict(list)
        self.levelstart = []
        for i in range(64):
            if self.cs_player0 + i in self.cs:
                self.pinfo[i].append((-1, parse_info(self.cs[self.cs_player0 + i])))
        if self.cs_levelstart in self.cs:
            try:
                self.levelstart.append((-1, int(self.cs[self.cs_levelstart].strip('"'))))
            except ValueError:
                pass
        self.acc_cmds = []
        self.round_cs = [(-1, v) for v in self.cs.values() if '\\round\\' in v]   # round status changes
        self.round_ends = []
        path = os.path.join(self.dir, 'cmds.txt')
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                parts = line.rstrip('\n').split('\t', 2)
                if len(parts) < 3 or not parts[1].lstrip('-').isdigit():
                    continue
                t, cmd = int(parts[1]), parts[2]
                if cmd.startswith('cs '):
                    sp = cmd.split(' ', 2)
                    if len(sp) < 3:
                        continue
                    idx = int(sp[1])
                    if self.cs_player0 <= idx < self.cs_player0 + 64:
                        self.pinfo[idx - self.cs_player0].append((t, parse_info(sp[2])))
                    elif idx == self.cs_levelstart:
                        try:
                            self.levelstart.append((t, int(sp[2].strip('"'))))
                        except ValueError:
                            pass
                    elif '\\round\\' in sp[2]:
                        self.round_cs.append((t, sp[2].strip('"')))
                elif cmd.startswith('print ') and 'WINS the round' in cmd:
                    self.round_ends.append(t)
                elif cmd.startswith('acc '):
                    vals = [int(x) for x in cmd.split()[1:] if x.lstrip('-').isdigit()]
                    self.acc_cmds.append((t, vals))
        for c in self.pinfo:
            self.pinfo[c].sort(key=lambda x: x[0])

    def info_at(self, client, t):
        client = int(client) % 64
        cur = None
        for tt, info in self.pinfo.get(client, []):
            if tt <= t:
                cur = info
            else:
                break
        return cur or {}

    def team_at(self, client, t):
        try:
            return int(self.info_at(client, t).get('t', '3'))
        except ValueError:
            return 3

    def name_at(self, client, t):
        return clean_name(self.info_at(client, t).get('n', 'client%d' % client))

    def steam_at(self, client, t):
        return self.info_at(client, t).get('st', '')

    def enemies(self, a, b, t):
        ta, tb = self.team_at(a, t), self.team_at(b, t)
        if ta == 3 or tb == 3 or a == b:
            return False
        if self.team_mode:
            return ta != tb
        return True

    def clock(self, t):
        start = None
        for tt, v in self.levelstart:
            if tt <= t:
                start = v
        if start is None or start > t:
            start = self.t0
        s = max(0, (t - start) // 1000)
        return '%d:%02d' % (s // 60, s % 60)

    def demo_clock(self, t):
        s = max(0, (t - self.t0) // 1000)
        return '%d:%02d' % (s // 60, s % 60)

    def _load_pov(self):
        h, rows = read_csv(os.path.join(self.dir, 'pov.csv'))
        ix = {k: i for i, k in enumerate(h)}
        cols = ['t', 'cmdTime', 'client', 'pm_type', 'pm_flags', 'ox', 'oy', 'oz', 'pitch', 'yaw', 'weapon', 'wstate', 'wtime',
                'eflags', 'viewheight', 'pers1', 'health', 'evseq', 'ev0', 'ev1', 'vx', 'vy', 'vz']
        self.move_fields = all(c in ix for c in POV_MOVE_COLS)   # v0.18.13 extractor columns (absent in older ones)
        cols = cols + (list(POV_MOVE_COLS) if self.move_fields else [])
        a = np.array([[float(r[ix[c]]) for c in cols] for r in rows]) if rows else np.zeros((0, len(cols)))
        self.pov = {c: a[:, i] for i, c in enumerate(cols)}
        self.n = len(rows)
        self.t0 = int(self.pov['t'][0]) if self.n else 0
        self.t1 = int(self.pov['t'][-1]) if self.n else 0
        self.pov_index = {int(t): i for i, t in enumerate(self.pov['t'])}
        self._split_reused_slots()

    def _split_reused_slots(self):
        """On public servers a player slot can pass to someone else mid-match. If the demo shows exact aim for
        both, the later owner gets their own id (slot + 64 per new owner) so their aim is never credited to the
        earlier one. Name, team and Steam lookups map the id back to the slot."""
        owners = {}
        cl = self.pov['client']
        for i in range(self.n):
            c = int(cl[i])
            sid = self.owner(c, int(self.pov['t'][i]))
            lst = owners.setdefault(c, [])
            if sid not in lst:
                lst.append(sid)
            k = lst.index(sid)
            if k:
                cl[i] = c + 64 * k

    def _load_ents(self):
        h, rows = read_csv(os.path.join(self.dir, 'ents.csv'))
        ix = {k: i for i, k in enumerate(h)}
        dead_bit = 1 << self.consts.get('EF_DEAD', 0)
        self.ents = defaultdict(dict)  # t -> {client: (pos, yaw)}
        self.ent_weap = defaultdict(dict)  # t -> {client: (weapon, eflags)}: what other players hold (display only)
        self.ent_fires = []            # (t, client, weapon) for every shot by a player entity
        self.ent_sounds = []           # (t, client, event, x, y, z) for every sound a player entity made
        last_ev = {}
        ev_fire = self.consts.get('EV_WeaponFired', 20)
        # v0.18.13: movement-key direction and transmitted collision bounds (newer extractor only)
        self.ent_move_fields = 'moveDir' in ix and 'solid' in ix
        self.mv = defaultdict(list) if self.ent_move_fields else None
        imd, isd, igr = ix.get('moveDir'), ix.get('solid'), ix.get('groundEnt')
        for r in rows:
            num = int(r[ix['num']])
            if num >= 64:
                continue
            ev = int(r[ix['event']])
            if self.mv is not None:
                # (t, moveDir, solid, groundEnt, vx, vy, yaw, new event or 0, dead)
                self.mv[num].append((int(r[ix['t']]), int(r[imd]), int(r[isd]), int(r[igr]), float(r[ix['dx']]),
                                     float(r[ix['dy']]), float(r[ix['yaw']]),
                                     (ev & ~0x300) if last_ev.get(num) is not None and last_ev.get(num) != ev else 0,
                                     bool(int(r[ix['eflags']]) & dead_bit)))
            if last_ev.get(num) != ev:
                if last_ev.get(num) is not None and (ev & ~0x300):
                    tt = int(r[ix['t']])
                    if (ev & ~0x300) == ev_fire:
                        self.ent_fires.append((tt, num, int(r[ix['weapon']])))
                    # every player entity event makes a sound at the player's position
                    self.ent_sounds.append((tt, num, ev & ~0x300, float(r[ix['x']]), float(r[ix['y']]), float(r[ix['z']])))
                last_ev[num] = ev
            if int(r[ix['eflags']]) & dead_bit:
                continue
            t = int(r[ix['t']])
            self.ent_weap[t][num] = (int(r[ix['weapon']]), int(r[ix['eflags']]))   # v0.18.15 replay display only
            self.ents[t][num] = (np.array([float(r[ix['x']]), float(r[ix['y']]), float(r[ix['z']])]),
                                 float(r[ix['yaw']]), float(r[ix['pitch']]))

    def _load_events(self):
        h, rows = read_csv(os.path.join(self.dir, 'events.csv'))
        ix = {k: i for i, k in enumerate(h)}
        ev_rail = self.consts.get('EV_RailTrail', 50)
        ev_obit = self.consts.get('EV_Obituary', 58)
        mod_names = {v: k[4:] for k, v in self.consts.items() if k.startswith('MOD_')}
        self.rails, self.obits = [], []
        for r in rows:
            ev = int(r[ix['event']]) & ~0x300
            t = int(r[ix['t']])
            if ev == ev_rail:
                self.rails.append(dict(t=t, shooter=int(r[ix['clientNum']]),
                                       end=np.array([float(r[ix['ox']]), float(r[ix['oy']]), float(r[ix['oz']])]),
                                       start=np.array([float(r[ix['o2x']]), float(r[ix['o2y']]), float(r[ix['o2z']])])))
            elif ev == ev_obit:
                self.obits.append(dict(t=t, target=int(r[ix['other']]), attacker=int(r[ix['other2']]),
                                       mod=mod_names.get(int(r[ix['eventParm']]), 'other')))

    # ---------- helpers ----------
    def owner(self, client, t):
        """Steam ID using this client slot at time t ('' if unknown). Fast lookup for repeated calls."""
        client = int(client) % 64
        tl = self._owners.get(client) if hasattr(self, '_owners') else None
        if tl is None:
            if not hasattr(self, '_owners'):
                self._owners = {}
            tl = ([tt for tt, _ in self.pinfo.get(client, [])], [i.get('st', '') for _, i in self.pinfo.get(client, [])])
            self._owners[client] = tl
        k = bisect.bisect_right(tl[0], t) - 1
        return tl[1][k] if k >= 0 else ''

    def ent_fire_events(self):
        return [(c, (t, w)) for t, c, w in self.ent_fires]

    def positions_at(self, t):
        """All known player positions at snapshot t, including the POV player."""
        pos = {c: v[0] for c, v in self.ents.get(t, {}).items()}
        i = self.pov_index.get(t)
        if i is not None and (self.full_aim(i) or self.pov['pm_type'][i] == 4):
            pos[int(self.pov['client'][i])] = np.array([self.pov['ox'][i], self.pov['oy'][i], self.pov['oz'][i]])
        return pos

    def full_aim(self, i, client=None):
        """True when snapshot i holds exact aim for a live player (recorded player or a followed one)."""
        if not (0 <= i < self.n):
            return False
        p = self.pov
        if client is not None and int(p['client'][i]) != client:
            return False
        if p['health'][i] <= 0:
            return False
        pm = p['pm_type'][i]
        return pm == 0 or (pm == 2 and int(p['pm_flags'][i]) & 4096)

    def speed_between(self, i0, i1, client):
        if not (self.full_aim(i0, client) and self.full_aim(i1, client)):
            return float('nan')
        p = self.pov
        return view_speed(p['pitch'][i0], p['yaw'][i0], p['pitch'][i1], p['yaw'][i1], p['t'][i1] - p['t'][i0])


def analyze_rails(d):
    shots = []
    for r in d.rails:
        t, shooter = r['t'], r['shooter']
        start, end = r['start'], r['end']
        seg = end - start
        pos = d.positions_at(t - LAG_COMP_MS) or d.positions_at(t)
        hit_targets, best = [], None
        for c, p in pos.items():
            if not d.enemies(shooter, c, t):
                continue
            center = p
            dist = float(np.linalg.norm(center - start))
            off = ang_between(seg, center - start)
            if ray_box_hit(start, seg, center, HIT_TOLERANCE):
                hit_targets.append((c, dist))
            if best is None or off < best[1]:
                best = (c, off, dist)
        kill = [o for o in d.obits if o['attacker'] == shooter and o['mod'] == 'railgun' and abs(o['t'] - t) <= 100]
        for o in kill:
            if all(h[0] != o['target'] for h in hit_targets):
                p = pos.get(o['target'])
                hit_targets.append((o['target'], float(np.linalg.norm(p - start)) if p is not None else float('nan')))
        shot = dict(t=t, shooter=shooter, name=d.name_at(shooter, t), steam=d.steam_at(shooter, t),
                    inferred_hit=bool(hit_targets), kill=bool(kill),
                    target=hit_targets[0][0] if hit_targets else (best[0] if best else None),
                    target_name=d.name_at(hit_targets[0][0] if hit_targets else best[0], t) if (hit_targets or best) else '',
                    dist=hit_targets[0][1] if hit_targets else (best[2] if best else float('nan')),
                    full_aim=False, confirmed_hit=None, speed=float('nan'), pre_speed=float('nan'))
        i = d.pov_index.get(t)
        if i is not None and int(d.pov['client'][i]) % 64 == shooter:
            shooter = int(d.pov['client'][i])      # the slot's owner at this moment (see _split_reused_slots)
            shot['shooter'] = shooter
        if i is not None and d.full_aim(i, shooter):
            shot['full_aim'] = True
            # server hit counter (pers1) rising in the snapshots around the shot
            w = d.pov['pers1'][max(i - 1, 0):i + 3]
            cl = d.pov['client'][max(i - 1, 0):i + 3]
            shot['confirmed_hit'] = bool(any((w[k + 1] > w[k]) and cl[k + 1] == cl[k] for k in range(len(w) - 1)))
            # crosshair speed through the shot (snapshot before to snapshot after) and before it
            shot['speed'] = d.speed_between(i - 1, i + 1, shooter)
            shot['pre_speed'] = d.speed_between(i - 4, i - 2, shooter)
        shot['hit'] = shot['confirmed_hit'] if shot['confirmed_hit'] is not None else shot['inferred_hit']
        # an inferred shot can only be judged if some enemy position is known near the shot line
        shot['assessable'] = shot['full_aim'] or bool(hit_targets) or (best is not None and best[1] < 10)
        shots.append(shot)
    return shots


def analyze_lg(d):
    """Per full-aim player: LG firing time, hit ticks, range split, and strafe-reversal reaction time."""
    lg = d.consts.get('WP_LG', 6)
    p = d.pov
    out = defaultdict(lambda: dict(fire_snaps=0, hits=0, by_range=defaultdict(lambda: [0, 0]), reactions=[]))
    cur = {}   # v0.18.11 saved measurement: one row per LG burst (continuous firing), for difficulty-matched tests

    def close(c):
        b = cur.pop(c, None)
        if b and b['n'] >= 4:
            tg = Counter(x for x in b['tg'] if x)
            med = lambda v: round(float(np.median(v)), 1) if v else None
            out[c].setdefault('bursts', []).append([
                b['t0'], b['t1'], b['n'], b['hits'], d.steam_at(tg.most_common(1)[0][0], b['t0']) if tg else '',
                med(b['dist']), med(b['tsp']), round(sum(b['vert']) / len(b['vert']), 2) if b['vert'] else None,
                med(b['off']), med(b['ssp']), med(b['turn'])])
    for i in range(1, d.n):
        c = int(p['client'][i])
        if not (d.full_aim(i, c) and p['weapon'][i] == lg and p['wstate'][i] == 3):
            for k in list(cur):
                if k != c or int(p['t'][i]) - cur[k]['t1'] > 50:
                    close(k)
            continue
        t = int(p['t'][i])
        if c in cur and t - cur[c]['t1'] > 50:
            close(c)
        st = out[c]
        st['fire_snaps'] += 1
        hit = p['pers1'][i] > p['pers1'][i - 1] and p['client'][i - 1] == c
        st['hits'] += int(hit)
        t = int(p['t'][i])
        eye = np.array([p['ox'][i], p['oy'][i], p['oz'][i] + 26])
        aim = fwd(p['pitch'][i], p['yaw'][i])
        tgt = None
        for e, pos in d.positions_at(t).items():
            if not d.enemies(c, e, t):
                continue
            dist = float(np.linalg.norm(pos - eye))
            off = ang_between(aim, pos - eye)
            if dist < LG_RANGE + 100 and off < 25 and (tgt is None or off < tgt[1]):
                tgt = (e, off, dist)
        b = cur.setdefault(c, dict(t0=t, t1=t, n=0, hits=0, tg=[], dist=[], tsp=[], vert=[], off=[], ssp=[], turn=[]))
        b['t1'], b['n'], b['hits'] = t, b['n'] + 1, b['hits'] + int(hit)
        if p['client'][i - 1] == c:
            dt = max(1, t - int(p['t'][i - 1]))
            b['ssp'].append(math.hypot(p['ox'][i] - p['ox'][i - 1], p['oy'][i] - p['oy'][i - 1]) * 1000.0 / dt)
            b['turn'].append(view_speed(p['pitch'][i - 1], p['yaw'][i - 1], p['pitch'][i], p['yaw'][i], dt))
        if tgt:
            b['tg'].append(tgt[0])
            b['dist'].append(tgt[2])
            b['off'].append(tgt[1])
            prev = d.positions_at(t - 25).get(tgt[0])
            if prev is not None:
                mv = d.positions_at(t)[tgt[0]] - prev
                b['tsp'].append(float(np.linalg.norm(mv[:2])) / 0.025)
                b['vert'].append(abs(float(mv[2])) > 1.0)
        if tgt:
            band = 'Close (<300)' if tgt[2] < 300 else ('Mid (300-550)' if tgt[2] < 550 else 'Edge (550+)')
            st['by_range'][band][0] += 1
            st['by_range'][band][1] += int(hit)
    # strafe-reversal reaction: target's angular direction (seen from shooter) reverses; how long until the
    # crosshair's horizontal direction follows. Only while firing LG at a close enemy.
    # lg_reactions() (strafe-reversal timing) is experimental and not yet reliable, so it is not run in v1.
    for k in list(cur):
        close(k)
    return out


def lg_reactions(d, c, lg):
    p = d.pov
    reactions = []
    # build per-snapshot series of (target yaw from shooter, crosshair yaw) while tracking one enemy
    seq = []
    for i in range(d.n):
        if not (d.full_aim(i, c) and p['weapon'][i] == lg and p['wstate'][i] == 3):
            seq.append(None)
            continue
        t = int(p['t'][i])
        eye = np.array([p['ox'][i], p['oy'][i], p['oz'][i] + 26])
        aim = fwd(p['pitch'][i], p['yaw'][i])
        best = None
        for e, pos in d.positions_at(t).items():
            if not d.enemies(c, e, t):
                continue
            dist = float(np.linalg.norm(pos - eye))
            off = ang_between(aim, pos - eye)
            if dist < LG_RANGE and off < 15 and (best is None or off < best[1]):
                best = (e, off, pos)
        if best is None:
            seq.append(None)
            continue
        v = best[2] - eye
        seq.append((best[0], math.degrees(math.atan2(v[1], v[0])), p['yaw'][i], t))
    # scan for reversals of the target's sideways motion (as seen from the shooter), using 50 ms windows
    i = 2
    while i < len(seq) - 18:
        w = seq[i - 2:i + 3]
        if not all(w) or len({x[0] for x in w}) != 1:
            i += 1
            continue
        v1 = angdiff(w[2][1], w[0][1])   # target bearing change over the 50 ms before
        v2 = angdiff(w[4][1], w[2][1])   # and the 50 ms after
        if v1 * v2 < 0 and abs(v1) >= 1.0 and abs(v2) >= 1.0:
            new_dir = 1 if v2 > 0 else -1
            t_rev = w[2][3]
            # only count it if the crosshair was following the target's old direction (a real tracking moment)
            pre = angdiff(w[2][2], w[0][2])
            if pre * new_dir < -0.3:
                for k in range(i + 1, min(i + 16, len(seq) - 1)):
                    if not seq[k] or not seq[k - 1] or not seq[k + 1] or seq[k][0] != w[0][0]:
                        break
                    c1 = angdiff(seq[k][2], seq[k - 1][2])
                    c2 = angdiff(seq[k + 1][2], seq[k][2])
                    if c1 * new_dir > 0.2 and c2 * new_dir > 0.2:
                        reactions.append(seq[k - 1][3] - t_rev)
                        break
            i += 6
            continue
        i += 1
    return reactions


# Quake Live's built-in bots (the characters you can add in a practice match). A player with one of these names AND
# no Steam ID is treated as a bot even when the demo does not show the bot setting.
BOT_NAMES = {'anarki', 'angel', 'biker', 'bitterman', 'bones', 'cadaver', 'crash', 'daemia', 'doom', 'gorre', 'grunt',
             'hossman', 'hunter', 'james', 'janet', 'keel', 'klesk', 'lucy', 'major', 'mynx', 'orbb', 'patriot',
             'phobos', 'ranger', 'razor', 'sarge', 'slash', 'sorlag', 'stripe', 'tankjr', 'uriel', 'visor', 'wrack',
             'xaero', 'fritzkrieg', 'santa', 'beret'}


def bots_in_cs(cs_values):
    """Players whose info string carries the game's bot setting ('skill'): set of player keys."""
    out = set()
    for v in cs_values:
        if '\\skill\\' in '\\' + v and '\\n\\' in '\\' + v:
            info = parse_info(v)
            if 'skill' in info and info.get('n'):
                out.add(player_key(info.get('st', ''), clean_name(info['n'])))
    return out


def is_probable_bot(key, name):
    """No Steam ID and a stock bot name."""
    return key.startswith('name:') and re.sub(r'[^a-z]', '', (name or '').lower()) in BOT_NAMES


PING_FORMATS = {'scores_ca': (16, 3), 'scores': (14, 2)}   # (fields per player, ping field), client is field 0


def player_pings(d):
    """Median ping per Steam ID from the server's scoreboard messages (Clan Arena and the classic format; other
    modes' scoreboards are left out until their layout is verified). {steam: [median ms, samples]}"""
    p = os.path.join(d.dir, 'cmds.txt')
    if not os.path.exists(p):
        return {}
    by = defaultdict(list)
    with open(p, encoding='utf-8', errors='replace') as f:
        for line in f:
            parts = line.rstrip('\n').split('\t')
            if len(parts) < 3:
                continue
            tok = parts[2].split()
            if not tok or tok[0] not in PING_FORMATS:
                continue
            k, pi = PING_FORMATS[tok[0]]
            try:
                n = int(tok[1])
                t = int(parts[1])
                body = [int(x) for x in tok[4:]] if tok[0] == 'scores' else [int(x) for x in tok[4:]]
            except ValueError:
                continue
            if len(body) != n * k:
                continue
            for i in range(n):
                rec = body[i * k:(i + 1) * k]
                c, ping = rec[0], rec[pi]
                sid = d.owner(c, t)
                if sid.isdigit() and sid != '0' and 0 < ping < 999:
                    by[sid].append(ping)
    return {sid: [int(np.median(v)), len(v)] for sid, v in by.items() if v}


def player_key(steam, name):
    return 'steam:' + steam if steam and steam != '0' else 'name:' + name.lower()


def analyze_demo(outdir, demo_path, bsp=None):
    d = Demo(outdir, demo_path)
    d.bsp = bsp
    shots = analyze_rails(d)
    try:
        aim_offsets(d, shots)
    except Exception:
        pass
    import qla_aim
    try:   # v0.18.13 saved movement / collision-bounds data (side file; no check uses it)
        import qla_move
        move_summary, move_side = qla_move.analyze(d)
    except Exception as ex:
        move_summary = dict(available=False, reason='error: %s: %s' % (type(ex).__name__, ex))
        move_side = dict(move_summary)
    crossings = qla_aim.analyze(d, shots)
    lg = analyze_lg(d)
    import qla_weapons, qla_style
    wper, wcounts, wshots = qla_weapons.analyze(d)
    styles = qla_style.analyze(d, wshots)
    import qla_sound
    snd = qla_sound.Sounds(d)
    snd.full = qla_sound.full(d)   # v0.18.7: every recorded sound event, stored beside the older count
    fa_mask = np.array([d.full_aim(i) for i in range(d.n)], dtype=bool)
    full_aim_clients = sorted({int(c) for c in d.pov['client'][fa_mask]}) if d.n else []
    players = {}

    def P(client, t):
        name, steam = d.name_at(client, t), d.steam_at(client, t)
        k = player_key(steam, name)
        if k not in players:
            players[k] = dict(key=k, name=name, steam=steam, client=client, rail=[], lg=None, full_aim_snaps=0,
                              crossings=[], flicks=[], tracking=None, walls=None, walls_ent=None,
                              sg_crossings=[], lead=[], tracking_mg=None, grid=None, sight=None, wallshots=None)
        return players[k]

    for s in shots:
        P(s['shooter'], s['t'])['rail'].append(s)
    for c in full_aim_clients:
        mask = (d.pov['client'] == c) & fa_mask
        t = int(d.pov['t'][mask][len(d.pov['t'][mask]) // 2])
        pl = P(c, t)
        pl['full_aim_snaps'] = int(mask.sum())
        if c in lg:
            pl['lg'] = lg[c]
        try:   # v0.18.12 saved tracking tracks (sidecar only; no check uses them)
            import qla_weapons as _W
            pl['tracks'] = qla_aim.track_series(d, c, {d.consts.get('WP_LG', 6), _W.wnum(d, 'MG', 2), _W.wnum(d, 'HMG', 14)})
        except Exception as ex:
            pl['tracks_error'] = '%s: %s' % (type(ex).__name__, ex)
        extra = crossings.get(c, {})
        pl['crossings'] = extra.get('crossings', [])
        pl['flicks'] = extra.get('flicks', [])
        pl['tracking'] = extra.get('tracking')
        wx = wper.get(c, {})
        pl['sg_crossings'] = wx.get('sg_crossings', [])
        pl['lead'] = wx.get('lead', [])
        pl['tracking_mg'] = wx.get('tracking_mg')
        import qla_grid
        try:
            pl['grid'] = qla_grid.analyze(d, c, landings=[d.pov_index[f['t']] for f in pl['flicks']
                                                         if f['t'] in d.pov_index])
        except Exception:
            pl['grid'] = None
        pl['walls'] = qla_aim.wall_tracking(d, c, bsp) if bsp is not None else None
        import qla_switch
        try:
            sw = qla_switch.analyze(d, c, bsp)
            pl['switch'] = qla_switch.summary(sw)
            pl['switch_ex'] = qla_switch.examples(sw)
        except Exception:
            pl['switch'], pl['switch_ex'] = None, []
        if bsp is not None:
            import qla_sight
            pl['sight'] = qla_sight.onsets(d, c, bsp, snd, wshots)
            pl['wallshots'] = qla_sight.wallshots(d, c, bsp, snd, wshots)
        if pl['walls']:
            for w in pl['walls']:
                h = snd.heard(c, w['enemy'], w['t'] - QUIET_BEFORE_MS, w['t_end'])
                w['silent'] = h is None
                w['heard'] = h
                if snd.full is not None:
                    w['silent_full'] = snd.full.heard(c, w['enemy'], w['t'] - QUIET_BEFORE_MS, w['t_end']) is None
                add_cues(w, c, snd)
    # every other player the demo saw: positions plus view angles rounded to whole degrees
    if bsp is not None:
        present = defaultdict(int)
        for g in d.ents.values():
            for c in g:
                present[c] += 1
        for c, cnt in present.items():
            if cnt < 400:  # under 10 s of presence: not enough to judge
                continue
            v = qla_aim.EntView(d, c)
            mid = int(v.t[[i for i in range(v.n) if v.ok(i)][cnt // 2]])
            pl = P(c, mid)
            pl['walls_ent'] = qla_aim.wall_tracking(d, c, bsp, view=v)
    # 1v1 awareness (every player, whole-degree aim is enough)
    import qla_solo
    try:
        for c, v in qla_solo.analyze(d, bsp, wshots).items():
            pl = P(c, v['t'] or d.t1)
            cur = pl.get('solo') or dict(face_k=0, face_n=0, aware_k=0, aware_n=0, face_h=[0] * 36, aware_h=[0] * 36)
            for k_ in ('face_k', 'face_n', 'aware_k', 'aware_n'):
                cur[k_] += v[k_]
            for k_ in ('face_h', 'aware_h'):
                cur[k_] = [a + b for a, b in zip(cur.get(k_) or [0] * 36, v.get(k_) or [0] * 36)]
            pl['solo'] = cur
    except Exception:
        pass
    validation = rail_validation(shots)
    try:
        kills = kill_aims(d)
    except Exception:
        kills = []
    return dict(demo=d, kill_aims=kills, movement=move_summary, movement_side=move_side, file=d.file, map=d.map, gametype=d.mode, base_gametype=d.gametype, hostname=d.hostname,
                duration_s=(d.t1 - d.t0) / 1000.0, players=players, shots=shots, validation=validation, roster=roster(d),
                styles=styles, weapon_shots=dict(sum((Counter(v) for v in wcounts.values()), Counter())))


LOOK_KEYS = ('model', 'hmodel', 'c1', 'c2', 'cn')


def roster(d):
    """Every Steam ID in the demo: names used, setup fingerprint (model, head, colors, clan tag), country flag,
    and the time spans spent on a playing team. Used to tell name-sharers apart from possible alt accounts."""
    out = {}
    end = max(d.t1, max((tt for v in d.pinfo.values() for tt, _ in v), default=0)) + 1
    for client, timeline in d.pinfo.items():
        for k, (t, info) in enumerate(timeline):
            sid = info.get('st', '')
            if not sid.isdigit() or sid == '0':
                continue
            nxt = timeline[k + 1][0] if k + 1 < len(timeline) else end
            R = out.setdefault(sid, dict(names=[], look=None, country='', spans=[]))
            n = clean_name(info.get('n', ''))
            if n and n != '?' and n not in R['names']:
                R['names'].append(n)
            look = [re.sub(r'\^.', '', info.get(x, '')).strip() if x == 'cn' else info.get(x, '') for x in LOOK_KEYS]
            if any(look):
                R['look'] = look
            if info.get('c'):
                R['country'] = info['c']
            try:
                team = int(info.get('t', '3'))
            except ValueError:
                team = 3
            if team != 3 and nxt > max(t, d.t0):
                a = max(t, d.t0)
                if R['spans'] and R['spans'][-1][1] >= a:
                    R['spans'][-1][1] = max(R['spans'][-1][1], nxt)
                else:
                    R['spans'].append([a, nxt])
    return out


HITSCAN_MODS = ('railgun', 'machinegun', 'shotgun', 'lightning', 'hmg', 'chaingun')


def _view_at(d, c, t):
    """(yaw, pitch, eye, source) of player c around server time t: exact aim from the recorder's snapshots (the
    two snapshots either side, since a shot can fall between them), else the demo's whole-degree aim."""
    out = []
    i = d.pov_index.get(int(t))
    if i is not None:
        for j in (i - 1, i, i + 1):
            if 0 <= j < d.n and int(d.pov['client'][j]) % 64 == c % 64 and d.full_aim(j):
                p = d.pov
                out.append((float(p['yaw'][j]), float(p['pitch'][j]),
                            np.array([p['ox'][j], p['oy'][j], p['oz'][j] + p['viewheight'][j]]), 'exact'))
    if out:
        return out
    for tt in (int(t), int(t) - 25, int(t) + 25):
        r = d.ents.get(tt, {}).get(c % 64)
        if r is not None:
            out.append((float(r[1]), float(r[2]), r[0] + np.array([0.0, 0.0, 26.0]), 'rounded'))
    return out


def _dir(v):
    return math.degrees(math.atan2(v[1], v[0])), -math.degrees(math.atan2(v[2], math.hypot(v[0], v[1])))


FIRE_FIELDS = ('eye_raw', 'eye_adj', 'trail_raw', 'trail_adj', 'end_dist')


RAIL_RELOAD = 1500   # ms; the railgun sets the shooter's weapon timer to this when it fires


def _fire_window(d, c, t):
    """The shooter's view at the two snapshots that bound the server frame the shot was fired in: the one before the
    rail event and the one that carries it (a fixed 25 ms window, chosen in advance: never widened to fit a shot).
    Exact aim from the recorder's snapshots, otherwise the demo's whole-degree aim. Oldest first.
    Each entry: (yaw, pitch, eye, 'exact'|'rounded', snapshot index or None)."""
    i = d.pov_index.get(int(t))
    out = []
    if i is not None:
        for j in (i - 1, i):
            if 0 <= j < d.n and int(d.pov['client'][j]) % 64 == c % 64 and d.full_aim(j):
                p = d.pov
                out.append((float(p['yaw'][j]), float(p['pitch'][j]),
                            np.array([p['ox'][j], p['oy'][j], p['oz'][j] + p['viewheight'][j]]), 'exact', j))
        if len(out) == 2:
            return out
    out = []
    for tt in (int(t) - 25, int(t)):
        r = d.ents.get(tt, {}).get(c % 64)
        if r is not None:
            out.append((float(r[1]), float(r[2]), r[0] + np.array([0.0, 0.0, 26.0]), 'rounded', None))
    return out


def _fire_fraction(d, views, reload_ms=RAIL_RELOAD):
    """Exact aim only: where in the window the shot was fired (0 = first snapshot, 1 = second), from the weapon timer
    the railgun sets on firing and the time of the shooter's last processed input at each snapshot. None when the
    numbers don't fit inside the window (then only the window-based values are used)."""
    if len(views) != 2 or views[0][4] is None:
        return None
    p, i0, i1 = d.pov, views[0][4], views[1][4]
    if 'cmdTime' not in p or 'wtime' not in p:
        return None
    c0, c1, w = float(p['cmdTime'][i0]), float(p['cmdTime'][i1]), float(p['wtime'][i1])
    ft = c1 - (reload_ms - w)
    if not (c0 < ft <= c1) or c1 <= c0:
        return None
    return (ft - c0) / (c1 - c0)


def _view_dir(yaw, pitch):
    return fwd(pitch, yaw)


def _lerp_view(views, u):
    (y0, p0, e0), (y1, p1, e1) = views[0][:3], views[1][:3]
    dy = (y1 - y0 + 180.0) % 360.0 - 180.0
    return y0 + u * dy, p0 + u * (p1 - p0), e0 + u * (e1 - e0)


def _eye_offs(views, end, u_fire):
    """Angles between the view and the line from the eye to the shot's end, with the eye moving with the shooter:
    raw (second snapshot), adjusted (smallest over the window), and at the firing moment (exact aim)."""
    def off(u):
        y, pch, e = _lerp_view(views, u) if len(views) == 2 else views[-1][:3]
        return ang_between(_view_dir(y, pch), end - e)
    raw = off(1.0)
    adj = raw
    if len(views) == 2:   # coarse pass, then two finer passes around the best point (resolution ~1/4000 of the window)
        lo, hi = 0.0, 1.0
        for _ in range(3):
            us = [lo + (hi - lo) * k / 20.0 for k in range(21)]
            vals = [off(u) for u in us]
            k = min(range(21), key=vals.__getitem__)
            adj = min(adj, vals[k])
            lo, hi = us[max(0, k - 1)], us[min(20, k + 1)]
    at = off(u_fire) if u_fire is not None else None
    return raw, adj, at


def _offs(views, fy, fp):
    """(raw, adjusted): the angle between a direction and the view at the snapshot carrying the event, and the
    smallest angle to the crosshair's straight path between the two snapshots of the window."""
    pts = [((v[0] - fy + 180.0) % 360.0 - 180.0, v[1] - fp) for v in views]
    raw = math.hypot(*pts[-1])
    best = min(math.hypot(x, y) for x, y in pts)
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        dx, dy = x1 - x0, y1 - y0
        L = dx * dx + dy * dy
        u = max(0.0, min(1.0, -(x0 * dx + y0 * dy) / L)) if L > 0 else 0.0
        best = min(best, math.hypot(x0 + u * dx, y0 + u * dy))
    return raw, best


def aim_offsets(d, shots):
    """Saved measurement ("shot-direction integrity"; no check uses it yet). A RECONSTRUCTED firing direction, not
    the server's own ray. For every rail shot:
      eye_*    from the shooter's eye to where the shot stopped (the trail's end). The game fires along the view from
               the eye (the muzzle sits on that line, 14 units forward), so this avoids the drawn trail's start point,
               which is moved a few units sideways toward the gun model. The eye moves with the shooter over the window.
      trail_*  the drawn trail's own direction, reported separately (biased up close by that sideways offset).
      *_raw    against the view at the snapshot carrying the event; *_adj the smallest angle over the fixed 25 ms
               window before it (a fast swipe moves several degrees per snapshot).
      eye_fire exact aim only: against the view at the firing moment, located inside the window by the weapon timer
               (validated locally: every exact-aim shot's firing time fell inside its window).
      prec     the precision limit from distance alone: the end point and muzzle are rounded to whole units, so
               short shots (into a nearby wall or a close player) can't be measured finely.
    s['fire'] = [eye_raw, eye_adj, trail_raw, trail_adj, end_dist, eye_fire, fire_u, prec]; s['fire_off'] = eye_adj;
    s['aim_src'] 'exact'|'rounded'; s['end'] the end point (whole units; matches the same shot across recordings);
    target Steam ID and speed; s['fire_skip'] why a shot has no measurement. Rounded aim assumes standing eye height."""
    by = {(r['t'], r['shooter']): r for r in d.rails}
    for s in shots:
        r = by.get((s['t'], s['shooter'] % 64))
        s['fire'], s['fire_off'], s['aim_src'] = None, None, None
        if r is None:
            s['fire_skip'] = 'no trail event'
            continue
        s['end'] = [int(round(float(x))) for x in r['end']]
        views = _fire_window(d, s['shooter'], s['t'])
        if len(views) < 2:
            s['fire_skip'] = 'shooter missing from a snapshot of the window'
            continue
        ty, tp = _dir(r['end'] - r['start'])
        u = _fire_fraction(d, views) if views[-1][3] == 'exact' else None
        er, ea, ef = _eye_offs(views, r['end'], u)
        tr, ta = _offs(views, ty, tp)
        dist = float(np.linalg.norm(r['end'] - views[-1][2]))
        prec = math.degrees(math.atan2(2.6, max(dist, 1.0)))
        s['fire'] = [round(er, 2), round(ea, 2), round(tr, 2), round(ta, 2), round(dist),
                     round(ef, 2) if ef is not None else None, round(u, 2) if u is not None else None, round(prec, 2)]
        s['fire_off'], s['aim_src'] = round(ea, 2), views[-1][3]
        tg = s.get('target')
        if tg is not None:
            s['tgt_steam'] = d.steam_at(tg, s['t'])
            a, b = d.positions_at(s['t'] - 25).get(tg), d.positions_at(s['t']).get(tg)
            s['tgt_speed'] = round(float(np.linalg.norm(b - a)) / 0.025) if a is not None and b is not None else None


def kill_aims(d):
    """Saved measurement (no check uses it yet): for every hitscan kill, how far the killer's view was from the
    victim's hitbox (0 = on it), the best of the two snapshots of the fixed 25 ms window, victim positions lag-
    compensated by 50 ms. Interpret per weapon: MG has spread, the shotgun many pellets, LG a beam.
    [t, killer steam, victim steam, weapon, deg off the hitbox, dist, 'exact'|'rounded']"""
    out = []
    for ob in d.obits:
        if ob['mod'] not in HITSCAN_MODS or ob['attacker'] == ob['target'] or ob['attacker'] >= 64:
            continue
        t, c, e = ob['t'], ob['attacker'], ob['target']
        pos = d.positions_at(t - LAG_COMP_MS) or d.positions_at(t)
        q = pos.get(e)
        views = _fire_window(d, c, t)   # the same fixed 25 ms window as rail shots
        if q is None or not views:
            continue
        best = None
        for vy, vp, eye, src, _ in views:
            v = q + np.array([0.0, 0.0, 4.0]) - eye
            dist = max(1.0, float(np.linalg.norm(v)))
            ty, tp = _dir(v)
            dy, dp = abs((vy - ty + 180.0) % 360.0 - 180.0), abs(vp - tp)
            hw, hh = math.degrees(math.atan2(15.0, dist)), math.degrees(math.atan2(28.0, dist))
            edge = math.hypot(max(0.0, dy - hw), max(0.0, dp - hh))
            if best is None or edge < best[0]:
                best = (edge, dist, src)
        out.append([int(t), d.steam_at(c, t), d.steam_at(e, t), ob['mod'], round(best[0], 2), round(best[1]), best[2]])
    return out


def rail_validation(shots):
    """Agreement between inferred hits (geometry) and confirmed hits (server counter) for full-aim shots."""
    v = [s for s in shots if s['full_aim']]
    if not v:
        return None
    agree = sum(1 for s in v if s['confirmed_hit'] == s['inferred_hit'])
    return dict(n=len(v), agree=agree, pct=100.0 * agree / len(v))


def rail_summary(shots):
    shots = [s for s in shots if s.get('assessable', True)]
    n = len(shots)
    hits = [s for s in shots if s['hit']]
    hit_d = [s['dist'] for s in hits if not math.isnan(s['dist'])]
    out = dict(shots=n, hits=len(hits), acc=100.0 * len(hits) / n if n else float('nan'),
               kills=sum(1 for s in shots if s['kill']),
               avg_hit_dist=float(np.mean(hit_d)) if hit_d else float('nan'),
               max_hit_dist=float(np.max(hit_d)) if hit_d else float('nan'),
               long_hits=sum(1 for x in hit_d if x >= 1000))
    out['by_dist'] = {}
    for lo, hi, name in RAIL_DIST_BANDS:
        b = [s for s in shots if not math.isnan(s['dist']) and lo <= s['dist'] < hi]
        out['by_dist'][name] = (len(b), sum(1 for s in b if s['hit']))
    fa = [s for s in shots if s['full_aim'] and not math.isnan(s['speed'])]
    out['full_aim_shots'] = len(fa)
    out['by_speed'] = {}
    for lo, hi, name in SPEED_BANDS:
        b = [s for s in fa if lo <= s['speed'] < hi]
        out['by_speed'][name] = (len(b), sum(1 for s in b if s['hit']))
    fast = [s for s in fa if s['speed'] >= FAST_SPEED]
    out['fast_shots'] = len(fast)
    out['fast_hits'] = sum(1 for s in fast if s['hit'])
    out['fast_acc'] = 100.0 * out['fast_hits'] / len(fast) if fast else float('nan')
    slow = [s for s in fa if s['speed'] < 50]
    out['slow_acc'] = 100.0 * sum(1 for s in slow if s['hit']) / len(slow) if slow else float('nan')
    out['slow_shots'] = len(slow)
    timed = [s for s in fa if s['hit'] and s.get('on_target_ms') is not None]
    out['timed_hits'] = len(timed)
    out['median_on_target'] = float(np.median([s['on_target_ms'] for s in timed])) if timed else float('nan')
    ft = [s for s in timed if s['speed'] >= FAST_SPEED]
    out['fast_timed'] = len(ft)
    out['fast_first_contact'] = sum(1 for s in ft if s['on_target_ms'] <= 5)
    ef = [s['edge_frac'] for s in ft if s.get('edge_frac') is not None]
    out['edge_n'] = len(ef)
    import qla_aim
    out['edge_k'] = sum(1 for x in ef if x <= qla_aim.EDGE_FRAC)
    return out


WALL_FLAG_MS = 1000   # following a hidden enemy for 1 s+ (normal play topped out around 0.75 s in testing)
WALL_FLAG_MS_ENT = 1500   # from other players' rounded aim the bar is higher (normal play reached about 1.25 s)


CUE_WINDOW_MS = 10000


def add_cues(w, c, snd):
    """What the player could have known about the hidden enemy: last sound heard before the episode (up to 10 s),
    and the first sound heard during it."""
    b = snd.last_heard(c, w['enemy'], w['t'], CUE_WINDOW_MS)
    dur = snd.heard(c, w['enemy'], w['t'] + 1, w['t_end'])
    w['cue'] = dict(before=[b['ago'], b['what']] if b else None,
                    during=[dur['t'] - w['t'], dur['what']] if dur else None)


def cue_text(e):
    """'Last seen 1.4 s before. Last heard 3.2 s before (footstep).' from what the demo shows the player knew."""
    out = []
    if 'seen' in e:
        out.append('Last in direct sight %.1f s before.' % (e['seen'] / 1000.0) if e['seen'] is not None
                   else 'Not in direct sight at any point in the 5 s before.')
    c = e.get('cue')
    if c is not None:
        b, d = c.get('before'), c.get('during')
        out.append('Last sound event from them in hearing range %.1f s before (%s).' % (b[0] / 1000.0, b[1]) if b
                   else 'No sound event from them was recorded within hearing range in the 10 s before.')
        if d:
            out.append('Heard during it: %s, %.1f s in.' % (d[1], d[0] / 1000.0))
        elif e.get('type') in ('wall', 'wallq'):
            out.append('No sound event from them was recorded within hearing range during it.')
    return ' '.join(out)


QUIET_BEFORE_MS = 2000   # a hidden enemy counts as silent if they made no sound the player could hear from 2 s before


def wall_summary(w):
    if w is None:
        return None
    tr = [e for e in w if e['tracked']]
    q = [e for e in w if e.get('silent')]
    qf = [e for e in w if e.get('silent_full')]
    return dict(n=len(w), tracked=len(tr), reversals=sum(1 for e in tr if e['reversal']),
                silent_full_n=len(qf), silent_full_tracked=sum(1 for e in qf if e['tracked']),
                longest_ms=max([e.get('run_ms', e['on_ms']) for e in w if e['tracked']], default=0), on_ms=sum(e['on_ms'] for e in w),
                silent_n=len(q), silent_tracked=sum(1 for e in q if e['tracked']))


def flick_summary(fl):
    return dict(n=len(fl), center=sum(1 for f in fl if f['center']), corrected=sum(1 for f in fl if f['corrected']))


def crossing_summary(cr):
    return dict(n=len(cr), fired=sum(1 for x in cr if x['fired']))


def lg_summary(lgs):
    fire = sum(x['fire_snaps'] for x in lgs)
    hits = sum(x['hits'] for x in lgs)
    shots = fire / 2.0  # LG fires every 50 ms; snapshots are every 25 ms
    reactions = [r for x in lgs for r in x['reactions']]
    by = defaultdict(lambda: [0, 0])
    for x in lgs:
        for k, (a, b) in x['by_range'].items():
            by[k][0] += a
            by[k][1] += b
    return dict(fire_seconds=fire * 0.025, shots=shots, hits=hits,
                acc=100.0 * hits / shots if shots else float('nan'),
                by_range={k: (v[0] / 2.0, v[1]) for k, v in by.items()},
                reaction_n=len(reactions),
                reaction_median=float(np.median(reactions)) if reactions else float('nan'),
                reaction_fast=sum(1 for r in reactions if r <= 75))


def flagged_moments(res):
    """Moments worth a manual look. Uncalibrated: these are review prompts, not accusations."""
    d = res['demo']
    out = []
    for idx, s in enumerate(res['shots']):
        if not s['full_aim'] or not s['hit'] or math.isnan(s['speed']):
            continue
        dist = s['dist'] if not math.isnan(s['dist']) else 0
        kind = why = None
        if s['speed'] >= 300 and dist >= 500:
            kind = 'Rail hit during a very fast swipe'
            why = 'Crosshair moving %.0f deg/s through the shot; target %.0f units away.' % (s['speed'], dist)
        elif (not math.isnan(s['pre_speed']) and s['pre_speed'] >= 200 and s['speed'] >= 200
              and s['speed'] >= 0.9 * s['pre_speed'] and dist >= 700):
            kind = 'Rail hit with no slowdown before firing'
            why = 'Swipe at %.0f deg/s before the shot and %.0f deg/s through it; target %.0f units away.' % (
                s['pre_speed'], s['speed'], dist)
        if kind:
            out.append(dict(t=s['t'], clock=d.clock(s['t']), demo_clock=d.demo_clock(s['t']), player=s['name'],
                            key=player_key(s['steam'], s['name']), target=s['target_name'], kind=kind, why=why,
                            target_key=(player_key(d.steam_at(s['target'], s['t']), s['target_name'])
                                        if s.get('target') is not None else None),
                            kill=s['kill'], speed=s['speed'], dist=dist, shot_idx=idx,
                            on_target_ms=s.get('on_target_ms')))
    for P in res['players'].values():
        for k, w in enumerate(P.get('walls') or []):
            if w['tracked'] and w.get('run_ms', w['on_ms']) >= WALL_FLAG_MS:
                tm = (w['t'] + w['t_end']) // 2
                out.append(dict(t=tm, clock=d.clock(tm), demo_clock=d.demo_clock(tm), player=P['name'],
                                key=P['key'], target=d.name_at(w['enemy'], tm), kind='Followed a hidden enemy through walls',
                                why=('Crosshair stayed on %s for %.1f s without a break while they were behind walls and moving%s. ' % (
                                    d.name_at(w['enemy'], tm), w.get('run_ms', w['on_ms']) / 1000.0,
                                    ', including a change of direction' if w['reversal'] else '')
                                     + cue_text(dict(type='wall', seen=w.get('seen_ago'), cue=w.get('cue')))).strip(),
                                kill=False, speed=float('nan'), dist=float('nan'), shot_idx='w%d_%d' % (P['client'], k),
                                on_target_ms=None, target_key=player_key(d.steam_at(w['enemy'], tm), d.name_at(w['enemy'], tm)),
                                wall=dict(client=P['client'], enemy=w['enemy'], t=w['t'], t_end=w['t_end'],
                                          run_t=w.get('run_t'), seen=w.get('seen_ago'), cue=w.get('cue'))))
        for k, w in enumerate(P.get('walls_ent') or []):
            if w['tracked'] and w.get('run_ms', w['on_ms']) >= WALL_FLAG_MS_ENT:
                tm = (w['t'] + w['t_end']) // 2
                out.append(dict(t=tm, clock=d.clock(tm), demo_clock=d.demo_clock(tm), player=P['name'],
                                key=P['key'], target=d.name_at(w['enemy'], tm),
                                kind='Followed a hidden enemy through walls (seen in another player\'s demo)',
                                why='Aim stayed on %s for %.1f s without a break while they were behind walls and moving%s. Measured from '
                                    'this demo\'s record of %s, with aim rounded to whole degrees; the clip plays from the '
                                    'recording player\'s view.' % (
                                    d.name_at(w['enemy'], tm), w.get('run_ms', w['on_ms']) / 1000.0,
                                    ', including a change of direction' if w['reversal'] else '', P['name']),
                                kill=False, speed=float('nan'), dist=float('nan'), shot_idx='x%d_%d' % (P['client'], k),
                                on_target_ms=None, target_key=player_key(d.steam_at(w['enemy'], tm), d.name_at(w['enemy'], tm)),
                                wall=dict(client=P['client'], enemy=w['enemy'], t=w['t'],
                                          t_end=w['t_end'], ent=True, run_t=w.get('run_t'), seen=w.get('seen_ago'))))
    return out
