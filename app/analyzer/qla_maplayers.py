"""v0.18.15 presentation-only map layers for the top-down replay panel (reconstruction from map geometry, NOT the
player's rendered screen). Computed from the cached map file; nothing here affects any check.

Layers, each kept separate so the picture can't claim more than the geometry supports:
  floors   upward-facing top faces (slope up to 45.6 deg, Quake 3's walkable limit) of solid brushes: geometric floor
           SURFACES, not a navigation map. Each has its height and a band: 'in' (between the lower player's feet and
           the higher player's head), 'above' (over both players: drawn only as an outline, so a bridge never merges
           with the room under it) or 'below' (dimmed).
  see      cross-sections (at the same height as the wall slice) of brushes the wall checks treat as see-through, with
           how certain that is: 'certain' (map or shader script says so) or 'name' (judged from the texture name).
  clip     invisible collision (player clip etc.): blocks movement, never sight.
  pads     jump pads and teleporters (trigger_push / trigger_teleport brush models).
The blocking walls themselves stay exactly as stored with the replay (the same geometry the line-of-sight check
uses); curved surfaces appear only there, as outlines."""
import os
import re
import struct

import numpy as np

import qla_bsp as B

LAYER_VERSION = 1
WALKABLE_NZ = 0.7
CONTENTS_PLAYERCLIP = 0x10000
_CACHE = {}


def _face(n, d, k):
    """Polygon of side k of a convex brush (planes n.x <= d), or None."""
    nk, dk = n[k], d[k]
    a = np.array([1.0, 0, 0]) if abs(nk[0]) < 0.9 else np.array([0, 1.0, 0])
    u = np.cross(nk, a)
    u /= np.linalg.norm(u)
    v = np.cross(nk, u)
    o = nk * dk
    R = 65536.0
    poly = [o + R * (u + v), o + R * (u - v), o + R * (-u - v), o + R * (-u + v)]
    for j in range(len(d)):
        if j == k:
            continue
        out = []
        for i in range(len(poly)):
            p, q = poly[i], poly[(i + 1) % len(poly)]
            fp, fq = float(n[j] @ p - d[j]), float(n[j] @ q - d[j])
            if fp <= 1e-6:
                out.append(p)
            if (fp < -1e-6 and fq > 1e-6) or (fp > 1e-6 and fq < -1e-6):
                out.append(p + (q - p) * (fp / (fp - fq)))
        poly = out
        if len(poly) < 3:
            return None
    return poly


def _slice(n, d, z, box):
    """Cross-section of a convex brush at height z, clipped to box, as a flat xy polygon (or None)."""
    x0, y0, x1, y1 = box
    poly = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    for k in range(len(d)):
        a, b, c = n[k]
        lim = d[k] - c * z
        if abs(a) < 1e-9 and abs(b) < 1e-9:
            if lim < 0:
                return None
            continue
        out = []
        for i in range(len(poly)):
            p, q = poly[i], poly[(i + 1) % len(poly)]
            fp, fq = a * p[0] + b * p[1] - lim, a * q[0] + b * q[1] - lim
            if fp <= 0:
                out.append(p)
            if (fp < 0) != (fq < 0) and fp != fq:
                t = fp / (fp - fq)
                out.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
        poly = out
        if len(poly) < 3:
            return None
    return poly


