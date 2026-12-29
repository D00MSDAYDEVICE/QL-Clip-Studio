"""What speaks for and against a moment, in plain words.

This never changes the analyzer's results. It only adds what a careful reviewer would ask next:
  1. Is there an ordinary explanation (the enemy was heard, just seen, or visible to a teammate)?
  2. Does this player do it more often than other players, or was it one lucky moment?
Every sentence comes from data saved in the demo results. Nothing here is a verdict.
"""

# How often players do each thing, from the analyzer's own summary of 34,627 real demos (November 2026, totals only):
# key: (players with enough data, typical rate, rate only 1 in 10 players exceed, rate only 1 in 100 players exceed)
REF = {
    'edge': (398, 0.2647, 0.4, 0.6),
    'cross': (900, 0.4379, 0.6659, 0.875),
    'snap': (586, 0.0888, 0.1429, 0.25),
    'wall': (966, 0.001, 0.0015, 0.0213),
    'wallx': (3457, 0.0023, 0.0052, 0.0417),
    'crosssg': (465, 0.5612, 0.8092, 0.9286),
    'lead': (1400, 0.036, 0.0657, 0.1212),
    'wallq': (622, 0.0018, 0.0, 0.0526),
    'preaim': (1854, 0.0297, 0.06, 0.125),
    'preaimq': (1268, 0.0225, 0.0625, 0.125),
    'wallshot': (1280, 0.0113, 0.0345, 0.0909),
    'wallshotq': (1013, 0.0076, 0.0291, 0.1429),
    'acq': (1036, 0.0896, 0.1579, 0.3),
    'peek': (851, 0.0524, 0.1111, 0.2222),
    'hold': (91, 0.017, 0.045, 0.14),             # triggers.py; nobody in this group was assumed to be clean
    'fresh': (473, 0.276, 0.365, 0.43),
}

WHAT = dict(edge='fires on first contact in a fast swipe', cross='fires as the crosshair sweeps onto an enemy',
            snap='stops a fast flick dead-center', wall='follows a hidden enemy', wallx='follows a hidden enemy',
            wallq='follows a silent hidden enemy', crosssg='fires the shotgun as the crosshair sweeps onto an enemy',
            lead='hits the exact lead on a moving enemy', preaim='waits where a hidden enemy appears',
            preaimq='waits where a silent hidden enemy appears', wallshot='shoots at a hidden enemy',
            wallshotq='shoots at a silent hidden enemy', acq='locks on the instant an enemy appears',
            peek='lands a shot right after an enemy appears', rail300='hits rail shots during a very fast swipe',
            hold='stops firing the instant the aim slips off an enemy',
            fresh='hits with the rail the instant the crosshair reaches an enemy')
HIDDEN = ('wall', 'wallx', 'wallq', 'preaim', 'preaimq', 'wallshot', 'wallshotq', 'blind')
HEARD_MS, SEEN_MS, MATE_MS = 3000, 2000, 2000
SOUND = dict(footstep='footsteps', pain='a cry of pain', firing='firing', jump='a jump', landing='landing')


def rate_text(x):
    return '%.1f%%' % (100 * x) if x < 0.1 else '%d%%' % round(100 * x)


