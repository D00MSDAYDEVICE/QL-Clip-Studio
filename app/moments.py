"""Reads the analyzer's saved results (never writes to them) and turns them into a list of moments that can be clipped.

Trust rules, applied here and nowhere else:
- a moment always keeps the demo's exact server time and the player's Steam ID; names are display only
- the player's overall level comes from the analyzer's own players.csv, matched by Steam ID only
- a moment is only pre-selected when its player is High, Elevated or Watch overall and is not cleared or trusted
- games with the game's own bots and retired flag types are left out, as the analyzer does
- moments the analyzer saved but did not flag are offered as "unusual, not flagged", never mixed up with flags
- what speaks for and against each moment comes from insight.py and is always shown
- several flags on the same few seconds become one clip that lists every reason (no double counting)
"""
import csv
import glob
import json
import os
import re

import detect
import insight
import triggers

RETIRED = {'Rail fired on first contact during a fast swipe'}
SUSPECT_LEVELS = ('High', 'Elevated', 'Watch')
CLEARED = ('cleared', 'trusted')
LEAD_MS, TAIL_MS = 3000, 2000        # shown before and after the moment
MERGE_GAP_MS = 1500
CLEAR = 0.01                            # a check supports another one only when it is this unusual by itself
OVERLAP_MS = 5000                       # two demos are the same match only if they share at least this much of it
EXTRA_PER_DEMO, EXTRA_PER_PLAYER = 12, 3          # unusual, not flagged
KIND = {'Rail hit during a very fast swipe': 'rail300', 'Rail hit with no slowdown before firing': 'rail300',
        'Followed a hidden enemy through walls': 'wall',
        "Followed a hidden enemy through walls (seen in another player's demo)": 'wallx'}
