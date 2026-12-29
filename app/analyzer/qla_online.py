"""Optional online lookups by Steam ID: QLStats ratings and name history, and basic public Steam profile info.

Results are cached for 7 days in qla_reports\\online so the sites are not asked again on every run.
Requests are spaced out (about one per second) to be polite. Run with --offline to skip all lookups.
Only these Steam fields are kept: current name, account creation date, VAC ban flag, limited-account flag.
"""
import hashlib, html, json, os, re, time, urllib.request
from datetime import datetime

UA = {'User-Agent': 'QL-Clip-Studio (community anti-cheat review tool)'}
TTL = 7 * 24 * 3600
MODES = {'ca': 'Clan Arena', 'duel': 'Duel', 'ctf': 'CTF', 'ffa': 'FFA', 'tdm': 'TDM', 'ft': 'Freeze Tag', 'ad': 'Attack & Defend'}


class Online:
    def __init__(self, cache_dir, fetch=None, log=print, delay=1.0):
        self.dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self._fetch = fetch or self._http
        self.log = log
        self.delay = delay
        self._last = 0.0
        self.requests = 0
        self.failures = 0
        self.streak = 0
        self.down = set()   # sites that stopped answering this run

    def _http(self, url):
        wait = self.delay - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()
        self.requests += 1
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode('utf-8', 'replace')

    def get(self, key, url):
        path = os.path.join(self.dir, re.sub(r'[^A-Za-z0-9_.-]+', '_', key) + '.json')
        try:
            with open(path, encoding='utf-8') as f:
                c = json.load(f)
            if time.time() - c['at'] < TTL:
                return c['body']
        except (OSError, ValueError, KeyError):
            pass
        site = url.split('/')[2]
        if site in self.down:
            return None
        try:
            body = self._fetch(url)
            self.streak = 0
        except Exception as e:
            self.failures += 1
            self.streak += 1
            if self.streak >= 3:
                self.down.add(site)
                self.log('  %s is not answering (%s); skipping it for this run.' % (site, str(e)[:80]))
                self.streak = 0
            return None
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(dict(at=time.time(), url=url, body=body), f)
        return body

    # ---------- QLStats ----------
    def ratings(self, steam_ids):
        """steam id -> {mode: (rating, games)} using qlstats.net/elo (batched)."""
        out = {}
        ids = [s for s in dict.fromkeys(steam_ids) if s and s.isdigit()]
        for i in range(0, len(ids), 20):
            chunk = ids[i:i + 20]
            body = self.get('elo_' + hashlib.sha1('+'.join(sorted(chunk)).encode()).hexdigest()[:16],
                            'https://qlstats.net/elo/' + '+'.join(chunk))
            data = parse_elo(body)
            if not data and len(chunk) > 1:  # batch not accepted: ask one at a time
                for s in chunk:
                    out.update(parse_elo(self.get('elo_' + s, 'https://qlstats.net/elo/' + s)))
            out.update(data)
        return out

    def aliases(self, steam_id):
        return parse_aliases(self.get('aliases_' + steam_id, 'https://qlstats.net/aliases/' + steam_id))

    # ---------- Steam ----------
    def steam(self, steam_id):
        prof = parse_steam_xml(self.get('steamxml_' + steam_id, 'https://steamcommunity.com/profiles/%s?xml=1' % steam_id))
        names = parse_steam_aliases(self.get('steamalias_' + steam_id,
                                             'https://steamcommunity.com/profiles/%s/ajaxaliases' % steam_id))
        if prof is not None:
            prof['name_history'] = names
        return prof


def parse_elo(body):
    out = {}
    try:
        d = json.loads(body or '')
    except ValueError:
        return out
    for p in d.get('players', []):
        sid = str(p.get('steamid', ''))
        modes = {}
        for k, v in p.items():
            if isinstance(v, dict) and 'elo' in v:
                modes[k] = (int(v.get('elo') or 0), int(v.get('games') or 0))
        if sid:
            out[sid] = modes
    info = d.get('playerinfo') or {}
    for sid, pi in info.items():
        if sid not in out and isinstance(pi, dict):
            out[sid] = {k: (int(v.get('elo') or 0), int(v.get('games') or 0))
                        for k, v in (pi.get('ratings') or {}).items() if isinstance(v, dict)}
    return out


def _clean(s):
    s = re.sub(r'<[^>]+>', '', s)
    return html.unescape(s).strip()


def parse_aliases(body):
    """[(name, 'YYYY-MM-DD'), ...] newest first, from a qlstats.net/aliases page."""
    if not body:
        return []
    rows = re.findall(r'<tr>\s*<td>(.*?)</td>\s*<td class="tdcenter">\s*(\d{4}-\d{2}-\d{2})', body, re.S)
    out = [(_clean(n), d) for n, d in rows if _clean(n)]
    out.sort(key=lambda x: x[1], reverse=True)
    return out


def _xml(tag, body):
    m = re.search(r'<%s>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</%s>' % (tag, tag), body, re.S)
    return html.unescape(m.group(1)).strip() if m else None


def parse_steam_xml(body):
    if not body or '<profile>' not in body:
        return None
    since = _xml('memberSince', body)
    years = None
    if since:
        for fmt in ('%B %d, %Y', '%d %B, %Y', '%B %Y'):
            try:
                years = (datetime.now() - datetime.strptime(since, fmt)).days / 365.25
                break
            except ValueError:
                continue
    return dict(name=_xml('steamID', body), member_since=since, years=years,
                vac_banned=(_xml('vacBanned', body) == '1'), limited=(_xml('isLimitedAccount', body) == '1'),
                private=(_xml('privacyState', body) not in (None, 'public')))


def parse_steam_aliases(body):
    try:
        d = json.loads(body or '[]')
        return [(x.get('newname', ''), x.get('timechanged', '')) for x in d if isinstance(x, dict)]
    except ValueError:
        return []


def main_mode(ratings):
    """The mode with the most games, as (mode, rating, games)."""
    if not ratings:
        return None
    k = max(ratings, key=lambda m: ratings[m][1])
    return (k,) + tuple(ratings[k])


def lookup_ratings(players, out_dir, fetch=None, log=print):
    on = Online(os.path.join(out_dir, 'online'), fetch=fetch, log=log)
    ids = [P['steam'] for P in players.values() if P.get('steam', '').isdigit()]
    log('Online lookups: QLStats ratings for %d players...' % len(ids))
    rat = on.ratings(ids)
    for P in players.values():
        sid = P.get('steam', '')
        P['online'] = dict(ratings=rat.get(sid) or {}) if sid.isdigit() else None
    return on


def lookup(players, out_dir, detail_keys, fetch=None, log=print, on=None):
    """Ratings for everyone with a Steam ID (unless already fetched); name history and Steam profile for the
    players in detail_keys."""
    if on is None:
        on = lookup_ratings(players, out_dir, fetch, log)
    det = [k for k in detail_keys if players.get(k, {}).get('steam', '').isdigit() and players[k].get('online') is not None]
    if det:
        log('Online lookups: name history and Steam profile for %d players...' % len(det))
    for k in det:
        P = players[k]
        P['online']['aliases'] = on.aliases(P['steam'])
        P['online']['steam'] = on.steam(P['steam'])
    if on.failures:
        log('  (%d lookups failed; those players just show less info)' % on.failures)
    return on
