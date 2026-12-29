"""The one picture in the look at a player: how soon their aim answers an enemy who moves differently, next to what is usual. Drawn here once, for the app and for the
case file. It is measured from real demos; only the aimbot next to it is simulated, and it says so."""
import html

import integrity

# What people do (first where they are seen in somebody else's recording, then where their aim is known exactly), for each of integrity.WHEN after their ping (integrity.late),
# from 376 demos with 824 people. The aim follows most of what an enemy did 200 to 225 ms ago. Then an aimbot that watches the screen, planted into 73 player-matches of the same demos.
USUAL = ((0.028, 0.028, 0.029, 0.031, 0.039, 0.044, 0.057, 0.079, 0.088, 0.068, 0.032, 0.022), (0.017, 0.013, 0.014, 0.019, 0.024, 0.028, 0.051, 0.072, 0.055, 0.017, 0.000, 0.004))
BOT = (0.037, 0.056, 0.523, 0.316, 0.291, 0.313, 0.320, 0.333, 0.356, 0.374, 0.350, 0.309)
DIFFER = tuple(0.008 if t <= 150 else 0.028 for t in integrity.WHEN)      # how much people differ from each other
LITTLE, LEAST = 4.4, 2000        # and how much chance adds, over the square root of the weight. Below this weight the line would only show chance


def answer(rows):
    """From [(curve with its weight at the end, whether the aim is known exactly)] of all matches: dict(when, this, usual, low, high, bot), or None with too little to go by.
    low to high: where 9 of 10 people with that much to go by are."""
    rows = [(x[:-1], x[-1], int(bool(exact))) for x, exact in rows if x and x[-1] > 0]
    total = sum(w for _, w, _ in rows)
    if total < LEAST:
        return None
    mean = lambda f: [sum(w * f(x, e)[i] for x, w, e in rows) / total for i in range(len(integrity.WHEN))]
    this, usual = mean(lambda x, e: x), mean(lambda x, e: USUAL[e])
    wide = [1.645 * (d * d + LITTLE * LITTLE / total) ** 0.5 for d in DIFFER]
    r = lambda xs: [round(x, 3) for x in xs]
    return dict(when=list(integrity.WHEN), this=r(this), usual=r(usual), low=r(a - b for a, b in zip(usual, wide)), high=r(a + b for a, b in zip(usual, wide)), bot=list(BOT))


W, H, LEFT, RIGHT, TOP, FOOT = 520, 230, 38, 14, 26, 40


def svg(c, name='This player'):
    """One picture for the screen and for paper. The colors come from the page, light or dark, and fall back to the light ones."""
    e, when = html.escape, c['when']
    top = max(0.6, max(c['this']) * 1.05)
    low = min(-0.05, min(c['this']) * 1.05)
    x = lambda t: round(LEFT + (W - LEFT - RIGHT) * (t - when[0]) / (when[-1] - when[0]), 1)
    y = lambda v: round(TOP + (H - TOP - FOOT) * (top - max(low, min(top, v))) / (top - low), 1)
    line = lambda ys: ' '.join('%s,%s' % (x(t), y(v)) for t, v in zip(when, ys))
    soft, grid, own, bot = 'var(--soft,#66666b)', 'var(--line,#dcdce0)', 'var(--c1,#257de0)', 'var(--c2,#c2500f)'
    say = lambda px, py, s, fill=soft, anchor='start', more='': '<text x="%s" y="%s" fill="%s" text-anchor="%s"%s>%s</text>' % (px, py, fill, anchor, more, e(s))
    out = ['<svg class="answer" viewBox="0 0 %d %d" role="img" aria-label="%s" style="width:100%%;max-width:%dpx;height:auto;font:11px system-ui,sans-serif">' % (W, H, e(words(c, name), True), W)]
    out.append('<rect x="%s" y="%s" width="%s" height="%s" fill="var(--side,#f5f5f7)"/>' % (x(25), TOP, round(x(150) - x(25), 1), H - TOP - FOOT))
    out.append(say(x(25) + 6, TOP - 9, 'Sooner than a person can see and react'))
    for v in [0.0] + [0.2 * i for i in range(1, 6) if 0.2 * i <= top]:
        out.append('<line x1="%s" x2="%s" y1="%s" y2="%s" stroke="%s"/>' % (LEFT, W - RIGHT, y(v), y(v), grid) + say(LEFT - 6, y(v) + 4, '%d%%' % round(100 * v), anchor='end'))
    out.append('<polygon points="%s %s" fill="%s" opacity=".18"/>' % (line(c['high']), ' '.join(reversed(line(c['low']).split())), soft))
    out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="1.5"/>' % (line(c['usual']), soft))
    out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="1.5" stroke-dasharray="5 4"/>' % (line(c['bot']), bot))
    out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="2.5" stroke-linejoin="round"/>' % (line(c['this']), own))
    for t in (50, 100, 150, 200, 250, 300):
        out.append(say(x(t), H - FOOT + 16, '%d ms' % t if t == 300 else str(t), anchor='middle'))
    out.append(say((LEFT + W - RIGHT) / 2, H - 6, 'Time after they could see an enemy move differently', anchor='middle'))
    for i, t in enumerate(when):                                       # what the lines say exactly, under the mouse
        a, b = x(t) if not i else (x(when[i - 1]) + x(t)) / 2, x(t) if i == len(when) - 1 else (x(when[i + 1]) + x(t)) / 2
        out.append('<rect x="%.1f" y="%s" width="%.1f" height="%s" fill="transparent"><title>%s</title></rect>' % (a, TOP, b - a, H - TOP - FOOT, e(
            'After %d ms. %s: %d%%. Usual: %d%%, 9 of 10 between %d%% and %d%%. Aimbot in a test: %d%%' % (t, name, *(round(100 * c[k][i]) for k in ('this', 'usual', 'low', 'high', 'bot'))))))
    return ''.join(out) + '</svg>'


def key(name='This player'):
    """What the lines are, in words beside a piece of each."""
    bit = lambda s: '<svg width="22" height="10" aria-hidden="true" style="vertical-align:middle;margin-right:5px">%s</svg>' % s
    return '<p class="soft key" style="display:flex;flex-wrap:wrap;gap:3px 16px;margin:4px 0">%s</p>' % ''.join('<span>%s%s</span>' % (bit(a), html.escape(b)) for a, b in (
        ('<line x2="22" y1="5" y2="5" stroke="var(--c1,#257de0)" stroke-width="2.5"/>', name), ('<rect width="22" height="10" fill="var(--soft,#66666b)" opacity=".18"/><line x2="22" y1="5" y2="5" stroke="var(--soft,#66666b)" stroke-width="1.5"/>', 'Usual, and where 9 of 10 players are'),
        ('<line x2="22" y1="5" y2="5" stroke="var(--c2,#c2500f)" stroke-width="1.5" stroke-dasharray="5 4"/>', 'An aimbot, simulated')))


def words(c, name='This player'):
    """The picture in one or two sentences."""
    early = [i for i, t in enumerate(c['when']) if t <= 150]
    over = [i for i in early if c['this'][i] > c['high'][i]]
    many = 'their aim answers sooner than nearly everybody\'s' if len(over) >= 2 or any(c['this'][i] > 1.5 * c['high'][i] for i in over) else 'within 150 ms their aim answers about as little as everybody\'s'
    return 'How much of an enemy\'s new movement the aim takes over, and when: %s.' % many
