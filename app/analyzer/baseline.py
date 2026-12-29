"""Before/after check for an upgrade: proves that a new version changed only what it was supposed to.

  py baseline.py capture             saves a baseline of qla_reports to Desktop\\qla_baseline_<date>
  py baseline.py compare <folder>    compares qla_reports now with that baseline and writes compare_report.txt there

Reads qla_reports only; writes only inside the baseline folder (outside the analyzer and the reports, so nothing the
analyzer does can touch it). Run capture only when the analyzer is NOT running.

The baseline holds: SHA-256 of every data\\*.json (results) and measures\\*.json (measurement side files), copies of
state.json and players.csv, the flagged-event set, and the duplicate-match grouping with the view chosen per player.
The comparison reports, separately:
  results and side files: unchanged / changed / new / gone, and for changed ones which top-level fields changed
  flag levels (state.json), every players.csv column except Name and Other names, the flagged events, and the match
  grouping; a change in any of these with no changed result behind it is listed as UNEXPLAINED.
A changed result behind a change is a possible cause, not a proven one: those changes are still listed for review.
Fails closed: a missing manifest, state.json or players.csv (in the baseline or now), result files that are gone,
or no results at all make the RESULT INCOMPLETE (exit code 1), never a pass."""
import csv
import hashlib
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
NAME_COLS = ('Name', 'Other names')


def _sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def _results(rep):
    out = []
    d = os.path.join(rep, 'data')
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.endswith('.json'):
            try:
                with open(os.path.join(d, f), encoding='utf-8') as fh:
                    out.append(json.load(fh))
            except (OSError, ValueError):
                pass
    return out


def snapshot(rep):
    import qla_store as ST
    hashes = {}
    for sub in ('data', 'measures'):
        d = os.path.join(rep, sub)
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if f.endswith('.json'):
                hashes['%s/%s' % (sub, f)] = _sha(os.path.join(d, f))
    rs = _results(rep)
    flags = sorted([r['slug'], f.get('key'), f.get('kind'), f.get('t'), str(f.get('shot_idx'))]
                   for r in rs for f in r.get('flags') or [])
    ST.mark_duplicates(rs)
    groups = sorted([r['slug'], r.get('_match'), bool(r.get('_dup')), sorted(r.get('_skip_players') or [])] for r in rs)
    return dict(hashes=hashes, flags=flags, groups=groups)


def capture(rep, dest):
    os.makedirs(dest)
    snap = snapshot(rep)
    for f in ('state.json', 'players.csv'):
        if os.path.exists(os.path.join(rep, f)):
            shutil.copy2(os.path.join(rep, f), os.path.join(dest, f))
    import run_analyzer as RA
    snap.update(captured=time.strftime('%Y-%m-%d %H:%M:%S'), analyzer=RA.VERSION, reports=rep)
    with open(os.path.join(dest, 'manifest.json'), 'w', encoding='utf-8') as f:
        json.dump(snap, f)
    print('Baseline saved: %s (%d result and side files fingerprinted, %d flagged events, analyzer %s)' % (
        dest, len(snap['hashes']), len(snap['flags']), RA.VERSION))


def _csv(p):
    if not os.path.exists(p):
        return [], {}
    with open(p, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.reader(f))
    if not rows:
        return [], {}
    h = rows[0]
    k = h.index('Steam ID') if 'Steam ID' in h else 0
    return h, {(r[k] or r[0]): r for r in rows[1:]}


