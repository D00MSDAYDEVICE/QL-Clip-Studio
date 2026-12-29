"""Analyze every Quake Live demo in a folder and write HTML reports.

Usage:  py run_analyzer.py [demos_folder] [reports_folder]
Defaults: Desktop\\demos  ->  Desktop\\qla_reports
Demos that were already analyzed are skipped, so re-running after adding demos is quick.
"""
import json, math, os, re, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ProcessPoolExecutor, as_completed, wait, FIRST_COMPLETED
from datetime import datetime, timezone
from qla_pool import run_pool, ScanInterrupted  # noqa: E402  (v0.18.14 graceful Ctrl+C)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import qla_analyze as A  # noqa: E402
import qla_report as R   # noqa: E402
import qla_aim as M      # noqa: E402
import qla_bsp            # noqa: E402
import qla_weapons as W   # noqa: E402
import qla_sight as SG    # noqa: E402

VERSION = '0.18.15'
# results from these versions are reused; anything newer they lack is filled in by the quick update pass below
COMPATIBLE = ('0.13.0', '0.13.2', '0.14.0', '0.15.0', '0.16.0', '0.17.0', '0.17.1', '0.18.0', '0.18.1', '0.18.2', '0.18.3', '0.18.4', '0.18.5', '0.18.6', '0.18.7', '0.18.8', '0.18.9', '0.18.10', '0.18.11', '0.18.12', '0.18.13', '0.18.14', '0.18.15')
MEASURE_VERSION = 6  # 6: movement direction/ground/bounds records, reversal windows, physics, track hits; 5: tracking tracks, checked side files; 4: LG bursts, skip reasons; v0.18.7 (2: + shot and kill aim offsets; 3: firing ray from the eye, fixed window): extra measurements saved for later tests (no check or score uses them yet):
                     # silent flags from every recorded sound, where enemies appeared, 1v1 view-angle histograms,
                     # team messages around through-wall moments
PING_VERSION = 1    # v0.18.5: each player's ping from the scoreboard messages (Clan Arena for now)
BOT_VERSION = 1     # v0.18.2: which players were the game's own bots
MEDIA_VERSION = 1   # v0.18: demos with through-wall flagged moments made by older versions are analyzed again once,
                    # so their flags follow today's rules and their clips and replays have the full length and times
EXTS = ('.dm_91', '.dm_90', '.dm_73')
CLIP_BEFORE_MS = 3500   # clips are 7 seconds with the moment in the middle
CLIP_AFTER_MS = 3500
WALL_LEAD_MS = 2000    # wall replays start 2 s before the enemy went out of sight-tracking range...
WALL_TAIL_MS = 1200    # ... and run on after the episode ends
WALL_MAX_SIDE_MS = 6000


def _shell_desktop():
    """The Desktop Windows actually shows (it can be redirected, e.g. into OneDrive)."""
    try:
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0000, None, 0, buf) == 0:
            return buf.value
    except Exception:
        pass
    return None


def desktop():
    """The Desktop that holds the demos (and reports) folder. A PC can have more than one Desktop folder (for
    example an old OneDrive one), so the one that actually contains 'demos' or 'qla_reports' wins."""
    home = os.path.expanduser('~')
    cands = [p for p in (os.path.join(home, 'Desktop'), _shell_desktop(), os.path.join(home, 'OneDrive', 'Desktop'))
             if p and os.path.isdir(p)]
    cands = list(dict.fromkeys(cands))
    for want in ('demos', 'qla_reports'):
        for p in cands:
            if os.path.isdir(os.path.join(p, want)):
                return p
    return cands[0] if cands else home


REQUIRED = ['qla_aim', 'qla_alts', 'qla_analyze', 'qla_bsp', 'qla_dashboard', 'qla_evidence', 'qla_grid',
            'qla_links', 'qla_online', 'qla_players', 'qla_report', 'qla_sight', 'qla_solo', 'qla_sound',
            'qla_store', 'qla_style', 'qla_video', 'qla_weapons', 'replay_js', 'qla_change', 'qla_switch',
            'qla_media', 'qla_context']


def startup_check():
    missing = [m + '.py' for m in REQUIRED if not os.path.exists(os.path.join(HERE, m + '.py'))]
    if missing:
        sys.exit('These program files are missing from %s:\n  %s\nDelete the QL_Demo_Analyzer folder and unzip the '
                 'latest version again (your results in qla_reports are not affected).' % (HERE, ', '.join(missing)))


def map_available(name, sources, out_dir):
    """Is this map's geometry available now (cached in qla_reports\\maps, or findable in the sources)?"""
    key = (name or '').lower()
    if not key or key == '?':
        return False
    if os.path.exists(os.path.join(out_dir, 'maps', key + '.bsp')):
        return True
    return get_map(key, sources, out_dir) is not None


def steam_ql_demo_dirs():
    """Quake Live demo folders (one per Steam account that has played QL on this PC)."""
    roots = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam') as k:
            steam = winreg.QueryValueEx(k, 'SteamPath')[0].replace('/', os.sep)
        roots.append(steam)
        vdf = os.path.join(steam, 'steamapps', 'libraryfolders.vdf')
        if os.path.exists(vdf):
            with open(vdf, encoding='utf-8', errors='replace') as f:
                roots += [m.replace('\\\\', '\\') for m in re.findall(r'"path"\s+"([^"]+)"', f.read())]
    except Exception:
        return []
    out = []
    for r in dict.fromkeys(roots):
        ql = os.path.join(r, 'steamapps', 'common', 'Quake Live')
        if not os.path.isdir(ql):
            continue
        for d in os.listdir(ql):
            if re.fullmatch(r'\d{17}', d):
                out.append(os.path.join(ql, d, 'baseq3', 'demos'))
    return out


def install_clips(clip_names, out_dir):
    """Copy clips into Quake Live and write double-click shortcuts next to them."""
    clip_dir = os.path.join(out_dir, 'clips')
    if not os.path.isdir(clip_dir):
        return 0, 0
    ql_dirs = steam_ql_demo_dirs()
    n = 0
    for clip in clip_names:
        f = {'clip': clip}
        if True:
            if not f.get('clip'):
                continue
            src = os.path.join(clip_dir, f['clip'])
            if not os.path.exists(src):
                continue
            name = os.path.splitext(f['clip'])[0]
            with open(os.path.join(clip_dir, name + ' - double-click to watch.url'), 'w', encoding='utf-8') as fh:
                fh.write('[InternetShortcut]\nURL=steam://run/282440//+demo %s\n' % name)
            for d in ql_dirs:
                try:
                    os.makedirs(d, exist_ok=True)
                    dst = os.path.join(d, f['clip'])
                    if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(src):
                        shutil.copyfile(src, dst)   # new, or replaced by a longer clip
                except OSError:
                    pass
            n += 1
    return n, len(ql_dirs)


def map_sources():
    """Where map files can come from: a ql_maps folder on the Desktop, then the Quake Live install and workshop."""
    src = [os.path.join(desktop(), 'ql_maps')]
    roots = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam') as k:
            steam = winreg.QueryValueEx(k, 'SteamPath')[0].replace('/', os.sep)
        roots.append(steam)
        vdf = os.path.join(steam, 'steamapps', 'libraryfolders.vdf')
        if os.path.exists(vdf):
            with open(vdf, encoding='utf-8', errors='replace') as f:
                roots += [m.replace('\\\\', '\\') for m in re.findall(r'"path"\s+"([^"]+)"', f.read())]
    except Exception:
        pass
    for r in dict.fromkeys(roots):
        base = os.path.join(r, 'steamapps', 'common', 'Quake Live', 'baseq3')
        if os.path.isdir(base):
            src += sorted(os.path.join(base, f) for f in os.listdir(base) if f.lower().endswith('.pk3'))
        ws = os.path.join(r, 'steamapps', 'workshop', 'content', '282440')
        if os.path.isdir(ws):
            for dd in sorted(os.listdir(ws)):
                full = os.path.join(ws, dd)
                if os.path.isdir(full):
                    src += [os.path.join(full, f) for f in os.listdir(full) if f.lower().endswith('.pk3')]
    return src


_BSP = {}


_SCRIPTS = None


def get_map(name, sources, out_dir):
    """Load a map once per process; extracted maps are cached in qla_reports\\maps."""
    key = (name or '').lower()
    if not key or key == '?':
        return None
    if key in _BSP:
        return _BSP[key]
    cache = os.path.join(out_dir, 'maps', key + '.bsp')
    data = None
    if os.path.exists(cache):
        with open(cache, 'rb') as f:
            data = f.read()
    else:
        data = qla_bsp.find_map(key, sources)
        if data:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            tmp = cache + '.%d.tmp' % os.getpid()
            with open(tmp, 'wb') as f:
                f.write(data)
            try:
                os.replace(tmp, cache)
            except OSError:
                pass
    try:
        global _SCRIPTS
        if data and _SCRIPTS is None:
            try:
                _SCRIPTS = qla_bsp.see_through_scripts(sources, os.path.join(out_dir, 'maps', '_materials.json'))
            except Exception:
                _SCRIPTS = {}
        _BSP[key] = qla_bsp.BSP(data, _SCRIPTS) if data else None
        if _BSP[key] is not None:
            _BSP[key].name = key
    except Exception:
        _BSP[key] = None
    return _BSP[key]


def map_name(tmp):
    with open(os.path.join(tmp, 'meta.txt'), encoding='utf-8', errors='replace') as f:
        for line in f:
            if line.startswith('cs 0 '):
                return A.parse_info(line.rstrip('\r\n').split(' ', 2)[2]).get('mapname', '').strip()
    return ''


def extractor():
    for n in ('qla_extract.exe', 'qla_extract'):
        p = os.path.join(HERE, n)
        if os.path.exists(p):
            return p
    sys.exit('qla_extract was not found next to run_analyzer.py')


def slugify(path, root):
    rel = os.path.splitext(os.path.relpath(path, root))[0]
    return re.sub(r'[^A-Za-z0-9._()@-]+', '_', rel)[:150]


def clean(x):
    if isinstance(x, float) and math.isnan(x):
        return None
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if hasattr(x, 'item'):
        return x.item()
    return x


def nan(x):
    return float('nan') if x is None else x


RETIRED_FLAGS = {'Rail fired on first contact during a fast swipe'}


def restore(r):
    """Turn None back into NaN for numeric fields after loading JSON."""
    r['flags'] = [f for f in r['flags'] if f['kind'] not in RETIRED_FLAGS]
    for p in r['players']:
        for k in ('acc', 'avg_hit_dist', 'max_hit_dist', 'fast_acc', 'slow_acc'):
            p['rail'][k] = nan(p['rail'].get(k))
        if p['lg']:
            p['lg']['acc'] = nan(p['lg'].get('acc'))
    for s in r['shots']:
        for k in ('dist', 'speed'):
            s[k] = nan(s.get(k))
    return r


