"""v0.18.14: running work on several processes with a clean Ctrl+C.

Why Ctrl+C used to keep going: every demo was handed to the process pool up front, and leaving the pool's 'with'
block waits for ALL of them. Ctrl+C also reached each worker, which reported it as that one demo's error and then
moved on to the next queued demo. And on Windows a plain wait for results can't be interrupted.

Now: at most 2 x workers jobs are queued at a time; the main process waits in short steps (so Ctrl+C is seen at
once); workers ignore Ctrl+C; on Ctrl+C nothing new starts, queued jobs are dropped, running ones get a bounded
time to finish (their results are saved as usual), and anything still running is then stopped. Nothing is left
running afterwards."""
import os
import time
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED

WORKERS = None            # set by run_analyzer (remembered --workers setting); used by video rendering too
STOP_GRACE_S = 45         # after Ctrl+C, demos already being analyzed get this long to finish and be saved


class ScanInterrupted(Exception):
    pass


def _worker_init():
    """Workers ignore Ctrl+C: only the main process reacts to it, so a half-finished demo is never abandoned
    mid-write and no worker keeps pulling new demos after Ctrl+C."""
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, 'SIGBREAK'):
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)


def _alive(p):
    """Is this worker really still running? On Linux a worker already collected by the pool's own bookkeeping can
    keep reporting is_alive() forever, so ask the operating system about the process ID as well."""
    try:
        if not p.is_alive():
            return False
    except Exception:
        return False
    if os.name != 'nt' and p.pid:
        try:
            os.kill(p.pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
    return True


def _terminate_pool(ex):
    """Stop every worker: terminate, wait, look again (a worker can be started late), and force-kill anything left.
    Returns how many are still alive afterwards (normally 0)."""
    seen = {}
    for rnd in range(3):
        procs = list((getattr(ex, '_processes', None) or {}).values())
        for p in procs:
            seen[id(p)] = p
        for p in seen.values():
            try:
                if _alive(p):
                    p.terminate() if rnd < 2 else p.kill()
            except Exception:
                pass
        for p in seen.values():
            try:
                p.join(3)
            except Exception:
                pass
        if not any(_alive(p) for p in seen.values()):
            break
    return sum(1 for p in seen.values() if _alive(p))


def run_pool(fn, jobs, workers, on_result, grace=None, label='demos'):
    """Run fn(*args) for jobs [(key, args)] on `workers` processes, calling on_result(key, future) as each finishes.
    At most 2 x workers jobs are queued at a time. On Ctrl+C: nothing new starts, queued jobs are dropped, jobs
    already running get `grace` seconds to finish (their results are saved as usual), then any still running are
    stopped. A second Ctrl+C stops them at once. Raises ScanInterrupted(summary) afterwards; nothing is left running."""
    grace = STOP_GRACE_S if grace is None else grace
    ex = ProcessPoolExecutor(max_workers=workers, initializer=_worker_init)
    pending = {}
    it = iter(jobs)
    stats = dict(done=0, interrupted=0, not_started=0)
    total = len(jobs) if hasattr(jobs, '__len__') else None

    def fill():
        while len(pending) < workers * 2:
            try:
                k, a = next(it)
            except StopIteration:
                return
            pending[ex.submit(fn, *a)] = k
    try:
        fill()
        while pending:
            done, _ = wait(list(pending), timeout=0.5, return_when=FIRST_COMPLETED)   # short waits: Ctrl+C is seen
            for f in done:
                k = pending.pop(f)
                stats['done'] += 1
                on_result(k, f)
            fill()
    except KeyboardInterrupt:
        print('\nCtrl+C: stopping. Nothing new will start; the %s being analyzed now get up to %d s to finish and be '
              'saved (press Ctrl+C again to stop them at once)...' % (label, grace), flush=True)
        for f in list(pending):
            if f.cancel():
                pending.pop(f)
                stats['not_started'] += 1
        stats['not_started'] += sum(1 for _ in it)
        deadline = time.time() + grace
        try:
            while pending and time.time() < deadline:
                done, _ = wait(list(pending), timeout=0.5, return_when=FIRST_COMPLETED)
                for f in done:
                    k = pending.pop(f)
                    stats['done'] += 1
                    try:
                        on_result(k, f)
                    except Exception:
                        pass
        except KeyboardInterrupt:
            pass
        stats['interrupted'] = len(pending)
        left = _terminate_pool(ex)
        ex.shutdown(wait=False, cancel_futures=True)
        stats['total'] = total
        stats['left_running'] = left
        raise ScanInterrupted(stats)
    except BaseException:
        _terminate_pool(ex)
        ex.shutdown(wait=False, cancel_futures=True)
        raise
    ex.shutdown(wait=True)
    return stats




def _test_job(seconds, marker_dir=None, name=''):
    """Used by the regression tests only: sleep, then leave a marker file."""
    if marker_dir:
        open(os.path.join(marker_dir, 'start_' + name), 'w').close()
    time.sleep(seconds)
    if marker_dir:
        open(os.path.join(marker_dir, 'done_' + name), 'w').close()
    return name
