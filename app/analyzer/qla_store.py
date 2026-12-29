"""Where demos live after analysis, and which demos are the same game.

Results are kept in qla_reports\\data even after a demo is deleted. The original demo is only needed again to run
new or improved checks, cut evidence clips, or run validate.py. For that the analyzer looks in the demo folder first,
then in the archive made with --archive (one zip file you can keep anywhere).

Duplicates:
  identical files   the same demo saved twice (same contents) is analyzed and counted once
  same match        two demos of the same game (several players recording, or a spectator plus a player) are
                    recognised by the match fingerprint: map, the server's level start time and the players in it.
                    Each player's data is then counted from ONE demo of that match (the one that saw them best),
                    so duplicates can't inflate anyone's sample. Each recorder's own POV is only in their own demo,
                    so it is never lost.
"""
import hashlib, os, shutil, zipfile

DEFAULT_ARCHIVE = 'demo_archive.zip'


def sha1(path):
    h = hashlib.sha1()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def archive_path(out_dir, override=None):
    loc = os.path.join(out_dir, 'archive_location.txt')
    if override:
        p = os.path.abspath(override)
        if not p.lower().endswith('.zip'):
            p = os.path.join(p, DEFAULT_ARCHIVE)
        with open(loc, 'w', encoding='utf-8') as f:
            f.write(p)
        return p
    try:
        with open(loc, encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return os.path.join(out_dir, DEFAULT_ARCHIVE)


def member(r):
    return r['slug'] + os.path.splitext(r['file'])[1].lower()


class DemoStore:
    def __init__(self, root, out_dir):
        self.root, self.out_dir = root, out_dir
        self.zip_path = archive_path(out_dir)
        self.tmp = os.path.join(out_dir, '_demo_cache')
        self._names = None

    def names(self):
        if self._names is None:
            self._names = set()
            if os.path.exists(self.zip_path):
                try:
                    with zipfile.ZipFile(self.zip_path) as z:
                        self._names = set(z.namelist())
                except (OSError, zipfile.BadZipFile):
                    pass
        return self._names

    def path(self, r):
        """A local path to the demo for result r, or None if it is gone everywhere."""
        p = os.path.join(self.root, r['file'])
        if os.path.exists(p):
            return p
        m = member(r)
        if m in self.names():
            os.makedirs(self.tmp, exist_ok=True)
            out = os.path.join(self.tmp, m)
            if not os.path.exists(out):
                with zipfile.ZipFile(self.zip_path) as z, z.open(m) as src, open(out, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
            return out
        return None

    def available(self, r):
        return os.path.exists(os.path.join(self.root, r['file'])) or member(r) in self.names()

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def archive(self, results, log=print):
        """Add every analyzed demo still in the demo folder to the archive zip (stored, not compressed: demos are
        already compressed and barely shrink)."""
        have = self.names()
        add = [r for r in results if member(r) not in have and os.path.exists(os.path.join(self.root, r['file']))]
        if not add:
            log('Archive is up to date: %s' % self.zip_path)
            return 0
        os.makedirs(os.path.dirname(self.zip_path), exist_ok=True)
        with zipfile.ZipFile(self.zip_path, 'a', zipfile.ZIP_STORED, allowZip64=True) as z:
            for k, r in enumerate(add, 1):
                z.write(os.path.join(self.root, r['file']), member(r))
                if k % 200 == 0:
                    log('  archived %d/%d' % (k, len(add)))
        self._names = None
        log('Archived %d demos into %s (%.0f MB). The analyzer reads demos from there when it needs them, so the '
            'originals in the demo folder can be deleted.' % (len(add), self.zip_path,
                                                             os.path.getsize(self.zip_path) / 1e6))
        return len(add)


# ---------------------------------------------------------------------------------------------------------------
# duplicates

def _players(r):
    return {s for s in (r.get('roster') or {})} or {p.get('steam') for p in r['players'] if p.get('steam')}


MIN_OVERLAP_MS = 5000


def _span(r):
    """(first, last) server time covered by a demo, from the players it saw; None if unknown."""
    ts = [t for R in (r.get('roster') or {}).values() for x in (R.get('spans') or []) for t in x]
    return (min(ts), max(ts)) if ts else None


def same_match(a, b):
    """Two demos are the same match only if they share the map, the server's level start time and server, AND cover
    an overlapping stretch of it (v0.16). Recordings of different parts of a map load (e.g. before and after a map
    restart, or two halves recorded separately) hold different data and are both kept."""
    if a.get('map') != b.get('map'):
        return False
    sa, sb = _span(a), _span(b)
    if sa and sb and min(sa[1], sb[1]) - max(sa[0], sb[0]) < MIN_OVERLAP_MS:
        return False
    if a.get('level_start') and b.get('level_start'):
        return a['level_start'] == b['level_start'] and a.get('host', '') == b.get('host', '')
    if not a.get('date') or a.get('date') != b.get('date'):
        return False
    pa, pb = _players(a), _players(b)
    return bool(pa and pb) and len(pa & pb) >= 0.5 * min(len(pa), len(pb))


def mark_duplicates(results):
    """Sets r['_dup'] on identical copies, r['_match'] (a match id), r['_views'] (demos of that match), and
    r['_skip_players'] / r['_skip_styles']: data counted from another demo of the same match instead."""
    by_hash = {}
    for r in sorted(results, key=lambda r: (r.get('_missing', False), r['slug'])):
        h = r.get('sha1')
        r['_dup'] = None
        r['_skip_players'] = set()
        r['_skip_styles'] = set()
        if h and h in by_hash:
            r['_dup'] = by_hash[h]['slug']
        elif h:
            by_hash[h] = r
    live = [r for r in results if not r['_dup']]
    buckets = {}
    for r in live:
        buckets.setdefault((r.get('map'), (r.get('date') or '')[:13] or r['slug']), []).append(r)
    mid = 0
    for group in buckets.values():
        parent = list(range(len(group)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                if same_match(group[i], group[j]):
                    parent[find(i)] = find(j)
        comps = {}
        for i, r in enumerate(group):
            comps.setdefault(find(i), []).append(r)
        for rs in comps.values():
            mid += 1
            for r in rs:
                r['_match'] = mid
                r['_views'] = len(rs)
                r['_others'] = [x['slug'] for x in rs if x is not r]
            if len(rs) < 2:
                continue
            # players: count each from the demo that saw them best (exact aim first, then rail shots, then
            # how long the demo tracked them through walls)
            best = {}
            for r in rs:
                for p in r['players']:
                    wx = p.get('walls_ent') or {}
                    score = (p.get('full_aim_seconds', 0), p['rail']['shots'], wx.get('n', 0))
                    if p['key'] not in best or score > best[p['key']][0]:
                        best[p['key']] = (score, r)
            for r in rs:
                for p in r['players']:
                    if best[p['key']][1] is not r:
                        r['_skip_players'].add(p['key'])
            beststyle = {}
            for r in rs:
                for sid, st in (r.get('styles') or {}).items():
                    n = (st.get('air') or [0, 0])[1]
                    if sid not in beststyle or n > beststyle[sid][0]:
                        beststyle[sid] = (n, r)
            for r in rs:
                for sid in (r.get('styles') or {}):
                    if beststyle[sid][1] is not r:
                        r['_skip_styles'].add(sid)
    return dict(identical=sum(1 for r in results if r['_dup']), matches=mid,
                extra_views=sum(1 for r in live) - mid)
