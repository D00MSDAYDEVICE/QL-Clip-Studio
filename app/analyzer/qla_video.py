"""Render an aim replay to an MP4 that plays in Windows Media Player (H.264, yuv420p).

v0.18 layout (1280x720):
  header     who (names AND Steam IDs), which demo and time, what was flagged
  left       the shooter's crosshair view; the target hitbox is solid when visible, dashed and hatched when hidden
  middle     wall moments: aim against the hidden target over time (bearing vs crosshair, and distance from the
             hitbox), hidden periods shaded; rail shots: the crosshair's path around the target
  right      map from above, zoomed on the shooter and target, with a small whole-area inset; where walls block the
             line of sight, the first blocking wall at eye height is marked
  timeline   the highlighted interval (what the check measured) and markers: last seen, last heard, tracking
             start/end, reappears, shot
  bottom     readouts, what the player could see or hear, and the data quality
The video plays the whole replay at real speed, then the highlighted part again in slow motion.
Needs: py -m pip install pillow imageio-ffmpeg
"""
import math, os, subprocess

W, H = 1280, 720
FPS = 30
COL = dict(bg=(15, 17, 21), panel=(30, 34, 43), line=(42, 47, 58), text=(230, 232, 236), muted=(154, 163, 178),
           acc=(232, 163, 61), bad=(229, 97, 91), good=(92, 194, 138), wall=(176, 124, 255), dim=(90, 96, 110),
           hidbg=(46, 36, 66), runbg=(70, 54, 26), blue=(127, 178, 255))


def available():
    try:
        import PIL  # noqa: F401
        import imageio_ffmpeg  # noqa: F401
        return True
    except ImportError:
        return False


def _font(size, bold=False):
    from PIL import ImageFont
    names = (['segoeuib.ttf', 'arialbd.ttf', 'DejaVuSans-Bold.ttf'] if bold else
             ['segoeui.ttf', 'arial.ttf', 'DejaVuSans.ttf'])
    for n in names:
        for p in (n, os.path.join(os.environ.get('WINDIR', 'C:\\Windows'), 'Fonts', n),
                  os.path.join('/usr/share/fonts/truetype/dejavu', n)):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap(a):
    return (a + 180.0) % 360.0 - 180.0


def _la(a, b, s):
    return a + _wrap(b - a) * s


def _mix(c, k, bg=COL['panel']):
    return tuple(int(bg[i] + (c[i] - bg[i]) * k) for i in range(3))


def _idx(F, t):
    i = 1
    while i < len(F) and F[i][0] < t:
        i += 1
    return i


def _at(R, t):
    F = R['frames']
    i = _idx(F, t)
    a, b = F[max(0, i - 1)], F[min(len(F) - 1, i)]
    s = min(1.0, max(0.0, (t - a[0]) / (b[0] - a[0]))) if b[0] > a[0] else 0.0
    tg = []
    for x in a[3]:
        y = next((z for z in b[3] if z[0] == x[0]), x)
        hid = (x[6] if s < 0.5 else y[6]) if len(x) > 6 and len(y) > 6 else 0
        tg.append(dict(id=x[0], yaw=_la(x[1], y[1], s), pitch=x[2] + (y[2] - x[2]) * s, hy=x[3] + (y[3] - x[3]) * s,
                       hp=x[4] + (y[4] - x[4]) * s, dist=x[5] + (y[5] - x[5]) * s, hid=hid))
    return dict(yaw=_la(a[1], b[1], s), pitch=a[2] + (b[2] - a[2]) * s, tg=tg,
                i=max(0, i - 1) if s < 0.5 else min(len(F) - 1, i))


def _speed(R, t):
    F = R['frames']
    i = 1
    while i < len(F) - 1 and F[i][0] < t:
        i += 1
    a, b = F[i - 1], F[i]
    dt = (b[0] - a[0]) / 1000.0
    return math.hypot(_wrap(b[1] - a[1]), b[2] - a[2]) / dt if dt > 0 else 0.0


def _tgt(R, st):
    return next((x for x in st['tg'] if x['id'] == R.get('target')), None)


def _star(d, x, y, r, col):
    pts = []
    for k in range(10):
        rr = r if k % 2 == 0 else r * 0.42
        a = -math.pi / 2 + k * math.pi / 5
        pts.append((x + math.cos(a) * rr, y + math.sin(a) * rr))
    d.polygon(pts, fill=col)


def _dashed(d, a, b, col, width=2, dash=9, gap=6):
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    if L < 1:
        return
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    s = 0.0
    while s < L:
        e = min(L, s + dash)
        d.line([(a[0] + ux * s, a[1] + uy * s), (a[0] + ux * e, a[1] + uy * e)], fill=col, width=width)
        s = e + gap


def _arrow(d, ox, oy, ang, r, col):
    ex, ey = ox + math.cos(ang) * r, oy + math.sin(ang) * r
    d.polygon([(ex + math.cos(ang) * 12, ey + math.sin(ang) * 12),
               (ex + math.cos(ang + 2.5) * 10, ey + math.sin(ang + 2.5) * 10),
               (ex + math.cos(ang - 2.5) * 10, ey + math.sin(ang - 2.5) * 10)], fill=col)


def _fit(d, text, font, width):
    if d.textlength(text, font=font) <= width:
        return text
    while text and d.textlength(text + '...', font=font) > width:
        text = text[:-1]
    return text + '...'


# ---------------------------------------------------------------------------------------------------------------
# What the replay knows about each frame

def _series(R):
    """Per frame: (t, target present, hidden, bearing yaw, pitch, aim error in hitbox half-widths, error deg)."""
    out = []
    for f in R['frames']:
        x = next((z for z in f[3] if z[0] == R.get('target')), None)
        if x is None:
            out.append((f[0], False, None, None, None, None, None))
            continue
        dy, dp = _wrap(f[1] - x[1]), f[2] - x[2]
        u = max(abs(dy) / max(x[3], 0.05), abs(dp) / max(x[4], 0.05))
        hid = bool(x[6]) if len(x) > 6 else None
        out.append((f[0], True, hid if R.get('walls') else None, x[1], x[2], u, math.hypot(dy, dp)))
    return out


