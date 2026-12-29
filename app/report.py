"""A report to hand around: one PDF that opens on any PC or phone, and one picture for the chat itself. Both stay far below
Discord's 10 MB limit for free uploads. A report can be ongoing: new demos are added to what it already holds.

Honesty rules, as on the video: every page says that this is a reason to look and not proof, ordinary explanations are always
printed, and only players who stand out are listed by name.
"""
import base64
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time


import hud
import insight
import media
import steam

Image, ImageDraw = hud.Image, hud.ImageDraw                # loaded when they are first used

PER_PLAYER, STILLS = 10, 40
LEVELS = {'High': 0, 'Elevated': 1, 'Watch': 2}
KEEP = ('checks', 'id', 'player', 'key', 'steam', 'target', 'targets', 'map', 'date', 'demo_clock', 'file', 'sha1', 'level', 'strength', 'explained', 'unexplained',
        'pattern', 'weight', 'aka', 'verdict', 'suggested', 'origin', 'follow', 'spike', 'cautions')
STR = dict(strong='Review first', look='Worth a look', weak='Likely ordinary')
CALL = dict(suspicious='Reviewer: suspicious', unsure='Reviewer: not sure', fine='Reviewer: looks fine')


def load(folder, rid):
    if not re.fullmatch(r'[0-9a-f]{12}', rid or ''):
        raise RuntimeError('That report does not exist.')
    try:
        with open(os.path.join(folder, rid + '.json'), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        raise RuntimeError('That report does not exist.')


def every(folder):
    out = []
    for f in os.listdir(folder):
        if f.endswith('.json'):
            try:
                out.append(load(folder, f[:-5]))
            except RuntimeError:
                pass
    return sorted(out, key=lambda r: -r['updated'])


def save(folder, r):
    p = os.path.join(folder, r['id'] + '.json')
    with open(p + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(r, f, ensure_ascii=False)
    os.replace(p + '.tmp', p)


def new(title, only='all', hide=False):
    return dict(id=secrets.token_hex(6), title=(title or '').strip()[:80] or 'Demo review', only='marked' if only == 'marked' else 'all', hide=bool(hide),
                created=time.time(), updated=time.time(), demos={}, moments={}, runs=[])


def add(r, demos, moments):
    """Adds demos (or refreshes ones already in the report). moments: all current ones. Returns how many demos were new."""
    ids, before = {d['sha1'] for d in demos}, len(r['demos'])
    for d in demos:
        r['demos'][d['sha1']] = dict(file=d['file'], map=d['map'], walls=d['walls'], bots=d['bots'], date=d.get('date') or '', people=d.get('people') or [])
    r['moments'] = {k: m for k, m in r['moments'].items() if m['sha1'] not in ids}
    for m in moments:
        if m['sha1'] in ids and m['origin'] != 'own' and (m['suggested'] or m['verdict'] in ('suspicious', 'unsure')):
            r['moments'][m['id']] = dict({k: m.get(k) for k in KEEP}, reasons=[dict(title=hud.short(x['title']), why=x['why']) for x in m['reasons']])
    n = len(r['demos']) - before
    r['updated'] = time.time()
    r['runs'].append(dict(at=r['updated'], demos=len(demos), new=n))
    return n


def people(r):
    """[(key, moments)] of the players to list, the ones that need a look most first."""
    by = {}
    for m in r['moments'].values():
        if m['verdict'] == 'fine' or r['only'] == 'marked' and m['verdict'] != 'suspicious':
            continue
        by.setdefault(m['key'] or m['player'] + '@' + m['sha1'], []).append(m)
    w = lambda m: (m['verdict'] != 'suspicious', dict(strong=0, look=1).get(m['strength'], 2), m['date'] or '', m['demo_clock'])
    out = [(k, sorted(ms, key=w)) for k, ms in by.items()]
    return sorted(out, key=lambda x: (not any(m['verdict'] == 'suspicious' for m in x[1]), x[1][0]['weight'][0] == 'needs support',
                                      LEVELS.get(x[1][0]['level'], 3), w(x[1][0])[1], -len(x[1])))


def facts(r):
    ds = [d for d in r['demos'].values() if not d['bots']]
    days = sorted(d['date'][:10] for d in ds if d['date'])
    return dict(demos=len(ds), players=len({p for d in ds for p in d['people']}), first=days[0] if days else '', last=days[-1] if days else '',
                no_walls=sorted({d['map'] for d in ds if not d['walls'] and d['map']}), blind=sum(1 for d in ds if not d['walls']))


def hidden(text, names):
    """The text without these names, whole names only."""
    for n in sorted({n for n in names if n}, key=len, reverse=True):
        text = re.sub(r'(?<!\w)%s(?!\w)' % re.escape(n), 'a player', text)
    return text


def n_(n, w):
    return '%s %s%s' % (format(n, ','), w, '' if n == 1 else 's')


CSS = """@page{size:A4;margin:15mm 14mm}*{box-sizing:border-box}body{font:10.5pt/1.45 "Segoe UI",system-ui,sans-serif;color:#1d1d1f;margin:0}
h1{font-size:25pt;line-height:1.15;margin:0 0 4pt}h2{font-size:15pt;margin:20pt 0 6pt;break-after:avoid}p{margin:0 0 6pt}.soft{color:#66666b}a{color:#0058b8;text-decoration:none}
.nums{display:flex;gap:26pt;margin:14pt 0}.nums b{display:block;font-size:20pt;line-height:1.1}.box{border-left:3pt solid #e0a100;padding:2pt 0 2pt 10pt;margin:10pt 0}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:4pt 8pt 4pt 0;border-bottom:.5pt solid #dcdce0;vertical-align:top}th{font-weight:600;color:#66666b;font-size:9pt}
.pl{margin-top:18pt;border-top:1.5pt solid #1d1d1f;padding-top:8pt}.pl h2{margin:0}.lv{font-weight:600}.High{color:#c4261d}.Elevated{color:#b04a00}.Watch{color:#8a6400}
.m{display:flex;gap:12pt;break-inside:avoid;padding:9pt 0;border-bottom:.5pt solid #dcdce0}.m img{width:170pt;height:auto;border-radius:4pt;flex:none;align-self:flex-start}.m b{font-size:11.5pt}
.con{color:#1b6b33}.pro{color:#8a5a00}ul{margin:3pt 0;padding-left:14pt}li{margin:1pt 0}.head{break-after:avoid}.cl{margin:8pt 0}.cl td:first-child{width:120pt;font-weight:600}"""


def page(r, still=None, names=None):
    """The report as one HTML page. still(moment id) gives a JPEG path or ''. names: {steam id: profile name}."""
    e, f, who = lambda s: html.escape(str(s or '')), facts(r), people(r)
    alias = {k: 'Player ' + (chr(65 + i) if i < 26 else str(i + 1)) for i, (k, _) in enumerate(who)} if r['hide'] else None
    b = ['<!doctype html><html lang="en"><meta charset="utf-8"><title>%s</title><style>%s</style><body>' % (e(r['title']), CSS)]
    b.append('<h1>%s</h1><p class="soft">Quake Live demo review, updated %s</p>' % (e(r['title']), time.strftime('%B %d, %Y', time.localtime(r['updated'])).replace(' 0', ' ')))
    b.append('<div class="nums"><div><b>%s</b>demos checked</div><div><b>%s</b>players seen</div><div><b>%s</b>to look at</div></div>' % (
        format(f['demos'], ','), format(f['players'], ','), format(len(who), ',')))
    if f['first']:
        b.append('<p class="soft">Matches from %s to %s.</p>' % (f['first'], f['last']) if f['first'] != f['last'] else '<p class="soft">Matches from %s.</p>' % f['first'])
    b.append('<div class="box"><p><b>A reason to look, not proof of cheating.</b> These moments were picked by statistics. Good players, luck, sound, team chat and lag can all '
             'cause them. Watch the clips before deciding anything, and hear the player out.</p></div>')
    if r['only'] == 'marked':
        b.append('<p class="soft">Only moments a reviewer marked as suspicious are listed.</p>')
    if not who:
        b.append('<h2>Nobody stands out</h2><p>No moment in these demos needs a closer look. That is a normal result.</p>')
    else:
        b.append('<h2>Summary</h2><table><tr><th>Player</th><th>Overall level</th><th>Moments</th><th>Strongest sign</th></tr>')
        for k, ms in who:
            m = ms[0]
            b.append('<tr><td>%s</td><td class="lv %s">%s</td><td>%d</td><td>%s<br><span class="soft">%s</span></td></tr>' % (
                e(alias[k] if alias else m['player']), e(m['level'].split(' ')[0]), e(level(m)), len(ms), e(m['reasons'][0]['title']), e(STR.get(m['strength'], ''))))
        b.append('</table>')
    used = 0
    for k, ms in who:
        m = ms[0]
        b.append('<section class="pl"><div class="head"><h2>%s</h2>' % e(alias[k] if alias else m['player']))
        if not alias:
            if steam.address(m['steam']):
                nm = (names or {}).get(m['steam'])
                b.append('<p>Steam: <a href="https://%s">%s</a></p>' % (steam.address(m['steam']), e((nm + ', ' if nm else '') + steam.address(m['steam']))))
            else:
                b.append('<p class="soft">No Steam ID was saved for this player.</p>')
            aka = [n for n in dict.fromkeys([x['player'] for x in ms] + (m['aka'] or [])) if n != m['player']]
            if aka:
                b.append('<p class="soft">Also played as %s</p>' % e(', '.join(aka[:8])))
        b.append('<p><span class="lv %s">Overall level: %s</span>%s</p>' % (e(m['level'].split(' ')[0]), e(level(m)), '. ' + e(m['weight'][1]) if m['weight'][1] else ''))
        pats = list(dict.fromkeys(p for x in ms for p in x['pattern'] or []))[:4]
        if pats:
            b.append('<ul>%s</ul>' % ''.join('<li>%s</li>' % e(p) for p in pats))
        b.append('</div>')
        for x in ms[:PER_PLAYER]:
            img, p = '', still(x['id']) if still and used < STILLS and not alias else ''      # the game itself writes names into the picture
            if p:
                with open(p, 'rb') as fh:
                    img = '<img alt="" src="data:image/jpeg;base64,%s">' % base64.b64encode(fh.read()).decode()
                used += 1
            hid = lambda s: hidden(s, [x['player'], x['target'], *(x.get('aka') or []), *(n for _, n in x.get('targets') or [])]) if alias else s
            b.append('<div class="m">%s<div><b>%s</b><p class="soft">%s at %s, %s</p>' % (img, e(', and '.join(y['title'] for y in x['reasons'][:2])), e((x['map'] or '').title()),
                                                                                          e(x['demo_clock']), e((x['date'] or '')[:10])))
            b.append('<p>%s</p>' % e(hid(x['reasons'][0]['why'])))
            for cls, lab, ys in (('con', 'Could explain it', x['explained']), ('pro', 'Stands out', x['unexplained'])):
                if ys:
                    b.append('<p class="%s">%s: %s</p>' % (cls, lab, e(hid(' '.join(ys)))))
            b.append('<p class="soft">%s</p>' % e('. '.join(y for y in (STR.get(x['strength']), CALL.get(x['verdict']), '' if alias else 'Demo: ' + os.path.basename((x['file'] or '').replace('\\', '/'))) if y)))
            b.append('</div></div>')
        if len(ms) > PER_PLAYER:
            b.append('<p class="soft">And %s.</p>' % n_(len(ms) - PER_PLAYER, 'more moment'))
        b.append('</section>')
    b.append('<h2>What this report covers</h2><p>%s. Only players who stand out are named.</p>' % n_(f['demos'], 'demo'))
    if r.get('quiet'):
        b.append('<p>%s a raised level that rests on little evidence or on a check known to over-flag. They are not named.</p>' % (n_(r['quiet'], 'more player') + (' has' if r['quiet'] == 1 else ' have')))
    groups = {}
    for c in insight.CHECKS:
        if c[0] not in (r.get('off') or []):
            groups.setdefault(c[1], []).append(c)
    b.append('<table class="cl"><tr><th>What was looked for</th><th></th></tr>%s</table>' % ''.join('<tr><td>%s</td><td>%s</td></tr>' % (e(g), '<br>'.join('&#10003; ' + e(c[2]) for c in cs)) for g, cs in groups.items()))
    if f['blind']:
        b.append('<p>Wall checks could not run on %s, because these maps were not on the PC, or only in another version: %s.</p>' % (n_(f['blind'], 'demo'), e(', '.join(f['no_walls'][:15]))))
    if len(r['runs']) > 1:
        b.append('<p class="soft">Added in %s: %s.</p>' % (n_(len(r['runs']), 'step'), '; '.join('%s, %s new' % (time.strftime('%Y-%m-%d', time.localtime(x['at'])), format(x['new'], ',')) for x in r['runs'][-8:])))
    b.append('<p class="soft">Triggerbots and careful cheats can be missed, so not being listed proves nothing either.</p></body></html>')
    return ''.join(b)


def level(m):
    return {'Unknown': 'Not rated', 'Not enough data': 'Too few demos'}.get(m['level'], m['level']) + (', needs support' if m['weight'][0] == 'needs support' else '')


def picture(r, out):
    """The summary as one picture, which Discord shows in the channel itself."""
    f, who = facts(r), people(r)
    W, rows = 1200, who[:10]
    H = 420 + 62 * max(1, len(rows)) + (44 if len(who) > len(rows) else 0)
    im = Image.new('RGB', (W, H), (20, 21, 25))
    d = ImageDraw.Draw(im)
    big, mid, txt, sm = hud.font(46, True), hud.font(40, True), hud.font(26), hud.font(22)
    t, ft = hud.name_font(r['title'], big)
    d.text((56, 44), hud.fit(d, t, ft, W - 112), font=ft, fill=(247, 247, 249))
    d.text((56, 104), 'Quake Live demo review, %s' % time.strftime('%Y-%m-%d', time.localtime(r['updated'])), font=sm, fill=(172, 174, 182))
    for i, (v, w) in enumerate(((f['demos'], 'demos checked'), (f['players'], 'players seen'), (len(who), 'to look at'))):
        d.text((56 + 300 * i, 156), format(v, ','), font=mid, fill=(247, 247, 249))
        d.text((56 + 300 * i, 206), w, font=sm, fill=(172, 174, 182))
    y = 268
    if not rows:
        d.text((56, y), 'Nobody stands out. That is a normal result.', font=txt, fill=(126, 214, 148))
        y += 62
    for i, (k, ms) in enumerate(rows):
        m = ms[0]
        d.line((56, y - 10, W - 56, y - 10), fill=(52, 54, 62))
        nm, fn = ('Player ' + chr(65 + i), hud.font(26, True)) if r['hide'] else hud.name_font(m['player'], hud.font(26, True))
        if nm == 'unnamed player' and m['steam']:
            nm = 'ID ...' + m['steam'][-5:]
        d.text((56, y + 4), hud.fit(d, nm, fn, 270), font=fn, fill=(247, 247, 249))
        d.text((345, y + 4), level(m), font=txt, fill=hud.LEVEL.get(m['level'], (190, 192, 200, 255))[:3])
        d.text((690, y + 7), hud.fit(d, m['reasons'][0]['title'], sm, W - 56 - 690), font=sm, fill=(190, 192, 200))
        y += 62
    if len(who) > len(rows):
        d.text((56, y), 'And %d more in the PDF' % (len(who) - len(rows)), font=sm, fill=(172, 174, 182))
        y += 44
    d.line((56, y - 10, W - 56, y - 10), fill=(52, 54, 62))
    d.text((56, H - 100), 'A reason to look, not proof of cheating.', font=hud.font(26, True), fill=(255, 196, 0))
    d.text((56, H - 62), 'Picked by statistics for people to review. Details are in the PDF.', font=sm, fill=(172, 174, 182))
    im.save(out)


def to_pdf(page_html, out, browser):
    """Prints the page to a PDF with the browser Windows already has. Returns True if it worked."""
    if not browser:
        return False
    d = tempfile.mkdtemp(prefix='qlcs_pdf_')
    try:
        src, pdf = os.path.join(d, 'report.html'), os.path.join(d, 'report.pdf')
        with open(src, 'w', encoding='utf-8') as f:
            f.write(page_html)
        args = [browser, '--headless=new', '--disable-gpu', '--no-first-run', '--no-pdf-header-footer', '--user-data-dir=' + os.path.join(d, 'profile'),
                '--print-to-pdf=' + pdf] + (['--no-sandbox'] if os.name != 'nt' else []) + ['file:///' + src.replace('\\', '/').lstrip('/')]
        try:
            subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, creationflags=media.QUIET)
        except (OSError, subprocess.SubprocessError):
            pass
        for _ in range(20):                                  # the browser can hand the job to a helper and return early
            if os.path.isfile(pdf) and os.path.getsize(pdf) > 1000:
                break
            time.sleep(0.25)
        else:
            return False
        shutil.copyfile(pdf, out + '.tmp')
        os.replace(out + '.tmp', out)
        return True
    finally:
        shutil.rmtree(d, ignore_errors=True)


def write(r, folder, browser, still=None, names=None):
    """Writes the PDF and the picture. Without a usable browser the report is saved as a web page instead. Returns file names."""
    base = re.sub(r'[^\w .()-]+', '', r['title']).strip(' .')[:60] or 'Demo review'
    if r.get('base') and r['base'].startswith(base):
        base = r['base']                                     # an ongoing report keeps replacing its own files
    else:
        k, first = 2, base
        while any(os.path.exists(os.path.join(folder, base + x)) for x in ('.pdf', '.png', '.html')):
            base, k = '%s (%d)' % (first, k), k + 1
        r['base'] = base
    pg = page(r, still, names)
    ok = to_pdf(pg, os.path.join(folder, base + '.pdf'), browser)
    if not ok:
        with open(os.path.join(folder, base + '.html'), 'w', encoding='utf-8') as f:
            f.write(pg)
    picture(r, os.path.join(folder, base + '.png'))
    return [base + ('.pdf' if ok else '.html'), base + '.png']
