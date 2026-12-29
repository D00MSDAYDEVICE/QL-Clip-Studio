"""Finds the beat of a song, so cuts between clips can land on it. Plain numpy, nothing leaves the PC."""
import functools
import os
import re
import subprocess

import numpy as np

import media

SR, HOP = 11025, 128
ONSET = 0.006               # between the start of a drum hit and the moment rises() finds, measured with clicks


def once(f):
    """Keeps what was found out about the last songs, as long as the file is the same: the song bar asks again after every change of a clip."""
    kept = functools.lru_cache(4)(lambda path, changed, size, *a: f(path, *a))

    @functools.wraps(f)
    def ask(path, *a):
        s = os.stat(path)
        return kept(path, s.st_mtime_ns, s.st_size, *a)
    return ask


@once
def load(path, seconds=600):
    p = subprocess.run([media.ffmpeg(), '-hide_banner', '-nostdin', '-v', 'error', '-i', path, '-vn', '-ac', '1', '-ar', str(SR), '-t',
                        str(seconds), '-f', 's16le', '-'], capture_output=True, timeout=180, creationflags=media.NO_WINDOW)
    x = np.frombuffer(p.stdout, np.int16).astype(np.float32) / 32768
    x.flags.writeable = False
    return x


def wave(path, n=1200):
    """How loud the song is in n pieces of the same length, 0 to 99, for the picture of it. Only the first ten minutes are looked at."""
    x = np.abs(load(path))
    if len(x) < n:
        return []
    k = len(x) // n
    y = np.sqrt((x[:k * n].reshape(n, k) ** 2).mean(1))
    return [int(v) for v in np.minimum(99, 99 * y / max(1e-6, float(np.percentile(y, 98))))]


