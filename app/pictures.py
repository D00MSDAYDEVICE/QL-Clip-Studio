"""Where the enemy was, where the player aimed and where the shots went, for drawing on the video of a moment. Worked out from the demo right before it is
recorded, in a process of its own, because reading a big demo takes memory.

    python pictures.py jobs.json out.json

jobs.json: dict(extractor, analyzer, reports, demos=[dict(path, moments=[dict(id, client, key, player, target, name, at, start, end)])]). out.json: {id: dict(rows=integrity.picture,
shots=told())}."""
import json
import math
import os
import shutil
import sys
import tempfile

import integrity
import reader
import triggers

GUNS = {4: 'GL', 5: 'RL', 8: 'PG'}
HELD = {2: 'MG', 6: 'LG', 14: 'HMG'}      # weapons that keep firing: one line for every time the button was held
BOX = 14                                  # snapshots that this spot is shown
NEAR = 12.0                               # degrees beside an enemy: a shot further away was not meant for them


def enemy(d, scene, track, m, i):
    """The slot of the enemy this moment is about: by Steam ID, then by name, then whoever was closest to the crosshair."""
    import numpy as np
    c, t = m['client'], int(scene.t[i])
    foes = [e for e, q in scene.pos.items() if e != c and np.isfinite(q[i]).all() and scene.foe(c, e)[i]]
    for test in (lambda e: m.get('target') and 'steam:' + str(d.steam_at(e, t)) == m['target'], lambda e: m.get('name') and d.name_at(e, t) == m['name']):
        hit = [e for e in foes if test(e)]
        if len(hit) == 1:
            return hit[0]
    if not np.isfinite(track[0][i]) or not np.isfinite(track[2][i]).all():
        return None
    a, b = math.radians(float(track[0][i])), math.radians(float(track[1][i]))
    return integrity.nearest_to(scene, c, i, track[2][i], np.array([math.cos(b) * math.cos(a), math.cos(b) * math.sin(a), -math.sin(b)]))


def spot(scene, e, i, at, speed):
    """Where a shot this fast would meet the enemy, if they went on as they did."""
    import numpy as np
    q = scene.pos[e]
    if i < 4 or not np.isfinite(q[i - 3:i]).all():
        return None
    go = (q[i - 1] - q[i - 3]) / max(0.001, (scene.t[i - 1] - scene.t[i - 3]) / 1000.0)
    rel = q[i - 1] - at
    a, b, c = float(go @ go) - speed * speed, 2 * float(rel @ go), float(rel @ rel)
    under = b * b - 4 * a * c
    return None if under < 0 or a >= 0 or np.linalg.norm(go) > 900 else q[i - 1] + go * ((-b - math.sqrt(under)) / (2 * a))


