"""A blind check: is it worth looking at the people the app puts forward, more than at others who played in the same demos?

Somebody watches short clips of both, mixed, without names and without being told who was put forward. Answers cannot be changed. Only when everybody who was to watch has answered
everything does the app say who was who. It never says that anybody cheats or does not: it only shows whether the list is of any use."""
import hashlib
import json
import math
import random
import re
import secrets
import time

import moments

ANSWERS = ('no', 'maybe', 'yes', 'cannot')      # would you look closer at this player?
SURE = ('low', 'middle', 'high')
ALIKE = 3.0                                     # the others have at most so many times as many matches and looks, and at least the same part of it
OTHERS, CLIPS, SPARE = 2, 2, 8                  # for everybody who was put forward, for each person, and how many others are tried when some have no clips
BEFORE, AFTER = 4000, 2500                      # ms: every clip is cut alike, so that its length says nothing
ARMS = dict(referral='Put forward', rank='Highest-ranked')
SHOWN = dict(before=BEFORE, after=AFTER, names=False, replay=False, through_walls='', field_of_view='as in the demo')      # how the clips are filmed. It belongs to what is sealed
HERE = ('single', 'root')                       # where a demo lies on this PC. It may lie elsewhere on another one: its fingerprint says which it is
PORTION = 10                                    # sets of a test that are recorded and watched in one go
NO_CLIP = 'No clip could be recorded'
MISSING, LOST = 'a clip could not be recorded', 'a clip was gone or changed while people watched'      # why a whole set of a test is shown to nobody, or counts for nothing
NOT_YOURS = 'This belongs to another person or portion, or to a page that was opened before. Nothing was counted. Please open the blind check again.'
LEAST, ENOUGH = 5, 20                           # sets that could be judged: with fewer nothing is said about the list, and how many the plan asks for


def listed(data):
    """Who was put forward, the most unusual first."""
    return moments.put_forward(data['moments'])


def highest(data):
    """The most unusual person, whether put forward or not: somebody always is. None when nothing says anything about anybody."""
    people = data.get('people') or {}
    some = [k for k, x in people.items() if k.startswith('steam:') and x['matches'] and x.get('place') and x.get('chance', 1) < 1]
    return min(some, key=lambda k: people[k]['place'], default=None)


def looks(data, key):
    """How often the checks had something to look at for somebody, whatever they found."""
    return sum(x['looks'] for x in (data.get('aim') or {}).get(key) or ())


def choose(data, most=5, rng=None, who=None, never=()):
    """[(player, [others])]: for everybody who was put forward (or who: these) people who were not, from the same demos, with about as many matches and as much to look at (ALIKE). Nobody
    from other demos: they would have been on other maps and against other people. Whoever has no fitting others is left out."""
    rng = rng or random.SystemRandom()
    first = listed(data) if who is None else list(who)
    picked = first if len(first) <= most else rng.sample(first, most)
    people, used, out, met = data.get('people') or {}, set(first) | set(listed(data)) | set(never), [], {}
    for d in data['list']:
        ks = ['steam:' + s for s in d.get('people') or []] if not d['bots'] else []
        for k in ks:
            met.setdefault(k, set()).update(ks)
    for k in picked:
        n = max(1, (people.get(k) or {}).get('matches') or 1)
        far = {q: abs(math.log(max(1, people[q]['matches']) / n)) for q in met.get(k) or () if q in people and q not in used and people[q]['matches']}
        much = lambda q: abs(math.log((1 + looks(data, q)) / (1 + looks(data, k))))
        far = {q: x for q, x in far.items() if max(x, much(q)) <= math.log(ALIKE)}
        some = sorted(sorted(far), key=lambda q: (round(far[q] * 2), round(much(q)), rng.random()))[:SPARE]
        used.update(some[:OTHERS])
        out.append((k, some))
    return out


def clips(key, moments_, found):
    """The most telling seconds of one person: only from demos that are still there, and never the same seconds twice, also not from another recording of that match."""
    out = []
    same = lambda m, x: abs(m['t'] - x['t']) < 8000 and (m['demo'] == x['demo'] or (m.get('map'), m.get('date')) == (x.get('map'), x.get('date')))
    for m in moments_:
        if m['key'] == key and m['origin'] not in ('play', 'own') and found(m) and not any(same(m, x) for x in out):
            out.append(m)
            if len(out) == CLIPS:
                break
    return out