def _spans(S, test):
    """Contiguous [t_start, t_end] where test(sample) is true."""
    out, cur = [], None
    for k, s in enumerate(S):
        if test(s):
            if cur is None:
                cur = [s[0], s[0]]
            cur[1] = S[k + 1][0] if k + 1 < len(S) else s[0]
        elif cur is not None:
            out.append(cur)
            cur = None
    if cur is not None:
        out.append(cur)
    return out


def markers(R):
    """Timeline markers from stored times and from the frames themselves: [(t, label, colour)]."""
    m = R.get('mark') or {}
    S = _series(R)
    out = []
    if R.get('_w'):   # v0.18.15: observed weapon switches of the recording player
        import qla_replaymeta as RM
        F = R['frames']
        for k in RM.switches(R['_w']):
            w = RM.at(R['_w']['shooter'], k)
            if w and k < len(F):
                out.append((F[k][0], 'now %s' % RM.SHORT.get(w[0], w[0]), COL['muted']))
    if R.get('fire') is not None:
        out.append((0.0, 'shot', COL['bad']))
    if m.get('seen') is not None:
        out.append((m['seen'], 'last seen', COL['good']))
    if m.get('heard'):
        out.append((m['heard'][0], 'last heard (%s)' % m['heard'][1], COL['blue']))
    if m.get('heard_in'):
        out.append((m['heard_in'][0], 'heard (%s)' % m['heard_in'][1], COL['blue']))
    if m.get('run'):
        out.append((m['run'][0], 'tracking start', COL['acc']))
        out.append((m['run'][1], 'tracking end', COL['acc']))
    if m.get('kind') == 'wall':
        ref = (m.get('run') or m.get('ep') or [0, 0])[1]
        hid_seen = False
        for s in S:
            if s[0] < (m.get('ep') or [0])[0]:
                continue
            if s[2]:
                hid_seen = True
            if hid_seen and s[0] >= ref - 50 and s[1] and s[2] is False:
                out.append((s[0], 'reappears', COL['good']))
                break
    ctx = R.get('ctx')
    hl = m.get('run') or m.get('ep')
    if ctx and not ctx.get('error') and hl:
        mt = (ctx.get('mates') or {}).get('contacts') or []
        pre = [x for x in mt if x[1] <= hl[0]]
        if pre:
            x = max(pre, key=lambda x: x[1])
            out.append((x[1], 'teammate saw target', COL['good']))
        for e in ctx.get('effects') or []:
            if e[2] and e[0] <= hl[1]:
                out.append((e[0], e[1].split(' near')[0] + ' visible', COL['bad']))
    return out


def focus(R):
    """The part of the replay that is shown again in slow motion: the measured stretch, else the episode, else the
    shot, else everything."""
    m = R.get('mark') or {}
    t0, t1 = R['frames'][0][0], R['frames'][-1][0]
    if m.get('run'):
        a, b = m['run']
    elif m.get('ep'):
        a, b = m['ep']
    elif R.get('fire') is not None:
        a, b = -500.0, 250.0
    else:
        return t0, t1
    return max(t0, a - 400), min(t1, b + 300)


# ---------------------------------------------------------------------------------------------------------------
# Panels

def _wire(d, R, st, ox, oy, sc, box):
    """See-through walls (like r_shownormals): wall outlines near the shooter, projected from the eye. Only walls
    within 1000 units are drawn, nearest brightest, so the walls that matter stand out from the clutter."""
    W_, eyes = R.get('wire'), R.get('eyes')
    if not W_ or not eyes:
        return
    e = eyes[min(st.get('i', 0), len(eyes) - 1)] or next((x for x in eyes if x), None)
    if not e:
        return

    def pj(x, y, z):
        vx, vy, vz = x - e[0], y - e[1], z - e[2]
        dy = _wrap(math.degrees(math.atan2(vy, vx)) - st['yaw'])
        dp = -math.degrees(math.atan2(vz, math.hypot(vx, vy))) - st['pitch']
        return dy, dp
    for k in range(0, len(W_), 6):
        a, b = W_[k:k + 3], W_[k + 3:k + 6]
        md = math.dist([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2], e)
        if md >= 1000:
            continue
        col, wd = ((110, 145, 205), 2) if md < 450 else ((62, 84, 128), 1)
        L = math.dist(a, b)
        n = max(1, int(math.ceil(L / 64)))
        prev = None
        for j in range(n + 1):
            s_ = j / n
            q = pj(a[0] + (b[0] - a[0]) * s_, a[1] + (b[1] - a[1]) * s_, a[2] + (b[2] - a[2]) * s_)
            if abs(q[0]) > 80 or abs(q[1]) > 80:
                prev = None
                continue
            P_ = (ox - q[0] * sc, oy + q[1] * sc)
            if prev:
                c = _clip(prev[0], prev[1], P_[0], P_[1], box)
                if c:
                    d.line(c, fill=col, width=wd)
            prev = P_


def _clip(x0, y0, x1, y1, box):
    """Liang-Barsky: the part of a segment inside box, or None."""
    bx0, by0, bx1, by1 = box
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - bx0), (dx, bx1 - x0), (-dy, y0 - by0), (dy, by1 - y0)):
        if p == 0:
            if q < 0:
                return None
            continue
        r = q / p
        if p < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
        if t0 > t1:
            return None
    return x0 + t0 * dx, y0 + t0 * dy, x0 + t1 * dx, y0 + t1 * dy


def _hatch(d, box, col, step=9):
    x0, y0, x1, y1 = box
    for k in range(int(x0 - (y1 - y0)), int(x1), step):
        c = _clip(k, y1, k + (y1 - y0), y0, box)
        if c:
            d.line(c, fill=col, width=1)


