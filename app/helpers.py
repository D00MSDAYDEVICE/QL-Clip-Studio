"""Runs one job per demo in several helper processes and survives when one of them dies, for example because Windows ran out of memory.
Python's own pool then gives up on everything that is left, so one bad demo would take all the others with it."""
import json
import os
import re
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool

import reader

BIG = 20_000_000                # demos from this size on (bytes) are done one at a time, after the others


class Died(RuntimeError):
    pass


class Result:
    """Looks like a finished job of Python's pool."""
    def __init__(self, value=None, error=None):
        self.value, self.error = value, error

    def result(self):
        if self.error:
            raise self.error
        return self.value


def quiet():
    """The window decides when to stop; helpers do not react to Ctrl+C by themselves."""
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def call(fn, args, mark, guarded):
    """In the helper: leaves a note while it is busy, so that the job that killed it is known."""
    with open(mark, 'w'):
        pass
    try:
        if guarded:
            reader.guard()
        return fn(*args)
    finally:
        try:
            os.remove(mark)
        except OSError:
            pass


def size(args):
    try:
        return next((os.path.getsize(a) for a in args if isinstance(a, str) and os.path.isfile(a)), 0)
    except OSError:
        return 0


def run(fn, jobs, workers, got, guarded=False):
    """jobs: [(key, arguments)]. got(key, Result) is called for every one of them, whatever happens."""
    jobs, told, note = list(jobs), got, os.environ.get('QLCS_RESULTS')
    if note:                                                  # for the app: which demos worked, and why the others did not
        def got(key, x):
            error = x.error
            if not error and guarded and x.value[2]:          # the analyzer hands its errors over as text
                error = RuntimeError(re.sub(r'^(Unreadable|RuntimeError): ', '', x.value[2]))
                error.fault = 'input' if x.value[2].startswith('Unreadable: ') else 'reader' if x.value[2].startswith('extractor failed: ') else 'program'
            with open(note, 'a', encoding='utf-8') as f:
                f.write(json.dumps(dict(file=key if isinstance(key, str) else key[1], error=reader.reason(error) if error else '', job=fn.__name__, fault=getattr(error, 'fault', 'program') if error else '')) + '\n')
            told(key, x)
    big = [j for j in jobs if size(j[1]) >= BIG]
    alone = _round(fn, [j for j in jobs if j not in big] if big else jobs, workers, got, guarded)
    for j in big + alone:                                     # one at a time: whoever dies now did it by themselves
        for again in _round(fn, [j], 1, got, guarded):
            got(again[0], Result(error=Died(again[2])))
    return dict(done=len(jobs), interrupted=0, not_started=0)


def _round(fn, jobs, workers, got, guarded):
    """Runs the jobs. Returns those that were busy when a helper died, as (key, arguments, reason)."""
    lost, left = [], list(jobs)
    with tempfile.TemporaryDirectory(prefix='qlcs_busy_') as notes:
        while left:
            pool, pending, it, broken, procs = ProcessPoolExecutor(max_workers=max(1, min(workers, len(left))), initializer=quiet), {}, iter(enumerate(left)), False, {}
            finished = set()
            try:
                while True:
                    while not broken and len(pending) < 2 * workers:
                        n, j = next(it, (None, None))
                        if j is None:
                            break
                        try:
                            pending[pool.submit(call, fn, j[1], os.path.join(notes, str(n)), guarded)] = (n, j)
                        except BrokenProcessPool:
                            broken = True
                        procs.update(getattr(pool, '_processes', None) or {})
                    if not pending or broken:
                        break
                    done, _ = wait(list(pending), timeout=0.5, return_when=FIRST_COMPLETED)
                    for f in done:
                        n, j = pending.pop(f)
                        try:
                            value = Result(f.result())
                        except BrokenProcessPool:
                            broken = True
                            continue
                        except Exception as ex:
                            value = Result(error=ex)
                        finished.add(n)
                        got(j[0], value)
            finally:
                pool.shutdown(wait=not broken, cancel_futures=True)
            if not broken:
                break
            time.sleep(0.3)
            for p in procs.values():
                p.join(2)
            codes = sorted({p.exitcode for p in procs.values() if p.exitcode not in (None, 0, -15)})
            why = 'its helper process stopped with %s. The PC may have run out of memory' % (' and '.join(reader.code_text(c) for c in codes) or 'no exit code')
            busy = {int(x) for x in os.listdir(notes)}
            for x in busy:
                os.remove(os.path.join(notes, str(x)))
            if not busy - finished:                          # nobody was at work: it cannot be blamed on a demo, so all go one by one
                busy = {n for n in range(len(left)) if n not in finished}
            lost += [(*left[n], why) for n in sorted(busy - finished)]
            left = [j for n, j in enumerate(left) if n not in busy | finished]
    return lost
