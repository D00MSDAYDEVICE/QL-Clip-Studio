"""The on-screen explanation: a panel that tells viewers what was flagged and why, brackets that light up around the
crosshair at the exact moment, and a small time bar. The app's preview and the finished video use these same pictures.

Honesty rules: the panel always carries "A reason to look, not proof". Ordinary explanations found in the demo are always
shown, never left out. Replays and see-through views say what they are.
"""
import importlib
import math
import os
import re
import unicodedata

import steam


class Later:
    """A part that is loaded when it is first used. On a new PC it is not there yet: the app has to open without it, to be able to get it."""
    def __init__(self, name):
        self.name = name

    def __getattr__(self, what):
        return getattr(importlib.import_module(self.name), what)


Image, ImageDraw, ImageFont = (Later('PIL.' + x) for x in ('Image', 'ImageDraw', 'ImageFont'))

W, H = 1920, 1080
INK, SOFT, AMBER, RED, GREEN = (247, 247, 249, 255), (190, 192, 200, 255), (255, 196, 0, 255), (255, 74, 61, 255), (126, 214, 148, 255)
PLAY = (94, 176, 255, 255)
LEVEL = {'High': RED, 'Elevated': (255, 158, 64, 255), 'Watch': AMBER}
PANEL = (15, 16, 20, 214)
X, Y, PW, PAD = 88, 40, 590, 26


def font(size, bold=False):
    names = ('seguisb.ttf', 'segoeuib.ttf', 'arialbd.ttf', 'DejaVuSans-Bold.ttf') if bold else ('segoeui.ttf', 'arial.ttf', 'DejaVuSans.ttf')
    for n in names:
        for d in ('', 'C:/Windows/Fonts/', '/usr/share/fonts/truetype/dejavu/'):
            try:
                return ImageFont.truetype(d + n, size)
            except OSError:
                pass
    return ImageFont.load_default(size)


# Windows fonts for names the normal font cannot show: Chinese, Japanese, Korean, symbols
OTHER = ('msyhbd.ttc', 'YuGothB.ttc', 'malgunbd.ttf', 'seguisym.ttf', 'NotoSansCJK-Bold.ttc')


def shows(text, f):
    blank = f.getmask('\uffff').getbbox(), bytes(f.getmask('\uffff'))
    return all(ch == ' ' or (f.getmask(ch).getbbox(), bytes(f.getmask(ch))) != blank for ch in text)


def name_font(text, f):
    """(text, font) for a name: the normal font if it can show it, else one that can, else plain letters."""
    t = ''.join(ch for ch in unicodedata.normalize('NFKC', text or '') if not unicodedata.combining(ch) and unicodedata.category(ch) not in ('Cc', 'Cf', 'Mn', 'Me')).strip()
    if not t or shows(t, f):
        return t or 'unnamed player', f
    for n in OTHER:
        for d in ('C:/Windows/Fonts/', '/usr/share/fonts/opentype/noto/'):
            try:
                g = ImageFont.truetype(d + n, f.size)
            except OSError:
                continue
            if shows(t, g):
                return t, g
    return readable(text, f), f


def readable(text, f):
    """Player names can use decorative letters the font does not have. Turns them into plain ones where possible."""
    out = []
    blank = f.getmask('\uffff').getbbox(), bytes(f.getmask('\uffff'))
    for ch in unicodedata.normalize('NFKC', text or ''):
        if unicodedata.combining(ch) or unicodedata.category(ch) in ('Cc', 'Cf', 'Mn', 'Me'):
            continue
        m = f.getmask(ch)
        if ch != ' ' and (m.getbbox(), bytes(m)) == blank:
            ch = unicodedata.normalize('NFKD', ch).encode('ascii', 'ignore').decode()
        out.append(ch)
    return ''.join(out).strip() or 'unnamed player'


def fit(d, text, f, width):
    if d.textlength(text, font=f) <= width:
        return text
    while text and d.textlength(text + '...', font=f) > width:
        text = text[:-1]
    return text.rstrip() + '...'


def wrap(d, text, f, width, most=9):
    out, line = [], ''
    for w in (text or '').split():
        if line and d.textlength(line + ' ' + w, font=f) > width:
            out.append(line)
            line = w
        else:
            line = (line + ' ' + w).strip()
    out += [line] if line else []
    if len(out) > most:
        out = out[:most - 1] + [fit(d, ' '.join(out[most - 1:]), f, width)]
    return out