def _crosshair_panel(img, R, st, T, pw, ph, VA, fonts, at_xy):
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    f_small = fonts[2]
    ax, ay = at_xy
    d.rectangle([ax, ay, ax + pw, ay + ph], fill=COL['panel'])
    sc = min(pw, ph) / (2 * VA)
    ox, oy = ax + pw / 2, ay + ph / 2
    if not R.get('wire'):
        gs = 5 if VA > 20 else 1
        gy, gp = (st['yaw'] % gs) / gs, (st['pitch'] % gs) / gs
        n = int(VA / gs) * 2 + 4
        for k in range(-n, n + 1):
            x = ox + (k + gy) * gs * sc
            y = oy + (k - gp) * gs * sc
            if ax <= x <= ax + pw:
                d.line([(x, ay), (x, ay + ph)], fill=COL['line'])
            if ay <= y <= ay + ph:
                d.line([(ax, y), (ax + pw, y)], fill=COL['line'])
    box_ = (ax + 2, ay + 2, ax + pw - 2, ay + ph - 2)
    _wire(d, R, st, ox, oy, sc, box_)
    on = False
    for x in st['tg']:
        dy, dp = _wrap(x['yaw'] - st['yaw']), x['pitch'] - st['pitch']
        cx, cy = ox - dy * sc, oy + dp * sc
        is_t = x['id'] == R.get('target')
        if is_t and abs(dy) <= x['hy'] and abs(dp) <= x['hp']:
            on = True
        box = [cx - x['hy'] * sc, cy - x['hp'] * sc, cx + x['hy'] * sc, cy + x['hp'] * sc]
        if box[2] < ax or box[0] > ax + pw or box[3] < ay or box[1] > ay + ph:
            _arrow(d, ox, oy, math.atan2(cy - oy, cx - ox), min(pw, ph) / 2 - 18, COL['acc'] if is_t else COL['muted'])
            continue
        box = [max(box[0], ax), max(box[1], ay), min(box[2], ax + pw), min(box[3], ay + ph)]
        if not is_t:
            d.rectangle(box, outline=COL['muted'], width=2)
            continue
        hid = R.get('walls') and x.get('hid')
        if hid:   # hidden: hatched, dashed outline, so it can never be mistaken for a visible player
            d.rectangle(box, fill=COL['hidbg'])
            _hatch(d, box, (110, 80, 160))
            for a, b in (((box[0], box[1]), (box[2], box[1])), ((box[2], box[1]), (box[2], box[3])),
                         ((box[2], box[3]), (box[0], box[3])), ((box[0], box[3]), (box[0], box[1]))):
                _dashed(d, a, b, COL['wall'], width=3, dash=8, gap=5)
            ly = max(ay + 2, box[1] - 24)
            d.rectangle([box[0] - 2, ly, box[0] + d.textlength('HIDDEN BY WALL', font=f_small) + 4, ly + 20], fill=COL['bg'])
            d.text((box[0], ly + 1), 'HIDDEN BY WALL', font=f_small, fill=COL['wall'])
        else:
            d.rectangle(box, outline=COL['bad'] if R.get('walls') else COL['acc'], width=3, fill=(70, 50, 40))
            if R.get('walls'):
                ly = max(ay + 2, box[1] - 24)
                d.rectangle([box[0] - 2, ly, box[0] + d.textlength('VISIBLE', font=f_small) + 4, ly + 20], fill=COL['bg'])
                d.text((box[0], ly + 1), 'VISIBLE', font=f_small, fill=COL['bad'])
    fire = R.get('fire')
    if fire and T >= 0:
        dy, dp = _wrap(fire[0] - st['yaw']), fire[1] - st['pitch']
        sx, sy = ox - dy * sc, oy + dp * sc
        if ax < sx < ax + pw and ay < sy < ay + ph:
            _star(d, sx, sy, 12, COL['bad'])
        if T < 250:
            d.text((ax + 14, ay + 10), 'FIRE', font=fonts[0], fill=COL['bad'])
    cc = COL['good'] if on else COL['text']
    for a, b in (((-12, 0), (-4, 0)), ((4, 0), (12, 0)), ((0, -12), (0, -4)), ((0, 4), (0, 12))):
        d.line([(ox + a[0], oy + a[1]), (ox + b[0], oy + b[1])], fill=cc, width=3)
    d.rectangle([ax, ay + ph - 30, ax + pw, ay + ph], fill=COL['panel'])
    d.text((ax + 10, ay + ph - 26), "Shooter's view" + (', walls see-through (blue)' if R.get('wire') else ''),
           font=f_small, fill=COL['muted'])
    return on


def _path_panel(R, st, T, pw, ph, VB, on, fonts):
    """Rail shots: the crosshair's path around the target."""
    from PIL import Image, ImageDraw
    pb = Image.new('RGB', (pw, ph), COL['panel'])
    db = ImageDraw.Draw(pb)
    ox, oy = pw / 2, ph / 2
    sb = min(pw, ph) / (2 * VB)
    tg = _tgt(R, st)
    x0 = _tgt(R, _at(R, 0.0))
    fire = R.get('fire')
    if tg:
        db.rectangle([ox - tg['hy'] * sb, oy - tg['hp'] * sb, ox + tg['hy'] * sb, oy + tg['hp'] * sb],
                     outline=COL['wall'] if tg.get('hid') else COL['acc'], width=3,
                     fill=(60, 40, 90) if tg.get('hid') else (70, 58, 40))
        pts = []
        for fr in R['frames']:
            if fr[0] > T:
                break
            x = next((z for z in fr[3] if z[0] == R.get('target')), None)
            if x:
                pts.append((ox - _wrap(fr[1] - x[1]) * sb, oy + (fr[2] - x[2]) * sb))
        pts.append((ox - _wrap(st['yaw'] - tg['yaw']) * sb, oy + (st['pitch'] - tg['pitch']) * sb))
        pts = [(min(max(px, -4000), 4000), min(max(py, -4000), 4000)) for px, py in pts]
        if len(pts) > 1:
            db.line(pts, fill=(140, 146, 158), width=2)
        for px, py in pts[:-1]:
            db.ellipse([px - 3, py - 3, px + 3, py + 3], fill=COL['text'])
        px, py = pts[-1]
        if 0 <= px <= pw and 0 <= py <= ph:
            db.ellipse([px - 7, py - 7, px + 7, py + 7], fill=COL['good'] if on else COL['text'])
        else:
            _arrow(db, ox, oy, math.atan2(py - oy, px - ox), min(pw, ph) / 2 - 18, COL['text'])
        if fire and T >= 0 and x0:
            _star(db, ox - _wrap(fire[0] - x0['yaw']) * sb, oy + (fire[1] - x0['pitch']) * sb, 14, COL['bad'])
    db.text((12, ph - 26), 'Crosshair path around the target (dots: real 25 ms samples)', font=fonts[2], fill=COL['muted'])
    return pb


