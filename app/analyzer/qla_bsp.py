"""Quake 3 / Quake Live map (IBSP v46/47) reader with a line-of-sight test against opaque walls.

Only world brushes that are solid and opaque block sight. Not counted as walls: player/weapon clip (invisible),
translucent brushes (glass, grates marked trans), movers such as doors, and curved patch surfaces. When unsure the
tracer says "visible", so the wallhack check errs toward not accusing anyone.
"""
import math, os, struct, zipfile
import numpy as np

CONTENTS_SOLID = 1
CONTENTS_TRANSLUCENT = 0x20000000
SURF_NODRAW = 0x80
SURF_SKY = 0x4
LUMPS = ['entities', 'shaders', 'planes', 'nodes', 'leafs', 'leaffaces', 'leafbrushes', 'models', 'brushes',
         'brushsides', 'drawverts', 'drawindexes', 'fogs', 'surfaces', 'lightmaps', 'lightgrid', 'visibility']
EPS = 0.125
SEE_THROUGH = ('glass', 'grate', 'fog', 'water', 'slime', 'lava', 'trans', 'sky', 'mesh', 'fence', 'chain', 'beam',
               'flare', 'light', 'nodraw', 'caulk', 'clip', 'trigger')
INVISIBLE = ('clip', 'trigger', 'invisible', 'hint', 'skip', 'origin', 'areaportal', 'nodraw_solid', 'portal')
# v0.18.4: materials you can see through even when the map does not mark them translucent (fences, grates, glass).
# The map's own shader scripts decide when they are available; these words are the fallback for textures that
# have no script. When unsure, the tracer says "visible", so the wall checks err toward not accusing anyone.
SEE_WORDS = ('glass', 'fence', 'grate', 'grating', 'mesh', 'chain', 'lattice', 'web', 'net_', '_net', 'bars',
             'window', 'trans', 'screen', 'wire')
NOT_SEE = ('notrans', 'nontrans', 'opaque', 'plate', 'lamp', 'light', 'support', 'frame', 'trim', 'girder')
FILLER = ('caulk', 'nodraw', 'clip', 'hint', 'skip', 'trigger', 'common/', 'origin', 'areaportal')
GEOM_VERSION = 2


def looks_see_through(name):
    nm = name.lower()
    return any(w in nm for w in SEE_WORDS) and not any(w in nm for w in NOT_SEE)


def parse_shader_scripts(text):
    """Shader names that render see-through: an alpha test (fences, grates), a blended first stage (glass), or
    surfaceparm trans. Returns {name: True/False} for every shader defined."""
    import re
    out = {}
    text = re.sub(r'//[^\n]*', '', text)
    toks = re.findall(r'[{}]|[^\s{}]+', text)
    i, n = 0, len(toks)
    while i < n:
        name = toks[i].lower()
        if i + 1 < n and toks[i + 1] == '{':
            depth, j, stage, first_blend, alpha, trans, nodraw = 1, i + 2, 0, None, False, False, False
            while j < n and depth:
                t = toks[j]
                if t == '{':
                    depth += 1
                    if depth == 2:
                        stage += 1
                elif t == '}':
                    depth -= 1
                else:
                    tl = t.lower()
                    if tl == 'alphafunc':
                        alpha = True
                    elif tl == 'surfaceparm' and j + 1 < n:
                        p = toks[j + 1].lower()
                        trans |= p == 'trans'
                        nodraw |= p == 'nodraw'
                    elif tl == 'blendfunc' and depth == 2 and stage == 1 and first_blend is None:
                        a = toks[j + 1].lower() if j + 1 < n else ''
                        b = toks[j + 2].lower() if j + 2 < n else ''
                        first_blend = a in ('blend', 'add') or (a, b) in (
                            ('gl_src_alpha', 'gl_one_minus_src_alpha'), ('gl_one', 'gl_one'),
                            ('gl_src_alpha', 'gl_one'), ('gl_one_minus_src_alpha', 'gl_src_alpha'))
                j += 1
            out[name] = (alpha or trans or bool(first_blend)) and not nodraw
            i = j
        else:
            i += 1
    return out


