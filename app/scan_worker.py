"""Runs the released analyzer unchanged, with one side effect switched off: clips are not copied into the Quake Live
folder in Steam (the studio does not need them there), and with helper processes that survive a demo that kills one of them. Started by the studio; not meant to be run by hand."""
import os
import sys


def eco():
    """Windows' own efficiency mode for this process: lower clock speeds, so less heat. Needs no extra rights. Older versions
    of Windows ignore it."""
    try:
        import ctypes
        k = ctypes.WinDLL('kernel32')
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        state = (ctypes.c_ulong * 3)(1, 1, 1)                 # version 1, execution speed: on
        return bool(k.SetProcessInformation(k.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state)))     # 4 = power throttling
    except Exception:
        return False


def sturdy():
    """The analyzer ends by writing web pages about demos and players, which this app does not use. One page that cannot be made must not
    cost everything that comes after it, such as the players' levels. What went wrong is printed, and the page says so."""
    import traceback
    import qla_dashboard
    import qla_report

    def guard(module, name, stub):
        real = getattr(module, name)

        def made(*a, **k):
            try:
                return real(*a, **k)
            except Exception:
                print('A page could not be written (%s):\n%s' % (name, traceback.format_exc()), flush=True)
                return stub
        setattr(module, name, made)
    page = '<!DOCTYPE html><meta charset="utf-8"><p>This page could not be written. The results are not affected.</p>'
    guard(qla_dashboard, 'player_page', page)
    for name in ('demo_page', 'alts_page', 'videos_page', 'index_page', 'players_page'):
        guard(qla_report, name, page)


def remember(path):
    """Fingerprints of files that did not change are read once, not again for every portion."""
    import json
    import qla_store
    real, new = qla_store.sha1, [0]
    try:
        with open(path, encoding='utf-8') as f:
            known = json.load(f)
    except (OSError, ValueError):
        known = {}

    def save():
        with open(path + '.part', 'w', encoding='utf-8') as f:
            json.dump(known, f)
        os.replace(path + '.part', path)

    def sha1(p):
        st = os.stat(p)
        k, stamp = os.path.normcase(os.path.abspath(p)), [st.st_size, st.st_mtime_ns]
        if k in known and known[k][:2] == stamp:
            return known[k][2]
        h = real(p)
        known[k], new[0] = [*stamp, h], new[0] + 1
        return h
    qla_store.sha1 = sha1

    import atexit
    import run_analyzer
    write = run_analyzer.write_progress

    def progress(*a, **k):                                    # called right after all files were looked at
        if new[0]:
            new[0] = 0
            save()
        return write(*a, **k)
    run_analyzer.write_progress = progress
    atexit.register(lambda: new[0] and save())


if os.name == 'nt' and os.environ.get('QLCS_ECO'):            # out here, because every helper process loads this file too
    eco()

if __name__ == '__main__':
    folder = os.path.abspath(sys.argv.pop(1))
    sys.path.insert(0, folder)
    import run_analyzer
    run_analyzer.steam_ql_demo_dirs = lambda: []
    import helpers
    released, only = run_analyzer.run_pool, None
    if os.environ.get('QLCS_ONLY'):
        import json
        with open(os.environ['QLCS_ONLY'], encoding='utf-8') as f:
            only = {os.path.normcase(x) for x in json.load(f)}
    if os.environ.get('QLCS_SHA'):
        remember(os.environ['QLCS_SHA'])

    def run_pool(fn, jobs, workers, on_result, grace=None, label='demos'):
        """The same work with the same functions, but one demo that kills its helper process no longer takes the others with it."""
        if only is not None and fn is run_analyzer.analyze_one:           # one portion of a big folder. A demo with results has a reason to be done again
            jobs = [j for j in jobs if os.path.normcase(os.path.relpath(j[1][0], j[1][1])) in only or os.path.isfile(os.path.join(j[1][2], 'data', run_analyzer.slugify(j[1][0], j[1][1]) + '.json'))]
        return helpers.run(fn, jobs, workers, on_result, guarded=fn is run_analyzer.analyze_one) if os.environ.get('QLCS_POOL') != 'released' else released(fn, jobs, workers, on_result, grace, label)
    run_analyzer.run_pool = run_pool
    sturdy()
    sys.argv[0] = os.path.join(folder, 'run_analyzer.py')
    run_analyzer.main()
