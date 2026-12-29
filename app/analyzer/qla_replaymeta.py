"""v0.18.15 presentation-only replay metadata: which weapon each player held during a replay.

Kept in its own versioned files, qla_reports\\replay_meta\\<slug>.json, so results (data\\) and measurement side
files (measures\\) are never rewritten. Each entry is bound to the exact stored replay by a fingerprint of its frame
times and view angles; if it does not match (or the file is missing), the replay plays exactly as before.

What is observed (and nothing more is claimed):
  recorder / followed player: the weapon and its state at every 25 ms snapshot, straight from the player state
    (0 ready, 1 raising, 2 lowering, 3 firing). A switch shows as the old weapon lowering, then the new one raising.
    Switch times are whatever the server used (pmove_WeaponDropTime / RaiseTime); none is assumed.
  other players: only the weapon their entity carries in each snapshot they are seen in, plus whether they are
    firing a continuous weapon (EF_FIRING). Not seen = unknown (never carried forward). A change between two
    sightings is an "observed change" between those times, not an exact switch moment.
The event's own weapon (the rail-trail event etc.) stays separate and authoritative; this is display only."""
import hashlib
import json
import os

import numpy as np

META_VERSION = 1
WEAPONS = {0: 'none', 1: 'Gauntlet', 2: 'Machinegun', 3: 'Shotgun', 4: 'Grenade Launcher', 5: 'Rocket Launcher',
           6: 'Lightning Gun', 7: 'Railgun', 8: 'Plasma Gun', 9: 'BFG', 10: 'Grappling Hook', 11: 'Nailgun',
           12: 'Proximity Launcher', 13: 'Chaingun', 14: 'Heavy Machinegun'}
SHORT = {1: 'GT', 2: 'MG', 3: 'SG', 4: 'GL', 5: 'RL', 6: 'LG', 7: 'RG', 8: 'PG', 9: 'BFG', 10: 'GH', 11: 'NG',
         12: 'PL', 13: 'CG', 14: 'HMG'}
STATES = {0: 'ready', 1: 'raising', 2: 'lowering', 3: 'firing or reloading'}
EF_FIRING = 1 << 8


def fingerprint(R):
    """Binds metadata to one stored replay: its frame times and the shooter's view angles, as stored."""
    s = json.dumps([[f[0], f[1], f[2]] for f in R.get('frames') or []], separators=(',', ':'))
    return hashlib.sha256(s.encode('utf-8')).hexdigest()[:16]


def _locate(d, R):
    """Index of the first player-state snapshot of this replay, matched on every frame's view angles and time steps;
    None if the replay cannot be matched exactly (then no metadata is written for it)."""
    F = R.get('frames') or []
    if not F or not d.n:
        return None
    p = d.pov
    yaw, pit, ct = np.round(p['yaw'], 4), np.round(p['pitch'], 4), p['cmdTime']
    cand = np.nonzero((yaw == F[0][1]) & (pit == F[0][2]))[0]
    for j0 in cand:
        if j0 + len(F) > d.n:
            continue
        ok = True
        for k, f in enumerate(F):
            j = j0 + k
            if yaw[j] != f[1] or pit[j] != f[2] or abs((ct[j] - ct[j0]) - (f[0] - F[0][0])) > 0.15:
                ok = False
                break
        if ok:
            return int(j0)
    return None


def _changes(seq):
    """[(frame index, value...)] keeping only changes (first frame always)."""
    out, last = [], object()
    for k, v in enumerate(seq):
        if v != last:
            out.append([k] + list(v))
            last = v
    return out


def build(d, replays, map_path=None, scripts=None):
    """{replay key: metadata} for the replays that can be matched exactly to this demo's snapshots. Replays with a
    top-down panel also get presentation map layers when the map file is available (see qla_maplayers)."""
    out = {}
    p = d.pov
    ew = getattr(d, 'ent_weap', {}) or {}
    for key, R in (replays or {}).items():
        try:
            j0 = _locate(d, R)
        except Exception:
            j0 = None
        if j0 is None:
            continue
        F = R['frames']
        shooter = [(int(p['weapon'][j0 + k]), int(p['wstate'][j0 + k])) for k in range(len(F))]
        targets = {}
        ids = sorted({x[0] for f in F for x in f[3]})
        for e in ids:
            seq = []
            for k in range(len(F)):
                t = int(p['t'][j0 + k])
                w = (ew.get(t) or {}).get(e % 64)
                seq.append((-1, 0) if w is None else (w[0], 1 if (w[1] & EF_FIRING) else 0))
            targets[str(e)] = _changes(seq)
        out[key] = dict(fp=fingerprint(R), n=len(F), t0=F[0][0], t1=F[-1][0], shooter=_changes(shooter),
                        targets=targets)
        if R.get('top') and map_path and os.path.exists(map_path):
            try:
                import qla_maplayers as ML
                out[key]['map'] = ML.layers(map_path, R['top'], scripts)
            except Exception:
                pass
    return out