def grid(found):
    """Beats for quick cuts: when they are more than half a second apart, one is added in between, as a weak one."""
    gaps = sorted(b[0] - a[0] for a, b in zip(found, found[1:]))
    if not gaps or gaps[len(gaps) // 2] <= 0.5:
        return found
    out = []
    for a, b in zip(found, found[1:]):
        out += [a, ((a[0] + b[0]) / 2, 0.45)]
    return out + found[-1:]


@once
def accents(path):
    """Everything that is clearly hit in the song, on the beat or not: [(time, strength 0 to 1, how much of it is bass 0 to 1)]."""
    x = load(path)
    r, t = rises(x)
    if not len(r):
        return []
    deep, _ = rises(np.convolve(x, np.ones(72) / 72, 'same'))
    usual, out = float(np.median(r[r > 0])) if (r > 0).any() else 0.0, []
    for j in range(1, len(r) - 1):
        if r[j] > 1.7 * usual and r[j] >= r[max(0, j - 34):j + 35].max():         # the loudest within a tenth of a second
            out.append([float(t[j]) + ONSET, float(r[j]), float(deep[max(0, j - 8):j + 9].max())])
    tops = np.array([o[1] for o in out])
    lows = np.array([o[2] for o in out])
    keep = []
    for i, (a, b, c) in enumerate(out):
        near = slice(max(0, i - 10), i + 11)
        keep.append((a, float(min(1.0, b / max(2.2 * usual, np.percentile(tops[near], 75)))), float(min(1.0, c / max(1e-6, np.percentile(lows[near], 80))))))
    return keep


def bass(x, found):
    """How loud the bass and the drums are from each beat to the next, in dB."""
    low = np.convolve(x, np.ones(48) / 48, 'same')
    edge = [int(t * SR) for t, _ in found] + [len(x)]
    return np.array([20 * np.log10(1e-4 + float(np.sqrt((low[a:b] ** 2).mean() if b > a else 0))) for a, b in zip(edge, edge[1:])])


def pauses(path, found):
    """[(beat, beat)] where the bass and the drums drop out for a moment and come back, the deepest first."""
    e, out, i = bass(load(path), found), [], 1
    usual = float(np.percentile(e, 65)) if len(e) else 0
    soft = e < usual - 6
    while i < len(soft) - 8:
        if soft[i] and not soft[i - 1]:
            j = i
            while j < len(soft) - 8 and soft[j:j + 3].any():             # one louder beat does not end it
                j += 1
            if 1.8 <= found[j][0] - found[i][0] and j < len(soft) - 8 and i >= 4 and not soft[j:j + 8].any():
                out.append((float(e[j:j + 8].mean() - e[i:j].mean()), i, j))
            i = j
        i += 1
    return [(i, j) for _, i, j in sorted(out, reverse=True)]


def drop(path, found, need=0.0):
    """Number of the beat on which the song kicks in: where the bass gets much louder than in the seconds before and stays so. When it never
    does, the loudest part. need: seconds of song wanted after it."""
    x = load(path)
    if len(found) < 40:
        return 0
    e = bass(x, found)
    end, best = found[-1][0], None
    for i in range(6, len(found) - 16):
        if i > 6 and end - found[i][0] < need:
            break
        before, after = e[max(0, i - 16):i].mean(), e[i:i + 24].mean()
        score = min(after - before, 14) + 0.7 * (after - e.max()) + 0.6 * min(10, e[i:i + 3].mean() - e[i - 3:i].mean()) + 1.5 * found[i][1]
        if best is None or score > best[0]:
            best = score, i
    return best[1]


@once
def seconds(path):
    """How long the song is, or 0 when that is not known."""
    _, err = media.run(['-i', path], 60)
    d = re.search(r'Duration: (\d+):(\d+):(\d+(?:\.\d+)?)', err)
    return int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else 0


def rises(x, hop=32, n=256):
    """How much louder every 3 ms are than the 3 ms before, and the time of each: the start of a drum hit to a few ms."""
    k, win = max(0, (len(x) - n) // hop), np.hanning(n).astype(np.float32)
    out, prev = np.zeros(k, np.float32), None
    for a in range(0, k, 8192):
        idx = np.arange(a, min(k, a + 8192))[:, None] * hop + np.arange(n)
        mag = np.log1p(30 * np.abs(np.fft.rfft(x[idx] * win, axis=1)))
        out[a:a + len(mag)] = np.maximum(np.diff(mag, axis=0, prepend=mag[:1] if prev is None else prev), 0).sum(1)
        prev = mag[-1:]
    return out, (np.arange(k) * hop + n / 2) / SR


@once
def hits(path):
    """Beats as (time, strength): each one moved onto the drum hit it belongs to, if there is a clear one within 50 ms. The strength is 1 for the
    beats that stand out among their neighbours, and 0 for a beat on which nothing is hit."""
    x = load(path)
    times = beats(path, x)
    if not times:
        return []
    r, t = rises(x)
    usual, out, power = float(np.median(r[r > 0])) if (r > 0).any() else 0.0, [], []
    for q in times:
        a, b = np.searchsorted(t, [q - 0.05, q + 0.05])
        j = a + int(np.argmax(r[a:b])) if b > a else 0
        clear = b > a and r[j] > 2 * usual
        out.append(float(t[j]) + ONSET if clear else float(q))
        power.append(float(r[j]) if b > a else 0.0)
    keep = []
    for i, q in enumerate(out):
        near = max(2.2 * usual, float(np.percentile(power[max(0, i - 8):i + 9], 75)))
        if not keep or q - keep[-1][0] > 0.15:
            keep.append((q, min(1.0, max(0.0, (power[i] - 1.3 * usual) / (near - 1.3 * usual))) if near > 0 else 1.0))
    return keep


def beats(path, x=None):
    """Beat times in seconds, or [] when the song has no clear beat."""
    x = load(path) if x is None else x
    if len(x) < SR * 4:
        return []
    n = 1024
    k = (len(x) - n) // HOP
    win = np.hanning(n).astype(np.float32)
    prev, env = None, np.zeros(k, np.float32)
    for a in range(0, k, 2048):                                     # in blocks, to keep memory small
        idx = np.arange(a, min(k, a + 2048))[:, None] * HOP + np.arange(n)
        mag = np.log1p(30 * np.abs(np.fft.rfft(x[idx] * win, axis=1))[:, :200])
        d = np.diff(mag, axis=0, prepend=mag[:1] if prev is None else prev)
        env[a:a + len(d)] = np.maximum(d, 0).sum(1)
        prev = mag[-1:]
    env -= np.convolve(env, np.ones(87) / 87, 'same')               # remove slow loudness changes (one second)
    env = np.maximum(env, 0)
    if env.std() < 1e-6:
        return []
    env /= env.std()
    fps = SR / HOP
    lags = np.arange(int(fps * 60 / 190), int(fps * 60 / 70) + 1)
    m = min(len(env), int(fps * 90))
    f = np.fft.rfft(env[:m], 2 * m)
    ac = np.fft.irfft(f * np.conj(f))[:m]
    score = ac[lags] * np.exp(-0.5 * (np.log2(lags / (fps * 60 / 120)) / 0.9) ** 2)
    if ac[lags].max() < 0.12 * ac[0]:
        return []
    per = int(lags[np.argmax(score)])
    best, back = env.copy(), np.full(len(env), -1)
    off = np.arange(-2 * per, -per // 2)
    pen = -100 * np.log(-off / per) ** 2
    for i in range(2 * per, len(env)):
        c = best[i + off] + pen
        j = int(np.argmax(c))
        best[i], back[i] = env[i] + c[j], i + off[j]
    i = len(env) - per + int(np.argmax(best[-per:]))
    out = []
    while i >= 0:
        out.append((i * HOP + n / 2) / SR + 0.026)          # loudness rises a little after the drum starts
        i = back[i]
    return out[::-1]


@once
def level(path):
    """Average loudness in dB, to bring quiet and loud songs to the same level."""
    x = load(path, 240)
    if not len(x):
        return None
    b = x[:len(x) // SR * SR].reshape(-1, SR) if len(x) >= SR else x[None]
    r = np.sqrt((b ** 2).mean(1))
    r = r[r > 0.003]
    return float(20 * np.log10(np.sqrt((r ** 2).mean()))) if len(r) else None