def pings_only(demo_path, root, out_dir, exe):
    """Quick pass for demos analyzed before v0.18.5: each player's ping from the scoreboard messages."""
    slug = slugify(demo_path, root)
    tmp = tempfile.mkdtemp(prefix='qla_p_')
    try:
        local = os.path.join(tmp, 'demo' + os.path.splitext(demo_path)[1].lower())
        shutil.copyfile(demo_path, local)
        subprocess.run([exe, local, tmp], capture_output=True, timeout=600, creationflags=NO_CTRL_C)
        d = A.Demo.__new__(A.Demo)
        d.dir, d.file, d.consts, d.cs = tmp, os.path.basename(local), {}, {}
        d._load_meta()
        d._load_cmds()
        return slug, A.player_pings(d)
    except Exception:
        return slug, None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def roster_only(demo_path, root, out_dir, exe):
    """Quick pass for demos analyzed by older versions: adds the player roster (names, setup, time played)."""
    slug = slugify(demo_path, root)
    tmp = tempfile.mkdtemp(prefix='qla_r_')
    try:
        local = os.path.join(tmp, 'demo' + os.path.splitext(demo_path)[1].lower())
        shutil.copyfile(demo_path, local)
        subprocess.run([exe, local, tmp], capture_output=True, timeout=600, creationflags=NO_CTRL_C)
        d = A.Demo.__new__(A.Demo)
        d.dir, d.file, d.consts, d.cs = tmp, os.path.basename(local), {}, {}
        d._load_meta()
        d._load_cmds()
        d.t0 = 0
        d.t1 = max([t for t, _ in d.acc_cmds] + [t for v in d.pinfo.values() for t, _ in v] + [0])
        return slug, A.roster(d)
    except Exception:
        return slug, None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


WS_VERSION = 1
TB_VERSION = 1     # v0.15: leading-edge zone widened to 25% (recounted from each demo once)
WALL_VERSION = 3   # v0.15: adds what the player last saw and heard of the hidden enemy; v0.14: hidden-enemy episodes need 1 s, and 'followed' needs an unbroken 1 s on the enemy
MODE_VERSION = 1


def meta_one(demo_path, exe):
    """Header-only read (fast): mode name, level start time and server name, for demos analyzed earlier."""
    tmp = tempfile.mkdtemp(prefix='qla_m_')
    try:
        local = os.path.join(tmp, 'demo' + os.path.splitext(demo_path)[1].lower())
        shutil.copyfile(demo_path, local)
        subprocess.run([exe, '--meta', local, tmp], capture_output=True, timeout=120, creationflags=NO_CTRL_C)
        d = A.Demo.__new__(A.Demo)
        d.dir, d.file, d.consts, d.cs = tmp, os.path.basename(local), {}, {}
        d._load_meta()
        server = A.parse_info(d.cs.get(0, ''))
        try:
            ls = int(server.get('g_levelStartTime', '0'))
        except ValueError:
            ls = 0
        return dict(mode=d.mode, base=d.gametype, level_start=ls, host=d.hostname,
                    bots=sorted(A.bots_in_cs(d.cs.values())))
    except Exception:
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def wallshot_events(ws):
    return [dict(type='wallshot', t=x['t'], target=x['enemy'], v=x['dist'], weapon=x['weapon'], silent=x['silent'],
                 silent_full=x.get('silent_full'), dist=x['dist']) for x in ws if x['on']]


def edge_events(rail):
    """Fast-swipe rail hits fired in the leading part of the target (the triggerbot leading-edge check)."""
    out = []
    for x in rail:
        if (x['full_aim'] and x['hit'] and x.get('edge_frac') is not None and x['edge_frac'] <= M.EDGE_FRAC
                and x['speed'] == x['speed'] and x['speed'] >= A.FAST_SPEED):
            out.append(dict(type='edge', t=x['t'], target=x['target'], v=round(x['edge_frac'], 3),
                            speed=round(x['speed']), dist=round(x['dist']) if x['dist'] == x['dist'] else None))
    return out


SWITCH_VERSION = 2   # v0.17: target switching (experimental)


def switch_examples(d, exs, c):
    """Switch examples as stored in the results (names and clocks for the pages)."""
    out = []
    for k, e in enumerate(exs):
        tm = e.get('t_on') or e['t']
        out.append(dict(key='s%d_%d' % (c, k), t=tm, clock=d.demo_clock(tm), a=d.name_at(e['a'], tm),
                        b=d.name_at(e['b'], tm), start_vs_x=e.get('start_vs_x'), err=e.get('err'), rev=e.get('rev'),
                        seen_ms=(e['t_start'] - e['t_vis']) if e.get('t_vis') and e.get('t_start') else None))
    return out


def wall_mark(w, tm, ent=False):
    """Times (ms, relative to the replay's zero) the replay highlights: the episode the check looked at, the longest
    unbroken stretch on the hidden enemy, and what the player last saw or heard of them. Display only."""
    m = dict(kind='wall', ep=[w['t'] - tm, w['t_end'] - tm], src='exact')
    if w.get('run_t'):
        m['run'] = [max(w['run_t'][0], w['t']) - tm, min(w['run_t'][1], w['t_end']) - tm]
    if w.get('seen') is not None:
        m['seen'] = w['t'] - tm - w['seen']
    cue = w.get('cue') or {}
    if cue.get('before'):
        m['heard'] = [w['t'] - tm - cue['before'][0], cue['before'][1]]
    if cue.get('during'):
        m['heard_in'] = [w['t'] - tm + cue['during'][0], cue['during'][1]]
    return m


def switch_replays(d, bsp, exs, c):
    """Slow-motion replays of switch examples: both enemies are drawn, the second one as the target."""
    out = {}
    for k, e in enumerate(exs):
        tm = e.get('t_on') or e['t']
        try:
            rep = M.moment_replay(d, c, tm, e['b'], None, bsp=bsp, before_ms=1200, after_ms=700)
        except Exception:
            rep = None
        if rep:
            out['s%d_%d' % (c, k)] = rep
    return out


def wall_events(w, kind):
    out = []
    for x in w or []:
        if x['tracked']:
            e = dict(type=kind, t=(x['t'] + x['t_end']) // 2, target=x['enemy'], v=x['on_ms'], run=x.get('run_ms'),
                     t0=x['t'], t1=x['t_end'], rev=x['reversal'], seen=x.get('seen_ago'))
            if x.get('run_t'):
                e['run_t'] = x['run_t']
            if x.get('cue'):
                e['cue'] = x['cue']
            if kind == 'wall':
                e['silent'] = x.get('silent')
                e['silent_full'] = x.get('silent_full')
            out.append(e)
    return out


def ctx_jobs(r):
    """Through-wall flagged moments in a saved result whose replay has no (current) evidence context."""
    import qla_context as CX
    import qla_media as MD
    out = []
    for f in r.get('flags') or []:
        k = str(f.get('shot_idx', ''))
        R_ = (r.get('replays') or {}).get(k)
        if k[:1] not in ('w', 'x') or not R_ or (R_.get('ctx') or {}).get('v') == CX.CTX_VERSION:
            continue
        m = MD.ensure_mark(R_, r.get('version'), f.get('why', ''), 'wall')
        try:
            c = int(k[1:].split('_')[0])
        except ValueError:
            continue
        if not m or f.get('t') is None:
            continue
        tm = int(f['t'])
        out.append((k, c, k[:1] == 'x', R_['target'], tm, (tm + m['ep'][0], tm + m['ep'][1]),
                    (tm + R_['frames'][0][0], tm + R_['frames'][-1][0])))
    return out


