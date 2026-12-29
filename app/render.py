"""Builds the finished video from real gameplay: opening card, every clip full screen with the on-screen explanation,
its slow-motion replay, and music. Cuts can land on the beat. Only recorded gameplay (and videos added by hand) is used;
drawings made from demo data are never mixed in.

A text file with the exact demo, fingerprint and server times of every clip is written next to the video.
"""
import bisect
import concurrent.futures
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

import gameplay
import hud
import media
import montage
import steam

W, H, FPS = hud.W, hud.H, 60
INTRO = 3.5
SOURCES = {'gameplay': 'Real gameplay (WolfcamQL)', 'gameplay_ql': 'Real gameplay (Quake Live)', 'own': 'Video added by hand'}
SPEEDS = (1.0, 0.5, 0.25)
TALL = 1080, 1920                    # for phones: the middle of the picture, where the crosshair is, at full height
SIZES = dict(full=None, discord=9.6, small=24.0)          # megabytes
SAME = ['-r', str(FPS), '-video_track_timescale',
       '15360', '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2']          # plain sound: compressed sound comes in blocks that make every part a little longer


def alias_map(clips):
    """Stable 'Player A' style names for the hide-names option, one per Steam ID (or name when there is no ID)."""
    out = {}
    for c in clips:
        for k in [c['key'] or c['player']] + [k or n for k, n in hud.targets(c)]:
            if k not in out:
                n = len(out)
                out[k] = 'Player ' + (chr(65 + n) if n < 26 else str(n + 1))
    return out


def nameless(r, c, names):
    """One clip's entry in the list beside a video with hidden names. Only what is named here goes in: anything new stays out."""
    out = {k: r[k] for k in ('n', 'starts_at', 'seconds', 'source', 'speed', 'slow_part', 'flagged', 'overall_level', 'view', 'enemies_shown_through_walls', 'analyzer_version', 'replay') if k in r}
    if c['origin'] != 'own':
        them = [names[k or n] for k, n in hud.targets(c)]
        out.update(player=names[c['key'] or c['player']], target=', '.join(them), reasons=[hud.short(x['title']) for x in c['reasons']])
        if out.get('replay'):
            out['replay'] = dict(seconds=out['replay']['seconds'])
    return out


def _save(path, doc):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)


def atempo(speed):
    out = []
    while speed < 0.5:
        out.append('atempo=0.5')
        speed /= 0.5
    return ','.join(out + ['atempo=%g' % speed])


def _need(code, err, what):
    if code:
        raise RuntimeError('%s failed: %s' % (what, err.strip().splitlines()[-1][:300] if err.strip() else 'no detail'))


def replay_label(c):
    seen = c['replay_look'] if 'replay_look' in c else gameplay.looks()[1]
    return ('Replay, half speed' if gameplay.replay_kind(c) == 'wall' else 'Replay, quarter speed') + ('. Hidden players shown' if seen else ', close-up')


def marks(c, part):
    """(start, end) of the flagged stretch in seconds inside a recording, or None when it is not known."""
    if c['source'] != 'gameplay':
        return None
    if part == 'replay':
        a, _ = gameplay.replay_window(c)
        sp = gameplay.REPLAY_SPEED[gameplay.replay_kind(c)]
    else:
        a, sp = c['start'], 1.0
    x, y = (c['t0'], c['t1']) if c['t1'] - c['t0'] >= 400 else (c['t'] - 60, c['t'] + 160)
    return (x - a) / 1000.0 / sp, (y - a) / 1000.0 / sp


def late(path, p, seconds):
    """How long after its start time a recording really begins, in seconds. seconds: how long it should be. The engine films from the first
    moment it notices that the time has come: at least one picture later, more on a slow PC. It stops on time, so what is missing at the
    start is missing from the length. Checked with the real engine: a clip 9 pictures short of its length shows everything exactly 10
    pictures early."""
    if p['fps'] < 20:
        return 0.0
    n = media.pictures(path)
    missing = round(seconds * p['fps']) - n if n else 0
    return (1 + (missing if 0 < missing <= p['fps'] / 2 else 0)) / p['fps']


def shifted(mark, by):
    return (mark[0] - by, mark[1] - by) if mark else None


def plan(clips):
    """The parts of the video in order. Each is one recording with its trim, speed and length."""
    parts = []
    for i, c in enumerate(clips):
        p = media.probe(c['path'])
        if not p:
            raise RuntimeError('Clip %d cannot be read. Record it again.' % (i + 1))
        speed = float(c.get('speed') or 1)
        if speed not in SPEEDS:
            raise RuntimeError('Clip %d has an unsupported speed.' % (i + 1))
        a = max(0.0, float(c.get('trim_in') or 0))
        b = min(p['seconds'], float(c['trim_out'])) if c.get('trim_out') else p['seconds']
        if b - a < 0.3:
            raise RuntimeError('Clip %d is trimmed to almost nothing.' % (i + 1))
        slow = slow_part(c, a, b) if speed == 1 else None
        filmed = c['source'] == 'gameplay' and c.get('end')
        early = late(c['path'], p, (c['end'] - c['start']) / 1000.0) if filmed else 0.0
        parts.append(dict(c=c, i=i, part='main', path=c['path'], a=a, b=b, speed=speed, slow=slow, audio=p['audio'], mark=shifted(marks(c, 'main'), early), early=early,
                          picture=1 / p['fps'] if filmed and p['fps'] >= 20 else 0.0))
        if c.get('replay') and c.get('replay_path'):
            q = media.probe(c['replay_path'])
            if q:
                x, y = gameplay.replay_window(c)
                early = late(c['replay_path'], q, (y - x) / 1000.0 / gameplay.REPLAY_SPEED[gameplay.replay_kind(c)]) if c['source'] == 'gameplay' else 0.0
                parts.append(dict(c=c, i=i, part='replay', path=c['replay_path'], a=0.0, b=q['seconds'], speed=1.0, audio=False, early=early,
                                  mark=shifted(marks(c, 'replay'), early)))
        parts[-1]['last'] = True
    return parts