def targets(c):
    """[(key, name)] of the enemies a clip is about."""
    return c.get('targets') or [(c.get('target_key') or '', c['target'])]


def texts(c, part='main', names=None):
    """Everything the panel says, as plain strings. names: {key: 'Player A'} when names are hidden."""
    if c.get('origin') == 'own':
        return dict(head='Added by hand', title=c.get('title') or '', say=[], notes=[], who='', level='', foot='Not checked by the analyzer', color=SOFT)
    if c.get('origin') == 'play':
        return dict(head='Again, slower' if part == 'replay' else 'Best play', title=c['title'], say=c['public']['say'][:1], notes=[], who=names[c['key'] or c['player']] if names else c['player'], level='', seen='',
                    foot='', color=PLAY)
    who = names[c['key'] or c['player']] if names else c['player']
    by = c.get('by') or {}
    seen = {'own': 'From their own demo'}.get(by.get('kind'), 'Spectating %s%s' % (who, ', demo by %s' % by['name'] if by.get('name') and not names else '')) if by else ''
    them = [names[k or n] if names else n for k, n in targets(c)]
    pub = c['public']
    flagged = c['origin'] != 'extra'
    notes = [(GREEN, 'But', y) for y in pub['against'][:2]] or [(AMBER, 'And', y) for y in pub['pro'][:1]]
    if pub['habit']:
        notes.append((AMBER, 'And', pub['habit']))
    head = 'Flagged for review' if flagged else 'Unusual moment, not flagged'
    if part == 'replay':
        head = c['replay_label']
    f = lambda y: re.sub(r'\{T(\d+)\}', lambda q: them[min(int(q[1]), len(them) - 1)], y)
    more = len({x['title'] for x in c['reasons']}) - 1
    return dict(head=head, title=short(c['reasons'][0]['title']) + (', and %d more' % more if more else ''),
                say=[f(y) for y in pub['say'][:1]], notes=[(col, w, f(y)) for col, w, y in notes], who=who, seen=seen,
                level={'Unknown': '', 'Not enough data': 'Too few demos to rate this player'}.get(c['level'], 'Overall level: %s' % c['level']),
                foot='Enemies shown through walls for viewers only' if part == 'main' and c.get('look') else 'A reason to look, not proof', color=RED if flagged else AMBER)


def short(t):
    for x in (" (seen in another player's demo)", " (from another player's demo)"):
        t = t.replace(x, '')
    return t


