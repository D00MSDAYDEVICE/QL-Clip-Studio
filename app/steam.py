"""Who is behind an in-game name. People play under aliases, so the Steam ID in the demo is the identifier. The ID and the
profile address come from the demo itself; the profile's current name is asked from Steam's public page (no account, no key),
kept for a week, and can be turned off in Settings."""
import html
import json
import os
import re
import threading
import time
import urllib.request

WEEK, RETRY = 7 * 24 * 3600, 300
_lock, _failed = threading.Lock(), {}


def valid(sid):
    return bool(re.fullmatch(r'7656119\d{10}', sid or ''))


def address(sid):
    return 'steamcommunity.com/profiles/%s' % sid if valid(sid) else ''


def name_in(page):
    m = re.search(r'<steamID>\s*(?:<!\[CDATA\[(.*?)\]\]>|([^<]*))\s*</steamID>', page or '', re.S)
    return plain(html.unescape((m.group(1) or m.group(2) or '')).strip()[:64]) if m else ''


def plain(n):
    """A name without Quake's color codes, such as ^1."""
    return re.sub(r'\^[0-9]', '', n or '').strip() or (n or '')


def _get(sid):
    req = urllib.request.Request('https://%s?xml=1' % address(sid), headers={'User-Agent': 'QL Clip Studio'})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.read(300000).decode('utf-8', 'replace')


def _load(p):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def name(sid, store, reports='', online=True, get=None):
    """The profile's current name, or ''. Order: remembered, looked up, the analyzer's own saved lookup, an old remembered one."""
    if not valid(sid):
        return ''
    with _lock:
        d = _load(store)
        old = d.get(sid) or ['', 0]
        if old[0] and time.time() - old[1] < WEEK:
            return plain(old[0])
        if online and time.time() - _failed.get('all', 0) > RETRY:
            try:
                n = name_in((get or _get)(sid))
            except Exception:                                # offline, blocked or busy: try again in a few minutes
                _failed['all'] = time.time()
                n = ''
            if n:
                d[sid] = [n, time.time()]
                try:
                    with open(store + '.tmp', 'w', encoding='utf-8') as f:
                        json.dump(d, f)
                    os.replace(store + '.tmp', store)
                except OSError:
                    pass
                return n
    return plain(old[0]) or name_in((_load(os.path.join(reports, 'online', 'steamxml_%s.json' % sid)) or {}).get('body') if reports else '')