def counts(p):
    """{check: (times done, chances)} for one player in one demo, the same counters the analyzer scores."""
    rail, s, w = p.get('rail') or {}, p.get('sight') or {}, p.get('wallshot') or {}
    wa, wx, cr = p.get('walls') or {}, p.get('walls_ent') or {}, p.get('crossings') or {}
    sg, ld, fl = p.get('sg_crossings') or {}, p.get('lead') or {}, p.get('flicks') or {}
    very = (rail.get('by_speed') or {}).get('Very fast (300+)') or [0, 0]
    g = lambda d, k: d.get(k) or 0
    return dict(edge=(g(rail, 'edge_k'), g(rail, 'edge_n')), cross=(g(cr, 'fired'), g(cr, 'n')),
                crosssg=(g(sg, 'fired'), g(sg, 'n')), snap=(g(fl, 'center'), g(fl, 'n')), lead=(g(ld, 'exact'), g(ld, 'n')),
                wall=(g(wa, 'tracked'), g(wa, 'n')), wallq=(g(wa, 'silent_tracked'), g(wa, 'silent_n')),
                wallx=(g(wx, 'tracked'), g(wx, 'n')),
                preaim=(g(s, 'pre_q_k') + g(s, 'pre_l_k'), g(s, 'pre_q_n') + g(s, 'pre_l_n')),
                preaimq=(g(s, 'pre_q_k'), g(s, 'pre_q_n')), acq=(g(s, 'react_k'), g(s, 'react_n')),
                peek=(g(s, 'peek_k'), g(s, 'peek_n')), wallshot=(g(w, 'ws_k'), g(w, 'ws_n')),
                wallshotq=(g(w, 'wsq_k'), g(w, 'wsq_n')), rail300=(very[1], very[0]))


def habit(key, k, n, pool=None):
    """(points, sentence) for how often the player does this. pool: (k, n) of everybody else in the results, for checks
    without a reference."""
    if key not in WHAT or not n:
        return 0, ''
    did = 'Across the demos checked, this player %s in %d of %d chances' % (WHAT[key], k, n)
    if k <= 1:
        return (-1 if n >= 30 else 0), did + '. Once says little.' if k else ''
    if n < 10:
        return 0, did + '. That is too few to show a pattern.'
    r = k / n
    if key in REF:
        players, typical, p90, p99 = REF[key]
        base = did + ' (%s). Typical is %s' % (rate_text(r), rate_text(typical))
        luck = chance(key, k, n)                       # a high share of a few chances is often just luck
        if k >= 3 and r > p99 and luck < 0.01:
            return 2, base + ', and fewer than 1 in 100 of %s other players do it this often.' % format(players, ',')
        if k >= 2 and r > p90 and luck >= 0.05:
            return 0, base + '. With so few chances, luck alone can do this.'
        if k >= 2 and r > p90:
            return 1, base + ', and fewer than 1 in 10 of %s other players do it this often.' % format(players, ',')
        return (-1 if n >= 30 else 0), base + ', so this is ordinary.'
    if pool and pool[1] >= 50:
        p0 = pool[0] / pool[1]
        base = did + ' (%s). Everyone else in these demos: %s' % (rate_text(r), rate_text(p0))
        if k >= 4 and r > 2.5 * p0:
            return 1, base + '.'
        return (-1 if n >= 30 and r <= 1.5 * p0 else 0), base + '.'
    return 0, did + ' (%s).' % rate_text(r)


def chance(key, k, n):
    """How likely an ordinary player reaches at least k in n, allowing for players differing from each other."""
    import detect
    t, ab = REF[key][1], detect.SPREAD.get(key, 40)
    return detect.bb_sf(k, n, t * ab, (1 - t) * ab)


