"""A case file: everything about one player that a reviewer needs to come to a decision, and to show later what it was based on.

It never says whether somebody cheats. That is the reviewer's decision, and this file holds what was looked at, how it was measured,
what speaks against it and what could not be checked. Best plays are never part of it.
"""
import html
import json
import os
import re
import time

import chart
import hud
import insight
import report
import steam

STATUS = [('new', 'Not reviewed'), ('open', 'In review'), ('short', 'Not enough to decide'), ('done', 'Closed')]
MOST = 200                      # moments listed in one file
LIMITS = ['These are statistics. They show that something is unusual, not why.',
          'Good aim, experience, sound, team chat, luck and lag can cause every sign listed here.',
          'The checks were tried with cheats planted into recordings and with one old demo of a known aimbot. Nobody can say how often they are right about a real player.',
          'Careful cheats can be missed. Few or no moments do not prove that a player is clean.',
          'Watch the moments in the demo itself, and hear the player out, before deciding anything.']


def empty(key, name, sid):
    now = time.strftime('%Y-%m-%d %H:%M')
    return dict(key=key, name=name, steam=sid, status='new', notes='', created=now, updated=now, history=[])


def change(c, d):
    """Takes over what the reviewer entered. Every change of the status is kept with its time."""
    if 'status' in d:
        if d['status'] not in dict(STATUS):
            raise RuntimeError('Unknown status.')
        if d['status'] != c['status']:
            c['status'] = d['status']
            c['history'] = (c['history'] + [dict(at=time.strftime('%Y-%m-%d %H:%M'), status=d['status'])])[-100:]
    if 'notes' in d:
        c['notes'] = str(d['notes'] or '')[:20000]
    c['updated'] = time.strftime('%Y-%m-%d %H:%M')
    return c


def key_of(m):
    """Whose case a moment belongs to. Without a Steam ID a name only means the same person inside one match."""
    k = m['key'] or m['player']
    return k if k.startswith('steam:') else '%s@%s' % (k, m['sha1'][:12])


def evidence(key, found):
    """The player's moments, never best plays, those that need a look first."""
    w = lambda m: (m['verdict'] != 'suspicious', dict(strong=0, look=1).get(m['strength'], 2), m['date'] or '', m['demo_clock'])
    return sorted((m for m in found if m['origin'] not in ('play', 'own') and key_of(m) == key), key=w)


def compared(key, tally):
    """What this player does, how often, next to other people: [dict(what, times, chances, typical, one_in_ten, one_in_hundred)], percent."""
    out, pc = [], lambda x: round(100 * x, 1)
    for c, (k, n) in sorted((tally.get(key) or {}).items(), key=lambda x: list(insight.WHAT).index(x[0])):
        _, usual, ten, hundred = insight.REF[c]
        out.append(dict(what=insight.WHAT[c], times=k, chances=n, percent=pc(k / n), typical=pc(usual), one_in_ten=pc(ten), one_in_hundred=pc(hundred), few=n < 20))
    return out


AIM = dict(first='Time from seeing somebody to the first rail hit, in the middle (on trial)', locks='Got onto an enemy in shrinking steps, the largest first', nears='Aim near hidden enemies, seen in other people\'s recordings', nearo='Aim near hidden enemies, own recordings', fire='Aim on a moving enemy while firing', rest='Aim on a moving enemy while not firing',
           steady='Crosshair hardly wanders on enemies flying across the view', silent='Hits that did not leave where they were looking',
           chase='Aim goes along with enemies behind walls, against what is usual', quick='New movement of an enemy the aim answers within 150 ms', height='Rail or lightning gun hits at the same height, to within 2 units (on trial)', ahead='Rockets and plasma within one degree of the exact lead', blind='Shots at the spot where a hidden enemy was, against chance (on trial)')