def path(out_dir, slug):
    return os.path.join(out_dir, 'replay_meta', slug + '.json')


def write(out_dir, slug, demo_sha1, meta):
    """Atomic write; never touches results or measurement side files."""
    os.makedirs(os.path.join(out_dir, 'replay_meta'), exist_ok=True)
    doc = dict(meta_version=META_VERSION, slug=slug, demo_sha1=demo_sha1, replays=meta,
               note='presentation only; bound to each replay by fingerprint')
    p = path(out_dir, slug)
    tmp = p + '.tmp%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(doc, f, separators=(',', ':'))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def load(out_dir, r):
    """Validated metadata for a result's replays: {key: meta} for entries whose fingerprint, frame count and demo
    match exactly. Anything else is left out, so those replays play exactly as before."""
    try:
        with open(path(out_dir, r['slug']), encoding='utf-8') as f:
            doc = json.load(f)
    except (OSError, ValueError, KeyError):
        return {}
    if doc.get('meta_version') != META_VERSION or (r.get('sha1') and doc.get('demo_sha1') != r.get('sha1')):
        return {}
    out = {}
    for key, R in (r.get('replays') or {}).items():
        m = (doc.get('replays') or {}).get(key)
        if m and m.get('n') == len(R.get('frames') or []) and m.get('fp') == fingerprint(R):
            out[key] = m
    return out


def at(changes, k):
    """Value of a change list at frame k (None before the first entry)."""
    cur = None
    for c in changes:
        if c[0] <= k:
            cur = c[1:]
        else:
            break
    return cur


def label(meta, k, target=None):
    """('Railgun', 'ready', 'RG') for the shooter at frame k, and the target's weapon text."""
    sh = at(meta.get('shooter') or [], k)
    s = None
    if sh:
        s = (WEAPONS.get(sh[0], 'weapon %d' % sh[0]), STATES.get(sh[1], ''), SHORT.get(sh[0], ''))
    tw = None
    if target is not None:
        tv = at((meta.get('targets') or {}).get(str(target)) or [], k)
        if tv:
            tw = 'not seen' if tv[0] < 0 else WEAPONS.get(tv[0], 'weapon %d' % tv[0]) + (' (firing)' if tv[1] else '')
    return s, tw


def switches(meta):
    """Frame indices where the shooter's weapon changed (observed), for timeline markers."""
    out, last = [], None
    for c in meta.get('shooter') or []:
        if last is not None and c[1] != last:
            out.append(c[0])
        last = c[1]
    return out


def find(out_dir, slug, R, sha1=None):
    """Metadata for a replay copy (e.g. one held by evidence items), matched only by its exact fingerprint."""
    try:
        with open(path(out_dir, slug), encoding='utf-8') as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    if doc.get('meta_version') != META_VERSION or (sha1 and doc.get('demo_sha1') != sha1):
        return None
    fp, n = fingerprint(R), len(R.get('frames') or [])
    for m in (doc.get('replays') or {}).values():
        if m.get('fp') == fp and m.get('n') == n:
            return m
    return None


def with_weapons(R, meta):
    """A shallow copy of a replay carrying its weapon metadata for rendering (never saved back)."""
    if not meta:
        return R
    R2 = dict(R)
    R2['_w'] = meta
    return R2


def map_inputs(out_dir, map_name):
    """(cached map file, see-through script table) for map layers, or (None, None)."""
    p = os.path.join(out_dir, 'maps', (map_name or '').lower() + '.bsp')
    if not os.path.exists(p):
        return None, None
    try:
        with open(os.path.join(out_dir, 'maps', '_materials.json'), encoding='utf-8') as f:
            sc = json.load(f)
        sc = sc.get('shaders') if isinstance(sc, dict) else None
        sc = {k.lower(): v for k, v in sc.items()} if isinstance(sc, dict) else None
    except (OSError, ValueError, AttributeError):
        sc = None
    return p, sc