# What a scan looks for: (id, group, name, what it means, check keys, how the video shows it)
CHECKS = [
    ('follow', 'Seeing through walls', 'Follows an enemy through walls', 'The crosshair stays on a hidden, moving enemy for a second or longer.', ('wallx', 'wall', 'wallq'), 'xray'),
    ('sense', 'Seeing through walls', 'Aims where hidden enemies really are', 'Compares each player with themselves: is the aim closer to where a hidden enemy is than to where that enemy was seconds earlier or later? Works for everyone in a demo.', ('sense',), 'xray'),
    ('chase', 'Seeing through walls', 'Aim goes along with hidden enemies', 'Nobody can know when somebody behind a wall turns around. Does the aim turn with them anyway? Knowing the map or waiting at a corner does not do that. Works for everyone in a demo.', ('chase',), 'xray'),
    ('wait', 'Seeing through walls', 'Already aiming where a hidden enemy appears', 'The crosshair waits on the exact spot before the enemy comes into view.', ('preaim', 'preaimq'), 'xray'),
    ('shoot', 'Seeing through walls', 'Shoots at an enemy behind a wall', 'Fires at a hidden enemy with nobody visible near the crosshair.', ('wallshot', 'wallshotq'), 'xray'),
    ('blind', 'Seeing through walls', 'Shoots where hidden enemies are', 'On trial: you see it when you look somebody up, but it puts nobody on the list. People often shoot into corners without seeing anybody. How often is somebody really there, compared with where the same enemies were seconds earlier and later? For people it is about as often. This finds a wallhack that is only used for such shots. Works for everyone in a demo.', ('blind',), 'xray'),
    ('face', 'Seeing through walls', 'Faces the hidden enemy in 1v1s', 'Keeps looking toward the last enemy while they are out of sight. This check over-flags.', ('facing',), 'score'),
    ('lock', 'Aim help', 'Locks on the instant an enemy appears', 'The crosshair lands on an enemy faster than people normally react.', ('acq',), 'slow'),
    ('peek', 'Aim help', 'Hits the instant an enemy appears', 'A shot at an enemy who has only just come into view.', ('peek',), 'slow'),
    ('snap', 'Aim help', 'Stops a fast flick dead-center', 'People land slightly off and correct. Snap aim does not.', ('snap',), 'slow'),
    ('lead', 'Aim help', 'Rockets and plasma on the exact predicted spot', 'The lead on a moving enemy is almost perfectly right.', ('lead',), 'slow'),
    ('track', 'Aim help', 'Lightning gun follows targets instantly', 'No reaction delay when the enemy changes direction. This check over-flags.', ('track', 'trackmg'), 'score'),
    ('stick', 'Aim help', 'Aim sticks to moving enemies', 'How well the aim stays on a visible enemy who is moving, for that weapon and distance. Works for everyone in a demo.', ('stick',), 'slow'),
    ('steady', 'Aim help', 'Crosshair locked onto a fast enemy', 'When an enemy flies across the view, a hand follows with small corrections. A program keeps the crosshair on the same spot of them. Works for everyone in a demo.', ('steady',), 'slow'),
    ('quick', 'Aim help', 'Answers sooner than a person can see', 'When an enemy suddenly moves differently, it takes about 200 ms until a hand answers. A program answers at once, also one that watches the screen, is smoothed or wanders on purpose. The player\'s ping is allowed for. Works for everyone in a demo.', ('quick',), 'slow'),
    ('locks', 'Aim help', 'The way it locks on', 'How the aim gets from resting onto an enemy 8 to 25 degrees away. A hand gathers speed first and slows down at the end. A program covers the largest piece first, then less and less. This also finds aim help that is only used for an instant. Works for everyone in a demo.', ('locks',), 'slow'),
    ('silent', 'Aim help', 'Hits without aiming there', 'The rail, lightning gun beam or machine gun bullet leaves beside everywhere the player looked, and still hits. Lag is allowed for. Works for everyone in a demo.', ('silent',), 'slow'),
    ('astray', 'Aim help', 'Rockets that leave beside the aim', 'A demo holds the way every rocket, grenade and plasma ball flew. It has to be the way the crosshair pointed. With silent aim it is not. Works for everyone in a demo, for hits and misses.', ('astray',), 'slow'),
    ('first', 'Aim help', 'Hits people sooner than others can react', 'On trial: you see it when you look somebody up, but it puts nobody on the list. How long was an enemy in view before a railgun hit? Among 641 people reactions begin at about 0.2 seconds, and what comes earlier is guessing, rare for everybody. Hitting sooner again and again, or being far quicker than others all the time, stands out. The ping is allowed for. Works for everyone in a demo.', ('first',), 'slow'),
    ('ahead', 'Aim help', 'Leads moving enemies exactly', 'A rocket has to be fired ahead of an enemy on the move. People get within one degree of the exact spot 1 time in 9, good players too. A program does it nearly every time. Works for everyone in a demo.', ('ahead',), 'slow'),
    ('height', 'Aim help', 'Hits at the same height every time', 'On trial: you see it when you look somebody up, but it puts nobody on the list. On level ground, where do the rail and the lightning gun hit an enemy, up and down? For a person it is somewhere between the feet and the head. A program aims at the same height every time, to within an inch. Works for everyone in a demo.', ('height',), 'slow'),
    ('zaps', 'Aim help', 'Lightning gun that hardly misses', 'The lightning gun fires 40 times in two seconds. Hitting a moving enemy with nearly all of them again and again, or going on hitting while the gun points beside them, is not something people do. This also finds help that leaves the aim looking normal. Works for everyone in a demo.', ('zaps', 'beside'), 'slow'),
    ('jerk', 'Aim help', 'Aim jumps the instant the gun fires', 'Some aimbots help only while the fire button is held. The aim then jumps onto somebody as the gun begins to fire, or in the instant of a rail shot, and often straight back.', ('jerk',), 'slow'),
    ('grid', 'Aim help', 'Moves a mouse could not make', 'Aim that lands between the steps of the player\'s own mouse. This check over-flags.', ('grid',), 'score'),
    ('hold', 'Triggerbot', 'Stops firing the instant the aim slips off', 'With the lightning gun and machine guns, people keep firing for a moment. A triggerbot lets go at once.', ('hold',), 'slow'),
    ('letgo', 'Triggerbot', 'Lets go when the aim slips off, seen by others', 'The same for the lightning gun and machine guns of everybody in a demo: did the gun stop within 150 ms after the crosshair left an enemy? A person needs longer to notice.', ('letgo',), 'slow'),
    ('fresh', 'Triggerbot', 'Rail hits the instant the crosshair arrives', 'People aim, then fire, and miss about half. A triggerbot fires on contact and hits every time. Works for everyone in a demo.', ('fresh',), 'slow'),
    ('even', 'Triggerbot', 'Holds the fire button for a fixed time', 'People hold it for anything from an instant to many seconds. Some triggerbots press it for exactly the same time, every time.', ('even',), 'slow'),
    ('sweep', 'Triggerbot', 'Fires when sweeping across an enemy', 'The rail or shotgun fires as the crosshair passes over somebody. This check over-flags.', ('cross', 'crosssg'), 'slow'),
    ('edge', 'Triggerbot', 'Fires on first contact in a fast swipe', 'The shot leaves on the very edge of the enemy. A match has only about one clean chance, so this needs many demos.', ('edge', 'rail300', 'noslow'), 'slow'),
]