def slow_part(c, a, b):
    """(from, to, speed) of the stretch of a clip that plays slower, in seconds of the recording, or None."""
    try:
        s, e, v = float(c.get('slow_in') or 0), float(c.get('slow_out') or 0), float(c.get('slow_speed') or 1)
    except (TypeError, ValueError):
        return None
    s, e = max(a, s), min(b, e)
    return (s, e, v) if v in SPEEDS[1:] and e - s >= 0.1 else None


def pieces(p):
    """[(from, to, speed)] in seconds of the recording: how fast each stretch of a part plays. Without gaps, from its start to its end."""
    if p.get('ramp'):
        inner = p['ramp']
    elif p.get('slow'):
        inner = [(p['a'], p['slow'][0], 1.0), p['slow'], (p['slow'][1], p['b'], 1.0)]
    else:
        return [(p['a'], p['b'], p['speed'])]
    out = [(max(s, p['a']), min(e, p['b']), v) for s, e, v in inner]
    return [x for x in out if x[1] - x[0] > 1e-6] or [(p['a'], p['b'], 1.0)]


def when(p, x):
    """When a second of the recording is shown in the finished part."""
    t, ps = 0.0, pieces(p)
    for n, (s, e, v) in enumerate(ps):
        if x <= e or n == len(ps) - 1:
            return t + (x - s) / v
        t += (e - s) / v


LEAD, NEAR_BEAT = 0.8, 0.045      # seconds that stay before the first kill, and how close to a beat counts as on it


def kills(p):
    """When the kills of a best play are, in seconds of its recording, as far as they are inside the trim. The first picture the game records is
    already one picture past the start, so everything shows one picture early. In slow motion that is easy to see: 0.15 seconds at a tenth of the speed."""
    c = p['c']
    if p.get('part') != 'main' or c.get('origin') != 'play' or c.get('source') != 'gameplay':
        return []
    return [x for x in ((k - c['start']) / 1000.0 - p.get('early', 0.0) for k in c.get('kills') or [c['t']]) if p['a'] <= x <= p['b']]


def whole_frames(p):
    """The part ends exactly with a picture. Otherwise every clip would add a few milliseconds and the end of a long video be off the beat."""
    d = when(p, p['b'])
    p['b'] -= (d - math.floor(d * FPS + 0.02) / FPS) * pieces(p)[-1][2]


SPEEDS_OK = 0.45, 2.2            # nothing plays slower or faster than this to meet a beat
SYNC = ('montage', 'speed', 'punch', 'trim')  # ways to bring kills onto the beat: change the speed, the same with a slow moment on each kill, or only trim


WEAK = 0.4                          # a beat on which nothing is hit counts as much worse as a speed change of about a third


