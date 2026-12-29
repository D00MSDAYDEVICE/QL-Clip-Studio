"""Possible second accounts, from playstyle fingerprints (qla_style) plus sensitivity and setup.

How "similar" is judged, using only the data itself:
  * Known-different pairs: two accounts that played in the same match at the same time are different people.
    Their fingerprint distances show how close two different people usually are.
  * A pair that was never seen together and is closer than almost all known-different pairs is a lead.
  * Self-test on every run: each player with enough demos has their demos split into two halves. If the method
    works, a player's first half should look most like their own second half. The hit rate is shown on the page,
    so you can see how much to trust the leads on your own data.
Context only: never used in the suspicion score.
"""
import bisect
from collections import defaultdict

import numpy as np

import qla_links as L
import qla_style as S

MIN_DEMOS_SELFTEST = 4
LEAD_PCT = 0.02        # closer than 98% of known-different pairs
STRONG_PCT = 0.005


def accounts(results):
    """steam -> list of (slug, style dict)."""
    acc = defaultdict(list)
    for r in sorted(results, key=lambda r: (r.get('date') or '', r['slug'])):
        if r.get('_dup'):
            continue
        for sid, st in (r.get('styles') or {}).items():
            if sid in (r.get('_skip_styles') or ()):
                continue    # counted from another demo of the same match
            acc[sid].append((r['slug'], st))
    return acc


def reliable_sens(P):
    s = S.sens_of(P)
    if not s:
        return None
    strong = [x for x in P['sens'] if x[1] >= 0.5]
    if not strong:
        return None
    if s['agree'] < max(1, 0.6 * s['demos']):
        return dict(s, mixed=True)
    return s


def _dist_rows(F, sd):
    """Function giving distances from one account to all accounts at once (same formula as S.distance)."""
    valid = ~np.isnan(F)
    good_sd = sd > 0

    def row(i):
        ok = valid & valid[i] & good_sd
        cnt = ok.sum(axis=1)
        z = np.where(ok, (F - F[i]) / np.where(good_sd, sd, 1.0), 0.0)
        with np.errstate(invalid='ignore', divide='ignore'):
            d = np.sqrt((z * z).sum(axis=1) / np.maximum(cnt, 1))
        d[cnt < 8] = np.nan
        return d, cnt
    return row


def _sens_match_counts(sens, stable):
    """For every account with a sensitivity: how many stable accounts share that step (including itself if stable)."""
    keys = list(stable)
    Q = np.array([stable[k]['q'] for k in keys], dtype=float)
    out = {}
    for sid, v in sens.items():
        if not v:
            continue
        qb = v['q']
        out[sid] = int(np.sum(np.abs(Q - qb) <= 0.004 * np.maximum(Q, qb) + 0.02)) if len(Q) else 0
    return out


PING_CLOSE = 12        # ms: medians this close on the same server are "similar"
PING_FAR = 30          # ms (and 35%): further apart than this on the same server are "different"


def ping_profiles(results):
    """steam -> server name -> list of (median ping, date) with ONE entry per match (each demo's 40-100 scoreboard
    updates are summarised by their median first, and extra recordings of the same match are already left out)."""
    prof = defaultdict(lambda: defaultdict(list))
    for r in results:
        if r.get('_dup'):
            continue
        host = r.get('host') or '?'
        for sid, v in (r.get('pings') or {}).items():
            if v and v[1] >= 3:
                prof[sid][host].append((v[0], (r.get('date') or '')[:10]))
    return prof


def _summ(obs):
    p = sorted(x[0] for x in obs)
    d = sorted(x[1] for x in obs if x[1])
    q = lambda f: p[min(len(p) - 1, int(f * (len(p) - 1) + 0.5))]   # noqa: E731
    return dict(med=round(float(np.median(p))), lo=q(0.25), hi=q(0.75), n=len(p),
                first=d[0][:7] if d else '', last=d[-1][:7] if d else '')


def ping_compare(pa, pb):
    """Ping of two accounts on the servers (by name) both played on: (rows, verdict). Context only.
    Each row: server, summary A, summary B, months apart. 'different' needs a clear gap on a server where both
    have 2+ matches; differences seen months apart are reported but not called different (ISPs and homes change)."""
    if not pa or not pb:
        return [], None
    rows = []
    for h in set(pa) & set(pb):
        a, b = _summ(pa[h]), _summ(pb[h])
        gap = None
        if a['last'] and b['first'] and a['first'] and b['last']:
            ya = lambda m: int(m[:4]) * 12 + int(m[5:7])   # noqa: E731
            gap = max(0, max(ya(a['first']), ya(b['first'])) - min(ya(a['last']), ya(b['last'])))
        rows.append((h, a, b, gap))
    if not rows:
        return [], None
    rows.sort(key=lambda x: -(x[1]['n'] + x[2]['n']))
    def far(r):
        a, b = r[1], r[2]
        gap = abs(a['med'] - b['med']) > max(PING_FAR, 0.35 * max(a['med'], b['med']))
        return gap and (a['hi'] < b['lo'] or b['hi'] < a['lo'])   # their usual ranges do not overlap either
    solid = [r for r in rows if r[1]['n'] >= 2 and r[2]['n'] >= 2 and (r[3] is None or r[3] <= 3)]
    if any(far(r) for r in solid):
        v = 'different'
    elif solid and all(abs(r[1]['med'] - r[2]['med']) <= PING_CLOSE for r in solid):
        v = 'similar'
    elif any(far(r) for r in rows):
        v = 'different, but few matches or months apart'
    else:
        v = 'mixed' if solid else 'too little data'
    return rows[:4], v