def check_of(key):
    return next((c[0] for c in CHECKS if key in c[4]), '')


def digest(rep):
    """The few numbers explain() needs from a saved replay: times in ms relative to the moment."""
    c, m = rep.get('ctx') or {}, rep.get('mark') or {}
    if not c or c.get('error'):
        return None
    span = m.get('run') or m.get('ep') or [0, 0]
    a, b = span
    snd = [s for s in c.get('sounds') or [] if len(s) > 3 and s[3]]
    before = [s for s in snd if a - HEARD_MS <= s[0] < a]
    during = [s for s in snd if a <= s[0] <= b]
    return dict(before=[a - before[-1][0], before[-1][1]] if before else None, during=during[0][1] if during else None,
                seen=a - m['seen'] if m.get('seen') is not None else None,
                mates=sorted({x[2] for x in (c.get('mates') or {}).get('contacts') or [] if x[0] <= b and x[1] >= a - MATE_MS}),
                missing=len((c.get('mates') or {}).get('missing') or []),
                effect=next((e[1] for e in c.get('effects') or [] if e[2] and a - MATE_MS <= e[0] <= b), None))


def explain(key, target, ctx=None, event=None):
    """(points, [sentences against suspicion], [sentences for it]) from what the player could have known."""
    if key == 'jerk':
        return 1, ['A single jump can come from a gap in the recording.'], ['Some aimbots help only while the fire button is held.']
    if key == 'silent':
        return 1, ['One shot like this can come from a gap in the recording. Several cannot.'], ['The game wrote down where the shot went, and it did not leave where the player was looking.']
    if key not in HIDDEN:
        return 0, [], []
    con, pro, pts = [], [], 0
    snd = lambda s: SOUND.get(s, s)
    if ctx:
        if ctx['during']:
            con.append('%s could be heard while hidden (%s).' % (target, snd(ctx['during'])))
        elif ctx['before']:
            con.append('%s could be heard %.1f s before (%s).' % (target, ctx['before'][0] / 1000.0, snd(ctx['before'][1])))
        if ctx['seen'] is not None and 0 <= ctx['seen'] <= SEEN_MS:
            con.append('%s was in plain sight %.1f s before going behind cover.' % (target, ctx['seen'] / 1000.0))
        if ctx['effect']:
            con.append('A %s gave away where %s was.' % (ctx['effect'], target))
        pts -= min(2, len(con))
        if ctx['mates']:
            n = len(ctx['mates'])
            con.append('%s could see %s around then and may have called it out. Voice chat is never in a demo.' % (
                'A teammate' if n == 1 else '%d teammates' % n, target))
            pts -= 0.5
        if not con:
            pts += 1
            pro.append('Nothing in the demo shows how the player knew: no sound, no recent sighting%s.' % (
                '' if ctx['missing'] else ', no teammate watching'))
    elif event is not None and (event.get('cue') is not None or 'silent' in event):
        cue = event.get('cue') or {}
        b, d = cue.get('before'), cue.get('during')
        if d:
            con.append('%s could be heard while hidden (%s).' % (target, snd(d[1])))
        elif b and b[0] <= HEARD_MS:
            con.append('%s could be heard %.1f s before (%s).' % (target, b[0] / 1000.0, snd(b[1])))
        seen = event.get('seen')
        if key in ('wall', 'wallq', 'wallx') and seen is not None and seen <= SEEN_MS:
            con.append('%s was in plain sight %.1f s before going behind cover.' % (target, seen / 1000.0))
        pts -= min(2, len(con))
        if not con and event.get('silent'):
            pts += 1
            pro.append('%s made no sound the player could have heard.' % target)
    return pts, con, pro


