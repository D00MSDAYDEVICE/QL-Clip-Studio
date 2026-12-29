"""Evidence moments for investigations: picks each flagged player's strongest individual events, then makes a
7-second Quake Live clip, a double-click shortcut, and (if pillow + imageio-ffmpeg are installed) an MP4 aim replay."""
import json, os, re, shutil, subprocess, tempfile

import qla_analyze as A
import qla_aim as M
import qla_media as MD

EVIDENCE_VERSION = 11   # v0.18.1: through-wall moments get sound, teammate and weapon-effect context (caches with
                        # wall moments are rebuilt once; others are kept, and v9 ones are re-rendered from saved replays)
WALL_TYPES = ('wall', 'wallq', 'wallx')
PER_SIGNAL = 3
PER_DEMO = 2
cue_text = A.cue_text


def _held(e):
    """'2.4 s without a break (3.1 s in total)' for wall events; older results only have the total."""
    tot = (e.get('v') or 0) / 1000.0
    run = e.get('run')
    if run:
        return '%.1f s without a break' % (run / 1000.0) + (' (%.1f s in total)' % tot if tot > run / 1000.0 + 0.2 else '')
    return '%.1f s' % tot


TYPES = {
    'edge': ('Fired at the leading edge during a fast swipe',
             lambda e: (e['v'], -(e.get('speed') or 0)),
             lambda e: 'Shot fired within the first %d%% of the target while swiping %s deg/s%s.' % (
                 max(1, int(-(-100 * e['v'] // 1))), e.get('speed', '?'), (' at %s units' % e['dist']) if e.get('dist') else '')),
    'snap': ('Fast flick stopped dead-center',
             lambda e: (e['v'],),
             lambda e: 'A 250+ deg/s flick stopped %.0f%% of the way from the hitbox center to its edge.' % (100 * e['v'])),
    'wall': ('Followed a hidden enemy through walls',
             lambda e: (-(e.get('v') or 0),),
             lambda e: 'Crosshair stayed on the enemy for %s while they were behind walls and moving%s.' % (
                 _held(e), ', through a change of direction' if e.get('rev') else '')),
    'wallx': ('Followed a hidden enemy through walls (from another player\'s demo)',
              lambda e: (-(e.get('v') or 0),),
              lambda e: 'Aim stayed on the enemy for %s while they were behind walls and moving%s. Aim recorded to '
                        'whole degrees; the clip plays from the recording player\'s view (WolfcamQL can follow this '
                        'player instead).' % (_held(e), ', through a change of direction' if e.get('rev') else '')),
    'crosssg': ('Shotgun fired the instant the crosshair swept onto an enemy',
                lambda e: (-(e.get('v') or 0),),
                lambda e: 'Crosshair swept onto the enemy at %s deg/s and the shotgun fired%s.' % (
                    e.get('v', '?'), (' at %s units' % e['dist']) if e.get('dist') else '')),
    'lead': ('Projectile aimed at the exact predicted spot',
             lambda e: (e.get('v') or 0, -abs(e.get('need') or 0)),
             lambda e: '%s fired with a %.1f deg lead on a moving enemy%s; the aim was within %.2f deg of the exact '
                       'intercept point.' % (e.get('weapon', 'Shot'), abs(e.get('need') or 0),
                                             (' at %s units' % e['dist']) if e.get('dist') else '', e.get('v') or 0)),
    'wallq': ('Followed a silent hidden enemy through walls',
              lambda e: (-(e.get('v') or 0),),
              lambda e: 'Crosshair stayed on the enemy for %s while they were behind walls and moving, and they made no '
                        'sound within hearing range%s.' % (_held(e), ', through a change of direction' if e.get('rev') else '')),
    'preaim': ('Crosshair waiting where a hidden enemy appeared',
               lambda e: (not e.get('silent'), -(e.get('v') or 0)),
               lambda e: 'The enemy had been out of sight for %.1f s%s; just before they came into view, the crosshair was '
                         'already on the spot where they appeared.' % (
                             (e.get('v') or 0) / 1000.0, ' and made no sound within hearing range' if e.get('silent') else '')),
    'wallshot': ('Shot at an enemy hidden behind a wall',
                 lambda e: (not e.get('silent'), -(e.get('v') or 0)),
                 lambda e: '%s fired with the aim on an enemy behind a wall %s units away, with no visible enemy near '
                           'the crosshair%s.' % (e.get('weapon') or 'Shot', e.get('dist', '?'),
                                                 '; the enemy made no sound within hearing range' if e.get('silent') else '')),
    'acq': ('Locked on the instant an enemy appeared',
            lambda e: (e.get('v') or 0,),
            lambda e: 'The enemy came into view %.0f deg from the crosshair; it was on them and holding %d ms later.' % (
                e.get('off') or 0, max(0, e.get('v') or 0))),
    'peek': ('On-target shot right after an enemy appeared',
             lambda e: (e.get('v') or 0,),
             lambda e: 'The enemy came into view %.0f deg from the crosshair; an on-target %s shot followed %d ms later.' % (
                 e.get('off') or 0, e.get('weapon') or 'hitscan', max(0, e.get('v') or 0))),
    'cross': ('Fired the instant the crosshair swept onto an enemy',
              lambda e: (-(e.get('v') or 0),),
              lambda e: 'Crosshair swept onto the enemy at %s deg/s and the rail fired%s.' % (
                  e.get('v', '?'), (' at %s units' % e['dist']) if e.get('dist') else '')),
}


def clock(ms):
    s = max(0, int(ms) // 1000)
    return '%d:%02d' % (s // 60, s % 60)


def select(P):
    """Strongest events for each of the player's non-normal signals."""
    sc = P.get('score')
    if not sc or sc['tier'] == 'Normal':
        return []
    want = [s['key'] for s in sorted(sc['signals'], key=lambda s: s['padj'])
            if (s['key'] in TYPES or s['key'] in ('preaimq', 'wallshotq')) and s['tier'] != 'Normal']
    if not want:  # e.g. only the tracking signal is unusual: still show the strongest snaps/edge shots
        want = [s['key'] for s in sorted(sc['signals'], key=lambda s: s['padj']) if s['key'] in TYPES][:1]
    out = []
    for key in want:
        if key == 'wallq':
            evs = [dict(e, type='wallq') for e in P['events'] if e['type'] == 'wall' and e.get('silent')]
        elif key == 'preaimq':
            key = 'preaim'
            evs = [e for e in P['events'] if e['type'] == 'preaim' and e.get('silent')]
        elif key == 'wallshotq':
            key = 'wallshot'
            evs = [e for e in P['events'] if e['type'] == 'wallshot' and e.get('silent')]
        else:
            evs = [e for e in P['events'] if e['type'] == key]
        evs = sorted(evs, key=TYPES[key][1])
        per_demo, picked = {}, 0
        for e in evs:
            if picked >= PER_SIGNAL:
                break
            if per_demo.get(e['slug'], 0) >= PER_DEMO:
                continue
            per_demo[e['slug']] = per_demo.get(e['slug'], 0) + 1
            out.append(e)
            picked += 1
    return out


def safe(x, n=40):
    return re.sub(r'[^A-Za-z0-9]+', '', x)[:n] or 'x'


def build(players, results_by_slug, root, out_dir, exe, slug_of, log=print, load_map=None, path_of=None):
    """Creates clips/videos for selected events. Returns {player_key: [evidence dicts]}. Cached per player."""
    import qla_video as V
    can_video = V.available()
    ev_dir = os.path.join(out_dir, 'evidence')
    for sub in ('evidence', 'clips', 'videos'):
        os.makedirs(os.path.join(out_dir, sub), exist_ok=True)
    jobs, result, upgrades = {}, {}, []
    for key, P in players.items():
        sel = select(P)
        if not sel:
            continue
        cache = os.path.join(ev_dir, slug_of(P) + '.json')
        sig = [[e['slug'], e['t'], e['type']] for e in sel]
        try:
            with open(cache, encoding='utf-8') as f:
                c = json.load(f)
            walls = any(it.get('type') in WALL_TYPES for it in c.get('items') or [])
            if c.get('sig') == sig and (c.get('video') or not can_video) and (
                    c.get('version') == EVIDENCE_VERSION or (c.get('version') in (9, 10) and not walls)):
                result[key] = c['items']
                if c['version'] != EVIDENCE_VERSION:
                    upgrades.append((key, c, cache))
                continue
        except (OSError, ValueError):
            pass
        jobs[key] = (sel, cache, sig)
    renders = []
    for key, c, cache in upgrades:   # older evidence: same moments, new video layout with Steam IDs
        P = players[key]
        for it in c['items']:
            r = results_by_slug.get(it.get('slug')) or {}
            if not it.get('ids'):
                sid, amb = MD.target_steam(r, it.get('target'))
                it['ids'] = dict(shooter=P['name'], shooter_id=MD.steam_of_key(key), target=it.get('target', '?'),
                                 target_id=sid, target_ambiguous=amb)
            if it.get('replay') and c['version'] == 9:
                MD.ensure_mark(it['replay'], '0.15.0', it.get('cue') or '', 'wall' if it['type'] in WALL_TYPES else None)
                if can_video:
                    stem = os.path.splitext(it['clip'])[0] if it.get('clip') else '%s__%s_%s' % (
                        safe(it.get('slug', 'x'), 50), safe(P['name'], 16), it['type'])
                    nm = MD.video_name(stem, it['ids']['shooter_id'])
                    renders.append((it, nm, (it['replay'], _ev_meta(P['name'], it), os.path.join(out_dir, 'videos', nm))))
        c['version'] = EVIDENCE_VERSION
    if not jobs and not renders:
        return result
    by_demo = {}
    for key, (sel, _, _) in jobs.items():
        for e in sel:
            by_demo.setdefault(e['slug'], []).append((key, e))
    made = {key: [] for key in jobs}
    for n, (slug, items) in enumerate(sorted(by_demo.items()), 1):
        r = results_by_slug.get(slug)
        if not r:
            continue
        src = path_of(r) if path_of else os.path.join(root, r['file'])
        if not src or not os.path.exists(src):
            log('  evidence %d/%d: %s (demo no longer available, skipped)' % (n, len(by_demo), r['file']))
            continue
        log('  evidence %d/%d: %s' % (n, len(by_demo), r['file']))
        tmp = tempfile.mkdtemp(prefix='qla_ev_')
        try:
            local = os.path.join(tmp, 'demo' + os.path.splitext(src)[1].lower())
            shutil.copyfile(src, local)
            subprocess.run([exe, local, tmp], capture_output=True, timeout=600)
            d = A.Demo(tmp, local)
            bsp = load_map(d.map) if load_map else None
            cuts = []
            for key, e in items:
                P = players[key]
                c = e['client']
                rail = None
                if e['type'] in ('edge', 'cross'):
                    lo, hi = (e['t'], e['t']) if e['type'] == 'edge' else (e['t'] - 30, e['t'] + 130)
                    rail = next((x for x in d.rails if x['shooter'] == c % 64 and lo <= x['t'] <= hi), None)
                if e['type'] == 'wallx':
                    rep = M.view_replay(d, M.EntView(d, c), e['t'], e['target'], bsp=bsp,
                                        before_ms=min(6000, e['t'] - e.get('t0', e['t']) + 2000),
                                        after_ms=min(6000, e.get('t1', e['t']) - e['t'] + 1200))
                elif e['type'] in ('wall', 'wallq'):
                    rep = M.moment_replay(d, c, e['t'], e['target'], None, bsp=bsp,
                                          before_ms=min(6000, e['t'] - e.get('t0', e['t']) + 2000),
                                          after_ms=min(6000, e.get('t1', e['t']) - e['t'] + 1200))
                elif e['type'] in ('preaim', 'acq', 'peek', 'wallshot'):
                    rep = M.moment_replay(d, c, e['t'], e['target'], None, bsp=bsp, before_ms=1500, after_ms=800)
                else:
                    rep = M.moment_replay(d, c, rail['t'] if rail else e['t'], e['target'], rail, bsp=bsp)
                name = '%s__%s_%s_%s' % (safe(slug, 50), safe(P['name'], 16), e['type'], d.demo_clock(e['t']).replace(':', 'm'))
                if rep and e['type'] in WALL_TYPES:
                    rep['mark'] = MD.event_mark(e)
                    try:
                        import qla_context as CX
                        rep['ctx'] = CX.build(d, bsp, tmp, c, e['type'] == 'wallx', e['target'], e['t'],
                                              (e.get('t0', e['t']), e.get('t1', e['t'])),
                                              (e['t'] + rep['frames'][0][0], e['t'] + rep['frames'][-1][0]))
                    except Exception as ex:
                        rep['ctx'] = dict(v=1, error='%s: %s' % (type(ex).__name__, ex))
                tname = d.name_at(e['target'], e['t']) if e['target'] is not None else '?'
                item = dict(type=e['type'], title=TYPES[e['type']][0], why=TYPES[e['type']][2](e), cue=cue_text(e), slug=slug,
                            file=r['file'], demo_clock=d.demo_clock(e['t']), clock=d.clock(e['t']), target=tname,
                            clip=name + '.dm_91', video=None, replay=rep,
                            ids=dict(shooter=P['name'], shooter_id=MD.steam_of_key(key), target=tname,
                                     target_id=d.steam_at(e['target'], e['t']) if e['target'] is not None else '',
                                     target_ambiguous=False))
                if e['type'] in ('wall', 'wallq', 'wallx') and e.get('t0') is not None:
                    item['_span'] = (e['t0'], e.get('t1', e['t']))
                cuts.append((e['t'], name, item, key))
                made[key].append(item)
            lst = os.path.join(tmp, 'cuts.txt')
            with open(lst, 'w', encoding='utf-8') as f:
                for k, (t, name, item, _) in enumerate(cuts):
                    e_ = item.get('_span')
                    a, b = (e_[0] - 3000, e_[1] + 2500) if e_ else (t - 3500, t + 3500)
                    f.write('%d %d %s\n' % (a, b, os.path.join(tmp, 'c%d.dm_91' % k)))
            subprocess.run([exe, '--cut', local, lst], capture_output=True, timeout=600)
            for k, (t, name, item, pkey) in enumerate(cuts):
                cp = os.path.join(tmp, 'c%d.dm_91' % k)
                if os.path.exists(cp):
                    shutil.move(cp, os.path.join(out_dir, 'clips', item['clip']))
                else:
                    item['clip'] = None
                if can_video and item['replay']:
                    import qla_replaymeta as RM
                    rep = RM.with_weapons(item['replay'], RM.find(out_dir, slug, item['replay']))
                    nm = MD.video_name(name, item['ids']['shooter_id'], rep)
                    renders.append((item, nm, (rep, _ev_meta(players[pkey]['name'], item),
                                               os.path.join(out_dir, 'videos', nm))))
        except Exception as ex:
            log('    skipped: %s' % ex)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if renders:
        log('  rendering %d evidence videos...' % len(renders))
        for (item, fname, _), ok in zip(renders, render_many([x[2] for x in renders], log)):
            if ok:
                item['video'] = fname
    for key, c, cache in upgrades:
        try:
            with open(cache, 'w', encoding='utf-8') as f:
                json.dump(c, f)
        except OSError:
            pass
    for key, (sel, cache, sig) in jobs.items():
        result[key] = made[key]
        with open(cache, 'w', encoding='utf-8') as f:
            json.dump(dict(version=EVIDENCE_VERSION, sig=sig, video=can_video, items=made[key]), f)
    return result


def _ev_meta(name, item):
    return dict(title='%s → %s' % (name, item['target']), ids=item.get('ids'),
                sub='%s · demo time %s, match clock %s' % (item.get('file', ''), item.get('demo_clock', ''),
                                                           item.get('clock', '')),
                flag='EVIDENCE: ' + item['title'] + (' (leading a moving target, so the crosshair is ahead of the box)'
                                                     if item['type'] == 'lead' else ''))


def _render_one(args):
    import qla_video as V
    rep, meta, path = args
    try:
        V.render(rep, meta, path)
        return True, None
    except Exception as ex:
        return False, str(ex)


def render_many(jobs, log=print):
    """Render MP4s in parallel (several at once), with progress. Returns a list of True/False."""
    if not jobs:
        return []
    import qla_pool
    workers = qla_pool.WORKERS or max(1, min(8, (os.cpu_count() or 2) - 1))
    out = [False] * len(jobs)
    step = max(1, len(jobs) // 10)
    cnt = dict(k=0)

    def got(k, f):
        ok, err = f.result()
        out[k] = ok
        cnt['k'] += 1
        if not ok:
            log('    video failed: %s' % err)
        if cnt['k'] % step == 0 or cnt['k'] == len(jobs):
            log('    %d/%d videos' % (cnt['k'], len(jobs)))
    qla_pool.run_pool(_render_one, [(k, (j,)) for k, j in enumerate(jobs)], workers, got, label='videos')
    return out


def flag_meta(r, f):
    """Header of a flagged-moment video: names with Steam IDs, demo, time, what was flagged."""
    return dict(title='%s → %s' % (f['player'], f['target']), ids=MD.flag_ids(r, f),
                sub='%s · demo time %s, match clock %s' % (r['file'], f['demo_clock'], f.get('clock', '')),
                flag='FLAGGED: ' + f['kind'])


VIDEO_LOG = []


def flag_videos(results, out_dir, log=print):
    """MP4 for every flagged moment that has replay data. Skips ones already rendered in the current layout."""
    import qla_video as V
    if not V.available():
        return 0
    os.makedirs(os.path.join(out_dir, 'videos'), exist_ok=True)
    import qla_replaymeta as RM
    global VIDEO_LOG
    VIDEO_LOG = []   # (demo slug, replay key, old video, new video, status) for the refresh manifest
    wmeta = {}
    todo, done = [], 0
    for r in results:
        for f in r['flags']:
            k = str(f.get('shot_idx'))
            rep = (r.get('replays') or {}).get(k)
            if not rep or not f.get('clip'):
                continue
            MD.ensure_mark(rep, r.get('version'), f.get('why', ''), 'wall' if k[:1] in 'wx' else None)
            stem, sid = os.path.splitext(f['clip'])[0], MD.steam_of_key(f.get('key'))
            old = MD.video_name(stem, sid, rep)
            rep = RM.with_weapons(rep, wmeta.setdefault(r['slug'], RM.load(out_dir, r)).get(k))
            name = MD.video_name(stem, sid, rep)
            path = os.path.join(out_dir, 'videos', name)
            if os.path.exists(path):
                f['video'] = name
                VIDEO_LOG.append((r['slug'], k, old if old != name else '', name, 'unchanged'))
                continue
            if name != old and os.path.exists(os.path.join(out_dir, 'videos', old)):
                f['_old_video'] = old       # kept and linked if the new render fails
            f['_vlog'] = (r['slug'], k, old if (old != name and os.path.exists(os.path.join(out_dir, 'videos', old))) else '')
            todo.append((f, name, (rep, flag_meta(r, f), path)))
    if todo:
        log('  %d new videos to render (%d already done)...' % (len(todo), sum(1 for r in results for f in r['flags']
                                                                              if f.get('video'))))
    for (f, name, _), ok in zip(todo, render_many([x[2] for x in todo], log)):
        old = f.pop('_old_video', None)
        lg = f.pop('_vlog', None) or ('', '', '')
        if ok and MD.mp4_complete(os.path.join(out_dir, 'videos', name)):
            f['video'] = name          # the old video becomes unlinked and is archived by the usual cleanup
            done += 1
            VIDEO_LOG.append((lg[0], lg[1], lg[2], name, 'refreshed' if lg[2] else 'new video'))
        elif old:
            f['video'] = old           # new render failed: keep the existing playable video
            VIDEO_LOG.append((lg[0], lg[1], old, name, 'fallback: render failed, old video kept'))
        else:
            VIDEO_LOG.append((lg[0], lg[1], '', name, 'render failed'))
    for r in results:
        for f in r['flags']:
            f.pop('_old_video', None)
            f.pop('_vlog', None)
    return done