def aims(rows):
    """The two looks at aim in words: [dict(what, value, usual, place)]."""
    say = lambda r, x: '%d of %d times' % (x, r['looks']) if r['id'] == 'locks' else '%.2f seconds in %s hits' % (x, format(r['looks'], ',')) if r['id'] == 'first' else '%.2f times as often as at spots where they were at other moments' % x if r['id'].startswith('near') else '%.1f times as much' % x if r['id'] == 'chase' else '%.1f times as often' % x if r['id'] == 'blind' else '%d%% of half seconds' % round(100 * x) if r['id'] == 'steady' else '%d%%' % round(100 * x) if r['id'] == 'quick' else '%d%% of %s shots' % (round(100 * x), format(r['looks'], ',')) if r['id'] == 'ahead' else '%d%% of %s looks' % (round(100 * x), format(r['looks'], ',')) if r['id'] == 'height' else ('%.1f%%' % (100 * x) if x else 'none') + ' of %s hits' % format(r['looks'], ',') if r['id'] == 'silent' else '%d%% of looks' % round(100 * x)
    return [dict(what=AIM[r['id']], value=say(r, r['value']), usual='%.2f times' % r['usual'] if r['id'].startswith('near') else '1.0' if r['id'] in ('chase', 'blind') else 'under 1%' if r['id'] == 'silent' else 'about 0.56 seconds' if r['id'] == 'first' else '%d%%' % round(100 * r['usual']),
                 place='' if r['above'] is None or r['id'] in ('silent', 'locks') and not r['value'] else 'more than %d%% of %s players here' % (min(99, r['above']), format(r['others'], ',')), few=not r['enough']) for r in rows or []]


def answer(rows, name='This player'):
    """How soon their aim answers an enemy, as a picture: dict(picture, key, words) of html and text, or None with too little to go by."""
    c = next((r['curve'] for r in rows or [] if r.get('curve')), None)
    return c and dict(picture=chart.svg(c, name), key=chart.key(name), words=chart.words(c, name), values=c)


def result(key, data):
    """What the app's own look at a player says, and how much that is worth. Never that somebody is clean."""
    n = (data['people'].get(key) or {}).get('matches') or 0
    if not n:
        return dict(stands_out=False, text=['This player is in the demos, but was hardly seen playing. Nothing can be said about them.'])
    x, rows = data['looks'].get(key) or {}, {r['id']: r['enough'] for r in data['aim'].get(key) or []}
    said = [s for s in [x.get('whole')] + [q['say'] for q in (x.get('spikes') or [])[:3]] if s]
    many = '1 match' if n == 1 else format(n, ',') + ' matches'
    picked, level = sum(1 for m in evidence(key, data['moments']) if m['suggested']), (data['people'].get(key) or {}).get('level') or ''
    out = ['This player stands out.'] + said if said else ['Some moments stand out, but over all %s together nothing does.' % many if picked and n > 1 else 'Some moments stand out, see below.' if picked else 'Nothing stands out in %s.' % many]
    if not said and not picked and level in ('Watch', 'Elevated', 'High'):
        out.append('The analyzer gives the level %s, but with little support, so nothing was put forward.' % level)
    walls = max([rows[k] for k in ('nears', 'nearo') if k in rows], default=-1)
    if not said:
        out.append({-1: 'Hardly anything could be measured about seeing through walls, so that is not ruled out at all.', 0: 'There is very little to go by, so this says almost nothing.',
                    1: 'There is some data. In tests with this much, a wallhack used for a fifth of the time, in all of these matches, was found about 3 times out of 4.',
                    2: 'There is enough data to say something. In tests with this much, a wallhack used for a fifth of the time, in all of these matches, was nearly always found.'}[walls])
        out.append('Rarer or more careful cheating can still be missed.')
    if data['people'][key].get('place'):
        out.append('Sorted by how unusual everything together is, this is place %s of %s. Somebody is always first.' % (format(data['people'][key]['place'], ','), format(max(p.get('place') or 0 for p in data['people'].values()), ',')))
    return dict(stands_out=bool(said or picked), text=out)


DATA = {-1: 'nothing about walls', 0: 'very little', 1: 'some', 2: 'enough'}