def build(results, players=None, log=print):
    acc = accounts(results)
    pings = ping_profiles(results)
    ix = L.Index(results)
    pooled = {sid: S.pool([st for _, st in v]) for sid, v in acc.items()}
    feats = {sid: S.features(P) for sid, P in pooled.items()}
    feats = {sid: f for sid, f in feats.items() if f[1].sum() >= 10}
    sens = {sid: reliable_sens(pooled[sid]) for sid in pooled}
    if len(feats) < 6:
        return None
    ids = list(feats)
    pos = {sid: k for k, sid in enumerate(ids)}
    F = np.array([feats[s_][0] for s_ in ids])
    sd = np.nanstd(F, axis=0)
    row = _dist_rows(F, sd)

    # known-different pairs: seen in the same match at the same time (candidates come from shared demos)
    by_slug = defaultdict(list)
    for sid in ids:
        for slug in ix.spans[sid]:
            by_slug[slug].append(sid)
    pairs = set()
    for lst in by_slug.values():
        for x in range(len(lst)):
            for y in range(x + 1, len(lst)):
                a, b = lst[x], lst[y]
                pairs.add((a, b) if pos[a] < pos[b] else (b, a))
    null = []
    together = set()
    for a, b in pairs:
        tog, _ = ix.together(a, b)
        if tog:
            together.add((a, b))
            together.add((b, a))
            dd, n = S.distance(feats[a][0], feats[b][0], sd)
            if dd is not None:
                null.append(dd)
    null.sort()

    def pct(dd):
        return bisect.bisect_right(null, dd) / len(null) if null else None

    # sensitivity: how often known-different people share a step (false match rate)
    sm = [S.sens_match(sens[a], sens[b]) for a, b in together if a < b and sens.get(a) and sens.get(b)
          and not sens[a].get('mixed') and not sens[b].get('mixed')]
    sens_false = (sum(sm) / len(sm)) if sm else None

    # self-test
    st = selftest(acc, sd, feats, ids, null, row)

    stable = {k: v for k, v in sens.items() if v and not v.get('mixed')}
    share_cnt = _sens_match_counts(sens, stable)
    ctx = dict(style_ok=st['tested'] >= 8 and st['top1'] / st['tested'] >= 0.5, n_cmp=max(1, len(ids) - 1))
    # Which pairs could get a level at all: pct <= 0.05, or pct <= 0.20 with a shared, uncommon, stable mouse step
    # (see level()). Everything else only matters for the top-5 filler list.
    cut05 = null[min(len(null) - 1, int(0.05 * len(null)))] if null else None
    cut20 = null[min(len(null) - 1, int(0.20 * len(null)))] if null else None
    SQ = np.array([stable[s_]['q'] if s_ in stable else np.nan for s_ in ids], dtype=float)
    n_st = max(1, len(stable) - 2)
    SH = np.array([(share_cnt.get(s_, 0) - 2) / n_st <= 0.03 if s_ in stable else False for s_ in ids])
    names_cache = {}

    def top_names(b):
        if b not in names_cache:
            names_cache[b] = [x for x, _ in ix.names[b].most_common(4)]
        return list(names_cache[b])

    leads = {}
    for a in ids:
        d_all, n_all = row(pos[a])
        d_all = d_all.copy()
        d_all[pos[a]] = np.nan
        okd = ~np.isnan(d_all)
        idx = np.where(okd)[0]
        if not len(idx):
            leads[a] = []
            continue
        order = idx[np.argsort(d_all[idx], kind='stable')]
        cand = set()
        if cut05 is not None:
            cand.update(int(k) for k in idx[d_all[idx] <= cut05])
            if a in stable:
                qa = stable[a]['q']
                with np.errstate(invalid='ignore'):
                    m_ = (d_all <= cut20) & SH & (np.abs(SQ - qa) <= 0.004 * np.maximum(SQ, qa) + 0.02)
                cand.update(int(k) for k in np.where(m_)[0])
        # filler: the closest pairs whose sensitivity is not known to differ, then the closest overall
        # (anything within 0.001 of the 5th is included too, so ties after rounding are ordered exactly as before)
        sa = sens.get(a)
        for want_nf in (True, False):
            got, lim = 0, None
            for k in order:
                b = ids[k]
                if (a, b) in together:
                    continue
                if lim is not None and d_all[k] > lim:
                    break
                if want_nf:
                    sb = sens.get(b)
                    if (S.sens_match(sa, sb) if sa and sb else None) is False:
                        continue
                cand.add(int(k))
                got += 1
                if got == 5:
                    lim = d_all[k] + 0.001
        out = []
        for k in cand:
            b = ids[k]
            if (a, b) in together:
                continue
            dd = float(d_all[k])
            p = pct(dd)
            smatch = S.sens_match(sens.get(a), sens.get(b)) if sens.get(a) and sens.get(b) else None
            out.append(dict(steam=b, d=round(dd, 3), pct=p, n=int(n_all[k]), sens=smatch,
                            sens_a=sens.get(a), sens_b=sens.get(b), demos=len(acc[b]),
                            names=top_names(b)))
            sh, pv = ping_compare(pings.get(a), pings.get(b))
            if sh:
                out[-1]['ping'] = dict(servers=sh, verdict=pv)
        out.sort(key=lambda x: (x['d'], pos[x['steam']]))   # same order as comparing in account order
        for x in out:
            sb = sens.get(x['steam'])
            if x['sens'] and sb:
                share = share_cnt.get(x['steam'], 0) - (1 if x['steam'] in stable else 0) \
                    - (1 if a in stable and S.sens_match(stable[a], sb) else 0)
                x['sens_share'] = share / max(1, len(stable) - 2)
            x['level'] = level(x, ctx)
        lv = [x for x in out if x['level']]
        if len(lv) > 3:   # matches several accounts equally well: not specific enough to call any of them strong
            for x in lv:
                if x['level'] == 'Strong':
                    x['level'] = 'Possible'
        rest = [x for x in out if not x['level']]
        rest.sort(key=lambda x: (x['sens'] is False, x['d']))
        leads[a] = (lv + rest)[:5]
    return dict(leads=leads, null_n=len(null), selftest=st, sens_false=sens_false, n_accounts=len(ids), ctx=ctx,
                n_sens=len(stable),
                sens=sens, together=together, feats=feats, n_demos={k: len(v) for k, v in acc.items()})


