"""Replay/video support shared by the MP4 renderer and the pages (v0.18).

- Steam IDs for the shooter and the target, so a shared or copied name can never make the wrong person look flagged.
- The highlighted interval of a replay (what the check measured), from stored times. Older results that did not
  store those times get them from the replay's own bounds, which are set from the same times; that is labeled.
- Old-media cleanup: clips and videos no longer referenced by any page are moved to old_media (or deleted).
"""
import os, re, shutil
from datetime import datetime

MEDIA_TAG = 'r18'     # in every MP4 name made by this layout, so older renders are replaced, not reused


def steam_of_key(key):
    return key[6:] if key and key.startswith('steam:') else ''


def target_steam(r, name, t=None, key=None):
    """Steam ID of the target by name in this demo's roster. Returns (text, ambiguous)."""
    sid = steam_of_key(key)
    if sid:
        return sid, False
    if not name:
        return '', False
    ro = r.get('roster') or {}
    cand = [s for s, R in ro.items() if name in (R.get('names') or [])]
    if len(cand) > 1 and t is not None:
        live = [s for s in cand if any(a <= t <= b for a, b in (ro[s].get('spans') or []))]
        cand = live or cand
    if len(cand) == 1:
        return cand[0], False
    if len(cand) > 1:
        return ' or '.join(sorted(cand)[:3]), True
    return '', False


def id_text(sid, ambiguous=False):
    if not sid:
        return 'no Steam ID in demo'
    return ('Steam ID unclear: ' + sid) if ambiguous else sid


def ids_line(shooter, shooter_key, target, target_sid, ambiguous=False):
    return 'Shooter %s [%s]   Target %s [%s]' % (shooter, id_text(steam_of_key(shooter_key)), target,
                                                  id_text(target_sid, ambiguous))


def flag_ids(r, f):
    sid, amb = target_steam(r, f.get('target'), f.get('t'), f.get('target_key'))
    return dict(shooter=f.get('player', '?'), shooter_id=steam_of_key(f.get('key')), target=f.get('target', '?'),
                target_id=sid, target_ambiguous=amb)


# ---------------------------------------------------------------------------------------------------------------
# Highlighted interval

def _lead_tail(version):
    """Replay padding used by the version that made the replay (see run_analyzer WALL_LEAD_MS)."""
    if str(version or '').startswith('0.13'):
        return 800, 600, 3000
    return 2000, 1200, 6000


def estimate_wall_mark(R, version=None, why=''):
    """For wall replays made before v0.18: the episode the check looked at, recovered from the replay's bounds.
    The replay was cut as [mid - half - lead, mid + half + tail] around the episode's midpoint, capped per side, so
    whichever side was not capped gives the episode's half-length exactly (to the 25 ms snapshot)."""
    F = R.get('frames') or []
    if len(F) < 4:
        return None
    lead, tail, cap = _lead_tail(version)
    a, b = -F[0][0], F[-1][0]
    cands = []
    if a < cap - 30:
        cands.append(a - lead)
    if b < cap - 30:
        cands.append(b - tail)
    if not cands:
        return dict(kind='wall', src='partial', ep=[-cap + lead, cap - tail])
    h = max(0.0, max(cands))
    m = dict(kind='wall', src='estimated', ep=[-h, h])
    s = re.search(r'Last (?:seen|in direct sight) ([\d.]+) s before', why or '')
    if s:
        m['seen'] = -h - float(s.group(1)) * 1000
    s = re.search(r'Last (?:heard|sound event from them in hearing range) ([\d.]+) s before \(([^)]*)\)', why or '')
    if s:
        m['heard'] = [-h - float(s.group(1)) * 1000, s.group(2)]
    s = re.search(r'Heard during it: (.*?), ([\d.]+) s in', why or '')
    if s:
        m['heard_in'] = [-h + float(s.group(2)) * 1000, s.group(1)]
    return m


def event_mark(e):
    """Mark for an evidence replay (times relative to the event time e['t'])."""
    if e.get('type') not in ('wall', 'wallq', 'wallx') or e.get('t0') is None:
        return None
    t = e['t']
    m = dict(kind='wall', src='exact', ep=[e['t0'] - t, e.get('t1', t) - t])
    if e.get('run_t'):
        m['run'] = [max(e['run_t'][0], e['t0']) - t, min(e['run_t'][1], e.get('t1', t)) - t]
    if e.get('seen') is not None:
        m['seen'] = e['t0'] - t - e['seen']
    cue = e.get('cue') or {}
    if cue.get('before'):
        m['heard'] = [e['t0'] - t - cue['before'][0], cue['before'][1]]
    if cue.get('during'):
        m['heard_in'] = [e['t0'] - t + cue['during'][0], cue['during'][1]]
    return m


def ensure_mark(R, version=None, why='', kind=None):
    """Adds R['mark'] if missing. Returns the mark (or None for replays without a measured interval)."""
    if R is None:
        return None
    if R.get('mark'):
        return R['mark']
    if kind == 'wall':
        m = estimate_wall_mark(R, version, why)
        if m:
            R['mark'] = m
        return m
    return None