SOLO = {   # (rank, title, sentence) for saved events that were not flagged; the wording follows the analyzer's own
    'wall': (3, 'Followed a hidden enemy through walls', lambda e: 'The crosshair stayed on the enemy for %.1f s while they were behind walls and moving.' % ((e.get('v') or 0) / 1000)),
    'wallx': (3, 'Followed a hidden enemy through walls', lambda e: 'The aim stayed on the enemy for %.1f s while they were behind walls and moving.' % ((e.get('v') or 0) / 1000)),
    'preaim': (2, 'Crosshair waiting where a hidden enemy appeared', lambda e: 'The enemy had been out of sight for %.1f s. The crosshair was already on the spot where they came into view.' % ((e.get('v') or 0) / 1000)),
    'wallshot': (2, 'Shot at an enemy hidden behind a wall', lambda e: '%s fired with the aim on a hidden enemy, with no visible enemy near the crosshair.' % (e.get('weapon') or 'Shot')),
    'acq': (2, 'Locked on the instant an enemy appeared', lambda e: 'The enemy appeared %d degrees from the crosshair. It was on them %d ms later.' % (round(e.get('off') or 0), max(0, e.get('v') or 0))),
    'peek': (2, 'Hit right after an enemy appeared', lambda e: 'The enemy appeared %d degrees from the crosshair. An on-target %s shot followed %d ms later.' % (round(e.get('off') or 0), e.get('weapon') or 'hitscan', max(0, e.get('v') or 0))),
    'hold': (4, 'Stopped firing the instant the aim slipped off', lambda e: 'The gun stopped %d times within %.0f seconds, each time within 25 to 50 ms of the crosshair leaving an enemy. Human reactions take 150 ms or more.' % (e.get('v') or 0, max(1, ((e.get('t1') or 0) - (e.get('t0') or 0)) / 1000.0))),
    'sense': (4, 'Aim stayed near a hidden enemy', lambda e: 'For %.1f s the aim kept close to a moving enemy who had been out of sight for at least 1.5 s.' % max(1, ((e.get('t1') or 0) - (e.get('t0') or 0)) / 1000.0)),
    'fresh': (4, 'Rail hit the instant the crosshair arrived', lambda e: 'The shot went through an enemy who was not under the crosshair 50 and 75 ms earlier. One shot like this is ordinary. This player does it far more often than others.'),
    'stick': (4, 'Aim stuck to a moving enemy', lambda e: 'For %.1f s the aim was on a moving enemy in %d of %d looks.' % (((e.get('t1') or 0) - (e.get('t0') or 0)) / 1000.0, e.get('v') or 0, max(e.get('v') or 0, round(((e.get('t1') or 0) - (e.get('t0') or 0)) / 50.0) + 1))),
    'steady': (4, 'Crosshair locked onto a fast enemy', lambda e: 'The enemy crossed the view at %d degrees per second. For %.1f s the crosshair kept its place on them to within %.1f degrees.' % (e.get('speed') or 0, max(.5, ((e.get('t1') or 0) - (e.get('t0') or 0)) / 1000.0), e.get('v') or 0)),
    'silent': (5, 'Hit somebody without aiming at them', lambda e: 'The %s left %.0f degrees beside everything the player looked at around that moment, and still hit.' % (dict(RG='rail', MG='machine gun bullet').get(e.get('weapon'), 'lightning gun beam'), e.get('v') or 0)),
    'quick': (4, 'Answered too soon for a hand', lambda e: 'Whenever the enemy moved differently, the aim followed within 150 ms. It shows over many moments; this is one of the clearest.'),
    'astray': (5, 'Rocket left beside the aim', lambda e: 'The %s left %.0f degrees beside everything the player looked at around that moment. A shot goes where the crosshair points.' % (dict(RL='rocket', GL='grenade').get(e.get('weapon'), 'plasma ball'), e.get('v') or 0)),
    'height': (4, 'Hit at the same height again', lambda e: 'The shot went through the enemy at the same height as most of this player\'s other hits, to within 2 units. A player is 56 units high.'),
    'ahead': (4, 'Exact lead on a moving enemy', lambda e: 'The %s went within %.1f degrees of the exact spot where it would meet a moving enemy.' % (dict(RL='rocket', GL='grenade').get(e.get('weapon'), 'plasma ball'), max(.1, e.get('v') or 0))),
    'first': (4, 'Hit an enemy who had only just come into view', lambda e: 'The enemy had been in view for %.2f seconds at most. Half of all first rail hits take longer than 0.55 seconds, and 98 of 100 longer than 0.2.' % ((e.get('v') or 0) / 1000)),
    'blind': (4, 'Shot where a hidden enemy was', lambda e: '%s fired at the spot where an enemy was behind a wall, with nobody in sight.' % (e.get('weapon') or 'Shot')),
    'chase': (4, 'Aim went along with a hidden enemy', lambda e: 'The enemy was behind walls, and the aim followed when they moved differently. It shows over many moments; this is one of the clearest.'),
    'locks': (4, 'Aim locked on like a program', lambda e: 'The aim was resting beside the enemy and was on them %d ms later, with %d%% of the way in the first 25 ms and less in each step after that. A hand gathers speed first.' % (e.get('v') or 50, e.get('speed') or 30)),
    'zaps': (4, 'Lightning gun hardly missed', lambda e: '%d of 40 lightning gun shots in a row hit an enemy who was moving. In their best two seconds of a match, 9 of 10 players hit 26 or fewer.' % (e.get('v') or 36)),
    'beside': (5, 'Kept hitting beside the crosshair', lambda e: 'The lightning gun hit %d times in a row while it pointed about %.0f degrees beside the enemy.' % (e.get('v') or 7, e.get('off') or 5)),
    'letgo': (4, 'Stopped firing as soon as the aim slipped off', lambda e: 'The crosshair slipped off somebody, and the gun stopped within 150 ms. People go on firing for a moment.'),
    'even': (4, 'Fire button held for a fixed time', lambda e: 'The gun fired for %d ms here, and for the same time in most other bursts.' % ((e.get('t1') or 0) - (e.get('t0') or 0))),
    'jerk': (4, 'Aim jumped the instant the gun fired', lambda e: 'The aim jumped %.0f degrees at the very instant %s.' % (e.get('v') or 0, 'of the rail shot' if e.get('weapon') == 'SNAP' else 'the gun began to fire')),
    'edge': (2, 'Fired on first contact while swiping', lambda e: 'The shot left within the first %d%% of the target during a fast swipe.' % max(1, int(-(-100 * (e.get('v') or 0) // 1)))),
    'snap': (1, 'Fast flick stopped dead-center', lambda e: 'A very fast flick stopped %d%% of the way from the center of the target to its edge.' % round(100 * (e.get('v') or 0))),
    'cross': (1, 'Fired as the crosshair swept onto an enemy', lambda e: 'The crosshair swept onto the enemy at %s degrees per second and the rail fired.' % e.get('v', '?')),
    'lead': (1, 'Projectile aimed at the exact predicted spot', lambda e: '%s led a moving enemy by %.1f degrees, within %.2f of the exact intercept.' % (e.get('weapon') or 'The shot', abs(e.get('need') or 0), e.get('v') or 0)),
    'crosssg': (0, 'Shotgun fired as the crosshair swept onto an enemy', lambda e: 'The crosshair swept onto the enemy at %s degrees per second and the shotgun fired.' % e.get('v', '?'))}
ONLY_HOT = ('sense', 'fresh', 'stick', 'steady', 'quick', 'chase', 'even', 'letgo', 'locks', 'zaps', 'blind', 'astray', 'ahead', 'height', 'first')
_cache = {}
_stores = set()
SLIM = 2                                  # raise when _slim changes, so older saved copies are read again
EXTRA_TOTAL = 40
BIG, NEWEST = 400, 300                    # in big collections, unflagged moments are only offered for players who stand out and the newest demos


def _json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load_levels(reports):
    """{steam id: {level, status, name, top}} from players.csv. A Steam ID on two rows is ambiguous and is dropped."""
    out, twice = {}, set()
    try:
        with open(os.path.join(reports, 'players.csv'), encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                sid = (row.get('Steam ID') or '').strip()
                if not sid:
                    continue
                if sid in out:
                    twice.add(sid)
                out[sid] = dict(level=row.get('Flag level') or 'Unknown', name=row.get('Name') or '',
                                status=(row.get('Review status (players.txt)') or '').strip().lower(),
                                top=row.get('Top finding') or '')
    except OSError:
        pass
    for sid in twice:
        out.pop(sid, None)
    return out


def steam_of(key):
    return key[6:] if (key or '').startswith('steam:') else ''


def insight_clock(c):
    m = re.fullmatch(r'(\d+):(\d\d)', c or '')
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def _bot_game(r):
    return bool(r.get('bots'))


def _slim(r):
    """Only what the studio needs from one demo's result file."""
    reps = {}
    for k, v in (r.get('replays') or {}).items():
        fr = v.get('frames') or []
        if fr:
            reps[k] = [fr[0][0], fr[-1][0], (v.get('mark') or {}).get('ep'), insight.digest(v)]
    names = {p['client'] % 64: p.get('name') for p in r.get('players') or [] if p.get('client') is not None}
    spans = [t for x in (r.get('roster') or {}).values() for a in x.get('spans') or [] for t in a]
    first = min((a[0] for x in (r.get('roster') or {}).values() for a in x.get('spans') or []), default=None)   # demo start
    ev = [dict(e, client=e.get('client', p.get('client')), key=p.get('key'), player=p.get('name')) for p in r.get('players') or [] for e in p.get('events') or [] if e.get('t') is not None]
    well = {p.get('key'): (p.get('full_aim_seconds') or 0, (p.get('rail') or {}).get('shots') or 0, (p.get('walls_ent') or {}).get('n') or 0) for p in r.get('players') or []}
    who = {sid: [n for n in x.get('names') or [] if n] for sid, x in (r.get('roster') or {}).items()}
    return dict(who=who, level_start=r.get('level_start'), host=r.get('host') or '', span=(min(spans), max(spans)) if spans else None, seen_well=well, slug=r.get('slug'), file=r.get('file'), sha1=r.get('sha1'), size=r.get('src_size'), map=r.get('map'),
                gametype=r.get('gametype'), date=r.get('date'), version=r.get('version'), bots=_bot_game(r),
                duration=r.get('duration_s'), walls=bool(r.get('walls')), names=names, first=first, counts=[(p.get('key'), insight.counts(p)) for p in r.get('players') or []],
                flags=[f for f in r.get('flags') or [] if f.get('kind') not in RETIRED], reps=reps, events=ev)


def unreadable(r):
    """The analyzer writes an empty result for a damaged file. That must never be shown as 'nothing flagged'."""
    return not r.get('duration') and (r.get('map') or '?') == '?'


def _plain(r):
    """The same shape whether it was just read or comes back from the saved copy."""
    r = json.loads(json.dumps(r))
    r['names'] = {int(k): v for k, v in r['names'].items()}
    return r


def _read_store(store):
    if store and store not in _stores:
        _stores.add(store)
        try:
            with open(store, encoding='utf-8') as f:
                for line in f:
                    try:
                        p, sig, tag, r = json.loads(line)
                    except ValueError:
                        continue                          # a line that was cut off when the PC was turned off
                    if tag == SLIM:
                        r['names'] = {int(k): v for k, v in r['names'].items()}
                        _cache[p] = (tuple(sig), r)
        except OSError:
            pass


def load_results(reports, store=None, progress=None):
    """store: a file that remembers what was read, so that thousands of results open quickly the next time."""
    out, new = [], []
    _read_store(store)
    files = sorted(glob.glob(os.path.join(glob.escape(reports), 'data', '*.json')))
    for i, p in enumerate(files):
        if progress and i % 50 == 0:
            progress(i, len(files))
        try:
            st = os.stat(p)
        except OSError:
            continue
        sig = (st.st_mtime_ns, st.st_size)
        hit = _cache.get(p)
        if not hit or hit[0] != sig:
            r = _json(p)
            if not isinstance(r, dict) or 'slug' not in r:
                continue
            hit = _cache[p] = (sig, _plain(_slim(r)))
            new.append(p)
        out.append(hit[1])
        if store and (len(new) >= 500 or new and i == len(files) - 1):
            _append(store, new)
            new = []
    if store and new:
        _append(store, new)
    return out


def forget():
    _cache.clear()
    _stores.clear()


def _append(store, paths):
    try:
        if os.path.isfile(store) and os.path.getsize(store) > 1_500_000_000:
            os.remove(store)
        with open(store, 'a', encoding='utf-8') as f:
            f.writelines(json.dumps([p, _cache[p][0], SLIM, _cache[p][1]], ensure_ascii=False, separators=(',', ':')) + '\n' for p in paths)
    except OSError:
        pass                                              # only a speed-up


def views(results):
    """The same match is often recorded by several players. Counting it once per recording would make ordinary play look like a
    pattern, so each player is counted from the recording that saw them best (the analyzer's own rule).
    Returns ({slug: match number}, {slug: players counted from another recording})."""
    match, skip, groups = {}, {}, {}
    for r in results:
        if r['level_start']:
            groups.setdefault((r['map'], r['host'], r['level_start']), []).append(r)
        else:
            groups[r['slug']] = [r]
    n = 0
    for rs in groups.values():
        rs, comps = sorted(rs, key=lambda r: tuple(r['span'] or (0, 0))), []
        for r in rs:
            hit = [c for c in comps if any(not (a['span'] and r['span']) or min(a['span'][1], r['span'][1]) - max(a['span'][0], r['span'][0]) >= OVERLAP_MS for a in c)]
            comps = [c for c in comps if c not in hit] + [[x for c in hit for x in c] + [r]]
        for c in comps:
            n, best = n + 1, {}
            for r in sorted(c, key=lambda r: r['slug']):
                match[r['slug']] = n
                for key, q in r['seen_well'].items():
                    if key not in best or q > best[key][0]:
                        best[key] = (q, r['slug'])
            for r in c:
                skip[r['slug']] = {k for k in r['seen_well'] if best[k][1] != r['slug']}
    return match, skip


def _flag_moment(r, f):
    idx = str(f.get('shot_idx', ''))
    follow, client = False, None
    m = re.match(r'^([wx])(\d+)_', idx)
    if m:
        client = int(m.group(2)) % 64
        follow = m.group(1) == 'x'       # measured from someone else's recording: the camera has to follow the player
    a = b = f['t']
    rep = r['reps'].get(idx)
    if m and rep:
        ep = rep[2] or [rep[0] + 2000, rep[1] - 1200]
        a, b = f['t'] + min(0, ep[0]), f['t'] + max(0, ep[1])
    return dict(demo=r['slug'], file=r['file'], t=int(f['t']), t0=int(a), t1=int(b), key=f.get('key') or '',
                player=f.get('player') or '?', target=f.get('target') or '?', target_key=f.get('target_key') or '',
                reasons=[dict(at=int(f['t']), ctx=rep[3] if rep else None, event=None, title=f.get('kind') or 'Flagged moment', why=f.get('why') or '', key=KIND.get(f.get('kind')),
                              say=insight.viewer_text(KIND.get(f.get('kind')), f.get('why'), f))],
                ctx=rep[3] if rep else None, event=None,
                demo_clock=f.get('demo_clock') or '', follow=follow, client=client,
                stems=[os.path.splitext(f['clip'])[0]] if f.get('clip') else [], origin='flag')


def _evidence_moments(reports, by_slug):
    out = []
    for p in sorted(glob.glob(os.path.join(glob.escape(reports), 'evidence', '*.json'))):
        c = _json(p)
        if not isinstance(c, dict):
            continue
        pool = {}
        for s in c.get('sig') or []:
            if len(s) == 3:
                pool.setdefault((s[0], s[2]), []).append(s[1])
        for it in c.get('items') or []:
            r = by_slug.get(it.get('slug'))
            times = pool.get((it.get('slug'), it.get('type')))
            if not r or not times:
                continue
            t = times.pop(0)             # items keep the order of the saved signature
            sid = (it.get('ids') or {}).get('shooter_id') or ''
            key = 'steam:' + sid if sid else ''
            ev = next((e for e in r['events'] if e['t'] == t and e['key'] == key and e.get('type') == it.get('type')), None)
            a, b = (ev['t0'], ev['t1']) if ev and ev.get('t0') is not None and ev.get('t1') is not None else (t, t)
            follow = it.get('type') == 'wallx'
            client = ev['client'] if ev and ev.get('client') is not None else None
            tid = (it.get('ids') or {}).get('target_id') or ''
            out.append(dict(demo=r['slug'], file=r['file'], t=int(t), t0=int(min(a, t)), t1=int(max(b, t)), key=key,
                            player=(it.get('ids') or {}).get('shooter') or '?', target=it.get('target') or '?',
                            target_key='steam:' + tid if tid else '',
                            reasons=[dict(at=int(t), ctx=insight.digest(it.get('replay') or {}), event=ev, title=it.get('title') or '', why=it.get('why') or '', key=it.get('type'),
                                          say=insight.viewer_text(it.get('type'), it.get('why'), e=ev))],
                            ctx=insight.digest(it.get('replay') or {}), event=ev,
                            demo_clock=it.get('demo_clock') or '', follow=follow,
                            client=client % 64 if client is not None else None,
                            stems=[os.path.splitext(it['clip'])[0]] if it.get('clip') else [], origin='evidence'))
    return out


def _extra_moments(r, taken, hot=None, limit=EXTRA_PER_DEMO):
    """The most unusual saved events of one demo that are not part of a flagged moment already.
    hot: {player key: checks} for players whose numbers jump in this match; their moments come first and are not capped as tightly."""
    hot = hot or {}
    ev = [e for e in r['events'] if e.get('type') in SOLO and (e['type'] not in ONLY_HOT or e['type'] in hot.get(e['key'], ()))]      # an edge over many looks: one look alone shows nothing
    hid = lambda e: 2 if e.get('silent') else 0
    ev.sort(key=lambda e: (e['type'] not in hot.get(e['key'], ()), -(SOLO[e['type']][0] + hid(e)), -(e.get('v') or 0) if e['type'] in insight.HIDDEN + ('cross', 'crosssg')
                           else (e.get('v') or 0)))
    out, per = [], {}
    for e in ev:
        a, b = (e.get('t0') or e['t']), (e.get('t1') or e['t'])
        if any(k == e['key'] and a <= y + MERGE_GAP_MS and b >= x - MERGE_GAP_MS for k, x, y in taken):
            continue
        if per.get(e['key'], 0) >= (8 if e['key'] in hot else EXTRA_PER_PLAYER) or len(out) >= limit + 8 * len(hot):
            continue
        per[e['key']] = per.get(e['key'], 0) + 1
        taken = taken + [(e['key'], a, b)]
        rank, title, why = SOLO[e['type']]
        sec = max(0, e['t'] - r['first']) // 1000 if r['first'] is not None else None
        c = e.get('client')
        out.append(dict(demo=r['slug'], file=r['file'], t=int(e['t']), t0=int(min(a, e['t'])), t1=int(max(b, e['t'])),
                        key=e['key'] or '', player=e.get('player') or '?', target=r['names'].get((e.get('target') if e.get('target') is not None else -1) % 64) or 'an enemy',
                        target_key='', reasons=[dict(at=int(e['t']), ctx=None, event=e, title=title, why=why(e), key=e['type'], say=insight.viewer_text(e['type'], why(e), e=e))], ctx=None, event=e,
                        demo_clock='%d:%02d' % (sec // 60, sec % 60) if sec is not None else '', follow=e['type'] == 'wallx' or bool(e.get('follow')),
                        client=c % 64 if c is not None else None, stems=[], origin='extra'))
    return out


WALLS = ('wall', 'wallx', 'preaim', 'wallshot')
SEES = tuple(k for w in WALLS for k in (w, w + 'q')) + ('acq', 'peek')      # what depends on who could be seen


def let_go(r, held):
    """Takes out what was only holding a corner: the crosshair rested on one spot while an enemy was behind the wall next to it.
    Players hear each other and wait, so this says nothing. The chances stay counted, only the finding is taken back."""
    marks = {tuple(x) for x in held}                      # kind, time, whose aim, which enemy: exactly the finding that was looked at
    gone = [e for e in r['events'] if (e.get('type'), int(e['t']), e.get('client'), e.get('target')) in marks]
    if not gone:
        return r
    counts = []
    for key, c in r['counts']:
        c = dict(c)
        for e in gone:
            if e['key'] == key:
                for k in (e['type'], e['type'] + 'q') if e.get('silent') else (e['type'],):
                    if k in c and c[k][0]:
                        c[k] = (c[k][0] - 1, c[k][1])
        counts.append((key, c))
    return dict(r, counts=counts, events=[e for e in r['events'] if e not in gone], held=[(e['key'], e['type'], int(e['t']), r['names'].get((e['target'] or 0) % 64) or '') for e in gone])


def not_yet(r):
    """Nobody has looked yet whether what the analyzer found about hidden enemies in this demo was only somebody watching a corner.
    So for now it does not count, neither for nor against anybody."""
    off = lambda c: dict(c, **{k: (0, 0) for w in WALLS for k in (w, w + 'q') if k in c})
    return dict(r, waits=True, counts=[(k, off(c)) for k, c in r['counts']], events=[e for e in r['events'] if e.get('type') not in WALLS])


def spot_events(spot, parts):
    """The hits at one height, or with an exact lead, that a result is made of: with that gun, in that band, for that delay."""
    out = []
    for q in parts:
        if q['check'] == 'height' and q.get('at'):
            gun, low, wide = q['at']
            out += [dict(spot['who'], client=c, type='height', t=t, t0=t - 100, t1=t, v=z, weapon=g, target=e, follow=not exact)
                    for z, t, e, g, c, exact in [h for h in spot['heights'] if h[3] == gun and low <= h[0] <= low + wide and h[0] < detect.HEIGHT_LEVEL][:8]]
        if q['check'] == 'ahead' and q.get('at') is not None:
            out += [dict(spot['who'], client=c, type='ahead', t=t, t0=t - 100, t1=t, v=off[q['at']], weapon=gun, target=e, follow=not exact)
                    for off, t, e, gun, c, exact in sorted((x for x in spot['aheads'] if x[0][q['at']] < 1), key=lambda x: x[0][q['at']])[:8]]
    return out


def put_forward(moments):
    """Who the app sends a reviewer to: everybody with a suggested moment, the most unusual first. The one definition for the list, the blind check and the counting."""
    return list(dict.fromkeys(m['key'] for m in moments if m['suggested'] and m['origin'] not in ('play', 'own') and (m['key'] or '').startswith('steam:')))


def on_another_map(r):
    """The demo was played on another version of the map than the one on this PC (triggers.fits). Nobody knows who could be seen, so nothing that depends on it counts."""
    off = lambda c: {k: (0, 0) if k in SEES else v for k, v in c.items()}
    return dict(r, walls=False, other_map=r.get('other_map') or True, counts=[(k, off(c)) for k, c in r['counts']], events=[e for e in r['events'] if e.get('type') not in SEES])


def corner(m, x, r):
    """Was this one thing about a moment only somebody watching a corner, or not looked at yet?"""
    kind = x.get('key') or ''
    kind = kind[:-1] if kind.endswith('q') and kind != 'acq' else kind
    return kind in SEES and bool(r.get('other_map')) or kind in WALLS and bool(r.get('waits')) or (m['key'], kind, x['at'], x.get('target', m.get('target'))) in {tuple(h) for h in r.get('held') or ()}


def without_corners(ms, by_slug):
    """The moments without what was only watching a corner. A moment that has nothing else is none."""
    out = []
    for m in ms:
        left = [x for x in m['reasons'] if not corner(m, x, by_slug[m['demo']])]
        if left or not m['reasons']:
            out.append(m if len(left) == len(m['reasons']) else dict(m, reasons=left))
    return out


def with_triggers(res, found, by=None, wanted=(), own=False, trial=True):
    """trial: show what the checks on trial found about wanted? own: these results belong to the app, so its checks are still to come where they are missing.
    Adds the studio's own checks to the analyzer's results, in memory only."""
    out, twin, tried = [], {}, wanted if trial else ()        # tried: for whom the checks on trial (detect.TRIAL) show something
    for r in res:                                             # a copy of a demo may have what the other copy lacks
        if r['slug'] in found and r['sha1']:
            twin.setdefault(r['sha1'], r['slug'])
    for r in res:
        mine_ = r['slug'] if r['slug'] in found else twin.get(r['sha1'], r['slug'])
        rule = (by or {}).get(mine_) or {}
        r = not_yet(r) if own and (rule.get('rule') or 0) < triggers.CORNERS and any(e.get('type') in WALLS for e in r['events']) else let_go(r, rule.get('held') or ())
        r = on_another_map(dict(r, other_map=rule['other_map'])) if rule.get('other_map') else r
        r = dict(r, teams=rule['teams']) if rule.get('teams') else r
        r = dict(r, unshot=True) if rule.get('unshot') else r
        if own and rule.get('rule') != triggers.RULE:
            r = dict(r, late=True)
        x = found.get(mine_)
        if x and own and (rule.get('rule') or 0) < 11:        # these were counted in another way before, which was wrong: they count again once the demo was looked at anew
            x = {k: dict(v, blind=[0, 0, 0.0], blinds=[], aheads=[], **({'zaps': v['zaps'][:2] + [0] + v['zaps'][3:]} if v.get('zaps') else {})) for k, v in x.items()}
        if x and own and (rule.get('rule') or 0) < triggers.ROCKETS:
            x = {k: dict(v, launch=[0, 0, 0], astray=[], ahead=[0] * 5, aheads=[]) for k, v in x.items()}
        if x and own and (rule.get('rule') or 0) < 15:        # rule 13 took a rail hit whose victim nobody knows for a hit on whoever was nearest; before it, 18 of 100 hits were none
            x = {k: dict(v, rail=[0, 0], shots=[], stick=[0, 0, 0.0, 0, 0, 0.0], stick_top=[0, 0, 0.0, 0, 0, 0.0], stick_met=0, held=[], heights=[h for h in v.get('heights') or [] if h[3] != 'RG'], snaps=[0, 0], first=None, firsts=[], reacts=[], off=[o for o in v.get('off') or [] if o[5] not in ('RG', 'RN', 'SNAP')],
                            **({'silent': [0, 0] + v['silent'][2:]} if v.get('silent') else {}), **({'zaps': v['zaps'][:4] + [0, 0, 0]} if v.get('zaps') else {})) for k, v in x.items()}
        if x and rule.get('other_map'):                       # these two were looked at with the wrong walls, if they were looked at before that was known
            x = {k: dict(v, near=[[0.0] * 4 + [0], [0.0] * 4 + [0]], hot=[], chase=[0.0] * 4 + [0], along=[], blind=[0, 0, 0.0], blinds=[], first=None, firsts=[], reacts=[]) for k, v in x.items()}
        if x:
            names, have = {e['key']: e['player'] for e in r['events'] if e.get('key')}, {k for k, _ in r['counts']}
            mine = lambda v: dict(hold=(v['k'], v['n']), fresh=tuple(v['rail']), **({'near': v['near']} if v['near'][0][1] or v['near'][1][1] else {}),
                                  **({'stick': v['stick'] + v['stick_top'] + [v['stick_met'], int(bool(v.get('own')))]} if v['stick'][1] + v['stick'][4] else {}),
                                  **({'steady': v['steady'] + v['steady_top']} if v.get('steady') and v['steady'][0] else {}), **({'quick': v['quick'], 'curve': v.get('curve') or []} if v.get('quick') and v['quick'][1] else {}), **({'chase': v['chase']} if v.get('chase') and v['chase'][1] else {}), **({'letgo': v['let']} if v.get('let') and v['let'][1] else {}), **({'locks': v['onto']} if v.get('onto') and v['onto'][1] else {}), **({'blind': v['blind']} if v.get('blind') and v['blind'][1] else {}), **({'flown': v['launch'] + (v.get('ahead') or [0] * 5) + (v.get('bullet') or [0, 0])} if v.get('launch') and v['launch'][0] + (v.get('bullet') or [0])[0] else {}), **({'height': detect.heights(v)} if v.get('heights') else {}), **({'first': v['first'], 'reacts': v.get('reacts') or []} if v.get('first') and v['first'][4] else {}), **({'zaps': v['zaps']} if any(v.get('zaps') or ()) else {}), **({'even': v['held_for']} if v.get('held_for') else {}),
                                  **({'silent': v['silent'] + v['jerk'] + (v.get('snaps') or [0, 0])} if v.get('silent') and v['silent'][1] + v['silent'][4] + v['jerk'][2] + sum(v.get('snaps') or ()) else {}))
            counts = [(k, dict(c, **mine(x[k])) if k in x else c) for k, c in r['counts']]
            counts += [(k, mine(v)) for k, v in x.items() if k not in have]
            say = lambda k, c: dict(client=c, key=k, player=names.get(k) or r['names'].get((c or 0) % 64))      # the slot they had at that moment
            ev = [dict(say(k, c), type='hold', t=a, t0=a, t1=b, v=m) for k, v in x.items() if v['k'] >= 4 and v['k'] >= 0.15 * v['n'] or v['k'] and k in wanted for a, b, m, c in v['best']]
            ev += [dict(say(k, c), type='fresh', t=t, t0=t - 60, t1=t, target=e, follow=not exact)
                   for k, v in x.items() if v['rail'][0] >= 4 and v['rail'][0] > 0.5 * v['rail'][1] or k in wanted for t, e, c, exact in v['shots'][:12]]
            ev += [dict(say(k, c), type='stick', t=a, t0=a, t1=b, v=n, target=e, follow=not exact)
                   for k, v in x.items() if detect.stick_z(v['stick']) > 1 or k in wanted for a, b, e, n, c, exact in v['held']]
            ev += [dict(say(k, c), type='sense', t=a, t0=a, t1=b, v=g, target=e, follow=not exact)
                   for k, v in x.items() for a, b, e, g, c, exact in v['hot'] if detect.near_z(*v['near'][exact][:2], detect.NEAR[exact]) > 1 or k in wanted]
            ev += [dict(say(k, c), type='steady', t=a, t0=a, t1=b, v=deg, speed=speed, target=e, follow=not exact)
                   for k, v in x.items() if v.get('slid') and (min(detect.steady_p(v['steady'][2 * i + 1], v['steady'][2 * i], detect.STEADY[i], i) for i in (0, 1)) < .1 or k in wanted) for a, b, e, deg, speed, c, exact in v['slid']]
            ev += [dict(say(k, c), type='quick', t=a, t0=a, t1=b, v=0, target=e, follow=not exact)
                   for k, v in x.items() if v.get('soon') and (k in wanted or (detect.quick_look([dict(group=('', 'Clan Arena'), quick=v['quick'])]) or dict(p=1))['p'] < .2) for a, b, e, c, exact in v['soon']]
            ev += [dict(say(k, c), type='chase', t=a, t0=a, t1=b, v=0, target=e, follow=not exact)
                   for k, v in x.items() if v.get('along') and (k in wanted or (detect.chase_look([dict(group=('', 'Clan Arena'), chase=v['chase'])]) or dict(p=1))['p'] < .2) for a, b, e, c, exact in v['along']]
            ev += [dict(say(k, c), type='blind', t=t, t0=t - 200, t1=t, v=0, weapon=gun, target=e, follow=not exact)
                   for k, v in x.items() if v.get('blinds') and k in tried for _, t, e, gun, c, exact in v['blinds']]
            pic = {(k, int(a), e): rows for k, v in x.items() for a, e, c, rows in v.get('drawn') or ()}
            ev += [dict(say(k, c), type='astray', t=t, t0=t - 100, t1=t, v=deg, weapon=gun, target=e, follow=not exact, drawn=pic.get((k, int(t), e)))
                   for k, v in x.items() if v.get('astray') and (v['launch'][1] >= 4 or v['launch'][2] >= 2 or k in wanted) for t, e, deg, c, exact, gun in v['astray']]
            spots = {k: dict(who=say(k, v.get('client')), heights=v.get('heights') or (), aheads=v.get('aheads') or ()) for k, v in x.items() if v.get('heights') or v.get('aheads')}
            r = dict(r, spots=spots)
            for k in wanted:                                          # for anybody who was looked up: their own most unusual height and lead
                if k in spots:
                    best, off = detect.height_best([dict(height=detect.heights(dict(heights=spots[k]['heights'])))]), x[k].get('ahead') or [0] * 5
                    ev += spot_events(spots[k], ([dict(check='height', at=(best[3], best[5], best[4]))] if k in tried else []) + [dict(check='ahead', at=off[1:].index(max(off[1:])))])
            ev += [dict(say(k, c), type='first', t=t, t0=t - ms, t1=t, v=ms, weapon=gun, target=e, follow=not exact)
                   for k, v in x.items() if v.get('firsts') and k in tried for ms, t, e, gun, c, exact in v['firsts'][:8]]
            ev += [dict(say(k, c), type='letgo', t=t, t0=t - 500, t1=t + 150, v=0, target=e, follow=not exact)
                   for k, v in x.items() if v.get('lets') and (k in wanted or (detect.letgo_look([dict(letgo=v['let'])]) or dict(p=1))['p'] < .1) for t, e, c, exact in v['lets']]
            ev += [dict(say(k, c), type='locks', t=t + 25 * (n - 1), t0=t - 500, t1=t + 25 * n, v=25 * n, speed=round(100 * first), target=e, follow=not exact)
                   for k, v in x.items() if v.get('ways') and (k in wanted or (detect.locks_look([dict(locks=v['onto'])]) or dict(p=1))['p'] < .1) for n, t, e, first, c, exact in v['ways']]
            ev += [dict(say(k, c), type=what, t=b, t0=a, t1=b, v=n, off=deg, weapon='LG', target=e, follow=not exact, drawn=pic.get((k, int(a), e)))
                   for k, v in x.items() for what, a, b, e, n, deg, c, exact in v.get('zapped') or () if what == 'beside' and v['zaps'][2] >= 2 or what == 'zaps' and v['zaps'][0] >= 3 or k in wanted]
            ev += [dict(say(k, c), type='even', t=a, t0=a, t1=b, v=0, follow=not exact)
                   for k, v in x.items() if v.get('beats') and (detect.even_look([dict(even=v['held_for'])]) or dict(p=1))['p'] < .02 for a, b, c, exact in v['beats']]
            ev += [dict(say(k, c), type='jerk' if gun in ('HOLD', 'SNAP') else 'silent', t=t, t0=t - 100, t1=t, v=deg, weapon='RG' if gun == 'RN' else gun, target=e, follow=not exact, **(dict(drawn=pic.get((k, int(t), e))) if gun in ('RG', 'RN') else {}))
                   for k, v in x.items() if v.get('off') for t, e, deg, c, exact, gun in v['off'] if gun == 'RG' or gun == 'RN' and len(v.get('zaps') or ()) > 6 and v['zaps'][6] >= 3 or gun == 'LG' and v['silent'][2] >= 3 and v['silent'][3] >= detect.SILENT_SHARE * v['silent'][4] or gun == 'MG' and (v.get('bullet') or [0, 0])[1] >= 4 or gun == 'HOLD' and detect.jerk_p(*v['jerk']) < .01
                   or gun == 'SNAP' and v['snaps'][0] >= 3 and v['snaps'][0] >= .1 * v['snaps'][1]]
            # players only these checks know about: how well this recording saw them, or two recordings of one match would count twice
            well = {k: [0, v['rail'][1], v['near'][0][4] + v['near'][1][4] + v['stick_met'] + (v.get('silent') or [0] * 5)[1]] for k, v in x.items() if k not in r['seen_well']}
            r = dict(r, seen_well=dict(r['seen_well'], **well))
            r = dict(r, counts=counts, events=r['events'] + ev, trigger=True)
        out.append(r)
    return out


def near(a, b):
    return a['t0'] - MERGE_GAP_MS <= b['t1'] and b['t0'] <= a['t1'] + MERGE_GAP_MS


def about(m):
    """Each reason keeps its own enemy, time and circumstances, also when several end up in one clip."""
    m['targets'] = [(m['target_key'], m['target'])]
    for r in m['reasons']:
        r['target'], r['of'] = m['target'], m['target_key']


def merge(ms):
    """One clip per stretch of play: same demo, same player, same camera, overlapping or nearly touching."""
    out = []
    for m in ms:
        about(m)
    for m in sorted(ms, key=lambda m: (m['demo'], m['key'] or m['player'], m['follow'], m['t0'])):
        q = out[-1] if out else None
        if (q and q['demo'] == m['demo'] and (q['key'] or q['player']) == (m['key'] or m['player'])
                and q['follow'] == m['follow'] and m['t0'] - q['t1'] <= MERGE_GAP_MS):
            q['t1'] = max(q['t1'], m['t1'])
            for r in m['reasons']:
                if (r['title'], r['target']) not in [(x['title'], x['target']) for x in q['reasons']]:
                    q['reasons'].append(r)
            q['targets'] += [x for x in m['targets'] if x not in q['targets']]
            q['target'] = ', '.join(dict.fromkeys(x[1] for x in q['targets']))
            q['stems'] += [s for s in m['stems'] if s not in q['stems']]
            q['ctx'], q['event'] = q['ctx'] or m['ctx'], q['event'] or m['event']
            if q['client'] is None:
                q['client'] = m['client']
        else:
            out.append(dict(m, reasons=list(m['reasons']), stems=list(m['stems'])))
    return out


def token(m, x):
    """Stands for the enemy a reason is about, so that names can be hidden and never get mixed up: {T0}, {T1}, ..."""
    return '{T%d}' % next((i for i, t in enumerate(m['targets']) if tuple(t) == (x['of'], x['target'])), 0)


def fill(text, names):
    return re.sub(r'\{T(\d+)\}', lambda q: names[min(int(q[1]), len(names) - 1)], text)


def moment_id(m):
    who = re.sub(r'[^A-Za-z0-9]', '', m['key'] or m['player'])[-17:]
    return '%s__%s_%d%s' % (re.sub(r'[^A-Za-z0-9._-]', '_', m['demo'])[:70], who, m['t'], '_f' if m['follow'] else '')


def cautions(m, level, status, wanted=False):
    out = []
    if m['origin'] == 'extra' and wanted:
        out.append('Not flagged. You looked this player up, and this is one of their most telling seconds, however ordinary it is.')
    elif m['origin'] == 'extra':
        out.append('Not flagged. This is one of the most unusual moments saved from this demo, and honest players have them too.')
    elif level == 'Normal':
        out.append('This player is Normal overall. One odd moment is expected in honest play.')
    elif level not in SUSPECT_LEVELS:
        out.append('Not enough data to judge this player overall. Treat this as one odd moment, not a pattern.')
    if status in CLEARED:
        out.append('Your players.txt marks this player as %s.' % status)
    if m['follow']:
        out.append('Seen in another player\'s recording: aim is rounded to whole degrees, and the game camera has to '
                   'follow this player. It shows the other view while they are out of sight.')
        if m['client'] is None:
            out.append('The player\'s slot was not saved, so gameplay cannot be recorded from their view.')
    if not m['key'].startswith('steam:'):
        out.append('No Steam ID for this player, so the overall level cannot be looked up safely.')
    return out


# the analyzer's own clips play from the recorder's view; the studio's camera follows the player instead
WRONG_VIEW = re.compile(r"; the clip plays from the recording player's view( \([^)]*\))?")


def recorded_by(m, by):
    """Whose demo a moment is from. kind: own (the player recorded it), live (the recorder was watching them), camera (the demo
    only saw them, and the camera is made to follow them). None when that is not known yet."""
    if by and by.get('key') and by['key'] == m['key']:
        return dict(kind='own', name=m['player'], steam=steam_of(m['key']))
    if m['follow'] or by:
        return dict(kind='camera' if m['follow'] else 'live', name=(by or {}).get('name') or '', steam=steam_of((by or {}).get('key') or ''))
    return None


def window(m, duration):
    """What is shown: the moment with some play before and after, kept inside the demo."""
    a, b, s = m['t0'] - LEAD_MS, m['t1'] + TAIL_MS, insight_clock(m['demo_clock'])
    if s is not None:
        first = m['t'] - s * 1000                 # the demo starts within the second before this
        a = max(a, min(first + 200, m['t0']))
        if duration:
            b = min(b, max(first - 1000 + int(duration * 1000) - 500, m['t1']))
    return int(a), int(b)


def load_all(reports, singles, store=None, progress=None, wanted=(), own=False, trial=True):
    """The main results plus demos that were checked on their own. singles: [(results folder, demo path)].
    A demo that is also in the main results is shown from there. Levels always come from the main results when the
    player is known there, since one demo alone cannot say much about a player."""
    d = load(reports, None, store, progress, wanted, own, trial)
    for m in d['moments']:
        m['root'] = reports
    levels, have = load_levels(reports), {x['sha1'] for x in d['list']}
    for root, path in singles:
        one = load(root, levels, wanted=wanted, own=True, trial=trial)
        one['list'] = [x for x in one['list'] if x['sha1'] not in have]
        have |= {x['sha1'] for x in one['list']}
        keep = {x['sha1'] for x in one['list']}
        for m in one['moments']:
            if m['sha1'] in keep:
                d['moments'].append(dict(m, root=root, single=path))
        d['list'] += one['list']
        for k in ('people', 'aim', 'looks'):
            d[k] = {**one[k], **d[k]}
        d['tally'] = {**one['tally'], **d['tally']}               # known from the main results: those hold more demos
    seen = set()
    d['moments'] = [m for m in d['moments'] if not (m['id'] in seen or seen.add(m['id']))]
    d['moments'].sort(key=order)
    return d


def order(m):
    return (not m['suggested'], m['origin'] == 'extra' and not m['spike'], m['weight'][0] == 'needs support', {'High': 0, 'Elevated': 1, 'Watch': 2}.get(m['level'], 3), m['key'], {'strong': 0, 'look': 1}.get(m['strength'], 2), m['demo'], m['t'])


def load(reports, known=None, store=None, progress=None, wanted=(), own=False, trial=True):
    """wanted: players somebody looked up. Their most telling seconds are picked out too, however ordinary they are."""
    res = load_results(reports, store, progress)
    broken, res = [r['file'] for r in res if unreadable(r)], [r for r in res if not unreadable(r)]
    found, by = triggers.load(reports)
    res = with_triggers(res, found, by, wanted, own or bool(found), trial)
    by_slug = {r['slug']: r for r in res if not r['bots']}
    levels = {**load_levels(reports), **(known or {})}
    raw = [_flag_moment(r, f) for r in by_slug.values() for f in r['flags'] if f.get('t') is not None]
    raw = without_corners(raw + _evidence_moments(reports, by_slug), by_slug)
    first = {}                                  # the same file under two names is one demo: the first name stands for all of them
    for s in sorted(by_slug):
        first.setdefault(by_slug[s]['sha1'] or s, s)
    copies = set(by_slug) - set(first.values())
    match, skip = views([r for s, r in by_slug.items() if s not in copies])
    for s in copies:
        match[s] = match[first[by_slug[s]['sha1']]]
    counted = {s: [(k, c) for k, c in r['counts'] if k not in skip[s]] if s not in copies else [] for s, r in by_slug.items()}
    who = lambda key, slug: key if (key or '').startswith('steam:') else '%s@%d' % (key, match[slug])       # a name only means the same person inside one match
    called = {}                                 # every in-game name a Steam ID has used in these demos
    for r in by_slug.values():
        for sid, ns in r['who'].items():
            c = called.setdefault(sid, {})
            for n in ns:
                c[n] = c.get(n, 0) + 1
    tot, pool = {}, {}                          # how often each player does each thing, over all demos (each file once)
    for r in by_slug.values():
        for key, cs in counted[r['slug']]:
            for c, (k, n) in ((c, v) for c, v in cs.items() if c in insight.WHAT):
                a = tot.setdefault((who(key, r['slug']), c), [0, 0])
                a[0], a[1] = a[0] + k, a[1] + n
                b = pool.setdefault(c, [0, 0])
                b[0], b[1] = b[0] + k, b[1] + n
    got = detect.gather([dict(r, counts=counted[r['slug']]) for s, r in by_slug.items() if s not in copies])
    mus = detect.by_map(got[0])
    looks = detect.review(None, got, mus)
    for key, x in looks.items():                                       # the clips show the very hits that were counted, not others like them
        name = key if key.startswith('steam:') else key.rsplit('@', 1)[0]
        for w, slugs in [(sp, [sp['demo']]) for sp in x['spikes']] + ([(x['whole'], None)] if x['whole'] else []):
            for s in slugs or [s for s, r in by_slug.items() if name in (r.get('spots') or ()) and who(name, s) == key]:
                r = by_slug[s]
                spot = (r.get('spots') or {}).get(name)
                if spot and name not in wanted:
                    by_slug[s] = dict(r, events=r['events'] + spot_events(spot, w['parts']))
    hot, where = {}, {}
    for r in by_slug.values():
        for k, _ in r['counts']:
            where.setdefault(k, []).append(r['slug'])
    for key, x in looks.items():
        for sp in x['spikes']:
            hot.setdefault(sp['demo'], {}).setdefault(key, []).extend(q['check'] for q in sp['parts'])
        if x['whole']:
            for s in where.get(key) or [key.rsplit('@', 1)[-1]]:
                hot.setdefault(s, {}).setdefault(key if key in where else key.rsplit('@', 1)[0], []).extend(q['check'] for q in x['whole']['parts'])
    out = []
    main = merge(raw)
    taken = {}
    for m in main:
        taken.setdefault(m['demo'], []).append((m['key'], m['t0'], m['t1']))
    odd = {k for h in hot.values() for k in h} | {'steam:' + s for s, x in levels.items() if x['level'] in SUSPECT_LEVELS and x['status'] not in CLEARED} | set(wanted)
    fresh = set(by_slug) if len(by_slug) <= BIG else {r['slug'] for r in sorted(by_slug.values(), key=lambda r: r['date'] or '')[-NEWEST:]}
    more = []
    for r in by_slug.values():
        if r['slug'] in fresh or r['slug'] in hot or any(k in odd for k, _ in r['counts']):
            got_ = _extra_moments(r if r['slug'] in fresh else dict(r, events=[e for e in r['events'] if e.get('key') in odd]), taken.get(r['slug'], []), hot.get(r['slug']))
            for k in wanted:                       # by themselves, so that nobody else's moments change
                if any(q == k for q, _ in r['counts']):
                    got_ += _extra_moments(dict(r, events=[e for e in r['events'] if e.get('key') == k]), taken.get(r['slug'], []) + [(m['key'], m['t0'], m['t1']) for m in got_], {k: ('sense', 'stick', 'steady', 'quick', 'chase', 'even', 'letgo', 'locks', 'zaps', 'blind', 'astray', 'ahead', 'height', 'first', 'hold', 'fresh')})
            more += got_
    def often(m, kind):
        k, n = tot.get((who(m['key'], m['demo']), kind)) or (0, 0)
        return insight.habit(kind, k, n)[0] >= 1

    # One moment that a single check picked out says nothing when the player does not do it unusually often. Firing as the crosshair sweeps onto somebody is what everybody
    # does who likes to flick, hit or miss; only somebody whose rails also hit unusually often in that instant is worth a look for it.
    more = [m for m in more if m['key'] in wanted or m['event']['type'] in hot.get(m['demo'], {}).get(m['key'], ()) or m['event']['type'] not in insight.REF or m['event']['type'] in ONLY_HOT
            or often(m, m['event']['type']) and (m['event']['type'] not in ('cross', 'crosssg') or often(m, 'fresh'))]
    more.sort(key=lambda m: (m['event']['type'] not in hot.get(m['demo'], {}).get(m['key'], ()), -SOLO[m['event']['type']][0] - (2 if m['event'].get('silent') else 0), m['demo'], m['t']))
    per = {}
    for m in more:                             # the most unusual ones of each player, over all demos
        ms = per.setdefault(m['key'] or (m['demo'], m['player']), [])
        about(m)
        if len(ms) < EXTRA_TOTAL and not any(q['demo'] != m['demo'] and match[q['demo']] == match[m['demo']] and near(q, m) for q in ms):
            ms.append(m)
    for m in main + [m for ms in per.values() for m in ms]:
        r = by_slug[m['demo']]
        info = levels.get(steam_of(m['key'])) or {}
        level, status = info.get('level', 'Unknown'), info.get('status', '')
        start, end = window(m, r['duration'])
        flagged, hp, pats, know, con, pro = m['origin'] != 'extra', 0, [], [0], [], []
        for x in {x.get('key'): x for x in m['reasons'] if x.get('key')}.values():
            k, n = tot.get((who(m['key'], m['demo']), x['key'])) or (0, 0)
            pk, pn = pool.get(x['key']) or (0, 0)
            p, txt = insight.habit(x['key'], k, n, (pk - k, pn - n))
            hp = max(hp, p) if pats else p
            if txt:
                pats.append(txt)
            q, c_, p_ = insight.explain(x['key'], token(m, x), x['ctx'], x['event'])
            con, pro = con + [y for y in c_ if y not in con], pro + [y for y in p_ if y not in pro]
            know.append(q)
        kp = max(know) + min(know)                          # the same circumstances seen by two checks count once
        m['public'] = dict(say=[(x.get('say') or '').replace('{T}', token(m, x)) for x in m['reasons']], against=con, pro=pro,
                           habit=insight.HABIT_SHORT.get(hp, '') if any(k in insight.REF for k in (x.get('key') for x in m['reasons'])) else '')
        look = detect.of(looks, m['key'], m['demo'])
        sp, al = next((x for x in look.get('spikes', []) if x['demo'] == m['demo']), None), look.get('whole')
        has = lambda w: bool(w) and any(x.get('key') in [q['check'] for q in w['parts']] for x in m['reasons'])
        fits, adds = has(sp), has(al)
        if sp:
            pats.insert(0, detect.pretty(sp, look['matches']))
        if al:
            pats.insert(0, detect.pretty_whole(al, look['matches']))
        rare = (2 if sp['p'] < detect.SPIKE_SURE else 1) if fits else (2 if al['p'] < 0.001 else 1) if adds else 0
        hp = max(hp, rare) if hp > 0 else hp + rare         # both come from the same counts, so they never add up
        if fits:
            m['public']['habit'] = 'Far more often in this match than in their other matches.' if sp['span'] == 1 else 'Far more often on this evening than in their other matches.'
        elif adds:
            m['public']['habit'] = 'More often than is usual. That is a reason to watch, not a measure of how likely cheating is.'
        name = lambda y: fill(y, [n for _, n in m['targets']])
        con, pro = [name(y) for y in con], [name(y) for y in pro]
        m.update(kinds=[x.get('key') for x in m['reasons']], explained=con, unexplained=pro, pattern=pats,
                 strength=insight.strength(flagged, hp, kp), spike=bool(sp or al), public_habit=m['public']['habit'],
                 weight=detect.second_look(level, info.get('top', ''), {q['check'] for w in look.get('spikes', []) + ([al] if al else []) for q in w['parts'] if q.get('p', 1) < CLEAR}))
        if r.get('other_map'):
            m['old_map'] = True
        times = [tot.get((who(m['key'], m['demo']), x.get('key'))) for x in m['reasons'] if x.get('key')]
        if flagged and level in SUSPECT_LEVELS and not look and times and all(t and t[0] <= 1 for t in times):
            m['weight'] = ('needs support', 'This level rests on one single event. One moment says little, whoever the player is.')
        if level in SUSPECT_LEVELS and re.search(r'wall|hidden|silent enem', info.get('top') or '', re.I) and any(by_slug[s].get('other_map') for s in where.get(m['key']) or () if s in by_slug):
            m['weight'] = ('needs support', 'This level rests on hidden enemies, and some of these demos were played on an older version of the map, where the walls were elsewhere. It can be wrong.')
        mild = level == 'Watch' and m['strength'] == 'weak' or m['weight'][0] == 'needs support'      # the lowest level with an ordinary explanation, or a level that
        # rests on a check that over-flags, on one event, or on walls that stood elsewhere: not put forward by name, only counted as resting on little evidence
        m['checks'] = sorted({insight.check_of(x.get('key')) for x in m['reasons']} - {''})
        drawn = next((x['event']['drawn'] for x in m['reasons'] if x.get('event') and x['event'].get('drawn')), None)
        m.update(dict(drawn=drawn) if drawn else {})
        m.pop('ctx'), m.pop('event')
        m['by'] = recorded_by(m, by.get(m['demo']))
        for x in m['reasons']:
            x.pop('ctx'), x.pop('event')
            x['why'] = WRONG_VIEW.sub('', x['why'] or '')
        aka = called.get(steam_of(m['key'])) or {}
        m.update(aka=[n for n in sorted(aka, key=lambda n: (-aka[n], n)) if n.lower() != (m['player'] or '').lower()][:6])
        m.update(id=moment_id(m), level=level, status=status, steam=steam_of(m['key']), map=r['map'],
                 gametype=r['gametype'], teams=r.get('teams'), date=r['date'], sha1=r['sha1'], size=r['size'], version=r['version'],
                 start=start, end=end, cautions=cautions(m, level, status, m['key'] in wanted) + (['The map was updated after this demo was played. In the video, walls may stand where there were none.'] if m.pop('old_map', None) else []),
                 suggested=(flagged and level in SUSPECT_LEVELS and not mild or fits or adds) and status not in CLEARED)
        out.append(m)
    out.sort(key=lambda m: (m['origin'] == 'extra', m['follow'], order(m)))   # the same moment from two recordings: keep the best view
    keep = {}
    for m in out:
        same = keep.setdefault((match[m['demo']], m['key'] or m['player']), [])
        if not any(q['demo'] != m['demo'] and near(q, m) for q in same):
            same.append(m)
    out = sorted((m for ms in keep.values() for m in ms), key=order)
    blind = {}
    for r in by_slug.values():               # demos the wall checks could not cover, because the map is not on this PC
        if not r['walls'] and not r.get('other_map'):
            blind[r['map'] or '?'] = blind.get(r['map'] or '?', 0) + 1
    seen_ = {c[0]: [sum(pool.get(k, (0, 0))[i] for k in c[4] if k not in ('wallq', 'preaimq', 'wallshotq')) for i in (0, 1)] for c in insight.CHECKS}
    shown = {m['steam'] for m in out if m['suggested']}
    quiet = sum(1 for s, x in levels.items() if x['level'] in SUSPECT_LEVELS and x['status'] not in CLEARED and s not in shown and 'steam:' + s in where)
    tally = {}
    for (key, c), (k, n) in tot.items():
        if n and not c.endswith('q'):
            tally.setdefault(key, {})[c] = (k, n)
    people = {'steam:' + s: dict(name=max(c, key=c.get), aka=sorted(c, key=c.get, reverse=True)[1:9], matches=0, level=(levels.get(s) or {}).get('level', '')) for s, c in called.items() if c}
    for r in by_slug.values():
        for k, c in counted[r['slug']]:                     # each match once, and only when something of theirs was measured
            if k in people and any(v[1] for x, v in c.items() if x in detect.FAMILY or x == 'fresh') or k in people and any(c.get(x) for x, *_ in detect.ALL_LOOKS):
                people[k]['matches'] += 1
    for k, (n, p) in detect.places(*got, mus).items():
        if k in people:
            people[k].update(place=n, chance=p)
    return dict(moments=out, people=people, aim=detect.standing(got[0]), looks={k: dict(spikes=[dict(x, say=detect.pretty(x, v['matches'])) for x in v['spikes']], whole=v['whole'] and detect.pretty_whole(v['whole'], v['matches'])) for k, v in looks.items()}, tally=tally, unmeasured=sum(1 for r in by_slug.values() if not r.get('trigger') or r.get('waits') or r.get('late')), checks=seen_, quiet=quiet, demos=len(res), broken=broken, bot_games=sum(1 for r in res if r['bots']),
                list=[dict(sha1=r['sha1'], file=r['file'], map=r['map'], walls=r['walls'], bots=r['bots'], date=r['date'], people=sorted(r['who'])) for r in res],
                no_walls=sorted(blind.items(), key=lambda x: (-x[1], x[0])), other_maps=sorted({m: sum(1 for r in by_slug.values() if r.get('other_map') and r['other_map'] != 'unknown' and r['map'] == m) for m in {r['map'] for r in by_slug.values() if r.get('other_map') and r['other_map'] != 'unknown'}}.items()),
                unsure_maps=sum(r.get('other_map') == 'unknown' for r in by_slug.values()), crowded=len(looks.crowded), unshot=sum(bool(r.get('unshot')) for r in by_slug.values()))