def _graph_panel(R, T, pw, ph, fonts, S):
    """Wall moments: aim against the target over time. Top: horizontal bearing of the target and of the crosshair.
    Bottom: how far the crosshair was from the target, in hitbox half-widths (1 or less = on the hitbox).
    Hidden periods are shaded; the highlighted interval is outlined."""
    from PIL import Image, ImageDraw
    f_small, f_tiny = fonts[2], fonts[4]
    pb = Image.new('RGB', (pw, ph), COL['panel'])
    d = ImageDraw.Draw(pb)
    t0, t1 = R['frames'][0][0], R['frames'][-1][0]
    L, Rr = 40, pw - 10
    X = lambda t: L + (t - t0) / max(1.0, t1 - t0) * (Rr - L)  # noqa: E731
    top0, top1 = 34, 184
    bot0, bot1 = 214, ph - 40
    m = R.get('mark') or {}
    # shading: hidden (purple) per sample, highlighted interval (amber outline)
    for a, b in _spans(S, lambda s: s[2] is True):
        d.rectangle([X(a), top0, X(b), bot1], fill=COL['hidbg'])
    hl = m.get('run') or m.get('ep')
    if hl:
        d.rectangle([X(hl[0]), top0 - 4, X(hl[1]), bot1 + 4], outline=COL['acc'], width=2)
    # reference: target bearing at the middle of the window (or crosshair if the target is never in view)
    yaws = [s[3] for s in S if s[1]]
    ref = yaws[len(yaws) // 2] if yaws else R['frames'][len(R['frames']) // 2][1]
    vals = [_wrap(s[3] - ref) for s in S if s[1]] + [_wrap(f[1] - ref) for f in R['frames']]
    lo, hi = min(vals + [-8.0]), max(vals + [8.0])
    lo, hi = max(lo, -90.0) - 2, min(hi, 90.0) + 2
    Y = lambda v: top1 - (min(max(v, lo), hi) - lo) / (hi - lo) * (top1 - top0)  # noqa: E731
    for g in range(int(lo // 10) * 10, int(hi) + 1, 10 if hi - lo < 60 else 20):
        if lo <= g <= hi:
            d.line([(L, Y(g)), (Rr, Y(g))], fill=COL['line'])
            d.text((4, Y(g) - 8), '%+d' % g if g else '0', font=f_tiny, fill=COL['muted'])
    # lines: past bright, future dim
    def poly(pts, col, w, hidmask=None):
        for k in range(1, len(pts)):
            a, b = pts[k - 1], pts[k]
            if a is None or b is None:
                continue
            c = col(k) if callable(col) else col
            if a[2] > T:
                c = _mix(c, 0.35)
            d.line([(a[0], a[1]), (b[0], b[1])], fill=c, width=w)
    tpts = [(X(s[0]), Y(_wrap(s[3] - ref)), s[0]) if s[1] else None for s in S]
    apts = [(X(f[0]), Y(_wrap(f[1] - ref)), f[0]) for f in R['frames']]
    poly(tpts, lambda k: COL['wall'] if S[k][2] else (COL['bad'] if S[k][2] is False else COL['muted']), 4)
    poly(apts, COL['acc'], 2)
    d.text((L, 6), 'Target (purple = hidden) vs crosshair', font=f_small, fill=COL['text'])
    d.text((L + d.textlength('Target (purple = hidden) vs crosshair ', font=f_small), 6), '(orange)', font=f_small,
           fill=COL['acc'])
    d.text((4, top0 - 20), 'deg', font=f_tiny, fill=COL['muted'])
    # bottom: aim error in hitbox half-widths
    UM = 6.0
    YB = lambda u: bot1 - min(u, UM) / UM * (bot1 - bot0)  # noqa: E731
    d.rectangle([L, YB(1.0), Rr, bot1], fill=_mix(COL['good'], 0.18))
    for u in (1, 2, 4, 6):
        d.line([(L, YB(u)), (Rr, YB(u))], fill=COL['line'])
        d.text((4, YB(u) - 8), '%dx' % u, font=f_tiny, fill=COL['muted'])
    epts = [(X(s[0]), YB(s[5]), s[0]) if s[1] else None for s in S]
    poly(epts, lambda k: COL['good'] if (S[k][5] or 9) <= 1.0 else COL['text'], 2)
    d.text((L, bot0 - 24), 'Aim distance from target (green = on hitbox)', font=f_small, fill=COL['text'])
    x = X(min(max(T, t0), t1))
    d.line([(x, top0 - 6), (x, bot1 + 6)], fill=COL['text'], width=2)
    d.text((10, ph - 26), 'Time left to right. Gaps: target out of view', font=f_small, fill=COL['muted'])
    return pb


def _los_block(q, edges):
    """First wall crossing (at eye height) on the line from shooter to target, from the map slice, or None."""
    sx, sy, tx, ty = q[0], q[1], q[2], q[3]
    best = None
    for (ax, ay, bx, by) in edges:
        dx1, dy1, dx2, dy2 = tx - sx, ty - sy, bx - ax, by - ay
        den = dx1 * dy2 - dy1 * dx2
        if abs(den) < 1e-9:
            continue
        u = ((ax - sx) * dy2 - (ay - sy) * dx2) / den
        v = ((ax - sx) * dy1 - (ay - sy) * dx1) / den
        if 0.0 < u < 1.0 and 0.0 <= v <= 1.0 and (best is None or u < best[0]):
            best = (u, sx + dx1 * u, sy + dy1 * u, (ax, ay, bx, by))
    return best


def _edges(top):
    if '_edges' not in top:
        E = [tuple(g) for g in top['segs']]
        for pg in top['polys']:
            pts = [(pg[k], pg[k + 1]) for k in range(0, len(pg), 2)]
            for k in range(len(pts)):
                a, b = pts[k], pts[(k + 1) % len(pts)]
                E.append((a[0], a[1], b[0], b[1]))
        top['_edges'] = E
    return top['_edges']


def _pos_at(R, t):
    F, Q = R['frames'], R['top']['pos']
    i = _idx(F, t)
    ia, ib = max(0, i - 1), min(len(F) - 1, i)
    a, b = Q[ia], Q[ib]
    if not a or not b:
        if a or b:
            return a or b
        near = [(abs(f[0] - t), q) for f, q in zip(F, Q) if q and abs(f[0] - t) <= 250]
        return min(near, key=lambda x: x[0])[1] if near else None
    fa, fb = F[ia][0], F[ib][0]
    s = min(1.0, max(0.0, (t - fa) / (fb - fa))) if fb > fa else 0.0
    return [u + (v - u) * s for u, v in zip(a, b)]


def _view_box(R, T, aspect):
    """Zoom window around the shooter and target, steadied over +-300 ms so it does not jitter."""
    F, Q = R['frames'], R['top']['pos']
    pts = [q for f, q in zip(F, Q) if q and abs(f[0] - T) <= 300] or [q for q in Q if q]
    xs = [v for q in pts for v in (q[0], q[2])]
    ys = [v for q in pts for v in (q[1], q[3])]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    w = max(max(xs) - min(xs), (max(ys) - min(ys)) * aspect) + 640
    w = max(w, 800.0)
    h = w / aspect
    return cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2


def _top_panel(R, T, pw, ph, tg, fonts):
    from PIL import Image, ImageDraw
    f_small, f_tiny = fonts[2], fonts[4]
    im = Image.new('RGB', (pw, ph), COL['panel'])
    d = ImageDraw.Draw(im)
    top = R['top']
    hdr = 54
    x0, y0, x1, y1 = _view_box(R, T, pw / (ph - hdr))
    sc = pw / (x1 - x0)

    def P(x, y):
        return (x - x0) * sc, hdr + (y1 - y) * sc
    L = (R.get('_w') or {}).get('map')     # v0.18.15 presentation map layers (same as the browser replay)

    def pts_of(pg):
        return [P(pg[k], pg[k + 1]) for k in range(0, len(pg), 2)]
    if L:
        lay = Image.new('RGBA', (pw, ph), (0, 0, 0, 0))
        ld = ImageDraw.Draw(lay)
        feet = top['z'] - 50
        for f in L.get('floors') or []:
            pp = pts_of(f[2])
            if len(pp) < 3:
                continue
            if f[1] == 'in':
                r = max(-1.0, min(1.0, (f[0] - feet) / 256.0))
                v = int(100 + r * 55)
                ld.polygon(pp, fill=(v - 10, v, v + 22, 140))
        im.paste(lay, (0, 0), lay)
        d = ImageDraw.Draw(im)
        # videos show only the floors at the players' level (the browser replay can add the levels above and below)
    for pg in top['polys']:
        pts = [P(pg[k], pg[k + 1]) for k in range(0, len(pg), 2)]
        if len(pts) >= 3:
            d.polygon(pts, fill=(70, 76, 90))
    for g in top['segs']:
        d.line([P(g[0], g[1]), P(g[2], g[3])], fill=COL['dim'], width=2)
    if L:
        for sv in L.get('see') or []:
            pp = pts_of(sv[1])
            if len(pp) >= 3:
                for i in range(len(pp)):
                    if sv[0] == 'certain':
                        d.line([pp[i], pp[(i + 1) % len(pp)]], fill=(90, 200, 255), width=2)
                    else:
                        _dashed(d, pp[i], pp[(i + 1) % len(pp)], (90, 200, 255), width=2)
        for c in L.get('clip') or []:
            pp = pts_of(c)
            for i in range(len(pp)):
                _dashed(d, pp[i], pp[(i + 1) % len(pp)], (150, 150, 150), width=1)
        for pd_ in L.get('pads') or []:
            a_, b_ = P(pd_[1], pd_[4]), P(pd_[3], pd_[2])
            col = (197, 140, 255) if pd_[0] == 'teleporter' else (125, 216, 138)
            d.rectangle([a_, (max(b_[0], a_[0] + 4), max(b_[1], a_[1] + 4))], outline=col, width=2)
            d.text(((a_[0] + b_[0]) / 2 - 8, (a_[1] + b_[1]) / 2 - 6), 'tele' if pd_[0] == 'teleporter' else 'pad',
                   font=f_tiny, fill=col)
    for k, col in ((0, (150, 110, 50)), (2, (110, 85, 160))):
        trail = [P(q[k], q[k + 1]) for f, q in zip(R['frames'], top['pos']) if q and f[0] <= T]
        if len(trail) > 1:
            d.line(trail, fill=col, width=2)
    for e in (R.get('ctx') or {}).get('effects') or []:
        if e[1] == 'rail trail' and e[4] and -150 <= T - e[0] <= 900:
            a_, b_ = P(e[4][0], e[4][1]), P(e[4][2], e[4][3])
            if e[2]:
                d.line([a_, b_], fill=(255, 120, 100), width=3)
            else:
                _dashed(d, a_, b_, COL['dim'], width=2)
        elif e[1].startswith('explosion') and e[2] and -150 <= T - e[0] <= 600:
            ex, ey = P(e[4][0], e[4][1])
            d.ellipse([ex - 7, ey - 7, ex + 7, ey + 7], outline=(255, 150, 80), width=3)
    q = _pos_at(R, T)
    note = ''
    if q:
        sx, sy = P(q[0], q[1])
        tx, ty = P(q[2], q[3])
        hid = bool(tg and tg.get('hid'))
        st = _at(R, T)
        ln = math.hypot(tx - sx, ty - sy) + 40
        a = math.radians(st['yaw'])
        d.line([(sx, sy), (sx + math.cos(a) * ln, sy - math.sin(a) * ln)], fill=COL['acc'], width=2)
        if hid:
            _dashed(d, (sx, sy), (tx, ty), COL['bad'], width=3)
            b = _los_block(q, _edges(top))
            if b:
                e = b[3]
                d.line([P(e[0], e[1]), P(e[2], e[3])], fill=COL['text'], width=4)
                bx, by = P(b[1], b[2])
                d.line([(bx - 8, by - 8), (bx + 8, by + 8)], fill=COL['bad'], width=4)
                d.line([(bx - 8, by + 8), (bx + 8, by - 8)], fill=COL['bad'], width=4)
                note = 'X: first wall blocking the view (at eye height)'
            else:
                note = 'View blocked above or below eye height (floor, ceiling or ledge)'
        elif tg:
            d.line([(sx, sy), (tx, ty)], fill=COL['good'], width=3)
        elif tg is None:
            _dashed(d, (sx, sy), (tx, ty), COL['dim'], width=2)
        d.ellipse([sx - 10, sy - 10, sx + 10, sy + 10], fill=COL['acc'], outline=COL['text'], width=2)
        d.ellipse([tx - 10, ty - 10, tx + 10, ty + 10], fill=COL['wall'] if hid else COL['bad'], outline=COL['text'], width=2)

        def lab(x, y, txt, col):
            w_ = d.textlength(txt, font=f_tiny)
            d.text((x + 13 if x + 13 + w_ < pw - 4 else x - 13 - w_, y), txt, font=f_tiny, fill=col)
        lab(sx, sy - 9, 'shooter', COL['acc'])
        lab(tx, ty - 9, 'target' + (' (hidden)' if hid else ''), COL['wall'] if hid else COL['bad'])
        if len(q) > 4 and abs(q[4]) > 64:
            lab(tx, ty + 6, '%d units %s' % (abs(round(q[4])), 'below' if q[4] < 0 else 'above'), COL['wall'])
    # inset: the whole stored area, with the zoom window
    bx0, by0, bx1, by1 = top['box']
    iw = 120
    ih = max(50, min(110, int(iw * (by1 - by0) / max(1, bx1 - bx0))))
    isc = min(iw / (bx1 - bx0), ih / (by1 - by0))
    ix, iy = pw - iw - 8, ph - ih - 34
    d.rectangle([ix - 3, iy - 3, ix + iw + 3, iy + ih + 3], fill=COL['bg'], outline=COL['line'])

    def IP(x, y):
        return ix + (x - bx0) * isc, iy + (by1 - y) * isc
    for pg in top['polys']:
        pts = [IP(pg[k], pg[k + 1]) for k in range(0, len(pg), 2)]
        if len(pts) >= 3:
            d.polygon(pts, fill=(62, 66, 78))
    vb = [IP(x0, y1), IP(x1, y0)]
    d.rectangle([max(ix, vb[0][0]), max(iy, vb[0][1]), min(ix + iw, vb[1][0]), min(iy + ih, vb[1][1])],
                outline=COL['text'], width=1)
    if q:
        for k, col in ((0, COL['acc']), (2, COL['wall'])):
            px, py = IP(q[k], q[k + 1])
            d.ellipse([px - 3, py - 3, px + 3, py + 3], fill=col)
    # header and footer
    inf = top.get('info') or {}
    d.rectangle([0, 0, pw, hdr], fill=COL['panel'])
    d.line([(0, hdr), (pw, hdr)], fill=COL['line'])
    d.text((10, 6), _fit(d, (inf.get('map') or 'Map') + ('  ·  ' + inf['level'] if inf.get('level') else ''),
                         f_small, pw - 20), font=f_small, fill=COL['text'])
    where = '  ·  '.join(x for x in (('shooter at ' + inf['you']) if inf.get('you') else '',
                                     ('target at ' + inf['them']) if inf.get('them') else '') if x)
    d.text((10, 28), _fit(d, where or 'Map from above, zoomed on the two players', f_tiny, pw - 20), font=f_tiny,
           fill=COL['muted'])
    d.rectangle([0, ph - 28, pw, ph], fill=COL['panel'])
    if L and not note:
        note = ('Reconstruction from map geometry, not the player\'s screen. Floors at the players\' level only '
                '(lighter = higher); blue = see-through (dashed: by name); dotted = clip; green = jump pad')
    d.text((10, ph - 24), _fit(d, note or 'Map from above at eye height; dashed red = view blocked', f_tiny, pw - 20),
           font=f_tiny, fill=COL['text'] if note else COL['muted'])
    return im


# ---------------------------------------------------------------------------------------------------------------
# Frame

def frame(R, meta, T, speed_label, fonts, S=None, marks=None):
    from PIL import Image, ImageDraw
    img = Image.new('RGB', (W, H), COL['bg'])
    d = ImageDraw.Draw(img)
    f_title, f_sub, f_small, f_big, f_tiny = fonts
    S = S if S is not None else _series(R)
    marks = marks if marks is not None else markers(R)
    m = R.get('mark') or {}
    # header: names with Steam IDs on every frame
    d.text((24, 12), _fit(d, meta.get('title', 'Aim replay'), f_title, W - 380), font=f_title, fill=COL['text'])
    ids = meta.get('ids')
    if ids:
        x = 24
        for lab, name, sid, amb in (('Shooter', ids['shooter'], ids.get('shooter_id'), False),
                                    ('Target', ids['target'], ids.get('target_id'), ids.get('target_ambiguous'))):
            d.text((x, 46), lab + ':', font=f_small, fill=COL['muted'])
            x += d.textlength(lab + ': ', font=f_small)
            d.text((x, 44), name, font=f_sub, fill=COL['text'])
            x += d.textlength(name + ' ', font=f_sub)
            s = ('Steam ' + sid) if sid and not amb else ('Steam ID unclear: ' + sid if sid else 'no Steam ID in demo')
            d.text((x, 46), s, font=f_small, fill=COL['acc'] if sid and not amb else COL['bad'])
            x += d.textlength(s, font=f_small) + 34
    if meta.get('flag'):
        d.text((24, 70), _fit(d, meta['flag'], f_small, W - 48), font=f_small, fill=COL['bad'])
    d.text((24, 90), _fit(d, meta.get('sub', ''), f_tiny, W - 48), font=f_tiny, fill=COL['muted'])
    d.text((W - 24 - d.textlength(speed_label, font=f_big), 14), speed_label, font=f_big,
           fill=COL['acc'] if speed_label != '1x' else COL['muted'])

    graph = m.get('kind') == 'wall'
    NP = 3 if R.get('top') else 2
    has_ctx = bool(R.get('ctx')) and not R['ctx'].get('error')
    top, ph = 114, (346 if has_ctx else 372)
    pw = (W - 24 * 2 - 16 * (NP - 1)) // NP
    st = _at(R, T)
    tg = _tgt(R, st)
    hp_ref = 2.0
    x0 = _tgt(R, _at(R, 0.0))
    if x0:
        hp_ref = max(x0['hp'], x0['hy'])
    VA = min(45.0, max(6.0, hp_ref * 4))
    if R.get('wire'):
        VA = max(VA, 24.0)
    VB = min(30.0, max(2.0, hp_ref * 2.2))
    on = _crosshair_panel(img, R, st, T, pw, ph, VA, fonts, (24, top))
    bx = 24 + pw + 16
    img.paste(_graph_panel(R, T, pw, ph, fonts, S) if graph else _path_panel(R, st, T, pw, ph, VB, on, fonts), (bx, top))
    if NP == 3:
        img.paste(_top_panel(R, T, pw, ph, tg, fonts), (bx + pw + 16, top))

    # timeline with the highlighted interval and markers
    t0, t1 = R['frames'][0][0], R['frames'][-1][0]
    ty, tx0, tx1 = top + ph + (30 if has_ctx else 38), 24, W - 24

    def X(t):
        return tx0 + (min(max(t, t0), t1) - t0) / max(1.0, t1 - t0) * (tx1 - tx0)
    for a, b in _spans(S, lambda s: s[2] is True):
        d.rectangle([X(a), ty + 7, X(b), ty + 12], fill=COL['wall'])
    for a, b in _spans(S, lambda s: s[2] is False):
        d.rectangle([X(a), ty + 7, X(b), ty + 12], fill=COL['bad'])
    d.line([(tx0, ty), (tx1, ty)], fill=COL['line'], width=6)
    if m.get('ep'):
        d.rectangle([X(m['ep'][0]), ty - 4, X(m['ep'][1]), ty + 4], fill=(96, 74, 140))
    if m.get('run'):
        d.rectangle([X(m['run'][0]), ty - 7, X(m['run'][1]), ty + 7], fill=COL['acc'])
    hl = m.get('run') or m.get('ep')
    if hl:
        lab = ('Highlighted: longest unbroken tracking of the hidden target, %.1f s' % ((hl[1] - hl[0]) / 1000.0)
               if m.get('run') else 'Highlighted: the hidden-target episode the check measured, %.1f s%s' % (
                   (hl[1] - hl[0]) / 1000.0, ' (at least)' if m.get('src') == 'partial' else ''))
        d.text((max(tx0, min(X(hl[0]), tx1 - d.textlength(lab, font=f_tiny))), ty - 26), lab, font=f_tiny,
               fill=COL['acc'])
    ctx = R.get('ctx') or {}
    lab_y = ty + 15
    if has_ctx:   # sound strip: target sounds up (height = Q3-derived level), other sounds down (grey)
        base = ty + 38
        d.line([(tx0, base), (tx1, base)], fill=COL['line'], width=1)
        for e in ctx.get('env') or []:
            if t0 <= e[0] <= t1:
                x = X(e[0])
                d.line([(x, base + 1), (x, base + 1 + 6 * e[1])], fill=COL['dim'], width=1)
        for sd in ctx.get('sounds') or []:
            if t0 <= sd[0] <= t1:
                x = X(sd[0])
                lv = sd[3] if sd[3] is not None else 0.0
                col = COL['blue'] if lv > 0 else COL['dim']
                d.line([(x, base), (x, base - max(2, 20 * lv))], fill=col, width=3)
        for q in ctx.get('quiet') or []:
            d.rectangle([X(q[0]), base + 3, X(q[1]), base + 5], fill=COL['muted'])
        lab_y = ty + 46
    rows = [tx0 - 100] * 3
    for t, lab, col in sorted(marks):
        if t < t0 - 1:
            txt = '< %s at %+.1f s' % (lab, t / 1000.0)
            x = tx0
        elif t > t1 + 1:
            continue
        else:
            txt, x = lab, X(t)
            d.line([(x, ty - 10), (x, ty + 12)], fill=col, width=3)
        w_ = d.textlength(txt, font=f_tiny)
        xl = min(max(tx0, x - w_ / 2), tx1 - w_)
        r = next((k for k in range(3) if xl > rows[k] + 6), None)
        if r is None:
            continue
        d.text((xl, lab_y + r * 14), txt, font=f_tiny, fill=col)
        rows[r] = xl + w_
    d.ellipse([X(T) - 8, ty - 8, X(T) + 8, ty + 8], fill=COL['text'], outline=COL['bg'], width=2)

    # readouts
    if tg:
        dy, dp = _wrap(st['yaw'] - tg['yaw']), st['pitch'] - tg['pitch']
        u = max(abs(dy) / max(tg['hy'], 0.05), abs(dp) / max(tg['hp'], 0.05))
        err = '%.1f deg (%.1fx hitbox)' % (math.hypot(dy, dp), u)
    else:
        err = 'target out of view'
    vis = ('not checked' if not R.get('walls') else 'out of view' if not tg else
           'NO, hidden' if tg.get('hid') else 'yes')
    ro = [('Time from shot' if R.get('fire') is not None else 'Time', '%+.2f s' % (T / 1000.0)),
          ('Target visible', vis), ('Aim off target center', err),
          ('Target distance', ('%.0f units' % tg['dist']) if tg else '-'),
          ('Crosshair speed', '%.0f deg/s' % _speed(R, T))]
    if R.get('_w'):   # v0.18.15: weapon readouts (observed; target's only while seen)
        import qla_replaymeta as RM
        F = R['frames']
        k = 0
        while k + 1 < len(F) and F[k + 1][0] <= T:
            k += 1
        sw = RM.at(R['_w'].get('shooter') or [], k)
        tv = RM.at((R['_w'].get('targets') or {}).get(str(R.get('target'))) or [], k)
        st_short = {0: 'ready', 1: 'raising', 2: 'lowering', 3: 'firing/reload'}
        ro.append(('Weapon', ('%s (%s)' % (RM.SHORT.get(sw[0], sw[0]), st_short.get(sw[1], ''))) if sw else '-'))
        ro.append(("Target's weapon", ('not seen' if tv[0] < 0 else RM.SHORT.get(tv[0], str(tv[0])) +
                                       (' (firing)' if tv[1] else '')) if tv else '-'))
    ry = lab_y + 44 if has_ctx else ty + 62
    rh = 44 if has_ctx else 50
    cw = (W - 48) / len(ro)
    for k, (lab, val) in enumerate(ro):
        x = 24 + k * cw
        d.rectangle([x, ry, x + cw - 10, ry + rh], fill=COL['panel'])
        d.text((x + 10, ry + 3), lab, font=f_tiny, fill=COL['muted'])
        col = (COL['wall'] if val.startswith('NO') else COL['good'] if (k == 2 and tg and u <= 1.0) else COL['text'])
        d.text((x + 10, ry + (19 if has_ctx else 22)), _fit(d, val, f_sub, cw - 30), font=f_sub, fill=col)
    # evidence summary (or, for replays without context, what the player could know and the data quality)
    y = ry + rh + 6
    for line, col in meta.get('notes') or []:
        for part in _wrap_text(d, line, f_tiny, W - 48):
            if y > H - 15:
                break
            d.text((24, y), part, font=f_tiny, fill=col)
            y += 15
    return img


def _wrap_text(d, text, font, width):
    words, lines, cur = text.split(' '), [], ''
    for w in words:
        t = (cur + ' ' + w).strip()
        if d.textlength(t, font=font) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = '   ' + w
    if cur:
        lines.append(cur)
    return lines


def notes(R, extra=None):
    """Bottom lines (shown on every frame): with context, the evidence summary; otherwise cues and data quality."""
    m = R.get('mark') or {}
    if R.get('ctx') and not R['ctx'].get('error') and m.get('kind') == 'wall':
        import qla_context as CX
        obs, found, missing = CX.summary(R)
        out = [('Observed: ' + '; '.join(obs) + '.', COL['acc'])]
        out.append(('Possible information sources found: ' + ('; '.join(found) if found else 'none') + '.', COL['blue']))
        if missing:
            out.append(('Not found or unknown: ' + '; '.join(missing) + '; voice chat is never recorded.', COL['muted']))
        out.append(('Strip: blue = target sound events (height = est. level), grey = other sounds. Recorded: sounds, '
                    'weapon effects. Reconstructed: line of sight. Q3-derived estimates: level, left/right.'
                    + (" Aim rounded (another player's demo)." if R.get('coarse') else ''), COL['muted']))
        return out
    out = []
    cues = []
    if m.get('kind') == 'wall':
        if m.get('seen') is not None:
            cues.append('last saw them %.1f s before the episode' % ((m['ep'][0] - m['seen']) / 1000.0))
        elif m.get('src') == 'exact':
            cues.append('did not see them in the 5 s before')
        if m.get('heard'):
            cues.append('last heard them %.1f s before (%s)' % ((m['ep'][0] - m['heard'][0]) / 1000.0, m['heard'][1]))
        if m.get('heard_in'):
            cues.append('heard them during it (%s)' % m['heard_in'][1])
        if cues:
            out.append(('What the player could know: ' + '; '.join(cues) + '.', COL['blue']))
        out.append(('Highlighted = the stretch the check measured (single missed samples allowed); outside it the '
                    'conditions do not apply. Strip under the timeline: purple = target hidden, red = visible.',
                    COL['muted']))
    if R.get('coarse'):
        q = "Data: aim from another player's demo (server-rounded to whole degrees); positions every 25 ms."
    else:
        q = "Data: exact aim from the recorder's own view, every 25 ms; hitbox reconstructed (about 1 deg)."
        if R.get('fire') is not None:
            q += ' The star is where the shot went; a hit just outside the box is normal (lag compensation).'
    if m.get('src') == 'estimated':
        q += ' Episode times recovered from the replay bounds (older analysis).'
    elif m.get('src') == 'partial':
        q += ' Episode longer than the replay; times are a lower bound (older analysis).'
    out.append((q, COL['muted']))
    if extra:
        out.append((extra, COL['muted']))
    return out[:3]


def render(R, meta, out_path, ffmpeg_exe=None, slow=0.25):
    """Write an MP4: the whole replay at real speed, then the highlighted part in slow motion, then a short hold."""
    if ffmpeg_exe is None:
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    meta = dict(meta)
    meta.setdefault('notes', notes(R))
    fonts = (_font(26, True), _font(18), _font(15), _font(30, True), _font(13))
    S, mk = _series(R), markers(R)
    t0, t1 = R['frames'][0][0], R['frames'][-1][0]
    times = []
    step = 1000.0 / FPS
    t = t0
    while t <= t1:
        times.append((t, '1x'))
        t += step
    times += [(t1, '1x')] * int(FPS * 0.6)
    a, b = focus(R)
    rate = max(slow, min(0.5, (b - a) / 24000.0))     # long stretches play a little faster, max about 24 s
    label = 'SLOW %gx' % round(rate, 2)
    t = a
    while t <= b:
        times.append((t, label))
        t += step * rate
    times += [(b, label)] * int(FPS * 1.5)
    part = out_path[:-4] + '.part.mp4' if out_path.lower().endswith('.mp4') else out_path + '.part'
    # v0.18.14: written under a temporary name and only renamed when complete, so an interrupted render can never
    # leave a truncated video under the real name (which later runs would treat as done)
    cmd = [ffmpeg_exe, '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '%dx%d' % (W, H),
           '-r', str(FPS), '-i', '-', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p',
           '-movflags', '+faststart', '-f', 'mp4', part]
    flags = 0x08000000 if os.name == 'nt' else 0  # CREATE_NO_WINDOW
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
    try:
        for t, lab in times:
            p.stdin.write(frame(R, meta, t, lab, fonts, S, mk).tobytes())
        p.stdin.close()
        err = p.stderr.read().decode('utf-8', 'replace')
        p.wait(timeout=120)
    except (BrokenPipeError, OSError):
        err = p.stderr.read().decode('utf-8', 'replace')
        p.wait(timeout=60)
    if p.returncode != 0:
        try:
            os.remove(part)
        except OSError:
            pass
        raise RuntimeError('ffmpeg failed: ' + err[-300:])
    os.replace(part, out_path)
    return out_path