def see_through_scripts(sources, cache_path=None):
    """{shader: see-through?} from every shader script in the pk3 files (map packs and the game's own), cached."""
    import json
    stamp = []
    for src in sources:
        if src.lower().endswith('.pk3') and os.path.exists(src):
            try:
                stamp.append([src, int(os.path.getmtime(src)), os.path.getsize(src)])
            except OSError:
                pass
    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path, encoding='utf-8') as f:
                c = json.load(f)
            if c.get('stamp') == stamp and c.get('v') == GEOM_VERSION:
                return c['shaders']
        except (OSError, ValueError):
            pass
    out = {}
    for src, _, _ in stamp:
        try:
            with zipfile.ZipFile(src) as z:
                for nm in z.namelist():
                    if nm.lower().startswith('scripts/') and nm.lower().endswith('.shader'):
                        try:
                            for k, v in parse_shader_scripts(z.read(nm).decode('latin-1')).items():
                                out[k] = out.get(k, False) or v
                        except Exception:
                            continue
        except (OSError, zipfile.BadZipFile, RuntimeError):
            continue
    if cache_path:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, 'w', encoding='utf-8') as f:
                json.dump(dict(v=GEOM_VERSION, stamp=stamp, shaders=out), f)
        except OSError:
            pass
    return out


def is_see_through(name, contents, scripts):
    if contents & CONTENTS_TRANSLUCENT:
        return True
    nm = name.lower()
    if scripts and nm in scripts:
        return scripts[nm]
    return looks_see_through(nm)