def load(path, scripts=None):
    """Parse a map once: every world brush with its class, planes and bounds; jump pads and teleporters."""
    key = (path, id(scripts))
    if key in _CACHE:
        return _CACHE[key]
    with open(path, 'rb') as f:
        data = f.read()
    lumps = [struct.unpack_from('<ii', data, 8 + 8 * i) for i in range(17)]

    def lump(name):
        off, ln = lumps[B.LUMPS.index(name)]
        return data[off:off + ln]
    sh = lump('shaders')
    shaders = []
    for i in range(len(sh) // 72):
        name = sh[i * 72:i * 72 + 64].split(b'\0', 1)[0].decode('latin-1')
        sflags, contents = struct.unpack_from('<ii', sh, i * 72 + 64)
        shaders.append((name, sflags, contents))
    pl = np.frombuffer(lump('planes'), dtype='<f4').reshape(-1, 4).astype(np.float64)
    br = np.frombuffer(lump('brushes'), dtype='<i4').reshape(-1, 3)
    bs = np.frombuffer(lump('brushsides'), dtype='<i4').reshape(-1, 2)
    mraw = lump('models')
    models = [struct.unpack_from('<6f', mraw, i * 40) for i in range(len(mraw) // 40)]
    mi = np.frombuffer(mraw, dtype='<i4').reshape(-1, 10)
    wf, wn = int(mi[0][8]), int(mi[0][9])
    brushes = []
    for b in range(wf, wf + wn):
        first, cnt, shader = (int(x) for x in br[b])
        contents = shaders[shader][2] if 0 <= shader < len(shaders) else 0
        sides = bs[first:first + cnt]
        sts = [shaders[s] for p, s in sides if 0 <= s < len(shaders)]
        names = [x[0].lower() for x in sts] + [shaders[shader][0].lower() if 0 <= shader < len(shaders) else '']
        if contents & CONTENTS_PLAYERCLIP and not contents & B.CONTENTS_SOLID:
            cls = 'clip'
        elif not contents & B.CONTENTS_SOLID:
            continue
        elif contents & B.CONTENTS_TRANSLUCENT:
            cls = 'see:certain'
        elif all(any(k in nm for k in B.INVISIBLE) for nm in names if nm):
            cls = 'clip'
        else:
            vis = [x for x in sts if x[0] and not any(k in x[0].lower() for k in B.FILLER)]
            if vis and all(B.is_see_through(x[0], x[2], scripts) for x in vis):
                cert = all((x[2] & B.CONTENTS_TRANSLUCENT) or (scripts and x[0].lower() in scripts) for x in vis)
                cls = 'see:certain' if cert else 'see:name'
            else:
                cls = 'block'
        idx = sides[:, 0]
        n, d = pl[idx, :3].copy(), pl[idx, 3].copy()
        faces = [_face(n, d, k) for k in range(len(d))]
        pts = [p for f in faces if f for p in f]
        if not pts:
            continue
        P = np.array(pts)
        brushes.append(dict(cls=cls, n=n, d=d, faces=faces, lo=P.min(0), hi=P.max(0)))
    pads = []
    txt = lump('entities').decode('latin-1', 'replace')
    for blk in re.findall(r'\{([^{}]*)\}', txt):
        kv = dict(re.findall(r'"([^"]*)"\s+"([^"]*)"', blk))
        cl = kv.get('classname', '')
        m = kv.get('model', '')
        if cl in ('trigger_push', 'trigger_teleport') and m.startswith('*'):
            try:
                mn = models[int(m[1:])]
            except (ValueError, IndexError):
                continue
            pads.append(('jump pad' if cl == 'trigger_push' else 'teleporter', mn))
    out = dict(brushes=brushes, pads=pads)
    _CACHE[key] = out
    return out


def layers(path, top, scripts=None):
    """Layers for one stored top-down panel (its box, eye height and per-frame target heights)."""
    M = load(path, scripts)
    x0, y0, x1, y1 = top['box']
    z = float(top['z'])
    dzs = [q[4] for q in top.get('pos') or [] if q]
    zs = [z] + [z + v for v in dzs]
    feet = min(zs) - 64.0           # eye is ~26 above the origin, feet 24 below it
    head = max(zs) + 16.0
    floors, see, clip = [], [], []
    for b in M['brushes']:
        lo, hi = b['lo'], b['hi']
        if hi[0] < x0 or lo[0] > x1 or hi[1] < y0 or lo[1] > y1:
            continue
        if b['cls'] != 'clip':
            for k, f in enumerate(b['faces']):
                if f is None or b['n'][k][2] < WALKABLE_NZ:
                    continue
                fz = float(np.mean([p[2] for p in f]))
                if fz < feet - 512 or fz > head + 512:
                    continue
                band = 'in' if feet - 8 <= fz <= head else ('above' if fz > head else 'below')
                floors.append([round(fz), band, [round(v) for p in f for v in (p[0], p[1])]])
        if lo[2] <= z <= hi[2]:
            if b['cls'].startswith('see'):
                s = _slice(b['n'], b['d'], z, (x0, y0, x1, y1))
                if s:
                    see.append([b['cls'][4:], [round(v) for p in s for v in p]])
            elif b['cls'] == 'clip':
                s = _slice(b['n'], b['d'], z, (x0, y0, x1, y1))
                if s:
                    clip.append([round(v) for p in s for v in p])
    floors.sort(key=lambda f: f[0])
    pads = []
    for kind, mn in M['pads']:
        if mn[3] < x0 or mn[0] > x1 or mn[4] < y0 or mn[1] > y1:
            continue
        pads.append([kind, round(mn[0]), round(mn[1]), round(mn[3]), round(mn[4]), round((mn[2] + mn[5]) / 2)])
    return dict(v=LAYER_VERSION, band=[round(feet), round(head)], floors=floors, see=see, clip=clip, pads=pads,
                caption='Reconstruction from map geometry, not the player\'s rendered screen.')