def sets(chosen, moments_, found, demos=()):
    """[dict(key, listed, set, clips)]: a set is one who was put forward and the first others who have clips too, everybody with as many clips. The others are only shown in demos
    in which the first one was too (demos: moments.load_all's list), so that everybody of a set is seen in the same matches."""
    out, used, who = [], {k for k, _ in chosen}, {d['file']: set(d.get('people') or ()) for d in demos}
    for n, (k, some) in enumerate(chosen):
        with_them = (lambda m, k=k: found(m) and k.partition(':')[2] in who.get(m['file'], ())) if who else found
        mine, others = clips(k, moments_, found), []
        for q in some:
            c = clips(q, moments_, with_them) if q not in used else []
            if c and len(others) < OTHERS:
                others.append((q, c))
                used.add(q)
        if mine and others:
            many = min(len(mine), *(len(c) for _, c in others))
            out += [dict(key=q, listed=q == k, set=n, clips=[plain(m) for m in c[:many]]) for q, c in [(k, mine)] + others]
    return out


def plain(m):
    """The same seconds without a word about who it is or why, cut like every other clip."""
    keep = ('id', 'follow', 'client', 't', 'map', 'sha1', 'sha256', 'file', 'demo', 'root', 'single', 'size', 'version', 'gametype', 'stems', 'steam')
    return dict({k: m[k] for k in keep if k in m}, id='blind_' + m['id'], origin='play', player='somebody', key='', target='', kinds=[], reasons=[], checks=[], demo_clock=m['demo_clock'], suggested=False, t0=m['t'], t1=m['t'],
                start=max(0, m['t'] - BEFORE), end=m['t'] + AFTER)


def new(items, version, watchers=1, rng=None):
    """Everybody who watches gets the same people in an order of their own."""
    rng, rounds = rng or random.SystemRandom(), []
    for _ in range(max(1, min(3, int(watchers)))):
        order = list(range(len(items)))
        rng.shuffle(order)
        rounds.append(dict(order=order, answers={}))
    return dict(made=time.strftime('%Y-%m-%d %H:%M'), version=version, items=items, rounds=rounds)


def sealed(evenings, seed, path=None, prints=None):
    """The clips two people are to watch after the test on new demos. evenings: [(number, what the app shows for that evening, a function that loads it once more with moments of
    certain people)]. Two questions, never mixed: is it worth looking at those who were put forward, and at the one who is the most unusual of an evening, put forward or not?
    A person is shown once in the whole test, for the first evening on which they were put forward, or else on which they were the most unusual: the other times are only counted. The others were never put forward and never the most unusual.
    path, prints: where a raw demo lies, and its SHA-256, by its SHA-1."""
    rng, taken, out, subjects = random.Random(str(seed)), set(), [], []
    arms = {a: dict(sets=0, none={}) for a in ARMS}

    def none(a, why):
        arms[a]['none'][why] = arms[a]['none'].get(why, 0) + 1
    ups = {k for _, d, _ in evenings for k in listed(d)}
    for n, d, load in evenings:
        up, top, who = listed(d), highest(d), {}
        for k in up:
            who.setdefault(k, []).append('referral')
        if top:
            who.setdefault(top, []).append('rank')
        else:
            none('rank', 'evenings on which nothing said anything about anybody')
        for k, a in list(who.items()):
            if k in taken or k in ups and k not in up:          # there are few who were put forward, so they are shown for that evening, also when they were the first on one before
                for x in a:
                    none(x, 'again the same person' if k in taken else 'shown for the evening they were put forward on')
                del who[k]
        taken |= set(who)
        subjects.append((n, d, load, who))
    never = {k for n, d, load, who in subjects for k in who} | {k for _, d, _ in evenings for k in listed(d) + [highest(d)] if k}
    for n, d, load, who in sorted(subjects, key=lambda x: not any('referral' in a for a in x[3].values())):      # they are the first to get others to be shown with
        chosen = choose(d, len(who), rng, who, never) if who else []
        more = load([q for k, some in chosen for q in [k, *some]]) if chosen else dict(moments=[], list=[])
        for m in more['moments']:
            m['root'], m['single'] = '', path(m['sha1'], m['file']) if path else ''
            if prints:
                m['sha256'] = prints[m['sha1']]
        got = {}
        for x in sets(chosen, more['moments'], lambda m: True, more['list']):
            got.setdefault(x['set'], []).append(dict(key=x['key'], listed=x['listed'], clips=x['clips'], matches=(d['people'].get(x['key']) or {}).get('matches') or 0, looks=looks(d, x['key'])))
        for i, (k, some) in enumerate(chosen):
            for a in who[k]:
                if i in got:
                    arms[a]['sets'] += 1
                else:
                    none(a, 'without clips' if some else 'without others who fit')
            if i in got:
                out.append(dict(evening=n, arms=who[k], items=got[i]))
                never |= {x['key'] for x in got[i]}
    rng.shuffle(out)                                          # so that the order says nothing about the evening or the question
    return dict(version=None, arms=arms, sets=out, shown=SHOWN)