class BSP:
    def __init__(self, data, scripts=None):
        if data[:4] != b'IBSP':
            raise ValueError('not a Quake 3 map')
        lumps = [struct.unpack_from('<ii', data, 8 + 8 * i) for i in range(17)]

        def lump(name):
            off, ln = lumps[LUMPS.index(name)]
            return data[off:off + ln]
        sh = lump('shaders')
        self.shaders = []
        for i in range(len(sh) // 72):
            name = sh[i * 72:i * 72 + 64].split(b'\0', 1)[0].decode('latin-1')
            sflags, contents = struct.unpack_from('<ii', sh, i * 72 + 64)
            self.shaders.append((name, sflags, contents))
        pl = np.frombuffer(lump('planes'), dtype='<f4').reshape(-1, 4).astype(np.float64)
        self.pn, self.pd = pl[:, :3].copy(), pl[:, 3].copy()
        self.nodes = np.frombuffer(lump('nodes'), dtype='<i4').reshape(-1, 9)
        lf = np.frombuffer(lump('leafs'), dtype='<i4').reshape(-1, 12)
        self.leaf_fb, self.leaf_nb = lf[:, 10].copy(), lf[:, 11].copy()
        self.leafbrushes = np.frombuffer(lump('leafbrushes'), dtype='<i4')
        br = np.frombuffer(lump('brushes'), dtype='<i4').reshape(-1, 3)
        bs = np.frombuffer(lump('brushsides'), dtype='<i4').reshape(-1, 2)
        md = np.frombuffer(lump('models'), dtype='<i4').reshape(-1, 10)
        world_first, world_n = int(md[0][8]), int(md[0][9])
        # which brushes block sight
        self.occluder = np.zeros(len(br), dtype=bool)
        self.brush_planes = [None] * len(br)
        for b in range(world_first, world_first + world_n):
            first, n, shader = (int(x) for x in br[b])
            contents = self.shaders[shader][2] if 0 <= shader < len(self.shaders) else 0
            if not contents & CONTENTS_SOLID or contents & CONTENTS_TRANSLUCENT:
                continue
            sides = bs[first:first + n]
            names = [self.shaders[s][0].lower() for p, s in sides if 0 <= s < len(self.shaders)]
            names.append(self.shaders[shader][0].lower() if 0 <= shader < len(self.shaders) else '')
            # invisible clip/trigger brushes stop players or shots but can be seen through.
            # caulk-only brushes are kept: they back curved walls and other solid geometry.
            if all(any(k in nm for k in INVISIBLE) for nm in names if nm):
                continue
            # see-through material (fence, grate, glass) the map did not mark translucent: every visible side is
            # see-through, and the rest are hidden filler faces (caulk, nodraw, clip)
            sts = [self.shaders[s] for p, s in sides if 0 <= s < len(self.shaders)]
            vis_sides = [x for x in sts if x[0] and not any(k in x[0].lower() for k in FILLER)]
            if vis_sides and all(is_see_through(x[0], x[2], scripts) for x in vis_sides):
                self.see_through_brushes = getattr(self, 'see_through_brushes', 0) + 1
                continue
            idx = sides[:, 0]
            self.occluder[b] = True
            self.brush_planes[b] = (self.pn[idx], self.pd[idx])
        self._scripts = scripts
        self._load_patches(lump('surfaces'), lump('drawverts'))
        self._wire_src = (lump('surfaces'), lump('drawverts'), lump('drawindexes'))
        self.name = ''
        self._load_places(lump('entities'))
        self._wire = None
        self.checked = np.zeros(len(br), dtype=np.int64)
        # flat arrays for the C tracer
        self._c_side_start = np.zeros(len(br), dtype=np.int32)
        self._c_side_count = np.zeros(len(br), dtype=np.int32)
        planes = []
        for b in range(len(br)):
            if self.occluder[b]:
                first, n = int(br[b][0]), int(br[b][1])
                self._c_side_start[b] = len(planes)
                self._c_side_count[b] = n
                planes += [int(x) for x in bs[first:first + n, 0]]
        self._c_side_plane = np.array(planes or [0], dtype=np.int32)
        self._c = None
        self.stamp = 0
        self.traces = 0
        _attach_c(self)

    def _load_places(self, ent):
        """Named map locations (target_location, the names shown in team chat) and the height range of spawn
        points, used to say which part and which level of the map a replay shows."""
        import re
        txt = ent.decode('latin-1', 'replace')
        self.locations, spawns = [], []
        for blk in re.findall(r'\{([^{}]*)\}', txt):
            kv = dict(re.findall(r'"([^"]*)"\s+"([^"]*)"', blk))
            o = kv.get('origin', '').split()
            if len(o) != 3:
                continue
            try:
                pos = np.array([float(x) for x in o])
            except ValueError:
                continue
            cls = kv.get('classname', '')
            if cls == 'target_location' and kv.get('message'):
                self.locations.append((pos, re.sub(r'\^.', '', kv['message']).strip()))
            elif cls.startswith('info_player'):
                spawns.append(pos[2])
        self.floor_range = (min(spawns), max(spawns)) if spawns else None

    def place(self, p):
        """Name of the nearest map location that can be seen from p (or simply the nearest), or ''."""
        if not self.locations or p is None:
            return ''
        order = sorted(self.locations, key=lambda x: float(np.linalg.norm(x[0] - p)))
        for pos, name in order[:6]:
            if not self.blocked(p, pos):
                return name
        return order[0][1]

    def level(self, z):
        """'lower level' / 'middle level' / 'upper level' for a standing height z (feet), from the spawn heights."""
        if not self.floor_range:
            return ''
        lo, hi = self.floor_range
        if hi - lo < 120:
            return 'single level'
        f = (z - lo) / (hi - lo)
        return 'lower level' if f < 0.34 else ('middle level' if f < 0.67 else 'upper level')

    def wire_edges(self):
        """Outline edges of every visible world surface, as an (N, 6) array of segment endpoints. Used to draw the
        walls see-through (like r_shownormals) in replays. Built once per map."""
        if self._wire is not None:
            return self._wire
        surf, verts, idx = self._wire_src
        V = np.frombuffer(verts, dtype=np.uint8).reshape(-1, 44)
        pos = np.frombuffer(V[:, :12].tobytes(), dtype='<f4').reshape(-1, 3).astype(np.float64)
        I = np.frombuffer(idx, dtype='<i4')
        model0 = None
        edges = {}

        def add(a, b):
            ka, kb = tuple(np.round(a).astype(int)), tuple(np.round(b).astype(int))
            if ka == kb:
                return
            k = (ka, kb) if ka < kb else (kb, ka)
            edges[k] = edges.get(k, 0) + 1
        out = []
        for i in range(len(surf) // 104):
            sh, fog, typ, fv, nv, fi, ni, lm = struct.unpack_from('<8i', surf, i * 104)
            name, sf, ct = self.shaders[sh] if 0 <= sh < len(self.shaders) else ('', 0, 0)
            nm = name.lower()
            if sf & (SURF_NODRAW | SURF_SKY) or any(k in nm for k in ('sky', 'clip', 'trigger', 'nodraw', 'caulk',
                                                                        'hint', 'skip', 'fog', 'flare')):
                continue
            if typ in (1, 3) and ni >= 3:
                face = {}
                for t in range(0, ni - 2, 3):
                    tri = [pos[fv + int(I[fi + t + k])] for k in range(3)]
                    for a, b in ((0, 1), (1, 2), (2, 0)):
                        ka = tuple(np.round(tri[a]).astype(int))
                        kb = tuple(np.round(tri[b]).astype(int))
                        k = (ka, kb) if ka < kb else (kb, ka)
                        face[k] = face.get(k, 0) + 1
                # a face's outline: edges used by only one of its triangles (inner diagonals are shared)
                for (ka, kb), n in face.items():
                    if n == 1 and ka != kb:
                        edges[(ka, kb)] = 1
            elif typ == 2:
                w, h = struct.unpack_from('<2i', surf, i * 104 + 96)
                if w < 3 or h < 3:
                    continue
                ctrl = pos[fv:fv + w * h].reshape(h, w, 3)
                for row in (ctrl[0], ctrl[-1], ctrl[:, 0], ctrl[:, -1]):
                    for a in range(len(row) - 1):
                        ka, kb = tuple(np.round(row[a]).astype(int)), tuple(np.round(row[a + 1]).astype(int))
                        if ka != kb:
                            edges[(ka, kb) if ka < kb else (kb, ka)] = 1
        self._wire = np.array([list(a) + list(b) for a, b in edges], dtype=np.float32).reshape(-1, 6)
        return self._wire

    def _load_patches(self, surf, verts):
        """Curved surfaces (arches, pillars, curved walls) as triangles. They block sight but are not brushes."""
        V = np.frombuffer(verts, dtype=np.uint8).reshape(-1, 44)
        pos = np.frombuffer(V[:, :12].tobytes(), dtype='<f4').reshape(-1, 3).astype(np.float64)
        tris = []
        groups = []
        for i in range(len(surf) // 104):
            sh, fog, typ, fv, nv, fi, ni, lm = struct.unpack_from('<8i', surf, i * 104)
            if typ != 2:
                continue
            w, h = struct.unpack_from('<2i', surf, i * 104 + 96)
            name, sf, ct = self.shaders[sh] if 0 <= sh < len(self.shaders) else ('', 0, 0)
            nm = name.lower()
            if sf & SURF_NODRAW or ct & CONTENTS_TRANSLUCENT or any(k in nm for k in SEE_THROUGH) or \
                    is_see_through(nm, ct, self._scripts):
                continue
            if w < 3 or h < 3:
                continue
            ctrl = pos[fv:fv + w * h].reshape(h, w, 3)
            start = len(tris)
            for py in range(0, h - 1, 2):
                for px in range(0, w - 1, 2):
                    grid = _bezier_grid(ctrl[py:py + 3, px:px + 3], 6)
                    n = grid.shape[0]
                    for a in range(n - 1):
                        for b in range(n - 1):
                            p00, p01, p10, p11 = grid[a, b], grid[a, b + 1], grid[a + 1, b], grid[a + 1, b + 1]
                            tris.append((p00, p01, p11))
                            tris.append((p00, p11, p10))
            if len(tris) > start:
                groups.append((start, len(tris)))
        if tris:
            T = np.array(tris)
            self.t0 = T[:, 0]
            self.e1 = T[:, 1] - T[:, 0]
            self.e2 = T[:, 2] - T[:, 0]
            self.tmin = T.min(axis=1) - 1.0
            self.tmax = T.max(axis=1) + 1.0
            # per-patch boxes so most traces only touch a few patches
            self.g_start = np.array([g[0] for g in groups])
            self.g_end = np.array([g[1] for g in groups])
            self.g_lo = np.array([self.tmin[a:b].min(axis=0) for a, b in groups])
            self.g_hi = np.array([self.tmax[a:b].max(axis=0) for a, b in groups])
        else:
            self.t0 = None
        self.n_patch_tris = len(tris)

    def patch_blocked(self, a, b):
        if self.t0 is None:
            return False
        lo = np.minimum(a, b)
        hi = np.maximum(a, b)
        d = b - a
        # segment vs patch boxes (slab test, vectorized)
        with np.errstate(divide='ignore', invalid='ignore'):
            inv = 1.0 / np.where(np.abs(d) < 1e-9, 1e-9, d)
            t1 = (self.g_lo - a) * inv
            t2 = (self.g_hi - a) * inv
        tn = np.minimum(t1, t2).max(axis=1)
        tf = np.maximum(t1, t2).min(axis=1)
        gs = np.nonzero((tn <= tf) & (tf >= 0) & (tn <= 1))[0]
        if not len(gs):
            return False
        cand = np.concatenate([np.arange(self.g_start[g], self.g_end[g]) for g in gs])
        cand = cand[np.all(self.tmax[cand] >= lo, axis=1) & np.all(self.tmin[cand] <= hi, axis=1)]
        if not len(cand):
            return False
        e1, e2, t0 = self.e1[cand], self.e2[cand], self.t0[cand]
        pv = np.cross(d, e2)
        det = np.einsum('ij,ij->i', e1, pv)
        ok = np.abs(det) > 1e-9
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        tv = a - t0
        u = np.einsum('ij,ij->i', tv, pv) * inv
        qv = np.cross(tv, e1)
        v = (qv @ d) * inv
        t = np.einsum('ij,ij->i', e2, qv) * inv
        hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0.002) & (t < 0.998)
        return bool(hit.any())

    @classmethod
    def load(cls, path):
        with open(path, 'rb') as f:
            return cls(f.read())

    # ---------- tracing ----------
    def blocked(self, a, b):
        """True if an opaque world brush or curved surface lies between points a and b."""
        if self._c is not None:
            self.traces += 1
            return bool(_LIB.qla_blocked(self._c, _dp(np.ascontiguousarray(a, dtype=np.float64)),
                                         _dp(np.ascontiguousarray(b, dtype=np.float64))))
        self.stamp += 1
        self.traces += 1
        a = np.asarray(a, dtype=np.float64)
        b = np.asarray(b, dtype=np.float64)
        return self._node(0, 0.0, 1.0, a, b) or self.patch_blocked(a, b)

    def visible_any(self, eye, pts):
        """True if any of the points can be seen from eye."""
        if self._c is not None:
            self.traces += len(pts)
            e = np.ascontiguousarray(eye, dtype=np.float64)
            P = np.ascontiguousarray(np.array(pts, dtype=np.float64).reshape(-1, 3))
            return bool(_LIB.qla_visible(self._c, _dp(e), _dp(P), len(P)))
        return any(not self.blocked(eye, p) for p in pts)

    def _node(self, num, f1, f2, a, b):
        while num >= 0:
            nd = self.nodes[num]
            pi = nd[0]
            n, dist = self.pn[pi], self.pd[pi]
            p1 = a + (b - a) * f1
            p2 = a + (b - a) * f2
            t1 = p1[0] * n[0] + p1[1] * n[1] + p1[2] * n[2] - dist
            t2 = p2[0] * n[0] + p2[1] * n[1] + p2[2] * n[2] - dist
            if t1 >= 0 and t2 >= 0:
                num = nd[1]
                continue
            if t1 < 0 and t2 < 0:
                num = nd[2]
                continue
            # crosses the plane: near side first
            frac = t1 / (t1 - t2)
            fm = f1 + (f2 - f1) * frac
            near, far = (nd[1], nd[2]) if t1 >= 0 else (nd[2], nd[1])
            if self._node(near, f1, fm, a, b):
                return True
            return self._node(far, fm, f2, a, b)
        return self._leaf(-1 - num, a, b)

    def _leaf(self, leaf, a, b):
        fb, nb = self.leaf_fb[leaf], self.leaf_nb[leaf]
        for k in range(fb, fb + nb):
            br = self.leafbrushes[k]
            if not self.occluder[br] or self.checked[br] == self.stamp:
                continue
            self.checked[br] = self.stamp
            n, dist = self.brush_planes[br]
            d1 = n @ a - dist
            d2 = n @ b - dist
            if np.any((d1 > 0) & (d2 > 0)):
                continue  # segment entirely in front of one face: misses this brush
            enter, leave = -1.0, 1.0
            ok = True
            for x1, x2 in zip(d1, d2):
                if x1 <= 0 and x2 <= 0:
                    continue
                f = (x1 - EPS) / (x1 - x2) if x1 > x2 else (x1 + EPS) / (x1 - x2)
                if x1 > x2:
                    enter = max(enter, f)
                else:
                    leave = min(leave, f)
                if enter >= leave:
                    ok = False
                    break
            if ok and enter < leave and 0.0 <= max(enter, 0.0) <= 1.0:
                return True
        return False


# ---------- optional C tracer (qla_trace.dll / .so next to this file) ----------
import ctypes
_LIB = None


def _dp(x):
    return x.ctypes.data_as(ctypes.c_void_p)


def _load_lib():
    global _LIB
    if _LIB is not None:
        return _LIB or None
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ('qla_trace.dll', 'qla_trace.so'):
        p = os.path.join(here, name)
        if os.path.exists(p):
            try:
                lib = ctypes.CDLL(p)
                lib.qla_ctx_new.restype = ctypes.c_void_p
                lib.qla_ctx_new.argtypes = [ctypes.c_void_p] * 6 + [ctypes.c_int] + [ctypes.c_void_p] * 3 + \
                    [ctypes.c_int] + [ctypes.c_void_p] * 5 + [ctypes.c_int] + [ctypes.c_void_p] * 4
                lib.qla_blocked.restype = ctypes.c_int
                lib.qla_blocked.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
                lib.qla_ctx_free.argtypes = [ctypes.c_void_p]
                lib.qla_visible.restype = ctypes.c_int
                lib.qla_visible.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
                _LIB = lib
                return lib
            except OSError:
                continue
    _LIB = False
    return None


def _attach_c(bsp):
    lib = _load_lib()
    if lib is None or os.environ.get('QLA_NO_C'):
        return
    keep = dict(
        nodes=np.ascontiguousarray(bsp.nodes[:, :3], dtype=np.int32),
        planes=np.ascontiguousarray(np.column_stack([bsp.pn, bsp.pd]), dtype=np.float64),
        fb=np.ascontiguousarray(bsp.leaf_fb, dtype=np.int32), nb=np.ascontiguousarray(bsp.leaf_nb, dtype=np.int32),
        lb=np.ascontiguousarray(bsp.leafbrushes, dtype=np.int32),
        occ=np.ascontiguousarray(bsp.occluder, dtype=np.uint8),
        ss=bsp._c_side_start, sc=bsp._c_side_count, sp=bsp._c_side_plane)
    if bsp.t0 is not None:
        for k in ('t0', 'e1', 'e2', 'tmin', 'tmax', 'g_lo', 'g_hi'):
            keep[k] = np.ascontiguousarray(getattr(bsp, k), dtype=np.float64)
        keep['gs'] = np.ascontiguousarray(bsp.g_start, dtype=np.int32)
        keep['ge'] = np.ascontiguousarray(bsp.g_end, dtype=np.int32)
        ntri, ngroup = len(keep['t0']), len(keep['gs'])
    else:
        z = np.zeros((1, 3))
        for k in ('t0', 'e1', 'e2', 'tmin', 'tmax', 'g_lo', 'g_hi'):
            keep[k] = z
        keep['gs'] = keep['ge'] = np.zeros(1, dtype=np.int32)
        ntri = ngroup = 0
    bsp._keep = keep
    k = keep
    ctx = lib.qla_ctx_new(_dp(k['nodes']), _dp(k['planes']), _dp(k['fb']), _dp(k['nb']), _dp(k['lb']), _dp(k['occ']),
                             len(bsp.occluder), _dp(k['ss']), _dp(k['sc']), _dp(k['sp']), ntri, _dp(k['t0']), _dp(k['e1']),
                             _dp(k['e2']), _dp(k['tmin']), _dp(k['tmax']), ngroup, _dp(k['g_lo']), _dp(k['g_hi']),
                             _dp(k['gs']), _dp(k['ge']))
    # self-check: the compiled tracer must agree with the Python one, otherwise don't use it
    rng = np.random.default_rng(12345)
    lo = np.array(bsp.nodes[0][3:6], dtype=np.float64)
    hi = np.array(bsp.nodes[0][6:9], dtype=np.float64)
    for _ in range(40):
        a = lo + (hi - lo) * rng.random(3)
        b = lo + (hi - lo) * rng.random(3)
        bsp.stamp += 1
        want = bsp._node(0, 0.0, 1.0, a, b) or bsp.patch_blocked(a, b)
        got = bool(lib.qla_blocked(ctx, _dp(np.ascontiguousarray(a)), _dp(np.ascontiguousarray(b))))
        if want != got:
            lib.qla_ctx_free(ctx)
            return
    bsp._c = ctx


def _bezier_grid(c, n):
    """Tessellate a 3x3 biquadratic control grid into (n+1)x(n+1) points."""
    t = np.linspace(0, 1, n + 1)
    B = np.stack([(1 - t) ** 2, 2 * t * (1 - t), t ** 2], axis=1)  # (n+1, 3)
    return np.einsum('ai,bj,ijk->abk', B, B, c)


def find_map(name, sources):
    """Read maps/<name>.bsp from a list of .bsp folders and .pk3 files."""
    target = 'maps/%s.bsp' % name.lower()
    for src in sources:
        if os.path.isdir(src):
            p = os.path.join(src, name + '.bsp')
            if os.path.exists(p):
                with open(p, 'rb') as f:
                    return f.read()
            continue
        try:
            with zipfile.ZipFile(src) as z:
                for n in z.namelist():
                    if n.lower() == target:
                        return z.read(n)
        except (OSError, zipfile.BadZipFile):
            continue
    return None


# ---------- top-down slice for replays ----------
def _brush_bounds(bsp):
    """Axis-aligned bounds of each occluder brush, from its axial side planes."""
    if getattr(bsp, '_bounds', None) is not None:
        return bsp._bounds
    lo = np.full((len(bsp.occluder), 3), -1e9)
    hi = np.full((len(bsp.occluder), 3), 1e9)
    for b in range(len(bsp.occluder)):
        if not bsp.occluder[b]:
            continue
        n, d = bsp.brush_planes[b]
        for k in range(len(d)):
            for ax in range(3):
                if abs(n[k][ax] - 1.0) < 1e-6:
                    hi[b][ax] = min(hi[b][ax], d[k])
                elif abs(n[k][ax] + 1.0) < 1e-6:
                    lo[b][ax] = max(lo[b][ax], -d[k])
    bsp._bounds = (lo, hi)
    return bsp._bounds


def slice_walls(bsp, z, x0, y0, x1, y1):
    """Where the horizontal plane at height z cuts the map, inside a box.
    Returns (polygons of solid brush cross-sections, line segments from curved surfaces)."""
    lo, hi = _brush_bounds(bsp)
    segs = []
    polys = []
    cand = np.nonzero(bsp.occluder & (lo[:, 2] <= z) & (hi[:, 2] >= z) & (hi[:, 0] >= x0) & (lo[:, 0] <= x1)
                      & (hi[:, 1] >= y0) & (lo[:, 1] <= y1))[0]
    for b in cand:
        n, d = bsp.brush_planes[b]
        poly = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        empty = False
        for k in range(len(d)):
            a, bb, c = n[k]
            lim = d[k] - c * z  # keep a*x + b*y <= lim
            if abs(a) < 1e-9 and abs(bb) < 1e-9:
                if lim < 0:
                    empty = True
                    break
                continue
            out = []
            for i in range(len(poly)):
                p, q = poly[i], poly[(i + 1) % len(poly)]
                fp = a * p[0] + bb * p[1] - lim
                fq = a * q[0] + bb * q[1] - lim
                if fp <= 0:
                    out.append(p)
                if (fp < 0) != (fq < 0) and fp != fq:
                    t = fp / (fp - fq)
                    out.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
            poly = out
            if len(poly) < 3:
                empty = True
                break
        if empty:
            continue
        polys.append([v for pt in poly for v in (round(pt[0]), round(pt[1]))])
    # curved surfaces crossing the plane
    if bsp.t0 is not None:
        A = bsp.t0
        B = bsp.t0 + bsp.e1
        C = bsp.t0 + bsp.e2
        zs = np.stack([A[:, 2], B[:, 2], C[:, 2]], axis=1)
        m = (zs.min(axis=1) <= z) & (zs.max(axis=1) >= z) & (bsp.tmax[:, 0] >= x0) & (bsp.tmin[:, 0] <= x1) \
            & (bsp.tmax[:, 1] >= y0) & (bsp.tmin[:, 1] <= y1)
        for i in np.nonzero(m)[0]:
            pts = []
            for P, Q in ((A[i], B[i]), (B[i], C[i]), (C[i], A[i])):
                if (P[2] - z) * (Q[2] - z) <= 0 and P[2] != Q[2]:
                    t = (z - P[2]) / (Q[2] - P[2])
                    pts.append((P[0] + (Q[0] - P[0]) * t, P[1] + (Q[1] - P[1]) * t))
            if len(pts) >= 2:
                segs.append([round(pts[0][0]), round(pts[0][1]), round(pts[1][0]), round(pts[1][1])])
    return polys, segs