def told(scene, v, c, track, exact, ask, M, rails, launches, a, b):
    """Every shot of one player between two times, in numbers: dict(t, gun, hit, out: how many degrees the shot, or the crosshair, was beside the enemy's hitbox, 0 when it was on it, box: where the
    player saw that enemy, in their view while the shot is shown: [time, x, y, half the height] as in integrity.picture, seen: how long the enemy had been in view (integrity.in_view), came: how many degrees sideways of the crosshair they
    were when they came into view, lag, beside: how far the shot went beside the
    crosshair, lead: degrees from the exact spot for a rocket).

    The ping: a player sees everybody as they were a moment ago, and the server goes back to that moment to decide whether a rail, bullet or lightning gun hit. So the enemy is
    taken from there. How long ago that is: triggers.Proof. Whether a rail hit is not worked out from the picture alone either (triggers.struck)."""
    import numpy as np
    (yaw, pitch, eye, fire, gun), P, out = track, triggers.proof(scene), []
    where = lambda e, j, ms: triggers.then(scene, e, j, ms)

    def beside(e, j, k, line=None):
        q = where(e, j, k)
        if q is None or not np.isfinite(yaw[j]) or not np.isfinite(eye[j]).all():
            return None
        y, p = (float(yaw[j]), float(pitch[j])) if line is None else (math.degrees(math.atan2(line[1], line[0])), -math.degrees(math.atan2(line[2], math.hypot(line[0], line[1]))))
        return triggers.outline(q, eye[j], y, p, M)

    def closest(j, line=None, now=0):
        rest = [(x[0], e) for e in scene.pos if e != c and scene.foe(c, e)[j] for x in [beside(e, j, P.lag(c, j) - now, line)] if x]
        return min(rest, default=(99.0, None))

    def see(e, k):
        def look(j):
            q = where(e, j, k) if 0 <= j < scene.n else None
            if q is None or not np.isfinite(eye[j]).all():
                return False if exact and 0 <= j < scene.n and np.isfinite(eye[j]).all() else None      # the player's own demo leaves out only who could not be seen
            return bool(ask.visible(tuple(map(float, eye[j])), tuple(map(float, q))))
        return look

    def add(j, name, e, line=None, **more):
        k = P.lag(c, j)
        x, q = (beside(e, j, k, line), where(e, j, k)) if e is not None else (None, None)
        came = None
        if not x or x[0] > NEAR:                                      # nobody was there: a shot all the same
            out.append(dict(dict(t=int(scene.t[j]), gun=name, out=None, seen=None, lag=round(k), box=[]), **more))
        else:
            late = P.steady(c, j)
            look = see(e, late) if ask else None
            seen = integrity.in_view(j, scene.n - 1, look, scene.t) if ask else None
            if seen is not None and 0 < seen < 25 * integrity.LONG_SEEN:
                g = next(g for g in range(j, -1, -1) if not look(g - 1))      # the first snapshot they were in
                w = where(e, g, late)
                if w is not None and np.isfinite(yaw[g]) and np.isfinite(eye[g]).all():
                    came = round(abs(float(integrity.turn(math.degrees(math.atan2(w[1] - eye[g][1], w[0] - eye[g][0])), float(yaw[g])))), 1)
            out.append(dict(dict(t=int(scene.t[j]), gun=name, out=round(max(0.0, x[0]), 1), far=round(x[2]), lag=round(k), seen=seen, came=came,
                                 box=[[int(scene.t[g]), *p[:3]] for g in range(j, min(scene.n - 1, j + BOX)) for p in [integrity.in_sight(track, g + int(bool(exact)), q + (0, 0, 4))] if p and p[2]]), **more))
    for r in rails:
        t = int(r['t'])
        if a <= t <= b and t in scene.d.pov_index:
            j = scene.d.pov_index[t]
            if j < integrity.LONG_SEEN or not np.isfinite(yaw[j]) or not np.isfinite(eye[j]).all():
                continue
            y = triggers.struck(scene, j, c, eye[j], r['end'])
            e, line = y.enemy, np.asarray(r['end'], float) - eye[j]      # a rail leaves its exact line in the demo, so this is the shot itself and not a guess from the view
            if e is None:
                e = closest(j, line)[1]
            x = integrity.off_path(v, j, r['end'], exact)
            add(j, 'RG', e, line, hit=y.hit, proven=y.proven, beside=round(x[0], 1) if x else None)
    for t, name, lead, far, e in launches:
        j = min(scene.n - 1, int(np.searchsorted(scene.t, t)))
        if np.isfinite(yaw[j]) and np.isfinite(eye[j]).all():
            add(j, name, closest(j)[1] if e is None else e, hit=None, lead=lead, beside=far)
    for j in np.flatnonzero(fire[1:] & ~fire[:-1]) + 1:
        stop = np.flatnonzero(~fire[j:]) if scene.t[j] <= b and int(gun[j]) in (*HELD, 3) else ()
        z = int(j + stop[0]) if len(stop) else scene.n - 1
        if scene.t[j] < a <= scene.t[z] and int(gun[j]) != 3:           # began before the clip does
            j = int(np.searchsorted(scene.t, a))
        if a <= scene.t[j] <= b and np.isfinite(yaw[j]) and np.isfinite(eye[j]).all() and int(gun[j]) in (*HELD, 3):
            e = closest(int(j))[1]
            if e is None:
                continue
            if int(gun[j]) == 3:
                add(int(j), 'SG', e, hit=None)
                continue
            on = [closest(q, now=triggers.SHOT)[0] <= 0 for q in range(int(j), z) if np.isfinite(yaw[q])]      # whoever it is: the target can change meanwhile
            add(int(j), HELD[int(gun[j])], e, hit=None, until=int(scene.t[z]), on=round(100 * sum(on) / len(on)) if on else None)
    return sorted(out, key=lambda x: x['t'])