def panel(c, path, n=0, total=0, part='main', names=None, note=''):
    """Draws the explanation panel. Returns its (x, y, width, height)."""
    t = texts(c, part, names)
    fh, ft, fs, fn, fw = font(21, True), font(33, True), font(24), font(22), font(24, True)
    d = ImageDraw.Draw(Image.new('RGBA', (10, 10)))
    inner = PW - 2 * PAD
    rows, y = [], PAD
    rows.append(('head', y, t['head']))
    y += 38
    for ln in wrap(d, t['title'], ft, inner, 3):
        rows.append(('title', y, ln))
        y += 41
    if t['who']:
        y += 4
        rows.append(('who', y, name_font(t['who'], fw)))
        y += 34
        if t['level']:
            rows.append(('level', y, t['level']))
            y += 32
        if t.get('seen') and part == 'main':
            rows.append(('seen', y, t['seen']))
            y += 32
    if part == 'main':
        for s in t['say']:
            y += 8
            for ln in wrap(d, s, fs, inner):
                rows.append(('say', y, ln))
                y += 33
        last = None
        for col, w, s in t['notes']:
            y += 10
            if w != last:
                rows.append(('lead', y, 'What could explain it' if w == 'But' else 'What makes it stand out'))
                y += 30
                last = w
            rows.append(('bar', y + 4, (col, 29 * len(wrap(d, s, fn, inner - 22)) - 6)))
            for ln in wrap(d, s, fn, inner - 22):
                rows.append(('note', y, ln))
                y += 29
    if note and part == 'main':
        y += 10
        for ln in wrap(d, note, fs, inner, 4):
            rows.append(('own', y, ln))
            y += 33
    if part == 'main' and t['foot']:
        y += 12
        rows.append(('foot', y, t['foot']))
        y += 28
    h = y + PAD - 6
    S = 2                                    # drawn at double size, then reduced, for smooth corners
    im = Image.new('RGBA', (PW * S, h * S), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((0, 0, PW * S - 1, h * S - 1), 22 * S, fill=PANEL)
    ImageDraw.Draw(im).ellipse((PAD * S, (PAD + 7) * S, (PAD + 13) * S, (PAD + 20) * S), fill=t['color'])
    im = im.resize((PW, h), Image.LANCZOS)
    d = ImageDraw.Draw(im)
    for kind, yy, v in rows:
        if kind == 'head':
            d.text((PAD + 24, yy), fit(d, v, fh, inner - 90), font=fh, fill=t['color'])
            if total > 1:
                d.text((PW - PAD, yy), '%d of %d' % (n, total), font=font(20), fill=SOFT, anchor='ra')
        elif kind == 'title':
            d.text((PAD, yy), v, font=ft, fill=INK)
        elif kind == 'who':
            d.text((PAD, yy), fit(d, v[0], v[1], inner), font=v[1], fill=INK)
        elif kind == 'level':
            d.text((PAD, yy), v, font=fn, fill=LEVEL.get(c.get('level'), SOFT))
        elif kind == 'seen':
            f_ = name_font(v, font(20))
            d.text((PAD, yy), fit(d, f_[0], f_[1], inner), font=f_[1], fill=SOFT)
        elif kind == 'bar':
            d.rounded_rectangle((PAD, yy, PAD + 5, yy + v[1]), 2, fill=v[0])
        elif kind in ('say', 'own'):
            d.text((PAD, yy), v, font=fs, fill=INK if kind == 'say' else AMBER)
        elif kind == 'note':
            d.text((PAD + 22, yy), v, font=fn, fill=SOFT)
        elif kind == 'lead':
            d.text((PAD, yy), v, font=font(21, True), fill=GREEN if 'explain' in v else AMBER)
        elif kind == 'foot':
            d.text((PAD, yy), v, font=font(19), fill=(160, 162, 170, 255))
    im.save(path)
    return X, Y, PW, h


def steam_strip(c, path):
    """Who this is, at the top of the picture for the whole clip: the Steam profile, since in-game names change.
    Returns (x, y, width, height), or None for videos added by hand."""
    if c.get('origin') == 'own':
        return None
    fb, fu, fs = font(29, True), font(24), font(21)
    d = ImageDraw.Draw(Image.new('RGBA', (10, 10)))
    game, most = readable(c['player'], fs), 790
    url = steam.address(c.get('steam'))
    top, ft = name_font(c.get('steam_name') if url and c.get('steam_name') else c['player'], fb)
    if top == 'unnamed player' and game != top:             # a profile name no font here can show
        top, ft = game, fb
    if url:
        rows = [(ft, INK, top), (fu, AMBER, url)]
    else:
        rows = [(ft, INK, top), (fu, SOFT, 'The demo has no Steam ID for this player')]
    more = ['In-game name here: ' + game] if url and c.get('steam_name') and c['steam_name'] != c['player'] else []
    more += ['also played as ' + ', '.join(readable(n, fs) for n in c['aka'][:3])] if c.get('aka') else []
    if more:
        t = '; '.join(more)
        rows.append((fs, SOFT, t[0].upper() + t[1:]))
    rows = [(f, col, fit(d, t, f, most)) for f, col, t in rows]
    left = 78
    w = int(max(d.textlength(t, font=f) for f, _, t in rows)) + left + PAD
    h, S = 14 + sum(int(f.size * 1.42) for f, _, _ in rows) + 12, 2
    im = Image.new('RGBA', (w * S, h * S), (0, 0, 0, 0))
    q = ImageDraw.Draw(im)
    q.rounded_rectangle((0, 0, w * S - 1, h * S - 1), 22 * S, fill=PANEL)
    q.ellipse((36 * S, 20 * S, 54 * S, 38 * S), fill=SOFT)             # a plain person symbol, not a logo
    q.pieslice((28 * S, 42 * S, 62 * S, 78 * S), 180, 360, fill=SOFT)
    im = im.resize((w, h), Image.LANCZOS)
    d, y = ImageDraw.Draw(im), 12
    for f, col, t in rows:
        d.text((left, y), t, font=f, fill=col)
        y += int(f.size * 1.42)
    im.save(path)
    return X + PW + 22, Y, w, h


def marker_text(c):
    k = [x for x in c.get('kinds') or [] if x]
    if c.get('drawn'):
        return 'Where they aim'
    if any(x in ('sense', 'chase', 'wall', 'wallx', 'wallq') for x in k):
        return 'Aim on a hidden player'
    if any(x in ('preaim', 'preaimq') for x in k):
        return 'Already aiming here'
    if any(x in ('wallshot', 'wallshotq', 'blind') for x in k):
        return 'Shot at a hidden player'
    if any(x in ('acq', 'peek') for x in k):
        return 'Instant reaction'
    return 'This shot'


def marker(c, path, zoom=1.0):
    """Brackets around the center of the screen, where the crosshair always is. Returns (x, y) to draw it at."""
    r, S, bw, bh = int(92 * zoom), 2, 560, int(184 * zoom) + 70
    im = Image.new('RGBA', (bw * S, bh * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cx, cy, L = bw / 2, r + 6, r * 0.42
    for wide, col in ((9, (0, 0, 0, 150)), (5, RED)):
        for sx in (-1, 1):
            for sy in (-1, 1):
                x, y = cx + sx * r, cy + sy * r
                pts = [((x - sx * L) * S, y * S), (x * S, y * S), (x * S, (y - sy * L) * S)]
                d.line(pts, fill=col, width=wide * S, joint='curve')
                for p in (pts[0], pts[2]):
                    d.ellipse((p[0] - wide * S / 2, p[1] - wide * S / 2, p[0] + wide * S / 2, p[1] + wide * S / 2), fill=col)
    f = font(24 * S, True)
    t = marker_text(c)
    tw = d.textlength(t, font=f)
    y = (cy + r + 16) * S
    d.rounded_rectangle((cx * S - tw / 2 - 16 * S, y, cx * S + tw / 2 + 16 * S, y + 40 * S), 20 * S, fill=RED)
    d.text((cx * S, y + 20 * S), t, font=f, fill=(255, 255, 255, 255), anchor='mm')
    im.resize((bw, bh), Image.LANCZOS).save(path)
    return (W - bw) // 2, int(H / 2 - cy)


HALF = 4 / 3 * math.tan(math.radians(50))      # how far to the side the picture reaches at a field of view of 100, for every unit ahead. The game means it for a 4:3 picture, and a 16:9 one is 4/3 times as wide. Checked on a
#                                                recording from Windows and on films made for it: the 1.6 of 0.25 to 0.32 came from a demo that was filmed at 110, so marks sat 17 of 100 too close to the middle


GUN = dict(RG='Railgun', RL='Rocket', GL='Grenade', PG='Plasma', SG='Shotgun', LG='Lightning gun', MG='Machine gun', HMG='Heavy machine gun')
SHOWN_MS = 1500                 # how long the numbers of a shot stay on the screen


def told(x):
    """What is said about one shot (pictures.told): one or two lines."""
    off = 'at no enemy' if x['out'] is None else 'on the enemy' if x['out'] <= 0 else '%.1f\u00b0 beside the enemy' % x['out']
    if x.get('until'):
        a = '%s: crosshair %s' % (GUN[x['gun']], 'on an enemy %d%% of the time' % x['on'] if x.get('on') is not None else off)
    elif x.get('lead') is not None:
        a = '%s: %.1f\u00b0 to the side of the exact spot' % (GUN[x['gun']], x['lead'])
    else:
        a = {True: 'Railgun hit', False: 'Railgun missed: ' + ('by a hair' if x['out'] is not None and x['out'] <= 0 else off)}.get(x.get('hit'), '%s: %s' % (GUN[x['gun']], off if x['out'] is None else 'crosshair ' + off))
    if (x.get('beside') or 0) >= (1.5 if x['gun'] == 'RG' else 3):
        a += ', but it left %.1f\u00b0 beside the crosshair' % x['beside']
    s = x.get('seen')
    if s is None:
        return [a]
    if s >= 1500:
        return [a, 'Enemy in view for more than 1.5 s']
    if s < 0:
        return [a, 'Fired %.2f s before the enemy came into view' % (-s / 1000)]
    q = quicker(x)
    return [a, 'Fired %.2f s after the enemy came into view' % (s / 1000) + ('' if q is None else ', too soon to be a reaction' if s < SOON_MS else ', quicker than %d of 100 hits like it' % q if q >= 90 else '')]


SOON_MS = 175
# How soon people hit somebody who came into view with the railgun, in 10,094 such hits of which the server says that they were, and whom, or nobody else was near (integrity.firsts): so many ms were enough for 1, 2, 5, 10, 25, 50 and 75 of 100.
# By how many degrees sideways of the crosshair the enemy appeared: below 3, 8, 20, and more.
SOON_AT, SOON_OF = (3, 8, 20), (1, 2, 5, 10, 25, 50, 75)
SOON = ((94, 148, 213, 252, 313, 406, 582), (181, 205, 241, 277, 342, 456, 667), (217, 246, 291, 328, 412, 579, 793), (266, 299, 378, 446, 593, 765, 1009))


def quicker(x):
    """A rail that hit (pictures.told): quicker than how many of 100 on somebody who appeared about as far from the crosshair. None when that says nothing: with other guns nobody
    knows whether the first shot hit."""
    s, came = x.get('seen'), x.get('came')
    if s is None or came is None or not 0 < s < 1500 or x['gun'] != 'RG' or not x.get('hit') or not x.get('proven', True):
        return None
    return next((100 - n for n, ms in zip(SOON_OF, SOON[sum(came >= a for a in SOON_AT)]) if s <= ms), 0)


def shots(rows, at, zoom, path, each=None):
    """Where the player aimed, where the enemy was and where the shots went, moving with the game: rows from integrity.picture as subtitles for ffmpeg, which draws them.
    at(time in the demo): seconds in the finished clip. each: the numbers of every shot (told). Returns whether there is anything to draw."""
    k, out = W / 2 / HALF / 1000 * zoom, []
    clock = lambda x: '%d:%02d:%05.2f' % (x // 3600, x // 60 % 60, x % 60)
    ink = lambda c: '&H%02X%02X%02X&' % (c[2], c[1], c[0])
    red, yellow, soft, green = ink(RED), ink(AMBER), ink(SOFT), ink((90, 220, 120))

    def line(a, b, text, layer=0):
        if b - a > 0.004:
            out.append('Dialogue: %d,%s,%s,S,,0,0,0,,%s' % (layer, clock(max(0, a)), clock(b), text))

    def spot(x, y, room=70):
        """(x, y on the screen, the direction if it is outside)"""
        px, py = x * k, -y * k
        far = max(abs(px) / (W / 2 - room), abs(py) / (H / 2 - room), 1e-9)
        return (W / 2 + px / max(1, far), H / 2 + py / max(1, far), math.degrees(math.atan2(-py, px)) if far > 1 else None)
    ring = lambda r: 'm 0 %d b 0 %d %d 0 %d 0 b %d 0 %d %d %d %d b %d %d %d %d %d %d b %d %d 0 %d 0 %d' % (
        r, r - .55 * r, r - .55 * r, r, r + .55 * r, 2 * r, r - .55 * r, 2 * r, r, 2 * r, r + .55 * r, r + .55 * r, 2 * r, r, 2 * r, r - .55 * r, 2 * r, r + .55 * r, r)
    arrow = 'm 0 0 l 44 20 l 0 40 l 12 20'
    rows = [r for r in rows if at(r[0]) is not None]
    for n, r in enumerate(rows):
        a = at(r[0])
        b = at(rows[n + 1][0]) if n + 1 < len(rows) and rows[n + 1][0] - r[0] <= 60 else a + 0.025
        t, x, y, size, off, sx, sy, beside, *best = r
        q = rows[n + 1] if n + 1 < len(rows) else r
        if x is not None:
            px, py, way = spot(x, y)
            nx, ny, later = spot(q[1], q[2]) if q[1] is not None else (px, py, way)
            if way is None:
                big = int(max(24, min(150, size * k * 1.15)))
                move = '\\move(%.1f,%.1f,%.1f,%.1f)' % (px, py, nx, ny) if later is None else '\\pos(%.1f,%.1f)' % (px, py)
                line(a, b, '{\\an5%s\\bord4\\shad0\\1a&HFF&\\3c%s\\p1}%s' % (move, red, ring(big)))
                line(a, b, '{\\an8%s\\fs26\\bord3\\1c%s}Enemy' % ('\\move(%.1f,%.1f,%.1f,%.1f)' % (px, py + big + 8, nx, ny + big + 8) if later is None else '\\pos(%.1f,%.1f)' % (px, py + big + 8), red))
            else:
                line(a, b, '{\\an5\\pos(%.1f,%.1f)\\bord2\\shad0\\1c%s\\frz%.1f\\p1}%s' % (px, py, red, way, arrow))
                line(a, b, '{\\an5\\pos(%.1f,%.1f)\\fs26\\bord3\\1c%s}Enemy' % (W / 2 + (px - W / 2) * 0.93, H / 2 + (py - H / 2) * 0.88, red))
            say = 'Crosshair to enemy: {\\1c%s}%.1f\u00b0' % (red if off >= 3 else ink(INK), off) if each is None else 'Crosshair on the enemy' if off <= 0 else 'Crosshair beside the enemy: {\\1c%s}%.1f\u00b0' % (red if off >= 3 else ink(INK), off)
            line(a, b, '{\\an2\\pos(%d,%d)\\fs34\\bord3}%s' % (W / 2, H * 0.80, say))
        if sx is not None:
            px, py, way = spot(sx, sy)
            dx, dy = px - W / 2, py - H / 2
            long_ = math.hypot(dx, dy)
            if long_ > 40:
                ux, uy = dx / long_, dy / long_
                p = lambda s, side: '%d %d' % (W / 2 + ux * s - uy * side, H / 2 + uy * s + ux * side)
                line(a, b, '{\\an7\\pos(0,0)\\bord1\\shad0\\1c%s\\p1}m %s l %s l %s l %s' % (yellow, p(26, -2.5), p(long_ - 14, -2.5), p(long_ - 14, 2.5), p(26, 2.5)), 1)
                line(a, b, '{\\an5\\pos(%.1f,%.1f)\\bord2\\shad0\\1c%s\\frz%.1f\\p1}%s' % (px, py, yellow, math.degrees(math.atan2(-dy, dx)), arrow), 1)
            if best:
                px, py, way = spot(*best)
                if way is None:
                    line(a, b, '{\\an5\\pos(%.1f,%.1f)\\bord3\\shad0\\1c%s\\p1}m 0 12 l 12 0 l 24 12 l 12 24' % (px, py, green), 3)
                    line(a, b, '{\\an8\\pos(%.1f,%.1f)\\fs24\\bord3\\1c%s}Exact spot' % (px, py + 16, green), 3)
            if beside >= 1:
                line(a, b, '{\\an2\\pos(%d,%d)\\fs34\\bord3\\1c%s}The shot went %.0f° beside the crosshair' % (W / 2, H * 0.762, yellow, beside), 2)
    each = [x for x in each or [] if at(x['t']) is not None]
    for x, y in zip(each, each[1:] + [None]):
        a, end = at(x['t']), max(x['t'] + SHOWN_MS, x.get('until') or 0)
        b = max([z for z in (at(t) for t in range(x['t'], min(end, y['t'] if y else end) + 1, 25)) if z is not None], default=a)
        for i, t in enumerate(told(x)):
            line(a, b, '{\\an2\\pos(%d,%d)\\fs%d\\bord3\\1c%s}%s' % (W / 2, H * (0.70 if not i else 0.73), 36 if not i else 28, yellow if not i else soft, t), 4)
        for p, q in zip(x.get('box') or [], (x.get('box') or [])[1:]) if rows else ():
            px, py, way = spot(p[1], p[2])
            if way is None and at(p[0]) is not None:
                h, w = p[3] * k, p[3] * k * 15 / 28
                line(at(p[0]), at(q[0]) or at(p[0]) + 0.025, '{\\an5\\pos(%.1f,%.1f)\\bord2\\shad0\\1a&HFF&\\3c%s\\p1}m 0 0 l %d 0 l %d %d l 0 %d' % (px, py, ink(INK), 2 * w, 2 * w, 2 * h, 2 * h), 2)
    if not out:
        return False
    if rows:
        line(at(rows[0][0]), at(rows[-1][0]), '{\\an2\\pos(%d,%d)\\fs24\\bord2\\1c%s}Red: where the enemy was. Yellow: where the shot went.%s%s Drawn from the demo.' % (W / 2, H * 0.835, soft, ' White: where the player saw them, a ping earlier.' if each else '', ' Green: where it would have met them.' if any(len(r) > 8 for r in rows) else ''))
    with open(path, 'w', encoding='utf-8') as f:
        f.write('[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, '
                'Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: S,%s,30,&H00F9F7F7,&H00F9F7F7,&H00140F0F,&H00000000,-1,0,0,0,100,100,0,0,1,3,0,5,0,0,0,1\n\n'
                '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n%s\n' % (W, H, next((n for n, f in (('Segoe UI', 'segoeui.ttf'), ('Arial', 'arial.ttf')) if os.path.isfile(os.path.join(os.environ.get('WINDIR', 'C:/Windows'), 'Fonts', f))), 'DejaVu Sans'), '\n'.join(out)))
    return True


def timebar(length, a, b, path):
    """A thin bar for the clip with the flagged stretch in red. a, b: seconds. Returns (x, y, width)."""
    bw, S = 590, 2
    im = Image.new('RGBA', (bw * S, 14 * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 4 * S, bw * S - 1, 10 * S), 3 * S, fill=(255, 255, 255, 95))
    x0, x1 = bw * max(0, a) / length, bw * min(length, b) / length
    if x1 - x0 < 8:
        x0, x1 = (x0 + x1) / 2 - 4, (x0 + x1) / 2 + 4
    d.rounded_rectangle((x0 * S, 1 * S, x1 * S, 13 * S), 4 * S, fill=RED)
    im.resize((bw, 14), Image.LANCZOS).save(path)
    return bw


def knob(path):
    im = Image.new('RGBA', (40, 72), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((12, 0, 27, 71), 8, fill=(255, 255, 255, 255))
    im.resize((20, 36), Image.LANCZOS).resize((14, 26), Image.LANCZOS).save(path)


def tag(name, what, path, size=(W, H)):
    """Who is playing, and what it is, small in the lower left corner of a montage."""
    w, h = size
    k = 1.3 if h > w else 1                                    # a tall video is watched on a phone
    f, f2, x, y0 = font(int(34 * k), True), font(int(26 * k)), 90 if k == 1 else 60, h * 0.76
    im = Image.new('RGBA', size, (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for text, ft, y, ink in ((name, f, 0, (255, 255, 255, 255)), (what, f2, int(42 * k), (214, 216, 222, 255))):
        t = wrap(d, readable(text or '', ft), ft, 640 * k, 1)[:1]
        if t:
            d.text((x + 2, y0 + y + 2), t[0], font=ft, fill=(0, 0, 0, 190))
            d.text((x, y0 + y), t[0], font=ft, fill=ink)
    im.save(path)


def headline(title, path, size=(W, H)):
    """The title over the first kill of a montage."""
    w, h = size
    f = font(118 if w > h else 104, True)
    im = Image.new('RGBA', size, (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    lines = wrap(d, readable(title, f), f, w - 360 if w > h else w - 120, 2 if w > h else 3)
    y = int(h * (0.80 if w > h else 0.72)) - 66 * len(lines)
    for ln in lines:
        d.text((w / 2, y + 5), ln, font=f, fill=(0, 0, 0, 150), anchor='ma')
        d.text((w / 2, y), ln, font=f, fill=(255, 255, 255, 255), anchor='ma')
        y += 132
    im.save(path)


def card(title, clips, path):
    im = Image.new('RGB', (W, H), (12, 12, 14))
    d = ImageDraw.Draw(im)
    f, f2 = font(82, True), font(34)
    lines = wrap(d, readable(title, f), f, W - 360, 2)
    n = sum(1 for c in clips if c.get('origin') in ('flag', 'evidence'))
    x = sum(1 for c in clips if c.get('origin') == 'extra')
    what = ' and '.join(p for p in ('%d flagged moment%s' % (n, '' if n == 1 else 's') if n else '',
                                    '%d unusual moment%s' % (x, '' if x == 1 else 's') if x else '') if p)
    small = wrap(d, ((what[:1].upper() + what[1:] + ', picked by automatic statistics for a person to review. ') if what else '') +
                 'This is a reason to look, not proof of cheating.' if what else '', f2, 1040, 3)
    y = (H - 100 * len(lines) - 30 - 50 * len(small)) // 2
    for ln in lines:
        d.text((W / 2, y), ln, font=f, fill=INK[:3], anchor='ma')
        y += 100
    y += 30
    for ln in small:
        d.text((W / 2, y), ln, font=f2, fill=(172, 174, 182), anchor='ma')
        y += 50
    im.save(path)