def strength(flagged, habit_pts, know_pts):
    s = (1 if flagged else 0) + habit_pts + know_pts
    return 'strong' if s >= 2.5 else 'look' if s >= 1 else 'weak'


def viewer_text(key, why, f=None, e=None):
    """One plain sentence for people watching the video. {T} stands for the other player."""
    f, e = f or {}, e or {}
    if key == 'rail300' and f.get('speed'):
        return 'Hit {T} while the aim was still whipping past at %d degrees per second. Most hits come after the aim slows down.' % f['speed']
    m = __import__('re').search(r'for ([\d.]+) s', why or '')
    held = m[1] if m else '%.1f' % ((e.get('v') or 0) / 1000.0)
    if key in ('wall', 'wallx', 'wallq'):
        return 'The aim stayed on {T} for %s seconds while {T} was hidden behind walls and moving.' % held
    if key in ('preaim', 'preaimq'):
        return 'The crosshair was already waiting on the exact spot where {T} came into view, after %s seconds out of sight.' % held
    if key in ('wallshot', 'wallshotq'):
        return 'Fired with the aim on {T}, who was hidden behind a wall. Nobody visible was near the crosshair.'
    if key == 'acq' and e:
        return 'The aim locked onto {T} %d milliseconds after they appeared. A quick human reaction takes about 150 to 200.' % max(0, e.get('v') or 0)
    if key == 'peek' and e:
        return 'Hit {T} %d milliseconds after they appeared. A quick human reaction takes about 150 to 200.' % max(0, e.get('v') or 0)
    if key == 'edge':
        return 'The shot left the very instant the crosshair touched {T} during a fast swipe.'
    if key == 'sense' and e:
        return 'The aim stayed on or near {T} for %.1f seconds while {T} was hidden behind walls and moving.' % max(1, ((e.get('t1') or 0) - (e.get('t0') or 0)) / 1000.0)
    if key == 'stick' and e:
        return 'The crosshair stayed on {T} for %.1f of %.1f seconds while {T} was moving.' % (0.05 * (e.get('v') or 0), max(0.1, ((e.get('t1') or 0) - (e.get('t0') or 0)) / 1000.0))
    if key == 'steady' and e:
        return '{T} flew across the view at %d degrees per second. The crosshair kept its place on them to within %.1f degrees.' % (e.get('speed') or 0, e.get('v') or 0)
    if key == 'jerk' and e:
        return 'The aim jumped %.0f degrees in the very instant %s. A hand cannot do that.' % (e.get('v') or 0, 'of the rail shot' if e.get('weapon') == 'SNAP' else 'the gun began to fire')
    if key == 'blind' and e:
        return '{T} was behind a wall, nobody was in sight, and the shot went where {T} was. One such shot is ordinary, it is how often that counts.'
    if key == 'chase' and e:
        return '{T} was behind walls and moving. Watch how the crosshair goes along with them. One moment proves nothing, it is the same over many.'
    if key == 'quick':
        return 'Watch the crosshair when {T} changes direction: it goes along within 150 ms. A person needs about 200. One moment proves nothing, it is the same over the whole match.'
    if key == 'locks' and e:
        return 'The crosshair was resting beside {T} and was on them %d ms later, the largest piece of the way first. A hand gathers speed first. Once can be a lucky flick, it is how often that counts.' % (e.get('v') or 50)
    if key == 'zaps' and e:
        return '%d of 40 lightning gun shots in a row hit {T} while {T} was moving. It can happen once, it is how often that counts.' % (e.get('v') or 36)
    if key == 'beside' and e:
        return 'The lightning gun hit {T} %d times in a row while it pointed about %.0f degrees beside them. Lag looks like that for a hit or two, not for this long.' % (e.get('v') or 7, e.get('off') or 5)
    if key == 'astray' and e:
        return 'The %s left %.0f degrees beside everywhere the player looked. It should go where the crosshair points.' % (dict(RL='rocket', GL='grenade').get(e.get('weapon'), 'plasma ball'), e.get('v') or 0)
    if key == 'first' and e:
        return 'Hit {T} %.2f seconds after they came into view. That happens by luck now and then, it is how often that counts.' % ((e.get('v') or 0) / 1000)
    if key == 'height':
        return 'The shot hit {T} at the same height as most other hits of this player, to within 2 units. It is how often that counts.'
    if key == 'ahead' and e:
        return 'The shot went within %.1f degrees of the exact spot where it would meet {T}. It can happen, it is how often that counts.' % max(.1, e.get('v') or 0)
    if key == 'letgo':
        return 'The crosshair slipped off {T}, and the gun stopped at once. People go on firing for a moment before they notice.'
    if key == 'even' and e:
        return 'The fire button was held for %d ms, the same as in most other bursts.' % ((e.get('t1') or 0) - (e.get('t0') or 0))
    if key == 'silent' and e:
        return 'The %s hit {T}, but the player was not looking there: it left %.0f degrees beside their aim.' % (dict(RG='rail', MG='machine gun bullet').get(e.get('weapon'), 'lightning gun'), e.get('v') or 0)
    if key == 'fresh':
        return 'The rail went through an enemy who was not under the crosshair a twentieth of a second earlier.'
    if key == 'hold' and e:
        return 'The gun stopped %d times within %.0f seconds, each time at the very moment the aim left an enemy.' % (e.get('v') or 0, max(1, ((e.get('t1') or 0) - (e.get('t0') or 0)) / 1000.0))
    if key == 'cross':
        return 'The shot left just as the crosshair swept onto {T}.'
    if key == 'crosssg':
        return 'The shotgun fired just as the crosshair swept onto {T}.'
    if key == 'snap':
        return 'A very fast flick stopped almost exactly on the center of {T}.'
    if key == 'lead':
        return 'The shot was aimed almost exactly where {T} was going to be.'
    return (why or '').split('. ')[0].rstrip('.') + '.' if why else ''


HABIT_SHORT = {2: 'Does this more often than 99 in 100 players.', 1: 'Does this more often than 9 in 10 players.'}
