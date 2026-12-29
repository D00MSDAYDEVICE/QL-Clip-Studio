"""The montage way to put best plays to a song. render.py does the drawing; this decides what happens when.

The rules come from how frag movies, AMVs and trailers are cut:
- The action inside a shot lands on the music, not only the cuts: a kill is a drum hit, a lightning gun beam is a held note.
- Not every beat gets a cut. Each bar has two to five shots of uneven length, more of them toward the end of a section, and the first bar
  after a big moment has room to breathe.
- Speed changes are curves: a shot comes in quick, slows down into the kill and leaves quick, and the cut happens while both sides move.
- The next clip moves the way the last one did and is about as bright, as far as the clips allow it.
- Strong effects are kept for few moments. Everything else stays easy to follow.
- When the song drops out, time slows down; the best shot waits and lands when the song comes back."""
import bisect
import math
import subprocess

import media

FPS = 60
ZAP = 0.35                           # the shortest beam that counts
LONGEST = 3.2                        # seconds from one thing to the next in the video
WAIT = 2.0, 5.4                      # seconds that everything may wait for the long shot
BRIEF = 1.7, 3.3                     # the same when the slow part is to be short
EARLY = 1 / 60                       # a kill is shown one picture before its drum hit: that looks more exact than exactly on it
frame = lambda t: round(t * FPS) / FPS


class Song:
    """The beats of a song in the time of the video. half: beats further apart than half a second get one in between."""
    def __init__(self, hits, offset, again=0.0, need=0.0):
        t, w = [], []
        for k in range(int(need / again) + 1 if again else 1):
            for x, s in hits:
                t.append(x + again * k - offset)
                w.append(s)
        self.t, self.w = t, w

    def near(self, x):
        i = bisect.bisect_left(self.t, x)
        return min((j for j in (i - 1, i) if 0 <= j < len(self.t)), key=lambda j: abs(self.t[j] - x), default=None)

    def between(self, i, j):
        """How much is hit between two beats: little while one note is held."""
        return sum(self.w[i + 1:j]) / (j - i - 1) if j - i > 1 else 0.3


def things(p, c):
    """[(second of the recording, kind)]: kind is kill, zap (a beam starts that ends in a kill) or shot."""
    sec = lambda k: (k - c['start']) / 1000.0 - p.get('early', 0.0)          # see render.kills
    ks = []
    for x in sorted(sec(k) for k in c.get('kills') or [c['t']]):
        if p['a'] <= x <= p['b']:
            if ks and x - ks[-1] < 0.2:                                  # two with one shot, or nearly
                ks[-1] = x
            else:
                ks.append(x)
    out = [(x, 'kill') for x in ks]
    for s, e in c.get('zaps') or []:
        s, e = sec(s), sec(e)
        k = next((x for x in ks if s < x <= e + 0.15), None)
        before = max([x for x in ks if x < (k or 0)], default=-9)
        if k is not None and k - s >= ZAP and s > max(before + 0.3, p['a']):
            out.append((s, 'zap'))
        elif k is not None and k - max(before + 0.3, p['a']) >= ZAP:       # firing already: the beam can still be cut to
            out.append((max(before + 0.3, p['a'] + 0.01), 'zap'))
    taken = [x for x, _ in out]
    zaps = [(x, next((k for k in ks if k > x), x)) for x, kind in out if kind == 'zap']
    for x in sorted(sec(s) for s in c.get('shots') or []):
        if ks and p['a'] + 0.2 <= x <= p['b'] - 0.2 and x < ks[-1] and all(abs(x - y) > 0.3 for y in taken) and not any(a <= x <= b for a, b in zaps):
            out.append((x, 'shot'))
            taken.append(x)
    return sorted(out)


def curve(x, y, dt, shape, n=None):
    """[(from, to, speed)] that plays the recording from x to y in dt seconds, with speeds that follow shape(0 to 1) in relation to each other."""
    n = n or max(3, min(9, int(dt / 0.05)))
    v = [max(1e-3, shape((k + 0.5) / n)) for k in range(n)]
    f = (y - x) / (sum(v) * dt / n)
    out, at = [], x
    for w in v:
        out.append((at, at + w * f * dt / n, w * f))
        at += w * f * dt / n
    out[-1] = (out[-1][0], y, out[-1][2])
    return out