def ctx_one(demo_path, root, out_dir, exe, sources, jobs):
    """Reads one demo again (no re-analysis) to add sound, teammate and weapon-effect context to its wall replays."""
    import qla_context as CX
    slug = slugify(demo_path, root)
    tmp = tempfile.mkdtemp(prefix='qla_c_')
    try:
        local = os.path.join(tmp, 'demo' + os.path.splitext(demo_path)[1].lower())
        shutil.copyfile(demo_path, local)
        subprocess.run([exe, local, tmp], capture_output=True, timeout=600, creationflags=NO_CTRL_C)
        d = A.Demo(tmp, local)
        bsp = get_map(d.map, sources, out_dir)
        out = {}
        for k, c, coarse, target, tm, ep, win in jobs:
            try:
                out[k] = CX.build(d, bsp, tmp, c, coarse, target, tm, ep, win)
            except Exception as ex:   # remembered, so it is not retried on every run
                out[k] = dict(v=CX.CTX_VERSION, error='%s: %s' % (type(ex).__name__, ex))
        return slug, out
    except Exception:
        return slug, None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def update_one(demo_path, root, out_dir, exe, sources, do_grid, do_ws, do_walls=False, do_edge=False, do_switch=False):
    """Quick pass that recomputes only checks added or fixed since a demo was analyzed (no full re-analysis)."""
    import qla_grid as G
    import qla_sound
    slug = slugify(demo_path, root)
    tmp = tempfile.mkdtemp(prefix='qla_u_')
    try:
        local = os.path.join(tmp, 'demo' + os.path.splitext(demo_path)[1].lower())
        shutil.copyfile(demo_path, local)
        subprocess.run([exe, local, tmp], capture_output=True, timeout=600, creationflags=NO_CTRL_C)
        d = A.Demo(tmp, local)
        bsp = get_map(d.map, sources, out_dir) if (do_ws or do_walls or do_switch) else None
        snd = qla_sound.Sounds(d) if bsp is not None else None
        shots = W.pov_shots(d) if bsp is not None else None
        out = {}
        if do_edge:
            rails = A.analyze_rails(d)
            M.analyze(d, rails)
            by = {}
            for s in rails:
                by.setdefault(A.player_key(s['steam'], s['name']), []).append(s)
            for key, lst in by.items():
                out.setdefault(key, {})['rail'] = A.rail_summary(lst)
                out[key]['edge_events'] = edge_events(lst)
        for c in sorted({int(x) for x in d.pov['client']}):
            idx = [i for i in range(d.n) if int(d.pov['client'][i]) == c and d.full_aim(i, c)]
            if not idx:
                continue
            t = int(d.pov['t'][idx[len(idx) // 2]])
            key = A.player_key(d.steam_at(c, t), d.name_at(c, t))
            o = out.setdefault(key, {})
            if do_switch:
                import qla_switch as SWM
                try:
                    sw = SWM.analyze(d, c, bsp)
                    exs = SWM.examples(sw)
                    o['switch'] = SWM.summary(sw)
                    o['switch_ex'] = switch_examples(d, exs, c)
                    o['switch_replays'] = switch_replays(d, bsp, exs, c)
                except Exception:
                    pass
            if do_grid and len(idx) >= 1500:
                fl = M.flicks(d, c)
                o['grid'] = G.analyze(d, c, landings=[d.pov_index[f['t']] for f in fl if f['t'] in d.pov_index])
            if bsp is not None and do_ws:
                ws = SG.wallshots(d, c, bsp, snd, shots)
                o['wallshot'] = SG.wallshot_summary(ws)
                o['ws_events'] = wallshot_events(ws)
            if bsp is not None and do_walls:
                w = M.wall_tracking(d, c, bsp)
                for x in w:
                    x['silent'] = snd.heard(c, x['enemy'], x['t'] - A.QUIET_BEFORE_MS, x['t_end']) is None
                    A.add_cues(x, c, snd)
                o['walls'] = A.wall_summary(w)
                o['wall_events'] = wall_events(w, 'wall')
        if bsp is not None and do_walls:
            present = {}
            for g in d.ents.values():
                for c in g:
                    present[c] = present.get(c, 0) + 1
            for c, cnt in present.items():
                if cnt < 400:
                    continue
                v = M.EntView(d, c)
                mid = int(v.t[[i for i in range(v.n) if v.ok(i)][cnt // 2]])
                o = out.setdefault(A.player_key(d.steam_at(c, mid), d.name_at(c, mid)), {})
                w = M.wall_tracking(d, c, bsp, view=v)
                o['walls_ent'] = A.wall_summary(w)
                o['wallx_events'] = wall_events(w, 'wallx')
        return slug, clean(out)
    except Exception:
        return slug, None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def analyze_one(demo_path, root, out_dir, exe, sources=()):
    slug = slugify(demo_path, root)
    tmp = tempfile.mkdtemp(prefix='qla_')
    try:
        # work on a copy with a plain name so unusual characters in file names can't trip up the extractor
        local = os.path.join(tmp, 'demo' + os.path.splitext(demo_path)[1].lower())
        shutil.copyfile(demo_path, local)
        p = subprocess.run([exe, local, tmp], capture_output=True, text=True, errors='replace', timeout=600, creationflags=NO_CTRL_C)
        if p.returncode != 0 or not os.path.exists(os.path.join(tmp, 'pov.csv')):
            return slug, None, 'extractor failed: ' + (p.stderr.strip()[-300:] or 'no output')
        bsp = get_map(map_name(tmp), sources, out_dir)
        res = A.analyze_demo(tmp, demo_path, bsp)
        d = res['demo']
        flags = A.flagged_moments(res)
        # cut a short clip around each flagged moment
        if flags:
            clip_dir = os.path.join(out_dir, 'clips')
            os.makedirs(clip_dir, exist_ok=True)
            lst = os.path.join(tmp, 'cuts.txt')
            with open(lst, 'w', encoding='utf-8') as f:
                for i, fl in enumerate(flags):
                    name = '%s_%s_%d.dm_91' % (re.sub(r'[^A-Za-z0-9]+', '', fl['player'])[:16] or 'player',
                                               fl['demo_clock'].replace(':', 'm'), i + 1)
                    name = slug[:60] + '__' + name
                    fl['clip'] = name
                    w = fl.get('wall')
                    a, b = (w['t'] - 3000, w['t_end'] + 2500) if w else (fl['t'] - CLIP_BEFORE_MS, fl['t'] + CLIP_AFTER_MS)
                    f.write('%d %d %s\n' % (a, b, os.path.join(tmp, 'clip%d.dm_91' % i)))
            subprocess.run([exe, '--cut', local, lst], capture_output=True, text=True, errors='replace', timeout=600, creationflags=NO_CTRL_C)
            for i, fl in enumerate(flags):
                src = os.path.join(tmp, 'clip%d.dm_91' % i)
                if os.path.exists(src):
                    shutil.move(src, os.path.join(clip_dir, fl['clip']))
                else:
                    fl['clip'] = None
        server = A.parse_info(d.cs.get(0, ''))
        date = ''
        try:
            date = datetime.fromtimestamp(int(server.get('g_levelStartTime', '0')), timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        except (ValueError, OSError):
            pass
        players = []
        for P in res['players'].values():
            events = []
            events += edge_events(P['rail'])
            for f in P['flicks']:
                if f['center']:
                    events.append(dict(type='snap', t=f['t'], target=f['enemy'], v=round(f['land'], 3)))
            events += wall_events(P.get('walls'), 'wall')
            events += wallshot_events(P.get('wallshots') or [])
            for o in P.get('sight') or []:
                if o['preaim'] and o['hidden_ms'] >= SG.PREAIM_HIDDEN_MS and not o.get('crowded'):
                    events.append(dict(type='preaim', t=o['t'], target=o['enemy'], v=o['hidden_ms'], silent=o['silent'],
                                       silent_full=o.get('silent_full'), pos=o.get('pos'),
                                       dist=o['dist'], seen=o['hidden_ms'],
                                       cue=dict(before=o.get('heard_before'), during=None) if 'heard_before' in o else None))
                if o['react_ms'] is not None and o['react_ms'] <= SG.REACT_FAST_MS:
                    events.append(dict(type='acq', t=o['t'], target=o['enemy'], v=o['react_ms'], off=o['off'],
                                       silent=o['silent'], dist=o['dist'], pos=o.get('pos')))
                if o['shot_ms'] is not None and o['shot_ms'] <= SG.PEEK_FAST_MS:
                    events.append(dict(type='peek', t=o['t'], target=o['enemy'], v=o['shot_ms'], off=o['off'],
                                       weapon=o['weapon'], silent=o['silent'], dist=o['dist'], pos=o.get('pos')))
            events += wall_events(P.get('walls_ent'), 'wallx')
            for x in P['crossings']:
                if x['fired']:
                    events.append(dict(type='cross', t=x['t'], target=x['enemy'], v=round(x['speed']),
                                       dist=round(x['dist'])))
            for x in P.get('sg_crossings') or []:
                if x['fired']:
                    events.append(dict(type='crosssg', t=x['t'], target=x['enemy'], v=round(x['speed']),
                                       dist=round(x['dist'])))
            for x in P.get('lead') or []:
                if x['exact']:
                    events.append(dict(type='lead', t=x['t'], target=x['enemy'], v=abs(x['err']), need=x['need'],
                                       weapon=x['weapon'], dist=x['dist']))
            players.append(dict(key=P['key'], name=P['name'], steam=P['steam'],
                                full_aim_seconds=int(P['full_aim_snaps'] * 0.025),
                                rail=A.rail_summary(P['rail']),
                                crossings=A.crossing_summary(P['crossings']),
                                flicks=A.flick_summary(P['flicks']),
                                tracking=P['tracking'], events=events, client=P['client'],
                                sg_crossings=A.crossing_summary(P.get('sg_crossings') or []),
                                lead=W.lead_summary(P.get('lead')), tracking_mg=P.get('tracking_mg'),
                                grid=P.get('grid'), solo=P.get('solo'),
                                sight=SG.summary(P['sight']) if P.get('sight') is not None else None,
                                wallshot=SG.wallshot_summary(P['wallshots']) if P.get('wallshots') is not None else None,
                                walls=A.wall_summary(P.get('walls')),
                                switch=P.get('switch'), switch_ex=switch_examples(d, P.get('switch_ex') or [], P['client']),
                                walls_ent=A.wall_summary(P.get('walls_ent')),
                                on_target=[round(x['on_target_ms'], 1) for x in P['rail'] if x['full_aim'] and x['hit']
                                           and x.get('on_target_ms') is not None],
                                lg=A.lg_summary([P['lg']]) if P['lg'] else None))
        shots = [dict(t=s['t'], demo_clock=d.demo_clock(s['t']), clock=d.clock(s['t']), name=s['name'],
                      target_name=s['target_name'], dist=s['dist'], hit=s['hit'], kill=s['kill'],
                      speed=s['speed'], full_aim=s['full_aim'], on_target_ms=s.get('on_target_ms'),
                      fire_off=s.get('fire_off'), aim_src=s.get('aim_src'), fire=s.get('fire'),
                      tgt_steam=s.get('tgt_steam'), tgt_speed=s.get('tgt_speed'), fire_skip=s.get('fire_skip'), end=s.get('end'), inferred_hit=s.get('inferred_hit'),
                      shooter_key=A.player_key(s['steam'], s['name']))
                 for s in res['shots']]
        # slow-motion replays: every flagged shot plus every exact-aim fast-swipe shot
        replays = {}
        want = {f['shot_idx'] for f in flags}
        want |= {k for k, s in enumerate(res['shots'])
                 if s['full_aim'] and not math.isnan(s['speed']) and s['speed'] >= A.FAST_SPEED}
        for f in flags:
            w = f.get('wall')
            if w:
                tm = f['t']
                if w.get('ent'):
                    rep = M.view_replay(d, M.EntView(d, w['client']), tm, w['enemy'], bsp=bsp,
                                        before_ms=min(WALL_MAX_SIDE_MS, tm - w['t'] + WALL_LEAD_MS),
                                        after_ms=min(WALL_MAX_SIDE_MS, w['t_end'] - tm + WALL_TAIL_MS))
                else:
                    rep = M.moment_replay(d, w['client'], tm, w['enemy'], bsp=bsp,
                                          before_ms=min(WALL_MAX_SIDE_MS, tm - w['t'] + WALL_LEAD_MS),
                                          after_ms=min(WALL_MAX_SIDE_MS, w['t_end'] - tm + WALL_TAIL_MS))
                if rep:
                    rep['mark'] = wall_mark(w, tm, ent=bool(w.get('ent')))
                    try:
                        import qla_context as CX
                        rep['ctx'] = CX.build(d, bsp, tmp, w['client'], bool(w.get('ent')), w['enemy'], tm,
                                              (w['t'], w['t_end']), (tm + rep['frames'][0][0], tm + rep['frames'][-1][0]))
                    except Exception:
                        pass
                    replays[f['shot_idx']] = rep
                f.pop('wall', None)
        for P in res['players'].values():
            replays.update(switch_replays(d, bsp, P.get('switch_ex') or [], P['client']))
        for k in sorted(x for x in want if isinstance(x, int)):
            s = res['shots'][k]
            i = d.pov_index.get(s['t'])
            if i is None or s.get('_rail') is None:
                continue
            try:
                replays[str(k)] = M.replay(d, s, i)
            except Exception:
                pass
        import qla_grid as G
        try:
            level_start = int(server.get('g_levelStartTime', '0'))
        except ValueError:
            level_start = 0
        import qla_store as ST
        bots = sorted({A.player_key(i.get('st', ''), A.clean_name(i['n'])) for tl in d.pinfo.values()
                       for _, i in tl if 'skill' in i and i.get('n')})
        try:
            pings = A.player_pings(d)
        except Exception:
            pings = {}
        out = dict(version=VERSION, measure_version=MEASURE_VERSION, movement=res.get('movement'), pings=pings, kill_aims=res.get('kill_aims') or [], ping_version=PING_VERSION, geom_version=qla_bsp.GEOM_VERSION if bsp is not None else None, bots=bots, bot_version=BOT_VERSION, media_version=MEDIA_VERSION, grid_version=G.GRID_VERSION, ws_version=WS_VERSION, wall_version=WALL_VERSION, tb_version=TB_VERSION, switch_version=SWITCH_VERSION, mode_version=MODE_VERSION,
                   base_gametype=res['base_gametype'], slug=slug,
                   sha1=ST.sha1(demo_path), src_size=os.path.getsize(demo_path), level_start=level_start, host=d.hostname, file=os.path.relpath(demo_path, root), map=res['map'], walls=bsp is not None,
                   gametype=res['gametype'], date=date, duration_s=int(res['duration_s']),
                   validation=res['validation'],
                   full_aim_players=[P['name'] for P in res['players'].values() if P['full_aim_snaps'] >= 400],
                   players=players, shots=shots, replays=replays, roster=res['roster'], styles=res['styles'],
                   weapon_shots=res['weapon_shots'], flags=[{k: v for k, v in f.items()} for f in flags])
        out = clean(out)
        # Saved measurements that normal runs never load (keeps memory flat); only later experiments read them.
        # Written first and atomically; if that fails, the result is saved with the previous measurement version so
        # the next run analyzes the demo again (never marked fully measured without its side file).
        try:   # v0.18.15 presentation-only replay metadata (own folder; never affects results or measurements)
            import qla_replaymeta as RM
            mp, msc = RM.map_inputs(out_dir, res['map'])
            RM.write(out_dir, slug, out.get('sha1'), RM.build(res['demo'], replays, mp, msc))
        except Exception:
            pass
        sc_err = write_sidecar(out_dir, slug, res)
        if sc_err:
            out['measure_version'] = MEASURE_VERSION - 1
            out['sidecar_error'] = sc_err
        atomic_json(os.path.join(out_dir, 'data', slug + '.json'), out)
        return slug, out, None
    except Exception as e:  # keep going on bad demos
        return slug, None, '%s: %s' % (type(e).__name__, e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def quarantine(out_dir, path):
    """Moves an unreadable saved result aside (never deletes it)."""
    if READ_ONLY:
        return path
    d = os.path.join(out_dir, 'data_unreadable')
    os.makedirs(d, exist_ok=True)
    dest = os.path.join(d, os.path.basename(path))
    try:
        os.replace(path, dest)
    except OSError:
        pass
    return dest


READ_ONLY = False          # --plan: nothing is written, moved or deleted
NO_CTRL_C = 0x00000200 | 0x08000000 if os.name == 'nt' else 0   # extractor: own process group (Ctrl+C goes to the
                                                                # analyzer, which stops it cleanly), no console window
def load_settings(out_dir):
    try:
        with open(os.path.join(out_dir, 'settings.json'), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def worker_count(out_dir, opts_list, save=True):
    """--workers N sets (and remembers, in qla_reports\\settings.json) how many demos are analyzed at once. Fewer
    workers run cooler and slower. Default: CPU threads - 1, at most 8."""
    st = load_settings(out_dir)
    n = None
    for i, a in enumerate(opts_list):
        if a.startswith('--workers='):
            n = a.split('=', 1)[1]
        elif a == '--workers' and i + 1 < len(opts_list):
            n = opts_list[i + 1]
    if n is not None:
        try:
            n = max(1, min(32, int(n)))
        except ValueError:
            sys.exit('--workers needs a number, e.g.  --workers 3')
        if save and not READ_ONLY and st.get('workers') != n:
            st['workers'] = n
            try:
                atomic_json(os.path.join(out_dir, 'settings.json'), st)
            except OSError:
                pass
        return n, 'set now with --workers (remembered for later runs)'
    if isinstance(st.get('workers'), int) and st['workers'] > 0:
        return st['workers'], 'remembered setting (change with --workers N)'
    return max(1, min(8, (os.cpu_count() or 2) - 1)), 'default (CPU threads - 1, at most 8; change with --workers N)'


def write_progress(out_dir, **kw):
    """qla_reports\\scan_progress.json: where the current or last scan got to (read by --plan)."""
    if READ_ONLY:
        return
    try:
        kw['updated'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        kw['version'] = VERSION
        atomic_json(os.path.join(out_dir, 'scan_progress.json'), kw)
    except OSError:
        pass


def cleanup_leftovers(out_dir):
    """Remove what a forcibly killed run can leave behind: half-written temporary files (never the real ones),
    unfinished MP4s, and this analyzer's own temporary extraction folders older than 12 hours."""
    if READ_ONLY:
        return 0
    n = 0
    for sub in ('data', 'measures'):
        d = os.path.join(out_dir, sub)
        if os.path.isdir(d):
            for f in os.listdir(d):
                if re.search(r'\.json\.tmp\d+$', f):
                    try:
                        os.remove(os.path.join(d, f))
                        n += 1
                    except OSError:
                        pass
    for sub in ('videos', 'clips'):
        d = os.path.join(out_dir, sub)
        if os.path.isdir(d):
            for f in os.listdir(d):
                if f.endswith('.part.mp4'):
                    try:
                        os.remove(os.path.join(d, f))
                        n += 1
                    except OSError:
                        pass
    tdir = tempfile.gettempdir()
    old = time.time() - 12 * 3600
    try:
        for f in os.listdir(tdir):
            p = os.path.join(tdir, f)
            if re.match(r'qla_(p|r|m|c|u|ev|len)?_?[A-Za-z0-9_]{6,}$', f) and os.path.isdir(p) and os.path.getmtime(p) < old:
                shutil.rmtree(p, ignore_errors=True)
                n += 1
    except OSError:
        pass
    return n


def atomic_json(path, obj):
    """Write to a temporary file next to the target, flush to disk, then swap it in: an interrupted run leaves either
    the old file or the new one, never a half-written one."""
    if READ_ONLY:
        return
    tmp = '%s.tmp%d' % (path, os.getpid())
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(obj, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


SIDECAR_FIELDS = dict(
    lg_burst_fields=['t0', 't1', 'snaps', 'hit_snaps', 'target_steam', 'dist', 'target_speed', 'target_vertical',
                     'off_center_deg', 'shooter_speed', 'turn_speed'])


def write_sidecar(out_dir, slug, res):
    """qla_reports\\measures\\<slug>.json: per-burst LG rows and per-snapshot tracking tracks (LG, MG, HMG; exact aim).
    Returns None, or an error text. The file is read back and checked before the result counts as measured."""
    import qla_aim as M
    try:
        players = res['players'].values()
        lgb = {P['key']: P['lg']['bursts'] for P in players if P.get('lg') and P['lg'].get('bursts')}
        tr = {P['key']: P['tracks'] for P in players if P.get('tracks')}
        errs = {P['key']: P['tracks_error'] for P in players if P.get('tracks_error')}
        mv = res.get('movement_side') or dict(available=False, reason='not measured')
        if str(mv.get('reason', '')).startswith('error'):
            errs['movement'] = mv['reason']
        doc = clean(dict(slug=slug, measure_version=MEASURE_VERSION, version=VERSION, lg_bursts=lgb,
                         track_fields=list(M.TRACK_FIELDS), tracks=tr, track_errors=errs, movement=mv, **SIDECAR_FIELDS))
        d = os.path.join(out_dir, 'measures')
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, slug + '.json')
        atomic_json(path, doc)
        with open(path, encoding='utf-8') as f:
            back = json.load(f)
        if back.get('measure_version') != MEASURE_VERSION or len(back.get('tracks') or {}) != len(tr) or \
                bool((back.get('movement') or {}).get('available')) != bool(mv.get('available')):
            return 'side file did not read back correctly'
        if errs:
            return 'saved measurements failed: ' + '; '.join(errs.values())[:200]
        return None
    except Exception as ex:
        return '%s: %s' % (type(ex).__name__, ex)


def sidecar_ok(out_dir, r):
    """Quick check (reads only the start of the file) that a result's side file exists, was fully written (atomic
    writes guarantee whole files) and matches the result's measurement version."""
    try:
        with open(os.path.join(out_dir, 'measures', r['slug'] + '.json'), encoding='utf-8') as f:
            head = f.read(400)
        m = re.search(r'"measure_version":\s*(\d+)', head)
        return bool(m) and int(m.group(1)) == r.get('measure_version')
    except (OSError, KeyError):
        return False


def replay_meta_one(demo_path, root, out_dir, exe, slug, sha1):
    """--refresh-replays: re-read one demo only to add weapon metadata to its stored replays. Reads the saved result
    (never writes it); writes only qla_reports\\replay_meta\\<slug>.json."""
    import qla_replaymeta as RM
    tmp = tempfile.mkdtemp(prefix='qla_m_')
    try:
        with open(os.path.join(out_dir, 'data', slug + '.json'), encoding='utf-8') as f:
            r = json.load(f)
        local = os.path.join(tmp, 'demo' + os.path.splitext(demo_path)[1].lower())
        shutil.copyfile(demo_path, local)
        subprocess.run([exe, local, tmp], capture_output=True, timeout=600, creationflags=NO_CTRL_C)
        d = A.Demo(tmp, local)
        mp, msc = RM.map_inputs(out_dir, r.get('map'))
        meta = RM.build(d, r.get('replays') or {}, mp, msc)
        RM.write(out_dir, slug, sha1, meta)
        st = {k: ('refreshed' if k in meta else 'fingerprint mismatch (no exact match; plays as before)')
              for k in (r.get('replays') or {})}
        return slug, len(meta), len(r.get('replays') or {}), None, st
    except Exception as ex:
        return slug, 0, 0, '%s: %s' % (type(ex).__name__, ex), {}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def write_refresh_manifest(out_dir, rows, video_log):
    """qla_reports\\replay_refresh_<date>.csv: per replay, what the refresh did to its weapon details and its video,
    so it can be checked that only presentation changed."""
    vids = {(v[0], str(v[1])): v for v in video_log}
    path = os.path.join(out_dir, 'replay_refresh_%s.csv' % datetime.now().strftime('%Y-%m-%d_%H%M'))
    try:
        import csv
        with open(path, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['Demo', 'Replay key', 'Weapon details', 'Old video', 'New video', 'Video status'])
            seen = set()
            for slug, key, status in rows:
                v = vids.get((slug, str(key)))
                seen.add((slug, str(key)))
                w.writerow([slug, key, status, v[2] if v else '', v[3] if v else '', v[4] if v else 'no flagged video'])
            for (slug, key), v in vids.items():
                if (slug, key) not in seen:
                    w.writerow([slug, key, 'not part of this refresh', v[2], v[3], v[4]])
        print('Replay refresh manifest: %s' % path)
    except OSError as ex:
        print('Replay refresh manifest not written (%s).' % ex)


def replay_refresh_targets(results, out_dir, everything=False):
    """Demos whose replays lack current weapon metadata. By default only those with flagged moments (the replays and
    videos reviewers use); with everything=True every demo that has replays."""
    import qla_replaymeta as RM
    out = []
    for r in results:
        if r.get('_missing') or not r.get('replays'):
            continue
        if not everything and not r.get('flags'):
            continue
        if len(RM.load(out_dir, r)) == len(r['replays']):
            continue
        out.append(r)
    return out


def measure_refresh(results, root, out_dir=None):
    """Cached results without the current saved measurements, wall checks or not (no map, old version, side file
    missing or damaged): (to analyze again, demo file gone). Gone ones keep older measurements and are left out of
    measurement comparisons."""
    redo, gone = [], []
    for r in results:
        if r.get('measure_version') != MEASURE_VERSION or (out_dir and not sidecar_ok(out_dir, r)):
            ok = not r.get('_missing') and os.path.exists(os.path.join(root, r['file']))
            (redo if ok else gone).append(r)
    return redo, gone


def plan_report(out_dir, demos, results, todo, adds, same, kept, workers, wsrc, unreadable, changed):
    """--plan: what a run would do now. Strictly read-only (READ_ONLY is set: no result, side file, setting,
    progress file, map cache or video is written, moved or deleted)."""
    import qla_grid as G
    import qla_media as MD_
    live = [r for r in results if not r.get('_missing')]
    quick = [
        ('read player rosters', sum(1 for r in live if 'roster' not in r)),
        ('read pings (Clan Arena)', sum(1 for r in live if r.get('ping_version') != PING_VERSION and 'Clan Arena' in (
            str(r.get('base_gametype') or '') + str(r.get('gametype') or '')))),
        ('update newer checks', sum(1 for r in live if r.get('grid_version') != G.GRID_VERSION or
                                    r.get('ws_version') != WS_VERSION or r.get('tb_version') != TB_VERSION or
                                    r.get('switch_version') != SWITCH_VERSION or
                                    (r.get('wall_version') != WALL_VERSION and r.get('walls')))),
        ('add context to through-wall moments', sum(1 for r in live if ctx_jobs(r))),
        ('read game modes and bots', sum(1 for r in live if r.get('mode_version') != MODE_VERSION or
                                         r.get('bot_version') != BOT_VERSION)),
    ]
    tmp_files = sum(1 for sub in ('data', 'measures') if os.path.isdir(os.path.join(out_dir, sub))
                    for f in os.listdir(os.path.join(out_dir, sub)) if re.search(r'\.json\.tmp\d+$', f))
    part = sum(1 for sub in ('videos', 'clips') if os.path.isdir(os.path.join(out_dir, sub))
               for f in os.listdir(os.path.join(out_dir, sub)) if f.endswith('.part.mp4'))
    clips_cut = []
    incomplete = MD_.check_videos(out_dir, move=False, report=clips_cut)
    prog = {}
    try:
        with open(os.path.join(out_dir, 'scan_progress.json'), encoding='utf-8') as f:
            prog = json.load(f)
    except (OSError, ValueError):
        pass
    spd = prog.get('sec_per_demo_per_worker')
    per = float(spd) if spd else 12.0
    n_full = len(todo)
    n_quick = sum(n for _, n in quick)
    hours = (n_full * per + n_quick * 1.5) / workers / 3600.0
    gone = adds.get('_gone', 0)
    current = len([r for r in results if not r.get('_missing')])
    L = ['', '=' * 72, 'SCAN PLAN (read only; nothing was changed)', '=' * 72,
         'Demo files found:                        %d' % len(demos),
         'Identical copies (skipped, never redone): %d' % same,
         'Saved results that are complete and current: %d' % current,
         'Saved results whose demo is gone (kept):  %d%s' % (kept, ('; %d of them have older measurements and are left '
                                                                    'out of measurement comparisons' % gone) if gone else ''),
         '', 'FULL ANALYSIS NEEDED: %d demos' % n_full]
    labels = [('initial', 'never analyzed, changed, or result unreadable'),
              ('map now available', 'map has turned up since (wall checks added)'),
              ('wall-check demos from an older version', 'wall-check demos analyzed by an older version'),
              ('older saved measurements', 'older saved measurements (no wall checks)'),
              ('side file missing or damaged', 'measurement side file missing or damaged'),
              ('flagged moments from an older version', 'flagged moments from an older version')]
    for k, lab in labels:
        if adds.get(k):
            L.append('  %-52s %d' % (lab, adds[k]))
    if unreadable or changed:
        L.append('    (included above: %d unreadable saved results, %d demos changed since analyzed)' % (
            len(unreadable), changed))
    L += ['', 'QUICK ONE-TIME UPDATES on saved results (no full analysis):']
    L += ['  %-52s %d' % (k, n) for k, n in quick if n] or ['  none']
    # v0.18.15 replay display coverage (read only)
    import qla_replaymeta as RM_
    rp_demos = [r for r in live if r.get('replays')]
    n_rep = sum(len(r['replays']) for r in rp_demos)
    flag_rep = sum(1 for r in rp_demos for f in r.get('flags') or [] if str(f.get('shot_idx')) in r['replays'])
    with_meta = sum(len(RM_.load(out_dir, r)) for r in rp_demos)
    ev_rep = 0
    evd = os.path.join(out_dir, 'evidence')
    if os.path.isdir(evd):
        for fn in os.listdir(evd):
            if fn.endswith('.json'):
                try:
                    with open(os.path.join(evd, fn), encoding='utf-8') as fh:
                        ev_rep += sum(1 for it in (json.load(fh).get('items') or []) if it.get('replay'))
                except (OSError, ValueError, AttributeError):
                    pass
    vids = len([f for f in os.listdir(os.path.join(out_dir, 'videos'))
                if f.endswith('.mp4')]) if os.path.isdir(os.path.join(out_dir, 'videos')) else 0
    L += ['', 'REPLAY DISPLAY (weapon and map details; display only):',
          '  demos with replays: %d; replays: %d; flagged-moment replays: %d; strongest-moment evidence replays: %d'
          % (len(rp_demos), n_rep, flag_rep, ev_rep),
          '  replays with weapon details already: %d; without: %d; MP4 videos now: %d (flagged-moment videos are '
          'remade with the new display once their replays have weapon details)' % (with_meta, n_rep - with_meta, vids),
          '  --refresh-replays would read %d demos (those with flagged moments); --refresh-replays=all would read %d'
          % (len(replay_refresh_targets(live, out_dir)), len(replay_refresh_targets(live, out_dir, True)))]
    L += ['', 'Each demo is counted once: a demo needing full analysis is not also counted in the quick updates.',
          '', 'Leftovers from interrupted runs (removed at the start of the next normal run):',
          '  half-written temporary result files: %d; unfinished video files: %d; incomplete videos (moved aside and '
          'made again): %d; gameplay clips that look cut off (only reported, never moved): %d' % (
              tmp_files, part, incomplete, len(clips_cut)),
          '', 'Workers: %d (%s)' % (workers, wsrc),
          'Estimated time: about %.1f hours (%s s per demo per worker%s)' % (
              hours, ('%.1f' % per), ', measured in the last scan' if spd else ', a typical value: no scan measured yet'),
          'Last scan: %s' % (('%s, %s (%s demos finished, %s failed%s)' % (
              prog.get('status'), prog.get('updated'), prog.get('done'), prog.get('failed'),
              (', %s stopped part-way, %s not started' % (prog.get('interrupted'), prog.get('not_started'))
               if prog.get('status') == 'interrupted' else ''))) if prog else 'no record'),
          '', 'To run it:  py run_analyzer.py' + ('' if 'remembered' in wsrc or 'default' in wsrc else ' --workers %d' % workers),
          '=' * 72]
    print('\n'.join(L))
    return 0


def split_bot_games(results, keep=False):
    """Games with the game's own bots. Returns (results to use, bot games). Bots are recognised by the bot setting
    in their player info, or by no Steam ID plus a stock bot name. Without keep, those games are left out entirely;
    with keep, only the bots (and any flags on them) are removed. Nothing is changed on disk."""
    import qla_analyze as A_
    bot_games = []
    for r in results:
        b = set(r.get('bots') or []) | {p['key'] for p in r.get('players') or []
                                        if A_.is_probable_bot(p['key'], p.get('name'))}
        r['_bots'] = sorted(b)
        named = {p['key']: p.get('name', p['key']) for p in r.get('players') or [] if p['key'] in b}
        r['_botnames'] = sorted(set(named.values()) | {k.split(':', 1)[-1].capitalize() for k in b if k not in named})
        if b:
            bot_games.append(r)
    if keep:
        for r in bot_games:
            r['players'] = [p for p in r['players'] if p['key'] not in r['_bots']]
            r['flags'] = [f for f in r['flags'] if f.get('key') not in r['_bots']]
        return results, bot_games
    ids = {id(r) for r in bot_games}
    return [r for r in results if id(r) not in ids], bot_games


def stale_media(r):
    """Result made before v0.18 with a through-wall flagged moment (older rules, shorter clips, no stored times)."""
    return r.get('media_version') != MEDIA_VERSION and any(
        str(f.get('shot_idx', ''))[:1] in ('w', 'x') for f in r.get('flags') or [])


def cache_still_valid(r, path, cache, verify=False):
    """Is a saved result still about this exact demo file? Size first (free), then the stored SHA-1 fingerprint when
    the file is newer than the result or --verify is given. Rewrites the result's size/fingerprint if confirmed."""
    import qla_store as ST
    try:
        size = os.path.getsize(path)
        newer = os.path.getmtime(path) > os.path.getmtime(cache)
    except OSError:
        return False
    if r.get('src_size') is not None and r['src_size'] != size:
        return False
    if not (newer or verify or r.get('src_size') is None):
        return True
    if not r.get('sha1'):
        return not newer and not verify   # nothing to compare against: keep the old rule
    same = ST.sha1(path) == r['sha1']
    if same and r.get('src_size') != size:
        r['src_size'] = size
        try:
            atomic_json(cache, r)
        except OSError:
            pass
    return same


def write_csv(players, alts, path):
    """players.csv: one row per player for spreadsheets (Excel opens it directly)."""
    import csv
    import qla_online as ON
    rows = []
    for P in players.values():
        sc = P.get('score') or {}
        top = sc.get('top') or {}
        mm = ON.main_mode(((P.get('online') or {}).get('ratings')) or {})
        leads = P.get('style_leads') or []
        rows.append([P['name'], P.get('steam', ''), '; '.join(sorted(P['names'] - {P['name']})), P.get('status', ''),
                     sc.get('tier', 'Not enough data'), top.get('label', '') if sc.get('tier', 'Normal') != 'Normal' else '',
                     sc.get('strength') or '', P['demos'], round(P.get('fa_secs', 0) / 60.0, 1),
                     '%s %s (%s games)' % (ON.MODES.get(mm[0], mm[0]), mm[1], mm[2]) if mm else '',
                     sum(1 for x in leads if x['level'] == 'Strong'), sum(1 for x in leads if x['level'] == 'Possible'),
                     ((P.get('change') or {}).get('level') or ''),
                     'players/%s.html' % R.player_slug(P)])
    order = {'High': 0, 'Elevated': 1, 'Watch': 2, 'Normal': 3}
    rows.sort(key=lambda x: (order.get(x[4], 4), -x[7], x[0].lower()))
    try:
        with open(path, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['Name', 'Steam ID', 'Other names', 'Review status (players.txt)', 'Flag level', 'Top finding',
                        'Strength', 'Demos', 'Exact-aim minutes', 'QLStats main mode rating',
                        'Strong second-account leads', 'Possible second-account leads', 'Change over time', 'Player page'])
            w.writerows(rows)
    except OSError as ex:
        print('  players.csv not written (%s); close it in Excel and run again.' % ex)


def main():
    try:
        _main()
    except (KeyboardInterrupt, ScanInterrupted) as ex:
        st = ex.args[0] if isinstance(ex, ScanInterrupted) and ex.args else None
        print('\nStopped by Ctrl+C. Every demo that finished is saved; run the same command again to continue '
              'where it left off%s.' % ((' (%d finished in this step, %d stopped part-way and will be redone, %d not '
                                         'started)' % (st['done'], st['interrupted'], st['not_started'])) if st else ''))
        sys.exit(130)


def _main():
    global READ_ONLY
    argv = sys.argv[1:]
    skip_next = {i + 1 for i, a in enumerate(argv) if a == '--workers'}
    args = [a for i, a in enumerate(argv) if not a.startswith('--') and i not in skip_next]
    opts = {a for a in argv if a.startswith('--')}
    READ_ONLY = '--plan' in opts
    startup_check()
    root = os.path.abspath(args[0]) if len(args) > 0 else os.path.join(desktop(), 'demos')
    out_dir = os.path.abspath(args[1]) if len(args) > 1 else os.path.join(desktop(), 'qla_reports')
    if not os.path.isdir(root):
        sys.exit('Demo folder not found: ' + root)
    # keep the reports and the demos apart: clips in the reports folder are .dm_91 files too
    rn, on = os.path.normcase(root), os.path.normcase(out_dir)
    if rn == on or rn.startswith(on + os.sep):
        sys.exit('The demo folder is inside the reports folder:\n  demos:   %s\n  reports: %s\n'
                 'Use separate folders, e.g. Desktop\\demos and Desktop\\qla_reports.' % (root, out_dir))
    skip_dir = on if on.startswith(rn + os.sep) else None
    if not READ_ONLY:
        for sub in ('data', 'demos'):
            os.makedirs(os.path.join(out_dir, sub), exist_ok=True)
    exe = extractor()
    print('Program:  %s\nDemos:    %s\nReports:  %s' % (HERE, root, out_dir))
    import qla_pool
    workers, wsrc = worker_count(out_dir, argv)
    qla_pool.WORKERS = workers
    print('Workers:  %d (%s)' % (workers, wsrc))
    if READ_ONLY:
        print('PLAN ONLY (--plan): nothing will be analyzed, written, moved or deleted.')
    else:
        n = cleanup_leftovers(out_dir)
        if n:
            print('Removed %d leftover temporary files or folders from an interrupted run.' % n)
        import qla_media as MD_
        cl = []
        bad = MD_.check_videos(out_dir, report=cl)
        if bad:
            print('%d videos were unfinished (a render was interrupted): moved to qla_reports\\old_media and they '
                  'will be made again.' % bad)
        if cl:
            print('%d gameplay clips look cut off (a recording was interrupted?). They were left in place; delete '
                  'and record them again if they do not play:\n  %s' % (len(cl), '\n  '.join(cl[:10])))
    demos = []
    for dp, dns, fs in os.walk(root):
        if skip_dir and (os.path.normcase(dp) == skip_dir or os.path.normcase(dp).startswith(skip_dir + os.sep)):
            dns[:] = []
            continue
        demos += [os.path.join(dp, f) for f in fs if f.lower().endswith(EXTS)]
    demos.sort()
    if skip_dir:
        print('Note: the reports folder is inside the demo folder; its clips are skipped (separate folders are safer).')
    print('Found %d demos in %s' % (len(demos), root))
    results, todo = [], []
    verify = '--verify' in opts
    changed = 0
    unreadable = []
    for p in demos:
        slug = slugify(p, root)
        cache = os.path.join(out_dir, 'data', slug + '.json')
        if os.path.exists(cache):
            try:
                with open(cache, encoding='utf-8') as f:
                    r = json.load(f)
                if r.get('version') in COMPATIBLE and cache_still_valid(r, p, cache, verify):
                    results.append(r)
                    continue
                changed += int(r.get('version') in COMPATIBLE)
            except ValueError:
                unreadable.append(quarantine(out_dir, cache))
            except OSError:
                pass
        todo.append(p)
    if unreadable:
        print('%d saved results could not be read (damaged, e.g. by a crash in an older version): moved to '
              'qla_reports\\data_unreadable and analyzing those demos again.' % len(unreadable))
    if changed:
        print('%d demo%s changed since they were analyzed (different file under the same name): analyzing again.' % (
            changed, '' if changed == 1 else 's'))
    import qla_store as ST
    store = ST.DemoStore(root, out_dir)
    # results of demos no longer in the folder are kept (their demo may be in the archive, or simply deleted)
    have = {r['slug'] for r in results} | {slugify(p, root) for p in todo}
    kept = 0
    for f in (os.listdir(os.path.join(out_dir, 'data')) if os.path.isdir(os.path.join(out_dir, 'data')) else []):
        if not f.endswith('.json') or f[:-5] in have:
            continue
        try:
            with open(os.path.join(out_dir, 'data', f), encoding='utf-8') as fh:
                r = json.load(fh)
            if r.get('version') in COMPATIBLE:
                r['_missing'] = not store.available(r)
                results.append(r)
                kept += 1
        except ValueError:
            quarantine(out_dir, os.path.join(out_dir, 'data', f))
            print('A saved result could not be read and its demo is no longer in the folder: moved %s to '
                  'qla_reports\\data_unreadable.' % f)
        except OSError:
            pass
    # fingerprints for identical files
    known = {}
    for r in results:
        if not r.get('sha1'):
            p = os.path.join(root, r['file'])
            if os.path.exists(p):
                r['sha1'] = ST.sha1(p)
                try:
                    atomic_json(os.path.join(out_dir, 'data', r['slug'] + '.json'), r)
                except OSError:
                    pass
        if r.get('sha1'):
            known[r['sha1']] = r['slug']
    same = 0
    for p in list(todo):
        h = ST.sha1(p)
        if h in known:
            todo.remove(p)
            same += 1
        else:
            known[h] = slugify(p, root)
    adds = dict(initial=len(todo))
    print('%d already analyzed, %d to analyze%s%s' % (
        len(results) - kept, len(todo), ('; %d kept from demos no longer in the folder' % kept) if kept else '',
        ('; %d identical copies skipped' % same) if same else ''))
    errors = []
    t0 = time.time()
    sources = map_sources()
    print('Map sources found: %d (for wallhack checks)' % len([x for x in sources if os.path.exists(x)]))
    try:
        if READ_ONLY:
            raise RuntimeError('not read in --plan')
        mats = qla_bsp.see_through_scripts(sources, os.path.join(out_dir, 'maps', '_materials.json'))
        print('Map materials: %d texture scripts read, %d of them see-through (fences, grates, glass); textures '
              'without a script are judged by name.' % (len(mats), sum(1 for v in mats.values() if v)))
    except Exception as ex:
        print('Map materials: could not read texture scripts (%s); textures are judged by name.' % ex)
    # demos analyzed without their map get the wall checks once the map turns up (Workshop or ql_maps)
    nomap = {}
    for r in results:
        if not r.get('walls') and r.get('map') and os.path.exists(os.path.join(root, r['file'])):
            nomap.setdefault(r['map'].lower(), []).append(r)
    found = [m for m in nomap if (os.path.exists(os.path.join(out_dir, 'maps', m + '.bsp')) if READ_ONLY
                                  else map_available(m, sources, out_dir))]
    if found:
        redo = [r for m in found for r in nomap[m]]
        adds['map now available'] = len(redo)
        print('Maps now available for %d demos analyzed without them (%s): re-checking those demos.' % (
            len(redo), ', '.join(sorted(found)[:8]) + (' ...' if len(found) > 8 else '')))
        ids = {id(r) for r in redo}
        results = [r for r in results if id(r) not in ids]
        todo += [os.path.join(root, r['file']) for r in redo]
    # v0.18.4 map materials: fences, grates and glass are see-through, and a sliver of a player counts as seen.
    # Every demo with wall checks is analyzed once more, so all players are measured the same way.
    if '--no-geometry-refresh' not in opts:
        redo = [r for r in results if r.get('walls') and (r.get('geom_version') != qla_bsp.GEOM_VERSION
                                                          or r.get('measure_version') != MEASURE_VERSION)
                and os.path.exists(os.path.join(root, r['file']))]
        adds['wall-check demos from an older version'] = len(redo)
        if redo:
            print('%d demos with wall checks were analyzed by an earlier version (older wall rules, or without the '
                  'extra measurements saved since 0.18.7): analyzing them again once (skip with --no-geometry-refresh).'
                  % len(redo))
            ids = {id(r) for r in redo}
            results = [r for r in results if id(r) not in ids]
            todo += [os.path.join(root, r['file']) for r in redo]
    # v0.18.10: every demo gets the current saved measurements (shot direction, kill offsets), wall checks or not,
    # so players are never compared on different coverage because of which version analyzed their demos.
    if '--no-measure-refresh' not in opts:
        redo, gone = measure_refresh(results, root, out_dir)
        gone = len(gone)
        adds['side file missing or damaged'] = sum(1 for r in redo if r.get('measure_version') == MEASURE_VERSION)
        adds['older saved measurements'] = len(redo) - adds['side file missing or damaged']
        adds['_gone'] = gone
        if redo:
            print('%d demos were analyzed before the current saved measurements (version %d) or their side file is '
                  'missing or damaged: analyzing them again once (skip with --no-measure-refresh).' % (len(redo), MEASURE_VERSION))
            ids = {id(r) for r in redo}
            results = [r for r in results if id(r) not in ids]
            todo += [os.path.join(root, r['file']) for r in redo]
        if gone:
            print('%d earlier-analyzed demos are no longer in the demo folder, so they keep older measurements; '
                  'later comparisons leave them out.' % gone)
    # through-wall flagged moments from older versions: analyze those demos once more (see MEDIA_VERSION)
    if '--no-refresh' not in opts:
        redo = [r for r in results if stale_media(r) and os.path.exists(os.path.join(root, r['file']))]
        adds['flagged moments from an older version'] = len(redo)
        if redo:
            print('%d demos have through-wall flagged moments from an older version: analyzing them again once, so '
                  'their flags follow the current rules and their clips and replays are full length '
                  '(skip with --no-refresh).' % len(redo))
            ids = {id(r) for r in redo}
            results = [r for r in results if id(r) not in ids]
            todo += [os.path.join(root, r['file']) for r in redo]
    if READ_ONLY:
        return plan_report(out_dir, demos, results, todo, adds, same, kept, workers, wsrc, unreadable, changed)
    prog = dict(status='running', started=datetime.now().strftime('%Y-%m-%d %H:%M:%S'), workers=workers,
                to_analyze=len(todo), done=0, failed=0)
    write_progress(out_dir, **prog)
    state = dict(i=0)

    def got(p, fut):
        state['i'] += 1
        i = state['i']
        try:
            slug, r, err = fut.result()
        except Exception as ex:
            slug, r, err = None, None, '%s: %s' % (type(ex).__name__, ex)
        if err:
            errors.append((p, err))
            prog['failed'] += 1
            print('  [%d/%d] FAILED %s: %s' % (i, len(todo), os.path.basename(p), err))
        else:
            results.append(r)
            prog['done'] += 1
            el = time.time() - t0
            left = el / i * (len(todo) - i)
            ws = sorted((r.get('weapon_shots') or {}).items(), key=lambda kv: -kv[1])
            print('  [%d/%d] %s  (shots: %s; %d flags)  ~%s left' % (
                i, len(todo), os.path.basename(p),
                ', '.join('%s %d' % kv for kv in ws[:6]) or 'none', len(r['flags']),
                ('%d min' % round(left / 60)) if left >= 90 else ('%d s' % left)))
        if i % 20 == 0 or i == len(todo):
            prog['sec_per_demo_per_worker'] = round((time.time() - t0) * workers / i, 2)
            write_progress(out_dir, **prog)
    try:
        run_pool(analyze_one, [(p, (p, root, out_dir, exe, sources)) for p in todo], workers, got)
    except ScanInterrupted as ex:
        st = ex.args[0]
        prog.update(status='interrupted', interrupted=st['interrupted'], not_started=st['not_started'])
        write_progress(out_dir, **prog)
        print('\nStopped: %d demos finished and saved in this run, %d failed, %d stopped part-way or about to start '
              '(redone next time), %d not started. Run the same command again to continue.' % (
                  prog['done'], prog['failed'], st['interrupted'], st['not_started']))
        if st.get('left_running'):
            print('Warning: %d worker processes did not stop; close this window to end them.' % st['left_running'])
        sys.exit(130)
    prog['status'] = 'analysis finished; updating reports'
    write_progress(out_dir, **prog)
    if any(o.startswith('--refresh-replays') for o in opts):
        everything = '--refresh-replays=all' in opts
        need = replay_refresh_targets(results, out_dir, everything)
        print('Adding weapon information to the stored replays of %d demos (%s; display only, results unchanged)...' % (
            len(need), 'every demo with replays' if everything else 'demos with flagged moments'))
        tr0 = time.time()
        rc = dict(k=0, matched=0, total=0, failed=0)
        rm_rows = []
        need_ids = {id(r) for r in need}
        for r in results:
            if r.get('replays') and id(r) not in need_ids:
                for k in r['replays']:
                    rm_rows.append([r['slug'], k, 'skipped (already current or outside the chosen scope)'])

        def got_rm(j, f):
            slug, mt, tot, err, st = f.result()
            for k, v in st.items():
                rm_rows.append([slug, k, v])
            if err:
                rm_rows.append([slug, '', 'failed: ' + err])
            rc['k'] += 1
            rc['matched'] += mt
            rc['total'] += tot
            if err:
                rc['failed'] += 1
                print('  could not add weapon information to %s: %s' % (slug, err))
            if rc['k'] % 50 == 0 or rc['k'] == len(need):
                el = time.time() - tr0
                print('  [%d/%d]  ~%d min left' % (rc['k'], len(need), round(el / rc['k'] * (len(need) - rc['k']) / 60)))
        run_pool(replay_meta_one, [(j, (store.path(r), root, out_dir, exe, r['slug'], r.get('sha1')))
                                   for j, r in enumerate(need)], workers, got_rm)
        if need:
            print('Weapon information added to %d of %d replays (%d demos failed; their replays play as before). '
                  '%.1f s per demo.' % (rc['matched'], rc['total'], rc['failed'], (time.time() - tr0) * workers / len(need)))
    need = [r for r in results if 'roster' not in r and not r.get('_missing')]
    if need:
        print('Reading player rosters from %d earlier-analyzed demos (one time, quick)...' % len(need))
        paths = {r['slug']: store.path(r) for r in need}
        got = {}
        run_pool(roster_only, [(sl, (p, root, out_dir, exe)) for sl, p in paths.items()], workers,
                 lambda sl, f: got.__setitem__(sl, f.result()[1]))
        for r in need:
            r['roster'] = got.get(r['slug']) or {}
            try:
                path = os.path.join(out_dir, 'data', r['slug'] + '.json')
                mt = os.path.getmtime(path)
                atomic_json(path, r)
                os.utime(path, (mt, mt))
            except OSError:
                pass
    need = [r for r in results if r.get('ping_version') != PING_VERSION and not r.get('_missing')
            and 'Clan Arena' in (str(r.get('base_gametype') or '') + str(r.get('gametype') or ''))]
    if need:
        print('Reading player pings from %d earlier-analyzed Clan Arena demos (one time, quick)...' % len(need))
        def got_ping(k, f):
            r = need[k]
            _, pg = f.result()
            if pg is None:
                return
            r['pings'], r['ping_version'] = pg, PING_VERSION
            try:
                atomic_json(os.path.join(out_dir, 'data', r['slug'] + '.json'), r)
            except OSError:
                pass
        run_pool(pings_only, [(k, (store.path(r), root, out_dir, exe)) for k, r in enumerate(need)], workers, got_ping)
    import qla_grid as G
    need = [r for r in results if (r.get('grid_version') != G.GRID_VERSION or r.get('ws_version') != WS_VERSION
                                   or (r.get('wall_version') != WALL_VERSION and r.get('walls'))
                                   or r.get('tb_version') != TB_VERSION or r.get('switch_version') != SWITCH_VERSION)
            and not r.get('_missing')]
    if need:
        print('Updating new and fixed checks on %d demos (one time, much faster than a full run)...' % len(need))
        t1 = time.time()
        cnt = dict(k=0)

        def got_update(j, f):
            r = need[j]
            cnt['k'] += 1
            k = cnt['k']
            slug, got = f.result()
            if got is not None:
                gv = r.get('grid_version') != G.GRID_VERSION
                for pl in r['players']:
                    o = got.get(pl['key'], {})
                    if gv:
                        pl['grid'] = o.get('grid')
                    if 'wallshot' in o:
                        pl['wallshot'] = o['wallshot']
                        pl['events'] = [e for e in pl.get('events') or [] if e['type'] != 'wallshot'] + o['ws_events']
                    if r.get('switch_version') != SWITCH_VERSION and 'switch' in o:
                        pl['switch'], pl['switch_ex'] = o['switch'], o['switch_ex']
                        r.setdefault('replays', {}).update(o.get('switch_replays') or {})
                    if r.get('tb_version') != TB_VERSION and 'rail' in o:
                        pl['rail'] = o['rail']
                        pl['events'] = [e for e in pl.get('events') or [] if e['type'] != 'edge'] + o['edge_events']
                    if r.get('wall_version') != WALL_VERSION and r.get('walls'):
                        pl['walls'] = o.get('walls', pl.get('walls'))
                        pl['walls_ent'] = o.get('walls_ent')
                        pl['events'] = [e for e in pl.get('events') or [] if e['type'] not in ('wall', 'wallx')] \
                            + o.get('wall_events', []) + o.get('wallx_events', [])
                r['grid_version'] = G.GRID_VERSION
                r['wall_version'] = WALL_VERSION
                r['tb_version'] = TB_VERSION
                r['switch_version'] = SWITCH_VERSION
                r['ws_version'] = WS_VERSION
                try:
                    atomic_json(os.path.join(out_dir, 'data', r['slug'] + '.json'), r)
                except OSError:
                    pass
            if k % 50 == 0 or k == len(need):
                el = time.time() - t1
                print('  [%d/%d]  ~%s left' % (k, len(need), '%d min' % round(el / k * (len(need) - k) / 60)))
        run_pool(update_one, [(j, (store.path(r), root, out_dir, exe, sources,
                                   r.get('grid_version') != G.GRID_VERSION, r.get('ws_version') != WS_VERSION,
                                   r.get('wall_version') != WALL_VERSION and bool(r.get('walls')),
                                   r.get('tb_version') != TB_VERSION, r.get('switch_version') != SWITCH_VERSION))
                       for j, r in enumerate(need)], workers, got_update)
    # evidence context for through-wall moments analyzed before v0.18.1: read those demos again (no re-analysis)
    need = [(r, ctx_jobs(r)) for r in results if not r.get('_missing')]
    need = [(r, j) for r, j in need if j and os.path.exists(store.path(r) or '')]
    if need:
        print('Adding sound, teammate and weapon-effect context to through-wall moments in %d demos (one time)...' % len(need))
        t1 = time.time()
        cnt = dict(k=0)

        def got_ctx(j, f):
            r = need[j][0]
            cnt['k'] += 1
            k = cnt['k']
            _, got = f.result()
            for key, ctx in (got or {}).items():
                r['replays'][key]['ctx'] = ctx
            if got:
                try:
                    atomic_json(os.path.join(out_dir, 'data', r['slug'] + '.json'), r)
                except OSError:
                    pass
            if k % 50 == 0 or k == len(need):
                el = time.time() - t1
                print('  [%d/%d]  ~%s left' % (k, len(need), '%d min' % round(el / k * (len(need) - k) / 60)))
        run_pool(ctx_one, [(j, (store.path(r), root, out_dir, exe, sources, jb)) for j, (r, jb) in enumerate(need)],
                 workers, got_ctx)
    need = [r for r in results if (r.get('mode_version') != MODE_VERSION or r.get('bot_version') != BOT_VERSION)
            and not r.get('_missing')]
    if need:
        print('Reading game modes and in-game bots from %d demos (one time, quick)...' % len(need))
        def got_meta(j, f):
            r, m = need[j], f.result()
            if not m:
                return
            if r.get('mode_version') != MODE_VERSION:
                r['base_gametype'] = m['base']
                r['gametype'] = m['mode']
                if not r.get('level_start'):
                    r['level_start'], r['host'] = m['level_start'], m['host']
                r['mode_version'] = MODE_VERSION
            if r.get('bot_version') != BOT_VERSION:
                r['bots'] = m.get('bots') or []
                r['bot_version'] = BOT_VERSION
            try:
                atomic_json(os.path.join(out_dir, 'data', r['slug'] + '.json'), r)
            except OSError:
                pass
        run_pool(meta_one, [(j, (store.path(r), exe)) for j, r in enumerate(need)], workers, got_meta)
    results = [restore(r) for r in results]
    dup = ST.mark_duplicates(results)
    if dup['identical'] or dup['extra_views']:
        print('Same games: %d matches; %d demos are extra views of a match already seen (each player counted once '
              'per match); %d identical copies.' % (dup['matches'], dup['extra_views'], dup['identical']))
    results = [r for r in results if not r['_dup']]
    # the game's own bots (practice matches): never scored, never a baseline, never flagged. Games with bots in
    # them are left out entirely unless --keep-bot-games (bots move in ways that can skew the humans' numbers too)
    results, bot_games = split_bot_games(results, '--keep-bot-games' in opts)
    if bot_games:
        names = sorted({n for r in bot_games for n in r['_botnames']})
        if '--keep-bot-games' in opts:
            print('In-game bots: %d game(s) had bots (%s); the bots are left out, the human players kept '
                  '(--keep-bot-games).' % (len(bot_games), ', '.join(names[:10])))
        else:
            print('In-game bots: %d game(s) had the game\'s own bots (%s) and are left out of every check, score and '
                  'page (practice, not real matches). Listed in bot_games.txt; use --keep-bot-games to keep the '
                  'human players from those games.' % (len(bot_games), ', '.join(names[:10])))
        try:
            with open(os.path.join(out_dir, 'bot_games.txt'), 'w', encoding='utf-8') as fh:
                fh.write('Games with the game\'s own bots (%s)\n\n' % (
                    'bots left out' if '--keep-bot-games' in opts else 'whole game left out'))
                for r in sorted(bot_games, key=lambda r: r['file']):
                    fh.write('%s\tbots: %s\n' % (r['file'], ', '.join(r['_botnames'])))
        except OSError:
            pass
    import qla_dashboard as D
    import qla_evidence as E
    import qla_video as V
    if '--no-videos' in opts:
        print('Skipping MP4 videos (--no-videos).')
        V.available = lambda: False
    elif not V.available():
        print('\nTip: for MP4 replay videos run:  py -m pip install pillow imageio-ffmpeg')
    else:
        print('Rendering MP4 replays for flagged moments...')
        E.flag_videos(results, out_dir)
    players = R.aggregate(results)
    import qla_players
    labels, labels_path = qla_players.load(out_dir)
    if labels:
        print('Player labels: %d from %s' % (len(labels), labels_path))
    import qla_links as L
    online = None
    if '--offline' in opts:
        print('Offline: skipping QLStats and Steam lookups.')
    else:
        import qla_online as O
        try:
            online = O.lookup_ratings(players, out_dir)   # ratings first: aim checks compare similar-rated players
        except Exception as ex:  # never let the internet stop a run
            print('  Online lookups stopped: %s' % ex)
    print('Scoring players...')
    D.score(players, labels)
    if online is not None:
        detail = [k for k, P in players.items() if '--lookup-all' in opts or
                  ('score' in P and P['score']['tier'] != 'Normal') or P.get('flags')]
        try:
            O.lookup(players, out_dir, detail, on=online)
        except Exception as ex:
            print('  Online lookups stopped: %s' % ex)
    ix = L.attach(players, results)
    import qla_alts as AL
    print('Comparing playstyles for possible second accounts...')
    try:
        alts = AL.build(results)
    except Exception as ex:
        print('  skipped: %s' % ex)
        alts = None

    import qla_change
    nchg = qla_change.attach(players, results)
    if nchg:
        print('  %d player%s with a sudden change over time (listed on the dashboard; context only)' % (
            nchg, '' if nchg == 1 else 's'))

    def names_of(sid):
        return [n for n, _ in ix.names[sid].most_common(4)]
    if alts:
        for P in players.values():
            P['style_leads'] = [x for x in alts['leads'].get(P.get('steam', ''), []) if x['level']]
    state_path = os.path.join(out_dir, 'state.json')
    prev = None
    try:
        with open(state_path, encoding='utf-8') as f:
            prev = json.load(f)
    except (OSError, ValueError):
        pass
    by_slug = {r['slug']: r for r in results}
    print('Building evidence for flagged players...')
    evidence = E.build(players, by_slug, root, out_dir, exe, R.player_slug, path_of=store.path,
                       load_map=lambda name: get_map(name, sources, out_dir))
    clip_names = [f['clip'] for r in results for f in r['flags'] if f.get('clip')]
    clip_names += [ev['clip'] for evs in evidence.values() for ev in evs if ev.get('clip')]
    clips = install_clips(clip_names, out_dir)
    # link real gameplay MP4s made by record_clips.py (saved next to each clip)
    for item in [f for r in results for f in r['flags']] + [ev for evs in evidence.values() for ev in evs]:
        if item.get('clip'):
            mp4 = os.path.splitext(item['clip'])[0] + '.mp4'
            item['gameplay'] = mp4 if os.path.exists(os.path.join(out_dir, 'clips', mp4)) else None
    print('Writing pages...')
    R.REPORT_DIR = out_dir
    for r in results:
        with open(os.path.join(out_dir, 'demos', r['slug'] + '.html'), 'w', encoding='utf-8') as f:
            f.write(R.demo_page(r))
    os.makedirs(os.path.join(out_dir, 'players'), exist_ok=True)
    if alts:
        with open(os.path.join(out_dir, 'alts.html'), 'w', encoding='utf-8') as f:
            f.write(R.alts_page(alts, players, names_of))
    for slug, h in R.player_pages(results, players, evidence, alts, names_of).items():
        with open(os.path.join(out_dir, 'players', slug + '.html'), 'w', encoding='utf-8') as f:
            f.write(h)
    with open(os.path.join(out_dir, 'videos.html'), 'w', encoding='utf-8') as f:
        f.write(R.videos_page(results, players, evidence))
    generated = datetime.now().strftime('%Y-%m-%d %H:%M')
    with open(os.path.join(out_dir, 'index.html'), 'w', encoding='utf-8') as f:
        f.write(R.index_page(results, generated, players, prev))
    with open(os.path.join(out_dir, 'players.html'), 'w', encoding='utf-8') as f:
        f.write(R.players_page(results, players, generated))
    write_csv(players, alts, os.path.join(out_dir, 'players.csv'))
    sil = [(R_.get('ctx') or {}) for r in results for k, R_ in (r.get('replays') or {}).items()
           if k[:1] in ('w', 'x') and (R_.get('ctx') or {}).get('v')]
    if sil:
        old = sum(1 for c in sil if c.get('silent_old'))
        both = sum(1 for c in sil if c.get('silent_old') and not c.get('silent_full'))
        print('Sound check: %d through-wall moments have sound context. The older sound count called the target silent '
              'in %d of them; counting every recorded sound event, %d of those had target sounds in range. (Report '
              'only: the "silent enemies" check is unchanged in this version.)' % (len(sil), old, both))
    # clips and videos no page links to any more (older layouts, older rules, shorter clips)
    if '--keep-old-media' not in opts:
        import qla_media as MD
        n, size = MD.purge(out_dir, results, evidence, delete='--purge-old' in opts)
        if n:
            print('Old media: %d clip and video files no longer used by any page %s (%.0f MB).' % (
                n, 'deleted' if '--purge-old' in opts else 'moved to ' + os.path.join(out_dir, 'old_media'),
                size / 1e6))
    atomic_json(state_path, dict(generated=generated, demos=len(results), levels={
            k: dict(tier=P['score']['tier'], name=P['name']) for k, P in players.items() if 'score' in P}))
    arch = [a for a in sys.argv[1:] if a.startswith('--archive')]
    if arch:
        if '=' in arch[0]:
            ST.archive_path(out_dir, arch[0].split('=', 1)[1])
            store = ST.DemoStore(root, out_dir)
        print('Archiving analyzed demos...')
        store.archive(results)
    store.cleanup()
    if errors:
        with open(os.path.join(out_dir, 'errors.txt'), 'w', encoding='utf-8') as f:
            for p, e in errors:
                f.write('%s\t%s\n' % (p, e))
    if any(o.startswith('--refresh-replays') for o in opts):
        import qla_evidence as E_
        write_refresh_manifest(out_dir, rm_rows, E_.VIDEO_LOG)
    prog['status'] = 'finished'
    write_progress(out_dir, **prog)
    print('\nDone in %.0f s. %d demos analyzed, %d failed.' % (time.time() - t0, len(results), len(errors)))
    if clips and clips[0]:
        print('%d clips (flagged moments and evidence): double-click the shortcuts in %s%s' % (
            clips[0], os.path.join(out_dir, 'clips'),
            '' if clips[1] else '\n  (Quake Live folder not found, so clips were not copied into the game)'))
    nv = len([x for x in os.listdir(os.path.join(out_dir, 'videos'))]) if os.path.isdir(os.path.join(out_dir, 'videos')) else 0
    if nv:
        print('%d MP4 replay videos in %s' % (nv, os.path.join(out_dir, 'videos')))
    from collections import Counter
    nomap = Counter(r.get('map', '?') for r in results if not r.get('walls'))
    if nomap:
        print('%d demos ran without the wall checks because their map was not found. Most common: %s' % (
            sum(nomap.values()), ', '.join('%s (%d)' % kv for kv in nomap.most_common(8))))
        print('  Subscribe to them on the Quake Live Steam Workshop; the next run re-checks those demos.')
    print('Open this file in your browser:\n  ' + os.path.join(out_dir, 'index.html'))


if __name__ == '__main__':
    main()