def ramp(p, ks, t, song, punch=False, strong=None):
    """Changes the speed between the kills of one clip so that every one of them lands on a beat, and begins and ends the clip on one.
    t: when the clip starts in the video. strong: how strong each beat is, 0 to 1; a strong one is preferred. Returns False, and leaves the clip as it is, when the song or the clip does not allow it."""
    after = lambda x: song[bisect.bisect_left(song, x):]
    weak = lambda b: WEAK * (1 - strong.get(b, 1.0)) if strong else 0.0
    many = after(t)[:200]
    if len(many) < 8:
        return False
    beat = sorted(y - x for x, y in zip(many, many[1:]))[len(many) // 2]
    groups = [ks[0]]
    for k in ks[1:]:                                          # two kills with one shot, or nearly: one beat for both
        if k - groups[-1] < 0.25:
            groups[-1] = k
        else:
            groups.append(k)
    first, last = groups[0], groups[-1]
    have = first - p['a']
    # the way to the first kill: at normal speed, about four beats long. Only a clip that starts late is slowed down for it
    room = [b for b in after(t + 0.55) if b - t <= max(have, 0.6 / SPEEDS_OK[1]) and b - t <= max(4.2 * beat, 1.9)]
    hit = min(room, key=lambda b: weak(b) + 0.05 * (room[-1] - b) / beat) if room else next(iter(after(t + 0.3)), None)
    if hit is None or not SPEEDS_OK[0] <= min(have, hit - t) / (hit - t) <= SPEEDS_OK[1]:
        return False
    out, at = [], hit
    if have >= hit - t:
        p['a'] = round((first - (hit - t)) * FPS) / FPS                       # a picture starts there, so nothing shifts
        out.append((p['a'], first, (first - p['a']) / (hit - t)))
    else:
        out.append((p['a'], first, have / (hit - t)))
    for x, y in zip(groups, groups[1:]):
        gap = y - x
        best = min((b for b in after(at + 0.2) if b - at < gap / SPEEDS_OK[0] + 0.5), key=lambda b: abs(math.log(gap / (b - at))) + weak(b) + (9 if not SPEEDS_OK[0] <= gap / (b - at) <= SPEEDS_OK[1] else 0), default=None)
        if best is None or not SPEEDS_OK[0] <= gap / (best - at) <= SPEEDS_OK[1]:
            return False
        out.append((x, y, gap / (best - at)))
        at = best
    tail = p['b'] - last
    ends = [b for b in after(at + 0.55) if b - at <= tail and b - at <= max(4.2 * beat, 1.9)]
    if ends:
        p['b'] = last + ends[-1] - at
    out.append((last, max(p['b'], last), 1.0))
    p['ramp'] = [q for x in out for q in (soften(x, x[0] != out[0][0], x[1] != out[-1][1]) if punch else [x])]
    return True


PUNCH = dict(before=0.10, after=0.18, speed=0.5)


def soften(x, starts, ends):
    """One stretch with a slow moment right after the kill it starts with and right before the one it ends with. It takes as long as before,
    so the rest of it is quicker. A stretch that is too short for that stays as it is."""
    s, e, v = x
    a, b, q = PUNCH['after'] if starts else 0.0, PUNCH['before'] if ends else 0.0, PUNCH['speed'] * min(v, 1.0)
    left, time_ = e - s - a - b, (e - s) / v - (a + b) / q
    if left <= 0.05 or time_ <= 0.02 or not left / time_ <= SPEEDS_OK[1]:
        return [x]
    return [y for y in ((s, s + a, q), (s + a, e - b, left / time_), (e - b, e, q)) if y[1] - y[0] > 1e-6]


def on_beat(parts, beat_times, offset, start=INTRO, how='trim', strength=None):
    """Moves kills and cuts onto beats of the song, by leaving out a little before the first kill and after the last one, never of the
    moment itself. With several kills in one clip, as many as possible land on a beat, above all the last one. how: see SYNC. A clip whose speed was chosen by
    hand keeps it. Returns (cuts on a beat, kills on a beat, kills)."""
    song = [x - offset for x in beat_times]
    strong = dict(zip(song, strength)) if strength else None
    t, cuts, hits, of = start, 0, 0, 0
    miss = lambda x: abs(song[min(range(*_around(song, x)), key=lambda i: abs(song[i] - x))] - x)
    for p in parts:
        ks = kills(p)
        if song and ks and how in ('speed', 'punch') and p['speed'] == 1 and not p.get('slow') and p.get('last') and ramp(p, ks, t, song, how == 'punch', strong):
            cuts += int(miss(t + when(p, p['b'])) <= NEAR_BEAT)
            whole_frames(p)
            of, hits = of + len(ks), hits + sum(1 for k in ks if miss(t + when(p, k)) <= NEAR_BEAT)
            t += when(p, p['b'])
            continue
        if song and ks:
            a, best = p['a'], None
            for n in range(int(max(0.0, min(1.0, ks[0] - a - LEAD)) * FPS) + 1):
                p['a'] = a + n / FPS
                score = sum((1.5 if k == ks[-1] else 1) * math.exp(-(miss(t + when(p, k)) / 0.035) ** 2) for k in ks) - 0.03 * n / FPS
                if best is None or score > best[0]:
                    best = score, p['a']
            p['a'] = best[1]
        d = when(p, p['b'])
        prev = [x for x in song if x <= t + d + 0.01]
        if p.get('last') and prev:
            cut = max(0.0, t + d - prev[-1])
            safe = p['b'] - (max(p['mark'][1], *ks, 0) + 0.35 if p['mark'] else p['b'] - 0.6)
            if p.get('slow'):
                safe = min(safe, p['b'] - p['slow'][1])          # the slow stretch stays whole
            if 0 <= cut <= min(0.9, max(0, safe / p['speed'])) and d - cut >= 0.8:
                p['b'] -= cut * p['speed']
                cuts += 1
        whole_frames(p)
        if song:
            of, hits = of + len(ks), hits + sum(1 for k in ks if miss(t + when(p, k)) <= NEAR_BEAT)
        t += when(p, p['b'])
    return cuts, hits, of


def put(parts, found, acc, offset, start=INTRO, zones=(), again=0.0, need=0.0, brief=False):
    """The montage way: like on_beat, and the parts may come back in another order. zones: where the song drops out and comes back.
    brief: the slow part is a short one, see montage.shorter."""
    song = montage.Song(found, offset, again, need)
    done = lambda p: (whole_frames(p), when(p, p['b']))[1]

    def other(group, t):
        on_beat(group, song.t, 0.0, start=t, how='speed', strength=song.w)
        return sum(when(p, p['b']) for p in group)
    acc = acc if len(acc) > len(found) / 6 else [(x, max(0.5, w), 0.5) for x, w in found]          # a song in which nothing is really hit
    acc = [(x + again * k - offset, s, b) for k in range(int(need / again) + 1 if again else 1) for x, s, b in acc]
    parts = montage.arrange(parts, song, acc, start, sorted(zones), done, other, montage.BRIEF if brief else montage.WAIT)
    t, cuts, hits, of = start, 0, 0, 0
    every = sorted(song.t + [x for x, _, _ in acc])
    miss = lambda x: min(abs(every[i] - x) for i in range(*_around(every, x))) if every else 9
    for n, p in enumerate(parts):
        ks = kills(p)
        of, hits = of + len(ks), hits + sum(1 for k in ks if miss(t + when(p, k)) <= NEAR_BEAT)
        t += when(p, p['b'])
        cuts += int(miss(t) <= NEAR_BEAT)
    return parts, cuts, hits, of


def _around(song, x):
    """The two places in a sorted list between which x lies."""
    i = bisect.bisect_left(song, x)
    return max(0, i - 1), min(len(song), i + 1)


RATE, WIN = 48000, 1920             # 40 ms pieces of sound


def stretch(x, at, size):
    """Sound at a changing speed without changing its pitch: overlapping pieces of 40 ms, each taken from where the picture is at that moment,
    moved by up to 8 ms so that the waves fit together. x: samples by channels. at(second of the result) gives the second of x."""
    import numpy as np
    hop, reach = WIN // 2, 384
    fade = np.hanning(WIN + 1)[:-1, None].astype(np.float32)
    pad = WIN + reach
    y, out, last = np.pad(x, ((pad, pad + WIN), (0, 0))), np.zeros((size + 2 * WIN, x.shape[1]), np.float32), None
    mono = y.mean(1)
    for k in range(size // hop + 2):
        want = int(round(at(k * hop / RATE) * RATE)) - hop + pad
        want = min(max(want, reach), len(y) - WIN - reach - 1)
        if last is not None and abs(want - last - hop) > 2:             # not simply going on: look for the place that fits what came before
            goal, seek = mono[last + hop:last + hop + hop], mono[want - reach:want + reach + hop]
            if len(goal) == hop and float(np.abs(goal).max()) > 1e-3:
                n = 4096
                match = np.fft.irfft(np.fft.rfft(seek, n) * np.conj(np.fft.rfft(goal, n)), n)[:2 * reach + 1]
                e = np.cumsum(np.concatenate([[0], seek.astype(np.float64) ** 2]))
                want += int(np.argmax(match / np.sqrt(e[hop:hop + 2 * reach + 1] - e[:2 * reach + 1] + 1e-3))) - reach
        elif last is not None:
            want = last + hop
        last = want
        out[k * hop:k * hop + WIN] += y[want:want + WIN] * fade
    return out[hop:hop + size]


def follow(p, wav):
    """The game's sound of one part, at the speeds its picture plays."""
    import wave
    import numpy as np
    raw = subprocess.run([media.ffmpeg(), '-hide_banner', '-nostdin', '-v', 'error', '-ss', '%.5f' % p['a'], '-t', '%.5f' % (p['b'] - p['a']), '-i', p['path'], '-vn', '-ac', '2', '-ar', str(RATE),
                          '-f', 'f32le', '-'], capture_output=True, timeout=300, creationflags=media.NO_WINDOW).stdout
    x = np.frombuffer(raw[:len(raw) // 8 * 8], '<f4').reshape(-1, 2)
    play = pieces(p)
    starts, froms = [when(p, s) for s, _, _ in play], [(s - p['a'], v) for s, _, v in play]

    def at(t):
        n = max(0, bisect.bisect_right(starts, t) - 1)
        return froms[n][0] + (t - starts[n]) * froms[n][1]
    y = stretch(x, at, int(round(when(p, p['b']) * RATE))) if len(x) > WIN else np.zeros((int(round(when(p, p['b']) * RATE)), 2))
    with wave.open(wav, 'wb') as w:
        w.setparams((2, 2, RATE, 0, 'NONE', ''))
        w.writeframes((np.clip(y, -1, 1) * 32767).astype('<i2').tobytes())


SMOOTH = 0.42                       # slower than this, pictures in between are worked out from their neighbors


def lined_up(p):
    """(where to start reading a recording, when its first picture then is, counted from the start of the part): the picture on screen at that
    moment, not the next one. Otherwise everything would show up to one picture early, which slow motion turns into a tenth of a second."""
    if not p.get('picture'):
        return max(0.0, p['a'] - 0.004), 0.0
    first = math.floor(p['a'] / p['picture'] + 0.01) * p['picture']
    return max(0.0, first - 0.004), first - p['a']


def smooth(p, out):
    """The stretch of a recording that a part shows, with 240 pictures a second where it plays very slowly. Returns the file, or None when it is
    not needed or did not work, and then the recording is used as it is."""
    limit = SMOOTH * min(1.0, 60 * (p.get('picture') or 1 / 60))         # a recording with 120 pictures a second can go twice as slow
    slow = [(x, y) for x, y, v in pieces(p) if v < limit]
    if not slow or sum((y - x) / v for x, y, v in pieces(p) if v < limit) < 0.4:
        return None
    end = min([slow[-1][1]] + [k - 0.02 for k in kills(p) if slow[0][0] < k <= slow[-1][1] + 0.05])      # a shot comes at once, never gradually
    s, e, d = slow[0][0] - p['a'], end - p['a'], p['b'] - p['a']
    if e - s < 0.05:
        return None
    seek, first = lined_up(p)
    # both are the whole time of the part, so nothing can shift: the pictures as they are, and on top of them, in the slow stretch, the ones in between
    line = ("[0:v]setpts=PTS-STARTPTS+(%.5f)/TB,split[x][y];[x]fps=240:start_time=0[x1];[y]trim=%.4f:%.4f,minterpolate=fps=240:mi_mode=mci:mc_mode=obmc:me=epzs:vsbmc=0[y1];"
            "[x1][y1]overlay=eof_action=pass:enable='between(t,%.4f,%.4f)'[o]" % (first, s - 0.05, e + 0.05, s, e))
    code, _ = media.run(['-y', '-ss', '%.4f' % seek, '-t', '%.3f' % (d + 0.12), '-i', p['path'], '-an', '-filter_complex', line, '-map', '[o]', '-t', '%.3f' % (d + 0.05), '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '12',
                         '-pix_fmt', 'yuv420p', out], 1200)
    q = None if code else media.probe(out)
    return out if q and abs(q['seconds'] - d) < 0.25 else None


def tall(clips, opts):
    return opts.get('shape') == 'tall' and all(c['origin'] == 'play' for c in clips)        # evidence is never cut off at the sides


def segment(p, tmp, n, total, names, opts):
    """One finished part: full screen, with the explanation on top."""
    up = opts.get('tall')
    c, dur, play = p['c'], when(p, p['b']), pieces(p)
    out = os.path.join(tmp, 'seg%03d.mov' % n)
    f = lambda k: os.path.join(tmp, 's%03d_%s.png' % (n, k))
    c['replay_label'] = replay_label(c) if c['origin'] != 'own' else ''
    fine = smooth(p, os.path.join(tmp, 'fine%03d.mp4' % n)) if p.get('marks') else None
    seek, first = lined_up(p) if len(play) > 1 and not fine else (max(0.0, p['a'] - 0.004), 0.0)
    args = ['-y'] + (['-t', '%.3f' % (p['b'] - p['a']), '-i', fine] if fine else ['-ss', '%.4f' % seek, '-t', '%.3f' % (p['b'] - p['a'] - first), '-i', p['path']])
    v = '[0:v]setpts=(PTS-STARTPTS)/%g,' % p['speed']
    if len(play) > 1:                                         # every stretch at its own speed
        line = '%.5f+(T-%.5f)/%.5f' % (when(p, play[-1][0]), play[-1][0] - p['a'], play[-1][2])
        for x, y, z in reversed(play[:-1]):
            line = 'if(lt(T,%.5f),%.5f+(T-%.5f)/%.5f,%s)' % (y - p['a'], when(p, x), x - p['a'], z, line)
        v = "[0:v]setpts=PTS-STARTPTS+(%.5f)/TB,setpts='(%s)/TB'," % (first, line)
    elif play[0][2] != p['speed']:
        v = '[0:v]setpts=(PTS-STARTPTS)/%g,' % play[0][2]
    close = p['part'] == 'replay'
    if close:
        v += 'crop=iw/%g:ih/%g,' % ((gameplay.REPLAY_ZOOM[gameplay.replay_kind(c)],) * 2)
    v += ('scale=%d:%d:force_original_aspect_ratio=decrease:flags=lanczos,pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=%d:start_time=0,tpad=stop=%d:stop_mode=clone'
          % (W, H, W, H, *((4 * FPS, 16) if p.get('marks') else (FPS, 4))))
    if p.get('marks'):
        v += ',' + montage.effects(p, FPS, not up)
    if up:
        v += ',crop=%d:%d,scale=%d:%d:flags=lanczos,setsar=1' % (round(H * TALL[0] / TALL[1] / 2) * 2, H, *TALL)
    if p['part'] == 'main' and not p.get('marks'):
        v += ',fade=t=in:d=0.18'
    if p.get('marks'):
        v += ',fade=t=out:st=%.3f:d=0.12' % max(0, dur - 0.12) if p.get('end') else ''
    elif p.get('last'):
        v += ',fade=t=out:st=%.3f:d=0.18' % max(0, dur - 0.18)
    if (c.get('drawn') or c.get('fired') and c.get('origin') != 'play') and opts.get('explain', True) and not p.get('marks') and not up and c['source'] == 'gameplay':
        base, sp = (gameplay.replay_window(c)[0], gameplay.REPLAY_SPEED[gameplay.replay_kind(c)]) if close else (c['start'], 1.0)

        def at(t):
            x = (t - base) / 1000.0 / sp - p.get('early', 0.0)      # seconds in the recording
            return when(p, x) if p['a'] - 0.03 <= x <= p['b'] else None
        ass = os.path.join(tmp, 's%03d_shots.ass' % n)
        if hud.shots(c.get('drawn') or [], at, gameplay.REPLAY_ZOOM[gameplay.replay_kind(c)] if close else 1.0, ass, c.get('fired')):
            v += ',ass=' + re.sub(r"([\\'\[\],;])", r'\\\1', re.sub(r"([\\':])", r'\\\1', ass.replace('\\', '/')))
    v += '[b0]'
    k, last = 1, 'b0'

    def lay(png, x, y, extra='', enable=''):
        nonlocal k, last, v
        args.extend(['-loop', '1', '-framerate', str(FPS), '-t', '%.3f' % dur, '-i', png])
        src = '%d:v' % k
        if extra:
            v += ';[%s]%s[o%d]' % (src, extra, k)
            src = 'o%d' % k
        v += ';[%s][%s]overlay=x=%s:y=%s:format=auto%s[b%d]' % (last, src, x, y, ":enable='%s'" % enable if enable else '', k)
        last, k = 'b%d' % k, k + 1

    explain = opts.get('explain', True)
    note = (c.get('note') or '').strip()
    if p.get('marks'):                                        # a montage has no room for reading: only who it is, and what
        if explain and c.get('player'):
            hud.tag(names[c['key'] or c['player']] if names else c['player'], note or c['title'], f('tag'), TALL if up else (W, H))
            lay(f('tag'), 0, 0, 'format=rgba,fade=t=in:d=0.12:alpha=1')
    elif explain and (c['origin'] != 'own' or note):
        x, y, _, ph = hud.panel(c, f('panel'), p['i'] + 1, total, p['part'], names, note)
        lay(f('panel'), 60 if up else x, 90 if up else y, 'format=rgba,fade=t=in:d=0.25:alpha=1')
        if p['mark'] and c['origin'] != 'play':        # nothing to point at in a best play
            a, b = (when(p, x) for x in p['mark'])
            if b > 0 and a < dur:
                bw = hud.timebar(dur, a, b, f('bar'))
                hud.knob(f('knob'))
                lay(f('bar'), x, y + ph + 16, 'format=rgba')
                lay(f('knob'), "'%d+%d*t/%.3f'" % (x - 7, bw, dur), y + ph + 10, 'format=rgba')
                mx, my = hud.marker(c, f('mark'), 1.0 if not close else 1.5 if gameplay.replay_kind(c) == 'aim' else 1.3)
                s, e = max(0, a - 0.05), min(dur, max(b, a + 0.9) + 0.25)
                lay(f('mark'), mx, my, 'format=rgba,fade=t=in:st=%.3f:d=0.12:alpha=1,fade=t=out:st=%.3f:d=0.2:alpha=1' % (s, max(s, e - 0.2)),
                    'between(t,%.3f,%.3f)' % (s, e))
    if opts.get('steam', True) and not names and not p.get('marks') and not up:
        s = hud.steam_strip(c, f('steam'))
        if s:
            lay(f('steam'), s[0], s[1], 'format=rgba')
    if p.get('title'):
        s = p['marks'][0][0]
        lay(p['title'], 0, 0, 'format=rgba,fade=t=out:st=%.3f:d=0.25:alpha=1' % max(0, dur - 0.25), 'gte(t,%.3f)' % s)
    vol = min(1.0, max(0.0, float(opts.get('game_volume', 0.7))))
    if p['audio'] and vol > 0:
        short = 0.02 if p.get('marks') else 0.12
        end = 'volume=%.3f%s,apad,afade=t=in:d=%.2f,afade=t=out:st=%.3f:d=%.2f[a]' % (vol, ",volume='%s':eval=frame" % montage.loud(p) if p.get('marks') else '', short / 2, max(0, dur - short), short)
        if len(play) > 1:
            wav = os.path.join(tmp, 'snd%03d.wav' % n)
            follow(p, wav)
            args += ['-i', wav]
            v += ';[%d:a]%s' % (k, end)
        else:
            v += ';[0:a]asetpts=PTS-STARTPTS,%s,%s' % (atempo(play[0][2]), end)
        amap = '[a]'
    else:
        args += ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo']
        amap = '%d:a' % k
    code, err = media.run(args + ['-filter_complex', v, '-map', '[%s]' % last, '-map', amap, '-t', '%.5f' % dur, '-frames:v', str(max(1, round(dur * FPS)))] + opts['encoder'] + SAME + [out], 1800)
    if media.on_card(opts['encoder']) and (code or not media.probe(out)):
        raise media.CardTrouble()
    _need(code, err, 'Clip %d' % (p['i'] + 1))
    return out, dur


def together(parts, free, card=False, threads=None):
    """How many clips are made at the same time. Much of the work on one clip cannot be split, so a processor with many cores would mostly wait.
    They share the threads the app may use, so the PC gets no hotter than that setting allows. Older graphics cards only take 3 videos at once."""
    threads = threads or media.THREADS or os.cpu_count() or 2
    return max(1, min(parts, 3 if card else 4, threads // 2, int((free - 1.5) / 1.5) if free else 2))


def side_by_side(parts, n, make, look):
    """The results of make(number, part) in order, while up to n of them are being worked on. look(how many are done) is called twice a second;
    when it or one of the parts raises an error, everything stops at once."""
    halt = threading.Event()

    def one(i, p):
        media.SHARE.halt = halt
        media.SHARE.threads = max(1, (media.THREADS or os.cpu_count() or 2) // n) if n > 1 else 0
        return make(i, p)
    with concurrent.futures.ThreadPoolExecutor(n) as pool:
        jobs = [pool.submit(one, i, p) for i, p in enumerate(parts)]
        try:
            while any(not j.done() for j in jobs):
                look(sum(j.done() for j in jobs))
                concurrent.futures.wait(jobs, 0.5, concurrent.futures.FIRST_EXCEPTION)
                bad = next((j for j in jobs if j.done() and j.exception()), None)
                if bad:
                    raise bad.exception()
            return [j.result() for j in jobs]
        finally:
            halt.set()
            for j in jobs:
                j.cancel()


def build(clips, title, out_path, music=None, opts=None, progress=lambda f, s: None):
    """One video. All of its parts have to come from the same encoder, so when the graphics card fails, it starts over on the processor."""
    try:
        return _build(clips, title, out_path, music, dict(opts or {}, encoder=media.video(19)), progress)
    except media.CardTrouble:
        media.give_up_card()
        progress(0.02, 'The graphics card did not manage, so the processor makes this one')
        return _build(clips, title, out_path, music, dict(opts or {}, encoder=media.video(19)), progress)


def layout(clips, music, opts):
    """Which part comes when, before anything is made: the video uses it, and so does the picture of clips and song in the editor, so both always say the same."""
    import beats
    fast, laid, intro = False, None, 0.0 if opts.get('lone') else INTRO
    parts, gain, times, power, offset = plan(clips), 0.0, [], [], max(0.0, float(opts.get('music_start') or 0))
    if music:
        lv = beats.level(music)
        fast = opts.get('on_beat', True) and (opts.get('sync') or 'montage') in ('montage', 'brief') and any(c['origin'] == 'play' for c in clips)
        found = beats.hits(music) if opts.get('on_beat', True) else []
        fast = fast and len(found) > 16
        intro = 0.0 if fast or opts.get('lone') else INTRO                          # a montage starts with action, and the title comes with its first kill
        gain = max(-14.0, min(14.0, (-17.0 if fast else -19.0) - lv)) if lv is not None else 0.0
        if opts.get('on_beat', True):
            n = beats.seconds(music)
            need = offset + intro + sum(when(p, p['b']) for p in parts)
            again = range(int(need / n) + 1 if n else 1)
            times, power = [x + n * k for k in again for x, _ in found], [w for _ in again for _, w in found]          # a short song starts again from its beginning
            if fast:
                found = beats.grid(found)
                zones = beats.pauses(music, found)
                brief = opts.get('sync') == 'brief'
                if brief:
                    zones = montage.shorter(found, zones)
                if not offset:                                                      # no start chosen: the best stretch of the song for this many clips
                    offset, zones = montage.opening(found, zones, beats.drop(music, found, 1.5 * len(clips)), len(clips), intro, 0.45 if brief else 0.3)
                laid = put(parts, found, beats.accents(music), offset, intro, zones, n, need + offset, brief)
                parts[:], cuts, hits, of = laid
                for k, p in enumerate(parts):
                    p['i'], p['end'] = sum(1 for q in parts[:k + 1] if q['part'] == 'main') - 1, k == len(parts) - 1
    if not laid:
        cuts, hits, of = on_beat(parts, times, offset, how=opts.get('sync') if opts.get('sync') in SYNC[1:] else 'speed' if any(c['origin'] == 'play' for c in clips) else 'trim', strength=power)
    return dict(parts=parts, fast=fast, intro=intro, offset=offset, gain=gain, cuts=cuts, hits=hits, of=of)


def bars(clips, music, opts):
    """The same for the picture in the editor: when every part begins, how long it is and when its kills are, in seconds of the video."""
    import beats
    lay = layout(clips, music, dict(opts, tall=False))
    t, out = lay['intro'], []
    for p in lay['parts']:
        d = when(p, p['b'])
        out.append(dict(id=p['c']['id'], part=p['part'], at=round(t, 3), len=round(d, 3), kills=[round(t + when(p, k), 3) for k in kills(p)]))
        t += d
    return dict(parts=out, intro=lay['intro'], total=round(t, 3), offset=round(lay['offset'], 3), montage=bool(lay['fast']), hits=lay['hits'], of=lay['of'], song=round(beats.seconds(music), 3) if music else 0, wave=beats.wave(music) if music else [])


def _build(clips, title, out_path, music, opts, progress):
    """clips: moments with path, source, trim_in, trim_out, speed, replay, replay_path, note. Returns the record saved beside it."""
    if not clips:
        raise RuntimeError('No clips are selected.')
    for i, c in enumerate(clips):
        if c['source'] not in SOURCES:
            raise RuntimeError('Clip %d is not real gameplay yet. Record it first.' % (i + 1))
    size = SIZES.get(opts.get('size') or 'full')
    names = alias_map(clips) if opts.get('hide_names') else None
    opts = dict(opts, tall=tall(clips, opts))
    tmp = tempfile.mkdtemp(prefix='qlcs_')
    try:
        title = '' if opts.get('lone') else title                                   # lone: one clip as it is, without an opening card
        if music:
            progress(0.02, 'Listening to the song')
        lay = layout(clips, music, opts)
        parts, fast, intro, offset, music_gain, cuts, hits, of = (lay[k] for k in ('parts', 'fast', 'intro', 'offset', 'gain', 'cuts', 'hits', 'of'))
        first = None
        if intro:
            hud.card(title or ('Best plays' if any(c['origin'] == 'play' for c in clips) else 'Moments for review'), clips, os.path.join(tmp, 'card.png'))
            first = os.path.join(tmp, 'seg_card.mov')
            code, err = media.run(['-y', '-loop', '1', '-framerate', str(FPS), '-i', os.path.join(tmp, 'card.png'), '-f', 'lavfi', '-i',
                                   'anullsrc=r=48000:cl=stereo', '-t', str(INTRO), '-vf', ('scale=%d:-2,pad=%d:%d:0:(oh-ih)/2:color=0x0c0c0e,' % (TALL[0], *TALL) if opts['tall'] else '') + 'fade=t=in:d=%g,fade=t=out:st=%g:d=0.3' % (0.4, intro - 0.3),
                                   '-map', '0:v', '-map', '1:a'] + opts['encoder'] + SAME + [first])
            if media.on_card(opts['encoder']) and (code or not media.probe(first)):
                raise media.CardTrouble()
            _need(code, err, 'The opening card')
        elif title:
            one = next((p for p in parts if p.get('marks')), None)
            if one:                                          # none when every kill was trimmed away
                hud.headline(title, os.path.join(tmp, 'title.png'), TALL if opts['tall'] else (W, H))
                one['title'] = os.path.join(tmp, 'title.png')
        segs, total, rec = [first] if first else [], intro, []
        made = side_by_side(parts, opts.get('together') or together(len(parts), opts.get('free') or 0, media.on_card(opts['encoder'])), lambda n, p: segment(p, tmp, n, len(clips), names, opts),
                            lambda done: progress(0.05 + 0.7 * done / len(parts), 'Building clip %d of %d' % (min(done, len(parts) - 1) * len(clips) // len(parts) + 1, len(clips))))
        for (out, dur), p in zip(made, parts):
            c = p['c']
            if p['part'] == 'main':
                r = dict(n=p['i'] + 1, starts_at=round(total, 2), seconds=round(dur, 2), source=SOURCES[c['source']], speed=p['speed'], slow_part=dict(starts_at=round(total + when(p, p['slow'][0]), 2), ends_at=round(total + when(p, p['slow'][1]), 2), speed=p['slow'][2]) if p.get('slow') else None,
                         synced=[dict(from_=round(x, 3), to=round(y, 3), speed=round(z, 3)) for x, y, z in play_] if (play_ := p.get('ramp') and pieces(p)) else None)
                if c['origin'] == 'own':
                    r.update(file=c['file'])
                else:
                    r.update(player=c['player'], steam_id=c['steam'], steam_profile=c.get('steam_name') or '', steam_page='https://' + steam.address(c['steam']) if steam.address(c['steam']) else '', also_played_as=c.get('aka') or [], overall_level=c['level'], target=c['target'],
                             flagged=c['origin'] not in ('extra', 'play'), reasons=[x['title'] + ': ' + x['why'] for x in c['reasons']],
                             could_explain=c['explained'], stands_out=c['unexplained'], habits=c['pattern'], cautions=c['cautions'],
                             your_call=c.get('verdict') or '', demo=c['file'], demo_sha1=c['sha1'], server_time_ms=c['t'],
                             demo_clock=c['demo_clock'], view='follows the player' if c['follow'] else 'recorded view',
                             enemies_shown_through_walls=bool(c.get('look')), shown_from_ms=c['start'] + int(1000 * p['a']) if c['source'] == 'gameplay' else None, analyzer_version=c['version'])
                rec.append(r)
            else:
                rec[-1]['replay'] = dict(seconds=round(dur, 2), label=c['replay_label'])
            segs.append(out)
            total += dur
        lst = os.path.join(tmp, 'list.txt')
        with open(lst, 'w', encoding='utf-8') as f:
            f.writelines("file '%s'\n" % s.replace('\\', '/').replace("'", "'\\''") for s in segs)
        progress(0.78, 'Joining the clips')
        joined, final = os.path.join(tmp, 'joined.mov'), os.path.join(tmp, 'final.mp4')
        code, err = media.run(['-y', '-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy', joined])
        _need(code, err, 'Joining')
        progress(0.84, 'Adding the music' if music else 'Finishing')
        sound = os.path.join(tmp, 'sound.wav')                  # mixed on its own first: doing it while encoding can stall ffmpeg
        cut = 'atrim=0:%.3f,asetpts=PTS-STARTPTS' % total
        if music:
            v = min(1.0, max(0.0, float(opts.get('music_volume', 0.5))))
            fade = min(0.9 if fast else 3.0, total / 4)
            song = os.path.join(tmp, 'song.wav')
            booms = [p['at'] + x for p in parts for x, k in p.get('marks') or [] if k == 'boom']
            hush = ''.join(",volume='1-0.8*between(t,%.3f,%.3f)':eval=frame" % (b - 0.13, b - 0.012) for b in booms)      # a moment of silence before the biggest hit
            code, err = media.run(['-y', '-stream_loop', '-1', '-ss', '%.4f' % offset, '-i', music, '-vn', '-t', '%.3f' % total, '-af',
                                   'aresample=48000,aformat=channel_layouts=stereo,volume=%.2fdB,volume=%.3f,asetnsamples=128%s,afade=t=in:d=%.2f,afade=t=out:st=%.2f:d=%.2f'
                                   % (music_gain, v * 1.6, hush, 0.08 if fast else 0.6, total - fade, fade), song])
            _need(code, err, 'Adding the music')
            extra = []
            if fast:
                extra = ['-i', os.path.join(tmp, 'sounds.wav')]
                montage.sounds(parts, total, extra[1])
            code, err = media.run(['-y', '-i', joined, '-i', song] + extra + ['-filter_complex',
                                   '[0:a]%s,apad=whole_dur=%.3f,asplit[g][k];[1:a]apad=whole_dur=%.3f[m];[m][k]sidechaincompress=threshold=%s:attack=15:release=%s[d];'
                                   '%s:duration=first:normalize=0,alimiter=limit=0.89:level=0,%s[a]' % (cut, total, total, *(('0.3:ratio=1.5', '120') if fast else ('0.09:ratio=3', '350')), '[2:a]aformat=channel_layouts=stereo:sample_rates=48000,apad=whole_dur=%.3f[x];[g][d][x]amix=inputs=3' % total if fast else '[g][d]amix=inputs=2', cut),
                                   '-map', '[a]', sound])
        else:
            code, err = media.run(['-y', '-i', joined, '-vn', '-af', cut, sound])
        _need(code, err, 'Adding the music' if music else 'Finishing')
        if size:
            abr = 96 if size < 12 else 128
            vbr = int(size * 8 * 1000 * 0.965 / total - abr)
            if vbr < 250:
                raise RuntimeError('This video is too long for that size. Use fewer clips or best quality.')
            h = 1080 if vbr > 9000 else 720 if vbr > 1500 else 540 if vbr > 800 else 432
            enc = ['-vf', 'scale=-2:%d,fps=%d' % (h * 16 // 9 if opts['tall'] else h, 60 if vbr > 2500 else 30), '-c:v', 'libx264', '-preset', 'fast', '-b:v', '%dk' % vbr,
                   '-pix_fmt', 'yuv420p', '-passlogfile', os.path.join(tmp, 'pass')]
            code, err = media.run(['-y', '-i', joined] + ['-an'] + enc + ['-pass', '1', '-f', 'null', '-'], 3600)
            _need(code, err, 'Shrinking')
            progress(0.92, 'Fitting the size')
            small, goal = os.path.join(tmp, 'small.mp4'), vbr * total * 125
            for _ in range(3):                                  # very short or busy videos can overshoot: aim lower and repeat
                code, err = media.run(['-y', '-i', joined, '-an'] + enc + ['-pass', '2', small], 3600)
                _need(code, err, 'Fitting the size')
                got = os.path.getsize(small)
                if got <= goal * 1.02:
                    break
                vbr = int(vbr * goal / got * 0.97)
                enc[enc.index('-b:v') + 1] = '%dk' % vbr
            joined = small
        track = os.path.join(tmp, 'sound.m4a')                  # one stream per job, then a plain copy: the safest order
        code, err = media.run(['-y', '-i', sound, '-c:a', 'aac', '-b:a', '%dk' % (abr if size else 192), track], 1800)
        _need(code, err, 'Finishing')
        code, err = media.run(['-y', '-i', joined, '-i', track, '-map', '0:v', '-map', '1:a', '-c', 'copy', '-movflags', '+faststart', final], 1800)
        _need(code, err, 'Finishing')
        progress(0.97, 'Checking the finished video')
        q = media.probe(final)
        if not q or not q['audio'] or abs(q['seconds'] - total) > 0.25 + 0.05 * len(segs) or not media.whole(final):
            if media.on_card(opts['encoder']):
                raise media.CardTrouble()
            raise RuntimeError('The finished video failed its check (%s s, expected %.1f s, or it does not play to the end).' % (q and q['seconds'], total))
        if size and os.path.getsize(final) > size * 1.04e6:
            raise RuntimeError('The video came out larger than the limit. Use fewer clips.')
        part = out_path + '.part'
        shutil.copyfile(final, part)
        os.replace(part, out_path)
        doc = dict(video=os.path.basename(out_path), made=time.strftime('%Y-%m-%d %H:%M:%S'), seconds=round(total, 2),
                   names_hidden=bool(names), music=('A song' if names else os.path.basename(music)) if music else None, cuts_on_beat=cuts, kills_on_beat=hits if of else None, kills=of or None, made_with=opts['encoder'][1],
                   notice='Moments come from automatic statistics. They are reasons to review, not proof of cheating.', clips=rec)
        beside = os.path.splitext(out_path)[0] + '_clip_list.json'
        if names:                                              # the list beside the video may be shared with it, so the real one is kept apart
            if opts.get('private'):
                os.makedirs(opts['private'], exist_ok=True)
                _save(os.path.join(opts['private'], os.path.basename(beside)), doc)
            doc = dict(doc, clips=[nameless(r, c, names) for r, c in zip(rec, [p['c'] for p in parts if p['part'] == 'main'])])
        _save(beside, doc)
        progress(1.0, 'Done')
        return doc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