def area(shape):
    return sum(shape((k + 0.5) / 40) for k in range(40)) / 40


soft = lambda x: x * x * (3 - 2 * x)                                       # slow, quick, slow
INTO = lambda x: 0.5 + 1.7 * (1 - soft(min(1, x * 1.15)))                   # quick, then slower and slower toward the kill
OUT = lambda x: 0.5 + 1.8 * soft(x)                                         # lingers on the kill, then leaves quickly
OVER = lambda x: 0.55 + 2.6 * math.sin(math.pi * x) ** 2                    # from one kill to the next
WAITING = lambda x: 0.15 + 1.35 * (1 - x) ** 2.2                            # the long shot: from normal speed to nearly nothing
CALM = lambda x: 0.4 + 0.5 * (1 - soft(x))


def lead_in(p, x, dt, shape=INTO):
    """The way to second x of the recording in dt seconds, or None when the recording begins too late for that."""
    want, have = area(shape) * dt, x - p['a']
    return curve(x - min(want, have), x, dt, shape) if have > 0.4 * want else None


def lead_out(p, x, dt, shape=OUT):
    want, have = area(shape) * dt, p['b'] - x
    return curve(x, x + min(want, have), dt, shape) if have > 0.3 * want else None


def stretch(x, y, dt, first='kill'):
    """From one kill to the next in the same clip, or None when it would play too slow or too quick."""
    return curve(x, y, dt, OVER) if dt > 0.15 and 0.65 <= (y - x) / dt <= 3.4 else None


MOODS = dict(quick=dict(lead=(0.3, 1.1, 0.5), tail=(0.3, 0.75, 0.36), zap=(0.5, 2.0, 1.0), hurry=0.30),       # shortest, longest and best length of the way
             slow=dict(lead=(0.6, 3.0, 1.4), tail=(0.34, 1.2, 0.7), zap=(0.24, 1.1, 0.42), hurry=0.04))      # to a kill and out of it, speed of a beam