# ---------------------------------------------------------------------------------------------------------------
# File names and cleanup

def has_ctx(R):
    c = (R or {}).get('ctx')
    return bool(c) and not c.get('error')


def video_name(stem, shooter_id, R=None):
    """Wall replays with evidence context (v0.18.1) get their own tag so they are remade once; others keep r18."""
    tag = 'r181' if has_ctx(R) else MEDIA_TAG
    if R is not None and R.get('_w'):
        tag += 'w'      # v0.18.15: same moment, with the weapon display (a new file; the old one stays until replaced)
    return '%s__%s_%s.mp4' % (stem, shooter_id or 'nosteamid', tag)


def _gather(results, evidence):
    vids, clips = set(), set()
    items = [f for r in results for f in r.get('flags') or []]
    items += [ev for evs in (evidence or {}).values() for ev in evs]
    for it in items:
        if it.get('video'):
            vids.add(it['video'])
        if it.get('clip'):
            st = os.path.splitext(it['clip'])[0]
            clips.update({it['clip'], st + '.mp4', st + ' - double-click to watch.url'})
        if it.get('gameplay'):
            clips.add(it['gameplay'])
    return vids, clips


def purge(out_dir, results, evidence, delete=False, log=print):
    """Moves clips and videos that no page links to any more into qla_reports/old_media/<date> (or deletes them).
    Returns (files, bytes)."""
    vids, clips = _gather(results, evidence)
    stamp = datetime.now().strftime('%Y-%m-%d_%H%M')
    n = size = 0
    for sub, keep in (('videos', vids), ('clips', clips)):
        d = os.path.join(out_dir, sub)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            p = os.path.join(d, fn)
            if fn in keep or not os.path.isfile(p):
                continue
            try:
                sz = os.path.getsize(p)
                if delete:
                    os.remove(p)
                else:
                    dst = os.path.join(out_dir, 'old_media', stamp, sub)
                    os.makedirs(dst, exist_ok=True)
                    shutil.move(p, os.path.join(dst, fn))
                n += 1
                size += sz
            except OSError as ex:
                log('  could not move %s: %s' % (fn, ex))
    return n, size


def mp4_complete(path):
    """True when an MP4 file is whole: its top-level boxes add up to the file size and it has its index (moov).
    A render that was cut off leaves a file without one or with a box running past the end."""
    try:
        size = os.path.getsize(path)
        seen, pos = set(), 0
        with open(path, 'rb') as f:
            while pos < size:
                f.seek(pos)
                h = f.read(16)
                if len(h) < 8:
                    return False
                n, typ = int.from_bytes(h[:4], 'big'), h[4:8]
                if n == 1:
                    if len(h) < 16:
                        return False
                    n = int.from_bytes(h[8:16], 'big')
                elif n == 0:
                    n = size - pos
                if n < 8 or pos + n > size:
                    return False
                seen.add(typ)
                pos += n
        return b'moov' in seen and b'mdat' in seen
    except OSError:
        return False


def check_videos(out_dir, move=True, report=None):
    """Analyzer-rendered videos (qla_reports\\videos) cut off by an interrupted render (before v0.18.14 they kept
    their real name and were never remade): moved to qla_reports\\old_media\\<date>_incomplete, never deleted, and
    rendered again by the same run. Gameplay clips (qla_reports\\clips, recorded through Quake Live) are NOT moved,
    because nothing remakes them automatically: their names are only reported (report list) for you to check.
    Each file is checked once per size; complete files are never touched. Returns how many videos were moved
    (with move=False: how many would be)."""
    import json, shutil
    from datetime import datetime
    seen_path = os.path.join(out_dir, 'videos', '_checked.json')
    try:
        with open(seen_path, encoding='utf-8') as f:
            seen = json.load(f)
    except (OSError, ValueError):
        seen = {}
    bad, changed = [], False
    for sub in ('videos', 'clips'):
        d = os.path.join(out_dir, sub)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if not fn.lower().endswith('.mp4') or fn.endswith('.part.mp4'):
                continue
            p = os.path.join(d, fn)
            try:
                key, sz = sub + '/' + fn, os.path.getsize(p)
            except OSError:
                continue
            if seen.get(key) == sz:
                continue
            if mp4_complete(p):
                seen[key] = sz
                changed = True
            elif sub == 'clips':
                if report is not None:
                    report.append(p)
            else:
                bad.append((sub, fn, p))
    if move and bad:
        stamp = datetime.now().strftime('%Y-%m-%d_%H%M') + '_incomplete'
        for sub, fn, p in bad:
            dst = os.path.join(out_dir, 'old_media', stamp, sub)
            os.makedirs(dst, exist_ok=True)
            try:
                shutil.move(p, os.path.join(dst, fn))
            except OSError:
                pass
    if move and changed and os.path.isdir(os.path.join(out_dir, 'videos')):
        try:
            tmp = seen_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(seen, f)
            os.replace(tmp, seen_path)
        except OSError:
            pass
    return len(bad)