def roster(text, data):
    """A list of players, one per line (name, Steam ID or profile link), and what the checked demos say about each:
    [dict(line, key, name, matches, result, data, also)]. Never that somebody is clean."""
    plain = lambda s: re.sub(r'\^\d', '', str(s or '')).strip().lower()
    names, out, seen = {}, [], set()
    for k, p in sorted(data['people'].items(), key=lambda x: -x[1]['matches']):
        for n in [p['name']] + p['aka']:
            names.setdefault(plain(n), []).append(k)
    for line in text.splitlines()[:500]:
        line = re.sub(r'^\s*(\d{1,3}[.)]|[-*\u2022])\s+', '', line).strip()
        if not line or line.lower() in seen:
            continue
        seen.add(line.lower())
        sid = re.search(r'7656\d{13}', line)
        found = [k for k in ['steam:' + sid[0]] if k in data['people']] if sid else names.get(plain(line)) or ([] if len(plain(line)) < 3 else list(dict.fromkeys(k for n, ks in names.items() if plain(line) in n for k in ks)))
        if not found:
            out.append(dict(line=line[:80], key='', name=line[:80], matches=0, place=0, result='Not in these demos', data='', stands_out=False, also=[]))
            continue
        k = found[0]
        r, p = result(k, data), data['people'][k]
        walls = max([x['enough'] for x in data['aim'].get(k) or [] if x['id'].startswith('near')], default=-1)
        out.append(dict(line=line[:80], key=k, name=p['name'], matches=p['matches'], place=p.get('place') or 0, stands_out=r['stands_out'], result='Hardly seen playing' if not p['matches'] else 'Look at this one' if r['stands_out'] else 'Nothing stands out',
                        data=DATA[walls] if p['matches'] else '', also=[dict(key=q, name=data['people'][q]['name'], matches=data['people'][q]['matches']) for q in found[1:6]]))
    return out


def coverage(key, demos, problems):
    """Which demos stand behind the case, and what could not be checked in them."""
    mine = [d for d in demos if not d['bots'] and (key[6:] in (d.get('people') or []) if key.startswith('steam:') else d['sha1'].startswith(key.rsplit('@', 1)[-1]))]
    days = sorted(d['date'][:10] for d in mine if d['date'])
    return dict(demos=len(mine), first=days[0] if days else '', last=days[-1] if days else '', without_walls=sum(1 for d in mine if not d['walls']),
                maps_missing=sorted({d['map'] for d in mine if not d['walls'] and d['map']}), demos_that_failed=len(problems))


def document(c, found, demos, problems, version, share=False, hide=False, tally=None, data=None):
    """The whole case as plain data. share leaves out the reviewer's notes and calls, folders and everybody else's name; hide the player's too."""
    ms, cov = evidence(c['key'], found), coverage(c['key'], demos, problems)
    names = {n for m in ms for n in [m['target'], *(n for _, n in m.get('targets') or []), *(m['target'] or '').split(', ')] if n}
    own = {n for m in ms for n in [m['player'], *(m['aka'] or [])] if n} | {c['name']}
    drop = (names - own if share else set()) | (own if hide else set())
    clean = lambda s: report.hidden(str(s or ''), drop) if drop else str(s or '')
    out = []
    for m in ms[:MOST]:
        by = (m.get('by') or {}).get('kind')
        x = dict(what=[dict(check=hud.short(r['title']), detail=clean(r['why'])) for r in m['reasons']], speaks_against=[clean(s) for s in m['explained']], speaks_for=[clean(s) for s in m['unexplained']],
                 cautions=[clean(s) for s in m['cautions']], strength=report.STR.get(m['strength'], ''), map=m['map'], date=(m['date'] or '')[:10], demo_clock=m['demo_clock'], server_time_ms=m['t'],
                 from_ms=m['t0'], to_ms=m['t1'], demo=re.split(r'[\\/]', m['file'] or '')[-1], demo_sha1=m['sha1'],
                 view={'own': 'the player\'s own recording, exact aim', 'live': 'spectated live, exact aim'}.get(by, 'another recording, aim as the server sent it to others'), analyzer_version=m['version'])
        if share:
            x['demo'] = ''                                    # demo names can hold a name; the fingerprint finds the file just as well
        else:
            x['your_call'] = m.get('verdict') or ''
        out.append(x)
    top = ms[0] if ms else {}
    doc = dict(made_with='QL Clip Studio ' + version, made_at=time.strftime('%Y-%m-%d %H:%M'), kind='for sharing' if share else 'private', player='A player' if hide else c['name'], steam_id='' if hide else c['steam'],
               also_played_as=[] if hide else sorted(own - {c['name']})[:12], status=dict(STATUS)[c['status']], overall_level=top.get('level') or ((data or {}).get('people', {}).get(c['key']) or {}).get('level') or 'No moments', what_the_level_rests_on=clean((top.get('weight') or ['', ''])[1]),
               habits=list(dict.fromkeys(clean(p) for m in ms for p in m['pattern'] or []))[:8], covers=cov, result=result(c['key'], data)['text'] if data else [], aim=aims(data['aim'].get(c['key'])) if data else [], answers=(answer(data['aim'].get(c['key'])) or {}).get('values') if data else None, compared=compared(c['key'], tally or {}), moments=out, moments_not_listed=max(0, len(ms) - MOST), limits=LIMITS,
               no_verdict='This file does not say whether the player cheats. That is up to the people who review it.')
    if not share:
        doc.update(notes=c['notes'], history=[dict(h, status=dict(STATUS)[h['status']]) for h in c['history']])
    return doc