def lay(p, c, song, g0, t0, last=False, mood='quick', back=None, limit=None):
    """The cheapest way to put one clip on the song from second t0 on, where beat number g0 is or was: (cost, pieces, number of the beat it ends on,
    things with their times in the clip) or None. mood: see MOODS. back: the beat that the first kill waits for in slow motion. limit: the last beat it may end on."""
    ev, M = things(p, c), MOODS[mood]
    if not any(k == 'kill' for _, k in ev) or g0 >= len(song.t) - 8:
        return None
    T, W = song.t, song.w
    weak = lambda g: 1.0 - W[g]
    PLACE = dict(kill=0.9, zap=0.55, shot=0.35)
    BONUS = dict(kill=0.0, zap=-0.6, shot=-0.14)                        # a beam is what makes such a clip, so it is hardly ever passed over
    stop = len(T) if limit is None else limit + 1
    reach = lambda g, far: range(g + 1, min(stop, bisect.bisect_right(T, T[g] + far)))
    best = [dict() for _ in ev]                                          # best[thing][beat] = (cost, came from, pieces)
    must = [i for i, (_, k) in enumerate(ev) if k == 'kill']

    def offer(i, g, cost, came, cut):
        if g not in best[i] or cost < best[i][g][0]:
            best[i][g] = (cost, came, cut)
    if back is not None:
        cut = lead_in(p, ev[must[0]][0], T[back] - t0, WAITING)
        if cut:
            offer(must[0], back, 0.0, None, cut)
    else:
        short, long_, ideal = M['lead']
        for i in range(must[0] + 1):
            x, kind = ev[i]
            over = 0.8 * any(k == 'zap' for _, k in ev[:i])
            for g in reach(g0, long_):
                dt = T[g] - t0
                if dt < short:
                    continue
                cut = lead_in(p, x, dt, INTO if mood == 'quick' else CALM)
                if cut:
                    offer(i, g, 0.35 * abs(dt - ideal) + M['hurry'] * dt + PLACE[kind] * weak(g) + BONUS[kind] + over, None, cut)
            if kind == 'zap':                                            # cut straight into the beam: it starts with the clip
                y = ev[i + 1][0]
                for g in reach(g0, LONGEST if mood == 'quick' else 4.4):
                    dt = T[g] - t0
                    v = min(M['zap'][2], (y - x) / dt)
                    if dt >= ZAP and v >= M['zap'][0]:
                        offer(i + 1, g, -0.35 + PLACE['kill'] * weak(g) + 0.7 * song.between(g0, g) + (0.05 * abs(dt - 1.4) if mood == 'quick' else 0.25 * abs(dt - 3.6)), 'cut', [(y - dt * v, y, v)])
    for i in range(len(ev)):
        x, kind = ev[i]
        for g, (cost, _, _) in list(best[i].items()):
            for j in range(i + 1, len(ev)):
                y, to = ev[j]
                zap = kind == 'zap' and to == 'kill' and j == i + 1
                if kind == 'zap' and not zap:
                    break
                for h in reach(g, LONGEST):
                    dt = T[h] - T[g]
                    if dt < 0.28:
                        continue
                    v = (y - x) / dt
                    if zap:
                        if not M['zap'][0] <= v <= M['zap'][1]:
                            continue
                        cut, extra = [(x, y, v)], 0.6 * abs(math.log(v / M['zap'][2])) + 0.7 * song.between(g, h)
                    else:
                        cut = stretch(x, y, dt, kind)
                        if not cut:
                            continue
                        extra = (0.16 + M['hurry']) * dt + (0.9 * abs(math.log(v)) if v < 1 else 0.12 * abs(math.log(v / 1.4)))
                    offer(j, h, cost + extra + PLACE[to] * weak(h) + BONUS[to], (i, g), cut)
                if to == 'kill':
                    break
    end, x = None, ev[must[-1]][0]
    short, long_, ideal = (1.4, 2.6, 2.2) if last else MOODS['quick']['tail'] if back is not None else M['tail']
    for g, (cost, _, _) in best[must[-1]].items():
        for h in reach(g, long_):
            dt = T[h] - T[g]
            way = OUT if back is not None else CALM if mood == 'slow' else (lambda z: 0.5 + 0.5 * soft(z)) if last else OUT
            if dt < short:
                continue
            cut = lead_out(p, x, dt, way)
            if not cut:
                continue
            total = cost + 0.3 * weak(h) + 0.35 * abs(dt - ideal)
            if end is None or total < end[0]:
                end = total, g, h, cut
    if end is None:
        return None
    total, g, h, tail = end
    cuts, marks, i, at = [tail], [], must[-1], g
    while True:
        _, came, cut = best[i][at]
        marks.append((T[at] - t0, 'boom' if at == back else ev[i][1]))
        cuts.append(cut)
        if came is None:
            break
        if came == 'cut':
            marks.append((0.0, 'zap'))
            break
        i, at = came
    return total, [z for cut in reversed(cuts) for z in cut], h, marks[::-1]


