"""What a player could hear: sounds made by other players, rebuilt from the demo.

Every event on a player entity (footsteps, jumps, landings, jump pads, firing, weapon switches, pain, item use)
plays a sound at that player's position. The demo holds the player events the recording player's game received.
That is not every audible source: projectiles in flight, LG beams and item sounds are not included, and a player's
second event in one server frame arrives as a separate event (counted only with `extra`). So "no qualifying event
recorded" never proves the player heard nothing.

Hearing range follows the Quake 3 engine that Quake Live is built on: full volume within 80 units, then fading
linearly to silence at about 1,330 units. Sounds are not muffled by walls in this engine.
Only used for exact-aim players (the listener's position is known exactly).
"""
import bisect
from collections import defaultdict

import numpy as np

HEAR_DIST = 1330.0
NAMES = {1: 'footstep', 2: 'footstep', 3: 'splash', 4: 'wading', 5: 'swimming', 6: 'landing', 7: 'landing',
         8: 'landing', 9: 'jump pad', 10: 'jump', 18: 'weapon switch', 20: 'firing', 21: 'item use', 53: 'pain', 54: 'death',
         55: 'death', 56: 'death'}


class Sounds:
    def __init__(self, d, extra=None):
        """extra: sound events sent as separate events (a player's second event in one server frame), as
        (t, client, event, x, y, z). Without it, only events carried on the player entity are used (the count the
        scored checks have always used)."""
        self.d = d
        by = defaultdict(list)
        for t, c, ev, x, y, z in sorted(list(d.ent_sounds) + list(extra or [])):
            by[c].append((t, ev, x, y, z))
        self.t = {c: [x[0] for x in v] for c, v in by.items()}
        self.ev = {c: v for c, v in by.items()}

    def last_heard(self, listener, source, t, window=10000):
        """The most recent sound from source in the `window` ms before t that the listener could hear, as
        dict(ago=ms before t, what, dist), or None."""
        ts = self.t.get(source)
        if not ts:
            return None
        d = self.d
        p = d.pov
        k = bisect.bisect_right(ts, t) - 1
        while k >= 0 and ts[k] >= t - window:
            tt, ev, x, y, z = self.ev[source][k]
            i = d.pov_index.get(tt)
            if i is None:
                i = d.pov_index.get(tt - 25) or d.pov_index.get(tt + 25)
            if i is not None and int(p['client'][i]) == listener:
                dist = float(np.linalg.norm(np.array([x - p['ox'][i], y - p['oy'][i], z - p['oz'][i]])))
                if dist <= HEAR_DIST:
                    return dict(ago=int(t - tt), what=NAMES.get(ev, 'sound'), dist=round(dist))
            k -= 1
        return None

    def heard(self, listener, source, t0, t1):
        """The first sound from source in [t0, t1] that the listener was close enough to hear, or None."""
        ts = self.t.get(source)
        if not ts:
            return None
        d = self.d
        k = bisect.bisect_left(ts, t0)
        while k < len(ts) and ts[k] <= t1:
            t, ev, x, y, z = self.ev[source][k]
            i = d.pov_index.get(t)
            if i is None:
                i = d.pov_index.get(t - 25) or d.pov_index.get(t + 25)
            if i is not None and int(d.pov['client'][i]) == listener:
                p = d.pov
                dist = float(np.linalg.norm(np.array([x - p['ox'][i], y - p['oy'][i], z - p['oz'][i]])))
                if dist <= HEAR_DIST:
                    return dict(t=t, what=NAMES.get(ev, 'sound'), dist=round(dist))
            k += 1
        return None


def full(d):
    """Sounds including the separately sent events (v0.18.7). Recorded as extra data next to the older count."""
    try:
        import qla_context
        return Sounds(d, extra=qla_context.load_extra(d, d.dir)['sounds'])
    except Exception:
        return None