def page(doc):
    e = lambda s: html.escape(str(s or ''))
    n_, v = report.n_, doc['covers']
    b = ['<!doctype html><html lang="en"><meta charset="utf-8"><title>Case: %s</title><style>%s.m0{break-inside:avoid}.k td:first-child{width:130pt;color:#66666b}.sha{font:7.5pt Consolas,monospace;color:#66666b;overflow-wrap:anywhere}.nt{white-space:pre-wrap}</style><body>' % (e(doc['player']), report.CSS),
         '<h1>Case: %s</h1><p class="soft">Quake Live demo review, %s. %s</p>' % (e(doc['player']), e(doc['made_at']), 'Private: holds the reviewer\'s notes.' if doc['kind'] == 'private' else 'For sharing: other players are not named.'),
         '<div class="box"><p><b>%s</b> The signs below are reasons to look, not proof.</p></div>' % e(doc['no_verdict'])]
    rows = [('Status', doc['status']), ('Overall level', doc['overall_level'] + ('. ' + doc['what_the_level_rests_on'] if doc['what_the_level_rests_on'] else '')),
            ('Steam', steam.address(doc['steam_id']) or 'No Steam ID' if doc['player'] != 'A player' else ''), ('Also played as', ', '.join(doc['also_played_as'])),
            ('Demos behind it', n_(v['demos'], 'demo') + (', from %s to %s' % (v['first'], v['last']) if v['first'] and v['first'] != v['last'] else '')),
            ('Not checked', '; '.join(x for x in ('no wall checks in %s, the map was missing, another version, or could not be verified (%s)' % (n_(v['without_walls'], 'demo'), ', '.join(v['maps_missing'][:8])) if v['without_walls'] else '',
                                                  '%s in the folder could not be read at all, so nobody knows who is in them' % n_(v['demos_that_failed'], 'demo') if v['demos_that_failed'] else '') if x))]
    b.append('<table class="k">%s</table>' % ''.join('<tr><td>%s</td><td>%s</td></tr>' % (e(k), e(x)) for k, x in rows if x))
    if doc.get('result'):
        b.append('<h2>What the app found</h2><p>%s</p>' % e(' '.join(doc['result'])))
    if doc.get('aim'):
        b.append('<table><tr><th>What</th><th>This player</th><th>Usual</th><th>Place</th></tr>%s</table>' % ''.join('<tr><td>%s</td><td>%s%s</td><td>%s</td><td>%s</td></tr>' % (
            e(x['what']), e(x['value']), ' <span class="soft">few looks</span>' if x['few'] else '', e(x['usual']), e(x['place'])) for x in doc['aim']))
    if doc.get('answers'):
        b.append('<div class="m0"><h2>How soon the aim answers</h2><p>%s</p>%s%s</div>' % (e(chart.words(doc['answers'])), chart.svg(doc['answers']), chart.key()))
    if doc['habits']:
        b.append('<h2>Over all matches</h2><ul>%s</ul>' % ''.join('<li>%s</li>' % e(x) for x in doc['habits']))
    if doc['compared']:
        b.append('<h2>Next to other players</h2><table><tr><th>What</th><th>This player</th><th>Typical</th><th>1 in 10 players is above</th><th>1 in 100 is above</th></tr>%s</table><p class="soft">Over all of this player\'s demos here. '
                 'The other columns come from up to 34,627 demos of real players, nobody assumed to be clean. With few chances a high share says little.</p>' % ''.join(
                     '<tr><td>%s</td><td>%s%% (%s of %s)%s</td><td>%s%%</td><td>%s%%</td><td>%s%%</td></tr>' % (e(x['what'][0].upper() + x['what'][1:]), x['percent'], format(x['times'], ','), format(x['chances'], ','), ', few chances' if x['few'] else '',
                                                                                                                x['typical'], x['one_in_ten'], x['one_in_hundred']) for x in doc['compared']))
    if doc.get('notes'):
        b.append('<h2>Notes</h2><p class="nt">%s</p>' % e(doc['notes']))
    b.append('<h2>%s</h2>' % (n_(len(doc['moments']) + doc['moments_not_listed'], 'moment') if doc['moments'] else 'No moments'))
    if not doc['moments']:
        b.append('<p>No single moment of this player was picked out in these demos.</p>')
    for x in doc['moments']:
        call = {'suspicious': 'Reviewer: suspicious', 'unsure': 'Reviewer: not sure', 'fine': 'Reviewer: looks fine'}.get(x.get('your_call'), '')
        b.append('<div class="m"><div><b>%s</b><p class="soft">%s</p>' % (e(', and '.join(w['check'] for w in x['what'])), e(', '.join(y for y in (x['map'].title() if x['map'] else '', 'at ' + x['demo_clock'], x['date'], x['strength'], call) if y))))
        b.append(''.join('<p>%s</p>' % e(w['detail']) for w in x['what']))
        for cls, lab, ys in (('con', 'Speaks against it', x['speaks_against']), ('pro', 'Speaks for it', x['speaks_for']), ('soft', 'Keep in mind', x['cautions'])):
            if ys:
                b.append('<p class="%s">%s: %s</p>' % (cls, lab, e(' '.join(ys))))
        b.append('<p class="sha">%sSeen in: %s. Server time %d ms. Demo fingerprint (SHA-1) %s</p></div></div>' % (e(x['demo'] + '. ' if x['demo'] else ''), e(x['view']), x['server_time_ms'], e(x['demo_sha1'])))
    if doc['moments_not_listed']:
        b.append('<p class="soft">And %s.</p>' % n_(doc['moments_not_listed'], 'more moment'))
    if doc.get('history'):
        b.append('<h2>Steps</h2><ul>%s</ul>' % ''.join('<li>%s: %s</li>' % (e(h['at']), e(h['status'])) for h in doc['history']))
    b.append('<h2>What to keep in mind</h2><ul>%s</ul><p class="soft">Made with %s.</p></body></html>' % (''.join('<li>%s</li>' % e(x) for x in doc['limits']), e(doc['made_with'])))
    return ''.join(b)


def write(doc, folder, browser):
    """PDF for people, JSON for tools. Never replaces an earlier file, so that what a decision was based on stays."""
    base = 'Case ' + (re.sub(r'[^\w .()-]+', '', doc['player']).strip(' .')[:50] or 'player') + (' (to share)' if doc['kind'] != 'private' else '')
    k, first = 2, base
    while any(os.path.exists(os.path.join(folder, base + x)) for x in ('.pdf', '.html', '.json')):
        base, k = '%s %d' % (first, k), k + 1
    pg = page(doc)
    ok = report.to_pdf(pg, os.path.join(folder, base + '.pdf'), browser)
    if not ok:
        with open(os.path.join(folder, base + '.html'), 'w', encoding='utf-8') as f:
            f.write(pg)
    with open(os.path.join(folder, base + '.json'), 'w', encoding='utf-8') as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
    return [base + ('.pdf' if ok else '.html'), base + '.json']