def look_at(path):
    """How a recording moves and how bright it is: (pictures a second, [sideways movement in shares of the width], [brightness 0 to 255]), from a tiny copy."""
    import numpy as np
    w, h, fps = 96, 54, 30
    raw = subprocess.run([media.ffmpeg(), '-hide_banner', '-nostdin', '-v', 'error', '-i', path, '-an', '-vf', 'fps=%d,scale=%d:%d,format=gray' % (fps, w, h), '-f', 'rawvideo', '-'],
                         capture_output=True, timeout=120, creationflags=media.NO_WINDOW).stdout
    f = np.frombuffer(raw[:len(raw) // (w * h) * w * h], np.uint8).reshape(-1, h, w).astype(np.float32)
    if len(f) < 2:
        return fps, [0.0], [80.0]
    rows = f[:, 6:36].mean(1)                                             # above the weapon, below the scoreboard
    rows = rows - rows.mean(1, keepdims=True)
    move = [0.0]
    for a, b in zip(rows, rows[1:]):
        best = min(range(-24, 25), key=lambda k: float(np.abs(a[max(0, k):w + min(0, k)] - b[max(0, -k):w - max(0, k)]).mean()) + 0.02 * abs(k))
        move.append(best / w)
    return fps, move, f.mean((1, 2)).tolist()


def moving(c, x, v):
    """Sideways speed of the picture at second x of a clip that plays at speed v, and its brightness."""
    fps, move, light = c['_look']
    k = min(len(move) - 1, max(0, int(x * fps)))
    near = move[max(0, k - 2):k + 3]
    return sum(near) / len(near) * fps * v, light[min(k, len(light) - 1)]


def clash(a, b):
    """How badly two pictures follow each other at a cut: against the movement, or from dark to bright."""
    (m, l), (n, o) = a, b
    turn = 0.0 if abs(m) < 0.15 or abs(n) < 0.15 else (0.6 if m * n < 0 else -0.35)
    return turn + min(0.6, abs(l - o) / 120)


def bars(song, zones, t, until):
    """[(start, end)] of the bars between two moments of the video. They are counted from where the song drops out or comes back, or from the start."""
    T = song.t
    n = 8 if len(T) > 9 and (T[8] - T[0]) / 8 < 0.5 else 4
    last = [j for _, j in zones if T[j] <= t + 0.5]
    nxt = [i for i, _ in zones if T[i] >= t]
    base = last[-1] if last else nxt[0] if nxt else max(0, song.near(t))
    marks = [T[k] for k in range(base % n, len(T), n) if t + 0.3 < T[k] < until - 0.3]
    edge = [t] + marks + [until]
    if len(edge) > 2 and edge[1] - edge[0] < 0.9:
        del edge[1]
    return list(zip(edge, edge[1:]))


def rhythm(acc, song, zones, t, until, after):
    """[(time, weight)]: the hits that get a kill. Two to five a bar, growing toward the end of a section; weight 1 is the heaviest of its bar.
    after: the section begins right after a big moment, so its first bar is a calm one."""
    out, line = [], bars(song, zones, t, until)
    for n, (a, b) in enumerate(line):
        size = (b - a) / 2.8
        want = 2 if after and n == 0 else 5 if (n == len(line) - 1 and len(line) > 1) or n % 3 == 2 else 4
        want = max(1, round(want * min(1.3, size)))
        gap = 0.36 if want >= 5 else 0.5
        got = []
        for x, s, low in sorted(acc, key=lambda q: -(q[1] + 0.35 * q[2] + 0.45 * (abs(q[0] - a) < 0.06))):
            if a - 0.03 <= x < b - 0.12 and x >= t + 0.55 and all(abs(x - y) >= gap for y, _ in got + out[-1:]):
                got.append((x, s + 0.35 * low))
                if len(got) == want:
                    break
        if got:
            top = max(got, key=lambda q: q[1])[0]
            out += sorted((x, 1.0 if x == top else 0.45) for x, _ in got)
    return out


def section(line, acc, song, zones, t, until, after, final, before=None, waiting=False):
    """Quick cuts from second t to until, one clip after the other on the hits that rhythm() picks. Takes clips out of line, and among the next few
    the one that follows the last picture best. final: nothing comes after these. waiting: others still wait for their moment, so the last clip of the
    line, which is the last one of the video, waits too. Returns (parts, second it ends on)."""
    hits, out, i, was = rhythm(acc, song, zones, t, until, after), [], 0, before
    while i < len(hits) and line and not (waiting and len(line) == 1):
        last = final and len(line) == 1
        h, weight = hits[i]
        t0, k0 = frame(t), frame(h - EARLY)
        best = None
        for n in range(max(1, min(4, len(line) - 1))):
            p = line[n][0]
            ks = [x for x, k in things(p, p['c']) if k == 'kill']
            way = ks and lead_in(p, ks[0], k0 - t0)
            if way:
                bad = 0.12 * n + 0.9 * (h + (ks[-1] - ks[0]) / 1.9 + 0.3 > until) + (clash(was, moving(p['c'], way[0][0], way[0][2])) if was else 0)
                if best is None or bad < best[0]:
                    best = bad, n, ks, way
        if not best:
            if len(line) > 1 and not last:
                q = line.pop(0)
                line.insert(len(line) - 1, q)
                hits.pop(i)
                continue
            break
        _, n, ks, way = best
        group = line.pop(n)
        p, c = group[0], group[0]['c']
        ramp, marks, j, x, at = list(way), [(k0 - t0, 'kill' if weight < 1 else 'big')], i, ks[0], k0
        for y in ks[1:]:                                                  # more kills of the same clip on the next hits, when they are the right distance apart
            m = next((m for m in range(j + 1, min(len(hits), j + 3)) if stretch(x, y, frame(hits[m][0] - EARLY) - at)), None)
            if m is None:                                                 # none of the chosen hits fits: any other clear one that does
                more = [q for q in acc if q[1] >= 0.4 and q[0] < until - 0.25 and stretch(x, y, frame(q[0] - EARLY) - at)]
                if not more:                                              # too close together or too far apart: it is seen on the way to the next one
                    continue
                q = min(more, key=lambda q: abs(math.log((y - x) / (q[0] - EARLY - at) / 1.5)) - 0.4 * q[1])
                while j + 1 < len(hits) and hits[j + 1][0] < q[0] + 0.3:
                    hits.pop(j + 1)
                m = j + 1
                hits.insert(m, (q[0], 0.45))
            to = frame(hits[m][0] - EARLY)
            ramp += stretch(x, y, to - at)
            marks.append((to - t0, 'kill' if hits[m][1] < 1 else 'big'))
            j, x, at = m, y, to
        nxt = hits[j + 1][0] if j + 1 < len(hits) else until
        if last:
            marks[-1] = (marks[-1][0], 'end')
            cut = min(at + 2.0, acc[-1][0] if acc else at + 2.0)
            ring = [q for q in acc if at + 1.2 <= q[0] <= at + 2.6 and q[1] > 0.8]
            cut = max(ring, key=lambda q: q[1] + q[2])[0] if ring else cut
        elif j + 1 >= len(hits):
            cut = until
        else:
            gap = nxt - at                                                # the cut comes on a lighter hit, with enough time to see what comes next
            near = [q[0] for q in acc if at + max(0.2, 0.25 * gap) <= q[0] <= nxt - max(0.26, 0.3 * gap)]
            goal = nxt - min(0.62, 0.55 * gap)
            cut = min(near, key=lambda q: abs(q - goal), default=goal)
        cut = frame(cut)
        tail = lead_out(p, x, cut - at, (lambda z: 0.32 + 0.1 * z) if last else OUT) or lead_out(p, x, cut - at, lambda z: 0.5 + 0 * z) or curve(x, max(x + 0.02, p['b']), cut - at, lambda z: 1)
        ramp += tail
        p.update(ramp=ramp, marks=marks, a=ramp[0][0], b=ramp[-1][1], at=t0, light=moving(c, ks[0], 1)[1])
        out += group
        was = moving(c, tail[-1][1], tail[-1][2])
        t, i = cut, j + 1
        if last:
            break
    return out, t


def shot_value(c):
    """How well a clip suits the moment everything waits for: long and flicked rails, mid-air rockets, and good plays in general."""
    return 0.6 * bool({'long', 'flick', 'air', 'two'} & set(c.get('kinds') or [])) + 0.05 * min(8, c.get('score') or 0) - 0.8 * bool(c.get('zaps'))


def arrange(parts, song, acc, start, zones, finish, other, wait=WAIT):
    """Lays all clips over the song. parts: from render.plan. acc: everything that is hit in the song (beats.accents), in the time of the video.
    zones: [(beat on which the song drops out, beat on which it comes back)]. The last clip stays last; the others may change places. finish(part)
    gives the length of a clip in whole pictures, other(parts, second) places a clip that this cannot place and gives its length. wait: how long everything
    may wait for the big shot. Returns the parts in their new order."""
    rest, out, t, back = [], [], frame(start), False
    for p in parts:                                                       # a clip and its slow replay belong together
        if p['part'] == 'main' or not rest:
            rest.append([])
        rest[-1].append(p)
    free = lambda q: len(q) == 1 and q[0]['speed'] == 1 and not q[0].get('slow')      # set by hand: stays as it is
    for q in rest:
        q[0]['c'].setdefault('_look', None)
        q[0]['c']['_look'] = q[0]['c']['_look'] or look_at(q[0]['path'])
    while rest:
        g, last = max(0, bisect.bisect_right(song.t, t + 0.03) - 1), len(rest) == 1
        zone = next((z for z in zones if song.t[z[1]] > t + 0.2), None)
        near = zone and song.t[zone[1]] - t
        some = [i for i in range(max(1, len(rest) - 1)) if free(rest[i])]
        got, pick = None, 0

        def test(i, extra=0.0, **k):
            nonlocal got, pick
            p = rest[i][0]
            x = lay(p, p['c'], song, g, t, last, **k)
            if x and (got is None or x[0] + extra < got[0] - 0.1):
                got, pick = (x[0] + extra,) + x[1:], i
        inside = zone and song.t[zone[0]] <= t + 0.45
        star = max(some, key=lambda i: shot_value(rest[i][0]['c'])) if zone and len(some) > 1 else None      # waits for the moment the song comes back
        beam = [i for i in some if zone and rest[i][0]['c'].get('zaps')][:2]
        if inside and wait[0] <= near <= wait[1]:
            for i in some:
                test(i, -shot_value(rest[i][0]['c']), back=zone[1])
        if not got and inside:
            limit = bisect.bisect_right(song.t, song.t[zone[1]] - wait[0] - 0.4) - 1
            for i in (beam or [i for i in some if i != star])[:6]:
                test(i, mood='slow', limit=limit)
            if not got and wait[1] < near <= WAIT[1]:                     # too little time for one more before the big shot: it waits a bit longer
                for i in some:
                    test(i, -shot_value(rest[i][0]['c']), back=zone[1])
        if not got and not inside and free(rest[0]):
            keep = [rest.pop(i) for i in sorted({*beam, *([star] if star is not None else [])}, reverse=True)] if len(rest) > 3 else []
            line = []
            while rest and free(rest[0]):
                line.append(rest.pop(0))
            tail = out[-1]['ramp'][-1] if out and out[-1].get('ramp') else None
            until = song.t[zone[0]] if zone else song.t[-1]
            new, end = section(line, acc, song, zones, t, until, back, not rest and not keep, moving(out[-1]['c'], tail[1], tail[2]) if tail else None, bool(keep))
            rest[:0] = keep[::-1] + line
            back = False
            if new:
                out, t = out + new, end
                continue
        if not got and some:
            test(some[0])
        group = rest.pop(pick)
        if got:
            q = group[0]
            _, q['ramp'], _, q['marks'] = got
            boom = next((t + x for x, k in q['marks'] if k == 'boom'), None)
            if boom is not None:                                          # it stays a moment, and the next shot can come on the next strong hit
                back = True
                first = rhythm(acc, song, zones, boom + 0.1, boom + 3, True)
                x = next(k for k, kind in things(q, q['c']) if kind == 'kill')
                stay = min(0.9, max(0.35, (first[0][0] - boom) * 0.5 if first else 0.7))
                cut = lead_out(q, x, frame(boom + stay) - boom)
                if cut and len(q['marks']) == 1:
                    q['ramp'] = [z for z in q['ramp'] if z[1] <= x + 1e-6] + cut
            q['a'], q['b'], q['at'], q['calm'] = q['ramp'][0][0], q['ramp'][-1][1], t, bool(inside)
            q['light'] = moving(q['c'], q['b'] - 0.3, 1)[1]
            t += finish(q)
        else:
            group[0]['at'] = t
            t += other(group, t)
        out += group
    lit = sorted(p['light'] for p in out if p.get('light'))
    for p in out:
        if p.get('marks') is not None:
            d = length(p)
            p['beat'] = [(x - p['at'], s, b) for x, s, b in acc if p['at'] - 0.001 <= x < p['at'] + d]
            p['even'] = max(0.95, min(1.22, (lit[len(lit) // 2] / max(12, p['light'])) ** 0.3)) if p.get('light') else 1.0      # closer in brightness to the others
    return out


def length(p):
    return sum((e - s) / v for s, e, v in p['ramp'])


SHORT = 5.6                            # seconds of a drop-out that are slow when the person wants it short: one beam or kill, then the big shot


def shorter(found, pauses, most=SHORT):
    """The pauses with only their last seconds left, so the quick cuts go on into the quiet part and time slows down just before the song returns."""
    T = [t for t, _ in found]
    return [(max(i, bisect.bisect_left(T, T[j] - most)), j) for i, j in pauses]


def opening(found, pauses, drop, clips, intro, run=0.3):
    """(second of the song at which the video starts, [(beat, beat)] of its pauses): about a third of the clips before the biggest pause of the song.
    Without one, the first kills come where the song kicks in (drop). intro: length of the opening card. run: seconds per clip that
    come before the pause."""
    T = [t for t, _ in found]
    for i, j in pauses:
        if T[-1] - T[j] >= 0.6 * clips and T[j] - T[i] <= 14:
            most = T[i] - intro
            if most >= 0:
                b = bisect.bisect_left(T, T[i] - min(most, run * clips))
                return T[b] - intro, sorted(pauses)
    b = next((k for k in range(drop, max(-1, drop - 9), -1) if T[drop] - T[k] >= 0.6), 0)
    return max(0.0, T[b] - intro), sorted(pauses)


JOLT = dict(kill=(0.05, 9, 0.0, 0.0), big=(0.13, 7, 0.8, 0.45), shot=(0.03, 9, 0.0, 0.0), zap=(0.03, 10, 0.0, 0.0), boom=(0.34, 4.5, 2.2, 1.8), end=(0.2, 4, 1.2, 0.8))      # zoom, how quickly it goes, shake, light


def effects(p, fps, bars_=True):
    """What ties the picture to the song, with the strong things kept for few moments: a small jolt on a kill, a bigger one on the heaviest hit of
    a bar, light and shake where the song comes back, a slow push in while a beam lasts or everything waits for a shot, and less color between
    black bars while the song has dropped out. The bass drum moves the picture just enough to feel it."""
    n = lambda t: '(on/%d-%.4f)' % (fps, t)
    ends = [t for t, k in p['marks'] if k not in ('zap', 'shot')]
    boom = next((t for t, k in p['marks'] if k == 'boom'), None)
    zoom, shake, light = ['0.002'], [], []
    for t, k in p['marks']:
        size, gone, move, glow = JOLT[k]
        zoom.append('gte(on,%d)*%g*exp(-%g*%s)' % (round(t * fps), size, gone, n(t)))
        if move:
            shake.append('gte(on,%d)*%g*exp(-9*%s)' % (round(t * fps), move, n(t)))
        if glow:
            light.append('gte(t,%.3f)*%g*exp(-%g*(t-%.3f))' % (t, glow, 6 if k == 'boom' else 11, t))
        if k == 'zap':
            e = next((x for x in ends if x > t), None)
            if e:
                zoom.append('between(on,%d,%d)*0.16*%s/%.3f' % (round(t * fps), round(e * fps) - 1, n(t), e - t))
        if k == 'boom':
            zoom.append('lt(on,%d)*0.26*pow(on/%d,2)' % (round(t * fps), max(1, round(t * fps))))
        if k == 'end':
            zoom.append('gte(on,%d)*0.10*%s' % (round(t * fps), n(t)))
    for t, s, b in p.get('beat') or []:
        if s * b >= 0.8 and all(abs(t - k) > 0.12 for k in ends):
            zoom.append('gte(on,%d)*0.016*exp(-10*%s)' % (round(t * fps), n(t)))
    z, q = '+'.join(zoom), '+'.join(shake) or '0'
    m = '(1-1/(1+%s))/2' % z
    dx, dy = '0.006*sin(on*2.4)*(%s)' % q, '0.006*sin(on*1.9+1)*(%s)' % q
    x0, x1 = 'W*(%s+%s)' % (m, dx), 'W*(1-%s+%s)' % (m, dx)
    y0, y1 = 'H*(%s+%s)' % (m, dy), 'H*(1-%s+%s)' % (m, dy)
    glow = '+'.join(light) or '0'
    color = 'lt(t,%.3f)*0.5' % boom if boom is not None else '0.5' if p.get('calm') else '0'
    out = ("tmix=frames=3,fps=%d,"                                         # what moves quickly is blurred along its way: it comes with 4 pictures for each one
           "perspective=x0='%s':y0='%s':x1='%s':y1='%s':x2='%s':y2='%s':x3='%s':y3='%s':eval=frame:sense=source:interpolation=linear,"
           "eq=gamma='%.3f*(1+0.5*min(2,%s))':contrast='1.03+0.2*min(2,%s)':saturation='1.08-%s+0.25*min(1,%s)':eval=frame"
           % (fps, x0, y0, x1, y0, x0, y1, x1, y1, (p.get('even') or 1) * (1.16 if p.get('calm') else 1.08), glow, glow, color, glow))
    if p.get('calm'):
        when = ":enable='lt(t,%.3f)'" % boom if boom is not None else ''
        if bars_:
            out += ",drawbox=x=0:y=0:w=iw:h=ih*0.11:t=fill:color=black%s,drawbox=x=0:y=ih*0.89:w=iw:h=ih*0.11+1:t=fill:color=black%s" % (when, when)
    return out


def loud(p, low=0.4):
    """How loud the game is over a clip: up on kills, and as long as a beam lasts."""
    out, ends = [], [t for t, k in p['marks'] if k not in ('zap', 'shot')]
    for t, k in p['marks']:
        if k == 'zap':
            out.append('between(t,%.3f,%.3f)' % (t, next((x for x in ends if x > t), t + 0.5)))
        out.append('gte(t,%.3f)*exp(-3*(t-%.3f))' % (t - 0.03, t - 0.03))
    return '%g+%g*min(1,%s)' % (low, 1 - low, '+'.join(out))


def sweep(size, rate, centre, width, level, seed=1):
    """Noise that is moved through the pitches: centre(0 to 1) in Hz, width as a share of it, level(0 to 1)."""
    import numpy as np
    g, win = np.random.default_rng(seed), 2048
    hop, y = win // 4, np.zeros(size + 2 * win)
    f, w = np.fft.rfftfreq(win, 1 / rate), np.hanning(win)
    for a in range(0, size + win, hop):
        x = min(1.0, a / max(1, size))
        c = centre(x)
        y[a:a + win] += np.fft.irfft(np.fft.rfft(g.normal(0, 1, win) * w) * np.exp(-0.5 * ((f - c) / (width * c)) ** 2)) * level(x) * w
    y = y[:size]
    return y / max(1e-9, np.abs(y).max())


def sounds(parts, total, path, rate=48000):
    """The sounds that trailers are made of, all made here: a rise before the moment the song comes back, breath drawn in right before it, a deep
    drop on it and a smaller one on the last kill, and a soft whoosh where time slows down."""
    import wave
    import numpy as np
    y = np.zeros(int(total * rate) + rate * 3)

    def add(at, x, much):
        a = int(max(0, at) * rate)
        y[a:a + len(x)] += much * x[:max(0, len(y) - a)]
    drop = lambda s, hi, lo: (lambda q: np.sin(2 * np.pi * np.cumsum(lo + (hi - lo) * np.exp(-q * 7)) / rate) * np.exp(-q * 3.2) * np.minimum(1, q * 400))(np.arange(int(s * rate)) / rate)
    calm = False
    for p in parts:
        for t, k in p.get('marks') or []:
            at = p['at'] + t
            if k == 'boom':
                r = min(3.0, t)
                rise = sweep(int(r * rate), rate, lambda x: 300 * 14 ** x, 0.35, lambda x: x ** 2.2)
                add(at - r, rise, 0.20)
                suck = sweep(int(0.45 * rate), rate, lambda x: 5000 - 2500 * x, 0.6, lambda x: x ** 4, 2)
                add(at - 0.45, suck, 0.22)
                add(at, drop(1.6, 95, 34), 0.75)
                add(at, sweep(int(1.1 * rate), rate, lambda x: 3200 * 0.25 ** x, 0.7, lambda x: (1 - x) ** 3, 3), 0.16)
            if k == 'end':
                add(at, drop(1.3, 85, 38), 0.5)
        if p.get('calm') and not calm:
            add(p['at'] - 0.05, sweep(int(0.9 * rate), rate, lambda x: 2600 * 0.15 ** x, 0.6, lambda x: (1 - x) ** 1.5 * min(1, x * 12), 4), 0.16)
        calm = bool(p.get('calm'))
    with wave.open(path, 'wb') as w:
        w.setparams((1, 2, rate, 0, 'NONE', ''))
        w.writeframes((np.clip(y[:int(total * rate)], -1, 1) * 32000).astype('<i2').tobytes())