def part_of(test, n, version, rng=None):
    """The n-th portion of the sets of a test, to be watched by two people."""
    items = [dict(x, set=i, arms=s['arms']) for i, s in enumerate(test['sets']) if i // PORTION == n for x in s['items']]
    return dict(new(items, version, 2, rng), test=test['test'], part=n, seal=seal(test), shown=test.get('shown'))


def portions(test):
    return (len(test['sets']) + PORTION - 1) // PORTION


def exactly(items):
    """People and clips with everything that says what is shown: which demo by its fingerprint, from when to when, through whose eyes, and how much the app had to go by. Only where a
    demo lies is left out."""
    return json.loads(json.dumps([dict(x, clips=[{k: v for k, v in c.items() if k not in HERE} for c in x['clips']]) for x in items], sort_keys=True))


def stamp(c):
    """The fingerprint of one clip: what has to be filmed, and how."""
    return hashlib.sha256(json.dumps([SHOWN, exactly([dict(clips=[c])])], sort_keys=True).encode()).hexdigest()


def seal(test):
    """The fingerprint of everything two people are asked about: who is in which set, in what role, for which question, with which clips, how they are filmed, and by which rules it is counted."""
    what = [dict(s, items=exactly(s['items'])) for s in test['sets']]
    return hashlib.sha256(json.dumps([test['test'], test.get('version'), test.get('rules'), test.get('shown'), what], sort_keys=True).encode()).hexdigest()


def clip_wrong(c):
    """Why a clip of a test cannot be shown, or ''. Without a client number it can only be whoever recorded the demo."""
    try:
        good = re.fullmatch('[0-9a-f]{40}', c['sha1']) and re.fullmatch('[0-9a-f]{64}', c['sha256']) and c['map'] and type(c['follow']) is bool and (type(c['client']) is int or c['client'] is None and not c['follow']) and all(type(c[k]) is int for k in ('t', 'start', 'end')) \
            and (c['start'], c['end']) == (max(0, c['t'] - BEFORE), c['t'] + AFTER) and c['start'] < c['t'] and not c['reasons'] and not c['checks'] and c['player'] == 'somebody'
    except (KeyError, TypeError):
        good = False
    return '' if good else 'a clip does not say what it shows'


def sets_wrong(test):
    """What is wrong with the sets themselves, or ''. Everybody may be in them once, in whatever role."""
    if test.get('shown') != SHOWN:
        return 'they are to be filmed in another way than this version does'
    keys = [x['key'] for s in test['sets'] for x in s['items']]
    if len(set(keys)) != len(keys):
        return 'somebody is in more than one set'
    for s in test['sets']:
        roles, many = [bool(x['listed']) for x in s['items']], {len(x['clips']) for x in s['items']}
        if roles[:1] != [True] or sum(roles) != 1 or not 1 <= len(roles) - 1 <= OTHERS or not s['arms'] or len(set(s['arms'])) != len(s['arms']) or not set(s['arms']) <= set(ARMS) or len(many) != 1 or not min(many):
            return 'a set is not made up as it should be'
    return next((w for s in test['sets'] for x in s['items'] for w in map(clip_wrong, x['clips']) if w), '')


def part_wrong(b, test):
    """Why the answers of one portion cannot be used, or ''. They have to be about exactly the people, roles, questions and clips that were sealed, from both people, and complete."""
    try:
        n = b['part']
        if b.get('test') != test['test'] or b.get('seal') != seal(test) or type(n) is not int or not 0 <= n < portions(test):
            return 'it does not belong to these clips'
        if b['version'] != test.get('version'):
            return 'it was made with another version'
        want = part_of(test, n, '', random.Random(0))['items']
        if exactly(b['items']) != exactly(want) or b.get('shown') != test.get('shown'):
            return 'the people or clips in it are not those that were sealed'
        if len(b['rounds']) != 2:
            return 'it needs the answers of two people'
        for r in b['rounds']:
            if sorted(r['order']) != list(range(len(want))) or set(r['answers']) - {str(i) for i in range(len(want))}:
                return 'there are answers about nobody in it'
            if len(r['answers']) != len(want):
                return 'not everything was answered'
            if any(a['look'] not in ANSWERS or a['sure'] not in SURE or type(a['known']) is not bool or type(a['note']) is not str or type(a['seconds']) is not int or a['seconds'] < 0 for a in r['answers'].values()):
                return 'an answer in it is not one that can be given'
        why = films_wrong(b, want)
        if why:
            return why
    except (KeyError, TypeError, AttributeError, ValueError):
        return 'it is damaged'
    return ''


def test_wrong(parts, test):
    """Why nothing may be said about a test yet, or ''. Every portion has to be there exactly once: the same answers twice would look like twice as many sets."""
    if sets_wrong(test):
        return 'The clips of this test cannot be used: %s.' % sets_wrong(test)
    parts = [b for b in parts if isinstance(b, dict) and b.get('test') == test['test']]
    for b in parts:
        why = part_wrong(b, test)
        if why:
            return 'The answers of portion %s cannot be used: %s.' % (b['part'] + 1 if type(b.get('part')) is int else '?', why)
    have = [b['part'] for b in parts]
    twice = sorted({n for n in have if have.count(n) > 1})
    if twice:
        return 'The answers of portion %s are there more than once.' % ', '.join(str(n + 1) for n in twice)
    left = portions(test) - len(have)
    return 'Not everything has been watched by both people yet: %d of %d portions are missing.' % (left, portions(test)) if left else ''


def arms(parts, rules):
    """{question: what both people said}. For every set: 1 when the one the app chose is worth a closer look, minus the share of the others who are. Only yes counts, maybe does not.
    Only people both could judge, and only sets in which that is the one the app chose and somebody else. The parts have to be checked before (test_wrong).
    luck: how often so many of the chosen ones would be picked if in every set it were chance which one the app chose, and the sets were independent. They are not quite: the app
    chose them by their numbers. So that is a yardstick, and no chance that somebody cheats."""
    out = {}
    for a in ARMS:
        rows, alike, missing, n, same = [], [], {True: dict(recognized=0, unclear=0, no_clip=0), False: dict(recognized=0, unclear=0, no_clip=0)}, 0, [0, 0]
        gone = {MISSING: 0, LOST: 0}
        for b in sorted(parts, key=lambda b: b['part']):
            per = {}
            for i, x in enumerate(b['items']):
                if a in x['arms']:
                    per.setdefault(x['set'], []).append((x, [r['answers'][str(i)] for r in b['rounds'][:2]]))
            for s, xs in sorted(per.items()):
                n += 1
                fine, why = [], (b.get('gone') or {}).get(str(s))
                if why:                                         # shown to nobody, or not the same to both: nobody in it counts
                    gone[why] += 1
                    for x, _ in xs:
                        missing[x['listed']]['no_clip'] += 1
                    continue
                for x, z in xs:
                    why = 'recognized' if any(y['known'] for y in z) else 'no_clip' if any(y['look'] == 'cannot' and y['note'] == NO_CLIP for y in z) else 'unclear' if any(y['look'] == 'cannot' for y in z) else ''
                    if why:
                        missing[x['listed']][why] += 1
                    else:
                        fine.append((x['listed'], [y['look'] == 'yes' for y in z]))
                        same = [same[0] + (z[0]['look'] == z[1]['look']), same[1] + 1]
                if any(q for q, _ in fine) and any(not q for q, _ in fine):
                    rows.append(fine)
                    much = [x.get('looks') or 0 for x, _ in xs]
                    alike.append(all(much[0] <= 2 * y and y <= 2 * much[0] for y in much[1:]))
        people = []
        for i in (0, 1):
            d, by, rng = [], [], random.Random(1)
            for fine in rows:
                first, others = next(z[i] for q, z in fine if q), [z[i] for q, z in fine if not q]
                d.append(first - sum(others) / len(others))
                by.append((first + sum(others), 1 + len(others), first))
            again = sorted(sum(rng.choice(d) for _ in d) / len(d) for _ in range(2000)) if d else []
            part = lambda want: [x for x, y in zip(d, alike) if y == want]
            people.append(dict(alike=[(len(x), round(sum(x) / len(x), 4) if x else None) for x in (part(True), part(False))], chosen=sum(x[2] for x in by), more=round(sum(d) / len(d), 4) if d else None, low=round(again[50], 4) if d else None, high=round(again[1949], 4) if d else None, luck=by_luck([x[:2] for x in by], sum(x[2] for x in by)) if d else 1.0,
                               others=sum(x[0] - x[2] for x in by), of_others=sum(x[1] - 1 for x in by)))
        good = all(x['luck'] <= rules['by_luck'] and x['more'] > 0 for x in people) if rows else False
        out[a] = dict(sets=n, judged=len(rows), needed=rules['least_sets'], people=people, missing=dict(chosen=missing[True], others=missing[False]), same_answer=same, gone=dict(missing=gone[MISSING], lost=gone[LOST]),
                      outcome='too few to say' if len(rows) < rules['least_sets'] else 'useful' if good else 'not shown to be useful')
    return out


def arm_text(name, a):
    """One question's answers in words."""
    out = ['%s: %d sets, %d could be judged by both people (%d are needed).' % (ARMS[name], a['sets'], a['judged'], a['needed'])]
    for w, x in zip(('First', 'Second'), a['people']):
        if a['judged']:
            out.append('%s person: would look closer at %d of %d the app chose and at %d of %d others. That is %+d points for each set (%+d to %+d). If it made no difference whom the app chose, that many or more in about %s of 100, as if the sets had nothing to do with each other.' % (
                w, x['chosen'], a['judged'], x['others'], x['of_others'], round(100 * x['more']), round(100 * x['low']), round(100 * x['high']), luck_text(x['luck'])))
    gone = [(k, a['missing']['chosen'][k], a['missing']['others'][k]) for k in ('recognized', 'unclear', 'no_clip')]
    if any(x + y for _, x, y in gone):
        out.append('Left out: ' + ', '.join('%s %d the app chose and %d others' % (dict(recognized='recognized', unclear='could not be judged', no_clip='no clip')[k], x, y) for k, x, y in gone if x + y) + '.')
    if any(a['gone'].values()):
        out.append('Sets that count for nobody: %d because %s, %d because %s.' % (a['gone']['missing'], MISSING, a['gone']['lost'], LOST))
    if a['judged']:
        out.append('In %d of these sets the others were looked at by the app about as much (half to twice): %s points there, %s in the rest.' % (a['people'][0]['alike'][0][0], *(
            ' and '.join('%+d' % round(100 * x['alike'][i][1]) if x['alike'][i][1] is not None else 'no' for x in a['people']) for i in (0, 1))))
    out.append('The two gave the same answer for %d of %d people.' % tuple(a['same_answer']))
    out.append({'useful': 'Both people found the ones the app chose worth a look more often than others from the same matches. That says nothing about whether anybody cheats.',
                'too few to say': 'That is too few to say anything.', 'not shown to be useful': 'It was not shown that this is better than picking anybody from the same matches.'}[a['outcome']])
    return out


def test_text(parts, test):
    return [arm_text(k, a) for k, a in arms([b for b in parts if b.get('test') == test['test']], test['rules']).items()]


def minutes(parts):
    """How long each of the two people took for everything."""
    return [round(sum(a['seconds'] for b in parts for a in b['rounds'][i]['answers'].values()) / 60, 1) for i in (0, 1)]


def delivered(b, i):
    """The fingerprint of everything that is played for one person of a portion: which clips, and which films of them."""
    return hashlib.sha256(json.dumps(b['films'][i], sort_keys=True).encode()).hexdigest()


def _nobody(b, s, why):
    """A set counts for nothing, for both people alike. Whoever has not answered yet is not asked."""
    b['gone'][str(s)] = why
    for r in b['rounds']:
        for i, x in enumerate(b['items']):
            if x['set'] == s and str(i) not in r['answers']:
                r['answers'][str(i)] = dict(look='cannot', sure='middle', known=False, note=NO_CLIP, seconds=0)


def lock(b, films):
    """Fixes what both people of a test get to see, before the first of them sees anything. films: for each person of the portion the SHA-256 of the film of every clip, None where there is none.
    Of every film the fingerprint of its clip and its own are kept, nothing else.
    The rule, decided before any test: a set in which a single film is missing is shown to nobody, is counted as that, and is never recorded later. Nobody judges a part of what was sealed."""
    if b.get('films') is not None:
        raise RuntimeError('What is watched was fixed already.')
    if [len(f) for f in films] != [len(x['clips']) for x in b['items']]:
        raise RuntimeError('These are not the films of these clips.')
    b['films'], b['gone'] = [[dict(clip=stamp(c), sha256=h) for c, h in zip(x['clips'], f)] for x, f in zip(b['items'], films)], {}
    for r in b['rounds']:
        r['served'] = {}
    for s in sorted({x['set'] for x, f in zip(b['items'], films) if None in f}):
        _nobody(b, s, MISSING)


def lose(b, i):
    """A film was gone or changed after that. Its set counts for nobody, also for whoever has judged it already: another film would be another question."""
    if str(b['items'][i]['set']) not in b['gone']:
        _nobody(b, b['items'][i]['set'], LOST)


def films_wrong(b, want):
    """Why the films of a portion do not prove that both people were given everything that was sealed, or ''. It is no proof that anybody looked."""
    if [[f['clip'] for f in x] for x in b['films']] != [[stamp(c) for c in x['clips']] for x in want]:
        return 'the films in it are not of the clips that were sealed'
    sets_ = {x['set'] for x in want}
    if set(b['gone']) - {str(s) for s in sets_} or set(b['gone'].values()) - {MISSING, LOST}:
        return 'it says that something is missing that is not in it'
    for s in sets_:
        here, why = [i for i, x in enumerate(want) if x['set'] == s], b['gone'].get(str(s))
        whole = all(type(f['sha256']) is str and re.fullmatch('[0-9a-f]{64}', f['sha256']) for i in here for f in b['films'][i])
        if whole == (why == MISSING):
            return 'a film is missing in it, or is said to be'
        for i in here:
            for r in b['rounds']:
                a = r['answers'][str(i)]
                hashes = [f['sha256'] for f in b['films'][i]]
                none, seen = a['look'] == 'cannot' and a['note'] == NO_CLIP, a.get('shown') == delivered(b, i) and r['served'].get(str(i)) == a.get('got') == hashes and a.get('watched') is True
                if not (none if why == MISSING else none or seen if why else seen and not none):
                    return 'somebody was not given every clip they were asked about'
                if seen and not (type(r.get('begun')) is list and r['begun'] and all(type(t) is str for t in r['begun'])):
                    return 'nobody said whose turn it was'
    return ''


def turn(b):
    """Whose turn it is: the first who has not answered everything, or None when all are done."""
    return next((i for i, r in enumerate(b['rounds']) if len(r['answers']) < len(b['items'])), None)


def begin(b, who):
    """Somebody says: I am person who + 1, and it is my turn. Returns their pass. Without it nothing is shown and no answer counts. It is good for one page, one person and one portion:
    whoever opens the page again is asked again, and the pass before is worth nothing from then on. It is no proof of who sits there."""
    i = turn(b)
    if i is None or type(who) is not int or who != i:
        raise RuntimeError(NOT_YOURS)
    if b.get('test') and b.get('films') is None:
        raise RuntimeError('Nobody can watch before it is fixed what is shown.')
    r = b['rounds'][i]
    r['pass'] = secrets.token_hex(16)
    r['begun'] = r.get('begun', []) + [time.strftime('%Y-%m-%d %H:%M:%S')]
    if b.get('test'):                                        # a page that is opened again gets every film again
        r['served'] = {k: x for k, x in r['served'].items() if k in r['answers']}
    return r['pass']


def seat(b, pass_):
    """Whose turn it is, when this is their pass. Otherwise None."""
    i = turn(b)
    mine = b['rounds'][i].get('pass') if i is not None else None
    return i if type(pass_) is str and mine and secrets.compare_digest(pass_.encode(), mine.encode()) else None


def asked(b, pass_, n):
    """Which person of the portion the n-th on the screen of the one with this pass is, or None."""
    i = seat(b, pass_)
    k = b['rounds'][i]['order'][n] if i is not None and type(n) is int and 0 <= n < len(b['items']) else None
    return None if k is None or str(k) in b['rounds'][i]['answers'] else k


def sent(b, pass_, n, j):
    """This whole film was sent to the page of the one with this pass. False when it is not their turn any more: then it does not count."""
    k = asked(b, pass_, n)
    if k is None or b.get('films') is None or not 0 <= j < len(b['films'][k]):
        return False
    b['rounds'][turn(b)]['served'].setdefault(str(k), [None] * len(b['films'][k]))[j] = b['films'][k][j]['sha256']
    return True


def leave(b, n):
    """Whoever has no clip at all cannot be judged. Never in a test: there it is decided for everybody before anybody watches."""
    r = b['rounds'][turn(b)]
    r['answers'][str(r['order'][n])] = dict(look='cannot', sure='middle', known=False, note=NO_CLIP, seconds=0)


def answer(b, n, d):
    """n: which one of those on the screen of whoever watches now, d: with their pass. An answer stays as it is."""
    i = turn(b)
    if i is None:
        raise RuntimeError('Everything is answered already.')
    if seat(b, d.get('pass')) is None:
        raise RuntimeError(NOT_YOURS)
    r = b['rounds'][i]
    if not str(n).lstrip('-').isdigit() or not 0 <= int(n) < len(b['items']) or d.get('look') not in ANSWERS or d.get('sure', 'middle') not in SURE:
        raise RuntimeError('Please choose an answer.')
    k = str(r['order'][int(n)])
    if k in r['answers']:
        raise RuntimeError('This one is answered already, and answers cannot be changed.')
    more = {}
    if b.get('test'):
        want = [f['sha256'] for f in b['films'][int(k)]]
        if r['served'].get(k) != want or d.get('got') != want:                      # what was sent, and what the page says arrived
            raise RuntimeError('Not every clip of this player has been loaded yet. Please watch them all, and choose again.')
        if d.get('watched') is not True:
            raise RuntimeError('Please watch every clip to its end first, and say so.')
        if re.sub(r'\s+', ' ', str(d.get('note') or '')) == NO_CLIP:
            raise RuntimeError('Please write something else in the note.')
        more = dict(shown=delivered(b, int(k)), got=want, watched=True)
    r['answers'][k] = dict(more, look=d['look'], sure=d.get('sure', 'middle'), known=bool(d.get('known')), note=re.sub(r'\s+', ' ', str(d.get('note') or ''))[:500], seconds=max(0, min(3600, int(d.get('seconds') or 0))))
    if len(r['answers']) == len(b['items']):
        r.pop('pass', None)                                  # done: whatever this page still sends is not about the next person


def by_luck(sets_, k):
    """How often k or more of those who were put forward would be chosen if in every set it were luck which of them that is: sets_ = [(how many were chosen, how many could be
    judged)]. Only people of one set are compared with each other, because they played in the same demos."""
    p = [1.0]
    for yes, n in sets_:
        x = yes / n
        p = [(p[i] if i < len(p) else 0) * (1 - x) + (p[i - 1] * x if i else 0) for i in range(len(p) + 1)]
    return sum(p[k:])


def luck_text(p):
    """Never rounded to the better side of a limit."""
    return 'less than 0.1' if p < 0.001 else '%.1f' % (math.ceil(1000 * p - 1e-9) / 10) if p < 0.099 else '%d' % math.ceil(100 * p - 1e-9)


def judged(b, i, both=(), never=()):
    """{set: (how many were chosen, how many could be judged, whether the one who was put forward was chosen)} of one watcher, only where that one and somebody else could be judged.
    both: only people all of these watchers could judge. never: people who do not count."""
    per = {}
    for n, x in enumerate(b['items']):
        a = b['rounds'][i]['answers'][str(n)]
        if x['key'] not in never and not any(q['known'] or q['look'] == 'cannot' for q in [a] + [b['rounds'][j]['answers'][str(n)] for j in both]):
            per.setdefault(x['set'], {True: [], False: []})[x['listed']].append(a['look'] == 'yes')
    return {s: (sum(x[True]) + sum(x[False]), len(x[True]) + len(x[False]), sum(x[True])) for s, x in per.items() if x[True] and x[False]}


def together(checks):
    """All finished blind checks as one: a line for each of the two watchers, or [] with fewer than two checks. Only checks with at least two watchers that were made with the same
    version of the app as the last one, never those of a test (arms), only people both could judge, and everybody counts once, the first time they were shown, in whatever role."""
    checks = [b for b in checks if len(b['rounds']) > 1 and turn(b) is None and not b.get('test')]
    checks, seen, rows = [b for b in checks if b['version'] == checks[-1]['version']], set(), []
    if len(checks) < 2:
        return []
    for b in checks:
        a, z = judged(b, 0, (0, 1), seen), judged(b, 1, (0, 1), seen)
        rows += [(a[s], z[s]) for s in sorted(set(a) & set(z))]
        seen |= {x['key'] for x in b['items']}
    out = ['All %d finished blind checks together: %d of the %d sets that are needed could be judged by both people.' % (len(checks), len(rows), ENOUGH)]
    if len(rows) >= LEAST:
        for i in (0, 1):
            p = by_luck([r[i][:2] for r in rows], sum(r[i][2] for r in rows))
            out.append('%s person: chose %d of %d the app put forward. If it made no difference whom the app chose, that many or more in about %s of 100.' % (('First', 'Second')[i], sum(r[i][2] for r in rows), len(rows), luck_text(p)))
    return out


def result(b, names):
    """What came out, one text for everybody who watched, and who was who. Only when all are done."""
    if turn(b) is not None:
        return None
    out, rows = [], [dict(n=i + 1, name=names(x['key']), key=x['key'], listed=x['listed'], set=x['set'], answers=[r['answers'][str(i)] for r in b['rounds']]) for i, x in enumerate(b['items'])]
    for r in b['rounds']:
        c, gone = {True: [0, 0], False: [0, 0]}, {True: [0, 0], False: [0, 0]}
        for i, x in enumerate(b['items']):
            a = r['answers'][str(i)]
            if a['known'] or a['look'] == 'cannot':
                gone[x['listed']][0 if a['known'] else 1] += 1
                continue
            yes = a['look'] == 'yes'
            c[x['listed']][0] += yes
            c[x['listed']][1] += 1
        (p, n), (q, m) = c[True], c[False]
        text = ['Worth a closer look: %d of %d people the app put forward, and %d of %d others.' % (p, n, q, m)]
        if sum(map(sum, gone.values())):
            text.append('Left out because they were recognized: %d put forward, %d others. Because it could not be judged: %d and %d.' % (gone[True][0], gone[False][0], gone[True][1], gone[False][1]))
        whole = list(judged(b, len(out)).values())
        if len(whole) < LEAST:
            text.append('That is too few to say whether the app\'s list is any good. It takes at least %d of those it put forward, each with others from the same demos.' % LEAST)
        elif sum(x[2] for x in whole) <= sum(x[0] / x[1] for x in whole):
            text.append('The app\'s list was no better than picking anybody from the same demos.')
        else:
            luck = by_luck([x[:2] for x in whole], sum(x[2] for x in whole))
            text.append('If the list were no better than picking anybody from the same demos, a result like this would come up in about %s of 100 checks.' % luck_text(luck))
        took = max(1, round(sum(a['seconds'] for a in r['answers'].values()) / 60))
        text.append('It took %s.' % ('a minute' if took == 1 else '%d minutes' % took))
        out.append(text)
    if len(b['rounds']) > 1:
        a, z = (b['rounds'][i]['answers'] for i in (0, 1))
        both = [i for i in a if not any(x['known'] or x['look'] == 'cannot' for x in (a[i], z[i]))]
        out.append(['The first two gave the same answer for %d of %d.' % (sum(a[i]['look'] == z[i]['look'] for i in both), len(both))])
    return dict(text=out, rows=rows)