def compare(rep, base):
    try:
        with open(os.path.join(base, 'manifest.json'), encoding='utf-8') as f:
            old = json.load(f)
    except (OSError, ValueError) as ex:
        txt = 'RESULT: INCOMPLETE: the baseline manifest cannot be read (%s); nothing was compared.' % ex
        print(txt)
        return False
    now = snapshot(rep)
    missing = []
    for f in ('state.json', 'players.csv'):
        for where, folder in (('baseline', base), ('now', rep)):
            if not os.path.exists(os.path.join(folder, f)):
                missing.append('%s missing (%s)' % (f, where))
    if not now['hashes']:
        missing.append('no result or side files found now in %s' % rep)
    L = ['Upgrade check: %s' % time.strftime('%Y-%m-%d %H:%M'), 'Baseline: %s (analyzer %s)' % (old['captured'], old['analyzer'])]
    oh, nh = old['hashes'], now['hashes']
    changed = sorted(k for k in oh if k in nh and oh[k] != nh[k])
    new = sorted(k for k in nh if k not in oh)
    gone = sorted(k for k in oh if k not in nh)
    for sub in ('data', 'measures'):
        L.append('%-9s %d unchanged, %d changed, %d new, %d gone' % (
            sub, sum(1 for k in oh if k.startswith(sub) and nh.get(k) == oh[k]),
            sum(1 for k in changed if k.startswith(sub)), sum(1 for k in new if k.startswith(sub)),
            sum(1 for k in gone if k.startswith(sub))))
    changed_slugs = {k.split('/', 1)[1][:-5] for k in changed + new + gone}
    if changed:
        L.append('Changed files (fields that differ are not listed for side files):')
        for k in changed[:200]:
            L.append('  ' + k)
    problems = []
    if gone:
        missing.append('%d result or side files from the baseline are gone' % len(gone))
    # flag levels
    try:
        with open(os.path.join(base, 'state.json'), encoding='utf-8') as f:
            sa = json.load(f).get('levels', {})
        with open(os.path.join(rep, 'state.json'), encoding='utf-8') as f:
            sb = json.load(f).get('levels', {})
        lv = sorted(k for k in set(sa) | set(sb) if (sa.get(k) or {}).get('tier') != (sb.get(k) or {}).get('tier'))
        L.append('Flag levels (state.json): %s' % ('identical' if not lv else '%d accounts differ' % len(lv)))
        for k in lv[:100]:
            L.append('  %s: %s -> %s' % (k, (sa.get(k) or {}).get('tier'), (sb.get(k) or {}).get('tier')))
        problems += [('level', k, 'flag level of %s' % k) for k in lv]
    except (OSError, ValueError):
        L.append('Flag levels: state.json missing in the baseline or now')
    ha, ra = _csv(os.path.join(base, 'players.csv'))
    hb, rb = _csv(os.path.join(rep, 'players.csv'))
    diffs = []
    for k in set(ra) | set(rb):
        a, b = ra.get(k), rb.get(k)
        if a is None or b is None:
            diffs.append((k, 'account added or removed'))
            continue
        for i, col in enumerate(ha):
            if col in NAME_COLS or col not in hb:
                continue
            if a[i] != b[hb.index(col)]:
                diffs.append((k, col))
    L.append('players.csv (all columns except %s): %s' % (', '.join(NAME_COLS), 'identical' if not diffs else
                                                          '%d differences' % len(diffs)))
    for k, col in diffs[:100]:
        L.append('  %s: %s' % (k, col))
    problems += [('csv', k, 'players.csv %s: %s' % (k, col)) for k, col in diffs]
    fo, fn = {tuple(map(str, x)) for x in old['flags']}, {tuple(map(str, x)) for x in now['flags']}
    fl = sorted(fo ^ fn)
    L.append('Flagged events: %s' % ('identical' if not fl else '%d differ' % len(fl)))
    for x in fl[:100]:
        L.append('  %s %s' % ('now only:' if x in fn else 'before only:', ' '.join(x)))
    problems += [('slug', x[0], 'flagged event %s' % ' '.join(x)) for x in fl]
    go = {json.dumps(x) for x in old['groups']}
    gn = {json.dumps(x) for x in now['groups']}
    gd = sorted(go ^ gn)
    L.append('Duplicate-match grouping and chosen views: %s' % ('identical' if not gd else '%d differ' % len(gd)))
    problems += [('slug', json.loads(x)[0], 'match grouping %s' % x) for x in gd]
    # a change counts as explained when a result it depends on changed: the player's own demos for levels and
    # players.csv, the demo itself for flagged events and grouping (other recordings of a match can change the chosen
    # view). That is a possible cause, not a proven one, so explained changes stay listed above for review.
    pdemos = {}
    for r in _results(rep):
        for p in r.get('players') or []:
            pdemos.setdefault(p['key'], set()).add(r['slug'])
            if p.get('steam'):
                pdemos.setdefault(p['steam'], set()).add(r['slug'])

    def explained(kind, ident):
        if kind in ('level', 'csv'):
            return bool(pdemos.get(ident, set()) & changed_slugs)
        return ident in changed_slugs
    unexplained = [p for p in problems if not explained(*p[:2])]
    explained = len(problems) - len(unexplained)
    L.append('')
    for m in missing:
        L.append('MISSING: ' + m)
    if missing:
        L.append('RESULT: INCOMPLETE (required comparison data missing; this is not a pass)')
    elif unexplained:
        L.append('RESULT: %d UNEXPLAINED changes (no changed result behind them):' % len(unexplained))
    else:
        L.append('RESULT: no unexplained changes')
    if explained:
        one = explained == 1
        L.append('%d listed change%s had a changed result behind %s: a possible cause, not a proven one; review %s.' % (
            explained, '' if one else 's', 'it' if one else 'them', 'it' if one else 'them'))
    for p in unexplained[:100]:
        L.append('  ' + p[2])
    txt = '\n'.join(L)
    with open(os.path.join(base, 'compare_report.txt'), 'w', encoding='utf-8') as f:
        f.write(txt + '\n')
    print(txt + '\n\nSaved: %s' % os.path.join(base, 'compare_report.txt'))
    return not unexplained and not missing


def main():
    import run_analyzer as RA
    a = sys.argv[1:]
    rep = os.path.join(RA.desktop(), 'qla_reports')
    if a and a[0] == 'capture':
        dest = a[1] if len(a) > 1 else os.path.join(RA.desktop(), 'qla_baseline_' + time.strftime('%Y-%m-%d_%H%M'))
        if len(a) > 2:
            rep = a[2]
        capture(os.path.abspath(rep), os.path.abspath(dest))
    elif a and a[0] == 'compare' and len(a) > 1:
        if len(a) > 2:
            rep = a[2]
        sys.exit(0 if compare(os.path.abspath(rep), os.path.abspath(a[1])) else 1)
    else:
        print(__doc__)


if __name__ == '__main__':
    main()