def level(x, ctx):
    """'Strong' / 'Possible' / '' for one candidate pair.

    Every account is compared with every other one, so the closest match always looks unusually close by chance.
    Style alone therefore only counts once the self-test shows it works on this data, and then only when the
    distance survives a correction for the number of accounts compared. A shared, uncommon mouse sensitivity is
    much more specific and carries most of the weight.
    """
    sa, sb = x['sens_a'] or {}, x['sens_b'] or {}
    stable = sa and sb and not sa.get('mixed') and not sb.get('mixed')
    if stable and x['sens'] is False:
        return ''   # different, stable mouse sensitivity: very likely different people
    if stable and x['sens']:
        share = x.get('sens_share')
        pct = x['pct'] if x['pct'] is not None else 1.0
        if share is None:
            return ''
        # a shared sensitivity alone is common (round values like 1.5 are popular), so playstyle must agree too
        if share <= 0.03 and pct <= 0.02 and sa.get('demos', 0) >= 2 and sb.get('demos', 0) >= 2:
            return 'Strong'
        one = min(sa.get('demos', 0), sb.get('demos', 0)) < 2   # a sensitivity read from a single demo is less sure
        if one:
            return 'Possible' if share <= 0.03 and pct <= 0.02 else ''
        if (share <= 0.10 and pct <= 0.05) or (share <= 0.03 and pct <= 0.20):
            return 'Possible'
        return ''
    if ctx['style_ok'] and x['pct'] is not None and x['pct'] * ctx['n_cmp'] <= 0.05:
        return 'Possible'
    return ''


def selftest(acc, sd, feats, ids, null, row=None):
    """Split each well-covered player's demos into halves; can the first half find the second among everyone?"""
    tested = top1 = top5 = 0
    pcts = []
    F = np.array([feats[o][0] for o in ids])
    for sid, demos in acc.items():
        if len(demos) < MIN_DEMOS_SELFTEST or sid not in feats:
            continue
        A = S.features(S.pool([st for k, (_, st) in enumerate(demos) if k % 2 == 0]))
        B = S.features(S.pool([st for k, (_, st) in enumerate(demos) if k % 2 == 1]))
        if A[1].sum() < 10 or B[1].sum() < 10:
            continue
        own, _ = S.distance(A[0], B[0], sd)
        if own is None:
            continue
        # distances from the first half to every other account at once (same formula as S.distance)
        mask = np.array([o != sid for o in ids])
        G = F[mask]
        ok = ~np.isnan(G) & ~np.isnan(A[0]) & (sd > 0)
        cnt = ok.sum(axis=1)
        z = np.where(ok, (G - A[0]) / np.where(sd > 0, sd, 1.0), 0.0)
        with np.errstate(invalid='ignore', divide='ignore'):
            dd = np.sqrt((z * z).sum(axis=1) / np.maximum(cnt, 1))
        others = dd[cnt >= 8]
        rank = 1 + int(np.sum(others < own))
        tested += 1
        top1 += rank == 1
        top5 += rank <= 5
        if null:
            pcts.append(bisect.bisect_right(null, own) / len(null))
    return dict(tested=tested, top1=top1, top5=top5,
                median_pct=float(np.median(pcts)) if pcts else None,
                within_lead=sum(1 for p in pcts if p <= LEAD_PCT), n_pcts=len(pcts))