def rows(path, extractor, analyzer, moments, reports=''):
    """{id: dict(rows, shots)} for the moments of one demo. Left out: the ones where the player or the enemy cannot be told."""
    sys.path[:0] = [] if analyzer in sys.path else [analyzer]
    import numpy as np
    import qla_aim as M
    import qla_analyze as A
    import run_analyzer as RA
    tmp, out = tempfile.mkdtemp(prefix='qlcs_t_'), {}
    try:
        local = reader.read(path, extractor, tmp)[0]
        d = A.Demo(tmp, local)
        missiles, scene = reader.missiles(local, extractor, tmp) or {}, triggers.Scene(d)
        who = {c % 64: (c, v, exact) for c, v, exact in triggers.views(d, M)}
        beams, ways = None, {}
        bsp = RA.get_map(d.map, (), reports) if reports else None
        if bsp is not None and triggers.fits(d, bsp, scene, tmp, M) != 'fits':      # walls elsewhere: nobody knows who could be seen
            bsp = None
        ask = triggers.Quick(d, bsp, M) if bsp is not None else None
        for m in moments:
            slot = m['client'] % 64 if m.get('client') is not None else next((k for k in who if 'steam:%s' % d.steam_at(k, m['at']) == m['key'] or d.name_at(k, m['at']) == m.get('player')), None)
            if slot not in who:
                continue
            c, v, exact = who[slot]
            track = ways[c, exact] = ways.get((c, exact)) or integrity.path(scene, v)
            j = min(scene.n - 1, int(np.searchsorted(scene.t, m['at'])))
            if exact and not np.isfinite(track[0][j]):                   # whoever made this recording was watched by others then
                v, exact = triggers.other(d, c, M), False
                track = ways[c, exact] = ways.get((c, exact)) or integrity.path(scene, v)
            i = min(scene.n - 1, int(np.searchsorted(scene.t, m['at'])))
            if not np.isfinite(track[2]).all(1).any():
                continue
            e = enemy(d, scene, track, dict(m, client=c), i)      # None: nobody is there to draw, the shots can be told all the same
            a, b, shots, flown = m['start'], m['end'], [], []
            for r in integrity.rails_of(d):
                t = int(r['t'])
                if int(r['shooter']) == c and a <= t <= b and t in d.pov_index:
                    x = integrity.off_path(v, d.pov_index[t], r['end'], exact)
                    shots.append((t, r['end'], x[0] if x else 0.0, 'RG'))
            gone = integrity.launches(scene, c, track, {c % 64: [x for x in missiles.get(c % 64, ()) if a <= x[0] <= b]})
            can = (lambda q, j: ask.visible(tuple(map(float, track[2][j])), tuple(map(float, scene.pos[q][j])))) if ask else lambda q, j: True
            leads = {t: (round(min(off), 1), q) for t, _, q, off in integrity.ahead(scene, c, gone, can)}      # to the side only, and the best of what they may have seen, as the check does it
            for t, gun, far, j, at, way in gone:
                speed = float(np.linalg.norm(way))
                meet = spot(scene, e, j, at, speed) if gun != 4 and e is not None else None
                if meet is not None and float((meet - at) @ way) < math.cos(math.radians(25)) * float(np.linalg.norm(meet - at)) * speed:
                    meet = None                                       # fired at something else
                away = float(np.linalg.norm((meet if meet is not None else scene.pos[e][j]) - at)) if e is not None else 600.0
                flown.append((t, GUNS[gun], *leads.get(t, (None, None))[:1], far, leads.get(t, (None, None))[1]))
                shots.append((t, at + way / speed * (away if away == away else 600.0), far, GUNS[gun], meet))
            if beams is None:
                beams = triggers.landed(scene, M, tmp)
            shots += [(t, end, far, gun) for (k, _), q in beams.items() if k == c for t, _, end, far, gun in q['ends'] if gun == 'LG' and a <= t <= b]
            pressed = [(int(scene.t[j]), int(track[4][j])) for j in np.flatnonzero(track[3][1:] & ~track[3][:-1]) + 1] if exact else [(t, w) for t, k, w in d.ent_fires if k == c]
            flown += [(t, GUNS[w], None, None, None) for t, w in pressed if w in GUNS and w != 8 and a <= t <= b and not any(abs(t - x[0]) <= 125 for x in gone)]      # one that hit at once never flew in the recording

            def beside(j):
                q = triggers.then(scene, e, j, triggers.proof(scene).lag(c, j))
                return triggers.outline(q, track[2][j], float(track[0][j]), float(track[1][j]), M)[0] if q is not None and np.isfinite(track[0][j]) and np.isfinite(track[2][j]).all() else None
            got = integrity.picture(scene, track, exact, e, a, b, sorted(shots, key=lambda x: x[0]), beside) if e is not None or shots else []
            say = told(scene, v, c, track, exact, ask, M, [r for r in integrity.rails_of(d) if int(r['shooter']) == c], flown, a, b)
            if got or say:
                out[m['id']] = dict(rows=got, shots=say)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def main(jobs, out):
    with open(jobs, encoding='utf-8') as f:
        todo = json.load(f)
    sys.path[:0] = [] if todo['analyzer'] in sys.path else [todo['analyzer']]
    reader.guard()
    got = {}
    for x in todo['demos']:
        try:
            got.update(rows(x['path'], todo['extractor'], todo['analyzer'], x['moments'], todo.get('reports') or ''))
        except Exception as ex:                                       # the clip is recorded all the same, only without the drawing
            print('No drawing for %s: %s' % (os.path.basename(x['path']), reader.reason(ex)), flush=True)
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(got, f, separators=(',', ':'))


if __name__ == '__main__':
    main(*sys.argv[1:3])
